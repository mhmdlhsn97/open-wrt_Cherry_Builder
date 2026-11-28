from pathlib import Path
import os


BASE_DIR = Path(__file__).parent.absolute()
BUILD_DIR = BASE_DIR / "build_workspace"
REPOS_DIR = BASE_DIR / "repos"
REPOS_FINAL_DIR = BASE_DIR / "repos_final"
DOWNLOADS_DIR = BASE_DIR / "builds"
CONFIGS_DIR = BASE_DIR / "configs"
FIRMWARE_BLOBS_DIR = BASE_DIR / "firmware_blobs"

for directory in (
    BUILD_DIR,
    REPOS_DIR,
    REPOS_FINAL_DIR,
    DOWNLOADS_DIR,
    CONFIGS_DIR,
    FIRMWARE_BLOBS_DIR,
):
    directory.mkdir(exist_ok=True)
