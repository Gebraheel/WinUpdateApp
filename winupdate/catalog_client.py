"""
catalog_client.py
Queries Microsoft Update Catalog (https://www.catalog.update.microsoft.com/)
and parses search results.

Design principles:
- HTTP-only (requests + BeautifulSoup); no browser automation required.
- Pagination handled via ASP.NET __doPostBack POST requests.
- Download metadata resolved lazily only when the user initiates a download.
- Rate-limited and resilient: retries with exponential back-off.
- No data is written to the host; this module is strictly read-only.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.catalog.update.microsoft.com"
SEARCH_URL = f"{BASE_URL}/Search.aspx"
DOWNLOAD_DIALOG_URL = f"{BASE_URL}/DownloadDialog.aspx"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

_MAX_PAGES = 4          # retrieve up to 4 pages (100 results)
_REQUEST_DELAY = 1.5    # seconds between pagination requests
_TIMEOUT = 30           # seconds per HTTP request
_MAX_RETRIES = 3


# ---------------------------------------------------------------------------
# Data class
# ---------------------------------------------------------------------------

@dataclass
class CatalogUpdate:
    title: str
    products: str
    classification: str
    version: str
    size: str
    last_updated: str
    update_id: str            # GUID used in download dialog
    kb_ids: List[str] = field(default_factory=list)
    already_installed: bool = False
    direct_urls: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Session helpers
# ---------------------------------------------------------------------------

def _make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(_HEADERS)
    return session


def _get_with_retry(session: requests.Session, url: str, **kwargs) -> requests.Response:
    """GET with exponential back-off retry."""
    delay = 2
    last_exc: Exception = RuntimeError("Unknown error")
    for attempt in range(_MAX_RETRIES):
        try:
            resp = session.get(url, timeout=_TIMEOUT, **kwargs)
            resp.raise_for_status()
            return resp
        except Exception as exc:
            last_exc = exc
            time.sleep(delay)
            delay *= 2
    raise last_exc


def _post_with_retry(session: requests.Session, url: str, **kwargs) -> requests.Response:
    """POST with exponential back-off retry."""
    delay = 2
    last_exc: Exception = RuntimeError("Unknown error")
    for attempt in range(_MAX_RETRIES):
        try:
            resp = session.post(url, timeout=_TIMEOUT, **kwargs)
            resp.raise_for_status()
            return resp
        except Exception as exc:
            last_exc = exc
            time.sleep(delay)
            delay *= 2
    raise last_exc


# ---------------------------------------------------------------------------
# HTML parsing helpers
# ---------------------------------------------------------------------------

def _extract_viewstate(soup: BeautifulSoup) -> dict:
    """Extract ASP.NET hidden form fields needed for PostBack."""
    fields = {}
    for name in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION",
                 "__EVENTTARGET", "__EVENTARGUMENT"):
        tag = soup.find("input", {"name": name})
        if tag:
            fields[name] = tag.get("value", "")
    return fields


def _parse_update_row(row) -> Optional[CatalogUpdate]:
    """Parse one <tr> from the catalog results table."""
    cells = row.find_all("td")
    if len(cells) < 7:
        return None

    # Column layout: [checkbox, title, products, classification, last_updated, version, size, download]
    # index:             0        1       2           3               4            5      6      7
    # Some pages omit the leading checkbox cell → try both offsets
    try:
        if len(cells) >= 8:
            offset = 1
        else:
            offset = 0

        title_cell    = cells[offset]
        products_cell = cells[offset + 1]
        class_cell    = cells[offset + 2]
        date_cell     = cells[offset + 3]
        version_cell  = cells[offset + 4]
        size_cell     = cells[offset + 5]

        title = title_cell.get_text(strip=True)
        if not title:
            return None

        # Update GUID lives in the title link's href or a download button
        # Format: /ScopedViewInline.aspx?updateid=GUID
        update_id = ""
        link = title_cell.find("a", href=True)
        if link:
            m = re.search(r"updateid=([0-9a-fA-F-]{36})", link["href"])
            if m:
                update_id = m.group(1)

        # Also check the download button cell
        if not update_id:
            dl_cell = cells[offset + 6] if len(cells) > offset + 6 else None
            if dl_cell:
                btn = dl_cell.find(attrs={"onclick": True})
                if btn:
                    onclick = btn["onclick"]
                    m = re.search(r"GetDownloadUrl\('([0-9a-fA-F-]{36})'", onclick)
                    if not m:
                        # Try: goToDownloadPage('GUID')
                        m = re.search(r"['\"]([0-9a-fA-F-]{36})['\"]", onclick)
                    if m:
                        update_id = m.group(1)

        if not update_id:
            # Try data-rowid or data-updateid attributes
            row_id = row.get("id", "")
            if row_id:
                update_id = row_id

        # Extract KB IDs from title
        kb_ids = re.findall(r"KB\d{6,7}", title, re.IGNORECASE)
        kb_ids = [kb.upper() for kb in kb_ids]

        return CatalogUpdate(
            title=title,
            products=products_cell.get_text(separator=", ", strip=True),
            classification=class_cell.get_text(strip=True),
            last_updated=date_cell.get_text(strip=True),
            version=version_cell.get_text(strip=True),
            size=size_cell.get_text(strip=True),
            update_id=update_id,
            kb_ids=kb_ids,
        )
    except (IndexError, AttributeError):
        return None


def _parse_results_page(html: str) -> List[CatalogUpdate]:
    """Extract all update rows from a search-results HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    updates: List[CatalogUpdate] = []

    # The results table has id="ctl00_catalogBody_updateMatches" in most versions
    table = (
        soup.find("table", {"id": "ctl00_catalogBody_updateMatches"})
        or soup.find("table", {"class": re.compile(r"resultGrid|result", re.I)})
    )
    if table is None:
        # Fallback: scan all tables
        for tbl in soup.find_all("table"):
            rows = tbl.find_all("tr")
            if len(rows) > 2:
                table = tbl
                break

    if table is None:
        return updates

    for row in table.find_all("tr"):
        update = _parse_update_row(row)
        if update:
            updates.append(update)
    return updates


def _has_next_page(soup: BeautifulSoup) -> bool:
    """Detect whether a Next-page link exists on the current page."""
    next_link = soup.find("a", {"id": re.compile(r"nextPage|nextPageLinkText", re.I)})
    if next_link:
        return True
    # Fallback: look for a "Next" link in pagination divs
    for a in soup.find_all("a"):
        if a.get_text(strip=True).lower() == "next" and a.get("href"):
            return True
    return False


def _click_next_page(session: requests.Session, current_url: str, soup: BeautifulSoup) -> Optional[requests.Response]:
    """Submit the ASP.NET PostBack for the 'Next' page."""
    form_data = _extract_viewstate(soup)
    form_data["__EVENTTARGET"]   = "ctl00$catalogBody$nextPageLinkText"
    form_data["__EVENTARGUMENT"] = ""

    # q is passed as GET param; keep it
    resp = _post_with_retry(session, current_url, data=form_data)
    return resp


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def search_updates(
    query: str,
    installed_kb_set: set | None = None,
    max_pages: int = _MAX_PAGES,
    progress_callback=None,
) -> List[CatalogUpdate]:
    """
    Search the Microsoft Update Catalog for `query` and return a list of
    CatalogUpdate objects.

    Args:
        query: Search string, e.g. "Windows 11 23H2 cumulative update"
        installed_kb_set: Set of upper-case KB IDs already on the machine.
        max_pages: Maximum result pages to retrieve.
        progress_callback: Optional callable(current_page, total_hint) for progress.

    Returns:
        List of CatalogUpdate; may be empty on network error (does not raise).
    """
    if installed_kb_set is None:
        installed_kb_set = set()

    session = _make_session()
    url = f"{SEARCH_URL}?q={requests.utils.quote(query)}"

    try:
        resp = _get_with_retry(session, url)
    except Exception as exc:
        raise RuntimeError(f"Failed to reach Microsoft Update Catalog: {exc}") from exc

    all_updates: List[CatalogUpdate] = []
    page = 1

    while True:
        soup = BeautifulSoup(resp.text, "html.parser")
        page_updates = _parse_results_page(resp.text)

        for u in page_updates:
            u.already_installed = bool(
                installed_kb_set and u.kb_ids and
                any(kb in installed_kb_set for kb in u.kb_ids)
            )
        all_updates.extend(page_updates)

        if progress_callback:
            progress_callback(page, None)

        if page >= max_pages or not _has_next_page(soup):
            break

        time.sleep(_REQUEST_DELAY)
        page += 1

        try:
            resp = _click_next_page(session, resp.url, soup)
        except Exception:
            break

    return all_updates


def resolve_download_urls(update: CatalogUpdate) -> List[str]:
    """
    Fetch direct download URLs for a given update via the catalog download dialog.
    Called lazily only when the user explicitly requests a download.
    Returns a list of .msu / .cab / .exe download links.
    Raises RuntimeError on network failure.
    """
    if not update.update_id:
        raise RuntimeError("No update ID available for this update.")

    session = _make_session()

    # POST to DownloadDialog.aspx with the update GUID
    post_data = {"updateIDs": f'[{{"size":0,"languages":"","uidInfo":"{update.update_id}","updateID":"{update.update_id}"}}]'}

    try:
        resp = _post_with_retry(session, DOWNLOAD_DIALOG_URL, data=post_data)
    except Exception as exc:
        raise RuntimeError(f"Failed to retrieve download links: {exc}") from exc

    # Parse direct download URLs from the returned HTML/JavaScript
    urls: List[str] = []

    # Pattern: downloadInformation[N].files[M].url = 'https://...';
    urls += re.findall(r"url\s*=\s*['\"]+(https?://[^'\"]+\.(?:msu|cab|exe|msi))['\"]", resp.text, re.IGNORECASE)

    # Fallback: any https link ending in known update extensions
    if not urls:
        urls += re.findall(r"https?://[^\s'\"<>]+\.(?:msu|cab|exe|msi)", resp.text, re.IGNORECASE)

    # Deduplicate while preserving order
    seen: set[str] = set()
    deduped: List[str] = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            deduped.append(u)

    return deduped
