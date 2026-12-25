# Harper qutebrowser injection proof of concept

Small proof that a Python qutebrowser extension can:

1. be discovered by qutebrowser's extension loader,
2. get the current tab's `QWebEnginePage`, and
3. insert a `QWebEngineScript` at `DocumentCreation`.

## Files

- `register.py` — adds `extensions/` to `qutebrowser.components.__path__` so
  qutebrowser's regular extension loader imports `harper_poc.py` during
  `loader.load_components()`. It must be sourced from `config.py` (which runs
  before the loader). Helper `.py` files stay outside `extensions/` because the
  loader imports every module it finds on the extended path.
- `extensions/harper_poc.py` — the extension module. `@hook.init()` attaches to
  existing windows/tabs and remembers future windows/tabs so each
  `QWebEnginePage` gets the script at `DocumentCreation`. It also registers
  `:harper-poc-inject`, which demonstrates obtaining the current tab's page
  from a command and installing the same script manually.
- `extensions/harper_poc.js` — injected payload. It records `document.readyState` at
  DocumentCreation (`loading`) and adds a `<meta name="harper-poc">` marker on
  `DOMContentLoaded` for verification.
- `test_config.py`, `test.html` — isolated test setup.

## Registration in normal qutebrowser config

Add to your `config.py` (or `programs.qutebrowser.extraConfig`):

```python
config.source(
    "/home/elf-pavlik/nixos/quitebrowser-ext/harper/register.py"
)
```

Restart qutebrowser completely after changing `config.py`. The script is
injected into existing tabs on the next navigation/reload and into new tabs at
document creation. `:harper-poc-inject` installs it on the current tab
immediately (effective on the next load).

## Isolated test

```bash
cd /home/elf-pavlik/nixos/quitebrowser-ext/harper
python3 -m http.server 8765 &
QTWEBENGINE_REMOTE_DEBUGGING=127.0.0.1:9223 \
  qutebrowser --basedir /tmp/harper-poc-test \
  --config-py "$PWD/test_config.py" \
  --nowindow http://127.0.0.1:8765/test.html &
sleep 5
curl -s http://127.0.0.1:9223/json/list
```

The DevTools target title should start with `HARPER-POC-OK` and contain
`"injectionPoint":"DocumentCreation"` plus `"readyStateAtInjection":"loading"`.

## Notes for reusing Harper JS

- `ApplicationWorld` is qutebrowser's isolated content-script world. It shares
  the DOM but not page globals. Switch `script.setWorldId(...)` to `MainWorld`
  only if Harper's components require page JavaScript objects.
- `setRunsOnSubFrames(True)` is enabled because content scripts normally run in
  frames too; adjust if Harper should only run in the top frame.
- Accessing `QWebEnginePage` via `tab._widget.page()` is the only private
  qutebrowser API used here. `qutebrowser.api` does not yet expose pages (or
  third-party extension loading officially). If the PoC becomes more than a
  PoC, a small wrapper/upstream accessor would make that boundary cleaner.
- The loader-based registration (`components.__path__`) relies on qutebrowser
  internals but keeps `@hook.init`, `@cmdutils.register`, and the rest of the
  extension hooks working exactly like built-in components.
