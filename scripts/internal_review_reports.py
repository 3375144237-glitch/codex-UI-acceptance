#!/usr/bin/env python3
"""Optional local workbooks for inspecting acceptance candidates."""

import argparse
import sys
from pathlib import Path

if __package__:
    from .ui_review import generate_batch_report, generate_report, load_review
else:
    from ui_review import generate_batch_report, generate_report, load_review


def main(argv=None):
    parser = argparse.ArgumentParser(description="仅供本地核查，生成的工作簿不用于交付")
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="在 internal/ 生成单组候选核查表")
    report.add_argument("--session", required=True, type=Path)
    report.add_argument("--previous-report", help="从旧核查表复用相同问题 ID 的人工字段")
    batch = commands.add_parser("batch-report", help="在 internal/ 生成批次核查表")
    batch.add_argument("--root", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "report":
            path = generate_report(args.session, load_review(args.session), args.previous_report)
        else:
            path = generate_batch_report(args.root)
    except (OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 2
    print(f"本地核查表（不交付）：{path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
