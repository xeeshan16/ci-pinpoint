from __future__ import annotations

import io
import json
from collections.abc import Sequence
from typing import Any

import pytest

from ci_pinpoint.cli import run
from ci_pinpoint.config import ConfigError, load_settings
from ci_pinpoint.diagnose.prompt import build_messages
from ci_pinpoint.heuristics import build_excerpt
from ci_pinpoint.models import RawLog
from ci_pinpoint.normalize import normalize
from ci_pinpoint.pipeline import explain as explain_log
from ci_pinpoint.providers.base import Completion, Message
from ci_pinpoint.providers.fake import FakeChat
from ci_pinpoint.redact import redact_log, redact_text
from ci_pinpoint.render import render_text

from .conftest import RealCase

# Shapes of real credentials; none of these values are live.
GH = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
SECRETS = [
    (f"export GITHUB_TOKEN={GH}", "github_token", GH),
    ("remote: https://x-access-token:ghs_" + "Z" * 36 + "@github.com/o/r", "github_token", "ghs_"),
    ("glpat-abcdefghij0123456789xyz", "gitlab_token", "glpat-"),
    ("AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE", "aws_access_key_id", "AKIAIOSFODNN7EXAMPLE"),
    ("token xoxb-1234567890-abcdefghij", "slack_token", "xoxb-1234567890"),
    ("OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwx", "llm_api_key", "sk-proj-"),
    ("ANTHROPIC_API_KEY=sk-ant-api03-abcdefghijklmnopqrstuv", "llm_api_key", "sk-ant-"),
    ("jdbc:postgresql://app:s3cretPass@db:5432/orders", "url_credentials", "s3cretPass"),
    ("amqp://guest:guestpw@rabbit:5672/", "url_credentials", "guestpw"),
    (
        "curl -H 'Authorization: Bearer abcdef123456789xyz' https://api.example.com",
        "authorization_header",
        "abcdef123456789xyz",
    ),
    ("spring.datasource.password=hunter2abc", "credential_assignment", "hunter2abc"),
    ('{"client_secret": "Zx9-very-long-client-secret"}', "credential_assignment", "Zx9-very"),
    ("mvn deploy --password=Sup3rSecret!", "credential_assignment", "Sup3rSecret"),
    (
        "id_token=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N",
        "jwt",
        "eyJhbGciOiJIUzI1NiJ9",
    ),
]
NOT_SECRETS = [
    "TOKEN_TTL=3600",
    "max_tokens=1024",
    "tokenizer=gpt2",
    "password: ${{ secrets.DB_PASSWORD }}",
    "password=*****",
    "Using token: [secure]",
    "Error: invalid token: expired",
    "commit 4b825dc642cb6eb9a060e54bf8d69288fbee4904",
    "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "Caused by: java.lang.IllegalArgumentException: unknown PII type: card",
    "##[error]Process completed with exit code 1.",
]


@pytest.mark.parametrize(("line", "kind", "secret"), SECRETS)
def test_secrets_are_redacted(line: str, kind: str, secret: str) -> None:
    redacted, kinds = redact_text(line)
    assert secret not in redacted
    assert f"[REDACTED:{kind}]" in redacted
    assert kinds[0] == kind


@pytest.mark.parametrize("line", NOT_SECRETS)
def test_evidence_is_left_alone(line: str) -> None:
    assert redact_text(line) == (line, [])


def test_redaction_is_idempotent() -> None:
    once, _ = redact_text(SECRETS[0][0])
    assert redact_text(once) == (once, [])


def test_private_key_blocks_are_removed_whole_and_line_numbers_kept() -> None:
    text = "\n".join(
        [
            "step 1",
            "-----BEGIN OPENSSH PRIVATE KEY-----",
            "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW",
            "QyNTUxOQAAACDx",
            "-----END OPENSSH PRIVATE KEY-----",
            "Permission denied (publickey).",
        ]
    )
    log, counts = redact_log(normalize(text))
    assert counts == {"private_key": 1}
    assert [line.no for line in log.lines] == [1, 2, 3, 4, 5, 6]
    assert all("b3BlbnNz" not in line.text and "QyNTUx" not in line.text for line in log.lines)
    assert log.lines[-1].text == "Permission denied (publickey)."


def test_real_logs_have_nothing_to_redact(real_case: RealCase) -> None:
    log = normalize(real_case.text())
    redacted, counts = redact_log(log)
    assert counts == {}
    assert redacted is log


def test_secrets_never_reach_the_prompt() -> None:
    lines = [f"line {i}" for i in range(30)]
    lines += [
        f"+ curl -H 'Authorization: token {GH}' https://api.github.com/repos/o/r",
        "Error: connection to jdbc:postgresql://app:s3cretPass@db:5432/orders refused",
        "##[error]Process completed with exit code 1.",
    ]
    log, counts = redact_log(normalize("\n".join(lines)))
    assert counts == {"github_token": 1, "url_credentials": 1}
    excerpt = build_excerpt(log, 2000)
    prompt = "\n".join(
        m.content for m in build_messages(excerpt, source="t", job_name=None, failed_steps=[])
    )
    assert GH not in prompt
    assert "s3cretPass" not in prompt
    assert "[REDACTED:url_credentials]" in prompt


def test_explain_reports_redactions_and_can_be_turned_off() -> None:
    log = (
        b"Run ./deploy.sh\n"
        b"Error: connection to jdbc:postgresql://app:s3cretPass@db:5432/orders refused\n"
        b"##[error]Process completed with exit code 1.\n"
    )

    def explain(*extra: str) -> tuple[str, str]:
        out, err = io.StringIO(), io.StringIO()
        run(
            ["explain", "-", "--no-llm", "-f", "json", "--no-cache", *extra],
            env={},
            stdin=io.BytesIO(log),
            stdout=out,
            stderr=err,
        )
        return out.getvalue(), err.getvalue()

    out, _ = explain()
    brief = json.loads(out)
    assert brief["redactions"] == {"url_credentials": 1}
    assert "s3cretPass" not in out

    out, _ = explain("--no-redact")
    assert json.loads(out)["redactions"] == {}
    assert "s3cretPass" in out


def test_redact_setting_parses_booleans() -> None:
    assert load_settings(env={"CI_PINPOINT_REDACT": "off"}, overrides={}).redact is False
    assert load_settings(env={"CI_PINPOINT_RERANK": "1"}, overrides={}).rerank is True
    with pytest.raises(ConfigError, match="true or false"):
        load_settings(env={"CI_PINPOINT_REDACT": "maybe"}, overrides={})


TRAVIS_STEP = f"""$ curl -H "X-Auth: token {GH}" https://api.example.com/deploy
curl: (22) The requested URL returned error: 401
The command "curl -H "X-Auth: token {GH}" https://api.example.com/deploy" exited with 22.
travis_fold:start:after_failure
travis_fold:end:after_failure
"""
ACTIONS_STEP = f"""##[group]Run curl -H "X-Auth: token {GH}" https://api.example.com/deploy
##[endgroup]
curl: (22) The requested URL returned error: 401
##[error]Process completed with exit code 22.
"""


class Recorder(FakeChat):
    """Keeps every prompt it is sent."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    def complete(self, messages: Sequence[Message], **kwargs: Any) -> Completion:
        self.sent += [m.content for m in messages]
        return super().complete(messages, **kwargs)


@pytest.mark.parametrize("text", [TRAVIS_STEP, ACTIONS_STEP], ids=["travis", "actions"])
def test_a_secret_in_a_step_title_is_redacted_everywhere(text: str) -> None:
    chat = Recorder()
    brief = explain_log(RawLog(text=text, source="t"), load_settings(env={}), chat)
    assert chat.sent
    assert GH not in "\n".join(chat.sent)
    assert GH not in brief.model_dump_json()
    assert GH not in render_text(brief)
    assert "curl" in brief.failed_steps[0]
    assert "[REDACTED:github_token]" in brief.failed_steps[0]


def test_secrets_in_names_from_the_ci_api_are_redacted() -> None:
    raw = RawLog(
        text="Error: boom\n",
        source="t",
        job_name=f"deploy (token={GH})",
        failed_steps=(f"Run deploy --token {GH}", "-----BEGIN RSA PRIVATE KEY-----MIIEow"),
    )
    chat = Recorder()
    brief = explain_log(raw, load_settings(env={}), chat)
    for text in (*chat.sent, brief.model_dump_json()):
        assert GH not in text
        assert "MIIEow" not in text
    assert brief.failed_steps[1] == "[REDACTED:private_key]"
    kept = explain_log(raw, load_settings(env={}, overrides={"redact": False}), None)
    assert kept.failed_steps == list(raw.failed_steps)


def test_redacted_titles_keep_their_section() -> None:
    log, counts = redact_log(normalize(TRAVIS_STEP))
    before = normalize(TRAVIS_STEP)
    assert counts == {"github_token": 2}  # the two lines, not the title made from one
    assert [(s.index, s.first_line, s.last_line, s.has_error) for s in log.sections] == [
        (s.index, s.first_line, s.last_line, s.has_error) for s in before.sections
    ]
