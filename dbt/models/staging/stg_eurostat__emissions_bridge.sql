-- One row per geo, bridge item and year, typed from the raw SDMX-CSV columns.
-- Every item of the table is kept here, including the LULUCF memo items.
select
    split_part(DATAFLOW, '(', 1) as dataflow,
    geo,
    indic_env as bridge_item,
    cast(TIME_PERIOD as integer) as time_period,
    try_cast(OBS_VALUE as double) as obs_value,
    nullif(OBS_FLAG, '') as obs_flag,
    coalesce(OBS_FLAG, '') like '%b%' as has_break,
    coalesce(OBS_FLAG, '') like '%e%' or coalesce(OBS_FLAG, '') like '%i%' as is_estimated,
    strptime("LAST UPDATE", '%d/%m/%y %H:%M:%S') as source_last_update
from {{ source('raw', 'emissions_bridge') }}
