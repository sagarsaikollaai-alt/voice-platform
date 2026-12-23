"""Stand-ins for the paid services, so a whole call can be tested offline.

FakeSTT "hears" the next line of FAKE_CALLER each time real speech is detected.
"""

import asyncio
import json
import os
import subprocess
import wave
from io import BytesIO

from livekit.agents import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, LanguageCode, llm, stt, tts
from livekit.agents.utils import shortuuid


class FakeSTT(stt.STT):
    def __init__(self, lines):
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self._lines = iter(lines)

    async def _recognize_impl(self, buffer, *, language=NOT_GIVEN, conn_options=None):
        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language=LanguageCode("en"), text=next(self._lines, ""))],
        )


class FakeLLM(llm.LLM):
    """`script` maps words in the last user message to a reply or a (tool, args) call."""

    def __init__(self, script, delay=0.0):
        super().__init__()
        self.script, self.delay, self.seen = script, delay, []

    def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, **_):
        return _FakeLLMStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class _FakeLLMStream(llm.LLMStream):
    async def _run(self):
        # Skip notes the framework adds, such as "your last reply was cut off".
        last = [i for i in self._chat_ctx.items if getattr(i, "role", "") != "system"][-1]
        self._llm.seen.append(list(self._chat_ctx.items))
        if last.type == "function_call_output":
            await asyncio.sleep(self._llm.delay)
        if last.type == "function_call_output":
            action = "Sorry, " + last.output if last.is_error else last.output
        else:
            said = (last.text_content or "").lower()
            action = next((a for k, a in self._llm.script.items() if k in said), "Could you say that again?")
        if isinstance(action, str):
            delta = llm.ChoiceDelta(role="assistant", content=action)
        else:
            call = llm.FunctionToolCall(name=action[0], arguments=json.dumps(action[1]), call_id=shortuuid())
            delta = llm.ChoiceDelta(role="assistant", tool_calls=[call])
        self._event_ch.send_nowait(llm.ChatChunk(id=shortuuid(), delta=delta))


class FakeTTS(tts.TTS):
    def __init__(self):
        super().__init__(
            capabilities=tts.TTSCapabilities(streaming=False), sample_rate=22050, num_channels=1
        )

    def synthesize(self, text, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):
        return _FakeSpeech(tts=self, input_text=text, conn_options=conn_options)


class _FakeSpeech(tts.ChunkedStream):
    async def _run(self, output_emitter):
        wav = subprocess.run(["espeak-ng", "--stdout", self._input_text], capture_output=True, check=True)
        with wave.open(BytesIO(wav.stdout)) as w:
            pcm = w.readframes(w.getnframes())
        output_emitter.initialize(
            request_id=shortuuid(), sample_rate=22050, num_channels=1, mime_type="audio/pcm"
        )
        output_emitter.push(pcm)
        output_emitter.flush()


def fake_providers():
    call = json.loads(os.environ["FAKE_CALL"])
    return {"stt": FakeSTT(call["caller"]), "llm": FakeLLM(call["script"]), "tts": FakeTTS()}
