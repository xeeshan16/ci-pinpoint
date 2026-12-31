"""Settings: defaults < config file < environment < command-line flags.

Config file: ``.ci-pinpoint.toml`` in the working directory, or the path in
``CI_PINPOINT_CONFIG``. Keys mirror the environment variables without the
``CI_PINPOINT_`` prefix, lower-cased (``provider``, ``model``, ``base_url``,
``budget_tokens``, ``timeout_s``, ``max_retries``, ``max_output_tokens``,
``repair_attempts``, ``embedder``, ``embed_model``, ``rerank``, ``redact``,
``cache_dir``, ``concurrency``, ``test_groups``, ``step_labels``, ``compare_passing``).
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

PROVIDERS = ("auto", "ollama", "openai", "anthropic", "azure", "openai-compatible", "fake")
EMBEDDERS = ("auto", "none", "ollama", "openai", "openai-compatible", "fake")

DEFAULT_MODELS = {
    "ollama": "qwen2.5:3b",
    "openai": "gpt-4.1-mini",
    "anthropic": "claude-haiku-4-5",
}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Settings:
    provider: str = "auto"
    model: str | None = None
    base_url: str | None = None
    budget_tokens: int = 2000
    timeout_s: float = 120.0
    max_retries: int = 3
    max_output_tokens: int = 1024
    repair_attempts: int = 1
    # Off by default: on the six labelled logs, nomic-embed-text ranking did not
    # beat heuristics (docs/PROGRESS.md, day 2). The LogChunks eval decides.
    embedder: str = "none"
    embed_model: str | None = None
    # Off by default until the dev-split eval shows it helps (docs/PROGRESS.md, day 4).
    rerank: bool = False
    # Secrets are redacted from every log line before selection, prompts and output.
    redact: bool = True
    cache_dir: str | None = None
    # Failed jobs of one run are diagnosed concurrently up to this many at a time.
    # Local models (Ollama) serialise anyway, so this mainly helps hosted providers.
    concurrency: int = 4
    # Show the model the failing tests grouped by cause (two or more failing tests
    # only) and ask which groups its diagnosis explains. On since the full LogChunks
    # rerun with qwen2.5:3b: a labelled line cited in 21 of 33 logs with groups,
    # 13 without (ADR 0010, amended 2026-12-12).
    test_groups: bool = True
    # Put a label before each excerpt block naming its CI step and whether that step
    # reported an error (ADR 0016). Off until it beats the prompt without labels.
    step_labels: bool = False
    # Compare each failed GitHub Actions job with up to this many passing runs of the
    # same job and set aside the error lines they also printed (0: off). Costs one log
    # download per run and up to about 40 API calls per job.
    compare_passing: int = 0
    github_api_url: str = "https://api.github.com"

    def validate(self) -> Settings:
        if self.provider not in PROVIDERS:
            raise ConfigError(
                f"unknown provider {self.provider!r}; use one of {', '.join(PROVIDERS)}"
            )
        if self.budget_tokens < 200:
            raise ConfigError("budget_tokens must be at least 200")
        if self.timeout_s <= 0:
            raise ConfigError("timeout_s must be positive")
        if not 0 <= self.max_retries <= 10:
            raise ConfigError("max_retries must be between 0 and 10")
        if self.embedder not in EMBEDDERS:
            raise ConfigError(
                f"unknown embedder {self.embedder!r}; use one of {', '.join(EMBEDDERS)}"
            )
        if not 0 <= self.repair_attempts <= 3:
            raise ConfigError("repair_attempts must be between 0 and 3")
        if not 1 <= self.concurrency <= 32:
            raise ConfigError("concurrency must be between 1 and 32")
        if not 0 <= self.compare_passing <= 10:
            raise ConfigError("compare_passing must be between 0 and 10")
        return self


_ENV_KEYS = {
    "provider": "CI_PINPOINT_PROVIDER",
    "model": "CI_PINPOINT_MODEL",
    "base_url": "CI_PINPOINT_BASE_URL",
    "budget_tokens": "CI_PINPOINT_BUDGET_TOKENS",
    "timeout_s": "CI_PINPOINT_TIMEOUT_S",
    "max_retries": "CI_PINPOINT_MAX_RETRIES",
    "max_output_tokens": "CI_PINPOINT_MAX_OUTPUT_TOKENS",
    "repair_attempts": "CI_PINPOINT_REPAIR_ATTEMPTS",
    "embedder": "CI_PINPOINT_EMBEDDER",
    "embed_model": "CI_PINPOINT_EMBED_MODEL",
    "rerank": "CI_PINPOINT_RERANK",
    "redact": "CI_PINPOINT_REDACT",
    "cache_dir": "CI_PINPOINT_CACHE_DIR",
    "concurrency": "CI_PINPOINT_CONCURRENCY",
    "test_groups": "CI_PINPOINT_TEST_GROUPS",
    "step_labels": "CI_PINPOINT_STEP_LABELS",
    "compare_passing": "CI_PINPOINT_COMPARE_PASSING",
    "github_api_url": "GITHUB_API_URL",
}


def _coerce(name: str, value: Any) -> Any:
    types = {f.name: f.type for f in fields(Settings)}
    kind = str(types[name])
    if kind == "bool":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
        raise ConfigError(f"{name} must be true or false, got {value!r}")
    try:
        if kind == "int":
            return int(value)
        if kind == "float":
            return float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be a number, got {value!r}") from exc
    return str(value) if value is not None else None


def _from_mapping(base: Settings, values: Mapping[str, Any], origin: str) -> Settings:
    known = {f.name for f in fields(Settings)}
    unknown = set(values) - known
    if unknown:
        raise ConfigError(f"{origin}: unknown setting(s) {', '.join(sorted(unknown))}")
    return replace(base, **{k: _coerce(k, v) for k, v in values.items()})


def load_settings(
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> Settings:
    env = os.environ if env is None else env
    settings = Settings()

    config_path = env.get("CI_PINPOINT_CONFIG")
    path = Path(config_path) if config_path else (cwd or Path.cwd()) / ".ci-pinpoint.toml"
    if config_path and not path.is_file():
        raise ConfigError(f"CI_PINPOINT_CONFIG points to {path}, which does not exist")
    if path.is_file():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path}: {exc}") from exc
        settings = _from_mapping(settings, data, str(path))

    from_env = {name: env[key] for name, key in _ENV_KEYS.items() if env.get(key)}
    settings = _from_mapping(settings, from_env, "environment")

    if overrides:
        settings = _from_mapping(
            settings, {k: v for k, v in overrides.items() if v is not None}, "flags"
        )
    return settings.validate()
