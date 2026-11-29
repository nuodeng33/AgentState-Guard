import json

import pytest

from agentguard.ai.provider import AIProviderError, OpenAICompatibleProvider, ProviderConfig
from tests.test_ai_provider_closure import upstream


def test_division_draft_preserves_recipient_order_and_keeps_local_ids_private():
    recipients = [
        {"session_id": "private-one", "source_id": "local", "provider": "CODEX", "read_only": False},
        {"session_id": "private-two", "source_id": "wsl-private-library", "provider": "CODEX", "read_only": True},
    ]
    with upstream() as (remote, endpoint):
        provider = OpenAICompatibleProvider(ProviderConfig(base_url=endpoint, model="fixture-model"))
        remote.analysis = {"instructions": ["检查字幕", "核对声音"]}
        assert provider.divide_work("检查片尾", recipients) == [
            {"session_id": "private-one", "input": "检查字幕"}, {"session_id": "private-two", "input": "核对声音"}
        ]
        method, path, body = remote.requests[-1]
        assert method == "POST" and path.endswith("/chat/completions")
        user = json.loads(body["messages"][-1]["content"])
        assert user["goal"] == "检查片尾"
        assert user["recipients"][1] == {"provider": "CODEX", "read_only": True, "environment": "wsl"}
        assert "private" not in json.dumps(user)
        remote.analysis = {"instructions": ["检查字幕"]}
        with pytest.raises(AIProviderError, match="COORDINATOR_INVALID_DRAFT"):
            provider.divide_work("检查片尾", recipients)
