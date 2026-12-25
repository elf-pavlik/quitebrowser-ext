# ActivityWatch for qutebrowser

A qutebrowser extension that reports the active qutebrowser tab to
[ActivityWatch](https://github.com/ActivityWatch/activitywatch), providing the
same browser-watcher event stream as ActivityWatch's Chromium and Firefox
extension ([aw-watcher-web](https://github.com/ActivityWatch/aw-watcher-web)).

qutebrowser cannot load WebExtensions, so this reuses the ActivityWatch
**bucket/event contract and heartbeat behavior** rather than its browser
extension code:

- Bucket id: `aw-watcher-web-<browser>_<hostname>` (default browser
  `qutebrowser`; hostname comes from `GET /api/0/info`, like aw-watcher-web).
- Bucket type: `web.tab.current`, client `aw-client-web`.
- Event data: `url`, `title`, `audible`, `incognito`, `tabCount`, plus optional
  `profile` and punycode hostname decoding.
- Heartbeats: every 60 seconds and on tab activation, URL/title/audible changes,
  and window focus changes. On data changes, the previous event is closed at
  `now - 1ms` before sending the new data, using `pulsetime = interval + 20`.
- Sends to `http://127.0.0.1:5600` (aw-server) from a background thread, with
  retries and automatic bucket creation (`304` treated as already existing).

## Files

- `register.py` — adds `extensions/` to `qutebrowser.components.__path__` so
  qutebrowser's normal extension loader imports
  `extensions/activitywatch.py`. Source it from `config.py`:

  ```python
  config.source(
      "/path/to/quitebrowser-ext/activitywatch/register.py"
  )
  ```

- `extensions/activitywatch.py` — Python extension using qutebrowser's tab,
  window, and audio APIs; no extra Python packages or Node runtime needed.
- `aw-webui-qutebrowser.patch` — adds qutebrowser's Wayland app id
  (`org.qutebrowser.qutebrowser`) and process name to aw-webui's browser
  allowlist and regex so aw-webui includes the qutebrowser bucket in browser
  views. The NixOS config builds patched aw-webui and serves it via
  `aw-server --webpath`.

## Configuration

Defaults work with the NixOS `services.activitywatch` setup (aw-server on
`127.0.0.1:5600`). Optional environment overrides:

- `ACTIVITYWATCH_BASE_URL` (default `http://127.0.0.1:5600`)
- `ACTIVITYWATCH_API_KEY` (optional `Authorization: Bearer ...` token)
- `ACTIVITYWATCH_BROWSER` (default `qutebrowser`)
- `ACTIVITYWATCH_HOSTNAME` (default from aw-server `/api/0/info`)
- `ACTIVITYWATCH_PROFILE` (optional `data.profile` field)
- `ACTIVITYWATCH_HEARTBEAT_INTERVAL` (seconds, default `60`)

## NixOS / home-manager

`home.nix` sources the extension from the `quitebrowser-ext` flake input:

```nix
programs.qutebrowser.extraConfig = ''
  config.source("${inputs.quitebrowser-ext}/activitywatch/register.py");
'';
```

The NixOS/home-manager setup also builds a patched aw-webui with
`aw-webui-qutebrowser.patch` and passes it to `aw-server` as `--webpath` so
upstream aw-webui recognizes the qutebrowser bucket.

## Isolated test

Use a temporary `--basedir` and point the extension at a test aw-server (or
`ACTIVITYWATCH_BASE_URL` to a mock):

```bash
cd /home/elf-pavlik/nixos/quitebrowser-ext/activitywatch
ACTIVITYWATCH_BASE_URL=http://127.0.0.1:5600 \
ACTIVITYWATCH_HEARTBEAT_INTERVAL=2 \
  qutebrowser --basedir /tmp/aw-qutebrowser-test \
  --config-py "$PWD/test_config.py" \
  --nowindow "https://example.com"
```

Then inspect events:

```bash
curl -s http://127.0.0.1:5600/api/0/buckets/ | python3 -m json.tool
```

## Notes

- The default browser name is `qutebrowser` (bucket
  `aw-watcher-web-qutebrowser_<hostname>`). Upstream `aw-webui` does not yet
  include qutebrowser's app id; `aw-webui-qutebrowser.patch` adds it.
- Event data mirrors `aw-watcher-web` fields. `tab_groups` fields are omitted
  because qutebrowser has no tab groups API.
