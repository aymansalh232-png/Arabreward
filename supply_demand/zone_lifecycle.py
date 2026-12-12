"""
AYMAN SUPPLY & DEMAND
Zone Lifecycle Manager v1.0

Manages:
- FRESH
- TESTED
- PARTIALLY_MITIGATED
- FULLY_MITIGATED
- INVALIDATED
- EXPIRED

Only closed candles should be passed to this module.
"""

from dataclasses import dataclass
import math


@dataclass
class LifecycleState:
    last_processed_index: int
    last_touch_index: int = -1
    was_inside_zone: bool = False
    max_mitigation_ratio: float = 0.0
    status: str = "FRESH"


class ZoneLifecycle:

    VALID_STATUSES = {
        "FRESH",
        "TESTED",
        "PARTIALLY_MITIGATED",
        "FULLY_MITIGATED",
        "INVALIDATED",
        "EXPIRED",
    }

    def __init__(
        self,
        invalidation_buffer=0.0,
        max_age_bars=500,
    ):

        if invalidation_buffer < 0:
            raise ValueError(
                "Invalidation buffer cannot be negative"
            )

        if max_age_bars <= 0:
            raise ValueError(
                "max_age_bars must be positive"
            )

        self.invalidation_buffer = float(
            invalidation_buffer
        )

        self.max_age_bars = int(
            max_age_bars
        )

    @staticmethod
    def get_value(obj, key, default=None):

        if isinstance(obj, dict):
            return obj.get(key, default)

        return getattr(obj, key, default)

    @staticmethod
    def set_value(obj, key, value):

        if isinstance(obj, dict):
            obj[key] = value
        else:
            setattr(obj, key, value)

    @staticmethod
    def validate_candle(candle):

        required = (
            "open",
            "high",
            "low",
            "close",
        )

        values = {}

        for key in required:

            if key not in candle:
                raise ValueError(
                    f"Missing candle field: {key}"
                )

            value = float(candle[key])

            if not math.isfinite(value):
                raise ValueError(
                    f"Invalid candle value: {key}"
                )

            values[key] = value

        o = values["open"]
        h = values["high"]
        l = values["low"]
        c = values["close"]

        if h < max(o, c, l):
            raise ValueError("Invalid candle high")

        if l > min(o, c, h):
            raise ValueError("Invalid candle low")

        return values

    def initialize(self, zone):

        confirmation_index = int(
            self.get_value(
                zone,
                "confirmation_index",
            )
        )

        if confirmation_index < 0:
            raise ValueError(
                "Invalid confirmation index"
            )

        status = str(
            self.get_value(
                zone,
                "status",
                "FRESH",
            )
        ).upper()

        if status not in self.VALID_STATUSES:
            raise ValueError(
                "Invalid zone status"
            )

        return LifecycleState(
            last_processed_index=confirmation_index,
            last_touch_index=-1,
            was_inside_zone=False,
            max_mitigation_ratio=float(
                self.get_value(
                    zone,
                    "mitigation_ratio",
                    0.0,
                )
            ),
            status=status,
        )

    @staticmethod
    def calculate_mitigation(
        zone_type,
        zone_low,
        zone_high,
        candle,
    ):

        height = zone_high - zone_low

        if height <= 0:
            raise ValueError(
                "Zone height must be positive"
            )

        if zone_type == "DEMAND":

            depth = (
                zone_high - candle["low"]
            ) / height

        elif zone_type == "SUPPLY":

            depth = (
                candle["high"] - zone_low
            ) / height

        else:
            raise ValueError(
                "Invalid zone type"
            )

        return max(
            0.0,
            min(1.0, depth),
        )

    @staticmethod
    def candle_touches_zone(
        zone_low,
        zone_high,
        candle,
    ):

        return (
            candle["low"] <= zone_high
            and candle["high"] >= zone_low
        )

    def update(
        self,
        zone,
        candle,
        index,
        state=None,
    ):

        index = int(index)

        if state is None:
            state = self.initialize(zone)

        if index <= state.last_processed_index:
            raise ValueError(
                "Candle index must increase"
            )

        confirmation_index = int(
            self.get_value(
                zone,
                "confirmation_index",
            )
        )

        if index <= confirmation_index:
            raise ValueError(
                "Cannot process candles before confirmation"
            )

        values = self.validate_candle(candle)

        zone_type = str(
            self.get_value(
                zone,
                "zone_type",
                "",
            )
        ).upper()

        zone_low = float(
            self.get_value(zone, "zone_low")
        )

        zone_high = float(
            self.get_value(zone, "zone_high")
        )

        if (
            zone_type not in ("DEMAND", "SUPPLY")
            or not math.isfinite(zone_low)
            or not math.isfinite(zone_high)
            or zone_low >= zone_high
        ):
            raise ValueError(
                "Invalid zone boundaries or type"
            )

        # Terminal states cannot change.

        if state.status in (
            "INVALIDATED",
            "EXPIRED",
        ):
            raise ValueError(
                "Cannot update a terminal zone"
            )

        age = index - confirmation_index

        # Expiration.

        if age > self.max_age_bars:

            state.status = "EXPIRED"

            self._sync_zone(zone, state)

            state.last_processed_index = index

            return state

        close = values["close"]

        # Invalidation uses candle CLOSE,
        # not wick penetration.

        if zone_type == "DEMAND":

            invalidated = (
                close
                < zone_low - self.invalidation_buffer
            )

        else:

            invalidated = (
                close
                > zone_high + self.invalidation_buffer
            )

        if invalidated:

            state.status = "INVALIDATED"

            self._sync_zone(zone, state)

            state.last_processed_index = index

            return state

        # Detect zone interaction.

        touched = self.candle_touches_zone(
            zone_low,
            zone_high,
            values,
        )

        if touched:

            mitigation = self.calculate_mitigation(
                zone_type,
                zone_low,
                zone_high,
                values,
            )

            state.max_mitigation_ratio = max(
                state.max_mitigation_ratio,
                mitigation,
            )

            # Count one retest per continuous visit.
            # Consecutive candles inside the zone
            # do not count as separate retests.

            if not state.was_inside_zone:

                state.last_touch_index = index

                retest_count = int(
                    self.get_value(
                        zone,
                        "retest_count",
                        0,
                    )
                ) + 1

                self.set_value(
                    zone,
                    "retest_count",
                    retest_count,
                )

            state.was_inside_zone = True

            if state.max_mitigation_ratio >= 1.0:

                state.status = "FULLY_MITIGATED"

            elif state.max_mitigation_ratio > 0:

                state.status = "PARTIALLY_MITIGATED"

            else:

                state.status = "TESTED"

        else:

            state.was_inside_zone = False

            if state.last_touch_index >= 0:

                if state.max_mitigation_ratio >= 1.0:
                    state.status = "FULLY_MITIGATED"

                elif state.max_mitigation_ratio > 0:
                    state.status = "PARTIALLY_MITIGATED"

                else:
                    state.status = "TESTED"

        state.last_processed_index = index

        self._sync_zone(zone, state)

        return state

    def _sync_zone(self, zone, state):

        self.set_value(
            zone,
            "status",
            state.status,
        )

        self.set_value(
            zone,
            "is_fresh",
            state.status == "FRESH",
        )

        self.set_value(
            zone,
            "mitigation_ratio",
            round(
                state.max_mitigation_ratio,
                6,
            ),
        )


def update_zone_lifecycle(
    zone,
    candle,
    index,
    state=None,
):

    manager = ZoneLifecycle()

    return manager.update(
        zone=zone,
        candle=candle,
        index=index,
        state=state,
      )
