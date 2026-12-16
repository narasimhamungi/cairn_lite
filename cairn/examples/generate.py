"""Generate the synthetic example datasets.

Every dataset comes from ``random.Random(seed)``, so the files are the same on every run and
machine. Postings are double entry: each month's movements add up to zero, and the bank
account takes the balancing amount. Each folder holds a ``run.toml``, the data files, a
``truth.csv`` with the correct line for every account, and a ``decisions.csv``.

The decisions are what a reviewer who knew the answers would have to write: a line for every
account whose automatic outcome is missing or wrong. Everything Cairn accepts by itself, and
gets right, needs no decision. The companies, people and figures are invented.

Run from the ``cairn`` folder::

    uv run python examples/generate.py
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import random
import re
import tempfile
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from cairn_core.analysis.config import load_config
from cairn_core.analysis.inputs import load_file
from cairn_core.analysis.outputs import results_json
from cairn_core.analysis.pipeline import run_folder, standard_chart, standard_template
from cairn_core.analysis.review import review_accounts

HERE = Path(__file__).resolve().parent
CENT = Decimal("0.01")
FIRST = "2026-04"
REPORTING = "2026-09"
YEAR = tuple(f"{2026 + (3 + i) // 12:04d}-{(3 + i) % 12 + 1:02d}" for i in range(12))
RUN_MONTHS = YEAR[: YEAR.index(REPORTING) + 1]
SEASON = (1.00, 0.96, 1.04, 0.92, 0.88, 1.06, 1.10, 1.12, 0.90, 0.95, 1.00, 1.07)
FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)
MODIFIED = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")


@dataclass(frozen=True)
class Account:
    """One account: its code and name in the export, its correct line, and how it moves."""

    code: str
    name: str
    line: str
    kind: str  # revenue, cost, depreciation, accumulated, drift, loan, bank, equity
    base: int = 0  # monthly size for P&L accounts, drift size for balance sheet ones
    opening: int = 0
    shock: float = 1.0


@dataclass
class Book:
    """The rows a ledger produces: (period, code, name, amount), debit positive."""

    ledger: str
    entity: str
    accounts: tuple[Account, ...]
    rows: list[tuple[str, str, str, Decimal]] = field(default_factory=list)


SME_ACCOUNTS = (
    Account("0030", "Office equipment", "BS.NCA.FIXTURES", "equity", opening=36000),
    Account(
        "0031",
        "Office equipment depreciation",
        "BS.NCA.ACC_DEPRECIATION",
        "accumulated",
        opening=-12000,
    ),
    Account("1100", "Trade debtors", "BS.CA.RECEIVABLES", "drift", base=2500, opening=48000),
    Account("1200", "Bank current account", "BS.CA.BANK", "bank", opening=25000),
    Account("2100", "Trade creditors", "BS.CL.PAYABLES", "drift", base=1500, opening=-22000),
    Account("2202", "VAT liability", "BS.CL.VAT", "drift", base=800, opening=-8000),
    Account("2300", "Bank loan", "BS.NCL.BORROWINGS", "loan", base=500, opening=-30000),
    Account("3000", "Ordinary shares", "BS.EQUITY.SHARE_CAPITAL", "equity", opening=-1000),
    Account("3200", "Profit and loss reserve", "BS.EQUITY.RETAINED", "retained"),
    Account("4000", "Sales - products", "PL.REV.GOODS", "revenue", 42000),
    Account("4010", "Sales - services", "PL.REV.SERVICES", "revenue", 15000),
    Account("4900", "Discounts allowed", "PL.REV.RETURNS", "cost", 600),
    Account("5000", "Materials purchased", "PL.COGS.MATERIALS", "cost", 18000),
    Account("5100", "Carriage inwards", "PL.COGS.FREIGHT", "cost", 900),
    Account("6000", "Subcontractor costs", "PL.COGS.SUBCONTRACT", "cost", 4000),
    Account("7000", "Gross wages", "PL.STAFF.WAGES", "cost", 14000),
    Account("7006", "Employers national insurance", "PL.STAFF.SOCIAL", "cost", 1600),
    Account("7010", "Pension contributions", "PL.STAFF.PENSION", "cost", 700),
    Account("7100", "Rent", "PL.PREMISES.RENT", "cost", 3000),
    Account("7103", "Business rates", "PL.PREMISES.RATES", "cost", 800),
    Account("7200", "Electricity", "PL.PREMISES.UTILITIES", "cost", 450),
    Account("7300", "Advertising", "PL.SELLING.MARKETING", "cost", 1200),
    Account("7400", "Travelling", "PL.SELLING.TRAVEL", "cost", 500),
    Account("7502", "Telephone and internet", "PL.ADMIN.TELECOM", "cost", 350),
    Account("7504", "Computer software", "PL.ADMIN.IT", "cost", 600),
    Account("7600", "Legal fees", "PL.ADMIN.LEGAL", "cost", 400),
    Account("7601", "Audit and accountancy fees", "PL.ADMIN.AUDIT", "cost", 500),
    Account("7700", "Insurance", "PL.ADMIN.INSURANCE", "cost", 300),
    Account("7900", "Bank charges", "PL.ADMIN.BANK", "cost", 80),
    Account("7903", "Loan interest paid", "PL.FINANCE.INTEREST", "cost", 250),
    Account("8000", "Depreciation", "PL.DA.DEPRECIATION", "depreciation", 900),
)

MESSY_ACCOUNTS = (
    Account("00300", "Fixtures & fittings - cost", "BS.NCA.FIXTURES", "equity", opening=24000),
    Account("00310", "F&F - accum depn", "BS.NCA.ACC_DEPRECIATION", "accumulated", opening=-9000),
    Account("11000", "Debtors control", "BS.CA.RECEIVABLES", "drift", base=1800, opening=31000),
    Account("11500", "Prepayments", "BS.CA.PREPAYMENTS", "drift", base=300, opening=2400),
    Account("12000", "Main bank current a/c", "BS.CA.BANK", "bank", opening=14000),
    Account("21000", "Creditors control", "BS.CL.PAYABLES", "drift", base=1200, opening=-15000),
    Account("21500", "Accruals", "BS.CL.ACCRUALS", "drift", base=400, opening=-3200),
    Account("22000", "VAT control", "BS.CL.VAT", "drift", base=600, opening=-5100),
    Account("22100", "PAYE/NI control", "BS.CL.PAYROLL_TAX", "drift", base=300, opening=-2900),
    Account("30000", "Share cap", "BS.EQUITY.SHARE_CAPITAL", "equity", opening=-100),
    Account("32000", "Ret. earnings b/f", "BS.EQUITY.RETAINED", "retained"),
    Account("40100", "Sales - consultancy", "PL.REV.SERVICES", "revenue", 26000),
    Account("40200", "Product sales UK", "PL.REV.GOODS", "revenue", 9000),
    Account("40900", "Disc allowed", "PL.REV.RETURNS", "cost", 300),
    Account("50100", "Purch - raw mats", "PL.COGS.MATERIALS", "cost", 4200),
    Account("50500", "Carr. inwards", "PL.COGS.FREIGHT", "cost", 350),
    Account("70100", "Salaries & wages", "PL.STAFF.WAGES", "cost", 12500),
    Account("70150", "Ers NIC", "PL.STAFF.SOCIAL", "cost", 1400),
    Account("71000", "Office rent", "PL.PREMISES.RENT", "cost", 2100),
    Account("72000", "Light & heat", "PL.PREMISES.UTILITIES", "cost", 320),
    Account("73000", "Adv & promo", "PL.SELLING.MARKETING", "cost", 900),
    Account("75000", "Tel & bband", "PL.ADMIN.TELECOM", "cost", 280),
    Account("75500", "Software subs", "PL.ADMIN.IT", "cost", 750),
    Account("76000", "Prof fees", "PL.ADMIN.LEGAL", "cost", 650),
    Account("78000", "Depn - F&F", "PL.DA.DEPRECIATION", "depreciation", 500),
    Account("79000", "Bank chgs", "PL.ADMIN.BANK", "cost", 60),
)


def money(value: float | int | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(CENT)


def _opening(book: Book) -> None:
    fixed = [a for a in book.accounts if a.opening]
    total = sum((Decimal(a.opening) for a in fixed), Decimal(0))
    for account in book.accounts:
        amount = -total if account.kind == "retained" else Decimal(account.opening)
        if amount:
            book.rows.append(("OPENING", account.code, account.name, money(amount)))


def _month(book: Book, rng: random.Random, month: str, noise: float) -> None:
    season = SEASON[YEAR.index(month)]
    postings: list[tuple[Account, Decimal]] = []
    depreciation = Decimal(0)
    for account in book.accounts:
        shock = account.shock if month >= "2026-06" else 1.0
        if account.kind in {"revenue", "cost"}:
            size = account.base * season * (1 + rng.gauss(0, noise)) * shock
            postings.append((account, money(-size if account.kind == "revenue" else size)))
        elif account.kind == "depreciation":
            depreciation = money(account.base)
            postings.append((account, depreciation))
        elif account.kind == "drift":
            postings.append((account, money(rng.gauss(0, account.base))))
        elif account.kind == "loan":
            postings.append((account, money(account.base)))
    for account in book.accounts:
        if account.kind == "accumulated":
            postings.append((account, -depreciation))
    bank = next(a for a in book.accounts if a.kind == "bank")
    postings.append((bank, -sum((amount for _, amount in postings), Decimal(0))))
    order = {a.code: i for i, a in enumerate(book.accounts)}
    for account, amount in sorted(postings, key=lambda pair: order[pair[0].code]):
        if amount:
            book.rows.append((month, account.code, account.name, amount))


def build_book(
    ledger: str, entity: str, accounts: Sequence[Account], seed: int, noise: float = 0.06
) -> Book:
    rng = random.Random(seed)  # noqa: S311 - synthetic test data, not security
    book = Book(ledger, entity, tuple(accounts))
    _opening(book)
    for month in RUN_MONTHS:
        _month(book, rng, month, noise)
    return book


def budget_rows(accounts: Iterable[Account]) -> list[tuple[str, str, str, Decimal]]:
    """A whole-pound budget for every P&L account and every month of the year."""
    rows = []
    for month in YEAR:
        season = Decimal(str(SEASON[YEAR.index(month)]))
        for account in accounts:
            if account.kind in {"revenue", "cost", "depreciation"}:
                size = (Decimal(account.base) * season).quantize(Decimal(1))
                if account.kind == "depreciation":
                    size = Decimal(account.base)
                rows.append(
                    (
                        month,
                        account.code,
                        account.name,
                        -size if account.kind == "revenue" else size,
                    )
                )
    return rows


def write_csv(path: Path, header: Sequence[str], rows: Iterable[Sequence[object]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def write_xlsx(
    path: Path, sheet: str, header: Sequence[str], rows: Iterable[Sequence[object]]
) -> None:
    """A workbook whose bytes do not depend on when it was written."""
    book = Workbook()
    page = book.active
    if page is None:
        raise RuntimeError("a new workbook has no sheet")
    page.title = sheet
    page.append(list(header))
    for row in rows:
        page.append(list(row))
    book.properties.created = book.properties.modified = datetime(2026, 1, 1)
    raw = io.BytesIO()
    book.save(raw)
    fixed = io.BytesIO()
    with (
        zipfile.ZipFile(raw) as source,
        # Stored, not deflated: deflate output depends on the zlib version, so the bytes
        # would differ between machines. The entry headers are fixed for the same reason.
        zipfile.ZipFile(fixed, "w", zipfile.ZIP_STORED) as target,
    ):
        for info in sorted(source.infolist(), key=lambda item: item.filename):
            data = source.read(info.filename)
            if info.filename == "docProps/core.xml":
                data = MODIFIED.sub(rb"\g<1>2026-01-01T00:00:00Z\g<2>", data)
            entry = zipfile.ZipInfo(info.filename, FIXED_ZIP_TIME)
            entry.create_system = 3
            entry.external_attr = 0o644 << 16
            target.writestr(entry, data, compress_type=zipfile.ZIP_STORED)
    path.write_bytes(fixed.getvalue())


def debit_credit(rows: Iterable[tuple[str, str, str, Decimal]]) -> list[tuple[str, ...]]:
    return [
        (period, code, name, f"{amount}" if amount > 0 else "", f"{-amount}" if amount < 0 else "")
        for period, code, name, amount in rows
    ]


def debits(rows: Iterable[tuple[str, str, str, Decimal]]) -> Decimal:
    return sum((amount for *_, amount in rows if amount > 0), Decimal(0))


def run_toml(
    company: str,
    actuals: Sequence[str],
    budgets: Sequence[str],
    *,
    variance: str = "2500",
    percent: str = "5",
    mapping: str = "25000",
    prior: bool = False,
) -> str:
    review = (
        '[review]\ndecisions = "decisions.csv"\n'
        'prepared_by = "Sam Patel"\napproved_by = "Jo Okafor"\n'
    )
    if prior:
        review += 'prior = "prior.csv"\n'
    return (
        f'[company]\nname = "{company}"\ncurrency = "GBP"\n\n'
        f'[periods]\nfirst = "{FIRST}"\nreporting = "{REPORTING}"\n\n'
        f'[materiality]\nvariance_amount = "{variance}"\nvariance_percent = "{percent}"\n'
        f'mapping_amount = "{mapping}"\n\n{review}\n'
        + "\n".join(actuals)
        + "\n"
        + "\n".join(budgets)
    )


def file_block(table: str, file: str, ledger: str, entity: str, extra: str = "") -> str:
    return f'[{table}]\nfile = "{file}"\nledger = "{ledger}"\nentity = "{entity}"\n{extra}'


def write_truth(folder: Path, truth: dict[tuple[str, str], str | None]) -> None:
    write_csv(
        folder / "truth.csv",
        ("ledger", "account_code", "line_code"),
        [(ledger, code, line or "") for (ledger, code), line in truth.items()],
    )


def truth_of(book: Book) -> dict[tuple[str, str], str | None]:
    return {(book.ledger, a.code): a.line for a in book.accounts}


def write_decisions(folder: Path, truth: dict[tuple[str, str], str | None]) -> int:
    """Write the decisions a reviewer who knew the answers would need, and count them."""
    header = ("ledger", "account_code", "line_code")
    write_csv(folder / "decisions.csv", header, [])
    config = load_config(folder)
    actuals = [load_file(spec) for spec in config.actuals]
    budgets = [load_file(spec) for spec in config.budgets]
    chart, template = standard_chart(), standard_template()
    accounts, _ = review_accounts(actuals, config, chart, template, budgets)
    needed = [
        (a.ledger, a.account_code, truth[(a.ledger, a.account_code)])
        for a in accounts
        if truth.get((a.ledger, a.account_code))
        and a.final_line != truth[(a.ledger, a.account_code)]
    ]
    write_csv(folder / "decisions.csv", header, needed)
    return len(needed)


def describe(folder: Path, title: str, text: str) -> None:
    (folder / "dataset.json").write_text(
        json.dumps({"title": title, "description": text}, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def clean_sme(
    folder: Path, seed: int, company: str, accounts: Sequence[Account] = SME_ACCOUNTS
) -> Book:
    """A Sage-style debit and credit trial balance with a long budget, with control totals."""
    book = build_book("main", "SME", accounts, seed)
    write_csv(
        folder / "trial_balance.csv",
        ("Period", "Nominal Code", "Account Name", "Debit", "Credit"),
        debit_credit(book.rows),
    )
    write_csv(
        folder / "budget.csv",
        ("Period", "Nominal Code", "Account Name", "Amount"),
        budget_rows(book.accounts),
    )
    controls = f'control_rows = {len(book.rows)}\ncontrol_debits = "{debits(book.rows)}"\n'
    toml = run_toml(
        company,
        [file_block("[actuals]", "trial_balance.csv", "main", "SME", controls)],
        [file_block("budget", "budget.csv", "main", "SME")],
    )
    (folder / "run.toml").write_text(toml, encoding="utf-8", newline="\n")
    return book


def make_01(folder: Path) -> None:
    book = clean_sme(folder, 101, "Larkspur Components Ltd")
    write_truth(folder, truth_of(book))
    describe(
        folder,
        "Clean SME export",
        "Sage-style nominal codes and names, a debit and credit trial balance, a long "
        "budget and control totals. Expected to be approved.",
    )


def _signed(amount: Decimal, index: int) -> str:
    text = f"{abs(amount):,.2f}"
    text = f"£{text}" if index % 7 == 0 else text
    return f"({text})" if amount < 0 else text


def _month_label(period: str) -> str:
    if period == "OPENING":
        return "Opening"
    names = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return f"{names[int(period[5:]) - 1]}-{period[2:4]}"


def make_02(folder: Path) -> None:
    book = build_book("main", "MX", MESSY_ACCOUNTS, 202, noise=0.08)
    rows = [
        (_month_label(p), code, name, _signed(amount, i))
        for i, (p, code, name, amount) in enumerate(book.rows)
    ]
    write_csv(folder / "tb_export.csv", ("Month", "A/C", "Description", "Balance"), rows)
    plan = budget_rows(book.accounts)
    names: dict[str, str] = {}
    amounts: dict[str, list[int]] = {}
    for _period, code, name, amount in plan:
        names.setdefault(code, name)
        amounts.setdefault(code, []).append(int(amount))
    header = ["Code", "Account", *(_month_label(m) for m in YEAR), "Total"]
    write_xlsx(
        folder / "budget.xlsx",
        "Budget FY27",
        header,
        [[int(code), names[code], *values, sum(values)] for code, values in amounts.items()],
    )
    toml = run_toml(
        "Fernhill Advisory Ltd",
        [
            file_block(
                "[actuals]",
                "tb_export.csv",
                "main",
                "MX",
                '[actuals.columns]\naccount_code = "A/C"\n',
            )
        ],
        [file_block("budget", "budget.xlsx", "main", "MX", 'sheet = "Budget FY27"\n')],
        variance="1500",
        mapping="15000",
    )
    (folder / "run.toml").write_text(toml, encoding="utf-8", newline="\n")
    write_truth(folder, truth_of(book))
    describe(
        folder,
        "Messy export",
        "Five-digit codes outside the template, abbreviations and contra names, one signed "
        "amount column with brackets, thousands separators and pound signs, month headings "
        "such as Apr-26, and a months-across XLSX budget. Expected to be approved after "
        "review.",
    )


def make_03(folder: Path) -> None:
    book = build_book("main", "SME", SME_ACCOUNTS, 303)
    rows = [row for row in book.rows if row[0] != "2026-06"]  # a missing month
    rows = [
        (p, c, n, a + 100 if (p, c) == ("2026-05", "7100") else a) for p, c, n, a in rows
    ]  # an unbalanced month
    duplicate = next(row for row in rows if row[:2] == ("2026-07", "7200"))
    rows.insert(rows.index(duplicate), duplicate)  # a duplicate row
    rows = [(p, c, n, a - 250 if (p, c) == ("2026-08", "1200") else a) for p, c, n, a in rows]
    rows.append(("2026-08", "X101", "Zq transfer", Decimal("250.00")))  # an unmapped account
    write_csv(
        folder / "trial_balance.csv",
        ("Period", "Nominal Code", "Account Name", "Debit", "Credit"),
        debit_credit(rows),
    )
    write_csv(
        folder / "budget.csv",
        ("Period", "Nominal Code", "Account Name", "Amount"),
        budget_rows(book.accounts),
    )
    controls = f'control_rows = {len(rows)}\ncontrol_debits = "{debits(rows) + 100}"\n'
    toml = run_toml(
        "Larkspur Components Ltd",
        [file_block("[actuals]", "trial_balance.csv", "main", "SME", controls)],
        [file_block("budget", "budget.csv", "main", "SME")],
    )
    (folder / "run.toml").write_text(toml, encoding="utf-8", newline="\n")
    write_truth(folder, {**truth_of(book), ("main", "X101"): None})
    describe(
        folder,
        "Broken inputs",
        "A missing month, an unbalanced month, a duplicate row, an account no one can map "
        "and a control total that disagrees. Expected to be blocked, with each reason "
        "shown and no figures.",
    )


def make_04(folder: Path) -> None:
    shocks = {"4000": 0.80, "4010": 0.85, "7000": 1.15, "7300": 1.9, "7504": 2.5}
    accounts = tuple(replace(a, shock=shocks.get(a.code, 1.0)) for a in SME_ACCOUNTS)
    book = clean_sme(folder, 404, "Harrow Mill Foods Ltd", accounts)
    write_truth(folder, truth_of(book))
    describe(
        folder,
        "Big variances",
        "Revenue falls short of budget from June while wages, advertising and software "
        "run over. The commentary should name each of them.",
    )


TRADING = (
    Account("1200", "Bank current account", "BS.CA.BANK", "bank", opening=18000),
    Account("1100", "Trade debtors", "BS.CA.RECEIVABLES", "drift", base=1500, opening=22000),
    Account("2100", "Trade creditors", "BS.CL.PAYABLES", "drift", base=900, opening=-12000),
    Account("3000", "Ordinary shares", "BS.EQUITY.SHARE_CAPITAL", "equity", opening=-500),
    Account("3200", "Profit and loss reserve", "BS.EQUITY.RETAINED", "retained"),
    Account("4000", "Sales - products", "PL.REV.GOODS", "revenue", 30000),
    Account("5000", "Materials purchased", "PL.COGS.MATERIALS", "cost", 13000),
    Account("7000", "Gross wages", "PL.STAFF.WAGES", "cost", 8000),
    Account("7100", "Rent", "PL.PREMISES.RENT", "cost", 2500),
)
CONSULTING = (
    Account("1200", "Bank current account", "BS.CA.BANK", "bank", opening=9000),
    Account("1100", "Trade debtors", "BS.CA.RECEIVABLES", "drift", base=1200, opening=15000),
    Account("3000", "Ordinary shares", "BS.EQUITY.SHARE_CAPITAL", "equity", opening=-100),
    Account("3200", "Profit and loss reserve", "BS.EQUITY.RETAINED", "retained"),
    Account("4000", "Consultancy fees", "PL.REV.SERVICES", "revenue", 21000),
    Account("5000", "Subcontractor costs", "PL.COGS.SUBCONTRACT", "cost", 7000),
    Account("7000", "Directors salaries", "PL.STAFF.DIRECTORS", "cost", 6000),
    Account("7100", "Business rates", "PL.PREMISES.RATES", "cost", 700),
)


def make_05(folder: Path) -> None:
    truth: dict[tuple[str, str], str | None] = {}
    actuals, budgets = [], []
    for ledger, entity, accounts, seed in (
        ("trading", "TRD", TRADING, 501),
        ("consulting", "CON", CONSULTING, 502),
    ):
        book = build_book(ledger, entity, accounts, seed)
        write_csv(
            folder / f"tb_{ledger}.csv",
            ("Period", "Nominal Code", "Account Name", "Debit", "Credit"),
            debit_credit(book.rows),
        )
        write_csv(
            folder / f"budget_{ledger}.csv",
            ("Period", "Nominal Code", "Account Name", "Amount"),
            budget_rows(book.accounts),
        )
        actuals.append(file_block("[actuals]", f"tb_{ledger}.csv", ledger, entity))
        budgets.append(file_block("[budget]", f"budget_{ledger}.csv", ledger, entity))
        truth |= truth_of(book)
    toml = run_toml("Brightwater Group", actuals, budgets, variance="2000")
    (folder / "run.toml").write_text(toml, encoding="utf-8", newline="\n")
    write_truth(folder, truth)
    describe(
        folder,
        "Two ledgers",
        "A trading ledger and a consulting ledger use the same codes for different "
        "things: 4000 is product sales in one and consultancy fees in the other. Each "
        "ledger has its own budget. Expected to be approved.",
    )


def make_06(folder: Path) -> None:
    renamed = {"7502": "Telephone"}
    accounts = (*SME_ACCOUNTS, Account("7605", "Consultancy fees", "PL.ADMIN.LEGAL", "cost", 700))
    book = clean_sme(folder, 606, "Larkspur Components Ltd", accounts)
    prior = [("main", a.code, renamed.get(a.code, a.name), a.line) for a in SME_ACCOUNTS]
    write_csv(folder / "prior.csv", ("ledger", "account_code", "account_name", "line_code"), prior)
    toml = (folder / "run.toml").read_text(encoding="utf-8")
    toml = toml.replace(
        'approved_by = "Jo Okafor"\n', 'approved_by = "Jo Okafor"\nprior = "prior.csv"\n'
    )
    (folder / "run.toml").write_text(toml, encoding="utf-8", newline="\n")
    write_truth(folder, truth_of(book))
    describe(
        folder,
        "Second year with reuse",
        "Last year's approved mapping is reused: accounts with the same code and name are "
        "accepted automatically. One account was renamed and one is new, so those two "
        "fall back to the template.",
    )


LATE_AUGUST = {("2026-08", "7502"): Decimal("150.00"), ("2026-08", "1200"): Decimal("-150.00")}
PEOPLE = ("Sam Patel", "Jo Okafor")


def _controlled(folder: Path, rows: Sequence[tuple[str, str, str, Decimal]], reporting: str) -> str:
    """Write a clean SME set from ``rows`` with its budget locked, and return its run file."""
    write_csv(
        folder / "trial_balance.csv",
        ("Period", "Nominal Code", "Account Name", "Debit", "Credit"),
        debit_credit(rows),
    )
    write_csv(
        folder / "budget.csv",
        ("Period", "Nominal Code", "Account Name", "Amount"),
        budget_rows(SME_ACCOUNTS),
    )
    lock = f'locked_sha256 = "{hashlib.sha256((folder / "budget.csv").read_bytes()).hexdigest()}"\n'
    controls = f'control_rows = {len(rows)}\ncontrol_debits = "{debits(rows)}"\n'
    toml = run_toml(
        "Larkspur Components Ltd",
        [file_block("[actuals]", "trial_balance.csv", "main", "SME", controls)],
        [file_block("budget", "budget.csv", "main", "SME", lock)],
    ).replace(f'reporting = "{REPORTING}"', f'reporting = "{reporting}"')
    (folder / "run.toml").write_text(toml, encoding="utf-8", newline="\n")
    return toml


def _previous_run(book: Book) -> bytes:
    """The August pack's results, run on the books as they stood before a late invoice."""
    with tempfile.TemporaryDirectory() as scratch:
        august = Path(scratch) / "august"
        august.mkdir()
        rows = [row for row in book.rows if row[0] == "OPENING" or row[0] <= "2026-08"]
        _controlled(august, rows, "2026-08")
        write_decisions(august, truth_of(book))
        result = run_folder(august)
        if not result.approved:
            raise RuntimeError("the August run of 07 must be approved")
        return results_json(result)


def _closing(rows: Iterable[tuple[str, str, str, Decimal]]) -> list[tuple[str, str, Decimal]]:
    totals: dict[str, Decimal] = {}
    for _, code, _, amount in rows:
        totals[code] = totals.get(code, Decimal(0)) + amount
    return [("main", code, amount) for code, amount in totals.items()]


def _ytd(rows: Iterable[tuple[str, str, str, Decimal]], codes: set[str]) -> Decimal:
    return sum((a for p, c, _, a in rows if c in codes and p in RUN_MONTHS), Decimal(0))


def make_07(folder: Path) -> None:
    book = build_book("main", "SME", SME_ACCOUNTS, 707)
    previous = _previous_run(book)
    rows = [(p, c, n, a + LATE_AUGUST.get((p, c), Decimal(0))) for p, c, n, a in book.rows]
    toml = _controlled(folder, rows, REPORTING)
    (folder / "previous.json").write_bytes(previous)
    write_csv(folder / "closing.csv", ("ledger", "account_code", "balance"), _closing(rows))
    reason, evidence = "September rent invoiced in October", "Landlord invoice 2610"
    write_csv(
        folder / "adjustments.csv",
        ("line_code", "period", "amount", "reason", "evidence", "prepared_by", "approved_by"),
        [
            ("PL.PREMISES.RENT", REPORTING, "3000.00", reason, evidence, *PEOPLE),
            ("BS.CL.ACCRUALS", REPORTING, "-3000.00", reason, evidence, *PEOPLE),
        ],
    )
    rent = _ytd(rows, {"7100"}) + Decimal(3000)
    balances = {code: amount for _, code, amount in _closing(rows)}
    write_csv(
        folder / "management.csv",
        ("line_code", "period", "amount"),
        [
            ("PL.REV.GOODS", "YTD", f"{-_ytd(rows, {'4000'}):.0f}"),
            ("PL.REV.SERVICES", "YTD", f"{-_ytd(rows, {'4010'}):.0f}"),
            ("PL.PREMISES.RENT", "YTD", f"{rent:.0f}"),
            ("BS.CA.BANK", REPORTING, f"{balances['1200']:.0f}"),
        ],
    )
    toml = toml.replace(
        'approved_by = "Jo Okafor"\n',
        'approved_by = "Jo Okafor"\nclosing = "closing.csv"\nadjustments = "adjustments.csv"\n'
        'management = "management.csv"\nprevious = "previous.json"\n',
    ).replace(
        'mapping_amount = "25000"\n', 'mapping_amount = "25000"\nmanagement_tolerance = "1"\n'
    )
    (folder / "run.toml").write_text(toml, encoding="utf-8", newline="\n")
    write_truth(folder, truth_of(book))
    describe(
        folder,
        "Controls and the next period",
        "The clean SME books with every control on: a closing balance file that agrees, a "
        "locked budget, a rent accrual approved by a second person, the board pack's figures "
        "rounded to the pound, and August's results. One telephone bill was posted to August "
        "after August was reported, so the pack names that restatement. Expected to be "
        "approved with warnings.",
    )


DATASETS = {
    "01_clean_sme": make_01,
    "02_messy_export": make_02,
    "03_broken_inputs": make_03,
    "04_big_variances": make_04,
    "05_two_ledgers": make_05,
    "06_second_year_reuse": make_06,
    "07_controls_next_period": make_07,
}


def generate(root: Path) -> dict[str, int]:
    """Write every dataset under ``root`` and return how many decisions each needed."""
    counts = {}
    for name, make in DATASETS.items():
        folder = root / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "decisions.csv").write_text("ledger,account_code,line_code\n", encoding="utf-8")
        make(folder)
        truth = {
            (row["ledger"], row["account_code"]): row["line_code"] or None
            for row in csv.DictReader((folder / "truth.csv").open(encoding="utf-8"))
        }
        counts[name] = write_decisions(folder, truth)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=HERE / "datasets")
    arguments = parser.parse_args()
    for name, count in generate(arguments.out).items():
        print(f"{name}: {count} reviewer decisions")


if __name__ == "__main__":
    main()
