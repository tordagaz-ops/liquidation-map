"""Each tool, through a real MCP session, against a recorded exchange.

The fake never reaches the network, so these tests are about the contract: what
the client is told, what is refused before a request is made, and which sentences
come back in which language.
"""

from __future__ import annotations

import pytest

from helpers import FakeFutures, build_market, call, connected


async def test_map_returns_an_estimate_and_admits_its_assumptions():
    async with connected(FakeFutures()) as session:
        payload = await call(session, "liquidation_map", symbol="BTCUSDT")
    assert payload["status"] == "ok"
    assert payload["kind"] == "estimate"
    assert payload["window"]["mmr"] == 0.004
    assert payload["symbol"] == "BTCUSDT"
    assert len(payload["method"]) >= 6
    assert payload["coverage"]["buckets_used"] >= 1


async def test_map_puts_long_levels_below_the_mark_and_shorts_above_it():
    async with connected(FakeFutures()) as session:
        payload = await call(session, "liquidation_map", symbol="BTCUSDT", band_pct=15)
    mark = payload["mark_price"]
    assert payload["clusters"], "the default market must produce visible levels"
    for cluster in payload["clusters"]:
        if cluster["side"] == "long":
            assert cluster["price"] < mark
        else:
            assert cluster["price"] > mark
        assert abs(cluster["distance_pct"]) <= 15.0
        assert cluster["notional_usd"] > 0


async def test_map_accepts_leverage_as_a_list_a_csv_string_or_one_number():
    async with connected(FakeFutures()) as session:
        listed = await call(session, "liquidation_map", symbol="BTCUSDT", leverage=[5, 20])
        dotted = await call(session, "liquidation_map", symbol="BTCUSDT", leverage="5,20")
        single = await call(session, "liquidation_map", symbol="BTCUSDT", leverage=20)
    assert listed["leverage_tiers"] == [5, 20]
    assert dotted["leverage_tiers"] == [5, 20]
    assert single["leverage_tiers"] == [20]


@pytest.mark.parametrize("bogus", ["abc", "0", "-5", "1001", []])
async def test_map_refuses_leverage_that_could_not_exist(bogus):
    fake = FakeFutures()
    async with connected(fake) as session:
        payload = await call(session, "liquidation_map", symbol="BTCUSDT", leverage=bogus)
    assert payload["status"] == "error"
    assert payload["error"] == "invalid_leverage"
    assert "oi_history" not in fake.calls, "input was validated only after the exchange was called"


async def test_an_empty_leverage_string_means_use_the_default_tiers():
    async with connected(FakeFutures()) as session:
        payload = await call(session, "liquidation_map", symbol="BTCUSDT", leverage="")
    assert payload["status"] == "ok"
    assert payload["leverage_tiers"] == [10, 25, 50, 100]


@pytest.mark.parametrize(
    ("argument", "value", "code"),
    [
        ("band_pct", -1, "invalid_band"),
        ("band_pct", 101, "invalid_band"),
        ("cluster_pct", 0, "invalid_cluster"),
        ("mmr", 0.0, "invalid_mmr"),
        ("mmr", 0.9, "invalid_mmr"),
        ("period", "7m", "invalid_period"),
        ("limit", 0, "invalid_limit"),
    ],
)
async def test_map_refuses_parameters_outside_the_range_it_documents(argument, value, code):
    async with connected(FakeFutures()) as session:
        payload = await call(session, "liquidation_map", symbol="BTCUSDT", **{argument: value})
    assert payload["error"] == code
    assert payload["message"] and payload["message"] != code


async def test_an_unknown_symbol_is_refused_with_the_neighbours_it_knows():
    async with connected(FakeFutures()) as session:
        payload = await call(session, "liquidation_map", symbol="BTCUSDC")
    assert payload["error"] == "unknown_symbol"
    assert "BTCUSDC" in payload["message"]
    assert "BTCUSDT" in payload["near"]


async def test_a_symbol_with_no_buckets_says_no_data_instead_of_an_empty_map():
    empty = FakeFutures({"BTCUSDT": {"oi": [], "klines": [], "mark": 60000.0}})
    async with connected(empty) as session:
        payload = await call(session, "liquidation_map", symbol="BTCUSDT")
    assert payload["status"] == "error"
    assert payload["error"] == "no_data"
    assert "BTCUSDT" in payload["message"]


async def test_a_symbol_with_buckets_but_no_overlap_still_answers_with_a_note():
    short = FakeFutures(markets={"BTCUSDT": build_market([(2e8, 1.0)])})
    async with connected(short) as session:
        payload = await call(session, "liquidation_map", symbol="BTCUSDT")
    assert payload["status"] == "ok"
    assert payload["coverage"]["buckets_used"] == 0
    assert payload["totals"]["levels"] == 0
    assert payload["notes"], "an empty map must explain why it is empty"


async def test_an_unexpected_failure_comes_back_as_json_not_as_a_stack_trace():
    class Broken(FakeFutures):
        async def klines(self, symbol, period="1h", limit=30):
            raise RuntimeError("socket went for a walk")

    async with connected(Broken()) as session:
        payload = await call(session, "liquidation_map", symbol="BTCUSDT")
    assert payload["status"] == "error"
    assert payload["error"] == "internal_error"
    assert "socket" in payload["message"]


async def test_oi_history_marks_the_newest_bucket_as_still_forming():
    async with connected(FakeFutures()) as session:
        payload = await call(session, "open_interest_history", symbol="BTCUSDT", limit=5)
    points = payload["points"]
    assert len(points) == 5
    assert points[-1]["flow"] == "forming"
    assert points[-1]["flow_note"]
    assert all(point["flow"] != "forming" for point in points[:-1])


async def test_oi_history_points_run_oldest_first_and_share_the_summary_window():
    async with connected(FakeFutures()) as session:
        payload = await call(session, "open_interest_history", symbol="BTCUSDT", limit=6)
    stamps = [point["at"] for point in payload["points"]]
    assert stamps == sorted(stamps)
    summary = payload["summary"]
    assert summary["first_usd"] == pytest.approx(payload["points"][0]["open_interest_usd"])
    assert summary["last_usd"] == pytest.approx(payload["points"][-1]["open_interest_usd"])
    assert summary["flow"]["buckets_used"] >= 1


async def test_oi_history_refuses_a_limit_above_the_endpoint_maximum():
    async with connected(FakeFutures()) as session:
        payload = await call(session, "open_interest_history", symbol="BTCUSDT", limit=10_000)
    assert payload["status"] == "error"
    assert payload["error"] == "invalid_limit"
    assert "500" in payload["message"]


async def test_oi_history_at_the_maximum_returns_the_whole_window():
    many = FakeFutures(markets={"BTCUSDT": build_market([(1e7, 0.2)] * 600)})
    async with connected(many) as session:
        payload = await call(session, "open_interest_history", symbol="BTCUSDT", limit=500)
    assert len(payload["points"]) == 500


async def test_positioning_is_measured_and_keeps_the_ratio_it_was_built_from():
    ratios = {
        "accounts": [1.0] * 8 + [1.6],
        "top_accounts": [1.0] * 8 + [2.2],
        "top_positions": [1.0] * 8 + [1.4],
    }
    async with connected(FakeFutures(ratios=ratios, taker=[1.0] * 8 + [1.3])) as session:
        payload = await call(session, "positioning", symbol="BTCUSDT", limit=9)
    assert payload["status"] == "ok"
    assert payload["ratios"]["accounts"]["now"] == pytest.approx(1.6, abs=1e-4)
    assert payload["taker"]["now"] == pytest.approx(1.3, abs=1e-4)
    assert payload["funding"]["rate_pct"] == pytest.approx(0.01, abs=1e-6)
    assert isinstance(payload["funding"]["next_in_minutes"], int)
    assert payload["crowding"]["verdict"] in {"longs_crowded", "shorts_crowded", "balanced"}
    assert len(payload["crowding"]["signals"]) == 4
    assert payload["crowding"]["verdict_note"] and payload["crowding"]["confidence_note"]


async def test_positioning_refuses_to_guess_when_the_ratio_endpoints_are_empty():
    empty = FakeFutures(ratios={"accounts": [], "top_accounts": [], "top_positions": []},
                        taker=[])
    async with connected(empty) as session:
        payload = await call(session, "positioning", symbol="BTCUSDT")
    assert payload["status"] == "error"
    assert payload["error"] == "no_data"


async def test_list_symbols_filters_sorts_and_trims():
    tickers = [
        {"symbol": "BTCUSDT", "lastPrice": "60000", "priceChangePercent": "1.5",
         "quoteVolume": "900000000", "count": 900000},
        {"symbol": "ETHUSDT", "lastPrice": "3000", "priceChangePercent": "-2.5",
         "quoteVolume": "400000000", "count": 700000},
        {"symbol": "SOLUSDT", "lastPrice": "150", "priceChangePercent": "8.0",
         "quoteVolume": "100000000", "count": 300000},
    ]
    async with connected(FakeFutures(tickers=tickers)) as session:
        by_volume = await call(session, "list_symbols", limit=2)
        by_change = await call(session, "list_symbols", sort="change", limit=2)
        filtered = await call(session, "list_symbols", query="eth")
    assert [item["symbol"] for item in by_volume["symbols"]] == ["BTCUSDT", "ETHUSDT"]
    assert [item["symbol"] for item in by_change["symbols"]] == ["SOLUSDT", "BTCUSDT"]
    assert [item["symbol"] for item in filtered["symbols"]] == ["ETHUSDT"]
    assert by_volume["total"] == 3 and len(by_volume["symbols"]) == 2


async def test_list_symbols_refuses_a_sort_it_does_not_have():
    async with connected(FakeFutures()) as session:
        payload = await call(session, "list_symbols", sort="luck")
    assert payload["status"] == "error"
    assert payload["error"] == "invalid_sort"
    assert payload["message"]


async def test_the_summary_line_is_translated_but_the_numbers_are_not():
    async with connected(FakeFutures(), locale="en") as session:
        english = await call(session, "liquidation_map", symbol="BTCUSDT")
    async with connected(FakeFutures(), locale="ru") as session:
        russian = await call(session, "liquidation_map", symbol="BTCUSDT")
    assert english["summary_line"] != russian["summary_line"]
    assert "на" in russian["summary_line"]
    assert english["mark_price"] == russian["mark_price"]
    assert [item["price"] for item in english["clusters"]] == [
        item["price"] for item in russian["clusters"]
    ]


async def test_russian_prose_has_no_english_sentences_left_in_it():
    async with connected(FakeFutures(), locale="ru") as session:
        map_payload = await call(session, "liquidation_map", symbol="BTCUSDT")
        holes = await call(session, "open_interest_history", symbol="BTCUSDT", limit=4)
        position = await call(session, "positioning", symbol="BTCUSDT")
    sentences = [map_payload["summary_line"], *map_payload["method"], *map_payload["notes"]]
    sentences += [holes["summary_line"], position["crowding"]["verdict_note"]]
    sentences += position["crowding"]["signals"]
    for sentence in sentences:
        assert any("а" <= letter.lower() <= "я" for letter in sentence), sentence


async def test_every_locale_answers_with_the_same_shape():
    shapes = {}
    for locale in ("en", "es", "ru"):
        async with connected(FakeFutures(), locale=locale) as session:
            payload = await call(session, "liquidation_map", symbol="BTCUSDT")
        shapes[locale] = (tuple(sorted(payload)), payload["kind"], len(payload["clusters"]))
    assert len(set(shapes.values())) == 1
