-- Plausibility (warning): year-on-year changes large enough to deserve a manual check.
-- Thresholds: population and population density +/-5 %, GDP per inhabitant +/-25 %, GDP index
-- (EU27 = 100) +/-15 %, unemployment +/-5 percentage points. They are set in dbt_project.yml.
-- Rows flagged as a break in series are reported too, with the flag, so the reviewer can tell
-- an expected methodological break from a possible data error.
{{ config(severity = 'warn') }}

with series as (
    select
        indicator_id,
        geo,
        time_period,
        obs_value,
        obs_flag,
        lag(obs_value) over (partition by indicator_id, geo order by time_period) as previous_value,
        lag(time_period) over (partition by indicator_id, geo order by time_period) as previous_period
    from {{ ref('fct_indicator_values') }}
    where obs_value is not null
),

changes as (
    select
        *,
        case
            when indicator_id = 'unemployment_rate' then obs_value - previous_value
            else obs_value / previous_value - 1
        end as change
    from series
    where previous_value is not null
      and time_period = previous_period + 1
)

select
    indicator_id,
    geo,
    previous_period,
    time_period,
    previous_value,
    obs_value,
    obs_flag,
    change
from changes
where
    {% for indicator, threshold in var('year_on_year_review_thresholds').items() -%}
    (indicator_id = '{{ indicator }}' and abs(change) > {{ threshold }})
    {%- if not loop.last %}
    or {% endif %}
    {%- endfor %}
