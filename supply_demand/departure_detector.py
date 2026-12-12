"""
AYMAN SUPPLY & DEMAND
Departure Detector v1.1

Detects strong bullish or bearish departures
after a previously detected price base.

Only closed candles are evaluated.
No future candles are accessed.

Confirmation is based on the ACTUAL CLOSE
of the candle that first satisfies all conditions.
"""

from dataclasses import dataclass, asdict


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

        if min_net_move_atr <= 0:
            raise ValueError(
                "min_net_move_atr must be positive"
            )

        if min_single_body_atr <= 0:
            raise ValueError(
                "min_single_body_atr must be positive"
            )

        if min_aggregate_body_atr <= 0:
            raise ValueError(
                "min_aggregate_body_atr must be positive"
            )

        if max_departure_candles < 1:
            raise ValueError(
                "max_departure_candles must be >= 1"
            )

        self.min_net_move_atr = min_net_move_atr
        self.min_single_body_atr = min_single_body_atr
        self.min_aggregate_body_atr = (
            min_aggregate_body_atr
        )

        self.max_departure_candles = (
            max_departure_candles
        )

    # ------------------------------------------
    # BASE ACCESS
    # ------------------------------------------

    @staticmethod
    def get_base_value(base, key):

        if isinstance(base, dict):
            return base[key]

        return getattr(base, key)

    # ------------------------------------------
    # CANDLE BODY
    # ------------------------------------------

    @staticmethod
    def candle_body(candle):

        return abs(
            float(candle["close"])
            - float(candle["open"])
        )

    # ------------------------------------------
    # DIRECTIONAL BODY
    # ------------------------------------------

    @staticmethod
    def directional_body(candle, direction):

        open_price = float(candle["open"])
        close_price = float(candle["close"])

        if direction == "BULLISH":
            return max(
                0.0,
                close_price - open_price,
            )

        return max(
            0.0,
            open_price - close_price,
        )

    # ------------------------------------------
    # EVALUATE DEPARTURE
    # ------------------------------------------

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

        if not candles:
            return None

        base_start = int(
            self.get_base_value(
                base,
                "start_index",
            )
        )

        base_end = int(
            self.get_base_value(
                base,
                "end_index",
            )
        )

        atr = float(
            self.get_base_value(
                base,
                "atr",
            )
        )

        if atr <= 0:
            return None

        if base_start < 0:
            return None

        if base_end < base_start:
            return None

        if base_end >= len(candles):
            return None

        if current_index is None:
            current_index = len(candles) - 1

        if current_index < 0:
            return None

        if current_index >= len(candles):
            raise ValueError(
                "current_index exceeds available candles"
            )

        if current_index <= base_end:
            return None

        # --------------------------------------
        # BASE EDGE
        # --------------------------------------

        if direction == "BULLISH":

            base_edge = float(
                self.get_base_value(
                    base,
                    "body_high",
                )
            )

        else:

            base_edge = float(
                self.get_base_value(
                    base,
                    "body_low",
                )
            )

        first_departure = base_end + 1

        last_departure = min(
            base_end + self.max_departure_candles,
            current_index,
        )

        # --------------------------------------
        # SEARCH FOR FIRST CONFIRMATION
        # --------------------------------------

        confirmation_index = None
        confirmation_close = None

        selected_departure = None

        net_move_atr = 0.0
        max_body_atr = 0.0
        aggregate_body_atr = 0.0

        for i in range(
            first_departure,
            last_departure + 1,
        ):

            subset = candles[
                first_departure:i + 1
            ]

            if not subset:
                continue

            # IMPORTANT:
            # Confirmation movement must use
            # the current candle's actual close.
            current_close = float(
                candles[i]["close"]
            )

            if direction == "BULLISH":

                net_move = (
                    current_close - base_edge
                )

            else:

                net_move = (
                    base_edge - current_close
                )

            current_net_atr = (
                net_move / atr
            )

            # Calculate bodies using only candles
            # available up to the current index.

            directional_bodies = [
                self.directional_body(
                    candle,
                    direction,
                )
                for candle in subset
            ]

            absolute_bodies = [
                self.candle_body(candle)
                for candle in subset
            ]

            current_max_body = max(
                absolute_bodies
            )

            current_aggregate_body = sum(
                directional_bodies
            )

            current_max_body_atr = (
                current_max_body / atr
            )

            current_aggregate_body_atr = (
                current_aggregate_body / atr
            )

            movement_ok = (
                current_net_atr
                >= self.min_net_move_atr
            )

            body_ok = (
                current_max_body_atr
                >= self.min_single_body_atr
                or
                current_aggregate_body_atr
                >= self.min_aggregate_body_atr
            )

            if not movement_ok or not body_ok:
                continue

            # First candle satisfying all rules.
            confirmation_index = i

            confirmation_close = current_close

            selected_departure = subset

            net_move_atr = current_net_atr

            max_body_atr = current_max_body_atr

            aggregate_body_atr = (
                current_aggregate_body_atr
            )

            break

        if confirmation_index is None:
            return None

        # --------------------------------------
        # STRENGTH SCORE
        # --------------------------------------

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

        # --------------------------------------
        # RETURN SIGNAL
        # --------------------------------------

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

            net_move_atr=round(
                net_move_atr,
                4,
            ),

            max_body_atr=round(
                max_body_atr,
                4,
            ),

            aggregate_body_atr=round(
                aggregate_body_atr,
                4,
            ),

            departure_candles=len(
                selected_departure
            ),

            strength_score=strength_score,
        )

    # ------------------------------------------
    # DETECT BOTH DIRECTIONS
    # ------------------------------------------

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
