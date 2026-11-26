"""A recorded exchange, so every tool can be exercised without a network.

The fake is deliberately dumb: it holds arrays that a test built by hand, and it
raises only the two errors the server is expected to translate — an unknown
symbol and an empty window. Everything else about the app is arithmetic over
those arrays, which is exactly what the tests want to judge.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Sequence

from mcp.shared.memory import create_connected_server_and_client_session

from mcp_liquidation_map.binance import ratio_series
from mcp_liquidation_map.core import UpstreamError
from mcp_liquidation_map.server import build_server

HOUR = 3_600_000
START = 1_761_955_200_000  # 2025-11-01T00:00:00Z
MARK_TIME = datetime(2025, 11, 2, 0, 30, tzinfo=timezone.utc)

# Alternating opens and closes so the default market exercises all four flows.
DEFAULT_MOVES: tuple[tuple[float, float], ...] = (
    (2.0e8, 0.6),
    (1.0e8, -0.5),
    (-1.5e8, 0.7),
    (-1.0e8, -0.9),
    (2.5e8, 1.1),
    (1.2e8, -0.6),
    (-2.0e8, -1.2),
    (-0.8e8, 0.4),
)


def build_market(
    moves: Sequence[tuple[float, float]],
    *,
    price0: float = 60_000.0,
    oi0: float = 5.0e8,
    start: int = START,
    step: int = HOUR,
    volume: float = 1_000.0,
) -> dict[str, Any]:
    """Turn ``(oi_delta_usd, price_move_pct)`` pairs into two aligned series.

    The first bucket is the starting point and carries no move; each pair then
    describes the transition *into* the next bucket, so a three-pair list makes
    four open-interest rows and four klines that share their timestamps exactly,
    the way Binance publishes them.
    """
    prices = [price0]
    notionals = [oi0]
    price, notional = price0, oi0
    for delta, move in moves:
        price = price * (1.0 + move / 100.0)
        notional = notional + delta
        prices.append(price)
        notionals.append(notional)

    oi_rows = [
        {
            "symbol": "BTCUSDT",
            "sumOpenInterest": round(value / at_price, 3) if at_price else 0.0,
            "sumOpenInterestValue": round(value, 2),
            "timestamp": start + index * step,
        }
        for index, (value, at_price) in enumerate(zip(notionals, prices))
    ]
    klines = [
        [
            start + index * step,
            at_price,
            at_price * 1.001,
            at_price * 0.999,
            at_price,
            volume,
            start + index * step + step - 1,
            volume * at_price,
            500,
            volume * at_price * 0.5,
            volume * at_price * 0.5,
            "0",
        ]
        for index, at_price in enumerate(prices)
    ]
    return {"oi": oi_rows, "klines": klines, "mark": prices[-1]}


def ratio_rows(values: Sequence[float], *, start: int = START, step: int = HOUR) -> list[dict[str, Any]]:
    """``longShortRatio`` rows whose ``longAccount`` share matches the ratio."""
    return [
        {
            "symbol": "BTCUSDT",
            "longShortRatio": value,
            "longAccount": round(value / (1.0 + value), 4),
            "shortAccount": round(1.0 / (1.0 + value), 4),
            "timestamp": start + index * step,
        }
        for index, value in enumerate(values)
    ]


def taker_rows(values: Sequence[float], *, start: int = START, step: int = HOUR) -> list[dict[str, Any]]:
    return [
        {
            "buySellRatio": value,
            "buyVol": round(value, 4),
            "sellVol": 1.0,
            "timestamp": start + index * step,
        }
        for index, value in enumerate(values)
    ]


class FakeFutures:
    """The subset of :class:`BinanceFutures` the tools call, over fixed arrays."""

    def __init__(
        self,
        markets: dict[str, dict[str, Any]] | None = None,
        *,
        ratios: dict[str, Sequence[float]] | None = None,
        taker: Sequence[float] | None = None,
        funding_rate: float = 0.0001,
        funding_rows: Sequence[float] | None = None,
        basis_rate: float = -0.0005,
        tickers: Sequence[dict[str, Any]] | None = None,
        calls: list[str] | None = None,
    ) -> None:
        self.markets = markets if markets is not None else {"BTCUSDT": build_market(DEFAULT_MOVES)}
        buckets = len(next(iter(self.markets.values()))["oi"])
        self.ratios = dict(ratios) if ratios is not None else {
            kind: [1.0] * buckets for kind in ("accounts", "top_accounts", "top_positions")
        }
        self.taker_values = list(taker) if taker is not None else [1.0] * buckets
        self.funding_rate = funding_rate
        self.funding_values = list(funding_rows) if funding_rows is not None else []
        self.basis_rate = basis_rate
        self.ticker_rows = list(tickers) if tickers is not None else []
        self.calls = calls if calls is not None else []
        self.closed = False

    # -- the endpoints ----------------------------------------------------- #

    async def symbols(self) -> dict[str, dict[str, Any]]:
        self.calls.append("symbols")
        table: dict[str, dict[str, Any]] = {}
        known = list(self.markets)
        known += [row["symbol"] for row in self.ticker_rows if row.get("symbol")]
        for symbol in dict.fromkeys(known):
            base = symbol[:-4] if symbol.endswith("USDT") else symbol
            table[symbol] = {
                "symbol": symbol,
                "base": base,
                "quote": "USDT",
                "status": "TRADING",
                "contract_type": "PERPETUAL",
            }
        return table

    async def contracts(self) -> dict[str, str]:
        self.calls.append("contracts")
        return {symbol: symbol for symbol in await self.symbols()}

    async def resolve(self, symbol: str) -> dict[str, Any]:
        self.calls.append("resolve")
        table = await self.symbols()
        target = str(symbol or "").strip().upper()
        if target in table:
            return table[target]
        raise UpstreamError("unknown_symbol", ",".join(sorted(table)) or "BTCUSDT")

    async def tickers(self) -> list[dict[str, Any]]:
        self.calls.append("tickers")
        if self.ticker_rows:
            return self.ticker_rows
        return [
            {
                "symbol": symbol,
                "lastPrice": str(market["mark"]),
                "priceChangePercent": "1.500",
                "quoteVolume": "120000000.0",
                "count": 900_000,
            }
            for symbol, market in self.markets.items()
        ]

    async def mark(self, symbol: str) -> dict[str, Any]:
        self.calls.append("mark")
        market = self.markets[symbol]
        return {
            "symbol": symbol,
            "markPrice": str(market["mark"]),
            "indexPrice": str(market["mark"]),
            "lastFundingRate": str(self.funding_rate),
            "nextFundingTime": int(MARK_TIME.timestamp() * 1000) + 90 * 60 * 1000,
        }

    async def oi_history(self, symbol: str, period: str = "1h", limit: int = 30) -> list[dict[str, Any]]:
        self.calls.append("oi_history")
        return list(self.markets[symbol]["oi"][-limit:])

    async def klines(self, symbol: str, period: str = "1h", limit: int = 30) -> list[list[Any]]:
        self.calls.append("klines")
        return list(self.markets[symbol]["klines"][-limit:])

    async def ratio(self, kind: str, symbol: str, period: str = "1h", limit: int = 30) -> list[dict[str, Any]]:
        self.calls.append(f"ratio:{kind}")
        values = self.ratios.get(kind, [])
        return list(ratio_rows(values))[-limit:]

    async def taker(self, symbol: str, period: str = "1h", limit: int = 30) -> list[dict[str, Any]]:
        self.calls.append("taker")
        return list(taker_rows(self.taker_values))[-limit:]

    async def basis(self, symbol: str, period: str = "1h", limit: int = 30) -> list[dict[str, Any]]:
        self.calls.append("basis")
        return [
            {
                "indexPrice": str(self.markets[symbol]["mark"]),
                "markPrice": str(self.markets[symbol]["mark"]),
                "basisRate": str(self.basis_rate),
                "annualizedBasisRate": str(self.basis_rate * 3),
                "futuresPrice": str(self.markets[symbol]["mark"]),
                "timestamp": START,
            }
        ]

    async def funding(self, symbol: str, limit: int = 3) -> list[dict[str, Any]]:
        self.calls.append("funding")
        values = self.funding_values or [self.funding_rate]
        return [
            {
                "symbol": symbol,
                "fundingRate": str(value),
                "fundingTime": START - index * 8 * HOUR,
            }
            for index, value in enumerate(values[:limit])
        ]

    async def aclose(self) -> None:
        self.closed = True


@asynccontextmanager
async def connected(
    fake: FakeFutures | None = None,
    *,
    locale: str = "en",
    clock=MARK_TIME,
) -> AsyncIterator[Any]:
    """A client session over a server wired to the fake, in one locale."""
    moment = clock if callable(clock) or clock is None else (lambda: clock)
    server = build_server(locale=locale, data={"binance": fake or FakeFutures()}, clock=moment)
    async with create_connected_server_and_client_session(server) as session:
        yield session


async def call(session: Any, name: str, **arguments: Any) -> dict[str, Any]:
    """Call a tool and return the JSON object the client actually receives."""
    result = await session.call_tool(name, arguments)
    assert not result.isError, f"{name} raised: {result.content}"
    assert result.content, f"{name} returned no content"
    return json.loads(result.content[0].text)


@asynccontextmanager
async def live(locale: str = "en") -> AsyncIterator[Any]:
    """The same session, but wired to the exchange itself. Used by the live layer."""
    server = build_server(locale=locale)
    async with create_connected_server_and_client_session(server) as session:
        yield session


def ratio_values(rows: Sequence[dict[str, Any]]) -> list[float]:
    return ratio_series(rows)
