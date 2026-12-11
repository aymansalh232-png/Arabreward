"""sd_zones.py - Supply & Demand Zone Detection Engine.

Implements: swings, BOS, displacement, FVG, zone building,
state machine, strength scoring (with level stacking), and
strongest/nearest selection with the 0.7 ratio rule.
"""
from __future__ import annotations

import csv
import gzip
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

PIP_SIZE = 0.0001
TIMEFRAME_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "H4": 14400}


@dataclass
class Swing:
    index: int
    epoch: int
    price: float
    kind: str
    label: Optional[str] = None


@dataclass
class BOSEvent:
    index: int
    epoch: int
    direction: str
    broken_level: float
    origin_swing_index: int


@dataclass
class FVG:
    index_start: int
    index_end: int
    epoch: int
    direction: str
    top: float
    bottom: float
    gap_size: float


@dataclass
class Zone:
    id: int
    zone_type: str
    timeframe: str
    top: float
    bottom: float
    created_at: int
    created_index: int
    displacement_strength: float
    has_fvg: bool
    has_bos: bool
    has_sweep: bool = False
    state_history: list = field(default_factory=list)
    cached_strength: float = 0.0


def _to_epoch(v) -> int:
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, datetime):
        m = v
    else:
        text = str(v).strip().replace("Z", "+00:00")
        m = datetime.fromisoformat(text)
    if m.tzinfo is None:
        m = m.replace(tzinfo=timezone.utc)
    return int(m.astimezone(timezone.utc).timestamp())


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_candles_csv(path, timeframe=None) -> list[dict]:
    fp = Path(path)
    if not fp.is_file():
        raise FileNotFoundError(f"File not found: {fp}")
    opener = gzip.open if fp.suffix == ".gz" else open
    rows = []
    with opener(fp, "rt", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for rec in reader:
            rows.append({
                "timestamp_utc": rec["timestamp_utc"].strip(),
                "open": float(rec["open"]),
                "high": float(rec["high"]),
                "low": float(rec["low"]),
                "close": float(rec["close"]),
            })
    return rows


def compute_atr(rows, period=14) -> list:
    n = len(rows)
    atr = [None] * n
    if n <= period:
        return atr
    trs = []
    for i in range(1, n):
        tr = max(rows[i]["high"] - rows[i]["low"],
                 abs(rows[i]["high"] - rows[i - 1]["close"]),
                 abs(rows[i]["low"] - rows[i - 1]["close"]))
        trs.append(tr)
    atr[period] = sum(trs[:period]) / period
    for i in range(period + 1, n):
        atr[i] = (atr[i - 1] * (period - 1) + trs[i - 1]) / period
    return atr


def find_swings(rows, left=3, right=3, tf_seconds=60) -> list[Swing]:
    swings = []
    n = len(rows)
    for i in range(left, n - right):
        is_high = all(rows[i]["high"] > rows[i - k]["high"] for k in range(1, left + 1)) and \
                  all(rows[i]["high"] > rows[i + k]["high"] for k in range(1, right + 1))
        is_low = all(rows[i]["low"] < rows[i - k]["low"] for k in range(1, left + 1)) and \
                 all(rows[i]["low"] < rows[i + k]["low"] for k in range(1, right + 1))
        if not (is_high or is_low):
            continue
        confirm_epoch = _to_epoch(rows[i + right]["timestamp_utc"]) + tf_seconds
        if is_high:
            swings.append(Swing(i, confirm_epoch, rows[i]["high"], "HIGH"))
        if is_low:
            swings.append(Swing(i, confirm_epoch, rows[i]["low"], "LOW"))
    return swings


def classify_swings(swings: list[Swing]) -> None:
    last_high = None
    last_low = None
    for s in swings:
        if s.kind == "HIGH":
            if last_high is not None:
                s.label = "HH" if s.price > last_high.price else "LH"
            last_high = s
        else:
            if last_low is not None:
                s.label = "HL" if s.price > last_low.price else "LL"
            last_low = s


def detect_bos(rows, swings, tf_seconds) -> list[BOSEvent]:
    bos = []
    n = len(rows)
    swings_sorted = sorted(swings, key=lambda s: s.index + 3)
    si = 0
    active_highs = []
    active_lows = []
    for t in range(n):
        while si < len(swings_sorted) and swings_sorted[si].index + 3 < t:
            s = swings_sorted[si]
            (active_highs if s.kind == "HIGH" else active_lows).append(s)
            si += 1
        if not active_highs or not active_lows:
            continue
        lh = active_highs[-1]
        ll = active_lows[-1]
        close_t = rows[t]["close"]
        ep = _to_epoch(rows[t]["timestamp_utc"]) + tf_seconds
        if close_t > lh.price:
            bos.append(BOSEvent(t, ep, "BULL", lh.price, lh.index))
        elif close_t < ll.price:
            bos.append(BOSEvent(t, ep, "BEAR", ll.price, ll.index))
    return bos


def detect_displacement(rows, atr, body_min=0.60, atr_min=1.5) -> list[dict]:
    out = []
    for i, row in enumerate(rows):
        if atr[i] is None:
            continue
        body = abs(row["close"] - row["open"])
        rng = row["high"] - row["low"]
        if rng <= 0:
            continue
        if body / rng >= body_min and rng >= atr_min * atr[i]:
            out.append({
                "index": i,
                "direction": "BULL" if row["close"] > row["open"] else "BEAR",
                "strength": rng / atr[i],
            })
    return out


def detect_fvg(rows, atr, min_ratio=0.30, tf_seconds=900) -> list[FVG]:
    out = []
    for i in range(2, len(rows)):
        a, b, c = rows[i - 2], rows[i - 1], rows[i]
        if atr[i - 1] is None:
            continue
        if c["low"] > a["high"]:
            gap = c["low"] - a["high"]
            if gap >= min_ratio * atr[i - 1]:
                out.append(FVG(i - 2, i, _to_epoch(c["timestamp_utc"]) + tf_seconds,
                               "BULL", c["low"], a["high"], gap))
        elif c["high"] < a["low"]:
            gap = a["low"] - c["high"]
            if gap >= min_ratio * atr[i - 1]:
                out.append(FVG(i - 2, i, _to_epoch(c["timestamp_utc"]) + tf_seconds,
                               "BEAR", a["low"], c["high"], gap))
    return out


def build_zones(rows, atr, bos_events, fvgs, displacement, tf_name, tf_seconds, bos_max_bars=10):
    zones = []
    zone_id = 0
    disp_indices = {d["index"] for d in displacement}
    bos_sorted = sorted(bos_events, key=lambda b: b.index)
    for disp in displacement:
        di = disp["index"]
        ddir = disp["direction"]
        bases = []
        j = di - 1
        while j >= 0 and j > di - 5 and j not in disp_indices:
            bases.append(j)
            j -= 1
        if bases:
            z_bottom = min(rows[b]["low"] for b in bases)
            z_top = max(rows[b]["high"] for b in bases)
        else:
            z_bottom = rows[di]["low"]
            z_top = rows[di]["open"]
        matching_bos = None
        req_dir = "BULL" if ddir == "BULL" else "BEAR"
        for b in bos_sorted:
            if di < b.index <= di + bos_max_bars and b.direction == req_dir:
                matching_bos = b
                break
        if matching_bos is None:
            continue
        matching_fvg = None
        for f in fvgs:
            if f.direction == req_dir and di - 1 <= f.index_start <= di + 1:
                matching_fvg = f
                break
        zone_type = "DEMAND" if ddir == "BULL" else "SUPPLY"
        zones.append(Zone(
            id=zone_id,
            zone_type=zone_type,
            timeframe=tf_name,
            top=z_top,
            bottom=z_bottom,
            created_at=_to_epoch(rows[matching_bos.index]["timestamp_utc"]) + tf_seconds,
            created_index=matching_bos.index,
            displacement_strength=disp["strength"],
            has_fvg=matching_fvg is not None,
            has_bos=True,
        ))
        zone_id += 1
    return zones


def simulate_zone_states(zone: Zone, rows, atr, tf_seconds) -> None:
    history = [(zone.created_at, "FRESH")]
    state = "FRESH"
    for i in range(zone.created_index + 1, len(rows)):
        row = rows[i]
        a = atr[i]
        if a is None or a <= 0:
            continue
        ep = _to_epoch(row["timestamp_utc"]) + tf_seconds
        new = state
        if zone.zone_type == "DEMAND":
            if row["close"] < zone.bottom - 0.5 * a:
                new = "INVALIDATED"
            elif row["close"] < zone.bottom - 0.2 * a:
                new = "MITIGATED"
            elif zone.bottom <= row["close"] <= zone.top:
                if state == "FRESH":
                    new = "PARTIALLY_MITIGATED"
            elif row["low"] <= zone.top and row["high"] >= zone.bottom:
                if state == "FRESH":
                    new = "TOUCHED"
        else:
            if row["close"] > zone.top + 0.5 * a:
                new = "INVALIDATED"
            elif row["close"] > zone.top + 0.2 * a:
                new = "MITIGATED"
            elif zone.bottom <= row["close"] <= zone.top:
                if state == "FRESH":
                    new = "PARTIALLY_MITIGATED"
            elif row["high"] >= zone.bottom and row["low"] <= zone.top:
                if state == "FRESH":
                    new = "TOUCHED"
        if new != state:
            history.append((ep, new))
            state = new
            if state == "INVALIDATED":
                break
    zone.state_history = history


def get_state_at(zone: Zone, epoch: int) -> str:
    h = zone.state_history
    if not h:
        return "FRESH"
    lo, hi = 0, len(h) - 1
    res = h[0][1]
    while lo <= hi:
        mid = (lo + hi) // 2
        if h[mid][0] <= epoch:
            res = h[mid][1]
            lo = mid + 1
        else:
            hi = mid - 1
    return res


def compute_strength(zone: Zone, epoch: int, tf_seconds: int) -> float:
    s = 0.0
    if get_state_at(zone, epoch) == "FRESH":
        s += 3
    if zone.timeframe == "H4":
        s += 2
    elif zone.timeframe == "H1":
        s += 1
    d = zone.displacement_strength
    if d >= 3.0:
        s += 3
    elif d >= 2.0:
        s += 2
    elif d >= 1.5:
        s += 1
    if zone.has_bos:
        s += 2
    if zone.has_fvg:
        s += 2
    if zone.has_sweep:
        s += 1
    if (epoch - zone.created_at) < 50 * tf_seconds:
        s += 1
    return s


_rank_cache: dict = {}


def rank_and_select(all_zones, epoch, tf_seconds=900, min_ratio=0.70):
    cache_key = (epoch // tf_seconds) * tf_seconds
    if cache_key in _rank_cache:
        return _rank_cache[cache_key]
    valid_d = []
    valid_s = []
    for z in all_zones:
        st = get_state_at(z, cache_key)
        if st in ("INVALIDATED", "MITIGATED"):
            continue
        z.cached_strength = compute_strength(z, cache_key, tf_seconds)
        if st == "FRESH":
            (valid_d if z.zone_type == "DEMAND" else valid_s).append(z)
    all_valid = valid_d + valid_s
    for z in all_valid:
        overlaps = 0
        for other in all_valid:
            if other.id != z.id and other.bottom <= z.top and other.top >= z.bottom:
                overlaps += 1
        z.cached_strength += min(overlaps, 3)
    sd = max(valid_d, key=lambda z: z.cached_strength) if valid_d else None
    ss = max(valid_s, key=lambda z: z.cached_strength) if valid_s else None
    result = {
        "valid_demands": valid_d,
        "valid_supplies": valid_s,
        "strongest_demand": sd,
        "strongest_supply": ss,
        "min_ratio": min_ratio,
    }
    _rank_cache[cache_key] = result
    return result


def prepare_m15_zones(m15_path: Path) -> list[Zone]:
    """One-call helper: load M15 and build all zones with states."""
    rows = load_candles_csv(m15_path, "M15")
    atr = compute_atr(rows, 14)
    swings = find_swings(rows, 3, 3, 900)
    classify_swings(swings)
    bos = detect_bos(rows, swings, 900)
    disp = detect_displacement(rows, atr)
    fvgs = detect_fvg(rows, atr, tf_seconds=900)
    zones = build_zones(rows, atr, bos, fvgs, disp, "M15", 900)
    for z in zones:
        simulate_zone_states(z, rows, atr, 900)
    return zones
