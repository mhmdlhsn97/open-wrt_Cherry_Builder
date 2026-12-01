# Vendored front-end assets

Every browser asset is served by the app itself, so the UI works on a machine with
**no internet access**. Nothing here is fetched at runtime from a CDN.

| Directory | Package | Version | License | Upstream |
|---|---|---|---|---|
| `bootstrap/5.3.0/` | Bootstrap (CSS + bundle JS) | 5.3.0 | MIT | https://getbootstrap.com |
| `fontawesome/6.4.0/` | Font Awesome Free (CSS + webfonts) | 6.4.0 | Icons CC BY 4.0, fonts SIL OFL 1.1, code MIT | https://fontawesome.com |
| `socket.io/4.7.5/` | Socket.IO browser client | 4.7.5 | MIT | https://socket.io |
| `xterm/5.3.0/` | xterm.js (terminal emulator) | 5.3.0 | MIT | https://xtermjs.org |
| `xterm-addon-fit/0.8.0/` | xterm.js fit addon | 0.8.0 | MIT | https://www.npmjs.com/package/xterm-addon-fit |

`manifest.json` records the source URL, size and SHA-256 of every vendored file.

## Updating an asset

1. Download the new version into a versioned directory (keep the old one until the
   templates are updated).
2. Point the template references in `webui/templates/*.html` at the new path.
3. Regenerate `manifest.json` (source URLs + SHA-256 values).
4. Re-run the offline check: every `src`/`href` in the rendered pages must be local
   and every CSS `url(...)` must resolve to a file under `webui/static/`.

The Font Awesome CSS expects its fonts at `../webfonts/`, which is why the webfonts
live in `fontawesome/6.4.0/webfonts/`.
