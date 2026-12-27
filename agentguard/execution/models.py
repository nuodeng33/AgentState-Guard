"""Bounded commands; the API never accepts executable argv or native methods."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentguard.work.models import Command


class DesktopGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    app: Literal["NOTEPAD","BROWSER"]
    input_path: str | None = Field(default=None, min_length=1,max_length=240)
    output_path: str | None = Field(default=None,min_length=1,max_length=120)


class StopDesktop(Command):
    screen_id: UUID


class CodexArchive(Command):
    expected_revision: int = Field(strict=True,ge=1)
    expected_thread_id: str = Field(min_length=1,max_length=256)
    archived: bool = Field(strict=True)
    confirmed: bool = Field(strict=True)


class CreateSession(Command):
    expected_revision: int = Field(strict=True, ge=1)
    kimi_profile_id: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    application_id: str = Field(min_length=1, max_length=96)
    store_id: str = Field(min_length=1, max_length=96)
    scope_id: str = Field(min_length=1, max_length=96)
    task_id: UUID | None = None
    mode: Literal['NEW', 'CONTINUE', 'FORK'] = 'NEW'
    binding_id: str | None = Field(default=None, max_length=96)
    read_only: bool = False
    control_consent: Literal[True]
    defer_start: bool = Field(default=False, strict=True)
    nickname: str = Field(default='', max_length=120)
    desktop: DesktopGrant | None = None


class TeamFile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str = Field(min_length=1, max_length=240)
    session_id: UUID | None = None
    contains: str | None = Field(default=None, min_length=1, max_length=256, pattern=r'\S')


class TeamFilesPreview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    goal: str = Field(max_length=4000)
    criteria: str = Field(max_length=2000)


class StartTeam(Command):
    expected_revision: int = Field(strict=True, ge=1)
    requirement_version: int = Field(strict=True, ge=1)
    goal: str = Field(min_length=1, max_length=4000, pattern=r'\S')
    criteria: str = Field(min_length=1, max_length=2000, pattern=r'\S')
    session_ids: list[UUID] = Field(min_length=2, max_length=8)
    lead_session_id: UUID | None = None
    max_rounds: int = Field(default=3, strict=True, ge=1, le=8)
    max_runs: int | None = Field(default=None, strict=True, ge=3, le=96)
    max_parallel: int | None = Field(default=None, strict=True, ge=1, le=8)
    files: list[TeamFile] | None = Field(default=None, max_length=12)
    consent: bool = Field(strict=True)

    @field_validator('consent')
    @classmethod
    def require_team_authorization(cls, value):
        if not value:
            raise ValueError('Explicit authorization is required')
        return value


class WorkSharing(Command):
    expected_revision: int = Field(strict=True, ge=1)
    enabled: bool = Field(strict=True)


class DivisionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    instruction: str = Field(min_length=1, max_length=4000)
    session_ids: list[UUID] = Field(min_length=1, max_length=8)


class StageAssignment(BaseModel):
    model_config = ConfigDict(extra='forbid')
    task_id: UUID
    session_id: UUID
    instruction: str = Field(min_length=1, max_length=4000, pattern=r'\S')


class AuthorizeStages(Command):
    expected_revision: int = Field(strict=True, ge=1)
    requirement_version: int = Field(strict=True, ge=1)
    consent: Literal[True]
    steps: list[StageAssignment] = Field(min_length=1, max_length=32)


class ContextRef(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['requirement', 'artifact', 'file', 'review']
    ref_id: str = Field(min_length=1, max_length=96)
    version: int | None = Field(default=None, strict=True, ge=1)
    version_id: str | None = Field(default=None, max_length=96)
    file_id: str | None = Field(default=None, max_length=96)


class ContextPreview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    input: str = Field(min_length=1, max_length=65536)
    requirement_version: int = Field(strict=True, ge=1)
    context_refs: list[ContextRef] = Field(default_factory=list, max_length=32)


class StartRun(Command):
    expected_revision: int = Field(strict=True, ge=1)
    requirement_version: int = Field(strict=True, ge=1)
    input: str = Field(min_length=1, max_length=65536)
    context_refs: list[ContextRef] = Field(default_factory=list, max_length=32)

    @field_validator('input')
    @classmethod
    def input_bytes(cls, value):
        if not value.strip() or len(value.encode('utf-8')) > 65536:
            raise ValueError('input exceeds 64 KiB or is empty')
        return value


class QueueInstruction(StartRun):
    predecessor_run_id: UUID


class CancelPendingInstruction(Command):
    expected_revision: int = Field(strict=True, ge=1)


class SessionMutation(Command):
    expected_revision: int = Field(strict=True, ge=1)


class RenameSession(SessionMutation):
    nickname: str = Field(max_length=120)


class ConnectSession(SessionMutation):
    control_consent: Literal[True]


class CancelRun(Command):
    expected_revision: int | None = Field(default=None, strict=True, ge=1)


class SteerRun(Command):
    expected_revision: int = Field(strict=True, ge=1)
    input: str = Field(strict=True, min_length=1, max_length=4000)

    @field_validator("input")
    @classmethod
    def plain_text(cls, value):
        if not value.strip() or any(ord(c) < 32 and c not in "\n\r\t" for c in value):
            raise ValueError("STEER_INPUT_INVALID")
        return value


class RespondRun(Command):
    event_seq: int = Field(strict=True, ge=1)
    action_ref: str = Field(min_length=1, max_length=96)
    response: dict = Field(max_length=32)
