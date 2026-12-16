"""Anthropic's Messages API."""

from __future__ import annotations

from collections.abc import AsyncIterator

from .base import Message, ModelError
from .sse import events

VERSION = "2023-06-01"


class AnthropicModel:
    def __init__(self, model: str, url: str, key: str | None):
        self.model, self.url, self._key = model, url, key
        self.name = f"anthropic:{model}"

    def request(self, messages: list[Message], max_tokens: int) -> dict:
        body: dict = {
            "model": self.model,
            "max_tokens": max_tokens,
            "stream": True,
            "messages": [{"role": m.role, "content": m.content} for m in messages if m.role != "system"],
        }
        # The system prompt is a field of its own here, not a message.
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        if system:
            body["system"] = system
        return body

    async def stream(self, messages: list[Message], max_tokens: int = 300) -> AsyncIterator[str]:
        if not self._key:
            raise ModelError("no key for anthropic: set ANTHROPIC_API_KEY")
        headers = {"x-api-key": self._key, "anthropic-version": VERSION, "content-type": "application/json"}
        finished = False
        async for event in events(f"{self.url}/messages", headers, self.request(messages, max_tokens)):
            kind = event.get("type")
            if kind == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str) and delta["text"]:
                    yield delta["text"]
            elif kind == "error":
                error = event.get("error") or {}
                raise ModelError(f"anthropic: {error.get('message') or error.get('type') or 'error'}")
            elif kind == "message_stop":
                finished = True
        if not finished:
            raise ModelError("anthropic: the reply was cut off")
