"""Command line interface.

    python3 -m bootlens analyze examples/*.build --html report.html --json
    python3 -m bootlens analyze image.build --json out.json --strict
    python3 -m bootlens analyze image.build --durations durations.json

Exit status is 0 when analysis ran (findings are the product, not a tool
failure); pass --strict to exit 1 when any error-severity finding exists,
which is what CI gating wants.  Usage/IO errors exit 2.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .analyzer import analyze
from .parser import parse_build_file
from .report import html_report, json_report, terminal_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bootlens",
        description="QNX 8.0 mkifs boot dependency & race analyzer")
    parser.add_argument("--version", action="version",
                        version=f"bootlens {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    an = sub.add_parser("analyze", help="analyze one or more .build files")
    an.add_argument("files", nargs="+", metavar="FILE.build")
    an.add_argument("--html", metavar="PATH",
                    help="write a standalone HTML report (SVG graph + timeline)")
    an.add_argument("--json", nargs="?", const="-", metavar="PATH",
                    help="emit JSON: to PATH, or to stdout if no PATH given "
                         "(stdout JSON replaces the terminal report)")
    an.add_argument("--durations", metavar="PATH",
                    help='JSON file of measured durations in seconds, e.g. '
                         '{"io-sock": 1.2, "slogger2": 0.05}; missing keys '
                         "fall back to labelled estimates; values must be "
                         "finite and non-negative")
    an.add_argument("--profile", choices=("production", "development"),
                    default="production",
                    help="development suppresses BL007 (shell session)")
    an.add_argument("--strict", action="store_true",
                    help="exit 1 if any error-severity finding exists")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    durations = None
    if args.durations:
        try:
            with open(args.durations, encoding="utf-8") as fh:
                durations = json.load(fh)
            if not isinstance(durations, dict):
                raise ValueError("durations file must contain a JSON object")
        except (OSError, ValueError) as exc:
            print(f"bootlens: cannot load durations: {exc}", file=sys.stderr)
            return 2

    analyses = []
    for path in args.files:
        try:
            build = parse_build_file(path)
            analyses.append(analyze(build, durations=durations,
                                    profile=args.profile))
        except OSError as exc:
            print(f"bootlens: cannot read {path}: {exc}", file=sys.stderr)
            return 2
        except ValueError as exc:
            print(f"bootlens: {exc}", file=sys.stderr)
            return 2

    if args.json == "-":
        sys.stdout.write(json_report(analyses, __version__))
    else:
        sys.stdout.write(terminal_report(analyses))
        if args.json:
            try:
                with open(args.json, "w", encoding="utf-8") as fh:
                    fh.write(json_report(analyses, __version__))
            except OSError as exc:
                print(f"bootlens: cannot write {args.json}: {exc}", file=sys.stderr)
                return 2
    if args.html:
        try:
            with open(args.html, "w", encoding="utf-8") as fh:
                fh.write(html_report(analyses, __version__))
        except OSError as exc:
            print(f"bootlens: cannot write {args.html}: {exc}", file=sys.stderr)
            return 2

    if args.strict and any(a.summary()["error"] for a in analyses):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
