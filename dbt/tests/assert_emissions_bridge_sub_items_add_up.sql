-- Additivity: the transport modes must add up to their parent item, for every geo and year
-- with the parent and all its parts published.
{{ config(severity = 'error') }}

with parents as (
    select
        geo,
        time_period,
        'AEMIS_RES_ABR' as parent_item,
        residents_abroad as parent_value,
        residents_abroad_fishing + residents_abroad_land + residents_abroad_water
            + residents_abroad_air as sum_of_parts
    from {{ ref('mart_emissions_bridge') }}
    union all
    select
        geo,
        time_period,
        'AEMIS_TER_NRES' as parent_item,
        non_residents_on_territory as parent_value,
        non_residents_land + non_residents_water + non_residents_air as sum_of_parts
    from {{ ref('mart_emissions_bridge') }}
)

-- A missing part makes the sum null: the row is left to the completeness check.
select
    geo,
    time_period,
    parent_item,
    parent_value,
    sum_of_parts,
    sum_of_parts - parent_value as difference
from parents
where abs(sum_of_parts - parent_value) > {{ var('emissions_bridge_tolerance') }}
