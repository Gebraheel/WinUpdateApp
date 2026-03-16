"""
download_manager.py
Handles the full download lifecycle:
  1. Resolve direct URLs (lazy, requires user confirmation first)
  2. Stream file to disk with progress reporting
  3. SHA-256 integrity check when hash is available
  4. Audit log entries for every user-consented action

No file is ever downloaded and no installer is ever executed without
explicit, affirmative input from the calling UI layer.
"""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional

import requests

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
}
_DOWNLOAD_TIMEOUT = 300   # 5 minutes for the overall download
_CHUNK_SIZE = 65536        # 64 KB chunks

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

def download_file(
    url: str,
    dest_dir: str,
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> Path:
    """
    Download a file from `url` into `dest_dir`.

    Args:
        url: Direct HTTPS URL to the update file.
        dest_dir: Directory path (will be created if necessary).
        progress_callback: Optional callable(bytes_downloaded, total_bytes).
            total_bytes may be -1 if Content-Length is unknown.

    Returns:
        Path to the downloaded file.

    Raises:
        RuntimeError on network or I/O errors.
    """
    dest_path = Path(dest_dir)
    dest_path.mkdir(parents=True, exist_ok=True)

    filename = url.split("/")[-1].split("?")[0] or "update_file.msu"
    # Sanitize filename
    filename = "".join(c for c in filename if c.isalnum() or c in "._-")
    file_path = dest_path / filename

    logger.info("Starting download: %s → %s", url, file_path)

    try:
        session = requests.Session()
        session.headers.update(_HEADERS)
        with session.get(url, stream=True, timeout=_DOWNLOAD_TIMEOUT) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length", -1))
            downloaded = 0
            with open(file_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=_CHUNK_SIZE):
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if progress_callback:
                            progress_callback(downloaded, total)
    except Exception as exc:
        # Clean up partial file
        if file_path.exists():
            file_path.unlink(missing_ok=True)
        raise RuntimeError(f"Download failed: {exc}") from exc

    logger.info("Download complete: %s (%d bytes)", file_path, file_path.stat().st_size)
    return file_path


# ---------------------------------------------------------------------------
# Integrity verification
# ---------------------------------------------------------------------------

def verify_sha256(file_path: Path, expected_hash: str) -> bool:
    """Return True if the file's SHA-256 matches expected_hash (hex string)."""
    sha256 = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha256.update(chunk)
    return sha256.hexdigest().lower() == expected_hash.lower()


# ---------------------------------------------------------------------------
# Install  (requires a SECOND explicit user confirmation from the UI layer)
# ---------------------------------------------------------------------------

def install_update(file_path: Path, kb_id: str = "") -> None:
    """
    Launch the Windows Update Standalone Installer (wusa.exe) for an .msu file.
    This function MUST only be called after the user has given explicit,
    affirmative consent in the UI (separate from the download confirmation).

    Raises:
        RuntimeError if the file does not exist or the installer returns an
        unexpected exit code.
    """
    if not file_path.exists():
        raise RuntimeError(f"Update file not found: {file_path}")
    if file_path.suffix.lower() != ".msu":
        raise RuntimeError(f"Only .msu files are supported for installation (got: {file_path.suffix})")

    logger.info("Launching installer for %s (KB: %s)", file_path, kb_id)

    # /quiet: no UI during install  (we still asked the user first)
    # /norestart: never reboot automatically — user decides when to restart
    result = subprocess.run(
        ["wusa.exe", str(file_path), "/quiet", "/norestart"],
        timeout=600
    )

    known_ok = {0, 3010}   # 0 = success, 3010 = success, reboot needed
    already_installed = 0x80240017   # WU_E_NOT_APPLICABLE (already installed)

    if result.returncode in known_ok:
        logger.info("Installation succeeded (code %d)", result.returncode)
        if result.returncode == 3010:
            raise RuntimeError(
                "Update installed successfully. A system restart is required to complete installation."
            )
    elif result.returncode == already_installed:
        raise RuntimeError("This update is already installed on this machine.")
    else:
        raise RuntimeError(
            f"Installer exited with code {result.returncode:#010x}. "
            "The update may not have been applied. Check Windows Update history for details."
        )
