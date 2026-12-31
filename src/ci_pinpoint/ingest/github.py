"""Fetch the logs of failed jobs from a GitHub Actions run or job URL.

Supported URLs::

    https://github.com/<owner>/<repo>/actions/runs/<run_id>
    https://github.com/<owner>/<repo>/actions/runs/<run_id>/attempts/<n>
    https://github.com/<owner>/<repo>/actions/runs/<run_id>/job/<job_id>

GitHub requires a token to download job logs, even for public repositories:
set ``GITHUB_TOKEN`` (or ``GH_TOKEN``). A fine-grained token with read access
to Actions is enough.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

import httpx

from ci_pinpoint.history import PassingRun
from ci_pinpoint.models import RawLog

RUN_URL = re.compile(
    r"^https?://(?P<host>[^/]+)/(?P<owner>[\w.\-]+)/(?P<repo>[\w.\-]+)/actions/runs/(?P<run>\d+)"
    r"(?:/attempts/(?P<attempt>\d+))?(?:/job/(?P<job>\d+))?/?(?:[?#].*)?$"
)
FAILED_CONCLUSIONS = frozenset({"failure", "timed_out"})
MAX_LOG_BYTES = 64 * 1024 * 1024
MAX_PASSING_RUNS = 10
# GET requests are retried on a dropped connection, a timeout, 429 and 5xx: a brief that
# downloads a log and up to ~40 API calls for passing runs should not die on one reset.
RETRIES = 2
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})

log = logging.getLogger(__name__)
# Workflow runs looked at per branch when searching for passing runs of a job.
RUNS_SCANNED = 20


class GitHubError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RunRef:
    host: str
    owner: str
    repo: str
    run_id: int
    attempt: int | None = None
    job_id: int | None = None

    @property
    def run_url(self) -> str:
        return f"https://{self.host}/{self.owner}/{self.repo}/actions/runs/{self.run_id}"


def parse_run_url(url: str) -> RunRef | None:
    match = RUN_URL.match(url.strip())
    if not match:
        return None
    return RunRef(
        host=match["host"],
        owner=match["owner"],
        repo=match["repo"],
        run_id=int(match["run"]),
        attempt=int(match["attempt"]) if match["attempt"] else None,
        job_id=int(match["job"]) if match["job"] else None,
    )


def github_token(env: Mapping[str, str]) -> str | None:
    return env.get("GITHUB_TOKEN") or env.get("GH_TOKEN") or None


class GitHubActionsClient:
    def __init__(
        self,
        *,
        token: str | None,
        api_url: str = "https://api.github.com",
        timeout_s: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        retries: int = RETRIES,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._retries = retries
        self._sleep = sleep or time.sleep
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ci-pinpoint",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._has_token = bool(token)
        self._api = api_url.rstrip("/")
        self._client = httpx.Client(
            headers=headers,
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            follow_redirects=True,
            transport=transport,
        )

    def _send(self, path: str, params: Mapping[str, str | int] | None) -> httpx.Response:
        """GET with retries (exponential back-off from 1 s) on transient failures."""
        for attempt in range(self._retries + 1):
            last = attempt == self._retries
            try:
                response = self._client.get(f"{self._api}{path}", params=params)
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                if last:
                    raise GitHubError(f"GitHub request failed: {exc}") from exc
                reason = str(exc) or type(exc).__name__
            except httpx.HTTPError as exc:
                raise GitHubError(f"GitHub request failed: {exc}") from exc
            else:
                if response.status_code not in RETRY_STATUS or last:
                    return response
                reason = f"HTTP {response.status_code}"
            log.warning(
                "GitHub request failed, retrying",
                extra={"path": path, "reason": reason, "attempt": attempt + 1},
            )
            self._sleep(2.0**attempt)
        raise AssertionError("unreachable")  # pragma: no cover

    def _get(self, path: str, params: Mapping[str, str | int] | None = None) -> httpx.Response:
        response = self._send(path, params)
        if response.status_code in (401, 403, 404) and not self._has_token:
            raise GitHubError(
                f"GitHub returned HTTP {response.status_code} for {path}. Downloading Actions logs "
                "needs a token, even for public repositories: set GITHUB_TOKEN or GH_TOKEN."
            )
        if response.status_code == 404:
            raise GitHubError(
                f"not found: {path} (check the URL, or the token's repository access)"
            )
        if response.status_code >= 400:
            raise GitHubError(
                f"GitHub returned HTTP {response.status_code} for {path}: {response.text[:200]}"
            )
        return response

    def jobs(self, ref: RunRef, *, all_attempts: bool = False) -> list[dict[str, Any]]:
        base = f"/repos/{ref.owner}/{ref.repo}/actions/runs/{ref.run_id}"
        path = f"{base}/attempts/{ref.attempt}/jobs" if ref.attempt else f"{base}/jobs"
        jobs: list[dict[str, Any]] = []
        page = 1
        while True:
            params: dict[str, str | int] = {"per_page": 100, "page": page}
            if not ref.attempt:
                params["filter"] = "all" if all_attempts else "latest"
            data = self._get(path, params).json()
            batch = data.get("jobs") or []
            jobs.extend(batch)
            if len(batch) < 100 or len(jobs) >= int(data.get("total_count") or 0):
                return jobs
            page += 1

    def job(self, ref: RunRef, job_id: int) -> dict[str, Any]:
        data: dict[str, Any] = self._get(
            f"/repos/{ref.owner}/{ref.repo}/actions/jobs/{job_id}"
        ).json()
        return data

    def run(self, ref: RunRef) -> dict[str, Any]:
        data: dict[str, Any] = self._get(
            f"/repos/{ref.owner}/{ref.repo}/actions/runs/{ref.run_id}"
        ).json()
        return data

    def completed_runs(
        self, ref: RunRef, workflow_id: int, *, branch: str, limit: int = RUNS_SCANNED
    ) -> list[dict[str, Any]]:
        """The newest completed runs of a workflow on a branch, whatever their result."""
        data = self._get(
            f"/repos/{ref.owner}/{ref.repo}/actions/workflows/{workflow_id}/runs",
            {"branch": branch, "status": "completed", "per_page": limit},
        ).json()
        runs: list[dict[str, Any]] = data.get("workflow_runs") or []
        return runs[:limit]

    def job_log(self, ref: RunRef, job_id: int) -> str:
        response = self._get(f"/repos/{ref.owner}/{ref.repo}/actions/jobs/{job_id}/logs")
        if len(response.content) > MAX_LOG_BYTES:
            raise GitHubError(f"job {job_id} log is larger than {MAX_LOG_BYTES // 2**20} MiB")
        return response.content.decode("utf-8", errors="replace")

    def close(self) -> None:
        self._client.close()


def _failed_steps(job: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        str(step.get("name"))
        for step in job.get("steps") or []
        if step.get("conclusion") in FAILED_CONCLUSIONS
    )


def fetch_failed_logs(client: GitHubActionsClient, ref: RunRef) -> list[RawLog]:
    """Logs of the failed jobs in a run (or of the one job the URL names)."""
    if ref.job_id is not None:
        jobs = [client.job(ref, ref.job_id)]
    else:
        jobs = [j for j in client.jobs(ref) if j.get("conclusion") in FAILED_CONCLUSIONS]
        if not jobs:
            raise GitHubError(f"{ref.run_url} has no failed jobs")
    logs: list[RawLog] = []
    for job in jobs:
        job_id = int(job["id"])
        logs.append(
            RawLog(
                text=client.job_log(ref, job_id),
                source=f"{ref.run_url}/job/{job_id}",
                job_name=str(job.get("name") or job_id),
                job_url=str(job.get("html_url") or f"{ref.run_url}/job/{job_id}"),
                failed_steps=_failed_steps(job),
            )
        )
    return logs


def _head_repo(run: Mapping[str, Any]) -> str | None:
    return (run.get("head_repository") or {}).get("full_name")


def find_passing_jobs(
    client: GitHubActionsClient, failed: RawLog, limit: int
) -> list[tuple[PassingRun, RunRef, int]]:
    """Passing runs of the job that produced ``failed``, same commit first.

    Looked for, in order: other attempts of the same workflow run (a re-run that
    passed), then the newest completed runs of the same workflow on the same
    branch, then on the default branch. A run counts if its job of the same name
    succeeded, whatever the rest of the run did. At most ``RUNS_SCANNED`` runs
    are looked at per branch, so this costs at most about 40 API calls and
    ``limit`` log downloads.
    """
    ref = parse_run_url(failed.source)
    if ref is None or ref.job_id is None:
        raise GitHubError(f"{failed.source} is not a GitHub Actions job")
    limit = max(0, min(limit, MAX_PASSING_RUNS))
    if limit == 0:
        return []
    name = failed.job_name or client.job(ref, ref.job_id).get("name")
    run = client.run(ref)
    sha = run.get("head_sha")
    found: list[tuple[PassingRun, RunRef, int]] = []
    taken = {ref.job_id}

    def take(candidate: Mapping[str, Any], run_ref: RunRef, same_commit: bool) -> None:
        job_id = int(candidate["id"])
        if candidate.get("name") != name or candidate.get("conclusion") != "success":
            return
        if job_id in taken:
            return
        taken.add(job_id)
        found.append(
            (
                PassingRun(source=f"{run_ref.run_url}/job/{job_id}", same_commit=same_commit),
                run_ref,
                job_id,
            )
        )

    run_ref = replace(ref, attempt=None, job_id=None)
    if int(run.get("run_attempt") or 1) > 1:
        for candidate in client.jobs(run_ref, all_attempts=True):
            take(candidate, run_ref, True)
    workflow_id = run.get("workflow_id")
    base = run.get("repository") or {}
    # The branch filter matches a name, and a fork's pull request runs under its own
    # branch name: only runs built from the same repository count, or a stranger's
    # "passing run" could set aside the very lines that explain this failure.
    searches = [(run.get("head_branch"), _head_repo(run))]
    if base.get("default_branch") and base.get("default_branch") != run.get("head_branch"):
        searches.append((base.get("default_branch"), base.get("full_name") or _head_repo(run)))
    for branch, repo in searches:
        if len(found) >= limit or workflow_id is None or not branch:
            break
        for other in client.completed_runs(ref, int(workflow_id), branch=str(branch)):
            if len(found) >= limit:
                break
            if int(other["id"]) == ref.run_id or _head_repo(other) != repo:
                continue
            other_ref = replace(run_ref, run_id=int(other["id"]))
            for candidate in client.jobs(other_ref):
                take(candidate, other_ref, other.get("head_sha") == sha)
    found.sort(key=lambda item: not item[0].same_commit)  # stable: newest first otherwise
    return found[:limit]


def fetch_passing_logs(
    client: GitHubActionsClient, failed: RawLog, limit: int
) -> list[tuple[PassingRun, str]]:
    """The logs of up to ``limit`` passing runs of the job that produced ``failed``."""
    return [
        (passing, client.job_log(run_ref, job_id))
        for passing, run_ref, job_id in find_passing_jobs(client, failed, limit)
    ]
