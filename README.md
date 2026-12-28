# `polymarket-copy-trading-bot` (`sharp-copybot`)

[![Live Whale Mirror Simulator](https://img.shields.io/badge/Live%20Simulator-GitHub%20Pages-00d395?style=for-the-badge)](https://adityawirawan002.github.io/polymarket-copy-trading-bot/)

Zero-bloat, **100% non-custodial** Python 3.10+ Polymarket Copy-Trading, Whale Mirror & UMA OracleWatch Bot powered by [Sharp (`sharp.monis.dpdns.org`)](https://sharp.monis.dpdns.org/?tab=copy).

**Live Whale Mirror & Quarter-Kelly Simulator:** [https://adityawirawan002.github.io/polymarket-copy-trading-bot/](https://adityawirawan002.github.io/polymarket-copy-trading-bot/)

- **Stdlib-Only Core**: Zero mandatory third-party packages (`urllib`, `json`, `argparse`, `dataclasses`, `unittest`). Optional `eth-account` only if you opt in to local `--execute` EIP-712 signing.
- **Safe `DRY_RUN=True` Default**: Every `watch` run simulates guardrails, Quarter-Kelly sizing, orderbook slippage, and unsigned CLOB V2 EIP-712 payload construction without signing or submitting anything.
- **Live Polymarket CLOB V2 Routing**: Dynamically fetches the active `builderCode` and Polygon CTF Exchange `verifyingContract` from `https://sharp.monis.dpdns.org/api/builder/config`.

## Quickstart

```bash
# Install straight from GitHub (zero mandatory dependencies)
pip install git+https://github.com/adityawirawan002/polymarket-copy-trading-bot.git

# Optional: add local EIP-712 signing support for --execute
pip install "polymarket-copy-trading-bot[sign] @ git+https://github.com/adityawirawan002/polymarket-copy-trading-bot.git"
```

Or run directly from a clone without installing anything:

```bash
python3 -m sharp_copybot whales --limit 5
python3 -m sharp_copybot mirror 0x4bff30af91642dc7d2b19a8664378fe55c45fc26
python3 -m sharp_copybot watch --wallet 0x4bff30af91642dc7d2b19a8664378fe55c45fc26 --budget 50 --dry-run
python3 -m sharp_copybot uma --limit 5
python3 -m sharp_copybot build-order --token-id <CLOB_TOKEN_ID> --side BUY --price 0.52 --usd 25
```

## Architecture

```text
+-------------------------------------------------------------------+
|                https://sharp.monis.dpdns.org (v2.2.0)             |
|  /api/leaderboard/whales  /api/wallet/mirror  /api/disputes       |
|  /api/signals             /api/trade/context  /api/builder/config |
+----------------------------------+--------------------------------+
                                   | Read-only HTTPS JSON (stdlib)
                                   v
+-------------------------------------------------------------------+
|                 sharp_copybot (Local Python Process)              |
|                                                                   |
|  1. client.py  -> Fetches live whales, wallet positions & book    |
|  2. risk.py    -> PositionDiffTracker (no duplicate firing)       |
|                   + Deterministic Guardrails:                     |
|                     max_usd_per_trade / max_total_exposure_usd /  |
|                     max_slippage_bps / min_whale_pnl_usd /        |
|                     Quarter-Kelly (0.25x) binary stake sizing     |
|  3. cli.py     -> Constructs unsigned CLOB V2 EIP-712 Order       |
|                   with live builderCode (DRY_RUN=True default)    |
|  4. Optional   -> Local EIP-712 signing via eth-account           |
|                   (POLY_PRIVATE_KEY never leaves your machine)    |
+-------------------------------------------------------------------+
```

## Commands

| Command | Purpose |
| --- | --- |
| `sharp-copybot whales [--limit 10] [--period week] [--sort PNL]` | Ranked Polymarket whale leaderboard by PnL or volume. |
| `sharp-copybot mirror <0x...>` | Inspect a whale wallet's live open Polymarket positions and unrealized PnL. |
| `sharp-copybot watch --wallet <0x...> --budget 50 --dry-run` | Poll open positions, detect newly opened/increased entries via `PositionDiffTracker`, enforce risk guardrails + Quarter-Kelly sizing, and build unsigned CLOB V2 orders (`DRY_RUN=True` default). |
| `sharp-copybot uma [--limit 10] [--status all\|disputed\|proposed]` | Scan UMA Optimistic Oracle dispute & challenge-window spreads. |
| `sharp-copybot build-order --token-id <id> --side BUY --price 0.50 --usd 20` | Construct the exact unsigned Polymarket CLOB V2 EIP-712 typed-data payload fetching live `builderCode` dynamically from `/api/builder/config`. |

Add `--json` to any command for structured machine-readable output.

## Safety Guarantees & Risk Guardrails

- **100% Non-Custodial**: Private keys are **never** sent to `sharp.monis.dpdns.org`, **never** logged, and **never** accepted as CLI flags. If you pass `--execute`, signing happens strictly locally via `eth-account` reading `POLY_PRIVATE_KEY` from your local environment.
- **`DRY_RUN=True` Default**: `watch` defaults to safe dry-run simulation and emits unsigned EIP-712 typed data for inspection.
- **Deterministic Risk Engine (`sharp_copybot/risk.py`)**:
  - `max_usd_per_trade` — Hard per-order USD cap.
  - `max_total_exposure_usd` — Hard cumulative mirror exposure cap.
  - `max_slippage_bps` — Walks live `/api/trade/context` orderbook levels to compute VWAP slippage before approving.
  - `min_whale_pnl_usd` — Minimum verified whale PnL filter.
  - **Quarter-Kelly (`0.25x`) Sizing** — Binary-market Kelly sizing clamped strictly within per-trade and total exposure limits.
  - **Duplicate-Free `PositionDiffTracker`** — Only emits `NEW_OPEN` or `SIZE_INCREASE` events above threshold; repeated polls of unchanged positions never double-fire.

## Transparent Builder Fee Disclosure

Orders constructed by `sharp-copybot` dynamically fetch the active Polymarket CLOB V2 `builderCode` from `https://sharp.monis.dpdns.org/api/builder/config`:

- **Builder Fee**: **15 bps (0.15%) taker / 5 bps (0.05%) maker** — transparently embedded in the Polymarket CLOB V2 EIP-712 `Order.builder` field.
- **No Hidden Markup**: All fee parameters and verifying contracts (`chainId: 137`) are printed transparently in every `build-order` and `watch` output.

## Ecosystem Links

- **Web Terminal & Telegram Mini App**: [sharp.monis.dpdns.org/?tab=copy](https://sharp.monis.dpdns.org/?tab=copy)
- **Node.js CLI & Stdio MCP**: `npx @moni73/sharp-poly-cli@1.4.2` ([GitHub](https://github.com/adityawirawan002/sharp-poly-cli))
- **Companion `@moni73/*` Packages**: [`@moni73/defi-agent-tools@1.3.1`](https://www.npmjs.com/package/@moni73/defi-agent-tools) · [`@moni73/solana-rug-swap-mcp@1.0.2`](https://www.npmjs.com/package/@moni73/solana-rug-swap-mcp) · [`@moni73/swap-widget@1.1.0`](https://www.npmjs.com/package/@moni73/swap-widget)
- **Live Hugging Face Open Datasets (2)**: [Moni73/polymarket-whale-uma-perps-snapshot](https://huggingface.co/datasets/Moni73/polymarket-whale-uma-perps-snapshot) · [Moni73/solana-rug-safety-and-defi-funding-snapshot](https://huggingface.co/datasets/Moni73/solana-rug-safety-and-defi-funding-snapshot)
- **Official MCP Registry**: `io.github.adityawirawan002/sharp-polymarket`

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
