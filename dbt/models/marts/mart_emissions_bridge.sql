-- The bridge laid out on one row per geo and year, with the gap between the two totals.
-- LULUCF memo items stay in staging: they are not part of the bridge identity.
{% set identity_items = ['AEMIS_RES', 'AEMIS_RES_ABR', 'AEMIS_TER_NRES', 'ADJ_SD', 'AEMIS_TER'] %}
{% set columns = emissions_bridge_columns() %}
with items as (
    select
        *,
        bridge_item in ('{{ identity_items | join("', '") }}') as in_identity
    from {{ ref('stg_eurostat__emissions_bridge') }}
    where bridge_item in ('{{ columns.keys() | join("', '") }}')
),

bridge as (
    select
        geo,
        time_period,
        {% for item, column in columns.items() %}
        max(obs_value) filter (where bridge_item = '{{ item }}') as {{ column }},
        {% endfor %}
        count(obs_value) filter (where in_identity) = {{ identity_items | length }} as is_complete,
        coalesce(bool_or(is_estimated) filter (where in_identity), false) as has_estimated_items,
        coalesce(bool_or(has_break) filter (where in_identity), false) as has_break,
        max(source_last_update) as source_last_update
    from items
    group by geo, time_period
)

select
    b.geo,
    g.geo_label,
    eu.country_code is not null as is_eu27,
    b.time_period,
    {% for column in columns.values() %}
    b.{{ column }},
    {% endfor %}
    b.is_complete,
    b.has_estimated_items,
    b.has_break,
    b.accounts_total - b.inventory_total as gap,
    100 * (b.accounts_total - b.inventory_total) / b.inventory_total as gap_pct_of_inventory,
    100 * b.other_adjustments / b.inventory_total as adjustments_pct_of_inventory,
    b.source_last_update
from bridge as b
left join {{ ref('stg_eurostat__geo') }} as g on g.geo = b.geo
left join {{ ref('eu27_countries') }} as eu on eu.country_code = b.geo
