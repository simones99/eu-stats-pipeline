# eu-stats-pipeline

A small, reproducible data pipeline for EU regional data and national greenhouse gas emissions. It downloads Eurostat datasets through the SDMX API and records the lineage of every file. It then validates the data with explicit, documented rules and publishes three outputs: a data quality report, a data dictionary and a dashboard.

**Live dashboard:** [simones99.github.io/eu-stats-pipeline](https://simones99.github.io/eu-stats-pipeline/) (rebuilt monthly from live Eurostat data)

![Dashboard: GDP per inhabitant by NUTS 2 region, EU27 = 100](docs/img/dashboard.png)

## What it does

```
Eurostat SDMX API ─┐
GEO / OBS_FLAG     ├─► data/raw (+ manifest.json) ─► DuckDB raw ─► dbt staging ─► dbt marts ─► report, dictionary, dashboard
GISCO NUTS 2024 ───┘                                                  │
                                                            validation (dbt tests)
```

- **Ingestion with lineage.** It reads SDMX-CSV data and SDMX-ML codelists. Every file is stored with its source URL, retrieval time and SHA-256 checksum.
- **Modelling in dbt on DuckDB.** Typed staging views and analysis-ready marts, with a description for every model and column.
- **Validation.**
  - Structure, codelist conformity and plausibility ranges.
  - A coherence check: the regional population must sum to the national total.
  - Year-on-year changes that need a manual review.
  - NUTS version comparability.
  - Emissions bridge: four rules on the accounting identity between air emissions accounts and emission inventories, its sub-items, its completeness and jumps in its adjustments. All four are also written in [VTL](vtl/emissions_bridge.vtl), the SDMX validation language, and checked against the SQL version.
- **Quality report** structured by the ESS quality dimensions. It reports flag shares (estimated, provisional, break in series), completeness, timeliness and every check result. It is [published with the dashboard](https://simones99.github.io/eu-stats-pipeline/quality-report.html), from the same run; [docs/quality-report.md](docs/quality-report.md) is the copy of the last committed run.
- **Data dictionary** generated from the dbt project: [docs/data-dictionary.md](docs/data-dictionary.md).
- **Dashboard.** A static HTML page with NUTS 2 maps and national time series (`site/index.html`) for GDP per inhabitant relative to the EU27 average, population density and unemployment, plus the bridge from greenhouse gas accounts to inventories by country, published on [GitHub Pages](https://simones99.github.io/eu-stats-pipeline/).

The methods, the validation rules and what they found are described in the [methodology note](docs/methodology.md). Among the findings: Eurostat's regional tables mix NUTS 2021 and NUTS 2024 codes, which double counts regional totals unless handled. Another: Malta's greenhouse gas emissions for 2024 are three times as high in the accounts, which follow resident companies abroad, as in the inventories.

## Run it

Requires Python 3.11+.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt -e .

eustats run              # live Eurostat data: ingest, load, dbt build, report
eustats run --offline    # same pipeline on the sample files in tests/fixtures
```

Individual steps: `eustats ingest | load | build | report`. Use `--out DIR` to write the outputs somewhere other than the repository.

`python -m eustats.review_study` compares the year-on-year review with the Hidiroglou-Berthelot method on the last build, by planting errors in a copy of the data ([results](docs/methodology.md#testing-the-year-on-year-review)).

The VTL version of the emissions rules needs an optional package:

```bash
pip install -e '.[vtl]'   # installs vtlengine
eustats vtl               # runs the VTL rules on the last build and compares them with the SQL ones
```

vtlengine is licensed under AGPL-3.0. It is not needed for anything else and is not a dependency of the pipeline ([details](docs/methodology.md#the-same-rules-in-vtl)).

## Tests

```bash
pytest -q          # unit tests and an offline end-to-end run, including all dbt checks
ruff check src tests
```

CI runs both on every pull request and on every push to `main`, without vtlengine, so the tests that compare VTL and SQL are skipped. It then installs vtlengine and runs those tests. The `publish` workflow runs the pipeline on live data once a month (or on demand). It keeps the quality report, data dictionary and dashboard as a build artifact for review, and deploys the dashboard and the quality report to GitHub Pages together.

## Project layout

```
config/datasets.yml   indicators and national tables, SDMX keys, plausibility ranges
src/eustats/          ingestion, loading, report, dictionary, dashboard, CLI
dbt/                  staging and mart models, data tests, reference seeds
vtl/                  emissions bridge rules in VTL
docs/                 methodology, quality report and data dictionary (last committed live run)
tests/                pytest suite and offline fixtures
```

## Data sources

This is an independent project, not affiliated with Eurostat.

Eurostat data © European Union, reused under the Eurostat copyright notice. NUTS boundaries © EuroGeographics, distributed by GISCO. See the [methodology note](docs/methodology.md#sources-and-reuse).

## License

MIT. The optional `vtl` extra installs vtlengine, which has its own licence (AGPL-3.0).
