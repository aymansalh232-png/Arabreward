"""
AYMAN SUPPLY & DEMAND
Base Detector v1.0

Responsibilities:
- Detect compact price bases.
- Validate OHLC candles.
- Calculate ATR(14).
- Measure base height and candle overlap.
- Reject weak or excessively directional bases.
- Avoid lookahead bias.

Python 3.11+
"""

from dataclasses import dataclass, asdict
from typing import Optional


@dataclass
class BaseCandidate:
    start_index: int
    end_index: int

    start_time: str
    end_time: str

    candle_count: int

    base_low: float
    base_high: float

    body_low: float
    body_high: float

    atr: float
    height: float
    height_atr_ratio: float

    average_overlap: float
    directional_efficiency: float

    quality: float

    def to_dict(self):
        return asdict(self)


class BaseDetector:

    def __init__(
        self,
        atr_period: int = 14,
        min_candles: int = 1,
        max_candles: int = 5,
        max_height_atr: float = 1.2,
        min_overlap: float = 0.25,
        max_directional_efficiency: float = 0.75,
    ):

        self.atr_period = atr_period
        self.min_candles = min_candles
        self.max_candles = max_candles

        self.max_height_atr = max_height_atr
        self.min_overlap = min_overlap
        self.max_directional_efficiency = (
            max_directional_efficiency
        )

        if atr_period < 2:
            raise ValueError("ATR period must be >= 2")

        if min_candles < 1:
            raise ValueError("Minimum candles must be >= 1")

        if max_candles < min_candles:
            raise ValueError("Invalid candle range")

    # --------------------------------------------------
    # VALIDATION
    # --------------------------------------------------

    @staticmethod
    def validate_candles(candles):

        if not candles:
            raise ValueError("Candles list is empty")

        required = {
            "timestamp",
            "open",
            "high",
            "low",
            "close",
        }

        previous_timestamp = None

        for index, candle in enumerate(candles):

            missing = required - set(candle.keys())

            if missing:
                raise ValueError(
                    f"Candle {index} missing fields: {missing}"
                )

            try:
                o = float(candle["open"])
                h = float(candle["high"])
                l = float(candle["low"])
                c = float(candle["close"])
            except (TypeError, ValueError):
                raise ValueError(
                    f"Invalid OHLC values at index {index}"
                )

            if not all(map(
                lambda x: x == x and abs(x) != float("inf"),
                [o, h, l, c]
            )):
                raise ValueError(
                    f"Non-finite OHLC at index {index}"
                )

            if h < max(o, c, l):
                raise ValueError(
                    f"Invalid HIGH at index {index}"
                )

            if l > min(o, c, h):
                raise ValueError(
                    f"Invalid LOW at index {index}"
                )

            timestamp = candle["timestamp"]

            if previous_timestamp is not None:

                if timestamp <= previous_timestamp:
                    raise ValueError(
                        "Candles must be chronological "
                        "with unique timestamps"
                    )

            previous_timestamp = timestamp

    # --------------------------------------------------
    # TRUE RANGE
    # --------------------------------------------------

    @staticmethod
    def true_range(current, previous_close):

        high = float(current["high"])
        low = float(current["low"])

        if previous_close is None:
            return high - low

        return max(
            high - low,
            abs(high - previous_close),
            abs(low - previous_close),
        )

    # --------------------------------------------------
    # ATR CALCULATION
    # --------------------------------------------------

    def calculate_atr(self, candles):

        true_ranges = []
        previous_close = None

        for candle in candles:

            tr = self.true_range(
                candle,
                previous_close
            )

            true_ranges.append(tr)

            previous_close = float(candle["close"])

        atr_values = [None] * len(candles)

        period = self.atr_period

        if len(candles) < period:
            return atr_values

        first_atr = sum(
            true_ranges[:period]
        ) / period

        atr_values[period - 1] = first_atr

        current_atr = first_atr

        for i in range(period, len(candles)):

            current_atr = (
                current_atr * (period - 1)
                + true_ranges[i]
            ) / period

            atr_values[i] = current_atr

        return atr_values

    # --------------------------------------------------
    # OVERLAP MEASUREMENT
    # --------------------------------------------------

    @staticmethod
    def calculate_overlap(candles):

        if len(candles) <= 1:
            return 1.0

        overlaps = []

        for i in range(1, len(candles)):

            previous = candles[i - 1]
            current = candles[i]

            previous_high = float(previous["high"])
            previous_low = float(previous["low"])

            current_high = float(current["high"])
            current_low = float(current["low"])

            intersection = max(
                0.0,
                min(previous_high, current_high)
                - max(previous_low, current_low)
            )

            smaller_range = min(
                previous_high - previous_low,
                current_high - current_low,
            )

            if smaller_range <= 0:
                overlap = 0.0
            else:
                overlap = intersection / smaller_range

            overlaps.append(overlap)

        return sum(overlaps) / len(overlaps)

    # --------------------------------------------------
    # DIRECTIONAL EFFICIENCY
    # --------------------------------------------------

    @staticmethod
    def calculate_efficiency(candles):

        if len(candles) <= 1:
            return 0.0

        first_open = float(candles[0]["open"])
        last_close = float(candles[-1]["close"])

        net_move = abs(last_close - first_open)

        total_range = sum(
            float(c["high"]) - float(c["low"])
            for c in candles
        )

        if total_range <= 0:
            return 1.0

        return min(1.0, net_move / total_range)

    # --------------------------------------------------
    # BASE QUALITY
    # --------------------------------------------------

    def calculate_quality(
        self,
        height_ratio,
        overlap,
        efficiency,
        candle_count,
    ):

        height_score = max(
            0.0,
            1.0 - height_ratio / self.max_height_atr
        )

        overlap_score = overlap

        efficiency_score = max(
            0.0,
            1.0 - efficiency
        )

        length_score = (
            candle_count / self.max_candles
        )

        quality = (
            height_score * 0.40
            + overlap_score * 0.30
            + efficiency_score * 0.20
            + length_score * 0.10
        )

        return round(
            max(0.0, min(100.0, quality * 100)),
            2
        )

    # --------------------------------------------------
    # SINGLE BASE EVALUATION
    # --------------------------------------------------

    def evaluate_base(
        self,
        candles,
        start_index,
        end_index,
        atr,
    ):

        base = candles[start_index:end_index + 1]

        count = len(base)

        if count < self.min_candles:
            return None

        if count > self.max_candles:
            return None

        if atr is None or atr <= 0:
            return None

        base_low = min(
            float(c["low"]) for c in base
        )

        base_high = max(
            float(c["high"]) for c in base
        )

        body_low = min(
            min(
                float(c["open"]),
                float(c["close"])
            )
            for c in base
        )

        body_high = max(
            max(
                float(c["open"]),
                float(c["close"])
            )
            for c in base
        )

        height = base_high - base_low

        height_ratio = height / atr

        if height_ratio > self.max_height_atr:
            return None

        overlap = self.calculate_overlap(base)

        efficiency = self.calculate_efficiency(base)

        if count >= 3:

            if overlap < self.min_overlap:
                return None

            if (
                efficiency
                > self.max_directional_efficiency
            ):
                return None

        quality = self.calculate_quality(
            height_ratio,
            overlap,
            efficiency,
            count,
        )

        return BaseCandidate(
            start_index=start_index,
            end_index=end_index,

            start_time=str(base[0]["timestamp"]),
            end_time=str(base[-1]["timestamp"]),

            candle_count=count,

            base_low=base_low,
            base_high=base_high,

            body_low=body_low,
            body_high=body_high,

            atr=atr,
            height=height,
            height_atr_ratio=round(height_ratio, 4),

            average_overlap=round(overlap, 4),
            directional_efficiency=round(
                efficiency, 4
            ),

            quality=quality,
        )

    # --------------------------------------------------
    # DETECT BASE CANDIDATES
    # --------------------------------------------------

    def detect(self, candles):

        self.validate_candles(candles)

        atr_values = self.calculate_atr(candles)

        candidates = []

        for end_index in range(len(candles)):

            atr = atr_values[end_index]

            if atr is None:
                continue

            for count in range(
                self.min_candles,
                self.max_candles + 1
            ):

                start_index = end_index - count + 1

                if start_index < 0:
                    continue

                candidate = self.evaluate_base(
                    candles,
                    start_index,
                    end_index,
                    atr,
                )

                if candidate is not None:
                    candidates.append(candidate)

        return candidates


# ------------------------------------------------------
# PUBLIC FUNCTION
# ------------------------------------------------------

def detect_bases(
    candles,
    atr_period=14,
    max_height_atr=1.2,
):

    detector = BaseDetector(
        atr_period=atr_period,
        max_height_atr=max_height_atr,
    )

    return detector.detect(candles)
