"""One disposable Windows Chromium process tree for one authorized work page.

The only document comes from Core over two inherited anonymous pipes. There is
no debugging listener, browser profile reuse, URL input or caller-supplied JS
command. The HTML's own scripts run inside a sandboxed, offline document.
"""

from __future__ import annotations

import base64
import ctypes as c
import json
import os
import re
import secrets
import socket
import struct
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import _winapi
    import msvcrt
    import winreg


_WIDTH, _HEIGHT = 1024, 700
_URL = "https://asg-work.invalid/"
_FRAME_LIMIT = 6 * 1024 * 1024
_INHERIT_LOCK = threading.Lock()
# Opening several new profiles at once is disk-intensive on Windows. Limit
# cold starts only. Already-open pages stay independent and may run together.
_STARTS = threading.BoundedSemaphore(2)
_BOOT_SECONDS = 15
_ACTION_SECONDS = 12
_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; connect-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'; object-src 'none'; "
    "child-src 'none'; worker-src 'none'; frame-src 'none'"
)
_HEADERS = {
    "Content-Type": "text/html; charset=utf-8",
    "Content-Security-Policy": _CSP,
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-DNS-Prefetch-Control": "off",
    "Permissions-Policy": (
        "camera=(), microphone=(), geolocation=(), display-capture=(), "
        "clipboard-read=(), clipboard-write=(), fullscreen=(), usb=(), serial=(), "
        "hid=(), payment=(), publickey-credentials-get=(), local-fonts=(), "
        "screen-wake-lock=(), storage-access=(), window-management=()"
    ),
}


class PrivateBrowserError(RuntimeError):
    def __init__(self, reason: str):
        self.code = "PRIVATE_BROWSER_" + reason
        super().__init__(self.code)


def _check(condition, code="PROTOCOL_ERROR"):
    if not condition:
        raise PrivateBrowserError(code)


def _installed():
    """Pin machine-wide Chrome. Never PATH, an account browser or a CLI argument."""
    if os.name != "nt" or c.sizeof(c.c_void_p) != 8:
        return []
    result = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion") as key:
            for name in ("ProgramFilesDir", "ProgramFilesDir (x86)"):
                try:
                    path = Path(winreg.QueryValueEx(key, name)[0]) / "Google/Chrome/Application/chrome.exe"
                    if path.is_file() and path.is_absolute() and path.resolve(strict=True) == path:
                        result.append(path)
                except (OSError, RuntimeError):
                    continue
    except OSError:
        pass
    return result


def private_browser_available() -> bool:
    return bool(_installed())


class _Limits(c.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION on Win64."""

    _fields_ = [
        ("times", c.c_uint64 * 2),
        ("flags", c.c_uint32),
        ("working_sets", c.c_size_t * 2),
        ("processes", c.c_uint32),
        ("affinity", c.c_size_t),
        ("priority", c.c_uint32),
        ("scheduling", c.c_uint32),
        ("io", c.c_uint64 * 6),
        ("process_memory", c.c_size_t),
        ("job_memory", c.c_size_t),
        ("peaks", c.c_size_t * 2),
    ]


def _kernel():
    k = c.WinDLL("kernel32", use_last_error=True)
    handle, word = c.c_void_p, c.c_uint32
    for name, returns, args in (
        ("CreateJobObjectW", handle, (handle, c.c_wchar_p)),
        ("SetInformationJobObject", c.c_int, (handle, c.c_int, handle, word)),
        ("AssignProcessToJobObject", c.c_int, (handle, handle)),
        ("TerminateJobObject", c.c_int, (handle, word)),
        ("QueryInformationJobObject", c.c_int, (handle, c.c_int, handle, word, handle)),
        ("QueryFullProcessImageNameW", c.c_int, (handle, word, c.c_wchar_p, handle)),
        ("ResumeThread", word, (handle,)),
    ):
        fn = getattr(k, name)
        fn.argtypes = args
        fn.restype = returns
    return k


def _environment(root):
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "SYSTEMDRIVE",
            "OS",
            "PROGRAMDATA",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
            "PROGRAMW6432",
            "PROCESSOR_ARCHITECTURE",
            "NUMBER_OF_PROCESSORS",
            "COMMONPROGRAMFILES",
            "COMMONPROGRAMFILES(X86)",
        }
    }
    for name, suffix in (
        ("USERPROFILE", "user"),
        ("HOME", "user"),
        ("APPDATA", "user/AppData/Roaming"),
        ("LOCALAPPDATA", "user/AppData/Local"),
        ("TEMP", "tmp"),
        ("TMP", "tmp"),
    ):
        folder = root / suffix
        folder.mkdir(parents=True, exist_ok=True)
        env[name] = str(folder)
    return env


class _BrowserJob:
    """Start suspended. No child can run outside the job or outlive the parent."""

    def __init__(self, path, root):
        self.k = _kernel()
        self.job = self.process = self.reader = self.writer = None
        self._rx = bytearray()
        self._offline = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        child_read = child_write = thread = None
        assigned = False
        try:
            # Reserve a destination that cannot accept connections. In addition
            # to the document's CSP and offline network stack, route browser
            # startup traffic away from the host network. No listening socket.
            self._offline.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self._offline.bind(("127.0.0.1", 0))
            self.job = self.k.CreateJobObjectW(None, None)
            _check(self.job and c.sizeof(_Limits) == 144, "UNAVAILABLE")
            limits = _Limits()
            limits.flags = 0x2000 | 0x8 | 0x200  # kill on close, process count, job memory
            limits.processes, limits.job_memory = 24, 1024 * 1024 * 1024
            _check(
                self.k.SetInformationJobObject(self.job, 9, c.byref(limits), c.sizeof(limits)), "UNAVAILABLE"
            )
            child_read, self.writer = os.pipe()
            self.reader, child_write = os.pipe()
            hr, hw = msvcrt.get_osfhandle(child_read), msvcrt.get_osfhandle(child_write)
            args = [
                str(path),
                "--headless=new",
                "--incognito",
                "--disable-gpu",
                "--disable-gpu-shader-disk-cache",
                "--disable-webgl",
                "--remote-debugging-pipe",
                f"--remote-debugging-io-pipes={hr},{hw}",
                "--user-data-dir=" + str(root / "profile"),
                "--window-size=1024,700",
                "--force-device-scale-factor=1",
                "--mute-audio",
                "--no-first-run",
                "--no-default-browser-check",
                "--noerrdialogs",
                "--disable-sync",
                "--disable-background-networking",
                "--disable-component-update",
                "--disable-extensions",
                "--disable-default-apps",
                "--disable-quic",
                "--disable-background-mode",
                "--disable-features=MediaRouter,OptimizationHints,Translate,AutofillServerCommunication",
                "--disable-component-extensions-with-background-pages",
                f"--proxy-server=http://127.0.0.1:{self._offline.getsockname()[1]}",
                "--proxy-bypass-list=<-loopback>",
                "--host-resolver-rules=MAP * ~NOTFOUND",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "about:blank",
            ]
            startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [hr, hw]})
            startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
            env = _environment(root)
            with _INHERIT_LOCK:
                try:
                    os.set_handle_inheritable(hr, True)
                    os.set_handle_inheritable(hw, True)
                    self.process, thread, self.pid, _ = _winapi.CreateProcess(
                        str(path),
                        subprocess.list2cmdline(args),
                        None,
                        None,
                        True,
                        subprocess.CREATE_NO_WINDOW | 0x4,
                        env,
                        str(root),
                        startup,
                    )
                finally:
                    os.set_handle_inheritable(hr, False)
                    os.set_handle_inheritable(hw, False)
            assigned = self.k.AssignProcessToJobObject(self.job, self.process)
            _check(assigned, "UNAVAILABLE")
            image = c.create_unicode_buffer(32768)
            size = c.c_uint32(len(image))
            _check(self.k.QueryFullProcessImageNameW(self.process, 0, image, c.byref(size)), "UNAVAILABLE")
            _check(Path(image.value).resolve(strict=True) == path, "UNAVAILABLE")
            _check(self.k.ResumeThread(thread) != 0xFFFFFFFF, "UNAVAILABLE")
        except BaseException:
            try:
                # Even if job assignment failed, this handle is our own
                # still-suspended child. Never find or signal a process by PID.
                if self.process and not assigned:
                    _winapi.TerminateProcess(self.process, 1)
            finally:
                self.close()
            raise
        finally:
            if thread:
                _winapi.CloseHandle(thread)
            for fd in (child_read, child_write):
                if fd is not None:
                    os.close(fd)

    def interrupt(self):
        if self.job:
            self.k.TerminateJobObject(self.job, 1)

    def close(self):
        self.interrupt()
        if self.process:
            _winapi.WaitForSingleObject(self.process, 1500)
            _winapi.CloseHandle(self.process)
            self.process = None
        if self.job:
            end = time.monotonic() + 1.5
            # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION.ActiveProcesses
            accounting = (c.c_uint32 * 12)()
            while (
                self.k.QueryInformationJobObject(self.job, 1, c.byref(accounting), 48, None)
                and accounting[10]
                and time.monotonic() < end
            ):
                time.sleep(0.02)
            _winapi.CloseHandle(self.job)
            self.job = None
        for attr in ("reader", "writer"):
            fd = getattr(self, attr)
            if fd is not None:
                os.close(fd)
                setattr(self, attr, None)
        self._rx.clear()
        self._offline.close()

    def send(self, payload):
        data = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode() + b"\0"
        _check(len(data) <= _FRAME_LIMIT)
        _check(os.write(self.writer, data) == len(data))

    def receive(self):
        while b"\0" not in self._rx:
            block = os.read(self.reader, 65536)
            _check(block and len(self._rx) + len(block) <= _FRAME_LIMIT)
            self._rx.extend(block)
        frame, _, self._rx = self._rx.partition(b"\0")
        message = json.loads(frame)
        _check(isinstance(message, dict))
        return message


# Only this static function is sent to the isolated world. DOM references live
# there, never in the agent prompt. A replacement node cannot inherit a handle.
_CONTROL = r"""
function(action, target, value, prefix) {
  if (action==='read' && document.readyState==='loading') return {loading:true};
  const state = globalThis.__asgControls ||= { ids:new WeakMap(), seq:0, seen:new Map() };
  const clip = (s,n) => s.slice(0,n).replace(/[\ud800-\udfff]/gu,"\ufffd");
  const tidy = text => clip(String(text || "").replace(/\s+/g, " ").trim(),140);
  function describe(el) {
    if (!el?.isConnected || el.matches(':disabled,[aria-disabled=true]') ||
        el.closest('[inert],[hidden],[aria-hidden=true],[aria-disabled=true],a[href]') ||
        !el.checkVisibility({opacityProperty:true,visibilityProperty:true})) return null;
    const type = el.localName==='input' ? el.type : el.localName;
    const role = ['text','search','email','tel','url','number','textarea'].includes(type)
        ? 'textbox' : type==='select' ? 'combobox' : ['radio','checkbox'].includes(type)
        ? type : ['button','submit','reset'].includes(type) || el.matches('[role=button]:not(input)')
        ? 'button' : '';
    if (!role || (role==='textbox' && el.readOnly)) return null;
    const caption = tidy(el.getAttribute('aria-label')) || tidy(el.labels?.[0]?.innerText) ||
        (role==='button' ? tidy(el.innerText || el.value) : tidy(el.placeholder)) ||
        tidy(el.name || el.id) || role;
    return {role, label:caption, fingerprint:[type,role,caption,el.name,el.id].join('\n')};
  }
  if (action!=='read') {
    const bound=state.seen.get(target);
    const next=bound && describe(bound.node);
    if (!next || bound.fingerprint!==next.fingerprint) return {error:'TARGET_STALE'};
    const el=bound.node;
    if (action==='fill') {
      if (next.role==='combobox') {
        const options=[...el.options].filter(o=>!o.matches(':disabled') && (o.value===value || o.text===value));
        if (options.length!==1) return {error:'ACTION_INVALID'};
        el.selectedIndex=options[0].index;
      } else if (next.role==='textbox') {
        const test=el.cloneNode(false);
        test.value=value;
        if (test.value!==value || (el.maxLength>=0 && value.length>el.maxLength))
          return {error:'ACTION_INVALID'};
        el.value=value;
      } else return {error:'ACTION_INVALID'};
      el.dispatchEvent(new Event('input',{bubbles:true}));
      el.dispatchEvent(new Event('change',{bubbles:true}));
    } else if (action==='click' && ['radio','checkbox','button'].includes(next.role)) {
      el.click();
    } else return {error:'ACTION_INVALID'};
    return {ok:true};
  }
  const controls=[], details=[];
  state.seen.clear();
  for (const el of document.querySelectorAll('button,input,select,textarea,[role=button]')) {
    const spec=describe(el);
    if (!spec) continue;
    const {fingerprint,role,label}=spec;
    let old=state.ids.get(el);
    if (!old || old.fingerprint!==fingerprint) {
      old={id:prefix+'-'+(++state.seq),fingerprint};
      state.ids.set(el,old);
    }
    const id=old.id;
    state.seen.set(id,{node:el,fingerprint});
    controls.push({id,role,label});
    if (role==='textbox') details.push(label+' = '+tidy(el.value));
    if (role==='checkbox' || role==='radio') details.push(label+' = '+(el.checked?'checked':'unchecked'));
    if (role==='combobox') details.push(label+' = '+tidy(el.selectedOptions[0]?.text)+
        ' ['+Array.from(el.options).filter(o=>!o.matches(':disabled')).slice(0,20).map(o=>tidy(o.text)).join(' / ')+']');
    if (controls.length>=50) break;
  }
  return {text:clip([document.body?.innerText || '',...details].join('\n').trim(),8000), controls};
}
"""


class PrivateBrowser:
    """A one-use reader and controller. Operations run on one owner thread."""

    def __init__(self):
        self._owner = threading.get_ident()
        self._prefix = "b" + secrets.token_hex(6)
        self._job = self._temp = None
        self._session = self._world = self._frame = self._loader = None
        self._page = None
        self._serial = 0
        self._closed = False

    def _send(self, method, params=None, *, browser=False):
        self._serial += 1
        message = {"method": method, "id": self._serial, "params": params or {}}
        if not browser:
            message["sessionId"] = self._session
        self._job.send(message)
        return self._serial

    def _request(self, method, params=None, *, browser=False):
        seq = self._send(method, params, browser=browser)
        while True:
            event = self._job.receive()
            # A failed interception may arrive before Page.navigate returns.
            # Abort instead of waiting for a response that can no longer arrive.
            _check("error" not in event)
            if event.get("id") == seq:
                _check(browser or event.get("sessionId") == self._session)
                _check(isinstance(event.get("result"), dict))
                return event["result"]
            if not self._session or event.get("sessionId") != self._session:
                continue
            kind, data = event.get("method"), event.get("params", {})
            if kind == "Fetch.requestPaused":
                req_id = data["requestId"]
                if (
                    self._page is not None
                    and data["resourceType"] == "Document"
                    and data["request"]["url"] == _URL
                    and data["frameId"] == self._frame
                ):
                    payload, self._page = self._page, None
                    self._send(
                        "Fetch.fulfillRequest",
                        {
                            "requestId": req_id,
                            "responseCode": 200,
                            "body": payload,
                            "responseHeaders": [{"name": k, "value": v} for k, v in _HEADERS.items()],
                        },
                    )
                else:
                    self._send("Fetch.failRequest", {"requestId": req_id, "errorReason": "BlockedByClient"})
                    _check(data["resourceType"] != "Document", "NAVIGATION_BLOCKED")
            elif kind in ("Page.windowOpen", "Page.javascriptDialogOpening", "Inspector.targetCrashed"):
                raise PrivateBrowserError("NAVIGATION_BLOCKED")
            elif kind == "Page.frameNavigated" and self._loader:
                frame = data["frame"]
                _check(
                    frame["id"] == self._frame and frame["loaderId"] == self._loader and frame["url"] == _URL,
                    "NAVIGATION_BLOCKED",
                )

    @contextmanager
    def _guard(self, timeout):
        _check(not self._closed and self._owner == threading.get_ident() and self._job, "CLOSED")
        expired = threading.Event()

        def stop():
            expired.set()
            self._job.interrupt()

        timer = threading.Timer(timeout, stop)
        timer.daemon = True
        timer.start()
        try:
            try:
                yield
            finally:
                timer.cancel()
                timer.join()
                if expired.is_set():
                    raise PrivateBrowserError("TIMEOUT")
        except PrivateBrowserError as exc:
            if exc.code not in ("PRIVATE_BROWSER_TARGET_STALE", "PRIVATE_BROWSER_ACTION_INVALID"):
                self.close()
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            self.close()
            raise PrivateBrowserError("PROTOCOL_ERROR") from None

    def _start(self, payload):
        call = self._request
        version = call("Browser.getVersion", browser=True)
        _check(version["product"].startswith("Chrome/"), "UNAVAILABLE")
        call("Browser.setDownloadBehavior", {"behavior": "deny"}, browser=True)
        pages = [
            row for row in call("Target.getTargets", browser=True)["targetInfos"] if row["type"] == "page"
        ]
        _check(len(pages) == 1 and pages[0]["url"] == "about:blank", "UNAVAILABLE")
        self._session = call(
            "Target.attachToTarget", {"targetId": pages[0]["targetId"], "flatten": True}, browser=True
        )["sessionId"]
        call("Page.enable")
        self._frame = call("Page.getFrameTree")["frameTree"]["frame"]["id"]
        call(
            "Emulation.setDeviceMetricsOverride",
            {"width": _WIDTH, "height": _HEIGHT, "deviceScaleFactor": 1, "mobile": False},
        )
        call("Network.setBypassServiceWorker", {"bypass": True})
        call("Network.setCacheDisabled", {"cacheDisabled": True})
        call(
            "Network.emulateNetworkConditions",
            {"offline": True, "latency": 0, "downloadThroughput": 0, "uploadThroughput": 0},
        )
        call("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]})
        self._page = base64.b64encode(payload).decode("ascii")
        nav = call("Page.navigate", {"url": _URL})
        _check(self._page is None and not nav.get("errorText") and nav["frameId"] == self._frame)
        self._loader = nav["loaderId"]
        call("Network.setBlockedURLs", {"urls": ["*"]})
        self._check_frame()
        self._world = call("Page.createIsolatedWorld", {"frameId": self._frame, "worldName": "ASG controls"})[
            "executionContextId"
        ]

    def _check_frame(self):
        tree = self._request("Page.getFrameTree")["frameTree"]
        frame = tree["frame"]
        _check(
            frame["id"] == self._frame
            and frame["loaderId"] == self._loader
            and frame["url"] == _URL
            and not tree.get("childFrames"),
            "NAVIGATION_BLOCKED",
        )

    def _controls(self, action, target="", value=""):
        result = self._request(
            "Runtime.callFunctionOn",
            {
                "executionContextId": self._world,
                "functionDeclaration": _CONTROL,
                "arguments": [{"value": v} for v in (action, target, value, self._prefix)],
                "returnByValue": True,
                "userGesture": False,
                "silent": True,
            },
        )
        _check("exceptionDetails" not in result)
        obj = result["result"]["value"]
        if obj.get("error") in ("TARGET_STALE", "ACTION_INVALID"):
            raise PrivateBrowserError(obj["error"])
        return obj

    def _snapshot(self):
        self._check_frame()
        state = self._controls("read")
        while state.get("loading"):
            time.sleep(0.015)
            state = self._controls("read")
        data = self._request(
            "Page.captureScreenshot", {"format": "png", "fromSurface": True, "captureBeyondViewport": False}
        )["data"]
        png = base64.b64decode(data, validate=True)
        _check(
            png.startswith(b"\x89PNG\r\n\x1a\n") and png[16:24] == struct.pack(">II", _WIDTH, _HEIGHT),
            "CAPTURE_FAILED",
        )
        self._check_frame()
        return {
            "text": state["text"],
            "controls": state["controls"],
            "png": png,
            "width": _WIDTH,
            "height": _HEIGHT,
            "method": "CHROME_PRIVATE_PIPE",
        }

    def open(self, html: str) -> dict:
        _check(not self._closed and not self._job and self._owner == threading.get_ident(), "CLOSED")
        _check(
            type(html) is str and bool(html.strip()) and len(html) <= 512 * 1024 and "\x00" not in html,
            "PAGE_INVALID",
        )
        try:
            payload = html.encode("utf-8")
        except UnicodeError:
            raise PrivateBrowserError("PAGE_INVALID") from None
        _check(len(payload) <= 512 * 1024, "PAGE_INVALID")
        paths = _installed()
        _check(paths, "UNAVAILABLE")
        deadline = time.monotonic() + _BOOT_SECONDS
        _check(_STARTS.acquire(timeout=_BOOT_SECONDS), "TIMEOUT")
        try:
            self._temp = tempfile.TemporaryDirectory(prefix="asg-browser-")
            self._job = _BrowserJob(paths[0], Path(self._temp.name))
            with self._guard(max(0, deadline - time.monotonic())):
                self._start(payload)
                return self._snapshot()
        except PrivateBrowserError:
            self.close()
            raise
        except (OSError, ValueError, RuntimeError):
            self.close()
            raise PrivateBrowserError("UNAVAILABLE") from None
        finally:
            _STARTS.release()

    def _apply(self, action, target="", text=""):
        _check(
            type(target) is str
            and type(text) is str
            and len(text) <= 4096
            and "\0" not in text
            and not re.search(r"[\ud800-\udfff]", text),
            "ACTION_INVALID",
        )
        if action != "read":
            _check(len(target) <= 48 and re.fullmatch(self._prefix + r"-[1-9][0-9]*", target), "TARGET_STALE")
        with self._guard(_ACTION_SECONDS):
            if action != "read":
                self._check_frame()
                _check(self._controls(action, target, text).get("ok"))
            return self._snapshot()

    def read(self) -> dict:
        return self._apply("read")

    def click(self, target: str) -> dict:
        return self._apply("click", target)

    def fill(self, target: str, text: str) -> dict:
        return self._apply("fill", target, text)

    def close(self):
        if self._closed and not self._temp:
            return
        self._closed = True
        self._page = None
        if self._job:
            # Let Chromium close its files before the job reaps every child.
            # The watchdog also covers an unresponsive browser's pipe.
            timer = threading.Timer(0.75, self._job.interrupt)
            timer.daemon = True
            timer.start()
            try:
                if _winapi.WaitForSingleObject(self._job.process, 0):
                    self._send("Browser.close", browser=True)
                    _winapi.WaitForSingleObject(self._job.process, 600)
            except OSError:
                pass
            finally:
                timer.cancel()
                timer.join()
                self._job.close()
                self._job = None
        if self._temp:
            # On Windows, file mappings may take a few seconds to be released
            # after the last process exits. Retry only this unique private tree.
            deadline = time.monotonic() + 10
            pause = 0.05
            while True:
                try:
                    self._temp.cleanup()
                    self._temp = None
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline or getattr(exc, "winerror", None) not in (5, 32, 145):
                        raise PrivateBrowserError("CLEANUP_FAILED") from None
                    time.sleep(pause)
                    pause = min(0.75, pause * 2)
