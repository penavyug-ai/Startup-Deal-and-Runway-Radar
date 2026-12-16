# Startup Deal & Runway Radar: scoring module design

As of 2026-12-15, config version v3

## Summary

The scoring module scores each startup from 0 to 100 with sector-specific weights. It tags red flags, caps the score when critical flags fire, and logs every result for future ML.

- The module covers four sectors: B2B SaaS, EV/Clean-Tech, Deep-Tech/Hardware, and Consumer/Food.
- The module is pure, deterministic Python. Version 1 uses no ML and no paid APIs.
- Money is a plain number with no currency, and decimals are allowed. Users enter monthly opex, and the module derives burn from it.
- Startups arrive as CSV rows, one per startup, read with pandas. Column names match the input names below. A blank cell means not provided.
- The score uses static runway, with no growth assumed. Only the runway simulator projects growth.

## Architecture

```mermaid
flowchart TD
    A["Startup inputs<br/>Raw metrics, monthly opex"] --> B["Derived metrics<br/>Gross profit, net burn, runway, burn multiple"]
    B --> C["Component scores<br/>5 sub-scores times sector weights"]
    B --> F["Red-flag rules<br/>Critical, warning, info"]
    K["Versioned config<br/>Weights, floors, rules, cap"] --> C
    K --> F
    C --> T["Total and knockout cap<br/>1 critical caps at 60, 2 or more cap at 40"]
    F --> T
    T --> O["Score breakdown and flags<br/>Shown in the UI"]
    T --> L["Score log<br/>Inputs, version, scores, flags"]
    L -.-> M["Future ML model<br/>Trained on the log and outcomes"]
```

The module turns inputs into derived metrics. It scores and flags those metrics in parallel against one versioned config. Critical flags cap the total, and the module logs every run. The dashed link is future work.

## Inputs and derived metrics

Users enter raw metrics only. The module recomputes scores, flags, and derived values on every read.

| Input | Unit | Used for |
| --- | --- | --- |
| name, sector, description | text | Identity, search |
| cash_on_hand | number | Runway |
| monthly_revenue | number per month | Gross profit, burn multiple |
| revenue_growth_mom | percent | Traction, Stalled Growth flag |
| revenue_growth_yoy | percent | Traction, burn multiple |
| gross_margin | percent | Margin health, unit economics |
| monthly_opex | number per month | Burn |
| ip_status | none, proprietary_tech, patent_pending, or patent_granted | Moat |
| capex_next_12m | number | High Capex flag |
| commercial_stage | seed or series_a | Whether LTV/CAC counts in traction, unit economics and capex flags |
| cac, ltv | number, required at Series A, optional at Seed | Traction at Series A, unit economics flags |

Every input except description is required. cac and ltv are required only at Series A. A startup with no revenue (monthly_revenue = 0) does not need gross_margin, revenue_growth_mom, or revenue_growth_yoy, because they count as 0.

The module derives these values:

- Gross profit = monthly_revenue × gross_margin
- Net burn = monthly_opex − gross profit
- Runway in months = cash_on_hand ÷ net burn. Runway is unlimited when net burn is 0 or less.
- Burn multiple = net burn over a year ÷ revenue added over that year
  - Net burn over a year = net burn × 12
  - Revenue added over the year = monthly_revenue × 12 × YoY ÷ (100 + YoY). This is annual revenue now minus annual revenue a year ago.
  - YoY covers twelve months, so one unusual month moves the multiple less than MoM × 12 did in v1.

## Sector default weights

Each sector has its own weights, and each sector's weights sum to 100. These numbers are rule-of-thumb starting points, not industry benchmarks.

| Component | B2B SaaS | EV/Clean-Tech | Deep-Tech/HW | Consumer/Food |
| --- | --- | --- | --- | --- |
| Gross margin | 20 | 25 | 10 | 35 |
| Runway | 20 | 30 | 30 | 20 |
| Revenue traction | 35 | 20 | 10 | 25 |
| IP/asset moat | 0 | 15 | 40 | 0 |
| Capital efficiency | 25 | 10 | 10 | 20 |

Seed and Series A startups use the same weights and are scored on every component. A startup with no revenue scores 0 on gross margin, on growth, and on capital efficiency.

- B2B SaaS weights growth and efficiency highest. Software companies rarely hold patents, so IP gets no weight.
- EV/Clean-Tech needs heavy capital, so runway and the path to a positive margin get the most weight.
- Deep-Tech/HW startups often have no revenue and long build cycles, so IP and runway get the most weight.
- Consumer/Food margins are thin, so gross margin gets the most weight and IP gets none.

The total uses this formula:

```latex
\text{total} = \frac{\sum (\text{weight} \times \text{subscore})}{\sum \text{weight}} \times 100
```

The division keeps the total between 0 and 100 after users edit the weights. The sums run only over components whose inputs are all present.

## Floors, targets and excellent levels

Each metric has a floor, a target and an excellent level. The sub-score follows straight lines through four points:

| Point | Sub-score |
| --- | --- |
| Zero point, one band width (target minus floor) past the floor, never below 0 | 0 |
| Floor | 0.2 |
| Target | 0.85 |
| Excellent | 1.0 |

The curve has no cliff at the floor, so a value just under the floor still earns a little. Values past the target keep earning up to the excellent level. The 0.2 and 0.85 shares are `band_curve` in the config.

| Metric | B2B SaaS | EV/Clean-Tech | Deep-Tech/HW | Consumer/Food |
| --- | --- | --- | --- | --- |
| Gross margin, percent | 50, 80, 90 | 0, 25, 40 | 20, 50, 70 | 20, 45, 60 |
| Runway, months | 3, 18, 30 | 3, 24, 36 | 3, 24, 36 | 3, 18, 30 |
| YoY growth, percent | 20, 75, 150 | 15, 50, 100 | 5, 30, 80 | 15, 40, 80 |
| MoM growth, percent | 1, 5, 10 | 1, 4, 8 | 0.5, 3, 6 | 1, 3, 6 |
| Burn multiple, lower is better | 3, 1, 0.5 | 4, 1.5, 0.75 | 4, 1.5, 0.75 | 4, 1.5, 0.75 |

Each cell lists floor, target, excellent. The excellent levels are starting points to tune.

These rules apply to all sectors:

- At Series A, traction blends YoY growth (0.5), MoM growth (0.3) and LTV/CAC (0.2). LTV/CAC uses floor 1, target 3, excellent 5. A blank CAC or LTV scores the LTV/CAC part 0 and adds the Needs Data flag. A CAC of 0 gives no ratio, so it scores 0 too.
- At Seed, traction blends YoY growth and MoM growth only, and they share the LTV/CAC weight. CAC and LTV are optional and never change the score.
- IP moat scores 0 for none, 0.4 for proprietary tech, 0.7 for patent pending, and 1.0 for patent granted.

The module handles these edge cases:

- A burn multiple with no revenue added over the year scores 0. A net burn of 0 or less scores full points.
- A startup with no revenue scores 0 on traction, whatever growth is entered.
- The CSV loader and the form reject blank names, numbers that are not finite, and numbers out of range, so the scorer only sees valid input.
- No value is guessed for a missing input. The score becomes a range. The low end, `capped_total`, counts the component as 0. The high end, `score_high`, gives it full points. Both go through the same knockout caps. Ranking uses the low end, so leaving out a weak metric never raises a startup's rank. The Needs Data flag names the missing fields and the share of the weight that was scored.

## Red flags and knockout cap

The module checks a rule list. Each rule has an id, a condition, a severity, and a message. Critical flags cap the total score.

| Flag | Condition | Severity |
| --- | --- | --- |
| Runway < 6 Months | runway < 6 | Critical |
| Negative Unit Economics | gross margin ≤ 0, or LTV/CAC < 1 at Series A | Critical |
| High Capex / Unproven Scale | capex_next_12m > cash_on_hand at Seed | Critical |
| Runway Under 12 Months | 6 ≤ runway < 12 | Warning |
| High Burn | burn multiple > 3, or net burn > 3 × revenue | Warning |
| Low Gross Margin | gross margin below the sector floor | Warning |
| No IP Moat | ip_status = none, only where IP has weight above 0 | Warning |
| Stalled Growth | MoM growth ≤ 0 and revenue > 0 | Warning |
| Needs Data | a required field is missing | Warning |
| Strong Unit Economics | LTV/CAC ≥ 3 at Seed. Never changes the score | Positive |

The knockout cap works like this:

- One critical flag caps the score at 60.
- Two or more critical flags cap the score at 40.
- Warning and Info flags never cap the score.
- The breakdown states the cap and its cause, for example "Capped from 72 to 60: Runway < 6 Months".

The score breakdown lists each component's raw value, the threshold applied, the points earned out of the points possible, and a one-line reason.

## Weight versioning and score logging

A versioned config holds the weights. The app logs every new score with its inputs in the SQLite `score_log` table, and that log becomes the future ML training set. A startup gets a new row only when its inputs or the config version change.

- One config file, `scoring/configs/scoring_v3.json`, holds the sector weights, band levels, band curve, traction mix, IP scores, flag thresholds, cap values, and a `version` id. The flag rules themselves are in code.
- Any change to the config creates a new version. Old versions stay unchanged. `scoring_v1.json` and `scoring_v2.json` are kept as records. The v3 code does not read them.
- Each score_log row holds the timestamp, startup name, sector, the config version, the raw total, the capped total, and the cap reason. It also holds three JSON columns: `inputs` for the input metrics, `components` for each component's value, sub-score and points, and `flags` for each flag's id, label, severity and message.
- Outcomes come later. The three outcomes are raised next round, still operating, and shut down. They live in a separate `outcomes` table, one row per startup event, and become the ML labels. See [data_model_design.md](data_model_design.md).

## Future ML path

ML replaces the hand-set weights only after enough labelled outcomes exist. The rule-based score stays as the baseline that ML must beat.

1. Collect the logged scores and the real outcomes, which are the labels.
2. Train one model with sector as an input feature. Per-sector data will be small, so four separate models would overfit.
3. Start each sector from its hand-set weights. Let a sector's learned weights move away from those only as its data grows.
4. Ship ML scores only if they beat the rule-based baseline on held-out deals. Keep the per-component breakdown so each score stays explainable.

## Open questions on hold

- [ ] Should the cap values stay at 60 and 40?
- [ ] Should planned capex come out of the cash used for runway?
- [ ] Should a startup with 1 month of runway be capped harder than one with 5.9 months?
- [ ] Should several warnings together lower the score?
- [ ] Should weights differ between Seed and Series A as well as by sector?
