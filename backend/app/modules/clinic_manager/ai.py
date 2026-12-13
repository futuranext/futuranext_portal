"""IA do Clinic Manager: cliente próprio (chave FN_CLINIC_OPENAI_API_KEY) e medição de consumo.

Não usa a chave nem o código do atendente do Barber Manager. Cada chamada devolve os tokens usados,
que o chamador registra em clinic_manager.ai_usage (sem o conteúdo das mensagens).
"""

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

logger = logging.getLogger("uvicorn.error")
OPENAI_URL = "https://api.openai.com/v1/chat/completions"


class AIUnavailable(Exception):
    """Falha temporária ou de configuração do provedor."""

    def __init__(self, code: str, usage: "Usage | None" = None):
        super().__init__(code)
        self.code, self.usage = code, usage


@dataclass
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    duration_ms: int = 0
    status: str = "ok"


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Reply:
    text: str
    usage: Usage
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


class Chat(Protocol):
    model: str

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Reply: ...


class OpenAIChat:
    def __init__(self, client: httpx.Client, api_key: str, model: str, *, max_tokens: int = 1000,
                 timeout: float = 30.0, temperature: float = 0.3):
        self.client, self.api_key, self.model = client, api_key, model
        self.max_tokens, self.timeout, self.temperature = max_tokens, timeout, temperature

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Reply:
        payload: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": self.temperature,
                                   "max_tokens": self.max_tokens}
        if tools:
            payload |= {"tools": tools, "tool_choice": "auto", "parallel_tool_calls": False}
        started = time.monotonic()
        try:
            response = self.client.post(OPENAI_URL, json=payload, timeout=self.timeout, follow_redirects=False,
                                        headers={"Authorization": f"Bearer {self.api_key}"})
        except httpx.HTTPError as error:
            usage = Usage(self.model, duration_ms=int((time.monotonic() - started) * 1000), status="error")
            raise AIUnavailable(type(error).__name__, usage) from None
        elapsed = int((time.monotonic() - started) * 1000)
        if response.status_code != 200:
            logger.warning(json.dumps({"event": "clinic_ai_error", "status": response.status_code}))
            raise AIUnavailable(f"HTTP_{response.status_code}", Usage(self.model, duration_ms=elapsed, status="error"))
        try:
            body = response.json()
            message = body["choices"][0]["message"]
            counted = body.get("usage") or {}
        except (ValueError, KeyError, IndexError, TypeError):
            raise AIUnavailable("INVALID_RESPONSE", Usage(self.model, duration_ms=elapsed, status="error")) from None
        details = counted.get("prompt_tokens_details") or {}
        usage = Usage(str(body.get("model") or self.model)[:64], int(counted.get("prompt_tokens") or 0),
                      int(counted.get("completion_tokens") or 0), int(details.get("cached_tokens") or 0), elapsed)
        calls = []
        for item in message.get("tool_calls") or []:
            try:
                arguments = json.loads(item["function"].get("arguments") or "{}")
            except (ValueError, KeyError, TypeError):
                arguments = None
            calls.append(ToolCall(str(item.get("id")), str(item["function"]["name"]),
                                  arguments if isinstance(arguments, dict) else {"_invalido": True}))
        raw: dict[str, Any] = {"role": "assistant", "content": message.get("content")}
        if message.get("tool_calls"):
            raw["tool_calls"] = message["tool_calls"]
        return Reply(str(message.get("content") or "").strip(), usage, calls, raw)


def chat_from_settings(settings, client: httpx.Client, *, temperature: float = 0.3) -> OpenAIChat | None:
    key = settings.clinic_openai_api_key
    if key is None:
        return None
    return OpenAIChat(client, key.get_secret_value(), settings.clinic_openai_model,
                      max_tokens=settings.clinic_openai_max_output_tokens,
                      timeout=float(settings.clinic_openai_timeout_seconds), temperature=temperature)
