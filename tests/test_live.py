"""Against Binance itself. Run with ``-m live``; never part of a normal run.

These tests assert facts about the exchange as much as about the server: that the
symbol table answers without a key, that open interest and klines share their
timestamps, and that the numbers the model consumes are in a sane range.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from helpers import call, live

pytestmark = pytest.mark.live

SYMBOL = "BTCUSDT"


async def test_the_symbol_table_answers_without_a_key():
    async with live() as session:
        payload = await call(session, "list_symbols", limit=5)
    assert payload["status"] == "ok"
    symbols = [item["symbol"] for item in payload["symbols"]]
    assert SYMBOL in symbols
    assert payload["total"] > 100
    assert all(item["quote_volume_24h"] > 0 for item in payload["symbols"])


async def test_a_map_on_bitcoin_is_an_estimate_with_pending_levels_both_sides():
    async with live() as session:
        payload = await call(session, "liquidation_map", symbol=SYMBOL, limit=120)
    assert payload["status"] == "ok"
    assert payload["kind"] == "estimate"
    assert payload["mark_price"] > 0
    assert payload["window"]["mmr"] == 0.004
    assert len(payload["method"]) == 7
    mark = payload["mark_price"]
    for cluster in payload["clusters"]:
        if cluster["side"] == "long":
            assert cluster["price"] < mark
        else:
            assert cluster["price"] > mark
        assert cluster["crossed"] is False
    assert 0.0 <= payload["coverage"]["attributed_share"] <= 1.0


async def test_open_interest_and_price_share_their_timestamps():
    async with live() as session:
        payload = await call(session, "open_interest_history", symbol=SYMBOL, limit=24)
    points = payload["points"]
    assert len(points) == 24
    assert points[-1]["flow"] == "forming", "the newest bucket is always partial"
    assert points[-1]["price"] > 0
    assert all(point["open_interest_usd"] > 0 for point in points)


async def test_positioning_returns_ratios_the_exchange_would_recognise():
    async with live() as session:
        payload = await call(session, "positioning", symbol=SYMBOL, limit=24)
    assert payload["status"] == "ok"
    for name in ("accounts", "top_accounts", "top_positions"):
        block = payload["ratios"][name]
        assert 0.0 < block["now"] < 100.0
        assert 0.0 <= block["percentile"] <= 100.0
    assert -1.0 < payload["funding"]["rate_pct"] < 1.0
    assert payload["taker"]["now"] > 0
    assert payload["crowding"]["verdict"] in {"longs_crowded", "shorts_crowded", "balanced"}
    assert len(payload["crowding"]["signals"]) == 4


async def test_a_four_hour_window_lands_on_four_hour_boundaries():
    async with live() as session:
        payload = await call(session, "open_interest_history", symbol=SYMBOL, period="4h", limit=12)
    assert payload["status"] == "ok"
    for point in payload["points"]:
        stamp = datetime.fromisoformat(point["at"])
        assert stamp.minute == 0 and stamp.second == 0, point["at"]
        assert stamp.hour % 4 == 0, point["at"]


async def test_a_symbol_that_does_not_exist_comes_back_with_neighbours():
    async with live() as session:
        payload = await call(session, "liquidation_map", symbol="NOTACOIN")
    assert payload["error"] == "unknown_symbol"
    assert payload["near"]
    assert all(item.endswith("USDT") for item in payload["near"])


async def test_the_whole_answer_survives_the_ru_switch():
    async with live("ru") as session:
        payload = await call(session, "liquidation_map", symbol=SYMBOL, limit=60)
    assert "на" in payload["summary_line"]
    assert all(any("а" <= letter.lower() <= "я" for letter in sentence)
               for sentence in payload["method"])
