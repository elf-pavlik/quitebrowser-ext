"""Proof-of-concept qutebrowser extension for early Harper script injection.

The module is discovered by qutebrowser's normal extension loader as
``qutebrowser.components.harper_poc`` after ``register.py`` adds this directory
to ``qutebrowser.components.__path__``.

It demonstrates:
  * registering a Python qutebrowser extension (``@hook.init`` + a command),
  * getting the current tab's ``QWebEnginePage``, and
  * inserting a ``QWebEngineScript`` at ``DocumentCreation``.
"""

from pathlib import Path

from qutebrowser.api import apitypes, cmdutils, hook, message
from qutebrowser.misc import objects
from qutebrowser.qt.core import QTimer
from qutebrowser.qt.webenginecore import QWebEngineScript
from qutebrowser.utils import log, objreg, usertypes

SCRIPT_NAME = "harper-poc"
SCRIPT_PATH = Path(__file__).with_name("harper_poc.js")
_attached_windows: set[int] = set()


def _get_page(tab: apitypes.Tab):
    """Return the QtWebEngine page backing the given tab.

    qutebrowser's public tab API does not expose the page, so this proof of
    concept reaches through the WebEngineTab's ``_widget``. For real extension
    work, a small API addition (or upstreaming a page accessor) would avoid
    relying on that private attribute.
    """
    if getattr(tab, "backend", None) != usertypes.Backend.QtWebEngine:
        raise RuntimeError("Harper PoC requires a QtWebEngine tab")
    widget = getattr(tab, "_widget", None)
    if widget is None:
        raise RuntimeError("Tab has no WebEngine widget")
    page = widget.page()
    if page is None:
        raise RuntimeError("Tab has no QWebEnginePage")
    return page


def _remove_existing_script(page) -> None:
    scripts = page.scripts()
    # Qt 6 returns a list from find(); Qt 5 has findScript().
    if hasattr(scripts, "find"):
        existing = list(scripts.find(SCRIPT_NAME))
    else:
        existing = []
        script = scripts.findScript(SCRIPT_NAME)
        if not script.isNull():
            existing.append(script)
    for script in existing:
        scripts.remove(script)


def install_on_page(page) -> None:
    """Insert the Harper PoC QWebEngineScript at DocumentCreation."""
    _remove_existing_script(page)

    script = QWebEngineScript()
    script.setName(SCRIPT_NAME)
    script.setSourceCode(SCRIPT_PATH.read_text(encoding="utf-8"))
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    # ApplicationWorld is qutebrowser's equivalent of an extension's isolated
    # content-script world: it shares the DOM but not page JS globals. Switch to
    # MainWorld only if a component genuinely needs to share page JS objects.
    script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
    script.setRunsOnSubFrames(True)

    page.scripts().insert(script)
    log.extensions.debug(
        "harper_poc: inserted %r at DocumentCreation into %r (%s)",
        SCRIPT_NAME,
        page,
        page.url().toString(),
    )


def _install_on_tab(tab) -> bool:
    try:
        install_on_page(_get_page(tab))
    except Exception as exc:  # A failing tab must not break qutebrowser startup.
        log.extensions.warning("harper_poc: could not install on tab: %s", exc)
        return False
    return True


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
    """Attach to existing windows/tabs and all future ones."""
    app = objects.qapp
    app.new_window.connect(_attach_window)
    # At hook.init() time the main window has not been created yet. Defer one
    # event-loop turn so session/startup windows exist, then cover their tabs.
    QTimer.singleShot(
        0,
        lambda: [
            _attach_window(window)
            for window in list(objreg.window_registry.values())
        ],
    )


@cmdutils.register(name="harper-poc-inject")
@cmdutils.argument("tab", value=cmdutils.Value.cur_tab)
def harper_poc_inject(tab: apitypes.Tab) -> None:
    """Install the Harper PoC script on the current tab's QWebEnginePage.

    The script runs at DocumentCreation on the next navigation or reload.
    """
    try:
        page = _get_page(tab)
    except RuntimeError as exc:
        raise cmdutils.CommandError(str(exc))
    install_on_page(page)
    message.info(
        "Harper PoC script installed on {}; reload or navigate to run it.".format(
            page.url().toString() or "about:blank"
        )
    )
