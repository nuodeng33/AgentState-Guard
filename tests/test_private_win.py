"""Run pure contracts everywhere. Opt in explicitly for real Windows applications."""

import ctypes as c
import os
import struct
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from agentguard.execution import private_win as win


@pytest.mark.parametrize(
    ("system", "major", "build", "kind"),
    [("linux", 10, 19045, 1), ("win32", 10, 22000, 1), ("win32", 10, 19045, 3), ("win32", 6, 9600, 1)],
)
def test_unsupported_system_never_starts_a_redirector(monkeypatch, system, major, build, kind):
    version = SimpleNamespace(major=major, build=build, product_type=kind)
    monkeypatch.setattr(win, "sys", SimpleNamespace(platform=system, getwindowsversion=lambda: version))
    win._api.cache_clear()
    assert not win.private_notepad_available()
    with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(win.PrivateDesktopError) as error:
        pool.submit(win.PrivateNotepad().open).result()
    assert error.value.code == "PRIVATE_DESKTOP_UNAVAILABLE"


def test_plain_text_and_line_boundaries():
    assert win._normalize("North 🐈\r\n南\t方\r末行\n") == "North 🐈\n南\t方\n末行\n"
    assert win._normalize("🐈" * 16384) == "🐈" * 16384
    assert win._normalize("\r\n" * 32768) == "\n" * 32768
    for rejected in (None, ["x"], b"text", "x\0y", "\ud800", "x" * 32769, "猫" + "🐈" * 16384):
        with pytest.raises(win.PrivateDesktopError, match="PRIVATE_DESKTOP_TEXT_INVALID"):
            win.PrivateNotepad().set_text(rejected)


def test_no_call_on_main_thread_or_foreign_thread_and_no_reuse_after_close():
    item = win.PrivateNotepad()
    with pytest.raises(win.PrivateDesktopError, match="THREAD_MISMATCH"):
        item.open()
    item._owner = threading.current_thread()
    item._job = 1
    with ThreadPoolExecutor(max_workers=1) as pool:
        for operation in (item.read, item.close):
            with pytest.raises(win.PrivateDesktopError, match="THREAD_MISMATCH"):
                pool.submit(operation).result()
    item._job = None
    item.close()
    item.close()
    with pytest.raises(win.PrivateDesktopError, match="CLOSED"):
        item.read()
    with pytest.raises(win.PrivateDesktopError, match="CLOSED"):
        item.open()


def test_preview_png_is_lossless_rgb_not_memory_or_file_metadata():
    png = win._png(2, 1, b"\x01\x02\x03\x00\x10\x20\x30\xff")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    cursor, chunks = 8, {}
    while cursor < len(png):
        size, tag = struct.unpack_from(">I4s", png, cursor)
        payload = png[cursor + 8 : cursor + 8 + size]
        assert struct.unpack_from(">I", png, cursor + 8 + size)[0] == zlib.crc32(tag + payload)
        chunks[tag] = payload
        cursor += 12 + size
    assert list(chunks) == [b"IHDR", b"IDAT", b"IEND"]
    assert zlib.decompress(chunks[b"IDAT"]) == b"\x00\x03\x02\x01\x30\x20\x10"
    for pixels in (b"bad", b"\xff" * 8):
        with pytest.raises(win.PrivateDesktopError, match="CAPTURE_FAILED"):
            win._png(2, 1, pixels)


def test_mismatched_content_is_not_published(monkeypatch):
    instance = win.PrivateNotepad()
    monkeypatch.setattr(instance, "_edit_text", lambda: "different")
    monkeypatch.setattr(instance, "_capture", lambda: pytest.fail("captured unverified work"))
    with pytest.raises(win.PrivateDesktopError, match="READBACK_FAILED"):
        instance._snapshot(expected="requested")


def test_input_desktop_cannot_be_used_as_a_private_workspace(monkeypatch):
    item = win.PrivateNotepad()
    item._owner = threading.current_thread()
    item._desktop = 70
    item._name = "private"
    closed = []
    item.u = SimpleNamespace(
        GetThreadDesktop=lambda _: 70, OpenInputDesktop=lambda *_: 70, CloseDesktop=closed.append
    )
    item.k = SimpleNamespace(GetCurrentThreadId=lambda: 3)
    monkeypatch.setattr(win, "_object_name", lambda *_: "private")
    with pytest.raises(win.PrivateDesktopError, match="UNSAFE"):
        item._check_desktop()
    assert closed == [70]


@pytest.mark.parametrize("problem", ["desktop", "pid", "thread", "class", "parent", "job"])
def test_invalid_ownership_stops_before_any_text_or_capture(monkeypatch, problem):
    item = win.PrivateNotepad()
    item._owner = threading.current_thread()
    item._desktop, item._job = 70, 90
    item._process = win._Process(process=3, pid=4, tid=5)
    item._window, item._edit = 11, 12
    monkeypatch.setattr(item, "_check_desktop", lambda: None)
    monkeypatch.setattr(c, "WINFUNCTYPE", c.CFUNCTYPE, raising=False)

    def membership(_handle, _job, result):
        result._obj.value = int(problem != "job")
        return 1

    def window_thread(_hwnd, pid):
        pid._obj.value = 4 if problem != "pid" else 99
        return 5 if problem != "thread" else 98

    def window_class(hwnd, title, _):
        title.value = "Notepad" if hwnd == 11 else "Edit" if problem != "class" else "Other"
        return len(title.value)

    item.k = SimpleNamespace(WaitForSingleObject=lambda *_: 258, IsProcessInJob=membership)
    item.u = SimpleNamespace(
        EnumDesktopWindows=lambda _d, visit, _l: visit(11 if problem != "desktop" else 100, 0),
        GetWindowThreadProcessId=window_thread,
        GetClassNameW=window_class,
        IsWindowVisible=lambda *_: True,
        GetParent=lambda _hwnd: 11 if problem != "parent" else 88,
        SendMessageTimeoutW=lambda *_: pytest.fail("attempted text operation"),
        PrintWindow=lambda *_: pytest.fail("attempted capture"),
    )
    with pytest.raises(win.PrivateDesktopError, match="UNSAFE"):
        item._edit_text()
    with pytest.raises(win.PrivateDesktopError, match="UNSAFE"):
        item._capture()


@pytest.mark.skipif(os.getenv("ASG_TEST_PRIVATE_NOTEPAD") != "1", reason="Opt-in Windows 10 desktop test")
def test_two_real_windows_are_private_and_fail_independently():
    assert win.private_notepad_available()
    barrier = threading.Barrier(2, timeout=15)

    def experiment(index):
        editor = win.PrivateNotepad()
        value = f"ASG {index}\n中文，emoji 🐈\n"
        try:
            assert not editor.open()["text"]
            barrier.wait()
            frame = editor.set_text(value.replace("\n", "\r\n"))
            assert frame["text"] == value and frame["png"].startswith(b"\x89PNG")
            barrier.wait()
            assert editor.read()["text"] == value
            identity = editor._name, editor._process.pid, frame["png"]
            barrier.wait()
            if index == 0:
                assert editor.k.TerminateJobObject(editor._job, 1)
                assert editor.k.WaitForSingleObject(editor._process.process, 2000) == 0
                with pytest.raises(win.PrivateDesktopError, match="CLOSED"):
                    editor.read()
            barrier.wait()
            if index:
                assert editor.read()["text"] == value
                long_text = "一段较长的文本。\n" * 2500
                assert editor.set_text(long_text)["text"] == long_text
                assert editor.set_text("")["text"] == ""
            return identity
        except BaseException:
            barrier.abort()
            raise
        finally:
            editor.close()
            editor.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(experiment, (0, 1))
    assert all(x != y for x, y in zip(a, b, strict=True))
