"""Command-line interface for Sharp Polymarket Copy-Trading & Whale Mirror Bot."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any, Sequence

from .client import (
    DEFAULT_BASE_URL,
    SharpAPIError,
    SharpClient,
    build_clob_v2_order_payload,
    sign_typed_data_local,
)
from .risk import (
    PositionDiffTracker,
    RiskConfig,
    evaluate_copy_trade,
    simulate_orderbook_slippage_bps,
)


def _fmt_usd(value: Any) -> str:
    try:
        num = float(value or 0.0)
    except (TypeError, ValueError):
        num = 0.0
    return f"${num:,.2f}"


def _fmt_signed_usd(value: Any) -> str:
    try:
        num = float(value or 0.0)
    except (TypeError, ValueError):
        num = 0.0
    sign = "+" if num >= 0 else "-"
    return f"{sign}${abs(num):,.2f}"


def _cmd_whales(args: argparse.Namespace, client: SharpClient) -> int:
    data = client.get_whales(limit=args.limit, time_period=args.period, sort_by=args.sort)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    whales = (data.get("whales") or [])[: args.limit]
    print(
        f"SHARP POLYMARKET WHALE LEADERBOARD · period={data.get('timePeriod', args.period)} "
        f"· sort={data.get('sortBy', args.sort)} · count={len(whales)}"
    )
    if not whales:
        print("No whales returned.")
        return 0

    for w in whales:
        name = w.get("name") or w.get("shortAddress") or w.get("address")
        print(
            f"  #{w.get('rank', '-'):>2}  {name:<22}  PnL={_fmt_signed_usd(w.get('pnlUsd')):<14} "
            f"Vol={_fmt_usd(w.get('volumeUsd')):<15} {w.get('address')}"
        )
    print(f"\nMirror any whale: sharp-copybot watch --wallet <0x...> --budget 50 --dry-run")
    print(f"Web / TMA: {client.base_url}/?tab=copy")
    return 0


def _cmd_mirror(args: argparse.Namespace, client: SharpClient) -> int:
    data = client.get_wallet_mirror(args.wallet, limit=args.limit)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    summary = data.get("summary") or {}
    positions = data.get("positions") or []
    print(
        f"WHALE MIRROR · {data.get('name') or data.get('shortAddress') or args.wallet} "
        f"({data.get('address', args.wallet)})"
    )
    print(
        f"  Open Positions: {summary.get('openPositions', len(positions))} · "
        f"Open Value: {_fmt_usd(summary.get('totalValueUsd'))} · "
        f"Unrealized PnL: {_fmt_signed_usd(summary.get('totalUnrealizedPnlUsd'))}"
    )
    if not positions:
        print("  No active open positions right now.")
        return 0

    for p in positions:
        title = str(p.get("title") or p.get("slug") or "Polymarket Market")[:62]
        outcome = str(p.get("outcome") or "Yes")
        cur_px = float(p.get("curPrice") or 0.0)
        val = float(p.get("currentValueUsd") or 0.0)
        tid = str(p.get("tokenId") or "")
        print(f"  - [{outcome}] {title}")
        print(
            f"      value={_fmt_usd(val)} | shares={float(p.get('size') or 0.0):.2f} | "
            f"price={cur_px:.3f} | pnl={_fmt_signed_usd(p.get('cashPnl'))}"
        )
        if tid:
            print(f"      tokenId={tid}")
    return 0


def _cmd_uma(args: argparse.Namespace, client: SharpClient) -> int:
    data = client.get_disputes(limit=args.limit, status=args.status, min_volume=args.min_volume)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    summary = data.get("summary") or {}
    opps = (data.get("opportunities") or [])[: args.limit]
    print(
        f"UMA ORACLEWATCH RADAR · disputed={summary.get('disputedCount', 0)} · "
        f"proposed={summary.get('proposedCount', 0)} · returned={len(opps)}"
    )
    for o in opps:
        q = str(o.get("question") or o.get("slug") or "")[:68]
        status = str(o.get("status") or o.get("umaResolutionStatus") or "unknown").upper()
        rounds = o.get("disputeRounds", 0)
        yes_px = float(o.get("yesPrice") or 0.0)
        no_px = float(o.get("noPrice") or 0.0)
        score = o.get("disputeScore", 0)
        spread = float(o.get("challengeSpreadPct") or 0.0)
        print(f"  [{status:<8} score={score:>2} rounds={rounds:>2}] {q}")
        print(f"      YES={yes_px:.3f} / NO={no_px:.3f} | spread={spread:.2f}% | slug={o.get('slug', '')}")
    return 0


def _cmd_build_order(args: argparse.Namespace, client: SharpClient) -> int:
    payload = build_clob_v2_order_payload(
        client,
        token_id=args.token_id,
        side=args.side,
        price=args.price,
        usd=args.usd,
        shares=args.shares,
        maker=args.maker,
        signer=args.signer,
        order_type=args.order_type,
        signature_type=args.signature_type,
    )

    if args.execute:
        pk = os.environ.get("POLY_PRIVATE_KEY", "").strip()
        if not pk:
            raise ValueError(
                "Refusing --execute without local POLY_PRIVATE_KEY environment variable. "
                "Private keys are never accepted as CLI flags or sent to Sharp."
            )
        sig = sign_typed_data_local(payload["typedData"], pk)
        payload["unsigned"] = False
        payload["localSignature"] = sig

    if args.json:
        print(json.dumps(payload, indent=2))
        return 0

    b = payload["builder"]
    a = payload["amounts"]
    d = payload["typedData"]["domain"]
    print(
        f"CLOB V2 EIP-712 ORDER ({'LOCALLY SIGNED' if not payload['unsigned'] else 'UNSIGNED · NON-CUSTODIAL'})"
    )
    print(
        f"  {a['side']} {a['shares']} shares @ ${a['price']:.4f} (~{_fmt_usd(a['notionalUsd'])}) "
        f"[{payload['orderType']}]"
    )
    print(f"  Token ID: {payload['tokenId']}")
    print(f"  Exchange: {d['name']} v{d['version']} (chainId={d['chainId']}, contract={d['verifyingContract']})")
    print(
        f"  Builder Code: {b['builderCode']} "
        f"(transparent fee: {b['takerFeeBps']} bps taker / {b['makerFeeBps']} bps maker, "
        f"est={_fmt_usd(b['estBuilderFeeUsd'])})"
    )
    print(f"  Disclosure: {b['disclosure']}")
    print("\nEIP-712 Typed Data:")
    print(json.dumps(payload["typedData"], indent=2))
    return 0


def _cmd_watch(args: argparse.Namespace, client: SharpClient) -> int:
    dry_run = not bool(args.execute)
    if args.dry_run:
        dry_run = True

    private_key = ""
    if not dry_run:
        private_key = os.environ.get("POLY_PRIVATE_KEY", "").strip()
        if not private_key:
            raise ValueError(
                "--execute requires POLY_PRIVATE_KEY in your local environment (never passed on argv). "
                "Run with default --dry-run to simulate safely."
            )

    config = RiskConfig(
        max_usd_per_trade=float(args.max_trade),
        max_total_exposure_usd=float(args.budget),
        max_slippage_bps=int(args.max_slippage_bps),
        min_whale_pnl_usd=float(args.min_whale_pnl),
    )
    tracker = PositionDiffTracker(
        min_delta_shares=float(args.min_delta_shares),
        min_delta_usd=float(args.min_delta_usd),
    )

    builder_cfg = client.get_builder_config()
    current_exposure_usd = 0.0
    cycle_reports: list[dict[str, Any]] = []
    iterations = max(1, int(args.iterations))

    if not args.json:
        mode = "DRY_RUN (safe simulation)" if dry_run else "LOCAL_SIGN (--execute)"
        print(f"SHARP COPY-TRADING WATCH · mode={mode} · wallet={args.wallet}")
        print(
            f"  Guardrails: max_trade={_fmt_usd(config.max_usd_per_trade)} | "
            f"max_exposure={_fmt_usd(config.max_total_exposure_usd)} | "
            f"max_slippage={config.max_slippage_bps} bps | Quarter-Kelly=0.25x"
        )
        print(
            f"  Builder: {builder_cfg.get('builderCode')} "
            f"({builder_cfg.get('takerFeeBps', 15)} bps taker / {builder_cfg.get('makerFeeBps', 5)} bps maker · non-custodial)"
        )

    for idx in range(iterations):
        mirror = client.get_wallet_mirror(args.wallet, limit=args.limit)
        positions = mirror.get("positions") or []
        if idx == 0 and not args.include_existing and iterations > 1:
            seeded = tracker.seed(positions)
            cycle_reports.append({"cycle": idx + 1, "seeded": seeded, "events": []})
            if not args.json:
                print(f"  [cycle {idx + 1}] Baseline seeded with {seeded} open positions; watching for new/increased entries…")
        else:
            changes = tracker.update(positions)
            cycle_events: list[dict[str, Any]] = []
            for ch in changes:
                ctx: dict[str, Any] = {}
                slip_bps = 0.0
                min_shares = config.min_order_shares
                try:
                    ctx = client.get_trade_context(ch.token_id, side="BUY", size_usd=config.max_usd_per_trade)
                    ref_px = float(ctx.get("bestAsk") or ctx.get("midpoint") or ch.cur_price or 0.5)
                    _, slip_bps, _ = simulate_orderbook_slippage_bps(
                        ctx.get("asks") or [],
                        size_usd=min(config.max_usd_per_trade, config.max_total_exposure_usd),
                        reference_price=ref_px,
                        side="BUY",
                    )
                    min_shares = float(ctx.get("minOrderSize") or config.min_order_shares)
                except SharpAPIError:
                    ctx = {}

                decision = evaluate_copy_trade(
                    change=ch,
                    config=config,
                    current_exposure_usd=current_exposure_usd,
                    bankroll_usd=float(args.budget),
                    slippage_bps=slip_bps,
                    min_order_shares=min_shares,
                )

                event_record: dict[str, Any] = {
                    "eventType": ch.event_type,
                    "tokenId": ch.token_id,
                    "outcome": ch.outcome,
                    "title": ch.title,
                    "deltaShares": ch.delta_shares,
                    "deltaUsd": ch.delta_usd,
                    "approved": decision.approved,
                    "reasons": decision.reasons,
                    "recommendedUsd": decision.recommended_usd,
                    "recommendedShares": decision.recommended_shares,
                    "limitPrice": decision.limit_price,
                    "slippageBps": decision.slippage_bps,
                    "dryRun": dry_run,
                }

                if decision.approved:
                    order_payload = build_clob_v2_order_payload(
                        client,
                        token_id=ch.token_id,
                        side="BUY",
                        price=decision.limit_price,
                        usd=decision.recommended_usd,
                        order_type="GTC",
                        trade_context=ctx or None,
                        builder_config=builder_cfg,
                    )
                    if not dry_run:
                        order_payload["unsigned"] = False
                        order_payload["localSignature"] = sign_typed_data_local(
                            order_payload["typedData"], private_key
                        )
                    event_record["orderPayload"] = order_payload
                    current_exposure_usd = round(current_exposure_usd + decision.recommended_usd, 2)

                cycle_events.append(event_record)
                if not args.json:
                    status_tag = "APPROVED" if decision.approved else f"BLOCKED ({', '.join(decision.reasons)})"
                    print(
                        f"  [cycle {idx + 1}] {ch.event_type} [{ch.outcome}] {ch.title[:54]} -> {status_tag} "
                        f"| size={_fmt_usd(decision.recommended_usd)} @ {decision.limit_price:.3f} "
                        f"(slip={decision.slippage_bps:.1f} bps)"
                    )

            cycle_reports.append(
                {
                    "cycle": idx + 1,
                    "openPositions": len(positions),
                    "events": cycle_events,
                    "exposureUsd": current_exposure_usd,
                }
            )
            if not args.json and not cycle_events:
                print(f"  [cycle {idx + 1}] Scanned {len(positions)} open positions · 0 new mirror events.")

        if idx + 1 < iterations:
            time.sleep(max(0.1, float(args.interval)))

    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "dryRun": dry_run,
                    "wallet": args.wallet,
                    "budgetUsd": float(args.budget),
                    "finalExposureUsd": current_exposure_usd,
                    "builderCode": builder_cfg.get("builderCode"),
                    "cycles": cycle_reports,
                },
                indent=2,
            )
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sharp-copybot",
        description=(
            "Non-custodial Python Polymarket Copy-Trading & Whale Mirror Bot "
            "(powered by https://sharp.monis.dpdns.org · CLOB V2 · 15/5 bps builder disclosure)."
        ),
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"Sharp API base URL (default: {DEFAULT_BASE_URL})",
    )
    parser.add_argument("--timeout", type=float, default=15.0, help="HTTP timeout in seconds (default: 15)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_whales = sub.add_parser("whales", help="List top Polymarket whales by PnL or volume")
    p_whales.add_argument("--limit", type=int, default=10)
    p_whales.add_argument("--period", choices=["day", "week", "month", "all"], default="week")
    p_whales.add_argument("--sort", choices=["PNL", "VOL"], default="PNL")
    p_whales.add_argument("--json", action="store_true")

    p_mirror = sub.add_parser("mirror", help="Inspect open Polymarket positions for a whale wallet")
    p_mirror.add_argument("wallet", help="0x... Polygon wallet address")
    p_mirror.add_argument("--limit", type=int, default=20)
    p_mirror.add_argument("--json", action="store_true")

    p_watch = sub.add_parser("watch", help="Watch a whale wallet and evaluate mirror trades (DRY_RUN default)")
    p_watch.add_argument("--wallet", required=True, help="0x... whale wallet address to mirror")
    p_watch.add_argument("--budget", type=float, default=50.0, help="Total bankroll / max exposure in USD (default: 50)")
    p_watch.add_argument("--max-trade", type=float, default=25.0, help="Max USD per trade (default: 25)")
    p_watch.add_argument("--max-slippage-bps", type=int, default=150, help="Max allowed orderbook slippage in bps")
    p_watch.add_argument("--min-whale-pnl", type=float, default=0.0, help="Min whale PnL guardrail in USD")
    p_watch.add_argument("--min-delta-shares", type=float, default=1.0, help="Min share increase to trigger")
    p_watch.add_argument("--min-delta-usd", type=float, default=5.0, help="Min USD increase to trigger")
    p_watch.add_argument("--limit", type=int, default=25, help="Max open positions fetched per poll")
    p_watch.add_argument("--interval", type=float, default=15.0, help="Seconds between polls")
    p_watch.add_argument("--iterations", type=int, default=1, help="Number of poll cycles (default: 1)")
    p_watch.add_argument("--include-existing", action="store_true", help="Evaluate existing positions on first poll")
    p_watch.add_argument("--dry-run", action="store_true", help="Force safe dry-run mode (default behavior)")
    p_watch.add_argument("--execute", action="store_true", help="Sign EIP-712 payloads locally via POLY_PRIVATE_KEY")
    p_watch.add_argument("--json", action="store_true")

    p_uma = sub.add_parser("uma", help="Scan UMA Optimistic Oracle dispute & challenge spreads")
    p_uma.add_argument("--limit", type=int, default=10)
    p_uma.add_argument("--status", choices=["all", "disputed", "proposed"], default="all")
    p_uma.add_argument("--min-volume", type=float, default=0.0)
    p_uma.add_argument("--json", action="store_true")

    p_build = sub.add_parser(
        "build-order",
        help="Construct exact unsigned CLOB V2 EIP-712 typed-data payload with live builderCode",
    )
    p_build.add_argument("--token-id", required=True, help="Polymarket CLOB conditional tokenId")
    p_build.add_argument("--side", choices=["BUY", "SELL"], default="BUY")
    p_build.add_argument("--price", type=float, default=None, help="Limit price in (0, 1); defaults to live best ask/bid")
    size_grp = p_build.add_mutually_exclusive_group(required=True)
    size_grp.add_argument("--usd", type=float, help="Notional size in USD")
    size_grp.add_argument("--shares", type=float, help="Order quantity in shares")
    p_build.add_argument("--maker", default=None, help="Maker 0x address (defaults to signer or zero address)")
    p_build.add_argument("--signer", default=None, help="Signer 0x address")
    p_build.add_argument("--order-type", choices=["GTC", "GTD", "FOK", "FAK"], default="GTC")
    p_build.add_argument("--signature-type", type=int, choices=[0, 1, 2], default=0)
    p_build.add_argument("--execute", action="store_true", help="Sign typedData locally via POLY_PRIVATE_KEY + eth-account")
    p_build.add_argument("--json", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None, client: SharpClient | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    api = client or SharpClient(base_url=args.base_url, timeout=args.timeout)

    try:
        if args.command == "whales":
            return _cmd_whales(args, api)
        if args.command == "mirror":
            return _cmd_mirror(args, api)
        if args.command == "watch":
            return _cmd_watch(args, api)
        if args.command == "uma":
            return _cmd_uma(args, api)
        if args.command == "build-order":
            return _cmd_build_order(args, api)
        parser.error(f"Unknown command: {args.command}")
        return 2
    except (ValueError, RuntimeError, SharpAPIError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
