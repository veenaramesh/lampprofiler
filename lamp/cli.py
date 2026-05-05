"""CLI entrypoint — argparse with profile/analyze subcommands."""

import argparse

from lamp.client import set_profile
from lamp.rules import load_rules


def main():
    parser = argparse.ArgumentParser(
        description="Lamp — Genie space profiler & health analyzer",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--profile", help="Databricks CLI profile name")
    parser.add_argument("--rules", help="Path to rules.toml (default: auto-detect)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # ── profile ──
    prof = subparsers.add_parser("profile", help="Profile Genie query latency",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m lamp --profile myenv profile \\
    --space-id 01f0bac4 --warehouse-id abcbaa8e \\
    --questions "What product types are available?"

  python -m lamp profile \\
    --space-id 01f0bac4 --warehouse-id abcbaa8e \\
    --questions-file test_questions.txt --csv results.csv
        """,
    )
    prof.add_argument("--space-id", required=True, help="Genie space ID")
    prof.add_argument("--warehouse-id", required=True, help="SQL warehouse ID")
    q_group = prof.add_mutually_exclusive_group(required=True)
    q_group.add_argument("--questions", nargs="+", help="Questions to profile")
    q_group.add_argument("--questions-file", help="File with one question per line")
    prof.add_argument("--reuse-conversation", action="store_true",
                      help="Send all questions in the same conversation")
    prof.add_argument("--skip-query-history", action="store_true",
                      help="Skip system.query.history lookup")
    prof.add_argument("--csv", dest="csv_file", help="Write results to CSV")

    # ── analyze ──
    ana = subparsers.add_parser("analyze", help="Analyze Genie space tables for best practices",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m lamp --profile myenv analyze \\
    --space-id 01f0bac4 --warehouse-id abcbaa8e
        """,
    )
    ana.add_argument("--space-id", required=True, help="Genie space ID")
    ana.add_argument("--warehouse-id", required=True, help="SQL warehouse ID")

    # ── bench ──
    bench = subparsers.add_parser("bench", help="Run benchmark evaluation and diagnose failures",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Run a new eval and analyze results
  python -m lamp --profile myenv bench --space-id 01f0bac4

  # Analyze the most recent eval run (no new run)
  python -m lamp --profile myenv bench --space-id 01f0bac4 --latest

  # Analyze a specific eval run
  python -m lamp --profile myenv bench --space-id 01f0bac4 --eval-run-id 01f148...
        """,
    )
    bench.add_argument("--space-id", required=True, help="Genie space ID")
    bench_group = bench.add_mutually_exclusive_group()
    bench_group.add_argument("--eval-run-id", help="Use an existing eval run ID")
    bench_group.add_argument("--latest", action="store_true", help="Use the most recent eval run")

    args = parser.parse_args()

    # Initialize
    set_profile(args.profile)
    load_rules(args.rules)

    if args.command == "profile":
        from lamp.profiler import run_profile
        run_profile(args)
    elif args.command == "analyze":
        from lamp.analyzer import analyze_space
        analyze_space(args.space_id, args.warehouse_id)
    elif args.command == "bench":
        from lamp.bench import run_bench
        run_bench(args)
