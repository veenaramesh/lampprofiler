"""Per-table analysis — check descriptions, columns, naming, size."""

from lamp.client import run_sql
from lamp.rules import get_column_antipatterns, get_rules


def get_table_metadata(warehouse_id: str, full_table_name: str) -> list[dict]:
    parts = full_table_name.split(".")
    if len(parts) != 3:
        raise ValueError(f"Expected catalog.schema.table, got: {full_table_name}")
    catalog, schema, table = parts
    sql = f"""
    SELECT column_name, data_type, ordinal_position, is_nullable, comment
    FROM {catalog}.information_schema.columns
    WHERE table_schema = '{schema}' AND table_name = '{table}'
    ORDER BY ordinal_position
    """
    return run_sql(warehouse_id, sql)


def get_table_comment(warehouse_id: str, full_table_name: str) -> str | None:
    parts = full_table_name.split(".")
    if len(parts) != 3:
        return None
    catalog, schema, table = parts
    sql = f"""
    SELECT comment
    FROM {catalog}.information_schema.tables
    WHERE table_schema = '{schema}' AND table_name = '{table}'
    """
    rows = run_sql(warehouse_id, sql)
    return rows[0].get("comment") if rows else None


def get_table_properties(warehouse_id: str, full_table_name: str) -> dict:
    rows = run_sql(warehouse_id, f"DESCRIBE TABLE EXTENDED {full_table_name}")
    props = {}
    in_detail = False
    for row in rows:
        col = row.get("col_name", "").strip()
        data_type = row.get("data_type", "").strip()
        if col == "# Detailed Table Information":
            in_detail = True
            continue
        if in_detail and col:
            props[col] = data_type
    return props


def get_table_row_count(warehouse_id: str, full_table_name: str) -> int | None:
    try:
        rows = run_sql(warehouse_id, f"SELECT COUNT(*) as cnt FROM {full_table_name}")
        return int(rows[0]["cnt"]) if rows else None
    except Exception:
        return None


def analyze_column_name(col_name: str) -> list[str]:
    issues = []
    for pat in get_column_antipatterns():
        if pat.search(col_name):
            issues.append(
                f"Ambiguous/cryptic name '{col_name}' — Genie may misinterpret. "
                "Add a clear description or rename."
            )
            break
    if len(col_name) > 60:
        issues.append(
            f"Very long name '{col_name[:40]}...' — may confuse Genie. "
            "Consider a shorter, clearer name."
        )
    return issues


def analyze_table(warehouse_id: str, full_table_name: str) -> dict:
    """Analyze a single table against best practices. Returns findings dict."""
    rules = get_rules()["table"]
    print(f"\n  Analyzing: {full_table_name}")

    findings = {
        "table": full_table_name,
        "issues": [],
        "recommendations": [],
        "stats": {},
        "columns": [],
    }

    # Table comment
    try:
        table_comment = get_table_comment(warehouse_id, full_table_name)
    except Exception as e:
        findings["issues"].append(("error", f"Could not read table metadata: {e}"))
        return findings

    if not table_comment:
        if rules.get("require_table_description", True):
            findings["issues"].append(("high", "Missing table description — critical for Genie accuracy"))
            findings["recommendations"].append(
                f"COMMENT ON TABLE {full_table_name} IS "
                "'<describe what this table contains and its business purpose>';"
            )
    else:
        findings["stats"]["table_comment"] = table_comment
        min_len = rules.get("min_table_description_length", 20)
        if len(table_comment) < min_len:
            findings["issues"].append((
                "medium",
                f"Table description is very short ({len(table_comment)} chars) — "
                "add more context about what this table represents"
            ))

    # Column metadata
    try:
        columns = get_table_metadata(warehouse_id, full_table_name)
    except Exception as e:
        findings["issues"].append(("error", f"Could not read column metadata: {e}"))
        return findings

    findings["stats"]["column_count"] = len(columns)
    findings["columns"] = columns

    max_cols = rules.get("max_columns", 50)
    if len(columns) > max_cols:
        findings["issues"].append((
            "high",
            f"Table has {len(columns)} columns (recommended: <{max_cols}) — "
            "too many columns reduces Genie accuracy. Hide irrelevant columns from the space."
        ))

    cols_missing_desc = []
    cols_ambiguous = []
    for col in columns:
        col_name = col.get("column_name", "")
        comment = col.get("comment")

        if not comment:
            cols_missing_desc.append(col_name)

        name_issues = analyze_column_name(col_name)
        if name_issues:
            cols_ambiguous.append((col_name, name_issues))

    if cols_missing_desc and rules.get("require_column_descriptions", True):
        pct = len(cols_missing_desc) / len(columns) * 100
        threshold = rules.get("missing_desc_high_threshold", 50)
        severity = "high" if pct >= threshold else "medium"
        findings["issues"].append((
            severity,
            f"{len(cols_missing_desc)}/{len(columns)} columns ({pct:.0f}%) missing descriptions"
        ))
        examples = cols_missing_desc[:10]
        remaining = len(cols_missing_desc) - len(examples)
        findings["recommendations"].append(
            "Add column descriptions for: " + ", ".join(examples)
            + (f" (and {remaining} more)" if remaining else "")
        )

    if cols_ambiguous:
        for col_name, issues in cols_ambiguous[:5]:
            for issue in issues:
                findings["issues"].append(("medium", issue))

    # Table properties
    try:
        props = get_table_properties(warehouse_id, full_table_name)
        findings["stats"]["type"] = props.get("Type", "")
        findings["stats"]["provider"] = props.get("Provider", "")
        findings["stats"]["is_view"] = "VIEW" in props.get("Type", "").upper()
    except Exception:
        pass

    # Row count
    row_count = get_table_row_count(warehouse_id, full_table_name)
    if row_count is not None:
        findings["stats"]["row_count"] = row_count
        threshold = rules.get("large_table_row_threshold", 10_000_000)
        if row_count > threshold:
            findings["recommendations"].append(
                f"Table has {row_count:,} rows — consider creating a pre-aggregated view or "
                "metric view for common Genie queries to improve performance."
            )

    return findings
