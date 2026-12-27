# Methodology note

## Scope

Five annual regional indicators for the EU27 aggregate, the 27 Member States and their NUTS 1 and NUTS 2 regions, from reference year 2015:

| Indicator | Eurostat dataset | SDMX series key | Unit | On the dashboard |
|---|---|---|---|---|
| GDP per inhabitant | `nama_10r_2gdp` | `A.PPS_EU27_2020_HAB.` | PPS (EU27 from 2020) per inhabitant | no |
| GDP per inhabitant, EU27 = 100 | `nama_10r_2gdp` | `A.PPS_HAB_EU27_2020.` | PPS per inhabitant, % of the EU27 average | yes |
| Population on 1 January | `demo_r_d2jan` | `A.NR.T.TOTAL.` | Persons | no |
| Population density | `demo_r_d3dens` | `A.PER_KM2.` | Persons per km² | yes |
| Unemployment rate, 15–74 years | `lfst_r_lfu3rt` | `A.TOTAL.T.Y15-74.PC.` | % of labour force | yes |

The list lives in `config/datasets.yml`. Adding an indicator means adding an entry there and its name to the `indicators` variable in `dbt/dbt_project.yml`.

The pipeline also carries one national table, listed under `national_tables` in the same file: the [bridge from air emissions accounts to emission inventories](#bridge-from-air-emissions-accounts-to-inventories) (`env_ac_aibrid_r2`, series `A.GHG..THS_T.`), for every country Eurostat publishes, from 1995.

The index (EU27 = 100) and the density are the series Eurostat publishes, not values recomputed here. The dashboard shows them instead of GDP in PPS and absolute population, because both compare regions of different size and price level directly. The two absolute series stay in the pipeline: they appear in the quality report, and the population feeds the regional-to-national coherence check.

## Processing steps

1. **Ingestion.** Data come from the Eurostat SDMX 2.1 REST API in SDMX-CSV format. The GEO and OBS_FLAG codelists come as SDMX-ML. NUTS 2024 level-2 boundaries come from GISCO. Each file is recorded in `data/raw/manifest.json` with its URL, retrieval time, SHA-256 checksum and row count. A download that times out, loses the connection or gets a 429 or 5xx answer is tried up to four times, with pauses of 2, 4 and 8 seconds. Other errors stop the run at once.
2. **Raw layer.** Files are loaded into DuckDB unchanged, every column as text (`raw` schema).
3. **Staging.** dbt views type the columns, parse Eurostat's last-update timestamp and split combined status flags (for example `bep`) into separate booleans: break, estimated, provisional and low reliability.
4. **Marts.**
   - `dim_geo` classifies each code by level. It marks units that are not territorial regions: extra-regio codes ending in `Z`/`ZZ`, and "not regionalised" codes ending in `X`/`XX`, which hold zeros for the Member States. It also records whether a code exists in NUTS 2024.
   - `fct_indicator_values` keeps the EU27 scope and drops non-regional units and NUTS 3 regions.
   - `mart_nuts2_latest` keeps the latest value per NUTS 2024 region, for mapping.
   - `mart_emissions_bridge` puts the emissions bridge on one row per country and year. It is separate from the fact table because its grain is different (twelve items per country and year) and so is its scope (countries outside the EU27, no regions).
5. **Validation.** dbt tests run on every build. Errors stop the pipeline. Warnings go into the quality report for manual review.
6. **Outputs.**
   - `docs/quality-report.md`, structured by the ESS quality dimensions, and the same text as a web page, `site/quality-report.html`.
   - `docs/data-dictionary.md`, generated from the dbt model and column descriptions.
   - `site/index.html`, a static dashboard. The two pages in `site/` are published together, so they always describe the same data.

## Validation rules

| Rule | Type | Severity |
|---|---|---|
| One row per indicator, geo and year | Structure | error |
| Codes exist in the Eurostat GEO and OBS_FLAG codelists | Conformity | error |
| Value within the plausibility range set per indicator | Plausibility | error |
| Sum of NUTS 2024 level-2 populations equals the national total (±0.001 %) | Coherence | error |
| Year-on-year change above review threshold (population and population density ±5 %, GDP per inhabitant ±25 %, GDP index ±15 %, unemployment ±5 pp) | Plausibility | warning |
| NUTS 2 codes with recent data but no NUTS 2024 geometry | Comparability | warning |
| Emissions bridge: accounts and bridge items give the inventory total (±0.001 thousand tonnes) | Coherence | error |
| Emissions bridge: transport modes add up to their parent item (±0.001 thousand tonnes) | Coherence | error |
| Emissions bridge: every item published for the EU27 and each Member State since 2008 | Completeness | warning |
| Emissions bridge: adjustments change by more than 2 percentage points of the inventory total in one year | Plausibility | warning |

## Bridge from air emissions accounts to inventories

Eurostat publishes two national totals of greenhouse gas emissions. [Air emissions accounts](https://ec.europa.eu/eurostat/cache/metadata/en/env_ac_ainah_r2_sims.htm) follow the residence principle of the national accounts: they count what resident businesses and households emit, wherever they emit it. Emission inventories, reported under the UN climate convention (UNFCCC), largely follow the territory principle. The table `env_ac_aibrid_r2` explains the difference with this identity:

```
  AEMIS_RES        accounts total
- AEMIS_RES_ABR    residents abroad          (fishing vessels, land, water and air transport)
+ AEMIS_TER_NRES   non-residents on the territory           (land, water and air transport)
+ ADJ_SD           other adjustments and statistical differences
= AEMIS_TER        inventory total
```

Values are in thousand tonnes of CO2 equivalent. The gap shown on the dashboard is `AEMIS_RES - AEMIS_TER`, as a percentage of `AEMIS_TER`.

### Rules, tolerances and severities

Eurostat publishes the [validation rules](https://ec.europa.eu/eurostat/documents/1798247/6191529/AEA+validation+rules.pdf/2036ff91-ee62-ef41-675a-2fb99f8ecd49?t=1619775293810) it applies to the questionnaires countries send (2023 data collection). They were the starting point for the severities here; the thresholds are choices made for this project.

- **Identity: error, ±0.001 thousand tonnes.** An accounting identity has no plausible exception, and Eurostat also treats a violation as an error (rule 4.17). Values are published with five decimals, so rounding five of them explains a difference of at most 0.000025. One tonne leaves a margin above that, and is less than a millionth of the smallest inventory total in the table. The rule applies where all five items are published.
- **Additivity: error, ±0.001 thousand tonnes.** Same reasoning (Eurostat rules 4.18 and 4.19). It applies where the parent and all its parts are published: Serbia, for example, reports no transport modes.
- **Completeness: warning.** All twelve items are expected for the EU27 and the 27 Member States from 2008, the first year the Eurostat metadata describes as complete. A missing value is a gap at the source, not an error of the pipeline, and it must not block the monthly update. Eurostat's rule 2 also gives a warning for missing bridge items. Other countries are left out of the check.
- **Jumps in the adjustments: warning, 2 percentage points.** `ADJ_SD` is the residual of the bridge, so a sudden change can reveal a revision applied to one side only. It often crosses zero, so its own growth rate means little: the rule follows its share of the inventory total instead, between consecutive years. On the data of December 2026 the median change is 0.04 points and the threshold leaves 20 of 679 changes to review. Eurostat's plausibility rule for bridge items (rule 14) covers the transport modes, not this item.

### The same rules in VTL

The four rules are also written in VTL, the validation language of SDMX: [`vtl/emissions_bridge.vtl`](../vtl/emissions_bridge.vtl). `eustats vtl` runs them on the staging table of the last build and compares the flagged cells, and the size of each deviation, with the results of the dbt tests. It exits with an error if they differ. Both versions read their thresholds from `dbt/dbt_project.yml`. The completeness rule also needs the list of cells that must be published. That list is not written in VTL: it is built in SQL from what the dbt rule reads (the list of Member States, the first complete year, the bridge items and the latest year in the table). For this rule, VTL therefore checks independently which expected cells have no value, not which cells are expected.

The script runs on [vtlengine](https://pypi.org/project/vtlengine/), which is licensed under **AGPL-3.0**, while this repository is MIT. For this reason it is an optional extra (`pip install -e '.[vtl]'`), it is not in `requirements.txt`, and no other step of the pipeline imports it. Anyone who redistributes the pipeline together with vtlengine, or offers it as a network service, should check the AGPL terms.

### What the metadata says, and what it does not

- **Other adjustments (`ADJ_SD`).** Eurostat's [Manual for air emissions accounts](https://ec.europa.eu/eurostat/documents/3859598/7077248/KS-GQ-15-009-EN-N.pdf) (2015 edition, table 8) describes the item as "additional differences", for example emission factors that differ from those of the inventory, or "certain allocation issues"; its annex 3 says "any other differences". It is therefore a mixed item: known methodological differences and unexplained residuals cannot be told apart. The metadata does not break it down by country. A search of the national metadata pages of Czechia, Germany, Croatia, Iceland and Slovenia, where the item is largest, found no explanation of its size.
- **International bunkers.** Fuel sold for international shipping and aviation is a memo item in the inventories, outside the national total (manual, paragraph 79 and table 1; [Statistics Explained](https://ec.europa.eu/eurostat/statistics-explained/index.php/Greenhouse_gas_emission_accounts)). The accounts include the part burnt by resident operators. In the bridge that part is deducted under "residents abroad", even when the fuel was bought at home (manual, paragraphs 399 and 424). The label of the item, "use of fuel purchased abroad", is narrower than this; the metadata does not comment on the difference. International bunkers of non-residents are in neither total.
- **LULUCF.** Land use, land use change and forestry is outside both totals (manual, paragraph 269; the metadata also excludes it from the accounts). The table publishes LULUCF and an inventory total including it as separate memo items. They are kept in staging and left out of the mart. In the data, `AEMIS_TER` plus `LULUCF` gives the total with LULUCF to within 0.5 thousand tonnes, except for Germany, Switzerland, Iceland, Türkiye and the EU27 (by up to 4,275 in Türkiye, 2018). The metadata does not explain those differences.
- **Net reporting.** Countries that can only estimate the balance between the two residence items are told to report it under "residents abroad", with zero for non-residents (manual, paragraph 231). A zero there, as for Denmark in 2024, may mean this and not that non-residents emit nothing.
- **The latest year.** Eurostat estimates one year beyond what countries must report. In the data of December 2026, 26 of the 29 bridges for 2025 carry an estimated or imputed flag. For 20 countries the two residence items of 2025 repeat those of 2024 exactly, so the whole change ends up in `ADJ_SD`. The metadata does not describe this. The dashboard therefore shows the latest year with a reported EU27 bridge, and jumps flagged for 2025 should be read with caution.

## Findings worth knowing

- **Mixed NUTS versions.** The regional datasets carry codes from more than one NUTS version for the same country. For example, the Netherlands and Portugal have NUTS 2021 regions (`NL33`, `PT17`) next to their NUTS 2024 successors. Summing every 4-character code double counts the population, by up to 56 % for Portugal and, in 2015 and 2016, by 68 % for Croatia. The coherence check therefore sums NUTS 2024 regions only. The older codes stay in the fact table, flagged by `in_gisco_nuts2024 = false`.
- **Regional populations add up to the country.** In the data of 26 December 2026 the sum of the NUTS 2024 level-2 regions equals the national total exactly in 296 of 297 cases (27 countries, 2015 to 2025). The exception is Greece in 2018, where the regions give 3 persons more.
  - *Why the tolerance is ±0.001 %.* It lies between what rounding can explain and the smallest error that matters. Populations are published as whole persons, so rounding every region and the total separately explains at most 0.0003 % of a national total. The smallest region, Ceuta, holds 0.17 % of the population of Spain. The tolerance is 836 persons for Germany and 6 for Malta in 2025.
  - *Why not the ±0.5 % used before.* It had no stated reason, and it let a whole region go missing: Ceuta, Melilla, Valle d'Aosta, Guyane, Mayotte and Molise each hold less than 0.5 % of their country in 2025.
  - *Why not zero.* The check is an error and stops the monthly update. The 3 persons of Greece would have stopped every run.
- **Non-regional units.** `FRXX` and `HUXX` ("not regionalised") hold zeros. They are not regions and are excluded, like extra-regio units.
- **NUTS 3 rows.** The density dataset (`demo_r_d3dens`) also delivers NUTS 3 regions, and the SDMX key cannot select a NUTS level. `dim_geo` classifies them as `nuts3` and the fact table leaves them out, so the scope stays the same for every indicator.
- **Series breaks.** Poland's regional population shows changes of about 5 % between 2020 and 2021, flagged `b` by Eurostat. This is consistent with the 2021 census revision. These rows appear in the plausibility review with their flag, so an expected break can be told apart from a possible error.
- **A fall in population density in 2022.** In the data of December 2026, 25 of the 35 changes in density above 5 % are in 2022, and 21 of them are in Bulgaria, Poland, Greece and Croatia. National density falls from 63.0 to 58.8 persons per km² in Bulgaria, from 72.4 to 69.0 in Croatia, from 123.4 to 119.8 in Poland and from 82.3 to 80.3 in Greece. None of these rows carries a break flag.
  - *What the metadata says.* The [metadata of the regional demographic indicators](https://ec.europa.eu/eurostat/cache/metadata/en/demo_r_gind3_esms.htm) (last updated in March 2025) states that population data from 2021 take into account the 2021 census round. Bulgaria, Croatia and Poland are among the Member States that revised their population series between the 2011 and 2021 censuses, and the revisions were released in 2024. Breaks caused by major revisions are not flagged, because the series is recalculated backwards.
  - *What the data shows.* This is an inference from the data, not a statement of the metadata. The land area in `reg_area3` is constant from 2018, so the fall comes from the population. Density multiplied by land area gives the population behind the density. For 2021 it is above the average of the two 1 January populations published in `demo_r_d2jan`: by 6.5 % in Bulgaria, 4.4 % in Croatia, 2.5 % in Poland and 1.9 % in Greece. For 2022 the two differ by 0.11 % at most (Greece), which is within the rounding of the density. The density up to 2021 therefore seems to rest on the population before the revision, while the population table has been revised. The metadata says that indicators are revised with the population, and does not mention this difference. It has not been checked against an earlier download of the data.
  - *Greece.* It shows the same pattern, but it is not among the countries the metadata lists as having revised their series. The metadata does not explain its fall.

- **Two totals for the same country.** In 2024 the greenhouse gas accounts exceed the inventory total by 214 % in Malta and 135 % in Denmark. Eurostat attributes the Danish gap in CO2 emissions to [a very large shipping company](https://ec.europa.eu/eurostat/statistics-explained/index.php/Greenhouse_gas_emission_accounts). In Czechia, Slovenia and Austria the accounts are below the inventories. For the EU27 the gap is 8.9 %.
- **Large adjustments in a few countries.** `ADJ_SD` reached 14.8 % of the inventory total in Iceland (2023), 10.2 % in Slovenia and 9.8 % in Croatia. In Iceland it fell to 0.7 % the year after, the largest jump in the table.

## Limitations

- The density map uses a logarithmic colour scale, because a few city regions are more than a hundred times denser than the least populated ones.
- Outermost regions are outside the map frame. Their values are in the table below each map.
- The thresholds of the plausibility review are judgement calls, not official Eurostat validation rules. For the GDP index and the population density the change is relative. In the data of December 2026 the spread of the changes in the index grows with its level when it is measured in index points, and not when it is measured in percent. The 99th percentile of the changes is 7 points for an index below 75, 10 points between 75 and 150 and 23 points from 150; in percent it is 12 %, 9 % and 11 %. A threshold in index points would flag almost only the richest regions. The 15 % threshold leaves 11 of 3,276 changes to review. The density threshold is the one used for population and leaves 35 of 3,234 changes, 9 of them flagged as a break in series.
- The emissions bridge covers total greenhouse gases only: no other pollutants and no breakdown by economic activity.
- The bridge rules test the published figures against each other. They cannot tell whether an item is correct, only whether the items fit together.

## Sources and reuse

- Eurostat data: © European Union, reused under the [Eurostat copyright notice](https://ec.europa.eu/eurostat/help/copyright-notice) (Commission Decision 2011/833/EU).
- NUTS boundaries: © EuroGeographics for the administrative boundaries, distributed by [GISCO](https://ec.europa.eu/eurostat/web/gisco).
- The sample files in `tests/fixtures/` are an unmodified subset of the same public data (Italy, the Netherlands, Portugal and Poland; for the emissions bridge every country from 2008, with the LULUCF memo items for Italy only).
