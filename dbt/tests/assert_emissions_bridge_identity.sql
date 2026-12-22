-- Accounting identity of the bridge, for every geo and year with all five items published:
-- accounts - residents abroad + non-residents on the territory + adjustments = inventory.
{{ config(severity = 'error') }}

select
    geo,
    time_period,
    accounts_total,
    residents_abroad,
    non_residents_on_territory,
    other_adjustments,
    inventory_total,
    accounts_total - residents_abroad + non_residents_on_territory + other_adjustments
        - inventory_total as residual
from {{ ref('mart_emissions_bridge') }}
where is_complete
  and abs(
      accounts_total - residents_abroad + non_residents_on_territory + other_adjustments
      - inventory_total
  ) > {{ var('emissions_bridge_tolerance') }}
