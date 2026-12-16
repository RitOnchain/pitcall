"""A scripted model for tests and the offline demo: it "writes" fixed text a
few characters at a time, with no key and no network.

    fake:            says it is the scripted model
    fake:ether       a sample order, as a model might write it
    ScriptedModel("buy BTC risk 0.5%\\n")   any text, for tests
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from .base import Message

SCRIPTS = {
    "": 'say "This is the scripted model. Add a real one for free-form speech."\ndone "demo"\n',
    "ether": 'say "Going long ether with a 1.5 ATR stop."\nbuy ETH risk 0.5% stop 1.5atr\ndone "proposed"\n',
}


class ScriptedModel:
    def __init__(self, script: str = SCRIPTS[""], piece: int = 7, name: str = "fake:demo"):
        self.script, self.piece, self.name = script, max(1, piece), name
        self.calls: list[list[Message]] = []  # every conversation it was given

    async def stream(self, messages: list[Message], max_tokens: int = 300) -> AsyncIterator[str]:
        self.calls.append(list(messages))
        for start in range(0, len(self.script), self.piece):
            yield self.script[start : start + self.piece]
