#!/usr/bin/env python3
"""
TTS Reader — native-endpoint-only CLI
Connects to a local supertonic TTS server at http://127.0.0.1:7788 (/v1/tts).

━━━━ Setup ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    pip install supertonic requests
    supertonic server
    sudo pacman -S mpv      # recommended audio backend (or: pip install pygame)
    # copyq is required for --copyq-selection / --copyq-clipboard:
    sudo pacman -S copyq    # or apt install copyq

━━━━ Usage ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    python3 tts_reader.py                       # default: primary selection via copyq → speak
    python3 tts_reader.py --text "Hello world"   # speak given text
    python3 tts_reader.py --voice M2             # pick a voice (F1-F4, M1-M4)
    python3 tts_reader.py --pause                # pause/resume running instance
    python3 tts_reader.py --stop                 # stop running instance
    python3 tts_reader.py --wait                 # block in the shell until playback ends
    python3 tts_reader.py --gui                  # open the Tk window (voice + text box) (broken)

Bind this to a hotkey with no args for "quit any previous read (paused or not) and speak whatever I just selected",
and to a second hotkey with --pause for "pause/resume", and an optional third with --stop for "stop now"
"""

import argparse
import json
from urllib.parse import urlsplit, urlunsplit
import os
import queue as _queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time

import requests

try:
    import pygame
    PYGAME_AVAILABLE = True
except ImportError:
    PYGAME_AVAILABLE = False

# ─── Constants ────────────────────────────────────────────────────────────────
SERVER_DEFAULT = "http://127.0.0.1:7788"
NATIVE_VOICES = ["F1", "F2", "F3", "F4", "M1", "M2", "M3", "M4"]
VOICE_DEFAULT = "F1"

ENGINE_PRESETS = {
    "Supertonic": {"port": 7788, "voices": NATIVE_VOICES, "default": "F1"},
    "Kokoro": {"port": 7860, "voices": ["af_heart", "af_bella", "af_sarah", "am_adam", "am_michael", "bf_emma", "bm_george"], "default": "af_heart"},
    "Qwen3": {"port": 7861, "voices": ["Ryan", "Vivian", "Serena", "Aiden", "Dylan", "Eric", "Ono_Anna", "Sohee"], "default": "Ryan"},
}
ENGINE_PRESETS.update({
    "Experimental – VoxCPM2": {"port": 8080, "voices": [""], "default": "", "model": "voxcpm2"},
    "Experimental – NeuTTS 2E": {"port": 8080, "voices": ["emily","dave","greta","jo","juliette","mateo","paul","sophie","steven"], "default": "emily", "model": "neutts"},
    "Experimental – Kokoro 82M": {"port": 8080, "voices": ["af_heart","af_bella","af_sarah","am_adam","am_michael","bf_emma","bm_george"], "default": "af_heart", "model": "kokoro"},
    "Experimental – MagpieTTS Multilingual 357M": {"port": 8080, "voices": ["Sofia"], "default": "Sofia", "model": "magpie"},
    "Experimental – Supertonic 3": {"port": 8080, "voices": ["F1","F2","F3","F4","M1","M2","M3","M4"], "default": "F1", "model": "supertonic"},
    "Experimental – Qwen3-TTS 1.7B CustomVoice": {"port": 8080, "voices": ["Ryan","Vivian","Serena","Aiden","Dylan","Eric","Ono_Anna","Sohee"], "default": "Ryan", "model": "qwen3-1.7b"},
    "Experimental – Audio8 TTS Realistic 0.6B": {"port": 8080, "voices": [""], "default": "", "model": "audio8"},
    "Experimental – Chatterbox Turbo": {"port": 8080, "voices": [""], "default": "", "model": "chatterbox-turbo"},
    "Experimental – Qwen3-TTS 0.6B CustomVoice": {"port": 8080, "voices": ["Ryan","Vivian","Serena","Aiden","Dylan","Eric","Ono_Anna","Sohee"], "default": "Ryan", "model": "qwen3-0.6b"},
})
ENGINE_LABELS = {name: ("Legacy – " + name if "model" not in info else name)
                 for name, info in ENGINE_PRESETS.items()}
LABEL_ENGINES = {label: name for name, label in ENGINE_LABELS.items()}

CONFIG_FILE = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "tts-reader", "settings.json")

def default_settings():
    return {"engine": "Supertonic", "host": "http://127.0.0.1", "port": "7788", "voice": "F1",
            "profiles": {name: {"port": str(info["port"]), "voice": info["default"]}
                         for name, info in ENGINE_PRESETS.items()}}

def load_settings():
    result = default_settings()
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            stored = json.load(f)
        if isinstance(stored, dict):
            for key in ("engine", "host", "port", "voice"):
                if isinstance(stored.get(key), str):
                    result[key] = stored[key]
            if isinstance(stored.get("profiles"), dict):
                for name in ENGINE_PRESETS:
                    profile = stored["profiles"].get(name)
                    if isinstance(profile, dict):
                        for key in ("port", "voice"):
                            if isinstance(profile.get(key), str):
                                result["profiles"][name][key] = profile[key]
    except (OSError, ValueError, TypeError):
        pass
    if result["engine"] not in ENGINE_PRESETS:
        result["engine"] = "Supertonic"
    return result

def save_settings(settings):
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(CONFIG_FILE), prefix=".settings-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
            f.write("\n")
        os.replace(tmp, CONFIG_FILE)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def build_server(host, port):
    host = host.strip().rstrip("/")
    if not host:
        raise ValueError("Server host cannot be empty")
    if "://" not in host:
        host = "http://" + host
    parsed = urlsplit(host)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Server must be an HTTP(S) host or URL")
    try:
        number = int(port)
    except (ValueError, TypeError):
        raise ValueError("Port must be a number from 1 to 65535") from None
    if not 1 <= number <= 65535:
        raise ValueError("Port must be a number from 1 to 65535")
    if parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("Use a server host without credentials, paths or query strings")
    hostname = parsed.hostname
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    return urlunsplit((parsed.scheme, f"{hostname}:{number}", "", "", ""))

PID_FILE     = "/tmp/tts_reader.pid"
PAUSE_FILE   = "/tmp/tts_reader.paused"     # contains mpv pid when paused
MPV_PID_FILE = "/tmp/tts_reader_mpv.pid"    # mpv pid, written at launch

COPYQ_TAB = "tts"


# ══════════════════════════════════════════════════════════════════════════════
# Audio player
# ══════════════════════════════════════════════════════════════════════════════
class AudioPlayer:
    """Wraps mpv (preferred) or pygame to play audio bytes with pause/resume."""

    def __init__(self):
        self._proc = None
        self._tmpfile = None
        self._paused = False
        self._lock = threading.Lock()
        self._use_mpv = self._probe_mpv()
        self._init_pygame = False
        if not self._use_mpv and PYGAME_AVAILABLE:
            pygame.mixer.init()
            self._init_pygame = True

    def _probe_mpv(self) -> bool:
        try:
            subprocess.run(["mpv", "--version"], capture_output=True, check=True)
            return True
        except (FileNotFoundError, subprocess.CalledProcessError):
            return False

    def play(self, audio_bytes: bytes, on_done=None):
        self._kill_stale_mpv()
        self.stop()
        fd, path = tempfile.mkstemp(suffix=_guess_suffix(audio_bytes))
        with os.fdopen(fd, "wb") as f:
            f.write(audio_bytes)
        self._tmpfile = path

        if self._use_mpv:
            self._play_mpv(path, on_done)
        elif PYGAME_AVAILABLE:
            self._play_pygame(path, on_done)
        else:
            raise RuntimeError(
                "No audio backend found.\n"
                "  sudo pacman -S mpv\n"
                "  OR: pip install pygame"
            )

    def pause(self):
        with self._lock:
            if self._paused:
                return
            self._paused = True
            if self._use_mpv and self._proc:
                self._proc.send_signal(signal.SIGSTOP)
                try:
                    with open(PAUSE_FILE, "w") as f:
                        f.write(str(self._proc.pid))
                except OSError:
                    pass
            elif PYGAME_AVAILABLE:
                pygame.mixer.music.pause()

    def resume(self):
        with self._lock:
            if not self._paused:
                return
            self._paused = False
            if self._use_mpv and self._proc:
                self._proc.send_signal(signal.SIGCONT)
            elif PYGAME_AVAILABLE:
                pygame.mixer.music.unpause()
            try:
                os.unlink(PAUSE_FILE)
            except OSError:
                pass

    def stop(self):
        with self._lock:
            self._paused = False
            if self._use_mpv and self._proc:
                try:
                    self._proc.send_signal(signal.SIGCONT)
                    self._proc.terminate()
                except ProcessLookupError:
                    pass
                self._proc = None
            elif PYGAME_AVAILABLE and self._init_pygame:
                try:
                    pygame.mixer.music.stop()
                except Exception:
                    pass
            try:
                os.unlink(PAUSE_FILE)
            except OSError:
                pass

    def is_paused(self) -> bool:
        return self._paused

    def is_playing(self) -> bool:
        if self._use_mpv:
            return self._proc is not None and self._proc.poll() is None
        elif PYGAME_AVAILABLE and self._init_pygame:
            return pygame.mixer.music.get_busy() or self._paused
        return False

    # ── internals ──────────────────────────────────────────────────────────
    def _kill_stale_mpv(self):
        try:
            pid = int(open(MPV_PID_FILE).read().strip())
        except (OSError, ValueError):
            return
        try:
            os.kill(pid, signal.SIGCONT)
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        for _pf in (MPV_PID_FILE, PAUSE_FILE):
            try:
                os.unlink(_pf)
            except OSError:
                pass

    def _play_mpv(self, path, on_done):
        self._paused = False
        self._proc = subprocess.Popen(
            ["mpv", "--no-terminal", "--really-quiet", path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            with open(MPV_PID_FILE, "w") as f:
                f.write(str(self._proc.pid))
        except OSError:
            pass

        def _wait():
            self._proc.wait()
            self._cleanup()
            if on_done:
                on_done()
        threading.Thread(target=_wait, daemon=True).start()

    def _play_pygame(self, path, on_done):
        self._paused = False
        pygame.mixer.music.load(path)
        pygame.mixer.music.play()

        def _wait():
            while pygame.mixer.music.get_busy() or self._paused:
                time.sleep(0.1)
            self._cleanup()
            if on_done:
                on_done()
        threading.Thread(target=_wait, daemon=True).start()

    def _cleanup(self):
        if self._tmpfile and os.path.exists(self._tmpfile):
            try:
                os.unlink(self._tmpfile)
            except OSError:
                pass
        for _pf in (MPV_PID_FILE, PAUSE_FILE):
            try:
                os.unlink(_pf)
            except OSError:
                pass
        self._tmpfile = None
        self._proc = None


def _guess_suffix(data: bytes) -> str:
    if data[:3] == b"ID3" or data[:2] == b"\xff\xfb":
        return ".mp3"
    if data[:4] == b"RIFF":
        return ".wav"
    if data[:4] == b"OggS":
        return ".ogg"
    return ".mp3"


# ══════════════════════════════════════════════════════════════════════════════
# Text sanitising (strip box-drawing / block / geometric unicode)
# ══════════════════════════════════════════════════════════════════════════════
_TTS_UNSAFE_RANGES = [
    (0x2500, 0x257F),  # Box Drawing: ─ ━ │ ┃ ┌ ┐ └ ┘ ├ ┤ ┬ ┴ ┼
    (0x2580, 0x259F),  # Block Elements: ▀ ▄ █ ▌ ▐ ░ ▒ ▓
    (0x25A0, 0x25FF),  # Geometric Shapes: ■ ▲ ● ◆ ○ ▶
    (0x2190, 0x21FF),  # Arrows: ← → ↑ ↓ ⇒ ⇐
    (0x2700, 0x27BF),  # Dingbats: ✓ ✗ ✂ ✈
    (0x1F300, 0x1FAFF),  # Emoji / pictographs
]


def sanitize_text_for_tts(text: str) -> str:
    """Strip characters known to crash TTS backends (box-drawing dividers,
    emoji, arrows, etc.), collapsing each stripped run to a single space."""
    def is_unsafe(ch: str) -> bool:
        cp = ord(ch)
        return any(lo <= cp <= hi for lo, hi in _TTS_UNSAFE_RANGES)

    out = []
    prev_unsafe = False
    for ch in text:
        if is_unsafe(ch):
            if not prev_unsafe:
                out.append(" ")
            prev_unsafe = True
        else:
            out.append(ch)
            prev_unsafe = False
    return re.sub(r"[ \t]+", " ", "".join(out)).strip()


def split_sentences(text: str, max_chars: int = 220) -> list[str]:
    """Split text into TTS-friendly chunks at sentence boundaries."""
    text = re.sub(r"\n\s*\n", "\n", text.strip())
    text = re.sub(r"[ \t]+", " ", text)

    raw = re.split(r'(?<=[.!?])\s+(?=[A-Z"\'\u2018\u201c])', text)

    merged: list[str] = []
    buf = ""
    for part in raw:
        part = part.strip()
        if not part:
            continue
        if buf and len(buf) < 40:
            buf = buf + " " + part
        else:
            if buf:
                merged.append(buf)
            buf = part
    if buf:
        merged.append(buf)

    result: list[str] = []
    for chunk in merged:
        if len(chunk) <= max_chars:
            result.append(chunk)
            continue
        parts = re.split(r"(?<=[,;])\s+", chunk)
        sub = ""
        for p in parts:
            if sub and len(sub) + 1 + len(p) > max_chars:
                result.append(sub.strip())
                sub = p
            else:
                sub = (sub + " " + p).strip() if sub else p
        if sub:
            result.append(sub.strip())

    return [s for s in result if s.strip()]


# ══════════════════════════════════════════════════════════════════════════════
# Native TTS fetch
# ══════════════════════════════════════════════════════════════════════════════
def endpoint_url(server, model=None):
    path = "/v1/audio/speech" if model else "/v1/tts"
    return server.rstrip("/") + path


def fetch_tts_native(text: str, server: str, voice: str | None = None, model=None) -> bytes:
    url = endpoint_url(server, model)
    payload = {"model": model, "input": text} if model else {"text": text}
    if voice:
        payload["voice"] = voice
    resp = requests.post(url, json=payload, timeout=300 if model else 60)
    if not resp.ok:
        detail = resp.text.strip()[:2000] or resp.reason
        raise RuntimeError(
            f"HTTP {resp.status_code} from {url} "
            f"(model={model or 'legacy'}, voice={voice or 'server default'}): {detail}"
        )
    return resp.content


# ══════════════════════════════════════════════════════════════════════════════
# Chunked pipeline: fetch sentence N+1 while sentence N plays
# ══════════════════════════════════════════════════════════════════════════════
class ChunkedPlayer:
    _SENTINEL = object()

    def __init__(self, player, fetch_fn, sentences, on_first_chunk=None,
                 on_all_done=None, on_error=None):
        self._player = player
        self._fetch = fetch_fn
        self._sentences = sentences
        self._on_first = on_first_chunk
        self._on_done = on_all_done
        self._on_error = on_error
        self._queue: _queue.Queue = _queue.Queue(maxsize=2)
        self._stopped = threading.Event()

    def start(self):
        threading.Thread(target=self._producer, daemon=True).start()
        threading.Thread(target=self._consumer, daemon=True).start()

    def stop(self):
        self._stopped.set()
        self._player.stop()
        while True:
            try:
                self._queue.get_nowait()
            except _queue.Empty:
                break

    def _producer(self):
        for sentence in self._sentences:
            if self._stopped.is_set():
                break
            try:
                audio = self._fetch(sentence)
                self._queue.put(audio)
            except Exception as exc:
                self._queue.put(exc)
                break
        self._queue.put(self._SENTINEL)

    def _consumer(self):
        first = True
        while not self._stopped.is_set():
            try:
                item = self._queue.get(timeout=0.2)
            except _queue.Empty:
                continue

            if item is self._SENTINEL:
                if self._on_done and not self._stopped.is_set():
                    self._on_done()
                break

            if isinstance(item, Exception):
                if self._on_error:
                    self._on_error(str(item))
                break

            if first and self._on_first:
                self._on_first(len(item) / 1024)
                first = False

            done_evt = threading.Event()
            self._player.play(item, on_done=done_evt.set)
            while not done_evt.wait(timeout=0.1):
                if self._stopped.is_set():
                    return


# ══════════════════════════════════════════════════════════════════════════════
# PID / mpv-pid helpers
# ══════════════════════════════════════════════════════════════════════════════
def write_pid():
    try:
        with open(PID_FILE, "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass


def read_pid() -> int | None:
    try:
        return int(open(PID_FILE).read().strip())
    except (OSError, ValueError):
        return None


def read_paused_mpv_pid() -> int | None:
    try:
        return int(open(PAUSE_FILE).read().strip())
    except (OSError, ValueError):
        return None


def read_mpv_pid() -> int | None:
    try:
        pid = int(open(MPV_PID_FILE).read().strip())
        os.kill(pid, 0)   # verify alive
        return pid
    except (OSError, ValueError):
        return None


def stop_existing_instance():
    """Fully terminate any previously running tts_reader instance before a
    new one starts speaking.

    Killing only the old mpv process is NOT enough: the old process's
    ChunkedPlayer just notices its current chunk's mpv died, treats that as
    "chunk finished", and moves on to play the *next* already-fetched chunk
    — so you get two overlapping streams. This kills the old parent process
    itself (so its threads die with it) as well as its mpv child (which
    would otherwise be orphaned and keep playing, especially if it was
    paused via SIGSTOP when the new instance started).
    """
    killed_anything = False

    parent_pid = read_pid()
    if parent_pid:
        try:
            os.kill(parent_pid, signal.SIGTERM)
            killed_anything = True
        except ProcessLookupError:
            pass

    mpv_pid = read_mpv_pid() or read_paused_mpv_pid()
    if mpv_pid:
        try:
            os.kill(mpv_pid, signal.SIGCONT)   # un-pause first if frozen
            os.kill(mpv_pid, signal.SIGTERM)
            killed_anything = True
        except ProcessLookupError:
            pass

    # Give the old process a brief moment to actually exit so its threads
    # don't race the new instance for the PID/MPV files.
    if parent_pid:
        for _ in range(20):          # up to 1s
            try:
                os.kill(parent_pid, 0)
                time.sleep(0.05)
            except ProcessLookupError:
                break

    for _f in (PID_FILE, PAUSE_FILE, MPV_PID_FILE):
        try:
            os.unlink(_f)
        except OSError:
            pass

    return killed_anything


# ══════════════════════════════════════════════════════════════════════════════
# copyq input (X11 + Wayland compatible)
# ══════════════════════════════════════════════════════════════════════════════
def _copyq_stage(text: str) -> str:
    """Write text into the copyq 'tts' tab (for history/audit), read it back."""
    subprocess.run(["copyq", "tab", COPYQ_TAB, "add", text],
                    capture_output=True, timeout=3)
    result = subprocess.run(["copyq", "tab", COPYQ_TAB, "read", "0"],
                             capture_output=True, text=True, timeout=3)
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout
    return text


def get_copyq_selection_text() -> str:
    try:
        for subcmd in ("selection", "clipboard"):
            result = subprocess.run(["copyq", subcmd],
                                     capture_output=True, text=True, timeout=3)
            if result.returncode == 0 and result.stdout.strip():
                return _copyq_stage(result.stdout)
        raise RuntimeError("Both copyq selection and clipboard are empty.")
    except FileNotFoundError:
        raise RuntimeError("copyq not found — install it: sudo pacman -S copyq")


def get_copyq_clipboard_text() -> str:
    try:
        result = subprocess.run(["copyq", "clipboard"],
                                 capture_output=True, text=True, timeout=3)
        if result.returncode != 0:
            raise RuntimeError(f"copyq clipboard failed: {result.stderr.strip()}")
        return _copyq_stage(result.stdout)
    except FileNotFoundError:
        raise RuntimeError("copyq not found — install it: sudo pacman -S copyq")


# ══════════════════════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════════════════════
def do_pause():
    mpv_pid = read_paused_mpv_pid()
    if mpv_pid:
        try:
            os.kill(mpv_pid, signal.SIGCONT)
            try:
                os.unlink(PAUSE_FILE)
            except OSError:
                pass
            print("Resumed.")
        except ProcessLookupError:
            print("Process no longer running.")
            for _f in (PAUSE_FILE, MPV_PID_FILE):
                try:
                    os.unlink(_f)
                except OSError:
                    pass
        return

    mpv_pid = read_mpv_pid()
    if not mpv_pid:
        print("No active mpv playback found.", file=sys.stderr)
        sys.exit(1)
    try:
        os.kill(mpv_pid, signal.SIGSTOP)
    except ProcessLookupError:
        print("mpv process no longer running.", file=sys.stderr)
        try:
            os.unlink(MPV_PID_FILE)
        except OSError:
            pass
        sys.exit(1)
    with open(PAUSE_FILE, "w") as f:
        f.write(str(mpv_pid))
    print(f"Paused (mpv pid {mpv_pid}).")


def do_stop():
    if stop_existing_instance():
        print("Stopped.")
    else:
        print("No active TTS playback found.", file=sys.stderr)
        sys.exit(1)


def do_speak(text: str, server: str, voice: str, wait: bool, model=None):
    text = sanitize_text_for_tts(text)
    if not text:
        print("Nothing left to speak after removing unsupported characters.",
              file=sys.stderr)
        sys.exit(1)

    # Stop any previous instance (running OR paused) before we start a new
    # one — otherwise both streams end up playing at once.
    stop_existing_instance()

    sentences = split_sentences(text)
    n = len(sentences)
    print(f"Split into {n} chunk{'s' if n != 1 else ''} — synthesising with "
          f"voice {voice}…")

    player = AudioPlayer()
    write_pid()

    all_done = threading.Event()
    error_msg: list[str] = []

    def on_error(msg):
        error_msg.append(msg)
        all_done.set()

    def fetch(sentence):
        return fetch_tts_native(sentence, server, voice=voice, model=model)

    chunked = ChunkedPlayer(
        player, fetch, sentences,
        on_first_chunk=lambda kb: print(f"First chunk ready ({kb:.1f} KB) — playing…"),
        on_all_done=all_done.set,
        on_error=on_error,
    )
    chunked.start()

    try:
        all_done.wait()
    except KeyboardInterrupt:
        chunked.stop()
        print("\nInterrupted.")
        sys.exit(0)

    if error_msg:
        msg = error_msg[0]
        if "Connection" in msg or "refused" in msg:
            print(f"Connection refused — is TTS server running at {server}?",
                  file=sys.stderr)
        else:
            print(f"Error: {msg}", file=sys.stderr)
        sys.exit(1)

    if wait:
        print("Done.")


# ══════════════════════════════════════════════════════════════════════════════
# GUI — voice selector + text box, same pause/stop/start mechanics as the CLI
# ══════════════════════════════════════════════════════════════════════════════
def gui_main(settings):
    import tkinter as tk
    from tkinter import ttk, scrolledtext

    BG, BG2, BG3 = "#0f0f11", "#18181c", "#222228"
    ACCENT, ACCENT2 = "#7c6cfc", "#a599ff"
    FG, FG_DIM = "#e8e6f0", "#6b6880"
    GREEN, RED, AMBER = "#4ade80", "#f87171", "#fbbf24"
    FONT_MONO = ("Monospace", 10)

    class TTSReaderGUI(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title("TTS Reader")
            self.geometry("1050x540")
            self._settings = settings
            self._switching = False
            self.configure(bg=BG)

            self._player = AudioPlayer()
            self._chunked: ChunkedPlayer | None = None
            self._status_after_id = None
            self._placeholder_shown = True

            # The GUI is itself "an instance": stopping any previous
            # headless/GUI instance before we take over avoids the same
            # double-playback bug as two CLI invocations.
            stop_existing_instance()
            write_pid()

            self._build_ui()
            self.protocol("WM_DELETE_WINDOW", self._on_close)
            self._poll_state()

        def _build_ui(self):
            self.grid_columnconfigure(0, weight=1)
            self.grid_rowconfigure(2, weight=1)

            header = tk.Frame(self, bg=BG2, pady=12, padx=16)
            header.grid(row=0, column=0, sticky="ew")
            tk.Label(header, text="⬡  TTS READER", font=("Monospace", 13, "bold"),
                     fg=ACCENT2, bg=BG2).pack(side="left")
            self._indicator = tk.Label(header, text="●", font=("Monospace", 14),
                                        fg=FG_DIM, bg=BG2)
            self._indicator.pack(side="right")

            settings = tk.Frame(self, bg=BG3, padx=16, pady=10)
            settings.grid(row=1, column=0, sticky="ew")

            tk.Label(settings, text="Engine:", fg=FG_DIM, bg=BG3, font=FONT_MONO).grid(row=0, column=0, padx=5, pady=5)
            self._engine_var = tk.StringVar(value=ENGINE_LABELS[self._settings["engine"]])
            engine_box = ttk.Combobox(settings, textvariable=self._engine_var, state="readonly",
                                      values=list(LABEL_ENGINES), width=46)
            engine_box.grid(row=0, column=1, padx=5, pady=5, sticky="w")
            engine_box.bind("<<ComboboxSelected>>", self._on_engine_changed)
            tk.Label(settings, text="Host:", fg=FG_DIM, bg=BG3, font=FONT_MONO).grid(row=0, column=2, padx=5)
            self._host_var = tk.StringVar(value=self._settings["host"])
            tk.Entry(settings, textvariable=self._host_var, width=23, bg=BG2, fg=FG,
                     insertbackground=ACCENT2, relief="flat", font=FONT_MONO).grid(row=0, column=3, padx=5, sticky="ew")
            tk.Label(settings, text="Port:", fg=FG_DIM, bg=BG3, font=FONT_MONO).grid(row=0, column=4, padx=5)
            self._port_var = tk.StringVar(value=self._settings["port"])
            tk.Entry(settings, textvariable=self._port_var, width=7, bg=BG2, fg=FG,
                     insertbackground=ACCENT2, relief="flat", font=FONT_MONO).grid(row=0, column=5, padx=5)
            tk.Label(settings, text="Voice (editable):", fg=FG_DIM, bg=BG3, font=FONT_MONO).grid(row=1, column=0, columnspan=2, padx=5, pady=5, sticky="w")
            self._voice_var = tk.StringVar(value=self._settings["voice"])
            self._voice_box = ttk.Combobox(settings, textvariable=self._voice_var,
                              width=20, state="normal", values=ENGINE_PRESETS[LABEL_ENGINES[self._engine_var.get()]]["voices"])
            self._voice_box.grid(row=1, column=2, columnspan=2, padx=5, pady=5, sticky="w")
            tk.Button(settings, text="SAVE SETTINGS", command=self._save_gui_settings,
                      bg=ACCENT, fg="#fff", relief="flat", padx=10).grid(row=1, column=4, columnspan=2, padx=5, sticky="e")
            settings.grid_columnconfigure(3, weight=1)
            for var in (self._host_var, self._port_var, self._voice_var):
                var.trace_add("write", self._on_settings_edited)

            style = ttk.Style()
            style.theme_use("clam")
            style.configure("TCombobox", fieldbackground=BG2, background=BG3,
                             foreground=FG, arrowcolor=ACCENT2, bordercolor=BG3)

            text_frame = tk.Frame(self, bg=BG, padx=16, pady=12)
            text_frame.grid(row=2, column=0, sticky="nsew")
            text_frame.grid_columnconfigure(0, weight=1)
            text_frame.grid_rowconfigure(0, weight=1)

            self._text = scrolledtext.ScrolledText(
                text_frame, wrap=tk.WORD, bg=BG2, fg=FG,
                insertbackground=ACCENT2, selectbackground=ACCENT,
                selectforeground="#fff", relief="flat",
                font=("Serif", 11), padx=14, pady=10, spacing3=4,
            )
            self._text.grid(row=0, column=0, sticky="nsew")
            self._text.insert("end", "Type or paste text here, then press Speak.")
            self._text.bind("<FocusIn>", self._clear_placeholder)

            btn_bar = tk.Frame(self, bg=BG, padx=16, pady=12)
            btn_bar.grid(row=3, column=0, sticky="ew")
            btn_cfg = dict(font=("Monospace", 10, "bold"), relief="flat",
                            cursor="hand2", padx=14, pady=8)

            self._speak_btn = tk.Button(btn_bar, text="▶  SPEAK", bg=ACCENT,
                                         fg="#fff", activebackground=ACCENT2,
                                         command=self._on_speak, **btn_cfg)
            self._speak_btn.pack(side="left", padx=(0, 8))

            self._pause_btn = tk.Button(btn_bar, text="⏸  PAUSE", bg=BG3,
                                         fg=FG_DIM, activebackground=BG2,
                                         state="disabled", command=self._on_pause,
                                         **btn_cfg)
            self._pause_btn.pack(side="left", padx=(0, 8))

            self._stop_btn = tk.Button(btn_bar, text="■  STOP", bg=BG3,                                        fg=FG_DIM, activebackground=BG2,
                                        state="disabled", command=self._on_stop,
                                        **btn_cfg)
            self._stop_btn.pack(side="left", padx=(0, 24))

            tk.Button(btn_bar, text="📋  LOAD SELECTION", bg=BG3, fg=FG,
                      activebackground=BG2, command=self._on_load_selection,
                      **btn_cfg).pack(side="left")

            tk.Button(btn_bar, text="⌫  CLEAR", bg=BG3, fg=FG_DIM,
                      activebackground=BG2, command=self._on_clear,
                      **btn_cfg).pack(side="right")

            status_bar = tk.Frame(self, bg=BG2, padx=16, pady=6)
            status_bar.grid(row=4, column=0, sticky="ew")
            self._status_var = tk.StringVar(value="Ready.")
            self._status_lbl = tk.Label(status_bar, textvariable=self._status_var,
                                         fg=FG_DIM, bg=BG2, font=FONT_MONO, anchor="w")
            self._status_lbl.pack(side="left")
            backend = "mpv" if self._player._use_mpv else (
                "pygame" if PYGAME_AVAILABLE else "none!")
            tk.Label(status_bar, text=f"backend: {backend}", fg=FG_DIM, bg=BG2,
                     font=FONT_MONO).pack(side="right")

        def _on_settings_edited(self, *_):
            if not self._switching:
                self._settings["host"] = self._host_var.get()
                self._settings["port"] = self._port_var.get()
                self._settings["voice"] = self._voice_var.get()
                self._settings["profiles"][LABEL_ENGINES[self._engine_var.get()]] = {
                    "port": self._port_var.get(), "voice": self._voice_var.get()}
                self._schedule_save()

        def _schedule_save(self):
            if getattr(self, "_save_after", None):
                self.after_cancel(self._save_after)
            self._save_after = self.after(450, self._save_gui_settings)

        def _save_gui_settings(self):
            self._save_after = None
            try:
                save_settings(self._settings)
            except OSError as exc:
                self._set_status(f"Could not save settings: {exc}", RED)

        def _on_engine_changed(self, _event=None):
            name = LABEL_ENGINES[self._engine_var.get()]
            self._switching = True
            self._settings["engine"] = name
            profile = self._settings["profiles"][name]
            self._port_var.set(profile["port"])
            self._voice_var.set(profile["voice"])
            self._voice_box.configure(values=ENGINE_PRESETS[name]["voices"])
            self._settings["port"] = profile["port"]
            self._settings["voice"] = profile["voice"]
            self._switching = False
            self._schedule_save()

        # ── handlers ─────────────────────────────────────────────────────
        def _clear_placeholder(self, _=None):
            if self._placeholder_shown:
                self._text.delete("1.0", "end")
                self._placeholder_shown = False

        def _on_speak(self):
            if self._placeholder_shown:
                self._set_status("No text to speak.", AMBER)
                return
            text = self._text.get("1.0", "end").strip()
            if not text:
                self._set_status("No text to speak.", AMBER)
                return
            # Stop anything already running (in-process or a separate
            # headless instance) before starting fresh — same fix as CLI.
            if self._chunked:
                self._chunked.stop()
                self._chunked = None
            self._player.stop()
            write_pid()
            try:
                server = build_server(self._host_var.get(), self._port_var.get())
            except ValueError as exc:
                self._set_status(str(exc), RED)
                return
            voice = self._voice_var.get().strip()
            self._save_gui_settings()
            threading.Thread(target=self._fetch_and_play, args=(text, server, voice, ENGINE_PRESETS[self._settings["engine"]].get("model")),
                              daemon=True).start()

        def _on_pause(self):
            if self._player.is_paused():
                self._player.resume()
                self._pause_btn.config(text="⏸  PAUSE")
                self._set_status("Playing…", GREEN)
            else:
                self._player.pause()
                self._pause_btn.config(text="▶  RESUME")
                self._set_status("Paused.", AMBER)

        def _on_stop(self):
            if self._chunked:
                self._chunked.stop()
                self._chunked = None
            self._player.stop()
            self._set_state_idle()
            self._set_status("Stopped.")

        def _on_load_selection(self):
            try:
                text = get_copyq_selection_text().strip()
            except RuntimeError as e:
                self._set_status(str(e), RED)
                return
            if not text:
                self._set_status("Selection is empty.", AMBER)
                return
            self._clear_placeholder()
            self._text.delete("1.0", "end")
            self._text.insert("end", text)
            self._set_status(f"Loaded {len(text)} chars from selection.")

        def _on_clear(self):
            self._on_stop()
            self._text.delete("1.0", "end")
            self._placeholder_shown = False
            self._set_status("Cleared.")

        def _on_close(self):
            if self._chunked:
                self._chunked.stop()
            self._player.stop()
            self._save_gui_settings()
            try:
                os.unlink(PID_FILE)
            except OSError:
                pass
            self.destroy()

        # ── synthesis ────────────────────────────────────────────────────
        def _fetch_and_play(self, text: str, server: str, voice: str, model=None):
            self.after(0, self._set_state_loading)

            text = sanitize_text_for_tts(text)
            if not text:
                self.after(0, lambda: self._set_status(
                    "Nothing left to speak after removing unsupported characters.",
                    AMBER))
                self.after(0, self._set_state_idle)
                return

            sentences = split_sentences(text)
            if not sentences:
                self.after(0, lambda: self._set_status("Nothing to speak.", AMBER))
                self.after(0, self._set_state_idle)
                return

            n = len(sentences)
            self.after(0, lambda: self._set_status(
                f"Synthesising… ({n} chunk{'s' if n != 1 else ''}, voice {voice})"))

            def fetch(sentence):
                return fetch_tts_native(sentence, server, voice=voice, model=model)

            def on_first(size_kb):
                self.after(0, lambda: self._set_state_playing(size_kb, n))

            def on_done():
                self.after(0, self._on_playback_done)

            def on_error(msg):
                if "Connection" in msg or "refused" in msg:
                    self.after(0, lambda: self._set_status(
                        f"Connection refused — is TTS server running at {server}?",
                        RED))
                else:
                    self.after(0, lambda: self._set_status(f"Error: {msg}", RED))
                self.after(0, self._set_state_idle)

            self._chunked = ChunkedPlayer(
                self._player, fetch, sentences,
                on_first_chunk=on_first, on_all_done=on_done, on_error=on_error,
            )
            self._chunked.start()

        # ── state helpers ────────────────────────────────────────────────
        def _set_state_loading(self):
            self._speak_btn.config(state="disabled", fg=FG_DIM)
            self._pause_btn.config(state="disabled")
            self._stop_btn.config(state="disabled")
            self._indicator.config(fg=AMBER)

        def _set_state_playing(self, size_kb, total_chunks=1):
            self._speak_btn.config(state="normal", fg="#fff")
            self._pause_btn.config(state="normal", fg=FG, text="⏸  PAUSE", bg=BG3)
            self._stop_btn.config(state="normal", fg=FG, bg=BG3)
            self._indicator.config(fg=GREEN)
            chunk_info = f" · {total_chunks} chunks" if total_chunks > 1 else ""
            self._set_status(f"Playing  ({size_kb:.1f} KB first chunk{chunk_info})",
                              GREEN)

        def _set_state_idle(self):
            self._speak_btn.config(state="normal", fg="#fff")
            self._pause_btn.config(state="disabled", fg=FG_DIM, text="⏸  PAUSE")
            self._stop_btn.config(state="disabled", fg=FG_DIM)
            self._indicator.config(fg=FG_DIM)

        def _on_playback_done(self):
            self._set_state_idle()
            self._set_status("Done.")

        def _set_status(self, msg: str, color: str = FG_DIM):
            self._status_var.set(msg)
            self._status_lbl.config(fg=color)
            if self._status_after_id:
                self.after_cancel(self._status_after_id)
            self._status_after_id = self.after(4000, lambda: self._set_status("Ready."))

        def _poll_state(self):
            if self._player.is_playing():
                self._indicator.config(fg=AMBER if self._player.is_paused() else GREEN)
            elif self._pause_btn.cget("state") == "disabled":
                self._indicator.config(fg=FG_DIM)
            self.after(400, self._poll_state)

    TTSReaderGUI().mainloop()


def main():
    parser = argparse.ArgumentParser(
        prog="tts_reader",
        description="TTS Reader — configurable local TTS endpoint and saved defaults.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
examples:
  python3 tts_reader.py                        # copyq primary selection → speak (default)
  python3 tts_reader.py --text "Hello world"   # speak given text
  python3 tts_reader.py --voice M2             # voice M2 (default: F1)
  python3 tts_reader.py --pause                # pause / resume running instance
  python3 tts_reader.py --stop                 # stop running instance
  python3 tts_reader.py --gui                  # open Tk window (voice + text box)
        """,
    )
    parser.add_argument("--gui", action="store_true",
                        help="Launch the Tk window instead of the headless CLI action")
    parser.add_argument("--copyq-selection", dest="copyq_selection", action="store_true",
                        help="Read primary selection via copyq (default action)")
    parser.add_argument("--copyq-clipboard", dest="copyq_clipboard", action="store_true",
                        help="Read clipboard via copyq")
    parser.add_argument("--text", metavar="TEXT", help="Speak TEXT directly")
    parser.add_argument("--pause", action="store_true",
                        help="Pause (or resume) the currently playing audio")
    parser.add_argument("--stop", action="store_true",
                        help="Stop the currently playing audio")
    parser.add_argument("--engine", choices=list(ENGINE_PRESETS) + [m["model"] for m in ENGINE_PRESETS.values() if "model" in m], help="Engine preset (uses its saved voice/port)")
    parser.add_argument("--server", "--url", metavar="URL", help="Override full TTS server URL (including optional port)")
    parser.add_argument("--host", metavar="HOST", help="Override saved server hostname")
    parser.add_argument("--port", type=int, metavar="PORT", help="Override saved server port")
    parser.add_argument("--voice", metavar="VOICE", help="Override saved voice (any voice name)")
    parser.add_argument("--wait", action="store_true",
                        help="Print 'Done.' once playback finishes (script still "
                             "blocks until done either way)")
    args = parser.parse_args()

    settings = load_settings()
    engine = args.engine or settings["engine"]
    engine = next((name for name, info in ENGINE_PRESETS.items() if info.get("model") == engine), engine)
    model = ENGINE_PRESETS[engine].get("model")
    profile = settings["profiles"][engine]
    host = args.host if args.host is not None else settings["host"]
    port = args.port if args.port is not None else (profile["port"] if args.engine else settings["port"])
    voice = args.voice if args.voice is not None else (profile["voice"] if args.engine else settings["voice"])
    try:
        if args.server:
            raw = args.server.strip().rstrip("/")
            parsed = urlsplit(raw if "://" in raw else "http://" + raw)
            host = f"{parsed.scheme}://{parsed.hostname}"
            port = args.port or parsed.port or port
            server = build_server(host, port)
        else:
            server = build_server(host, port)
    except (ValueError, TypeError) as exc:
        parser.error(str(exc))

    if args.gui:
        gui_settings = settings.copy()
        gui_settings["profiles"] = {k: v.copy() for k, v in settings["profiles"].items()}
        gui_settings.update(engine=engine, host=host, port=str(port), voice=voice)
        gui_settings["profiles"][engine] = {"port": str(port), "voice": voice}
        gui_main(gui_settings)
        return
    if args.pause:
        do_pause()
        return
    if args.stop:
        do_stop()
        return

    if args.text:
        text = args.text
        print(f"[text] {len(text)} chars → {endpoint_url(server, model)}")
    elif args.copyq_clipboard:
        try:
            text = get_copyq_clipboard_text().strip()
        except RuntimeError as e:
            print(f"copyq clipboard error: {e}", file=sys.stderr)
            sys.exit(1)
        if not text:
            print("copyq clipboard is empty.", file=sys.stderr)
            sys.exit(1)
        print(f"[copyq-clipboard] {len(text)} chars → {endpoint_url(server, model)}")
    else:
        # Default action (also triggered by explicit --copyq-selection):
        # read the primary selection via copyq.
        try:
            text = get_copyq_selection_text().strip()
        except RuntimeError as e:
            print(f"copyq selection error: {e}", file=sys.stderr)
            sys.exit(1)
        if not text:
            print("copyq selection is empty.", file=sys.stderr)
            sys.exit(1)
        print(f"[copyq-selection] {len(text)} chars → {endpoint_url(server, model)}")

    do_speak(text, server, voice, args.wait, model=model)


if __name__ == "__main__":
    main()