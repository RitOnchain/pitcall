"""Keep keys out of anything shown, spoken, logged or journalled.

A service that rejects a request sometimes repeats the key in its error. So
every error from outside passes through `scrub` first. It hides:

- the value of any environment variable whose name looks like a secret
  (ends in KEY, TOKEN, SECRET or PASSWORD), wherever it appears;
- common key shapes (sk-..., gsk_..., AIza..., JSON web tokens);
- whatever follows "Bearer", and key-like query parameters in a URL.
"""

from __future__ import annotations

import os
import re

HIDDEN = "[hidden]"
_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)$", re.I)
_SHAPES = [
    re.compile(r"\b(?:sk|pk|rk|gsk|xai|or)[-_][A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}"),
]
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[^\s\"',;]+")
_QUERY = re.compile(r"(?i)([?&](?:key|api[_-]?key|token|access[_-]?token|secret|signature)=)[^&\s\"']+")
_HEADER = re.compile(
    r"(?i)\b((?:x-)?api[_-]?key|authorization|x-goog-api-key)(\"?\s*[:=]\s*\"?)(?!bearer\b|basic\b)[^\s\"',;]+"
)
_URL_LOGIN = re.compile(r"(?i)(\b[a-z][a-z0-9+.\-]*://)[^/\s@]+@")


def known_secrets() -> list[str]:
    """Secret values in this process's environment, longest first."""
    values = {v for name, v in os.environ.items() if _NAME.search(name) and len(v) >= 8}
    return sorted(values, key=len, reverse=True)


def scrub(text: object, limit: int = 300) -> str:
    """`text` with anything key-like hidden, cut to `limit` characters."""
    out = str(text)[:20000]
    for value in known_secrets():
        out = out.replace(value, HIDDEN)
    out = _URL_LOGIN.sub(rf"\1{HIDDEN}@", out)
    out = _BEARER.sub(rf"\1 {HIDDEN}", out)
    out = _HEADER.sub(rf"\1\2{HIDDEN}", out)
    out = _QUERY.sub(rf"\1{HIDDEN}", out)
    for shape in _SHAPES:
        out = shape.sub(HIDDEN, out)
    return out[:limit]
