"""Speech-to-text adapters, offline."""

import asyncio
import io
import wave

import httpx
import pytest

from pitcall.audio.stt import LocalWhisper, Scripted, SpeechError, WhisperAPI, clip_seconds, connect, language_code
from pitcall.config import Config, ConfigError


def wav(seconds=1.0, rate=16000, channels=1, width=2):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as clip:
        clip.setnchannels(channels)
        clip.setsampwidth(width)
        clip.setframerate(rate)
        clip.writeframes(b"\x01\x00" * int(seconds * rate) * channels * (width // 2))
    return buf.getvalue()


def mocked(monkeypatch, cls, handler):
    """Make every client of `cls` talk to `handler`. Returns the requests seen
    and the options each client was made with."""
    seen, made = [], []
    real = cls.client

    def client(self):
        options = real(self)
        made.append({"trust_env": options.trust_env, "follow_redirects": options.follow_redirects})

        def record(request):
            seen.append(request)
            return handler(request)

        return httpx.AsyncClient(transport=httpx.MockTransport(record))

    monkeypatch.setattr(cls, "client", client)
    return seen, made


def hear(stt, clip=None):
    return asyncio.run(stt.transcribe(clip or wav()))


def test_a_hosted_service_gets_the_clip_the_model_and_the_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key-000000")
    seen, _ = mocked(monkeypatch, WhisperAPI, lambda r: httpx.Response(200, json={"text": " Buy bitcoin. "}))
    stt = connect("openai:some-transcribe-model", Config(stt_language="pt-BR"))
    assert stt.name == "openai:some-transcribe-model" and hear(stt) == "Buy bitcoin."
    request = seen[0]
    assert str(request.url) == "https://api.openai.com/v1/audio/transcriptions"
    assert request.headers["authorization"] == "Bearer openai-key-000000"
    body = request.content
    assert b'name="model"' in body and b"some-transcribe-model" in body and b"RIFF" in body
    assert b'name="language"' in body and b"\r\npt\r\n" in body  # the region is dropped


def test_groq_and_a_server_of_your_own(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "groq-key-0000000")
    monkeypatch.delenv("OPENAI_COMPATIBLE_API_KEY", raising=False)
    seen, _ = mocked(monkeypatch, WhisperAPI, lambda r: httpx.Response(200, json={"text": "flatten"}))
    assert hear(connect("groq:whisper-x", Config())) == "flatten"
    assert hear(connect("openai-compatible:whisper-x", Config())) == "flatten"
    assert seen[0].url.host == "api.groq.com" and seen[0].headers["authorization"] == "Bearer groq-key-0000000"
    assert seen[1].url.host == "localhost" and "authorization" not in seen[1].headers  # a key is optional there
    assert b'name="language"' not in seen[0].content  # none set: the service detects it


def test_a_missing_key_is_said_before_any_audio_leaves(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    seen, _ = mocked(monkeypatch, WhisperAPI, lambda r: httpx.Response(200, json={"text": "x"}))
    stt = connect("openai:m", Config())
    assert stt.key_missing
    with pytest.raises(SpeechError, match="set OPENAI_API_KEY"):
        hear(stt)
    assert seen == []


def test_failures_are_plain_and_never_show_a_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key-000000")
    stt = connect("openai:m", Config())
    mocked(monkeypatch, WhisperAPI, lambda r: httpx.Response(401, text="bad key openai-key-000000"))
    with pytest.raises(SpeechError) as e:
        hear(stt)
    assert "HTTP 401 from openai:m" in str(e.value) and "openai-key-000000" not in str(e.value)

    def down(request):
        raise httpx.ConnectError("refused")

    for handler, expect in (
        (down, "cannot reach openai:m"),
        (lambda r: httpx.Response(200, text="<html>"), "not a transcript"),
        (lambda r: httpx.Response(200, json=["x"]), "not a transcript"),
        (lambda r: httpx.Response(302, headers={"location": "https://elsewhere.example"}), "redirect"),
    ):
        mocked(monkeypatch, WhisperAPI, handler)
        with pytest.raises(SpeechError, match=expect):
            hear(stt)
    mocked(monkeypatch, WhisperAPI, lambda r: httpx.Response(200, json={"text": None}))
    assert hear(stt) == ""  # silence is not an error


def test_local_whisper_keeps_the_audio_on_this_computer(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "must-never-be-sent")
    seen, made = mocked(monkeypatch, LocalWhisper, lambda r: httpx.Response(200, json={"text": "short ether"}))
    stt = connect("whisper-local", Config())
    assert stt.name == "whisper-local:whisper-1" and not stt.key_missing
    assert hear(stt) == "short ether"
    assert str(seen[0].url) == "http://127.0.0.1:8178/v1/audio/transcriptions"
    assert "authorization" not in seen[0].headers
    assert made == [{"trust_env": False, "follow_redirects": False}]  # no proxies, no redirects
    assert connect("whisper-local:base.en", Config()).model == "base.en"


@pytest.mark.parametrize(
    "address",
    [
        "http://localhost:8178/v1",  # a name can be pointed somewhere else
        "https://whisper.example.com/v1",
        "http://192.168.1.5:8178/v1",
        "http://user:pw@127.0.0.1:8178/v1",
        "ftp://127.0.0.1/v1",
    ],
)
def test_local_whisper_refuses_any_address_that_is_not_a_loopback_ip(address):
    with pytest.raises(ConfigError):
        LocalWhisper("", address)
    cfg = Config()
    cfg.urls["whisper-local"] = address
    with pytest.raises(ConfigError):
        connect("whisper-local", cfg)


def test_loopback_forms_that_are_accepted():
    assert LocalWhisper("", "http://127.0.0.1:9000/v1/").url == "http://127.0.0.1:9000/v1"
    assert LocalWhisper("", "http://[::1]:9000/v1").url == "http://[::1]:9000/v1"


def test_clips_are_checked_before_they_are_sent_anywhere():
    assert clip_seconds(wav(1.5)) == pytest.approx(1.5)
    for bad, why in (
        (b"webm-or-anything-else", "not a WAV"),
        (b"", "not a WAV"),
        (wav(61), "longer than 60"),
        (wav(channels=2), "16-bit mono"),
        (wav(width=1), "16-bit mono"),
        (wav(rate=4000), "sample rate"),
    ):
        with pytest.raises(ValueError, match=why):
            clip_seconds(bad)


def test_specs_and_languages():
    assert asyncio.run(connect("fake:buy bitcoin", Config()).transcribe(b"")) == "buy bitcoin"
    assert isinstance(connect("fake:", Config()), Scripted)
    for bad in ("openai:", "groq", "siri:x", "anthropic:x", "gemini:x"):
        with pytest.raises(ConfigError):
            connect(bad, Config())
    assert [language_code(c) for c in ("es", "ES", "pt-BR", "pt_BR", "", "auto", " fr ")] == [
        "es",
        "es",
        "pt",
        "pt",
        "",
        "",
        "fr",
    ]
    for bad in ("english please", "e", "1234", "日本語"):
        with pytest.raises(ConfigError):
            language_code(bad)
    with pytest.raises(ConfigError):
        connect("openai:m", Config(stt_language="not a code"))
