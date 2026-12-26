"""Run the emissions bridge rules written in VTL and compare them with the SQL ones.

VTL (Validation and Transformation Language) is the SDMX language for validation rules. The
script in vtl/ states the four bridge rules; this module runs it with vtlengine on
the staging table dbt built, and checks that it flags the same cells as the dbt tests.

vtlengine is licensed under AGPL-3.0 and this project under MIT, so it is an optional extra:
it is imported here only, when the check is asked for.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "vtl" / "emissions_bridge.vtl"
DBT_PROJECT = ROOT / "dbt" / "dbt_project.yml"
BRIDGE_ITEMS_MACRO = ROOT / "dbt" / "macros" / "emissions_bridge_columns.sql"

_CELL_IDENTIFIERS = [
    {"name": "GEO", "type": "String", "role": "Identifier", "nullable": False},
    {"name": "TIME_PERIOD", "type": "Time_Period", "role": "Identifier", "nullable": False},
    {"name": "INDIC_ENV", "type": "String", "role": "Identifier", "nullable": False},
]
DATA_STRUCTURES = {
    "datasets": [
        {
            "name": "EMISSIONS_BRIDGE",
            "DataStructure": [
                *_CELL_IDENTIFIERS,
                {"name": "OBS_VALUE", "type": "Number", "role": "Measure", "nullable": True},
            ],
        },
        {
            "name": "EXPECTED_CELLS",
            "DataStructure": [
                *_CELL_IDENTIFIERS,
                {"name": "EXPECTED", "type": "Number", "role": "Measure", "nullable": True},
            ],
        },
    ],
    "scalars": [{"name": "tolerance", "type": "Number"}, {"name": "jump_pp", "type": "Number"}],
}

# The same finding in both languages. The VTL imbalance is left minus right side of the rule,
# the opposite sign of the difference stored by the SQL tests. A missing cell has no size: it
# counts 1 in both.
SQL_FINDINGS = {
    "identity": "select geo, time_period, 'AEMIS_TER', -residual "
    "from quality.assert_emissions_bridge_identity",
    "sub_items": "select geo, time_period, parent_item, -difference "
    "from quality.assert_emissions_bridge_sub_items_add_up",
    "completeness": "select geo, time_period, bridge_item, 1 "
    "from quality.assert_emissions_bridge_is_complete",
    "adjustment_jumps": "select geo, time_period, change_pp "
    "from quality.assert_no_emissions_adjustment_jumps",
}
VTL_COLUMNS = {
    "identity": ["GEO", "TIME_PERIOD", "INDIC_ENV", "imbalance"],
    "sub_items": ["GEO", "TIME_PERIOD", "INDIC_ENV", "imbalance"],
    "completeness": ["GEO", "TIME_PERIOD", "INDIC_ENV", "EXPECTED"],
    "adjustment_jumps": ["GEO", "TIME_PERIOD", "OBS_VALUE"],
}

Findings = dict[tuple, float]


class VtlEngineMissing(RuntimeError):
    """The optional vtlengine package is not installed."""


@dataclass(frozen=True)
class RuleComparison:
    """Cells flagged by one rule in each language: (geo, year, ...) -> size of the deviation."""

    name: str
    sql: Findings
    vtl: Findings

    @property
    def differences(self) -> list[tuple]:
        """Cells flagged in one language only, or with a different deviation."""
        return sorted(
            cell
            for cell in self.sql.keys() | self.vtl.keys()
            if abs(self.sql.get(cell, 0) - self.vtl.get(cell, 0)) >= 1e-6
        )

    @property
    def agrees(self) -> bool:
        return not self.differences

    def __str__(self) -> str:
        verdict = "agree" if self.agrees else f"DISAGREE on {', '.join(map(str, self.differences))}"
        return f"{self.name}: VTL flags {len(self.vtl)} cells, SQL {len(self.sql)}: {verdict}"


def _findings(rows: pd.DataFrame) -> Findings:
    return {
        (geo, int(year), *rest[:-1]): float(rest[-1])
        for geo, year, *rest in rows.itertuples(index=False, name=None)
    }


def _dbt_vars() -> dict:
    """Thresholds and the first complete year, shared with the SQL rules."""
    return yaml.safe_load(DBT_PROJECT.read_text(encoding="utf-8"))["vars"]


def expected_cells(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Cells the completeness rule expects, from the sources the SQL rule reads.

    Every bridge item, for the EU27 and each Member State, from the first complete year to
    the latest year in the table.
    """
    items = re.findall(r"'([A-Z0-9_]+)'\s*:", BRIDGE_ITEMS_MACRO.read_text(encoding="utf-8"))
    return con.execute(
        'select geo as "GEO", cast(time_period as varchar) as "TIME_PERIOD", '
        'item as "INDIC_ENV", 1 as "EXPECTED" '
        "from (select country_code as geo from reference.eu27_countries "
        "      union all select 'EU27_2020'), "
        "     (select unnest(generate_series(?, (select max(time_period) "
        "      from marts.mart_emissions_bridge))) as time_period), "
        "     (select unnest(?) as item)",
        [_dbt_vars()["emissions_bridge_complete_from"], items],
    ).df()


def _run_script(bridge: pd.DataFrame, expected: pd.DataFrame) -> dict[str, Findings]:
    try:
        import vtlengine
    except ImportError as error:
        raise VtlEngineMissing(
            "The VTL check needs the optional package vtlengine (licence: AGPL-3.0). "
            "Install it with: pip install -e '.[vtl]'"
        ) from error

    thresholds = _dbt_vars()
    results = vtlengine.run(
        SCRIPT,
        DATA_STRUCTURES,
        {"EMISSIONS_BRIDGE": bridge, "EXPECTED_CELLS": expected},
        scalar_values={
            "tolerance": thresholds["emissions_bridge_tolerance"],
            "jump_pp": thresholds["emissions_adjustment_jump_pp"],
        },
    )
    return {name: _findings(results[name].data[columns]) for name, columns in VTL_COLUMNS.items()}


def compare_with_sql(warehouse: Path) -> list[RuleComparison]:
    """Run the VTL rules on the warehouse data and set them against the stored dbt results."""
    with duckdb.connect(str(warehouse), read_only=True) as con:
        bridge = con.execute(
            'select geo as "GEO", cast(time_period as varchar) as "TIME_PERIOD", '
            'bridge_item as "INDIC_ENV", obs_value as "OBS_VALUE" '
            "from staging.stg_eurostat__emissions_bridge"
        ).df()
        expected = expected_cells(con)
        sql = {name: _findings(con.execute(q).df()) for name, q in SQL_FINDINGS.items()}
    vtl = _run_script(bridge, expected)
    return [RuleComparison(name, sql[name], vtl[name]) for name in SQL_FINDINGS]
