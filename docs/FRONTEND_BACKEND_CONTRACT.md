# Frontend / Backend Contract

Status: frozen backend wiring contract for K3 presentation integration

Backend baseline: `48f37448c3a9af546368fef3bc52bdfc39bc7633` plus this closure

This document defines data and authority boundaries. It does not redesign the
K3 Desktop AppShell or Android Compose surfaces. K3 must preserve its existing
navigation, visual tokens, typography, spacing, state panels, localization, and
branding boundary.

The approved local Work extension adds a scoped 2D relation space → aggregate
workbench → optional focused reader, using the agreed spatial prototype rather
than replacing Guard navigation. Its current DTO, persistence and conflict contract
is [WORK_API.md](WORK_API.md). Existing Guard surfaces retain their tokens and
authority boundaries. Work/task membership and exact artifact requirement versions
may form relations; assignee labels and process observations do not prove Agent
execution or authorship. No new Work routes are exposed through Device Link.
Verified discovery identities may be explicitly linked to a Work and its tasks
through the versioned Work API. 2D and 3D use the same saved task IDs for Agent
edges; free-text assignee labels must not be matched to process names. The current
association projection reports `activity: UNKNOWN`, independently of process lifecycle.

## Transport and authority boundaries

- Core is the only product authority. It binds to `127.0.0.1:8787` and requires
  the process-local value from `GET /api/session` in `X-Session-Token` for every
  other `/api/*` request except health.
- Device Link is disabled by default. When explicitly enabled, it binds TLS 1.3
  to exactly one verified physical private-LAN IPv4 on port `8788`. It is not a
  proxy to Core.
- Every Core mutation target, execution domain, policy decision, checkpoint,
  action reference, and evidence relationship is server-owned.
- Device Link exposes bounded, sanitized projections and only two remote
  mutations: `APPROVE_ONCE` and `REJECT` for an existing Core supervision
  intent. It exposes no prepare/apply, checkpoint creation, test restore,
  restore, policy/baseline mutation, shell, file access, or generic Core route.
- AI is advisory. `POST /api/ai/analyze` accepts exactly `{}`; Core constructs
  sanitized context from its own projections. API keys are never part of DTOs,
  evidence, or Android state.
- `observed_at`, `updated_at`, and `analyzed_at` are displayable source times.
  The frontend must not invent stale thresholds or infer lifecycle transitions
  from elapsed time.

## Feature mapping

`—` means the feature is deliberately unavailable on that transport.

| Feature / K3 surface | Core endpoint and method | Device Link endpoint | Request DTO | Response DTO / principal fields | Authoritative and evidence source | States and common reason codes | Mutation / security notes |
|---|---|---|---|---|---|---|---|
| Home summary | Compose from the Core status, runtime, agents, supervision, changes, and recovery reads below | Compose from bounded status, environment, agents, supervision, changes, and recovery reads | none | Existing DTOs; preserve each child status independently | Core services and verified Evidence Ledger | `AVAILABLE`, `DEGRADED`, `EMPTY`, `UNKNOWN`, `UNREACHABLE`, `OFFLINE` where supplied | Never collapse degraded or unreachable data into healthy or empty |
| Environment status | `GET /api/status`, `GET /api/doctor`, `GET /api/v1/runtime`, `GET /api/v1/agents` | `GET /device/v1/environment`, `GET /device/v1/agents` | none | Runtime: `status`, `reason_code`, `observed_at`, `items[]`; agent: identity, role, lifecycle, confidence, domain, workspace, uncertainty, evidence refs | Discovery snapshots recorded in the existing Ledger | `R4_RUNTIME_AVAILABLE`, `R4_RUNTIME_DEGRADED`, `R4_AGENTS_AVAILABLE`, `R4_AGENT_DISCOVERY_UNREACHABLE`, `R4_WORKSPACE_BINDING_INCOMPLETE`, `R4_STATE_EMPTY` | Self runtime belongs only in runtime; do not synthesize it as an external agent |
| Discovery refresh | `POST /api/v1/discovery/refresh` | — | exactly `{}` | `product-discovery-1`: `status`, `reason_code`, `snapshot_id`, `observed_at`, `affected_views`, counts, `evidence_refs` | `ProductDiscoveryService` -> `record_discovery_snapshot` -> Ledger | `DISCOVERY_REFRESHED`, `DISCOVERY_REFRESH_UNAVAILABLE`, `DISCOVERY_REFRESH_REQUEST_INVALID` | After success refetch runtime, agents, supervision, recovery, and changes; no caller authority fields |
| Changes | `GET /api/v1/changes` | `GET /device/v1/changes` | none | `r4-p8-1`, view `changes`; bounded verified activities with event/time/result/change/checkpoint/session/domain/evidence summaries; workspace changes add `change_kind`, `attribution`, `coverage_before`, `coverage_after`, and opaque target/workspace refs | One verified Ledger chain plus deterministic comparison of the latest matching workspace checkpoint and the current server-owned scope | `R4_CHANGES_AVAILABLE`, `R4_STATE_EMPTY`, `R4_LEDGER_INVALID`, `R4_DATABASE_UNREACHABLE`; host workspace changes are `UNATTRIBUTED` absent stronger causal evidence | No raw payload or host path projection; observation of an agent and a change is not write attribution |
| Evidence detail | `GET /api/v1/evidence/{event_id}` | `GET /device/v1/evidence/{event_id}` | safe opaque event ID in path | `r4-product-evidence-1`: event metadata, chain ref, related refs, verification summary, bounded `sanitized_detail` | Exact event from verified Ledger chain | `AVAILABLE`, `DEGRADED`, `NOT_FOUND`; `EVIDENCE_EVENT_NOT_FOUND`, `EVIDENCE_EVENT_INVALID` | No arbitrary query and no raw private payload |
| Supervision | `GET /api/v1/supervision` | `GET /device/v1/supervision` | none | sessions with policy/status, approval/checkpoint requirements, opaque `action_ref`, timestamps, recent verified activities and evidence refs | `SupervisionService` plus verified Ledger events | existing session statuses; `R4_SUPERVISION_AVAILABLE`, `R4_STATE_EMPTY`, blocked/failed reason is explicit | UI presents backend status and never creates a second state machine |
| Approve once | `POST /api/v1/supervision/{session_id}/approve-once` | same suffix under `/device/v1` | exactly `{ "action_ref": "<64 lowercase hex>" }` | `r4-p8-action-1` / canonical service result | Existing `SupervisionService` and Ledger | canonical supervision reason codes; invalid request, stale/cross-session/replay, unavailable authority remain failures | One-shot, server-issued intent binding only; Android is allowed this mutation |
| Reject | `POST /api/v1/supervision/{session_id}/reject` | same suffix under `/device/v1` | exactly `{ "action_ref": "<64 lowercase hex>" }` | canonical supervision action result | Existing `SupervisionService` and Ledger | canonical rejection/action reason codes | One-shot; Android is allowed this mutation |
| Controlled change prepare | `POST /api/v1/supervision/changes` | — | exactly `{ "content": "<TOML>" }` | session ID, `action_ref`, decision, approval/checkpoint requirements, advisory, status, reason code | Existing controlled-change composition, policy, supervision, discovery, Ledger | canonical `CONTROLLED_CHANGE_*` codes | Server owns the sole target `config/agentguard.toml`; no caller path/domain/policy |
| Controlled change apply | `POST /api/v1/supervision/{session_id}/apply` | — | the exact original `{ "content": "<TOML>" }` | changed/verification/rollback/digests/checkpoint/evidence/status | Existing transaction, snapshot, supervision, and Ledger services | intent mismatch, stale, replay, approval, checkpoint, verification codes remain visible | Desktop only; refetch all product projections after success |
| Recovery summary and proof | `GET /api/v1/recovery` | `GET /device/v1/recovery` and alias `GET /device/v1/checkpoints` | none | checkpoint count/list/latest; manifest integrity; `scope_kind`, opaque `workspace_id`, four-category coverage counts/reasons/scan status; R1/R2/R3 facts; test/actual restore status; trusted baseline; capabilities; limitations; evidence refs | Existing `SnapshotStore`, `RecoveryCoverageService`, workspace manifest, restore evidence, verified Ledger | `R4_RECOVERY_AVAILABLE`, `R4_STATE_EMPTY`, `EVIDENCE_INSUFFICIENT`; actual restore is `VERIFIED` only after full verified restore evidence | Checkpoint existence or a partially restored restorable set is not full workspace recovery proof |
| Create checkpoint | `POST /api/v1/recovery/checkpoints` | — | exactly `{}` | `product-recovery-action-1`, checkpoint ID, manifest digest, `scope_kind`, opaque workspace/coverage facts, evidence refs | Existing `RecoveryService` over the active server-owned verified host workspace; product-config fallback is used only when no workspace was observed | `RECOVERY_SNAPSHOT_CREATED` or explicit workspace scope/coverage/permission failure | Desktop only; target, domain, scope, coverage policy, and manifest are server-owned |
| Test restore | `POST /api/v1/recovery/{checkpoint_id}/test` | — | exactly `{}` | canonical recovery action fields, `scope_kind`, opaque workspace ID, and verified target count | Existing `RecoveryService.test_restore` plus isolated materialization and hash/current-user permission verification | `TEST_RESTORE_VERIFIED` or explicit failure | Non-mutating verification of the checkpoint's restorable set; Desktop only |
| Legacy direct restore | `POST /api/v1/recovery/{checkpoint_id}/restore` | — | exactly `{ "confirm": true }` | HTTP 409 with `PREVIEW_REQUIRED` | No live write | Use Work → File recovery or the run file history to preview selected files. Submit the returned preview ID and digest only after confirmation. |
| AI provider settings/test | existing `POST /api/ai/models` and `POST /api/ai/test` | — | existing provider configuration DTOs | sanitized model/test results | Existing `OpenAICompatibleProvider` in process memory | existing provider reason/error contract | Never persist or echo the API key |
| Analyze current environment | `POST /api/ai/analyze` | — | exactly `{}` | `product-ai-advisory-1`: severity, summary, uncertainties, checks, evidence refs, provider/model/time | Core-built runtime, agents, supervision, changes, and recovery context; provider is advisory only | `AI_ADVISORY_AVAILABLE`, `AI_PROVIDER_UNAVAILABLE`, `AI_ANALYZE_REQUEST_INVALID` | Caller cannot inject facts or authority |
| AI advisory | Result of Core analyze | `GET /device/v1/ai/advisory` | none | latest sanitized advisory or explicit unavailable DTO | Latest in-process Core advisory | `AVAILABLE` / `UNAVAILABLE`; `AI_ADVISORY_AVAILABLE`, `AI_ADVISORY_NOT_RUN` | No secret/provider configuration on Android |
| Devices / link state | `GET /api/v1/devices` | `GET /device/v1/status` after authentication | none | lifecycle status, exact endpoint/address/subnet, bounded firewall operation/status/reason/scope digest/time, durable Desktop UUID/fingerprints, bounded devices/session counts; Device status includes permissions | `DeviceLinkController`, product-owned scoped firewall helper, durable identity, SQLite binding registry | `ENABLED`, `DISABLED`, `DEGRADED`; `DEVICE_LINK_ENABLED`, `DEVICE_LINK_DISABLED`, `DEVICE_LINK_AUTHORITY_UNAVAILABLE`, stable `DEVICE_FIREWALL_*` failures | Core route is loopback-only; 8788 status requires a live product token; no command/path is accepted from the frontend |
| Enable / disable | `POST /api/v1/device-link/enable`, `/disable`, `/network/refresh` | — | exactly `{}` | `device-link-lifecycle-1` including bounded `firewall` result | Physical adapter/route/profile observation, fixed product helper operation, owned listener/firewall state | LAN unavailable/ambiguous, observation, UAC decline/unavailable/failure, scope change, firewall/listener/rebind failures are explicit | Disabled by default; on Windows only the fixed firewall mutation may request UAC; listener starts after firewall success; no profile switch and no host/IP input |
| Pairing invitation | `POST /api/v1/device-link/pairings`; status/desktop confirm/cancel under returned session ID | pairing connect/SAS/Android confirm/complete under `/device/v1/pair/{session_id}` | Core actions use `{}` or `{ "confirm": bool }`; 8788 DTOs are strict and pairing-token scoped after connect | invitation fields listed below; while state is `sas_pending`, loopback Desktop status includes the exact server-owned formatted `sas` also returned to Android; terminal projections omit it; completion returns short-lived product token and permissions | Existing P-256/SAS state machine plus one-time memory ticket and durable binding store | created, first connection, SAS pending, confirmed both, consumed/rejected/cancelled/expired; explicit `PAIR_*` codes | Both devices explicitly confirm the same server-owned SAS; frontend must not derive or guess SAS; ticket and pairing tokens are memory-only/digest-keyed |
| Auth / re-auth | — | `POST /device/v1/auth/challenge`, then `/auth/response` | bound Android UUID + protocol v1; response includes challenge ID and DER ECDSA signature | one-use challenge; short-lived session token; Desktop signature over the same domain-separated message | Durable Desktop and Android P-256 identities plus durable public binding | bound/not-bound, unknown/used/expired/mismatched challenge, invalid signature | Android verifies Desktop signature; session expiry triggers re-auth, not re-pairing |
| Reconnect after IP change | Core `POST /api/v1/device-link/network/refresh` rebinds exposure | saved-UUID UDP rediscovery on exact address/port, then normal auth/read routes | discovery request names exact saved Desktop UUID | candidate endpoint contains exact UUID/port/TLS fingerprint | Existing durable binding and fingerprints; rediscovery response itself is not trust | connected/offline/last-known in repository | No generic LAN browsing, manual-IP onboarding, or silent new trust |
| Revoke / unpair | `POST /api/v1/device-link/devices/{device_uuid}/revoke` | Android local repository `unpair()` | Core exactly `{}`; Android local action | revoked/removed state | Durable binding store and in-memory token invalidation | `revoked`, `DEVICE_NOT_FOUND` | Desktop revoke prevents old credentials reconnecting; Android unpair removes binding and KeyStore identity; both require new QR+SAS next time |

## Pairing QR encoding

Core returns a structured invitation. K3 may render it as a QR but must not
invent fields or use the endpoint as a trust root. The canonical URI is:

```text
agentstate://pair?v=1&host=<private-ip>&port=8788&uuid=<desktop-uuid>&pub=<desktop-public-der-hex>&sign_fp=<sha256-spki>&tls_fp=<sha256-spki>&sid=<32-hex>&ticket=<64-hex>&exp=<unix-epoch-seconds>
```

Field mapping from `POST /api/v1/device-link/pairings`:

| QR field | Invitation field |
|---|---|
| `v` | `protocol_version` |
| `host`, `port` | parsed from `endpoint`; port must be 8788 |
| `uuid` | `desktop_uuid` |
| `pub` | `desktop_public_key_der` |
| `sign_fp` | `desktop_signing_fingerprint` |
| `tls_fp` | `tls_spki_fingerprint` |
| `sid` | `session_id` |
| `ticket` | `ticket` |
| `exp` | `expires_at_epoch` |

## Android repository contract

- `DeviceLinkClient` consumes only an explicit QR endpoint or a durable
  last-known binding. Production has no emulator default or cleartext path.
- `DeviceIdentity` creates a non-exportable P-256 signing key in
  `AndroidKeyStore`. `DeviceBindingStore` persists only safe binding metadata;
  session and pairing tokens remain memory-only.
- `DeviceLinkRepository` is the future K3 ViewModel boundary. It provides
  explicit/foreground refresh, last-known data with an offline transport state,
  session-expiry re-authentication, exact-bound-UUID rediscovery, endpoint
  update after identity/TLS/auth checks, approve/reject, and unpair.
- Cleartext localhost/emulator exceptions exist only in the debug resource
  overlay. The production manifest config is cleartext-disabled and the
  production transport itself is HTTPS-only.

## Work execution and recovery additions (2026-12-27)

All routes in this section use the authenticated local Core. Execution, recovery,
and layout changes have independent receipts. No device relay or new background
service is involved.

| Action | Route | Binding and result |
| --- | --- | --- |
| Review communication | `GET /api/v1/works/{work_id}/timeline` | Member filter, transfer filter and bounded pagination. Public updates and guidance link to exact run event numbers. |
| Guide a turn | `POST /api/v1/works/{work_id}/sessions/{session_id}/runs/{run_id}/steer` | Send `request_id`, `expected_revision` of the run and `input`. Require an acknowledged, running turn and negotiated capability. Codex uses the native turn, DSH uses `DSH_NEXT_STEP`, and isolated Kimi review uses `KIMI_ACP` with `steer_ready` and a single pinned prompt. A receipt identifies the exact request, session and run. [Behavior](AGENT_GUIDANCE_20261227.md) |
| Review files | `GET /api/v1/works/{work_id}/runs/{run_id}/file-changes?session_id=…&scope_id=…` | Read-only comparison of the two versions pinned by the run. Missing, expired or mismatched records cannot select a substitute. |
| Prepare a rollback | `POST /api/v1/recovery/previews` | Supply `work_id`, `session_id`, `run_id`, `scope_id`, `file_ids` and mode `undo_run_content` or `undo_run`. Version IDs are resolved by Core. Only edited files retain current permissions in content mode. A deleted file is recreated with its captured permissions. |
| Confirm a preview | `POST /api/v1/recovery/operations` | Supply `preview_id`, `digest` and `request_id` after user review. Check the operation state for completion. A successful operation may be reversed through a fresh `undo_operation` preview. |

Steering can return `ACCEPTED`, `REJECTED` or `UNCERTAIN`. The latter prevents
another send on that run. Reconcile with the matching request ID and the
original run's events. A timeout does not authorize a new request or a different
turn. User text in these events is visible in the local work history.

## Host-native workspace protection contract

This section describes legacy checkpoint provenance and coverage. For continuous
directory protection and **all new live restoration**, use
[Core Directory Protection Backend](CORE_PROTECTION_BACKEND.md). The old
`confirm: true` endpoint returns `409 PREVIEW_REQUIRED`; a verified V3 checkpoint
may be imported into a registered scope and restored through a selected-file
preview. Scope registration is independent of Agent lifetime and supports many
directories per Work and many Works per directory. Detailed contents and paths
are available only through the authenticated loopback protection API; they are
not added to Device Link or AI context by opening a recovery view. The workbench
provides both directory history and run-scoped file previews.

- A verified native Agent process and its exact working directory may establish
  one active server-owned workspace scope. The real root remains local Core
  state; DTOs and Ledger payloads expose only opaque IDs and digests.
- Scope resolution rejects broad roots, reparse points, ambiguous workspace
  ownership, and changed bindings. Docker and WSL observations are optional
  capabilities and are not prerequisites for the host-native path.
- Coverage is deterministic and exhaustive over the bounded scan result:
  `restorable`, `audit_only`, `excluded`, or `unreachable`, each with a stable
  reason code. Only `restorable` regular files with captured content and a
  reliable current-user permission proof enter recovery proof.
- Windows permission capture/restore/verification runs as the current user.
  Unsupported or inaccessible DACL/attribute proof fails closed or degrades the
  affected coverage; workspace recovery never invokes UAC.
- New restoration requires a five-minute server preview, its exact digest and
  an idempotency key. It changes only selected file IDs, saves preimages, journals
  each step, verifies the result and records the new version before reporting
  success. External conflicts stop compensation and retain evidence for handling.

## Windows Device Link elevation contract

- The installed Desktop executable provides one fixed helper mode for applying
  or removing the two ASG-owned TCP/UDP 8788 Private-profile rules. The Core
  sidecar can request this mode through Windows `runas`; it cannot pass a shell
  command, rule name, port, profile, program, or arbitrary mutation.
- The elevated helper re-observes the exact RFC1918 address/prefix, physical
  adapter, default route, and Private profile before apply. It never changes a
  Windows network profile. A failed recheck or UAC decline is fail-closed.
- UAC elevation is exclusive to this Device Link firewall boundary. It is not
  a prerequisite or privilege bridge for discovery, checkpoint, Test Restore,
  workspace restore, or permission verification.

## K3 wiring checklist

- Preserve every backend status/reason code and show source timestamps; do not
  synthesize health, freshness, runtime lifecycle, recovery proof, or pairing
  success.
- Desktop: wire Home, Environment, Changes, Supervision, Recovery, Devices,
  Settings/AI, evidence detail, and the controlled-change flow to the Core rows
  above.
- Android: wire the existing Compose presentation to `DeviceLinkRepository`,
  QR scanning/confirmation, bounded projections, approve/reject, reconnect,
  offline last-known state, and unpair. Do not let Screens own HTTP clients.
- No package icon may be treated as final branding until the agreed canonical
  source asset is recovered or confirmed.

## Deliberately absent

Local Work managed execution now has an authenticated cursor/SSE stream and
version-bound delivery decisions. Its capabilities and limits are documented in
[MANAGED_SESSION_BACKEND.md](MANAGED_SESSION_BACKEND.md); these routes are not
part of Device Link.

There is no public Internet/cloud transport, relay, generic LAN browser,
manual-IP onboarding, multi-device framework, remote realtime event protocol,
background daemon, replicated Android database, auto-approval, auto-restore,
or Device Link access to privileged Core mutation surfaces.

## Approved compatible extension: pending instructions and Agent appearance

The user explicitly approved these independent endpoints and schema20 additions. Existing saved-view and run contracts remain compatible; caller-supplied authority, arbitrary execution arguments and scope overrides remain forbidden.

- GET/POST `/api/v1/works/{work_id}/sessions/{session_id}/pending-instruction`; POST body uses `StartRun` fields plus `predecessor_run_id`. GET returns `{item}` (current active otherwise latest terminal); optional UUID `request_id` retrieves the original enqueue record for ambiguous-response reconciliation.
- POST `.../pending-instruction/{pending_id}/cancel` accepts its own UUID and `expected_revision` of the pending record. Receipts retain their original result on replay. Pending writes never change the session revision.
- One active PENDING/HELD record per session. Exact input and requirement/task/context versions, identity/generation/authorization are immutable. Only verified completed predecessor/file finalization may atomically promote it with a fresh baseline; restart, drift, failure or disconnect holds it. Stop atomically cancels pending intent and an already-promoted queued descendant. HELD is manually cancelled/reviewed; no resume or replay endpoint.
- GET `/api/v1/works/{work_id}/agent-appearances`; POST `/api/v1/works/{work_id}/agents/{agent_id}/appearance` with UUID, independent expected revision (0 when unset), and one of the six existing palette colors or null for default. Only currently linked Agent IDs are editable; reset increments revision without deleting history. No Work/session revision, execution permission or old layout receipt is changed.

All endpoints use existing Core session authentication. Unknown writes keep the same request UUID and immutable payload until their exact receipt is reconciled; a generic success or another client's newer record cannot confirm them. Product tests: `tests/test_pending_instructions.py`, `tests/test_work_appearance.py`, `tests/test_work_extensions_migration.py`; independent browser driver: `scripts/verify_pending_instruction.py` (strict Chromium sandbox; `--http-only` explicitly excludes browser acceptance).
