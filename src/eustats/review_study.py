"""Compare two rules for the year-on-year review by planting errors in a copy of the data.

The review in use has one fixed threshold per indicator. The alternative is the method of
Hidiroglou and Berthelot (1986), "Statistical Editing and Imputation for Periodic Business
Surveys", Survey Methodology, 12(1), 73-83. Published data has almost no known errors, so the
study makes some: it alters every value once per kind of error and counts how many each rule
finds. The rules are compared at the same number of rows to review on the unaltered data.

This is a study, not a step of the pipeline: it reads the last build and changes nothing.
Run it with `python -m eustats.review_study`.
"""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import yaml

from eustats.cli import ROOT, Paths
from eustats.quality import DBT_PROJECT

SEED = 1986
# Copies of the data the errors are spread over: about 1 % of the values are wrong in each.
BATCHES = 100
# The kinds of error that some rules find and others miss.
TELLING_KINDS = ("digits swapped", "row shifted")

# A rule gives every change a score and flags the scores above its cutoff.
Scores = Callable[[np.ndarray], np.ndarray]


@dataclass(frozen=True)
class Series:
    """One indicator as a table: a row per region, a column per year, NaN where missing."""

    indicator_id: str
    regions: tuple[str, ...]
    levels: np.ndarray
    years: tuple[int, ...]
    values: np.ndarray
    relative: bool
    threshold: float
    # A second threshold, on the relative change, for an indicator reviewed in points.
    relative_threshold: float | None = None


def read_series(warehouse: Path) -> list[Series]:
    """The reviewed indicators, with the scope and the thresholds of the dbt test."""
    project = yaml.safe_load(DBT_PROJECT.read_text(encoding="utf-8"))
    thresholds = project["vars"]["year_on_year_review_thresholds"]
    with duckdb.connect(str(warehouse), read_only=True) as con:
        facts = con.execute(
            "select indicator_id, geo_level, geo, time_period, obs_value "
            "from marts.fct_indicator_values"
        ).df()
    series = []
    for indicator, threshold in thresholds.items():
        table = (
            facts[facts["indicator_id"] == indicator]
            .pivot(index=["geo_level", "geo"], columns="time_period", values="obs_value")
            .sort_index()
        )
        first, last = int(table.columns.min()), int(table.columns.max())
        table = table.reindex(columns=range(first, last + 1))
        series.append(
            Series(
                indicator_id=indicator,
                regions=tuple(table.index.get_level_values("geo")),
                levels=table.index.get_level_values("geo_level").to_numpy(),
                years=tuple(table.columns),
                values=table.to_numpy(dtype=float),
                # The unemployment rate is reviewed in percentage points and as a share.
                relative=indicator != "unemployment_rate",
                threshold=threshold,
                relative_threshold=project["vars"]["unemployment_relative_review_threshold"]
                if indicator == "unemployment_rate"
                else None,
            )
        )
    return series


def fixed_scores(values: np.ndarray, relative: bool = True) -> np.ndarray:
    """Size of each year-on-year change, as a share or in the unit of the indicator.

    Rounded like in the dbt test, so that a change exactly at a threshold is not above it.
    """
    previous, current = values[..., :-1], values[..., 1:]
    return np.abs(current / previous - 1 if relative else current - previous).round(9)


def review_scores(values: np.ndarray, series: Series) -> np.ndarray:
    """Size of each change for the review in use, which flags the scores above the threshold.

    With two thresholds the relative change is converted to the unit of the first one, so that
    a change reaches both at the same score.
    """
    scores = fixed_scores(values, series.relative)
    if series.relative_threshold is None:
        return scores
    share = fixed_scores(values) * series.threshold / series.relative_threshold
    return np.maximum(scores, share.round(9))


def hb_scores(
    values: np.ndarray, u: float = 0.5, a: float = 0.05, tail: float = 0.25
) -> np.ndarray:
    """Distance of each effect from the median, in units of the quartile distance on its side.

    The paper flags the effects outside (E_M - C d_Q1, E_M + C d_Q3): those are the scores
    above C. As in the paper, median and quartiles belong to one pair of years. A `tail` of 0.1
    replaces the quartiles with the 10th and 90th percentiles, a later variant. `values` may be
    a stack of copies of one table, with the same cells missing in all of them.
    """
    previous, current = values[..., :-1], values[..., 1:]
    scores = np.full(previous.shape, np.nan)
    for year in range(previous.shape[-1]):
        both = ~np.isnan(previous[..., year] + current[..., year])
        rows = both.reshape(-1, both.shape[-1]).all(axis=0)
        if not rows.any():
            continue
        before, after = previous[..., rows, year], current[..., rows, year]
        ratio = after / before
        median = np.median(ratio, axis=-1, keepdims=True)
        symmetric = np.where(ratio < median, 1 - median / ratio, ratio / median - 1)
        effect = symmetric * np.maximum(before, after) ** u
        q1, middle, q3 = np.quantile(effect, [tail, 0.5, 1 - tail], axis=-1, keepdims=True)
        distance = effect - middle
        spread = np.maximum(np.where(distance < 0, middle - q1, q3 - middle), np.abs(a * middle))
        with np.errstate(divide="ignore", invalid="ignore"):
            scores[..., rows, year] = np.where(distance == 0, 0, np.abs(distance) / spread)
    return scores


def cutoff_for(scores: np.ndarray, rows: int) -> float:
    """The cutoff that flags `rows` changes, or fewer when equal scores straddle it."""
    ranked = np.sort(scores[~np.isnan(scores)])[::-1]
    return float(ranked[rows])


def swap_digits(values: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Exchange two neighbouring digits, as published, picked among the pairs that differ."""
    present = values[~np.isnan(values)]
    decimals = next(d for d in range(10) if np.allclose(present, present.round(d), atol=1e-9))
    wrong = np.full(values.shape, np.nan)
    for cell in np.argwhere(~np.isnan(values)):
        digits = f"{values[tuple(cell)]:.{decimals}f}".replace(".", "")
        pairs = [i for i in range(len(digits) - 1) if digits[i] != digits[i + 1]]
        if pairs:
            i = rng.choice(pairs)
            swapped = digits[:i] + digits[i + 1] + digits[i] + digits[i + 2 :]
            wrong[tuple(cell)] = int(swapped) / 10**decimals
    return wrong


def shift_rows(values: np.ndarray, levels: np.ndarray) -> np.ndarray:
    """The value of the next region of the same level, in the order of the codes."""
    wrong = np.full(values.shape, np.nan)
    same_level = levels[:-1] == levels[1:]
    wrong[:-1][same_level] = values[1:][same_level]
    wrong[wrong == values] = np.nan
    return wrong


def repeat_previous_year(values: np.ndarray) -> np.ndarray:
    wrong = np.full(values.shape, np.nan)
    wrong[:, 1:] = values[:, :-1]
    wrong[wrong == values] = np.nan
    return wrong


def slip_decimal_point(values: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    return np.where(rng.random(values.shape) < 0.5, values * 10, values / 10)


def plan_batches(wrong: np.ndarray, batches: int, rng: np.random.Generator) -> np.ndarray:
    """The copy of the data each error goes into, -1 where there is none.

    A region has at most one error per copy, so that no change is touched by two of them.
    """
    regions, years = wrong.shape
    plan = np.array([rng.permutation(batches)[:years] for _ in range(regions)])
    return np.where(np.isnan(wrong), -1, plan)


def find_errors(
    values: np.ndarray,
    wrong: np.ndarray,
    rules: dict[str, tuple[Scores, float]],
    batches: int = BATCHES,
    seed: int = SEED,
) -> dict[str, np.ndarray]:
    """Plant every error once and say, for each rule, which ones end up on the review list.

    An error is found when the change into its year or the change out of it is flagged.
    """
    plan = plan_batches(wrong, batches, np.random.default_rng(seed))
    region, year = np.nonzero(plan >= 0)
    copy = plan[region, year]
    copies = np.repeat(values[np.newaxis], batches, axis=0)
    copies[copy, region, year] = wrong[region, year]
    found = {}
    for name, (scores, cutoff) in rules.items():
        flagged = np.pad(scores(copies) > cutoff, ((0, 0), (0, 0), (1, 1)))
        found[name] = np.zeros(values.shape, dtype=bool)
        found[name][region, year] = flagged[copy, region, year] | flagged[copy, region, year + 1]
    return found


def undefined_years(series: Series) -> list[int]:
    """Years in which the quartiles coincide with the median and any other change is flagged."""
    infinite = np.isinf(hb_scores(series.values, u=0)).any(axis=0)
    return [year for year, undefined in zip(series.years[1:], infinite, strict=True) if undefined]


def rules_for(series: Series, rows: int | None = None) -> dict[str, tuple[Scores, float]]:
    """The rules to compare, each with the cutoff that leaves the same `rows` to review.

    By default that is the number of rows the threshold in use leaves. Years in which the
    Hidiroglou-Berthelot scores are undefined are left out for every rule.
    """
    undefined = np.isin(series.years[1:], undefined_years(series))

    def defined(scores: Scores) -> Scores:
        return lambda values: np.where(undefined, np.nan, scores(values))

    fixed = defined(lambda values: review_scores(values, series))
    candidates = {"fixed threshold": fixed}
    if series.relative_threshold is not None:
        candidates["fixed threshold, points only"] = defined(
            lambda values: fixed_scores(values, relative=False)
        )
        candidates["fixed threshold, relative only"] = defined(fixed_scores)
    candidates["HB, U = 0"] = defined(lambda values: hb_scores(values, u=0))
    candidates["HB, U = 0, P10-P90"] = defined(lambda values: hb_scores(values, u=0, tail=0.1))
    candidates["HB, U = 0.5"] = defined(lambda values: hb_scores(values, u=0.5))

    in_use = rows is None
    if in_use:
        rows = int((fixed(series.values) > series.threshold).sum())
    rules = {
        name: (scores, cutoff_for(scores(series.values), rows))
        for name, scores in candidates.items()
    }
    if in_use:
        rules["fixed threshold"] = (fixed, series.threshold)
    return rules


def plant_errors(series: Series, rng: np.random.Generator) -> dict[str, np.ndarray]:
    """The wrong value of every cell for each kind of error, NaN where it cannot be made."""
    values = series.values
    compared = ~np.isin(series.years[1:], undefined_years(series))
    change = np.pad(~np.isnan(fixed_scores(values)) & compared, ((0, 0), (1, 1)))
    reviewed = change[:, 1:] | change[:, :-1]
    kinds = {
        "digits swapped": swap_digits(values, rng),
        "row shifted": shift_rows(values, series.levels),
        "year repeated": repeat_previous_year(values),
        "point slipped": slip_decimal_point(values, rng),
    }
    return {kind: np.where(reviewed, wrong, np.nan) for kind, wrong in kinds.items()}


def detection_table(series: Series, rows: int | None = None) -> pd.DataFrame:
    """Share of the planted errors that each rule puts on the review list, in percent."""
    rules = rules_for(series, rows)
    table = pd.DataFrame({"rule": list(rules), "cutoff": [cutoff for _, cutoff in rules.values()]})
    for kind, wrong in plant_errors(series, np.random.default_rng(SEED)).items():
        found = find_errors(series.values, wrong, rules)
        table[kind] = [100 * found[name][~np.isnan(wrong)].mean() for name in rules]
    return table


def rows_to_match(series: Series) -> pd.DataFrame:
    """Rows to review with which the fixed threshold finds as many errors as each HB rule."""
    rules = rules_for(series)
    name = "fixed threshold"
    threshold = rules.pop(name)[0]
    scores = threshold(series.values)
    errors = plant_errors(series, np.random.default_rng(SEED))
    table = []
    for rule in (rule for rule in rules if rule.startswith("HB")):
        row = {"rule": rule}
        for kind in TELLING_KINDS:

            def found(scored: tuple[Scores, float], wrong: np.ndarray = errors[kind]) -> int:
                return int(find_errors(series.values, wrong, {name: scored})[name].sum())

            row[kind] = bisect_left(
                range(np.count_nonzero(~np.isnan(scores))),
                found(rules[rule]),
                key=lambda rows, found=found: found((threshold, cutoff_for(scores, rows))),
            )
        table.append(row)
    return pd.DataFrame(table)


def found_by_year(series: Series) -> pd.DataFrame:
    """Share of the telling errors found, by the year of the altered value, in percent."""
    years = np.broadcast_to(series.years, series.values.shape)
    return _found_in(series, {year: years == year for year in series.years})


def found_by_level(series: Series) -> pd.DataFrame:
    """Share of the telling errors found, by the level of the value before it was altered."""
    return _found_in(series, thirds(series.values))


def _found_in(series: Series, groups: dict) -> pd.DataFrame:
    rules = rules_for(series)
    errors = plant_errors(series, np.random.default_rng(SEED))
    planted = [~np.isnan(errors[kind]) for kind in TELLING_KINDS]
    found = [find_errors(series.values, errors[kind], rules) for kind in TELLING_KINDS]
    return pd.DataFrame(
        {"rule": name}
        | {
            group: 100
            * sum((hits[name] & cells).sum() for hits in found)
            / sum((made & cells).sum() for made in planted)
            for group, cells in groups.items()
        }
        for name in rules
    )


def thirds(values: np.ndarray) -> dict[str, np.ndarray]:
    low, high = np.nanquantile(values, [1 / 3, 2 / 3])
    return {
        "lowest third": values <= low,
        "middle third": (values > low) & (values <= high),
        "highest third": values > high,
    }


def usual_cutoffs(series: Series) -> pd.DataFrame:
    """Rows to review with the values of C found in the literature, for U = 0.5."""
    scores = hb_scores(series.values, u=0.5)
    return pd.DataFrame({"C": c, "rows": int((scores > c).sum())} for c in (4, 7, 10, 20, 40))


def rows_by_year(series: Series) -> pd.DataFrame:
    return pd.DataFrame(
        {"rule": name} | dict(zip(series.years[1:], flagged.sum(axis=0), strict=True))
        for name, flagged in _flagged(series).items()
    )


def rows_by_level(series: Series) -> pd.DataFrame:
    """Rows to review by the level of the indicator in the first of the two years."""
    groups = thirds(series.values[:, :-1])
    return pd.DataFrame(
        {"rule": name} | {third: int((flagged & cells).sum()) for third, cells in groups.items()}
        for name, flagged in _flagged(series).items()
    )


def _flagged(series: Series) -> dict[str, np.ndarray]:
    return {
        name: scores(series.values) > cutoff for name, (scores, cutoff) in rules_for(series).items()
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eustats.review_study", description=__doc__)
    parser.add_argument("--warehouse", type=Path, default=Paths(ROOT).warehouse)
    warehouse = parser.parse_args(argv).warehouse
    for series in read_series(warehouse):
        changes = int((~np.isnan(fixed_scores(series.values))).sum())
        print(f"\n## {series.indicator_id}: {changes} changes, threshold {series.threshold:g}")
        if left_out := undefined_years(series):
            print(f"Left out of the comparison, HB undefined: {left_out}")
        for title, table in (
            ("Rows to review at the usual values of C, U = 0.5, every year", usual_cutoffs(series)),
            ("Errors found (%), as many rows to review as now", detection_table(series)),
            ("Errors found (%), 100 rows to review", detection_table(series, rows=100)),
            ("Rows the fixed threshold needs to find as many as HB", rows_to_match(series)),
            ("Swapped digits and shifted rows found (%) by year", found_by_year(series)),
            ("The same by level of the indicator", found_by_level(series)),
            ("Rows to review by year", rows_by_year(series)),
            ("Rows to review by level of the indicator", rows_by_level(series)),
        ):
            print(f"\n{title}\n{table.round(3).to_string(index=False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
