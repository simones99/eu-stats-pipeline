-- Plausibility (warning): the "other adjustments and statistical differences" (ADJ_SD) are the
-- residual of the bridge, so a sudden change in their weight deserves a manual check.
-- They are compared as a share of the inventory total, in percentage points: they often cross
-- zero, which makes a relative change of the item itself meaningless.
{{ config(severity = 'warn') }}

with series as (
    select
        geo,
        time_period,
        other_adjustments,
        adjustments_pct_of_inventory as adjustments_pct,
        has_estimated_items,
        has_break,
        lag(adjustments_pct_of_inventory) over by_geo as previous_pct,
        lag(time_period) over by_geo as previous_period
    from {{ ref('mart_emissions_bridge') }}
    where adjustments_pct_of_inventory is not null
    window by_geo as (partition by geo order by time_period)
)

select
    geo,
    previous_period,
    time_period,
    other_adjustments,
    previous_pct,
    adjustments_pct,
    adjustments_pct - previous_pct as change_pp,
    has_estimated_items,
    has_break
from series
where time_period = previous_period + 1
  and abs(adjustments_pct - previous_pct) > {{ var('emissions_adjustment_jump_pp') }}
