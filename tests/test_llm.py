from types import SimpleNamespace

from pydantic import BaseModel

from applymate.config import Settings
from applymate.llm import GeminiClient


class ProbeResult(BaseModel):
    ok: bool


class FakeModels:
    def __init__(self, response_text: str):
        self.response_text = response_text
        self.kwargs = None

    def generate_content(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(
            text=self.response_text,
            candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name="STOP"))],
        )


def _client(response_text: str) -> tuple[GeminiClient, FakeModels]:
    client = GeminiClient(
        Settings(
            _env_file=None,
            gemini_api_key="test-key-not-used",
            gemini_model="gemini-2.5-flash",
        )
    )
    models = FakeModels(response_text)
    client._sdk = SimpleNamespace(models=models)
    return client, models


def test_generate_text_limits_output_and_disables_thinking():
    client, models = _client("short reply")

    result = client.generate_text("Reply briefly.", "Be concise.")

    config = models.kwargs["config"]
    assert result == "short reply"
    assert client.last_finish_reason == "STOP"
    assert config.max_output_tokens == 512
    assert config.thinking_config.thinking_budget == 0


def test_generate_json_uses_output_limit_and_validates_schema():
    client, models = _client('{"ok": true}')

    result = client.generate_json("Set ok to true.", "Return JSON.", ProbeResult)

    config = models.kwargs["config"]
    assert result == ProbeResult(ok=True)
    assert client.last_finish_reason == "STOP"
    assert config.max_output_tokens == 2048
    assert config.thinking_config.thinking_budget == 0
    assert config.response_schema is ProbeResult
