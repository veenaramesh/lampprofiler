"""Space analyzer — orchestrates all analysis checks and prints the report."""

import json

from lamp.client import (
    get_space,
    get_space_curated_questions,
    get_space_instructions,
)
from lamp.query_patterns import analyze_query_patterns, get_genie_query_history
from lamp.rules import get_rules
from lamp.similarity import analyze_description_similarity
from lamp.table_analysis import analyze_table


def _parse_instructions(raw_instructions: list[dict]) -> tuple[list, list, list]:
    """Categorize raw instructions into sql_snippets, sql_instructions, text_instructions."""
    sql_snippets = []
    sql_instructions = []
    text_instructions = []

    for inst in raw_instructions:
        itype = inst.get("instruction_type", "")
        status = inst.get("instruction_status", "")

        if itype == "SQL_SNIPPET":
            try:
                parsed = json.loads(inst.get("content", "{}"))
                sql_snippets.append({
                    "id": inst.get("instruction_id"),
                    "status": status,
                    "display_name": parsed.get("display_name", ""),
                    "type": parsed.get("type", ""),
                    "code": parsed.get("code", ""),
                    "table_aliases": parsed.get("table_aliases", []),
                })
            except json.JSONDecodeError:
                sql_snippets.append({
                    "id": inst.get("instruction_id"),
                    "status": status,
                    "raw": inst.get("content", "")[:200],
                })
        elif itype == "SQL_INSTRUCTION":
            sql_instructions.append({
                "id": inst.get("instruction_id"),
                "status": status,
                "title": inst.get("title", ""),
                "content": inst.get("content", ""),
            })
        elif itype == "TEXT_INSTRUCTION":
            text_instructions.append({
                "id": inst.get("instruction_id"),
                "status": status,
                "title": inst.get("title", ""),
                "content": inst.get("content", ""),
            })

    return sql_snippets, sql_instructions, text_instructions


def _extract_tables(space: dict) -> list[str]:
    """Extract table names from space config."""
    tables = []
    for t in space.get("table_identifiers", []):
        if isinstance(t, str):
            tables.append(t)
        elif isinstance(t, dict):
            name = t.get("table_name") or t.get("name")
            if name:
                tables.append(name)
            else:
                parts = [t[k] for k in ("catalog", "schema", "table") if k in t]
                if len(parts) == 3:
                    tables.append(".".join(parts))
    return tables


def _print_instructions(sql_snippets, sql_instructions, text_instructions, sample_qs, benchmark_qs):
    print(f"  SQL Expressions:    {len(sql_snippets)}")
    print(f"  Example SQL:        {len(sql_instructions)}")
    print(f"  Text Instructions:  {len(text_instructions)}")
    print(f"  Sample Questions:   {len(sample_qs)}")
    print(f"  Benchmark Tests:    {len(benchmark_qs)}")

    if sql_snippets:
        print(f"\n  --- SQL Expressions (Measures/Dimensions) ---")
        for s in sql_snippets:
            stype = s.get("type", "").replace("SQL_SNIPPET_TYPE_", "").lower()
            tag = f" [{s['status']}]" if s.get("status") != "ACCEPTED" else ""
            print(f"    {s.get('display_name', '?'):40s} ({stype}) = {s.get('code', s.get('raw', '?'))[:80]}{tag}")

    if sql_instructions:
        print(f"\n  --- Example SQL Queries ---")
        for s in sql_instructions:
            tag = f" [{s['status']}]" if s.get("status") != "ACCEPTED" else ""
            print(f"    {s['title'] or '(untitled)':40s}{tag}")
            print(f"      {s['content'][:120].replace(chr(10), ' ')}")

    if text_instructions:
        print(f"\n  --- Text Instructions ---")
        for s in text_instructions:
            tag = f" [{s['status']}]" if s.get("status") != "ACCEPTED" else ""
            print(f"    {s['title'] or '(untitled)':40s}{tag}")
            print(f"      {s['content'][:200].replace(chr(10), ' | ')}")

    if sample_qs:
        print(f"\n  --- Sample Questions ---")
        for q in sample_qs:
            print(f"    - {q.get('question_text', '?')}")

    if benchmark_qs:
        print(f"\n  --- Benchmark Tests ---")
        for q in benchmark_qs:
            print(f"    - {q.get('question_text', '?')}")


def _check_space_level(tables, description, sql_snippets, sql_instructions,
                       text_instructions, sample_qs, benchmark_qs):
    """Run space-level checks, return (issues, recommendations)."""
    rules = get_rules()["space"]
    issues = []
    recs = []

    hard = rules.get("max_tables_hard", 30)
    recommended = rules.get("max_tables_recommended", 5)
    if len(tables) > hard:
        issues.append(("critical", f"Space has {len(tables)} tables (hard limit: {hard}) — reduce table count"))
    elif len(tables) > recommended:
        issues.append(("medium",
            f"Space has {len(tables)} tables (recommended: <={recommended}) — "
            "consider consolidating related tables into views or metric views"))

    if rules.get("require_description", True) and not description:
        issues.append(("medium", "Space has no description — add one to help users understand what questions this space can answer"))

    if not sql_snippets and not sql_instructions and not text_instructions:
        recs.append(
            "No instructions configured. Add SQL expressions, example SQL queries, and/or text instructions "
            "to improve Genie accuracy. Prioritize SQL over text instructions."
        )
    else:
        if rules.get("require_sql_expressions", True) and not sql_snippets:
            recs.append(
                "No SQL expressions (measures/dimensions) defined. These are the most effective instruction type — "
                "define key business metrics (e.g., revenue, active_customers) as SQL expressions."
            )
        if rules.get("require_example_sql", True) and not sql_instructions:
            recs.append(
                "No example SQL queries. Add examples for complex, multi-part, or ambiguous questions "
                "to teach Genie how to handle them."
            )
        if text_instructions and not sql_snippets and not sql_instructions:
            issues.append(("medium",
                "Only text instructions configured — SQL expressions and example SQL are more effective. "
                "Prioritize SQL over text instructions per best practices."))

    if rules.get("require_sample_questions", True) and not sample_qs:
        recs.append("No sample questions configured — add these to guide users on what the space can answer.")

    if rules.get("require_benchmarks", True) and not benchmark_qs:
        recs.append("No benchmark tests configured — add verified question/answer pairs for systematic accuracy scoring.")

    return issues, recs


def analyze_space(space_id: str, warehouse_id: str):
    """Fetch Genie space config, introspect tables, and generate recommendations."""
    print(f"Lamp — Space Analyzer")
    print(f"{'='*60}")

    # Fetch space config
    print(f"\nFetching space configuration...")
    space = get_space(space_id)

    space_title = space.get("display_name") or space.get("title") or space.get("name", "Unknown")
    description = space.get("description", "")
    print(f"  Space: {space_title}")
    if description:
        print(f"  Description: {description[:200]}")
    ai_desc = space.get("suggestion_description", "")
    if ai_desc:
        print(f"  AI Description: {ai_desc[:300]}")

    # Extract tables
    tables = _extract_tables(space)
    if not tables:
        print(f"\n  WARNING: Could not extract table list from space config.")
        print(f"  Raw space keys: {list(space.keys())}")
        print(json.dumps(space, indent=2, default=str)[:3000])
        return

    print(f"  Tables: {len(tables)}")
    for t in tables:
        print(f"    - {t}")

    # Fetch instructions & curated questions
    print(f"\n  Fetching instructions and curated questions...")
    raw_instructions = get_space_instructions(space_id)
    curated_questions = get_space_curated_questions(space_id)

    sql_snippets, sql_instructions, text_instructions = _parse_instructions(raw_instructions)
    sample_qs = [q for q in curated_questions if q.get("question_type") == "SAMPLE_QUESTION"]
    benchmark_qs = [q for q in curated_questions if q.get("question_type") == "BENCHMARK"]

    _print_instructions(sql_snippets, sql_instructions, text_instructions, sample_qs, benchmark_qs)

    # Space-level checks
    space_issues, space_recs = _check_space_level(
        tables, description, sql_snippets, sql_instructions,
        text_instructions, sample_qs, benchmark_qs,
    )

    # Per-table analysis
    all_findings = []
    total_columns = 0
    for table in tables:
        findings = analyze_table(warehouse_id, table)
        all_findings.append(findings)
        total_columns += findings["stats"].get("column_count", 0)

    # Query pattern analysis
    qp_rules = get_rules().get("query_patterns", {})
    query_history = []
    if qp_rules.get("enabled", True):
        print(f"\n  Analyzing query patterns...")
        try:
            query_history = get_genie_query_history(warehouse_id, space_id)
            print(f"  Found {len(query_history)} queries in system.query.history")
        except Exception as e:
            print(f"  Warning: could not fetch query history: {e}")

    query_analysis = analyze_query_patterns(
        sql_instructions, sql_snippets, query_history, tables,
    )

    # ── Print report ──
    print(f"\n{'='*60}")
    print(f"ANALYSIS REPORT: {space_title}")
    print(f"{'='*60}")

    if space_issues:
        print(f"\n  --- Space-Level Issues ---")
        for severity, msg in space_issues:
            print(f"  [{severity.upper():8s}] {msg}")

    if space_recs:
        print(f"\n  --- Space-Level Recommendations ---")
        for rec in space_recs:
            print(f"  * {rec}")

    for findings in all_findings:
        stats = findings["stats"]
        print(f"\n  --- {findings['table']} ---")
        if stats.get("table_comment"):
            print(f"  Description: {stats['table_comment'][:120]}")
        print(f"  Columns: {stats.get('column_count', '?')}", end="")
        if stats.get("row_count") is not None:
            print(f"  |  Rows: {stats['row_count']:,}", end="")
        if stats.get("type"):
            print(f"  |  Type: {stats['type']}", end="")
        print()

        if findings["issues"]:
            for severity, msg in findings["issues"]:
                print(f"  [{severity.upper():8s}] {msg}")
        else:
            print(f"  [  OK   ] No issues found")

        for rec in findings["recommendations"]:
            print(f"  >> {rec}")

    # Query pattern recommendations
    qp = query_analysis["patterns"]
    qp_recs = query_analysis["recommendations"]
    if qp.get("total_queries_analyzed"):
        print(f"\n  --- Query Pattern Analysis ---")
        print(f"  Queries analyzed: {qp['total_queries_analyzed']} ({qp['from_examples']} examples, {qp['from_history']} from history)")

        if qp.get("top_tables"):
            print(f"  Most queried tables:")
            for tbl, cnt in qp["top_tables"][:5]:
                print(f"    {tbl:40s} {cnt}x")
        if qp.get("top_aggregations"):
            print(f"  Most common aggregations:")
            for (func, col), cnt in qp["top_aggregations"][:5]:
                print(f"    {func}({col}){'':<30s} {cnt}x")
        if qp.get("top_group_by"):
            print(f"  Most common dimensions (GROUP BY):")
            for col, cnt in qp["top_group_by"][:5]:
                print(f"    {col:40s} {cnt}x")
        if qp.get("join_pairs"):
            print(f"  Frequently joined table pairs:")
            for (t1, t2), cnt in qp["join_pairs"][:5]:
                print(f"    {t1} + {t2}{'':<25s} {cnt}x")

    if qp_recs:
        print(f"\n  --- Query-Based Recommendations ---")
        for rec in qp_recs:
            severity = rec["severity"].upper()
            print(f"  [{severity:8s}] {rec['message']}")
            for detail in rec.get("details", []):
                print(f"             {detail}")

    # Semantic similarity analysis
    sim_issues = analyze_description_similarity(all_findings)
    desc_issues = [si for si in sim_issues if si["type"] == "description"]
    shared_issues = [si for si in sim_issues if si["type"] == "shared_column"]

    sim_rules = get_rules().get("similarity", {})
    threshold = sim_rules.get("description_threshold", 0.85)

    if desc_issues:
        print(f"\n  --- Description Similarity Issues ---")
        print(f"  (Pairs with cosine similarity >= {threshold} — Genie may confuse these)")
        for si in desc_issues:
            print(f"  [{si['severity'].upper():8s}] {si['message']}")
            print(f"             A: \"{si['desc_a']}\"")
            print(f"             B: \"{si['desc_b']}\"")
    else:
        print(f"\n  --- Description Similarity ---")
        print(f"  [  OK   ] All descriptions are sufficiently distinct (threshold: {threshold})")

    if shared_issues:
        seen_cols = set()
        print(f"\n  --- Ambiguous Shared Columns (no descriptions) ---")
        print(f"  (Same column name across tables with no description — Genie can't tell them apart)")
        for si in shared_issues:
            col_name = si["pair"][0].split(".", 1)[1]
            if col_name in seen_cols:
                continue
            seen_cols.add(col_name)
            all_tables_with_col = []
            for f in all_findings:
                short = f["table"].split(".")[-1]
                for c in f.get("columns", []):
                    if c.get("column_name") == col_name and not c.get("comment"):
                        all_tables_with_col.append(short)
                        break
            print(f"  [HIGH    ] '{col_name}' in {len(all_tables_with_col)} tables: {', '.join(all_tables_with_col)}")
    else:
        print(f"\n  --- Shared Column Names ---")
        print(f"  [  OK   ] No undescribed columns shared across tables")

    # ── Scorecard ──
    scoring = get_rules().get("scoring", {})
    weights = scoring.get("weights", {})

    total_issues = sum(len(f["issues"]) for f in all_findings) + len(space_issues) + len(sim_issues)
    high_issues = (
        sum(1 for f in all_findings for s, _ in f["issues"] if s in ("high", "critical"))
        + sum(1 for s, _ in space_issues if s in ("high", "critical"))
        + sum(1 for si in sim_issues if si["severity"] in ("high", "critical"))
    )

    print(f"\n{'='*60}")
    print(f"SCORECARD")
    print(f"{'='*60}")
    print(f"  Tables in space:      {len(tables)}")
    print(f"  Total columns:        {total_columns}")
    print(f"  Total issues:         {total_issues}")
    print(f"  High/Critical issues: {high_issues}")

    deductions = 0
    for f in all_findings:
        for sev, _ in f["issues"]:
            deductions += weights.get(sev, 0)
    for sev, _ in space_issues:
        deductions += weights.get(sev, 0)
    for si in sim_issues:
        deductions += weights.get(si["severity"], 0)

    score = max(0, 100 - deductions)
    good = scoring.get("good_threshold", 80)
    needs_work = scoring.get("needs_work_threshold", 50)

    print(f"  Health score:         {score}/100")
    if score >= good:
        print(f"  Rating:               GOOD — space is well-configured")
    elif score >= needs_work:
        print(f"  Rating:               NEEDS WORK — address high-priority issues")
    else:
        print(f"  Rating:               POOR — significant improvements needed")

    # Suggested SQL
    alter_stmts = [
        rec for f in all_findings
        for rec in f["recommendations"]
        if rec.startswith("COMMENT ON")
    ]
    if alter_stmts:
        print(f"\n  --- Suggested SQL (copy & run in notebook) ---")
        for stmt in alter_stmts:
            print(f"  {stmt}")
