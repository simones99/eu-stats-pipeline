"""The study that compares the rules for the year-on-year review."""

import duckdb
import numpy as np
import pytest

from eustats import review_study as study

NAN = np.nan


def column(*previous_and_current):
    """Two years of data, one row per region."""
    return np.array(previous_and_current, dtype=float)


def test_hb_scores_follow_the_1986_paper():
    # Worked by hand. Ratios 0.8, 0.9, 1, 1.1, 1.5 with median 1, so the symmetric ratios are
    # 1 - 1/0.8 = -0.25, 1 - 1/0.9 = -0.1111, 0, 0.1, 0.5. Quartiles -0.1111, 0, 0.1.
    values = column((100, 80), (100, 90), (100, 100), (100, 110), (100, 150))
    assert study.hb_scores(values, u=0)[:, 0] == pytest.approx([2.25, 1, 0, 1, 5])
    # With U = 0.5 the last effect is 0.5 * sqrt(150) and the third quartile 0.1 * sqrt(110).
    assert study.hb_scores(values, u=0.5)[:, 0] == pytest.approx([2.25, 1, 0, 1, 5.83874], rel=1e-5)


def test_hb_scores_can_use_the_tenth_and_ninetieth_percentiles():
    # Same symmetric ratios as above: P10 = -0.25 + 0.4 * 0.1389 = -0.19444 and P90 = 0.34.
    values = column((100, 80), (100, 90), (100, 100), (100, 110), (100, 150))
    scores = study.hb_scores(values, u=0, tail=0.1)[:, 0]
    assert scores == pytest.approx([1.28571, 0.57143, 0, 0.29412, 1.47059], rel=1e-4)


def test_hb_scores_have_a_floor_when_the_median_effect_is_not_zero():
    # Ratios 0.8, 0.9, 1.1, 1.2 with median 1: the two middle effects, -0.1111 and 0.1, give a
    # median effect of -0.00556. With A = 100 the floor is 0.5556, above both quartile distances.
    values = column((100, 80), (100, 90), (100, 110), (100, 120))
    scores = study.hb_scores(values, u=0, a=100)[:, 0]
    assert scores == pytest.approx([0.44, 0.19, 0.19, 0.37], rel=1e-6)


def test_the_floor_of_the_paper_does_not_act_even_when_the_median_effect_is_far_from_zero():
    # Effects -1, -1, 0.5, 0.5: the median is -0.25 and both quartiles are 0.75 away from it.
    # The effects are negative below the median ratio and positive above, so a floor of
    # A * |E_M| with A up to 1 is never larger than the distance of the quartiles.
    values = column((100, 50), (100, 50), (100, 150), (100, 150))
    assert study.hb_scores(values, u=0)[:, 0] == pytest.approx([1, 1, 1, 1])


def test_hb_scores_use_the_quartiles_of_each_pair_of_years():
    first = column((100, 80), (100, 90), (100, 100), (100, 110), (100, 150))
    second = first[:, 1:] * np.array([[1.0], [1.3], [1.4], [1.5], [3.0]])
    both = study.hb_scores(np.hstack([first, second]), u=0)
    assert both[:, 0] == pytest.approx(study.hb_scores(first, u=0)[:, 0])
    assert both[:, 1] == pytest.approx(
        study.hb_scores(np.hstack([first[:, 1:], second]), u=0)[:, 0]
    )


def test_hb_scores_are_missing_where_a_year_is_missing():
    values = column((100, 80), (100, 90), (100, 100), (100, 110), (100, 150), (NAN, 120))
    scores = study.hb_scores(values, u=0)[:, 0]
    assert np.isnan(scores[5])
    assert scores[:5] == pytest.approx([2.25, 1, 0, 1, 5])


def test_hb_scores_flag_any_change_when_the_quartiles_coincide_with_the_median():
    values = column((100, 100), (100, 100), (100, 100), (100, 100), (100, 101))
    assert list(study.hb_scores(values, u=0.5)[:, 0]) == [0, 0, 0, 0, np.inf]


def test_the_fixed_rule_of_the_study_flags_the_rows_of_the_dbt_test(run):
    with duckdb.connect(str(run.warehouse), read_only=True) as con:
        flagged = con.execute(
            "select indicator_id, geo, time_period "
            "from quality.assert_no_extreme_year_on_year_changes"
        ).fetchall()
    found = {
        (series.indicator_id, series.regions[row], int(series.years[year + 1]))
        for series in study.read_series(run.warehouse)
        for row, year in np.argwhere(study.review_scores(series.values, series) > series.threshold)
    }
    assert found == set(flagged)
    assert len(found) > 5


def test_an_unemployment_rate_is_reviewed_above_either_limit_and_not_at_it():
    values = column((16.6, 11.6), (2.5, 3.9), (15.9, 10.8), (3.0, 0.3), (30.0, 34.0))
    series = in_points(values)
    flagged = study.review_scores(values, series)[:, 0] > series.threshold
    assert list(flagged) == [False, False, True, True, False]


def test_a_relative_change_exactly_at_the_second_limit_is_not_above_the_first():
    # In binary 0.49 * 5 / 0.49 is a little more than 5.
    values = column((10.0, 14.9), (10.0, 15.0))
    series = synthetic(values, relative=False, threshold=5, relative_threshold=0.49)
    flagged = study.review_scores(values, series)[:, 0] > series.threshold
    assert list(flagged) == [False, True]


def test_the_cutoff_leaves_the_requested_number_of_rows():
    scores = np.array([[1.0, 5.0], [3.0, NAN], [2.0, 4.0]])
    assert (scores > study.cutoff_for(scores, rows=2)).sum() == 2
    # Equal scores cannot be told apart: the cutoff never leaves more rows than requested.
    assert (
        np.array([1.0, 2.0, 2.0]) > study.cutoff_for(np.array([1.0, 2.0, 2.0]), rows=1)
    ).sum() == 0


def test_a_swap_exchanges_two_neighbouring_digits_that_differ():
    rng = np.random.default_rng(1)
    seen = {float(study.swap_digits(np.array([[88.1]]), rng)[0, 0]) for _ in range(20)}
    assert seen == {81.8}
    seen = {float(study.swap_digits(np.array([[123.0]]), rng)[0, 0]) for _ in range(40)}
    assert seen == {213.0, 132.0}
    assert np.isnan(study.swap_digits(np.array([[77.0]]), rng)[0, 0])


def test_a_shifted_row_takes_the_value_of_the_next_region_of_the_same_level():
    values = np.array([[1.0, 2.0], [3.0, 2.0], [5.0, 6.0], [7.0, 8.0]])
    levels = np.array(["country", "country", "nuts2", "nuts2"])
    wrong = study.shift_rows(values, levels)
    # The last region of a level has no next one, and an equal value is not an error.
    assert np.array_equal(wrong, [[3, NAN], [NAN, NAN], [7, 8], [NAN, NAN]], equal_nan=True)


def test_a_repeated_value_is_the_one_of_the_year_before():
    wrong = study.repeat_previous_year(np.array([[1.0, 2.0, 2.0, 5.0], [NAN, 3.0, 4.0, 5.0]]))
    assert np.array_equal(wrong, [[NAN, 1, NAN, 2], [NAN, NAN, 3, 4]], equal_nan=True)


def test_a_slipped_decimal_point_multiplies_or_divides_by_ten():
    wrong = study.slip_decimal_point(np.full((50, 2), 30.0), np.random.default_rng(1))
    assert set(wrong.ravel()) == {3.0, 300.0}


def test_every_error_is_planted_once_and_never_twice_in_a_region_at_a_time():
    wrong = np.ones((40, 10))
    wrong[3, 4] = NAN
    batches = study.plan_batches(wrong, batches=25, rng=np.random.default_rng(1))
    planted = batches >= 0
    assert np.array_equal(planted, ~np.isnan(wrong))
    for row in batches:
        used = row[row >= 0]
        assert len(set(used)) == len(used)
    assert batches.max() < 25


def test_an_error_is_found_when_a_change_on_either_side_of_it_is_flagged():
    # One region doubles for one year. The other stays flat, and its error of 1 % is too small.
    values = np.full((2, 4), 100.0)
    wrong = np.full((2, 4), NAN)
    # The first year only has a change out of it, the last one only a change into it.
    wrong[0, 0], wrong[0, 1], wrong[0, 3], wrong[1, 2] = 200.0, 200.0, 200.0, 101.0
    found = study.find_errors(
        values, wrong, {"fixed": (study.fixed_scores, 0.15)}, batches=5, seed=1
    )
    assert np.array_equal(found["fixed"], [[True, True, False, True], [False, False, False, False]])


def synthetic(values, **changes) -> study.Series:
    regions, years = values.shape
    fields = {
        "indicator_id": "synthetic",
        "regions": tuple(f"R{i:03}" for i in range(regions)),
        "levels": np.full(regions, "nuts2"),
        "years": tuple(range(2015, 2015 + years)),
        "values": values,
        "relative": True,
        "threshold": 0.05,
    }
    return study.Series(**fields | changes)


def growing(regions=60, years=6):
    """Regions of different size whose changes are spread around +1 % a year."""
    rng = np.random.default_rng(7)
    start = np.exp(rng.uniform(3, 7, size=(regions, 1)))
    return np.hstack([start, start * np.cumprod(rng.normal(1.01, 0.02, (regions, years - 1)), 1)])


def test_every_rule_is_compared_at_the_same_number_of_rows_to_review():
    series = synthetic(growing())
    in_use = (study.fixed_scores(series.values) > series.threshold).sum()
    assert in_use > 3
    for rows in (None, 20):
        for name, (scores, cutoff) in study.rules_for(series, rows).items():
            assert (scores(series.values) > cutoff).sum() == (rows or in_use), name


def test_the_fixed_rule_is_compared_with_the_threshold_in_use():
    assert study.rules_for(synthetic(growing()))["fixed threshold"][1] == 0.05


def in_points(values) -> study.Series:
    """An indicator reviewed above 5 points or above 56 %, like the unemployment rate."""
    return synthetic(values, relative=False, threshold=5, relative_threshold=0.56)


def test_a_review_with_two_limits_is_also_compared_with_each_of_them_alone():
    assert list(study.rules_for(in_points(growing()))) == [
        "fixed threshold",
        "fixed threshold, points only",
        "fixed threshold, relative only",
        "HB, U = 0",
        "HB, U = 0, P10-P90",
        "HB, U = 0.5",
    ]
    assert len(study.rules_for(synthetic(growing()))) == 4


def test_every_rule_scores_the_changes_as_its_name_says():
    values = growing()
    points = np.abs(values[:, 1:] - values[:, :-1])
    share = np.abs(values[:, 1:] / values[:, :-1] - 1)
    rules = study.rules_for(in_points(values))
    for name, expected in {
        # In points: 56 % weighs as much as 5 points.
        "fixed threshold": np.maximum(points, share * 5 / 0.56),
        "fixed threshold, points only": points,
        "fixed threshold, relative only": share,
        "HB, U = 0": study.hb_scores(values, u=0),
        "HB, U = 0, P10-P90": study.hb_scores(values, u=0, tail=0.1),
        "HB, U = 0.5": study.hb_scores(values, u=0.5),
    }.items():
        # The changes are rounded to nine decimals.
        assert rules[name][0](values) == pytest.approx(expected, abs=1e-8), name


def test_the_usual_cutoffs_are_counted_with_the_size_weight():
    values = growing()
    weighted = study.hb_scores(values, u=0.5)
    table = study.usual_cutoffs(synthetic(values)).set_index("C")["rows"]
    assert table[4] == (weighted > 4).sum() != (study.hb_scores(values, u=0) > 4).sum()


def test_years_in_which_the_quartiles_coincide_are_left_out_for_every_rule():
    values = growing()
    values[:50, 3] = values[:50, 2]  # 50 of 60 regions repeat the year before
    series = synthetic(values)
    assert study.undefined_years(series) == [2018]
    for name, (scores, _) in study.rules_for(series).items():
        assert np.isnan(scores(values)[:, 2]).all(), name
        assert not np.isnan(scores(values)[:, [0, 1, 3, 4]]).any(), name


def test_the_detection_table_gives_the_share_of_errors_found_by_kind():
    table = study.detection_table(synthetic(growing()))
    assert list(table.columns) == [
        "rule",
        "cutoff",
        "digits swapped",
        "row shifted",
        "year repeated",
        "point slipped",
    ]
    # A value ten times too large or too small stands out under any rule.
    assert (table["point slipped"] == 100).all()
    assert table["year repeated"].max() < 50


def test_errors_are_not_planted_where_no_change_could_show_them():
    values = growing()
    values[0, :] = NAN
    values[0, 2] = 50.0  # the only year of this region
    for kind, wrong in study.plant_errors(synthetic(values), np.random.default_rng(1)).items():
        assert np.isnan(wrong[0]).all(), kind
        assert not np.isnan(wrong[1:]).all(), kind


def test_errors_are_not_planted_next_to_a_year_left_out_only():
    values = growing()
    values[:50, 3] = values[:50, 2]  # 2018 is left out
    values[55, 4] = NAN  # so the value of 2018 has no reviewed change on either side
    series = synthetic(values)
    assert study.undefined_years(series) == [2018]
    for kind, wrong in study.plant_errors(series, np.random.default_rng(1)).items():
        assert np.isnan(wrong[55, 3]), kind
    assert (study.detection_table(series)["point slipped"] == 100).all()


def test_rows_to_review_are_split_by_year_and_by_level_of_the_indicator():
    series = synthetic(growing())
    in_use = (study.fixed_scores(series.values) > series.threshold).sum()
    by_year = study.rows_by_year(series)
    assert list(by_year.columns) == ["rule", 2016, 2017, 2018, 2019, 2020]
    assert (by_year.drop(columns="rule").sum(axis=1) == in_use).all()
    by_level = study.rows_by_level(series)
    assert list(by_level.columns) == ["rule", "lowest third", "middle third", "highest third"]
    assert (by_level.drop(columns="rule").sum(axis=1) == in_use).all()


def one_jump() -> study.Series:
    """Quiet series, except that the largest region doubles in 2019."""
    start = np.linspace(100, 1000, 60)[:, np.newaxis]
    noise = np.random.default_rng(7).normal(1, 0.002, (60, 5))
    values = np.hstack([start, start * np.cumprod(noise, 1)])
    values[-1, 4:] *= 2
    return synthetic(values)


def test_a_row_to_review_is_counted_in_its_year_and_at_its_level():
    by_year = study.rows_by_year(one_jump()).set_index("rule")
    by_level = study.rows_by_level(one_jump()).set_index("rule")
    for rule in by_year.index:
        assert list(by_year.loc[rule]) == [0, 0, 0, 1, 0], rule
        assert list(by_level.loc[rule]) == [0, 0, 1], rule


def test_errors_found_are_split_by_the_year_and_the_level_of_the_altered_value():
    # In 2017 every region but the largest third changes at random by up to a half, so an error
    # there hides among the others from HB, which uses the quartiles of the year.
    values = one_jump().values
    values[:40, 2] *= np.random.default_rng(3).uniform(0.7, 1.4, 40)
    series = synthetic(values, threshold=0.3)
    by_year = study.found_by_year(series).set_index("rule")
    assert list(by_year.columns) == [2015, 2016, 2017, 2018, 2019, 2020]
    assert by_year.loc["HB, U = 0", 2017] < by_year.loc["HB, U = 0", 2020] - 20
    by_level = study.found_by_level(series).set_index("rule")
    assert list(by_level.columns) == ["lowest third", "middle third", "highest third"]
    # Weighted by year or by level, the shares give the same total.
    planted = study.plant_errors(series, np.random.default_rng(study.SEED))
    cells = sum(~np.isnan(planted[kind]) for kind in study.TELLING_KINDS)
    total = (by_year * cells.sum(axis=0)).sum(axis=1)
    thirds = [cells[third].sum() for third in study.thirds(series.values).values()]
    assert (by_level * thirds).sum(axis=1).to_numpy() == pytest.approx(total.to_numpy())


def test_the_rows_a_threshold_needs_are_the_fewest_that_find_as_many_errors_as_hb():
    series = one_jump()
    needed = study.rows_to_match(series).set_index("rule")
    assert list(needed.index) == ["HB, U = 0", "HB, U = 0, P10-P90", "HB, U = 0.5"]
    hb = study.detection_table(series).set_index("rule")
    for rule in needed.index:
        for kind in study.TELLING_KINDS:
            rows = needed.loc[rule, kind]
            with_rows, one_less = (
                study.detection_table(series, rows=n).set_index("rule").loc["fixed threshold", kind]
                for n in (rows, rows - 1)
            )
            assert one_less < hb.loc[rule, kind] <= with_rows, (rule, kind)


def test_the_study_prints_every_reviewed_indicator_and_changes_nothing(run, capsys):
    before = run.warehouse.read_bytes()
    assert study.main(["--warehouse", str(run.warehouse)]) == 0
    printed = capsys.readouterr().out
    for series in study.read_series(run.warehouse):
        assert f"## {series.indicator_id}" in printed
    assert run.warehouse.read_bytes() == before
