# Cairn Lite

Drop in a trial balance and a budget, confirm where the uncertain accounts go, and get a management pack: budget against actual, commentary on what moved, P&L by month, balance sheet and the checks that were run.

A personal project. It has been tested on synthetic data and no practitioner has used it, so do not rely on its figures for real decisions.

## Try it

Requires [uv](https://docs.astral.sh/uv/). No database, Docker or sign-in. From this folder:

```bash
uv sync --all-packages
uv run cairn serve
```

Open http://127.0.0.1:8000 and press **Try it with sample files**, or upload your own. The page listens on this computer only, has no sign-in, and deletes what you upload when you stop it.

![The pack made from the sample files](docs/upload-result.png)

## What it does that a spreadsheet does not

- Refuses to report on books that do not balance, have a month missing or a duplicate row.
- Refuses files whose signs look reversed, or that look like year-to-date balances instead of monthly movements. Both are heuristics.
- Makes you decide where unsure and material accounts go.
- Records hashes of inputs, code and outputs, so `cairn replay` can prove a re-run gives the same pack.

## What it does not do

No foreign currency, intercompany elimination, cash flow or forecast. It says *what* moved, not *why*. Two ledgers are added together. The commentary is from templates; no language model is involved.

## Command line

```bash
uv run cairn run examples/datasets/04_big_variances --out out/04
uv run cairn replay examples/datasets/04_big_variances out/04
```

`run` writes `pack.html`, `pack.pdf`, `pack.xlsx`, `results.json`, `mapping.csv` and `manifest.json`. It exits 0 when approved, 2 when a check blocks it and 1 when the folder cannot be run. `replay` exits 3 if anything differs. `examples/README.md` describes the sample datasets.

### The run file

```toml
[company]
name = "Larkspur Components Ltd"
currency = "GBP"
# amounts_in = "thousands" # optional: units (default), thousands or millions

[periods]
first = "2026-04"        # the first month of the financial year
reporting = "2026-09"    # the month the pack reports; up to 12 months after first
# every = 3              # optional: 3 for quarterly figures dated at quarter end, or 12
#                        # for one annual period with first = reporting = the year end (default 1)

[materiality]
variance_amount = "2500" # a variance is material at this size and
variance_percent = "5"   # this percentage of budget, both written as text
mapping_amount = "25000" # accounts this large need an explicit mapping decision
# management_tolerance = "1" # optional: allowed difference from management figures

[review]
decisions = "decisions.csv"   # ledger,account_code,line_code
prepared_by = "Sam Patel"
approved_by = "Jo Okafor"     # must be a different person
# prior = "prior.csv"         # last year's mapping: ledger,account_code,account_name,line_code
# rules = "rules.csv"         # company rules: line_code,low,high,phrase
# closing = "closing.csv"     # the ledger's closing balances: ledger,account_code,balance
# adjustments = "adjustments.csv" # line_code,period,amount,reason,evidence,prepared_by,approved_by
# management = "management.csv"   # figures already reported: line_code,period,amount
# previous = "previous.json"  # the results.json of the previous run

[[actuals]]                   # one block per ledger
file = "trial_balance.csv"
ledger = "main"
entity = "SME"
# movements = true           # skip the year-to-date check: these really are monthly movements
control_rows = 211            # optional control totals
control_debits = "1023456.78"
# [actuals.columns]           # name a column when discovery is unsure
# account_code = "A/C"
# account_type = "Type"       # optional: the ledger's own type, such as "Profit and Loss",
#                             # "Current Liabilities" or "Expenses"
# account_group = "Category"  # optional: a heading such as "Depreciation"

[budget]                      # or [[budget]], one per ledger
file = "budget.csv"
ledger = "main"
entity = "SME"
# sheet = "Budget FY27"       # for a workbook
# locked_sha256 = "..."       # the approved budget's hash: `cairn lock DATASET` prints it
```

Actuals are monthly movements in a long layout, with a period column and an `OPENING` period for opening balances. They can have debit and credit columns or one signed amount column. A budget can be long, or months across as in a spreadsheet. Amounts may use thousands separators, a pound sign or brackets for negatives. An amount Cairn cannot read is reported with its row and column, never treated as zero.

The control totals cover every row in the file, opening balances and months outside the run included. `control_debits` is the total of the rows whose net amount is a debit, so a row with both a debit and a credit counts only its net.

### Controls and the next period

Each of these is optional. Each one that is named runs on every run:

- **Closing balances** (`review.closing`). The run checks each account's opening balance plus its movements against the closing balance the ledger reports. It blocks on any difference and names the account. Amounts are debit positive.
- **Opening P&L balances.** This check always runs. An opening balance on a P&L account blocks, because last year's profit belongs in retained earnings.
- **Budget lock** (`locked_sha256`). After the budget is approved, run `cairn lock DATASET` and add the line it prints to the budget's table. If the file changes after that, the run blocks.
- **Management adjustments** (`review.adjustments`). These are journals made on top of the ledger, such as an accrual the ledger missed.
  - Each one names a postable line, a month in the run and a debit-positive amount, with a reason, evidence, the preparer and a different approver.
  - Each month's adjustments must add up to zero.
  - The pack shows a reconciliation from the ledger figure, through the adjustments, to the reported figure.
  - `results.json` lists the adjustments without their reason or evidence text.
- **Management figures** (`review.management`). These are figures already reported, such as the board pack's revenue. Write them as the pack presents them, so revenue is positive.
  - The period is a month or `YTD` for a P&L line, and the reporting month for a balance sheet line.
  - A difference larger than `management_tolerance` blocks.
- **Previous run** (`review.previous`). This is a copy of the last run's `results.json`. It produces warnings, never blocks:
  - a file whose columns were renamed;
  - a new account, an account that has gone, or an account mapped to a different line;
  - a reported month, or the reported balance sheet, that has changed since it was reported;
  - at year end, opening balances that differ from last year's close, with last year's profit and dividends closed into retained earnings.

An approved run also writes `pack.pdf` and `mapping.csv`. `mapping.csv` lists every mapped account in the prior-mapping format, so the next period can name it as `review.prior`. A name that starts with a formula character is written with a leading apostrophe, and the prior loader removes it again.

### Workbooks from a spreadsheet program

A trial balance saved from Google Sheets reads like any other workbook. A spreadsheet program can still change the data. Google Sheets turns a code such as `0030` into the number 30, and the run then blocks on an unmapped account `30`. Format the code column as plain text before you export.

## Code

| Package | Contents |
|---|---|
| `cairn-adapters` | CSV and XLSX reading, type detection by content, column profiling. |
| `cairn-calc` | Budget variances with materiality. Pure functions. |
| `cairn-core` | Mapping, validation, statements, commentary, rendering, the `cairn` command and the upload page. |

## Checks

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run lint-imports
uv run pytest
```

## History

Cairn Lite is the analysis core of a larger personal project. That project also had a multi-user web app with a database, sign-in, roles, approval gates and an audit log. None of it is included here: Cairn Lite keeps only the analysis and the local upload page.
