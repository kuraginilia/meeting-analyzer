"""Generate private Russian speech fixtures through current OpenAI Realtime TTS.

Run from project root: python -m scripts.generate_fixtures
Never retries a paid call automatically. Successful turns are cached by content hash.
"""
import asyncio
import base64
import hashlib
import json
import wave
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from websockets.asyncio.client import connect

from app.config import ROOT, Settings, key_available
from app.media import run_ffmpeg, validate_media

FIXTURES = ROOT / "test_data"
MODEL = "gpt-realtime-2.1-mini"
VOICES = {"Анна": "marin", "Борис": "cedar"}


def write_json(path: Path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


async def speak(text: str, voice: str, key: str) -> tuple[bytes, dict, str]:
    async with connect(
        f"wss://api.openai.com/v1/realtime?model={MODEL}",
        additional_headers={"Authorization": f"Bearer {key}"},
        open_timeout=30, close_timeout=5, max_size=16 * 1024 * 1024,
    ) as ws:
        await ws.send(json.dumps({
            "type": "session.update",
            "session": {"type": "realtime", "output_modalities": ["audio"],
                        "audio": {"output": {"format": {"type": "audio/pcm", "rate": 24000},
                                             "voice": voice}}},
        }))
        while True:
            event = json.loads(await ws.recv())
            if event["type"] == "error":
                # Only expose an error code; server error bodies may echo sensitive input.
                raise RuntimeError("Realtime rejected session: " + event.get("error", {}).get("code", "unknown"))
            if event["type"] == "session.updated":
                break
        await ws.send(json.dumps({
            "type": "response.create",
            "response": {
                "conversation": "none", "output_modalities": ["audio"],
                "instructions": "Ты диктор контрольной записи. Прочитай текст пользователя ДОСЛОВНО на русском. "
                                "Не добавляй вступления, комментарии, имена ролей или заключение. "
                                "Ничего не исправляй и не сокращай. Темп спокойный разговорный, примерно 125 слов в минуту.",
                "input": [{"type": "message", "role": "user",
                           "content": [{"type": "input_text", "text": text}]}],
            },
        }, ensure_ascii=False))
        chunks = []
        transcript = ""
        while True:
            event = json.loads(await ws.recv())
            kind = event["type"]
            if kind == "error":
                raise RuntimeError("Realtime rejected response: " + event.get("error", {}).get("code", "unknown"))
            if kind == "response.output_audio.delta":
                chunks.append(base64.b64decode(event["delta"]))
            elif kind == "response.output_audio_transcript.done":
                transcript = event.get("transcript", "")
            elif kind == "response.done":
                response = event["response"]
                if response["status"] != "completed" or not chunks:
                    raise RuntimeError("TTS did not return completed audio; no automatic retry")
                return b"".join(chunks), response.get("usage", {}), transcript


def save_wav(path, pcm):
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(24000)
        stream.writeframes(pcm)


def picture(path, title):
    canvas = Image.new("RGB", (960, 540), "#eef3ec")
    draw = ImageDraw.Draw(canvas)
    font_path = Path("C:/Windows/Fonts/segoeui.ttf")
    font = ImageFont.truetype(str(font_path), 38) if font_path.exists() else ImageFont.load_default(size=38)
    small = ImageFont.truetype(str(font_path), 24) if font_path.exists() else ImageFont.load_default(size=24)
    draw.text((64, 130), "Контрольная встреча", font=font, fill="#173e32")
    draw.text((64, 215), title, font=small, fill="#173e32")
    draw.line((64, 300, 896, 300), fill="#739184", width=2)
    draw.text((64, 335), "Синтетические голоса OpenAI: Анна и Борис", font=small, fill="#365f50")
    draw.text((64, 380), "Учебная запись. Реальных участников нет.", font=small, fill="#365f50")
    canvas.save(path)


def assemble(folder: Path, scenario: dict):
    chunks = []
    for index in range(len(scenario["turns"])):
        with wave.open(str(folder / f"turn-{index:02}.wav"), "rb") as stream:
            chunks.append(stream.readframes(stream.getnframes()))
        chunks.append(b"\0" * int(24000 * 2 * .35))
    pcm = b"".join(chunks)
    duration = len(pcm) / (24000 * 2)
    raw = folder / "dialogue-original.wav"
    save_wav(raw, pcm)
    target = scenario["target_seconds"]
    tempo = duration / target
    # Adjust speaking tempo, never pad a too-short dialogue with minutes of silence.
    if not .5 <= tempo <= 2:
        raise RuntimeError(f"Speech length {duration:.1f}s cannot be naturally adjusted to {target}s")
    audio = folder / "dialogue.wav"
    result = run_ffmpeg(["-y", "-i", str(raw), "-af", f"atempo={tempo:.8f}", str(audio)])
    if result.returncode:
        raise RuntimeError("Could not assemble dialogue")
    still = folder / "still.png"
    picture(still, scenario["title"])
    for extension, codecs in [("mp4", ["-c:v", "libx264", "-tune", "stillimage", "-c:a", "aac", "-movflags", "+faststart"]),
                              ("webm", ["-c:v", "libvpx-vp9", "-b:v", "100k", "-c:a", "libopus"])]:
        output = folder / f"meeting.{extension}"
        result = run_ffmpeg(["-y", "-loop", "1", "-framerate", "2", "-i", str(still),
                             "-i", str(audio), *codecs, "-pix_fmt", "yuv420p", "-t", str(target), "-shortest", str(output)])
        if result.returncode:
            raise RuntimeError("Could not encode " + extension)
        info = validate_media(output, 500 * 1024**2, 600)
        low, high = scenario["duration_range"]
        if not low <= info.duration <= high:
            raise RuntimeError(f"Generated duration outside target: {info.duration}")
    write_json(folder / "media.json", {"original_seconds": duration, "target_seconds": target,
                                       "tempo": tempo, "tts_model": MODEL, "voices": VOICES,
                                       "synthetic": True})


async def main():
    settings = Settings()
    if not key_available(settings):
        raise SystemExit("OPENAI_API_KEY отсутствует. Заполните .env; платных вызовов не было.")
    scenarios = json.loads((FIXTURES / "scenarios.json").read_text(encoding="utf-8"))
    for scenario in scenarios:
        folder = FIXTURES / scenario["id"]
        folder.mkdir(parents=True, exist_ok=True)
        for index, turn in enumerate(scenario["turns"]):
            voice = VOICES[turn["speaker"]]
            signature = hashlib.sha256((MODEL + voice + turn["text"]).encode()).hexdigest()
            output = folder / f"turn-{index:02}.wav"
            receipt = output.with_suffix(".json")
            inflight = output.with_suffix(".inflight")
            if output.exists() and receipt.exists():
                if json.loads(receipt.read_text(encoding="utf-8"))["hash"] != signature:
                    raise RuntimeError("Cached turn no longer matches script; use a new fixture folder")
                continue
            if inflight.exists():
                raise RuntimeError(f"Uncertain paid TTS attempt: {inflight.name}. Inspect before manually removing marker")
            inflight.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")
            print(f"TTS {scenario['id']} turn {index + 1}/{len(scenario['turns'])}, voice={voice}", flush=True)
            pcm, usage, spoken = await asyncio.wait_for(
                speak(turn["text"], voice, settings.openai_api_key.get_secret_value()), timeout=180)
            save_wav(output, pcm)
            write_json(receipt, {"hash": signature, "model": MODEL, "voice": voice,
                                 "usage": usage, "spoken_transcript": spoken,
                                 "seconds": len(pcm) / 48000})
            inflight.unlink()
        assemble(folder, scenario)
        print(f"Generated {scenario['id']}: MP4 + WebM", flush=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # Avoid printing network exception messages or request headers with credentials.
        print(f"Generation stopped: {type(exc).__name__}. Check private test_data markers; no automatic retries.")
        raise SystemExit(1) from None
