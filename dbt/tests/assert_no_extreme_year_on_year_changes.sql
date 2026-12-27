-- Plausibility (warning): year-on-year changes large enough to deserve a manual check.
-- The threshold of each indicator is set in dbt_project.yml: a relative change, or percentage
-- points for the unemployment rate, which has a second threshold for the relative change.
-- Changes are rounded because in binary 16.6 - 11.6 is a little more than 5: a change exactly
-- at the threshold is not above it.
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

relative_changes as (
    select *, round(obs_value / previous_value - 1, 9) as relative_change
    from series
    where previous_value is not null
      and time_period = previous_period + 1
),

changes as (
    select
        *,
        case
            when indicator_id = 'unemployment_rate' then round(obs_value - previous_value, 9)
            else relative_change
        end as change
    from relative_changes
)

select
    indicator_id,
    geo,
    previous_period,
    time_period,
    previous_value,
    obs_value,
    obs_flag,
    change,
    relative_change
from changes
where
    (
        indicator_id = 'unemployment_rate'
        and abs(relative_change) > {{ var('unemployment_relative_review_threshold') }}
    )
    or
    {% for indicator, threshold in var('year_on_year_review_thresholds').items() -%}
    (indicator_id = '{{ indicator }}' and abs(change) > {{ threshold }})
    {%- if not loop.last %}
    or {% endif %}
    {%- endfor %}
