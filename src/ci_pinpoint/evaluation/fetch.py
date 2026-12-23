"""Download the LogChunks dataset from Zenodo and verify its checksums.

LogChunks is published under CC BY 4.0 at https://doi.org/10.5281/zenodo.3632351
and is not vendored in this repository. :func:`fetch_logchunks` downloads every
file of the record into a directory, checks each against the checksum Zenodo
publishes, and unpacks the zip archive. Running it again is a no-op once the
files are present and verified.

After a verified download the checksums are written next to the files
(``.zenodo-<record>.json``). A later run that finds every file still matching them
needs no network: a Zenodo record's files never change, so asking Zenodo again would
only add a way to fail (a cached dataset in CI used to break the build whenever the
records API refused the runner). A copy fetched before the manifest existed is still
used when Zenodo is unreachable, if its archive matches the sha256 its unpack marker
recorded after the verified download.
"""

from __future__ import annotations

import hashlib
import json
import logging
import zipfile
from pathlib import Path, PurePosixPath

import httpx

from ci_pinpoint.evaluation.dataset import DatasetError

log = logging.getLogger(__name__)

LOGCHUNKS_RECORD = "3632351"
ZENODO_API = "https://zenodo.org/api/records/{record}"


def _digest(path: Path, algorithm: str) -> str:
    h = hashlib.new(algorithm)
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _manifest_path(dest: Path, record: str) -> Path:
    return dest / f".zenodo-{record}.json"


def _verified_offline(dest: Path, record: str) -> list[Path] | None:
    """The files, if a manifest from an earlier verified fetch exists and all still match."""
    manifest = _manifest_path(dest, record)
    try:
        recorded = json.loads(manifest.read_text(encoding="utf-8"))
        files = {str(name): str(checksum) for name, checksum in recorded["files"].items()}
    except (OSError, ValueError, KeyError, AttributeError):
        return None
    paths: list[Path] = []
    for name, checksum in files.items():
        if PurePosixPath(name).name != name:
            return None
        algorithm, expected = checksum.split(":", 1)
        target = dest / name
        try:
            if not target.is_file() or _digest(target, algorithm) != expected:
                return None
        except ValueError:  # an unknown algorithm in a hand-edited manifest
            return None
        paths.append(target)
    return paths or None


def _verified_archives(dest: Path) -> list[Path]:
    """Archives whose unpack marker (written after a verified download) still matches."""
    found: list[Path] = []
    for marker in sorted(dest.glob(".*.zip.unpacked")):
        archive = dest / marker.name[1 : -len(".unpacked")]
        try:
            if archive.is_file() and marker.read_text() == _digest(archive, "sha256"):
                found.append(archive)
        except OSError:
            continue
    return found


def _write_manifest(dest: Path, record: str, checksums: dict[str, str]) -> None:
    payload = {"record": record, "files": checksums}
    manifest = _manifest_path(dest, record)
    manifest.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _safe_extract(archive: Path, dest: Path) -> None:
    """Unzip, refusing members that would land outside ``dest``."""
    root = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            name = PurePosixPath(member.filename)
            target = (dest / name).resolve()
            if name.is_absolute() or not target.is_relative_to(root):
                raise DatasetError(f"{archive.name}: unsafe path in archive: {member.filename}")
        zf.extractall(dest)


def fetch_logchunks(
    dest: Path,
    *,
    record: str = LOGCHUNKS_RECORD,
    api_url: str = ZENODO_API,
    client: httpx.Client | None = None,
    timeout_s: float = 120.0,
) -> list[Path]:
    """Download and unpack the record into ``dest``; return the downloaded files."""
    dest.mkdir(parents=True, exist_ok=True)
    offline = _verified_offline(dest, record)
    if offline is not None:
        log.info("dataset verified against recorded checksums", extra={"files": len(offline)})
        _unpack(offline, dest)
        return offline
    own = client is None
    http = client or httpx.Client(timeout=timeout_s, follow_redirects=True)
    try:
        try:
            meta = http.get(api_url.format(record=record))
            meta.raise_for_status()
            entries = meta.json()["files"]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            archives = _verified_archives(dest)
            if not archives:
                raise DatasetError(f"could not read Zenodo record {record}: {exc}") from exc
            # Each archive passed Zenodo's checksum when it was downloaded; its unpack marker
            # holds its sha256 from then. Record that, so the next run needs no network.
            log.warning(
                "Zenodo unreachable; using the archives verified when they were downloaded",
                extra={"record": record, "error": str(exc), "files": len(archives)},
            )
            _write_manifest(
                dest, record, {p.name: f"sha256:{_digest(p, 'sha256')}" for p in archives}
            )
            return archives
        paths: list[Path] = []
        checksums: dict[str, str] = {}
        for entry in entries:
            name = PurePosixPath(str(entry["key"])).name
            algorithm, expected = str(entry["checksum"]).split(":", 1)
            target = dest / name
            if target.exists() and _digest(target, algorithm) == expected:
                log.info("dataset file present", extra={"file": name})
            else:
                log.info("downloading", extra={"file": name, "bytes": entry.get("size")})
                partial = target.with_name(target.name + ".part")
                try:
                    with http.stream("GET", str(entry["links"]["self"])) as resp:
                        resp.raise_for_status()
                        with partial.open("wb") as fh:
                            for chunk in resp.iter_bytes():
                                fh.write(chunk)
                except httpx.HTTPError as exc:
                    partial.unlink(missing_ok=True)
                    raise DatasetError(f"download of {name} failed: {exc}") from exc
                actual = _digest(partial, algorithm)
                if actual != expected:
                    partial.unlink()
                    raise DatasetError(f"{name}: {algorithm} is {actual}, expected {expected}")
                partial.replace(target)
            paths.append(target)
            checksums[name] = f"{algorithm}:{expected}"
    finally:
        if own:
            http.close()
    _unpack(paths, dest)
    _write_manifest(dest, record, checksums)
    return paths


def _unpack(paths: list[Path], dest: Path) -> None:
    for path in paths:
        if path.suffix == ".zip":
            marker = dest / f".{path.name}.unpacked"
            digest = _digest(path, "sha256")
            if not marker.exists() or marker.read_text() != digest:
                _safe_extract(path, dest)
                marker.write_text(digest)
