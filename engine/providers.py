"""Speech-to-text, brain and voice. Swap a provider here and nowhere else."""

from __future__ import annotations

import os

from livekit.agents import NOT_GIVEN
from livekit.plugins import anthropic
from livekit.plugins.anthropic import llm as anthropic_llm

from .config import AgentConfig

# The plugin adds a closing user message only for models it knows reject a
# conversation that ends with the assistant. 1.9.7 doesn't list the 5.x models,
# which reject it too. Remove this once the plugin does.
if "claude-haiku-5" not in anthropic_llm._NO_PREFILL_PATTERNS:
    anthropic_llm._NO_PREFILL_PATTERNS += ("claude-haiku-5", "claude-sonnet-5", "claude-opus-5")


class VoiceClaude(anthropic.LLM):
    """Claude set up for phone calls, where a second of silence feels broken."""

    def chat(self, *, extra_kwargs=NOT_GIVEN, **kwargs):
        extra = dict(extra_kwargs or {})
        # Haiku thinks by default, which delays the first word, and the plugin
        # does not send thinking blocks back. Other models may refuse "disabled".
        if self.model.startswith("claude-haiku-5"):
            extra.setdefault("thinking", {"type": "disabled"})
        return super().chat(extra_kwargs=extra, **kwargs)


def build_llm(**overrides) -> VoiceClaude:
    options = {
        "model": os.environ.get("CLAUDE_MODEL") or "claude-haiku-5-5",
        "effort": "low",
        "caching": "ephemeral",
        "max_tokens": 1024,
    }
    return VoiceClaude(**{**options, **overrides})


def required_settings() -> list[str]:
    names = ["LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"]
    if os.environ.get("PROVIDERS") != "fake":
        names += ["ANTHROPIC_API_KEY", "ELEVEN_API_KEY"]
        if os.environ.get("STT_PROVIDER") == "soniox":
            names.append("SONIOX_API_KEY")
    return names


def missing_settings() -> list[str]:
    return [n for n in required_settings() if not os.environ.get(n)]


def build_providers(cfg: AgentConfig) -> dict:
    if os.environ.get("PROVIDERS") == "fake":  # offline end-to-end test
        from tests.fakes import fake_providers

        return fake_providers()

    from livekit.plugins import elevenlabs

    base_url = os.environ.get("ELEVEN_BASE_URL") or NOT_GIVEN
    if os.environ.get("STT_PROVIDER") == "soniox":
        from livekit.plugins import soniox

        stt = soniox.STT(
            params=soniox.STTOptions(
                language_hints=[cfg.language, *cfg.other_languages],
                context=", ".join([cfg.business, *cfg.keyterms]),
            )
        )
    else:
        stt = elevenlabs.STT(
            model="scribe_v2_realtime",
            base_url=base_url,
            # Fixing the language helps accuracy, but only if there is just one.
            language_code=NOT_GIVEN if cfg.other_languages else cfg.language,
            keyterms=[t[:20] for t in cfg.keyterms[:50]] or NOT_GIVEN,
        )
    voice = {"voice_id": cfg.voice_id} if cfg.voice_id else {}
    tts = elevenlabs.TTS(model="eleven_flash_v2_5", base_url=base_url, **voice)
    return {"stt": stt, "llm": build_llm(), "tts": tts}
