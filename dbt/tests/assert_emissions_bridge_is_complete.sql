-- Completeness (warning): every bridge item is expected for the EU27 aggregate and each
-- Member State, for every year from the first complete one to the latest in the table.
-- Other countries report voluntarily or later, so their gaps are not counted.
{{ config(severity = 'warn') }}

with expected_geos as (
    select country_code as geo from {{ ref('eu27_countries') }}
    union all
    select 'EU27_2020' as geo
),

expected_years as (
    select unnest(generate_series(
        {{ var('emissions_bridge_complete_from') }},
        (select max(time_period) from {{ ref('mart_emissions_bridge') }})
    )) as time_period
),

expected_items as (
    select unnest(['{{ emissions_bridge_columns().keys() | join("', '") }}']) as bridge_item
)

select
    g.geo,
    y.time_period,
    i.bridge_item
from expected_geos as g
cross join expected_years as y
cross join expected_items as i
left join {{ ref('stg_eurostat__emissions_bridge') }} as s
    on s.geo = g.geo and s.time_period = y.time_period and s.bridge_item = i.bridge_item
where s.obs_value is null
