"""Provedor de IA atrás de uma interface simples (troca de provedor fica restrita a este arquivo)."""

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

logger = logging.getLogger("uvicorn.error")
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
TRANSCRIPTION_URL = "https://api.openai.com/v1/audio/transcriptions"


class LLMUnavailable(Exception):
    """Falha temporária ou de configuração do provedor; a mensagem volta para a fila."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Completion:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    # Mensagem do assistente como o provedor espera recebê-la de volta no histórico.
    raw: dict[str, Any] = field(default_factory=dict)


class LLMProvider(Protocol):
    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Completion: ...


class OpenAIChat:
    def __init__(self, client: httpx.Client, api_key: str, model: str, *, timeout: float = 40.0):
        self.client, self.api_key, self.model, self.timeout = client, api_key, model, timeout

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Completion:
        payload: dict[str, Any] = {
            "model": self.model, "messages": messages, "temperature": 0.3, "max_tokens": 700,
        }
        if tools:
            payload |= {"tools": tools, "tool_choice": "auto", "parallel_tool_calls": False}
        try:
            response = self.client.post(
                OPENAI_URL, json=payload, timeout=self.timeout, follow_redirects=False,
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
        except httpx.HTTPError as error:
            raise LLMUnavailable(type(error).__name__) from None
        if response.status_code != 200:
            logger.warning(json.dumps({"event": "barber_bot_llm_error", "status": response.status_code}))
            raise LLMUnavailable(f"HTTP_{response.status_code}")
        try:
            message = response.json()["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise LLMUnavailable("INVALID_RESPONSE") from None
        calls = []
        for item in message.get("tool_calls") or []:
            try:
                arguments = json.loads(item["function"].get("arguments") or "{}")
            except (ValueError, KeyError, TypeError):
                arguments = None
            calls.append(ToolCall(str(item.get("id")), str(item["function"]["name"]),
                                  arguments if isinstance(arguments, dict) else {"_invalido": True}))
        raw = {"role": "assistant", "content": message.get("content")}
        if message.get("tool_calls"):
            raw["tool_calls"] = message["tool_calls"]
        return Completion(str(message.get("content") or "").strip(), calls, raw)


class TranscriptionUnavailable(Exception):
    """O áudio não pôde ser transcrito agora (provedor fora ou resposta inválida)."""


class Transcriber(Protocol):
    def transcribe(self, audio: bytes, mimetype: str) -> str: ...


AUDIO_EXTENSIONS = {"audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/aac": "m4a",
                    "audio/wav": "wav", "audio/webm": "webm", "audio/x-wav": "wav", "audio/amr": "amr"}


class OpenAITranscriber:
    """Áudio do cliente vira texto (o atendente responde sempre por texto)."""

    def __init__(self, client: httpx.Client, api_key: str, model: str, *, timeout: float = 60.0):
        self.client, self.api_key, self.model, self.timeout = client, api_key, model, timeout

    def transcribe(self, audio: bytes, mimetype: str) -> str:
        base = mimetype.split(";")[0].strip().lower()
        extension = AUDIO_EXTENSIONS.get(base, "ogg")
        try:
            response = self.client.post(
                TRANSCRIPTION_URL, timeout=self.timeout, follow_redirects=False,
                headers={"Authorization": f"Bearer {self.api_key}"},
                data={"model": self.model, "language": "pt", "response_format": "json"},
                files={"file": (f"audio.{extension}", audio, base or "audio/ogg")},
            )
        except httpx.HTTPError as error:
            raise TranscriptionUnavailable(type(error).__name__) from None
        if response.status_code != 200:
            logger.warning(json.dumps({"event": "barber_bot_transcription_error", "status": response.status_code}))
            raise TranscriptionUnavailable(f"HTTP_{response.status_code}")
        try:
            return " ".join(str(response.json()["text"]).split())
        except (ValueError, KeyError, TypeError):
            raise TranscriptionUnavailable("INVALID_RESPONSE") from None
