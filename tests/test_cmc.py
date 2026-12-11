import json
import subprocess
import sys
import unittest
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from cmc.clock import Settings, calculate
from cmc.parse import read_declarations, read_export, read_export_text


FIXTURES = Path(__file__).parent / "fixtures"
MAY_1 = date(2026, 5, 1)


class ExportTests(unittest.TestCase):
    def test_path_string_and_stream_parse_the_same_export(self):
        text = '\ufeffUsageDate,MeterCategory,PreTaxCost,Currency\r\n05/01/2026,"Synthetic\r\nService",2.35,USD\r\n'
        with TemporaryDirectory() as directory:
            csv_path = Path(directory) / "export.csv"
            csv_path.write_bytes(text.encode("utf-8"))
            expected = read_export(csv_path)
        self.assertEqual(expected, {MAY_1: {"Synthetic\r\nService": Decimal("2.35")}})
        self.assertEqual(read_export_text(text), expected)
        self.assertEqual(read_export_text(StringIO(text, newline="")), expected)

    def test_alternate_headers_and_date_formats(self):
        costs = read_export(FIXTURES / "legacy.csv")
        self.assertEqual(costs, {
            MAY_1: {"Virtual Machines": Decimal("1.20")},
            date(2026, 5, 2): {"Storage": Decimal("2.00")},
        })

    def test_cost_and_explicit_usd_columns(self):
        with TemporaryDirectory() as directory:
            csv_path = Path(directory) / "export.csv"
            csv_path.write_text("Date,ServiceName,Cost\n20260501,Storage,2.5\n", encoding="utf-8-sig")
            self.assertEqual(read_export(csv_path)[MAY_1]["Storage"], Decimal("2.5"))
            csv_path.write_text(
                "Date,ServiceName,Cost,CostUSD,BillingCurrencyCode\n20260501,Storage,25,2.5,EUR\n",
                encoding="utf-8",
            )
            self.assertEqual(read_export(csv_path)[MAY_1]["Storage"], Decimal("2.5"))
            csv_path.write_text(
                "Date,ServiceName,Cost,BillingCurrencyCode\n20260501,Storage,25,EUR\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "line 2: expected USD costs"):
                read_export(csv_path)


class ClockTests(unittest.TestCase):
    def test_strict_threshold_and_exact_daily_aggregation(self):
        report = calculate(read_export(FIXTURES / "boundary.csv"), MAY_1, Settings(min_services=1, lag=0))
        entries = report["daily"][0]["services"]
        self.assertEqual(entries["Exact"], {"cost": Decimal("1.00"), "state": "used"})
        self.assertEqual(entries["Above"], {
            "cost": Decimal("1.000000000000000000000000000001"), "state": "reconciled",
        })
        self.assertEqual(entries["Credit"]["cost"], Decimal("0.90"))
        self.assertEqual(report["daily"][0]["qualified_services"], ["Above"])
        self.assertEqual(report["streak"], {
            "days": 1, "services": ["Above"], "meets_target": False, "blocked_by_pending": [],
        })

    def test_rotating_services_do_not_extend_common_group(self):
        costs = read_export(FIXTURES / "rotation.csv")
        report = calculate(costs, date(2026, 5, 4), Settings(min_services=2, days=3, lag=0))
        self.assertTrue(all(len(day["qualified_services"]) >= 2 for day in report["daily"]))
        self.assertEqual(report["streak"], {
            "days": 3, "services": ["B", "C"], "meets_target": True,
            "blocked_by_pending": [{"service": "C", "date": MAY_1}],
        })

    def test_missing_settled_dates_break_the_streak(self):
        costs = read_export(FIXTURES / "rotation.csv")
        missing_day = date(2026, 5, 6)
        report = calculate(costs, missing_day, Settings(min_services=1, lag=0))
        self.assertEqual(report["streak"], {
            "days": 0, "services": [], "meets_target": False,
            "blocked_by_pending": [{"service": name, "date": missing_day} for name in "ABCD"],
        })
        self.assertTrue(report["daily"][-1]["settled"])
        self.assertEqual(report["daily"][-1]["services"], {
            name: {"cost": None, "state": "pending"} for name in "ABCD"
        })

    def test_pending_member_blocks_streak_even_with_other_qualifying_services(self):
        costs = {
            MAY_1: {"Bing": Decimal("2"), "GitHub": Decimal("2"), "Storage": Decimal("2")},
            date(2026, 5, 2): {"Bing": Decimal("2"), "Storage": Decimal("2"), "Replacement": Decimal("2")},
            date(2026, 5, 3): {"Bing": Decimal("2"), "GitHub": Decimal("2"), "Storage": Decimal("2")},
        }
        report = calculate(costs, date(2026, 5, 3), Settings(min_services=2, days=2, lag=0))
        self.assertEqual(report["streak"], {
            "days": 1, "services": ["Bing", "GitHub", "Storage"], "meets_target": False,
            "blocked_by_pending": [{"service": "GitHub", "date": date(2026, 5, 2)}],
        })

    def test_observed_threshold_failure_stops_streak_without_pending_blocker(self):
        latest = date(2026, 5, 2)
        costs = {
            MAY_1: {"Bing": Decimal("2"), "GitHub": Decimal("1.00")},
            latest: {"Bing": Decimal("2"), "GitHub": Decimal("2")},
        }
        report = calculate(costs, latest, Settings(min_services=2, days=2, lag=0))
        self.assertEqual(report["streak"], {
            "days": 1, "services": ["Bing", "GitHub"], "meets_target": False, "blocked_by_pending": [],
        })
        report = calculate(costs, latest, Settings(min_services=1, days=2, lag=0))
        self.assertEqual(report["streak"], {
            "days": 2, "services": ["Bing"], "meets_target": True, "blocked_by_pending": [],
        })

    def test_missing_unsettled_rows_are_pending_and_streak_uses_settled_days(self):
        report = calculate(read_export(FIXTURES / "rotation.csv"), date(2026, 5, 6),
                           Settings(min_services=2, lag=2))
        observed, pending = report["daily"][-2:]
        self.assertFalse(observed["settled"])
        self.assertEqual(observed["qualified_services"], ["A"])
        self.assertEqual(observed["services"]["A"]["state"], "reconciled")
        self.assertEqual(observed["services"]["B"], {"cost": None, "state": "awaiting_billing"})
        self.assertEqual(pending["services"]["A"], {"cost": None, "state": "awaiting_billing"})
        self.assertEqual(report["streak"]["days"], 3)
        self.assertEqual(report["settled_through"], date(2026, 5, 4))

    def test_declarations_only_supply_states_without_billing_evidence(self):
        declarations = read_declarations(FIXTURES / "states.json")
        report = calculate(read_export(FIXTURES / "boundary.csv"), date(2026, 5, 2), declarations=declarations)
        self.assertEqual(report["services"]["Above"]["state"], "reconciled")
        self.assertEqual(report["declaration_conflicts"], {
            "Above": {"declared_state": "enabled", "bill_state": "reconciled", "date": MAY_1},
        })
        for name in ("Future Service", "Estimated Service", "Granted Service"):
            self.assertEqual(report["services"][name]["state"], declarations[name])
            self.assertEqual(report["daily"][-1]["services"][name], {"cost": None, "state": "awaiting_billing"})

    def test_risk_and_forecast_use_settled_days_with_inclusive_cutoffs(self):
        costs = {}
        for offset in range(7):
            costs[MAY_1 + timedelta(days=offset)] = {
                "Trend": Decimal("2.6") - offset * Decimal("0.2"),
                "Safe": Decimal("1.21"),
                "Reset": Decimal("1.20") if offset == 5 else Decimal("3"),
                "Dip": Decimal("1") if offset == 0 else Decimal("3"),
            }
        as_of = date(2026, 5, 8)
        costs[as_of] = {"Safe": Decimal(0)}
        report = calculate(costs, as_of)
        self.assertEqual(report["high_risk"], {
            "Reset": [{"date": date(2026, 5, 6), "cost": Decimal("1.20"), "has_cost_row": True}],
        })
        self.assertEqual(report["next_day"]["date"], date(2026, 5, 9))
        warnings = report["next_day"]["warnings"]
        self.assertEqual(set(warnings), {"Dip", "Trend"})
        self.assertEqual(warnings["Trend"], {
            "minimum_daily_cost": Decimal("1.4"), "trend_per_day": Fraction(-1, 5),
            "projected_cost": Fraction(1),
        })

    def test_forecast_preserves_utc_gaps_and_reset_risk_uses_observed_costs(self):
        costs = {
            MAY_1: {"Trend": Decimal("0")},
            date(2026, 5, 2): {"Trend": Decimal("2.40")},
            date(2026, 5, 4): {"Trend": Decimal("2.00")},
            date(2026, 5, 8): {"Trend": Decimal("1.20")},
            date(2026, 5, 9): {"Trend": Decimal("0")},
        }
        report = calculate(costs, date(2026, 5, 10), Settings(lag=2))
        self.assertEqual(report["next_day"], {
            "date": date(2026, 5, 11),
            "warnings": {"Trend": {
                "minimum_daily_cost": Decimal("1.20"), "trend_per_day": Fraction(-1, 5),
                "projected_cost": Fraction(3, 5),
            }},
            "insufficient_evidence": {},
        })
        self.assertEqual(report["high_risk"], {
            "Trend": [{"date": date(2026, 5, 8), "cost": Decimal("1.20"), "has_cost_row": True}],
        })

    def test_sparse_forecasts_report_insufficient_evidence_without_cost_warnings(self):
        costs = {
            MAY_1: {"GitHub": Decimal("2.50")},
            date(2026, 5, 2): {"GitHub": Decimal("3.00")},
            date(2026, 5, 4): {"Bing": Decimal("4.00")},
        }
        report = calculate(costs, date(2026, 5, 5), Settings(lag=0), {"Declared": "enabled"})
        self.assertEqual(report["high_risk"], {})
        self.assertEqual(report["next_day"]["warnings"], {})
        self.assertEqual(report["next_day"]["insufficient_evidence"], {
            name: {"minimum_daily_cost": minimum, "trend_per_day": None, "projected_cost": None,
                   "insufficient_evidence": True}
            for name, minimum in (("Bing", Decimal("4.00")), ("Declared", None), ("GitHub", Decimal("2.50")))
        })

    def test_zero_cost_row_is_observed_and_warns_while_missing_row_is_pending(self):
        costs = read_export_text(
            "Date,ServiceName,CostUSD\n2026-05-01,Bing,2.00\n2026-05-02,GitHub,0.00\n"
        )
        day = date(2026, 5, 2)
        report = calculate(costs, day, Settings(lag=0))
        self.assertEqual(report["daily"][-1]["services"], {
            "Bing": {"cost": None, "state": "pending"},
            "GitHub": {"cost": Decimal("0.00"), "state": "used"},
        })
        self.assertEqual(report["high_risk"], {
            "GitHub": [{"date": day, "cost": Decimal("0.00"), "has_cost_row": True}],
        })
        self.assertEqual(report["next_day"]["warnings"], {
            "GitHub": {"minimum_daily_cost": Decimal("0.00"), "trend_per_day": None, "projected_cost": None,
                       "insufficient_evidence": True},
        })

    def test_rolling_month_excludes_pending_and_older_days(self):
        as_of = date(2026, 5, 8)
        costs = {
            as_of: {"A": Decimal("1000")},
            date(2026, 5, 7): {"A": Decimal("210"), "B": Decimal("-30")},
            date(2026, 4, 8): {"A": Decimal("120")},
            date(2026, 4, 7): {"A": Decimal("500")},
        }
        report = calculate(costs, as_of, Settings(monthly_target=Decimal("6000")))
        self.assertEqual(report["monthly"], {
            "start_date": date(2026, 4, 8), "end_date": date(2026, 5, 7),
            "total_cost": Decimal("300"), "pending_days": 29, "daily_rate": Fraction(10),
            "target": Decimal("6000"), "target_daily_rate": Fraction(200),
        })
        self.assertEqual(report["high_risk"], {
            "B": [{"date": date(2026, 5, 7), "cost": Decimal("-30"), "has_cost_row": True}],
        })

    def test_monthly_pending_days_count_each_incomplete_date_once(self):
        costs = {
            MAY_1 + timedelta(days=offset): {"Bing": Decimal("2"), "GitHub": Decimal("0.00")}
            for offset in range(30)
        }
        del costs[date(2026, 5, 6)]["GitHub"]
        del costs[date(2026, 5, 7)]
        report = calculate(costs, date(2026, 5, 30), Settings(lag=0))
        self.assertEqual(report["monthly"]["pending_days"], 2)
        self.assertEqual(report["monthly"]["total_cost"], Decimal("58.00"))
        self.assertEqual(report["monthly"]["daily_rate"], Fraction(29, 15))


class CliTests(unittest.TestCase):
    def run_cli(self, fixture, *options):
        return subprocess.run(
            [sys.executable, "-m", "cmc", "report", str(FIXTURES / fixture), *options],
            cwd=FIXTURES.parent.parent, capture_output=True, text=True, encoding="utf-8", check=False,
        )

    def test_json_output_and_configuration(self):
        result = self.run_cli("boundary.csv", "--declare", str(FIXTURES / "states.json"),
                              "--as-of", "2026-05-01", "--lag", "0", "--min-services", "2", "--days", "1",
                              "--threshold", "0.99", "--risk-threshold", "1.25", "--monthly-target", "6000", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["streak"], {
            "days": 1, "services": ["Above", "Exact"], "meets_target": True, "blocked_by_pending": [],
        })
        self.assertEqual(report["settings"]["risk_threshold"], "1.25")
        self.assertEqual(report["monthly"]["target_daily_rate"], "200.000000")
        self.assertEqual(report["declaration_conflicts"]["Above"]["bill_state"], "reconciled")

    def test_text_output_contains_pending_and_monthly_comparison(self):
        result = self.run_cli("boundary.csv", "--as-of", "2026-05-02")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2026-05-02 (unsettled)", result.stdout)
        self.assertIn("Above: awaiting_billing (no data)", result.stdout)
        self.assertIn("Target $3000/month | $100.000000/day", result.stdout)

    def test_settled_missing_cost_is_null_in_json_and_pending_in_text(self):
        options = ("--as-of", "2026-05-05", "--lag", "0", "--min-services", "1")
        result = self.run_cli("rotation.csv", *options, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        latest = report["daily"][-1]
        self.assertTrue(latest["settled"])
        self.assertEqual(latest["services"]["B"], {"cost": None, "state": "pending"})
        self.assertEqual(report["streak"]["blocked_by_pending"], [{"service": "A", "date": "2026-05-04"}])

        result = self.run_cli("rotation.csv", *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("B: pending (no data)", result.stdout)
        self.assertIn("blocked_by_pending: A (2026-05-04 UTC)", result.stdout)
        self.assertIn("Settled days with pending evidence: 30", result.stdout)

    def test_empty_and_bad_columns_fail_clearly(self):
        for fixture, message in (
            ("empty.csv", "empty CSV"),
            ("header_only.csv", "header but no cost rows"),
            ("bad_columns.csv", "missing column (expected one of CostUSD"),
        ):
            with self.subTest(fixture=fixture):
                result = self.run_cli(fixture)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn(message, result.stderr)

    def test_lag_over_three_fails(self):
        result = self.run_cli("boundary.csv", "--lag", "4")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--lag must be between 0 and 3", result.stderr)
