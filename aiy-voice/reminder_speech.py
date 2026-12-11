"""Render a short literal reminder once, retaining provider usage but no user audio."""

import asyncio
import base64
import json
import re
from prompts import load_prompts

MAX_AUDIO = 720000


def words(value):
    """Normalize text for comparison by removing non-word characters and lowercasing."""
    return re.sub(r"[^\w]", "", value.casefold().replace("ё", "е"))


async def synthesize(http, key, text, ledger, *, variation=None):
    """Generate and return base64-encoded PCM audio for the given text via OpenAI Realtime API."""
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 120:
        raise ValueError("Reminder text must be 1–120 characters")
    audio = bytearray()
    transcript = ""
    cancelling = False
    async with asyncio.timeout(45):
        async with http.ws_connect(
            "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1",
            headers={"Authorization": "Bearer " + key},
            max_msg_size=2**20,
        ) as ws:
            await ws.send_json(
                {
                    "type": "session.update",
                    "session": {
                        "type": "realtime",
                        "model": "gpt-realtime-2.1",
                        "output_modalities": ["audio"],
                        "instructions": (
                            load_prompts()["reminder_speech"]
                        ),
                        "tools": [],
                        "max_output_tokens": 512,
                        "audio": {
                            "input": {"turn_detection": None},
                            "output": {
                                "voice": "marin",
                                "format": {"type": "audio/pcm", "rate": 24000},
                            },
                        },
                    },
                }
            )
            async for message in ws:
                event = json.loads(message.data)
                kind = event["type"]
                if kind == "error":
                    raise ValueError("Reminder speech generation unavailable")
                if kind == "session.updated":
                    await ws.send_json(
                        {
                            "type": "conversation.item.create",
                            "item": {
                                "type": "message",
                                "role": "user",
                                "content": [{"type": "input_text", "text": (
                                    json.dumps({"mode": "vary", "text": text,
                                                "previous": variation.get("previous", "")},
                                               ensure_ascii=False)
                                    if variation is not None else text
                                )}],
                            },
                        }
                    )
                    await ws.send_json({"type": "response.create"})
                elif kind == "response.output_audio.delta":
                    if not cancelling:
                        audio.extend(base64.b64decode(event["delta"]))
                        if len(audio) > MAX_AUDIO:
                            cancelling = True
                            await ws.send_json({"type": "response.cancel"})
                elif kind == "response.output_audio_transcript.done":
                    transcript = event.get("transcript", "")
                elif kind == "response.done":
                    ledger.record(event["response"], None)
                    if (
                        event["response"]["status"] != "completed"
                        or not audio
                        or len(audio) > MAX_AUDIO
                    ):
                        raise ValueError("Reminder speech exceeds 15 seconds or did not complete")
                    if variation is not None and (not transcript.strip() or len(transcript) > 240
                                 or words(text) not in words(transcript)):
                        raise ValueError("Invalid varied reminder transcript")
                    if variation is None and words(transcript) != words(text):
                        raise ValueError("Generated reminder did not match requested text")
                    encoded = base64.b64encode(audio).decode("ascii")
                    return (
                        {"audio": encoded, "text": transcript}
                        if variation is not None else encoded
                    )
    raise ValueError("Reminder speech connection ended prematurely")
