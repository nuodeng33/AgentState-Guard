"""End-to-end team evidence checks. Only the provider is synthetic."""

import hashlib
from uuid import uuid4

import pytest

from agentguard.execution.file_preview import static_document
from agentguard.execution.handoff import extract
from agentguard.execution.team_files import suggest_files, valid_path
from agentguard.work.service import WorkError
from tests.test_autonomous_team import (
    assignment,
    authorize,
    control,
    member,
    respond,
    status,
    step,
)
from tests.test_execution_core import wait_for

pytest_plugins = ("tests.test_autonomous_team",)


def team_done(team):
    return wait_for(
        lambda: status(team), lambda t: t["state"] in {"HELD", "COMPLETED"}, timeout=16
    )


def plan(team, number=1):
    task = step(team, "PLAN", number)
    respond(team, task, {"assignments": [assignment("A2")]})
    return step(team, "EXECUTE", number)


def approve(team, number=1):
    review = step(team, "REVIEW", number)
    respond(
        team,
        review,
        {
            "decision": "PASS",
            "title": "Handoff",
            "result": "Ready for use.",
            "feedback": "OK",
        },
    )


def new_members(team):
    return [member(team, label) for label in ("lead", "editor")]


def test_suggestions_are_conservative_and_explicit_files_are_relative():
    assert suggest_files(
        "Supply a checklist", "A file named checklist.md must exist."
    ) == [{"path": "checklist.md"}]
    assert suggest_files(
        "请读取 source.csv，生成 out/index.html 和 out/summary.md。",
        "交付 out/index.html",
    ) == [{"path": "out/index.html"}, {"path": "out/summary.md"}]
    assert suggest_files("保存为 \x60成品 表格.csv\x60", "") == [
        {"path": "成品 表格.csv"}
    ]
    assert suggest_files("生成说明.md和清单.md，交付 report.txt 以及笔记.md", "") == [
        {"path": p} for p in ("说明.md", "清单.md", "report.txt", "笔记.md")
    ]
    assert suggest_files("读取材料.csv，写入子目录/订单 1 的预览", "") == []
    assert (
        suggest_files(
            "Read report.csv for context. Do not save changes.txt.",
            "无需创建 extra.json",
        )
        == []
    )
    for path in (
        "",
        ".",
        "docs/..",
        "a//b",
        "../report.md",
        "C:/report.md",
        "/var/x",
        "./a.md",
        "report.md:more",
        "a?b.txt",
        "NUL.txt",
        "AUX",
        "sub\\private.md",
        "a\x00b",
        "a. ",
        "A/B./C",
    ):
        assert not valid_path(path), path
    assert valid_path("docs/示例 1.md")


def test_approval_does_not_waive_a_missing_delivery_and_round_two_can_fix_it(team):
    lead, writer = new_members(team)
    authorize(
        team,
        [lead, writer],
        goal="Supply a short project checklist as a file",
        criteria="A file named checklist.md must exist in the editor's working directory.",
    )
    first = plan(team)
    assert "checklist.md" in team.owner["prompts"][-1]
    respond(team, first, "Draft supplied")
    approve(team)
    second = step(team, "PLAN", 2)
    pending = status(team)
    assert not pending["result"] and pending["verification"]["state"] == "FAILED"
    assert pending["verification"]["checks"][0]["reason_code"] == "TEAM_FILE_MISSING"
    assert "TEAM_FILE_MISSING" in team.owner["prompts"][-1]
    with team.runtime.service() as svc:
        assert not svc.work.get(team.work)["artifacts"]
    respond(team, second, {"assignments": [assignment("A2", "repair")]})
    correction = step(team, "EXECUTE", 2)
    delivered = team.providers[writer].directory / "checklist.md"
    delivered.write_text("Checklist\n- [x] reviewed", encoding="utf-8")
    expected = delivered.read_bytes()
    respond(team, correction, "FILE: checklist.md\nCHECK: Read the file back.")
    approve(team, 2)
    saved = team_done(team)
    assert saved["state"] == "COMPLETED" and saved["runs_used"] == 6
    check = saved["verification"]["checks"][0]
    assert check["state"] == "PASSED" and check["bytes"] == len(expected)
    assert check["session_id"] == writer and check["run_id"] == correction["run_id"]
    assert check["sha256"] == hashlib.sha256(expected).hexdigest()
    delivered.write_text("Later edit", encoding="utf-8")
    route = team.endpoint + "/" + saved["id"] + "/file"
    query = {k: check[k] for k in ("path", "version_id", "run_id")}
    response = team.client.get(route, params=query)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert (
        response.json()["text"] == expected.decode() and response.json()["html"] is None
    )
    for key, invalid in [
        ("path", "output.txt"),
        ("path", "../checklist.md"),
        ("run_id", first["run_id"]),
        ("version_id", "other"),
    ]:
        assert team.client.get(route, params={**query, key: invalid}).status_code == 404
    assert (
        team.client.get(
            route.replace(team.work, str(uuid4())), params=query
        ).status_code
        == 404
    )


def test_bad_checks_stop_at_limit_without_publishing_even_on_pass(team):
    lead, writer = new_members(team)
    (team.setup["workspace"].parent / "editor" / "same.md").write_text("Already here")
    authorize(
        team,
        [lead, writer],
        files=[
            {"path": "same.md"},
            {"path": "empty.md"},
            {"path": "result.txt", "session_id": writer, "contains": "42 seconds"},
            {"path": "absent.txt"},
        ],
        max_rounds=1,
    )
    task = plan(team)
    folder = team.providers[writer].directory
    (folder / "empty.md").write_text(" ")
    (folder / "result.txt").write_text("33 seconds")
    respond(team, task, "Done.")
    approve(team)
    held = team_done(team)
    assert held["reason_code"] == "TEAM_ROUND_LIMIT" and not held["result"]
    assert [v["reason_code"] for v in held["verification"]["checks"]] == [
        "TEAM_FILE_UNCHANGED",
        "TEAM_FILE_EMPTY",
        "TEAM_FILE_CONTENT_MISMATCH",
        "TEAM_FILE_MISSING",
    ]
    assert held["can_resume"]
    control(team, "stop")


def test_file_selection_preflight_is_side_effect_free_and_invalid_requests_never_wake(
    team,
):
    lead, writer = new_members(team)
    with team.runtime.service() as svc:
        revision = svc.work.get(team.work)["revision"]
    preview = team.client.post(
        team.root + "/team-files-preview",
        json={"goal": "交付 notice.txt", "criteria": "保存为 distance.txt"},
    )
    assert preview.status_code == 200 and preview.json() == {
        "files": [{"path": "notice.txt"}, {"path": "distance.txt"}]
    }
    for files, reason in [
        ([{"path": "../out.md"}], "TEAM_FILE_PATH_INVALID"),
        (
            [{"path": "report.md", "session_id": str(uuid4())}],
            "TEAM_RECIPIENT_NOT_SELECTED",
        ),
        ([{"path": "out.md"}, {"path": "OUT.md"}], "TEAM_FILE_DUPLICATE"),
    ]:
        cmd = {
            "request_id": str(uuid4()),
            "expected_revision": revision,
            "requirement_version": 1,
            "goal": "Goal",
            "criteria": "Check",
            "session_ids": [lead, writer],
            "files": files,
            "consent": True,
        }
        response = team.client.post(team.endpoint, json=cmd)
        assert response.status_code == 422 and response.json()["reason_code"] == reason
    assert status(team) is None and not team.providers


def test_failure_in_middle_is_mandatory_even_when_text_is_cut_for_review(team):
    lead, writer = new_members(team)
    authorize(team, [lead, writer], max_rounds=1)
    job = plan(team)
    failure = "REQUIRED-CHECK-092 FAILED. Delivery incomplete."
    output = (
        "BEGIN-REPORT\n"
        + "First part.\n" * 630
        + failure
        + "\n"
        + "End part.\n" * 760
        + "END-REPORT"
    )
    respond(team, job, output)
    review = step(team, "REVIEW")
    prompt = team.owner["prompts"][-1]
    assert failure in prompt and "BEGIN-REPORT" in prompt and "END-REPORT" in prompt
    note = status(team)["steps"][1]["handoff"]
    assert note["unresolved"] == [failure] and note["truncated"]
    respond(
        team,
        review,
        {
            "decision": "PASS",
            "title": "Finished",
            "result": "All ready",
            "feedback": "OK",
        },
    )
    held = team_done(team)
    assert (
        held["state"] == "HELD" and failure in held["feedback"] and not held["result"]
    )
    control(team, "stop")


def test_worker_reports_are_structured_and_bounds_do_not_discard_failure():
    note = extract(
        "DECISION: keep A\nCHECK: 23 passed, 0 failed\nFILE: out.csv\nBLOCKED: Need input"
    )
    assert note["decisions"] == ["keep A"] and note["unresolved"] == ["Need input"]
    assert note["checks"] == ["23 passed, 0 failed"] and note["files"] == ["out.csv"]
    for item in (
        "测试通过，0 项失败。 No failed checks.",
        "检查：已核对，失败 0，0 项跳过。",
        "CHECK: 4 passed, 0 failed, 0 skipped, no errors",
        "BLOCKED: none",
        "阻塞：无阻塞项",
        "未解决：无未解决问题",
        "BLOCKED: no issues",
    ):
        assert not extract(item)["unresolved"]
    for item in (
        "CHECK: 2 errors",
        "CHECK: 4 succeeded, 1 failure",
        "检查：测试不通过",
        "CHECK: failed",
        "CHECK: npm test: failed",
        "检查：未执行",
        "CHECK: no checks were run",
        "CHECK: tests not executed",
    ):
        assert extract(item)["unresolved"] == [item]
    with pytest.raises(WorkError, match="TEAM_HANDOFF_INCOMPLETE"):
        extract("\n".join(f"BLOCKED: item {i}" for i in range(10)))
    value = "0" * 12011 + "REQUIRED-CHECK-092 FAILED." + "1" * 12000
    assert "FAILED" in extract(value)["unresolved"][0]


def test_resolution_must_be_for_an_observed_issue_and_supply_a_successful_recheck():
    key = "HABCD1234FFFF-1"
    proof = f"RESOLVED {key}: PASS - Opened the page, 2 controls passed, 0 failed"
    assert not extract(proof)["resolutions"]
    assert extract(proof, assigned={key})["resolutions"][0]["id"] == key
    for text in [
        "done now",
        "PASS - ok",
        "PASS - not tested again",
        "PASS - no checks were run",
        "PASS - All done except tests not executed",
        "PASS - 3 tests failed",
        "通过：仍然无法确认页面内容",
        "PASS - 2 errors",
    ]:
        assert not extract(f"RESOLVED {key}: {text}", assigned={key})["resolutions"]


def test_quoting_a_prior_blocker_is_not_a_new_failure_or_a_resolution():
    prior = (
        "末尾有独立一行“BLOCKED: 时长仍需复验”，符合要求。\n"
        "CHECK: 逐项核对信息。独立 BLOCKED 行存在。\n"
        "初校（BLOCKED）与复验（RESOLVED）分轮记录完整。\n"
        "初校（独立一行 \x60BLOCKED: 待复验\x60）与复验的记录齐全。\n"
        'The prior "BLOCKED: recheck duration" line was recorded.\n'
        "CHECK: The FAILED marker is present in the original report."
    )
    note = extract(prior, assigned={"HABCDEF123456-1"})
    assert note["summary"] == prior
    assert not note["unresolved"] and not note["resolutions"]
    for current in (
        "BLOCKED: 未核对票面时长",
        "CHECK: FAILED line 7",
        "The test is BLOCKED.",
        "原文“BLOCKED: 旧问题”已复核，但构建失败。",
        "CHECK: The prior 'BLOCKED' line was recorded, 2 tests failed",
        "检查：初校（BLOCKED）已记录，验证未通过。",
        "\x60BLOCKED: still open\x60",
    ):
        assert extract(current)["unresolved"], current


def test_a_history_quote_keeps_the_original_issue_open_until_explicit_recheck(team):
    lead, writer = new_members(team)
    authorize(
        team,
        [lead, writer],
        goal="分轮核对班次，第二轮复验时长",
        max_rounds=2,
        max_runs=6,
    )
    first = step(team, "PLAN")
    assert "本次只安排第 1 轮" in team.owner["prompts"][-1]
    respond(team, first, {"assignments": [assignment("A2")]})
    respond(team, step(team, "EXECUTE"), "BLOCKED: 时长仍需复验")
    approve(team)
    second = step(team, "PLAN", 2)
    assert "本次只安排第 2 轮" in team.owner["prompts"][-1]
    (issue,) = status(team)["open_issues"]
    respond(team, second, {"assignments": [assignment("A2", "validate")]})
    task = step(team, "EXECUTE", 2)
    respond(
        team,
        task,
        "初校（BLOCKED）与复核记录均已保存。\n"
        f"RESOLVED {issue['id']}: PASS - 核对跨日时刻，8 + 9 = 17 分钟。",
    )
    approve(team, 2)
    result = team_done(team)
    assert result["state"] == "COMPLETED" and result["runs_used"] == 6
    assert result["open_issues"] == [] and result["result"]


def test_old_blocker_survives_a_silent_round_until_a_worker_records_a_recheck(team):
    lead, writer = new_members(team)
    authorize(team, [lead, writer], max_rounds=3)
    respond(team, plan(team), "BLOCKED: Required accessibility test incomplete")
    approve(team)
    second = plan(team, 2)
    issues = status(team)["open_issues"]
    assert len(issues) == 1
    issue = issues[0]["id"]
    assert issue in team.owner["prompts"][-1]
    respond(team, second, "Fixed it.")
    approve(team, 2)
    third = plan(team, 3)
    assert not status(team)["result"] and status(team)["open_issues"] == issues
    assert issue in team.owner["prompts"][-1]
    respond(
        team,
        third,
        f"RESOLVED {issue}: PASS - Retested keyboard access to all three controls, 3 passed",
    )
    approve(team, 3)
    done = team_done(team)
    assert done["state"] == "COMPLETED" and done["open_issues"] == []
    assert done["steps"][1]["handoff"]["unresolved"] == [issues[0]["problem"]]
    assert done["steps"][-2]["handoff"]["resolutions"][0]["id"] == issue


def test_paused_queue_preserves_unsent_receipt_and_frees_the_channel(team, monkeypatch):
    lead, writer = new_members(team)
    dispatch = team.runtime._dispatch
    monkeypatch.setattr(team.runtime, "_dispatch", lambda *args: None)
    authorize(team, [lead, writer], max_runs=3)
    queued = wait_for(
        lambda: status(team)["steps"][0], lambda s: s["run_state"] == "QUEUED"
    )
    control(team, "pause")
    monkeypatch.setattr(team.runtime, "_dispatch", dispatch)
    wait_for(lambda: team.providers[lead].alive, lambda alive: not alive, timeout=10)
    with team.runtime.service() as svc:
        before = svc.one("work_runs", queued["run_id"])
        assert (
            before["dispatch_state"] == "NOT_SENT"
            and before["reason_code"] == "RUN_NOT_DISPATCHED"
        )
        assert before["state"] == "INTERRUPTED"
        assert not svc.conn.execute(
            "SELECT 1 FROM work_run_events WHERE run_id=? AND type='DISPATCH_INTENT'",
            (queued["run_id"],),
        ).fetchone()
    assert status(team)["runs_used"] == 0 and team.owner["sends"] == 0
    control(team, "resume")
    task = plan(team)
    assert queued["run_id"] != status(team)["steps"][0]["run_id"]
    respond(team, task, "Done.")
    approve(team)
    assert team_done(team)["state"] == "COMPLETED" and team.owner["sends"] == 3


def test_legacy_team_uses_the_full_record_before_reviewing_an_excerpt(
    team, monkeypatch
):
    from agentguard.storage.team_schema import TEAM_CHECKS_DOWN_SQL, TEAM_CHECKS_SQL

    lead, writer = new_members(team)
    authorize(team, [lead, writer], max_rounds=1)
    task = plan(team)
    old_advance = team.runtime._advance_stage

    def earlier_only(work_id, plan_id, task_id):
        if task_id == task["task_id"]:
            old_advance(work_id, plan_id, task_id)

    monkeypatch.setattr(team.runtime, "_advance_stage", earlier_only)
    failure = "Required keyboard verification FAILED."
    respond(
        team,
        task,
        ("Initial.\n" * 875) + "BLOCKED: " + failure + "\n" + ("Appendix.\n" * 857),
    )
    wait_for(lambda: status(team), lambda s: s["phase"] == "REVIEWING", timeout=12)
    control(team, "pause")
    with team.runtime.journal() as svc:
        assert (
            failure
            not in svc.conn.execute(
                "SELECT summary FROM work_team_nodes WHERE task_id=?",
                (task["task_id"],),
            ).fetchone()[0]
        )
        # Recreate a v24 database's lack of saved handoffs and apply the real v25 backfill.
        svc.conn.executescript(
            "BEGIN IMMEDIATE;" + TEAM_CHECKS_DOWN_SQL + TEAM_CHECKS_SQL + "COMMIT;"
        )
    assert status(team)["open_issues"][0]["problem"] == failure
    monkeypatch.setattr(team.runtime, "_advance_stage", old_advance)
    control(team, "resume")
    step(team, "REVIEW")
    assert failure in team.owner["prompts"][-1]
    approve(team)
    held = team_done(team)
    assert held["state"] == "HELD" and held["result"] is None


def test_no_charge_for_a_plan_repair_when_a_complete_round_cannot_fit(team):
    lead, writer = new_members(team)
    authorize(team, [lead, writer], max_runs=3)
    respond(team, step(team, "PLAN"), "invalid proposal")
    held = team_done(team)
    assert held["reason_code"] == "TEAM_RUN_LIMIT" and not held["can_resume"]
    assert (
        team.owner["sends"] == held["runs_used"] == 1 and writer not in team.providers
    )


def test_blank_unicode_file_is_not_a_delivery(team):
    lead, writer = new_members(team)
    authorize(team, [lead, writer], max_rounds=1, files=[{"path": "blank.txt"}])
    task = plan(team)
    (team.providers[writer].directory / "blank.txt").write_text(
        "\ufeff\u3000\t\n", encoding="utf-8"
    )
    respond(team, task, "File prepared")
    approve(team)
    done = team_done(team)
    assert done["verification"]["checks"][0]["reason_code"] == "TEAM_FILE_EMPTY"
    assert done["state"] == "HELD" and not done["result"]


def test_failed_sibling_never_carries_forward_a_stale_successful_file_check(team):
    lead, writer, other = [member(team, name) for name in ("lead", "writer", "other")]
    authorize(
        team,
        [lead, writer, other],
        files=[{"path": "book.md", "session_id": writer, "contains": "Title"}],
    )
    task = plan(team)
    page = team.providers[writer].directory / "book.md"
    page.write_text("Title")
    respond(team, task, "Written")
    review = step(team, "REVIEW")
    assert status(team)["verification"]["state"] == "PASSED"
    respond(
        team, review, {"decision": "REVISE", "feedback": "Check page numbers again"}
    )
    respond(
        team,
        step(team, "PLAN", 2),
        {"assignments": [assignment("A2", "edit"), assignment("A3", "report")]},
    )
    job = step(team, "EXECUTE", 2, writer)
    step(team, "EXECUTE", 2, other)
    page.write_text("All pages")
    respond(team, job, "Changed")
    team.providers[other].finish("failed")
    result = team_done(team)
    assert result["state"] == "HELD" and not result["result"]
    assert (
        result["verification"]["checks"][0]["reason_code"]
        == "TEAM_FILE_CONTENT_MISMATCH"
    )


def test_plan_never_spends_the_last_review_on_an_excess_assignment(team):
    lead, writer = new_members(team)
    authorize(team, [lead, writer], max_runs=3)
    respond(
        team,
        step(team, "PLAN"),
        {"assignments": [assignment("A2", "a"), assignment("A2", "b")]},
    )
    held = team_done(team)
    assert held["reason_code"] == "TEAM_RUN_LIMIT" and len(held["steps"]) == 1
    assert held["runs_used"] == 1 and writer not in team.providers
    assert "2 次执行" in held["feedback"]


def test_oversized_plan_can_be_compacted_once_when_budget_allows(team):
    lead, writer = new_members(team)
    authorize(team, [lead, writer], max_runs=4)
    respond(
        team,
        step(team, "PLAN"),
        {"assignments": [assignment("A2", key) for key in ("a", "b", "c")]},
    )
    task = plan(team)
    assert "within 1 worker" in team.owner["prompts"][-2]
    respond(team, task, "All delivered")
    approve(team)
    done = team_done(team)
    assert done["state"] == "COMPLETED" and done["runs_used"] == 4


def test_connection_pressure_yields_one_idle_slot_per_waiter_only(team, monkeypatch):
    lead, a, b = [member(team, name) for name in ("lead", "one", "two")]
    authorize(team, [lead, a, b], max_parallel=2)
    respond(
        team,
        step(team, "PLAN"),
        {"assignments": [assignment("A2", "first"), assignment("A3", "second")]},
    )
    jobs = [step(team, "EXECUTE", session=sid) for sid in (a, b)]
    advance = team.runtime._advance_stage
    # Other work may need connections in the gap before the review starts.
    monkeypatch.setattr(team.runtime, "_advance_stage", lambda *args: None)
    for job in jobs:
        respond(team, job, "Finished.")

    def idle():
        with team.runtime.lock:
            return sum(not ch["run_id"] for ch in team.runtime.channels.values())

    wait_for(idle, lambda n: n == 3, timeout=10)
    team.runtime._check_channels(demand=2)
    assert idle() == 1
    assert sum(v.alive for v in team.providers.values()) == 1
    monkeypatch.setattr(team.runtime, "_advance_stage", advance)
    approve(team)
    assert team_done(team)["state"] == "COMPLETED"
    assert team.owner["sends"] == 4


def test_one_available_connection_can_serve_a_team_in_order_without_replaying(team):
    team.runtime.channel_limit = 1
    lead, writer = new_members(team)
    authorize(team, [lead, writer])
    first = step(team, "PLAN")
    old = team.providers[lead]
    respond(team, first, {"assignments": [assignment("A2")]})
    job = step(team, "EXECUTE")
    assert not old.alive and team.providers[writer].alive
    assert set(team.runtime.channels) == {writer}
    respond(team, job, "Proof attached.")
    approve(team)
    complete = team_done(team)
    assert complete["state"] == "COMPLETED"
    assert team.owner["sends"] == 3 and team.providers[lead] is not old
    assert team.providers[lead].native_id == old.native_id
    assert not team.providers[writer].alive


def test_pausing_after_wake_before_dispatch_releases_the_slot_and_resumes_once(
    team, monkeypatch
):
    from agentguard.execution.service import ExecutionService

    original = ExecutionService.start_run

    def delayed(*args, **kwargs):
        raise WorkError("EXECUTION_WRITER_BUSY")

    monkeypatch.setattr(ExecutionService, "start_run", delayed)
    lead, writer = new_members(team)
    authorize(team, [lead, writer])

    def ready():
        with team.runtime.service() as svc:
            return svc.session(team.work, lead)["state"]

    wait_for(ready, lambda value: value == "READY", timeout=10)
    old = team.providers[lead]
    assert status(team)["steps"][0]["state"] == "STARTING"
    control(team, "pause")
    wait_for(lambda: old.alive, lambda alive: not alive, timeout=8)
    assert status(team)["steps"][0]["state"] == "WAITING"
    assert team.owner["sends"] == 0
    monkeypatch.setattr(ExecutionService, "start_run", original)
    control(team, "resume")
    task = plan(team)
    respond(team, task, "Completed once.")
    approve(team)
    assert team_done(team)["state"] == "COMPLETED"
    assert team.owner["sends"] == 3 and team.providers[lead].native_id == old.native_id


def test_paused_plan_yields_idle_channels_but_keeps_active_and_manual_sessions(team):
    manual = team.session(new_scope=True)
    lead, writer = new_members(team)
    authorize(team, [lead, writer])
    task = plan(team)
    old = team.providers[lead]
    control(team, "pause")
    wait_for(lambda: old.alive, lambda alive: not alive, timeout=8)
    assert team.providers[manual].alive and team.providers[writer].alive
    with team.runtime.service() as service:
        assert (
            service.session(team.work, lead)["dispatch_readiness"]["state"]
            == "CAN_START"
        )
        assert service.reserved_team(lead)
    respond(team, task, "Done.")
    wait_for(lambda: team.providers[writer].alive, lambda alive: not alive, timeout=9)
    paused = status(team)
    assert paused["steps"][-1]["run_id"] == task["run_id"]
    assert paused["steps"][-1]["run_state"] == "COMPLETED"
    assert paused["state"] == "PAUSED" and team.owner["sends"] == 2
    control(team, "resume")
    approve(team)
    assert team_done(team)["state"] == "COMPLETED"
    assert team.providers[manual].alive and team.owner["sends"] == 3


def test_max_parallel_and_overall_run_reservations_apply_before_wake(team):
    lead, a, b = [member(team, name) for name in ("lead", "one", "two")]
    authorize(team, [lead, a, b], max_parallel=1, max_runs=4)
    respond(
        team,
        step(team, "PLAN"),
        {"assignments": [assignment("A2", "one"), assignment("A3", "two")]},
    )
    worker = step(team, "EXECUTE")
    other = b if worker["session_id"] == a else a
    with team.runtime.service() as svc:
        before = status(team)
        next_task = next(s for s in before["steps"] if s["session_id"] == other)
        svc.advance_stage(team.work, before["id"], next_task["task_id"])
        assert svc.session(team.work, other)["state"] == "DISCONNECTED"
    assert other not in team.providers and before["max_parallel"] == 1
    respond(team, worker, "First")
    respond(team, step(team, "EXECUTE", session=other), "Second")
    respond(
        team,
        step(team, "REVIEW"),
        {"decision": "REVISE", "feedback": "Check another date"},
    )
    held = team_done(team)
    assert held["reason_code"] == "TEAM_RUN_LIMIT" and not held["can_resume"]
    assert team.owner["sends"] == held["runs_used"] == held["max_runs"] == 4
    assert not held["result"] and held["steps"][-1]["kind"] == "REVIEW"
    control(team, "stop")


def test_static_preview_renders_the_recorded_page_without_external_navigation(team):
    lead, writer = new_members(team)
    authorize(
        team,
        [lead, writer],
        files=[{"path": "demo.html", "session_id": writer, "contains": "Example"}],
    )
    task = plan(team)
    html = (
        '<article><h1>Example</h1><a href="https://example.com">Link</a></article>'
        "<style>body{color:navy}</style><script>document.write(123)</script>"
        '<img src="https://example.com/program.png"><iframe src="x"></iframe>'
        '<meta http-equiv="refresh" content="0;url=x"><input autofocus>'
    )
    (team.providers[writer].directory / "demo.html").write_text(html)
    respond(team, task, "Page saved")
    approve(team)
    done = team_done(team)
    check = done["verification"]["checks"][0]
    assert done["state"] == "COMPLETED" and done["verification"]["state"] == "PASSED"
    route = team.endpoint + "/" + done["id"] + "/file"
    query = {k: check[k] for k in ("path", "version_id", "run_id")}
    body = team.client.get(route, params=query).json()
    assert body["text"] == html
    assert "<h1>Example</h1>" in body["html"] and "body{color:navy}" in body["html"]
    assert all(
        value not in body["html"]
        for value in [
            "document.write",
            "https://",
            "<script",
            "<iframe",
            "<img",
            "refresh",
            "<input",
        ]
    )
    assert "default-src 'none'" in body["html"]


def test_static_styles_are_scoped_without_preserving_external_or_active_resources():
    page = static_document(
        '<article style="color:navy"><b style="height:40px">Report</b></article>'
        '<span style="background:url(https://example.org)">Contact</span>'
        '<i style="color:red}body{color:blue">Text</i>'
        '<style>@import "https://example.org/font";</style>'
        "<style>p{padding:8px}</style>"
    )
    assert 'style="' not in page
    assert '[data-asg-rule="0"]{color:navy}' in page
    assert '[data-asg-rule="1"]{height:40px}' in page
    assert "p{padding:8px}" in page
    assert all(raw not in page for raw in ("example.org", "@import", "color:blue"))
