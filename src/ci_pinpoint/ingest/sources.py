"""Load logs from a file (plain or .gz), stdin, a GitHub Actions URL or a GitLab job URL."""

from __future__ import annotations

import gzip
import logging
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import BinaryIO

import httpx

from ci_pinpoint.history import PassingRun
from ci_pinpoint.ingest.github import (
    GitHubActionsClient,
    GitHubError,
    fetch_failed_logs,
    fetch_passing_logs,
    github_token,
    parse_run_url,
)
from ci_pinpoint.ingest.gitlab import (
    GitLabClient,
    fetch_gitlab_logs,
    gitlab_api_url,
    gitlab_auth_headers,
    parse_gitlab_url,
)
from ci_pinpoint.models import RawLog

MAX_FILE_BYTES = 256 * 1024 * 1024

log = logging.getLogger(__name__)


class SourceError(ValueError):
    pass


def _decode(data: bytes) -> str:
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data.decode("utf-8", errors="replace")


def read_stream(stream: BinaryIO, name: str = "stdin") -> RawLog:
    data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise SourceError(f"{name} is larger than {MAX_FILE_BYTES // 2**20} MiB")
    return RawLog(text=_decode(data), source=name)


def load_sources(
    source: str,
    *,
    env: Mapping[str, str],
    api_url: str = "https://api.github.com",
    timeout_s: float = 60.0,
    transport: httpx.BaseTransport | None = None,
    stdin: BinaryIO | None = None,
) -> list[RawLog]:
    """Resolve SOURCE into one or more raw logs (one per failed job for a run or pipeline)."""
    if source == "-":
        return [read_stream(stdin or sys.stdin.buffer)]
    if source.startswith(("http://", "https://")):
        ref = parse_run_url(source)
        if ref is not None:
            client = GitHubActionsClient(
                token=github_token(env), api_url=api_url, timeout_s=timeout_s, transport=transport
            )
            try:
                return fetch_failed_logs(client, ref)
            finally:
                client.close()
        gl_ref = parse_gitlab_url(source)
        if gl_ref is not None:
            gl_client = GitLabClient(
                api_url=gitlab_api_url(gl_ref, env),
                headers=gitlab_auth_headers(env, gl_ref.host),
                timeout_s=timeout_s,
                transport=transport,
            )
            try:
                return fetch_gitlab_logs(gl_client, gl_ref)
            finally:
                gl_client.close()
        raise SourceError(
            "unsupported URL; expected https://github.com/<owner>/<repo>/actions/runs/<id>"
            "[/job/<job_id>] or https://<gitlab-host>/<project>/-/jobs/<id> (or /-/pipelines/<id>)"
        )
    path = Path(source)
    if not path.is_file():
        raise SourceError(f"{source}: no such file")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise SourceError(f"{source} is larger than {MAX_FILE_BYTES // 2**20} MiB")
    return [RawLog(text=_decode(path.read_bytes()), source=str(path))]


def load_passing(
    raws: list[RawLog],
    limit: int,
    *,
    env: Mapping[str, str],
    api_url: str = "https://api.github.com",
    timeout_s: float = 60.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, list[tuple[PassingRun, str]]]:
    """Passing runs of each failed GitHub Actions job, by the failed log's source.

    A job with no passing run gets an empty list (and so no comparison), and so does a
    job whose passing runs could not be fetched: the comparison is optional, so a GitHub
    error here is logged and never stops the diagnosis.
    """
    jobs = [raw for raw in raws if parse_run_url(raw.source) is not None]
    if not jobs:
        raise SourceError(
            "--compare-passing needs a GitHub Actions run or job URL; for a log file, "
            "give passing runs' logs with --passing-log"
        )
    client = GitHubActionsClient(
        token=github_token(env), api_url=api_url, timeout_s=timeout_s, transport=transport
    )
    found: dict[str, list[tuple[PassingRun, str]]] = {}
    try:
        for raw in jobs:
            try:
                found[raw.source] = fetch_passing_logs(client, raw, limit)
            except GitHubError as exc:
                log.warning(
                    "could not fetch passing runs; diagnosing without them",
                    extra={"source": raw.source, "error": str(exc)},
                )
                found[raw.source] = []
    finally:
        client.close()
    return found


def read_passing_files(paths: list[str]) -> list[tuple[PassingRun, str]]:
    """Passing runs' logs given as files (plain or .gz), for any CI."""
    out: list[tuple[PassingRun, str]] = []
    for name in paths:
        path = Path(name)
        if not path.is_file():
            raise SourceError(f"{name}: no such file")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise SourceError(f"{name} is larger than {MAX_FILE_BYTES // 2**20} MiB")
        out.append((PassingRun(source=str(path)), _decode(path.read_bytes())))
    return out
