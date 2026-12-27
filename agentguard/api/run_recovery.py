"""Explicit inspection and takeover for an uncertain managed run."""

import sqlite3
from uuid import UUID

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from agentguard.execution.recovery import RecoverRun, inspect_run, recover_run
from agentguard.work.service import WorkError


def run_recovery_router(runtime):
    router = APIRouter()

    def invoke(method, work_id, run_id, *args):
        try:
            return method(runtime, str(work_id), str(run_id), *args)
        except WorkError as error:
            return JSONResponse({"reason_code": error.code}, status_code=error.status)
        except (OSError, RuntimeError, ValueError, sqlite3.Error, KeyError, TypeError):
            return JSONResponse(
                {"reason_code": "RUN_INSPECTION_UNAVAILABLE"}, status_code=503
            )

    @router.get("/runs/{run_id}/recovery")
    def inspect(work_id: UUID, run_id: UUID):
        return invoke(inspect_run, work_id, run_id)

    @router.post("/runs/{run_id}/recovery")
    def confirm(work_id: UUID, run_id: UUID, command: RecoverRun):
        return invoke(recover_run, work_id, run_id, command)

    return router
