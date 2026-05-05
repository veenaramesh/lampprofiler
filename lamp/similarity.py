"""Embedding-based semantic similarity analysis for descriptions and column names."""

import json
import math

from lamp.client import run_cli
from lamp.rules import get_rules


def get_embeddings(texts: list[str]) -> list[list[float]]:
    """Get embeddings from the Databricks Foundation Model API."""
    rules = get_rules().get("similarity", {})
    endpoint = rules.get("embedding_endpoint", "databricks-gte-large-en")
    batch_size = rules.get("embedding_batch_size", 32)

    all_embeddings = []
    for i in range(0, len(texts), batch_size):
        batch = texts[i:i + batch_size]
        payload = {"input": batch}
        resp = run_cli([
            "api", "post",
            f"/serving-endpoints/{endpoint}/invocations",
            "--json", json.dumps(payload),
        ])
        for item in resp.get("data", []):
            all_embeddings.append(item["embedding"])
    return all_embeddings


def cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def analyze_description_similarity(all_findings: list[dict]) -> list[dict]:
    """Embed all table/column descriptions AND column names, flag similar pairs."""
    rules = get_rules().get("similarity", {})
    if not rules.get("enabled", True):
        return []

    threshold = rules.get("description_threshold", 0.85)
    high_threshold = rules.get("high_severity_threshold", 0.93)
    issues = []

    # ── 1. Description similarity ──
    descriptions = {}
    for f in all_findings:
        short_table = f["table"].split(".")[-1]
        table_comment = f["stats"].get("table_comment")
        if table_comment:
            descriptions[f"table:{short_table}"] = table_comment
        for col in f.get("columns", []):
            comment = col.get("comment")
            if comment:
                descriptions[f"{short_table}.{col['column_name']}"] = comment

    if len(descriptions) >= 2:
        labels = list(descriptions.keys())
        texts = list(descriptions.values())

        print(f"\n  Embedding {len(texts)} descriptions for similarity analysis...")
        try:
            embeddings = get_embeddings(texts)
            for i in range(len(labels)):
                for j in range(i + 1, len(labels)):
                    sim = cosine_similarity(embeddings[i], embeddings[j])
                    if sim >= threshold:
                        issues.append({
                            "type": "description",
                            "severity": "high" if sim >= high_threshold else "medium",
                            "pair": (labels[i], labels[j]),
                            "similarity": sim,
                            "desc_a": texts[i][:80],
                            "desc_b": texts[j][:80],
                            "message": (
                                f"'{labels[i]}' and '{labels[j]}' have very similar descriptions "
                                f"(cosine={sim:.3f}) — Genie may confuse them. "
                                f"Differentiate their descriptions to clarify distinct purposes."
                            ),
                        })
        except Exception as e:
            print(f"  Warning: description embedding failed: {e}")

    # ── 2. Shared column names across tables ──
    if not rules.get("check_shared_column_names", True):
        issues.sort(key=lambda x: x["similarity"], reverse=True)
        return issues

    col_name_to_tables = {}
    for f in all_findings:
        short_table = f["table"].split(".")[-1]
        for col in f.get("columns", []):
            col_name = col.get("column_name", "")
            has_desc = bool(col.get("comment"))
            col_name_to_tables.setdefault(col_name, []).append((short_table, has_desc))

    shared_cols_no_desc = {}
    for col_name, table_entries in col_name_to_tables.items():
        if len(table_entries) < 2:
            continue
        tables_without = [t for t, has_desc in table_entries if not has_desc]
        if len(tables_without) >= 2:
            shared_cols_no_desc[col_name] = tables_without

    if shared_cols_no_desc:
        embed_labels = []
        embed_texts = []
        for col_name, tbls in shared_cols_no_desc.items():
            for tbl in tbls:
                embed_labels.append(f"{tbl}.{col_name}")
                embed_texts.append(f"Column '{col_name}' in table '{tbl}'")

        if len(embed_texts) >= 2:
            print(f"  Embedding {len(embed_texts)} undescribed shared column names...")
            try:
                col_embeddings = get_embeddings(embed_texts)
                for i in range(len(embed_labels)):
                    for j in range(i + 1, len(embed_labels)):
                        name_i = embed_labels[i].split(".", 1)[1]
                        name_j = embed_labels[j].split(".", 1)[1]
                        table_i = embed_labels[i].split(".", 1)[0]
                        table_j = embed_labels[j].split(".", 1)[0]
                        if name_i != name_j or table_i == table_j:
                            continue

                        sim = cosine_similarity(col_embeddings[i], col_embeddings[j])
                        issues.append({
                            "type": "shared_column",
                            "severity": "high",
                            "pair": (embed_labels[i], embed_labels[j]),
                            "similarity": sim,
                            "desc_a": "(no description)",
                            "desc_b": "(no description)",
                            "message": (
                                f"Column '{name_i}' appears in both '{table_i}' and '{table_j}' "
                                f"without descriptions — Genie cannot distinguish which to use. "
                                f"Add distinct descriptions to each."
                            ),
                        })
            except Exception as e:
                print(f"  Warning: column name embedding failed: {e}")

    issues.sort(key=lambda x: x["similarity"], reverse=True)
    return issues
