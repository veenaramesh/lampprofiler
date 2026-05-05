"""SQL query pattern analysis — detect repeated aggregations, joins, filters."""

import re

from lamp.client import run_sql
from lamp.rules import get_rules

_AGG_RE = re.compile(
    r"\b(SUM|COUNT|AVG|MIN|MAX|APPROX_COUNT_DISTINCT|COUNT\s*\(\s*DISTINCT)\s*\(\s*"
    r"([a-zA-Z0-9_.]+)\s*\)",
    re.I,
)
_GROUP_BY_RE = re.compile(
    r"\bGROUP\s+BY\s+(.+?)(?:\bORDER|\bHAVING|\bLIMIT|\bWINDOW|;|$)", re.I | re.S
)
_JOIN_RE = re.compile(
    r"\b(?:INNER|LEFT|RIGHT|FULL|CROSS)?\s*JOIN\s+([a-zA-Z0-9_.]+)", re.I,
)
_FROM_RE = re.compile(r"\bFROM\s+([a-zA-Z0-9_.]+)", re.I)
_WHERE_RE = re.compile(
    r"\bWHERE\s+(.+?)(?:\bGROUP|\bORDER|\bHAVING|\bLIMIT|\bWINDOW|;|$)", re.I | re.S
)


def parse_sql_patterns(sql: str) -> dict:
    """Extract structural patterns from a SQL query."""
    aggs = [(m.group(1).upper().strip(), m.group(2)) for m in _AGG_RE.finditer(sql)]

    group_cols = []
    gb_match = _GROUP_BY_RE.search(sql)
    if gb_match:
        for part in gb_match.group(1).split(","):
            col = part.strip().split()[-1].strip().strip("`")
            if col and not col.isdigit():
                group_cols.append(col)

    tables_from = [m.group(1) for m in _FROM_RE.finditer(sql)]
    tables_join = [m.group(1) for m in _JOIN_RE.finditer(sql)]

    where_clause = None
    where_match = _WHERE_RE.search(sql)
    if where_match:
        where_clause = where_match.group(1).strip()

    return {
        "aggregations": aggs,
        "group_by": group_cols,
        "tables": tables_from + tables_join,
        "joins": tables_join,
        "where": where_clause,
    }


def get_genie_query_history(warehouse_id: str, space_id: str) -> list[dict]:
    """Fetch recent Genie-generated queries from system.query.history."""
    rules = get_rules().get("query_patterns", {})
    limit = rules.get("history_limit", 50)
    sql = f"""
    SELECT
        statement_text, start_time, total_duration_ms,
        execution_duration_ms, read_rows, produced_rows
    FROM system.query.history
    WHERE query_source.genie_space_id = '{space_id}'
      AND execution_status = 'FINISHED'
      AND statement_type = 'SELECT'
    ORDER BY start_time DESC
    LIMIT {limit}
    """
    return run_sql(warehouse_id, sql)


def analyze_query_patterns(
    sql_instructions: list[dict],
    sql_snippets: list[dict],
    query_history: list[dict],
    space_tables: list[str],
) -> dict:
    """Analyze SQL patterns and generate recommendations."""
    rules = get_rules().get("query_patterns", {})
    min_agg = rules.get("min_aggregation_frequency", 2)
    min_gb = rules.get("min_group_by_frequency", 2)
    min_join = rules.get("min_join_frequency", 2)
    min_filter = rules.get("min_filter_frequency", 2)

    all_sql = []
    for inst in sql_instructions:
        sql = inst.get("content", "")
        if sql:
            all_sql.append({"source": "example", "sql": sql, "title": inst.get("title", "")})
    for qh in query_history:
        sql = qh.get("statement_text", "")
        if sql:
            all_sql.append({"source": "history", "sql": sql})

    if not all_sql:
        return {"recommendations": [], "patterns": {}}

    agg_counter = {}
    group_by_counter = {}
    table_counter = {}
    join_pairs = {}
    filter_columns = {}
    multi_table_queries = 0

    for entry in all_sql:
        patterns = parse_sql_patterns(entry["sql"])

        for func, col in patterns["aggregations"]:
            key = (func, col.split(".")[-1])
            agg_counter[key] = agg_counter.get(key, 0) + 1

        for col in patterns["group_by"]:
            col_short = col.split(".")[-1]
            group_by_counter[col_short] = group_by_counter.get(col_short, 0) + 1

        for tbl in patterns["tables"]:
            tbl_short = tbl.split(".")[-1]
            table_counter[tbl_short] = table_counter.get(tbl_short, 0) + 1

        if len(patterns["tables"]) > 1:
            multi_table_queries += 1

        if patterns["joins"]:
            base_tables = [t.split(".")[-1] for t in patterns["tables"]]
            join_tables = [t.split(".")[-1] for t in patterns["joins"]]
            for jt in join_tables:
                for bt in base_tables:
                    if bt != jt:
                        pair = tuple(sorted([bt, jt]))
                        join_pairs[pair] = join_pairs.get(pair, 0) + 1

        if patterns["where"]:
            col_refs = re.findall(
                r"`?([a-zA-Z_][a-zA-Z0-9_.]*)`?\s*(?:=|!=|<|>|LIKE|IN|IS\s|BETWEEN)",
                patterns["where"], re.I,
            )
            for col in col_refs:
                col_short = col.split(".")[-1]
                filter_columns[col_short] = filter_columns.get(col_short, 0) + 1

    # Existing SQL expressions (normalized for matching)
    existing_expressions = set()
    for s in sql_snippets:
        code = s.get("code", "")
        if code:
            existing_expressions.add(code.upper().strip())
            short_form = re.sub(
                r"([A-Z_]+)\(([a-zA-Z0-9_]+\.)",
                lambda m: f"{m.group(1)}(", code.upper(),
            )
            existing_expressions.add(short_form.strip())

    # ── Generate recommendations ──
    recommendations = []
    top_aggs = sorted(agg_counter.items(), key=lambda x: x[1], reverse=True)
    top_groups = sorted(group_by_counter.items(), key=lambda x: x[1], reverse=True)

    if top_aggs and top_groups:
        missing_aggs = []
        for (func, col), count in top_aggs:
            expr = f"{func}({col})".upper()
            already_defined = any(expr in e for e in existing_expressions)
            if not already_defined and count >= min_agg:
                missing_aggs.append((func, col, count))

        if missing_aggs:
            recommendations.append({
                "type": "sql_expression",
                "severity": "medium",
                "message": "Frequently used aggregations not defined as SQL expressions:",
                "details": [f"{func}({col}) — used {count}x" for func, col, count in missing_aggs[:5]],
            })

        freq_dimensions = [col for col, cnt in top_groups if cnt >= min_gb]
        freq_measures = [(func, col) for (func, col), cnt in top_aggs if cnt >= min_agg]

        if freq_dimensions and freq_measures:
            dim_str = ", ".join(freq_dimensions[:5])
            meas_str = ", ".join(f"{f}({c})" for f, c in freq_measures[:5])
            top_table = max(table_counter, key=table_counter.get) if table_counter else "?"
            recommendations.append({
                "type": "metric_view",
                "severity": "high",
                "message": f"Repeated aggregation pattern detected — consider a metric view on '{top_table}':",
                "details": [
                    f"Dimensions: {dim_str}",
                    f"Measures:   {meas_str}",
                    "A metric view pre-defines these metrics and dimensions, letting Genie answer "
                    "questions faster and more accurately without needing to generate complex SQL.",
                ],
            })

    if join_pairs:
        freq_joins = [(pair, cnt) for pair, cnt in join_pairs.items() if cnt >= min_join]
        for (t1, t2), cnt in sorted(freq_joins, key=lambda x: x[1], reverse=True)[:3]:
            recommendations.append({
                "type": "pre_joined_view",
                "severity": "medium",
                "message": f"Tables '{t1}' and '{t2}' are joined in {cnt} queries — consider a pre-joined view",
                "details": [
                    f"CREATE VIEW {t1}_{t2}_joined AS SELECT ... FROM {t1} JOIN {t2} ON ...",
                    "Pre-joining reduces the number of tables Genie needs to reason about.",
                ],
            })

    if multi_table_queries > 0 and not join_pairs:
        recommendations.append({
            "type": "pre_joined_view",
            "severity": "low",
            "message": f"{multi_table_queries} queries reference multiple tables — consider consolidating into views",
            "details": [],
        })

    freq_filters = [(col, cnt) for col, cnt in filter_columns.items() if cnt >= min_filter]
    if freq_filters:
        recommendations.append({
            "type": "sql_expression_filter",
            "severity": "low",
            "message": "Frequently filtered columns — consider defining SQL expression filters:",
            "details": [
                f"'{col}' filtered in {cnt} queries"
                for col, cnt in sorted(freq_filters, key=lambda x: x[1], reverse=True)[:5]
            ],
        })

    return {
        "recommendations": recommendations,
        "patterns": {
            "total_queries_analyzed": len(all_sql),
            "from_examples": sum(1 for e in all_sql if e["source"] == "example"),
            "from_history": sum(1 for e in all_sql if e["source"] == "history"),
            "top_aggregations": top_aggs[:10],
            "top_group_by": top_groups[:10],
            "top_tables": sorted(table_counter.items(), key=lambda x: x[1], reverse=True)[:10],
            "join_pairs": sorted(join_pairs.items(), key=lambda x: x[1], reverse=True)[:5],
            "multi_table_queries": multi_table_queries,
        },
    }
