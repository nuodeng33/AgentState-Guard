"""One blank Windows 10 Notepad on a dedicated, non-input desktop.

Only the owner thread may use this object. There are no command, path, window
selector, user-input or file APIs. The caller owns persistence of verified text.
"""

from __future__ import annotations

import ctypes as c
import os
import secrets
import struct
import sys
import threading
import time
import zlib
from contextlib import contextmanager
from ctypes import wintypes as w
from functools import lru_cache
from pathlib import Path

_MAX_UNITS = 32768
_UNSAFE = "PRIVATE_DESKTOP_UNSAFE"
_CLOSED = "PRIVATE_DESKTOP_CLOSED"
_UNAVAILABLE = "PRIVATE_DESKTOP_UNAVAILABLE"
_TIMEOUT = "PRIVATE_DESKTOP_TIMEOUT"
_CAPTURE = "PRIVATE_DESKTOP_CAPTURE_FAILED"
_READBACK = "PRIVATE_DESKTOP_READBACK_FAILED"


class PrivateDesktopError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _require(value, code=_UNSAFE):
    if not value:
        raise PrivateDesktopError(code)
    return value


def _normalize(text: str) -> str:
    invalid = "PRIVATE_DESKTOP_TEXT_INVALID"
    _require(type(text) is str and len(text) <= _MAX_UNITS * 2 and "\0" not in text, invalid)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    try:
        _require(len(text.encode("utf-16-le")) <= _MAX_UNITS * 2, invalid)
    except UnicodeEncodeError:
        raise PrivateDesktopError(invalid) from None
    return text


def _png(width: int, height: int, bgra: bytes) -> bytes:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    _require(len(bgra) == width * height * 4, _CAPTURE)
    pixels = bytearray(width * height * 3)
    pixels[::3], pixels[1::3], pixels[2::3] = bgra[2::4], bgra[1::4], bgra[::4]
    _require(pixels != pixels[:3] * (width * height), _CAPTURE)
    stride = width * 3
    rows = b"".join(b"\x00" + pixels[n : n + stride] for n in range(0, len(pixels), stride))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 3))
        + chunk(b"IEND", b"")
    )


_P, _H, _D, _B, _S = c.c_void_p, w.HANDLE, w.DWORD, w.BOOL, c.c_size_t


class _Startup(c.Structure):
    _fields_ = [
        ("size", _D),
        ("reserved", _P),
        ("desktop", w.LPWSTR),
        ("title", _P),
        ("x", _D),
        ("y", _D),
        ("width", _D),
        ("height", _D),
        ("console", _D * 3),
        ("flags", _D),
        ("show", w.WORD),
        ("reserved_size", w.WORD),
        ("reserved_ptr", _P),
        ("streams", _H * 3),
    ]


class _Process(c.Structure):
    _fields_ = [("process", _H), ("thread", _H), ("pid", _D), ("tid", _D)]


class _Limits(c.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, Win64.
    _fields_ = [
        ("times", c.c_longlong * 2),
        ("flags", _D),
        ("working_set", _S * 2),
        ("active", _D),
        ("affinity", _S),
        ("priority", _D),
        ("scheduling", _D),
        ("io", c.c_ulonglong * 6),
        ("memory", _S * 4),
    ]


@lru_cache(maxsize=1)
def _api():
    _require(sys.platform == "win32" and c.sizeof(_P) == 8, _UNAVAILABLE)
    os_version = sys.getwindowsversion()
    # Newer inbox Notepad can hand off to an existing tabbed app. Never start
    # a redirector and try to find a window on the interactive desktop.
    _require(
        os_version.major == 10 and os_version.product_type == 1 and 10240 <= os_version.build < 22000,
        _UNAVAILABLE,
    )
    k, u, g = [
        c.WinDLL(name, use_last_error=True, winmode=0x800)
        for name in ("kernel32", "user32", "gdi32")
    ]
    for dll, name, result, args in [
        (k, "GetSystemDirectoryW", w.UINT, [w.LPWSTR, w.UINT]),
        (k, "GetCurrentThreadId", _D, []),
        (k, "CreateJobObjectW", _H, [_P, w.LPCWSTR]),
        (k, "SetInformationJobObject", _B, [_H, c.c_int, _P, _D]),
        (k, "CreateProcessW", _B, [w.LPCWSTR, w.LPWSTR, _P, _P, _B, _D, _P, w.LPCWSTR, _P, _P]),
        (k, "AssignProcessToJobObject", _B, [_H, _H]),
        (k, "IsProcessInJob", _B, [_H, _H, _P]),
        (k, "QueryFullProcessImageNameW", _B, [_H, _D, w.LPWSTR, _P]),
        (k, "ResumeThread", _D, [_H]),
        (k, "WaitForSingleObject", _D, [_H, _D]),
        (k, "TerminateProcess", _B, [_H, w.UINT]),
        (k, "TerminateJobObject", _B, [_H, w.UINT]),
        (k, "CloseHandle", _B, [_H]),
        (u, "GetThreadDesktop", _H, [_D]),
        (u, "GetProcessWindowStation", _H, []),
        (u, "GetUserObjectInformationW", _B, [_H, c.c_int, _P, _D, _P]),
        (u, "OpenInputDesktop", _H, [_D, _B, _D]),
        (u, "CreateDesktopW", _H, [w.LPCWSTR, _P, _P, _D, _D, _P]),
        (u, "CloseDesktop", _B, [_H]),
        (u, "SetThreadDesktop", _B, [_H]),
        (u, "EnumDesktopWindows", _B, [_H, _P, w.LPARAM]),
        (u, "FindWindowExW", _H, [_H, _H, w.LPCWSTR, w.LPCWSTR]),
        (u, "GetWindowThreadProcessId", _D, [_H, _P]),
        (u, "GetClassNameW", c.c_int, [_H, w.LPWSTR, c.c_int]),
        (u, "GetParent", _H, [_H]),
        (u, "IsWindowVisible", _B, [_H]),
        (u, "GetWindowRect", _B, [_H, _P]),
        (u, "SetWindowPos", _B, [_H, _H, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT]),
        (u, "SendMessageTimeoutW", _S, [_H, w.UINT, _S, _P, w.UINT, w.UINT, _P]),
        (u, "PrintWindow", _B, [_H, _H, w.UINT]),
        (g, "CreateCompatibleDC", _H, [_H]),
        (g, "CreateDIBSection", _H, [_H, _P, w.UINT, _P, _H, _D]),
        (g, "SelectObject", _H, [_H, _H]),
        (g, "DeleteObject", _B, [_H]),
        (g, "DeleteDC", _B, [_H]),
        (g, "GdiFlush", _B, []),
    ]:
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, args
    return k, u, g


def _object_name(u, handle):
    value = c.create_unicode_buffer(256)
    _require(handle and u.GetUserObjectInformationW(handle, 2, value, c.sizeof(value), None))
    return value.value


def _executable():
    k, u, *_ = _api()
    _require(_object_name(u, u.GetProcessWindowStation()).casefold() == "winsta0", _UNAVAILABLE)
    directory = c.create_unicode_buffer(1024)
    _require(0 < k.GetSystemDirectoryW(directory, len(directory)) < len(directory), _UNAVAILABLE)
    executable = Path(directory.value) / "notepad.exe"
    _require(executable.is_file() and executable.resolve(strict=True) == executable, _UNAVAILABLE)
    return executable


def private_notepad_available() -> bool:
    try:
        return bool(_executable())
    except (PrivateDesktopError, OSError, AttributeError):
        return False


class PrivateNotepad:
    """A single blank editor, owned and accessed by one fresh worker thread."""

    def __init__(self):
        self._owner = self._desktop = self._old = self._job = None
        self._process = _Process()
        self._window = self._edit = None
        self._closed = False

    def _thread(self):
        _require(threading.current_thread() is self._owner, "PRIVATE_DESKTOP_THREAD_MISMATCH")

    def _check_desktop(self):
        self._thread()
        _require(
            self._desktop
            and _object_name(self.u, self.u.GetThreadDesktop(self.k.GetCurrentThreadId())) == self._name
        )
        active = _require(self.u.OpenInputDesktop(0, False, 1))
        try:
            _require(_object_name(self.u, active) != self._name)
        finally:
            self.u.CloseDesktop(active)

    def _start(self):
        path = _executable()
        k, u = self.k, self.u
        self._name = "ASG_Work_" + secrets.token_hex(16)
        self._old = _require(u.GetThreadDesktop(k.GetCurrentThreadId()))
        # Bind this worker only. No request to change the input desktop.
        self._desktop = _require(u.CreateDesktopW(self._name, None, None, 0, 0xC7, None))
        _require(u.SetThreadDesktop(self._desktop))
        self._check_desktop()
        self._job = _require(k.CreateJobObjectW(None, None))
        limits = _Limits()
        limits.flags = 0x2000 | 0x8  # KILL_ON_JOB_CLOSE | ACTIVE_PROCESS
        limits.active = 1
        _require(k.SetInformationJobObject(self._job, 9, c.byref(limits), c.sizeof(limits)))
        startup = _Startup(
            size=c.sizeof(_Startup),
            desktop="WinSta0\\" + self._name,
            flags=7,
            show=4,
            x=20,
            y=20,
            width=900,
            height=540,
        )
        p = self._process
        # No caller-supplied arguments, inherited handles or provider secrets.
        env = c.create_unicode_buffer(
            "\0".join(
                key + "=" + os.environ[key]
                for key in ("SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "WINDIR")
                if key in os.environ
            )
            + "\0\0"
        )
        # CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED
        _require(
            k.CreateProcessW(
                str(path), None, None, None, False, 0x404, env, str(path.parent), c.byref(startup), c.byref(p)
            ),
            _UNAVAILABLE,
        )
        try:
            name, length = c.create_unicode_buffer(1024), _D(1024)
            _require(k.QueryFullProcessImageNameW(p.process, 0, name, c.byref(length)))
            _require(Path(name.value) == path)
            _require(k.AssignProcessToJobObject(self._job, p.process))
            self._check_process()
            _require(k.ResumeThread(p.thread) == 1)
        except BaseException:
            # The primary thread was never resumed. Only this held process can be affected.
            k.TerminateProcess(p.process, 1)
            raise
        finally:
            k.CloseHandle(p.thread)
            p.thread = None

    def _check_process(self):
        member = _B()
        p = self._process
        _require(self._job and p.process and self.k.WaitForSingleObject(p.process, 0) == 258, _CLOSED)
        _require(self.k.IsProcessInJob(p.process, self._job, c.byref(member)) and member.value)

    def _check_window(self):
        self._check_desktop()
        self._check_process()
        # GetThreadDesktop can deny cross-process queries. Instead prove that
        # the top-level window is enumerated by the very desktop we created.
        found = False

        @c.WINFUNCTYPE(_B, _H, w.LPARAM)
        def visit(hwnd, _):
            nonlocal found
            found |= hwnd == self._window
            return True

        _require(self.u.EnumDesktopWindows(self._desktop, visit, 0) and found)
        for hwnd, kind in ((self._window, "Notepad"), (self._edit, "Edit")):
            pid, cls = _D(), c.create_unicode_buffer(50)
            tid = self.u.GetWindowThreadProcessId(hwnd, c.byref(pid))
            _require(tid == self._process.tid and pid.value == self._process.pid)
            _require(self.u.GetClassNameW(hwnd, cls, len(cls)) and cls.value == kind)
            _require(self.u.IsWindowVisible(hwnd))
        _require(self.u.GetParent(self._edit) == self._window)

    def _find_window(self):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            self._check_desktop()
            self._check_process()
            main = self.u.FindWindowExW(None, None, "Notepad", None)
            if main:
                pid = _D()
                _require(
                    self.u.GetWindowThreadProcessId(main, c.byref(pid)) and pid.value == self._process.pid
                )
                edit = self.u.FindWindowExW(main, None, "Edit", None)
                if edit and self.u.IsWindowVisible(edit):
                    self._window, self._edit = main, edit
                    self._check_window()
                    # Notepad may ignore STARTUPINFO and reuse a large monitor's
                    # geometry. Bound the private preview without activation.
                    _require(self.u.SetWindowPos(main, None, 20, 20, 900, 500, 0x214), _CAPTURE)
                    return
            time.sleep(0.035)
        raise PrivateDesktopError(_TIMEOUT)

    def _message(self, msg, arg=0, buf=None):
        _require(msg in (0x000C, 0x000D, 0x000E))
        self._check_window()
        result = _S()
        # SMTO_BLOCK | SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT.
        _require(self.u.SendMessageTimeoutW(self._edit, msg, arg, buf, 0x23, 1200, c.byref(result)), _TIMEOUT)
        return result.value

    def _edit_text(self):
        units = self._message(0x000E)  # WM_GETTEXTLENGTH
        _require(units <= _MAX_UNITS * 2, _READBACK)
        buf = c.create_unicode_buffer(units + 1)
        _require(self._message(0x000D, len(buf), buf) == units, _READBACK)
        return _normalize(buf.value)

    def _capture(self):
        self._check_window()
        rect = w.RECT()
        _require(self.u.GetWindowRect(self._window, c.byref(rect)), _CAPTURE)
        width, height = rect.right - rect.left, rect.bottom - rect.top
        _require(64 <= width <= 2560 and 64 <= height <= 1600, _CAPTURE)
        # A private memory bitmap. No desktop DC or screen copy.
        g = self.g
        dc = _require(g.CreateCompatibleDC(None), _CAPTURE)
        bitmap = old = None
        try:
            info = c.create_string_buffer(
                struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
            )
            bits = _P()
            bitmap = _require(g.CreateDIBSection(dc, info, 0, c.byref(bits), None, 0), _CAPTURE)
            old = _require(g.SelectObject(dc, bitmap), _CAPTURE)
            self._check_window()
            _require(self.u.PrintWindow(self._window, dc, 2), _CAPTURE)
            _require(g.GdiFlush(), _CAPTURE)
            self._check_window()
            return _png(width, height, c.string_at(bits, width * height * 4)), width, height
        finally:
            if old:
                g.SelectObject(dc, old)
            if bitmap:
                g.DeleteObject(bitmap)
            g.DeleteDC(dc)

    @contextmanager
    def _step(self):
        _require(self._job and not self._closed, _CLOSED)
        self._thread()
        # PrintWindow and the editor can block on the application. End only this job
        # on timeout, then join the guard before releasing its handle.
        expired = threading.Event()

        def abort():
            expired.set()
            self.k.TerminateJobObject(self._job, 1)

        guard = threading.Timer(8, abort)
        guard.daemon = True
        guard.start()
        try:
            yield
        finally:
            guard.cancel()
            guard.join()
            if expired.is_set():
                raise PrivateDesktopError(_TIMEOUT)

    def _snapshot(self, expected=None):
        actual = self._edit_text()
        if expected is not None:
            _require(actual == expected, _READBACK)
        png, width, height = self._capture()
        return {"text": actual, "png": png, "method": "win32-edit", "width": width, "height": height}

    def open(self) -> dict:
        _require(self._owner is None and not self._closed, _CLOSED)
        _require(threading.current_thread() is not threading.main_thread(), "PRIVATE_DESKTOP_THREAD_MISMATCH")
        try:
            self.k, self.u, self.g = _api()
            self._owner = threading.current_thread()
            self._start()
            with self._step():
                self._find_window()
                return self._snapshot(expected="")
        except (OSError, AttributeError) as exc:
            self.close()
            raise PrivateDesktopError(_UNAVAILABLE) from exc
        except BaseException:
            self.close()
            raise

    def read(self) -> dict:
        with self._step():
            return self._snapshot()

    def set_text(self, text: str) -> dict:
        value = _normalize(text)
        native = value.replace("\n", "\r\n")
        with self._step():
            # The standard Edit control belongs to this job and desktop.
            # WM_SETTEXT does not use the clipboard, keyboard or focus.
            _require(self._message(0x000C, 0, c.create_unicode_buffer(native)), _READBACK)
            return self._snapshot(expected=value)

    def close(self) -> None:
        if self._closed:
            return
        if self._owner is not None:
            self._thread()
        self._closed = True
        # No save dialog, shell interaction or path supplied to Notepad.
        if self._job:
            self.k.CloseHandle(self._job)
            self._job = None
        if self._process.process:
            self.k.WaitForSingleObject(self._process.process, 2500)
            self.k.CloseHandle(self._process.process)
            self._process.process = None
        if self._desktop:
            self.u.SetThreadDesktop(self._old)
            self.u.CloseDesktop(self._desktop)
            self._desktop = None
