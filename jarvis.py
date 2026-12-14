#!/usr/bin/env python3
"""JARVIS: a local assistant for Omarchy (Arch Linux + Hyprland).

Brain: Ollama. Ears: faster-whisper. Voice: Piper. Everything runs offline.

  python jarvis.py            # type to JARVIS (needs only Python + Ollama)
  python jarvis.py --speak    # type, and JARVIS speaks the replies
  python jarvis.py --voice    # push-to-talk: Enter to start, Enter to stop
"""
from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
OLLAMA_URL = os.environ.get("JARVIS_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("JARVIS_MODEL", "qwen3.8")
WHISPER_SIZE = os.environ.get("JARVIS_WHISPER", "small")
WHISPER_LANG = os.environ.get("JARVIS_LANG") or None  # None = detect the language
VOICE_PATH = Path(os.environ.get("JARVIS_VOICE", str(HERE / "en_GB-alan-medium.onnx")))
MAX_TOOL_ROUNDS = 5
MAX_HISTORY = 20

SYSTEM_PROMPT = """You are JARVIS, an assistant running locally on the user's ThinkPad \
with Omarchy (Arch Linux + Hyprland). Your replies may be spoken aloud, so keep them short: \
one to three plain sentences, no markdown, no lists. Address the user as "sir" now and then.
Use the tools to act on the computer. Prefer the specific tools (get_status, open_app, \
set_volume, set_brightness, switch_workspace) over run_command. Use run_command only for \
things the other tools can't do; the user has to approve every command. Never use sudo or \
any other admin command: if a task needs one, tell the user the command to run themselves. \
Don't make up results. If a tool fails, say so."""

# Ollama talks to localhost directly, never through an HTTP proxy.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

Ask = Callable[[str], str]


# ---------------------------------------------------------------- tools

def _tool(name: str, description: str, props: dict[str, Any] | None = None) -> dict[str, Any]:
    props = props or {}
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": props, "required": list(props)},
        },
    }


TOOLS = [
    _tool("get_status", "Current date, time and battery level."),
    _tool("open_app", "Open an installed app by its command name, e.g. firefox, chromium, nautilus.",
          {"name": {"type": "string", "description": "The app's command name"}}),
    _tool("set_volume", "Set the speaker volume.",
          {"percent": {"type": "integer", "description": "0 to 100"}}),
    _tool("set_brightness", "Set the screen brightness.",
          {"percent": {"type": "integer", "description": "1 to 100"}}),
    _tool("switch_workspace", "Switch to a Hyprland workspace.",
          {"number": {"type": "integer", "description": "1 to 10"}}),
    _tool("run_command", "Run a shell command and get its output. The user must approve it first.",
          {"command": {"type": "string", "description": "The bash command"}}),
]

ADMIN = re.compile(r"(^|[\s;&|(`$])(sudo|su|doas|pkexec|run0)(\s|$)")
APP_NAME = re.compile(r"^[A-Za-z0-9._+-]+$")


def _sh(args: list[str], timeout: int = 15) -> str:
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return f"error: {args[0]} is not installed"
    except subprocess.TimeoutExpired:
        return "error: timed out"
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        return f"error (exit {r.returncode}): {out[:500]}"
    return out or "done"


def _int(value: Any, lo: int, hi: int) -> int:
    m = re.search(r"-?\d+", str(value))
    if not m:
        raise ValueError(f"'{value}' is not a number")
    return max(lo, min(hi, int(m.group())))


def get_status() -> str:
    parts = [datetime.datetime.now().strftime("It is %A %d %B %Y, %H:%M.")]
    for bat in sorted(glob.glob("/sys/class/power_supply/BAT*")):
        try:
            cap = Path(bat, "capacity").read_text().strip()
            state = Path(bat, "status").read_text().strip().lower()
            parts.append(f"Battery {cap}% ({state}).")
        except OSError:
            pass
    return " ".join(parts)


def open_app(name: str) -> str:
    name = str(name).strip()
    for candidate in (name, name.lower()):
        if APP_NAME.match(candidate) and shutil.which(candidate):
            if shutil.which("hyprctl"):
                return _sh(["hyprctl", "dispatch", "exec", candidate])
            subprocess.Popen([candidate], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return "opened"
    return f"error: no app called '{name}' is installed"


def run_command(command: str, ask: Ask) -> str:
    command = str(command).strip()
    if not command:
        return "error: empty command"
    if ADMIN.search(command):
        return "refused: admin commands are not allowed. Tell the user to run it themselves."
    print(f"\n  JARVIS wants to run:  {command}")
    if ask("  Allow? [y/N] ").strip().lower() not in ("y", "yes"):
        return "the user declined to run this command"
    try:
        r = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=60, check=False)
    except subprocess.TimeoutExpired:
        return "error: the command timed out after 60 seconds"
    out = (r.stdout + r.stderr).strip()
    return f"exit code {r.returncode}\n{out[-2000:]}"


def run_tool(name: str, args: dict[str, Any], ask: Ask) -> str:
    try:
        if name == "get_status":
            return get_status()
        if name == "open_app":
            return open_app(args.get("name", ""))
        if name == "set_volume":
            return _sh(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{_int(args.get('percent'), 0, 100)}%"])
        if name == "set_brightness":
            return _sh(["brightnessctl", "set", f"{_int(args.get('percent'), 1, 100)}%"])
        if name == "switch_workspace":
            return _sh(["hyprctl", "dispatch", "workspace", str(_int(args.get("number"), 1, 10))])
        if name == "run_command":
            return run_command(args.get("command", ""), ask)
        return f"error: unknown tool '{name}'"
    except Exception as e:  # a broken tool call must never crash JARVIS
        return f"error: {e}"


# ---------------------------------------------------------------- brain

def _post(body: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with _opener.open(req, timeout=600) as r:
        data: dict[str, Any] = json.load(r)
    return data


def ollama_chat(messages: list[dict[str, Any]], model: str) -> dict[str, Any]:
    # think=False makes thinking models answer straight away (much faster for voice).
    body: dict[str, Any] = {"model": model, "messages": messages, "tools": TOOLS,
                            "stream": False, "think": False, "keep_alive": "30m"}
    for _ in range(2):
        try:
            return _post(body)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            if "think" in body and "think" in detail.lower():
                body.pop("think")  # model has no thinking switch: retry without it
                continue
            if "does not support tools" in detail:
                raise RuntimeError(f"'{model}' can't use tools. Pick a model with the 'tools' tag on ollama.com.") from None
            if "not found" in detail:
                raise RuntimeError(f"'{model}' isn't downloaded yet. Run: ollama pull {model}") from None
            raise RuntimeError(f"Ollama error {e.code}: {detail}") from None
    raise RuntimeError("Ollama didn't answer")


def _clean(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL).strip()


def _trim(history: list[dict[str, Any]]) -> None:
    # Drop whole old turns so the history always starts with a user message.
    while len(history) > MAX_HISTORY:
        history.pop(0)
        while history and history[0]["role"] != "user":
            history.pop(0)


def ask_jarvis(history: list[dict[str, Any]], text: str, model: str, ask: Ask) -> str:
    _trim(history)
    history.append({"role": "user", "content": text})
    for _ in range(MAX_TOOL_ROUNDS):
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, *history]
        msg = ollama_chat(messages, model).get("message", {})
        calls = msg.get("tool_calls") or []
        entry: dict[str, Any] = {"role": "assistant", "content": msg.get("content", "")}
        if calls:
            entry["tool_calls"] = calls
        history.append(entry)
        if not calls:
            return _clean(msg.get("content", "")) or "Done, sir."
        for call in calls:
            fn = call.get("function", {})
            name, args = fn.get("name", ""), fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            result = run_tool(name, args if isinstance(args, dict) else {}, ask)
            print(f"  [{name}] {result[:200]}")
            history.append({"role": "tool", "tool_name": name, "content": result})
    return "Sorry sir, that took too many steps."


# ---------------------------------------------------------------- ears and voice

class Ears:
    """Push-to-talk speech-to-text with faster-whisper."""

    def __init__(self, size: str, lang: str | None) -> None:
        if not shutil.which("pw-record"):
            raise SystemExit("pw-record not found. It comes with PipeWire: sudo pacman -S pipewire")
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise SystemExit("faster-whisper isn't installed. Run JARVIS with ~/jarvis/.venv/bin/python "
                             "(README step 3).") from None
        print(f"Loading Whisper '{size}' (first time downloads it)...")
        self.model = WhisperModel(size, device="cpu", compute_type="int8")
        self.lang = lang

    def listen(self) -> str | None:
        if input("\n[Enter] to talk, q to quit: ").strip().lower() in ("q", "quit"):
            return None
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.wav")
            rec = subprocess.Popen(["pw-record", "--rate", "16000", "--channels", "1",
                                    "--format", "s16", path])
            try:
                input("  Listening... [Enter] to stop ")
            finally:
                rec.send_signal(signal.SIGINT)
                try:
                    rec.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    rec.kill()
            if not os.path.exists(path) or os.path.getsize(path) < 2000:
                return ""
            segments, _ = self.model.transcribe(path, language=self.lang, beam_size=1, vad_filter=True)
            return " ".join(s.text.strip() for s in segments).strip()


class Voice:
    """Text-to-speech with Piper, played through PipeWire."""

    def __init__(self, path: Path) -> None:
        self.voice: Any = None
        if not path.exists():
            print(f"(No voice file at {path}, so replies are text only. See README step 3.)")
            return
        if not shutil.which("pw-play"):
            print("(pw-play not found, so replies are text only.)")
            return
        try:
            from piper import PiperVoice
        except ImportError:
            print("(piper-tts isn't installed, so replies are text only. See README step 3.)")
            return
        self.voice = PiperVoice.load(str(path))

    def say(self, text: str) -> None:
        if not self.voice or not text:
            return
        text = re.sub(r"[*_#`>\[\]]", "", text)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = os.path.join(tmp, "out.wav")
                with wave.open(out, "wb") as wf:
                    if hasattr(self.voice, "synthesize_wav"):  # piper-tts 1.3+
                        self.voice.synthesize_wav(text, wf)
                    else:  # older piper-tts
                        self.voice.synthesize(text, wf)
                subprocess.run(["pw-play", out], check=False)
        except Exception as e:
            print(f"(Speech failed: {e})")


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description="JARVIS, a local assistant for Omarchy")
    ap.add_argument("--voice", action="store_true", help="push-to-talk, with spoken replies")
    ap.add_argument("--speak", action="store_true", help="type, but speak the replies")
    ap.add_argument("--model", default=MODEL, help=f"Ollama model (default {MODEL})")
    opts = ap.parse_args()

    ears = Ears(WHISPER_SIZE, WHISPER_LANG) if opts.voice else None
    voice = Voice(VOICE_PATH) if (opts.voice or opts.speak) else None
    history: list[dict[str, Any]] = []
    print(f"JARVIS online ({opts.model}). Type q to quit.")

    while True:
        try:
            text = ears.listen() if ears else input("\nYou: ")
        except (EOFError, KeyboardInterrupt):
            break
        if text is None or text.strip().lower() in ("q", "quit", "exit"):
            break
        if not text.strip():
            if ears:
                print("  (Didn't catch that.)")
            continue
        if ears:
            print(f"You: {text}")
        try:
            reply = ask_jarvis(history, text, opts.model, input)
        except urllib.error.URLError:
            print("Can't reach Ollama. Start it with: sudo systemctl start ollama")
            continue
        except RuntimeError as e:
            print(e)
            continue
        except (EOFError, KeyboardInterrupt):
            break
        print(f"JARVIS: {reply}")
        if voice:
            voice.say(reply)
    print("\nJARVIS offline.")


if __name__ == "__main__":
    main()
