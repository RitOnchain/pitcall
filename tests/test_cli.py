"""The `pitcall` command, offline (the simulator feed)."""

from pathlib import Path

import pytest

from pitcall import cli
from pitcall.config import ConfigError, load_config
from pitcall.risk.limits import default_text

ROOT = Path(__file__).resolve().parent.parent


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_demo_runs_offline_and_saves_nothing(capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("PITCALL_HOME", str(tmp_path))
    code, out, _ = run(capsys, "demo")
    assert code == 0
    assert "you      buy bitcoin, half a percent risk" in out and "ran      buy BTC risk 0.5%" in out
    assert "gate     deny" in out and "Refused: this risks" in out  # the oversized order
    assert "Kill switch: you said stop." in out
    assert list(tmp_path.iterdir()) == []  # in memory only
    assert run(capsys, "demo")[1] == out  # the same every time


def test_say_status_journal_and_reset_share_one_account(capsys, tmp_path):
    home = ["--home", str(tmp_path), "--feed", "sim"]
    code, out, _ = run(capsys, *home, "say", "buy", "solana")
    assert code == 0 and "ran      buy SOL" in out and "gate     " in out
    code, out, _ = run(capsys, *home, "status")
    assert code == 0 and "Equity" in out and ("SOL/USDT" in out or "Positions  none" in out)
    code, out, _ = run(capsys, *home, "journal", "-n", "5")
    assert code == 0 and "command  buy SOL (user)" in out
    assert (tmp_path / "RISK_LIMITS.yaml").is_file() and (tmp_path / "journal.jsonl").is_file()

    code, out, _ = run(capsys, *home, "reset")
    assert code == 1 and "--yes" in out and (tmp_path / "journal.jsonl").is_file()
    code, out, _ = run(capsys, *home, "reset", "--yes")
    assert code == 0 and not (tmp_path / "journal.jsonl").exists() and (tmp_path / "RISK_LIMITS.yaml").is_file()
    assert "The journal is empty." in run(capsys, *home, "journal")[1]


def test_doctor_says_what_is_set_up(capsys, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_API_KEY", raising=False)
    home = ["--home", str(tmp_path), "--feed", "sim"]
    code, out, _ = run(capsys, *home, "doctor")
    assert code == 0 and "Nothing to fix." in out and "prices: sim answers" in out and "model: none" in out

    code, out, _ = run(capsys, *home, "--model", "anthropic:some-model", "doctor")
    assert code == 1 and "has no key; set ANTHROPIC_API_KEY" in out
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000000000")
    code, out, _ = run(capsys, *home, "--model", "anthropic:some-model", "doctor")
    assert code == 0 and "key from ANTHROPIC_API_KEY" in out and "sk-ant-test" not in out
    assert "no key needed" in run(capsys, *home, "--model", "ollama:llama", "doctor")[1]

    (tmp_path / "RISK_LIMITS.yaml").write_text("max_position_pct: lots\n")
    code, out, _ = run(capsys, *home, "doctor")
    assert code == 1 and "risk limits:" in out and "must be a number" in out


def test_bad_options_are_explained(capsys, tmp_path):
    code, _, err = run(capsys, "--home", str(tmp_path), "--sim-speed", "0", "demo")
    assert code == 2 and "--sim-speed must be more than zero" in err
    code, _, err = run(capsys, "--home", str(tmp_path), "--feed", "sim", "--model", "nope:x", "say", "hello")
    assert code == 2 and "unknown service 'nope'" in err
    with pytest.raises(SystemExit):
        cli.main(["--feed", "nasdaq"])


def test_config_file_and_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("PITCALL_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text('feed = "sim"\nport = 9000\n[urls]\nollama = "http://127.0.0.1:1/v1"\n')
    cfg = load_config()
    assert (cfg.feed, cfg.port, cfg.url("ollama")) == ("sim", 9000, "http://127.0.0.1:1/v1")
    monkeypatch.setenv("PITCALL_PORT", "9100")
    assert load_config().port == 9100  # the environment wins over the file
    assert load_config(overrides={"port": 9200, "feed": None}).port == 9200  # a flag wins over both
    assert load_config().home_path() == tmp_path
    for bad in ('port = "x"', "port = 99999", "nope = 1", "feed = 5", "feed = ["):
        (tmp_path / "config.toml").write_text(bad + "\n")
        monkeypatch.delenv("PITCALL_PORT", raising=False)
        with pytest.raises(ConfigError):
            load_config()


def test_the_example_limits_file_is_the_packaged_default():
    assert (ROOT / "RISK_LIMITS.example.yaml").read_text(encoding="utf-8") == default_text()
