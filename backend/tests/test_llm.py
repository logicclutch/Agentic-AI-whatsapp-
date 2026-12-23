"""The backup model: who answers when the main NVIDIA model fails. No real AI calls."""

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from backend.core import llm as M


class Broken(FakeListChatModel):
    def _call(self, *a, **k):
        raise RuntimeError("DEGRADED function cannot be invoked")


@pytest.mark.parametrize("main,said", [(Broken(responses=["x"]), "backup"), (FakeListChatModel(responses=["main"]), "main")])
def test_backup_answers_only_when_the_main_model_fails(monkeypatch, main, said):
    monkeypatch.delenv("NVIDIA_BACKUP_MODEL", raising=False)
    monkeypatch.setattr(M, "make_llm", lambda model, max_retries=2: main if model == "nvidia/main" else FakeListChatModel(responses=["backup"]))
    assert M.make_safe_llm("nvidia/main").invoke("hi").content == said


def test_when_there_is_no_backup(monkeypatch):
    monkeypatch.delenv("NVIDIA_BACKUP_MODEL", raising=False)
    assert M.backup_model("claude-sonnet-5-5") is None and M.backup_model(M.BACKUP_NVIDIA_MODEL) is None
    monkeypatch.setenv("NVIDIA_BACKUP_MODEL", "")
    assert M.backup_model("nvidia/main") is None
