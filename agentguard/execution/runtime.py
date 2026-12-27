"""Core-owned provider connections, bounded event batching and durable dispatch."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from agentguard.recovery.protection import recovery_lease
from agentguard.storage.db import StateDB
from agentguard.work.service import WorkError

from .message_progress import Message
from .providers import MESSAGE_PHASES, CodexProvider, public_text
from .service import ACTIVE, TERMINAL, ExecutionService, digest, encoded, now


class ExecutionRuntime:
    channel_limit = 8

    def __init__(self, db_path, domains, catalog_context, protection, *, provider_factory=None):
        self.db_path, self.domains, self.catalog_context = Path(db_path), domains, catalog_context
        self.protection = protection
        self.provider_factory = provider_factory
        self.channels = {}
        from .desktop_runtime import DesktopHub
        self.desktops=DesktopHub(self)
        self.lock = threading.RLock()
        self.stop_event, self.wake = threading.Event(), threading.Event()
        self.thread = None
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='asg-execution')
        # ACP session/prompt can block until completion. Leave control workers
        # available for cancellations, approvals, and other participants.
        self.turn_pool = ThreadPoolExecutor(max_workers=self.channel_limit, thread_name_prefix='asg-turn')
        self.jobs = set()
        self.last_error = None
        self.accepting = False
        self.last_check = self.last_collect = self.last_plan_check = 0.0

    @contextmanager
    def service(self):
        with self.catalog_context() as catalog, self.protection.service() as protection:
            catalog.db._conn.execute('PRAGMA synchronous=FULL')
            yield ExecutionService(catalog.db, self.domains, catalog, protection)

    @contextmanager
    def journal(self):
        database = StateDB(self.db_path)
        try:
            database.connect()
            database._conn.execute('PRAGMA synchronous=FULL')
            yield ExecutionService(database, self.domains)
        finally:
            database.close()

    def notify(self):
        self.wake.set()

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, name='asg-execution-control', daemon=True)
        self.thread.start()

    def _submit(self, key, function, *args):
        with self.lock:
            if key in self.jobs or self.stop_event.is_set():
                return
            self.jobs.add(key)
        def perform():
            try:
                function(*args)
            finally:
                with self.lock:
                    self.jobs.discard(key)
                self.wake.set()
        pool = self.turn_pool if function == self._dispatch else self.pool
        pool.submit(perform)

    def _run(self):
        try:
            with recovery_lease(self.db_path, name='execution', busy_code='EXECUTION_WORKER_BUSY'):
                self._startup_reconcile()
                self.accepting = True
                while not self.stop_event.is_set():
                    try:
                        self._tick()
                        self.last_error = None
                    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                        self.last_error = getattr(exc, 'reason_code', getattr(exc, 'code', 'EXECUTION_WORKER_UNAVAILABLE'))
                    self.wake.wait(0.1)
                    self.wake.clear()
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            self.last_error = getattr(exc, 'reason_code', 'EXECUTION_WORKER_UNAVAILABLE')
        finally:
            self.accepting = False

    def _startup_reconcile(self):
        from .steering import recover_steering

        finalizing = []
        with self.journal() as service, service.db.transaction() as conn:
            recover_steering(service, conn)
            for pending_id, in conn.execute("SELECT id FROM work_pending_instructions WHERE state='PENDING'").fetchall():
                service._pending_transition(conn, service._pending_row(pending_id), 'HELD', 'CORE_RESTARTED', now())
            for run_id, dispatch_state, state, result_json, session_id in conn.execute('SELECT id,dispatch_state,state,result_json,session_id FROM work_runs WHERE state IN (' + ','.join('?' * len(ACTIVE)) + ')', ACTIVE).fetchall():
                result_value = json.loads(result_json)
                if state == 'FINALIZING' and result_value.get('status') in {'completed', 'interrupted', 'failed'}:
                    receipt = conn.execute("SELECT payload_digest FROM work_run_events WHERE run_id=? AND type IN ('PROVIDER_RESULT','RECONCILIATION') ORDER BY seq DESC LIMIT 1", (run_id,)).fetchone()
                    if receipt and (receipt[0] == digest(result_value) or result_value.get('source') == 'NATIVE_STATUS_RECONCILIATION'):
                        finalizing.append((session_id, run_id))
                        continue
                result = 'INTERRUPTED' if dispatch_state == 'NOT_SENT' else 'UNCERTAIN'
                service.append(conn, run_id, 'RECONCILIATION', {'reason_code': 'CORE_RESTARTED', 'dispatch_state': dispatch_state, 'previous_state': state})
                conn.execute('UPDATE work_runs SET state=?,reason_code=?,revision=revision+1,updated_at=?,completed_at=? WHERE id=?',
                             (result, 'RUN_NOT_DISPATCHED' if result == 'INTERRUPTED' else 'RUN_RECONCILIATION_REQUIRED', now(), now() if result == 'INTERRUPTED' else None, run_id))
            conn.execute("UPDATE work_sessions SET state='DISCONNECTED',reason_code='CORE_RESTARTED',generation=NULL,revision=revision+1,updated_at=? WHERE state IN ('READY','CONNECTING')", (now(),))
            # Never retry a native archive if its reply may have been lost.
            # Release the local slot but retain the outstanding source warning.
            conn.execute("""UPDATE work_sessions SET state='ARCHIVED',generation=NULL,
                         revision=revision+1,updated_at=? WHERE state='ARCHIVING'
                         AND reason_code='CODEX_ARCHIVE_UNCERTAIN'
                         AND json_extract(capabilities_json,'$.codex_archive_state')='UNAVAILABLE'""", (now(),))
            # Run creation and the stage link commit together. No linked run
            # means a resumed plan can reserve a fresh connection without replaying a turn.
            for plan_id,task_id in conn.execute("""SELECT st.plan_id,st.task_id FROM work_stage_steps st
                JOIN work_stage_plans p ON p.id=st.plan_id WHERE st.state='STARTING' AND st.run_id IS NULL
                AND (p.state='ACTIVE' OR (p.state='HELD' AND EXISTS(SELECT 1 FROM work_teams WHERE plan_id=p.id)))
                AND NOT EXISTS(SELECT 1 FROM work_requests w WHERE w.request_id=st.request_id)""").fetchall():
                conn.execute("""UPDATE work_stage_steps SET state='WAITING',reason_code='STAGE_RESTARTED_BEFORE_SEND',
                    request_id=?,session_revision=NULL WHERE plan_id=? AND task_id=?""",(str(uuid4()),plan_id,task_id))
        for session_id, run_id in finalizing:
            self._submit('finalize:' + run_id, self._finalize, session_id, run_id)

    def awaiting_discovery(self):
        # Recovery starts before background discovery publishes its first inventory.
        # A missing observation at this point does not mean the selected agent vanished.
        return (getattr(self.protection, 'background_discovery', False)
                and not self.protection.initial_discovery_complete.is_set())

    def _team_at_capacity(self):
        """Wait for a resumable team channel. Never preempt a manual connection."""
        return len(self.channels) >= self.channel_limit and any(
            c.get('team_owner') and c.get('resumable') for c in self.channels.values()
        )

    def _tick(self):
        with self.lock:
            saturated = self._team_at_capacity()
            occupied = set(self.channels) if saturated else ()
        demand = 0
        with self.journal() as service:
            for session_id, reason in service.conn.execute("""SELECT id,reason_code FROM work_sessions s WHERE state='CONNECTING'
                AND (reason_code<>'TEAM_WAKE_REQUESTED' OR NOT EXISTS (
                    SELECT 1 FROM work_team_members m JOIN work_stage_plans p ON m.plan_id=p.id
                    WHERE m.session_id=s.id AND p.state='HELD'))
                ORDER BY reason_code='TEAM_WAKE_REQUESTED',updated_at,id LIMIT 8""").fetchall():
                if saturated and reason == 'TEAM_WAKE_REQUESTED':
                    if session_id not in occupied:
                        demand += 1
                    continue
                self._submit('session:' + session_id, self._connect, session_id)
            for run_id, session_id, state in service.conn.execute("""SELECT r.id,r.session_id,r.state FROM work_runs r
                WHERE r.state='CANCELLING' OR (r.state='QUEUED' AND NOT EXISTS (
                    SELECT 1 FROM work_stage_steps st JOIN work_teams t ON t.plan_id=st.plan_id
                    JOIN work_stage_plans p ON p.id=t.plan_id WHERE st.run_id=r.id AND p.state='HELD'))
                ORDER BY r.created_at LIMIT 8""").fetchall():
                self._submit('run:' + run_id if state == 'QUEUED' else 'cancel:' + run_id,
                             self._dispatch if state == 'QUEUED' else self._cancel, session_id, run_id)
        with self.journal() as service:
            pending = service.conn.execute("""SELECT p.id,p.session_id FROM work_pending_instructions p
                JOIN work_runs r ON r.id=p.predecessor_run_id JOIN work_sessions s ON s.id=p.session_id
                WHERE p.state='PENDING' AND (r.state IN ('COMPLETED','FAILED','CANCELLED','INTERRUPTED','UNCERTAIN')
                    OR s.state<>'READY') ORDER BY p.created_at LIMIT 8""").fetchall()
            for pending_id, session_id in pending:
                self._submit('pending:' + pending_id, self._promote_pending, session_id, pending_id)
        with self.lock:
            for channel in list(self.channels.values()):
                self._flush(channel)
        current = time.monotonic()
        if current - self.last_plan_check >= 1:
            self.last_plan_check = current
            with self.journal() as service:
                steps = service.conn.execute("""SELECT p.work_id,p.id,st.task_id FROM work_stage_steps st
                    JOIN work_stage_plans p ON p.id=st.plan_id LEFT JOIN work_runs r ON r.id=st.run_id
                    WHERE (? AND p.state='ACTIVE' AND st.state IN ('WAITING','STARTING')) OR
                    (st.state='RUNNING' AND r.state IN ('COMPLETED','FAILED','CANCELLED','INTERRUPTED','UNCERTAIN')
                     AND (p.state='ACTIVE' OR NOT EXISTS(SELECT 1 FROM work_teams WHERE plan_id=p.id)))
                    ORDER BY st.rowid""", (not self.awaiting_discovery(),)).fetchall()
            for work_id, plan_id, task_id in steps:
                self._submit('stage:'+plan_id+':'+task_id,self._advance_stage,work_id,plan_id,task_id)
        if current - self.last_check >= 2:
            self.last_check = current
            self.desktops.sweep()
            self._check_channels(demand=demand)
        if current - self.last_collect >= 300:
            self.last_collect = current
            with self.journal() as service, service.db.transaction():
                service.collect()

    def _advance_stage(self, work_id, plan_id, task_id):
        with self.service() as service:
            try:
                service.advance_stage(work_id,plan_id,task_id)
            except (WorkError, OSError, RuntimeError, ValueError, sqlite3.Error) as error:
                if isinstance(error, sqlite3.OperationalError) and getattr(error, 'sqlite_errorcode', 0) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    return
                reason = getattr(error,'code',getattr(error,'reason_code','STAGE_PLAN_UNAVAILABLE'))
                if reason not in ('EXECUTION_WRITER_BUSY','PROTECTION_RECOVERY_BUSY'):
                    service.hold_stage(work_id,plan_id,task_id,reason)

    def _promote_pending(self, session_id, pending_id):
        if self.stop_event.is_set():
            return
        with self.lock:
            channel = self.channels.get(session_id)
            # File finalization clears its predecessor from the channel last.
            # Wait for that handoff rather than replacing a live dispatch owner.
            if channel and channel.get('run_id'):
                return
            generation = channel.get('generation') if channel else None
        with self.service() as service:
            row = service._pending_row(pending_id)
            if row['state'] != 'PENDING':
                return
            session = service.one('work_sessions', session_id)
            if session['state'] != 'READY' or generation is None or generation != session['generation']:
                service.hold_pending(session_id, 'SESSION_CONNECTION_LOST')
                return
            service.promote_pending(pending_id)

    def _build_provider(self, session, on_message):
        if self.provider_factory:
            return self.provider_factory(session, on_message)
        from .protocol import RpcProcess
        from .providers import CodexProvider
        from .scope_readiness import PreparedExecution, UnixScopeProof
        identity = json.loads(session['identity_json'])
        if session['provider'] == 'KIMI_CODE':
            from .kimi import STORE, KimiReviewProcess, KimiReviewProvider
            if session['store_id'] != STORE or not session['read_only'] or session['mode'] != 'NEW':
                raise WorkError('KIMI_TEXT_REVIEW_ONLY', 422)
            process = KimiReviewProcess(self.domains, identity, on_message)
            return KimiReviewProvider(process, on_event=on_message)
        if session['provider'] == 'DEEPSEEK_HARNESS':
            from .dsh import STORE, DshTextProcess
            from .providers import DshTextProvider

            if session['source_id'] != 'local' or not session['read_only'] or session['store_id'] != STORE:
                raise WorkError('DSH_TEXT_REVIEW_ONLY', 422)
            process = DshTextProcess(identity['entry_path'], self.domains.state_dir, session['id'],
                                     identity['binding']['root'], on_message)
            return DshTextProvider(process, on_event=on_message)
        if session['provider'] != 'CODEX':
            raise WorkError('EXECUTION_PROVIDER_UNSUPPORTED', 422)
        prepared = self.domains.prepare_execution(identity, session['provider'])
        if not isinstance(prepared, PreparedExecution) or (
                prepared.proof is not None and (not isinstance(prepared.proof, UnixScopeProof)
                or not prepared.proof.matches(identity, prepared.launch))):
            raise WorkError('EXECUTION_SCOPE_PROOF_INVALID')
        process = RpcProcess(**prepared.launch, on_message=on_message)
        return CodexProvider(process, on_event=on_message, scope_proof=prepared.proof)

    def _validate_selection(self, service, session):
        try:
            return service.validate_selection(session['application_id'], session['store_id'], session['scope_id'],
                                              expected=json.loads(session['identity_json']))
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            with self.lock:
                channel = self.channels.get(session['id'])
                provider = channel.get('provider') if channel else None
            if getattr(provider, '_scoped', False):
                provider.invalidate_scope()
                provider.rpc.close()
                # Leave buffered output attached: the existing channel monitor
                # persists it before retiring a closed connection. RPC close may
                # join a callback, so it must run outside the runtime lock.
            raise

    def _connect(self, session_id):
        channel = None
        try:
            with self.service() as service:
                session = service.one('work_sessions', session_id)
                if session['state'] != 'CONNECTING':
                    return
                from .targets import native_target, verify_client
                native_id=native_target(service,session,connecting=True)
                team_owner = None
                if session['reason_code'] == 'TEAM_WAKE_REQUESTED':
                    team_owner = service.team_wake_owner(session)
                    if not team_owner:
                        return
                if session['reason_code'] in {'SESSION_WAKE_REQUESTED','TEAM_WAKE_REQUESTED'}:
                    session = service.restore_dispatch_identity(session)
                self._validate_selection(service, session)
                authorization = json.loads(session["authorization_json"])
                desktop = authorization.get("desktop")
                if desktop:
                    from .desktop_policy import validate
                    validate(desktop, {**session, "identity": json.loads(session["identity_json"])},
                             read_only=bool(session["read_only"]), mode=authorization.get("mode"))
                if team_owner and service.team_wake_owner(session) != team_owner:
                    return
                with self.lock:
                    if team_owner and self._team_at_capacity():
                        # A parallel launch took this slot while we checked identity.
                        return
                    if len(self.channels) >= self.channel_limit:
                        raise WorkError('EXECUTION_CONNECTION_LIMIT', 503)
                    generation = str(uuid4())
                    channel = {'session_id': session_id, 'generation': generation, 'run_id': None,
                               'text': [], 'text_bytes': 0, 'text_item': None, 'text_at': None,
                               'provider': None, 'session': session, 'pending_terminal': [], 'cancel_sent': False,
                               'output_items': {}, 'team_owner':team_owner, 'resumable': session['provider']=='CODEX'}
                    self.channels[session_id] = channel
                provider = self._build_provider(session, lambda raw: self._message(session_id, generation, raw))
                channel['provider'] = provider
                if desktop:
                    provider.enable_desktop(desktop, lambda params: self.desktops.invoke(session_id, generation, params))
                capabilities = provider.initialize()
                verify_client(provider, session, native_id, service=service)
                if capabilities.get('resume') is True:
                    channel['resumable'] = True
                if team_owner and service.team_wake_owner(session) != team_owner:
                    # Initialization can take seconds. A paused team keeps its original wake reservation.
                    self._close_channel(channel)
                    return
                if not capabilities.get('read_only_supported' if session['read_only'] else 'write'):
                    raise WorkError(capabilities.get('reason_code', 'EXECUTION_POLICY_UNSUPPORTED'), 422)
                current = service.one('work_sessions', session_id)
                if (current['state'] != 'CONNECTING' or any(current[k] != session[k] for k in
                        ('identity_json', 'authorization_json', 'store_id', 'application_id', 'scope_id', 'mode'))
                        or native_target(service, current, connecting=True) != native_id):
                    raise WorkError("EXECUTION_PROVIDER_SESSION_ID_MISMATCH")
                channel['create_dispatched'] = True
                created = provider.create_session(json.loads(session['identity_json'])['binding']['root'],
                    mode='RESUME' if session['mode'] == 'CONTINUE' else session['mode'], native_session_id=native_id, read_only=bool(session['read_only']))
                native_id = created.get('native_session_id')
                if not native_id:
                    raise WorkError('SESSION_NATIVE_ID_MISSING')
                if session['mode'] == 'NEW' and session['provider'] == 'CODEX' and service.conn.execute(
                        """SELECT 1 FROM work_sessions WHERE source_id=? AND store_id=?
                           AND provider='CODEX' AND native_session_id=? LIMIT 1""",
                        (session['source_id'], session['store_id'], native_id)).fetchone():
                    # Check even archived sessions before assigning a display title.
                    raise WorkError('EXECUTION_PROVIDER_SESSION_ID_MISMATCH')
                channel['native_session_id'] = native_id
                if session['provider']=='CODEX' and session['source_id']=='local':
                    from .codex_threads import label_thread
                    title=service.work._work(service.conn,session['work_id'])['title']
                    channel['work_title']=title
                    name=label_thread(provider,session,title,native_id) or json.loads(session["capabilities_json"]).get('codex_thread_title')
                    if name:
                        capabilities['codex_thread_title']=name
                with self.lock:
                    if self.stop_event.is_set() or self.channels.get(session_id) is not channel:
                        raise WorkError('SESSION_CONNECTION_INTERRUPTED')
                    from .steering import supports_guidance
                    service.session_ready(session_id, native_id, generation, {**capabilities, 'send': True, 'stream': True,
                        'steer': supports_guidance(provider, session, capabilities),
                        'responses': capabilities.get('responses', True), 'cancel': True, 'ownership': 'ASG_MANAGED'})
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            reason = getattr(exc, 'reason_code', getattr(exc, 'code', 'SESSION_CONNECTION_FAILED'))
            with self.journal() as service:
                state = 'UNCERTAIN' if channel and channel.get('create_dispatched') else 'UNAVAILABLE'
                service.session_state(session_id, 'DISCONNECTED' if reason == 'TEAM_STOPPED' else state, reason)
            if channel:
                self._close_channel(channel)

    def dispatch(self, work_id, session_id, command):
        with self.service() as service:
            existing = service.work.receipt('run-start', [work_id, session_id], command)
            if existing:
                return existing
            wake = service.prepare_dispatch(work_id, session_id, command)
            if wake:
                self.notify()
                deadline = time.monotonic() + 120
                while True:
                    existing = service.work.receipt('run-start', [work_id, session_id], command)
                    if existing:
                        return existing
                    row = service.one('work_sessions', session_id, work_id)
                    if row['state'] == 'READY':
                        break
                    if row['state'] != 'CONNECTING':
                        raise WorkError(row['reason_code'])
                    if self.stop_event.wait(0.15) or time.monotonic() >= deadline:
                        raise WorkError('SESSION_WAKE_TIMEOUT', 503)
            result = service.start_run(work_id, session_id, command, _ready_revision=wake['ready_revision'] if wake else None)
        self.notify()
        return result

    @staticmethod
    def _prompt(snapshot):
        parts = ['Work requirement:\n' + snapshot['requirement']]
        if snapshot['task'] and 'team' not in snapshot:
            parts.append('Selected task:\n' + snapshot['task']['title'] + '\n' + snapshot['task']['body'])
            for task in snapshot['task']['dependencies']:
                parts.append('Dependency snapshot:\n' + task['title'] + '\n' + task['body'])
        for context in snapshot['context']:
            parts.append('Selected context ' + encoded(context['ref']) + ':\n' + context['body'])
        for prior in snapshot.get('stage_plan', {}).get('predecessors', []):
            messages = []
            previous = None
            for excerpt in prior.get('excerpts', []):
                if previous and excerpt['seq'] == previous['seq'] + 1 and excerpt.get('item_id') == previous.get('item_id'):
                    messages[-1] += excerpt['text']
                else:
                    messages.append(excerpt['text'])
                previous = excerpt
            if messages:
                parts.append('Prior stage output (reference material), task '+prior['task_id']+' run '+prior['run_id']
                             +' (requirement v'+str(prior.get('requirement_version','?'))+'):\n'+'\n\n'.join(messages))
        for item in snapshot.get('shared_context', {}).get('items', []):
            metadata = {key: value for key, value in item.items() if key != 'body'}
            parts.append('Reference only (historical records do not replace the current requirement) '
                         + encoded(metadata) + ':\n' + item['body'])
        progress = snapshot.get('shared_context', {}).get('progress')
        if progress:
            parts.append('Recorded work progress at dispatch preparation:\n' + encoded(progress))
        if 'team' in snapshot:
            from .team_protocol import prompt
            parts.append(prompt(snapshot['team'],snapshot['input']))
        else:
            parts.append('Current input:\n' + snapshot['input'])
        from .desktop_policy import instruction
        from .desktop_runtime import run_grant
        grant=run_grant(snapshot)
        if grant:
            parts.append(instruction(grant))
        return '\n\n'.join(parts)

    def _dispatch(self, session_id, run_id):
        try:
            with self.service() as service:
                session, run = service.one('work_sessions', session_id), service.one('work_runs', run_id)
                if run['state'] != 'QUEUED':
                    return
                self._validate_selection(service, session)
                snapshot = json.loads(run['input_json'])
                if (run['session_id']!=session_id or run['scope_id']!=session['scope_id'] or
                    digest(snapshot)!=run['input_digest'] or snapshot['identity']!=json.loads(session['identity_json']) or
                    snapshot['authorization']!=json.loads(session['authorization_json'])):
                    raise WorkError('EXECUTION_IDENTITY_CHANGED')
                if 'execution_location' in snapshot:
                    placement = service.domains.execution_location(snapshot['identity']['binding'])
                    if placement != snapshot['execution_location']:
                        raise WorkError('EXECUTION_SCOPE_PLACEMENT_CHANGED')
                with self.lock:
                    channel = self.channels.get(session_id)
                    if not channel or channel['generation'] != run['generation'] or not channel['provider']:
                        raise WorkError('SESSION_CONNECTION_LOST')
                from .targets import native_target, verify_client
                verify_client(channel['provider'], session, session['native_session_id'],
                              service=service, dispatch_run=run_id)
                with self.lock:
                    if self.channels.get(session_id) is not channel or channel['generation'] != run['generation']:
                        raise WorkError('SESSION_CONNECTION_LOST')
                    with service.db.transaction() as conn:
                        row = service.one('work_runs', run_id)
                        if row['state'] != 'QUEUED':
                            return
                        active=service.one('work_sessions',session_id,row['work_id'])
                        if (active['state']!='READY' or active['generation']!=run['generation'] or
                            active['identity_json'] != session['identity_json'] or
                            active['authorization_json'] != session['authorization_json'] or
                            native_target(service,active)!=channel['native_session_id'] or
                            active['native_session_id']!=session['native_session_id']):
                            raise WorkError('EXECUTION_PROVIDER_SESSION_ID_MISMATCH')
                        if 'team' in snapshot and service._plan_row(snapshot['team']['id'],row['work_id'])['state'] == 'HELD':
                            return
                        if snapshot.get('task'):
                            service.work.require_stage_active(conn, row['work_id'], snapshot['task']['id'])
                        service.check_planned_send(row['work_id'],run_id)
                        service.verify_shared_context(row['work_id'], snapshot.get('shared_context'))
                        from .recovery import dispatch_receipt
                        service.append(conn, run_id, 'DISPATCH_INTENT', dispatch_receipt(channel))
                        conn.execute("UPDATE work_runs SET state='DISPATCHING',dispatch_state='SENDING',reason_code='RUN_DISPATCHING',revision=revision+1 WHERE id=?", (run_id,))
                    channel['run_id'] = run_id
                    channel['streaming'] = None
                    channel['cancel_sent'] = False
                    channel['output_items'].clear()
                    channel['pending_terminal'].clear()
                    # Wait for the provider acknowledgement before binding an early callback.
                    channel['match_turn'] = (session['provider'] == 'CODEX' and (
                        isinstance(channel['provider'], CodexProvider)
                        or 'team' in snapshot or 'desktop' in snapshot['authorization']))
                    channel['awaiting_turn'] = [] if channel['match_turn'] else None
                    channel['awaiting_bytes'] = 0
                result = channel['provider'].start_turn(session['native_session_id'], self._prompt(snapshot),
                    cwd=snapshot['identity']['binding']['root'], read_only=bool(session['read_only']),
                    **({'run_id':run_id} if session['provider']=='KIMI_CODE' else {}))
                with self.lock:
                    turn_id = result.get('native_turn_id')
                    with service.db.transaction() as conn:
                        current = service.one('work_runs', run_id)
                        if (current['state'] in (*TERMINAL, 'FINALIZING', 'UNCERTAIN')
                                or channel['run_id'] != run_id):
                            return
                        if channel['match_turn'] and (not turn_id or conn.execute(
                                "SELECT 1 FROM work_runs WHERE session_id=? AND native_turn_id=? AND id<>?",
                                (session_id, turn_id, run_id)).fetchone()):
                            raise WorkError('TEAM_CHECKPOINT_INCOMPLETE')
                        service.append(conn, run_id, 'DISPATCH_ACCEPTED', {'native_turn_id': turn_id})
                        conn.execute("UPDATE work_runs SET native_turn_id=COALESCE(native_turn_id,?),dispatch_state='ACCEPTED',state=CASE WHEN state='DISPATCHING' THEN 'RUNNING' ELSE state END,reason_code='RUN_ACCEPTED',revision=revision+1 WHERE id=?", (turn_id, run_id))
                    pending = channel['awaiting_turn'] or []
                    channel['awaiting_turn'] = None
                    if turn_id:
                        channel['streaming'] = (run_id, turn_id)
                    for event in pending:
                        if event.get('native_turn_id') == turn_id:
                            self._event(channel, event)
                    if result.get('status') in {'completed', 'interrupted', 'failed'}:
                        self._terminal(channel, result)
                    for event in channel['pending_terminal']:
                        self._event(channel, event)
                    channel['pending_terminal'].clear()
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            with self.journal() as service:
                row = service.one('work_runs', run_id)
            if row['state'] not in TERMINAL and row['state'] != 'FINALIZING':
                reason = getattr(exc, 'reason_code', getattr(exc, 'code', 'RUN_DISPATCH_FAILED'))
                # An unconfirmed ACP text result must not leave a seemingly
                # ready driver that can receive another prompt or stale input.
                retire = None
                if reason in ('STEER_UNCONFIRMED', 'EXECUTION_OUTPUT_MISMATCH'):
                    with self.lock, self.journal() as service:
                        current = self.channels.get(session_id)
                        if (current and current['generation'] == row['generation'] and current['run_id'] == run_id
                                and current['session']['provider'] in ('KIMI_CODE', 'DEEPSEEK_HARNESS')):
                            self._flush(current)
                            service.session_state(session_id, 'DISCONNECTED', reason)
                            retire = current
                self._fail_run(run_id, 'FAILED' if row['dispatch_state'] == 'NOT_SENT' else 'UNCERTAIN', reason)
                if retire:
                    self._close_channel(retire)

    def _message(self, session_id, generation, raw):
        try:
            with self.lock:
                channel = self.channels.get(session_id)
                if not channel or channel['generation'] != generation or not channel['provider']:
                    return
                events = [raw] if 'kind' in raw else channel['provider'].normalize(raw)
                for event in events:
                    self._event(channel, event)
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            with self.lock:
                channel = self.channels.get(session_id)
            if channel and channel['run_id']:
                self._fail_run(channel['run_id'], 'UNCERTAIN', 'EXECUTION_EVENT_PERSISTENCE_FAILED')
                self._close_channel(channel)

    def _event(self, channel, event):
        run_id = channel['run_id']
        if not run_id:
            return
        kind, payload = event['kind'], event.get('payload', {})
        if event.get('native_session_id') not in {None, channel.get('native_session_id')}:
            return
        if (channel['session']['provider'] in {'DEEPSEEK_HARNESS', 'KIMI_CODE'}
                and kind != 'connection.failed' and not event.get('native_session_id')):
            return
        if kind in {'plan.updated', 'message.phase'} and (
                not event.get('native_session_id')
                or channel['session']['provider'] == 'CODEX' and not event.get('native_turn_id')):
            return
        if kind.endswith('.replayed') or payload.get('replay') is True:
            return
        if channel.get('match_turn') and kind != 'connection.failed':
            if not event.get('native_turn_id') or event.get('native_session_id') != channel.get('native_session_id'):
                return
            awaiting = channel.get('awaiting_turn')
            if awaiting is not None:
                channel['awaiting_bytes'] += len(encoded(event).encode('utf-8'))
                if len(awaiting) >= 2048 or channel['awaiting_bytes'] > 2 * 1024 * 1024:
                    raise WorkError('TEAM_CHECKPOINT_INCOMPLETE')
                awaiting.append(event)
                return
        # A Codex burst can deliver hundreds of small deltas between two ticks.
        # The channel lock and the acknowledged turn identify them. Revalidate the
        # journal once per batch, instead of opening SQLite for every token.
        if kind == 'output.delta' and 'phase' not in payload and channel.get('streaming') == (run_id, event.get('native_turn_id')):
            self._buffer_text(channel, payload)
            return
        with self.journal() as service:
            run = service.one('work_runs', run_id)
            if run['state'] in TERMINAL or run['state'] in {'FINALIZING', 'UNCERTAIN'}:
                return
            turn_id = event.get('native_turn_id')
            if run['native_turn_id'] and turn_id and run['native_turn_id'] != turn_id:
                return
            if ((kind == 'turn.started' and turn_id and channel['session']['provider'] == 'DEEPSEEK_HARNESS')
                    or (kind == 'prompt.active' and not turn_id and channel['session']['provider'] == 'KIMI_CODE')):
                # ACP keeps the original RPC open. DSH reports the driver's
                # native claim. Kimi exposes activity but no turn identifier.
                if run['dispatch_state'] != 'SENDING' or run['native_turn_id']:
                    return
                with service.db.transaction() as conn:
                    if turn_id and conn.execute("SELECT 1 FROM work_runs WHERE session_id=? AND native_turn_id=?",
                                    (channel['session_id'], turn_id)).fetchone():
                        raise WorkError('EXECUTION_PROVIDER_TURN_MISMATCH')
                    service.append(conn, run_id, 'DISPATCH_ACCEPTED', {'native_turn_id': turn_id})
                    conn.execute("""UPDATE work_runs SET native_turn_id=?,dispatch_state='ACCEPTED',
                        state=CASE WHEN state='DISPATCHING' THEN 'RUNNING' ELSE state END,
                        reason_code=CASE WHEN state='DISPATCHING' THEN 'RUN_ACCEPTED' ELSE reason_code END,
                        revision=revision+1,updated_at=? WHERE id=?""", (turn_id, now(), run_id))
                channel['streaming'] = (run_id, turn_id)
                return
            if kind == 'turn.started' and turn_id and not run['native_turn_id']:
                with service.db.transaction() as conn:
                    conn.execute("UPDATE work_runs SET native_turn_id=?,dispatch_state='ACCEPTED',state=CASE WHEN state='DISPATCHING' THEN 'RUNNING' ELSE state END WHERE id=?", (turn_id, run_id))
            if kind == 'turn.completed':
                if channel['session']['provider'] == 'CODEX' and not run['native_turn_id']:
                    if len(channel['pending_terminal']) < 8:
                        channel['pending_terminal'].append(event)
                    return
                self._terminal(channel, payload)
                return
            if kind in {'message.phase', 'output.delta', 'output.completed'}:
                item = payload.get('item_id')
                message = self._message_state(channel, item)
                phase = payload.get('phase')
                if item is not None and phase in MESSAGE_PHASES and phase != message.phase:
                    self._flush(channel)
                    with service.db.transaction() as conn:
                        service.append(conn, run_id, 'STATUS', {'kind': 'message.phase', 'item_id': item, 'phase': phase})
                    message.phase = phase
                if kind == 'message.phase':
                    return
                if kind == 'output.completed':
                    suffix = message.complete(payload)
                    if suffix is None:
                        self._flush(channel)
                        with service.db.transaction() as conn:
                            service.append(conn, run_id, 'OUTPUT_TRUNCATED', {'reason_code': 'EXECUTION_OUTPUT_MISMATCH'})
                            conn.execute("UPDATE work_runs SET output_truncated=1 WHERE id=?", (run_id,))
                    elif suffix:
                        self._buffer_text(channel, {**payload, 'text': suffix}, completed=True)
                    return
            if kind == 'output.delta':
                if (channel['session']['provider'] == 'DEEPSEEK_HARNESS' and run['state'] == 'DISPATCHING'
                        and not turn_id and isinstance(payload.get('text'), str) and payload['text'].strip()):
                    # ACP has no turn ID. A native text chunk confirms this session
                    # received the prompt; the local send intent alone cannot.
                    with service.db.transaction() as conn:
                        service.append(conn, run_id, 'DISPATCH_ACCEPTED', {'native_turn_id': None})
                        conn.execute("UPDATE work_runs SET dispatch_state='ACCEPTED',state='RUNNING',reason_code='RUN_ACCEPTED',revision=revision+1,updated_at=? WHERE id=? AND state='DISPATCHING'",
                                     (now(), run_id))
                    channel['streaming'] = (run_id, None)
                self._buffer_text(channel, payload)
                return
            self._flush(channel)
            if kind in {'approval.requested', 'input.requested'}:
                action_ref = str(uuid4())
                event_type = 'APPROVAL' if kind == 'approval.requested' else 'QUESTION'
                payload = {**payload, 'generation': channel['generation'], 'native_request_id': event.get('native_request_id')}
                with service.db.transaction() as conn:
                    changed = conn.execute("""UPDATE work_runs SET state=?,revision=revision+1,reason_code=?
                        WHERE id=? AND state IN ('DISPATCHING','RUNNING','WAITING_APPROVAL','WAITING_INPUT')""",
                        ('WAITING_APPROVAL' if event_type == 'APPROVAL' else 'WAITING_INPUT',
                         'RUN_' + event_type + '_REQUIRED', run_id))
                    if changed.rowcount:
                        service.append(conn, run_id, event_type, payload, action_ref=action_ref)
            elif kind == 'connection.failed':
                self._fail_run(run_id, 'UNCERTAIN', payload.get('reason_code', 'SESSION_CONNECTION_LOST'))
            else:
                with service.db.transaction() as conn:
                    service.append(conn, run_id, 'TOOL' if kind.startswith('tool.') else 'STATUS', {'kind': kind, **payload})

    @staticmethod
    def _message_state(channel, item):
        messages = channel['output_items']
        if item not in messages:
            messages[item] = Message()
        return messages[item]

    def _buffer_text(self, channel, payload, *, completed=False):
        text = payload.get('text', payload.get('delta', ''))
        if not isinstance(text, str) or not text:
            return
        item = payload.get('item_id')
        message = self._message_state(channel, item)
        if not completed and not message.delta(text):
            return
        phase = message.phase or payload.get('phase')
        size = len(text.encode())
        if (channel['text_item'] != item or channel.get('text_run') != channel['run_id']
                or channel.get('text_phase') != phase or channel['text_bytes'] + size > 32 * 1024):
            self._flush(channel)
        if not channel['text']:
            channel['text_at'] = now()
            channel['text_run'] = channel['run_id']
        channel['text'].append(text)
        channel['text_bytes'] += size
        channel['text_item'] = item
        channel['text_phase'] = phase

    def _flush(self, channel):
        if not channel['text']:
            return
        text = ''.join(channel['text'])
        run_id = channel['text_run']
        with self.journal() as service, service.db.transaction() as conn:
            current = conn.execute("SELECT state,generation FROM work_runs WHERE id=?", (run_id,)).fetchone()
            if (current and current[1] == channel['generation']
                    and current[0] in ('DISPATCHING','RUNNING','CANCELLING','WAITING_APPROVAL','WAITING_INPUT')):
                # Recheck after joining tokens that may have arrived in separate deltas.
                payload = {'text': public_text(text), 'item_id': channel['text_item']}
                if channel.get('text_phase') in MESSAGE_PHASES:
                    payload['phase'] = channel['text_phase']
                service.append(conn, run_id, 'TEXT', payload, observed_at=channel['text_at'])
        channel['text'], channel['text_bytes'], channel['text_item'], channel['text_at'] = [], 0, None, None

    def _terminal(self, channel, result):
        channel['streaming'] = None
        self._flush(channel)
        run_id = channel['run_id']
        self.desktops.release(run_id)
        with self.journal() as service, service.db.transaction() as conn:
            row = service.one('work_runs', run_id)
            if row['state'] in TERMINAL or row['state'] in {'FINALIZING', 'UNCERTAIN'}:
                return
            service.append(conn, run_id, 'PROVIDER_RESULT', result)
            conn.execute("UPDATE work_runs SET state='FINALIZING',dispatch_state='ACCEPTED',result_json=?,reason_code='RUN_FILES_PENDING',revision=revision+1 WHERE id=?", (encoded(result), run_id))
        self._submit('finalize:' + run_id, self._finalize, channel['session_id'], run_id)

    def _finalize(self, session_id, run_id):
        with self.service() as service:
            row = service.one('work_runs', run_id)
            file_result = {'status': 'UNKNOWN', 'reason_code': 'EXECUTION_FILE_CAPTURE_FAILED', 'attribution': 'UNATTRIBUTED'}
            with service.protection.lock:
                try:
                    capture = service.protection.capture(row['scope_id'], force=True)
                    scope = service.protection.scope(row['scope_id'])
                    file_result = {**capture, 'status': 'AVAILABLE' if capture['status'] in {'RECORDED', 'UNCHANGED'} else 'UNKNOWN',
                                   'version_id': scope['latest_id'], 'baseline_id': row['baseline_id'], 'attribution': 'UNATTRIBUTED'}
                except (OSError, RuntimeError, ValueError, sqlite3.Error):
                    pass
                result = json.loads(row['result_json'])
                state = {'completed': 'COMPLETED', 'interrupted': 'CANCELLED', 'failed': 'FAILED'}.get(result.get('status'), 'FAILED')
                issue = None
                if state == 'COMPLETED':
                    from .desktop_policy import completion_issue
                    issue = completion_issue(service, row, file_result)
                    if issue:
                        state = 'FAILED'
                with service.db.transaction() as conn:
                    if service.one('work_runs', run_id)['state'] != 'FINALIZING':
                        return
                    if file_result.get('version_id'):
                        conn.execute("INSERT OR IGNORE INTO protection_version_dependencies VALUES ('run',?,?)", (run_id, file_result['version_id']))
                    if file_result['status'] == 'AVAILABLE' and file_result['version_id'] != row['baseline_id']:
                        task = json.loads(row['input_json']).get('task') or {}
                        # Background captures can add intermediate versions. Only
                        # link proven edges after this run's baseline, never its
                        # incoming batch, an unrelated branch, or a stale head.
                        conn.execute("""
                            WITH RECURSIVE chain(id,parent_id) AS (
                                SELECT id,parent_id FROM protection_versions WHERE id=:head AND scope_id=:scope
                                UNION
                                SELECT v.id,v.parent_id FROM protection_versions v
                                JOIN chain c ON v.id=c.parent_id WHERE v.scope_id=:scope AND c.id<>:base
                            )
                            INSERT OR IGNORE INTO protection_work_links
                            SELECT :work,'batch',b.id,:task,'OBSERVED_DURING_MANAGED_RUN',:at
                            FROM protection_changes b JOIN chain c ON b.after_id=c.id AND b.before_id=c.parent_id
                            WHERE b.scope_id=:scope AND c.id<>:base AND b.operation_id IS NULL
                              AND EXISTS(SELECT 1 FROM chain WHERE id=:base)""",
                            {'head': file_result['version_id'], 'base': row['baseline_id'], 'scope': row['scope_id'],
                             'work': row['work_id'], 'task': task.get('id') or '', 'at': now()})
                    service.append(conn, run_id, 'RUN_COMPLETED', {'state': state, 'file_result': file_result,
                                   **({'reason_code': issue} if issue else {})})
                    conn.execute('UPDATE work_runs SET state=?,file_result_json=?,reason_code=?,revision=revision+1,completed_at=?,updated_at=? WHERE id=?',
                                 (state, encoded(file_result), issue or 'RUN_' + state, now(), now(), run_id))
                    from agentguard.evidence.models import EventType
                    service.ledger(conn, run_id, EventType.SESSION_COMPLETED if state == 'COMPLETED' else EventType.SESSION_FAILED,
                                   state, provider_result=result.get('status'), file_status=file_result['status'], work_id=row['work_id'])
            with self.lock:
                channel = self.channels.get(session_id)
                if channel and channel['run_id'] == run_id:
                    channel['run_id'] = None

    def _fail_run(self, run_id, state, reason):
        self.desktops.release(run_id)
        with self.journal() as service, service.db.transaction() as conn:
            row = service.one('work_runs', run_id)
            if row['state'] in TERMINAL or row['state'] == 'FINALIZING':
                return
            service.append(conn, run_id, 'RUN_UNCERTAIN' if state == 'UNCERTAIN' else 'RUN_FAILED', {'reason_code': reason})
            conn.execute('UPDATE work_runs SET state=?,reason_code=?,revision=revision+1,updated_at=?,completed_at=? WHERE id=?',
                         (state, reason, now(), None if state == 'UNCERTAIN' else now(), run_id))
            for pending_id, in conn.execute("SELECT id FROM work_pending_instructions WHERE predecessor_run_id=? AND state='PENDING'", (run_id,)).fetchall():
                service._pending_transition(conn, service._pending_row(pending_id), 'HELD', reason, now())

    def reconcile(self, work_id, run_id, command):
        with self.journal() as service:
            run = service.one('work_runs', run_id, work_id)
            previous = service.work.receipt('run-reconcile', [work_id, run_id], command)
            if previous is not None:
                return previous
            if run['state'] != 'UNCERTAIN':
                raise WorkError('RUN_NOT_UNCERTAIN')
            if command.expected_revision is not None and command.expected_revision != run['revision']:
                raise WorkError('RUN_REVISION_CONFLICT')
            session = service.one('work_sessions', run['session_id'], work_id)
        with self.lock:
            channel = self.channels.get(run['session_id'])
        if not channel or not channel['provider'] or not run['native_turn_id'] or session['provider'] != 'CODEX':
            raise WorkError('RUN_RECONCILIATION_UNAVAILABLE')
        with self.service() as service:
            self._validate_selection(service, session)
        turn = None
        cursor = None
        for _ in range(10):
            params = {'threadId': session['native_session_id'], 'itemsView': 'notLoaded', 'limit': 100, 'sortDirection': 'desc'}
            if cursor:
                params['cursor'] = cursor
            try:
                result = channel['provider'].rpc.request('thread/turns/list', params, timeout=10)
            except RuntimeError:
                result = {'thread': channel['provider'].rpc.request('thread/read', {'threadId': session['native_session_id'], 'includeTurns': True}, timeout=10).get('thread', {})}
            turns = result.get('data', result.get('thread', {}).get('turns', []))
            turn = next((item for item in turns if isinstance(item, dict) and item.get('id') == run['native_turn_id']), None)
            cursor = result.get('nextCursor')
            if turn or not cursor:
                break
        status = turn.get('status') if turn else 'unknown'
        result_state = {'completed': 'COMPLETED', 'interrupted': 'CANCELLED', 'failed': 'FAILED'}.get(status, 'UNCERTAIN')
        with self.journal() as service:
            def apply(conn, timestamp):
                current = service.one('work_runs', run_id, work_id)
                if current['state'] != 'UNCERTAIN':
                    raise WorkError('RUN_REVISION_CONFLICT')
                service.append(conn, run_id, 'RECONCILIATION', {'native_turn_id': run['native_turn_id'], 'status': status, 'history_replay': False})
                if result_state != 'UNCERTAIN':
                    conn.execute("UPDATE work_runs SET state='FINALIZING',result_json=?,revision=revision+1,reason_code='RUN_RECONCILED_FILES_PENDING' WHERE id=?", (encoded({'status': status, 'source': 'NATIVE_STATUS_RECONCILIATION'}), run_id))
                return {'run_id': run_id, 'state': 'FINALIZING' if result_state != 'UNCERTAIN' else 'UNCERTAIN', 'native_status': status}
            receipt = service.work._command('run-reconcile', [work_id, run_id], command, apply)
        if result_state != 'UNCERTAIN':
            self._submit('finalize:' + run_id, self._finalize, run['session_id'], run_id)
        return receipt

    def _cancel(self, session_id, run_id):
        self.desktops.release(run_id)
        with self.lock:
            channel = self.channels.get(session_id)
            if channel and channel['run_id'] == run_id and channel['cancel_sent']:
                return
        with self.journal() as service:
            run = service.one('work_runs', run_id)
        if run['state'] != 'CANCELLING':
            return
        if run['dispatch_state'] == 'NOT_SENT':
            with self.journal() as service, service.db.transaction() as conn:
                service.append(conn, run_id, 'RUN_CANCELLED', {'reason_code': 'CANCELLED_BEFORE_DISPATCH'})
                conn.execute("UPDATE work_runs SET state='CANCELLED',reason_code='CANCELLED_BEFORE_DISPATCH',revision=revision+1,completed_at=? WHERE id=? AND dispatch_state='NOT_SENT'", (now(), run_id))
            return
        try:
            with self.lock:
                if (not channel or self.channels.get(session_id) is not channel or channel['run_id'] != run_id
                        or channel['generation'] != run['generation']):
                    raise WorkError('SESSION_CONNECTION_LOST')
                if channel['cancel_sent']:
                    return
                pinned_dsh = (channel['session']['provider']=='DEEPSEEK_HARNESS'
                              and getattr(channel['provider'], 'capabilities', {}).get('steer_protocol')=='DSH_NEXT_STEP')
                if (channel['session']['provider'] == 'CODEX' or pinned_dsh) and not run['native_turn_id']:
                    return
                if channel['session']['provider']=='KIMI_CODE' and run['dispatch_state']!='ACCEPTED':
                    return
                channel['cancel_sent'] = True
                provider, native = channel['provider'], channel['native_session_id']
            provider.cancel(native, run['native_turn_id'],
                            **({'expected_run_id':run_id} if channel['session']['provider']=='KIMI_CODE' else {}))
            with self.journal() as service, service.db.transaction() as conn:
                service.append(conn, run_id, 'CANCEL_SENT', {})
        except (OSError, RuntimeError, ValueError):
            self._fail_run(run_id, 'UNCERTAIN', 'RUN_CANCEL_UNCONFIRMED')

    def steer(self, work_id, session_id, run_id, command):
        from .steering import steer
        return steer(self, work_id, session_id, run_id, command)

    def send_response(self, session_id, run_id, command):
        try:
            with self.service() as service:
                if service.one('work_runs', run_id)['state'] not in ('WAITING_APPROVAL', 'WAITING_INPUT'):
                    return
                session = service.one('work_sessions', session_id)
                self._validate_selection(service, session)
                row = service.conn.execute('SELECT payload_json FROM work_run_events WHERE run_id=? AND seq=? AND action_ref=?', (run_id, command.event_seq, command.action_ref)).fetchone()
                action = json.loads(row[0])
                with self.lock:
                    channel = self.channels.get(session_id)
                    if not channel or channel['generation'] != action['generation'] or channel['run_id'] != run_id:
                        raise WorkError('RUN_ACTION_CONNECTION_EXPIRED')
                with service.db.transaction() as conn:
                    # A stop can commit after RESPONSE_INTENT, before the asynchronous provider call.
                    current = service.one('work_runs', run_id)
                    if current['state'] not in ('WAITING_APPROVAL', 'WAITING_INPUT') or current['session_id'] != session_id:
                        return
                    if conn.execute("SELECT 1 FROM work_run_events WHERE run_id=? AND type='RESPONSE_DISPATCH_INTENT' AND json_extract(payload_json,'$.action_ref')=?", (run_id, command.action_ref)).fetchone():
                        return
                    service.append(conn, run_id, 'RESPONSE_DISPATCH_INTENT', {'action_ref': command.action_ref})
                channel['provider'].reply(action['native_request_id'], command.response)
                with service.db.transaction() as conn:
                    service.append(conn, run_id, 'RESPONSE_SENT', {'action_ref': command.action_ref})
                    pending = conn.execute("""SELECT e.type FROM work_run_events e WHERE e.run_id=? AND e.type IN ('APPROVAL','QUESTION')
                        AND NOT EXISTS (SELECT 1 FROM work_run_events s WHERE s.run_id=e.run_id AND s.type='RESPONSE_SENT'
                        AND json_extract(s.payload_json,'$.action_ref')=e.action_ref)""", (run_id,)).fetchall()
                    next_state = 'WAITING_APPROVAL' if any(r[0] == 'APPROVAL' for r in pending) else 'WAITING_INPUT' if pending else 'RUNNING'
                    conn.execute("UPDATE work_runs SET state=?,revision=revision+1 WHERE id=? AND state IN ('WAITING_APPROVAL','WAITING_INPUT')", (next_state, run_id))
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            self._fail_run(run_id, 'UNCERTAIN', 'RUN_RESPONSE_UNCONFIRMED')

    def _check_channels(self, *, demand=0):
        with self.lock:
            channels = list(self.channels.values())
        for channel in channels:
            if not channel['provider']:
                continue
            owner = channel.get('team_owner')
            if owner and not channel.get('run_id') and channel.get('native_session_id'):
                with self.journal() as service:
                    released = service.release_team_session(channel['session_id'],channel['generation'],owner,
                        resumable=channel.get('resumable',False),demand=demand > 0)
                if released:
                    self._close_channel(channel)
                    # Yield up to one idle, resumable connection per actual waiter.
                    demand = max(0, demand-1)
                    continue
            try:
                identity = json.loads(channel['session']['identity_json'])
                with self.domains._lock:
                    source, _ = self.domains._bound(identity['binding'])
                if not source['connected']:
                    raise WorkError('SESSION_CONNECTION_LOST')
                if not channel['provider'].rpc.alive:
                    raise WorkError(getattr(channel['provider'].rpc, 'failure_reason', None) or 'SESSION_CONNECTION_LOST')
            except (OSError, RuntimeError, ValueError) as error:
                reason = getattr(error, 'code', 'SESSION_CONNECTION_LOST')
                with self.lock:
                    # Preserve already observed output before retiring the channel.
                    # If persistence fails, leave it attached for the next tick.
                    self._flush(channel)
                    if channel['run_id']:
                        self._fail_run(channel['run_id'], 'UNCERTAIN', reason)
                with self.journal() as service:
                    service.session_state(channel['session_id'], 'DISCONNECTED', reason)
                self._close_channel(channel)

    def _close_channel(self, channel):
        if channel.get('run_id'):
            self.desktops.release(channel['run_id'])
        with self.lock:
            if self.channels.get(channel['session_id']) is channel:
                self.channels.pop(channel['session_id'], None)
        if channel['provider']:
            invalidate = getattr(channel['provider'], 'invalidate_scope', None)
            if invalidate is not None:
                invalidate()
            channel['provider'].rpc.close()

    def close_session(self, session_id):
        with self.lock:
            channel = self.channels.get(session_id)
        if channel:
            self._close_channel(channel)

    def close(self):
        self.accepting = False
        self.stop_event.set()
        self.desktops.close()
        with self.journal() as service, service.db.transaction() as conn:
            for pending_id, in conn.execute("SELECT id FROM work_pending_instructions WHERE state='PENDING'").fetchall():
                service._pending_transition(conn, service._pending_row(pending_id), 'HELD', 'CORE_SHUTDOWN', now())
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=5)
        with self.lock:
            channels = [(channel, channel['run_id']) for channel in self.channels.values()]
        for channel, run_id in channels:
            if run_id:
                with self.journal() as service, service.db.transaction() as conn:
                    row = service.one('work_runs', run_id)
                    if row['state'] in ACTIVE and row['state'] not in {'UNCERTAIN', 'FINALIZING'}:
                        service.append(conn, row['id'], 'CANCEL_REQUESTED', {'reason_code': 'CORE_SHUTDOWN'})
                        conn.execute("UPDATE work_runs SET state='CANCELLING',revision=revision+1 WHERE id=?", (row['id'],))
                self._cancel(channel['session_id'], run_id)
                self._fail_run(run_id, 'UNCERTAIN', 'CORE_SHUTDOWN_UNCONFIRMED')
            self._close_channel(channel)
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.turn_pool.shutdown(wait=True, cancel_futures=True)
