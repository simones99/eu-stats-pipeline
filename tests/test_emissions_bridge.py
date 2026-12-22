"""Bridge from air emissions accounts to emission inventories, on the offline pipeline run.

Expected figures are the values Eurostat published for 2024 (dataset updated 30 November
2026), copied from the data browser and rounded; gaps are worked out by hand from them.
"""

import csv
import shutil

import duckdb
import pytest

from eustats import cli
from eustats.cli import FIXTURES, Paths, main


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    out = tmp_path_factory.mktemp("bridge")
    assert main(["run", "--offline", "--out", str(out)]) == 0
    return Paths(out)


def query(paths: Paths, sql: str) -> list[tuple]:
    with duckdb.connect(str(paths.warehouse), read_only=True) as con:
        return con.execute(sql).fetchall()


@pytest.mark.parametrize(
    ("geo", "published", "gap", "gap_pct"),
    [
        ("EU27_2020", (3_285_738, 307_966, 85_288, -46_011, 3_017_049), 268_689, 8.9),
        ("IT", (375_884, 18_385, 4_941, 1_050, 363_490), 12_394, 3.4),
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


@pytest.fixture
def run_with(tmp_path, monkeypatch):
    """Run the offline pipeline on bridge data edited on purpose.

    `edits` maps (geo, item, year) to a new published value, or to None to drop the row.
    """

    def _run(edits: dict[tuple[str, str, int], str | None]) -> tuple[int, Paths]:
        fixtures = tmp_path / "fixtures"
        shutil.copytree(FIXTURES, fixtures)
        path = fixtures / "emissions_bridge.csv"
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            rows, columns = list(reader), reader.fieldnames
        pending = dict(edits)
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, columns)
            writer.writeheader()
            for row in rows:
                cell = (row["geo"], row["indic_env"], int(row["TIME_PERIOD"]))
                value = pending.pop(cell, row["OBS_VALUE"])
                if value is not None:
                    writer.writerow(row | {"OBS_VALUE": value})
        assert not pending, f"cells not found in the fixture: {pending}"
        monkeypatch.setattr(cli, "FIXTURES", fixtures)
        paths = Paths(tmp_path / "out")
        return main(["run", "--offline", "--out", str(paths.out)]), paths

    return _run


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
