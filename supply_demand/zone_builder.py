"""
AYMAN SUPPLY & DEMAND
Zone Builder v1.0

Converts a validated base and departure
into a Supply or Demand zone.

Demand:
    Low  = lowest wick in base
    High = highest candle body in base

Supply:
    Low  = lowest candle body in base
    High = highest wick in base

No future candle access.
"""

from dataclasses import dataclass, asdict
from hashlib import sha256
from typing import Optional


@dataclass
class SupplyDemandZone:

    zone_id: str

    zone_type: str
    direction: str

    timeframe: str

    base_start_index: int
    base_end_index: int

    departure_start_index: int
    departure_end_index: int

    confirmation_index: int

    base_start_time: str
    base_end_time: str
    confirmation_time: str

    zone_low: float
    zone_high: float

    proximal: float
    distal: float

    base_low: float
    base_high: float

    base_body_low: float
    base_body_high: float

    atr_at_formation: float
    base_height_atr: float

    departure_strength: float

    status: str
    is_fresh: bool

    retest_count: int
    mitigation_ratio: float

    quality_score: float

    def to_dict(self):
        return asdict(self)


class ZoneBuilder:

    VALID_TIMEFRAMES = {
        "M15",
        "H1",
        "H4",
    }

    def __init__(
        self,
        minimum_zone_height=0.0,
        maximum_zone_height_atr=1.2,
    ):

        self.minimum_zone_height = (
            minimum_zone_height
        )

        self.maximum_zone_height_atr = (
            maximum_zone_height_atr
        )

    # ------------------------------------------
    # OBJECT ACCESS
    # ------------------------------------------

    @staticmethod
    def get_value(obj, key):

        if isinstance(obj, dict):
            if key not in obj:
                raise ValueError(
                    f"Missing field: {key}"
                )
            return obj[key]

        if not hasattr(obj, key):
            raise ValueError(
                f"Missing attribute: {key}"
            )

        return getattr(obj, key)

    # ------------------------------------------
    # VALIDATE INPUT
    # ------------------------------------------

    def validate_inputs(
        self,
        candles,
        base,
        departure,
        timeframe,
    ):

        if timeframe not in self.VALID_TIMEFRAMES:
            raise ValueError(
                "Unsupported timeframe"
            )

        base_start = int(
            self.get_value(
                base,
                "start_index"
            )
        )

        base_end = int(
            self.get_value(
                base,
                "end_index"
            )
        )

        confirmation_index = int(
            self.get_value(
                departure,
                "confirmation_index"
            )
        )

        if base_start < 0:
            raise ValueError(
                "Invalid base start index"
            )

        if base_end < base_start:
            raise ValueError(
                "Invalid base range"
            )

        if confirmation_index <= base_end:
            raise ValueError(
                "Departure must occur after base"
            )

        if confirmation_index >= len(candles):
            raise ValueError(
                "Confirmation index outside candles"
            )

        direction = self.get_value(
            departure,
            "direction"
        )

        if direction not in (
            "BULLISH",
            "BEARISH",
        ):
            raise ValueError(
                "Invalid departure direction"
            )

        return (
            base_start,
            base_end,
            confirmation_index,
            direction,
        )

    # ------------------------------------------
    # BUILD ZONE
    # ------------------------------------------

    def build(
        self,
        candles,
        base,
        departure,
        timeframe="M15",
    ) -> Optional[SupplyDemandZone]:

        (
            base_start,
            base_end,
            confirmation_index,
            direction,
        ) = self.validate_inputs(
            candles,
            base,
            departure,
            timeframe,
        )

        base_candles = candles[
            base_start:base_end + 1
        ]

        if not base_candles:
            return None

        # --------------------------------------
        # BASE EXTREMES
        # --------------------------------------

        base_low = min(
            float(c["low"])
            for c in base_candles
        )

        base_high = max(
            float(c["high"])
            for c in base_candles
        )

        body_low = min(
            min(
                float(c["open"]),
                float(c["close"]),
            )
            for c in base_candles
        )

        body_high = max(
            max(
                float(c["open"]),
                float(c["close"]),
            )
            for c in base_candles
        )

        # --------------------------------------
        # DEMAND ZONE
        # --------------------------------------

        if direction == "BULLISH":

            zone_type = "DEMAND"

            zone_low = base_low
            zone_high = body_high

            distal = zone_low
            proximal = zone_high

        # --------------------------------------
        # SUPPLY ZONE
        # --------------------------------------

        else:

            zone_type = "SUPPLY"

            zone_low = body_low
            zone_high = base_high

            distal = zone_high
            proximal = zone_low

        # --------------------------------------
        # ZONE VALIDATION
        # --------------------------------------

        zone_height = zone_high - zone_low

        if zone_height <= self.minimum_zone_height:
            return None

        if zone_height <= 0:
            return None

        atr = float(
            self.get_value(
                base,
                "atr"
            )
        )

        if atr <= 0:
            return None

        height_atr = zone_height / atr

        if (
            height_atr
            > self.maximum_zone_height_atr
        ):
            return None

        # --------------------------------------
        # DEPARTURE INFORMATION
        # --------------------------------------

        departure_strength = float(
            self.get_value(
                departure,
                "strength_score"
            )
        )

        departure_start = int(
            self.get_value(
                departure,
                "departure_start_index"
            )
        )

        departure_end = int(
            self.get_value(
                departure,
                "departure_end_index"
            )
        )

        if departure_end != confirmation_index:
            raise ValueError(
                "Departure confirmation mismatch"
            )

        # --------------------------------------
        # FORMATION TIMES
        # --------------------------------------

        base_start_time = str(
            candles[base_start]["timestamp"]
        )

        base_end_time = str(
            candles[base_end]["timestamp"]
        )

        confirmation_time = str(
            candles[confirmation_index]["timestamp"]
        )

        # --------------------------------------
        # UNIQUE ZONE ID
        # --------------------------------------

        identity = (
            f"{timeframe}|"
            f"{zone_type}|"
            f"{base_start_time}|"
            f"{base_end_time}|"
            f"{zone_low:.8f}|"
            f"{zone_high:.8f}"
        )

        zone_id = sha256(
            identity.encode("utf-8")
        ).hexdigest()[:16]

        # --------------------------------------
        # INITIAL QUALITY
        # --------------------------------------

        base_quality = float(
            self.get_value(
                base,
                "quality"
            )
        )

        # Preliminary score only.
        # Full scoring belongs to zone_scoring.py.

        preliminary_score = round(
            (
                base_quality * 0.40
                + departure_strength * 0.60
            ),
            2,
        )

        # --------------------------------------
        # RETURN ZONE
        # --------------------------------------

        return SupplyDemandZone(

            zone_id=zone_id,

            zone_type=zone_type,
            direction=direction,

            timeframe=timeframe,

            base_start_index=base_start,
            base_end_index=base_end,

            departure_start_index=departure_start,
            departure_end_index=departure_end,

            confirmation_index=confirmation_index,

            base_start_time=base_start_time,
            base_end_time=base_end_time,
            confirmation_time=confirmation_time,

            zone_low=zone_low,
            zone_high=zone_high,

            proximal=proximal,
            distal=distal,

            base_low=base_low,
            base_high=base_high,

            base_body_low=body_low,
            base_body_high=body_high,

            atr_at_formation=atr,
            base_height_atr=round(
                height_atr,
                5,
            ),

            departure_strength=departure_strength,

            status="FRESH",
            is_fresh=True,

            retest_count=0,
            mitigation_ratio=0.0,

            quality_score=preliminary_score,
        )


# ----------------------------------------------
# PUBLIC FUNCTION
# ----------------------------------------------

def build_zone(
    candles,
    base,
    departure,
    timeframe="M15",
):

    builder = ZoneBuilder()

    return builder.build(
        candles=candles,
        base=base,
        departure=departure,
        timeframe=timeframe,
      )
