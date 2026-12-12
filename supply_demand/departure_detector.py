"""
AYMAN SUPPLY & DEMAND
Departure Detector v1.0

Detects strong bullish or bearish departures
after a previously detected price base.

Only closed candles are evaluated.
No future candles are accessed.
"""

from dataclasses import dataclass, asdict
from typing import Optional


@dataclass
class DepartureSignal:
    direction: str

    base_start_index: int
    base_end_index: int

    departure_start_index: int
    departure_end_index: int

    confirmation_index: int
    confirmation_time: str

    base_edge: float
    confirmation_close: float

    atr: float
    net_move_atr: float
    max_body_atr: float
    aggregate_body_atr: float

    departure_candles: int
    strength_score: float

    def to_dict(self):
        return asdict(self)


class DepartureDetector:

    def __init__(
        self,
        min_net_move_atr=1.5,
        min_single_body_atr=0.8,
        min_aggregate_body_atr=1.2,
        max_departure_candles=3,
    ):

        self.min_net_move_atr = min_net_move_atr
        self.min_single_body_atr = min_single_body_atr
        self.min_aggregate_body_atr = (
            min_aggregate_body_atr
        )

        self.max_departure_candles = (
            max_departure_candles
        )

        if max_departure_candles < 1:
            raise ValueError(
                "max_departure_candles must be >= 1"
            )

    # ----------------------------------------------
    # BASE ACCESS
    # ----------------------------------------------

    @staticmethod
    def get_base_value(base, key):

        if isinstance(base, dict):
            return base[key]

        return getattr(base, key)

    # ----------------------------------------------
    # CANDLE BODY
    # ----------------------------------------------

    @staticmethod
    def candle_body(candle):

        return abs(
            float(candle["close"])
            - float(candle["open"])
        )

    # ----------------------------------------------
    # DIRECTIONAL BODY
    # ----------------------------------------------

    @staticmethod
    def directional_body(candle, direction):

        open_price = float(candle["open"])
        close_price = float(candle["close"])

        if direction == "BULLISH":
            return max(0.0, close_price - open_price)

        return max(0.0, open_price - close_price)

    # ----------------------------------------------
    # EVALUATE DEPARTURE
    # ----------------------------------------------

    def evaluate(
        self,
        candles,
        base,
        direction,
        current_index=None,
    ):

        if direction not in ("BULLISH", "BEARISH"):
            raise ValueError(
                "Direction must be BULLISH or BEARISH"
            )

        base_start = int(
            self.get_base_value(
                base, "start_index"
            )
        )

        base_end = int(
            self.get_base_value(
                base, "end_index"
            )
        )

        atr = float(
            self.get_base_value(base, "atr")
        )

        if atr <= 0:
            return None

        if base_start < 0 or base_end < base_start:
            return None

        if base_end >= len(candles):
            return None

        if current_index is None:
            current_index = len(candles) - 1

        if current_index >= len(candles):
            raise ValueError(
                "current_index exceeds available candles"
            )

        if current_index <= base_end:
            return None

        # The base boundary uses candle bodies.
        if direction == "BULLISH":
            base_edge = float(
                self.get_base_value(
                    base, "body_high"
                )
            )
        else:
            base_edge = float(
                self.get_base_value(
                    base, "body_low"
                )
            )

        first_departure = base_end + 1

        last_departure = min(
            base_end + self.max_departure_candles,
            current_index,
        )

        departure = candles[
            first_departure:last_departure + 1
        ]

        if not departure:
            return None

        # Every departure candle must support
        # the same directional movement.
        directional_bodies = []

        max_body = 0.0

        for candle in departure:

            body = self.directional_body(
                candle,
                direction,
            )

            directional_bodies.append(body)

            max_body = max(
                max_body,
                self.candle_body(candle),
            )

        aggregate_body = sum(directional_bodies)

        if direction == "BULLISH":

            confirmation_close = max(
                float(c["close"])
                for c in departure
            )

            net_move = (
                confirmation_close - base_edge
            )

        else:

            confirmation_close = min(
                float(c["close"])
                for c in departure
            )

            net_move = (
                base_edge - confirmation_close
            )

        net_move_atr = net_move / atr

        max_body_atr = max_body / atr

        aggregate_body_atr = (
            aggregate_body / atr
        )

        # A strong departure requires:
        # 1. Sufficient net movement.
        # 2. At least one strong candle body
        #    OR sufficient aggregate directional bodies.

        movement_ok = (
            net_move_atr >= self.min_net_move_atr
        )

        body_ok = (
            max_body_atr >= self.min_single_body_atr
            or
            aggregate_body_atr
            >= self.min_aggregate_body_atr
        )

        if not movement_ok or not body_ok:
            return None

        # Find the first candle at which
        # the departure conditions were satisfied.
        confirmation_index = None

        for i in range(
            first_departure,
            last_departure + 1,
        ):

            subset = candles[
                first_departure:i + 1
            ]

            if direction == "BULLISH":

                close_price = max(
                    float(c["close"])
                    for c in subset
                )

                move = close_price - base_edge

            else:

                close_price = min(
                    float(c["close"])
                    for c in subset
                )

                move = base_edge - close_price

            subset_bodies = [
                self.directional_body(c, direction)
                for c in subset
            ]

            subset_max_body = max(
                self.candle_body(c)
                for c in subset
            )

            subset_net_atr = move / atr

            subset_max_atr = (
                subset_max_body / atr
            )

            subset_aggregate_atr = (
                sum(subset_bodies) / atr
            )

            if (
                subset_net_atr
                >= self.min_net_move_atr
                and
                (
                    subset_max_atr
                    >= self.min_single_body_atr
                    or
                    subset_aggregate_atr
                    >= self.min_aggregate_body_atr
                )
            ):

                confirmation_index = i
                confirmation_close = close_price

                net_move_atr = subset_net_atr
                max_body_atr = subset_max_atr
                aggregate_body_atr = (
                    subset_aggregate_atr
                )

                departure = subset
                break

        if confirmation_index is None:
            return None

        # Normalized research score.
        movement_score = min(
            net_move_atr / self.min_net_move_atr,
            2.0,
        )

        body_score = min(
            max(
                max_body_atr
                / self.min_single_body_atr,
                aggregate_body_atr
                / self.min_aggregate_body_atr,
            ),
            2.0,
        )

        strength_score = round(
            min(
                100.0,
                (
                    movement_score * 25
                    + body_score * 25
                ),
            ),
            2,
        )

        return DepartureSignal(
            direction=direction,

            base_start_index=base_start,
            base_end_index=base_end,

            departure_start_index=first_departure,
            departure_end_index=confirmation_index,

            confirmation_index=confirmation_index,
            confirmation_time=str(
                candles[confirmation_index]["timestamp"]
            ),

            base_edge=base_edge,
            confirmation_close=confirmation_close,

            atr=atr,
            net_move_atr=round(net_move_atr, 4),
            max_body_atr=round(max_body_atr, 4),
            aggregate_body_atr=round(
                aggregate_body_atr, 4
            ),

            departure_candles=len(departure),
            strength_score=strength_score,
        )

    # ----------------------------------------------
    # DETECT BOTH DIRECTIONS
    # ----------------------------------------------

    def detect(
        self,
        candles,
        base,
        current_index=None,
    ):

        signals = []

        bullish = self.evaluate(
            candles,
            base,
            "BULLISH",
            current_index,
        )

        bearish = self.evaluate(
            candles,
            base,
            "BEARISH",
            current_index,
        )

        if bullish is not None:
            signals.append(bullish)

        if bearish is not None:
            signals.append(bearish)

        return signals
