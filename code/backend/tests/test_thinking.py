import json

import httpx
import pytest

from imodar.llm import OllamaClient
from imodar.synthesizer import Synthesizer


@pytest.mark.parametrize("think", [True, False])
def test_choice_is_sent_to_ollama_per_call(warehouse, think):
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": "ok"}})

    llm = OllamaClient(think=not think, api_style="ollama")
    llm._http = httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond))
    result = warehouse.execute("SELECT 1 AS n")
    Synthesizer(llm).synthesize("q", result.sql, result.df, 1, think=think)
    assert sent[0]["think"] is think and llm.think is not think


def test_invalid_plan_is_reported_as_a_model_failure():
    llm = OllamaClient(api_style="ollama")
    llm._http = httpx.Client(
        base_url="http://test",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"message": {"content": ""}})),
    )
    with pytest.raises(RuntimeError):
        llm.chat_json([], {})


@pytest.mark.parametrize("think", [True, False])
def test_openai_style_chat_and_schema(think):
    seen = []

    def respond(request):
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"status": "ok"}'}}]})

    llm = OllamaClient(api_style="openai", model="qwen3.8:27b")
    llm._http = httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond))
    schema = {"type": "object", "properties": {"status": {"type": "string"}}}
    parsed = llm.chat_json([{"role": "user", "content": "hi"}], json_schema=schema, think=think)
    assert parsed == {"status": "ok"}
    path, payload = seen[0]
    assert path == "/v1/chat/completions"
    assert payload["chat_template_kwargs"] == {"enable_thinking": think}
    assert payload["response_format"]["type"] == "json_schema"
    assert payload["response_format"]["json_schema"]["schema"] == schema


def test_openai_style_health_and_models():
    def respond(request):
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json={"data": [{"id": "qwen3.8:27b"}]})

    llm = OllamaClient(api_style="openai")
    llm._http = httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond))
    assert llm.is_alive() is True
    assert llm.list_models() == ["qwen3.8:27b"]
