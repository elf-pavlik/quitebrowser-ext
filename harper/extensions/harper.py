"""Harper grammar checker integration for qutebrowser.

The visible page gets Harper's host-agnostic lint-framework UI plus an adapted
version of the Chrome extension's target scanner. Linting itself runs in a
Node worker using harper.js + WebAssembly, because page CSP often forbids WASM
compilation inside the inspected page. A Qt WebChannel connects the page script
to this Python extension, which serializes lint requests to the worker.
"""

import getpass
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Optional

from qutebrowser.api import apitypes, cmdutils, hook, message
from qutebrowser.misc import objects
from qutebrowser.qt import sip
from qutebrowser.qt.core import QFile, QIODevice, QObject, QTimer, pyqtSignal, pyqtSlot
from qutebrowser.qt.webenginecore import QWebEngineScript

from qutebrowser.utils import log, objreg, usertypes

try:
    from PyQt6.QtWebChannel import QWebChannel
except ImportError:
    try:
        from PySide6.QtWebChannel import QWebChannel
    except ImportError:  # pragma: no cover - depends on Qt packaging
        QWebChannel = None  # type: ignore[assignment,misc]


HERE = Path(__file__).resolve().parent
PAGE_JS_PATH = HERE / "harper_page.js"
WORKER_JS_PATH = HERE / "harper_worker.mjs"
_WORLD = int(QWebEngineScript.ScriptWorldId.ApplicationWorld)

_qwebchannel_js: Optional[str] = None
_worker: Optional["WorkerClient"] = None
_contexts: dict[int, "PageContext"] = {}
_pending: dict[str, "PageContext"] = {}
_attached_windows: set[int] = set()


def _read_qwebchannel_js() -> str:
    global _qwebchannel_js
    if _qwebchannel_js is None:
        resource = QFile(":/qtwebchannel/qwebchannel.js")
        if not resource.open(QIODevice.OpenModeFlag.ReadOnly):
            raise RuntimeError("Cannot open Qt's qwebchannel.js resource")
        try:
            _qwebchannel_js = bytes(resource.readAll()).decode("utf-8")
        finally:
            resource.close()
    return _qwebchannel_js


class WorkerClient(QObject):
    """Long-lived Node process running harper.js (WASM off the page)."""

    line_received = pyqtSignal(str)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._proc: Optional[subprocess.Popen[str]] = None

    @staticmethod
    def _find_node() -> Optional[str]:
        configured = os.environ.get("HARPER_NODE")
        if configured:
            return configured
        found = shutil.which("node")
        if found:
            return found
        candidates = [
            os.path.expanduser("~/.nix-profile/bin/node"),
            f"/etc/profiles/per-user/{getpass.getuser()}/bin/node",
        ]
        for candidate in candidates:
            if os.path.exists(candidate):
                return candidate
        return None

    def start(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        node = self._find_node()
        if node is None:
            log.extensions.error(
                "harper: node executable not found (set HARPER_NODE or install nodejs)"
            )
            return False
        if not WORKER_JS_PATH.is_file():
            log.extensions.error("harper: worker script missing at %s", WORKER_JS_PATH)
            return False
        try:
            self._proc = subprocess.Popen(
                [node, str(WORKER_JS_PATH)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except OSError as exc:
            log.extensions.error("harper: could not start node worker: %s", exc)
            return False

        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        return True

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            line = line.strip()
            if line:
                self.line_received.emit(line)

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        for line in proc.stderr:
            line = line.rstrip()
            if line:
                log.extensions.warning("harper worker: %s", line)

    def request(self, request_id: str, text: str, options_json: str) -> bool:
        if self._proc is None or self._proc.poll() is not None:
            return False
        try:
            options = json.loads(options_json) if options_json else {}
        except json.JSONDecodeError:
            options = {}
        payload = {"id": request_id, "text": text, "options": options}
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError):
            return False
        return True

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None or proc.poll() is not None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


class PageContext:
    def __init__(self, page, channel, bridge) -> None:
        self.page = page
        self.channel = channel
        self.bridge = bridge

    def deliver(self, raw_line: str) -> None:
        if sip.isdeleted(self.page):
            return
        try:
            self.page.runJavaScript(
                f"window.__harperDeliver({json.dumps(raw_line)})",
                _WORLD,
            )
        except Exception as exc:
            log.extensions.warning("harper: failed to deliver lint result: %s", exc)


class HarperBridge(QObject):
    """Exposed to the page as ``channel.objects.harperBridge``."""

    def __init__(self, page_key: int, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._page_key = page_key

    @pyqtSlot(str, str, str)
    def requestLint(self, request_id: str, text: str, options_json: str) -> None:
        context = _contexts.get(self._page_key)
        if context is None or sip.isdeleted(context.page):
            return
        if _worker is None or not _worker.request(request_id, text, options_json):
            context.deliver(
                json.dumps(
                    {
                        "id": request_id,
                        "ok": False,
                        "error": "Harper worker is not available",
                    }
                )
            )
            return
        _pending[request_id] = context


def _on_worker_line(line: str) -> None:
    try:
        message_data = json.loads(line)
    except json.JSONDecodeError:
        log.extensions.warning("harper: invalid worker output: %r", line[:200])
        return

    kind = message_data.get("kind")
    if kind == "ready":
        log.extensions.debug("harper worker ready")
        return
    if kind == "fatal":
        log.extensions.error("harper worker failed: %s", message_data.get("error"))
        return

    request_id = message_data.get("id")
    if request_id is None:
        return
    context = _pending.pop(str(request_id), None)
    if context is not None:
        context.deliver(line)


def _get_page(tab: apitypes.Tab):
    if getattr(tab, "backend", None) != usertypes.Backend.QtWebEngine:
        raise RuntimeError("Harper requires a QtWebEngine tab")
    widget = getattr(tab, "_widget", None)
    if widget is None:
        raise RuntimeError("Tab has no WebEngine widget")
    page = widget.page()
    if page is None:
        raise RuntimeError("Tab has no QWebEnginePage")
    return page


def _remove_script(page, name: str) -> None:
    scripts = page.scripts()
    if hasattr(scripts, "find"):
        existing = list(scripts.find(name))
    else:
        existing = []
        script = scripts.findScript(name)
        if not script.isNull():
            existing.append(script)
    for script in existing:
        scripts.remove(script)


def _insert_script(page, name: str, source: str) -> None:
    _remove_script(page, name)
    script = QWebEngineScript()
    script.setName(name)
    script.setSourceCode(source)
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
    # QWebChannel's transport is injected only into the top-level frame.
    script.setRunsOnSubFrames(False)
    page.scripts().insert(script)


def _forget_context(page_key: int) -> None:
    _contexts.pop(page_key, None)
    stale = [request_id for request_id, ctx in _pending.items() if id(ctx.page) == page_key]
    for request_id in stale:
        _pending.pop(request_id, None)


def _install_page(page) -> bool:
    if QWebChannel is None:
        log.extensions.error("harper: PyQt6/PySide6 QtWebChannel is unavailable")
        return False
    page_key = id(page)
    if page_key in _contexts:
        return True
    if not PAGE_JS_PATH.is_file():
        log.extensions.error("harper: page bundle missing at %s", PAGE_JS_PATH)
        return False

    channel = QWebChannel(page)
    bridge = HarperBridge(page_key, channel)
    channel.registerObject("harperBridge", bridge)
    page.setWebChannel(channel, _WORLD)
    _contexts[page_key] = PageContext(page, channel, bridge)
    page.destroyed.connect(lambda *_: _forget_context(page_key))

    _insert_script(page, "harper-qwebchannel", _read_qwebchannel_js())
    _insert_script(page, "harper-page", PAGE_JS_PATH.read_text(encoding="utf-8"))
    log.extensions.debug(
        "harper: installed on page %r (%s)", page, page.url().toString()
    )
    return True


def _install_on_tab(tab) -> None:
    try:
        _install_page(_get_page(tab))
    except Exception as exc:
        log.extensions.debug("harper: could not install on tab: %s", exc)


def _on_new_tab(tab, _index) -> None:
    _install_on_tab(tab)


def _attach_window(window) -> None:
    win_id = getattr(window, "win_id", id(window))
    if win_id in _attached_windows:
        return
    _attached_windows.add(win_id)
    tabbed_browser = window.tabbed_browser
    tabbed_browser.new_tab.connect(_on_new_tab)
    widget = tabbed_browser.widget
    for index in range(widget.count()):
        tab = widget.widget(index)
        if tab is not None:
            _install_on_tab(tab)


@hook.init()
def init(_context: apitypes.InitContext) -> None:
    """Start the worker and attach to existing/future windows and tabs."""
    global _worker
    if QWebChannel is None:
        log.extensions.error("harper: QtWebChannel Python bindings unavailable")
        return

    _worker = WorkerClient()
    _worker.line_received.connect(_on_worker_line)
    _worker.start()
    objects.qapp.aboutToQuit.connect(_shutdown_worker)

    app = objects.qapp
    app.new_window.connect(_attach_window)
    QTimer.singleShot(
        0,
        lambda: [
            _attach_window(window)
            for window in list(objreg.window_registry.values())
        ],
    )


def _shutdown_worker() -> None:
    if _worker is not None:
        _worker.stop()


@cmdutils.register(name="harper-inject")
@cmdutils.argument("tab", value=cmdutils.Value.cur_tab)
def harper_inject(tab: apitypes.Tab) -> None:
    """Install Harper on the current tab's QWebEnginePage.

    Normally every tab gets Harper automatically; this is useful after a page
    was open before the extension was enabled. The page needs a reload.
    """
    try:
        page = _get_page(tab)
    except RuntimeError as exc:
        raise cmdutils.CommandError(str(exc))
    if not _install_page(page):
        raise cmdutils.CommandError("Could not install Harper in this page")
    message.info(
        "Harper installed on {}; reload the page to run it.".format(
            page.url().toString() or "about:blank"
        )
    )
