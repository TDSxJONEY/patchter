"""CLI entrypoint: ``python -m patchter review --pr owner/repo#123``.

Exit codes: 0 = completed (success or partial), 2 = usage/config error,
3 = the run itself failed (still fully documented in out/).
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from patchter.config import ConfigError, Settings
from patchter.faults import KNOWN_FAULTS
from patchter.runner import run_review

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_RUN_FAILED = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="patchter",
        description="Patchter — an autonomous PR-review agent: plans, uses tools, "
        "self-corrects, and reports.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    review = sub.add_parser("review", help="Review a pull request")
    review.add_argument("--pr", required=True, help="owner/repo#123, or the PR URL")
    review.add_argument(
        "--goal",
        default="",
        help="high-level review goal in natural language (default: correctness/security/style)",
    )
    review.add_argument("--out", default="out", help="output directory (default: out)")
    review.add_argument(
        "--dry-run", action="store_true", help="plan only; do not call any tools"
    )
    review.add_argument(
        "--no-comment",
        action="store_true",
        help="skip posting/updating the sticky PR comment",
    )
    review.add_argument(
        "--inject-failure",
        choices=list(KNOWN_FAULTS),
        default=None,
        help="deterministically inject a failure once, to demonstrate recovery",
    )
    review.add_argument(
        "--quiet", action="store_true", help="suppress the pretty trace echo on stderr"
    )

    ask = sub.add_parser("ask", help="Answer a question about a PR (posts a reply comment)")
    ask.add_argument("--pr", required=True, help="owner/repo#123, or the PR URL")
    ask.add_argument("--question", required=True, help="the reviewer's question text")
    ask.add_argument("--out", default="out", help="output directory (default: out)")
    ask.add_argument("--quiet", action="store_true")

    diagram = sub.add_parser("diagram", help="Draw a Mermaid diagram of a PR (posts a reply)")
    diagram.add_argument("--pr", required=True, help="owner/repo#123, or the PR URL")
    diagram.add_argument("--out", default="out", help="output directory (default: out)")
    diagram.add_argument("--quiet", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "review":
        return _run_review_command(args)
    if args.command == "ask":
        return _run_respond_command(args, mode="ask")
    if args.command == "diagram":
        return _run_respond_command(args, mode="diagram")
    build_parser().print_help()
    return EXIT_USAGE


def _run_respond_command(args: argparse.Namespace, *, mode: str) -> int:
    try:
        settings = Settings.from_env()
        settings.validate_for_use()
    except ConfigError as exc:
        print(f"patchter: configuration error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    from patchter.responses import run_respond  # local import: keeps --help fast

    try:
        result = run_respond(
            settings,
            args.pr,
            mode=mode,
            question=getattr(args, "question", ""),
            out_dir=Path(args.out),
            echo_trace=not args.quiet,
        )
    except ConfigError as exc:
        print(f"patchter: configuration error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    out_dir = Path(args.out)
    print(f"\npatchter: {mode} {result.status} — {result.detail}")
    print(f"  data:     {out_dir / 'report.json'}")
    return EXIT_OK if result.status == "success" else EXIT_RUN_FAILED


def _run_review_command(args: argparse.Namespace) -> int:
    try:
        settings = Settings.from_env()
        settings.validate_for_use()  # fail fast: missing keys are usage errors, not run failures
    except ConfigError as exc:
        print(f"patchter: configuration error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    try:
        report = run_review(
            settings,
            args.pr,
            goal=args.goal,
            out_dir=Path(args.out),
            dry_run=args.dry_run,
            post_comment=not args.no_comment,
            inject_failure=args.inject_failure,
            echo_trace=not args.quiet,
        )
    except ConfigError as exc:  # e.g. missing API key, caught before the run
        print(f"patchter: configuration error: {exc}", file=sys.stderr)
        return EXIT_USAGE

    out_dir = Path(args.out)
    print(f"\npatchter: {report.status.value} — {report.repo}#{report.pr_number}")
    print(f"  findings: {len(report.findings)} · failures: {len(report.failures)}")
    print(f"  report:   {out_dir / 'report.md'}")
    print(f"  data:     {out_dir / 'report.json'} · trace: {out_dir / 'trace.jsonl'}")
    return EXIT_OK if report.status.value != "failed" else EXIT_RUN_FAILED