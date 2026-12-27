"""Offline pipeline runs shared by the test modules."""

import csv
import shutil

import pytest

from eustats import cli
from eustats.cli import FIXTURES, Paths, main


@pytest.fixture(scope="session")
def run(tmp_path_factory):
    """One complete offline run on the unmodified fixtures. Read only: tests share it."""
    out = tmp_path_factory.mktemp("run")
    assert main(["run", "--offline", "--out", str(out)]) == 0
    return Paths(out)


@pytest.fixture
def run_with(tmp_path, monkeypatch):
    """Run the offline pipeline on data edited on purpose, by default the emissions bridge.

    `edits` maps (geo, item, year) to a new published value, or to None to drop the row. The
    item is the bridge item, or the unit for the other tables.
    """
    item_columns = {
        "emissions_bridge": "indic_env",
        "population": "unit",
        "population_density": "unit",
        "unemployment_rate": "unit",
    }

    def _run(
        edits: dict[tuple[str, str, int], str | None], table: str = "emissions_bridge"
    ) -> tuple[int, Paths]:
        fixtures = tmp_path / "fixtures"
        shutil.copytree(FIXTURES, fixtures)
        path = fixtures / f"{table}.csv"
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            rows, columns = list(reader), reader.fieldnames
        pending = dict(edits)
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, columns)
            writer.writeheader()
            for row in rows:
                cell = (row["geo"], row[item_columns[table]], int(row["TIME_PERIOD"]))
                value = pending.pop(cell, row["OBS_VALUE"])
                if value is not None:
                    writer.writerow(row | {"OBS_VALUE": value})
        assert not pending, f"cells not found in the fixture: {pending}"
        monkeypatch.setattr(cli, "FIXTURES", fixtures)
        paths = Paths(tmp_path / "out")
        return main(["run", "--offline", "--out", str(paths.out)]), paths

    return _run
