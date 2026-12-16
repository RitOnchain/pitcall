"""Chat-completions services: OpenAI, OpenRouter, Groq, DeepSeek, and local
servers such as Ollama, LM Studio and vLLM. They all accept the same request
at `<address>/chat/completions` and stream the same reply.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from .base import Message, ModelError
from .sse import events


class ChatModel:
    def __init__(self, service: str, model: str, url: str, key: str | None, key_hint: str = ""):
        self.service, self.model, self.url, self._key, self._key_hint = service, model, url, key, key_hint
        self.name = f"{service}:{model}"

    def request(self, messages: list[Message], max_tokens: int) -> dict:
        body: dict = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": True,
            "temperature": 0.2,
        }
        # OpenAI's own API names the limit differently from the servers that copy it.
        body["max_completion_tokens" if self.service == "openai" else "max_tokens"] = max_tokens
        return body

    async def stream(self, messages: list[Message], max_tokens: int = 300) -> AsyncIterator[str]:
        if self._key_hint and not self._key:
            raise ModelError(f"no key for {self.service}: set {self._key_hint}")
        headers = {"content-type": "application/json"}
        if self._key:
            headers["authorization"] = f"Bearer {self._key}"
        async for event in events(f"{self.url}/chat/completions", headers, self.request(messages, max_tokens)):
            if "error" in event:
                error = event["error"]
                raise ModelError(f"{self.service}: {error.get('message') if isinstance(error, dict) else error}")
            for choice in event.get("choices") or []:
                piece = (choice.get("delta") or {}).get("content")
                if isinstance(piece, str) and piece:
                    yield piece
