# Credit Milestone Clock (CMC)

CMC is a small command-line tool. It reads an Azure Cost Management export that you downloaded yourself and, service by service and UTC day by day, shows how the usage compares with a conservative reading of a "consecutive days of qualifying services" credit milestone.

- **Offline.** It never opens a network connection.
- **No credentials.** It needs no Azure login, subscription ID, or API key. It only reads the file you give it.
- **No dependencies.** Python standard library only.

CMC is an unofficial tool. It is not affiliated with, endorsed by, or sponsored by Microsoft. See [Limitations and disclaimer](#limitations-and-disclaimer).

## Install

CMC needs Python 3.8 or later and nothing else. (We develop and run the test suite on Python 3.14; we have not run it on older versions.)

```sh
git clone <repository-url> cmc
cd cmc
python3 -m pip install .        # optional; installs the `cmc` command
```

You can also skip installation and run `python3 -m cmc` from the repository root.

## Usage

1. In the Azure portal, open Cost Management and export your costs as a CSV file, by day and by service. Keep only the date, service, cost, and (if present) currency columns, and remove anything else before you share the file with anyone.
2. Run CMC on the file:

```sh
cmc report export.csv
python3 -m cmc report export.csv --as-of 2026-05-02 --json
cmc report export.csv --declare declarations.json --min-services 10 --days 60
```

The report date defaults to today (UTC). Use `--as-of YYYY-MM-DD` to replay a past date. `--json` prints machine-readable output: ISO dates, exact amounts as strings, derived rates rounded to six decimals, and `null` where evidence is missing.

### Input format

| Need | Accepted column names (first match wins) |
| --- | --- |
| Date | `Date`, `UsageDate` (formats `YYYY-MM-DD`, `MM/DD/YYYY`, `YYYYMMDD`) |
| Service | `ServiceName`, `MeterCategory` |
| Cost (USD) | `CostUSD`, `CostInBillingCurrency`, `PreTaxCost`, `Cost` |

Amounts must be in USD. If you use a cost column other than `CostUSD`, CMC rejects the file when a currency column (`BillingCurrencyCode`, `BillingCurrency`, `CurrencyCode`, `Currency`) names another currency. If your export has no currency column, check the currency yourself.

The optional `--declare` file is a UTF-8 JSON object that maps service names (as they appear in the export) to one of three states you assert yourself: `enabled`, `estimated_start`, `award_confirmed`.

### Options

| Option | Default | Meaning |
| --- | --- | --- |
| `--min-services` | 10 | Minimum size of the common service group |
| `--threshold` | 1 | A service qualifies on a day when its daily total is strictly above this USD amount |
| `--days` | 60 | Target number of consecutive days |
| `--lag` | 1 | Number of most recent UTC days treated as unsettled (0–3) |
| `--risk-threshold` | 1.20 | Inclusive daily USD cutoff for the reset-risk list |
| `--monthly-target` | 3000 | 30-day cost target in USD |
| `--as-of` | today (UTC) | Report date |
| `--declare` | none | JSON file of declared states |
| `--json` | off | Emit JSON |

## Example

The repository contains a synthetic export, [`examples/sample-export.csv`](examples/sample-export.csv), and a declarations file. All service names and amounts are invented.

```sh
cmc report examples/sample-export.csv --declare examples/declarations.json \
    --as-of 2026-05-06 --min-services 3 --days 5
```

Excerpt of the output:

```text
Credit Milestone Clock | 2026-05-06 UTC
Settled through 2026-05-05 UTC | lag 1 day(s)
Internal milestone open | 1/5 consecutive days with at least 3 same services each above $1
Streak group: Example Compute, Example Database, Example Storage

Daily UTC results
...
2026-05-04 (settled) | above threshold: Example Compute, Example Storage
  Example Compute: reconciled ($4.00)
  Example Database: used ($1.00)
  Example Queue: used ($0.30)
  Example Storage: reconciled ($2.50)
  Example Search: pending (no data)
...
Service states
  Example Compute: reconciled (2026-05-05, $4.20)
  Example Search: estimated_start (declared)
  Conflict for Example Compute: declared enabled, billing shows reconciled from 2026-05-05

High reset risk (last 3 settled days, ≤ $1.20)
  Example Database: 2026-05-03 $0.90, 2026-05-04 $1.00, 2026-05-05 $1.15
```

Example Database costs exactly $1.00 on 2026-05-04, which does not qualify because the threshold is strict, so the streak ends there. Example Search appears only in the declarations file, so CMC has no cost rows for it and marks every settled day `pending`.

## States

CMC uses seven state labels. Four are derived from your billing rows; three are declarations you make.

| State | Meaning | Where it comes from |
| --- | --- | --- |
| `reconciled` | Reconciled. The service has a cost row above the threshold. | Cost row |
| `used` | Used. The service has a cost row, but at or below the threshold. | Cost row |
| `awaiting_billing` | Awaiting billing. No row yet for a date still inside the unsettled window (`--lag`). | Missing row, unsettled date |
| `pending` (cost shown as `no data`) | Evidence missing. No row for a date that should already be settled. CMC never treats a missing row as zero; the JSON cost is `null`. A real `$0.00` row is an observed cost, not `pending`. | Missing row, settled date |
| `enabled` | Enabled, as you declare it. | Your declaration |
| `estimated_start` | Internal estimate that the clock has started, as you declare it. | Your declaration |
| `award_confirmed` | Award confirmed by Microsoft, as you declare it. | Your declaration |

The first four appear in the daily view. A service's overall state is its most recent billing state, or your declaration if it has no cost rows. When a declaration disagrees with billing, CMC uses billing and lists the conflict.

## How it calculates

- **Daily qualification.** Costs for each service on each UTC date are added up, including negative adjustments. A service qualifies when the total is strictly above `--threshold`.
- **Settlement.** The last `--lag` UTC dates ending on the report date are unsettled. The latest settled date is the report date minus the lag.
- **Fixed-group streak.** Starting at the latest settled date and walking backward, CMC keeps the group of services that qualified on every day so far. The streak ends when fewer than `--min-services` remain or when a group member has a missing row (it is then listed under `blocked_by_pending`).
- **High reset risk.** A service whose observed daily cost is at or below `--risk-threshold` on any of the three most recent settled dates.
- **Next-day warning.** From the observed daily costs in the last seven settled dates, CMC fits a least-squares line (needs at least three observations) and projects the next day. It warns when the observed minimum or the projection is at or below the threshold. With fewer than three observations it reports `insufficient_evidence` instead of guessing.
- **Rolling 30 days.** Observed costs for the 30 settled UTC dates are totalled, divided by 30, and compared with `--monthly-target`. `pending_days` counts dates with at least one missing row.

## Tests

```sh
python3 -m unittest -q
```

The test fixtures contain synthetic data only.

## Limitations and disclaimer

- CMC is **not** an official Microsoft tool and is not affiliated with or endorsed by Microsoft. "Microsoft", "Azure", and "Microsoft for Startups" are trademarks of Microsoft; we use the names only to describe the file format and the milestone being modelled.
- CMC does **not** determine eligibility. Its output is an estimate based on a conservative reading of milestone rules and on the file you supply. Whether any milestone is met, and whether any credit is awarded, is decided solely by Microsoft. Do not rely on CMC for financial, legal, or eligibility decisions.
- The result is only as good as the export. Billing data can arrive late or be adjusted; export dates and service names are used as given. Rules can change, so check the current official terms.
- CSV input and USD amounts only. Declarations support only the three states above. With no network access, CMC cannot verify anything against Azure.
- The software is provided "as is", without warranty of any kind.

## License

Licensed under the Apache License, Version 2.0. See `LICENSE`.
