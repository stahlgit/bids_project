"""Download the police accident archives into DATA_DIR/policie/<year>/.

Source: https://www.policie.gov.cz/clanek/statistika-nehodovosti.aspx
(redirects to archiv.policie.gov.cz). The page shows the current year; it
links one page per earlier year (2007 ...). Each page links RAR archives:
monthly cumulative deliveries ("datagis-11-2018"), a full-year one
("datagis-rok-2018", "data-web-2024") and a yearbook ("rocenka", "prehled"),
which is skipped. The full-year archive wins; for the running year the
latest month.

A year folder records where its files came from in .source.json. The
archive is downloaded again only when the chosen link changes (the police
publish a new link each month for the running year). A folder with files
but without .source.json was filled by hand and is left alone.

RAR needs an external tool: unrar, bsdtar (libarchive) or 7z.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from urllib.parse import urljoin

import requests

from bids_project.common.io import list_files, sha256_file

log = logging.getLogger(__name__)

START_URL = "https://www.policie.gov.cz/clanek/statistika-nehodovosti.aspx"
MARKER = ".source.json"
_LINK = re.compile(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S | re.I)
_SKIP = ("rocenka", "prehled", "polozky")
_BASE = re.compile(r"<base[^>]+href=\"([^\"]+)\"", re.I)


class DownloadError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Archive:
    year: int
    url: str
    month: int          # 13 = full year

    @property
    def label(self) -> str:
        return "full year" if self.month == 13 else f"to month {self.month}"


def parse_links(page: str, base_url: str) -> list[tuple[str, str]]:
    base = _BASE.search(page)          # the site uses <base href="/">: links are relative to the root
    if base:
        base_url = urljoin(base_url, unescape(base.group(1)))
    return [(urljoin(base_url, unescape(h)), unescape(re.sub(r"<[^>]+>", "", t)).strip())
            for h, t in _LINK.findall(page)]


def archive_of(url: str) -> Archive | None:
    """'.../datagis-11-2018-rar.aspx' -> Archive(2018, url, 11); yearbooks and non-RAR -> None."""
    name = url.rsplit("/", 1)[-1].lower()
    if "rar" not in name or any(s in name for s in _SKIP):
        return None
    years = re.findall(r"(?<!\d)(20\d\d)(?!\d)", name)
    if not years:
        return None
    year = int(years[-1])
    rest = name.replace(str(year), " ")
    months = [int(m) for m in re.findall(r"(?<!\d)(0[1-9]|1[0-2])(?!\d)", rest)]
    return Archive(year, url, months[-1] if months else 13)


def best_archive(links: list[tuple[str, str]], year: int) -> Archive | None:
    found = [a for url, _ in links if (a := archive_of(url)) and a.year == year]
    return max(found, key=lambda a: a.month, default=None)


class PoliceSite:
    """The statistics pages, fetched lazily and once per run."""

    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "bids-project-etl (python-requests)")
        self._index: tuple[str, str] | None = None
        self._pages: dict[str, list[tuple[str, str]]] = {}

    def _get(self, url: str) -> requests.Response:
        try:
            r = self.session.get(url, timeout=120)
            r.raise_for_status()
            return r
        except requests.RequestException as exc:
            raise DownloadError(f"cannot fetch {url}: {exc}") from exc

    def index(self) -> tuple[str, str]:
        if self._index is None:
            r = self._get(START_URL)
            self._index = (r.url, r.text)
        return self._index

    def links(self, url: str) -> list[tuple[str, str]]:
        if url not in self._pages:
            r = self._get(url)
            self._pages[url] = parse_links(r.text, r.url)
        return self._pages[url]

    def year_pages(self) -> dict[int, str]:
        base, html = self.index()
        return {int(t): url for url, t in parse_links(html, base)
                if re.fullmatch(r"20\d\d", t) and "statistika-nehodovosti" in url}

    def archive(self, year: int) -> Archive | None:
        base, html = self.index()
        # the start page itself shows the running year
        found = best_archive(parse_links(html, base), year)
        if found is None and year in self.year_pages():
            found = best_archive(self.links(self.year_pages()[year]), year)
        return found

    def download(self, url: str, target: Path) -> None:
        try:
            with self.session.get(url, timeout=300, stream=True) as r:
                r.raise_for_status()
                with target.open("wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
        except requests.RequestException as exc:
            raise DownloadError(f"cannot download {url}: {exc}") from exc


def extract_rar(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if shutil.which("unrar"):
        cmd = ["unrar", "x", "-o+", "-inul", "-y", str(archive), f"{dest}/"]
    elif shutil.which("bsdtar"):
        cmd = ["bsdtar", "-xf", str(archive), "-C", str(dest)]
    elif shutil.which("7z"):
        cmd = ["7z", "x", "-y", f"-o{dest}", str(archive)]
    else:
        raise DownloadError("cannot unpack RAR: install unrar, bsdtar (libarchive) or 7z")
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise DownloadError(f"{cmd[0]} failed on {archive.name}: {(result.stderr or result.stdout).strip()[:300]}")
    root = dest.resolve()
    for p in dest.rglob("*"):                   # nothing may land outside the folder
        if not p.resolve().is_relative_to(root):
            raise DownloadError(f"{archive.name} contains a path outside the target folder: {p}")


def read_marker(folder: Path) -> dict[str, str] | None:
    try:
        return json.loads((folder / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def ensure_year(year: int, police_dir: Path, site: PoliceSite, *, force: bool = False) -> Path:
    """Make DATA_DIR/policie/<year>/ hold the newest published archive. Returns the folder."""
    folder = police_dir / str(year)
    marker = read_marker(folder)
    has_files = bool(list_files(folder))
    if has_files and marker is None and not force:
        log.info("police %d: using the files in %s (put there by hand)", year, folder)
        return folder

    archive = site.archive(year)
    if archive is None:
        if has_files:
            log.warning("police %d: no archive on the police site any more; keeping %s", year, folder)
            return folder
        raise DownloadError(f"the police site has no data archive for {year}")
    if marker and marker.get("url") == archive.url and has_files and not force:
        log.debug("police %d: up to date (%s)", year, archive.url)
        return folder

    log.info("police %d: downloading %s (%s)", year, archive.url.rsplit("/", 1)[-1], archive.label)
    police_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=police_dir, prefix=f".{year}-") as tmp:
        tmp_dir = Path(tmp)
        rar = tmp_dir / "archive.rar"
        site.download(archive.url, rar)
        unpacked = tmp_dir / "files"
        extract_rar(rar, unpacked)
        if not list_files(unpacked):
            raise DownloadError(f"{archive.url}: the archive has no csv / xls files")
        (unpacked / MARKER).write_text(json.dumps({
            "url": archive.url, "month": archive.month, "sha256": sha256_file(rar),
            "downloaded": datetime.now(UTC).isoformat(timespec="seconds"),
        }, indent=2), encoding="utf-8")
        # swap the folders: an interrupted run never leaves a half-filled year
        old = tmp_dir / "old"
        if folder.exists():
            folder.rename(old)
        unpacked.rename(folder)
    log.info("police %d: %d files in %s", year, len(list_files(folder)), folder)
    return folder
