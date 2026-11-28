# OpenWrt Custom Firmware Builder

A web interface for building custom OpenWrt firmware images.

## Features

- Prepare a source tree from a selected OpenWrt repository and branch
- Choose between a standard build and a build with cherry-picks from a second repository
- Update and install OpenWrt feeds
- Discover targets and configure packages from the prepared source
- Build OpenWrt images with real-time output streaming
- Download built images
- Clear cache / Fresh build from scratch
- Build history tracking

## Installation

```bash
cd /home/mhmd/openwrt-builder
pip install -r requirements.txt
```

## Usage

```bash
python app.py
```

Then open `http://localhost:5000` in your browser.

## Project Layout

- `app.py` - Flask application setup and build workflow
- `app_config.py` - shared filesystem paths
- `database.py` - SQLite connection and schema initialization
- `webui/templates/` - Jinja HTML page templates
- `webui/static/css/` - page-specific stylesheets
- `webui/static/js/` - page-specific browser scripts

## Build Flow

1. **Choose the source**: Enter the main repository URL and branch, then sync the main repository.
2. **Choose the build mode**:
   - Leave **Use cherry-picks from a second repository** enabled to optionally sync a second repository, select its branch, and choose commits to apply.
   - Disable it for a standard build. In this mode, the second repository and any saved cherry-pick settings are ignored.
3. **Prepare `repos_final`**: Click **Prepare repos_final + apply cherry-picks** in cherry-pick mode, or **Prepare repos_final from main repo only** in standard mode. This creates the source tree used for target and package discovery.
4. **Update feeds**: Run the feeds update/install action on the prepared source.
5. **Configure the build**: Select the target, subtarget, and profile, then choose any additional packages.
6. **Start Build**: The app reuses a matching prepared `repos_final` source and copies it into the build workspace. If there is no matching prepared source, it prepares one first. The build then applies configuration and packages and runs `make -j<N>`.
7. **Download**: Once complete, download the built image from the UI.

The cherry-pick switch is enabled by default to preserve the existing workflow. Its setting and other form values are stored in session storage for the current tab, so they survive navigation and reloads in that tab. Closing the tab clears that draft.

## Prerequisites

- OpenWrt build dependencies installed on the host system
- Git access to the repositories
- Sufficient disk space and memory for building OpenWrt images