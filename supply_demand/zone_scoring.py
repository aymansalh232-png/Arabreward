"""
AYMAN SUPPLY & DEMAND
Zone Scoring Engine v1.0

Evaluates Supply and Demand zones on a 0-100 scale.

Important:
- Zone score is NOT probability of profit.
- Missing evidence receives zero points.
- No future information is allowed.
- Freshness and retest reaction are separate factors.
"""

from dataclasses import dataclass, asdict
from typing import Any, Dict


@dataclass
class ZoneScore:
    total_score: float

    departure_score: float
    structure_score: float
    base_quality_score: float
    freshness_score: float
    htf_alignment_score: float
    retest_reaction_score: float
    price_location_score: float

    grade: str
    details: Dict[str, Any]

    def to_dict(self):
        return asdict(self)


class ZoneScorer:

    WEIGHTS = {
        "departure": 25,
        "structure": 20,
        "base_quality": 15,
        "freshness": 15,
        "htf_alignment": 10,
        "retest_reaction": 10,
        "price_location": 5,
    }

    def __init__(self):
        self.weights = dict(self.WEIGHTS)

    # ------------------------------------------
    # SAFE OBJECT ACCESS
    # ------------------------------------------

    @staticmethod
    def get_value(obj, key, default=None):

        if isinstance(obj, dict):
            return obj.get(key, default)

        return getattr(obj, key, default)

    # ------------------------------------------
    # NORMALIZE SCORE
    # ------------------------------------------

    @staticmethod
    def normalize(value):

        try:
            value = float(value)
        except (TypeError, ValueError):
            return 0.0

        if value != value:
            return 0.0

        if value == float("inf"):
            return 100.0

        if value == float("-inf"):
            return 0.0

        return max(0.0, min(100.0, value))

    # ------------------------------------------
    # FRESHNESS
    # ------------------------------------------

    def calculate_freshness(self, zone):

        is_fresh = self.get_value(
            zone,
            "is_fresh",
            False,
        )

        status = str(
            self.get_value(
                zone,
                "status",
                "",
            )
        ).upper()

        retest_count = int(
            self.get_value(
                zone,
                "retest_count",
                0,
            ) or 0
        )

        mitigation = self.normalize(
            self.get_value(
                zone,
                "mitigation_ratio",
                0,
            ) * 100
        )

        if status in ("INVALIDATED", "EXPIRED"):
            return 0.0

        if is_fresh and retest_count == 0:
            return 100.0

        if retest_count <= 0:
            return 75.0

        # A tested zone loses freshness gradually.
        # Mitigation is not treated as automatic invalidation.

        freshness = (
            100.0
            - min(retest_count, 5) * 12.0
            - mitigation * 0.40
        )

        return self.normalize(freshness)

    # ------------------------------------------
    # STRUCTURE SCORE
    # ------------------------------------------

    def calculate_structure(self, context):

        bos = bool(context.get("bos", False))
        choch = bool(context.get("choch", False))

        if bos and choch:
            return 100.0

        if bos:
            return 85.0

        if choch:
            return 75.0

        return 0.0

    # ------------------------------------------
    # GRADE
    # ------------------------------------------

    @staticmethod
    def get_grade(score):

        if score >= 85:
            return "A"

        if score >= 75:
            return "B"

        if score >= 65:
            return "C"

        if score >= 50:
            return "D"

        return "WEAK"

    # ------------------------------------------
    # MAIN SCORING
    # ------------------------------------------

    def score(self, zone, context=None):

        if context is None:
            context = {}

        if not isinstance(context, dict):
            raise TypeError(
                "context must be a dictionary"
            )

        zone_type = str(
            self.get_value(
                zone,
                "zone_type",
                "",
            )
        ).upper()

        if zone_type not in ("DEMAND", "SUPPLY"):
            raise ValueError(
                "Invalid zone type"
            )

        # --------------------------------------
        # COMPONENT SCORES: 0 TO 100
        # --------------------------------------

        departure = self.normalize(
            self.get_value(
                zone,
                "departure_strength",
                0,
            )
        )

        base_quality = self.normalize(
            context.get(
                "base_quality",
                0,
            )
        )

        freshness = self.calculate_freshness(
            zone
        )

        structure = self.calculate_structure(
            context
        )

        htf_alignment = self.normalize(
            context.get(
                "htf_alignment",
                0,
            )
        )

        retest_reaction = self.normalize(
            context.get(
                "retest_reaction",
                0,
            )
        )

        price_location = self.normalize(
            context.get(
                "price_location",
                0,
            )
        )

        components = {
            "departure": departure,
            "structure": structure,
            "base_quality": base_quality,
            "freshness": freshness,
            "htf_alignment": htf_alignment,
            "retest_reaction": retest_reaction,
            "price_location": price_location,
        }

        # --------------------------------------
        # WEIGHTED SCORE
        # --------------------------------------

        total = 0.0

        for name, weight in self.weights.items():

            total += (
                components[name]
                * weight
                / 100.0
            )

        total = round(
            max(0.0, min(100.0, total)),
            2,
        )

        # --------------------------------------
        # RESULT
        # --------------------------------------

        result = ZoneScore(
            total_score=total,

            departure_score=departure,
            structure_score=structure,
            base_quality_score=base_quality,
            freshness_score=freshness,
            htf_alignment_score=htf_alignment,
            retest_reaction_score=retest_reaction,
            price_location_score=price_location,

            grade=self.get_grade(total),

            details={
                "zone_id": self.get_value(
                    zone,
                    "zone_id",
                ),
                "zone_type": zone_type,
                "weights": dict(self.weights),
                "components": components,
                "score_is_probability": False,
            },
        )

        return result


# ----------------------------------------------
# PUBLIC FUNCTION
# ----------------------------------------------

def score_zone(zone, context=None):

    scorer = ZoneScorer()

    return scorer.score(
        zone=zone,
        context=context,
      )
