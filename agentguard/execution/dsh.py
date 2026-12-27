"""Fixed Windows DeepSeek Harness ACP launch for text-only Work review."""
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from .protocol import ProtocolError, RpcProcess

PROVIDER = 'DEEPSEEK_HARNESS'
STORE = 'ASG_DSH_TEXT_REVIEW'
# This release's Electron host and complete bundled profile were checked together.
_EXE = '93e0e6e31a2db74eb2e4905b3c79e339537f2c7cc9c9ff72eac2ff5d226f6780'
_ASAR = '14cfd81c9135bf0afb89417543c94f9ecfe09266574452a9b106890c698725ae'
_ALLOWED = frozenset({
    'timer', 'llm', 'deepseek-llm-api-extensions', 'session', 'session-log-deepseek', 'user-questions',
    'agent', 'agent-default-model', 'session-persistence-jsonl', 'working-directory', 'session-projection',
    'storage', 'storage-json', 'storage-domain', 'session-projection-cache', 'sandbox-policy', 'approval',
    'permission', 'tools', 'tool-executor-native', 'system-prompt', 'agent-loop', 'credentials',
    'authorization', 'deepseek-account', 'llm-deepseek-account', 'acp-app-startup', 'acp',
})


def _error():
    return ProtocolError('DSH_TEXT_PROFILE_UNVERIFIED')


@lru_cache(maxsize=8)
def _file_digest(path, stamp):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def verified_program(entry):
    program = Path(entry)
    if os.name != 'nt' or program.name.casefold() != 'deepseek harness.exe' or not program.is_absolute():
        raise _error()
    archive = program.parent / 'resources' / 'app.asar'
    for path, expected in ((program, _EXE), (archive, _ASAR)):
        if path.resolve(strict=True) != path:
            raise _error()
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or _file_digest(path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)) != expected:
            raise _error()
    return [str(program), '--expose-internals',
            str(archive / 'dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js'), '--profile', 'acp']


def managed_capability(source_id, entry):
    reason = 'DSH_TEXT_PROFILE_UNVERIFIED'
    if source_id == 'local':
        try:
            verified_program(entry)
            if credential_path().is_file():
                return {'state': 'CANDIDATE', 'reason_code': 'DSH_TEXT_REVIEW_ONLY'}
            reason = 'DSH_NATIVE_CREDENTIALS_UNAVAILABLE'
        except (OSError, RuntimeError, ValueError):
            pass
    return {'state': 'OBSERVATION_ONLY', 'reason_code': reason}


def _config(argv, env, home):
    proc = subprocess.run([*argv, '--dump-config'], env=env, cwd=home, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, check=False,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode or len(proc.stdout) > 128 * 1024:
        raise _error()
    blocks = re.split(r'(?=^- id: )', proc.stdout.decode('utf-8-sig'), flags=re.MULTILINE)[1:]
    result = {}
    for block in blocks:
        match = re.match(r'^- id: ([a-z0-9-]+)\r?$', block, re.MULTILINE)
        if not match or match[1] in result:
            raise _error()
        result[match[1]] = not re.search(r'^  disabled: true\r?$', block, re.MULTILINE)
    if not _ALLOWED.issubset(result):
        raise _error()
    return result


def credential_path():
    return Path.home() / '.dsh' / '.credentials.yaml'


def _lock_credentials():
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    # OPEN_EXISTING, GENERIC_READ, FILE_SHARE_READ only. The native provider
    # may read an existing grant; account refresh or replacement needs the DSH app.
    handle = create(str(credential_path()), 0x80000000, 1, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ProtocolError('DSH_NATIVE_CREDENTIALS_UNAVAILABLE')
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except OSError:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise
    return os.fdopen(fd, 'rb')


def _prepare(entry, home, persistence):
    argv = verified_program(entry)
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        'SYSTEMROOT', 'WINDIR', 'PATH', 'TEMP', 'TMP', 'USERPROFILE', 'LOCALAPPDATA',
        'APPDATA', 'PROGRAMDATA', 'COMSPEC', 'PATHEXT'}}
    env.update(DSH_HOME=str(home), ELECTRON_RUN_AS_NODE='1', DSH_PERMISSION_MODE='read-only')
    # The native provider opens its own credential store. ASG receives no secret.
    credentials = credential_path()
    if not credentials.is_file():
        raise ProtocolError('DSH_NATIVE_CREDENTIALS_UNAVAILABLE')
    rows = _config(argv, env, home)
    patch = home / 'asg-text-review.yml'
    text = ''.join(f'- id: {key}\n  disabled: true\n' for key in rows if key not in _ALLOWED)
    text += ('- id: credentials\n  disabled: false\n  config:\n    watch: false\n    path: ' +
             json.dumps(str(credentials)) + '\n- id: session-persistence-jsonl\n  config:\n    root: ' +
             json.dumps(str(persistence)) + '\n- id: acp\n  disabled: true\n  config:\n    provider: deepseek-account\n    model: deepseek-v4-flash\n')
    patch.write_text(text, encoding='utf-8')
    argv.extend(['--patch', str(patch)])
    merged = _config(argv, env, home)
    # The dedicated bridge mounts the same bundled ACP implementation with its
    # programmatic stream. The ordinary stdio mount must be off, all tools stay off.
    if rows.keys() != merged.keys() or {key for key, active in merged.items() if active} != _ALLOWED - {'acp'}:
        raise _error()
    bridge = Path(__file__).with_name('dsh_steer.mjs').resolve(strict=True)
    return [argv[0], '--expose-internals', str(bridge), str(patch)], env


class DshTextProcess(RpcProcess):
    def __init__(self, entry, state_dir, session_id, workspace, on_message):
        persistence = Path(state_dir).resolve() / 'dsh-review-sessions' / str(UUID(session_id))
        workspace = Path(workspace).resolve(strict=True)
        if workspace.is_relative_to(persistence) or persistence.is_relative_to(workspace):
            raise _error()
        persistence.mkdir(parents=True, exist_ok=True)
        if persistence.resolve(strict=True) != persistence:
            raise _error()
        self._profile = tempfile.TemporaryDirectory(prefix='asg-dsh-review-')
        self._credentials = None
        try:
            self._credentials = _lock_credentials()
            home = Path(self._profile.name)
            if home.is_relative_to(workspace):
                raise _error()
            argv, env = _prepare(entry, home, persistence)
            super().__init__(argv, cwd=home, env=env, on_message=on_message)
        except BaseException:
            self._release()
            raise

    def _release(self):
        if self._credentials is not None:
            self._credentials.close()
        self._profile.cleanup()

    def close(self):
        try:
            super().close()
        finally:
            self._release()
