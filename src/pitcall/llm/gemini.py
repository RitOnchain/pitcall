"""Google's Gemini API (streamGenerateContent)."""

from __future__ import annotations

from collections.abc import AsyncIterator

from .base import Message, ModelError
from .sse import events


class GeminiModel:
    def __init__(self, model: str, url: str, key: str | None):
        self.model = model.removeprefix("models/")
        self.url, self._key = url, key
        self.name = f"gemini:{self.model}"

    def request(self, messages: list[Message], max_tokens: int) -> dict:
        turns = [
            {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
            for m in messages
            if m.role != "system"
        ]
        body: dict = {"contents": turns, "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.2}}
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        return body

    async def stream(self, messages: list[Message], max_tokens: int = 300) -> AsyncIterator[str]:
        if not self._key:
            raise ModelError("no key for gemini: set GEMINI_API_KEY")
        # The key goes in a header, never in the address, so it cannot end up in a log of URLs.
        headers = {"x-goog-api-key": self._key, "content-type": "application/json"}
        url = f"{self.url}/models/{self.model}:streamGenerateContent?alt=sse"
        async for event in events(url, headers, self.request(messages, max_tokens)):
            if "error" in event:
                error = event["error"] if isinstance(event["error"], dict) else {}
                raise ModelError(f"gemini: {error.get('message') or error.get('status') or 'error'}")
            for candidate in event.get("candidates") or []:
                for part in (candidate.get("content") or {}).get("parts") or []:
                    # Parts marked as thoughts are the model's notes, not its reply.
                    if isinstance(part.get("text"), str) and part["text"] and not part.get("thought"):
                        yield part["text"]
