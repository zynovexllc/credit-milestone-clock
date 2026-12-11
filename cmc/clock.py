"""Pure calculations for an as-of date and normalized Azure costs."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

from .parse import ZERO, add_amounts


RECONCILED = "reconciled"
USED = "used"
PENDING = "pending"
UNSETTLED_PENDING = "awaiting_billing"


@dataclass(frozen=True)
class Settings:
    min_services: int = 10
    threshold: Decimal = Decimal("1")
    days: int = 60
    lag: int = 1
    risk_threshold: Decimal = Decimal("1.20")
    monthly_target: Decimal = Decimal("3000")

    def __post_init__(self):
        if self.min_services < 1 or self.days < 1:
            raise ValueError("--min-services and --days must be positive")
        if not 0 <= self.lag <= 3:
            raise ValueError("--lag must be between 0 and 3")
        for option, value in (
            ("--threshold", self.threshold),
            ("--risk-threshold", self.risk_threshold),
            ("--monthly-target", self.monthly_target),
        ):
            if not value.is_finite() or value < ZERO:
                raise ValueError(f"{option} must be a nonnegative finite amount")


def _streak(qualified, costs, names, first_day, settled_through, min_services):
    group = None
    days = 0
    blocked_by_pending = []
    for ordinal in range(settled_through.toordinal(), first_day.toordinal() - 1, -1):
        day = date.fromordinal(ordinal)
        daily_group = qualified[day]
        candidate = daily_group if group is None else group & daily_group
        # Pending rows outside the group matter only if no group can start.
        if group is not None or len(candidate) < min_services:
            observed = costs.get(day, {})
            members = names if group is None else group
            blocked_by_pending = [
                {"service": name, "date": day} for name in sorted(set(members).difference(observed))
            ]
        if blocked_by_pending or len(candidate) < min_services:
            break
        group = candidate
        days += 1
    return days, sorted(group or ()), blocked_by_pending


def _project(samples, next_day):
    offsets = [(day - next_day).days for day, _ in samples]
    amounts = [Fraction(amount) for _, amount in samples]
    mean_offset = Fraction(sum(offsets), len(samples))
    distances = [offset - mean_offset for offset in offsets]
    squared_distances = sum(distance ** 2 for distance in distances)
    slope = sum(distance * amount for distance, amount in zip(distances, amounts)) / squared_distances
    projected = sum(amounts) / len(samples) - slope * mean_offset
    return slope, projected


def _risks(costs, names, window, next_day, settings):
    high_risk = {}
    warnings = {}
    insufficient_evidence = {}
    week = [(day, costs.get(day, {})) for day in window[-7:]]
    for name in names:
        samples = [(day, daily[name]) for day, daily in week if name in daily]
        low_days = [
            {"date": day, "cost": amount, "has_cost_row": True}
            for day, amount in samples
            if day >= window[-3] and amount <= settings.risk_threshold
        ]
        if low_days:
            high_risk[name] = low_days

        minimum = min((amount for _, amount in samples), default=None)
        slope = projected = None
        if len(samples) >= 3:
            slope, projected = _project(samples, next_day)
        forecast = {"minimum_daily_cost": minimum, "trend_per_day": slope, "projected_cost": projected}
        if projected is None:
            forecast["insufficient_evidence"] = True
            insufficient_evidence[name] = forecast
        low_minimum = minimum is not None and minimum <= settings.threshold
        low_projection = projected is not None and projected <= settings.threshold
        if low_minimum or low_projection:
            warnings[name] = forecast
    return high_risk, warnings, insufficient_evidence


def calculate(costs, as_of, settings=Settings(), declarations=None):
    """Build a report from costs keyed by UTC date and service, without I/O."""
    if as_of.toordinal() <= 29 + settings.lag or as_of == date.max:
        raise ValueError("as-of date must allow a 30-day settled window and a next day")
    declarations = declarations or {}
    settled_through = as_of - timedelta(days=settings.lag)
    next_day = as_of + timedelta(days=1)
    costs = {day: daily for day, daily in costs.items() if day <= as_of}
    first_day = min(min(costs, default=settled_through), settled_through)
    names = sorted(set(declarations) | {name for daily in costs.values() for name in daily})

    daily_reports = []
    qualified = {}
    latest_bill = {}
    for ordinal in range(first_day.toordinal(), as_of.toordinal() + 1):
        day = date.fromordinal(ordinal)
        settled = day <= settled_through
        entries = {}
        qualifying = set()
        for name, amount in sorted(costs.get(day, {}).items()):
            state = USED
            if amount > settings.threshold:
                state = RECONCILED
                qualifying.add(name)
            entries[name] = {"cost": amount, "state": state}
            latest_bill[name] = {"date": day, "cost": amount, "state": state}
        for name in names:
            if name not in entries:
                entries[name] = {"cost": None, "state": PENDING if settled else UNSETTLED_PENDING}
        qualified[day] = qualifying
        daily_reports.append({
            "date": day,
            "settled": settled,
            "qualified_services": sorted(qualifying),
            "services": entries,
        })

    services = {}
    conflicts = {}
    for name in names:
        declared = declarations.get(name)
        bill = latest_bill.get(name)
        state = bill["state"] if bill else declared
        services[name] = {"state": state, "last_bill": bill, "declared_state": declared}
        if bill and declared and declared != state:
            conflicts[name] = {"declared_state": declared, "bill_state": state, "date": bill["date"]}

    streak_days, group, blocked_by_pending = _streak(
        qualified, costs, names, first_day, settled_through, settings.min_services,
    )
    window = [settled_through - timedelta(days=offset) for offset in range(29, -1, -1)]
    high_risk, warnings, insufficient_evidence = _risks(costs, names, window, next_day, settings)
    monthly_cost = ZERO
    pending_days = 0
    for day in window:
        daily = costs.get(day, {})
        if len(daily) < len(names):
            pending_days += 1
        for amount in daily.values():
            monthly_cost = add_amounts(monthly_cost, amount)
    return {
        "as_of": as_of,
        "settled_through": settled_through,
        "settings": settings,
        "daily": daily_reports,
        "streak": {
            "days": streak_days,
            "services": group,
            "meets_target": streak_days >= settings.days,
            "blocked_by_pending": blocked_by_pending,
        },
        "services": services,
        "declaration_conflicts": conflicts,
        "high_risk": high_risk,
        "next_day": {"date": next_day, "warnings": warnings, "insufficient_evidence": insufficient_evidence},
        "monthly": {
            "start_date": window[0],
            "end_date": window[-1],
            "total_cost": monthly_cost,
            "pending_days": pending_days,
            "daily_rate": Fraction(monthly_cost) / 30,
            "target": settings.monthly_target,
            "target_daily_rate": Fraction(settings.monthly_target) / 30,
        },
    }
