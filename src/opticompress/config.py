"""Runtime configuration, resolved from OPTC_* environment variables and then
overridden by explicit CLI flags."""
from __future__ import annotations

import os
from dataclasses import dataclass, replace

DEFAULT_MODELS = ("claude-fable-5",)
DEFAULT_PORT = 47821
DEFAULT_UPSTREAM = "https://api.anthropic.com"


def _bool(value, default: bool) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _models(value) -> tuple[str, ...] | None:
    if value is None:
        return None
    return tuple(p.strip() for p in str(value).split(",") if p.strip())


def _fallback(value) -> str | None:
    """Refusal-fallback model. Unset -> default; 'off'/'none'/'' -> disabled."""
    if value is None:
        return "claude-opus-4-8"
    v = str(value).strip()
    return None if v.lower() in ("off", "none", "") else v


@dataclass(frozen=True)
class Config:
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    upstream: str = DEFAULT_UPSTREAM
    models: tuple[str, ...] = DEFAULT_MODELS
    cell: str = "5x8"
    min_chars: int = 6000
    enabled: bool = True
    image_system: bool = False
    log_path: str = "~/.opticompress/events.jsonl"
    api_key: str | None = None
    fallback_model: str | None = "claude-opus-4-8"

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        e = env if env is not None else os.environ
        return cls(
            host=e.get("OPTC_HOST", "127.0.0.1"),
            port=int(e.get("OPTC_PORT", str(DEFAULT_PORT))),
            upstream=e.get("OPTC_UPSTREAM", DEFAULT_UPSTREAM).rstrip("/"),
            models=_models(e.get("OPTC_MODELS")) or DEFAULT_MODELS,
            cell=e.get("OPTC_CELL", "5x8"),
            min_chars=int(e.get("OPTC_MIN_CHARS", "6000")),
            enabled=_bool(e.get("OPTC_ENABLED"), True),
            image_system=_bool(e.get("OPTC_IMAGE_SYSTEM"), False),
            log_path=e.get("OPTC_LOG", "~/.opticompress/events.jsonl"),
            api_key=e.get("ANTHROPIC_API_KEY"),
            fallback_model=_fallback(e.get("OPTC_FALLBACK")),
        )

    def merge(self, **overrides) -> "Config":
        clean = {k: v for k, v in overrides.items() if v is not None}
        return replace(self, **clean)

    @property
    def imaging_enabled(self) -> bool:
        return self.enabled and bool(self.models) and self.models != ("off",)

    def allows_model(self, model: str | None) -> bool:
        if not self.imaging_enabled or not isinstance(model, str) or not model:
            return False
        base = model.split("[", 1)[0]
        return any(base.startswith(m) for m in self.models)

    @property
    def resolved_log_path(self) -> str:
        return os.path.expanduser(self.log_path)
