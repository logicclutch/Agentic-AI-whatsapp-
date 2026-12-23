"""Picks and creates the AI model, so every agent uses the same setup.

Model choice (first match wins):
  1. EVAL_MODEL in .env       (used by the prompt tests to compare models)
  2. GROQ_MODEL in .env       (if GROQ_API_KEY is set)
  3. NVIDIA_MODEL in .env     (if NVIDIA_API_KEY is set)
  4. claude-sonnet-5-5        (needs ANTHROPIC_API_KEY)

The chat page also uses a backup model when an NVIDIA model fails (NVIDIA_BACKUP_MODEL). The prompt tests do not.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_NVIDIA_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
BACKUP_NVIDIA_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"


def load_env() -> None:
    load_dotenv(ROOT / ".env")


def provider_of(model: str) -> str:
    if model.startswith("claude"):
        return "anthropic"
    if model.startswith("nvidia/"):
        return "nvidia"
    # Other names (like openai/gpt-oss-20b) exist on both: use the one we have a key for.
    if os.environ.get("NVIDIA_API_KEY") and not os.environ.get("GROQ_API_KEY"):
        return "nvidia"
    return "groq"


def default_model() -> str:
    if os.environ.get("EVAL_MODEL"):
        return os.environ["EVAL_MODEL"]
    if os.environ.get("GROQ_API_KEY"):
        return os.environ.get("GROQ_MODEL") or "openai/gpt-oss-20b"
    if os.environ.get("NVIDIA_API_KEY"):
        return os.environ.get("NVIDIA_MODEL") or DEFAULT_NVIDIA_MODEL
    return DEFAULT_MODEL


def backup_model(model: str) -> str | None:
    """The model that answers when this one fails, or None. NVIDIA_BACKUP_MODEL= (empty) in .env switches it off."""
    if provider_of(model) != "nvidia":
        return None
    backup = os.environ.get("NVIDIA_BACKUP_MODEL", BACKUP_NVIDIA_MODEL)
    return backup if backup and backup != model else None


def make_safe_llm(model: str):
    """make_llm() that switches to the backup model by itself, for each call, when the main one fails."""
    backup = backup_model(model)
    if not backup:
        return make_llm(model)
    return make_llm(model, max_retries=1).with_fallbacks([make_llm(backup)])


def make_llm(model: str | None = None, max_retries: int = 2):
    model = model or default_model()
    if provider_of(model) == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(model=model, max_tokens=1024, max_retries=max_retries)

    if provider_of(model) == "nvidia":
        from langchain_openai import ChatOpenAI  # NVIDIA's API uses the OpenAI format

        # Room for models that think first: with 4096 the thinking sometimes used it all and the reply was empty.
        return ChatOpenAI(model=model, base_url=NVIDIA_BASE_URL,
                          api_key=os.environ.get("NVIDIA_API_KEY"), temperature=0,
                          max_tokens=8192, timeout=120, max_retries=max_retries)

    from langchain_groq import ChatGroq

    # gpt-oss models "think" before answering; the thinking is kept out of the reply text.
    return ChatGroq(model=model, temperature=0, max_tokens=4096, max_retries=max_retries)
