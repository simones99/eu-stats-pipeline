"""Static HTML dashboard: regional maps, national time series and the emissions bridge."""

from __future__ import annotations

import html
import json
import math
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import quote

import duckdb
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

REPOSITORY_URL = "https://github.com/simones99/eu-stats-pipeline"
DATABROWSER_URL = "https://ec.europa.eu/eurostat/databrowser/view/{code}/default/table"
SEQUENTIAL_SCALE = "Viridis"
DIVERGING_SCALE = "BrBG"
# Continental Europe, as (south, north) and (west, east) in degrees.
MAP_LATITUDES = (34, 71)
MAP_LONGITUDES = (-12, 35)

EU_AGGREGATE = "EU27_2020"
# Lines of the time-series charts as (colour, marker), in legend order. A style belongs to a
# country, so it does not depend on which others have data. The aggregate is the reference and
# takes the ink of the text. The five hues stay apart in every pair, also with red-green colour
# blindness, and have at least 3:1 contrast with the plot background; the marker is the second cue.
SERIES_STYLES = {
    EU_AGGREGATE: ("#1f2933", "circle"),
    "IT": ("#5471f5", "square"),
    "DE": ("#893a0e", "diamond"),
    "FR": ("#529420", "triangle-up"),
    "ES": ("#db4da7", "triangle-down"),
    "PL": ("#7d1b9f", "x"),
}

BRIDGE_DATASET = "env_ac_aibrid_r2"
BRIDGE_CHART_ID = "emissions-bridge-chart"
# The toolbar would cover labels, legends and colour bars, and its tools need a mouse.
CHART_CONFIG = {"displayModeBar": False, "responsive": True, "scrollZoom": False}
TOTAL_COLOUR, BRIDGE_ITEM_COLOUR = "#636efa", "#d9432a"
# Three bars in the chart colours, embedded in the page so that it stays a single file.
ICON = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
    f"<g fill='{TOTAL_COLOUR}'><rect x='3' y='17' width='7' height='12' rx='1'/>"
    "<rect x='22' y='3' width='7' height='26' rx='1'/></g>"
    f"<rect x='12.5' y='10' width='7' height='19' rx='1' fill='{BRIDGE_ITEM_COLOUR}'/></svg>"
)
# Steps of the bridge as (mart column, label, sign in the identity).
BRIDGE_STEPS = (
    ("accounts_total", "Accounts total", 1),
    ("residents_abroad", "Residents abroad", -1),
    ("non_residents_on_territory", "Non-residents on the territory", 1),
    ("other_adjustments", "Other adjustments", 1),
    ("inventory_total", "Inventory total", 1),
)


def map_colours(values: pd.Series, midpoint: float | None) -> tuple[str, tuple[float, float]]:
    """Colour scale and range for a map.

    The range is clipped to the 5th-95th percentiles so a few extreme regions
    (e.g. Luxembourg, Dublin) do not flatten the rest of the map. With a midpoint,
    the scale is diverging and the range symmetric around it, so the midpoint
    always gets the neutral colour.
    """
    low, high = (float(q) for q in values.quantile([0.05, 0.95]))
    if midpoint is None:
        return SEQUENTIAL_SCALE, (low, high)
    half_width = max(midpoint - low, high - midpoint)
    return DIVERGING_SCALE, (midpoint - half_width, midpoint + half_width)


def mercator_middle(south: float, north: float) -> float:
    """Latitude halfway between two others on a Mercator map, north of their average."""
    heights = [math.asinh(math.tan(math.radians(latitude))) for latitude in (south, north)]
    return math.degrees(math.atan(math.sinh(sum(heights) / 2)))


def log_ticks(low: float, high: float) -> list[float]:
    """Round values (1, 3, 10, 30, ...) between low and high, for a log colour bar."""
    ticks = []
    for exponent in range(math.floor(math.log10(low)), math.ceil(math.log10(high)) + 1):
        for mantissa in (1, 3):
            value = mantissa * 10.0**exponent
            if low <= value <= high:
                ticks.append(int(value) if value >= 1 else value)
    return ticks


def _chart(figure: go.Figure, description: str, **options) -> str:
    """HTML of a chart that stays as published when the reader scrolls the page over it.

    Screen readers get the description instead of the loose axis and legend labels.
    """
    figure.update_layout(dragmode=False)
    if figure.data[0].type != "choropleth":
        figure.update_xaxes(fixedrange=True)
        figure.update_yaxes(fixedrange=True)
    defaults = {"full_html": False, "include_plotlyjs": False, "config": CHART_CONFIG}
    chart = figure.to_html(**defaults | options)
    label = html.escape(description, quote=True)
    return f"<div class='needs-charts' role='img' aria-label='{label}'>{chart}</div>"


def _table(
    label: str, header: Iterable[str], rows: Iterable[Iterable[str]], kind: str = "figures"
) -> str:
    """Collapsed table of the values of a chart. It scrolls in its own box, also by keyboard."""
    head = "".join(f"<th scope='col'>{html.escape(name)}</th>" for name in header)
    body = "".join(
        f"<tr><th scope='row'>{html.escape(first)}</th>"
        + "".join(f"<td>{html.escape(cell)}</td>" for cell in cells)
        + "</tr>"
        for first, *cells in rows
    )
    label = html.escape(label, quote=True)
    return (
        f"<details><summary>Table: {label}</summary>"
        f"<div class='table' tabindex='0' role='region' aria-label='{label}'>"
        f"<table class='{kind}'><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
        "</div></details>"
    )


def _join_names(names: list[str]) -> str:
    return f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else "".join(names)


def _regions_at(regions: pd.DataFrame, value: float) -> str:
    """Names of all the regions with this value, and the value."""
    names = regions.loc[regions["obs_value"] == value, "geo_label"].tolist()
    return f"{_join_names(names)} ({value:,.1f})"


def _signed(value: float) -> str:
    """Rounded value with its sign, and a plain 0 for what rounds to zero."""
    return f"{round(value):+,}" if round(value) else "0"


def _bridge_values(row: pd.Series) -> dict[str, list]:
    """Signed bar lengths, right ends of the bars and labels, in the order of BRIDGE_STEPS."""
    values = [sign * float(row[column]) for column, _, sign in BRIDGE_STEPS]
    is_total = [column.endswith("_total") for column, _, _ in BRIDGE_STEPS]
    right_ends = []
    level = 0.0
    for value, total in zip(values, is_total, strict=True):
        previous, level = level, value if total else level + value
        right_ends.append(level if total else max(previous, level))
    return {
        "x": values,
        "right_ends": right_ends,
        "text": [
            f"{value:,.0f}" if total else _signed(value)
            for value, total in zip(values, is_total, strict=True)
        ],
    }


def _bridge_description(row: pd.Series, year: int) -> str:
    texts = _bridge_values(row)["text"]
    steps = "; ".join(
        f"{label.lower()} {text}" for (_, label, _), text in zip(BRIDGE_STEPS, texts, strict=True)
    )
    return (
        f"Waterfall chart for {row['name']}, {year}, thousand tonnes of CO2 equivalent. "
        f"{steps[0].upper()}{steps[1:]}."
    )


def _gap_chart(bridge: pd.DataFrame) -> go.Figure:
    figure = go.Figure(
        go.Bar(
            x=bridge["gap_pct_of_inventory"],
            y=[f"<b>{name}</b>" if name == "EU27" else name for name in bridge["name"]],
            orientation="h",
            marker_color=TOTAL_COLOUR,
            text=[f"{value:+.1f} %" for value in bridge["gap_pct_of_inventory"]],
            textposition="outside",
            cliponaxis=False,
            customdata=bridge[["gap"]],
            hovertemplate="%{y}: %{x:+.1f} % of the inventory total<br>"
            "%{customdata[0]:+,.0f} thousand tonnes<extra></extra>",
        )
    )
    # Room for the value labels outside the bars on both sides of zero, also on a phone.
    low, high = min(bridge["gap_pct_of_inventory"].min(), 0), bridge["gap_pct_of_inventory"].max()
    margin = 0.3 * (high - low)
    figure.update_xaxes(
        range=[low - margin, high + margin],
        title="% of the inventory total",
    )
    figure.update_yaxes(autorange="reversed", ticksuffix=" ")
    figure.update_layout(
        margin={"l": 0, "r": 36, "t": 10, "b": 0}, height=60 + 22 * len(bridge), bargap=0.3
    )
    return figure


def _bridge_chart(row: pd.Series) -> go.Figure:
    values = _bridge_values(row)
    labels = [label.replace(" on the ", "<br>on the ") for _, label, _ in BRIDGE_STEPS]
    figure = go.Figure(
        go.Waterfall(
            x=values["x"],
            text=values["text"],
            y=labels,
            measure=["absolute", "relative", "relative", "relative", "total"],
            orientation="h",
            textposition="none",
            width=0.5,
            totals_marker_color=TOTAL_COLOUR,
            increasing_marker_color=BRIDGE_ITEM_COLOUR,
            decreasing_marker_color=BRIDGE_ITEM_COLOUR,
            hovertemplate="%{y}: %{text} thousand tonnes<extra></extra>",
        )
    )
    # A waterfall writes negative values left of the bar, where a long bar leaves no room on a
    # phone. A second trace writes all of them on the right, in the margin kept for the totals.
    figure.add_scatter(
        x=values["right_ends"],
        y=labels,
        text=values["text"],
        texttemplate="\N{NO-BREAK SPACE}%{text}",  # keeps the minus sign off the bar
        mode="text",
        textposition="middle right",
        cliponaxis=False,
        hoverinfo="skip",
    )
    figure.update_xaxes(title="Thousand tonnes<br>of CO2 equivalent", tickformat=",", nticks=5)
    figure.update_yaxes(autorange="reversed", ticksuffix=" ")
    figure.update_layout(margin={"l": 0, "r": 70, "t": 10, "b": 0}, height=320, showlegend=False)
    return figure


def _bridge_table(bridge: pd.DataFrame, year: int) -> str:
    rows = []
    for _, row in bridge.iterrows():
        cells = [
            _signed(row[column]) if column == "other_adjustments" else f"{row[column]:,.0f}"
            for column, _, _ in BRIDGE_STEPS
        ]
        cells += [_signed(row["gap"]), f"{row['gap_pct_of_inventory']:+.1f} %"]
        rows.append((row["name"], *cells))
    return _table(
        f"Accounts, bridge items and inventories by country, {year}, thousand tonnes",
        ("Country", *(label for _, label, _ in BRIDGE_STEPS), "Gap", "Gap, %"),
        rows,
    )


def bridge_section(bridge: pd.DataFrame) -> str:
    """Section on the bridge from emissions accounts to inventories, from the mart's rows.

    It shows the latest year for which the EU27 bridge is reported rather than estimated:
    for most countries the year after that repeats the bridge items of the year before.
    """
    bridge = bridge.assign(
        name=bridge["geo_label"].where(bridge["geo"] != EU_AGGREGATE, "EU27").fillna(bridge["geo"])
    )
    complete = bridge[bridge["is_complete"]]
    aggregate = complete[complete["geo"] == EU_AGGREGATE]
    year = int(aggregate.loc[~aggregate["has_estimated_items"], "time_period"].max())
    current = complete[complete["time_period"] == year].sort_values(
        "gap_pct_of_inventory", ascending=False
    )
    eu_row = current[current["geo"] == EU_AGGREGATE].iloc[0]
    countries = current[current["geo"] != EU_AGGREGATE]

    widest = [
        f"{row['name']} ({row['gap_pct_of_inventory']:+.1f} %)"
        for _, row in countries.head(3).iterrows()
    ]
    notes = []
    missing = sorted(set(bridge["name"]) - set(current["name"]))
    if missing:
        notes.append(f"No complete bridge for {year}: {html.escape(', '.join(missing))}.")
    if (last_year := int(complete["time_period"].max())) > year:
        estimated = complete.loc[complete["time_period"] == last_year, "has_estimated_items"]
        notes.append(
            f"{last_year} is not shown: {estimated.sum()} of its {len(estimated)} bridges "
            "contain estimated or imputed items."
        )

    by_name = countries.sort_values("name")
    choices = pd.concat([eu_row.to_frame().T, by_name])
    options = "".join(
        f"<option value='{row['geo']}'>{html.escape(row['name'])}</option>"
        for _, row in choices.iterrows()
    )
    steps_by_geo = {
        row["geo"]: {**_bridge_values(row), "description": _bridge_description(row, year)}
        for _, row in choices.iterrows()
    }
    gap_description = (
        f"Bar chart of the gap between accounts and inventories by country, {year}, as a "
        f"percentage of the inventory total. Widest: {_join_names(widest)}. "
        f"EU27: {eu_row['gap_pct_of_inventory']:+.1f} %. "
        "All values are in the table at the end of the section."
    )
    # "<" is escaped so that no label can close the script element.
    steps_json = json.dumps(steps_by_geo).replace("<", "\\u003c")
    source_url = DATABROWSER_URL.format(code=BRIDGE_DATASET)
    return (
        "<section><h2>Greenhouse gas emissions: from accounts to inventories</h2>"
        f"<p class='meta'>Thousand tonnes of CO2 equivalent, {year} · source: Eurostat "
        f"<a href='{source_url}'><code>{BRIDGE_DATASET}</code></a>. {' '.join(notes)}</p>"
        "<p>Air emissions accounts count what the residents of a country emit, at home and "
        "abroad. Emission inventories count what is emitted from its territory, and leave "
        "international shipping and aviation out of the national total. "
        f"The gap is widest in {html.escape(_join_names(widest))}; for the EU27 it is "
        f"{eu_row['gap_pct_of_inventory']:+.1f} %.</p>"
        f"<h3>Gap between accounts and inventories, {year}</h3>"
        + _chart(_gap_chart(current), gap_description)
        + f"<h3>The bridge by country, {year}</h3>"
        "<p class='needs-charts'><label>Country: <select id='emissions-bridge-country'>"
        f"{options}</select></label></p>"
        "<p id='emissions-bridge-status' class='visually-hidden' role='status'></p>"
        + _chart(_bridge_chart(eu_row), _bridge_description(eu_row, year), div_id=BRIDGE_CHART_ID)
        + BRIDGE_SCRIPT.replace("STEPS_BY_GEO", steps_json).replace("CHART_ID", BRIDGE_CHART_ID)
        + _bridge_table(current, year)
        + "</section>"
    )


BRIDGE_SCRIPT = """<script>
(() => {
  const steps = STEPS_BY_GEO;
  document.getElementById("emissions-bridge-country").addEventListener("change", (event) => {
    const { x, right_ends, text, description } = steps[event.target.value];
    Plotly.restyle("CHART_ID", { x: [x, right_ends], text: [text, text] });
    const image = document.getElementById("CHART_ID").closest("[role=img]");
    image.setAttribute("aria-label", description);
    document.getElementById("emissions-bridge-status").textContent = description;
  });
})();
</script>"""


# Plotly closes a tooltip as soon as the pointer leaves the mark, and has no key to close it.
# Here the pointer can move onto the tooltip, for example to read it magnified, and Escape
# closes it (WCAG 1.4.13). If Plotly did not load, the page goes back to its state without charts.
PAGE_SCRIPT = """<script>
(() => {
  if (!window.Plotly) {
    document.documentElement.classList.add("no-charts");
    return;
  }
  const inTooltip = (node) => node instanceof Element && node.closest(".hoverlayer");
  const closeTooltips = () =>
    document.querySelectorAll(".js-plotly-plot").forEach((chart) => Plotly.Fx.unhover(chart));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeTooltips();
  });
  document.addEventListener("mouseout", (event) => {
    if (inTooltip(event.relatedTarget)) event.stopPropagation();
    else if (inTooltip(event.target)) closeTooltips();
  }, true);
  document.addEventListener("mousemove", (event) => {
    if (inTooltip(event.target)) event.stopPropagation();
  }, true);
})();
</script>"""


def build_dashboard(warehouse: Path, geojson_path: Path) -> str:
    geojson = json.loads(geojson_path.read_text(encoding="utf-8"))
    with duckdb.connect(str(warehouse), read_only=True) as con:
        indicators = con.execute(
            "select indicator_id, label, unit, dataset_code, map_midpoint, map_log_scale "
            "from staging.stg_config__indicators where on_dashboard order by indicator_id"
        ).fetchall()
        retrieved_on = con.execute(
            "select max(cast(retrieved_at as timestamptz))::date from raw.manifest"
        ).fetchone()[0]
        latest = con.execute(
            "select r.*, c.geo_label as country, "
            "coalesce(f.flag_meaning, '') as note "
            "from marts.mart_nuts2_latest as r "
            "inner join marts.fct_indicator_values as f using (indicator_id, geo, time_period) "
            "inner join marts.dim_geo as c on c.geo = r.country_code "
            "order by r.geo"
        ).df()
        series = con.execute(
            "select f.indicator_id, f.geo, coalesce(g.geo_label, f.geo) as geo_label, "
            "f.time_period, f.obs_value "
            "from marts.fct_indicator_values as f "
            "inner join marts.dim_geo as g using (geo) "
            "where f.geo in ?",
            [list(SERIES_STYLES)],
        ).df()
        # Eurostat's long name does not fit in a legend on a small phone.
        series.loc[series["geo"] == EU_AGGREGATE, "geo_label"] = "EU27"
        bridge = con.execute("select * from marts.mart_emissions_bridge").df()

    sections = []
    for index, indicator in enumerate(indicators):
        indicator_id, label, unit, dataset_code, map_midpoint, map_log_scale = indicator
        regional = latest[latest["indicator_id"] == indicator_id]
        year = int(regional["time_period"].max())
        current = regional[regional["time_period"] == year].copy()
        lagging = len(regional) - len(current)
        # On a log scale the map is coloured by log10(value); the colour bar shows real values.
        current["colour_value"] = (
            current["obs_value"].map(math.log10) if map_log_scale else current["obs_value"]
        )
        current["note_line"] = current["note"].where(
            current["note"] == "", "<br>" + current["note"]
        )
        colour_scale, colour_range = map_colours(current["colour_value"], map_midpoint)
        figure_map = px.choropleth(
            current,
            geojson=geojson,
            featureidkey="properties.NUTS_ID",
            locations="geo",
            color="colour_value",
            hover_name="geo_label",
            custom_data=["geo", "obs_value", "note_line"],
            color_continuous_scale=colour_scale,
            range_color=colour_range,
            labels={"colour_value": ""},
        )
        figure_map.update_traces(
            hovertemplate="<b>%{hovertext}</b> (%{customdata[0]})<br>"
            "%{customdata[1]:,.1f}%{customdata[2]}<extra></extra>"
        )
        if map_log_scale:
            ticks = log_ticks(10 ** colour_range[0], 10 ** colour_range[1])
            figure_map.update_coloraxes(
                colorbar_tickvals=[math.log10(tick) for tick in ticks],
                colorbar_ticktext=[f"{tick:,}" for tick in ticks],
            )
        # Frame continental Europe; outermost regions stay in the data but off-screen. Plotly
        # centres the map on the average latitude: that is too far south and cuts Lapland off.
        figure_map.update_geos(
            visible=False,
            projection_type="mercator",
            lataxis_range=MAP_LATITUDES,
            lonaxis_range=MAP_LONGITUDES,
            center_lat=mercator_middle(*MAP_LATITUDES),
        )
        figure_map.update_layout(margin={"l": 0, "r": 0, "t": 0, "b": 0}, height=520)

        trend = series[series["indicator_id"] == indicator_id].sort_values("time_period")
        labels = dict(zip(trend["geo"], trend["geo_label"], strict=True))
        by_year = trend.pivot(index="time_period", columns="geo", values="obs_value")
        shown = [geo for geo in SERIES_STYLES if geo in by_year]
        figure_trend = px.line(
            trend,
            x="time_period",
            y="obs_value",
            color="geo_label",
            category_orders={"geo_label": [labels[geo] for geo in shown]},
            color_discrete_map={labels[geo]: SERIES_STYLES[geo][0] for geo in labels},
            symbol="geo_label",
            symbol_map={labels[geo]: SERIES_STYLES[geo][1] for geo in labels},
            markers=True,
            labels={"time_period": "Year", "obs_value": unit, "geo_label": ""},
        )
        figure_trend.update_traces(
            marker_size=8,  # large enough to tell the shapes apart
            hovertemplate="%{fullData.name}<br>%{x}: %{y:,.1f}<extra></extra>",
        )
        # Above the plot: beside it, the legend leaves the lines no room on a phone. Placed in the
        # container, because Plotly does not move a legend tied to the plot when a phone rotates.
        figure_trend.update_layout(
            margin={"l": 0, "r": 0, "t": 10, "b": 0},
            height=360,
            legend={
                "orientation": "h",
                "yref": "container",
                "yanchor": "top",
                "y": 1,
                "itemclick": False,
                "itemdoubleclick": False,
            },
        )

        note = f" {lagging} regions have no {year} value yet and are not shown." if lagging else ""
        if map_midpoint is not None:
            scale_note = (
                f"Colour scale centred on {map_midpoint:g} and clipped to the 5th-95th percentiles"
            )
        elif map_log_scale:
            scale_note = "Logarithmic colour scale clipped to the 5th-95th percentiles"
        else:
            scale_note = "Colour scale clipped to the 5th-95th percentiles"
        quantity = f"{label} ({unit})"
        map_description = (
            f"Map of NUTS 2 regions, {year}. {quantity}. "
            f"Lowest: {_regions_at(current, current['obs_value'].min())}. "
            f"Highest: {_regions_at(current, current['obs_value'].max())}. "
            "All values are in the table after the chart."
        )
        first_year, last_year = by_year.index[0], by_year.index[-1]
        changes = "; ".join(
            f"{labels[geo]} from {by_year.at[first_year, geo]:,.1f} "
            f"to {by_year.at[last_year, geo]:,.1f}"
            for geo in shown
            if by_year.loc[[first_year, last_year], geo].notna().all()
        )
        trend_description = (
            f"Line chart, {first_year}-{last_year}. {quantity}. "
            f"From {first_year} to {last_year}: {changes}. "
            "All values are in the table after the chart."
        )
        source_url = DATABROWSER_URL.format(code=dataset_code)
        sections.append(
            f"<section><h2>{html.escape(label)}</h2>"
            f"<p class='meta'>{html.escape(unit)} · NUTS 2 regions, {year} · "
            f"source: Eurostat <a href='{source_url}'><code>{dataset_code}</code></a>. "
            f"{scale_note}; outermost regions are outside the frame, "
            "but in the table."
            f"{html.escape(note)}</p>"
            # The first chart loads plotly.js (version matched to the Python package).
            + _chart(figure_map, map_description, include_plotlyjs="cdn" if index == 0 else False)
            + _table(
                f"{label}, by region, {year}",
                ("Region", "Value", "Note", "Country", "Code"),
                (
                    (
                        row["geo_label"],
                        f"{row['obs_value']:,.1f}",
                        row["note"],
                        row["country"],
                        row["geo"],
                    )
                    for _, row in current.iterrows()
                ),
                kind="regions",
            )
            + "<h3>EU27 and selected Member States</h3>"
            + _chart(figure_trend, trend_description)
            + _table(
                f"{label}, by year",
                ("Year", *(labels[geo] for geo in shown)),
                (
                    (str(period), *("" if pd.isna(v) else f"{v:,.1f}" for v in values))
                    for period, *values in by_year[shown].itertuples()
                ),
            )
            + "</section>"
        )
    sections.append(bridge_section(bridge))

    return PAGE_TEMPLATE.format(
        sections="\n".join(sections) + PAGE_SCRIPT,
        repository=REPOSITORY_URL,
        retrieved_on=retrieved_on,
        icon=quote(ICON),
    )


PAGE_TEMPLATE = """<!doctype html>
<html lang="en" class="no-charts">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EU regional statistics</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{icon}">
<script>document.documentElement.classList.remove("no-charts");</script>
<style>
  body {{ font-family: system-ui, sans-serif; max-width: 1100px; margin: 0 auto;
         padding: 16px; color: #1f2933; background: #ffffff; }}
  h1 {{ margin-bottom: 4px; }}
  section {{ border-top: 1px solid #d9e2ec; padding-top: 16px; margin-top: 24px; }}
  html:not(.no-charts) .notice, .no-charts .needs-charts {{ display: none; }}
  .visually-hidden {{ position: absolute; width: 1px; height: 1px; margin: -1px; overflow: hidden;
                      clip-path: inset(50%); white-space: nowrap; }}
  .notice {{ border: 1px solid #52606d; padding: 12px 16px; }}
  .meta {{ color: #52606d; font-size: 0.9rem; }}
  details {{ margin: 12px 0 24px; }}
  .table {{ overflow: auto; max-height: 70vh; margin-top: 8px; }}
  thead th {{ position: sticky; top: 0; background: #ffffff;
              box-shadow: inset 0 -1px #d9e2ec; }}
  table {{ border-collapse: collapse; font-size: 0.85rem; font-variant-numeric: tabular-nums; }}
  th, td {{ padding: 4px 10px; text-align: right; border-bottom: 1px solid #d9e2ec; }}
  td {{ white-space: nowrap; }}
  tbody th {{ font-weight: 500; }}
  .regions tbody th {{ min-width: 7em; }}
  .regions :is(td, th):nth-child(n + 3) {{ text-align: left; }}
  th:first-child {{ text-align: left; }}
  summary, select {{ font: inherit; }}
  .hoverlayer .hovertext {{ pointer-events: all !important; }}
  footer {{ border-top: 1px solid #d9e2ec; margin-top: 32px; padding-top: 12px;
           color: #52606d; font-size: 0.85rem; }}
</style>
</head>
<body>
<main>
<h1>EU regional statistics</h1>
<p class="meta">Built by eu-stats-pipeline from Eurostat data. See the
<a href="quality-report.html">data quality report</a> and the
<a href="{repository}/blob/main/docs/methodology.md">methodology note</a> for validation
results and caveats.</p>
<p class="notice">The charts are not shown: they need JavaScript and the Plotly library from
cdn.plot.ly. All their values are in the tables below.</p>
{sections}
</main>
<footer>
<p>Data retrieved on {retrieved_on} from the Eurostat SDMX API. Data: © European Union
(Eurostat), reused under the
<a href="https://ec.europa.eu/eurostat/help/copyright-notice">Eurostat copyright notice</a>.
NUTS 2024 boundaries: © EuroGeographics for the administrative boundaries, distributed by
<a href="https://ec.europa.eu/eurostat/web/gisco">GISCO</a>.</p>
<p>Code, <a href="quality-report.html">quality report</a>,
<a href="{repository}/blob/main/docs/data-dictionary.md">data dictionary</a> and
<a href="{repository}/blob/main/docs/methodology.md">methodology</a>:
<a href="{repository}">{repository}</a>.</p>
</footer>
</body>
</html>
"""


def write_dashboard(warehouse: Path, geojson_path: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(build_dashboard(warehouse, geojson_path), encoding="utf-8")
