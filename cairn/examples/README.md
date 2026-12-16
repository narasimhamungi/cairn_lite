# Example datasets

Seven synthetic datasets that exercise the core analysis. The companies, people and figures are invented. `generate.py` writes them from fixed seeds, so they are the same on every machine, and a test checks that the committed files match the generator.

| Dataset | What it shows | Expected |
|---|---|---|
| `01_clean_sme` | Sage-style nominal codes and names, a debit and credit trial balance, a long budget and control totals. | Approved |
| `02_messy_export` | Five-digit codes outside the template, abbreviations and contra names, one signed amount column with brackets, separators and pound signs, `Apr-26` month headings, and a months-across XLSX budget. | Approved after review |
| `03_broken_inputs` | A missing month, an unbalanced month, a duplicate row, an account no one can map, and a control total that disagrees. | Blocked, with each reason |
| `04_big_variances` | Revenue falls short of budget while wages, advertising and software run over. | Approved; the commentary names each driver |
| `05_two_ledgers` | Two ledgers use the same codes for different things, each with its own budget. | Approved |
| `06_second_year_reuse` | Last year's approved mapping is reused. One account was renamed and one is new. | Approved |
| `07_controls_next_period` | Every control on: a closing balance file that agrees, a locked budget, a rent accrual approved by a second person, board pack figures rounded to the pound, and August's results. A telephone bill was posted to August after August was reported. | Approved, with two restatement warnings |

Each folder holds:

- `run.toml`, the run file;
- the trial balance and budget files it names;
- `truth.csv`, the correct Standard Chart line for every account;
- `decisions.csv`, the reviewer's decisions;
- `dataset.json`, the title and description used in the report;
- in `07` only, `closing.csv`, `adjustments.csv`, `management.csv` and `previous.json`.

The decisions are what a reviewer who knew the answers would have to write: a line for every account whose automatic outcome is missing or wrong. Accounts Cairn accepts by itself, and gets right, need no decision. Material accounts always need one, because the mapping rules never accept a material account without a person confirming it.

## Running them

From the `cairn` folder:

```bash
uv run python examples/generate.py
```

```bash
uv run python examples/run_all.py
```

`run_all.py` runs and replays every dataset. It writes `outputs/<name>/` holding `pack.html`, `results.json` and `manifest.json`, plus `pack.xlsx`, `pack.pdf` and `mapping.csv` for approved runs, then `outputs/summary.json`. The summary scores the mapping suggestions against `truth.csv`:

| Score | Meaning |
|---|---|
| `coverage` | Share of accounts that got any suggested line. |
| `top_suggestion_accuracy` | Share of accounts whose suggested line is the right one. |
| `preselect_precision` | Of the suggestions confident enough to be pre-selected, the share that are right. |
| `wrong_but_preselected` | Pre-selected suggestions that are wrong, which a careless reviewer could accept. |
| `accepted_and_wrong` | Accounts mapped with no reviewer decision that ended up wrong. |
| `reviewer_decisions` | Decisions the reviewer had to write. |
| `final_accuracy` | Share of accounts on the right line after review. |

These are synthetic inputs. The scores describe how the pipeline behaves on them, not how accurate it would be on a real company's ledger.
