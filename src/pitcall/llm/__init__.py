"""Models, by name: `connect("openrouter:<model>", config)`."""

from __future__ import annotations

from ..config import Config, ConfigError, split_spec
from .anthropic import AnthropicModel
from .base import Message, Model, ModelError
from .chat import ChatModel
from .fake import SCRIPTS, ScriptedModel
from .gemini import GeminiModel

__all__ = ["connect", "Message", "Model", "ModelError", "ScriptedModel"]


def connect(spec: str, config: Config | None = None) -> Model:
    """The model for a "service:model" spec. Raises ConfigError for a spec
    that cannot work; a missing key is reported when the model is first used."""
    config = config or Config()
    service, model = split_spec(spec)
    if service == "fake":
        return ScriptedModel(SCRIPTS.get(model, SCRIPTS[""]), name=f"fake:{model or 'demo'}")
    if service == "whisper-local":
        raise ConfigError("whisper-local is for speech-to-text (--stt), not a model")
    info = config.service(service)
    if not model:
        raise ConfigError(f"{spec!r} needs a model name, like {service}:<model>")
    url, key = config.url(service), config.key(service)
    if info.wire == "anthropic":
        return AnthropicModel(model, url, key)
    if info.wire == "gemini":
        return GeminiModel(model, url, key)
    hint = " or ".join(info.key_vars) if info.key_required else ""
    return ChatModel(service, model, url, key, key_hint=hint)
