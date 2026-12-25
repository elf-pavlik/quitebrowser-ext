"""ActivityWatch web watcher integration for qutebrowser.

Mirrors the bucket/event schema and heartbeat behavior of ActivityWatch's
aw-watcher-web browser extension, but observes qutebrowser tabs directly via
qutebrowser's Python extension API. qutebrowser cannot run WebExtensions, so
heartbeats are sent to aw-server over HTTP from a background worker thread.

Tracked event data (web.tab.current, bucket aw-watcher-web-<browser>_<host>):
  url, title, audible, incognito, tabCount and optional profile

Configuration is read from the environment at extension startup:
  ACTIVITYWATCH_BASE_URL          default http://127.0.0.1:5600
  ACTIVITYWATCH_API_KEY           optional bearer token
  ACTIVITYWATCH_BROWSER           default qutebrowser
  ACTIVITYWATCH_HOSTNAME          default detected from /api/0/info
  ACTIVITYWATCH_PROFILE           optional profile field
  ACTIVITYWATCH_HEARTBEAT_INTERVAL  default 60 (seconds)
"""

from __future__ import annotations

import functools
import json
import os
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from qutebrowser.api import apitypes, hook
from qutebrowser.misc import objects
from qutebrowser.qt import sip
from qutebrowser.qt.core import QTimer
from qutebrowser.utils import log, objreg

DEFAULT_BASE_URL = "http://127.0.0.1:5600"
DEFAULT_BROWSER = "qutebrowser"
DEFAULT_INTERVAL = 60
PULSETIME_EXTRA = 20
CLIENT_NAME = "aw-client-web"
BUCKET_TYPE = "web.tab.current"


@dataclass(frozen=True)
class Settings:
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    browser: str = DEFAULT_BROWSER
    hostname: Optional[str] = None
    profile: Optional[str] = None
    interval: int = DEFAULT_INTERVAL

    @property
    def pulsetime(self) -> int:
        return self.interval + PULSETIME_EXTRA

    @classmethod
    def from_env(cls) -> "Settings":
        base_url = os.environ.get("ACTIVITYWATCH_BASE_URL", DEFAULT_BASE_URL).strip()
        if not base_url:
            base_url = DEFAULT_BASE_URL

        browser = os.environ.get("ACTIVITYWATCH_BROWSER", DEFAULT_BROWSER).strip()
        if not browser:
            browser = DEFAULT_BROWSER

        hostname = os.environ.get("ACTIVITYWATCH_HOSTNAME", "").strip() or None
        profile = os.environ.get("ACTIVITYWATCH_PROFILE", "").strip() or None
        api_key = os.environ.get("ACTIVITYWATCH_API_KEY", "").strip()

        raw_interval = os.environ.get(
            "ACTIVITYWATCH_HEARTBEAT_INTERVAL", str(DEFAULT_INTERVAL)
        )
        try:
            interval = int(raw_interval)
        except ValueError:
            interval = DEFAULT_INTERVAL
        if interval < 1:
            interval = DEFAULT_INTERVAL

        return cls(
            base_url=base_url.rstrip("/"),
            api_key=api_key,
            browser=browser,
            hostname=hostname,
            profile=profile,
            interval=interval,
        )


def decode_url(url: str) -> str:
    """Decode a punycode hostname like aw-watcher-web's decodeURL()."""
    try:
        parts = urllib.parse.urlsplit(url)
        hostname = parts.hostname
        if not hostname or "xn--" not in hostname:
            return url
        decoded_hostname = hostname.encode("ascii").decode("idna")
        userinfo = ""
        if parts.username is not None:
            userinfo = parts.username
            if parts.password is not None:
                userinfo += ":" + parts.password
            userinfo += "@"
        port = f":{parts.port}" if parts.port is not None else ""
        netloc = f"{userinfo}{decoded_hostname}{port}"
        return urllib.parse.urlunsplit(
            (parts.scheme, netloc, parts.path, parts.query, parts.fragment)
        )
    except (UnicodeError, ValueError):
        return url


def format_timestamp(timestamp: datetime) -> str:
    """Format a datetime like JavaScript's Date.toISOString()."""
    return (
        timestamp.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def make_bucket_id(browser: str, hostname: Optional[str]) -> str:
    bucket_id = f"aw-watcher-web-{browser}"
    if hostname:
        bucket_id += f"_{hostname}"
    return bucket_id


def _retry(action, *, attempts: int = 3, base_delay: float = 0.5):
    """Retry an action a few times with a small backoff."""
    for attempt in range(attempts):
        try:
            return action()
        except Exception:
            if attempt == attempts - 1:
                raise
            time.sleep(base_delay * (2**attempt))


class HeartbeatWorker:
    """Serialize ActivityWatch heartbeats in a background thread."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._queue: "queue.Queue[Optional[tuple[datetime, dict[str, Any]]]]" = (
            queue.Queue()
        )
        self._thread: Optional[threading.Thread] = None
        self._previous: Optional[dict[str, Any]] = None
        self._bucket_id: Optional[str] = None
        self._hostname_known = settings.hostname is not None
        self._hostname = settings.hostname

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, name="activitywatch-heartbeat", daemon=True
        )
        self._thread.start()

    def submit(self, timestamp: datetime, data: dict[str, Any]) -> None:
        self._queue.put((timestamp, data))

    def stop(self) -> None:
        self._queue.put(None)
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            timestamp, data = item
            try:
                self._process(timestamp, data)
            except Exception as exc:
                log.extensions.warning(
                    "activitywatch: heartbeat processing failed: %s", exc
                )

    def _process(self, timestamp: datetime, data: dict[str, Any]) -> None:
        bucket_id = self._ensure_bucket()
        if bucket_id is not None:
            previous = self._previous
            if previous is not None and previous != data:
                self._send_event_with_retries(
                    bucket_id,
                    timestamp - timedelta(milliseconds=1),
                    previous,
                )
            self._send_event_with_retries(bucket_id, timestamp, data)
        # Match aw-watcher-web: remember the latest data even when delivery
        # fails, so the next heartbeat transitions from the latest snapshot.
        self._previous = data

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[dict[str, Any]] = None,
        *,
        timeout: float = 10.0,
    ) -> Any:
        url = f"{self._settings.base_url}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self._settings.api_key:
            headers["Authorization"] = f"Bearer {self._settings.api_key}"
        request = urllib.request.Request(
            url, data=data, headers=headers, method=method
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
        if not body:
            return None
        return json.loads(body.decode("utf-8"))

    def _resolve_hostname(self) -> Optional[str]:
        if self._hostname_known:
            return self._hostname
        info = self._request("GET", "/api/0/info")
        hostname = info.get("hostname") if isinstance(info, dict) else None
        if isinstance(hostname, str) and hostname:
            self._hostname = hostname
        else:
            self._hostname = None
        self._hostname_known = True
        return self._hostname

    def _ensure_bucket(self) -> Optional[str]:
        if self._bucket_id is not None:
            return self._bucket_id

        def attempt() -> str:
            hostname = self._resolve_hostname()
            bucket_id = make_bucket_id(self._settings.browser, hostname)
            payload = {
                "client": CLIENT_NAME,
                "type": BUCKET_TYPE,
                "hostname": hostname or "unknown",
            }
            encoded = urllib.parse.quote(bucket_id, safe="")
            try:
                self._request("POST", f"/api/0/buckets/{encoded}", payload)
            except urllib.error.HTTPError as exc:
                # aw-server answers 304 when the bucket already exists.
                if exc.code != 304:
                    raise
            return bucket_id

        try:
            self._bucket_id = _retry(attempt)
            log.extensions.debug(
                "activitywatch: using bucket %s", self._bucket_id
            )
            return self._bucket_id
        except Exception as exc:
            log.extensions.warning(
                "activitywatch: could not ensure bucket: %s", exc
            )
            return None

    def _send_event_with_retries(
        self, bucket_id: str, timestamp: datetime, data: dict[str, Any]
    ) -> bool:
        payload = {
            "timestamp": format_timestamp(timestamp),
            "duration": 0,
            "data": data,
        }
        encoded = urllib.parse.quote(bucket_id, safe="")
        path = (
            f"/api/0/buckets/{encoded}/heartbeat"
            f"?pulsetime={self._settings.pulsetime}"
        )
        try:
            _retry(lambda: self._request("POST", path, payload))
            return True
        except Exception as exc:
            log.extensions.warning(
                "activitywatch: failed to send heartbeat: %s", exc
            )
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
                # The bucket disappeared (e.g. server data was reset).
                self._bucket_id = None
            return False


_settings: Optional[Settings] = None
_worker: Optional[HeartbeatWorker] = None
_timer: Optional[QTimer] = None
_attached_windows: set[int] = set()
_attached_tabs: set[tuple[int, int]] = set()
_active_win_id: Optional[int] = None
_last_submitted: Optional[dict[str, Any]] = None


def _window_by_id(win_id: Optional[int]):
    if win_id is None:
        return None
    window = objreg.window_registry.get(win_id)
    if window is None or sip.isdeleted(window):
        return None
    return window


def _active_window():
    try:
        window = objreg.last_focused_window()
    except objreg.NoWindow:
        return None
    if sip.isdeleted(window):
        return None
    return window


def _tab_count() -> int:
    count = 0
    for window in list(objreg.window_registry.values()):
        if sip.isdeleted(window):
            continue
        try:
            count += window.tabbed_browser.widget.count()
        except (AttributeError, RuntimeError):
            continue
    return count


def _snapshot(window=None, tab=None) -> Optional[dict[str, Any]]:
    if window is None:
        window = _active_window()
    if window is None or sip.isdeleted(window):
        return None
    tabbed_browser = getattr(window, "tabbed_browser", None)
    if tabbed_browser is None:
        return None

    if tab is None:
        try:
            tab = tabbed_browser.widget.currentWidget()
        except RuntimeError:
            return None
    if tab is None or sip.isdeleted(tab):
        return None

    try:
        url = tab.url().toString()
        title = tab.title()
    except (AttributeError, RuntimeError):
        return None
    if not url or not title:
        return None

    try:
        audible = bool(tab.audio.is_recently_audible())
    except (AttributeError, RuntimeError):
        audible = False
    incognito = bool(getattr(tab, "is_private", False))

    data: dict[str, Any] = {
        "url": decode_url(url),
        "title": title,
        "audible": audible,
        "incognito": incognito,
        "tabCount": _tab_count(),
    }
    if _settings is not None and _settings.profile:
        data["profile"] = _settings.profile
    return data


def _trigger(reason: str = "", window=None, tab=None) -> None:
    global _last_submitted
    if _worker is None:
        return
    try:
        data = _snapshot(window=window, tab=tab)
    except Exception as exc:
        log.extensions.warning("activitywatch: could not snapshot tab: %s", exc)
        return
    if data is None:
        return
    # Multiple startup/navigation signals often describe the same tab state.
    # The periodic timer must still send its pulse, but event-triggered
    # duplicates can be collapsed.
    if reason != "timer" and data == _last_submitted:
        return
    _last_submitted = data
    log.extensions.debug(
        "activitywatch: heartbeat (%s): %s", reason, data.get("url")
    )
    _worker.submit(datetime.now(timezone.utc), data)


def _is_active_tab(win_id: int, tab) -> bool:
    window = _window_by_id(win_id)
    if window is None:
        return False
    try:
        if window.tabbed_browser.widget.currentWidget() is not tab:
            return False
    except (AttributeError, RuntimeError):
        return False
    active = _active_window()
    return active is None or active is window


def _on_tab_url_changed(win_id: int, tab, _url=None) -> None:
    if _is_active_tab(win_id, tab):
        _trigger("url-changed", window=_window_by_id(win_id), tab=tab)


def _on_tab_title_changed(win_id: int, tab, _title=None) -> None:
    if _is_active_tab(win_id, tab):
        _trigger("title-changed", window=_window_by_id(win_id), tab=tab)


def _on_tab_audible_changed(win_id: int, tab, _audible=None) -> None:
    if _is_active_tab(win_id, tab):
        _trigger("audible-changed", window=_window_by_id(win_id), tab=tab)


def _connect_tab(win_id: int, tab) -> None:
    key = (win_id, getattr(tab, "tab_id", id(tab)))
    if key in _attached_tabs:
        return
    _attached_tabs.add(key)
    tab.url_changed.connect(
        functools.partial(_on_tab_url_changed, win_id, tab)
    )
    tab.title_changed.connect(
        functools.partial(_on_tab_title_changed, win_id, tab)
    )
    try:
        tab.audio.recently_audible_changed.connect(
            functools.partial(_on_tab_audible_changed, win_id, tab)
        )
    except (AttributeError, RuntimeError):
        pass


def _on_current_tab_changed(win_id: int, tab) -> None:
    window = _window_by_id(win_id)
    if window is None:
        return
    _connect_tab(win_id, tab)
    _trigger("tab-activated", window=window, tab=tab)


def _on_new_tab(win_id: int, tab, _index) -> None:
    _connect_tab(win_id, tab)
    window = _window_by_id(win_id)
    if window is None:
        return
    try:
        if window.tabbed_browser.widget.currentWidget() is tab:
            _trigger("new-tab", window=window, tab=tab)
    except RuntimeError:
        return


def _attach_window(window) -> None:
    if window is None or sip.isdeleted(window):
        return
    win_id = getattr(window, "win_id", None)
    if win_id is None or win_id in _attached_windows:
        return
    tabbed_browser = getattr(window, "tabbed_browser", None)
    if tabbed_browser is None:
        return
    _attached_windows.add(win_id)
    tabbed_browser.current_tab_changed.connect(
        functools.partial(_on_current_tab_changed, win_id)
    )
    tabbed_browser.new_tab.connect(
        functools.partial(_on_new_tab, win_id)
    )
    try:
        for index in range(tabbed_browser.widget.count()):
            tab = tabbed_browser.widget.widget(index)
            if tab is not None:
                _connect_tab(win_id, tab)
    except RuntimeError:
        pass


def _on_focus_changed(_old, new) -> None:
    global _active_win_id
    if new is None:
        return
    try:
        window = new.window()
    except (AttributeError, RuntimeError):
        return
    if window is None or sip.isdeleted(window):
        return
    win_id = getattr(window, "win_id", None)
    if win_id is None or win_id not in objreg.window_registry:
        return
    if win_id == _active_win_id:
        return
    _active_win_id = win_id
    # qutebrowser updates last-focused-main-window in its own focusChanged
    # slot; defer so objreg/active tab state is settled before snapshotting.
    QTimer.singleShot(0, functools.partial(_trigger, "focus", window))


def _attach_existing_and_send() -> None:
    for window in list(objreg.window_registry.values()):
        _attach_window(window)
    QTimer.singleShot(0, functools.partial(_trigger, "startup"))


def _shutdown() -> None:
    global _timer, _worker
    timer = _timer
    _timer = None
    if timer is not None:
        timer.stop()
    worker = _worker
    _worker = None
    if worker is not None:
        worker.stop()


@hook.init()
def init(_context: apitypes.InitContext) -> None:
    """Start the heartbeat worker and attach to windows/tabs."""
    global _settings, _worker, _timer
    _settings = Settings.from_env()
    _worker = HeartbeatWorker(_settings)
    _worker.start()

    app = objects.qapp
    app.aboutToQuit.connect(_shutdown)
    app.new_window.connect(_attach_window)
    app.focusChanged.connect(_on_focus_changed)

    _timer = QTimer()
    _timer.setInterval(_settings.interval * 1000)
    _timer.timeout.connect(functools.partial(_trigger, "timer"))
    _timer.start()

    QTimer.singleShot(0, _attach_existing_and_send)
