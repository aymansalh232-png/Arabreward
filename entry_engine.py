"""Multi-timeframe entry scoring for AYMAN EURUSD V1.

This module evaluates already-closed candle rows. It does not fetch data,
calculate indicators, size positions, or place orders.

Expected row fields are produced by:
  * indicators.calculate_indicators()
  * market_structure.analyze_market_structure()
  * ict_analysis.analyze_ict()

Run market-structure analysis before ICT analysis so ICT can identify order blocks
from confirmed BOS/CHOCH events. Pass only completed candles to this module.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Tuple


DEFAULT_MIN_SCORE = 7
MAX_SCORE = 10


def _last_row(rows: Iterable[Dict[str, Any]], timeframe: str) -> Dict[str, Any]:
    if rows is None:
        raise ValueError(f"{timeframe} rows are required")
    try:
        row = rows[-1]  # Lists/tuples are the expected input.
    except (TypeError, KeyError, IndexError):
        materialized = list(rows)
        if not materialized:
            raise ValueError(f"{timeframe} has no closed candles")
        row = materialized[-1]
    if not isinstance(row, dict):
        raise ValueError(f"{timeframe} last row must be a dictionary")
    if row.get("complete") is False or row.get("is_closed") is False:
        raise ValueError(f"{timeframe} last candle is not closed")
    return row


def _number(row: Dict[str, Any], key: str) -> Optional[float]:
    value = row.get(key)
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _trend(row: Dict[str, Any]) -> Optional[str]:
    value = row.get("market_trend")
    if value is None:
        return None
    text = str(value).strip().upper()
    if text in {"BULL", "BULLISH", "UP", "UPTREND", "BULL_TREND"}:
        return "BULL"
    if text in {"BEAR", "BEARISH", "DOWN", "DOWNTREND", "BEAR_TREND"}:
        return "BEAR"
    if text in {"RANGE", "SIDEWAYS", "NEUTRAL"}:
        return "RANGE"
    return None


def _event_direction(row: Dict[str, Any]) -> Optional[str]:
    event = str(row.get("structure_event") or "").upper()
    if event in {"BOS_BULL", "CHOCH_BULL"}:
        return "BUY"
    if event in {"BOS_BEAR", "CHOCH_BEAR"}:
        return "SELL"
    return None


def _sweep_direction(row: Dict[str, Any]) -> Optional[str]:
    # A low sweep that closes back above the swept level is bullish;
    # a high sweep that closes back below it is bearish.
    sweep = str(row.get("liquidity_sweep") or "").upper()
    if sweep == "SWEEP_LOW":
        return "BUY"
    if sweep == "SWEEP_HIGH":
        return "SELL"
    return None


def _fvg_direction(row: Dict[str, Any]) -> Optional[str]:
    value = str(row.get("fvg_type") or "").upper()
    if value in {"BULLISH", "BULL", "BULL_FVG"}:
        return "BUY"
    if value in {"BEARISH", "BEAR", "BEAR_FVG"}:
        return "SELL"
    return None


def _ob_direction(row: Dict[str, Any]) -> Optional[str]:
    value = str(row.get("ob_type") or "").upper()
    if value in {"BULLISH", "BULL", "BULL_OB"}:
        return "BUY"
    if value in {"BEARISH", "BEAR", "BEAR_OB"}:
        return "SELL"
    return None


def _candle_momentum(row: Dict[str, Any]) -> Optional[str]:
    open_price = _number(row, "open")
    close_price = _number(row, "close")
    if open_price is None or close_price is None:
        return None
    if close_price > open_price:
        return "BUY"
    if close_price < open_price:
        return "SELL"
    return None


def _ema_momentum(row: Dict[str, Any]) -> Optional[str]:
    close_price = _number(row, "close")
    ema_fast = _number(row, "ema_50")
    ema_slow = _number(row, "ema_200")
    if close_price is None or ema_fast is None or ema_slow is None:
        return None
    if close_price > ema_fast > ema_slow:
        return "BUY"
    if close_price < ema_fast < ema_slow:
        return "SELL"
    return None


def evaluate_entry(
    *,
    m1_rows,
    m5_rows,
    m15_rows,
    h1_rows,
    h4_rows,
    min_score: int = DEFAULT_MIN_SCORE,
    max_entry_distance_atr: float = 0.50,
) -> Dict[str, Any]:
    """Return BUY, SELL, or WAIT using a configurable 10-point score.

    Score allocation (maximum 10):
      1. H4 and H1 trend alignment: 2 points
      2. H1 market-structure direction: 2 points
      3. M15 liquidity sweep: 2 points
      4. M15 FVG and/or order block: 1 point
      5. M5 confirmation: 1 point
      6. M1 timing/momentum: 1 point
      7. M15 EMA momentum: 1 point

    This is a first testable ruleset, not a claim of profitability. The score
    threshold and weights must be evaluated using chronological backtests.
    """

    if not isinstance(min_score, int) or not 1 <= min_score <= MAX_SCORE:
        raise ValueError(f"min_score must be an integer from 1 to {MAX_SCORE}")
    if max_entry_distance_atr < 0:
        raise ValueError("max_entry_distance_atr cannot be negative")

    rows = {
        "M1": _last_row(m1_rows, "M1"),
        "M5": _last_row(m5_rows, "M5"),
        "M15": _last_row(m15_rows, "M15"),
        "H1": _last_row(h1_rows, "H1"),
        "H4": _last_row(h4_rows, "H4"),
    }
    m1, m5, m15, h1, h4 = (
        rows["M1"], rows["M5"], rows["M15"], rows["H1"], rows["H4"]
    )

    scores = {"BUY": 0, "SELL": 0}
    reasons = {"BUY": [], "SELL": []}
    evidence = {}

    def award(points: int, direction: Optional[str], label: str) -> None:
        if direction in scores:
            scores[direction] += points
            reasons[direction].append(f"+{points}: {label}")
            evidence[label] = direction

    # 1) Higher-timeframe trend agreement.
    h4_trend, h1_trend = _trend(h4), _trend(h1)
    if h4_trend == h1_trend == "BULL":
        award(2, "BUY", "H4/H1 bullish trend alignment")
    elif h4_trend == h1_trend == "BEAR":
        award(2, "SELL", "H4/H1 bearish trend alignment")

    # 2) H1 confirmed structure event, with trend as a fallback only if
    # no event is present. The event is the stronger and preferred evidence.
    h1_structure = _event_direction(h1)
    if h1_structure:
        award(2, h1_structure, f"H1 {h1.get('structure_event')}")
    elif h1_trend in {"BULL", "BEAR"}:
        award(1, "BUY" if h1_trend == "BULL" else "SELL",
              "H1 trend only (no fresh structure break)")

    # 3) M15 liquidity sweep.
    award(2, _sweep_direction(m15), f"M15 {m15.get('liquidity_sweep')}")

    # 4) M15 imbalance / order-block context. One point total, not one each.
    fvg_dir = _fvg_direction(m15)
    ob_dir = _ob_direction(m15)
    context_dir = fvg_dir if fvg_dir == ob_dir else (fvg_dir or ob_dir)
    if context_dir:
        award(1, context_dir, "M15 FVG/order-block context")

    # 5) M5 confirmation: structure event preferred, then candle/EMA agreement.
    m5_dir = _event_direction(m5)
    if m5_dir is None:
        candle_dir = _candle_momentum(m5)
        ema_dir = _ema_momentum(m5)
        if candle_dir == ema_dir:
            m5_dir = candle_dir
    award(1, m5_dir, "M5 confirmation")

    # 6) M1 timing: closed candle direction and EMA alignment must agree.
    m1_candle = _candle_momentum(m1)
    m1_ema = _ema_momentum(m1)
    if m1_candle and m1_candle == m1_ema:
        award(1, m1_candle, "M1 timing confirmation")

    # 7) M15 momentum filter.
    award(1, _ema_momentum(m15), "M15 EMA momentum")

    buy_score, sell_score = scores["BUY"], scores["SELL"]
    if buy_score >= min_score and buy_score > sell_score:
        signal = "BUY"
    elif sell_score >= min_score and sell_score > buy_score:
        signal = "SELL"
    else:
        signal = "WAIT"

    entry_price = _number(m1, "close")
    atr = _number(m1, "atr_14")
    entry_distance_check = "NOT_CHECKED"
    if signal in {"BUY", "SELL"}:
        if entry_price is None:
            signal = "WAIT"
            entry_distance_check = "FAILED_MISSING_M1_CLOSE"
        elif atr is None or atr <= 0:
            signal = "WAIT"
            entry_distance_check = "FAILED_MISSING_M1_ATR"
        else:
            # Current M1 close is the proposed entry reference. The distance
            # guard is included for integrations that pass a separate planned
            # entry in a future version; no chase is performed here.
            entry_distance_check = "CURRENT_CLOSED_M1_PRICE"
    else:
        entry_distance_check = "NO_SIGNAL"

    return {
        "signal": signal,
        "buy_score": buy_score,
        "sell_score": sell_score,
        "min_score": min_score,
        "max_score": MAX_SCORE,
        "entry_reference_price": entry_price if signal in {"BUY", "SELL"} else None,
        "entry_time": m1.get("time", m1.get("timestamp")) if signal in {"BUY", "SELL"} else None,
        "entry_distance_check": entry_distance_check,
        "reasons": reasons[signal] if signal in reasons else [],
        "buy_reasons": reasons["BUY"],
        "sell_reasons": reasons["SELL"],
        "evidence": evidence,
        "timeframes_used": ["H4", "H1", "M15", "M5", "M1"],
        "execution_ready": False,
        "note": (
            "Signal evaluation only. Risk checks, broker costs, spread, "
            "position sizing, and backtest validation are still required."
        ),
    }


def run_smoke_tests() -> None:
    def row(open_, close, trend=None, event=None, sweep=None,
            fvg=None, ob=None, ema_dir=None):
        data = {
            "open": open_,
            "high": max(open_, close) + 0.0002,
            "low": min(open_, close) - 0.0002,
            "close": close,
            "ema_50": 1.1002 if ema_dir == "BUY" else 1.0998,
            "ema_200": 1.1000,
            "atr_14": 0.0005,
            "market_trend": trend,
            "structure_event": event,
            "liquidity_sweep": sweep,
            "fvg_type": fvg,
            "ob_type": ob,
            "time": "2026-01-01T00:00:00Z",
        }
        return data

    bullish = {
        "m1_rows": [row(1.1000, 1.1004, ema_dir="BUY")],
        "m5_rows": [row(1.1000, 1.1004, event="BOS_BULL")],
        "m15_rows": [row(1.1000, 1.1004, trend="BULL",
                         sweep="SWEEP_LOW", fvg="BULLISH",
                         ema_dir="BUY")],
        "h1_rows": [row(1.1000, 1.1004, trend="BULL",
                        event="BOS_BULL")],
        "h4_rows": [row(1.1000, 1.1004, trend="BULL")],
    }
    result = evaluate_entry(**bullish)
    assert result["signal"] == "BUY", result
    assert result["buy_score"] >= 7, result
    assert result["execution_ready"] is False

    bearish = {
        "m1_rows": [row(1.1004, 1.1000, ema_dir="SELL")],
        "m5_rows": [row(1.1004, 1.1000, event="BOS_BEAR")],
        "m15_rows": [row(1.1004, 1.1000, trend="BEAR",
                         sweep="SWEEP_HIGH", fvg="BEARISH",
                         ema_dir="SELL")],
        "h1_rows": [row(1.1004, 1.1000, trend="BEAR",
                        event="BOS_BEAR")],
        "h4_rows": [row(1.1004, 1.1000, trend="BEAR")],
    }
    result = evaluate_entry(**bearish)
    assert result["signal"] == "SELL", result

    neutral = {key: [row(1.1000, 1.1000)] for key in bullish}
    result = evaluate_entry(**neutral)
    assert result["signal"] == "WAIT", result

    try:
        evaluate_entry(**bullish, min_score=11)
    except ValueError:
        pass
    else:
        raise AssertionError("min_score validation failed")


if __name__ == "__main__":
    run_smoke_tests()
    print("entry_engine.py smoke tests: PASSED")
