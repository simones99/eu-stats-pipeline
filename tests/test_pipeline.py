"""End-to-end run on the offline fixtures (Italy, the Netherlands, Portugal, Poland).

The fixtures are a subset of real Eurostat data chosen because they exercise the
checks: the Netherlands and Portugal carry NUTS 2021 codes next to NUTS 2024 ones,
and Poland has a declared break in series after the 2021 census.
"""

import html
import json
import math
import re
import xml.etree.ElementTree as ET
from urllib.parse import unquote

import duckdb
import pytest

from eustats.dashboard import bridge_section

POPULATION_ITC2_2020 = 125_034  # Valle d'Aosta, in tests/fixtures/population.csv


def test_all_outputs_are_written(run):
    for path in (
        run.docs / "quality-report.md",
        run.docs / "data-dictionary.md",
        run.site / "index.html",
        run.raw_dir / "manifest.json",
    ):
        assert path.stat().st_size > 0


def test_the_dictionary_describes_every_column_of_every_model(run):
    with duckdb.connect(str(run.warehouse), read_only=True) as con:
        built = set(
            con.execute(
                "select table_schema || '.' || table_name, column_name "
                "from information_schema.columns where table_schema in ('marts', 'staging')"
            ).fetchall()
        )
    described = set()
    for section in (run.docs / "data-dictionary.md").read_text().split("\n## `")[1:]:
        model = section.split("`")[0]
        for column, description in re.findall(r"^\| `(\w+)` \| .*? \| (.*) \|$", section, re.M):
            if description:
                described.add((model, column))
    assert sorted(built - described) == []


def test_the_dashboard_links_to_the_current_eurostat_copyright_notice(run):
    page = (run.site / "index.html").read_text()
    # The former address, .../about-us/policies/copyright, gives a 404.
    assert 'href="https://ec.europa.eu/eurostat/help/copyright-notice"' in page


def test_non_regional_units_are_excluded(run):
    with duckdb.connect(str(run.warehouse), read_only=True) as con:
        leaked = con.execute(
            "select count(*) from marts.fct_indicator_values "
            "where geo_level in ('nuts1', 'nuts2') and (geo like '__Z%' or geo like '__X%')"
        ).fetchone()[0]
    assert leaked == 0


def test_older_nuts_codes_are_kept_but_flagged(run):
    with duckdb.connect(str(run.warehouse), read_only=True) as con:
        old_codes = {
            row[0]
            for row in con.execute(
                "select distinct geo from marts.fct_indicator_values "
                "where geo_level = 'nuts2' and not in_gisco_nuts2024"
            ).fetchall()
        }
        mapped = con.execute(
            "select count(*) from marts.mart_nuts2_latest where geo in ('PT17', 'NL33')"
        ).fetchone()[0]
    assert {"PT17", "NL33"} <= old_codes
    assert mapped == 0


def test_report_lists_coherence_result_and_census_break(run):
    report = (run.docs / "quality-report.md").read_text()
    assert "0 failed" in report
    assert "All countries and years are within tolerance." in report
    assert "| population | PL91 | 2020-2021 |" in report


def coherence_failures(paths):
    with duckdb.connect(str(paths.warehouse), read_only=True) as con:
        return con.execute(
            "select country_code, time_period, regional_sum - national_total "
            "from quality.assert_regional_population_matches_national"
        ).fetchall()


def test_a_missing_region_stops_the_pipeline_even_when_it_is_small(run_with):
    # Valle d'Aosta has 0.2 % of the population of Italy.
    code, paths = run_with({("ITC2", "NR", 2020): None}, table="population")
    assert code == 1
    assert coherence_failures(paths) == [("IT", 2020, -POPULATION_ITC2_2020)]


def test_a_difference_the_size_of_rounding_does_not_stop_the_pipeline(run_with):
    # In the live data the regions of Greece add up to 3 persons more than the country in 2018.
    published = POPULATION_ITC2_2020
    code, paths = run_with({("ITC2", "NR", 2020): str(published + 3)}, table="population")
    assert code == 0
    assert coherence_failures(paths) == []


def test_report_lists_density_changes_above_five_percent(run):
    report = (run.docs / "quality-report.md").read_text()
    # Algarve, 88.8 to 96.1 persons per km2; Slaskie fell by 4.5 %, below the threshold.
    assert "| population_density | PT15 | 2021-2022 | 88.8 | 96.1 | +8.2 % |  |" in report
    assert "| population_density | PL22 |" not in report
    assert "| population_density | ±5 % |" in report


def test_report_lists_changes_in_the_gdp_index_above_fifteen_percent(run):
    report = (run.docs / "quality-report.md").read_text()
    # Algarve rose from 71 to 84. Groningen fell from 140 to 120: 20 index points, but 14.3 %.
    assert "| gdp_pps_pct_eu27 | PT15 | 2021-2022 | 71.0 | 84.0 | +18.3 % |  |" in report
    assert "| gdp_pps_pct_eu27 | NL11 | 2022-2023 |" not in report
    assert "| gdp_pps_pct_eu27 | ±15 % |" in report


def test_report_states_the_review_threshold_of_every_reviewed_indicator(run):
    report = (run.docs / "quality-report.md").read_text()
    section = report.split("## 5. Plausibility review")[1]
    assert "| population | ±5 % |" in section
    assert "| gdp_pps_per_inhabitant | ±25 % |" in section
    assert "| unemployment_rate | ±5 pp or ±56 % |" in section


def test_report_lists_a_low_unemployment_rate_that_changes_by_more_than_half(run):
    report = (run.docs / "quality-report.md").read_text()
    # Lubelskie, 3.3 to 5.3 %: only 2 points. Podlaskie rose from 2.6 to 3.8, by 46 %.
    assert "| unemployment_rate | PL81 | 2024-2025 | 3.3 | 5.3 | +2.0 pp (+60.6 %) |  |" in report
    assert "| unemployment_rate | PL62 |" not in report


def test_an_unemployment_rate_exactly_at_a_review_threshold_is_not_listed(run_with):
    edits = {
        # Exactly 5.0 points, in binary a little more, and exactly 56 %.
        ("ITF3", 2024): "16.6",
        ("ITF3", 2025): "11.6",
        ("ITH1", 2024): "2.5",
        ("ITH1", 2025): "3.9",
        # 5.1 points, and a decimal point moved by one place in a low rate.
        ("ITF6", 2024): "15.9",
        ("ITF6", 2025): "10.8",
        ("ITC4", 2025): "0.3",
    }
    code, paths = run_with(
        {(geo, "PC", year): value for (geo, year), value in edits.items()},
        table="unemployment_rate",
    )
    assert code == 0
    with duckdb.connect(str(paths.warehouse), read_only=True) as con:
        listed = con.execute(
            "select geo, time_period from quality.assert_no_extreme_year_on_year_changes "
            "where indicator_id = 'unemployment_rate' order by geo"
        ).fetchall()
    assert listed == [("ITC4", 2025), ("ITF6", 2025), ("PL81", 2025)]


def test_a_relative_change_exactly_at_the_review_threshold_is_not_listed(run_with):
    # In binary 105 / 100 - 1 is a little more than 0.05.
    edits = {("ITC2", "PER_KM2", 2023): "100.0", ("ITC2", "PER_KM2", 2024): "105.0"}
    code, paths = run_with(edits, table="population_density")
    assert code == 0
    report = (paths.docs / "quality-report.md").read_text()
    assert "| population_density | ITC2 | 2022-2023 | 38." in report
    assert "| population_density | ITC2 | 2023-2024 |" not in report


def test_new_indicators_reach_the_regional_mart(run):
    with duckdb.connect(str(run.warehouse), read_only=True) as con:
        mapped = {
            row[0]
            for row in con.execute(
                "select indicator_id from marts.mart_nuts2_latest where geo = 'ITC4'"
            ).fetchall()
        }
    assert {"gdp_pps_pct_eu27", "population_density"} <= mapped


def test_nuts3_units_are_classified_and_left_out_of_the_fact_table(run):
    with duckdb.connect(str(run.warehouse), read_only=True) as con:
        level = con.execute("select geo_level from marts.dim_geo where geo = 'ITC4C'").fetchone()
        in_fact = con.execute(
            "select count(*) from marts.fct_indicator_values where length(geo) = 5"
        ).fetchone()[0]
    assert level == ("nuts3",)
    assert in_fact == 0


def test_dashboard_has_one_section_per_indicator_and_one_for_the_emissions_bridge(run):
    page = (run.site / "index.html").read_text()
    assert re.findall(r"<h2>(.*?)</h2>", page) == [
        "GDP per inhabitant, EU27 = 100",
        "Population density",
        "Unemployment rate, 15-74 years",
        "Greenhouse gas emissions: from accounts to inventories",
    ]


def test_dashboard_sections_link_to_the_eurostat_dataset(run):
    page = (run.site / "index.html").read_text()
    assert "https://ec.europa.eu/eurostat/databrowser/view/demo_r_d3dens/default/table" in page


def plotly_charts(page: str) -> list[tuple[list, dict, dict]]:
    """Traces, layout and config of every Plotly chart, in page order."""
    charts = []
    decoder = json.JSONDecoder()
    for call in page.split("Plotly.newPlot(")[1:]:
        arguments = call.split("[", 1)[1]
        traces, end = decoder.raw_decode("[" + arguments)
        rest = arguments[end - 1 :].lstrip(", \n")
        layout, end = decoder.raw_decode(rest)
        config, _ = decoder.raw_decode(rest[end:].lstrip(", \n"))
        charts.append((traces, layout, config))
    return charts


def test_maps_show_the_member_states_from_cyprus_to_lapland(run):
    # Latitudes of the southernmost and northernmost NUTS 2 regions outside the outermost ones,
    # CY00 and FI1D, in the GISCO boundaries. The fixture has no region that far north or south.
    cyprus, lapland = 34.66, 70.05

    def height(latitude):  # in the Mercator projection
        return math.log(math.tan(math.radians(45 + latitude / 2)))

    charts = plotly_charts((run.site / "index.html").read_text(encoding="utf-8"))
    frames = [layout["geo"] for _, layout, _ in charts if "lataxis" in layout.get("geo", {})]
    assert len(frames) == 3
    for geo in frames:
        assert geo["projection"]["type"] == "mercator"
        south, north = geo["lataxis"]["range"]
        # Plotly clips the map to the box of this range and puts the centre in the middle of it.
        # The default centre is the average of the two latitudes.
        centre = geo["center"].get("lat", (south + north) / 2)
        for latitude in (cyprus, lapland):
            above_centre = height(latitude) - height(centre)
            assert abs(above_centre) / (height(north) - height(south)) < 0.5, latitude


def time_series_charts(page: str) -> dict[str, tuple[list, dict, dict]]:
    """The chart under each "EU27 and selected Member States", by section title."""
    charts = {}
    for section in page.split("<h2>")[1:]:
        _, heading, chart = section.partition("<h3>EU27 and selected Member States</h3>")
        if heading:
            charts[section.split("</h2>")[0]] = plotly_charts(chart)[0]
    return charts


def test_scrolling_the_page_over_a_chart_does_not_change_the_chart(run):
    # A vertical swipe zoomed the line charts, and Poland went out of view. The wheel zoomed maps.
    charts = plotly_charts((run.site / "index.html").read_text(encoding="utf-8"))
    assert len(charts) == 8
    for number, (traces, layout, config) in enumerate(charts):
        assert config.get("scrollZoom") is False, number
        assert layout.get("dragmode") is False, number
        if traces[0]["type"] != "choropleth":
            axes = [layout[axis].get("fixedrange") for axis in ("xaxis", "yaxis")]
            assert axes == [True, True], number


def test_time_series_legends_sit_above_the_plot_and_leave_it_the_full_width(run):
    # Beside the plot, the legend took 308 of the 390 pixels of a phone and covered the lines.
    charts = time_series_charts((run.site / "index.html").read_text(encoding="utf-8"))
    assert list(charts) == [
        "GDP per inhabitant, EU27 = 100",
        "Population density",
        "Unemployment rate, 15-74 years",
    ]
    for title, (_, layout, _) in charts.items():
        legend = layout["legend"]
        assert legend.get("orientation") == "h", title
        # Pinned to the top of the chart's box, where Plotly reserves its height. Pinned to the
        # plot area it slid over the lines when a phone was turned from portrait to landscape.
        position = [legend.get(key) for key in ("yref", "yanchor", "y")]
        assert position == ["container", "top", 1], title


def test_every_country_keeps_its_place_and_colour_in_all_time_series(run):
    # The fixtures have no Germany, France or Spain: Poland must not slide into a free slot.
    charts = time_series_charts((run.site / "index.html").read_text(encoding="utf-8"))
    for title, (traces, _, _) in charts.items():
        assert [(trace["name"], trace["line"]["color"]) for trace in traces] == [
            ("EU27", "#1f2933"),
            ("Italy", "#5471f5"),
            ("Poland", "#7d1b9f"),
        ], title


def test_time_series_do_not_rely_on_colour_alone(run):
    charts = time_series_charts((run.site / "index.html").read_text(encoding="utf-8"))
    for title, (traces, _, _) in charts.items():
        markers = {trace["name"]: trace["marker"]["symbol"] for trace in traces}
        assert (markers["Italy"], markers["Poland"]) == ("square", "x"), title
        assert len(set(markers.values())) == len(traces), title


def test_no_chart_has_a_toolbar(run):
    # It covered the legends and the top of the maps' colour bar, and its icons were too pale.
    charts = plotly_charts((run.site / "index.html").read_text(encoding="utf-8"))
    assert [config.get("displayModeBar") for _, _, config in charts] == [False] * 8


def tables(page: str) -> dict[str, dict[str, list[str]]]:
    """Rows of every table by its label, each as row header -> cells."""
    return {
        html.unescape(label): {
            cells[0]: cells[1:]
            for row in re.findall(r"<tr>(.*?)</tr>", table)
            if (cells := [html.unescape(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row)])
        }
        for label, table in re.findall(
            r"<div class='table'[^>]* aria-label='([^']*)'>(<table.*?</table>)", page, re.S
        )
    }


def test_the_values_of_every_mapped_region_are_in_a_table(run):
    page = (run.site / "index.html").read_text(encoding="utf-8")
    # The value comes first: on a phone the last columns are out of view until one scrolls.
    regions = tables(page)["GDP per inhabitant, EU27 = 100, by region, 2024"]
    assert regions["Region"] == ["Value", "Note", "Country", "Code"]
    assert regions["Lombardia"] == ["132.0", "", "Italy", "ITC4"]
    assert regions["Warszawski stołeczny"] == ["157.0", "provisional", "Poland", "PL91"]
    density = tables(page)["Population density, by region, 2024"]
    assert density["Lombardia"][0] == "434.9"
    unemployment = tables(page)["Unemployment rate, 15-74 years, by region, 2025"]
    assert unemployment["Lombardia"][0] == "3.0"


def test_the_values_of_the_time_series_are_in_a_table(run):
    page = (run.site / "index.html").read_text(encoding="utf-8")
    density = tables(page)["Population density, by year"]
    assert density["Year"] == ["EU27", "Italy", "Poland"]
    assert density["2015"][:2] == ["108.1", "205.8"]
    assert density["2024"][:2] == ["109.7", "198.0"]


def test_every_table_can_be_scrolled_with_the_keyboard(run):
    page = (run.site / "index.html").read_text(encoding="utf-8")
    boxes = re.findall(r"<div class='table'([^>]*)>\s*<table", page)
    assert len(boxes) == page.count("<table ") == 7
    for box in boxes:
        assert "tabindex='0'" in box
        assert "role='region'" in box


def test_every_chart_is_described_in_words(run):
    page = (run.site / "index.html").read_text(encoding="utf-8")
    descriptions = [
        html.unescape(label)
        for label in re.findall(r"<div class='needs-charts' role='img' aria-label='([^']*)'", page)
    ]
    assert len(descriptions) == len(plotly_charts(page))
    *_, unemployment_map, unemployment_series, gap, bridge = descriptions
    # Extremes read from the fixture with a separate script.
    assert unemployment_map == (
        "Map of NUTS 2 regions, 2025. Unemployment rate, 15-74 years (Percentage of labour force). "
        "Lowest: Provincia Autonoma di Bolzano/Bozen (1.8). Highest: Campania (13.9). "
        "All values are in the table after the chart."
    )
    assert unemployment_series.startswith(
        "Line chart, 2015-2025. Unemployment rate, 15-74 years (Percentage of labour force). "
        "From 2015 to 2025: EU27 from 10.1 to 6.0; "
        "Italy from 11.9 to 6.1; Poland from "
    )
    assert "Malta (+214.0 %), Denmark (+135.1 %) and Lithuania (+47.0 %)" in gap
    assert bridge == (
        "Waterfall chart for EU27, 2024, thousand tonnes of CO2 equivalent. "
        "Accounts total 3,285,738; residents abroad -307,966; "
        "non-residents on the territory +85,288; other adjustments -46,011; "
        "inventory total 3,017,049."
    )


def test_tooltips_are_short_and_use_words(run):
    # A tooltip stays open under the pointer, so a wide one would hide the neighbouring regions.
    # It also showed raw columns, such as "obs_flag=null".
    charts = plotly_charts((run.site / "index.html").read_text(encoding="utf-8"))
    for number, (traces, _, _) in enumerate(charts[:6]):
        for trace in traces:
            assert not re.search(r"obs_flag|geo=|=%", trace["hovertemplate"]), number
    gdp_map = charts[0][0][0]
    notes = dict(zip(gdp_map["locations"], gdp_map["customdata"], strict=True))
    assert notes["PL91"] == ["PL91", 157.0, "<br>provisional"]
    assert notes["ITC4"] == ["ITC4", 132.0, ""]


def test_tooltips_can_be_closed_with_escape(run):
    # Only that the page listens for the key: what it does was checked in a browser.
    page = (run.site / "index.html").read_text(encoding="utf-8")
    assert re.search(r"addEventListener\(\s*\"keydown\".*?\"Escape\"", page, re.S)


def test_a_country_name_cannot_end_the_script_that_holds_it(run):
    with duckdb.connect(str(run.warehouse), read_only=True) as con:
        bridge = con.execute("select * from marts.mart_emissions_bridge").df()
    bridge["geo_label"] = bridge["geo_label"].replace("Italy", "</script><b>Italy")
    assert "</script><b>" not in bridge_section(bridge)


def contrast(one: str, other: str) -> float:
    """Contrast ratio of two #rrggbb colours, as WCAG 2.2 defines it."""

    def luminance(colour: str) -> float:
        channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    darker, lighter = sorted((luminance(one), luminance(other)))
    return (lighter + 0.05) / (darker + 0.05)


def test_bars_stand_out_from_the_plot_background(run):
    # WCAG 1.4.11 asks for 3:1. The orange of the bridge items had 2.93:1.
    assert round(contrast("#000000", "#ffffff"), 1) == 21
    *_, (gap, layout, _), (bridge, _, _) = plotly_charts(
        (run.site / "index.html").read_text(encoding="utf-8")
    )
    background = layout["template"]["layout"]["plot_bgcolor"]
    bars = [gap[0]["marker"]["color"]]
    bars += [bridge[0][part]["marker"]["color"] for part in ("increasing", "decreasing", "totals")]
    assert min(contrast(colour, background) for colour in bars) >= 3, bars


def test_the_content_is_in_the_main_landmark_and_the_footer_is_not(run):
    page = (run.site / "index.html").read_text(encoding="utf-8")
    assert page.count("<main>") == page.count("</main>") == 1
    before, rest = page.split("<body>")[1].split("<main>")
    main, after = rest.split("</main>")
    assert before.strip() == ""
    assert "<h1>" in main
    assert main.count("<section>") == 4
    assert after.strip().startswith("<footer>")


def test_without_scripts_the_page_says_so_and_points_to_the_tables(run):
    # The page starts in this state and a script ends it. That, and what happens when Plotly
    # does not load, was checked in a browser.
    page = (run.site / "index.html").read_text(encoding="utf-8")
    assert '<html lang="en" class="no-charts">' in page
    notice = re.search(r'<p class="notice">(.*?)</p>', page.split("<section>")[0], re.S)
    assert notice, "no notice before the first section"
    assert "JavaScript" in notice.group(1)
    assert "tables" in notice.group(1)


def test_a_click_on_a_legend_does_not_hide_a_country(run):
    # It did, without a word, and there was no way to do it or undo it with the keyboard.
    charts = time_series_charts((run.site / "index.html").read_text(encoding="utf-8"))
    for title, (_, layout, _) in charts.items():
        clicks = [layout["legend"].get(key) for key in ("itemclick", "itemdoubleclick")]
        assert clicks == [False, False], title


def test_the_page_can_announce_the_bridge_of_the_selected_country(run):
    # Empty until a country is selected, and outside the chart, whose content is not read out.
    # The announcement itself was checked in a browser.
    page = (run.site / "index.html").read_text(encoding="utf-8")
    status = "<p id='emissions-bridge-status' class='visually-hidden' role='status'></p>"
    assert page.count(status) == 1
    selector = page.index("<select id='emissions-bridge-country'")
    chart = page.index("<div class='needs-charts' role='img'", selector)
    assert selector < page.index(status) < chart


def test_the_unit_of_the_bridge_chart_is_on_two_lines(run):
    # On one line it was 6 pixels too wide for a phone of 320 pixels.
    charts = plotly_charts((run.site / "index.html").read_text(encoding="utf-8"))
    title = charts[-1][1]["xaxis"]["title"]["text"]
    assert title == "Thousand tonnes<br>of CO2 equivalent"


def test_the_values_of_the_bridge_are_written_right_of_their_bars(run):
    # Left of a long bar there is no room: on a phone of 320 pixels the value of "Residents
    # abroad" covered its label for Denmark and Malta. The right margin is always free.
    charts = plotly_charts((run.site / "index.html").read_text(encoding="utf-8"))
    bars, labels = charts[-1][0]
    assert bars["textposition"] == "none"
    assert (labels["mode"], labels["textposition"]) == ("text", "middle right")
    assert labels["text"] == ["3,285,738", "-307,966", "+85,288", "-46,011", "3,017,049"]
    # A space keeps the minus sign off the bar, where it could not be seen.
    assert labels["texttemplate"] == "\N{NO-BREAK SPACE}%{text}"
    # Right end of each bar for the EU27, worked out by hand: 3,285,738 - 307,966 = 2,977,772;
    # + 85,288 = 3,063,060; - 46,011 = 3,017,049.
    right_ends = [3_285_738, 3_285_738, 3_063_060, 3_063_060, 3_017_049]
    assert labels["x"] == pytest.approx(right_ends, abs=2)


def test_the_quality_report_is_published_next_to_the_dashboard(run):
    page = (run.site / "index.html").read_text(encoding="utf-8")
    links = re.findall(r'<a href="([^"]+)">(?:data )?quality report</a>', page)
    assert links == ["quality-report.html"] * 2  # introduction and footer
    report = (run.site / links[0]).read_text(encoding="utf-8")
    # The manifest identifies the files of this run, so the report describes the same data.
    manifest = json.loads((run.raw_dir / "manifest.json").read_text(encoding="utf-8"))
    checksums = [entry["sha256"][:12] for entry in manifest["files"]]
    assert len(checksums) == 9
    assert [value for value in checksums if f"<td>{value}</td>" not in report] == []


def test_the_links_of_the_published_report_work_outside_the_repository(run):
    # The report in docs/ links to its neighbours by file name; they are not on the site.
    report = (run.site / "quality-report.html").read_text(encoding="utf-8")
    links = dict(re.findall(r'<a href="([^"]+)">([^<]+)</a>', report))
    documents = "https://github.com/simones99/eu-stats-pipeline/blob/main/docs/"
    assert links[documents + "methodology.md"] == "methodology note"
    assert links[documents + "data-dictionary.md"] == "data dictionary"
    assert links["index.html"] == "Dashboard"
    local = [link for link in links if not link.startswith("https://")]
    assert [link for link in local if not (run.site / link).exists()] == []


def test_the_tables_of_the_published_report_can_be_scrolled_and_told_apart(run):
    # Wide tables scroll in their own box on a phone, also by keyboard, each with its own name.
    report = (run.site / "quality-report.html").read_text(encoding="utf-8")
    boxes = re.findall(
        r'<div class="table" tabindex="0" role="region" aria-label="([^"]+)">\s*<table>', report
    )
    assert len(boxes) == report.count("<table>") > 0
    assert boxes[:3] == [
        "Sources and lineage (table 1)",
        "Relevance (table 2)",
        "Relevance (table 3)",
    ]
    assert "<th>" not in report  # every header says that it heads a column
    assert '<th scope="col">sha256_prefix</th>' in report


def test_dashboard_carries_its_own_icon(run):
    # Without one, browsers ask for /favicon.ico at the root of the domain, which is a 404.
    head = (run.site / "index.html").read_text(encoding="utf-8").split("</head>")[0]
    icon = re.search(
        r'<link rel="icon" type="image/svg\+xml" href="data:image/svg\+xml,(.+?)">', head
    )
    assert icon, "the page declares no icon"
    image = ET.fromstring(unquote(icon.group(1)))
    assert image.tag == "{http://www.w3.org/2000/svg}svg"
    assert len(image) > 0, "the icon is empty"


def test_dashboard_footer_gives_sources_and_copyright(run):
    footer = re.search(r"<footer>.*</footer>", (run.site / "index.html").read_text(), re.S)
    assert footer, "the page has no footer"
    text = footer.group(0)
    assert "© European Union" in text
    assert "© EuroGeographics for the administrative boundaries" in text
    assert "https://github.com/simones99/eu-stats-pipeline" in text
    assert "docs/methodology.md" in text
    assert re.search(r"Data retrieved on \d{4}-\d{2}-\d{2}", text)


def test_density_map_is_described_as_log_scaled(run):
    page = (run.site / "index.html").read_text()
    density = page.split("<h2>Population density</h2>")[1].split("</p>")[0]
    assert "Logarithmic colour scale" in density
