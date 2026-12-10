"""Command-line entry point for python3 -m cmc."""

import argparse
from datetime import datetime, timezone

from .clock import Settings, calculate
from .parse import parse_amount, parse_date, read_declarations, read_export
from .report import render_json, render_text


def _argument_type(parse):
    def convert(value):
        try:
            return parse(value)
        except ValueError as error:
            raise argparse.ArgumentTypeError(str(error)) from None

    return convert


def main(argv=None):
    parser = argparse.ArgumentParser(description="Track Azure credit milestone progress in UTC.")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("report", help="report on an Azure Cost Management export")
    command.add_argument("export", help="path to the Azure export CSV")
    command.add_argument("--declare", help="path to a JSON file of user-declared service states")
    command.add_argument("--min-services", type=int, default=10, help="minimum common group size (default: 10)")
    command.add_argument("--threshold", type=_argument_type(parse_amount), default="1",
                         help="daily service cost must exceed this USD amount (default: 1)")
    command.add_argument("--days", type=int, default=60, help="target consecutive days (default: 60)")
    command.add_argument("--lag", type=int, default=1, help="unsettled UTC days, 0 to 3 (default: 1)")
    command.add_argument("--risk-threshold", type=_argument_type(parse_amount), default="1.20",
                         help="inclusive daily USD cutoff for reset risk (default: 1.20)")
    command.add_argument("--monthly-target", type=_argument_type(parse_amount), default="3000",
                         help="30-day cost target in USD (default: 3000)")
    command.add_argument("--as-of", type=_argument_type(parse_date), help="report date (default: current UTC date)")
    command.add_argument("--json", action="store_true", help="emit JSON instead of text")
    args = parser.parse_args(argv)

    try:
        settings = Settings(args.min_services, args.threshold, args.days, args.lag,
                            args.risk_threshold, args.monthly_target)
        costs = read_export(args.export)
    except (OSError, ValueError) as error:
        command.error(f"{args.export}: {error}")
    declarations = None
    if args.declare:
        try:
            declarations = read_declarations(args.declare)
        except (OSError, ValueError) as error:
            command.error(f"{args.declare}: {error}")
    try:
        as_of = args.as_of or datetime.now(timezone.utc).date()
        report = calculate(costs, as_of, settings, declarations)
    except ValueError as error:
        command.error(str(error))
    print(render_json(report) if args.json else render_text(report))


if __name__ == "__main__":
    main()
