"""Deterministic risk guardrails, Quarter-Kelly sizing, slippage simulation, and position-diff tracking."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RiskConfig:
    """Deterministic risk guardrails enforced before any copy-trade order is built or executed."""

    max_usd_per_trade: float = 25.0
    max_total_exposure_usd: float = 100.0
    max_slippage_bps: int = 150
    min_whale_pnl_usd: float = 10_000.0
    min_price: float = 0.02
    max_price: float = 0.98
    min_order_shares: float = 5.0
    kelly_fraction: float = 0.25
    default_edge_bps: float = 250.0
    min_delta_shares: float = 1.0
    min_delta_usd: float = 5.0


@dataclass(frozen=True)
class PositionChange:
    """Detected new or increased whale position that qualifies for mirror evaluation."""

    event_type: str  # "NEW_OPEN" | "SIZE_INCREASE"
    token_id: str
    outcome: str
    title: str
    slug: str
    prev_size: float
    new_size: float
    delta_shares: float
    cur_price: float
    avg_price: float
    delta_usd: float
    current_value_usd: float


@dataclass(frozen=True)
class RiskDecision:
    """Outcome of deterministic risk & sizing evaluation for a copy-trade candidate."""

    approved: bool
    reasons: list[str] = field(default_factory=list)
    recommended_usd: float = 0.0
    recommended_shares: float = 0.0
    limit_price: float = 0.0
    slippage_bps: float = 0.0


def quarter_kelly_usd(
    *,
    bankroll_usd: float,
    market_price: float,
    win_prob: float | None = None,
    edge_bps: float = 250.0,
    kelly_fraction: float = 0.25,
    max_usd_per_trade: float = 25.0,
) -> float:
    """Compute binary-market fractional Kelly stake (default Quarter-Kelly = 0.25x).

    For a binary share priced at `p` paying `$1` on win, full Kelly fraction is:
        f* = (win_prob - p) / (1 - p)
    When `win_prob` is omitted, a conservative implied win probability `p + edge_bps/10000`
    is used. Output is clamped to `[0.0, max_usd_per_trade]`.
    """
    bankroll = float(bankroll_usd)
    price = float(market_price)
    if bankroll <= 0.0 or not (0.0 < price < 1.0):
        return 0.0

    p_win = float(win_prob) if win_prob is not None else min(0.995, price + float(edge_bps) / 10_000.0)
    if p_win <= price:
        return 0.0

    full_kelly = (p_win - price) / (1.0 - price)
    frac = max(0.0, min(1.0, float(kelly_fraction)))
    raw_usd = bankroll * full_kelly * frac
    return round(max(0.0, min(raw_usd, float(max_usd_per_trade), bankroll)), 2)


def simulate_orderbook_slippage_bps(
    levels: list[dict[str, Any]],
    size_usd: float,
    reference_price: float,
    side: str = "BUY",
) -> tuple[float, float, bool]:
    """Walk CLOB orderbook levels and return (vwap_price, slippage_bps, fully_filled)."""
    ref = float(reference_price)
    target_usd = float(size_usd)
    if target_usd <= 0.0 or ref <= 0.0 or not levels:
        return (ref, 0.0, False)

    remaining_usd = target_usd
    total_shares = 0.0
    spent_usd = 0.0

    for lvl in levels:
        px = float(lvl.get("price") or 0.0)
        sz = float(lvl.get("size") or 0.0)
        if px <= 0.0 or sz <= 0.0:
            continue
        level_usd = px * sz
        take_usd = min(remaining_usd, level_usd)
        take_shares = take_usd / px
        spent_usd += take_usd
        total_shares += take_shares
        remaining_usd -= take_usd
        if remaining_usd <= 1e-9:
            break

    if total_shares <= 0.0:
        return (ref, 10_000.0, False)

    vwap = spent_usd / total_shares
    upper_side = "SELL" if str(side).upper() == "SELL" else "BUY"
    if upper_side == "BUY":
        slip_bps = max(0.0, ((vwap - ref) / ref) * 10_000.0)
    else:
        slip_bps = max(0.0, ((ref - vwap) / ref) * 10_000.0)
    return (round(vwap, 6), round(slip_bps, 2), remaining_usd <= 1e-6)


class PositionDiffTracker:
    """Stateful tracker detecting newly opened or increased whale positions without duplicates."""

    def __init__(self, min_delta_shares: float = 1.0, min_delta_usd: float = 5.0) -> None:
        self.min_delta_shares = float(min_delta_shares)
        self.min_delta_usd = float(min_delta_usd)
        self._known: dict[tuple[str, str], float] = {}
        self._seeded = False

    @property
    def seeded(self) -> bool:
        return self._seeded

    @staticmethod
    def _position_key(pos: dict[str, Any]) -> tuple[str, str] | None:
        token_id = str(pos.get("tokenId") or pos.get("asset") or pos.get("assetId") or "").strip()
        if not token_id:
            return None
        outcome = str(pos.get("outcome") or "Yes").strip()
        return (token_id, outcome)

    def seed(self, positions: list[dict[str, Any]]) -> int:
        """Record current positions as baseline without firing trade events."""
        self._known.clear()
        for pos in positions:
            key = self._position_key(pos)
            if key is None:
                continue
            size = max(0.0, float(pos.get("size") or 0.0))
            if size > 0.0:
                self._known[key] = size
        self._seeded = True
        return len(self._known)

    def update(self, positions: list[dict[str, Any]]) -> list[PositionChange]:
        """Compare incoming whale snapshot against last seen state and emit new/increased positions."""
        events: list[PositionChange] = []
        seen_keys: set[tuple[str, str]] = set()

        for pos in positions:
            key = self._position_key(pos)
            if key is None:
                continue
            seen_keys.add(key)
            new_size = max(0.0, float(pos.get("size") or 0.0))
            prev_size = self._known.get(key, 0.0)
            delta_shares = new_size - prev_size

            cur_price = float(
                (pos.get("quickTrade") or {}).get("suggestedPrice")
                or pos.get("curPrice")
                or pos.get("avgPrice")
                or 0.0
            )
            avg_price = float(pos.get("avgPrice") or cur_price or 0.0)
            current_value_usd = float(pos.get("currentValueUsd") or (new_size * cur_price))
            delta_usd = max(0.0, delta_shares * (cur_price if cur_price > 0 else avg_price))

            if delta_shares >= self.min_delta_shares and delta_usd >= self.min_delta_usd:
                event_type = "NEW_OPEN" if prev_size <= 0.0 else "SIZE_INCREASE"
                events.append(
                    PositionChange(
                        event_type=event_type,
                        token_id=key[0],
                        outcome=key[1],
                        title=str(pos.get("title") or pos.get("slug") or "Polymarket Market"),
                        slug=str(pos.get("slug") or ""),
                        prev_size=round(prev_size, 4),
                        new_size=round(new_size, 4),
                        delta_shares=round(delta_shares, 4),
                        cur_price=round(cur_price, 4),
                        avg_price=round(avg_price, 4),
                        delta_usd=round(delta_usd, 2),
                        current_value_usd=round(current_value_usd, 2),
                    )
                )
                self._known[key] = new_size
            elif new_size < prev_size:
                # Track reductions so a later re-entry is detected cleanly.
                if new_size <= 0.0:
                    self._known.pop(key, None)
                else:
                    self._known[key] = new_size
            elif key not in self._known and new_size > 0.0:
                # Record tiny sub-threshold positions so we track future increases accurately.
                self._known[key] = new_size

        # Clean up closed positions absent from the latest snapshot.
        for stale_key in list(self._known.keys()):
            if stale_key not in seen_keys:
                self._known.pop(stale_key, None)

        self._seeded = True
        return events


def evaluate_copy_trade(
    *,
    change: PositionChange,
    config: RiskConfig,
    current_exposure_usd: float,
    bankroll_usd: float,
    whale_pnl_usd: float | None = None,
    slippage_bps: float = 0.0,
    win_prob: float | None = None,
    min_order_shares: float | None = None,
) -> RiskDecision:
    """Evaluate a detected whale position change against all deterministic risk guardrails."""
    reasons: list[str] = []
    px = float(change.cur_price)

    if whale_pnl_usd is not None and float(whale_pnl_usd) < config.min_whale_pnl_usd:
        reasons.append(
            f"whale_pnl_below_min (${whale_pnl_usd:,.2f} < ${config.min_whale_pnl_usd:,.2f})"
        )

    if not (config.min_price <= px <= config.max_price):
        reasons.append(
            f"price_out_of_bounds ({px:.4f} not in [{config.min_price:.2f}, {config.max_price:.2f}])"
        )

    if float(slippage_bps) > float(config.max_slippage_bps):
        reasons.append(f"slippage_exceeds_max ({slippage_bps:.1f} bps > {config.max_slippage_bps} bps)")

    remaining_exposure = max(0.0, float(config.max_total_exposure_usd) - float(current_exposure_usd))
    if remaining_exposure <= 0.0:
        reasons.append(
            f"total_exposure_cap_reached (${current_exposure_usd:.2f} / ${config.max_total_exposure_usd:.2f})"
        )

    kelly_usd = quarter_kelly_usd(
        bankroll_usd=bankroll_usd,
        market_price=px if 0.0 < px < 1.0 else 0.5,
        win_prob=win_prob,
        edge_bps=config.default_edge_bps,
        kelly_fraction=config.kelly_fraction,
        max_usd_per_trade=config.max_usd_per_trade,
    )
    target_usd = round(min(kelly_usd, config.max_usd_per_trade, remaining_exposure), 2)

    effective_min_shares = float(min_order_shares if min_order_shares is not None else config.min_order_shares)
    shares = round(target_usd / px, 2) if px > 0 else 0.0

    if target_usd <= 0.0:
        reasons.append("recommended_size_zero")
    elif shares < effective_min_shares:
        # Allow bumping up to exact minimum shares only if within both per-trade and exposure caps.
        min_usd_needed = round(effective_min_shares * px + 0.01, 2)
        if min_usd_needed <= min(config.max_usd_per_trade, remaining_exposure, bankroll_usd):
            target_usd = min_usd_needed
            shares = round(target_usd / px, 2)
        else:
            reasons.append(
                f"below_min_order_shares ({shares:.2f} < {effective_min_shares:.2f} shares)"
            )

    if reasons:
        return RiskDecision(
            approved=False,
            reasons=reasons,
            recommended_usd=0.0,
            recommended_shares=0.0,
            limit_price=round(px, 4),
            slippage_bps=round(float(slippage_bps), 2),
        )

    return RiskDecision(
        approved=True,
        reasons=[],
        recommended_usd=target_usd,
        recommended_shares=shares,
        limit_price=round(px, 4),
        slippage_bps=round(float(slippage_bps), 2),
    )
