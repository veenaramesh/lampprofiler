"""Databricks CLI and API helpers."""

import json
import subprocess

_cli_profile: str | None = None


def set_profile(profile: str | None):
    global _cli_profile
    _cli_profile = profile


def get_profile() -> str | None:
    return _cli_profile


def run_cli(args: list[str], parse_json=True):
    """Run a databricks CLI command and return parsed output."""
    cmd = ["databricks"]
    if _cli_profile:
        cmd += ["--profile", _cli_profile]
    cmd += args + ["--output", "json"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"CLI error: {result.stderr.strip()}")
    if parse_json and result.stdout.strip():
        return json.loads(result.stdout)
    return result.stdout


def run_sql(warehouse_id: str, sql: str) -> list[dict]:
    """Execute SQL via statement execution API and return rows as dicts."""
    payload = {
        "warehouse_id": warehouse_id,
        "statement": sql,
        "wait_timeout": "50s",
    }
    resp = run_cli(
        ["api", "post", "/api/2.0/sql/statements", "--json", json.dumps(payload)]
    )
    status = resp.get("status", {}).get("state", "")
    if status != "SUCCEEDED":
        raise RuntimeError(f"SQL query failed: {resp.get('status', {})}")

    columns = [c["name"] for c in resp["manifest"]["schema"]["columns"]]
    rows = resp.get("result", {}).get("data_array", [])
    return [dict(zip(columns, row)) for row in rows]


# ─── Genie Space API ────────────────────────────────────────────────────────


def get_space(space_id: str) -> dict:
    """Fetch Genie space configuration including table list.

    Uses the data-rooms API which returns table_identifiers,
    falling back to the genie/spaces API.
    """
    try:
        resp = run_cli(["api", "get", f"/api/2.0/data-rooms/{space_id}"])
        if resp.get("table_identifiers"):
            return resp
    except Exception:
        pass
    return run_cli(["api", "get", f"/api/2.0/genie/spaces/{space_id}"])


def get_space_instructions(space_id: str) -> list[dict]:
    """Fetch instructions (SQL expressions, example SQL, text instructions)."""
    try:
        resp = run_cli(["api", "get", f"/api/2.0/data-rooms/{space_id}/instructions"])
        return resp.get("instructions", [])
    except Exception:
        return []


def get_space_curated_questions(space_id: str) -> list[dict]:
    """Fetch curated/sample questions and benchmarks."""
    try:
        resp = run_cli(["api", "get", f"/api/2.0/data-rooms/{space_id}/curated-questions"])
        return resp.get("curated_questions", [])
    except Exception:
        return []


# ─── Genie Conversation API ─────────────────────────────────────────────────


def start_conversation(space_id: str, question: str) -> dict:
    payload = {"content": question}
    return run_cli([
        "api", "post",
        f"/api/2.0/genie/spaces/{space_id}/start-conversation",
        "--json", json.dumps(payload),
    ])


def send_message(space_id: str, conversation_id: str, question: str) -> dict:
    payload = {"content": question}
    return run_cli([
        "api", "post",
        f"/api/2.0/genie/spaces/{space_id}/conversations/{conversation_id}/messages",
        "--json", json.dumps(payload),
    ])


def get_message(space_id: str, conversation_id: str, message_id: str) -> dict:
    return run_cli([
        "api", "get",
        f"/api/2.0/genie/spaces/{space_id}/conversations/{conversation_id}/messages/{message_id}",
    ])
