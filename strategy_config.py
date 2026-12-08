"""Strategy configuration for AYMAN EURUSD V1.

This file is deliberately separate from config.py, which belongs to the
existing cTrader historical-data downloader. Do not change that file.
"""

from __future__ import annotations

# Market and historical data
SYMBOL = "EURUSD"
TIMEFRAMES = ("M1", "M5", "M15", "H1", "H4")

# Trading style
STRATEGY_NAME = "AYMAN EURUSD V1"
TRADING_STYLE = "medium_scalping"
TARGET_TRADES_PER_DAY = 2          # A soft target, never a forced trade quota.
MAX_HOLDING_MINUTES = 30           # Time-based review/exit limit for V1.

# Position sizing and hard risk limits
MIN_LOT_SIZE = 0.01
MAX_LOSS_USD_PER_TRADE = 5.00      # Hard ceiling, including estimated costs.
STOP_LOSS_MODE = "structural_invalidation"
# The stop is placed beyond the price level that invalidates the trade idea.
# If the technically valid stop risks more than the hard USD ceiling, reject
# the trade; never move the stop closer just to force the trade through.

# Profit target
TAKE_PROFIT_MODE = "market_structure_liquidity"
MIN_NET_REWARD_RISK = 1.50         # Minimum after estimated trading costs.
PREFERRED_NET_REWARD_RISK = 2.00   # Preferred when a realistic target allows it.

# Multi-timeframe responsibilities
TIMEFRAME_ROLES = {
    "H4": "overall_market_context",
    "H1": "market_structure_and_direction",
    "M15": "setup_and_opportunity_zone",
    "M5": "entry_confirmation",
    "M1": "entry_timing_and_execution_check",
}

# Backtest safety
USE_CLOSED_CANDLES_ONLY = True
FORBID_LOOKAHEAD = True
REQUIRE_TRADING_COST_MODEL = True
# The historical OHLC files do not contain historical bid/ask spread,
# commissions, or slippage. Backtests must not silently assume zero costs.
