"""Latency profiling — phase-by-phase timing breakdown for Genie queries."""

import csv
import time
from datetime import datetime, timezone

from lamp.client import (
    get_message,
    run_sql,
    send_message,
    start_conversation,
)


def poll_message(space_id: str, conversation_id: str, message_id: str,
                 timeout: int = 300, poll_interval: float = 0.5) -> dict:
    """Poll a Genie message until terminal state, tracking phase transitions."""
    terminal = {"COMPLETED", "FAILED", "CANCELLED", "QUERY_RESULT_EXPIRED"}
    t_start = time.monotonic()
    wall_start = time.time()
    status_log = []
    phase_transitions = []
    prev_status = None

    while (time.monotonic() - t_start) < timeout:
        resp = get_message(space_id, conversation_id, message_id)
        status = resp.get("status", "UNKNOWN")
        elapsed = time.monotonic() - t_start
        status_log.append((elapsed, status))

        if status != prev_status:
            phase_transitions.append((elapsed, prev_status, status))
            prev_status = status

        if status in terminal:
            phases = {}
            for i, (t, _from, to) in enumerate(phase_transitions):
                if i + 1 < len(phase_transitions):
                    duration = phase_transitions[i + 1][0] - t
                else:
                    duration = elapsed - t
                key = to
                n = 1
                while key in phases:
                    n += 1
                    key = f"{to}_{n}"
                phases[key] = round(duration * 1000)

            return {
                "response": resp,
                "wall_start": wall_start,
                "wall_end": time.time(),
                "total_poll_ms": round(elapsed * 1000),
                "phases": phases,
                "status_log": status_log,
                "phase_transitions": phase_transitions,
            }

        time.sleep(poll_interval)

    raise TimeoutError(f"Message {message_id} did not complete within {timeout}s")


def get_query_history(warehouse_id: str, wall_start: float, wall_end: float) -> list[dict]:
    start_iso = datetime.fromtimestamp(wall_start, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    end_iso = datetime.fromtimestamp(wall_end + 10, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    sql = f"""
    SELECT
        statement_id,
        executed_by,
        start_time,
        end_time,
        execution_status,
        LEFT(statement_text, 200) as statement_preview,
        statement_type,
        total_duration_ms,
        execution_duration_ms,
        compilation_duration_ms,
        waiting_for_compute_duration_ms,
        waiting_at_capacity_duration_ms,
        result_fetch_duration_ms,
        compute.warehouse_id as warehouse_id,
        query_source.genie_space_id as genie_space_id,
        read_rows,
        read_bytes,
        produced_rows
    FROM system.query.history
    WHERE start_time >= '{start_iso}'
      AND start_time <= '{end_iso}'
      AND query_source.genie_space_id IS NOT NULL
    ORDER BY start_time DESC
    LIMIT 10
    """
    return run_sql(warehouse_id, sql)


def profile_question(space_id: str, warehouse_id: str, question: str,
                     conversation_id: str = None, skip_qh: bool = False) -> dict:
    """Profile a single Genie question end-to-end."""
    print(f"\n  Question: {question[:120]}{'...' if len(question) > 120 else ''}")

    if conversation_id:
        resp = send_message(space_id, conversation_id, question)
    else:
        resp = start_conversation(space_id, question)

    conv_id = resp.get("conversation_id")
    msg_id = resp.get("message_id") or resp.get("id")

    print(f"  Conversation: {conv_id}")
    print(f"  Message: {msg_id}")
    print(f"  Polling...", end="", flush=True)

    poll_result = poll_message(space_id, conv_id, msg_id)
    print(" done.")

    final = poll_result["response"]

    generated_sql = None
    for att in final.get("attachments", []):
        q = att.get("query", {})
        if q and q.get("query"):
            generated_sql = q["query"]
            break

    qh_match = None
    if not skip_qh:
        try:
            rows = get_query_history(
                warehouse_id, poll_result["wall_start"], poll_result["wall_end"],
            )
            if rows:
                qh_match = rows[0]
            else:
                print("  (no match in system.query.history — may need a few minutes to populate)")
        except Exception as e:
            print(f"  Warning: query history lookup failed: {e}")

    phases = poll_result["phases"]
    thinking_ms = sum(
        v for k, v in phases.items()
        if k.startswith(("FILTERING_CONTEXT", "ASKING_AI", "PENDING_WAREHOUSE"))
    )
    executing_ms = sum(
        v for k, v in phases.items()
        if k.startswith("EXECUTING_QUERY")
    )

    result = {
        "question": question,
        "conversation_id": conv_id,
        "message_id": msg_id,
        "status": final.get("status"),
        "generated_sql": generated_sql,
        "total_poll_ms": poll_result["total_poll_ms"],
        "thinking_ms": thinking_ms,
        "executing_ms": executing_ms,
        "phases": phases,
        "qh_match": qh_match,
        "status_log": poll_result["status_log"],
    }

    print_result(result)
    return result


def print_result(r: dict):
    print(f"\n  Status: {r['status']}")
    if r["generated_sql"]:
        sql_preview = r["generated_sql"][:120].replace("\n", " ")
        print(f"  SQL: {sql_preview}...")

    print(f"\n  --- Phase Breakdown ---")
    for phase, ms in r["phases"].items():
        bar = "#" * max(1, ms // 1000)
        print(f"  {phase:<25s} {ms:>8,} ms  {bar}")

    print(f"  {'':25s} {'--------':>8s}")
    print(f"  {'TOTAL (poll)':25s} {r['total_poll_ms']:>8,} ms")

    print(f"\n  --- Summary ---")
    print(f"  Thinking (context+AI+pending): {r['thinking_ms']:,} ms")
    print(f"  Executing (warehouse):         {r['executing_ms']:,} ms")

    if r["qh_match"]:
        qh = r["qh_match"]
        print(f"\n  --- Query History (system.query.history) ---")
        for field in ["statement_id", "genie_space_id", "start_time", "end_time"]:
            print(f"  {field + ':':20s} {qh.get(field)}")
        for field in ["total_duration_ms", "compilation_duration_ms",
                       "waiting_for_compute_duration_ms", "waiting_at_capacity_duration_ms",
                       "execution_duration_ms", "result_fetch_duration_ms"]:
            print(f"  {field + ':':36s} {qh.get(field)} ms")
        for field in ["read_rows", "read_bytes", "produced_rows"]:
            print(f"  {field + ':':20s} {qh.get(field)}")


def run_profile(args):
    """Execute the latency profiling flow."""
    from lamp.client import get_profile

    if args.questions_file:
        with open(args.questions_file) as f:
            questions = [line.strip() for line in f if line.strip()]
    else:
        questions = args.questions

    print(f"Lamp — Latency Profiler")
    print(f"Profile:   {get_profile() or '(default)'}")
    print(f"Space:     {args.space_id}")
    print(f"Warehouse: {args.warehouse_id}")
    print(f"Questions: {len(questions)}")

    results = []
    conv_id = None

    for i, question in enumerate(questions):
        print(f"\n{'='*60}")
        print(f"[{i+1}/{len(questions)}]")
        r = profile_question(
            args.space_id, args.warehouse_id, question,
            conversation_id=conv_id if args.reuse_conversation else None,
            skip_qh=args.skip_query_history,
        )
        results.append(r)
        if args.reuse_conversation:
            conv_id = r["conversation_id"]

    # Summary table
    print(f"\n{'='*60}")
    print(f"SUMMARY")
    print(f"{'='*60}")

    all_phases = []
    for r in results:
        for p in r["phases"]:
            if p not in all_phases:
                all_phases.append(p)

    q_w = 40
    hdr = f"  {'Question':<{q_w}s}"
    for p in all_phases:
        hdr += f"  {p[:15]:>15s}"
    hdr += f"  {'TOTAL':>10s}"
    print(hdr)
    print(f"  {'-'*q_w}" + f"  {'-'*15}" * len(all_phases) + f"  {'-'*10}")

    for r in results:
        q = r["question"][:q_w]
        row = f"  {q:<{q_w}s}"
        for p in all_phases:
            val = r["phases"].get(p)
            row += f"  {f'{val:,}ms' if val else '-':>15s}"
        row += f"  {r['total_poll_ms']:>8,}ms"
        print(row)

    # CSV export
    if args.csv_file:
        fieldnames = [
            "question", "status", "total_poll_ms",
            "thinking_ms", "executing_ms",
        ] + [f"phase_{p}" for p in all_phases] + [
            "generated_sql", "conversation_id", "message_id",
        ]
        with open(args.csv_file, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for r in results:
                row = {k: r.get(k) for k in ["question", "status", "total_poll_ms",
                                               "thinking_ms", "executing_ms",
                                               "generated_sql", "conversation_id", "message_id"]}
                for p in all_phases:
                    row[f"phase_{p}"] = r["phases"].get(p)
                writer.writerow(row)
        print(f"\nResults written to {args.csv_file}")
