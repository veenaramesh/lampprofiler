# Lamp Profiler. 

To see inside your Genie Space. 

Diagnose and improve Databricks Genie spaces. Two modes:

- **`profile`** — Break down query latency into phases (context filtering, LLM generation, warehouse execution, summarization)
- **`analyze`** — Inspect source tables, instructions, and query patterns against [Genie best practices](https://docs.databricks.com/aws/en/genie/best-practices), with embedding-based similarity detection

No external dependencies — uses only Python 3.11+ stdlib and the Databricks CLI.

## Setup

1. Install and configure the [Databricks CLI](https://docs.databricks.com/dev-tools/cli/index.html) with a profile:
   ```bash
   databricks configure --profile myenv
   ```

2. Clone this repo:
   ```bash
   git clone <repo-url>
   cd lamp
   ```


No `pip install` needed.

## Usage

### Analyze a Genie space

```bash
python -m lamp --profile myenv analyze \
  --space-id 01f0bac4e3571baca9fa40a5a9c896eb \
  --warehouse-id abcbaa8e83c6fb87
```

This runs all checks and prints a report:

- **Space-level**: table count, description, instructions (SQL expressions, example SQL, text), sample questions, benchmarks
- **Per-table**: missing table/column descriptions, column count, ambiguous column names, row count
- **Query patterns**: analyzes configured example SQL + real queries from `system.query.history` to recommend metric views, pre-joined views, and missing SQL expressions
- **Similarity**: embeds all descriptions via Foundation Model API (`databricks-gte-large-en`) and flags pairs that are too semantically similar; also detects shared column names across tables without descriptions
- **Scorecard**: health score 0–100 with severity-weighted deductions

### Profile query latency

Single question:
```bash
python -m lamp --profile myenv profile \
  --space-id 01f0bac4e3571baca9fa40a5a9c896eb \
  --warehouse-id abcbaa8e83c6fb87 \
  --questions "What are the top 5 campaigns by funds raised?"
```

Multiple questions from a file, with CSV export:
```bash
python -m lamp --profile myenv profile \
  --space-id 01f0bac4e3571baca9fa40a5a9c896eb \
  --warehouse-id abcbaa8e83c6fb87 \
  --questions-file test_questions.txt \
  --csv results.csv
```

Options:
- `--reuse-conversation` — send all questions in the same conversation (tests follow-up context)
- `--skip-query-history` — skip the `system.query.history` lookup (useful if you don't have access)
- `--csv results.csv` — export phase timings to CSV

#### Reading the output

Each question shows a phase-by-phase breakdown:

```
  --- Phase Breakdown ---
  FILTERING_CONTEXT            1,240 ms  #
  ASKING_AI                    3,764 ms  ###
  PENDING_WAREHOUSE            1,237 ms  #
  EXECUTING_QUERY              2,100 ms  ##
  ASKING_AI_2                  3,845 ms  ###
```

| Phase | What's happening | If slow, check... |
|---|---|---|
| `FILTERING_CONTEXT` | Genie selecting relevant tables/columns | Too many tables or columns in space |
| `ASKING_AI` | LLM generating SQL | Ambiguous column names, missing descriptions, no SQL expressions |
| `PENDING_WAREHOUSE` | Waiting for warehouse slot | Warehouse sizing, cold start, capacity |
| `EXECUTING_QUERY` | SQL warehouse running the query | Query complexity, table size, clustering, metric views |
| `ASKING_AI_2` | LLM summarizing results | Large result sets |

When `system.query.history` is accessible, you also get warehouse-level metrics: compilation time, wait-for-compute, execution, result fetch, rows read/produced.

## Configuring rules

All thresholds and checks are defined in `rules.toml`. Edit it to tune sensitivity or disable checks.

```bash
# Use a custom rules file
python -m lamp --rules custom-rules.toml analyze ...
```

Key settings:

```toml
[space]
max_tables_recommended = 5       # MEDIUM if exceeded
max_tables_hard = 30             # CRITICAL if exceeded
require_sql_expressions = true   # recommend if missing
require_benchmarks = true        # recommend if missing

[table]
max_columns = 50                 # HIGH if exceeded
missing_desc_high_threshold = 50 # >= 50% missing descriptions = HIGH

[similarity]
enabled = true
description_threshold = 0.85     # cosine similarity to flag pairs
embedding_endpoint = "databricks-gte-large-en"

[query_patterns]
enabled = true
history_limit = 50               # queries to fetch from system.query.history
min_aggregation_frequency = 2    # must appear 2x+ to recommend metric view

[scoring.weights]
critical = 20                    # points deducted per issue
high = 10
medium = 5
low = 2
```

### Adding column name anti-patterns

Each entry is a regex. Add new ones to catch domain-specific naming issues:

```toml
[[column_name_antipatterns]]
pattern = '^(?:flag|indicator)\d*$'
description = "Ambiguous boolean flag name"
```

## Recommended workflow

1. **Analyze first** — understand the space health before profiling latency
2. **Fix high-priority issues** — add column descriptions, reduce table count, add SQL expressions
3. **Profile with representative questions** — 5–10 questions real users would ask
4. **Diagnose bottlenecks** from the phase breakdown
5. **Iterate** — fix, re-analyze, re-profile, compare CSVs

## Project structure

```
rules.toml                   # Configurable thresholds & checks
lamp/
  __main__.py                # python -m lamp
  cli.py                     # Argparse with profile/analyze subcommands
  client.py                  # Databricks CLI, SQL, and Genie API helpers
  profiler.py                # Latency profiling logic
  analyzer.py                # Space analysis orchestrator
  table_analysis.py          # Per-table checks
  query_patterns.py          # SQL pattern parsing & recommendations
  similarity.py              # Embedding-based similarity analysis
  rules.py                   # Loads rules.toml
```

## Requirements

- Python 3.11+
- [Databricks CLI](https://docs.databricks.com/dev-tools/cli/index.html) configured with a profile
- Access to a SQL warehouse in the target workspace
- For similarity analysis: `databricks-gte-large-en` (or another embedding endpoint) must be available
