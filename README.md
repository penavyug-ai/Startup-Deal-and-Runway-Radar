# Startup Deal & Runway Radar

A Streamlit app that scores startups from 0 to 100, tags red flags, compares startups side by side, and projects each startup's cash month by month.

The scoring is deterministic Python with sector-specific weights.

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
| monthly_revenue | Yes | Number. Enter 0 for a startup with no revenue |
| revenue_growth_mom | Yes, unless revenue is 0 | Percent |
| revenue_growth_yoy | Yes, unless revenue is 0 | Percent |
| gross_margin | Yes, unless revenue is 0 | Percent |
| monthly_opex | Yes | Number |
| ip_status | Yes | none, proprietary_tech, patent_pending, or patent_granted |
| capex_next_12m | Yes | Number |
| commercial_stage | Yes | seed or series_a |
| cac, ltv | At Series A. Optional at Seed | Number |
| as_of | No | Date as YYYY-MM-DD |

No value is guessed for a missing required field. The score shows as a range: the low end counts the blank component as 0, the high end gives it full points. Ranking and filters use the low end, so a blank never beats an honest answer. The Needs Data warning names the fields to ask the startup for. The loader rejects a file whose row has a blank name, an `as_of` date in the future, a number that is not finite (such as `nan` or `inf`), or a number out of range: money, CAC and LTV below 0, gross margin outside -100 to 100, MoM growth outside -100 to 1000, YoY growth outside -100 to 10000. The error names the file line. When a startup name appears again, the fields the new row fills in replace the stored ones, and blank cells keep the stored values. A row with an older `as_of` date than the stored one is skipped. Old stage names still load: `pre_revenue` and `pilot` read as `seed`, `scaling` and `Series A` read as `series_a`.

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
| `scoring/configs/scoring_v3.json` | Sector weights, floors, targets and excellent levels, flag thresholds, and cap values |
| `data/seed/` | Seed CSV files, one per sector |
| `tests/` | Pytest tests for the scoring module |
| `docs/` | Design documents |
| `graphs/` | Diagrams of the scoring pipeline and sector weights |
