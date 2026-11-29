# OpenWrt Custom Firmware Builder

A web interface for building custom OpenWrt firmware images.

## Features

- **Repository management** — Clone and sync OpenWrt source repositories and branches locally.
- **Cherry-pick builds** — Optionally apply commits from a second repository on top of the main source (enabled by default).
- **Feeds update/install** — Run `./scripts/feeds update -a` and `./scripts/feeds install -a` on the prepared source.
- **Target/package discovery** — Discover targets, subtargets, device profiles, and packages from the prepared `repos_final` source tree.
- **Menuconfig package picker** — Browse packages grouped by category (network, libs, utils, kernel, etc.), toggle selections, and persist them to your build draft.
- **Real-time build streaming** — Build OpenWrt images with `make -j<N>` and stream build output live via WebSocket.
- **Artifact download** — Download built firmware images from the UI.
- **Cache management** — Clear build caches or start a fresh build from scratch.
- **Build history** — Track past builds with status, config, and artifacts.
- **Firmware blobs** — Stage `.bin`/`.fw`/`.image` firmware files into `files/lib/firmware/` in the prepared source.
- **Systemd service** — Install and run the builder as a background systemd service (`install_service.sh`).

## Installation

```bash
cd /home/mhmd/open-wrt_Cherry_Builder
pip install -r requirements.txt
python app.py
```

Then open `http://localhost:5000` in your browser.

### As a systemd service

```bash
./install_service.sh
```

This creates a Python virtual environment, installs dependencies, and installs `openwrt-builder` as a systemd service on port 5000.

## Project Layout

| Path | Description |
|------|-------------|
| `app.py` | Flask application, build workflow, and API endpoints |
| `app_config.py` | Shared filesystem paths |
| `database.py` | SQLite connection and schema initialization |
| `build_request.py` | Build request validation and normalization |
| `build_state.py` | Build state machine |
| `build_locks.py` | Repository and workspace locking |
| `kconfig.py` | Kconfig/Config.in parser shared by web and CLI menuconfig |
| `cli_menuconfig.py` | Curses-based terminal UI for Kconfig menuconfig (`python app.py menuconfig <path>`) |
| `webui/templates/` | Jinja HTML page templates |
| `webui/static/css/` | Page-specific stylesheets |
| `webui/static/js/` | Page-specific browser scripts |
| `configs/` | Saved `.config` files |
| `repos/` | Cached git repository clones |
| `repos_final/` | Prepared merged source trees |
| `build_workspace/` | Build workspaces (copy of `repos_final` for building) |
| `builds/` | Build artifact downloads |
| `firmware_blobs/` | Staged firmware blob files |

## Build Flow

1. **Choose the source** — Enter the main repository URL and branch, then sync the main repository.
2. **Choose the build mode** —
   - **Cherry-pick mode** (default): Optionally sync a second repository, select its branch, and choose commits to apply.
   - **Standard build**: Disable cherry-picks. The second repository and any saved cherry-pick settings are ignored.
3. **Prepare `repos_final`** — Click **Prepare repos_final + apply cherry-picks** (cherry-pick mode) or **Prepare repos_final from main repo only** (standard mode). This creates the source tree used for target and package discovery.
4. **Update feeds** — Run the feeds update/install action on the prepared source.
5. **Configure the build** — Select the target, subtarget, and profile, then choose any additional packages using the menuconfig package picker.
6. **Start Build** — The app reuses a matching prepared `repos_final` source and copies it into the build workspace. If there is no matching prepared source, it prepares one first. The build then applies configuration and packages and runs `make -j<N>`.
7. **Download** — Once complete, download the built image from the UI.

The cherry-pick switch is enabled by default to preserve the existing workflow. Its setting and other form values are stored in session storage for the current tab, so they survive navigation and reloads in that tab. Closing the tab clears that draft.

## Menuconfig Package Picker

The menuconfig page (`/menuconfig`) lets you browse and select OpenWrt packages before building:

- **Target/Subtarget/Profile filters** — Load available targets from `repos_final`, then narrow packages by subtarget and device profile.
- **Category accordion** — Packages are grouped by category (network, libs, utils, kernel, boot, firmware, devel, system, etc.), each with select-all/deselect-all controls.
- **Search** — Filter packages by name in real time.
- **Selection persistence** — Your package choices are saved to the build draft in session storage and carried over to the builder.
- **Save to config** — Persist selected packages to the database via the **Save to Config** button.

## CLI Menuconfig

A curses-based terminal UI that mirrors OpenWrt's ``make menuconfig`` is available
directly from the command line. It browses the parsed Kconfig symbol tree of a
prepared ``repos_final`` source tree, lets you expand/collapse menus, toggle bool
symbols, choose within choice blocks, and save a ``.config`` file.

```bash
# Browse all targets/packages
python app.py menuconfig /home/mhmd/open-wrt_Cherry_Builder/repos_final/openwrt_<hash>

# Limit to a specific target
python app.py menuconfig /home/mhmd/open-wrt_Cherry_Builder/repos_final/openwrt_<hash> --target ar71xx

# Load/save a specific .config file
python app.py menuconfig /home/mhmd/open-wrt_Cherry_Builder/repos_final/openwrt_<hash> --config my.config
```

Keys: UP/DOWN navigate, ENTER expand a menu/choice, LEFT collapse, SPACE toggle a bool
symbol (or select a choice option), ``S`` save, ``Q`` quit, ``H`` help. Changes are only
persisted when you press ``S``; quitting discards unsaved changes.

## API Reference

### Pages
- `GET /` — Builder home page
- `GET /menuconfig` — Package picker page
- `GET /db` — Database/build history page
- `GET /files` — Repository, workspace, and download file listing

### Repository APIs
- `GET /api/repos` — List cached repositories with branches
- `POST /api/repos/branches` — Clone/sync a repo and list branches
- `POST /api/repos/commits` — List recent commits from a branch
- `DELETE /api/repos/<folder>` — Delete a cached repository
- `GET /api/repos/sync_status` — Check ongoing sync operations

### `repos_final` APIs
- `GET /api/repos_final/targets` — Discover targets/subtargets
- `GET /api/repos_final/profiles` — Discover device profiles
- `GET /api/repos_final/packages` — List packages from `repos_final`
- `GET /api/menuconfig/packages` — List packages with current selection state
- `POST /api/repos_final/build` — Prepare `repos_final` standalone
- `POST /api/repos_final/feeds` — Run feeds update/install on `repos_final`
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

## Prerequisites

- OpenWrt build dependencies installed on the host system
- Git access to the repositories
- Sufficient disk space and memory for building OpenWrt images

## License

MIT