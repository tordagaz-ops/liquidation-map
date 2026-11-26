"""Binance USD-M futures, read-only.

Every endpoint used here answers a plain GET. The two that would make the app
better do not: `/fapi/v1/allForceOrders` answers 404 (Binance stopped publishing
forced orders) and `/fapi/v1/leverageBracket` answers 401 (it needs a signed
request), which is exactly why the map is an estimate and why the maintenance
margin is a documented assumption instead of a table.

Responses are cached in-process: the symbol table changes once a day at most,
while the ticker snapshot is only worth a few seconds.
"""

from __future__ import annotations

import difflib
from typing import Any, Sequence

from .core import HttpClient, TTLCache, UpstreamError

__all__ = ["BinanceFutures", "BASE_URL"]

BASE_URL = "https://fapi.binance.com"

#: Cache lifetimes, in seconds.
TTL = {
    "exchange_info": 1800.0,
    "contracts": 600.0,
    "tickers": 5.0,
    "mark": 3.0,
    "oi_history": 30.0,
    "ratios": 30.0,
    "taker": 30.0,
    "klines": 30.0,
    "funding": 60.0,
    "basis": 60.0,
}

RATIO_PATHS = {
    "accounts": "/futures/data/globalLongShortAccountRatio",
    "top_accounts": "/futures/data/topLongShortAccountRatio",
    "top_positions": "/futures/data/topLongShortPositionRatio",
}


class BinanceFutures:
    """A thin, cached wrapper over the public USD-M futures REST API."""

    def __init__(self, http: HttpClient | None = None) -> None:
        self.http = http or HttpClient(BASE_URL, timeout=10.0)
        self.cache = TTLCache(max_entries=128)

    # ------------------------------------------------------------------ #
    # symbol table
    # ------------------------------------------------------------------ #

    async def exchange_info(self) -> dict[str, Any]:
        return await self.cache.get_or_set(
            "exchange_info", TTL["exchange_info"], lambda: self.http.get_json("/fapi/v1/exchangeInfo")
        )

    async def symbols(self) -> dict[str, dict[str, Any]]:
        """Tradable perpetuals, keyed by the exchange symbol."""

        async def build() -> dict[str, dict[str, Any]]:
            payload = await self.exchange_info()
            table: dict[str, dict[str, Any]] = {}
            for entry in payload.get("symbols") or []:
                if not isinstance(entry, dict):
                    continue
                if entry.get("contractType") != "PERPETUAL":
                    continue
                if entry.get("status") != "TRADING":
                    continue
                symbol = str(entry.get("symbol") or "")
                if not symbol:
                    continue
                table[symbol] = {
                    "symbol": symbol,
                    "base": entry.get("baseAsset") or "",
                    "quote": entry.get("quoteAsset") or "",
                    "price_precision": entry.get("pricePrecision"),
                    "quantity_precision": entry.get("quantityPrecision"),
                    "onboarded_ms": entry.get("onboardDate"),
                    "tick_size": _tick_size(entry),
                }
            return table

        return await self.cache.get_or_set("symbols", TTL["exchange_info"], build)

    async def contracts(self) -> dict[str, str]:
        """Which USDT perpetuals exist, from the mark-price table.

        ``exchangeInfo`` is 1.2 MB and only :meth:`symbols` needs the asset split,
        so validating a ticker reads the ~330 KB premium index instead: the same
        answer to "does this contract exist" for a third of the download.
        """

        async def build() -> dict[str, str]:
            rows = await self.http.get_json("/fapi/v1/premiumIndex")
            table: dict[str, str] = {}
            for row in rows or []:
                if not isinstance(row, dict):
                    continue
                symbol = str(row.get("symbol") or "")
                # Delivery contracts carry an underscore; they are not perpetuals.
                if symbol.endswith("USDT") and "_" not in symbol:
                    table[symbol] = symbol
            return table

        return await self.cache.get_or_set("contracts", TTL["contracts"], build)

    async def resolve(self, symbol: str) -> dict[str, Any]:
        """Return the symbol row, or raise ``unknown_symbol`` with the near misses.

        The detail is a bare comma-separated candidate list, not a sentence: the
        server turns it into prose in whichever language the caller asked for.
        """
        table: dict[str, Any] = await self.contracts()
        if not table:
            table = await self.symbols()
        if symbol in table:
            return {"symbol": symbol, "base": symbol[:-4], "quote": "USDT"}
        candidates = difflib.get_close_matches(symbol, list(table), n=5, cutoff=0.6)
        raise UpstreamError("unknown_symbol", ",".join(candidates) or "BTCUSDT,ETHUSDT")

    # ------------------------------------------------------------------ #
    # prices
    # ------------------------------------------------------------------ #

    async def tickers(self) -> list[dict[str, Any]]:
        payload = await self.cache.get_or_set(
            "tickers", TTL["tickers"], lambda: self.http.get_json("/fapi/v1/ticker/24hr")
        )
        return payload if isinstance(payload, list) else []

    async def mark(self, symbol: str) -> dict[str, Any]:
        key = f"mark:{symbol}"
        payload = await self.cache.get_or_set(
            key, TTL["mark"], lambda: self.http.get_json("/fapi/v1/premiumIndex", {"symbol": symbol})
        )
        return payload if isinstance(payload, dict) else {}

    async def klines(self, symbol: str, interval: str, limit: int) -> list[list[Any]]:
        key = f"klines:{symbol}:{interval}:{limit}"
        payload = await self.cache.get_or_set(
            key,
            TTL["klines"],
            lambda: self.http.get_json(
                "/fapi/v1/klines", {"symbol": symbol, "interval": interval, "limit": limit}
            ),
        )
        return payload if isinstance(payload, list) else []

    # ------------------------------------------------------------------ #
    # open interest
    # ------------------------------------------------------------------ #

    async def oi_history(self, symbol: str, period: str, limit: int) -> list[dict[str, Any]]:
        key = f"oih:{symbol}:{period}:{limit}"
        payload = await self.cache.get_or_set(
            key,
            TTL["oi_history"],
            lambda: self.http.get_json(
                "/futures/data/openInterestHist",
                {"symbol": symbol, "period": period, "limit": limit},
            ),
        )
        return payload if isinstance(payload, list) else []

    # ------------------------------------------------------------------ #
    # positioning
    # ------------------------------------------------------------------ #

    async def ratio(self, kind: str, symbol: str, period: str, limit: int) -> list[dict[str, Any]]:
        path = RATIO_PATHS[kind]
        key = f"ratio:{kind}:{symbol}:{period}:{limit}"
        payload = await self.cache.get_or_set(
            key,
            TTL["ratios"],
            lambda: self.http.get_json(path, {"symbol": symbol, "period": period, "limit": limit}),
        )
        return payload if isinstance(payload, list) else []

    async def taker(self, symbol: str, period: str, limit: int) -> list[dict[str, Any]]:
        key = f"taker:{symbol}:{period}:{limit}"
        payload = await self.cache.get_or_set(
            key,
            TTL["taker"],
            lambda: self.http.get_json(
                "/futures/data/takerlongshortRatio",
                {"symbol": symbol, "period": period, "limit": limit},
            ),
        )
        return payload if isinstance(payload, list) else []

    async def funding(self, symbol: str, limit: int = 3) -> list[dict[str, Any]]:
        key = f"funding:{symbol}:{limit}"
        payload = await self.cache.get_or_set(
            key,
            TTL["funding"],
            lambda: self.http.get_json(
                "/fapi/v1/fundingRate", {"symbol": symbol, "limit": limit}
            ),
        )
        return payload if isinstance(payload, list) else []

    async def basis(self, symbol: str, period: str, limit: int) -> list[dict[str, Any]]:
        key = f"basis:{symbol}:{period}:{limit}"
        payload = await self.cache.get_or_set(
            key,
            TTL["basis"],
            lambda: self.http.get_json(
                "/futures/data/basis",
                {"pair": symbol, "contractType": "PERPETUAL", "period": period, "limit": limit},
            ),
        )
        return payload if isinstance(payload, list) else []

    async def aclose(self) -> None:
        await self.http.aclose()


def _tick_size(entry: dict[str, Any]) -> float:
    for item in entry.get("filters") or []:
        if isinstance(item, dict) and item.get("filterType") == "PRICE_FILTER":
            try:
                return float(item.get("tickSize") or 0)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


def ratio_series(rows: Sequence[dict[str, Any]], field: str = "longShortRatio") -> list[float]:
    """Pull one numeric column out of a ratio series, in time order."""
    values: list[float] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            values.append(float(row.get(field) or 0))
        except (TypeError, ValueError):
            continue
    return values
