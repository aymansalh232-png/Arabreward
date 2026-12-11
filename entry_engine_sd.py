"""entry_engine_sd.py - Supply & Demand Entry Models.

Two independent models:
  - AGGRESSIVE: enter at zone edge on touch (no confirmation).
  - NORMAL:     enter after M5 confirmation (engulfing / BOS / new FVG).

The Conservative model requires M1 CHoCH detection and is out of scope for v1.
"""
from __future__ import annotations

from typing import Optional

from sd_zones import (
    Zone, get_state_at, rank_and_select, PIP_SIZE,
)

MIN_RR = 1.5
MAX_RISK_PIPS = 50.0
MIN_STRENGTH_RATIO = 0.70


def pick_nearest_valid(valid_zones, price, zone_type):
    """Pick the nearest valid zone to current price among valid ones."""
    if not valid_zones:
        return None
    if zone_type == "DEMAND":
        return min(valid_zones, key=lambda z: abs(price - z.top))
    return min(valid_zones, key=lambda z: abs(price - z.bottom))


def passes_ratio_check(candidate: Optional[Zone], strongest: Optional[Zone],
                       min_ratio: float = MIN_STRENGTH_RATIO) -> bool:
    if candidate is None or strongest is None:
        return False
    if strongest.cached_strength <= 0:
        return True
    return candidate.cached_strength >= min_ratio * strongest.cached_strength


def m5_confirm_bullish(m5_rows_upto, atr_m5, body_min=0.60):
    """Return True if last closed M5 candle is bullish engulfing
    or breaks the last M5 swing high."""
    if len(m5_rows_upto) < 5:
        return False
    t = m5_rows_upto[-1]
    prev = m5_rows_upto[-2]
    body = abs(t["close"] - t["open"])
    rng = t["high"] - t["low"]
    if rng > 0 and body / rng >= body_min:
        if t["close"] > prev["open"] and t["open"] <= prev["close"]:
            return True
    last_high = None
    for i in range(len(m5_rows_upto) - 2, max(-1, len(m5_rows_upto) - 10), -1):
        if m5_rows_upto[i]["high"] > t["high"]:
            last_high = m5_rows_upto[i]["high"]
            break
    if last_high is not None and t["close"] > last_high:
        return True
    return False


def m5_confirm_bearish(m5_rows_upto, atr_m5, body_min=0.60):
    if len(m5_rows_upto) < 5:
        return False
    t = m5_rows_upto[-1]
    prev = m5_rows_upto[-2]
    body = abs(t["close"] - t["open"])
    rng = t["high"] - t["low"]
    if rng > 0 and body / rng >= body_min:
        if t["close"] < prev["open"] and t["open"] >= prev["close"]:
            return True
    last_low = None
    for i in range(len(m5_rows_upto) - 2, max(-1, len(m5_rows_upto) - 10), -1):
        if m5_rows_upto[i]["low"] < t["low"]:
            last_low = m5_rows_upto[i]["low"]
            break
    if last_low is not None and t["close"] < last_low:
        return True
    return False


def try_aggressive_entry(
    *,
    price: float,
    valid_demands,
    valid_supplies,
    strongest_demand,
    strongest_supply,
    atr_m15: float,
    min_rr: float = MIN_RR,
) -> Optional[dict]:
    """Aggressive: touch zone edge and enter immediately."""

    # Demand (BUY)
    nd = pick_nearest_valid(valid_demands, price, "DEMAND")
    if nd and passes_ratio_check(nd, strongest_demand):
        if nd.bottom <= price <= nd.top:
            sl = nd.bottom - 1.0 * atr_m15
            risk = price - sl
            tp = price + 2.0 * risk
            if risk > 0:
                rr = (tp - price) / risk
                if rr >= min_rr:
                    return {
                        "signal": "BUY", "model": "AGGRESSIVE",
                        "zone_id": nd.id, "entry": price,
                        "sl": sl, "tp": tp,
                        "risk_pips": risk / PIP_SIZE,
                        "rr": rr, "reason": f"Aggressive BUY @ Demand #{nd.id}",
                    }

    # Supply (SELL)
    ns = pick_nearest_valid(valid_supplies, price, "SUPPLY")
    if ns and passes_ratio_check(ns, strongest_supply):
        if ns.bottom <= price <= ns.top:
            sl = ns.top + 1.0 * atr_m15
            risk = sl - price
            tp = price - 2.0 * risk
            if risk > 0:
                rr = (price - tp) / risk
                if rr >= min_rr:
                    return {
                        "signal": "SELL", "model": "AGGRESSIVE",
                        "zone_id": ns.id, "entry": price,
                        "sl": sl, "tp": tp,
                        "risk_pips": risk / PIP_SIZE,
                        "rr": rr, "reason": f"Aggressive SELL @ Supply #{ns.id}",
                    }

    return None


def try_normal_entry(
    *,
    price: float,
    valid_demands,
    valid_supplies,
    strongest_demand,
    strongest_supply,
    m5_rows_upto,
    atr_m5: float,
    atr_m15: float,
    min_rr: float = MIN_RR,
) -> Optional[dict]:
    """Normal: price in zone AND M5 confirmation."""

    nd = pick_nearest_valid(valid_demands, price, "DEMAND")
    if nd and passes_ratio_check(nd, strongest_demand):
        if nd.bottom <= price <= nd.top:
            if m5_confirm_bullish(m5_rows_upto, atr_m5):
                confirm_close = m5_rows_upto[-1]["close"]
                sl = min(m5_rows_upto[-1]["low"], nd.bottom) - 0.5 * atr_m5
                risk = confirm_close - sl
                tp = confirm_close + 2.0 * risk
                if risk > 0:
                    rr = (tp - confirm_close) / risk
                    if rr >= min_rr:
                        return {
                            "signal": "BUY", "model": "NORMAL",
                            "zone_id": nd.id, "entry": confirm_close,
                            "sl": sl, "tp": tp,
                            "risk_pips": risk / PIP_SIZE,
                            "rr": rr,
                            "reason": f"Normal BUY @ Demand #{nd.id} (M5 confirmed)",
                        }

    ns = pick_nearest_valid(valid_supplies, price, "SUPPLY")
    if ns and passes_ratio_check(ns, strongest_supply):
        if ns.bottom <= price <= ns.top:
            if m5_confirm_bearish(m5_rows_upto, atr_m5):
                confirm_close = m5_rows_upto[-1]["close"]
                sl = max(m5_rows_upto[-1]["high"], ns.top) + 0.5 * atr_m5
                risk = sl - confirm_close
                tp = confirm_close - 2.0 * risk
                if risk > 0:
                    rr = (confirm_close - tp) / risk
                    if rr >= min_rr:
                        return {
                            "signal": "SELL", "model": "NORMAL",
                            "zone_id": ns.id, "entry": confirm_close,
                            "sl": sl, "tp": tp,
                            "risk_pips": risk / PIP_SIZE,
                            "rr": rr,
                            "reason": f"Normal SELL @ Supply #{ns.id} (M5 confirmed)",
                        }

    return None
