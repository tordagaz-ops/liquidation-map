"""The estimate itself, as pure functions.

Binance stopped publishing force orders (`fapi/v1/allForceOrders` answers 404),
so there is no way to report exchange-confirmed liquidations. What *is* public
is the open-interest series and the price series at the same resolution. Their
joint move is the only honest signal available:

    open interest rises while price rises  -> longs opened near that price
    open interest rises while price falls  -> shorts opened near that price
    open interest falls while price rises  -> shorts closed (not a liquidation)
    open interest falls while price falls  -> longs closed (often a liquidation)

For every bucket where positions were *opened*, the bucket's volume-weighted
price is used as the entry, and the price at which that entry would be
liquidated at a given leverage is arithmetic. Clusters of those prices are an
estimate of where stops sit — labelled as an estimate everywhere it is returned.

Nothing in this module touches the network: it takes the two series Binance
already gave us and returns numbers, so the model can be tested on a fixed
record instead of on a moving market.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

__all__ = [
    "SIDE_LONG",
    "SIDE_SHORT",
    "FLOWS",
    "VERDICTS",
    "CONFIDENCES",
    "CROWD_METRICS",
    "INTERVALS",
    "MAX_LIMIT",
    "DEFAULT_MMR",
    "Bucket",
    "Cluster",
    "normalize_symbol",
    "number",
    "round_price",
    "liquidation_price",
    "klines_to_series",
    "oi_rows_to_series",
    "attribute",
    "estimate_clusters",
    "summarize",
    "percentile_rank",
    "crowding",
    "flow_split",
]

SIDE_LONG = "long"
SIDE_SHORT = "short"

#: Every flow code a bucket can carry. ``flat`` means "no measurable change"
#: and is what an empty side renders as; the catalogue has a sentence for each.
FLOWS = ("forming", "long_added", "short_added", "short_closed", "long_closed", "unclear", "flat")

#: Crowding verdicts, worst case for crowded longs first.
VERDICTS = ("longs_crowded", "shorts_crowded", "balanced")

#: How much of the window supports the verdict.
CONFIDENCES = ("high", "medium", "low")

#: The four inputs the crowding score is built from.
CROWD_METRICS = ("accounts", "top_traders", "top_positions", "taker")

#: Binance futures data endpoints accept exactly these intervals.
INTERVALS = ("5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d")

#: `/futures/data/*` refuses anything above 500 rows.
MAX_LIMIT = 500

#: Maintenance margin ratio, tier 1. Binance raises it with position size, and
#: the bracket table needs a signed request, so the smallest tier is assumed.
DEFAULT_MMR = 0.004


def number(value: Any, default: float = 0.0) -> float:
    """Parse an upstream number without letting ``nan`` or ``inf`` through."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        text = str(value).strip().replace(",", "").replace("_", "").replace("$", "")
        if not text or text.lower() in {"nan", "inf", "-inf", "+inf", "none", "null"}:
            return default
        try:
            result = float(text)
        except ValueError:
            return default
    if math.isnan(result) or math.isinf(result):
        return default
    return result


def round_price(value: float) -> float:
    """Ten significant digits: enough for PEPE, short enough for JSON."""
    return float(f"{value:.10g}")


def normalize_symbol(text: str) -> str:
    """Turn ``btc/usdt``, ``BTC-USDT`` or ``btc`` into ``BTCUSDT``.

    Anything with an explicit quote is kept as written; a bare base is assumed to
    be quoted in USDT, which is how the exchange names the overwhelming majority
    of its perpetuals.
    """
    cleaned = str(text or "").strip().upper().replace(" ", "")
    for separator in ("/", "-", "_", ":"):
        cleaned = cleaned.replace(separator, "")
    if not cleaned:
        return ""
    # "BTCPERP" and "BTCUSDTPERP" are the same contract as "BTCUSDT".
    for suffix in ("PERPETUAL", "PERP"):
        if cleaned.endswith(suffix) and len(cleaned) > len(suffix):
            cleaned = cleaned[: -len(suffix)]
    for quote in ("USDT", "USDC", "BUSD", "USD"):
        if cleaned.endswith(quote) and len(cleaned) > len(quote):
            return cleaned
    return f"{cleaned}USDT"


# --------------------------------------------------------------------------- #
# series
# --------------------------------------------------------------------------- #

@dataclass(slots=True)
class Bucket:
    """One interval of open interest, with what happened to it."""

    at: int
    price: float
    notional: float
    delta: float = 0.0
    side: str = ""
    opening: bool = False
    change_pct: float = 0.0

    def as_dict(self, moment: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "at": moment,
            "price": round_price(self.price) if self.price else None,
            "open_interest_usd": round(self.notional, 2),
            "delta_usd": round(self.delta, 2),
            "change_pct": round(self.change_pct, 3),
            "flow": self.side or "flat",
        }
        return payload


@dataclass(slots=True)
class Cluster:
    """A price level where several estimated entries would be liquidated."""

    price: float
    side: str
    leverage: int
    notional: float
    entries: int = 1
    crossed: bool = False

    def distance_pct(self, mark: float) -> float:
        if not mark:
            return 0.0
        return (self.price - mark) / mark * 100.0

    def as_dict(self, mark: float) -> dict[str, Any]:
        return {
            "price": round_price(self.price),
            "side": self.side,
            "leverage": self.leverage,
            "notional_usd": round(self.notional, 2),
            "entries": self.entries,
            "distance_pct": round(self.distance_pct(mark), 3),
            "crossed": self.crossed,
        }


def klines_to_series(rows: Sequence[Sequence[Any]]) -> list[dict[str, float]]:
    """Decode ``/fapi/v1/klines`` into the fields the model needs."""
    series: list[dict[str, float]] = []
    for row in rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 8:
            continue
        open_time = number(row[0])
        volume = number(row[5])
        quote_volume = number(row[7])
        close = number(row[4])
        if not open_time or not close:
            continue
        vwap = quote_volume / volume if volume else close
        series.append(
            {
                "at": open_time,
                "open": number(row[1]),
                "high": number(row[2]),
                "low": number(row[3]),
                "close": close,
                "volume": volume,
                "quote_volume": quote_volume,
                "vwap": vwap,
                "taker_buy_quote": number(row[10]) if len(row) > 10 else 0.0,
                "trades": number(row[8]),
            }
        )
    return series


def oi_rows_to_series(rows: Sequence[dict[str, Any]]) -> list[dict[str, float]]:
    """Decode ``/futures/data/openInterestHist`` (contracts and USD)."""
    series: list[dict[str, float]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        at = number(row.get("timestamp"))
        if not at:
            continue
        series.append(
            {
                "at": at,
                "contracts": number(row.get("sumOpenInterest")),
                "notional": number(row.get("sumOpenInterestValue")),
            }
        )
    return series


def _index_by_time(series: Iterable[dict[str, float]]) -> dict[int, dict[str, float]]:
    return {int(item["at"]): item for item in series}


def attribute(
    oi_rows: Sequence[dict[str, Any]],
    klines: Sequence[Sequence[Any]],
    *,
    min_move_pct: float = 0.05,
    min_flow_share: float = 0.002,
    skip_last: bool = True,
) -> list[Bucket]:
    """Join the two series and decide what each open-interest change was.

    ``min_move_pct`` is how far price has to move inside a bucket before the
    direction is trusted; ``min_flow_share`` drops changes smaller than this
    fraction of the mean notional, because rounding noise is not a position.
    ``skip_last`` leaves the newest bucket unattributed: it is still forming, so
    its open interest and its volume are both partial, and a half-hour of a
    four-hour bar is not an entry.
    """
    oi = oi_rows_to_series(oi_rows)
    if not oi:
        return []
    by_time = _index_by_time(klines_to_series(klines))

    mean_notional = statistics.fmean([item["notional"] for item in oi]) if oi else 0.0
    floor = mean_notional * min_flow_share

    buckets: list[Bucket] = []
    previous: float | None = None
    previous_price: float | None = None
    last_index = len(oi) - 1

    for index, item in enumerate(oi):
        at = int(item["at"])
        price_row = by_time.get(at) or {}
        price = float(price_row.get("vwap") or price_row.get("close") or 0.0)
        bucket = Bucket(at=at, price=price, notional=item["notional"])

        if previous is not None and previous_price:
            bucket.delta = item["notional"] - previous
            bucket.change_pct = (
                (bucket.notional - previous) / previous * 100.0 if previous else 0.0
            )
            move = (price - previous_price) / previous_price * 100.0 if price else 0.0
            forming = skip_last and index == last_index
            if forming:
                bucket.side = "forming"
            elif abs(bucket.delta) >= floor and price:
                if bucket.delta > 0 and move > min_move_pct:
                    bucket.side = "long_added"
                elif bucket.delta > 0 and move < -min_move_pct:
                    bucket.side = "short_added"
                elif bucket.delta < 0 and move > min_move_pct:
                    bucket.side = "short_closed"
                elif bucket.delta < 0 and move < -min_move_pct:
                    bucket.side = "long_closed"
                else:
                    bucket.side = "unclear"
                bucket.opening = bucket.side in {"long_added", "short_added"}
            elif abs(bucket.delta) >= floor:
                bucket.side = "unclear"

        buckets.append(bucket)
        previous = item["notional"]
        if price:
            previous_price = price

    return buckets


# --------------------------------------------------------------------------- #
# the model
# --------------------------------------------------------------------------- #

def liquidation_price(entry: float, leverage: float, side: str, mmr: float = DEFAULT_MMR) -> float:
    """Price at which an isolated position opened at ``entry`` is closed out.

    ``liq = entry * (1 -/+ (1 - mmr) / leverage)`` — the maintenance margin is
    the part the position is allowed to keep before it is closed.
    """
    if entry <= 0 or leverage <= 1:
        return 0.0
    keep = (1.0 - mmr) / float(leverage)
    if side == SIDE_LONG:
        return max(entry * (1.0 - keep), 0.0)
    return entry * (1.0 + keep)


def _merge(sorted_items: list[Cluster], tolerance_pct: float) -> list[Cluster]:
    """Single-linkage merge of nearby levels, newest notional on top."""
    merged: list[Cluster] = []
    for item in sorted_items:
        if merged:
            last = merged[-1]
            if last.side == item.side and last.leverage == item.leverage and last.crossed == item.crossed:
                gap = abs(item.price - last.price) / last.price * 100.0 if last.price else 99.0
                if gap <= tolerance_pct:
                    total = last.notional + item.notional
                    if total:
                        last.price = (last.price * last.notional + item.price * item.notional) / total
                    last.notional = total
                    last.entries += item.entries
                    continue
        merged.append(item)
    return merged


def estimate_clusters(
    buckets: Sequence[Bucket],
    mark: float,
    *,
    leverages: Sequence[int] = (10, 25, 50, 100),
    mmr: float = DEFAULT_MMR,
    cluster_pct: float = 0.25,
    band_pct: float = 15.0,
) -> list[Cluster]:
    """Every opening bucket, at every leverage, clustered by liquidation price.

    Only levels inside ``band_pct`` of the mark price are kept: a liquidation
    estimate fifteen percent away is already a different market.
    """
    if not buckets or mark <= 0:
        return []
    raw: list[Cluster] = []
    for bucket in buckets:
        if not bucket.opening or bucket.price <= 0:
            continue
        side = SIDE_LONG if bucket.side == "long_added" else SIDE_SHORT
        for leverage in leverages:
            price = liquidation_price(bucket.price, leverage, side, mmr)
            if price <= 0:
                continue
            distance = abs((price - mark) / mark * 100.0)
            if distance > band_pct:
                continue
            crossed = price >= mark if side == SIDE_LONG else price <= mark
            raw.append(
                Cluster(
                    price=price,
                    side=side,
                    leverage=int(leverage),
                    notional=bucket.delta,
                    crossed=crossed,
                )
            )

    raw.sort(key=lambda item: (item.side, item.leverage, item.price))
    merged = _merge(raw, cluster_pct)
    merged.sort(key=lambda item: item.notional, reverse=True)
    return merged


def summarize(
    clusters: Sequence[Cluster],
    mark: float,
    *,
    band_pct: float = 15.0,
) -> dict[str, Any]:
    """Totals, the nearest heavy level on each side, and the overhang ratio.

    Levels the mark price has already gone through are excluded from every total:
    those positions are liquidated, so the money is no longer sitting there.
    """
    live = [item for item in clusters if not item.crossed]
    long_usd = sum(item.notional for item in live if item.side == SIDE_LONG)
    short_usd = sum(item.notional for item in live if item.side == SIDE_SHORT)

    longs = [item for item in live if item.side == SIDE_LONG and item.price < mark]
    shorts = [item for item in live if item.side == SIDE_SHORT and item.price > mark]

    def nearest(items: Sequence[Cluster]) -> dict[str, Any] | None:
        if not items:
            return None
        closest = min(items, key=lambda item: abs(item.distance_pct(mark)))
        return closest.as_dict(mark)

    magnet = None
    if live:
        # Heavy *and* close: a level far away is not where price is going next.
        best = max(
            live,
            key=lambda item: item.notional / (abs(item.distance_pct(mark)) + 0.5),
        )
        magnet = {
            **best.as_dict(mark),
            # A ranking only: notional per percent of distance, so a heavy level
            # just under the price outranks a heavier one far away. Not a dollar figure.
            "weight": round(best.notional / (abs(best.distance_pct(mark)) + 0.5), 0),
        }

    overhang = round(long_usd / short_usd, 4) if short_usd else None
    return {
        "long_usd": round(long_usd, 2),
        "short_usd": round(short_usd, 2),
        "long_share": round(long_usd / (long_usd + short_usd), 4) if long_usd + short_usd else 0.0,
        "overhang": overhang,
        "nearest_long": nearest(longs),
        "nearest_short": nearest(shorts),
        "magnet": magnet,
        "band_pct": band_pct,
        "levels": len(live),
        "crossed": len(clusters) - len(live),
    }


# --------------------------------------------------------------------------- #
# positioning, which is measured rather than estimated
# --------------------------------------------------------------------------- #

def percentile_rank(values: Sequence[float], value: float) -> float:
    """Share of the window at or below ``value``, as a percentage.

    A window with no spread says nothing about the percentile, so it answers 50
    rather than 100 — otherwise a perfectly flat ratio would read as an extreme.
    """
    clean = [item for item in values if item == item]
    if not clean or not value:
        return 0.0
    low, high = min(clean), max(clean)
    if high == low:
        return 50.0
    below = sum(1 for item in clean if item <= value)
    return round(below / len(clean) * 100.0, 1)


def crowding(
    account_ratio: Sequence[float],
    top_ratio: Sequence[float],
    top_position_ratio: Sequence[float],
    taker_ratio: Sequence[float],
) -> dict[str, Any]:
    """Say which side is crowded, with the numbers that led there.

    Long/short *account* ratios count wallets, *position* ratios count notional:
    when wallets are long but notional is short, the crowd is small and the money
    is not — a distinction worth returning instead of one blended number.

    The verdict is arithmetic; the sentences are built by the caller, so this
    module never contains a word of English prose that a Russian caller could see.
    """
    def latest(values: Sequence[float]) -> float:
        return values[-1] if values else 0.0

    def average(values: Sequence[float]) -> float:
        return statistics.fmean(values) if values else 0.0

    signals: list[dict[str, Any]] = []
    score = 0.0

    for name, series, base_weight in (
        ("accounts", account_ratio, 0.35),
        ("top_traders", top_ratio, 0.25),
        ("top_positions", top_position_ratio, 0.25),
    ):
        now = latest(series)
        if not now:
            continue
        reference = average(series) or 1.0
        tilt = (now - reference) / reference * 100.0
        score += tilt * base_weight
        signals.append(
            {
                "metric": name,
                "now": round(now, 4),
                "average": round(reference, 4),
                "tilt_pct": round(tilt, 2),
            }
        )

    taker = latest(taker_ratio)
    if taker:
        reference = average(taker_ratio) or 1.0
        tilt = (taker - reference) / reference * 100.0
        score += tilt * 0.15
        signals.append(
            {
                "metric": "taker",
                "now": round(taker, 4),
                "average": round(reference, 4),
                "tilt_pct": round(tilt, 2),
            }
        )

    if score >= 10:
        verdict = "longs_crowded"
    elif score <= -10:
        verdict = "shorts_crowded"
    else:
        verdict = "balanced"

    strength = abs(score)
    confidence = "high" if strength >= 25 else "medium" if strength >= 10 else "low"

    return {
        "verdict": verdict,
        "score": round(score, 2),
        "confidence": confidence,
        "signals": signals,
    }


def flow_split(buckets: Sequence[Bucket]) -> dict[str, Any]:
    """How much of the open-interest flow the model could attribute.

    The newest bucket is still forming, so its partial delta is left out of both
    the numerator and the denominator instead of diluting the coverage figure.
    """
    settled = [item for item in buckets if item.side != "forming"]
    total = sum(abs(item.delta) for item in settled)
    attributed = sum(item.delta for item in settled if item.opening)
    unclear = sum(
        abs(item.delta) for item in settled if item.side in {"unclear"} or not item.side
    )
    return {
        "attributed_usd": round(attributed, 2),
        "total_flow_usd": round(total, 2),
        "unclear_flow_usd": round(unclear, 2),
        "attributed_share": round(attributed / total, 4) if total else 0.0,
        "buckets_used": sum(1 for item in settled if item.opening),
    }
