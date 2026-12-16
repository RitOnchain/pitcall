"""What Pitcall needs from a model: text, a piece at a time.

A model is optional and has one job: turn loose speech into lines of the
command grammar (brain/planner.py). So the contract is small. A model takes
the conversation and yields its reply as it is written, and that is all.

Adding a service: write `llm/<name>.py` with a class that has `name` and
`stream`, and add it to SERVICES in config.py and WIRES in llm/__init__.py.
Use plain HTTP (llm/sse.py), raise ModelError for anything that goes wrong,
and test it with a mocked transport (tests/test_llm.py).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from ..secrets import scrub


@dataclass(frozen=True)
class Message:
    role: str  # "system", "user" or "assistant"
    content: str


class ModelError(RuntimeError):
    """The model could not answer. The message is safe to show: keys are
    scrubbed from it here, whatever the service sent back."""

    def __init__(self, message: object):
        super().__init__(scrub(message))


class Model(Protocol):
    name: str

    def stream(self, messages: list[Message], max_tokens: int = 300) -> AsyncIterator[str]:
        """Yield the reply as pieces of text, in order, as they arrive."""
        ...
