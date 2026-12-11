"""Read Azure exports and normalize dates, services, and USD amounts."""

import csv
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, getcontext, localcontext
from io import StringIO
from itertools import chain


DATE_COLUMNS = ("Date", "UsageDate")
SERVICE_COLUMNS = ("ServiceName", "MeterCategory")
COST_COLUMNS = ("CostUSD", "CostInBillingCurrency", "PreTaxCost", "Cost")
CURRENCY_COLUMNS = ("BillingCurrencyCode", "BillingCurrency", "CurrencyCode", "Currency")
DECLARABLE_STATES = frozenset({"enabled", "estimated_start", "award_confirmed"})
ZERO = Decimal(0)


class ExportError(ValueError):
    def __init__(self, message, line=None):
        self.line = line
        super().__init__(f"line {line}: {message}" if line is not None else message)


def parse_date(value):
    value = value.strip()
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return date.fromisoformat(value)
    if re.fullmatch(r"[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}", value):
        return datetime.strptime(value, "%m/%d/%Y").date()
    if re.fullmatch(r"[0-9]{8}", value):
        return datetime.strptime(value, "%Y%m%d").date()
    raise ValueError(f"invalid date {value!r}; expected YYYY-MM-DD, MM/DD/YYYY, or YYYYMMDD")


def parse_amount(value):
    try:
        amount = Decimal(value.strip())
    except InvalidOperation:
        raise ValueError(f"invalid amount {value!r}") from None
    if not amount.is_finite():
        raise ValueError(f"invalid amount {value!r}; expected a finite decimal")
    return amount


def add_amounts(left, right):
    """Add costs without rounding even when an export has long decimal amounts."""
    if not left:
        return right
    if not right:
        return left
    precision = max(left.adjusted(), right.adjusted()) - min(
        left.as_tuple().exponent, right.as_tuple().exponent
    ) + 2
    if precision <= getcontext().prec:
        return left + right
    with localcontext() as context:
        context.prec = precision
        return left + right


def _column(headers, aliases, required=True):
    for alias in aliases:
        if alias.casefold() in headers:
            return headers[alias.casefold()]
    if required:
        raise ExportError(f"missing column (expected one of {', '.join(aliases)})")
    return None


def read_export(path):
    """Return USD totals keyed by UTC date and service name."""
    with open(path, encoding="utf-8", newline="") as source:
        return read_export_text(source)


def read_export_text(source):
    """Parse CSV text or an open text stream (opened with newline='')."""
    if isinstance(source, str):
        source = StringIO(source, newline="")
    lines = iter(source)
    first_line = next(lines, "")
    if first_line.startswith("\ufeff"):
        first_line = first_line[1:]
    if first_line:
        lines = chain((first_line,), lines)

    reader = csv.DictReader(lines, strict=True)
    try:
        if reader.fieldnames is None:
            raise ExportError("empty CSV")
        headers = {name.strip().casefold(): name for name in reader.fieldnames}
        date_column = _column(headers, DATE_COLUMNS)
        service_column = _column(headers, SERVICE_COLUMNS)
        cost_column = _column(headers, COST_COLUMNS)
        currency_column = _column(headers, CURRENCY_COLUMNS, required=False)

        costs = {}
        for row in reader:
            try:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError("row has a different number of fields than the header")
                day = parse_date(row[date_column])
                service = row[service_column].strip()
                if not service:
                    raise ValueError("service name is empty")
                if cost_column.strip().casefold() != "costusd" and currency_column:
                    currency = row[currency_column].strip().upper()
                    if currency and currency != "USD":
                        raise ValueError(f"expected USD costs, found currency {currency!r}")
                amount = parse_amount(row[cost_column])
            except ValueError as error:
                raise ExportError(str(error), reader.line_num) from None
            daily = costs.setdefault(day, {})
            daily[service] = add_amounts(daily.get(service, ZERO), amount)
    except csv.Error as error:
        raise ExportError(f"invalid CSV: {error}", reader.reader.line_num) from None
    if not costs:
        raise ExportError("CSV has a header but no cost rows")
    return costs


def read_declarations(path):
    """Read a JSON object mapping service names to user-declared states."""
    with open(path, encoding="utf-8-sig") as source:
        declarations = json.load(source)
    if not isinstance(declarations, dict):
        raise ValueError("declarations must be a JSON object mapping services to states")
    for name, state in declarations.items():
        if not name or name != name.strip():
            raise ValueError(f"invalid declaration service name {name!r}")
        if not isinstance(state, str) or state not in DECLARABLE_STATES:
            choices = ", ".join(sorted(DECLARABLE_STATES))
            raise ValueError(f"invalid declaration for {name!r}; expected one of {choices}")
    return declarations
