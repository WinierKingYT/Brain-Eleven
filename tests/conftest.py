"""Shared test setup."""

from __future__ import annotations

import pytest

from brain_eleven.vault import embeddings as emb_mod


@pytest.fixture(autouse=True)
def _no_background_embed_process():
    """B16: never start a real detached `embed sync` from a test (it would call the test's fake Ollama later)."""
    emb_mod.set_bg_spawn_override(lambda root: None)
    yield
    emb_mod.set_bg_spawn_override(None)
