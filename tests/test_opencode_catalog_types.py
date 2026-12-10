"""OpenCode mixed catalogs must only supply chat selections and free fallbacks."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from openai.types import Model

from providers.opencode import OpencodeClient, OpencodeGoClient, refresh_free_models


def model(mid, **extra):
    # Use real SDK models: upstream fields such as type live in model_extra.
    return Model(id=mid, object="model", created=0, owned_by="opencode", **extra)


@pytest.mark.parametrize("client_cls", [OpencodeClient, OpencodeGoClient])
def test_catalog_only_advertises_chat_and_legacy_models(client_cls):
    rows = [model("legacy"), model("explicit-chat", type="chat"),
            model("metadata-unavailable", type=None)]
    rows += [model("native-" + kind, type=kind) for kind in
             ["video", "image", "embedding", "decision", "realtime", "transcription"]]
    with patch("providers.opencode.OpenAI") as sdk:
        sdk.return_value.models.list.return_value = SimpleNamespace(data=rows)
        client = client_cls({"api_key": "test-key"})
        assert client.get_models() == ["explicit-chat", "legacy", "metadata-unavailable"]


def test_free_discovery_excludes_non_chat_models(tmp_path, monkeypatch):
    import providers.opencode as module
    monkeypatch.setattr(module, "_FREE_CACHE_FILE", str(tmp_path / "free.json"))
    monkeypatch.setattr(module, "_send_notification", lambda *args: None)
    rows = [model("chat-free", type="chat"), model("legacy-free"),
            model("big-pickle", type="chat"), model("jev-1.13-free", type="decision"),
            model("video-free", type="video"), model("paid-chat", type="chat")]
    source = SimpleNamespace(models=SimpleNamespace(list=lambda: rows))
    assert refresh_free_models(source) == ["big-pickle", "chat-free", "legacy-free"]


def test_go_free_discovery_excludes_decision_models():
    rows = [model("chat-free", type="chat"), model("decision-free", type="decision")]
    with patch("providers.opencode.OpenAI") as sdk:
        sdk.return_value.models.list.return_value = SimpleNamespace(data=rows)
        assert OpencodeGoClient({"api_key": "test-key"}).get_free_models() == ["chat-free"]
