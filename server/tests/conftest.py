import os

import pytest


@pytest.fixture(autouse=True)
def mock_llm_mode(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "mock")
