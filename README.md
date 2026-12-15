# Startup Deal & Runway Radar

A Streamlit app that scores startups from 0 to 100, tags red flags, compares startups side by side, and projects each startup's cash month by month.

The scoring is deterministic Python with sector-specific weights. It uses no ML and no paid APIs. The design is in [docs/scoring_module_design.md](docs/scoring_module_design.md).

## Features

- Intake. Load startups from uploaded CSV files, from every CSV in a local folder, or from a form.
- Scores. A ranked table of all startups. Each startup has a breakdown of points per component, its red flags, and the cap reason when a critical flag caps the score.
- Search and compare. Filter by name, sector, minimum score, or flag, then compare 2 or 3 startups side by side.
- Runway simulator. Every startup projects from its own inputs. Pick one startup to adjust its monthly revenue growth, gross margin, and monthly operating spend with sliders. Two more sliders set the horizon and the cash crunch window. Each startup that runs out of cash inside the window gets a red card.

## Setup

The app needs Python 3.11 or later. On Windows, run these commands from the project folder:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Run

```powershell
.\.venv\Scripts\python.exe -m streamlit run streamlit_app.py
```

The app opens at http://localhost:8501. On the first run it creates `data/radar.db` and loads the 8 seed startups from `data/seed`.

## Test

```powershell
.\.venv\Scripts\python.exe -m pytest
```

The two `test_invalid_weights_are_rejected` tests fail at the moment, because weight validation is switched off in `scoring/config.py` and `scoring/engine.py`.

## CSV format

One row per startup. Column names match the fields below, and a blank cell means the value was not provided. Money is a plain number with no currency, and decimals are allowed. Percentages run from 0 to 100.

| Column | Required | Values |
| --- | --- | --- |
| name | Yes | Text |
| sector | Yes | b2b_saas, ev_cleantech, deeptech_hardware, or consumer_food |
| description | No | Text |
| cash_on_hand | Yes | Number |
| monthly_revenue | Yes | Number. Enter 0 for a pre-revenue startup |
| revenue_growth_mom | Yes, unless pre-revenue | Percent |
| revenue_growth_yoy | Yes, unless pre-revenue | Percent |
| gross_margin | Yes, unless pre-revenue | Percent |
| monthly_opex | Yes | Number |
| ip_status | Yes | none, proprietary_tech, patent_pending, or patent_granted |
| capex_next_12m | Yes | Number |
| commercial_stage | Yes | pre_revenue, pilot, or scaling |
| cac, ltv | No | Number |
| as_of | No | Date as YYYY-MM-DD |

A missing required value scores its component 0 and adds the Incomplete Data flag. When a startup name appears again, the row with the later `as_of` date replaces the older one.

## Storage

The app stores data in SQLite at `data/radar.db`. Git ignores this file.

- The `startups` table holds raw inputs. The app scores every startup again on each page load, so a config change applies to all of them.
- The `score_log` table keeps a row each time a startup's inputs or the config version change. A row holds the score, the input metrics, the points per component, and the flags.

## Project layout

| Path | Contents |
| --- | --- |
| `streamlit_app.py` | The Streamlit app |
| `app/db.py` | SQLite storage |
| `app/simulator.py` | Monthly cash projection. It reuses the scoring module's burn formula |
| `scoring/` | Scoring module: inputs, derived metrics, component scores, red flags, and the knockout cap |
| `scoring/configs/scoring_v2.json` | Sector weights, pre-revenue weights, floors, targets and excellent levels, flag thresholds, and cap values |
| `data/seed/` | Seed CSV files, one per sector |
| `tests/` | Pytest tests for the scoring module |
| `docs/` | Design documents |
| `graphs/` | Diagrams of the scoring pipeline and sector weights |
