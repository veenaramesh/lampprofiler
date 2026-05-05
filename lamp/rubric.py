"""Evaluation rubric — structured error taxonomy with fix locations.

Error Category → Error Type → Fix Location

Categories:
  COMPREHENSION  — Did Genie understand what was being asked?
  SQL_GENERATION — Did Genie write correct SQL?
  OPTIMIZATION   — Could the SQL be better/simpler?
  COMPLETENESS   — Is the output complete and accurate?
"""

from lamp.query_patterns import parse_sql_patterns


# ─── Error taxonomy ─────────────────────────────────────────────────────────

# Each error is: (category, error_type, severity, message, fix_location, fix_action)
# fix_location is WHERE to make the change
# fix_action is WHAT to change

CATEGORY_COMPREHENSION = "COMPREHENSION"
CATEGORY_SQL = "SQL_GENERATION"
CATEGORY_OPTIMIZATION = "OPTIMIZATION"
CATEGORY_COMPLETENESS = "COMPLETENESS"

FIX_TABLE_DESC = "table_description"        # UC catalog — COMMENT ON TABLE
FIX_COLUMN_DESC = "column_description"      # UC catalog — COMMENT ON COLUMN
FIX_SQL_EXPRESSION = "sql_expression"       # Genie space — measures/dimensions
FIX_EXAMPLE_SQL = "example_sql"             # Genie space — example queries
FIX_TEXT_INSTRUCTION = "text_instruction"    # Genie space — free-text guidance
FIX_DATA_LAYER = "data_layer"               # Views, metric views, pre-joins
FIX_BENCHMARK = "benchmark_adjustment"      # Eval config — loosen expectations


def _make_error(category, error_type, severity, message, fix_location, fix_action):
    return {
        "category": category,
        "error_type": error_type,
        "severity": severity,
        "message": message,
        "fix_location": fix_location,
        "fix_action": fix_action,
    }


# ─── Rubric evaluation ──────────────────────────────────────────────────────


def _extract_columns(response: dict) -> list[str]:
    schema = response.get("sql_execution_result", {}).get("manifest", {}).get("schema", {})
    return [c["name"] for c in schema.get("columns", [])]


def _extract_rows(response: dict) -> list[list[str]]:
    result = response.get("sql_execution_result", {}).get("result", {})
    rows = []
    for typed_row in result.get("data_typed_array", []):
        row = [v.get("str", "") for v in typed_row.get("values", [])]
        rows.append(row)
    return rows


def _extract_sql(response: dict) -> str:
    return response.get("response", "")


def _values_close(a: str, b: str, tolerance: float = 0.01) -> bool:
    """Check if two string values are numerically close."""
    try:
        fa, fb = float(a), float(b)
        return abs(fa - fb) < tolerance * max(abs(fa), 1)
    except (ValueError, TypeError):
        return False


def evaluate(detail: dict) -> dict:
    """Apply the full rubric to an eval result detail.

    Returns:
      {
        "assessment": "GOOD" | "BAD",
        "score": { category: {"pass": N, "fail": N, "errors": [...]} },
        "errors": [error_dict, ...],
        "summary": { "total_checks": N, "passed": N, "failed": N },
      }
    """
    assessment = detail.get("assessment", "UNKNOWN")
    reasons = detail.get("assessment_reasons", [])

    expected_list = detail.get("expected_response", [])
    actual_list = detail.get("actual_response", [])
    expected = expected_list[0] if expected_list else {}
    actual = actual_list[0] if actual_list else {}

    expected_sql = _extract_sql(expected)
    actual_sql = _extract_sql(actual)
    expected_cols = _extract_columns(expected)
    actual_cols = _extract_columns(actual)
    expected_rows = _extract_rows(expected)
    actual_rows = _extract_rows(actual)

    exp_patterns = parse_sql_patterns(expected_sql) if expected_sql else {}
    act_patterns = parse_sql_patterns(actual_sql) if actual_sql else {}

    errors = []
    checks = {
        CATEGORY_COMPREHENSION: {"pass": 0, "fail": 0, "errors": []},
        CATEGORY_SQL: {"pass": 0, "fail": 0, "errors": []},
        CATEGORY_OPTIMIZATION: {"pass": 0, "fail": 0, "errors": []},
        CATEGORY_COMPLETENESS: {"pass": 0, "fail": 0, "errors": []},
    }

    def _record(cat, error_type, severity, message, fix_loc, fix_act):
        e = _make_error(cat, error_type, severity, message, fix_loc, fix_act)
        errors.append(e)
        checks[cat]["fail"] += 1
        checks[cat]["errors"].append(e)

    def _pass(cat):
        checks[cat]["pass"] += 1

    # ── COMPREHENSION checks ────────────────────────────────────────────

    # C1: Table selection
    if exp_patterns and act_patterns:
        exp_tables = set(t.split(".")[-1] for t in exp_patterns.get("tables", []))
        act_tables = set(t.split(".")[-1] for t in act_patterns.get("tables", []))
        # Filter out CTE aliases (they appear as tables in FROM but aren't real tables)
        # Simple heuristic: real tables have underscores or are longer
        act_real = set(t for t in act_tables if len(t) > 15 or "_" in t)
        if not act_real:
            act_real = act_tables

        wrong_tables = act_real - exp_tables
        missing_tables = exp_tables - act_real
        if wrong_tables or missing_tables:
            msg_parts = []
            if wrong_tables:
                msg_parts.append(f"used {', '.join(sorted(wrong_tables))}")
            if missing_tables:
                msg_parts.append(f"should have used {', '.join(sorted(missing_tables))}")
            _record(
                CATEGORY_COMPREHENSION, "wrong_table", "high",
                f"Wrong table selection: {'; '.join(msg_parts)}",
                FIX_TABLE_DESC,
                "Improve table descriptions to clarify which table answers which type of question. "
                "Add text instruction: 'When asked about <topic>, use <table>.'",
            )
        else:
            _pass(CATEGORY_COMPREHENSION)

    # C2: Metric interpretation (did it understand what metric was asked for?)
    if exp_patterns and act_patterns:
        exp_aggs = set(f"{f}({c.split('.')[-1]})" for f, c in exp_patterns.get("aggregations", []))
        act_aggs = set(f"{f}({c.split('.')[-1]})" for f, c in act_patterns.get("aggregations", []))
        missing_aggs = exp_aggs - act_aggs
        if missing_aggs:
            _record(
                CATEGORY_COMPREHENSION, "wrong_metric", "high",
                f"Missing metric(s): {', '.join(sorted(missing_aggs))}",
                FIX_SQL_EXPRESSION,
                "Define these as SQL expressions (measures) in the Genie space: "
                + ", ".join(sorted(missing_aggs)),
            )
        else:
            _pass(CATEGORY_COMPREHENSION)

    # ── SQL_GENERATION checks ───────────────────────────────────────────

    # S1: GROUP BY correctness
    if exp_patterns and act_patterns:
        exp_gb = set(c.split(".")[-1].strip("`") for c in exp_patterns.get("group_by", []))
        act_gb = set(c.split(".")[-1].strip("`") for c in act_patterns.get("group_by", []))
        missing_gb = exp_gb - act_gb
        extra_gb = act_gb - exp_gb
        if missing_gb:
            _record(
                CATEGORY_SQL, "missing_group_by", "high",
                f"Missing GROUP BY dimension(s): {', '.join(sorted(missing_gb))}",
                FIX_SQL_EXPRESSION,
                "Define these as SQL expression dimensions: " + ", ".join(sorted(missing_gb)),
            )
        elif extra_gb:
            _record(
                CATEGORY_SQL, "extra_group_by", "medium",
                f"Extra GROUP BY dimension(s): {', '.join(sorted(extra_gb))}",
                FIX_EXAMPLE_SQL,
                "Add the expected query as an example SQL to teach Genie the correct granularity.",
            )
        else:
            _pass(CATEGORY_SQL)

    # S2: Filter correctness
    if exp_patterns and act_patterns:
        exp_has_where = bool(exp_patterns.get("where"))
        act_has_where = bool(act_patterns.get("where"))
        act_where = act_patterns.get("where", "")

        if not exp_has_where and act_has_where:
            # Check if it's a defensive IS NOT NULL filter
            if "IS NOT NULL" in act_where.upper():
                _record(
                    CATEGORY_SQL, "unnecessary_null_filter", "low",
                    f"Added unnecessary IS NOT NULL filter: {act_where[:80]}",
                    FIX_TEXT_INSTRUCTION,
                    "Add instruction: 'Do not add IS NOT NULL filters unless the user explicitly asks to exclude nulls.'",
                )
            else:
                _record(
                    CATEGORY_SQL, "extra_filter", "medium",
                    f"Added filter not in expected query: {act_where[:80]}",
                    FIX_TEXT_INSTRUCTION,
                    "Add instruction clarifying when this filter should/shouldn't be applied.",
                )
        elif exp_has_where and not act_has_where:
            _record(
                CATEGORY_SQL, "missing_filter", "high",
                "Expected query has a WHERE clause but Genie omitted it",
                FIX_TEXT_INSTRUCTION,
                "Add instruction specifying the required filter condition.",
            )
        else:
            _pass(CATEGORY_SQL)

    # S3: JOIN correctness
    if exp_patterns and act_patterns:
        exp_joins = set(t.split(".")[-1] for t in exp_patterns.get("joins", []))
        act_joins = set(t.split(".")[-1] for t in act_patterns.get("joins", []))
        if exp_joins != act_joins:
            missing_j = exp_joins - act_joins
            extra_j = act_joins - exp_joins
            msg = ""
            if missing_j:
                msg += f"Missing join(s): {', '.join(sorted(missing_j))}. "
            if extra_j:
                msg += f"Extra join(s): {', '.join(sorted(extra_j))}. "
            _record(
                CATEGORY_SQL, "wrong_join", "high",
                msg.strip(),
                FIX_DATA_LAYER,
                "Consider a pre-joined view or add text instruction specifying how tables relate.",
            )
        else:
            _pass(CATEGORY_SQL)

    # ── OPTIMIZATION checks ─────────────────────────────────────────────

    # O1: Over-engineering (CTE / window functions when simple query works)
    if expected_sql and actual_sql:
        exp_len = len(expected_sql)
        act_len = len(actual_sql)
        has_cte = actual_sql.upper().strip().startswith("WITH")
        has_window = "OVER" in actual_sql.upper() and "OVER" not in expected_sql.upper()

        if has_cte and not expected_sql.upper().strip().startswith("WITH"):
            _record(
                CATEGORY_OPTIMIZATION, "unnecessary_cte", "medium",
                "Used CTE (WITH clause) where a simple query would suffice",
                FIX_EXAMPLE_SQL,
                "Add the simpler expected SQL as an example query to teach Genie the direct pattern.",
            )
        elif has_window:
            _record(
                CATEGORY_OPTIMIZATION, "unnecessary_window_function", "medium",
                "Used RANK/ROW_NUMBER window function where ORDER BY + LIMIT would work",
                FIX_EXAMPLE_SQL,
                "Add an example SQL showing the simpler LIMIT pattern for top-N queries.",
            )
        elif act_len > exp_len * 2.5 and exp_len > 20:
            _record(
                CATEGORY_OPTIMIZATION, "overly_complex", "low",
                f"Query is {act_len/exp_len:.1f}x longer than expected ({act_len} vs {exp_len} chars)",
                FIX_EXAMPLE_SQL,
                "Add the expected SQL as an example to demonstrate the simpler approach.",
            )
        else:
            _pass(CATEGORY_OPTIMIZATION)

    # O2: Unnecessary ROUND (cosmetic, not wrong)
    if actual_sql and expected_sql:
        act_rounds = actual_sql.upper().count("ROUND(")
        exp_rounds = expected_sql.upper().count("ROUND(")
        if act_rounds > exp_rounds + 1:
            _record(
                CATEGORY_OPTIMIZATION, "excessive_rounding", "low",
                f"Genie added {act_rounds - exp_rounds} extra ROUND() calls",
                FIX_TEXT_INSTRUCTION,
                "Add instruction specifying rounding rules, or note 'Only round final display values.'",
            )
        else:
            _pass(CATEGORY_OPTIMIZATION)

    # ── COMPLETENESS checks ─────────────────────────────────────────────

    # R1: Column completeness
    expected_col_set = set(expected_cols)
    actual_col_set = set(actual_cols)
    missing_cols = expected_col_set - actual_col_set
    extra_cols = actual_col_set - expected_col_set

    # Check if missing columns are "renamed" (same data, different alias)
    # e.g., expected "total_donation_sgd" vs actual "total_donations_sgd"
    truly_missing = set()
    renamed = {}
    for mc in missing_cols:
        matched = False
        for ec in extra_cols:
            # Fuzzy: one is substring of the other, or edit distance <= 2
            if mc in ec or ec in mc or _similar_names(mc, ec):
                renamed[mc] = ec
                matched = True
                break
        if not matched:
            truly_missing.add(mc)

    if truly_missing:
        _record(
            CATEGORY_COMPLETENESS, "missing_columns", "high",
            f"Missing column(s): {', '.join(sorted(truly_missing))}",
            FIX_COLUMN_DESC,
            "Add descriptions for these columns clarifying they should be included. "
            "Or add text instruction: 'When showing <entity> data, always include "
            + ", ".join(sorted(truly_missing)) + ".'",
        )
    elif missing_cols and renamed:
        _record(
            CATEGORY_COMPLETENESS, "renamed_columns", "low",
            "Column name mismatch (likely aliases): "
            + ", ".join(f"{k} → {v}" for k, v in renamed.items()),
            FIX_BENCHMARK,
            "Benchmark may be too strict on column aliases. Consider updating expected SQL "
            "or adding text instruction with preferred column aliases.",
        )
    else:
        _pass(CATEGORY_COMPLETENESS)

    # R2: Row count
    if expected_rows and actual_rows:
        if len(expected_rows) != len(actual_rows):
            diff = len(actual_rows) - len(expected_rows)
            direction = "more" if diff > 0 else "fewer"
            _record(
                CATEGORY_COMPLETENESS, "row_count_mismatch", "medium",
                f"Got {len(actual_rows)} rows ({abs(diff)} {direction} than expected {len(expected_rows)})",
                FIX_TEXT_INSTRUCTION if diff > 0 else FIX_SQL_EXPRESSION,
                "Check if Genie is missing a filter (too many rows) or over-filtering (too few rows).",
            )
        else:
            _pass(CATEGORY_COMPLETENESS)

    # R3: Value accuracy (on shared columns)
    shared_cols = sorted(expected_col_set & actual_col_set)
    value_mismatches = []
    if shared_cols and expected_rows and actual_rows:
        for col in shared_cols:
            ei = expected_cols.index(col)
            ai = actual_cols.index(col)
            for row_idx in range(min(len(expected_rows), len(actual_rows))):
                ev = expected_rows[row_idx][ei] if ei < len(expected_rows[row_idx]) else None
                av = actual_rows[row_idx][ai] if ai < len(actual_rows[row_idx]) else None
                if ev != av and not _values_close(ev, av):
                    value_mismatches.append({"col": col, "row": row_idx, "expected": ev, "actual": av})

    if value_mismatches:
        sample = value_mismatches[0]
        _record(
            CATEGORY_COMPLETENESS, "value_mismatch", "high",
            f"{len(value_mismatches)} value mismatch(es) — e.g., row {sample['row']}, "
            f"col '{sample['col']}': expected {sample['expected']}, got {sample['actual']}",
            FIX_SQL_EXPRESSION,
            "Check if the aggregation logic differs (e.g., ROUND precision, filter exclusions).",
        )
    elif shared_cols:
        _pass(CATEGORY_COMPLETENESS)

    # ── Build summary ───────────────────────────────────────────────────

    total_pass = sum(c["pass"] for c in checks.values())
    total_fail = sum(c["fail"] for c in checks.values())

    return {
        "assessment": assessment,
        "reasons": reasons,
        "expected_sql": expected_sql,
        "actual_sql": actual_sql,
        "score": checks,
        "errors": errors,
        "summary": {
            "total_checks": total_pass + total_fail,
            "passed": total_pass,
            "failed": total_fail,
        },
    }


def _similar_names(a: str, b: str) -> bool:
    """Check if two column names are similar (likely aliases of same thing)."""
    # Normalize: lowercase, strip underscores
    an = a.lower().replace("_", "")
    bn = b.lower().replace("_", "")
    if an == bn:
        return True
    # One contains the other
    if an in bn or bn in an:
        return True
    # Simple edit distance check for short strings
    if abs(len(an) - len(bn)) <= 2 and len(an) > 5:
        diffs = sum(1 for x, y in zip(an, bn) if x != y) + abs(len(an) - len(bn))
        return diffs <= 2
    return False
