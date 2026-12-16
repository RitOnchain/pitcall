"""Settings, and where each model service lives.

Settings come from, in rising order of priority: the defaults below,
`config.toml` in the Pitcall home folder, `PITCALL_*` environment variables,
and command-line flags.

Keys are never settings. A service's key is read from its environment
variable at the moment of a call and is not kept anywhere.
"""

from __future__ import annotations

import ipaddress
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Service:
    """One place a model or speech request can go."""

    wire: str  # which request format it speaks: "chat", "anthropic" or "gemini"
    url: str
    key_vars: tuple[str, ...] = ()  # environment variables that may hold its key
    key_required: bool = True


SERVICES: dict[str, Service] = {
    "openai": Service("chat", "https://api.openai.com/v1", ("OPENAI_API_KEY",)),
    "openrouter": Service("chat", "https://openrouter.ai/api/v1", ("OPENROUTER_API_KEY",)),
    "groq": Service("chat", "https://api.groq.com/openai/v1", ("GROQ_API_KEY",)),
    "deepseek": Service("chat", "https://api.deepseek.com", ("DEEPSEEK_API_KEY",)),
    "anthropic": Service("anthropic", "https://api.anthropic.com/v1", ("ANTHROPIC_API_KEY",)),
    "gemini": Service(
        "gemini", "https://generativelanguage.googleapis.com/v1beta", ("GEMINI_API_KEY", "GOOGLE_API_KEY")
    ),
    # Servers on your own machine. No key is needed; one is sent if set.
    "ollama": Service("chat", "http://localhost:11434/v1", key_required=False),
    "lmstudio": Service("chat", "http://localhost:1234/v1", key_required=False),
    "vllm": Service("chat", "http://localhost:8000/v1", key_required=False),
    "openai-compatible": Service(
        "chat", "http://localhost:8000/v1", ("OPENAI_COMPATIBLE_API_KEY",), key_required=False
    ),
    # A Whisper server on this computer, for speech only.
    "whisper-local": Service("chat", "http://127.0.0.1:8178/v1", key_required=False),
}


def is_this_computer(host: str | None) -> bool:
    """True for localhost and loopback addresses (127.x.x.x, ::1)."""
    if not host:
        return False
    name = host.strip("[]").rstrip(".").lower()
    if name == "localhost":
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return (mapped or address).is_loopback


def checked_url(service: str, url: str) -> str:
    """The URL without a trailing slash, or ConfigError if a key sent there
    could leak: it must be https, unless it points at this computer, and it
    must not carry a user name or password. The message never repeats the URL."""
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018  (raises ValueError on a bad port)
    except ValueError:
        raise ConfigError(f"the address for {service} is not a valid URL") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"the address for {service} must start with https:// or http://")
    if parts.username or parts.password:
        raise ConfigError(f"the address for {service} must not contain a user name or password")
    if parts.scheme == "http" and not is_this_computer(parts.hostname):
        raise ConfigError(f"the address for {service} must use https:// unless it is on this computer")
    return url.rstrip("/")


def default_home() -> Path:
    """Where the account, journal and risk limits live."""
    env = os.environ.get("PITCALL_HOME")
    return Path(env).expanduser() if env else Path.home() / ".pitcall"


@dataclass
class Config:
    model: str = ""  # "service:model" for free-form speech; empty: no model
    stt: str = ""  # "service:model" for speech-to-text; empty: the browser's own
    stt_language: str = ""  # e.g. "es"; empty: the service detects it
    feed: str = "auto"  # auto, sim or binance
    timeframe: str = "1h"
    host: str = "127.0.0.1"
    port: int = 8787
    home: str = ""
    urls: dict[str, str] = field(default_factory=dict)  # service -> address, from config.toml

    def service(self, name: str) -> Service:
        try:
            return SERVICES[name]
        except KeyError:
            raise ConfigError(f"unknown service {name!r}; known: {', '.join(sorted(SERVICES))}") from None

    def url(self, name: str) -> str:
        """Where requests for `name` go: PITCALL_<NAME>_BASE_URL, then
        config.toml, then the built-in address."""
        override = os.environ.get(f"PITCALL_{name.upper().replace('-', '_')}_BASE_URL")
        return checked_url(name, override or self.urls.get(name) or self.service(name).url)

    def key_variable(self, name: str) -> str | None:
        """The environment variable that currently holds the key for `name`."""
        return next((v for v in self.service(name).key_vars if os.environ.get(v)), None)

    def key(self, name: str) -> str | None:
        variable = self.key_variable(name)
        return os.environ[variable] if variable else None

    def home_path(self) -> Path:
        return Path(self.home).expanduser() if self.home else default_home()


_TEXT = ("model", "stt", "stt_language", "feed", "timeframe", "host", "home")
_NUMBERS = ("port",)


def _set(cfg: Config, name: str, value: object, where: str) -> None:
    if name in _NUMBERS:
        try:
            if isinstance(value, bool):
                raise ValueError
            setattr(cfg, name, int(value))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise ConfigError(f"{name} in {where} must be a whole number, got {value!r}") from None
    elif name in _TEXT:
        if not isinstance(value, str):
            raise ConfigError(f"{name} in {where} must be text, got {value!r}")
        setattr(cfg, name, value.strip())
    else:
        raise ConfigError(f"unknown setting {name!r} in {where}")


def load_config(overrides: dict[str, object] | None = None) -> Config:
    cfg = Config()
    file = default_home() / "config.toml"
    if file.is_file():
        try:
            data = tomllib.loads(file.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"cannot read {file}: {exc}") from None
        for name, value in data.items():
            if name == "urls":
                if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
                    raise ConfigError(f'urls in {file} must be a table of service = "address"')
                cfg.urls.update(value)
            else:
                _set(cfg, name, value, str(file))
    for name in (*_TEXT, *_NUMBERS):
        if name != "home" and (value := os.environ.get(f"PITCALL_{name.upper()}")) is not None:
            _set(cfg, name, value, "the environment")
    for name, value in (overrides or {}).items():
        if value is not None:
            _set(cfg, name, value, "the command line")
    if not 1 <= cfg.port <= 65535:
        raise ConfigError(f"port must be between 1 and 65535, got {cfg.port}")
    return cfg


def split_spec(spec: str) -> tuple[str, str]:
    """ "openrouter:vendor/model:free" -> ("openrouter", "vendor/model:free")."""
    service, _, model = spec.partition(":")
    return service.strip().lower(), model.strip()
