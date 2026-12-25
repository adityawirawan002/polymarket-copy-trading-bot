"""Zero-dependency HTTP client for Sharp Polymarket APIs and CLOB V2 EIP-712 builder."""

from __future__ import annotations

import json
import math
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

DEFAULT_BASE_URL = "https://sharp.monis.dpdns.org"
USER_AGENT = "sharp-copybot/0.1.0 (+https://github.com/adityawirawan002/polymarket-copy-trading-bot)"
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
ZERO_BYTES32 = "0x" + ("0" * 64)

EVM_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
BYTES32_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")

DEFAULT_CLOB_V2_DOMAIN = {
    "name": "Polymarket CTF Exchange",
    "version": "3",
    "chainId": 137,
    "verifyingContract": "0xe3333700cA9d93003F00f0F71f8515005F6c00Aa",
}

EIP712_CLOB_V2_TYPES = {
    "EIP712Domain": [
        {"name": "name", "type": "string"},
        {"name": "version", "type": "string"},
        {"name": "chainId", "type": "uint256"},
        {"name": "verifyingContract", "type": "address"},
    ],
    "Order": [
        {"name": "salt", "type": "uint256"},
        {"name": "maker", "type": "address"},
        {"name": "signer", "type": "address"},
        {"name": "tokenId", "type": "uint256"},
        {"name": "makerAmount", "type": "uint256"},
        {"name": "takerAmount", "type": "uint256"},
        {"name": "side", "type": "uint8"},
        {"name": "signatureType", "type": "uint8"},
        {"name": "timestamp", "type": "uint256"},
        {"name": "metadata", "type": "bytes32"},
        {"name": "builder", "type": "bytes32"},
    ],
}


class SharpAPIError(RuntimeError):
    """Raised when Sharp API returns a non-2xx HTTP status or invalid payload."""

    def __init__(self, message: str, status: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


def _default_http_get(url: str, timeout: float, headers: dict[str, str]) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        return int(exc.code), body
    except urllib.error.URLError as exc:
        raise SharpAPIError(f"Network error requesting {url}: {exc.reason}") from exc


class SharpClient:
    """Read-only HTTP client for https://sharp.monis.dpdns.org endpoints."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 15.0,
        http_get: Callable[[str, float, dict[str, str]], tuple[int, str]] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self._http_get = http_get or _default_http_get

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        clean_params = {k: str(v) for k, v in (params or {}).items() if v is not None and str(v) != ""}
        query = f"?{urllib.parse.urlencode(clean_params)}" if clean_params else ""
        url = f"{self.base_url}{path}{query}"
        headers = {
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        status, body = self._http_get(url, self.timeout, headers)
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise SharpAPIError(
                f"Invalid JSON from {url} (HTTP {status}): {body[:200]}",
                status=status,
                payload=body,
            ) from exc
        if status < 200 or status >= 300:
            err_detail = data.get("error") if isinstance(data, dict) else body[:200]
            raise SharpAPIError(f"HTTP {status} from {url}: {err_detail}", status=status, payload=data)
        if not isinstance(data, dict):
            raise SharpAPIError(f"Expected JSON object from {url}", status=status, payload=data)
        return data

    def get_whales(
        self,
        limit: int = 20,
        time_period: str = "week",
        sort_by: str = "PNL",
    ) -> dict[str, Any]:
        """Fetch ranked Polymarket whale leaderboard from /api/leaderboard/whales."""
        return self._get_json(
            "/api/leaderboard/whales",
            {"limit": max(1, min(100, int(limit))), "timePeriod": time_period, "sortBy": sort_by},
        )

    def get_wallet_mirror(
        self,
        address: str,
        limit: int = 25,
        sort_by: str = "CURRENT_VALUE",
    ) -> dict[str, Any]:
        """Fetch open Polymarket positions for a wallet via /api/wallet/mirror."""
        addr = str(address or "").strip()
        if not EVM_ADDRESS_RE.match(addr):
            raise ValueError(f"Invalid EVM wallet address: {address!r}")
        return self._get_json(
            "/api/wallet/mirror",
            {"address": addr, "limit": max(1, min(100, int(limit))), "sortBy": sort_by},
        )

    def get_signals(self, limit: int = 20, query: str | None = None) -> dict[str, Any]:
        """Fetch live whale/cluster conviction signals from /api/signals."""
        return self._get_json(
            "/api/signals",
            {"limit": max(1, min(100, int(limit))), "q": query},
        )

    def get_disputes(
        self,
        limit: int = 15,
        status: str = "all",
        min_volume: float = 0.0,
    ) -> dict[str, Any]:
        """Fetch UMA Optimistic Oracle dispute & challenge radar from /api/disputes."""
        return self._get_json(
            "/api/disputes",
            {
                "limit": max(1, min(50, int(limit))),
                "status": status,
                "minVolume": min_volume if min_volume > 0 else None,
            },
        )

    def get_trade_context(
        self,
        token_id: str,
        side: str = "BUY",
        size_usd: float = 25.0,
    ) -> dict[str, Any]:
        """Fetch live orderbook depth, tick size, verifying contract, and builder info."""
        tid = str(token_id or "").strip()
        if not tid or not tid.isdigit():
            raise ValueError(f"Invalid Polymarket CLOB tokenId (expected decimal integer): {token_id!r}")
        norm_side = "SELL" if str(side).upper() == "SELL" else "BUY"
        return self._get_json(
            "/api/trade/context",
            {"tokenId": tid, "side": norm_side, "sizeUsd": round(float(size_usd), 4)},
        )

    def get_builder_config(self) -> dict[str, Any]:
        """Fetch live CLOB V2 builderCode, verifying contracts, and fee disclosure."""
        return self._get_json("/api/builder/config")


def _tick_precision(tick_size: str | float) -> tuple[int, int, int]:
    """Return (price_decimals, size_decimals, amount_decimals) for Polymarket CLOB ticks."""
    ts = str(tick_size or "0.01").strip()
    mapping = {
        "0.1": (1, 2, 3),
        "0.01": (2, 2, 4),
        "0.001": (3, 2, 5),
        "0.0001": (4, 2, 6),
    }
    if ts in mapping:
        return mapping[ts]
    if "." in ts:
        dec = len(ts.split(".", 1)[1].rstrip("0")) or 2
        dec = max(1, min(4, dec))
        return (dec, 2, min(6, dec + 2))
    return (2, 2, 4)


def _floor_decimals(value: float, decimals: int) -> float:
    factor = 10**decimals
    return math.floor((float(value) + 1e-12) * factor) / factor


def compute_clob_v2_amounts(
    *,
    side: str,
    price: float,
    usd: float | None = None,
    shares: float | None = None,
    tick_size: str | float = "0.01",
) -> dict[str, Any]:
    """Compute tick-rounded price, share quantity, USD notional, and 6-decimal atomic amounts."""
    price_dec, size_dec, amount_dec = _tick_precision(tick_size)
    clean_price = _floor_decimals(float(price), price_dec)
    if not (0.0 < clean_price < 1.0):
        raise ValueError(f"Price must be strictly between 0 and 1 (got {price!r}).")

    if shares is not None:
        clean_shares = _floor_decimals(float(shares), size_dec)
    elif usd is not None:
        clean_shares = _floor_decimals(float(usd) / clean_price, size_dec)
    else:
        raise ValueError("Provide either usd or shares.")

    if clean_shares <= 0:
        raise ValueError("Computed share quantity must be > 0.")

    clean_usd = _floor_decimals(clean_shares * clean_price, amount_dec)
    usd_atomic = int(round(clean_usd * 1_000_000))
    shares_atomic = int(round(clean_shares * 1_000_000))
    upper_side = "SELL" if str(side).upper() == "SELL" else "BUY"
    side_int = 1 if upper_side == "SELL" else 0

    return {
        "side": upper_side,
        "sideInt": side_int,
        "price": clean_price,
        "shares": clean_shares,
        "notionalUsd": round(clean_usd, 4),
        "makerAmount": usd_atomic if upper_side == "BUY" else shares_atomic,
        "takerAmount": shares_atomic if upper_side == "BUY" else usd_atomic,
    }


def build_clob_v2_order_payload(
    client: SharpClient,
    *,
    token_id: str,
    side: str = "BUY",
    price: float | None = None,
    usd: float | None = None,
    shares: float | None = None,
    maker: str | None = None,
    signer: str | None = None,
    order_type: str = "GTC",
    signature_type: int = 0,
    salt: int | None = None,
    timestamp_ms: int | None = None,
    trade_context: dict[str, Any] | None = None,
    builder_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct an unsigned Polymarket CLOB V2 EIP-712 typed-data payload.

    Dynamically fetches the live `builderCode` from `/api/builder/config` and live
    orderbook/contract metadata from `/api/trade/context`. 100% non-custodial.
    """
    tid = str(token_id or "").strip()
    if not tid or not tid.isdigit():
        raise ValueError(f"Invalid Polymarket CLOB tokenId: {token_id!r}")

    cfg = builder_config if builder_config is not None else client.get_builder_config()
    ctx = trade_context
    if ctx is None:
        size_hint = float(usd) if usd is not None else 25.0
        try:
            ctx = client.get_trade_context(tid, side=side, size_usd=size_hint)
        except SharpAPIError:
            ctx = {}

    raw_builder_code = str(cfg.get("builderCode") or "").strip().lower()
    if not BYTES32_RE.match(raw_builder_code):
        raise SharpAPIError(
            f"Live /api/builder/config did not return a valid bytes32 builderCode: {raw_builder_code!r}"
        )

    tick_size = str(ctx.get("tickSize") or "0.01")
    min_order_size = float(ctx.get("minOrderSize") or 5.0)

    chosen_price = price
    if chosen_price is None:
        upper_side = "SELL" if str(side).upper() == "SELL" else "BUY"
        fallback_px = ctx.get("bestAsk") if upper_side == "BUY" else ctx.get("bestBid")
        chosen_price = fallback_px if fallback_px is not None else ctx.get("midpoint")
        if chosen_price is None:
            raise ValueError("Price was not provided and live orderbook has no best bid/ask.")

    amounts = compute_clob_v2_amounts(
        side=side,
        price=float(chosen_price),
        usd=usd,
        shares=shares,
        tick_size=tick_size,
    )
    if amounts["shares"] < min_order_size:
        raise ValueError(
            f"Order size {amounts['shares']} shares is below market minimum ({min_order_size} shares)."
        )

    raw_domain = ctx.get("domain") or (cfg.get("contracts") or {}).get("v2") or {}
    domain = {
        "name": str(raw_domain.get("name") or DEFAULT_CLOB_V2_DOMAIN["name"]),
        "version": str(raw_domain.get("version") or DEFAULT_CLOB_V2_DOMAIN["version"]),
        "chainId": int(raw_domain.get("chainId") or cfg.get("chainId") or 137),
        "verifyingContract": str(
            raw_domain.get("verifyingContract") or DEFAULT_CLOB_V2_DOMAIN["verifyingContract"]
        ),
    }

    signer_addr = str(signer or ZERO_ADDRESS).strip()
    maker_addr = str(maker or signer_addr or ZERO_ADDRESS).strip()
    if not EVM_ADDRESS_RE.match(signer_addr):
        raise ValueError(f"Invalid signer EVM address: {signer_addr!r}")
    if not EVM_ADDRESS_RE.match(maker_addr):
        raise ValueError(f"Invalid maker EVM address: {maker_addr!r}")

    order_salt = int(salt) if salt is not None else secrets.randbelow((1 << 48) - 1) + 1
    order_ts = int(timestamp_ms) if timestamp_ms is not None else int(time.time() * 1000)
    norm_order_type = str(order_type or "GTC").upper()
    if norm_order_type not in {"GTC", "GTD", "FOK", "FAK"}:
        raise ValueError(f"Unsupported order_type {order_type!r}; expected GTC, GTD, FOK, or FAK.")

    taker_fee_bps = int(cfg.get("takerFeeBps", 15))
    maker_fee_bps = int(cfg.get("makerFeeBps", 5))
    applied_fee_bps = taker_fee_bps if norm_order_type in {"FAK", "FOK"} else maker_fee_bps
    est_fee_usd = round(amounts["notionalUsd"] * (applied_fee_bps / 10_000.0), 6)

    message = {
        "salt": order_salt,
        "maker": maker_addr,
        "signer": signer_addr,
        "tokenId": int(tid),
        "makerAmount": int(amounts["makerAmount"]),
        "takerAmount": int(amounts["takerAmount"]),
        "side": int(amounts["sideInt"]),
        "signatureType": int(signature_type),
        "timestamp": order_ts,
        "metadata": ZERO_BYTES32,
        "builder": raw_builder_code,
    }

    typed_data = {
        "types": EIP712_CLOB_V2_TYPES,
        "domain": domain,
        "primaryType": "Order",
        "message": message,
    }

    disclosure = str(
        cfg.get("disclosure")
        or (
            f"Non-custodial Polymarket CLOB V2 order routing. Client wallet signs EIP-712 orders locally; "
            f"Sharp never holds private keys or funds. Transparent builder fee: "
            f"{taker_fee_bps} bps taker / {maker_fee_bps} bps maker."
        )
    )

    return {
        "ok": True,
        "nonCustodial": True,
        "unsigned": True,
        "protocol": "clob-v2",
        "tokenId": tid,
        "orderType": norm_order_type,
        "tickSize": tick_size,
        "minOrderSize": min_order_size,
        "amounts": amounts,
        "marketContext": {
            "bestBid": ctx.get("bestBid"),
            "bestAsk": ctx.get("bestAsk"),
            "midpoint": ctx.get("midpoint"),
            "spread": ctx.get("spread"),
            "negRisk": ctx.get("negRisk"),
            "marketVersion": ctx.get("marketVersion", "v2"),
        },
        "builder": {
            "builderCode": raw_builder_code,
            "builderCodeActive": bool(cfg.get("builderCodeActive", raw_builder_code != ZERO_BYTES32)),
            "takerFeeBps": taker_fee_bps,
            "makerFeeBps": maker_fee_bps,
            "appliedFeeBps": applied_fee_bps,
            "estBuilderFeeUsd": est_fee_usd,
            "disclosure": disclosure,
            "configSource": f"{client.base_url}/api/builder/config",
        },
        "typedData": typed_data,
    }


def sign_typed_data_local(typed_data: dict[str, Any], private_key: str) -> dict[str, Any]:
    """Sign a CLOB V2 EIP-712 typed-data payload locally using optional `eth-account`.

    Private keys stay strictly in local memory and are never transmitted to Sharp.
    """
    try:
        from eth_account import Account  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Optional dependency `eth-account` is required for local --execute EIP-712 signing. "
            'Install it with: pip install "polymarket-copy-trading-bot[sign]" (or pip install eth-account).'
        ) from exc

    clean_pk = str(private_key or "").strip()
    if not clean_pk:
        raise ValueError("Missing local private key for signing.")

    acct = Account.from_key(clean_pk)
    signed = Account.sign_typed_data(acct.key, full_message=typed_data)
    sig_hex = signed.signature.hex()
    if not sig_hex.startswith("0x"):
        sig_hex = "0x" + sig_hex
    return {
        "signer": acct.address,
        "signature": sig_hex,
        "messageHash": "0x" + signed.message_hash.hex().lstrip("0x"),
    }
