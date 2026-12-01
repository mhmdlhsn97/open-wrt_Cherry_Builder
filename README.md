# OpenWrt Custom Firmware Builder

A web interface for building custom OpenWrt firmware images.

## Features

- **Repository management** — Clone and sync OpenWrt source repositories and branches locally.
- **Guided workflow UI** — A six-step builder (Source → Customize → Prepare → Feeds → Configure → Build) with live step status, a selection summary, and server-side workflow detection, so you can leave and resume at any time.
- **Cherry-pick builds** — Apply commits from a second repository on top of the main source. Every commit is attempted normally first, so conflicts are **logged per file** before being replayed with `-X theirs`; commits that are already applied are skipped instead of aborting the build. `.config`, feeds and generated metadata survive a `repos_final` refresh (unless **fresh build** is ticked).
- **Feeds update/install** — Run `./scripts/feeds update -a` and `./scripts/feeds install -a` on the prepared source, with live output in the browser.
- **Target/package discovery** — Discover targets, subtargets, device profiles, and packages from the prepared `repos_final` source tree.
- **Interactive menuconfig** — Two modes: a **KconfigLib-backed web editor** (`/menuconfig/editor`) with search, help and `.config` save, and a real PTY terminal running `make menuconfig`. Saved `.config` selections are reused by the build.
- **Real-time build streaming** — Build OpenWrt images with `make -j<N>` and stream build output live via WebSocket.
- **Artifact download** — Download built firmware images from the UI.
- **Server files page** — Lists cached repos, prepared sources and every stored artifact with size/date, per-file download links, prepared `.config` downloads, and a “download all as .zip” bundle.
- **Themes** — Five selectable palettes in the navbar picker: **System** (follows `prefers-color-scheme`), **Light**, **Dark**, **Sepia** and **Midnight**, stored in `owb-theme` and applied before first paint.
- **Cache management** — Clear build caches, clear the prepared `repos_final` tree, or start a fresh build from scratch (build history is never touched by these actions).
- **Build history** — Track past builds with status, config, logs, and artifacts.
- **Firmware blobs** — Stage `.bin`/`.fw`/`.image` firmware files into `files/lib/firmware/` in the prepared source.
- **Systemd service** — Install and run the builder as a background systemd service (`install_service.sh`).

## Installation

```bash
cd /path/to/open-wrt_Cherry_Builder
pip install -r requirements.txt
python app.py
```

Then open `http://localhost:5000` in your browser.

### Offline / air-gapped use

All browser assets are vendored under `webui/static/vendor/` and served by the app, so the
web UI itself needs **no internet access**:

- Bootstrap 5.3.0 (CSS + bundle)
- Font Awesome 6.4.0 (CSS + webfonts)
- Socket.IO client 4.7.5
- xterm.js 5.3.0 + fit addon 0.8.0 (menuconfig terminal)

The Kconfig parser used by the web editor is vendored as well: Kconfiglib 14.1.0
(ISC) lives in `third_party/kconfiglib/`, so no `pip install` is needed at runtime.

There are no CDN references left in the templates or scripts. See
`webui/static/vendor/README.md` for versions, licenses and the SHA-256 manifest.

The OpenWrt build itself still needs network access for the initial `git clone`,
`./scripts/feeds update/install`, and any package sources that are not yet in the
build tree's `dl/` cache. Once a branch has been prepared (step 3) and its feeds
installed (step 4), the builder reuses that prepared `repos_final` tree **and its
local feed checkouts**, so builds no longer run a `git fetch` or `feeds update`.
For a completely air-gapped build, populate `dl/` beforehand. “Fresh build”,
re-syncing a repository, or preparing a new branch requires connectivity.

### As a systemd service

```bash
./install_service.sh
```

This creates a Python virtual environment, installs dependencies, and installs `openwrt-builder` as a systemd service on port 5000.

## Tests

The suite uses the standard library `unittest` (no pytest needed). Run each file from the
repository root:

```bash
PYTHONPATH=. venv/bin/python tests/test_offline_assets.py
PYTHONPATH=. venv/bin/python tests/test_ui_consistency.py
PYTHONPATH=. venv/bin/python tests/test_files_downloads.py
PYTHONPATH=. venv/bin/python tests/test_download_security.py
PYTHONPATH=. venv/bin/python tests/test_kconfig_values.py
PYTHONPATH=. venv/bin/python tests/test_kconfig_engine.py
PYTHONPATH=. venv/bin/python tests/test_kconfig_api.py
```

## Screenshots

`tools/screenshots.py` captures every page in each theme by driving the system Chromium
with Playwright. The images are committed under `docs/screenshots/` (with an `index.md`).

One-time setup (development only):

```bash
sudo apt-get install -y chromium
python3 -m venv ~/.cache/owb-shots
~/.cache/owb-shots/bin/pip install playwright
```

Capture or refresh the images:

```bash
# spawn the app, all pages, all themes, desktop + phone
~/.cache/owb-shots/bin/python tools/screenshots.py --full-page --mobile

# attach to a running server and refresh a subset
~/.cache/owb-shots/bin/python tools/screenshots.py --url http://127.0.0.1:5000 \
    --themes dark,midnight --pages files,kconfig-editor
```

The script starts the app with the project `venv/bin/python`, seeds the build draft from
`repos_final/.builder_state/*.json`, applies the theme through `localStorage`, waits for the
Kconfig tree to finish parsing, and regenerates `docs/screenshots/index.md`.

## Accessing the web UI over the LAN

The server binds to `0.0.0.0` by default, so any machine on the same network can reach it at
`http://<host-ip>:5000` (the startup log prints the detected LAN URLs).

```bash
# check what it is listening on
ss -tlnp | grep 5000        # expect 0.0.0.0:5000 or *:5000
```

If LAN clients still cannot connect:

```bash
# 1) make sure the service is healthy (no crash loop)
systemctl status openwrt-builder
journalctl -u openwrt-builder -n 50 --no-pager

# 2) open the port if a firewall is running
sudo ufw allow 5000/tcp                        # Debian/Ubuntu
sudo firewall-cmd --permanent --add-port=5000/tcp && sudo firewall-cmd --reload   # Fedora/RHEL

# 3) confirm the bind address was not overridden to loopback
systemctl cat openwrt-builder | grep -E 'HOST|ExecStart'
```

Override the bind address/port with environment variables or CLI flags:

```bash
HOST=0.0.0.0 PORT=8080 python app.py
python app.py --host 0.0.0.0 --port 8080
```

`DEBUG` defaults to off. Never enable Flask debug mode (`--debug` / `DEBUG=true`) on a
shared network: it exposes an interactive debugger.

## Project Layout

| Path | Description |
|------|-------------|
| `app.py` | Flask application, build workflow, and API endpoints |
| `app_config.py` | Shared filesystem paths |
| `database.py` | SQLite connection and schema initialization |
| `build_request.py` | Build request validation and normalization |
| `build_state.py` | Build state machine |
| `build_locks.py` | Repository and workspace locking |
| `kconfig.py` | Simplified Kconfig parser (fallback used by the CLI menuconfig) |
| `kconfig_engine.py` | KconfigLib-backed engine used by the web editor (real Kconfig semantics) |
| `third_party/kconfiglib/` | Vendored Kconfiglib 14.1.0 (ISC) + compatibility notes |
| `tools/screenshots.py` | Dev tool: Playwright screenshots of every page/theme into `docs/screenshots/` |
| `cli_menuconfig.py` | Curses-based terminal UI for Kconfig menuconfig (`python app.py menuconfig <path>`) |
| `webui/templates/` | Jinja HTML page templates |
| `webui/static/css/` | Page-specific stylesheets |
| `webui/static/js/` | Page-specific browser scripts |
| `webui/static/vendor/` | Vendored Bootstrap, Font Awesome, Socket.IO and xterm assets (offline UI) |
| `configs/` | Saved `.config` files |
| `repos/` | Cached git repository clones |
| `repos_final/` | Prepared merged source trees |
| `build_workspace/` | Build workspaces (copy of `repos_final` for building) |
| `builds/` | Build artifact downloads |
| `firmware_blobs/` | Staged firmware blob files |

## Build Flow

The builder is organised as six steps; each card shows a status badge that reflects what already exists on the server.

1. **Source** — Enter the main repository URL and branch, then **Sync**. The clone is cached in `repos/` and reused.
2. **Customize** *(optional)* — Enable cherry-picks, sync a second repository, pick its branch and select commits. Leave the switch off for a standard build.
3. **Prepare source** — Merge the main source and cherry-picks into `repos_final/`. Target discovery, menuconfig and builds all use this tree. The button text changes with cherry-pick mode.
4. **Feeds** — Run **Update & install feeds** so package definitions (LuCI, routing, …) become available. Live output is streamed into the card.
5. **Configure** — Pick target/subtarget/profile and packages from the prepared tree, open the Kconfig **web editor** (`/menuconfig/editor`) or the interactive `make menuconfig` terminal, stage firmware blobs, or upload a custom `.config`. A switch can instead make the build use the `.config` saved by menuconfig as-is (the pickers are then hidden and ignored).
6. **Build** — Choose parallel jobs and debug verbosity, then **Start build**. The app copies the prepared source into a build workspace, configures it, runs `make -jN`, and collects the images. A download button appears when the build completes.

Progress for the long-running prepare and feeds steps is streamed with Socket.IO, and the step badges are derived from real server state (`/api/workflow_state`), not only from the browser draft. Form values are still stored in session storage for the current tab.

## Themes

The navbar picker offers **System**, **Light**, **Dark**, **Sepia** and **Midnight**.

- The choice is stored in `localStorage` under `owb-theme` and applied by an inline
  script before the first paint, so there is no flash on reload.
- **System** follows the OS `prefers-color-scheme` and reacts to changes live.
- Palettes are CSS custom properties (`--owb-*`) in `webui/static/css/theme.css`;
  `data-bs-theme` tells Bootstrap which component mode to use.
- Badges use Bootstrap's `text-bg-*` utilities so the foreground always contrasts
  with the background in every palette.

## Menuconfig

`/menuconfig` offers two ways to edit the prepared source's `.config`.

### Web editor (KconfigLib)

`/menuconfig/editor` renders the real Kconfig menu tree in the browser:

- **Real Kconfig semantics** — powered by vendored Kconfiglib 14.1.0, so expressions, choices, ranges, `select`/`imply` and defaults behave like the C tools (`make menuconfig`).
- **Generated package menus** — OpenWrt's `Config.in` sources `tmp/.config-package.in`, which is generated from package Makefiles by `make prepare-tmpinfo` / `make defconfig`. Run **Update & install feeds** (step 4) before editing, otherwise package symbols are missing.
- **Search and help** — filter symbols/prompts/help, optionally include hidden symbols, click a symbol for its help, type, range, defaults and dependencies.
- **Saving** — writes `<repos_final>/.config` (keeping `.config.old`); invisible symbols that were already in the file are preserved, like the C tool does.
- **Transparency** — the tree response reports symbol counts, parse time and the number of tolerated `select` dependency cycles; OpenWrt's generated metadata contains a few (e.g. `PACKAGE_libcurl` ↔ `LIBCURL_LDAP`), which the C tool also ignores.
- **Security** — parsing executes `$(shell, ...)` commands contained in the Kconfig files, exactly like `make menuconfig`. Only prepare repositories you trust.

The first request parses the whole tree (≈3–5 s for OpenWrt 25.12, 36k symbols); results are cached until `Config.in`, `tmp/.config-*` or `.config` change.

### Using the saved `.config` for a build

Step 5 has a switch **Use the `.config` saved by menuconfig**. When it is on:

- the target/subtarget/profile/device, packages and custom-`.config` fields are hidden and ignored;
- the build uses `<build>/.config` (always synced from `repos_final`) and still runs `make defconfig`, so OpenWrt normalises it and regenerates `tmp/.config-*`;
- **Start build** requires a `.config` to exist; the step shows “Using .config”.

Changing the cherry-picks or the branch recreates `repos_final`; its `.config`, installed feeds and generated metadata are preserved automatically (unless **fresh build** is ticked), then re-used for the next build.

### Terminal

`/menuconfig` also opens a real terminal running `make menuconfig` inside the prepared `repos_final` tree:

- **Source detection** — The path is resolved from the build draft (`/api/menuconfig/repos_final_path`); the button stays disabled until that branch has been prepared.
- **Full curses UI** — Arrow keys navigate, space toggles, and exiting with save writes `.config` into `repos_final`.
- **Build integration** — The build keeps those selections: when a target is selected in the form, only stale target-selection lines are reset, and all package/option choices are preserved.
- **Safety** — The terminal is restricted to directories inside `repos_final` and only accepts the `make menuconfig` command.

## CLI Menuconfig

A curses-based terminal UI that mirrors OpenWrt's ``make menuconfig`` is available
directly from the command line. It browses the parsed Kconfig symbol tree of a
prepared ``repos_final`` source tree, lets you expand/collapse menus, toggle bool
symbols, choose within choice blocks, and save a ``.config`` file.

```bash
# Browse all targets/packages (run from the repository root)
python app.py menuconfig repos_final/openwrt_<hash>

# Limit to a specific target
python app.py menuconfig repos_final/openwrt_<hash> --target ar71xx

# Load/save a specific .config file
python app.py menuconfig repos_final/openwrt_<hash> --config my.config
```

Keys: UP/DOWN navigate, ENTER expand a menu/choice, LEFT collapse, SPACE toggle a bool
symbol (or select a choice option), ``S`` save, ``Q`` quit, ``H`` help. Changes are only
persisted when you press ``S``; quitting discards unsaved changes.

## API Reference

### Pages
- `GET /` — Builder home page
- `GET /menuconfig` — Menuconfig page (web editor + terminal)
- `GET /menuconfig/editor` — KconfigLib-backed web editor
- `GET /terminal?path=...` — PTY-backed terminal running `make menuconfig`
- `GET /db` — Database/build history page
- `GET /files` — Repository, workspace, prepared-source and artifact listing (with downloads)

### Kconfig APIs
- `GET /api/kconfig/tree?repo_url=...&branch=...[&mode=all][&q=search]` — Real menu tree (`engine: kconfiglib`) with stats
- `GET /api/kconfig/config?repo_url=...&branch=...` — Current `.config` values
- `POST /api/kconfig/save` — `{repo_url, branch, selections: {SYMBOL: value}}`; writes `.config` + `.config.old`
- `GET /api/kconfig/targets` — Targets/subtargets from `target/linux`
- `GET /api/kconfig/symbols` — Legacy flat symbol list (now built from KconfigLib when available)

### Server files APIs
- `GET /files/download/<session>/<filename>` — Download one artifact from `builds/<session>/`
- `GET /files/raw/<filename>` — Download a file stored directly in `builds/`
- `GET /files/config/<name>` — Download the saved `.config` of a prepared `repos_final` tree
- `GET /files/download-all` — Download every artifact as a single `.zip`

### Repository APIs
- `GET /api/repos` — List cached repositories with branches
- `POST /api/repos/branches` — Clone/sync a repo and list branches
- `POST /api/repos/commits` — List recent commits from a branch
- `DELETE /api/repos/<folder>` — Delete a cached repository
- `GET /api/repos/sync_status` — Check ongoing sync operations

### `repos_final` APIs
- `GET /api/workflow_state?repo_url=...&branch=...` — Workflow summary: cache status, prepared tree, `.config`, feeds, target count, active build
- `GET /api/repos_final/targets` — Discover targets/subtargets
- `GET /api/repos_final/profiles` — Discover device profiles
- `GET /api/repos_final/packages` — List packages from `repos_final`
- `GET /api/menuconfig/packages` — List packages with current selection state
- `GET /api/menuconfig/repos_final_path` — Resolve the prepared `repos_final` path for a repo/branch
- `POST /api/repos_final/build` — Prepare `repos_final` standalone
- `POST /api/repos_final/feeds` — Run feeds update/install on `repos_final`
- `POST /api/repos_final/clear` — Delete the prepared `repos_final` tree (never touches build history)
- `POST /api/repos_final/firmware_blob` — Stage/remove a firmware blob in `repos_final`

### Build APIs
- `POST /api/start_build` — Start a new build
- `POST /api/fresh_build` — Start a fresh build from scratch
- `GET /api/active_build` — Get active build state and recent logs
- `GET /api/build_status/<session_id>` — Get build status and output
- `POST /api/stop_build` — Stop the active build
- `POST /api/stop_build/<session_id>` — Stop a specific build
- `GET /api/build_queue` — Get queue status
- `GET /api/history` — Get build history
- `GET /api/builds` — Get all builds
- `DELETE /api/delete_build/<session_id>` — Delete a build record, its logs, and artifacts
- `GET /api/artifacts/<session_id>` — List build artifacts
- `GET /api/download/<session_id>[/<filename>]` — Download a build artifact
- `POST /api/clear_cache` — Clear build caches

### Configuration APIs
- `GET /api/last_config` — Get the last build config
- `GET /api/options` — List saved combo box options
- `POST /api/options` — Save a combo box option
- `DELETE /api/options/<id>` — Delete a saved option
- `POST /api/upload_config` — Upload a `.config` file

### Firmware Blob APIs
- `GET /api/firmware_blobs` — List uploaded firmware blobs
- `POST /api/firmware_blobs` — Upload a firmware blob

### System APIs
- `GET /api/sys_check` — Check host build prerequisites
- `POST /api/delete_old_logs` — Prune old build logs

### Socket.IO events
- `build_output`, `build_status`, `build_complete` — live build progress
- `repo_sync_progress`, `repo_sync_complete` — repository clone/fetch progress
- `workflow_progress`, `workflow_event` — live output and status for the prepare-source and feeds tasks
- `terminal_start`, `terminal_input`, `terminal_resize`, `terminal_output`, `terminal_closed` — interactive menuconfig terminal

## Prerequisites

- OpenWrt build dependencies installed on the host system
- Git access to the repositories
- Sufficient disk space and memory for building OpenWrt images

## License

MIT