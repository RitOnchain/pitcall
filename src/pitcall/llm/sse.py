"""Server-sent events over plain HTTP.

Every service Pitcall talks to streams its reply the same way: a POST whose
response is a series of events, each one or more `data:` lines followed by a
blank line. `events` posts the request and yields each event's JSON.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .base import ModelError

TIMEOUT = httpx.Timeout(60.0, connect=10.0)


def new_client() -> httpx.AsyncClient:
    """One client per request. Tests replace this to mock the network."""
    return httpx.AsyncClient(timeout=TIMEOUT)


def error_text(body: bytes) -> str:
    """The reason inside an error reply, without the rest of what was echoed."""
    try:
        data = json.loads(body)
    except ValueError:
        return body.decode("utf-8", "replace").strip()
    found = data.get("error", data) if isinstance(data, dict) else data
    if isinstance(found, dict):
        return str(found.get("message") or found.get("status") or found.get("type") or "no reason given")
    return str(found)


async def events(url: str, headers: dict[str, str], body: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    host = httpx.URL(url).host
    async with new_client() as client:
        try:
            async with client.stream("POST", url, headers=headers, json=body) as response:
                if response.status_code >= 400:
                    reason = error_text(await response.aread())
                    raise ModelError(f"HTTP {response.status_code} from {host}: {reason}")
                data_lines: list[str] = []
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
                        continue
                    if line.strip() or not data_lines:
                        continue  # a comment, another field, or a spare blank line
                    payload, data_lines = "\n".join(data_lines), []
                    if payload == "[DONE]":
                        return
                    try:
                        event = json.loads(payload)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        yield event
                # A last event with no blank line after it.
                if data_lines and (payload := "\n".join(data_lines)) != "[DONE]":
                    try:
                        event = json.loads(payload)
                    except ValueError:
                        return
                    if isinstance(event, dict):
                        yield event
        except httpx.HTTPError as exc:
            raise ModelError(f"cannot reach {host} ({type(exc).__name__})") from None
