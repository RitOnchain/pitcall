"""Model adapters, offline: each is run against a mocked transport that
replies in the service's own stream format."""

import asyncio
import json

import httpx
import pytest

from pitcall.config import Config, ConfigError, checked_url, is_this_computer, split_spec
from pitcall.llm import ModelError, ScriptedModel, connect, sse
from pitcall.llm.base import Message

TALK = [Message("system", "write command lines"), Message("user", "buy bitcoin")]


def stream(*events, done=True):
    """A server-sent-events reply made of these JSON events."""
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + ("data: [DONE]\n\n" if done else "")
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


@pytest.fixture
def net(monkeypatch):
    """Replace the network: `net(handler)` returns the list of requests seen."""

    def install(handler):
        seen = []

        def record(request):
            seen.append(request)
            return handler(request)

        monkeypatch.setattr(sse, "new_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(record)))
        return seen

    return install


def reply(model, messages=TALK):
    async def collect():
        return [piece async for piece in model.stream(messages, max_tokens=64)]

    return asyncio.run(collect())


def chat_chunks(*pieces):
    return stream(*({"choices": [{"delta": {"content": p}}]} for p in pieces))


# ---- chat-completions services ----


def test_openrouter_streams_text_and_sends_its_key(net, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key-123456789")
    seen = net(lambda r: chat_chunks("buy BTC ", "risk 0.5%\n"))
    model = connect("openrouter:vendor/some-model:free", Config())
    assert model.name == "openrouter:vendor/some-model:free"
    assert reply(model) == ["buy BTC ", "risk 0.5%\n"]
    request = seen[0]
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer or-key-123456789"
    body = json.loads(request.content)
    assert body["model"] == "vendor/some-model:free" and body["stream"] is True and body["max_tokens"] == 64
    assert body["messages"] == [
        {"role": "system", "content": "write command lines"},
        {"role": "user", "content": "buy bitcoin"},
    ]


def test_each_chat_service_goes_to_its_own_address_with_its_own_key(net, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key-000000")
    monkeypatch.setenv("GROQ_API_KEY", "groq-key-0000000")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-key-000")
    seen = net(lambda r: chat_chunks("pnl\n"))
    for spec in ("openai:m", "groq:m", "deepseek:m"):
        assert reply(connect(spec, Config())) == ["pnl\n"]
    assert [r.url.host for r in seen] == ["api.openai.com", "api.groq.com", "api.deepseek.com"]
    assert [r.headers["authorization"] for r in seen] == [
        "Bearer openai-key-000000",
        "Bearer groq-key-0000000",
        "Bearer deepseek-key-000",
    ]
    # OpenAI's own API names the output limit differently.
    assert "max_completion_tokens" in json.loads(seen[0].content) and "max_tokens" in json.loads(seen[1].content)


def test_local_servers_need_no_key(net, monkeypatch):
    monkeypatch.delenv("OPENAI_COMPATIBLE_API_KEY", raising=False)
    seen = net(lambda r: chat_chunks("positions\n"))
    for spec in ("ollama:llama", "lmstudio:x", "vllm:x", "openai-compatible:x"):
        assert reply(connect(spec, Config())) == ["positions\n"]
    assert [(r.url.host, r.url.port) for r in seen] == [
        ("localhost", 11434),
        ("localhost", 1234),
        ("localhost", 8000),
        ("localhost", 8000),
    ]
    assert all("authorization" not in r.headers for r in seen)


def test_a_missing_key_is_said_before_anything_is_sent(net, monkeypatch):
    for name in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    seen = net(lambda r: chat_chunks("x"))
    for spec, variable in (
        ("openrouter:m", "OPENROUTER_API_KEY"),
        ("anthropic:m", "ANTHROPIC_API_KEY"),
        ("gemini:m", "GEMINI_API_KEY"),
    ):
        with pytest.raises(ModelError, match=variable):
            reply(connect(spec, Config()))
    assert seen == []


def test_stream_details(net, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key-123456789")
    model = connect("openrouter:m", Config())
    # Role-only and empty chunks, usage chunks and comments carry no text.
    net(
        lambda r: httpx.Response(
            200,
            content=(
                b": keep-alive\n\n"
                b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
                b'data: {"choices":[{"delta":{"content":""}}]}\n\n'
                b'data: {"choices":[{"delta":{"content":"halt"}}]}\n\n'
                b'data: {"choices":[],"usage":{"total_tokens":9}}\n\n'
                b"data: not json\n\n"
                b'data: {"choices":[{"delta":{"content":"\\n"}}]}'  # no blank line after the last event
            ),
        )
    )
    assert reply(model) == ["halt", "\n"]
    # An event split over two data lines is one event.
    net(
        lambda r: httpx.Response(
            200, content=b'data: {"choices":\ndata: [{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        )
    )
    assert reply(model) == ["ok"]
    # Nothing after [DONE] is read.
    net(lambda r: httpx.Response(200, content=b'data: [DONE]\n\ndata: {"choices":[{"delta":{"content":"late"}}]}\n\n'))
    assert reply(model) == []


def test_errors_are_plain_and_never_show_a_key(net, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key-123456789")
    model = connect("openrouter:m", Config())
    net(
        lambda r: httpx.Response(
            401, json={"error": {"message": "bad key or-key-123456789", "code": 401}, "user": "u_1"}
        )
    )
    with pytest.raises(ModelError) as e:
        reply(model)
    text = str(e.value)
    assert (
        text.startswith("HTTP 401 from openrouter.ai: bad key") and "or-key-123456789" not in text and "u_1" not in text
    )

    net(lambda r: httpx.Response(502, content=b"<html>bad gateway</html>"))
    with pytest.raises(ModelError, match="HTTP 502 from openrouter.ai"):
        reply(model)
    net(lambda r: stream({"error": {"message": "model overloaded"}}))
    with pytest.raises(ModelError, match="openrouter: model overloaded"):
        reply(model)

    def down(request):
        raise httpx.ConnectError("no route to host")

    net(down)
    with pytest.raises(ModelError, match=r"cannot reach openrouter.ai \(ConnectError\)"):
        reply(model)


# ---- Anthropic ----


def test_anthropic_streams_text_and_keeps_the_system_prompt_apart(net, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ant-key-12345678")
    seen = net(
        lambda r: stream(
            {"type": "message_start", "message": {"usage": {"input_tokens": 12}}},
            {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hm"}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "close ETH"}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": " 50%\n"}},
            {"type": "message_stop"},
            done=False,
        )
    )
    model = connect("anthropic:some-model", Config())
    assert reply(model) == ["close ETH", " 50%\n"]
    request = seen[0]
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == "ant-key-12345678" and request.headers["anthropic-version"]
    body = json.loads(request.content)
    assert body["system"] == "write command lines" and body["max_tokens"] == 64 and body["stream"] is True
    assert body["messages"] == [{"role": "user", "content": "buy bitcoin"}]


def test_anthropic_errors_and_cut_off_replies(net, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ant-key-12345678")
    model = connect("anthropic:m", Config())
    net(lambda r: stream({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "buy"}}, done=False))
    with pytest.raises(ModelError, match="cut off"):
        reply(model)
    net(lambda r: stream({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}, done=False))
    with pytest.raises(ModelError, match="anthropic: Overloaded"):
        reply(model)


# ---- Gemini ----


def test_gemini_streams_text_and_sends_the_key_in_a_header(net, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "goog-key-1234567")
    seen = net(
        lambda r: stream(
            {"candidates": [{"content": {"parts": [{"text": "planning", "thought": True}, {"text": "flatten\n"}]}}]},
            {"usageMetadata": {"promptTokenCount": 9}},
            done=False,
        )
    )
    model = connect("gemini:models/some-flash", Config())
    assert model.name == "gemini:some-flash" and reply(model) == ["flatten\n"]
    request = seen[0]
    assert request.url.path == "/v1beta/models/some-flash:streamGenerateContent"
    assert request.headers["x-goog-api-key"] == "goog-key-1234567" and "key" not in dict(request.url.params)
    body = json.loads(request.content)
    assert body["systemInstruction"] == {"parts": [{"text": "write command lines"}]}
    assert body["contents"] == [{"role": "user", "parts": [{"text": "buy bitcoin"}]}]
    assert body["generationConfig"]["maxOutputTokens"] == 64

    net(lambda r: stream({"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota"}}, done=False))
    with pytest.raises(ModelError, match="gemini: quota"):
        reply(model)
    # A turn by the assistant is called "model" there.
    seen = net(lambda r: stream(done=False))
    reply(model, [Message("user", "a"), Message("assistant", "b"), Message("user", "c")])
    assert [t["role"] for t in json.loads(seen[0].content)["contents"]] == ["user", "model", "user"]


# ---- names and addresses ----


def test_specs():
    assert split_spec("openrouter:a/b:free") == ("openrouter", "a/b:free")
    assert split_spec(" Ollama : llama ") == ("ollama", "llama")
    assert split_spec("anthropic") == ("anthropic", "")
    assert connect("fake:").name == "fake:demo" and connect("fake:ether").script.startswith('say "Going long ether')
    for bad in ("nope:x", "anthropic:", "openrouter", "whisper-local:base"):
        with pytest.raises(ConfigError):
            connect(bad, Config())


def test_the_scripted_model_writes_its_script_in_pieces():
    model = ScriptedModel('buy ETH\ndone "x"\n', piece=4)
    pieces = reply(model)
    assert "".join(pieces) == 'buy ETH\ndone "x"\n' and len(pieces) == 5 and model.calls == [TALK]


def test_addresses_can_be_moved_but_only_somewhere_safe(monkeypatch):
    cfg = Config()
    assert cfg.url("openai") == "https://api.openai.com/v1"
    monkeypatch.setenv("PITCALL_OLLAMA_BASE_URL", "http://127.0.0.1:9999/v1/")
    assert cfg.url("ollama") == "http://127.0.0.1:9999/v1"
    cfg.urls["openrouter"] = "https://gateway.example.com/v1"
    assert cfg.url("openrouter") == "https://gateway.example.com/v1"
    for bad, why in (
        ("http://192.168.1.20:11434/v1", "https"),  # a key in the clear on the network
        ("https://user:secret-pass@example.com/v1", "user name or password"),
        ("ftp://example.com", "must start with"),
        ("https://example.com:port", "not a valid URL"),
        ("example.com/v1", "must start with"),
    ):
        with pytest.raises(ConfigError, match=why) as e:
            checked_url("openrouter", bad)
        assert "secret-pass" not in str(e.value) and "192.168" not in str(e.value)
    with pytest.raises(ConfigError, match="unknown service"):
        cfg.url("nope")


def test_this_computer():
    for host in ("localhost", "LOCALHOST.", "127.0.0.1", "127.8.8.8", "::1", "[::1]", "::ffff:127.0.0.1"):
        assert is_this_computer(host), host
    for host in ("", None, "localhost.example.com", "10.0.0.1", "8.8.8.8", "example.com", "::ffff:10.0.0.1"):
        assert not is_this_computer(host), host


def test_keys_come_from_the_environment_at_the_moment_of_use(monkeypatch):
    cfg = Config()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert cfg.key("gemini") is None and cfg.key_variable("gemini") is None
    monkeypatch.setenv("GOOGLE_API_KEY", "second-choice-key")
    assert (cfg.key_variable("gemini"), cfg.key("gemini")) == ("GOOGLE_API_KEY", "second-choice-key")
    monkeypatch.setenv("GEMINI_API_KEY", "first-choice-key")
    assert (cfg.key_variable("gemini"), cfg.key("gemini")) == ("GEMINI_API_KEY", "first-choice-key")
    assert "key" not in repr(cfg).lower().replace("key_", "")  # nothing about keys is held in the settings
