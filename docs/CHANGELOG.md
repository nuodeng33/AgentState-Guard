# Changelog

## 2026-12-27 — Guide DSH during a task and opt in to Kimi text review

- Guide an active, verified Windows DSH session at its next step. Check the receipt and the later inbox claim separately. Keep superseded planning and review drafts out of assignments and delivery.
- Run a single Kimi Code reviewer in a verified Linux or connected WSL sandbox. Confirm the model and endpoint before creation. Guidance uses the active prompt only. File tools, automatic dispatch and resumption are disabled.
- When reopening a saved agent immediately after startup, briefly wait for the first environment observation before validating the original grant. No launch request is replayed.
- Preserve Codex turn guidance. A stale target, ambiguous reply or malformed message never starts a replacement prompt. The work timeline links directly to the original draft.
- No database migration. [Setup and limits](AGENT_GUIDANCE_20261227.md) · [Acceptance](verification/AGENT_GUIDANCE_20261227.json)

## 2026-12-27 — Guide an active turn and roll back a run

- Send a text update to the current Codex turn with a pinned session, turn and run revision. Follow the instruction and its receipt in the team timeline. An uncertain response blocks further sends. Checking a receipt never repeats the instruction.
- Active timelines refresh about once per second while visible. Opening a timeline or run retries a transient read once. A lost workspace layout response can be retried under the same request ID.
- Review exact before/after versions from run details. Select files, preview their differences and confirm a rollback. Edited files retain current permissions by default. Later changes to the selection block the operation. The recovery history supports a second preview to undo a successful rollback.
- Keep new credential-like files out of captured content and recheck older records at read and restore time. Historical bytes are not purged by this update. Legacy checkpoint actions now reflect the requirement to preview changes before writing.
- No database migration. [Usage and limits](WORK_TIMELINE_20261227.md) · [Windows acceptance](verification/WORK_GUIDANCE_20261227.json)

## 2026-12-27 — Run details and team communication history

- Open a stage to review public updates, plan changes, tool activity and receipts. The work card now links to a timeline with member and transfer filters.
- Follow an assignment or handoff to its original message and receiving run. A dependency alone does not count as a transfer. A dispatch receipt confirms acceptance by the runtime.
- Codex messages use public phase annotations. DSH output uses its message boundaries when available. Automatic handoffs and default output saves exclude identified progress. Incomplete output requires explicit review.
- The desktop server serves public files under `/assets` and uses a fixed index for Work routes. Tool checks and pairing conflicts return stable error messages without local exception details.
- Verified parallel work under a DSH lead and a serial Codex → DSH handoff under a Codex lead on Windows. [Usage and verification](WORK_TIMELINE_20261227.md)

## 2026-12-27 — Private application sessions and Codex conversations

- [Windows x64 build f3ff8a7](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51995488279/artifacts/17930857780) · [Desktop Windows](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51995488279) · [Core CI](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51995488035) · [Verification report](verification/WORK_PRIVATE_DESKTOP_20261227.json)
- The launch check keeps the registered executable as its reference when process inventory has no separate interpreter path. A conflicting executable or a changed file identity still blocks dispatch. Completed cards, team records and private app previews use the same conversation suffix.

- A local Codex member can open a private Windows 10 Notepad or a separate headless Chrome instance on demand. Work cards show the assigned application, current action and a temporary view. Ending the desktop revokes access for that run.
- The editor reads a captured text file. Core can save one authorized new file, then checks the captured result against the editor readback. The browser can use controls in one authorized offline HTML page.
- Launch and dispatch now recheck the selected provider, installation, store, workspace and session. Codex continuation checks the last provider turn. The Work view distinguishes members with the same name.
- New local Codex threads carry a Work label and their native ID suffix. Archiving in Codex is an explicit action, separate from a local archive. Restoring the thread leaves the ASG session archived.
- [Usage, limits and verification](WORK_PRIVATE_DESKTOP_20261227.md)

## 2026-12-27 — Background execution and delivery checks

- [Windows x64 build c03990e](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51977798924/artifacts/17924122757) · [Windows build and installation checks](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51977798924) · [Core CI](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51977798978)

- The Work inbox groups decisions, active runs and results awaiting acceptance. Each row opens the corresponding run, team, or submitted version.
- Windows can keep its owned Core running in the tray and retry a failed Core three times. A second launch opens the same window. Quitting explicitly stops the owned processes. A listener from another process is never adopted.
- The packaged Core also starts independently with no console or inherited log handles. Supplied log streams and CLI exit codes are preserved.
- Team authorization now includes a total run budget, a concurrency limit and an editable list of expected files. Core checks each recorded version against the assigned workspace, the baseline and any required text. A missing or stale file prevents publication.
- Inspect a verified text file or switch between desktop and phone layouts for a static HTML snapshot. Scripts and external resources are disabled. See [screenshots and limits](WORK_TEAMS.md).
- Outstanding issues follow the team into later rounds. A specific recheck can close a reported issue. A run with unknown outcome now supports inspection and explicit handoff without a second send.
- SQLite migration 25 preserves v24 authorizations. Existing teams keep their round cap and acquire no new file requirements.
- With six teams and eight available connections, yielding idle sessions in batches reduced median elapsed time from 37.69 s to 18.89 s in a controlled Windows test. The test used simulated provider responses. [Method and limitations](WORK_AUTONOMY_PLAN_20261226.md)
- Fixed an issue where quoting an earlier blocker in a successful review could reopen the issue and waste the remaining run budget. An installed DSH and Codex team then completed the same task in two rounds with one authorization. [Installed build evidence](verification/WORK_BACKGROUND_20261227.json)

## 2026-12-26 — Autonomous Work teams

- [Windows x64 build 05e740a](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51914871548/artifacts/17900175072) · [Installed package and live team checks](verification/WORK_TEAMS_20261226.json) · [Measured execution timeline](verification/work-team-timing.png)
- Select 2–8 Work sessions and an optional lead before launch. Deferred members start on assignment. Independent Codex sessions can work alongside Windows DeepSeek Harness in its text-only profile.
- One goal produces a visible plan, execution cards and a review. Core checks the roster and dependencies, joins parallel branches, preserves previous rounds and saves a versioned result on a pass. A review can request changes within a 1–8 round budget.
- Completed steps retain their input, run and file version. An interrupted send with an unknown outcome is held for reconciliation. A confirmed failure with no recorded file change can return to the lead for reassignment.
- Migration 24 adds team state and a bounded local vector index. Revoking sharing clears the Work index. Finishing or stopping a team releases its private handoff vectors. Pending checkpoints survive ordinary journal collection.
- See the [team walkthrough and design references](WORK_TEAMS.md) and [managed session API](MANAGED_SESSION_BACKEND.md).

## 2026-11-29 — Work dispatch and reviewed delivery

- Windows x64 build `d434534` passed all seven desktop CI jobs. The installed app was exercised with the local Codex and DSH accounts, and an isolated v10 profile copy reopened on schema v23. [MSI download](https://github.com/nuodeng33/AgentState-Guard/actions/runs/46265421809/artifacts/15312865003) · [Verification record](verification/WORK_AGENT_NATIVE_20261129.json)
- Work opens on a graph of stage cards. Each stage retains its predecessor links, assignee, run records, and saved output versions. Questions and approvals open the specific run that needs attention.
- A user can authorize a staged plan with an exact session and instruction for every step. Core advances after the assigned run succeeds and its directory result is recorded. Parallel branches can join. With Work sharing enabled, the next agent receives bounded excerpts from its predecessors with their run and event references.
- Migrations 22 and 23 store stage completions and authorized assignments. A revoked plan stops unsent work. A changed requirement, task, permission, or uncertain run pauses automatic dispatch for review.
- The Work page now lets you choose recipients, bind a task or artifact version, prepare individual assignments, and confirm one or several dispatches. Each accepted row has its own run receipt.
- Dispatch can wake a previously authorized idle participant in the background, including its pinned WSL distribution. Identity checks and the original session's permissions still apply. Repeating the same dispatch returns the original receipt.
- The verified Windows DeepSeek Harness build can join a Work as a text reviewer using its native account. A dedicated ACP profile exposes no model tools and keeps ASG review sessions in their own store.
- Work-scoped sharing retrieves versioned references locally and freezes the excerpts and observed progress sent with a run. The Windows desktop build includes the quantized model, tokenizer and CPU runtime. A packaged smoke check exercises retrieval through the authenticated Work API.
- Returning an output to an existing artifact creates its next immutable version with the new run's provenance. Owner acceptance checks the latest review for the same submission and the current requirement, and retains the ID of the approving review.
- Schema 21 adds Work-scoped consent and review linkage. Existing decisions and old command receipts remain readable. Upgrade and live acceptance use separate database copies.

## 2026-10-15 — v0.9.0.dev0 source preview

This entry brings the accumulated September workspace/core work and October fixes
into the repository. It does not announce a package or installer release.

### Added

- Work, immutable requirement/result versions, tasks, dependencies, agent and
  directory associations, fixed submissions, reviews and owner acceptance.
- 2D relation space, aggregate workbench, focused reading, saved spatial views,
  and an optional 3D factual observation view.
- Automatic program/instance/session-store discovery with shared source identity,
  bounded session reading and explicit unavailable/partial/stale states.
- Continuous directory protection, version history, diffs, selective restore,
  compensation, retention accounting and restart reconciliation.
- Managed session/run/event records and native provider adapters; verified Windows
  Codex execution, resume, output, cancellation and delivery. Other environments
  remain gated by their actual verified capabilities.
- Work-level execution attention, exact-run navigation, explicit versioned
  context selection and confirmation when requirements change.

### Fixed

- Preserve buffered output when a managed connection is lost; uncertain runs do
  not automatically resend input or become successful.
- Use deferred read snapshots for Work projections so parallel card reads do not
  reserve SQLite's write lock. Existing command transactions remain immediate.
- Restore question visibility after closing/reopening its panel, preserve input
  drafts, and distinguish content-load error categories.
- Consolidate old restore write paths, harden blob integrity/retention and Windows
  workspace/build provenance handling.

### Development and limits

- Append schema migrations through version 19; retain existing Work/evidence IDs.
- Add source/cloud instructions and keep runtime databases, credentials, reports,
  validation bundles and model transcripts outside Git.
- Historical native/multi-environment results and remaining limitations are in
  [execution acceptance](MANAGED_SESSION_ACCEPTANCE_20260930.md),
  [protection acceptance](CORE_PROTECTION_ACCEPTANCE_20260929.md) and
  [discovery acceptance](DISCOVERY_ACCEPTANCE_20260930.md). Local reports referenced
  there are not included in this public source snapshot.
- Multi-Agent orchestration, unverified cross-environment execution, production
  installers and current CI status are not declared complete by this update.

### Source-sync verification (2026-10-15)

- Frontend: 199 tests passed; current TypeScript/product build and the portable
  feedback browser script passed (explicit fixture API, no model calls).
- The earlier 93-test Work/transaction/execution regression remains dated evidence
  in the acceptance notes. New source-sync spot checks: 32 passed, 1 platform skip.
- Correction: the initial full run and its **858 passed, 5 skipped, 1 failed**
  fail-fast rerun used `--basetemp` inside this Git checkout. Synthetic directories
  inherited the checkout's Git root, invalidating workspace-authority fixtures.
  The same authority/optimization tests pass outside the checkout; a fresh full
  run in system temp completed with **1304 passed, 12 skipped**. Production
  authority rules and assertions were not relaxed. Tests now reject a repository-
  local `--basetemp` before executing.
- GitHub Core CI separately failed during collection because direct HTTP tests
  import `httpx` but the dev extra declared only `httpx2`. Both test dependencies
  are now explicit. Core workflow concurrency supersedes older runs for the same
  branch without disabling checks or changing notification preferences.
- A brand-new dev virtual environment passed `pip check`, collected all **1316**
  tests, and passed **78** API/Work/execution tests, including the two modules
  previously blocked by the missing import. This is local Windows validation of
  a fresh dependency install; the Linux/Python CI matrix is verified separately.
- Cloud rerun results remain separate from the local full-suite result. No tests
  were disabled to make this snapshot appear green.
- The first post-dependency Linux run reached all tests and exposed a PATH
  inventory fixture without POSIX execute permission (1298 passed, 17 skipped,
  1 failed on Python 3.12). The fixture now sets executable mode explicitly;
  a POSIX negative test also verifies ordinary non-executable files stay excluded.
  Production discovery rules remain unchanged.
- Desktop Windows smoke logs showed successful API checks, MSI startup and
  cleanup followed by exit 1: the Actions PowerShell wrapper propagated a stale
  native cleanup exit code. Each smoke step now explicitly succeeds only after
  all assertions; exits are outside `finally`, so primary/cleanup failures remain
  failures. Real PowerShell cleanup-block regression and packaging checks:
  **14 passed**. Same-branch desktop runs now supersede stale runs; actual cloud
  sidecar/MSI validation remains separate from these isolated checks.

## 2026-07-23

- Initialized AgentState Guard v0.1.0
