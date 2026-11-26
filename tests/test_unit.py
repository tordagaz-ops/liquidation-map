"""The arithmetic, without a server and without a network.

Every number here is derived from a market the test builds itself, so a failure
points at the model rather than at Binance changing its mind about a field name.
"""

from __future__ import annotations

import re

import pytest

from mcp_liquidation_map import i18n, liq

from helpers import build_market, ratio_rows


# --- parsing and numbers --------------------------------------------------- #


def test_number_reads_exchange_strings():
    assert liq.number("1,234.5") == 1234.5
    assert liq.number("  $60_000 ") == 60000.0
    assert liq.number(7) == 7.0
    assert liq.number("") == 0.0
    assert liq.number(None) == 0.0
    assert liq.number(None, default=3.0) == 3.0
    assert liq.number("n/a", default=3.0) == 3.0


def test_number_refuses_non_finite_values():
    for bogus in ("nan", "inf", "-inf", float("nan"), float("inf")):
        assert liq.number(bogus) == 0.0
    assert liq.number(True) == 0.0


def test_round_price_keeps_significant_digits_for_tiny_prices():
    assert liq.round_price(0.000012345678) == pytest.approx(0.000012345678)
    assert liq.round_price(60000.123456) == pytest.approx(60000.123456)
    assert len(str(liq.round_price(0.000012345678)).split(".")[-1]) <= 12


def test_normalize_symbol_accepts_what_a_person_types():
    assert liq.normalize_symbol(" btc-usdt ") == "BTCUSDT"
    assert liq.normalize_symbol("btc") == "BTCUSDT"
    assert liq.normalize_symbol("eth/usd") == "ETHUSD"
    assert liq.normalize_symbol("1000pepe") == "1000PEPEUSDT"
    assert liq.normalize_symbol("BTCUSDTPERP") == "BTCUSDT"
    assert liq.normalize_symbol("") == ""


# --- the liquidation price ------------------------------------------------ #


def test_liquidation_price_uses_maintenance_margin_not_a_textbook_1_leverage():
    assert liq.liquidation_price(60000, 10, liq.SIDE_LONG) == pytest.approx(54024.0)
    assert liq.liquidation_price(60000, 10, liq.SIDE_SHORT) == pytest.approx(65976.0)


def test_liquidation_price_is_zero_when_unleveraged_or_nonsense():
    # At 1x nothing can be liquidated in any practical sense, and a zero entry
    # price is not a position, so the model answers 0 instead of inventing a level.
    assert liq.liquidation_price(60000, 1, liq.SIDE_LONG) == 0.0
    assert liq.liquidation_price(60000, 0.5, liq.SIDE_LONG) == 0.0
    assert liq.liquidation_price(0, 10, liq.SIDE_LONG) == 0.0


def test_liquidation_price_at_two_times_is_half_the_margin_away():
    assert liq.liquidation_price(60000, 2, liq.SIDE_LONG) == pytest.approx(30120.0)
    assert liq.liquidation_price(60000, 1_000_000, liq.SIDE_LONG) == pytest.approx(59999.99976)


# --- attributing the change in open interest ------------------------------- #


def test_attribute_labels_each_of_the_four_flows():
    market = build_market([(2e8, 1.0), (1e8, -1.0), (-1.5e8, 1.0), (-2e8, -1.0)])
    buckets = liq.attribute(market["oi"], market["klines"], skip_last=False)
    assert [item.side for item in buckets] == [
        "",  # the first row has nothing to compare against
        "long_added",
        "short_added",
        "short_closed",
        "long_closed",
    ]
    assert [item.opening for item in buckets] == [False, True, True, False, False]


def test_the_newest_bucket_is_forming_not_an_entry():
    market = build_market([(2e8, 1.0), (2e8, 1.0), (2e8, 1.0)])
    settled = liq.attribute(market["oi"], market["klines"])
    assert settled[-1].side == "forming"
    assert not settled[-1].opening
    naive = liq.attribute(market["oi"], market["klines"], skip_last=False)
    assert naive[-1].side == "long_added"


def test_a_move_below_the_threshold_is_unclear():
    market = build_market([(2e8, 0.01), (2e8, 1.0)])
    buckets = liq.attribute(market["oi"], market["klines"], skip_last=False, min_move_pct=0.05)
    assert buckets[1].side == "unclear"


def test_a_flow_too_small_to_matter_is_reported_as_no_change():
    market = build_market([(1e3, 1.0), (2e8, 1.0)])
    buckets = liq.attribute(market["oi"], market["klines"], skip_last=False, min_flow_share=0.002)
    # A round lot that rounds away is flat, not "unclear": there is nothing to
    # attribute, and calling it unclear would inflate the unclear share.
    assert buckets[1].side == ""
    split = liq.flow_split(buckets)
    assert split["attributed_usd"] == pytest.approx(2e8)
    assert split["unclear_flow_usd"] == pytest.approx(1e3)


def test_a_bucket_without_a_matching_kline_is_unclear_not_guessed():
    market = build_market([(2e8, 1.0), (2e8, 1.0), (2e8, 1.0)])
    without_middle = [row for index, row in enumerate(market["klines"]) if index != 2]
    buckets = liq.attribute(market["oi"], without_middle, skip_last=False)
    # No traded price for that hour: the flow is real but its direction is not,
    # so it lands in the unclear share instead of being assigned a made-up sign.
    assert buckets[2].price == 0.0
    assert buckets[2].side == "unclear"
    assert liq.flow_split(buckets)["unclear_flow_usd"] == pytest.approx(2e8)


def test_price_comes_from_the_traded_average_not_the_close():
    market = build_market([(2e8, 1.0)])
    buckets = liq.attribute(market["oi"], market["klines"], skip_last=False)
    assert buckets[1].price == pytest.approx(market["oi"][1]["sumOpenInterestValue"] /
                                             market["oi"][1]["sumOpenInterest"])


# --- clusters ------------------------------------------------------------- #


def test_clusters_place_each_leverage_at_its_own_distance():
    market = build_market([(2e8, 1.0), (1.5e8, 1.0)])
    buckets = liq.attribute(market["oi"], market["klines"])
    clusters = liq.estimate_clusters(buckets, market["mark"], leverages=(10, 25, 50, 100))
    distances = {item.leverage: item.distance_pct(market["mark"]) for item in clusters}
    assert set(distances) == {10, 25, 50, 100}
    assert distances[10] < distances[25] < distances[50] < distances[100]
    assert all(item.side == liq.SIDE_LONG for item in clusters)


def test_two_entries_on_the_same_side_share_a_level_when_they_are_close():
    market = build_market([(2e8, 1.0), (2e8, 0.5), (1e8, 0.4)])
    buckets = liq.attribute(market["oi"], market["klines"])
    loose = liq.estimate_clusters(buckets, market["mark"], leverages=(10,), cluster_pct=10.0)
    tight = liq.estimate_clusters(buckets, market["mark"], leverages=(10,), cluster_pct=0.01)
    assert len(loose) == 1 and loose[0].entries == 2
    assert len(tight) == 2


def test_clusters_outside_the_band_are_not_shown():
    market = build_market([(2e8, 1.0), (1.5e8, 1.0)])
    buckets = liq.attribute(market["oi"], market["klines"])
    inside = liq.estimate_clusters(buckets, market["mark"], leverages=(2,), band_pct=15.0)
    outside = liq.estimate_clusters(buckets, market["mark"], leverages=(2,), band_pct=60.0)
    assert inside == []
    assert len(outside) == 1


def test_clusters_are_ordered_by_size():
    market = build_market([(3e8, 1.0), (0.5e8, 1.0)])
    buckets = liq.attribute(market["oi"], market["klines"])
    clusters = liq.estimate_clusters(buckets, market["mark"], leverages=(10, 25))
    notionals = [item.notional for item in clusters]
    assert notionals == sorted(notionals, reverse=True)


def test_summarize_names_the_nearest_level_on_each_side():
    market = build_market([(2e8, 1.0), (1e8, -1.0), (1e8, 0.5)])
    buckets = liq.attribute(market["oi"], market["klines"])
    clusters = liq.estimate_clusters(buckets, market["mark"], leverages=(10, 25, 50))
    summary = liq.summarize(clusters, market["mark"])
    assert summary["nearest_long"]["distance_pct"] < 0
    assert summary["nearest_short"]["distance_pct"] > 0
    assert summary["nearest_long"]["price"] < market["mark"]
    assert summary["nearest_short"]["price"] > market["mark"]
    assert summary["levels"] == len(clusters)
    assert summary["long_usd"] > 0 and summary["short_usd"] > 0


def test_summarize_of_an_empty_map_says_so_instead_of_dividing_by_zero():
    summary = liq.summarize([], 60000.0)
    assert summary["levels"] == 0
    assert summary["long_usd"] == 0 and summary["short_usd"] == 0
    assert summary["nearest_long"] is None and summary["nearest_short"] is None


# --- crowding ------------------------------------------------------------- #


def flat(values: list[float], last: float) -> list[float]:
    return values + [last]


def test_crowding_spots_a_long_crowd_and_says_how_confident_it_is():
    result = liq.crowding(flat([1.0] * 9, 1.6), flat([1.0] * 9, 2.2), flat([1.0] * 9, 1.4),
                          flat([1.0] * 9, 1.3))
    assert result["verdict"] == "longs_crowded"
    assert result["score"] > 0
    assert result["confidence"] in liq.CONFIDENCES
    assert [item["metric"] for item in result["signals"]] == list(liq.CROWD_METRICS)


def test_crowding_spots_a_short_crowd():
    result = liq.crowding(flat([1.0] * 9, 0.5), flat([1.0] * 9, 0.6), flat([1.0] * 9, 0.7),
                          flat([1.0] * 9, 0.6))
    assert result["verdict"] == "shorts_crowded"
    assert result["score"] < 0


def test_crowding_is_balanced_on_a_window_that_never_moved():
    result = liq.crowding([1.0] * 10, [1.0] * 10, [1.0] * 10, [1.0] * 10)
    assert result["verdict"] == "balanced"
    assert result["score"] == 0.0
    assert result["confidence"] == "low"


def test_crowding_without_any_series_does_not_invent_a_verdict():
    result = liq.crowding([], [], [], [])
    assert result["verdict"] == "balanced"
    assert result["signals"] == []


def test_crowding_weights_accounts_above_a_single_taker_print():
    accounts_only = liq.crowding(flat([1.0] * 9, 1.3), [], [], [])
    taker_only = liq.crowding([], [], [], flat([1.0] * 9, 1.3))
    assert accounts_only["score"] > taker_only["score"]


# --- coverage and percentiles --------------------------------------------- #


def test_flow_split_counts_only_the_entries_it_can_name():
    market = build_market([(2e8, 1.0), (1e8, -0.7), (-1.5e8, 0.7), (2e8, 1.0)])
    buckets = liq.attribute(market["oi"], market["klines"])
    split = liq.flow_split(buckets)
    assert split["buckets_used"] == 2
    assert split["attributed_usd"] == pytest.approx(3e8)
    assert split["total_flow_usd"] == pytest.approx(4.5e8)
    assert split["attributed_share"] == pytest.approx(3e8 / 4.5e8, abs=1e-4)


def test_flow_split_ignores_the_forming_bucket_in_both_sides_of_the_ratio():
    market = build_market([(2e8, 1.0), (2e8, 1.0)])
    split = liq.flow_split(liq.attribute(market["oi"], market["klines"]))
    assert split["total_flow_usd"] == pytest.approx(2e8)


def test_percentile_rank_answers_50_for_a_window_with_no_spread():
    assert liq.percentile_rank([1.0] * 5, 1.0) == 50.0
    assert liq.percentile_rank([1, 2, 3, 4], 4.0) == 100.0
    assert liq.percentile_rank([1, 2, 3, 4], 1.0) == 25.0
    assert liq.percentile_rank([], 2.0) == 0.0


def test_ratio_rows_agree_with_the_ratio_they_carry():
    rows = ratio_rows([2.0, 0.5])
    assert rows[0]["longAccount"] == pytest.approx(2.0 / 3.0, abs=1e-4)
    assert rows[1]["longAccount"] == pytest.approx(1.0 / 3.0, abs=1e-4)


# --- the catalogue -------------------------------------------------------- #


def test_every_flow_and_verdict_has_a_sentence_in_every_language():
    keys = [f"flow.{code}" for code in liq.FLOWS]
    keys += [f"verdict.{code}" for code in liq.VERDICTS]
    keys += [f"confidence.{code}" for code in liq.CONFIDENCES]
    keys += [f"crowd.signal.{code}" for code in liq.CROWD_METRICS]
    for locale in i18n.SUPPORTED_LOCALES:
        for key in keys:
            sentence = i18n.Locale(locale).t(key)
            assert sentence != key, f"{locale} has no sentence for {key}"
            assert sentence.strip(), f"{locale} has an empty sentence for {key}"


def test_every_language_carries_the_same_keys_with_the_same_placeholders():
    catalogue = i18n.MESSAGES
    reference = set(catalogue[i18n.DEFAULT_LOCALE])
    for locale in i18n.SUPPORTED_LOCALES:
        assert set(catalogue[locale]) == reference, f"{locale} has a different key set"

    def holes(text: str) -> set[str]:
        return set(re.findall(r"{(\w+)}", text))

    for key, text in catalogue[i18n.DEFAULT_LOCALE].items():
        for locale in i18n.SUPPORTED_LOCALES:
            assert holes(catalogue[locale][key]) == holes(text), f"{locale}/{key} placeholders differ"


def test_no_sentence_survives_without_being_translated():
    english = i18n.MESSAGES[i18n.DEFAULT_LOCALE]
    russian = i18n.MESSAGES["ru"]
    shared = [key for key, text in english.items() if russian.get(key) == text and len(text) > 25]
    # Numbers, symbol names and format fragments may legitimately coincide; a
    # whole sentence that is byte-identical in two languages is a missed row.
    assert not shared, f"untranslated in ru: {shared[:5]}"


def test_localized_rendering_keeps_numbers_intact():
    sentence = i18n.Locale("ru").t("msg.map_summary", symbol="BTCUSDT", mark="60,000",
                                 band="15", levels="8", long="1.00B", short="0.50B",
                                 long_price="54,024", long_distance="-9.96",
                                 short_price="65,976", short_distance="9.96")
    assert "BTCUSDT" in sentence and "60,000" in sentence
    assert "54,024 (-9.96%)" in sentence and "65,976 (9.96%)" in sentence
    assert "{" not in sentence
