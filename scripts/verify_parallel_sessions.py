"""Send two opt-in real turns to disposable Codex / DSH or Windows / WSL sessions."""
import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def request(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    if response.is_error:
        try:
            reason = response.json().get("reason_code", "")
        except ValueError:
            reason = ""
        if not isinstance(reason, str) or not re.fullmatch(r"[A-Z0-9_]{1,96}", reason):
            reason = "API_ERROR"
        raise RuntimeError(f"HTTP_{response.status_code}_{reason}")
    return response.json()


def timestamps(events, provider):
    texts = [e for e in events if e["type"] == "TEXT"]
    completed = [e for e in events if e["type"] == "PROVIDER_RESULT"]
    require(texts and len(completed) == 1, "MISSING_PROVIDER_OUTPUT_OR_RESULT")
    # ACP's prompt call returns at end_turn. Its first observed text proves an upstream response.
    starts = texts if provider == "DEEPSEEK_HARNESS" else [e for e in events if e["type"] == "DISPATCH_ACCEPTED"]
    require(starts, "MISSING_PROVIDER_ACKNOWLEDGEMENT")
    return tuple(datetime.fromisoformat(row["observed_at"]) for row in (starts[0], completed[0]))


def exercise(args):
    ids = (str(args.windows_session), str(args.dsh_session or args.wsl_session))
    require(len(set(ids)) == 2, "DISTINCT_SESSIONS_REQUIRED")
    root = "/api/v1/works/" + str(args.work)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=120) as client:
        client.headers["X-Session-Token"] = request(client, "GET", "/api/session")["token"]
        work = request(client, "GET", root)
        require(request(client, "GET", root + "/context-sharing")["enabled"], "WORK_CONTEXT_SHARING_NOT_ENABLED")
        sources = {s["source_id"]: s for s in request(client, "GET", "/api/v1/discovery/sources")["items"]}
        sessions = [request(client, "GET", root + "/sessions/" + sid) for sid in ids]
        require(all(s["work_id"] == str(args.work) for s in sessions), "WRONG_WORK")
        require([s["provider"] for s in sessions] == ["CODEX", "DEEPSEEK_HARNESS" if args.dsh_session else "CODEX"],
                "WRONG_PROVIDERS")
        require([sources[s["source_id"]]["kind"] for s in sessions] == ["NATIVE", "NATIVE" if args.dsh_session else "WSL"],
                "WRONG_EXECUTION_DOMAINS")
        require(sessions[0]["scope_id"] != sessions[1]["scope_id"], "REQUIRES_DISTINCT_SCOPES")
        require(all(s["task_id"] for s in sessions), "MISSING_TASK_BINDING")

        if args.report.is_file():
            report = json.loads(args.report.read_text(encoding="utf-8"))
            require((report["work_id"], report["session_ids"], report["expected_artifact"], report["port"]) ==
                    (str(args.work), list(ids), str(args.expected_artifact), args.port), "REPORT_TARGET_CHANGED")
        else:
            require(all(s["state"] in {"READY", "DISCONNECTED"} for s in sessions), "SESSIONS_UNAVAILABLE")
            nonce = uuid4().hex
            report = {"work_id": str(args.work), "session_ids": ids, "expected_artifact": str(args.expected_artifact),
                      "port": args.port, "result": "PENDING", "commands": [], "run_ids": [None, None]}
            for index, session in enumerate(sessions):
                marker = f"ASG-PARALLEL-{index}-{nonce}"
                # No tools or file changes needed here: overlap and Work knowledge delivery are independently verifiable.
                instruction = (f"请校对本工作资料的{'字幕时长' if index == 0 else '混音时间点'}。"
                               f"按背景、规范、检查步骤、验收依据分四段，引用资料中的本轮校对码。"
                               f"在回答中包含 {marker}。只回复，无需使用工具。")
                report["commands"].append({"request_id": str(uuid4()), "expected_revision": session["revision"],
                                           "requirement_version": work["requirement_version"], "input": instruction,
                                           "context_refs": []})
        def persist():
            temporary = args.report.with_suffix(".tmp")
            temporary.write_text(json.dumps(report, indent=2), encoding="utf-8")
            temporary.replace(args.report)

        persist()  # Fix intent and retry ID on disk before either request can leave.
        def dispatch(index):
            return request(client, "POST", root + "/sessions/" + ids[index] + "/dispatch", json=report["commands"][index])

        try:
            failures = []
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = {i: pool.submit(dispatch, i) for i in range(2) if not report["run_ids"][i]}
                for i, future in futures.items():
                    try:
                        report["run_ids"][i] = future.result()["run_id"]
                    except (httpx.HTTPError, RuntimeError) as error:
                        failures.append(str(error))
                    persist()
            require(not failures, "DISPATCH_FAILED: " + ", ".join(failures))
            require(len(set(report["run_ids"])) == 2, "RUN_IDENTITIES_NOT_DISTINCT")
            observed = []
            checks = []
            deadline = time.monotonic() + 240
            for i, run_id in enumerate(report["run_ids"]):
                path = root + "/runs/" + run_id
                while True:
                    row = request(client, "GET", path)
                    if row["state"] == "COMPLETED":
                        break
                    require(row["state"] in {"QUEUED", "DISPATCHING", "RUNNING", "FINALIZING"},
                            f"REQUIRES_ATTENTION_{i}_{row['state']}")
                    require(time.monotonic() < deadline, "RUN_OBSERVATION_TIMEOUT")
                    time.sleep(.5)
                spans = row["input"].get("shared_context", {}).get("items", [])
                require(any(c["ref"]["kind"] == "artifact" and c["ref"]["ref_id"] == str(args.expected_artifact)
                            for c in spans), "EXPECTED_SHARED_ARTIFACT_MISSING")
                events, seq = [], 0
                while True:
                    batch = request(client, "GET", path + "/events", params={"after": seq, "limit": 100})
                    events.extend(batch["items"])
                    if not batch["has_more"]:
                        break
                    seq = events[-1]["seq"]
                marker = re.search(r"ASG-PARALLEL-[01]-[a-f0-9]{32}", report["commands"][i]["input"]).group()
                output = "".join(e["payload"].get("text", "") for e in events if e["type"] == "TEXT")
                require(marker in output, "OUTPUT_MARKER_MISSING")
                if args.expected_code:
                    require(args.expected_code not in report["commands"][i]["input"], "CODE_ALREADY_IN_INSTRUCTION")
                    require(args.expected_code in output, "CONTEXT_CODE_MISSING_FROM_OUTPUT")
                tool_count = sum(e["type"] == "TOOL" for e in events)
                if sessions[i]["provider"] == "DEEPSEEK_HARNESS":
                    require(tool_count == 0, "TEXT_REVIEW_EMITTED_TOOL_ACTIVITY")
                start, end = timestamps(events, sessions[i]["provider"])
                observed.append((start, end))
                checks.append({"provider": sessions[i]["provider"], "state": row["state"],
                               "shared_artifact_found": True, "marker_found": True,
                               "context_code_checked": bool(args.expected_code), "tool_events": tool_count})
            overlap = (min(end for _, end in observed) - max(start for start, _ in observed)).total_seconds()
            report["overlap_seconds"] = overlap
            require(overlap > 0, "PROVIDER_EXECUTIONS_DID_NOT_OVERLAP")
            report.update(result="PASS", checks=checks, provider_windows=[[t.isoformat() for t in pair] for pair in observed])
            report.pop("reason", None)
        except (httpx.HTTPError, RuntimeError) as error:
            report.update(result="UNVERIFIED", reason=str(error))
            raise
        finally:
            persist()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", required=True, type=int)
    p.add_argument("--work", required=True, type=UUID)
    p.add_argument("--windows-session", required=True, type=UUID)
    second = p.add_mutually_exclusive_group(required=True)
    second.add_argument("--dsh-session", type=UUID)
    second.add_argument("--wsl-session", type=UUID)
    p.add_argument("--expected-artifact", required=True, type=UUID, help="Relevant same-Work artifact expected in both automatic contexts")
    p.add_argument("--expected-code", help="Optional fixture code present only in the artifact; require both models to quote it")
    p.add_argument("--report", required=True, type=Path, help="Unique local receipt file; reuse after ambiguous transport failure")
    p.add_argument("--run-live", required=True, action="store_true", help="Explicitly send two real model turns")
    exercise(p.parse_args())
