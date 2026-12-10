"""Client for the local Ollama LLM endpoint."""

from __future__ import annotations

import json
from typing import Any

import httpx

from . import config


class OllamaClient:
    def __init__(
        self,
        base_url: str = config.LLM_URL,
        model: str = config.OLLAMA_MODEL,
        timeout_s: float = config.OLLAMA_TIMEOUT_S,
        think: bool = config.OLLAMA_THINK,
        api_style: str = config.LLM_API_STYLE,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self.think = think
        self.api_style = api_style.lower()
        self._http = httpx.Client(base_url=self.base_url, timeout=self.timeout_s)

    def is_alive(self) -> bool:
        path = "/v1/models" if self.api_style == "openai" else "/api/tags"
        try:
            r = self._http.get(path, timeout=5.0)
            return r.status_code == 200
        except Exception:
            return False

    def list_models(self) -> list[str]:
        path = "/v1/models" if self.api_style == "openai" else "/api/tags"
        try:
            r = self._http.get(path, timeout=5.0)
            if r.status_code == 200:
                data = r.json()
                if self.api_style == "openai":
                    return [m["id"] for m in data.get("data", [])]
                return [m["name"] for m in data.get("models", [])]
        except Exception:
            pass
        return [self.model]

    def chat(
        self,
        messages: list[dict[str, str]],
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
        think: bool | None = None,
    ) -> str:
        """Call Ollama /api/chat or an OpenAI-compatible /v1/chat/completions endpoint.

        If json_schema is provided, enforces structured JSON output.
        """
        use_think = self.think if think is None else think

        if self.api_style == "openai":
            path = "/v1/chat/completions"
            payload: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "temperature": temperature,
                # llama-server uses chat_template_kwargs for Qwen/DeepSeek thinking toggle.
                "chat_template_kwargs": {"enable_thinking": use_think},
            }
            if json_schema is not None:
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "response",
                        "strict": True,
                        "schema": json_schema,
                    },
                }
        else:
            path = "/api/chat"
            payload = {
                "model": self.model,
                "messages": messages,
                "stream": False,
                "options": {
                    "temperature": temperature,
                },
                # Thinking toggle (for models like qwen3 / deepseek that support it)
                "think": use_think,
            }
            if json_schema is not None:
                payload["format"] = json_schema

        try:
            resp = self._http.post(path, json=payload)
            resp.raise_for_status()
            data = resp.json()
            if self.api_style == "openai":
                choices = data.get("choices") or []
                content = choices[0].get("message", {}).get("content", "") if choices else ""
            else:
                content = data.get("message", {}).get("content", "")
            return content.strip()
        except httpx.HTTPStatusError as e:
            detail = e.response.text.strip()[:300]
            suffix = f" — {detail}" if detail else ""
            raise RuntimeError(f"LLM request failed ({self.base_url}): {e}{suffix}") from e
        except httpx.HTTPError as e:
            raise RuntimeError(f"LLM request failed ({self.base_url}): {e}") from e

    def chat_json(
        self,
        messages: list[dict[str, str]],
        json_schema: dict[str, Any],
        temperature: float = 0.0,
        think: bool | None = None,
    ) -> dict[str, Any]:
        raw = self.chat(messages, json_schema=json_schema, temperature=temperature, think=think)
        # Parse JSON; sometimes models wrap in markdown code blocks even with schema
        cleaned = raw
        if "```json" in cleaned:
            cleaned = cleaned.split("```json", 1)[1].split("```", 1)[0].strip()
        elif "```" in cleaned:
            cleaned = cleaned.split("```", 1)[1].split("```", 1)[0].strip()

        try:
            return json.loads(cleaned)
        except json.JSONDecodeError as err:
            raise RuntimeError(f"Model output is not valid JSON:\nRaw:\n{raw}") from err
