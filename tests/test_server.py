"""The local server: who may talk to it, and what goes over the socket."""

import io
import json
import wave

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pitcall.audio.stt import Scripted
from pitcall.desk import Desk
from pitcall.market.sim import SimFeed
from pitcall.server.app import Cockpit, allowed_hosts, create_app

PORT = 8787
ORIGIN = f"http://127.0.0.1:{PORT}"
TOKEN = "test-token-0123456789abcdef"


def wav(seconds=1.0, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes(b"\x01\x00" * int(seconds * rate))
    return buf.getvalue()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(stt=None, note=""):
    clock = Clock()
    desk = Desk(SimFeed(speed=60.0, start=1797400000.0, wall=clock), None, wall=clock)
    cockpit = Cockpit(desk, port=PORT, token=TOKEN, stt=stt, note=note, tick_seconds=0)
    client = TestClient(create_app(cockpit), base_url=ORIGIN)
    return client, cockpit, clock


def socket(client, token=TOKEN, origin=ORIGIN, host=f"127.0.0.1:{PORT}"):
    # The test client does not derive Host from its base URL for sockets, so it is set here.
    headers = {"host": host}
    if origin:
        headers["origin"] = origin
    return client.websocket_connect(f"/ws?token={token}", headers=headers)


def until(ws, type_):
    seen = []
    while True:
        ev = json.loads(ws.receive_text())
        seen.append(ev)
        if ev["type"] == type_:
            return seen


def test_the_page_carries_the_token_and_loads_nothing_from_elsewhere():
    client, _, _ = make()
    r = client.get("/")
    assert r.status_code == 200 and f'content="{TOKEN}"' in r.text and "{{TOKEN}}" not in r.text
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
    # No script, style, font or image comes from another site.
    assert "http://" not in r.text.replace("http://www.w3.org/2000/svg", "") and "https://" not in r.text
    for path, kind in (("app.js", "text/javascript"), ("style.css", "text/css"), ("mark.svg", "image/svg+xml")):
        got = client.get(f"/static/{path}")
        assert got.status_code == 200 and got.headers["content-type"].startswith(kind)
    css = client.get("/static/style.css").text
    assert "url(" not in css and "@import" not in css and "http" not in css  # no fonts or files from anywhere
    assert client.get("/api/health").json()["ok"] is True


@pytest.mark.parametrize(
    "path",
    [
        "../config.py",
        "..%2Fconfig.py",
        "x/../../cli.py",
        "index.html",
        "app.py",
        "fonts/a.css",
        "nope.js",
        "a/b/c.js",
        "a\\x.css",
        ".hidden.js",
    ],
)
def test_static_serves_only_its_own_files(path):
    client, _, _ = make()
    assert client.get(f"/static/{path}").status_code == 404


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8787", "127.0.0.1:9999", "192.168.1.5:8787", ""])
def test_requests_addressed_to_another_name_are_refused(host):
    client, _, _ = make()
    for path in ("/", "/static/app.js", "/api/health"):
        assert client.get(path, headers={"host": host}).status_code == 403
    assert client.post("/api/stt", headers={"host": host, "x-pitcall-token": TOKEN}, content=b"x").status_code == 403


def test_loopback_names_are_accepted():
    assert allowed_hosts(8787) == {"127.0.0.1:8787", "localhost:8787", "[::1]:8787"}
    client, _, _ = make()
    assert client.get("/", headers={"host": "localhost:8787"}).status_code == 200


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(token="wrong"),
        dict(token=""),
        dict(origin="https://evil.example"),
        dict(origin="http://127.0.0.1:9999"),
        dict(origin=None),
        dict(origin="null"),
        dict(host="evil.example:8787"),
    ],
)
def test_the_socket_refuses_other_pages_and_wrong_tokens(kwargs):
    client, cockpit, _ = make()
    with pytest.raises(WebSocketDisconnect):
        with socket(client, **kwargs) as ws:
            ws.receive_text()
    assert not cockpit.clients and not cockpit.desk.broker.account.positions


def test_hello_then_a_trade_end_to_end_over_the_socket():
    client, cockpit, _ = make(note="Live prices are not reachable, so this is the simulated market.")
    with socket(client) as ws:
        hello = json.loads(ws.receive_text())
        assert hello["type"] == "hello" and hello["note"].startswith("Live prices are not reachable")
        assert hello["state"]["equity"] == 10000.0 and hello["stt"] == ""
        chart = json.loads(ws.receive_text())
        assert chart["type"] == "chartdata" and chart["symbol"] == "BTC/USDT" and len(chart["bars"]) == 240

        ws.send_text(json.dumps({"type": "say", "text": "buy solana", "source": "voice"}))
        events = until(ws, "chartdata")
        kinds = [e["type"] for e in events]
        assert kinds == ["heard", "command", "chart", "brief", "verdict", "fill", "say", "state", "chartdata"]
        assert events[0]["source"] == "voice" and events[-1]["symbol"] == "SOL/USDT" and events[-1]["side"] == "long"
        assert cockpit.desk.broker.position("SOL/USDT") is not None

        # Junk on the socket is ignored; the next real message still works.
        for junk in (
            "not json",
            "[1,2]",
            json.dumps({"type": "say"}),
            json.dumps({"type": "say", "text": 5}),
            "x" * 5000,
        ):
            ws.send_text(junk)
        ws.send_text(json.dumps({"type": "say", "text": "stop everything", "source": "button"}))
        events = until(ws, "chartdata")
        assert any(e["type"] == "say" and "Kill switch" in e["text"] for e in events)
        assert cockpit.desk.broker.account.halted
    assert not cockpit.clients


def test_ticks_reach_the_screen_and_a_new_bar_resends_the_chart():
    client, cockpit, clock = make()
    with client, socket(client) as ws:
        until(ws, "chartdata")
        client.portal.call(cockpit.tick_once)
        tick = json.loads(ws.receive_text())
        assert tick["type"] == "tick" and "BTC/USDT" in tick["prices"]
        clock.t += 60.0  # one simulated hour: a bar closes
        client.portal.call(cockpit.tick_once)
        events = until(ws, "chartdata")
        assert [e["type"] for e in events] == ["tick", "chartdata"]


def test_two_screens_see_the_same_events():
    client, cockpit, _ = make()
    with socket(client) as a, socket(client) as b:
        until(a, "chartdata")
        until(b, "chartdata")
        a.send_text(json.dumps({"type": "say", "text": "how am I doing"}))
        for ws in (a, b):
            events = until(ws, "chartdata")
            assert any(e["type"] == "say" and e["text"].startswith("Equity") for e in events)


def test_speech_upload_needs_the_token_a_wav_and_a_configured_service():
    clip = wav()
    client, _, _ = make()
    assert client.post("/api/stt", content=clip).status_code == 403  # no token
    assert client.post("/api/stt", content=clip, headers={"x-pitcall-token": "wrong"}).status_code == 403
    r = client.post("/api/stt", content=clip, headers={"x-pitcall-token": TOKEN})
    assert r.status_code == 409 and "--stt" in r.json()["error"]  # not set up

    stt = Scripted("buy bitcoin half a percent risk")
    client, _, _ = make(stt=stt)
    r = client.post("/api/stt", content=clip, headers={"x-pitcall-token": TOKEN})
    assert r.status_code == 200 and r.json() == {"text": "buy bitcoin half a percent risk"} and stt.calls == 1
    r = client.post("/api/stt", content=b"this is not audio", headers={"x-pitcall-token": TOKEN})
    assert r.status_code == 400 and "Could not read the audio" in r.json()["error"]
    r = client.post("/api/stt", content=b"0" * (4 * 1024 * 1024 + 1), headers={"x-pitcall-token": TOKEN})
    assert r.status_code == 413
    assert client.get("/api/stt").status_code == 405


def test_a_failing_speech_service_never_shows_a_key(monkeypatch):
    class Broken:
        name = "openai:x"

        async def transcribe(self, clip):
            raise RuntimeError("HTTP 401: bad key sk-live-abcdef1234567890")

    client, _, _ = make(stt=Broken())
    r = client.post("/api/stt", content=wav(0.5), headers={"x-pitcall-token": TOKEN})
    assert r.status_code == 502 and "sk-live" not in r.text and "401" in r.json()["error"]


def test_the_tick_loop_runs_while_the_server_is_up():
    clock = Clock()
    desk = Desk(SimFeed(speed=60.0, start=1797400000.0, wall=clock), None, wall=clock)
    cockpit = Cockpit(desk, port=PORT, token=TOKEN, tick_seconds=0.05)
    with TestClient(create_app(cockpit), base_url=ORIGIN) as client:
        with socket(client) as ws:
            until(ws, "chartdata")
            assert json.loads(ws.receive_text())["type"] == "tick"  # arrives by itself
