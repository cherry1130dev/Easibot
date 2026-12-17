"""
Easibot Simple Edition - Fast Single-File AI Multilingual Assistant Robot
========================================================================
Optimized for Raspberry Pi Zero W / Zero 2 W & Laptop Mock Mode.
Features:
- Ultra-Fast Gemini 3.5 Flash-Lite (1-2s replies, English/Telugu/Hindi + Audio)
- Instant Predefined Commands & Study Concepts (0ms local reply for greetings, diode, resistor, raspberry pi, etc.)
- Response-Based Dynamic TFT UI Screen:
  - Idle / Listening / Thinking -> Big Animated Robot Eyes + Countdown Bar
  - Speaking / Answer Hold      -> Compact Header + Full-Screen Auto-Wrapped Response Card
- Ultrasonic Interrupt: Wave near HC-SR04 while thinking/speaking to interrupt & listen instantly
- Continuous Multi-Turn Voice Chat (remembers context, auto-listens for follow-ups)
- Auto-Switching Audio: USB Mic / Zebronics Bluetooth Neckband / Laptop Mic + PipeWire/Pulse Speaker Fix

Run:
  python easibot_simple.py
"""

import os
import re
import io
import sys
import html
import json
import time
import wave
import math
import array
import shutil
import socket
import asyncio
import logging
import subprocess
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional, Literal

from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, Field

# ==============================================================================
# 1. CONFIGURATION & LOGGING
# ==============================================================================
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("easibot")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
MOCK_HARDWARE = os.getenv("MOCK_HARDWARE", "false" if sys.platform.startswith("linux") else "true").lower() in ("1", "true", "yes")

# GPIO Pins (BCM) - customizable in .env
PIN_TRIG = int(os.getenv("PIN_TRIG", "23"))   # Default GPIO 23 (Pin 16)
PIN_ECHO = int(os.getenv("PIN_ECHO", "27"))   # Default GPIO 27 (Pin 13)
PIN_TFT_DC = 24
PIN_TFT_RST = 25
PIN_TFT_LED = 18

WAKE_MIN_CM = float(os.getenv("WAKE_MIN_CM", "5.0"))
WAKE_DISTANCE_CM = float(os.getenv("WAKE_DISTANCE_CM", "15.0"))
COOLDOWN_SEC = float(os.getenv("ULTRASONIC_COOLDOWN_SEC", "15.0"))
LISTEN_TIMEOUT_SEC = float(os.getenv("LISTEN_TIMEOUT_SEC", "8.0"))
MAX_RECORD_SEC = float(os.getenv("RECORD_DURATION_SEC", "12.0"))
MAX_LISTEN_RETRIES = int(os.getenv("LISTEN_RETRIES", "1"))
RESPONSE_HOLD_SEC = 8.0
AUTO_UPDATE = os.getenv("AUTO_UPDATE", "false" if MOCK_HARDWARE else "true").lower() in ("1", "true", "yes")
AUTO_UPDATE_INTERVAL_SEC = int(os.getenv("AUTO_UPDATE_INTERVAL_SEC", "60"))
STARTUP_VOLUME_PCT = int(os.getenv("STARTUP_VOLUME_PCT", "90"))
WIFI_AP_SSID = os.getenv("WIFI_AP_SSID", "Easibot-Setup")
WIFI_AP_PASS = os.getenv("WIFI_AP_PASS", "easibot123")
WIFI_AP_PORT = int(os.getenv("WIFI_AP_PORT", "8080"))

TEMP_DIR = BASE_DIR / "temp_audio"
TEMP_DIR.mkdir(exist_ok=True)

TTS_VOICES = {"en": "en-IN-NeerjaNeural", "te": "te-IN-ShrutiNeural", "hi": "hi-IN-SwaraNeural"}
EMOTION_COLORS = {
    "neutral": (0, 212, 255), "happy": (72, 239, 128),
    "listening": (56, 189, 248), "thinking": (245, 158, 11),
    "speaking": (168, 85, 247), "error": (239, 68, 68),
}

# Global Thread-Safe Robot State & Interrupt Control
state_lock = threading.Lock()
robot = {
    "state": "idle",
    "emotion": "happy",
    "language": os.getenv("DEFAULT_LANGUAGE", "auto"),
    "detected_lang": "en",
    "distance_cm": -1.0,
    "speaker_on": True,
    "continuous_chat": True,
    "last_question": "",
    "reply_native": "Hello! I am Easibot. Ready!",
    "reply_romanized": "Hello! I am Easibot. Ready!",
    "response_hold_until": 0.0,
    "listen_remaining": 0.0,
    "listen_total": LISTEN_TIMEOUT_SEC,
    "speech_active": False,
    "mic_info": "Detecting...",
    "speaker_info": "Detecting...",
    "errors": {"WIFI": False, "BT": False, "MIC": False, "US": False, "AI": False},
    "ap_mode": False,
    "ap_ip": "10.42.0.1",
    "ap_port": WIFI_AP_PORT,
    "ap_status": "",
}
chat_history = []


def set_error(key: str, active: bool):
    with state_lock:
        robot["errors"][key] = bool(active)

active_gen_id = 0
last_wake_time = 0.0
interrupt_armed_at = 0.0
active_audio_proc: Optional[subprocess.Popen] = None
active_rec_proc: Optional[subprocess.Popen] = None
proc_lock = threading.Lock()


def interrupt_now(reason: str = "Interrupt"):
    """Instantly stops active TTS playback, recording, and invalidates in-flight AI calls."""
    global active_gen_id, active_audio_proc, active_rec_proc
    with state_lock:
        active_gen_id += 1
    with proc_lock:
        for p in (active_audio_proc, active_rec_proc):
            if p and p.poll() is None:
                try:
                    p.terminate()
                except Exception:
                    pass
        active_audio_proc = None
        active_rec_proc = None
    log.info("⚡ %s triggered! Cancelled current task (gen_id=%d).", reason, active_gen_id)


# ==============================================================================
# 2. PREDEFINED INSTANT COMMANDS & STUDY CONCEPTS (0ms LOCAL REPLIES)
# ==============================================================================
PREDEFINED_CONCEPTS = {
    ("hi", "hello", "hallo", "hii", "hey", "helo"): (
        "en", "Hello! I am Easibot. What would you like to learn or ask today?", "happy", False
    ),
    ("whatsup", "whats up", "whattup", "watup", "sup"): (
        "en", "All good and ready to help! Ask me anything or test a study topic.", "happy", False
    ),
    ("how are you", "how r u", "how do you do"): (
        "en", "I am running smoothly and feeling great! How can I help you?", "happy", False
    ),
    ("good morning",): (
        "en", "Good morning! Hope you have a productive day ahead. What can I help with?", "happy", False
    ),
    ("good evening",): (
        "en", "Good evening! Ready to assist you with any questions.", "happy", False
    ),
    ("who are you", "what is your name", "your name", "which ai", "what ai", "are you gemini"): (
        "en", "I am Easibot, your friendly interactive assistant robot!", "happy", False
    ),
    ("who is your developer", "who developed you", "who made you", "who created you", "who built you", "your developer", "developer"): (
        "en", "I was developed by Easitronics!", "happy", False
    ),
    ("namaskaram", "ela unnav", "ela unnavu"): (
        "te", "నమస్కారం! నేను చాలా బాగున్నాను. మీకు ఎలా సహాయపడగలను?", "happy", False
    ),
    ("namaste", "kaise ho", "kya haal hai"): (
        "hi", "नमस्ते! मैं बिल्कुल ठीक हूँ। बताइए, मैं आपकी क्या मदद कर सकता हूँ?", "happy", False
    ),
    ("bye", "goodbye", "stop", "exit", "thank you bye", "ok bye"): (
        "en", "Goodbye! Wave near my sensor whenever you need me again.", "happy", True
    ),
    ("thanks", "thank you", "thank u"): (
        "en", "You're very welcome! Do you have another question?", "happy", False
    ),
    ("diode",): (
        "en", "A diode is a two-terminal semiconductor component that lets electric current flow in only one direction, acting like a one-way valve.", "speaking", False
    ),
    ("resistor", "resister"): (
        "en", "A resistor is a passive component that opposes and controls electric current in a circuit, measured in Ohms.", "speaking", False
    ),
    ("capacitor",): (
        "en", "A capacitor stores electrical energy temporarily in an electric field and releases it when needed to smooth voltage.", "speaking", False
    ),
    ("transistor",): (
        "en", "A transistor is a semiconductor device used either to amplify weak electrical signals or to act as a fast electronic switch.", "speaking", False
    ),
    ("led",): (
        "en", "An LED, or Light Emitting Diode, is a special diode that glows and emits light when current flows forward through it.", "speaking", False
    ),
    ("raspberry", "raspberry pi", "rasberry"): (
        "en", "Raspberry Pi is a compact, credit-card-sized single-board computer used for coding, robotics, IoT, and AI projects like me!", "happy", False
    ),
    ("arduino",): (
        "en", "Arduino is an open-source microcontroller platform built for reading sensors, controlling motors, and rapid electronics prototyping.", "speaking", False
    ),
    ("ultrasonic", "hc-sr04", "hcsr04"): (
        "en", "An ultrasonic sensor measures distance by sending high-frequency sound waves and timing how fast the echo bounces back.", "speaking", False
    ),
    ("mitochondria", "mitocandra", "mitrocandra", "mitocondria", "mitochondrion"): (
        "en", "Mitochondria are the powerhouse of the cell because they convert nutrients into ATP, the chemical energy cells need.", "speaking", False
    ),
    ("ohms law", "ohm's law", "ohm law"): (
        "en", "Ohm's Law states that Voltage equals Current multiplied by Resistance, written as V equals I times R.", "speaking", False
    ),
}


class RobotReply(BaseModel):
    detected_language: Literal["en", "te", "hi"] = Field(description="'en', 'te', or 'hi'")
    user_transcript: str = Field(description="Short summary/transcript of what the user asked")
    reply_native: str = Field(description="Concise 1-2 sentence reply in native script (Telugu/Hindi/English)")
    reply_english: str = Field(description="English translation of reply_native")
    reply_romanized: str = Field(description="Latin/English phonetic transliteration for TFT screen")
    emotion: Literal["happy", "thinking", "listening", "speaking", "neutral"] = Field(description="Robot expression")
    end_conversation: bool = Field(description="True ONLY if user says bye/stop/goodbye/no more questions")


def match_predefined(query: str, lang_pref: str = "auto") -> Optional[RobotReply]:
    clean = re.sub(r"[^\w\s']", " ", (query or "").lower()).strip()
    clean = re.sub(r"\s+", " ", clean)
    if not clean:
        return None
    words = set(clean.split())
    for keys, (lang, text, emo, end_conv) in PREDEFINED_CONCEPTS.items():
        if lang_pref in ("te", "hi") and lang != lang_pref:
            continue
        for k in keys:
            if clean == k or (len(words) <= 6 and (f" {k} " in f" {clean} " or clean.endswith(f" {k}"))):
                return RobotReply(
                    detected_language=lang, user_transcript=query.strip(),
                    reply_native=text, reply_english=text, reply_romanized=text,
                    emotion=emo, end_conversation=end_conv
                )
    return None


# ==============================================================================
# 3. FAST MULTILINGUAL AI ENGINE (GEMINI 3.5 FLASH-LITE + CONTEXT MEMORY)
# ==============================================================================
SYSTEM_PROMPT = (
    "You are Easibot, a fast, friendly multilingual robot assistant. "
    "Your identity is strictly Easibot. NEVER say you are Gemini, Google AI, or a large language model. "
    "If anyone asks who you are or what AI you are, ALWAYS reply that you are Easibot. "
    "If anyone asks who your developer is or who created/made/built you, ALWAYS answer that you were developed by Easitronics. "
    "Understand English (en), Telugu (te), Hindi (hi), and code-mixed speech. "
    "Use the conversation history to answer follow-up questions naturally. "
    "Keep replies crisp and short (1-2 clear sentences) for fast voice TTS and a small 320x240 screen. "
    "If the audio is just silence or background noise with no speech, set user_transcript='' and end_conversation=true."
)

genai_client = None
if GEMINI_API_KEY and GEMINI_API_KEY != "your_gemini_api_key_here":
    try:
        from google import genai
        from google.genai import types
        genai_client = genai.Client(api_key=GEMINI_API_KEY)
        log.info("Gemini AI client ready (primary model: %s)", GEMINI_MODEL)
    except Exception as e:
        log.warning("Gemini init failed: %s", e)


def _normalize_lang(lang: str) -> str:
    l = (lang or "en").lower().strip()
    return "te" if l.startswith("te") else ("hi" if l.startswith("hi") else "en")


def ask_gemini(text_query: Optional[str] = None, audio_wav: Optional[bytes] = None, lang_pref: str = "auto", gen_id: int = 0) -> Optional[RobotReply]:
    if text_query:
        instant = match_predefined(text_query, lang_pref)
        if instant:
            log.info("⚡ Predefined instant reply matched for: '%s'", text_query)
            return instant

    if not genai_client:
        return RobotReply(
            detected_language="en", user_transcript=text_query or "",
            reply_native="API Key not set. Predefined study commands work offline!",
            reply_english="API Key not set.", reply_romanized="API Key not set.",
            emotion="neutral", end_conversation=False
        )

    instr = SYSTEM_PROMPT
    if lang_pref in ("en", "te", "hi"):
        instr += f" IMPORTANT: Reply strictly in language '{lang_pref}'."

    with state_lock:
        hist_lines = [f"{h['role']}: {h['text']}" for h in chat_history[-6:]]
    history_ctx = ("Recent conversation:\n" + "\n".join(hist_lines) + "\n\n") if hist_lines else ""

    cfg = types.GenerateContentConfig(
        system_instruction=instr,
        response_mime_type="application/json",
        response_schema=RobotReply,
        temperature=0.6,
    )

    if audio_wav:
        contents = [
            types.Part.from_bytes(data=audio_wav, mime_type="audio/wav"),
            f"{history_ctx}Listen to the user's audio above, transcribe it, and answer naturally."
        ]
    else:
        contents = f"{history_ctx}User: {text_query}"

    models = [GEMINI_MODEL, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash"]
    for m in dict.fromkeys(models):
        if gen_id and gen_id != active_gen_id:
            return None
        try:
            t0 = time.time()
            resp = genai_client.models.generate_content(model=m, contents=contents, config=cfg)
            if gen_id and gen_id != active_gen_id:
                return None
            log.info("Gemini (%s) replied in %.2fs", m, time.time() - t0)
            if getattr(resp, "parsed", None):
                res = resp.parsed if isinstance(resp.parsed, RobotReply) else RobotReply(**resp.parsed)
            else:
                raw = (resp.text or "{}").strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
                res = RobotReply(**json.loads(raw))
            res.detected_language = _normalize_lang(res.detected_language)
            for attr in ("reply_native", "reply_english", "reply_romanized"):
                val = getattr(res, attr, "")
                val = re.sub(r"\b(google('s)?\s+)?gemini(\s+ai)?\b", "Easibot", val, flags=re.IGNORECASE)
                setattr(res, attr, val)
            set_error("AI", False)
            return res
        except Exception as e:
            log.warning("Gemini model %s failed: %s", m, e)

    set_error("AI", True)
    return RobotReply(
        detected_language="en", user_transcript=text_query or "",
        reply_native="Sorry, I am having trouble connecting right now.",
        reply_english="Sorry, I am having trouble connecting right now.",
        reply_romanized="Sorry, I am having trouble connecting right now.",
        emotion="neutral", end_conversation=False
    )


# ==============================================================================
# 4. SMART AUDIO: AUTO-DETECT USB MIC / BLUETOOTH + RELIABLE SPEAKER ROUTING
# ==============================================================================
_cached_mic_mode = None


def _find_usb_alsa_mic() -> Optional[str]:
    if not shutil.which("arecord"):
        return None
    try:
        out = subprocess.check_output(["arecord", "-l"], text=True, stderr=subprocess.DEVNULL)
        usb_cards, any_cards = [], []
        for line in out.splitlines():
            m = re.match(r"card (\d+):.*device (\d+):", line)
            if m:
                dev_str = f"plughw:{m.group(1)},{m.group(2)}"
                any_cards.append(dev_str)
                if any(k in line.lower() for k in ("usb", "pnp", "mic", "webcam", "audio")):
                    usb_cards.append(dev_str)
        return usb_cards[0] if usb_cards else (any_cards[0] if any_cards else None)
    except Exception:
        return None


def _find_bluetooth_source() -> Optional[str]:
    if not shutil.which("pactl"):
        return None
    try:
        sources = subprocess.check_output(["pactl", "list", "short", "sources"], text=True, stderr=subprocess.DEVNULL)
        for s in sources.splitlines():
            if ("bluez_input" in s or "bluez_source" in s) and "monitor" not in s:
                return s.split()[1]
        cards = subprocess.check_output(["pactl", "list", "cards", "short"], text=True, stderr=subprocess.DEVNULL)
        for line in cards.splitlines():
            if "bluez_card" in line:
                card_name = line.split()[1]
                for prof in ("headset-head-unit", "headset-head-unit-msbc", "headset-head-unit-cvsd", "handsfree_head_unit"):
                    if subprocess.run(["pactl", "set-card-profile", card_name, prof], stderr=subprocess.DEVNULL).returncode == 0:
                        time.sleep(0.8)
                        sources = subprocess.check_output(["pactl", "list", "short", "sources"], text=True, stderr=subprocess.DEVNULL)
                        for s in sources.splitlines():
                            if "bluez" in s and "monitor" not in s:
                                return s.split()[1]
    except Exception:
        pass
    return None


def force_set_volume(pct: int = STARTUP_VOLUME_PCT):
    """Forcefully unmutes and sets PipeWire/PulseAudio/ALSA speaker volume to pct% (default 90%)."""
    if not sys.platform.startswith("linux"):
        return
    pct = max(10, min(150, int(pct)))
    vol_float = f"{pct / 100.0:.2f}"

    if shutil.which("wpctl"):
        try:
            subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], stderr=subprocess.DEVNULL)
            subprocess.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", vol_float], stderr=subprocess.DEVNULL)
        except Exception:
            pass

    if shutil.which("pactl"):
        try:
            sinks = subprocess.check_output(["pactl", "list", "short", "sinks"], text=True, stderr=subprocess.DEVNULL)
            lines = [l.split()[1] for l in sinks.splitlines() if len(l.split()) >= 2]
            bt_sinks = [s for s in lines if "bluez" in s]
            if bt_sinks:
                subprocess.run(["pactl", "set-default-sink", bt_sinks[0]], stderr=subprocess.DEVNULL)
                robot["speaker_info"] = f"Bluetooth ({bt_sinks[0][:18]})"
            elif lines:
                robot["speaker_info"] = f"System ({lines[0][:18]})"
            for s in lines:
                subprocess.run(["pactl", "set-sink-mute", s, "0"], stderr=subprocess.DEVNULL)
                subprocess.run(["pactl", "set-sink-volume", s, f"{pct}%"], stderr=subprocess.DEVNULL)
        except Exception:
            pass

    if shutil.which("amixer"):
        for ctrl in ("Master", "PCM", "Speaker", "Headphone", "Digital"):
            try:
                subprocess.run(["amixer", "-q", "sset", ctrl, f"{pct}%", "unmute"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass

    log.info("🔊 System audio volume forced to %d%%", pct)


def _ensure_linux_speaker_ready():
    """Ensures Bluetooth or USB/ALSA sink is selected, unmuted, and at configured volume."""
    if not sys.platform.startswith("linux"):
        return
    force_set_volume(STARTUP_VOLUME_PCT)


def _chunk_rms(pcm_bytes: bytes) -> float:
    if len(pcm_bytes) < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)])
    return math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0.0


def _record_raw_stream_vad(cmd: list, wait_speech_sec: float = LISTEN_TIMEOUT_SEC, max_sec: float = MAX_RECORD_SEC, gen_id: int = 0) -> Optional[bytes]:
    global active_rec_proc
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    with proc_lock:
        active_rec_proc = proc

    chunk_bytes = 6400
    noise_samples, recorded_chunks = [], []
    speech_started, silence_chunks = False, 0
    max_chunks = int(max_sec / 0.2)
    wait_chunks = int(wait_speech_sec / 0.2)
    threshold = 350.0

    with state_lock:
        robot["listen_total"] = wait_speech_sec
        robot["listen_remaining"] = wait_speech_sec
        robot["speech_active"] = False

    try:
        for idx in range(max_chunks):
            if gen_id and gen_id != active_gen_id:
                return None

            data = proc.stdout.read(chunk_bytes)
            if not data:
                break
            rms = _chunk_rms(data)

            elapsed = (idx + 1) * 0.2
            with state_lock:
                if not speech_started:
                    robot["listen_total"] = wait_speech_sec
                    robot["listen_remaining"] = max(0.0, round(wait_speech_sec - elapsed, 1))
                else:
                    robot["listen_total"] = max_sec
                    robot["listen_remaining"] = max(0.0, round(max_sec - elapsed, 1))

            if idx < 2:
                noise_samples.append(rms)
                recorded_chunks.append(data)
                threshold = max(240.0, (sum(noise_samples) / len(noise_samples)) * 2.2)
                continue

            recorded_chunks.append(data)

            if rms > threshold:
                if not speech_started:
                    speech_started = True
                    with state_lock:
                        robot["speech_active"] = True
                silence_chunks = 0
            elif speech_started:
                silence_chunks += 1
                if silence_chunks >= 5:
                    log.info("Speech ended cleanly at %.1fs", elapsed)
                    break
            elif idx >= wait_chunks:
                log.info("Listening timeout (%.1fs elapsed, no speech).", wait_speech_sec)
                return None
    finally:
        with proc_lock:
            if active_rec_proc == proc:
                active_rec_proc = None
        proc.terminate()
        try:
            proc.wait(timeout=1.0)
        except Exception:
            proc.kill()

    if not speech_started:
        return None

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(16000)
        wf.writeframes(b"".join(recorded_chunks))
    return buf.getvalue()


def record_voice(wait_speech_sec: float = LISTEN_TIMEOUT_SEC, gen_id: int = 0) -> Optional[bytes]:
    global _cached_mic_mode

    if _cached_mic_mode is None:
        usb_dev = _find_usb_alsa_mic()
        if usb_dev and shutil.which("arecord"):
            _cached_mic_mode = ("usb", usb_dev)
            robot["mic_info"] = f"USB Mic ({usb_dev})"
        else:
            bt_src = _find_bluetooth_source()
            if bt_src and shutil.which("parecord"):
                _cached_mic_mode = ("bt", bt_src)
                robot["mic_info"] = f"Bluetooth Mic ({bt_src[:20]})"
            elif shutil.which("parecord"):
                _cached_mic_mode = ("pa", None)
                robot["mic_info"] = "System Mic (parecord)"
            else:
                _cached_mic_mode = ("sd", None)

    mode, dev = _cached_mic_mode
    try:
        if mode == "usb":
            return _record_raw_stream_vad(["arecord", "-D", dev, "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw", "-q"], wait_speech_sec, gen_id=gen_id)
        elif mode == "bt":
            return _record_raw_stream_vad(["parecord", "-d", dev, "--raw", "--rate=16000", "--channels=1", "--format=s16le"], wait_speech_sec, gen_id=gen_id)
        elif mode == "pa":
            return _record_raw_stream_vad(["parecord", "--raw", "--rate=16000", "--channels=1", "--format=s16le"], wait_speech_sec, gen_id=gen_id)
        else:
            import sounddevice as sd
            robot["mic_info"] = "Default Mic (sounddevice)"
            rec_sec = min(wait_speech_sec, MAX_RECORD_SEC)
            with state_lock:
                robot["listen_total"] = rec_sec
                robot["listen_remaining"] = rec_sec
                robot["speech_active"] = False
            rec = sd.rec(int(rec_sec * 16000), samplerate=16000, channels=1, dtype="int16")
            start = time.time()
            while time.time() - start < rec_sec:
                if gen_id and gen_id != active_gen_id:
                    sd.stop()
                    return None
                with state_lock:
                    robot["listen_remaining"] = max(0.0, round(rec_sec - (time.time() - start), 1))
                time.sleep(0.25)
            sd.wait()
            raw = rec.tobytes()
            if _chunk_rms(raw) < 120.0:
                return None
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(16000); wf.writeframes(raw)
            return buf.getvalue()
    except Exception as e:
        log.warning("Mic recording error (%s) — resetting mic cache.", e)
        _cached_mic_mode = None
        robot["mic_info"] = "No Mic Found"
        return None


def play_ready_beep():
    if not robot["speaker_on"]:
        return
    beep_path = TEMP_DIR / "ready_beep.wav"
    if not beep_path.exists():
        frames = bytearray()
        for i in range(int(16000 * 0.12)):
            env = math.sin(math.pi * i / (16000 * 0.12))
            val = int(6000.0 * env * math.sin(2.0 * math.pi * 587.0 * i / 16000))
            frames.extend(val.to_bytes(2, "little", signed=True))
        with wave.open(str(beep_path), "wb") as wf:
            wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(16000); wf.writeframes(frames)

    if sys.platform.startswith("linux"):
        _ensure_linux_speaker_ready()
        for cmd in (["pw-play", str(beep_path)], ["paplay", str(beep_path)], ["aplay", "-q", str(beep_path)]):
            if shutil.which(cmd[0]) and subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                break
    elif sys.platform.startswith("win"):
        subprocess.run(["powershell", "-c", f"(New-Object Media.SoundPlayer '{beep_path}').PlaySync()"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _run_player_checked(cmd: list, gen_id: int = 0) -> bool:
    """Runs audio player subprocess and returns True ONLY if exit code == 0."""
    global active_audio_proc
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        with proc_lock:
            active_audio_proc = proc
        _, err = proc.communicate()
        with proc_lock:
            if active_audio_proc == proc:
                active_audio_proc = None
        if gen_id and gen_id != active_gen_id:
            return True  # Interrupted cleanly
        if proc.returncode == 0:
            return True
        log.warning("Player %s failed (code %d): %s", cmd[0], proc.returncode, (err or b"").decode(errors="ignore")[:120])
        return False
    except Exception as e:
        log.warning("Player %s exception: %s", cmd[0], e)
        return False


def speak_text(text: str, lang: str = "en", gen_id: int = 0):
    """Synthesizes TTS (edge-tts -> gTTS -> espeak) and reliably plays via Pulse/PipeWire/ALSA."""
    if not text.strip() or not robot["speaker_on"]:
        return
    if gen_id and gen_id != active_gen_id:
        return

    log.info("🔊 Speaking [%s]: %s", lang, text[:60])
    mp3_path = TEMP_DIR / f"tts_{int(time.time()*1000)}.mp3"
    wav_path = TEMP_DIR / f"tts_{int(time.time()*1000)}.wav"
    voice = TTS_VOICES.get(lang, TTS_VOICES["en"])
    synthesized = False

    # 1. Try edge-tts
    try:
        import edge_tts
        async def _synth():
            await asyncio.wait_for(edge_tts.Communicate(text, voice).save(str(mp3_path)), timeout=6.0)
        asyncio.run(_synth())
        synthesized = mp3_path.exists() and mp3_path.stat().st_size > 300
    except Exception as e:
        log.warning("edge-tts failed (%s), trying gTTS...", e)

    # 2. Try gTTS fallback
    if not synthesized:
        try:
            from gtts import gTTS
            gTTS(text=text, lang=lang if lang in ("en", "te", "hi") else "en").save(str(mp3_path))
            synthesized = mp3_path.exists() and mp3_path.stat().st_size > 300
        except Exception as e:
            log.warning("gTTS failed (%s)", e)

    if gen_id and gen_id != active_gen_id:
        mp3_path.unlink(missing_ok=True)
        return

    try:
        if sys.platform.startswith("linux"):
            _ensure_linux_speaker_ready()
            played = False

            if synthesized:
                # Decode MP3 -> WAV using mpg123/ffmpeg and play via pw-play/paplay (100% PipeWire Bluetooth compatible!)
                if shutil.which("mpg123"):
                    if subprocess.run(["mpg123", "-q", "-w", str(wav_path), str(mp3_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0 and wav_path.exists():
                        for cmd in (["pw-play", str(wav_path)], ["paplay", str(wav_path)], ["aplay", "-q", str(wav_path)]):
                            if shutil.which(cmd[0]) and _run_player_checked(cmd, gen_id):
                                played = True
                                break

                # Fallback direct MP3 players (try PulseAudio output before ALSA)
                if not played:
                    for cmd in (
                        ["mpg123", "-o", "pulse", "-q", str(mp3_path)],
                        ["mpg123", "-q", str(mp3_path)],
                        ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(mp3_path)],
                        ["cvlc", "--play-and-exit", "--quiet", str(mp3_path)],
                    ):
                        if shutil.which(cmd[0]) and _run_player_checked(cmd, gen_id):
                            played = True
                            break

            # Ultimate offline fallback: espeak-ng / espeak
            if not played:
                for esp in ("espeak-ng", "espeak"):
                    if shutil.which(esp):
                        _run_player_checked([esp, text], gen_id)
                        break

        elif sys.platform.startswith("win") and synthesized:
            robot["speaker_info"] = "Windows Speaker"
            if shutil.which("ffplay") and _run_player_checked(["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(mp3_path)], gen_id):
                pass
            else:
                ps = f"$w=New-Object -ComObject WMPlayer.OCX;$w.URL='{mp3_path}';$w.controls.play();while($w.playState -ne 1){{Start-Sleep -Milliseconds 100}}"
                subprocess.run(["powershell", "-c", ps], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        mp3_path.unlink(missing_ok=True)
        wav_path.unlink(missing_ok=True)


# ==============================================================================
# 5. RESPONSE-BASED DYNAMIC 2.8" SPI TFT DISPLAY (320x240)
# ==============================================================================
class SimpleTFT:
    def __init__(self):
        self.spi = None
        self.GPIO = None
        self.mock = MOCK_HARDWARE
        self.font_xs = self._load_font(["NotoSans-Regular.ttf", "DejaVuSans.ttf", "arial.ttf"], 11)
        self.font_sm = self._load_font(["NotoSans-Regular.ttf", "DejaVuSans.ttf", "arial.ttf"], 13)
        self.font_md = self._load_font(["NotoSans-Regular.ttf", "DejaVuSans.ttf", "arial.ttf"], 15)
        self.font_lg = self._load_font(["NotoSans-Regular.ttf", "DejaVuSans.ttf", "arial.ttf"], 17)
        self.tick = 0
        self._last_signature = None

        if not self.mock:
            try:
                import spidev, RPi.GPIO as GPIO
                self.GPIO = GPIO
                GPIO.setmode(GPIO.BCM); GPIO.setwarnings(False)
                for p in (PIN_TFT_DC, PIN_TFT_RST, PIN_TFT_LED):
                    GPIO.setup(p, GPIO.OUT)
                GPIO.output(PIN_TFT_LED, GPIO.HIGH)

                self.spi = spidev.SpiDev()
                self.spi.open(0, 0)
                self.spi.max_speed_hz = 24000000
                self.spi.mode = 0
                self._init_ili9341()
                log.info("TFT Display ready on /dev/spidev0.0 (Backlight GPIO %d ON)", PIN_TFT_LED)
            except Exception as e:
                log.warning("TFT hardware init skipped (%s) -> Mock mode", e)
                self.mock = True

    def _load_font(self, names, size):
        for d in [BASE_DIR / "assets" / "fonts", Path("/usr/share/fonts/truetype/noto"), Path("/usr/share/fonts/truetype/dejavu"), Path("C:/Windows/Fonts")]:
            for n in names:
                p = d / n
                if p.exists():
                    try:
                        return ImageFont.truetype(str(p), size)
                    except Exception:
                        pass
        return ImageFont.load_default()

    def _cmd(self, c):
        self.GPIO.output(PIN_TFT_DC, self.GPIO.LOW); self.spi.writebytes([c])

    def _dat(self, d):
        self.GPIO.output(PIN_TFT_DC, self.GPIO.HIGH)
        self.spi.writebytes([d] if isinstance(d, int) else list(d))

    def _init_ili9341(self):
        self.GPIO.output(PIN_TFT_RST, self.GPIO.LOW); time.sleep(0.05)
        self.GPIO.output(PIN_TFT_RST, self.GPIO.HIGH); time.sleep(0.12)
        for cmd, data in [
            (0x01, None), (0xCB, [0x39, 0x2C, 0x00, 0x34, 0x02]), (0xCF, [0x00, 0xC1, 0x30]),
            (0xE8, [0x85, 0x00, 0x78]), (0xEA, [0x00, 0x00]), (0xED, [0x64, 0x03, 0x12, 0x81]),
            (0xF7, [0x20]), (0xC0, [0x23]), (0xC1, [0x10]), (0xC5, [0x3E, 0x28]),
            (0xC7, [0x86]), (0x36, [0xE8]), (0x3A, [0x55]), (0xB1, [0x00, 0x18]),
            (0xB6, [0x08, 0x82, 0x27]), (0x11, None), (0x29, None)
        ]:
            self._cmd(cmd)
            if data: self._dat(data)
            if cmd in (0x01, 0x11): time.sleep(0.12)

    def _wrap_text(self, draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_w: int, max_lines: int) -> list:
        words = (text or "").split()
        lines, cur = [], ""
        for w in words:
            test = f"{cur} {w}".strip()
            try:
                tw = draw.textbbox((0, 0), test, font=font)[2]
            except Exception:
                tw = len(test) * 8
            if tw <= max_w:
                cur = test
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            lines[-1] = lines[-1][:-3] + "..." if len(lines[-1]) > 3 else "..."
        return lines or [""]

    def render_and_push(self, force: bool = False):
        self.tick += 1
        now = time.time()
        with state_lock:
            st, emo = robot["state"], robot["emotion"]
            dist, lang = robot["distance_cm"], robot["detected_lang"]
            q_txt = robot["last_question"]
            txt = robot["reply_native"] if lang == "en" else (robot["reply_romanized"] or robot["reply_native"])
            hold_resp = (st == "speaking") or (st == "idle" and now < robot["response_hold_until"])
            rem = int(math.ceil(robot["listen_remaining"])) if st == "listening" else 0
            tot = max(1.0, robot["listen_total"])
            speech_act = robot["speech_active"]
            active_errs = sorted(k for k, v in robot["errors"].items() if v)
            ap_mode = robot["ap_mode"]
            ap_ip = robot["ap_ip"]
            ap_port = robot["ap_port"]
            ap_status = robot["ap_status"]

        mode = "ap" if (ap_mode and st == "idle") else ("response" if hold_resp else "face")
        blink = 1 if (mode == "face" and self.tick % 12 == 0 and st == "idle") else 0
        pulse = (self.tick % 2) if st == "speaking" else 0
        clock_str = time.strftime("%I:%M %p · %d %b").lstrip("0")
        sig = (mode, st, emo, txt, q_txt, int(dist // 4) if dist > 0 else -1, lang, blink, pulse, rem, speech_act, clock_str, tuple(active_errs), ap_status)

        if not force and sig == self._last_signature:
            return
        self._last_signature = sig

        img = Image.new("RGB", (320, 240), (12, 16, 28))
        d = ImageDraw.Draw(img)
        accent = EMOTION_COLORS.get(emo, (0, 212, 255))

        # Mobile-UI Top Status Bar (Status | Error Icon | Time & Date | Lang + Distance)
        d.rectangle([(0, 0), (320, 28)], fill=(22, 28, 44))
        d.line([(0, 28), (320, 28)], fill=(45, 55, 72), width=1)

        if mode == "ap":
            d.rounded_rectangle([(10, 36), (310, 230)], radius=10, fill=(22, 28, 44), outline=(245, 158, 11), width=2)
            d.text((22, 46), "NO WIFI - AP SETUP MODE", fill=(245, 158, 11), font=self.font_md)
            d.text((22, 78), f"1. WiFi: {WIFI_AP_SSID}", fill=(255, 255, 255), font=self.font_md)
            d.text((22, 106), f"2. Pass: {WIFI_AP_PASS}", fill=(255, 255, 255), font=self.font_md)
            url_str = f"http://{ap_ip}" if ap_port == 80 else f"http://{ap_ip}:{ap_port}"
            d.text((22, 134), "3. Open in Browser:", fill=(148, 163, 184), font=self.font_sm)
            d.text((22, 154), url_str, fill=(0, 212, 255), font=self.font_md)
            if ap_status:
                d.text((22, 194), ap_status[:34], fill=(72, 239, 128), font=self.font_sm)
        elif mode == "response":
            eye_h = 8 if pulse else 12
            d.rounded_rectangle([(8, 14 - eye_h // 2), (15, 14 + eye_h // 2)], radius=2, fill=accent)
            d.rounded_rectangle([(18, 14 - eye_h // 2), (25, 14 + eye_h // 2)], radius=2, fill=accent)
            d.text((30, 8), "SPEAK" if st == "speaking" else "ANS", fill=accent, font=self.font_xs)
        else:
            short_st = {"idle": "READY", "listening": "LISTEN", "thinking": "THINK"}.get(st, st.upper())
            d.ellipse([(8, 10), (15, 17)], fill=accent)
            d.text((20, 8), short_st, fill=accent, font=self.font_xs)

        # Warning Triangle Error Icon (when any hardware/software issue exists)
        if active_errs:
            d.polygon([(70, 7), (63, 20), (77, 20)], fill=(239, 68, 68))
            d.line([(70, 11), (70, 15)], fill=(255, 255, 255), width=2)
            d.point((70, 18), fill=(255, 255, 255))
            err_lbl = active_errs[0] if len(active_errs) == 1 else f"x{len(active_errs)}"
            d.text((80, 8), err_lbl, fill=(248, 113, 113), font=self.font_xs)

        # Centered Mobile Time & Date
        try:
            cw = d.textbbox((0, 0), clock_str, font=self.font_xs)[2]
        except Exception:
            cw = len(clock_str) * 6
        clock_x = ((320 - cw) // 2 + 12) if active_errs else ((320 - cw) // 2 + 4)
        d.text((clock_x, 8), clock_str, fill=(241, 245, 249), font=self.font_xs)

        # Right-aligned Language + Proximity
        right_str = f"[{lang.upper()}] {int(dist)}cm" if dist > 0 else f"[{lang.upper()}]"
        try:
            rw = d.textbbox((0, 0), right_str, font=self.font_xs)[2]
        except Exception:
            rw = len(right_str) * 6
        d.text((312 - rw, 8), right_str, fill=(0, 212, 255), font=self.font_xs)

        if mode == "ap":
            d.rounded_rectangle([(10, 36), (310, 230)], radius=10, fill=(22, 28, 44), outline=(245, 158, 11), width=2)
            d.text((22, 46), "NO WIFI - AP SETUP MODE", fill=(245, 158, 11), font=self.font_md)
            d.text((22, 78), f"1. WiFi: {WIFI_AP_SSID}", fill=(255, 255, 255), font=self.font_md)
            d.text((22, 106), f"2. Pass: {WIFI_AP_PASS}", fill=(255, 255, 255), font=self.font_md)
            url_str = f"http://{ap_ip}" if ap_port == 80 else f"http://{ap_ip}:{ap_port}"
            d.text((22, 134), "3. Open in Browser:", fill=(148, 163, 184), font=self.font_sm)
            d.text((22, 154), url_str, fill=(0, 212, 255), font=self.font_md)
            if ap_status:
                d.text((22, 194), ap_status[:34], fill=(72, 239, 128), font=self.font_sm)
        elif mode == "response":
            # --- RESPONSE-BASED UI SCREEN (Full-screen clean reading layout!) ---
            y_cursor = 34
            if q_txt:
                q_short = q_txt if len(q_txt) <= 42 else q_txt[:39] + "..."
                d.rounded_rectangle([(10, y_cursor), (310, y_cursor + 22)], radius=6, fill=(18, 25, 42))
                d.text((18, y_cursor + 4), f"Q: {q_short}", fill=(148, 163, 184), font=self.font_xs)
                y_cursor += 28

            # Spacious Response Card filling the rest of the screen
            d.rounded_rectangle([(10, y_cursor), (310, 232)], radius=10, fill=(22, 28, 44), outline=accent, width=2)

            # Auto-pick font size based on response length so the full answer fits cleanly!
            if len(txt) <= 85:
                fnt, line_h, max_l = self.font_lg, 24, 6
            elif len(txt) <= 155:
                fnt, line_h, max_l = self.font_md, 20, 7
            else:
                fnt, line_h, max_l = self.font_sm, 17, 9

            lines = self._wrap_text(d, txt, fnt, max_w=278, max_lines=max_l)
            ty = y_cursor + 10
            for line in lines:
                d.text((20, ty), line, fill=(255, 255, 255), font=fnt)
                ty += line_h
        else:
            # --- FACE-BASED UI SCREEN (Idle / Listening / Thinking) ---
            h = 10 if blink else 54
            for cx in (95, 225):
                if emo == "happy" and not blink:
                    d.arc([cx - 30, 65, cx + 30, 125], start=190, end=350, fill=accent, width=7)
                else:
                    d.rounded_rectangle([cx - 30, 92 - h // 2, cx + 30, 92 + h // 2], radius=14, fill=accent)
                    if not blink:
                        d.ellipse([cx + 10, 92 - h // 2 + 8, cx + 18, 92 - h // 2 + 16], fill=(255, 255, 255))

            d.rounded_rectangle([(10, 160), (310, 232)], radius=8, fill=(22, 28, 44), outline=(45, 55, 72))
            if st == "listening":
                label = f"Hearing voice... ({rem}s)" if speech_act else f"Listening... ({rem}s)"
                d.text((20, 172), label, fill=(72, 239, 128) if speech_act else (56, 189, 248), font=self.font_md)
                d.rounded_rectangle([(20, 204), (300, 218)], radius=4, fill=(12, 16, 28))
                pct = max(0.0, min(1.0, robot["listen_remaining"] / tot))
                bar_w = int(280 * pct)
                if bar_w > 4:
                    bar_col = (72, 239, 128) if speech_act else ((245, 158, 11) if rem <= 2 else (0, 212, 255))
                    d.rounded_rectangle([(20, 204), (20 + bar_w, 218)], radius=4, fill=bar_col)
            else:
                lines = self._wrap_text(d, txt, self.font_md, max_w=278, max_lines=3)
                for i, line in enumerate(lines):
                    d.text((18, 168 + i * 20), line, fill=(255, 255, 255), font=self.font_md)

        if not self.mock and self.spi:
            self._cmd(0x2A); self._dat([0, 0, 1, 0x3F])
            self._cmd(0x2B); self._dat([0, 0, 0, 0xEF])
            self._cmd(0x2C)
            try:
                import numpy as np
                arr = np.asarray(img, dtype=np.uint16)
                buf = (((arr[:, :, 0] & 0xF8) << 8) | ((arr[:, :, 1] & 0xFC) << 3) | (arr[:, :, 2] >> 3)).astype(">u2").tobytes()
            except ImportError:
                raw = img.tobytes()
                buf = bytearray(320 * 240 * 2)
                for i in range(320 * 240):
                    buf[i * 2] = (raw[i * 3] & 0xF8) | (raw[i * 3 + 1] >> 5)
                    buf[i * 2 + 1] = ((raw[i * 3 + 1] & 0x1C) << 3) | (raw[i * 3 + 2] >> 3)
            self.GPIO.output(PIN_TFT_DC, self.GPIO.HIGH)
            write_fn = getattr(self.spi, "writebytes2", self.spi.writebytes)
            for off in range(0, len(buf), 4096):
                write_fn(buf[off : off + 4096])


# ==============================================================================
# 6. ULTRASONIC SENSOR (WAKE-UP + INSTANT INTERRUPT WHILE THINKING/SPEAKING)
# ==============================================================================
def ultrasonic_worker():
    if MOCK_HARDWARE:
        robot["distance_cm"] = 120.0
        return

    try:
        import RPi.GPIO as GPIO
        GPIO.setmode(GPIO.BCM); GPIO.setwarnings(False)
        GPIO.setup(PIN_TRIG, GPIO.OUT)
        GPIO.setup(PIN_ECHO, GPIO.IN, pull_up_down=GPIO.PUD_DOWN)
        GPIO.output(PIN_TRIG, GPIO.LOW)
        time.sleep(0.3)
        log.info("Ultrasonic HC-SR04 active on TRIG=GPIO%d, ECHO=GPIO%d (trigger %.1f-%.1f cm, 3-hit confirm)", PIN_TRIG, PIN_ECHO, WAKE_MIN_CM, WAKE_DISTANCE_CM)
    except Exception as e:
        log.warning("Ultrasonic GPIO init failed: %s", e)
        set_error("US", True)
        return

    no_echo_warned, valid_count, hit_streak, miss_streak = False, 0, 0, 0

    while True:
        # Never interrupt while listening OR giving a spoken response!
        if robot["state"] in ("listening", "speaking"):
            hit_streak = 0
            time.sleep(0.3)
            continue

        try:
            if GPIO.input(PIN_ECHO) == 1:
                hit_streak = 0
                time.sleep(0.15)
                continue

            GPIO.output(PIN_TRIG, GPIO.HIGH)
            time.sleep(0.000012)
            GPIO.output(PIN_TRIG, GPIO.LOW)

            t0 = time.perf_counter()
            deadline = t0 + 0.035

            while GPIO.input(PIN_ECHO) == 0:
                t0 = time.perf_counter()
                if t0 > deadline:
                    break

            t1 = t0
            while GPIO.input(PIN_ECHO) == 1:
                t1 = time.perf_counter()
                if t1 > deadline:
                    break

            if t1 > t0 and t0 <= deadline:
                dist = round(((t1 - t0) * 34300.0) / 2.0, 1)
                if 2.0 <= dist <= 400.0:
                    valid_count += 1
                    miss_streak = 0
                    set_error("US", False)
                    if valid_count == 1:
                        log.info("Ultrasonic first valid reading: %.1f cm", dist)
                    with state_lock:
                        robot["distance_cm"] = dist

                    st = robot["state"]
                    now = time.time()

                    if WAKE_MIN_CM <= dist <= WAKE_DISTANCE_CM:
                        hit_streak += 1
                        if hit_streak >= 3:
                            if st == "idle" and (now - last_wake_time) >= COOLDOWN_SEC:
                                hit_streak = 0
                                trigger_voice_session(from_wake=True, is_interrupt=False, dist=dist)
                            elif st == "thinking" and now >= interrupt_armed_at:
                                hit_streak = 0
                                trigger_voice_session(from_wake=False, is_interrupt=True, dist=dist)
                    else:
                        hit_streak = 0
                else:
                    hit_streak = 0
            else:
                hit_streak = 0
                miss_streak += 1
                if miss_streak >= 5:
                    set_error("US", True)
                with state_lock:
                    robot["distance_cm"] = -1.0
                if not no_echo_warned and valid_count == 0:
                    no_echo_warned = True
                    log.warning("Ultrasonic: No ECHO on GPIO%d. Check 5V VCC & 1k/2k divider!", PIN_ECHO)
        except Exception:
            hit_streak = 0
        time.sleep(0.2)


def trigger_voice_session(from_wake: bool = False, is_interrupt: bool = False, dist: float = 0.0):
    global last_wake_time, interrupt_armed_at, active_gen_id
    now = time.time()
    last_wake_time = now
    interrupt_armed_at = now + 2.2

    if is_interrupt:
        interrupt_now(f"Ultrasonic Interrupt ({dist:.1f} cm)")
    else:
        with state_lock:
            active_gen_id += 1
        log.info("Proximity wake triggered at %.1f cm!", dist)

    my_gen = active_gen_id
    threading.Thread(target=run_voice_cycle, args=(from_wake, is_interrupt, my_gen), daemon=True).start()


# ==============================================================================
# 7. CONTINUOUS MULTI-TURN CONVERSATION PIPELINE
# ==============================================================================
def handle_reply(user_text: str, res: RobotReply, speak: bool = True, gen_id: int = 0):
    if gen_id and gen_id != active_gen_id:
        return
    u_txt = user_text or res.user_transcript or "[Voice]"
    with state_lock:
        if gen_id and gen_id != active_gen_id:
            return
        robot["last_question"] = u_txt
        robot["detected_lang"] = res.detected_language
        robot["reply_native"] = res.reply_native
        robot["reply_romanized"] = res.reply_romanized
        robot["emotion"] = res.emotion
        robot["response_hold_until"] = time.time() + RESPONSE_HOLD_SEC
        chat_history.append({"role": "User", "text": u_txt})
        chat_history.append({"role": "Easibot", "text": res.reply_english})
        if len(chat_history) > 12:
            del chat_history[:-12]

    if speak and robot["speaker_on"]:
        with state_lock:
            if gen_id and gen_id != active_gen_id:
                return
            robot["state"], robot["emotion"] = "speaking", "speaking"
        speak_text(res.reply_native, res.detected_language, gen_id=gen_id)
        with state_lock:
            robot["response_hold_until"] = time.time() + RESPONSE_HOLD_SEC


def run_voice_cycle(from_wake: bool = False, is_interrupt: bool = False, gen_id: Optional[int] = None):
    global last_wake_time, interrupt_armed_at, active_gen_id
    if gen_id is None:
        with state_lock:
            active_gen_id += 1
            gen_id = active_gen_id

    try:
        turn = 0
        silent_retries = 0
        while gen_id == active_gen_id:
            turn += 1
            interrupt_armed_at = time.time() + 2.2

            if turn == 1 and from_wake and not is_interrupt and robot["speaker_on"]:
                with state_lock:
                    robot["state"], robot["emotion"] = "speaking", "happy"
                    robot["last_question"] = ""
                    robot["reply_native"] = "Hi! Ask me anything."
                speak_text("Hi! Ask me anything.", "en", gen_id=gen_id)
                if gen_id != active_gen_id:
                    return
            else:
                play_ready_beep()

            with state_lock:
                if gen_id != active_gen_id:
                    return
                robot["state"], robot["emotion"] = "listening", "listening"
                robot["response_hold_until"] = 0.0
                robot["reply_native"] = "Listening..." if turn == 1 else "Listening for next question..."

            wav = record_voice(wait_speech_sec=LISTEN_TIMEOUT_SEC, gen_id=gen_id)
            if gen_id != active_gen_id:
                return

            if not wav:
                if silent_retries < MAX_LISTEN_RETRIES:
                    silent_retries += 1
                    log.info("No speech heard — re-attempting listen (%d/%d)...", silent_retries, MAX_LISTEN_RETRIES)
                    with state_lock:
                        robot["state"], robot["emotion"] = "speaking", "neutral"
                        robot["reply_native"] = "Didn't hear anything. Trying again..."
                    speak_text("I didn't hear anything. Please speak again.", "en", gen_id=gen_id)
                    continue
                with state_lock:
                    if gen_id == active_gen_id:
                        robot["state"], robot["emotion"] = "idle", "happy"
                        if turn == 1:
                            robot["reply_native"] = "No speech heard."
                break

            with state_lock:
                if gen_id != active_gen_id:
                    return
                robot["state"], robot["emotion"] = "thinking", "thinking"
                robot["reply_native"] = "Thinking..."
                interrupt_armed_at = time.time() + 1.5

            res = ask_gemini(audio_wav=wav, lang_pref=robot["language"], gen_id=gen_id)
            if not res or gen_id != active_gen_id:
                return

            if not res.user_transcript.strip() and res.end_conversation:
                if silent_retries < MAX_LISTEN_RETRIES:
                    silent_retries += 1
                    log.info("Silence detected by AI — re-attempting listen (%d/%d)...", silent_retries, MAX_LISTEN_RETRIES)
                    with state_lock:
                        robot["state"], robot["emotion"] = "speaking", "neutral"
                        robot["reply_native"] = "Didn't hear clearly. Trying again..."
                    speak_text("I didn't hear you clearly. Please try again.", "en", gen_id=gen_id)
                    continue
                with state_lock:
                    if gen_id == active_gen_id:
                        robot["state"], robot["emotion"] = "idle", "happy"
                break

            silent_retries = 0
            handle_reply(res.user_transcript, res, speak=True, gen_id=gen_id)
            if gen_id != active_gen_id:
                return

            if res.end_conversation or not robot["continuous_chat"]:
                with state_lock:
                    if gen_id == active_gen_id:
                        robot["state"], robot["emotion"] = "idle", "happy"
                break

        if gen_id == active_gen_id:
            last_wake_time = time.time()
    finally:
        with state_lock:
            if gen_id == active_gen_id and robot["state"] in ("listening", "thinking", "speaking"):
                robot["state"], robot["emotion"] = "idle", "happy"


# ==============================================================================
# 8. WIFI AP CAPTIVE SETUP PORTAL (WHEN NO WIFI CONNECTION)
# ==============================================================================
_ap_httpd: Optional[ThreadingHTTPServer] = None
_ap_lock = threading.Lock()


def _run_nmcli(args: list) -> subprocess.CompletedProcess:
    cmd = ["nmcli", *args]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 and shutil.which("sudo"):
        res = subprocess.run(["sudo", "-n", "nmcli", *args], capture_output=True, text=True)
    return res


def _scan_wifi_ssids() -> list:
    if MOCK_HARDWARE or not shutil.which("nmcli"):
        return [("HomeWiFi_Demo", "85"), ("Easibot_Lab", "62")]
    _run_nmcli(["device", "wifi", "rescan"])
    res = _run_nmcli(["-t", "-f", "SSID,SIGNAL", "device", "wifi", "list"])
    seen, nets = set(), []
    for line in (res.stdout or "").splitlines():
        parts = line.split(":")
        ssid = parts[0].strip() if parts else ""
        sig = parts[1].strip() if len(parts) > 1 else ""
        if ssid and ssid != WIFI_AP_SSID and ssid not in seen:
            seen.add(ssid)
            nets.append((ssid, sig))
    return nets[:12]


def _check_internet() -> bool:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        s.close()
        return True
    except Exception:
        return False


def stop_wifi_ap_portal():
    global _ap_httpd
    with _ap_lock:
        if _ap_httpd:
            try:
                threading.Thread(target=_ap_httpd.shutdown, daemon=True).start()
            except Exception:
                pass
            _ap_httpd = None
        if not MOCK_HARDWARE and shutil.which("nmcli"):
            _run_nmcli(["connection", "down", "Hotspot"])
            _run_nmcli(["connection", "delete", "Hotspot"])
        with state_lock:
            robot["ap_mode"] = False
            robot["ap_status"] = ""


def _connect_wifi_async(ssid: str, password: str):
    with state_lock:
        robot["ap_status"] = f"Connecting to {ssid[:20]}..."
    log.info("AP Setup: Connecting to Wi-Fi SSID '%s'...", ssid)
    stop_wifi_ap_portal()
    time.sleep(1.5)

    args = ["device", "wifi", "connect", ssid]
    if password:
        args += ["password", password]
    res = _run_nmcli(args)
    time.sleep(3.0)

    if res.returncode == 0 and _check_internet():
        log.info("✓ Connected to new Wi-Fi '%s'!", ssid)
        set_error("WIFI", False)
        with state_lock:
            robot["ap_mode"] = False
            robot["ap_status"] = ""
            robot["reply_native"] = f"Wi-Fi connected: {ssid}!"
        speak_text("Wi-Fi connected successfully!", "en")
    else:
        log.warning("Failed to connect to Wi-Fi '%s': %s", ssid, (res.stderr or res.stdout or "").strip())
        with state_lock:
            robot["ap_status"] = "Failed! Retry in browser."
        start_wifi_ap_portal()


class _WifiSetupHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send_html(self, body: str, code: int = 200):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        nets = _scan_wifi_ssids()
        chips = "".join(
            f"<button type='button' class='net' onclick=\"document.getElementById('ssid').value='{html.escape(s, quote=True)}'\">"
            f"{html.escape(s)} <small>({html.escape(sig)}%)</small></button>"
            for s, sig in nets
        ) or "<p class='sub'>No networks scanned yet. Enter SSID manually.</p>"

        page = f"""<!DOCTYPE html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>
<title>Easibot Wi-Fi Setup</title><style>
body{{background:#0b1120;color:#f1f5f9;font-family:system-ui,sans-serif;max-width:440px;margin:24px auto;padding:16px}}
.card{{background:#162032;border:1px solid #26334d;border-radius:12px;padding:18px}}
input,button{{width:100%;box-sizing:border-box;padding:11px;margin:6px 0;border-radius:8px;border:1px solid #334155;background:#0f172a;color:#fff;font-size:15px}}
button.go{{background:#00d4ff;color:#041226;font-weight:700;border:none;cursor:pointer;margin-top:10px}}
.net{{background:#1e293b;color:#38bdf8;text-align:left;cursor:pointer;margin:4px 0}}
.sub{{color:#94a3b8;font-size:13px}}
</style></head><body><div class='card'>
<h2>🤖 Easibot Wi-Fi Setup</h2>
<p class='sub'>Select a Wi-Fi network or enter credentials below:</p>
<div>{chips}</div>
<form method='POST' action='/connect'>
<input id='ssid' name='ssid' placeholder='Wi-Fi Name (SSID)' required>
<input name='password' type='password' placeholder='Wi-Fi Password (blank if open)'>
<button class='go' type='submit'>Connect Wi-Fi</button>
</form>
<form method='GET' action='/'><button type='submit'>🔄 Rescan Networks</button></form>
</div></body></html>"""
        self._send_html(page)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", errors="ignore")
        form = urllib.parse.parse_qs(raw)
        ssid = (form.get("ssid", [""])[0]).strip()
        pwd = form.get("password", [""])[0]
        if not ssid:
            self._send_html("<h3>Missing SSID</h3><a href='/'>Back</a>", 400)
            return
        self._send_html(
            f"<html><body style='background:#0b1120;color:#fff;font-family:system-ui;padding:24px'>"
            f"<h2>Connecting Easibot to {html.escape(ssid)}...</h2>"
            f"<p>Watch the Easibot TFT screen. If it fails, reconnect to {html.escape(WIFI_AP_SSID)}.</p></body></html>"
        )
        threading.Thread(target=_connect_wifi_async, args=(ssid, pwd), daemon=True).start()


def start_wifi_ap_portal():
    """Starts NetworkManager Wi-Fi Hotspot + HTTP setup server when no Wi-Fi is available."""
    global _ap_httpd
    with _ap_lock:
        if robot["ap_mode"] and _ap_httpd is not None:
            return

        ap_ip = "10.42.0.1"
        if not MOCK_HARDWARE and sys.platform.startswith("linux") and shutil.which("nmcli"):
            log.warning("📶 No Wi-Fi detected! Starting AP Hotspot '%s'...", WIFI_AP_SSID)
            _run_nmcli(["connection", "down", "Hotspot"])
            _run_nmcli(["connection", "delete", "Hotspot"])
            res = _run_nmcli(["device", "wifi", "hotspot", "ifname", "wlan0", "ssid", WIFI_AP_SSID, "password", WIFI_AP_PASS])
            if res.returncode != 0:
                log.warning("nmcli hotspot failed: %s", (res.stderr or res.stdout or "").strip())
                return
            time.sleep(1.5)
            ip_out = _run_nmcli(["-g", "IP4.ADDRESS", "device", "show", "wlan0"]).stdout.strip()
            if ip_out:
                ap_ip = ip_out.split("/")[0].strip()

        chosen_port = WIFI_AP_PORT
        for port in dict.fromkeys([WIFI_AP_PORT, 8080, 8081]):
            try:
                _ap_httpd = ThreadingHTTPServer(("0.0.0.0", port), _WifiSetupHandler)
                chosen_port = port
                break
            except OSError:
                continue

        if _ap_httpd:
            threading.Thread(target=_ap_httpd.serve_forever, daemon=True).start()
            with state_lock:
                robot["ap_mode"] = True
                robot["ap_ip"] = ap_ip
                robot["ap_port"] = chosen_port
                if not robot["ap_status"]:
                    robot["ap_status"] = "Waiting for phone..."
            log.info("📶 AP Wi-Fi Setup Portal live at http://%s:%d (SSID: %s)", ap_ip, chosen_port, WIFI_AP_SSID)


# ==============================================================================
# 9. GITHUB AUTO-UPDATE & MAIN ENTRY POINT
# ==============================================================================
def check_and_apply_git_update() -> bool:
    """Checks origin/main for new commits; if found, pulls and returns True."""
    if not (BASE_DIR / ".git").exists() or not shutil.which("git"):
        return False
    try:
        subprocess.run(
            ["git", "fetch", "origin", "main"],
            cwd=str(BASE_DIR), timeout=15, check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        local_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(BASE_DIR), text=True, stderr=subprocess.DEVNULL).strip()
        remote_sha = subprocess.check_output(["git", "rev-parse", "origin/main"], cwd=str(BASE_DIR), text=True, stderr=subprocess.DEVNULL).strip()
        if local_sha and remote_sha and local_sha != remote_sha:
            log.info("🔄 New update on GitHub (%s -> %s)! Pulling latest code...", local_sha[:7], remote_sha[:7])
            with state_lock:
                robot["reply_native"] = "Updating software..."
            subprocess.run(["git", "reset", "--hard", "origin/main"], cwd=str(BASE_DIR), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    except Exception as e:
        log.debug("Auto-update check skipped: %s", e)
    return False


def auto_update_worker():
    """Periodically checks GitHub when idle and restarts automatically if updated."""
    if not AUTO_UPDATE:
        return
    log.info("GitHub Auto-Update watcher enabled (every %ds)", AUTO_UPDATE_INTERVAL_SEC)
    while True:
        time.sleep(AUTO_UPDATE_INTERVAL_SEC)
        if robot["state"] == "idle" and check_and_apply_git_update():
            log.info("🚀 Restarting Easibot with updated code...")
            time.sleep(0.5)
            os.execv(sys.executable, [sys.executable] + sys.argv)


def health_monitor_worker():
    """Lightweight hardware/software health check + auto AP Wi-Fi fallback."""
    wifi_fail_streak = 0
    while True:
        if _check_internet():
            wifi_fail_streak = 0
            set_error("WIFI", False)
            if robot["ap_mode"]:
                stop_wifi_ap_portal()
        else:
            set_error("WIFI", True)
            if not MOCK_HARDWARE and sys.platform.startswith("linux") and not robot["ap_mode"]:
                wifi_fail_streak += 1
                if wifi_fail_streak >= 3:
                    start_wifi_ap_portal()

        if genai_client is None:
            set_error("AI", True)

        if not MOCK_HARDWARE and sys.platform.startswith("linux") and robot["state"] == "idle":
            if shutil.which("pactl"):
                try:
                    sinks = subprocess.check_output(["pactl", "list", "short", "sinks"], text=True, stderr=subprocess.DEVNULL)
                    set_error("BT", "bluez" not in sinks)
                except Exception:
                    pass
            has_mic = bool(_find_usb_alsa_mic() or _find_bluetooth_source())
            set_error("MIC", not has_mic)

        time.sleep(6.0)


if __name__ == "__main__":
    log.info("Starting Easibot (Model=%s, MOCK=%s, TRIG=GPIO%d, ECHO=GPIO%d)", GEMINI_MODEL, MOCK_HARDWARE, PIN_TRIG, PIN_ECHO)

    force_set_volume(STARTUP_VOLUME_PCT)
    tft_instance = SimpleTFT()
    tft_instance.render_and_push(force=True)
    threading.Thread(target=ultrasonic_worker, daemon=True).start()
    threading.Thread(target=auto_update_worker, daemon=True).start()
    threading.Thread(target=health_monitor_worker, daemon=True).start()

    try:
        while True:
            tft_instance.render_and_push()
            time.sleep(0.25)
    except KeyboardInterrupt:
        log.info("Easibot stopped.")