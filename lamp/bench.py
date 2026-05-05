"""Benchmark evaluation — run Genie evals, apply rubric, diagnose failures."""

import time

from lamp.client import run_cli
from lamp.rubric import (
    CATEGORY_COMPREHENSION,
    CATEGORY_COMPLETENESS,
    CATEGORY_OPTIMIZATION,
    CATEGORY_SQL,
    evaluate,
)


# ─── Eval API helpers ────────────────────────────────────────────────────────


def list_eval_runs(space_id: str) -> list[dict]:
    resp = run_cli(["api", "get", f"/api/2.0/genie/spaces/{space_id}/eval-runs"])
    return resp.get("eval_runs", [])


def create_eval_run(space_id: str) -> dict:
    return run_cli(["api", "post", f"/api/2.0/genie/spaces/{space_id}/eval-runs", "--json", "{}"])


def get_eval_run(space_id: str, run_id: str) -> dict:
    return run_cli(["api", "get", f"/api/2.0/genie/spaces/{space_id}/eval-runs/{run_id}"])


def list_eval_results(space_id: str, run_id: str) -> list[dict]:
    resp = run_cli(["api", "get", f"/api/2.0/genie/spaces/{space_id}/eval-runs/{run_id}/results"])
    return resp.get("eval_results", [])


def get_eval_result_detail(space_id: str, run_id: str, result_id: str) -> dict:
    return run_cli([
        "api", "get",
        f"/api/2.0/genie/spaces/{space_id}/eval-runs/{run_id}/results/{result_id}",
    ])


def poll_eval_run(space_id: str, run_id: str, timeout: int = 600, poll_interval: float = 5) -> dict:
    t_start = time.monotonic()
    while (time.monotonic() - t_start) < timeout:
        run = get_eval_run(space_id, run_id)
        status = run.get("eval_run_status", "")
        done = run.get("num_done", 0)
        total = run.get("num_questions", 0)
        print(f"\r  Progress: {done}/{total} questions  ", end="", flush=True)
        if status != "RUNNING":
            print()
            return run
        time.sleep(poll_interval)
    raise TimeoutError(f"Eval run {run_id} did not complete within {timeout}s")


# ─── Report printing ────────────────────────────────────────────────────────

CATEGORY_LABELS = {
    CATEGORY_COMPREHENSION: "Comprehension",
    CATEGORY_SQL: "SQL Generation",
    CATEGORY_OPTIMIZATION: "Optimization",
    CATEGORY_COMPLETENESS: "Completeness",
}

CATEGORY_DESC = {
    CATEGORY_COMPREHENSION: "Did Genie understand the question? (table selection, metric interpretation)",
    CATEGORY_SQL: "Did Genie write correct SQL? (GROUP BY, filters, joins)",
    CATEGORY_OPTIMIZATION: "Could the SQL be simpler? (CTEs, window functions, rounding)",
    CATEGORY_COMPLETENESS: "Is the output complete? (columns, rows, values)",
}

FIX_LABELS = {
    "table_description": "Table Description (UC Catalog)",
    "column_description": "Column Description (UC Catalog)",
    "sql_expression": "SQL Expression (Genie Space)",
    "example_sql": "Example SQL Query (Genie Space)",
    "text_instruction": "Text Instruction (Genie Space)",
    "data_layer": "Data Layer (Views/Metric Views)",
    "benchmark_adjustment": "Benchmark Config (Eval)",
}


def print_report(results: list[dict], evaluations: list[dict]):
    """Print the structured rubric-based benchmark report."""
    good = sum(1 for e in evaluations if e["assessment"] == "GOOD")
    total = len(evaluations)

    print(f"\n{'='*70}")
    print(f"BENCHMARK RESULTS: {good}/{total} passed")
    print(f"{'='*70}")

    # ── Summary table ──
    for result, ev in zip(results, evaluations):
        status = "PASS" if ev["assessment"] == "GOOD" else "FAIL"
        marker = "  " if status == "PASS" else ">>"
        q = result.get("question", "")[:55]
        # Mini rubric inline
        cats = []
        for cat in [CATEGORY_COMPREHENSION, CATEGORY_SQL, CATEGORY_OPTIMIZATION, CATEGORY_COMPLETENESS]:
            f = ev["score"][cat]["fail"]
            label = cat[0]  # C, S, O, R
            cats.append(f"{label}:{'X' if f else 'ok'}")
        cat_str = " ".join(cats)
        print(f"  {marker} [{status}] {q:<55s} {cat_str}")

    # ── Rubric scorecard ──
    print(f"\n{'='*70}")
    print(f"RUBRIC SCORECARD")
    print(f"{'='*70}")

    agg_scores = {cat: {"pass": 0, "fail": 0} for cat in CATEGORY_LABELS}
    for ev in evaluations:
        for cat in CATEGORY_LABELS:
            agg_scores[cat]["pass"] += ev["score"][cat]["pass"]
            agg_scores[cat]["fail"] += ev["score"][cat]["fail"]

    for cat, label in CATEGORY_LABELS.items():
        p = agg_scores[cat]["pass"]
        f = agg_scores[cat]["fail"]
        t = p + f
        pct = (p / t * 100) if t else 0
        bar = "#" * int(pct / 5) + "." * (20 - int(pct / 5))
        print(f"  {label:<20s} {p:>3}/{t:<3} ({pct:5.1f}%)  [{bar}]")
        print(f"    {CATEGORY_DESC[cat]}")

    # ── Error type breakdown ──
    error_type_counts = {}
    for ev in evaluations:
        for err in ev["errors"]:
            key = (err["category"], err["error_type"])
            error_type_counts[key] = error_type_counts.get(key, 0) + 1

    if error_type_counts:
        print(f"\n{'='*70}")
        print(f"ERROR TYPE BREAKDOWN")
        print(f"{'='*70}")
        for (cat, etype), count in sorted(error_type_counts.items(), key=lambda x: x[1], reverse=True):
            label = CATEGORY_LABELS.get(cat, cat)
            print(f"  {count}x  {label} > {etype}")

    # ── Fix location breakdown ──
    fix_counts = {}
    for ev in evaluations:
        for err in ev["errors"]:
            loc = err["fix_location"]
            fix_counts[loc] = fix_counts.get(loc, 0) + 1

    if fix_counts:
        print(f"\n{'='*70}")
        print(f"WHERE TO FIX (by location)")
        print(f"{'='*70}")
        for loc, count in sorted(fix_counts.items(), key=lambda x: x[1], reverse=True):
            label = FIX_LABELS.get(loc, loc)
            bar = "#" * count
            print(f"  {count:>3}x  {label:<40s} {bar}")

    # ── Detailed failure analysis ──
    failures = [(r, e) for r, e in zip(results, evaluations) if e["assessment"] != "GOOD"]
    if not failures:
        print(f"\n  All benchmarks passed!")
        return

    print(f"\n{'='*70}")
    print(f"FAILURE DETAILS ({len(failures)} questions)")
    print(f"{'='*70}")

    for result, ev in failures:
        question = result.get("question", "?")
        print(f"\n  {'─'*66}")
        print(f"  Q: {question}")
        print(f"  {'─'*66}")

        # SQL side-by-side
        if ev.get("expected_sql") and ev.get("actual_sql"):
            print(f"\n  Expected SQL:")
            for line in ev["expected_sql"].split("\n"):
                print(f"    {line}")
            print(f"\n  Actual SQL:")
            for line in ev["actual_sql"].split("\n"):
                print(f"    {line}")

        # Errors by category
        for cat in [CATEGORY_COMPREHENSION, CATEGORY_SQL, CATEGORY_OPTIMIZATION, CATEGORY_COMPLETENESS]:
            cat_errors = [e for e in ev["errors"] if e["category"] == cat]
            if not cat_errors:
                continue
            print(f"\n  [{CATEGORY_LABELS[cat]}]")
            for err in cat_errors:
                sev = err["severity"].upper()
                print(f"    [{sev:6s}] {err['error_type']}: {err['message']}")
                fix_label = FIX_LABELS.get(err["fix_location"], err["fix_location"])
                print(f"            Fix in: {fix_label}")
                print(f"            Action: {err['fix_action']}")

    # ── Consolidated action items ──
    all_actions = []
    seen = set()
    for _, ev in failures:
        for err in ev["errors"]:
            key = (err["fix_location"], err["fix_action"])
            if key not in seen:
                seen.add(key)
                all_actions.append(err)

    if all_actions:
        # Group by fix location
        by_location = {}
        for a in all_actions:
            by_location.setdefault(a["fix_location"], []).append(a)

        print(f"\n{'='*70}")
        print(f"ACTION PLAN ({len(all_actions)} items)")
        print(f"{'='*70}")

        for loc in ["table_description", "column_description", "sql_expression",
                     "example_sql", "text_instruction", "data_layer", "benchmark_adjustment"]:
            actions = by_location.get(loc, [])
            if not actions:
                continue
            label = FIX_LABELS.get(loc, loc)
            print(f"\n  {label}:")
            for i, a in enumerate(actions, 1):
                print(f"    {i}. {a['fix_action']}")


# ─── Main bench flow ────────────────────────────────────────────────────────


def run_bench(args):
    """Run a benchmark evaluation, apply rubric, and diagnose failures."""
    space_id = args.space_id
    print(f"Lamp — Benchmark Evaluator")
    print(f"{'='*70}")
    print(f"  Space: {space_id}")

    run_id = getattr(args, "eval_run_id", None)

    if run_id:
        print(f"  Using existing eval run: {run_id}")
        run = get_eval_run(space_id, run_id)
    elif args.latest:
        runs = list_eval_runs(space_id)
        if runs:
            run = runs[0]
            run_id = run["eval_run_id"]
            print(f"  Using latest eval run: {run_id}")
        else:
            print(f"  No existing eval runs. Creating new one...")
            run = create_eval_run(space_id)
            run_id = run["eval_run_id"]
            print(f"  Created eval run: {run_id}")
    else:
        print(f"  Creating new eval run...")
        run = create_eval_run(space_id)
        run_id = run["eval_run_id"]
        print(f"  Created eval run: {run_id}")

    if run.get("eval_run_status") == "RUNNING":
        print(f"  Waiting for eval to complete ({run.get('num_questions', '?')} questions)...")
        run = poll_eval_run(space_id, run_id)

    num_correct = run.get("num_correct", 0)
    num_total = run.get("num_questions", 0)
    print(f"  Status:  {run.get('eval_run_status', '?')}")
    print(f"  Score:   {num_correct}/{num_total}")

    # Fetch and evaluate each result
    print(f"\n  Fetching results and applying rubric...")
    results = list_eval_results(space_id, run_id)

    evaluations = []
    for i, result in enumerate(results):
        result_id = result["result_id"]
        question = result.get("question", "?")[:55]
        print(f"  [{i+1}/{len(results)}] {question}...", end="", flush=True)

        detail = get_eval_result_detail(space_id, run_id, result_id)
        ev = evaluate(detail)
        evaluations.append(ev)

        status = "PASS" if ev["assessment"] == "GOOD" else f"FAIL ({ev['summary']['failed']} errors)"
        print(f" {status}")

    print_report(results, evaluations)
