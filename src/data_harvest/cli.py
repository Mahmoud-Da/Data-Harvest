import argparse
import sys
from pathlib import Path

import yaml
from pydantic import ValidationError

from data_harvest.config import load_job


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="data-harvest", description="Collect and filter web text for ML datasets."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "validate", help="Validate a job without making network requests"
    )
    run = commands.add_parser(
        "run", help="Run a crawl and write a Parquet dataset and report"
    )
    for command in commands.choices.values():
        command.add_argument("job", type=Path, help="Path to a YAML job")
    run.add_argument(
        "--output", type=Path, default=Path("runs"), help="Output directory"
    )
    run.add_argument(
        "--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO"
    )
    args = parser.parse_args(argv)

    try:
        job = load_job(args.job)
    except ValidationError as error:
        print(
            error.json(include_url=False, include_context=False, include_input=False),
            file=sys.stderr,
        )
        return 2
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        print(f"Could not read job: {error}", file=sys.stderr)
        return 2

    if args.command == "validate":
        print(f"Valid job: {job.name}")
        return 0

    from data_harvest.crawler import run_job

    try:
        destination, report = run_job(job, args.output, args.log_level)
    except (OSError, RuntimeError) as error:
        print(f"Run failed: {error}", file=sys.stderr)
        return 1

    print(f"Accepted {report['accepted_records']}/{job.target_records} records")
    print(f"Dataset and report: {destination}")
    return 0 if report["target_reached"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
