"""
system_info.py
Detects local Windows OS details and installed Windows updates via PowerShell.
All queries are read-only; nothing is modified on the host.
"""

from __future__ import annotations

import json
import subprocess
import winreg
from dataclasses import dataclass, field
from typing import List


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class OSInfo:
    caption: str         # e.g. "Microsoft Windows 11 Pro"
    version: str         # e.g. "10.0.22631"
    build: str           # e.g. "22631"
    edition: str         # e.g. "Professional"
    arch: str            # e.g. "64-bit"
    display_version: str # e.g. "23H2"

    @property
    def friendly_name(self) -> str:
        return f"{self.caption} {self.display_version} ({self.arch})"

    @property
    def search_term(self) -> str:
        """Build a catalog search query from OS facts."""
        name = self.caption
        # Simplify "Microsoft Windows" → "Windows"
        name = name.replace("Microsoft ", "")
        if self.display_version:
            return f"{name} {self.display_version}"
        return name


@dataclass
class InstalledUpdate:
    kb_id: str            # e.g. "KB5030219"
    description: str
    installed_on: str


# ---------------------------------------------------------------------------
# OS detection
# ---------------------------------------------------------------------------

def _registry_get(key_path: str, value_name: str, hive=winreg.HKEY_LOCAL_MACHINE) -> str:
    """Read one value from the registry; returns '' on any error."""
    try:
        with winreg.OpenKey(hive, key_path) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return str(val)
    except OSError:
        return ""


def get_os_info() -> OSInfo:
    """
    Returns OS details sourced primarily from the registry
    (HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion).
    Falls back to PowerShell WMI for Caption/Architecture.
    """
    reg_base = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"

    product_name = _registry_get(reg_base, "ProductName")
    edition_id   = _registry_get(reg_base, "EditionID")
    build        = _registry_get(reg_base, "CurrentBuildNumber")
    version      = _registry_get(reg_base, "CurrentVersion") or "10.0"
    display_ver  = _registry_get(reg_base, "DisplayVersion")  # e.g. "23H2"

    # Construct dotted version (major.minor.build)
    full_version = f"{version}.{build}" if build else version

    # Caption and Architecture from WMI are more reliable
    caption, arch = _wmi_os_caption_arch()
    if not product_name:
        product_name = caption

    return OSInfo(
        caption=caption or product_name,
        version=full_version,
        build=build,
        edition=edition_id,
        arch=arch,
        display_version=display_ver,
    )


def _wmi_os_caption_arch() -> tuple[str, str]:
    """Run a minimal PowerShell snippet to get OS Caption and Architecture."""
    ps_script = (
        "Get-WmiObject Win32_OperatingSystem | "
        "Select-Object Caption,OSArchitecture | "
        "ConvertTo-Json"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True, text=True, timeout=20
        )
        data = json.loads(result.stdout.strip())
        return data.get("Caption", ""), data.get("OSArchitecture", "64-bit")
    except Exception:
        return "", "64-bit"


# ---------------------------------------------------------------------------
# Installed updates
# ---------------------------------------------------------------------------

def get_installed_updates() -> List[InstalledUpdate]:
    """
    Queries installed hotfixes via PowerShell (Get-HotFix).
    Returns an empty list on failure so the app still starts without updates.
    """
    ps_script = (
        "Get-HotFix | "
        "Select-Object HotFixID,Description,"
        "@{Name='InstalledOn';Expression={if($_.InstalledOn){$_.InstalledOn.ToString('yyyy-MM-dd')}else{''}}} | "
        "ConvertTo-Json"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True, text=True, timeout=60
        )
        raw = result.stdout.strip()
        if not raw:
            return []
        data = json.loads(raw)
        # PowerShell returns a dict (not list) when there is exactly one result
        if isinstance(data, dict):
            data = [data]
        updates: List[InstalledUpdate] = []
        for item in data:
            kb = item.get("HotFixID", "")
            if kb:
                updates.append(InstalledUpdate(
                    kb_id=kb,
                    description=item.get("Description", ""),
                    installed_on=item.get("InstalledOn", ""),
                ))
        return updates
    except Exception:
        return []


def get_installed_kb_set() -> set[str]:
    """Return a set of upper-case KB IDs that are already installed."""
    return {u.kb_id.upper() for u in get_installed_updates()}
