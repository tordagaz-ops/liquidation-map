"""The MCP surface: four read-only tools over Binance USD-M futures.

The estimate is computed by `liq.py`, the transport lives in `binance.py`, and
every sentence a caller reads comes from `i18n.py`. This module only validates
arguments, joins the two, and shapes the payload — so a broken estimate is
testable without a network and a broken sentence is testable without a market.
"""

import asyncio
from datetime import datetime, timezone
from typing import Annotated, Any, Sequence

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from . import liq
from .binance import BASE_URL, BinanceFutures, ratio_series
from .core import HttpClient, UpstreamError
from .i18n import Locale, detect_locale

__all__ = ["SERVER_NAME", "build_server", "main"]

SERVER_NAME = "liquidation-map"

DEFAULT_PERIOD = "1h"
DEFAULT_LIMIT = 200
DEFAULT_LEVERAGES = (10, 25, 50, 100)
DEFAULT_BAND_PCT = 15.0
DEFAULT_CLUSTER_PCT = 0.25
DEFAULT_MMR = liq.DEFAULT_MMR
MAX_LEVERAGES = 6
LIST_DEFAULT = 25
LIST_MAX = 100
MAX_LIMIT = liq.MAX_LIMIT

SORTS = ("volume", "change", "price", "symbol")

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)


# --------------------------------------------------------------------------- #
# small formatting helpers
# --------------------------------------------------------------------------- #

def _money(value: float) -> str:
    value = liq.number(value)
    for size, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(value) >= size:
            return f"{value / size:.2f}{suffix}"
    return f"{value:.2f}"


def _signed(value: float, digits: int = 2) -> str:
    return f"{value:+.{digits}f}"


def _iso(milliseconds: float) -> str:
    if not milliseconds:
        return ""
    moment = datetime.fromtimestamp(milliseconds / 1000.0, tz=timezone.utc)
    # Binance stamps funding with milliseconds; a client reading an hour mark does
    # not need microseconds, and they only make two identical rows look different.
    return moment.replace(microsecond=0).isoformat()


def _minutes_until(milliseconds: float, now: datetime) -> int | None:
    if not milliseconds:
        return None
    moment = datetime.fromtimestamp(milliseconds / 1000.0, tz=timezone.utc)
    return max(int((moment - now).total_seconds() // 60), 0)


class _BadInput(Exception):
    """An argument the caller can fix, carried as an error code and a sentence."""

    def __init__(self, code: str, **params: Any) -> None:
        super().__init__(code)
        self.code = code
        self.params = params

    def payload(self, loc: Locale) -> dict[str, Any]:
        message = loc.t(self.code, **self.params)
        body: dict[str, Any] = {"status": "error", "error": self.code.split(".", 1)[-1], "message": message}
        body.update({key: value for key, value in self.params.items()})
        return body


def _upstream(loc: Locale, exc: UpstreamError, symbol: str = "") -> dict[str, Any]:
    """An upstream failure, split into the code the client branches on and a sentence."""
    if exc.code == "unknown_symbol":
        near = [part.strip() for part in str(exc.detail or "").split(",") if part.strip()]
        return {
            "status": "error",
            "error": "unknown_symbol",
            "message": loc.t(
                "err.unknown_symbol",
                symbol=symbol or "—",
                near=", ".join(near) or "BTCUSDT",
            ),
            "near": near,
        }
    return {
        "status": "error",
        "error": exc.code or "upstream_error",
        "message": loc.t("err.upstream", code=exc.code or "unknown"),
    }


def _failure(loc: Locale, exc: UpstreamError, symbol: str = "") -> dict[str, Any]:
    """A failed exchange call, as the client should see it."""
    if exc.code == "no_data":
        return {
            "status": "error",
            "error": "no_data",
            "message": loc.t("err.no_data", symbol=symbol or str(exc.detail or "")),
        }
    return _upstream(loc, exc, symbol)


def _internal(loc: Locale, exc: Exception) -> dict[str, Any]:
    return {
        "status": "error",
        "error": "internal_error",
        "message": f"{type(exc).__name__}: {exc}",
    }


# --------------------------------------------------------------------------- #
# argument parsing: permissive in, explicit out
# --------------------------------------------------------------------------- #

def _number_arg(raw: Any, field: str, default: float, loc: Locale) -> float:
    if raw is None:
        return default
    value = liq.number(raw, default=float("nan"))
    if value != value:
        raise _BadInput("err.invalid_number", field=field, value=repr(raw))
    return value


def _symbol_arg(raw: Any, loc: Locale) -> str:
    text = str(raw or "").strip()
    if not text:
        raise _BadInput("err.empty_symbol")
    symbol = liq.normalize_symbol(text)
    if not symbol or len(symbol) < 5 or len(symbol) > 24:
        raise _BadInput("err.invalid_symbol", value=text)
    return symbol


def _period_arg(raw: Any, loc: Locale) -> str:
    text = str(raw or "").strip().lower()
    if not text:
        return DEFAULT_PERIOD
    if text not in liq.INTERVALS:
        raise _BadInput(
            "err.invalid_period", value=text, allowed=", ".join(liq.INTERVALS)
        )
    return text


def _limit_arg(raw: Any, default: int, maximum: int, loc: Locale) -> int:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    value = liq.number(raw, default=float("nan"))
    if value != value or value != int(value) or value < 1:
        raise _BadInput("err.invalid_limit", minimum=1, maximum=maximum, value=repr(raw))
    if value > maximum:
        raise _BadInput("err.invalid_limit", minimum=1, maximum=maximum, value=int(value))
    return int(value)


def _leverage_arg(raw: Any, loc: Locale) -> list[int]:
    """Accept ``"10,25,50,100"``, ``[10, 25]``, ``25`` or a JSON-ish list."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return list(DEFAULT_LEVERAGES)
    tokens: list[Any] = []
    if isinstance(raw, (list, tuple, set)):
        tokens = list(raw)
    elif isinstance(raw, (int, float)):
        tokens = [raw]
    else:
        text = str(raw).replace("[", " ").replace("]", " ").replace(";", ",")
        tokens = [part for part in text.replace(" ", ",").split(",") if part.strip()]

    tiers: list[int] = []
    for token in tokens:
        value = liq.number(token, default=float("nan"))
        if value != value or value != int(value) or not 2 <= value <= 125:
            raise _BadInput("err.invalid_leverage", value=repr(token))
        if int(value) not in tiers:
            tiers.append(int(value))
    if not tiers:
        raise _BadInput("err.invalid_leverage", value=repr(raw))
    if len(tiers) > MAX_LEVERAGES:
        raise _BadInput("err.invalid_leverage", value=repr(raw))
    return sorted(tiers)


def _bounded_arg(
    raw: Any, field: str, default: float, low: float, high: float, code: str, loc: Locale
) -> float:
    value = _number_arg(raw, field, default, loc)
    if not low <= value <= high:
        raise _BadInput(code, value=value)
    return value


def _sort_arg(raw: Any, loc: Locale) -> str:
    text = str(raw or "").strip().lower() or "volume"
    if text not in SORTS:
        raise _BadInput("err.invalid_sort", value=text)
    return text


# --------------------------------------------------------------------------- #
# payload pieces
# --------------------------------------------------------------------------- #

def _flow_label(loc: Locale, side: str) -> str:
    return loc.t(f"flow.{side}" if side else "flow.flat")


def _method(
    loc: Locale, mmr: float, cluster_pct: float, coverage_share: float
) -> list[str]:
    return [
        loc.t("method.attribute"),
        loc.t("method.liquidation"),
        loc.t("method.mmr", mmr=f"{mmr * 100:.2f}"),
        loc.t("method.clusters", cluster=f"{cluster_pct:g}"),
        loc.t("method.coverage", share=f"{coverage_share * 100:.1f}"),
        loc.t("method.cross"),
        loc.t("method.no_force_orders"),
    ]


def _clusters_payload(clusters: Sequence[liq.Cluster], mark: float) -> list[dict[str, Any]]:
    return [cluster.as_dict(mark) for cluster in clusters]


def _map_summary(
    loc: Locale, symbol: str, cluster_summary: dict[str, Any], mark: float, band: float
) -> str:
    """One line a model can quote without re-reading the cluster list."""

    def price_of(item: dict[str, Any] | None) -> str:
        return f"{item['price']:.6g}" if item else "—"

    def distance_of(item: dict[str, Any] | None) -> str:
        # Three decimals: a 100x level can sit 0.002% from the mark, and "-0.00"
        # reads like a bug rather than as "right here".
        return f"{item['distance_pct']:+.3f}" if item else "—"

    return loc.t(
        "msg.map_summary",
        symbol=symbol,
        mark=f"{mark:.6g}",
        levels=cluster_summary["levels"],
        band=f"{band:g}",
        long=_money(cluster_summary["long_usd"]),
        short=_money(cluster_summary["short_usd"]),
        long_price=price_of(cluster_summary["nearest_long"]),
        long_distance=distance_of(cluster_summary["nearest_long"]),
        short_price=price_of(cluster_summary["nearest_short"]),
        short_distance=distance_of(cluster_summary["nearest_short"]),
    )


# --------------------------------------------------------------------------- #
# the server
# --------------------------------------------------------------------------- #

def build_server(
    locale: str | Locale | None = None,
    data: dict[str, Any] | None = None,
    clock: Any = None,
) -> FastMCP:
    """Wire the tools over either the live exchange or a recorded one."""
    loc = locale if isinstance(locale, Locale) else Locale(locale or detect_locale())
    spec = data or {}
    exchange = spec.get("binance")
    if exchange is None:
        exchange = BinanceFutures(
            HttpClient(BASE_URL, timeout=10.0, transport=spec.get("transport"))
        )
    now = clock or (lambda: datetime.now(timezone.utc))

    mcp = FastMCP(SERVER_NAME, instructions=loc.t("server.instructions"))

    def described(key: str) -> Any:
        return Field(description=loc.t(key))

    async def _series(
        symbol: str, period: str, limit: int
    ) -> tuple[list[dict[str, Any]], list[list[Any]], dict[str, Any]]:
        """The two series the model needs, plus the symbol row they belong to."""
        entry = await exchange.resolve(symbol)
        window = min(limit, MAX_LIMIT)
        rows, klines = await asyncio.gather(
            exchange.oi_history(entry["symbol"], period, window),
            exchange.klines(entry["symbol"], period, window),
        )
        if not rows:
            raise UpstreamError("no_data", entry["symbol"])
        return rows, klines, entry

    @mcp.tool(
        name="liquidation_map",
        description=loc.t("tool.liquidation_map.description"),
        annotations=READ_ONLY,
    )
    async def liquidation_map(
        symbol: Annotated[str, described("param.symbol")],
        leverage: Annotated[
            list[int] | list[str] | str | int, described("param.leverage")
        ] = DEFAULT_LEVERAGES,
        period: Annotated[str, described("param.period")] = DEFAULT_PERIOD,
        limit: Annotated[int | str, described("param.limit")] = DEFAULT_LIMIT,
        band_pct: Annotated[float | str, described("param.band_pct")] = DEFAULT_BAND_PCT,
        cluster_pct: Annotated[float | str, described("param.cluster_pct")] = DEFAULT_CLUSTER_PCT,
        mmr: Annotated[float | str, described("param.mmr")] = DEFAULT_MMR,
    ) -> dict[str, Any]:
        """Where the positions opened in this window would be liquidated."""
        try:
            target = _symbol_arg(symbol, loc)
            tiers = _leverage_arg(leverage, loc)
            interval = _period_arg(period, loc)
            count = _limit_arg(limit, DEFAULT_LIMIT, MAX_LIMIT, loc)
            band = _bounded_arg(band_pct, "band_pct", DEFAULT_BAND_PCT, 0.1, 100.0, "err.invalid_band", loc)
            cluster = _bounded_arg(
                cluster_pct, "cluster_pct", DEFAULT_CLUSTER_PCT, 0.01, 5.0, "err.invalid_cluster", loc
            )
            margin = _bounded_arg(mmr, "mmr", DEFAULT_MMR, 0.001, 0.1, "err.invalid_mmr", loc)

            rows, klines, entry = await _series(target, interval, count)
            buckets = liq.attribute(rows, klines)
            mark_payload = await exchange.mark(entry["symbol"])
            mark = liq.number(mark_payload.get("markPrice")) or (buckets[-1].price if buckets else 0.0)
            if mark <= 0:
                raise UpstreamError("no_data", entry["symbol"])

            clusters = liq.estimate_clusters(
                buckets,
                mark,
                leverages=tiers,
                mmr=margin,
                cluster_pct=cluster,
                band_pct=band,
            )
            flow = liq.flow_split(buckets)
            pending = [item for item in clusters if not item.crossed]
            cluster_summary = liq.summarize(clusters, mark, band_pct=band)
            coverage = {
                "attributed_usd": flow["attributed_usd"],
                "total_flow_usd": flow["total_flow_usd"],
                "unclear_flow_usd": flow["unclear_flow_usd"],
                "attributed_share": flow["attributed_share"],
                "buckets_used": flow["buckets_used"],
                "buckets_read": len(buckets),
                "crossed": cluster_summary["crossed"],
            }
            notes = [loc.t("note.estimate")]
            if cluster_summary["crossed"]:
                notes.append(loc.t("note.crossed", count=cluster_summary["crossed"]))
            if not pending:
                notes.append(loc.t("note.empty", band=f"{band:g}"))

            return {
                "status": "ok",
                "kind": "estimate",
                "as_of": now().isoformat(),
                "symbol": entry["symbol"],
                "period": interval,
                "mark_price": liq.round_price(mark),
                "leverage_tiers": tiers,
                "window": {
                    "buckets": len(buckets),
                    "from": _iso(buckets[0].at) if buckets else "",
                    "to": _iso(buckets[-1].at) if buckets else "",
                    "band_pct": band,
                    "cluster_pct": cluster,
                    "mmr": margin,
                },
                "coverage": coverage,
                "clusters": _clusters_payload(pending, mark),
                "totals": cluster_summary,
                "summary_line": _map_summary(
                    loc, entry["symbol"], cluster_summary, mark, band
                ),
                "method": _method(loc, margin, cluster, flow["attributed_share"]),
                "notes": notes,
            }
        except _BadInput as exc:
            return exc.payload(loc)
        except UpstreamError as exc:
            return _failure(loc, exc, target)
        except Exception as exc:  # noqa: BLE001
            return _internal(loc, exc)

    @mcp.tool(
        name="open_interest_history",
        description=loc.t("tool.open_interest_history.description"),
        annotations=READ_ONLY,
    )
    async def open_interest_history(
        symbol: Annotated[str, described("param.symbol")],
        period: Annotated[str, described("param.period")] = DEFAULT_PERIOD,
        limit: Annotated[int | str, described("param.limit")] = 100,
    ) -> dict[str, Any]:
        """The open-interest series, with each change attributed to a side."""
        try:
            target = _symbol_arg(symbol, loc)
            interval = _period_arg(period, loc)
            count = _limit_arg(limit, 100, MAX_LIMIT, loc)
            rows, klines, entry = await _series(target, interval, count)
            buckets = liq.attribute(rows, klines)
            first, last = buckets[0], buckets[-1]
            change_usd = last.notional - first.notional
            change_pct = change_usd / first.notional * 100.0 if first.notional else 0.0
            price_change = (
                (last.price - first.price) / first.price * 100.0
                if first.price and last.price
                else 0.0
            )
            summary = {
                "first_usd": round(first.notional, 2),
                "last_usd": round(last.notional, 2),
                "change_usd": round(change_usd, 2),
                "change_pct": round(change_pct, 3),
                "peak_usd": round(max(item.notional for item in buckets), 2),
                "trough_usd": round(min(item.notional for item in buckets), 2),
                "price_change_pct": round(price_change, 3),
                "flow": liq.flow_split(buckets),
            }
            return {
                "status": "ok",
                "as_of": now().isoformat(),
                "symbol": entry["symbol"],
                "period": interval,
                "points": [
                    {
                        **bucket.as_dict(_iso(bucket.at)),
                        "flow": bucket.side or "flat",
                        "flow_note": _flow_label(loc, bucket.side),
                    }
                    for bucket in buckets
                ],
                "summary": summary,
                "summary_line": loc.t(
                    "msg.oi_summary",
                    symbol=entry["symbol"],
                    period=interval,
                    first=_money(first.notional),
                    last=_money(last.notional),
                    change=_signed(change_pct),
                    change_usd=_money(change_usd),
                    price_change=_signed(price_change),
                    buckets=len(buckets),
                ),
                "notes": [loc.t("method.attribute")],
            }
        except _BadInput as exc:
            return exc.payload(loc)
        except UpstreamError as exc:
            return _failure(loc, exc, target)
        except Exception as exc:  # noqa: BLE001
            return _internal(loc, exc)

    @mcp.tool(
        name="positioning",
        description=loc.t("tool.positioning.description"),
        annotations=READ_ONLY,
    )
    async def positioning(
        symbol: Annotated[str, described("param.symbol")],
        period: Annotated[str, described("param.period")] = DEFAULT_PERIOD,
        limit: Annotated[int | str, described("param.limit")] = 100,
    ) -> dict[str, Any]:
        """Who is crowded: ratios, taker flow, funding and basis, measured."""
        try:
            target = _symbol_arg(symbol, loc)
            interval = _period_arg(period, loc)
            count = _limit_arg(limit, 100, MAX_LIMIT, loc)
            entry = await exchange.resolve(target)
            name = entry["symbol"]

            # Seven independent reads: awaiting them one by one would cost seven
            # round trips, and the exchange is happy to answer them at once.
            accounts, top_accounts, top_positions, taker, mark_payload, basis_rows, funding_rows = (
                await asyncio.gather(
                    exchange.ratio("accounts", name, interval, count),
                    exchange.ratio("top_accounts", name, interval, count),
                    exchange.ratio("top_positions", name, interval, count),
                    exchange.taker(name, interval, count),
                    exchange.mark(name),
                    exchange.basis(name, interval, min(count, 30)),
                    exchange.funding(name, 3),
                )
            )
            if not accounts and not taker:
                raise UpstreamError("no_data", name)

            def block(rows: Sequence[dict[str, Any]], field: str = "longShortRatio") -> dict[str, Any]:
                series = ratio_series(rows, field)
                latest = series[-1] if series else 0.0
                return {
                    "now": round(latest, 4),
                    "average": round(sum(series) / len(series), 4) if series else 0.0,
                    "min": round(min(series), 4) if series else 0.0,
                    "max": round(max(series), 4) if series else 0.0,
                    "percentile": liq.percentile_rank(series, latest),
                    "points": len(series),
                }

            def share(rows: Sequence[dict[str, Any]]) -> float:
                last = rows[-1] if rows else {}
                return round(liq.number(last.get("longAccount")), 4)

            taker_series = ratio_series(taker, "buySellRatio")
            crowding = liq.crowding(
                ratio_series(accounts),
                ratio_series(top_accounts),
                ratio_series(top_positions),
                taker_series,
            )
            signals = [
                loc.t(f"crowd.signal.{signal['metric']}", **{
                    "now": f"{signal['now']:.4f}",
                    "average": f"{signal['average']:.4f}",
                    "tilt": _signed(signal["tilt_pct"], 2),
                })
                for signal in crowding["signals"]
            ]
            funding_rate = liq.number(mark_payload.get("lastFundingRate"))
            basis_rate = liq.number((basis_rows[-1] or {}).get("basisRate")) if basis_rows else 0.0
            taker_now = taker_series[-1] if taker_series else 0.0

            return {
                "status": "ok",
                "as_of": now().isoformat(),
                "symbol": name,
                "period": interval,
                "mark_price": liq.round_price(liq.number(mark_payload.get("markPrice"))),
                "funding": {
                    "rate_pct": round(funding_rate * 100.0, 5),
                    "next_in_minutes": _minutes_until(
                        liq.number(mark_payload.get("nextFundingTime")), now()
                    ),
                    "history": [
                        {
                            "at": _iso(liq.number(row.get("fundingTime"))),
                            "rate_pct": round(liq.number(row.get("fundingRate")) * 100.0, 5),
                        }
                        for row in funding_rows
                    ],
                },
                "basis": {
                    "rate_pct": round(basis_rate * 100.0, 5),
                    "index_price": liq.round_price(liq.number((basis_rows[-1] or {}).get("indexPrice"))) if basis_rows else None,
                },
                "ratios": {
                    "accounts": {**block(accounts), "long_share": share(accounts)},
                    "top_accounts": {**block(top_accounts), "long_share": share(top_accounts)},
                    "top_positions": {**block(top_positions), "long_share": share(top_positions)},
                },
                "taker": {
                    **block(taker, "buySellRatio"),
                    "buy_share": round(taker_now / (1.0 + taker_now), 4) if taker_now else 0.0,
                },
                "crowding": {
                    "verdict": crowding["verdict"],
                    "verdict_note": loc.t(f"verdict.{crowding['verdict']}"),
                    "score": crowding["score"],
                    "confidence": crowding["confidence"],
                    "confidence_note": loc.t(f"confidence.{crowding['confidence']}"),
                    "signals": signals,
                },
                "summary_line": loc.t(
                    "msg.pos_summary",
                    symbol=name,
                    verdict=loc.t(f"verdict.{crowding['verdict']}"),
                    score=_signed(crowding["score"]),
                    funding=_signed(liq.round_price(funding_rate * 100.0)),
                    taker=f"{taker_now:.4f}" if taker_now else "—",
                ),
            }
        except _BadInput as exc:
            return exc.payload(loc)
        except UpstreamError as exc:
            return _failure(loc, exc, target)
        except Exception as exc:  # noqa: BLE001
            return _internal(loc, exc)

    @mcp.tool(
        name="list_symbols",
        description=loc.t("tool.list_symbols.description"),
        annotations=READ_ONLY,
    )
    async def list_symbols(
        query: Annotated[str | None, described("param.query")] = None,
        sort: Annotated[str, described("param.sort")] = "volume",
        limit: Annotated[int | str, described("param.limit")] = LIST_DEFAULT,
    ) -> dict[str, Any]:
        """Search the tradable perpetuals before mapping one of them."""
        try:
            text = str(query or "").strip().upper()
            order = _sort_arg(sort, loc)
            count = _limit_arg(limit, LIST_DEFAULT, LIST_MAX, loc)

            table = await exchange.contracts() or await exchange.symbols()
            tickers = {
                str(row.get("symbol")): row
                for row in await exchange.tickers()
                if isinstance(row, dict)
            }
            rows: list[dict[str, Any]] = []
            for symbol in table:
                ticker = tickers.get(symbol)
                if ticker is None:
                    # A contract with a mark price but no 24h ticker is not tradable.
                    continue
                base = str(symbol[:-4]) if symbol.endswith("USDT") else symbol
                if text and text not in symbol and text not in base.upper():
                    continue
                rows.append(
                    {
                        "symbol": symbol,
                        "base_asset": base,
                        "quote_asset": "USDT",
                        "price": liq.round_price(liq.number(ticker.get("lastPrice"))),
                        "change_24h_pct": round(liq.number(ticker.get("priceChangePercent")), 3),
                        "quote_volume_24h": round(liq.number(ticker.get("quoteVolume")), 2),
                        "trades_24h": int(liq.number(ticker.get("count"))),
                    }
                )

            if order == "volume":
                rows.sort(key=lambda item: item["quote_volume_24h"], reverse=True)
            elif order == "change":
                rows.sort(key=lambda item: item["change_24h_pct"], reverse=True)
            elif order == "price":
                rows.sort(key=lambda item: item["price"], reverse=True)
            else:
                rows.sort(key=lambda item: item["symbol"])

            return {
                "status": "ok",
                "as_of": now().isoformat(),
                "query": text or None,
                "sort": order,
                "total": len(rows),
                "returned": min(len(rows), count),
                "symbols": rows[:count],
            }
        except _BadInput as exc:
            return exc.payload(loc)
        except UpstreamError as exc:
            return _upstream(loc, exc)
        except Exception as exc:  # noqa: BLE001
            return _internal(loc, exc)

    return mcp


def main() -> None:
    import os

    transport = (os.environ.get("MCP_TRANSPORT") or "stdio").strip().lower()
    server = build_server()
    if transport in ("stdio", ""):
        server.run("stdio")
    elif transport == "sse":
        server.run("sse")
    elif transport in ("http", "streamable-http", "streamable_http"):
        server.run("streamable-http")
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
