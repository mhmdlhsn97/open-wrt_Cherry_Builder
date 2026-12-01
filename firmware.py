"""Firmware blob management.

Extracted from app.py — provides firmware blob staging, unstaging, uploading,
and listing functions used by the build pipeline and API routes.
"""

import os
import shutil
from pathlib import Path

from extensions import socketio
from app_config import BASE_DIR, FIRMWARE_BLOBS_DIR
from build.session import BuildSession


def _firmware_blob_paths(root_path, blob_rel_path):
    """Resolve firmware blob source and destination paths.

    Returns (src, dest, relative_path) or raises ValueError.
    """
    if not isinstance(blob_rel_path, str) or not blob_rel_path.strip() or '\\\\' in blob_rel_path:
        raise ValueError(f"Invalid firmware blob path: {blob_rel_path!r}")
    relative_path = Path(blob_rel_path)
    if relative_path.is_absolute() or any(part in ('', '.', '..') for part in relative_path.parts):
        raise ValueError(f"Invalid firmware blob path: {blob_rel_path!r}")
    blob_root = FIRMWARE_BLOBS_DIR.resolve()
    src = (blob_root / relative_path).resolve()
    try:
        src.relative_to(blob_root)
    except ValueError as exc:
        raise ValueError(f"Firmware blob path escapes storage: {blob_rel_path}") from exc
    firmware_root = Path(root_path) / "files" / "lib" / "firmware"
    dest = firmware_root / relative_path
    try:
        dest.resolve().relative_to(firmware_root.resolve())
    except ValueError as exc:
        raise ValueError(f"Firmware destination escapes overlay: {blob_rel_path}") from exc
    return src, dest, relative_path


def stage_firmware_blob(session, root_path, blob_rel_path):
    """Stage a firmware blob into the build workspace overlay."""
    src, dest, relative_path = _firmware_blob_paths(root_path, blob_rel_path)
    if not src.is_file():
        raise FileNotFoundError(f"Firmware blob not found: {blob_rel_path}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    session.add_output(
        f"Firmware blob copied: {blob_rel_path} -> files/lib/firmware/{relative_path.as_posix()}"
    )
    return dest


def unstage_firmware_blob(session, root_path, blob_rel_path):
    """Remove a staged firmware blob from the build workspace overlay."""
    _, dest, relative_path = _firmware_blob_paths(root_path, blob_rel_path)
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
        session.add_output(f"Firmware blob removed: files/lib/firmware/{relative_path.as_posix()}")
    return dest


def copy_firmware_blobs(session, config, root_path):
    """Stage all selected firmware blobs in an OpenWrt rootfs overlay."""
    fw_blobs = config.get('firmware_blobs', [])
    if not isinstance(fw_blobs, (list, tuple, set)):
        session.add_output("WARNING: firmware blob selection must be a list.")
        return
    for blob_rel_path in fw_blobs:
        try:
            stage_firmware_blob(session, root_path, blob_rel_path)
        except (ValueError, FileNotFoundError) as exc:
            session.add_output(f"WARNING: {exc}")


def sync_firmware_overlay(session, source_root, destination_root):
    """Make the build workspace firmware overlay match repos_final."""
    source = Path(source_root) / "files" / "lib" / "firmware"
    destination = Path(destination_root) / "files" / "lib" / "firmware"
    if destination.is_symlink() or destination.is_file():
        destination.unlink()
    elif destination.exists():
        shutil.rmtree(destination)
    if source.is_dir():
        shutil.copytree(source, destination)
        session.add_output(f"Firmware overlay copied from repos_final: {destination}")
    else:
        session.add_output("No firmware overlay in repos_final; cleared build workspace firmware overlay.")


def upload_firmware_blob(file_storage, subfolder=''):
    """Save an uploaded .bin firmware blob to firmware_blobs/<subfolder>/."""
    if not file_storage or file_storage.filename == '':
        return None, "No file provided"
    from werkzeug.utils import secure_filename
    filename = secure_filename(file_storage.filename)
    if not filename.lower().endswith(('.bin', '.fw', '.image')):
        filename = filename + '.bin' if not filename.lower().endswith('.bin') else filename
    # Sanitize subfolder to prevent path traversal
    subfolder = (subfolder or '').strip().strip('/').replace('\\\\', '/')
    if subfolder:
        # Reject path traversal attempts
        if '..' in subfolder.split('/') or subfolder.startswith('/'):
            return None, "Invalid subfolder path"
        save_dir = FIRMWARE_BLOBS_DIR / subfolder
        save_dir.mkdir(parents=True, exist_ok=True)
        save_path = save_dir / filename
    else:
        save_path = FIRMWARE_BLOBS_DIR / filename
    file_storage.save(save_path)
    # Return relative path from FIRMWARE_BLOBS_DIR
    rel_path = str(save_path.relative_to(FIRMWARE_BLOBS_DIR))
    return str(save_path), rel_path


def list_firmware_blobs():
    """List available firmware .bin blobs, walking subdirectories."""
    blobs = []
    if FIRMWARE_BLOBS_DIR.exists():
        for f in sorted(FIRMWARE_BLOBS_DIR.rglob("*")):
            if f.is_file() and f.suffix.lower() in ('.bin', '.fw', '.image'):
                try:
                    rel_path = str(f.relative_to(FIRMWARE_BLOBS_DIR))
                except ValueError:
                    rel_path = f.name
                blobs.append({
                    'name': f.name,
                    'subfolder': str(f.parent.relative_to(FIRMWARE_BLOBS_DIR)) if f.parent != FIRMWARE_BLOBS_DIR else '',
                    'rel_path': rel_path,
                    'size_bytes': f.stat().st_size,
                    'path': str(f),
                })
    return blobs
