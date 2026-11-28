# OpenWrt Custom Firmware Builder

A web interface for building custom OpenWrt firmware images.

## Features

- Pull latest changes from a specified branch
- Cherry-pick commits from a remote branch
- Update and install OpenWrt feeds
- Configure build with custom packages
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

1. **Configure**: Set repository URL, branch, packages, and cherry-pick commits
2. **Start Build**: The system will:
   - Clone/pull the specified branch
   - Cherry-pick specified commits from a remote branch
   - Run `./scripts/feeds update -a` and `./scripts/feeds install -a`
   - Apply configuration and packages
   - Run `make -j<N>` to build the image
3. **Download**: Once complete, download the built image from the UI
4. **Cache Management**: Clear build cache or start a completely fresh build

## Prerequisites

- OpenWrt build dependencies installed on the host system
- Git access to the repositories
- Sufficient disk space and memory for building OpenWrt images