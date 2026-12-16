"""Keys never reach a screen, a log or the journal."""

import pytest

from pitcall.llm import ModelError
from pitcall.secrets import HIDDEN, known_secrets, scrub


def test_values_of_secret_looking_variables_are_hidden_wherever_they_appear(monkeypatch):
    monkeypatch.setenv("MY_SERVICE_API_KEY", "plain-looking-value-42")
    monkeypatch.setenv("SOME_TOKEN", "tok tok with spaces 99")
    monkeypatch.setenv("NOT_SECRET_NAME", "this-stays-visible")
    monkeypatch.setenv("SHORT_KEY", "abc")  # too short to be a key; hiding it would eat ordinary words
    text = scrub("rejected plain-looking-value-42, also tok tok with spaces 99; this-stays-visible; abc")
    assert text == f"rejected {HIDDEN}, also {HIDDEN}; this-stays-visible; abc"
    assert "plain-looking-value-42" in known_secrets() and "abc" not in known_secrets()


def test_a_longer_secret_is_hidden_before_a_shorter_one_inside_it(monkeypatch):
    monkeypatch.setenv("A_KEY", "abcdefgh")
    monkeypatch.setenv("B_KEY", "abcdefgh-and-more")
    assert scrub("got abcdefgh-and-more") == f"got {HIDDEN}"


@pytest.mark.parametrize(
    "leak",
    [
        "sk-proj-abcdefghijklmnop1234",
        "sk-ant-api03-abcdefghijklmnop",
        "gsk_abcdefghijklmnop1234",
        "AIzaSyA-abcdefghijklmnopqrstuv",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijkl",
    ],
)
def test_common_key_shapes_are_hidden_without_knowing_the_key(leak):
    out = scrub(f"invalid credential {leak} supplied")
    assert leak not in out and out == f"invalid credential {HIDDEN} supplied"


@pytest.mark.parametrize(
    "text, kept",
    [
        ("Authorization: Bearer abc.def-ghi_123", "Authorization: Bearer [hidden]"),
        ("authorization=Basic dXNlcjpwYXNz", "authorization=Basic [hidden]"),
        ('{"x-api-key": "9f8e7d6c5b4a"}', '{"x-api-key": "[hidden]"}'),
        ("api_key=9f8e7d6c5b4a; next", "api_key=[hidden]; next"),
        ("GET https://h.example/v1?key=9f8e7d&alt=sse", "GET https://h.example/v1?key=[hidden]&alt=sse"),
        ("GET /v1?alt=sse&access_token=9f8e7d", "GET /v1?alt=sse&access_token=[hidden]"),
        ("proxy http://user:pa55word@10.0.0.1:8080 refused", "proxy http://[hidden]@10.0.0.1:8080 refused"),
    ],
)
def test_headers_queries_and_logins_are_hidden_and_the_rest_stays_readable(text, kept):
    assert scrub(text) == kept


def test_ordinary_errors_are_left_alone_and_long_ones_are_cut():
    plain = "HTTP 404 from api.example.com: model not found (code 404)"
    assert scrub(plain) == plain
    assert len(scrub("x" * 5000)) == 300 and len(scrub("y" * 5000, limit=50)) == 50
    assert scrub(None) == "None" and scrub(ValueError("boom")) == "boom"


def test_a_key_at_the_cut_is_not_left_half_showing(monkeypatch):
    monkeypatch.setenv("EDGE_API_KEY", "edge-secret-value-0001")
    text = scrub("p" * 290 + "edge-secret-value-0001", limit=300)
    assert "edge" not in text  # hidden first, cut second


def test_a_model_error_scrubs_its_own_message(monkeypatch):
    monkeypatch.setenv("LEAKY_API_KEY", "leaky-secret-value-77")
    assert str(ModelError("HTTP 401: key leaky-secret-value-77 is wrong")) == f"HTTP 401: key {HIDDEN} is wrong"
