"""Bridge from air emissions accounts to emission inventories, on the offline pipeline run.

Expected figures are the values Eurostat published for 2024 (dataset updated 30 November
2026), copied from the data browser and rounded; gaps are worked out by hand from them.
"""

import re

import duckdb
import pytest

from eustats.cli import Paths


def query(paths: Paths, sql: str) -> list[tuple]:
    with duckdb.connect(str(paths.warehouse), read_only=True) as con:
        return con.execute(sql).fetchall()


@pytest.mark.parametrize(
    ("geo", "published", "gap", "gap_pct"),
    [
        ("EU27_2020", (3_285_738, 307_966, 85_288, -46_011, 3_017_049), 268_689, 8.9),
        ("IT", (375_884, 18_385, 4_941, 1_050, 363_490), 12_395, 3.4),
        # Accounts below inventories: fuel sold to non-residents weighs more.
        ("AT", (65_953, 6_031, 6_721, -6, 66_638), -685, -1.0),
    ],
)
def test_the_mart_puts_the_published_bridge_on_one_row_per_country_and_year(
    run, geo, published, gap, gap_pct
):
    [row] = query(
        run,
        "select accounts_total, residents_abroad, non_residents_on_territory, "
        "other_adjustments, inventory_total, gap, gap_pct_of_inventory "
        f"from marts.mart_emissions_bridge where geo = '{geo}' and time_period = 2024",
    )
    assert row[:5] == pytest.approx(published, abs=1)
    assert row[5] == pytest.approx(gap, abs=1)
    assert row[6] == pytest.approx(gap_pct, abs=0.05)


def flagged(paths: Paths, check: str, columns: str) -> list[tuple]:
    return query(paths, f"select {columns} from quality.{check} order by all")


def test_the_identity_holds_on_published_data(run):
    assert flagged(run, "assert_emissions_bridge_identity", "geo") == []


def test_a_broken_identity_stops_the_pipeline(run_with):
    # Published: 1049.75555 (Italy, 2024). Raised by exactly 2 thousand tonnes.
    exit_code, paths = run_with({("IT", "ADJ_SD", 2024): "1051.75555"})

    assert exit_code == 1
    [(geo, year, residual)] = flagged(
        paths, "assert_emissions_bridge_identity", "geo, time_period, residual"
    )
    assert (geo, year) == ("IT", 2024)
    assert residual == pytest.approx(2, abs=0.001)
    assert not (paths.docs / "quality-report.md").exists()


def test_the_sub_items_add_up_on_published_data(run):
    assert flagged(run, "assert_emissions_bridge_sub_items_add_up", "geo") == []


def test_sub_items_that_do_not_add_up_stop_the_pipeline(run_with):
    # Published: 3349.21707 (Italy 2024, air) and 1714.16559 (Netherlands 2023, land).
    exit_code, paths = run_with(
        {
            ("IT", "AEMIS_RES_ABR_ATR", 2024): "3350.21707",
            ("NL", "AEMIS_TER_NRES_LTR", 2023): "1709.16559",
        }
    )

    assert exit_code == 1
    first, second = flagged(
        paths,
        "assert_emissions_bridge_sub_items_add_up",
        "geo, time_period, parent_item, difference",
    )
    assert first[:3] == ("IT", 2024, "AEMIS_RES_ABR")
    assert first[3] == pytest.approx(1, abs=0.001)
    assert second[:3] == ("NL", 2023, "AEMIS_TER_NRES")
    assert second[3] == pytest.approx(-5, abs=0.001)


def test_completeness_reports_the_one_gap_in_the_published_data(run):
    # Ireland's bridge for 2008 has the two totals and the adjustments, but no residence items.
    assert flagged(run, "assert_emissions_bridge_is_complete", "geo, time_period, bridge_item") == [
        ("IE", 2008, "AEMIS_RES_ABR"),
        ("IE", 2008, "AEMIS_RES_ABR_ATR"),
        ("IE", 2008, "AEMIS_RES_ABR_FWTR"),
        ("IE", 2008, "AEMIS_RES_ABR_LTR"),
        ("IE", 2008, "AEMIS_RES_ABR_WTR"),
        ("IE", 2008, "AEMIS_TER_NRES"),
        ("IE", 2008, "AEMIS_TER_NRES_ATR"),
        ("IE", 2008, "AEMIS_TER_NRES_LTR"),
        ("IE", 2008, "AEMIS_TER_NRES_WTR"),
    ]


def test_missing_items_are_reported_without_stopping_the_pipeline(run_with):
    # One item emptied, one row dropped: neither may pass silently, nor count as a broken identity.
    exit_code, paths = run_with(
        {("MT", "ADJ_SD", 2024): "", ("EU27_2020", "AEMIS_TER_NRES", 2015): None}
    )

    assert exit_code == 0
    missing = flagged(paths, "assert_emissions_bridge_is_complete", "geo, time_period, bridge_item")
    assert ("MT", 2024, "ADJ_SD") in missing
    assert ("EU27_2020", 2015, "AEMIS_TER_NRES") in missing
    assert len(missing) == 9 + 2
    assert flagged(paths, "assert_emissions_bridge_identity", "geo") == []


BRIDGE_ITEMS = (
    "AEMIS_RES",
    "AEMIS_RES_ABR",
    "AEMIS_RES_ABR_FWTR",
    "AEMIS_RES_ABR_LTR",
    "AEMIS_RES_ABR_WTR",
    "AEMIS_RES_ABR_ATR",
    "AEMIS_TER_NRES",
    "AEMIS_TER_NRES_LTR",
    "AEMIS_TER_NRES_WTR",
    "AEMIS_TER_NRES_ATR",
    "ADJ_SD",
    "AEMIS_TER",
)


def test_a_year_left_with_only_lulucf_memo_items_is_missing_not_an_empty_row(run_with):
    _, paths = run_with({("IT", item, 2010): None for item in BRIDGE_ITEMS})

    [(rows,)] = query(
        paths,
        "select count(*) from marts.mart_emissions_bridge where geo = 'IT' and time_period = 2010",
    )
    assert rows == 0
    missing = flagged(paths, "assert_emissions_bridge_is_complete", "geo, time_period, bridge_item")
    assert {item for geo, year, item in missing if (geo, year) == ("IT", 2010)} == set(BRIDGE_ITEMS)


ADJUSTMENT_JUMPS = (
    "assert_no_emissions_adjustment_jumps",
    "geo, time_period, round(previous_pct, 2), round(adjustments_pct, 2), round(change_pp, 2)",
)


def test_a_jump_in_the_adjustments_is_flagged_for_review(run):
    # Iceland: -685.79999 of 4646.04667 in 2023 (-14.76 %), -33.80104 of 4800.60446 in 2024
    # (-0.70 %). Italy only moves from 2,542 of 377,139 (0.7 %) to 1,050 of 363,490 (0.3 %).
    jumps = flagged(run, *ADJUSTMENT_JUMPS)
    assert ("IS", 2024, -14.76, -0.70, 14.06) in jumps
    assert "IT" not in {row[0] for row in jumps}


def test_adjustments_are_compared_between_consecutive_years_only(run_with):
    exit_code, paths = run_with({("IS", item, 2023): None for item in BRIDGE_ITEMS})

    assert exit_code == 0
    assert not {row[1] for row in flagged(paths, *ADJUSTMENT_JUMPS) if row[0] == "IS"} & {
        2023,
        2024,
    }


@pytest.fixture(scope="module")
def section(run):
    """The emissions section of the rendered dashboard."""
    page = (run.site / "index.html").read_text(encoding="utf-8")
    return page.split("<h2>Greenhouse gas emissions: from accounts to inventories</h2>")[1]


def table_rows(section: str) -> dict[str, list[str]]:
    rows = [re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row) for row in section.split("<tr>")[1:]]
    return {row[0]: row[1:] for row in rows}


def test_the_dashboard_tabulates_the_bridge_of_the_latest_reported_year(section):
    # For 2025 only France, the Netherlands and Sweden have reported a bridge; the other 26,
    # EU27 included, carry flags "e" or "i". The section shows 2024.
    rows = table_rows(section)
    assert rows["EU27"] == [
        "3,285,738", "307,966", "85,288", "-46,011", "3,017,049", "+268,689", "+8.9 %",
    ]  # fmt: skip
    assert rows["Italy"] == [
        "375,884", "18,385", "4,941", "+1,050", "363,490", "+12,395", "+3.4 %",
    ]  # fmt: skip
    assert "2024" in section.split("</p>")[0]
    assert "2025 is not shown: 26 of its 29 bridges contain estimated or imputed items." in section


def test_an_adjustment_that_rounds_to_zero_has_no_sign(section):
    # Denmark's adjustment for 2024 is -0.02429 thousand tonnes.
    assert table_rows(section)["Denmark"][3] == "0"


def test_the_dashboard_names_the_countries_with_the_largest_gap(section):
    assert (
        "The gap is widest in Malta (+214.0 %), Denmark (+135.1 %) and Lithuania (+47.0 %)"
        in section
    )
    assert list(table_rows(section))[1:4] == ["Malta", "Denmark", "Lithuania"]


def test_the_dashboard_lists_countries_without_a_complete_bridge(section):
    assert "No complete bridge for 2024: Switzerland, Türkiye." in section


def test_the_bridge_of_every_tabulated_country_can_be_selected(section):
    options = re.findall(r"<option[^>]*>(.*?)</option>", section)
    assert options[0] == "EU27"
    assert set(options) == set(table_rows(section)) - {"Country"}


@pytest.fixture(scope="module")
def report(run):
    return (run.docs / "quality-report.md").read_text(encoding="utf-8")


def test_the_quality_report_covers_the_bridge_under_each_dimension(report):
    relevance, rest = report.split("## 2. Accuracy and reliability")
    accuracy, rest = rest.split("## 3. Timeliness and punctuality")
    timeliness, rest = rest.split("## 4. Coherence and comparability")
    coherence, plausibility = rest.split("## 5. Plausibility review")

    # Counts taken from the fixture with a separate script: 576 geo-years have all five items,
    # 570 also have every transport mode (Serbia reports none). The fixture starts in 2008.
    assert "| env_ac_aibrid_r2 | 2008 | 2025 | 27 | 5 |" in relevance
    assert "| IE | Ireland | 2008 | 9 |" in accuracy
    assert "In 2025, 26 of 29 bridges contain estimated or imputed items." in accuracy
    assert "| emissions_bridge | 2025 | 2026-11-30 |" in timeliness
    assert "The identity holds in 576 of 576 cells" in coherence
    assert "the transport modes add up to their parent items in 570 of 570" in coherence
    assert "| IS | 2023-2024 | -14.8 % | -0.7 % | +14.1 pp |" in plausibility
