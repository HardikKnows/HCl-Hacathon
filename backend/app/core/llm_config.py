"""
Settings for the OPTIONAL LLM narrator (OpenAI).

SECURITY RULES IMPLEMENTED HERE
-------------------------------
* The key is read from the environment, which python-dotenv fills from
  backend/.env (git-ignored). It is never hard-coded.
* ``LLMSettings.__repr__`` hides the key, so printing or logging the settings
  object cannot leak it.
* ``redact()`` removes anything that looks like an API key from error messages
  before they are logged or returned to the frontend. OpenAI error messages can
  echo a partly-masked key, so we strip those too.
* Only ``public_status()`` is ever sent to the frontend: whether the narrator is
  enabled, the model ID and the provider. It never includes the key.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import re

from dotenv import load_dotenv

from app.core import config

# Load backend/.env if it exists. override=False: real environment variables win.
load_dotenv(config.BACKEND_DIR / ".env", override=False)

# Matches OpenAI-style keys, including partly masked ones ("sk-proj-abc...xyz", "sk-****1234").
_KEY_RE = re.compile(r"sk-[A-Za-z0-9_\-\*\.]{4,}")


def redact(text: str) -> str:
    """Remove anything that looks like an API key from a message."""
    return _KEY_RE.sub("[REDACTED]", str(text))


@dataclass(frozen=True)
class LLMSettings:
    """Everything the OpenAI narrator needs. The key is kept private."""

    api_key: str
    model: str
    base_url: str
    timeout_seconds: float
    enabled_flag: bool

    @property
    def enabled(self) -> bool:
        """The narrator is used only if switched on AND both key and model are set."""
        return self.enabled_flag and bool(self.api_key) and bool(self.model)

    def __repr__(self) -> str:  # never show the key
        return (f"LLMSettings(model={self.model!r}, base_url={self.base_url!r}, "
                f"key_configured={bool(self.api_key)}, enabled={self.enabled})")

    def public_status(self) -> dict:
        """Safe to send to the browser: no key, only configuration state."""
        reason = None
        if not self.enabled_flag:
            reason = "Disabled by SCI_LLM_ENABLED=false."
        elif not self.api_key:
            reason = "OPENAI_API_KEY is not set in backend/.env."
        elif not self.model:
            reason = "OPENAI_MODEL is not set in backend/.env."
        return {"provider": "openai", "enabled": self.enabled, "model": self.model or None,
                "key_configured": bool(self.api_key), "reason_disabled": reason}


def load_llm_settings() -> LLMSettings:
    """Read the settings from the environment (called per request, so .env edits apply after a restart)."""
    return LLMSettings(
        api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        model=os.getenv("OPENAI_MODEL", "").strip(),
        base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        timeout_seconds=float(os.getenv("SCI_LLM_TIMEOUT_SECONDS", "45")),
        enabled_flag=os.getenv("SCI_LLM_ENABLED", "true").strip().lower() not in ("0", "false", "no"),
    )
