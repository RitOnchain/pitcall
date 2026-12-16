"""Speech to text, for browsers without their own or for voice that must
stay on this computer.

    openai:<model>             OpenAI's transcription endpoint
    groq:<model>               Groq's
    openai-compatible:<model>  a server of your own; a key is optional
    whisper-local[:<model>]    a Whisper server on this computer
    fake:<text>                always "hears" the same text (tests)

The cockpit records while you hold the talk key, turns the clip into a
16 kHz mono WAV in the browser and posts it to Pitcall, which passes it on
to one of these.

`whisper-local` is strict about where the audio goes: the address must be a
literal loopback address (127.0.0.1 or ::1), proxy settings are ignored, a
redirect is refused instead of followed, and no key is sent.
"""

from __future__ import annotations

import io
import ipaddress
import wave
from typing import Protocol

import httpx

from ..config import Config, ConfigError, split_spec
from ..secrets import scrub

MAX_SECONDS = 60.0


class SpeechError(RuntimeError):
    """Transcription failed. The message is safe to show."""

    def __init__(self, message: object):
        super().__init__(scrub(message))


class Transcriber(Protocol):
    name: str

    async def transcribe(self, wav: bytes) -> str: ...


def clip_seconds(wav: bytes) -> float:
    """The length of a 16-bit mono WAV clip, or ValueError saying what is wrong with it."""
    try:
        with wave.open(io.BytesIO(wav), "rb") as clip:
            if clip.getnchannels() != 1 or clip.getsampwidth() != 2:
                raise ValueError("the clip must be 16-bit mono")
            rate, frames = clip.getframerate(), clip.getnframes()
    except (wave.Error, EOFError):
        raise ValueError("that is not a WAV file") from None
    if not 8000 <= rate <= 48000:
        raise ValueError(f"unsupported sample rate {rate}")
    seconds = frames / rate
    if seconds > MAX_SECONDS:
        raise ValueError(f"the clip is longer than {MAX_SECONDS:.0f} seconds")
    return seconds


def literal_loopback(url: str) -> str:
    """The address, if its host is written as a loopback IP. A name such as
    "localhost" is refused: names can be pointed somewhere else."""
    parts = httpx.URL(url)
    try:
        ok = ipaddress.ip_address(parts.host).is_loopback
    except ValueError:
        ok = False
    if parts.scheme not in ("http", "https") or not ok or parts.userinfo:
        raise ConfigError("whisper-local must be at a loopback address such as http://127.0.0.1:8178/v1")
    return url.rstrip("/")


class WhisperAPI:
    """Any server with an OpenAI-style `/audio/transcriptions` endpoint."""

    def __init__(self, service: str, model: str, url: str, key: str | None, language: str = "", key_hint: str = ""):
        self.service, self.model, self.url, self._key = service, model, url, key
        self.language, self._key_hint = language, key_hint
        self.name = f"{service}:{model}"

    @property
    def key_missing(self) -> bool:
        return bool(self._key_hint) and not self._key

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0))

    async def transcribe(self, wav: bytes) -> str:
        if self.key_missing:
            raise SpeechError(f"no key for {self.service}: set {self._key_hint}")
        fields = {"model": self.model, "response_format": "json"}
        if self.language:
            fields["language"] = self.language
        headers = {"authorization": f"Bearer {self._key}"} if self._key else {}
        try:
            async with self.client() as client:
                reply = await client.post(
                    f"{self.url}/audio/transcriptions",
                    headers=headers,
                    data=fields,
                    files={"file": ("speech.wav", wav, "audio/wav")},
                )
        except httpx.HTTPError as exc:
            raise SpeechError(f"cannot reach {self.name} ({type(exc).__name__})") from None
        if 300 <= reply.status_code < 400:
            raise SpeechError(f"{self.name} answered with a redirect, which is refused")
        if reply.status_code >= 400:
            raise SpeechError(f"HTTP {reply.status_code} from {self.name}: {reply.text[:200]}")
        try:
            return str(reply.json().get("text") or "").strip()
        except (ValueError, AttributeError):
            raise SpeechError(f"{self.name} sent a reply that is not a transcript") from None


class LocalWhisper(WhisperAPI):
    """A Whisper server on this computer. The audio does not leave it."""

    def __init__(self, model: str, url: str, language: str = ""):
        super().__init__("whisper-local", model or "whisper-1", literal_loopback(url), None, language)

    def client(self) -> httpx.AsyncClient:
        # No proxies from the environment and no redirects: both could carry the audio away.
        return httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=2.0), trust_env=False, follow_redirects=False)


class Scripted:
    def __init__(self, text: str = ""):
        self.text, self.name, self.calls = text, "fake", 0

    async def transcribe(self, wav: bytes) -> str:
        self.calls += 1
        return self.text


def language_code(value: str) -> str:
    """ "es", "ES", "pt-BR" -> "es", "es", "pt". "" and "auto" -> ""."""
    code = value.strip().lower().replace("_", "-").split("-")[0]
    if code in ("", "auto"):
        return ""
    if not (code.isalpha() and code.isascii() and 2 <= len(code) <= 3):
        raise ConfigError(f"stt_language must be a language code such as 'es', got {value!r}")
    return code


def connect(spec: str, config: Config) -> Transcriber:
    service, model = split_spec(spec)
    language = language_code(config.stt_language)
    if service == "fake":
        return Scripted(model)
    if service == "whisper-local":
        return LocalWhisper(model, config.url("whisper-local"), language)
    if service not in ("openai", "groq", "openai-compatible"):
        raise ConfigError(f"unknown speech-to-text {spec!r}; use openai:, groq:, openai-compatible: or whisper-local")
    if not model:
        raise ConfigError(f"{spec!r} needs a model name, like {service}:<model>")
    info = config.service(service)
    hint = " or ".join(info.key_vars) if info.key_required else ""
    return WhisperAPI(service, model, config.url(service), config.key(service), language, key_hint=hint)
