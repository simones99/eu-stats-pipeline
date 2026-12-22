{#- Bridge items of env_ac_aibrid_r2 (INDIC_ENV codes) and their column names in the mart. -#}
{% macro emissions_bridge_columns() %}
    {{ return({
        'AEMIS_RES': 'accounts_total',
        'AEMIS_RES_ABR': 'residents_abroad',
        'AEMIS_RES_ABR_FWTR': 'residents_abroad_fishing',
        'AEMIS_RES_ABR_LTR': 'residents_abroad_land',
        'AEMIS_RES_ABR_WTR': 'residents_abroad_water',
        'AEMIS_RES_ABR_ATR': 'residents_abroad_air',
        'AEMIS_TER_NRES': 'non_residents_on_territory',
        'AEMIS_TER_NRES_LTR': 'non_residents_land',
        'AEMIS_TER_NRES_WTR': 'non_residents_water',
        'AEMIS_TER_NRES_ATR': 'non_residents_air',
        'ADJ_SD': 'other_adjustments',
        'AEMIS_TER': 'inventory_total',
    }) }}
{% endmacro %}
