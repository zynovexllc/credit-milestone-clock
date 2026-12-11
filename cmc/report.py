"""Render the clock calculation as text or JSON."""

import json
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from fractions import Fraction

from .clock import Settings


def _number(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    scale = 1_000_000
    rounded = round(value * scale)
    whole, fractional = divmod(abs(rounded), scale)
    sign = "-" if rounded < 0 else ""
    return f"{sign}{whole}.{fractional:06d}"


def _money(value):
    return f"${_number(value)}"


def _json_value(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (Decimal, Fraction)):
        return _number(value)
    if isinstance(value, Settings):
        return asdict(value)
    raise TypeError(f"cannot encode {type(value).__name__} as JSON")


def render_json(report):
    return json.dumps(report, default=_json_value, ensure_ascii=False, indent=2)


def _forecast_details(forecast):
    minimum = forecast["minimum_daily_cost"]
    details = f"7-day minimum {_money(minimum) if minimum is not None else 'no data'}"
    if forecast.get("insufficient_evidence"):
        return f"{details}, projected no data (insufficient_evidence)"
    return (
        f"{details}, trend {_money(forecast['trend_per_day'])}/day, "
        f"projected {_money(forecast['projected_cost'])}"
    )


def render_text(report):
    settings = report["settings"]
    streak = report["streak"]
    verdict = "met" if streak["meets_target"] else "open"
    group = ", ".join(streak["services"]) or "none"
    lines = [
        f"Credit Milestone Clock | {report['as_of']} UTC",
        f"Settled through {report['settled_through']} UTC | lag {settings.lag} day(s)",
        f"Internal milestone {verdict} | {streak['days']}/{settings.days} consecutive days "
        f"with at least {settings.min_services} same services each above {_money(settings.threshold)}",
        f"Streak group: {group}",
    ]
    if streak["blocked_by_pending"]:
        blockers = ", ".join(f"{entry['service']} ({entry['date']} UTC)" for entry in streak["blocked_by_pending"])
        lines.append(f"  blocked_by_pending: {blockers}")

    lines.extend(["", "Daily UTC results"])
    for day in report["daily"]:
        settlement = "settled" if day["settled"] else "unsettled"
        qualifying = ", ".join(day["qualified_services"]) or "none observed"
        lines.append(f"{day['date']} ({settlement}) | above threshold: {qualifying}")
        for name, entry in day["services"].items():
            details = "no data" if entry["cost"] is None else _money(entry["cost"])
            lines.append(f"  {name}: {entry['state']} ({details})")

    lines.extend(["", "Service states"])
    for name, service in report["services"].items():
        bill = service["last_bill"]
        source = f"{bill['date']}, {_money(bill['cost'])}" if bill else "declared"
        lines.append(f"  {name}: {service['state']} ({source})")
    for name, conflict in report["declaration_conflicts"].items():
        lines.append(
            f"  Conflict for {name}: declared {conflict['declared_state']}, "
            f"billing shows {conflict['bill_state']} from {conflict['date']}"
        )

    risks = report["high_risk"]
    lines.extend(["", f"High reset risk (last 3 settled days, ≤ {_money(settings.risk_threshold)})"])
    if not risks:
        lines.append("  none")
    for name, days in risks.items():
        details = ", ".join(f"{day['date']} {_money(day['cost'])}" for day in days)
        lines.append(f"  {name}: {details}")

    next_day = report["next_day"]
    lines.extend(["", f"Next-day warnings for {next_day['date']} UTC"])
    if not next_day["warnings"]:
        lines.append("  none")
    for name, warning in next_day["warnings"].items():
        lines.append(f"  {name}: {_forecast_details(warning)}")
    unlisted = next_day["insufficient_evidence"].keys() - next_day["warnings"].keys()
    if unlisted:
        lines.extend(["", "Insufficient forecast evidence"])
        for name in sorted(unlisted):
            lines.append(f"  {name}: {_forecast_details(next_day['insufficient_evidence'][name])}")

    monthly = report["monthly"]
    lines.extend([
        "",
        f"Rolling 30 settled days ({monthly['start_date']} through {monthly['end_date']} UTC)",
        f"  Total {_money(monthly['total_cost'])} | average {_money(monthly['daily_rate'])}/day",
        f"  Settled days with pending evidence: {monthly['pending_days']}",
        f"  Target {_money(monthly['target'])}/month | {_money(monthly['target_daily_rate'])}/day",
    ])
    return "\n".join(lines)
