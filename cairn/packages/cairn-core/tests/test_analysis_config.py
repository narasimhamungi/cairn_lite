"""The run file that describes one dataset folder."""

from decimal import Decimal

import pytest
from analysis_support import RUN_TOML, make_dataset

from cairn_core.analysis.config import ConfigError, load_config


def with_toml(tmp_path, toml):
    return make_dataset(tmp_path / "set", toml=toml)


def test_a_minimal_run_file_loads(tmp_path):
    config = load_config(with_toml(tmp_path, RUN_TOML))
    assert config.company == "Test Ltd"
    assert config.currency == "GBP"
    assert config.months == ("2026-01", "2026-02")
    assert config.reporting == "2026-02"
    assert config.variance.amount == Decimal(400)
    assert config.variance.percent == Decimal(5)
    assert config.mapping_material == Decimal(100000)
    (actuals,) = config.actuals
    assert (actuals.ledger, actuals.entity, actuals.file.name) == ("main", "T1", "tb.csv")
    assert [spec.file.name for spec in config.budgets] == ["budget.csv"]
    assert (config.prepared_by, config.approved_by) == ("A Preparer", "B Reviewer")
    assert config.prior is None and config.rules is None


def test_quarterly_periods_are_quarter_ends(tmp_path):
    toml = RUN_TOML.replace(
        'first = "2026-01"\nreporting = "2026-02"',
        'first = "2025-12"\nreporting = "2026-09"\nevery = 3',
    )
    config = load_config(with_toml(tmp_path, toml))
    assert config.months == ("2025-12", "2026-03", "2026-06", "2026-09")


def test_an_annual_run_has_one_period_the_year_end(tmp_path):
    toml = RUN_TOML.replace(
        'first = "2026-01"\nreporting = "2026-02"',
        'first = "2025-12"\nreporting = "2025-12"\nevery = 12',
    )
    config = load_config(with_toml(tmp_path, toml))
    assert (config.months, config.step) == (("2025-12",), 12)


@pytest.mark.parametrize(
    ("every", "reporting", "message"),
    [
        ("2", "2026-09", "periods.every"),
        ('"3"', "2026-09", "periods.every"),
        ("true", "2026-09", "periods.every"),
        ("3.0", "2026-09", "periods.every"),
        ("3", "2026-08", "period end"),
        ("12", "2026-09", "period end"),
    ],
)
def test_a_bad_period_step_is_refused(tmp_path, every, reporting, message):
    toml = RUN_TOML.replace(
        'first = "2026-01"\nreporting = "2026-02"',
        f'first = "2025-12"\nreporting = "{reporting}"\nevery = {every}',
    )
    with pytest.raises(ConfigError, match=message):
        load_config(with_toml(tmp_path, toml))


def test_months_run_across_a_year_end(tmp_path):
    toml = RUN_TOML.replace('first = "2026-01"', 'first = "2025-11"')
    assert load_config(with_toml(tmp_path, toml)).months == (
        "2025-11",
        "2025-12",
        "2026-01",
        "2026-02",
    )


def test_control_totals_and_column_names_are_read(tmp_path):
    toml = RUN_TOML.replace(
        'entity = "T1"\n\n[budget]',
        'entity = "T1"\ncontrol_rows = 12\ncontrol_debits = "18500"\n'
        '[actuals.columns]\naccount_code = "Nominal Code"\n\n[budget]',
    )
    (actuals,) = load_config(with_toml(tmp_path, toml)).actuals
    assert actuals.control_rows == 12
    assert actuals.control_debits == Decimal(18500)
    assert dict(actuals.columns) == {"account_code": "Nominal Code"}


@pytest.mark.parametrize(
    ("old", "new", "key"),
    [
        ('reporting = "2026-02"', 'reporting = "2025-12"', "periods"),
        ('reporting = "2026-02"', 'reporting = "2027-02"', "periods"),
        ('reporting = "2026-02"', 'reporting = "Feb"', "periods.reporting"),
        ("[company]\n", "[firm]\n", "company"),
        ('currency = "GBP"', 'currency = "GBP"\ncolour = "blue"', "colour"),
        ('file = "tb.csv"', 'file = "../tb.csv"', "actuals.file"),
        ('file = "tb.csv"', 'file = "C:/tb.csv"', "actuals.file"),
        ('file = "tb.csv"', 'file = "missing.csv"', "actuals.file"),
        ('variance_amount = "400"', "variance_amount = 400.5", "variance_amount"),
        ('variance_amount = "400"', 'variance_amount = "-1"', "variance_amount"),
        (
            'ledger = "main"\nentity = "T1"\n\n[budget]',
            'ledger = ""\nentity = "T1"\n\n[budget]',
            "actuals.ledger",
        ),
    ],
)
def test_a_bad_run_file_names_what_is_wrong(tmp_path, old, new, key):
    assert old in RUN_TOML
    with pytest.raises(ConfigError, match=key.replace(".", r"\.")):
        load_config(with_toml(tmp_path, RUN_TOML.replace(old, new, 1)))


def test_an_unknown_column_role_is_refused(tmp_path):
    toml = RUN_TOML.replace(
        'entity = "T1"\n\n[budget]', 'entity = "T1"\n[actuals.columns]\nvat = "VAT"\n\n[budget]'
    )
    with pytest.raises(ConfigError, match="vat"):
        load_config(with_toml(tmp_path, toml))


def test_a_folder_without_a_run_file_is_refused(tmp_path):
    with pytest.raises(ConfigError, match=r"run\.toml"):
        load_config(tmp_path)


def test_a_run_file_that_is_not_toml_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="TOML"):
        load_config(with_toml(tmp_path, "[company\n"))


def test_one_budget_per_ledger_can_be_listed(tmp_path):
    second = '[[budget]]\nfile = "budget.csv"\nledger = "other"\nentity = "T2"\n'
    toml = RUN_TOML.replace("[budget]", "[[budget]]") + "\n" + second
    config = load_config(with_toml(tmp_path, toml))
    assert [spec.ledger for spec in config.budgets] == ["main", "other"]


def test_two_budgets_for_one_ledger_are_refused(tmp_path):
    toml = RUN_TOML.replace("[budget]", "[[budget]]")
    toml += '\n[[budget]]\nfile = "budget.csv"\nledger = "main"\nentity = "T1"\n'
    with pytest.raises(ConfigError, match="budget"):
        load_config(with_toml(tmp_path, toml))


def test_a_run_file_without_a_budget_is_refused(tmp_path):
    toml = RUN_TOML.split("[budget]")[0]
    with pytest.raises(ConfigError, match="budget"):
        load_config(with_toml(tmp_path, toml))


@pytest.mark.parametrize("scale", ["units", "thousands", "millions"])
def test_the_amount_scale_is_read(tmp_path, scale):
    toml = RUN_TOML.replace('currency = "GBP"', f'currency = "GBP"\namounts_in = "{scale}"')
    assert load_config(with_toml(tmp_path, toml)).amounts_in == scale


def test_amounts_are_in_units_unless_the_run_file_says_otherwise(tmp_path):
    config = load_config(with_toml(tmp_path, RUN_TOML))
    assert (config.amounts_in, config.step) == ("units", 1)


@pytest.mark.parametrize("scale", ['"hundreds"', "1000", '"Thousands"'])
def test_an_unknown_amount_scale_is_refused(tmp_path, scale):
    toml = RUN_TOML.replace('currency = "GBP"', f'currency = "GBP"\namounts_in = {scale}')
    with pytest.raises(ConfigError, match=r"company\.amounts_in"):
        load_config(with_toml(tmp_path, toml))


def test_the_account_type_and_group_columns_can_be_named(tmp_path):
    toml = RUN_TOML.replace(
        'entity = "T1"\n\n[budget]',
        'entity = "T1"\n[actuals.columns]\naccount_type = "Report"\n'
        'account_group = "SubClass2"\n\n[budget]',
    )
    (actuals,) = load_config(with_toml(tmp_path, toml)).actuals
    assert dict(actuals.columns) == {"account_type": "Report", "account_group": "SubClass2"}
