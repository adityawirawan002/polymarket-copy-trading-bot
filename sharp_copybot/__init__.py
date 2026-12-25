"""Sharp Polymarket Copy-Trading & Whale Mirror Bot (stdlib-only core)."""

from .client import (
    DEFAULT_BASE_URL,
    EIP712_CLOB_V2_TYPES,
    SharpAPIError,
    SharpClient,
    build_clob_v2_order_payload,
    compute_clob_v2_amounts,
    sign_typed_data_local,
)
from .risk import (
    PositionChange,
    PositionDiffTracker,
    RiskConfig,
    RiskDecision,
    evaluate_copy_trade,
    quarter_kelly_usd,
    simulate_orderbook_slippage_bps,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "DEFAULT_BASE_URL",
    "EIP712_CLOB_V2_TYPES",
    "SharpAPIError",
    "SharpClient",
    "build_clob_v2_order_payload",
    "compute_clob_v2_amounts",
    "sign_typed_data_local",
    "PositionChange",
    "PositionDiffTracker",
    "RiskConfig",
    "RiskDecision",
    "evaluate_copy_trade",
    "quarter_kelly_usd",
    "simulate_orderbook_slippage_bps",
]
