"""The VTL version of the emissions bridge rules must flag exactly what the SQL rules flag."""

import sys

import duckdb
import pytest

from eustats.cli import main


@pytest.fixture
def vtl_check():
    pytest.importorskip("vtlengine", reason="optional extra: pip install -e '.[vtl]'")
    from eustats.vtl import compare_with_sql

    def _check(paths):
        return {rule.name: rule for rule in compare_with_sql(paths.warehouse)}

    return _check


def test_vtl_and_sql_agree_on_published_data(run, vtl_check):
    rules = vtl_check(run)

    assert set(rules) == {"identity", "sub_items", "adjustment_jumps"}
    assert all(rule.agrees for rule in rules.values())
    assert rules["identity"].vtl == rules["sub_items"].vtl == {}
    # Iceland's adjustments: -14.76 % of the inventory in 2023, -0.70 % in 2024.
    assert rules["adjustment_jumps"].vtl[("IS", 2024)] == pytest.approx(14.06, abs=0.005)


def test_vtl_and_sql_flag_the_same_broken_cells(run_with, vtl_check):
    # Published: 1049.75555 and 1714.16559. One break per ruleset, plus an emptied item that
    # leaves Malta 2024 out of the identity in both languages.
    exit_code, paths = run_with(
        {
            ("IT", "ADJ_SD", 2024): "1051.75555",
            ("NL", "AEMIS_TER_NRES_LTR", 2023): "1709.16559",
            ("MT", "AEMIS_RES", 2024): "",
        }
    )
    assert exit_code == 1

    rules = vtl_check(paths)

    assert all(rule.agrees for rule in rules.values())
    assert rules["identity"].vtl == {("IT", 2024, "AEMIS_TER"): pytest.approx(-2, abs=0.001)}
    assert rules["sub_items"].vtl == {("NL", 2023, "AEMIS_TER_NRES"): pytest.approx(5, abs=0.001)}


def test_the_command_reports_agreement(run, vtl_check, capsys):
    assert main(["vtl", "--out", str(run.out)]) == 0

    printed = capsys.readouterr().out
    assert "identity: VTL flags 0 cells, SQL 0: agree" in printed
    assert "adjustment_jumps: VTL flags 18 cells, SQL 18: agree" in printed


def test_the_command_fails_when_the_two_versions_disagree(run_with, vtl_check, capsys):
    _, paths = run_with({})
    with duckdb.connect(str(paths.warehouse)) as con:
        con.execute(
            "delete from quality.assert_no_emissions_adjustment_jumps "
            "where geo = 'IS' and time_period = 2024"
        )

    assert main(["vtl", "--out", str(paths.out)]) == 1

    printed = capsys.readouterr().out
    assert "adjustment_jumps: VTL flags 18 cells, SQL 17: DISAGREE on ('IS', 2024)" in printed


def test_without_vtlengine_the_command_says_how_to_install_it(run, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "vtlengine", None)  # makes `import vtlengine` fail

    assert main(["vtl", "--out", str(run.out)]) == 1

    message = capsys.readouterr().err
    assert "pip install -e '.[vtl]'" in message
    assert "AGPL-3.0" in message
