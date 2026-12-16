# Startup Deal & Runway Radar: data model and storage design

As of 2026-12-12. This design builds on [scoring_module_design.md](scoring_module_design.md).

## Summary

All four features share three tables in one SQLite file. Scores and derived metrics are never stored. The scoring config lives in versioned JSON files in the repo.

| Table | Holds | Written by |
| --- | --- | --- |
| `startups` | Raw metrics for deals and portfolio companies | Form, CSV upload, seed loader |
| `score_log` | One row per distinct scoring result | Scoring module |
| `outcomes` | What later happened to a startup | Manual entry, later |

## Shapes considered

| | Shape A (chosen) | Shape B |
| --- | --- | --- |
| Portfolio companies | Rows in `startups` with `pipeline_stage = portfolio` | A separate `portfolio_companies` table |
| Scoring config | Versioned JSON files in `config/`, reviewed in git | A `scoring_configs` table edited from the UI |
| Outcome labels | An `outcomes` table, one row per startup event | Columns on `score_log` |

Shape A wins on three counts.

- Portfolio companies use the same metrics as deals. A second table would copy the schema and the CSV parser.
- Config files give each version one owner, the repo. A config table adds an edit path, a migration, and a UI with no requirement behind it.
- An outcome belongs to a startup, not to one scoring run. One startup has many log rows and one outcome history.

## Table `startups`

| Column | Type | Rule |
| --- | --- | --- |
| `id` | integer, primary key | |
| `name` | text, unique, case-insensitive | Required. The upsert key for CSV. |
| `sector` | enum | Required. `b2b_saas`, `ev_cleantech`, `deeptech_hardware`, `consumer_food` |
| `pipeline_stage` | enum | `screening` or `portfolio`. Default `screening`. |
| `description` | text | Optional. Used by keyword search. |
| `cash_on_hand` | real | Optional |
| `monthly_revenue` | real | Optional |
| `revenue_growth_mom` | real, percent | Optional |
| `gross_margin` | real, percent | Optional. Can be negative. |
| `monthly_opex` | real | Optional |
| `ip_status` | enum | Optional. `none`, `proprietary_tech`, `patent_pending`, `patent_granted` |
| `capex_next_12m` | real | Optional |
| `commercial_stage` | enum | Optional. `seed`, `series_a` |
| `cac`, `ltv` | real | Optional |
| `source` | enum | `seed`, `form`, or `csv` |
| `created_at`, `updated_at` | timestamp | |

Money is stored as plain real numbers with no currency, so decimals are allowed. A null metric means "not provided". The scoring module gives a startup with a null metric a score range, from 0 for that component to full points, and the Needs Data flag. Saving a startup under a stored name merges it: only non-null fields replace stored values.

## Table `score_log`

The table is append-only. Each row records one distinct scoring result.

| Column | Type |
| --- | --- |
| `id` | integer, primary key |
| `startup_id` | foreign key to `startups` |
| `scored_at` | timestamp |
| `config_version` | text, for example `v1` |
| `weights` | JSON, the weights in effect, including slider edits |
| `inputs` | JSON, a snapshot of the startup's metrics |
| `subscores` | JSON, per component |
| `flags` | JSON, flag ids |
| `raw_total`, `capped_total` | real |
| `dedup_key` | text, unique. A hash of `startup_id`, `inputs`, `config_version`, and `weights`. |

Streamlit reruns the page on every slider move. Logging each rerun would flood the table with copies. The unique `dedup_key` makes logging idempotent. An insert that matches an existing key is skipped, so scoring the same thing twice writes one row.

## Table `outcomes`

| Column | Type |
| --- | --- |
| `id` | integer, primary key |
| `startup_id` | foreign key to `startups` |
| `outcome` | enum: `raised_next_round`, `still_operating`, `shut_down` |
| `recorded_at` | timestamp |

The table is empty in v1. It becomes the ML label source.

## Scoring config files

- Each version is one file, for example `config/scoring_v1.json`. It holds weights, floors, targets, flag rules, and cap values.
- A published file is never edited. A change means a new file, `scoring_v2.json`.
- Slider edits in the UI are session-only. They never change a file. The log row stores them in `weights`.

## Input boundary

The form and the CSV upload are the only ways data enters. Both parse rows into one startup model at the API boundary. Code past the boundary trusts that model.

- A row with no `name` or an unknown `sector` is rejected. The upload response names the row number and the reason.
- A row with a missing metric is accepted with that field null.
- A value of the wrong type, such as text in `cash_on_hand`, rejects the row.
- CSV columns match the `startups` column names. The app offers a template CSV for download.
- A CSV row whose `name` already exists updates that startup. Uploading the same file twice gives the same end state.

## Seed data

- The seed loader runs on every app start.
- It upserts the four seed screening startups and the two portfolio companies by name.
- A restart restores seed rows to their original values and leaves other rows alone.

## Open question: persistence on free hosting

Render's free tier and Streamlit Community Cloud lose local files on restart. The SQLite file goes with them. Seed rows come back on startup. User-added startups and the whole `score_log` are lost.

The loss matters most for `score_log`, because it is meant to collect ML training data over months.

| Option | `score_log` survives a restart | Within the brief's stack |
| --- | --- | --- |
| Keep SQLite and accept the loss for the demo | No | Yes |
| Keep SQLite and add a CSV export button for `score_log` | Only what someone exported | Yes |
| Move to a free hosted Postgres later, with the same tables | Yes | No |

The tables use plain SQL types, so a move to Postgres changes the connection string and not the schema.
