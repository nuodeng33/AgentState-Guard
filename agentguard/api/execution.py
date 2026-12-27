"""Authenticated local Work execution routes with cursor-based event streaming."""

import asyncio
import json
import sqlite3
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from agentguard.execution.models import (
    AuthorizeStages,
    CancelPendingInstruction,
    CancelRun,
    CodexArchive,
    ConnectSession,
    ContextPreview,
    CreateSession,
    DivisionRequest,
    QueueInstruction,
    RenameSession,
    RespondRun,
    SessionMutation,
    StartRun,
    StartTeam,
    SteerRun,
    StopDesktop,
    TeamFilesPreview,
    WorkSharing,
)
from agentguard.execution.service import TERMINAL
from agentguard.execution.steering import advertises_guidance
from agentguard.work.delivery import (
    AcceptSubmission,
    CreateSubmission,
    DeliveryService,
    ReviewSubmission,
    SaveRunArtifact,
)
from agentguard.work.service import WorkError


def execution_router(runtime, planner=lambda: None):
    root = APIRouter(prefix='/api/v1/works/{work_id}')
    router = APIRouter(prefix='/sessions')
    journal_reads = {'sessions', 'session', 'run', 'runs', 'events', 'team_status',
                     'execution_summary', 'stage_plan', 'context_sharing', 'timeline'}

    def require_writer(*, launching=False):
        # Saved sessions can already be visible while the first background
        # observation still says NOT_PROBED. Wait before opening a transaction,
        # never replay a write, and leave source/identity checks in force.
        if launching and runtime.accepting and runtime.awaiting_discovery():
            runtime.protection.initial_discovery_complete.wait(timeout=4)
        if not runtime.accepting or runtime.stop_event.is_set():
            raise WorkError('EXECUTION_RUNTIME_UNAVAILABLE', 503)

    def invoke(method, *args, write=False, **kwargs):
        try:
            if write:
                require_writer(launching=method in {'create_session', 'connect', 'start_run'})
            # Polling the timeline does not need a second database connection for file protection.
            with (runtime.journal() if not write and method in journal_reads else runtime.service()) as service:
                result = getattr(service, method)(*args, **kwargs)
            if method in {'sessions', 'session'}:
                for row in result['items'] if method == 'sessions' else [result]:
                    capabilities = row['capabilities']
                    capabilities['steer'] = row['state'] == 'READY' and advertises_guidance(row, capabilities)
            if write:
                runtime.notify()
            return result
        except (WorkError, OSError, RuntimeError, ValueError, sqlite3.Error) as error:
            code = getattr(error, 'code', getattr(error, 'reason_code', 'EXECUTION_STORAGE_UNAVAILABLE'))
            status = getattr(error, 'status', getattr(error, 'status_code', 503))
            return JSONResponse({'reason_code': code}, status_code=status)

    @router.get('')
    def sessions(work_id: UUID, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        return invoke('sessions', str(work_id), limit, offset)

    @root.get('/context-sharing')
    def sharing(work_id: UUID):
        return invoke('context_sharing', str(work_id))

    @root.get('/timeline')
    def timeline(work_id: UUID, session_id: UUID | None = None,
                 before: str | None = Query(None, min_length=1, max_length=800),
                 limit: int = Query(40, ge=1, le=100), transfers_only: bool = False):
        result = invoke('timeline', str(work_id), str(session_id) if session_id else None, before, limit, transfers_only)
        if isinstance(result, dict):
            return JSONResponse(result, headers={'Cache-Control': 'no-store'})
        return result

    @root.get('/stage-plan')
    def stage_plan(work_id: UUID):
        return invoke('stage_plan',str(work_id))

    @root.get('/team')
    def team_status(work_id: UUID):
        result = invoke('team_status', str(work_id))
        if isinstance(result, dict) and result.get('team') and result['team']['state'] == 'ACTIVE' and runtime.awaiting_discovery():
            result['team']['reason_code'] = 'TEAM_WAITING_DISCOVERY'
        return result

    @root.post('/team', status_code=201)
    def start_team(work_id: UUID, command: StartTeam):
        return invoke('start_team', str(work_id), command, write=True)

    @root.post('/team-files-preview')
    def preview_team_files(work_id: UUID, command: TeamFilesPreview):
        return invoke('team_files_preview', str(work_id), command)

    @root.get('/team/{team_id}/file')
    def team_file(work_id: UUID, team_id: UUID, run_id: UUID,
                  version_id: str = Query(min_length=1, max_length=96),
                  path: str = Query(min_length=1, max_length=240)):
        snapshot = invoke('team_file', str(work_id), str(team_id), path, version_id, str(run_id))
        if isinstance(snapshot, JSONResponse):
            return snapshot
        return JSONResponse(snapshot, headers={'Cache-Control': 'no-store'})

    @root.post('/team/{team_id}/{action}')
    def team_action(work_id: UUID, team_id: UUID, action: Literal['pause','resume','stop'], command: SessionMutation):
        return invoke('team_action', str(work_id), str(team_id), action, command, write=True)

    @root.post('/stage-plan',status_code=201)
    def authorize_stages(work_id: UUID, command: AuthorizeStages):
        return invoke('authorize_stages',str(work_id),command,write=True)

    @root.post('/stage-plan/{plan_id}/revoke')
    def revoke_plan(work_id: UUID, plan_id: UUID, command: SessionMutation):
        return invoke('revoke_stage_plan',str(work_id),str(plan_id),command,write=True)

    @root.post('/context-sharing')
    def set_sharing(work_id: UUID, command: WorkSharing):
        return invoke('set_sharing', str(work_id), command, write=True)

    @root.post('/context-preview')
    def context_preview(work_id: UUID, command: ContextPreview):
        return invoke('shared_context', str(work_id), command)

    @root.post('/division-preview')
    def preview(work_id: UUID, command: DivisionRequest):
        from agentguard.ai.provider import AIProviderError
        from agentguard.execution.service import reject_sensitive
        try:
            reject_sensitive(command.instruction)
            provider = planner()
            if not hasattr(provider, 'divide_work'):
                raise WorkError('COORDINATOR_UNCONFIGURED', 409)
            if len(command.session_ids) != len(set(command.session_ids)):
                raise WorkError('DIVISION_DUPLICATE_RECIPIENT', 422)
            recipients = []
            with runtime.service() as service:
                for session_id in command.session_ids:
                    row = service.session(str(work_id), str(session_id))
                    if row['dispatch_readiness']['state'] not in {'READY', 'CAN_START'}:
                        raise WorkError('SESSION_NOT_READY')
                    recipients.append({'session_id': str(session_id), 'provider': row['provider'],
                                       'read_only': row['read_only'], 'source_id': row['source_id']})
            return {'rows': provider.divide_work(command.instruction, recipients)}
        except (WorkError, AIProviderError) as error:
            return JSONResponse({'reason_code': error.code}, status_code=getattr(error, 'status', 503))

    @root.get('/execution-summary')
    def execution_summary(work_id: UUID, limit: int = Query(20, ge=1, le=100)):
        return invoke('execution_summary', str(work_id), limit)

    @router.post('', status_code=201)
    def create(work_id: UUID, command: CreateSession):
        return invoke('create_session', str(work_id), command, write=True)

    @router.get('/{session_id}')
    def session(work_id: UUID, session_id: UUID):
        return invoke('session', str(work_id), str(session_id))

    @router.patch('/{session_id}')
    def rename(work_id: UUID, session_id: UUID, command: RenameSession):
        return invoke('mutate_session', str(work_id), str(session_id), command, write=True)

    @router.post('/{session_id}/archive')
    def archive(work_id: UUID, session_id: UUID, command: SessionMutation):
        result = invoke('mutate_session', str(work_id), str(session_id), command, archive=True, write=True)
        if not isinstance(result, JSONResponse):
            runtime.close_session(str(session_id))
        return result

    @router.post('/{session_id}/connect')
    def connect(work_id: UUID, session_id: UUID, command: ConnectSession):
        return invoke('connect', str(work_id), str(session_id), command, write=True)

    @router.get('/{session_id}/pending-instruction')
    def pending_instruction(work_id: UUID, session_id: UUID, request_id: UUID | None = None):
        return invoke('pending_instruction', str(work_id), str(session_id), request_id)

    @router.post('/{session_id}/pending-instruction', status_code=201)
    def enqueue_pending(work_id: UUID, session_id: UUID, command: QueueInstruction):
        return invoke('enqueue_pending', str(work_id), str(session_id), command, write=True)

    @router.post('/{session_id}/pending-instruction/{pending_id}/cancel')
    def cancel_pending(work_id: UUID, session_id: UUID, pending_id: UUID, command: CancelPendingInstruction):
        return invoke('cancel_pending', str(work_id), str(session_id), str(pending_id), command, write=True)

    @router.get('/{session_id}/runs')
    def runs(work_id: UUID, session_id: UUID, limit: int = Query(50, ge=1, le=100),
             offset: int = Query(0, ge=0), view: str = Query('summary', pattern='^(full|summary)$')):
        return invoke('runs', str(work_id), str(session_id), limit, offset, view)

    @router.post('/{session_id}/runs', status_code=201)
    def start_run(work_id: UUID, session_id: UUID, command: StartRun):
        return invoke('start_run', str(work_id), str(session_id), command, write=True)

    @router.post('/{session_id}/dispatch', status_code=201)
    def dispatch(work_id: UUID, session_id: UUID, command: StartRun):
        try:
            require_writer(launching=True)
            return runtime.dispatch(str(work_id), str(session_id), command)
        except (WorkError, OSError, RuntimeError, ValueError, sqlite3.Error) as error:
            return JSONResponse({'reason_code': getattr(error, 'code', getattr(error, 'reason_code', 'EXECUTION_STORAGE_UNAVAILABLE'))},
                                status_code=getattr(error, 'status', getattr(error, 'status_code', 503)))

    @router.get('/{session_id}/runs/{run_id}')
    def run(work_id: UUID, session_id: UUID, run_id: UUID, view: str = Query('full', pattern='^(full|summary)$')):
        return invoke('run', str(work_id), str(session_id), str(run_id), view)

    @router.get('/{session_id}/runs/{run_id}/events')
    async def events(work_id: UUID, session_id: UUID, run_id: UUID, request: Request,
                     after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=100),
                     stream: bool = False):
        state = await asyncio.to_thread(invoke, 'run', str(work_id), str(session_id), str(run_id), 'summary')
        if isinstance(state, JSONResponse):
            return state
        if not stream and 'text/event-stream' not in request.headers.get('accept', ''):
            return await asyncio.to_thread(invoke, 'events', str(work_id), str(run_id), after, limit)

        async def iterate():
            cursor = after
            last_ping = asyncio.get_running_loop().time()
            while not await request.is_disconnected():
                page = await asyncio.to_thread(invoke, 'events', str(work_id), str(run_id), cursor, limit)
                if isinstance(page, JSONResponse):
                    yield 'event: error\ndata: {"reason_code":"EXECUTION_STREAM_UNAVAILABLE"}\n\n'
                    return
                for event in page['items']:
                    cursor = event['seq']
                    yield 'id: ' + str(cursor) + '\nevent: ' + event['type'] + '\ndata: ' + json.dumps(event, ensure_ascii=True) + '\n\n'
                if page['state'] in TERMINAL and not page['has_more']:
                    yield 'event: done\ndata: ' + json.dumps({'last_seq': page['last_seq'], 'history_status': page['history_status']}) + '\n\n'
                    return
                if asyncio.get_running_loop().time() - last_ping >= 15:
                    yield ': heartbeat\n\n'
                    last_ping = asyncio.get_running_loop().time()
                if not page['has_more']:
                    await asyncio.sleep(0.1)
        return StreamingResponse(iterate(), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})

    @router.post('/{session_id}/runs/{run_id}/cancel')
    def cancel(work_id: UUID, session_id: UUID, run_id: UUID, command: CancelRun):
        return invoke('cancel', str(work_id), str(session_id), str(run_id), command, write=True)

    @router.post('/{session_id}/runs/{run_id}/artifacts', status_code=201)
    def save_output(work_id: UUID, session_id: UUID, run_id: UUID, command: SaveRunArtifact):
        return delivery_invoke(runtime, 'save_output', str(work_id), str(session_id), str(run_id), command)

    @router.post('/{session_id}/runs/{run_id}/responses')
    def respond(work_id: UUID, session_id: UUID, run_id: UUID, command: RespondRun):
        result = invoke('response', str(work_id), str(session_id), str(run_id), command, write=True)
        if not isinstance(result, JSONResponse):
            runtime._submit('response:' + str(run_id) + ':' + command.action_ref,
                            runtime.send_response, str(session_id), str(run_id), command)
        return result

    def private_action(method,*args):
        headers={'Cache-Control':'no-store'}
        try:
            return JSONResponse(method(*args),headers=headers)
        except WorkError as error:
            return JSONResponse({'reason_code':error.code},status_code=error.status,headers=headers)
        except (OSError, RuntimeError, ValueError, sqlite3.Error, KeyError, TypeError):
            return JSONResponse({'reason_code':'EXECUTION_STORAGE_UNAVAILABLE'},status_code=503,headers=headers)

    @router.post('/{session_id}/runs/{run_id}/steer')
    def steer(work_id: UUID, session_id: UUID, run_id: UUID, command: SteerRun):
        return private_action(runtime.steer, str(work_id), str(session_id), str(run_id), command)

    @router.post('/{session_id}/codex-archive')
    def archive_codex(work_id: UUID, session_id: UUID, command: CodexArchive):
        from agentguard.execution.codex_threads import manage_thread
        return private_action(manage_thread,runtime,str(work_id),str(session_id),command)

    @root.get('/desktop-capabilities')
    def desktop_support(work_id: UUID):
        from agentguard.execution.desktop_policy import capabilities
        def read():
            with runtime.journal() as service:
                service.work._work(service.conn,str(work_id))
            return capabilities()
        return private_action(read)

    @root.get('/runs/{run_id}/desktop')
    def desktop(work_id: UUID,run_id: UUID):
        return private_action(runtime.desktops.view,str(work_id),str(run_id))

    @root.post('/runs/{run_id}/desktop/stop')
    def stop_desktop(work_id: UUID,run_id: UUID,command: StopDesktop):
        return private_action(runtime.desktops.view,str(work_id),str(run_id),command)

    root.include_router(router)

    @root.get('/runs/{run_id}')
    def work_run(work_id: UUID, run_id: UUID, view: str = Query('full', pattern='^(full|summary)$')):
        return invoke('run', str(work_id), None, str(run_id), view)

    @root.get('/runs/{run_id}/events')
    async def work_events(work_id: UUID, run_id: UUID, request: Request, after: int = Query(0, ge=0),
                          limit: int = Query(100, ge=1, le=100), stream: bool = False):
        state = await asyncio.to_thread(invoke, 'run', str(work_id), None, str(run_id), 'summary')
        if isinstance(state, JSONResponse):
            return state
        return await events(work_id, UUID(state['session_id']), run_id, request, after, limit, stream)

    @root.post('/runs/{run_id}/cancel')
    def work_cancel(work_id: UUID, run_id: UUID, command: CancelRun):
        return invoke('cancel', str(work_id), None, str(run_id), command, write=True)

    @root.post('/runs/{run_id}/responses')
    def work_response(work_id: UUID, run_id: UUID, command: RespondRun):
        state = invoke('run', str(work_id), None, str(run_id), 'summary')
        if isinstance(state, JSONResponse):
            return state
        return respond(work_id, UUID(state['session_id']), run_id, command)

    @root.post('/runs/{run_id}/artifacts', status_code=201)
    def work_save_output(work_id: UUID, run_id: UUID, command: SaveRunArtifact):
        state = invoke('run', str(work_id), None, str(run_id), 'summary')
        if isinstance(state, JSONResponse):
            return state
        return save_output(work_id, UUID(state['session_id']), run_id, command)

    @root.post('/runs/{run_id}/reconcile')
    def reconcile(work_id: UUID, run_id: UUID, command: CancelRun):
        try:
            return runtime.reconcile(str(work_id), str(run_id), command)
        except (WorkError, OSError, RuntimeError, ValueError, sqlite3.Error) as error:
            return JSONResponse({'reason_code': getattr(error, 'code', getattr(error, 'reason_code', 'RUN_RECONCILIATION_UNAVAILABLE'))},
                                status_code=getattr(error, 'status', 503))

    from .run_recovery import run_recovery_router
    root.include_router(run_recovery_router(runtime))
    return root


def delivery_invoke(runtime, method, *args, **kwargs):
    try:
        with runtime.service() as service:
            return getattr(DeliveryService(service), method)(*args, **kwargs)
    except (WorkError, OSError, RuntimeError, ValueError, sqlite3.Error) as error:
        code = getattr(error, 'code', getattr(error, 'reason_code', 'WORK_STORAGE_UNAVAILABLE'))
        return JSONResponse({'reason_code': code}, status_code=getattr(error, 'status', 503))


def delivery_router(runtime):
    router = APIRouter(prefix='/api/v1/works/{work_id}/submissions')

    @router.get('')
    def submissions(work_id: UUID, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        return delivery_invoke(runtime, 'submissions', str(work_id), limit, offset)

    @router.post('', status_code=201)
    def submit(work_id: UUID, command: CreateSubmission):
        return delivery_invoke(runtime, 'submit', str(work_id), command)

    @router.post('/{submission_id}/reviews', status_code=201)
    def review(work_id: UUID, submission_id: UUID, command: ReviewSubmission):
        return delivery_invoke(runtime, 'decide', str(work_id), str(submission_id), command)

    @router.post('/{submission_id}/acceptances', status_code=201)
    def accept(work_id: UUID, submission_id: UUID, command: AcceptSubmission):
        return delivery_invoke(runtime, 'decide', str(work_id), str(submission_id), command, acceptance=True)

    return router
