#!/usr/bin/env python3
"""Marin: a restricted, multi-platform local assistant.

Brain: Ollama. Ears: faster-whisper (optional). Voice: Piper (optional).
Runs offline across Linux, macOS, Windows, and Android (Termux).

  python marin.py                 # type to Marin (stdlib + Ollama only)
  python marin.py --speak         # type, and Marin speaks replies
  python marin.py --voice         # push-to-talk: Enter to start, Enter to stop
  python marin.py --allow-commands  # opt in to user-approved shell commands
"""
from __future__ import annotations

import argparse
import datetime
import glob
import http.client
import json
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
OLLAMA_URL = os.environ.get("MARIN_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("MARIN_MODEL", "qwen3.8")
WHISPER_SIZE = os.environ.get("MARIN_WHISPER", "small")
WHISPER_LANG = os.environ.get("MARIN_LANG") or None  # None = detect the language
VOICE_PATH = Path(os.environ.get("MARIN_VOICE", str(HERE / "en_GB-alan-medium.onnx")))
MAX_TOOL_ROUNDS = 5
MAX_HISTORY = 20

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

DEFAULT_ALLOWED_APPS = frozenset({
    # Browsers
    "firefox", "chromium", "google-chrome", "google chrome", "chrome",
    "brave", "brave-browser", "safari", "microsoft-edge", "microsoft edge",
    "msedge", "vivaldi", "zen-browser", "zen browser",
    # Files, notes, office, utilities
    "nautilus", "dolphin", "thunar", "nemo", "pcmanfm", "finder", "explorer",
    "obsidian", "libreoffice", "notes", "notepad", "gedit", "kate", "mousepad",
    "calculator", "gnome-calculator", "calc", "kcalc", "calendar",
    "gnome-calendar", "preview", "textedit", "photos", "settings",
    # Media and messaging
    "spotify", "vlc", "mpv", "music", "discord", "signal", "signal-desktop",
    "telegram", "telegram-desktop", "slack", "thunderbird",
    # Code editors (non-shell)
    "code", "vscodium", "zed", "sublime_text", "subl",
})

BLOCKED_EXECUTABLES = frozenset({
    # Shells and scripting runtimes
    "sh", "bash", "zsh", "fish", "dash", "ash", "csh", "tcsh", "ksh",
    "cmd", "powershell", "pwsh", "wscript", "cscript", "mshta",
    "python", "python3", "perl", "ruby", "node", "deno", "bun", "osascript",
    # Network / transfer tools
    "curl", "wget", "nc", "ncat", "netcat", "socat", "ssh", "scp", "rsync",
    "ftp", "sftp", "telnet",
    # Admin / system / destructive tools
    "sudo", "su", "doas", "pkexec", "run0", "runas", "env", "exec",
    "rm", "rmdir", "del", "erase", "dd", "mkfs", "fdisk", "parted", "diskpart",
    "format", "bcdedit", "chmod", "chown", "chattr", "takeown", "icacls",
    "passwd", "chpasswd", "useradd", "usermod", "userdel", "groupmod", "visudo",
    "systemctl", "service", "launchctl", "shutdown", "reboot", "poweroff",
    "halt", "reg", "regedit", "netsh", "sc", "schtasks", "crontab",
})

BLOCKED_COMMAND_NAMES = BLOCKED_EXECUTABLES - {
    "curl", "wget", "ssh", "scp", "rsync", "python", "python3", "node",
    "deno", "bun", "perl", "ruby", "sh", "bash", "zsh", "fish", "dash",
    "ash", "csh", "tcsh", "ksh", "cmd", "powershell", "pwsh", "rmdir",
    "del", "erase", "rm", "env",
}

SHELL_NAMES = frozenset({"sh", "bash", "zsh", "dash", "ash", "ksh", "csh", "tcsh", "fish", "cmd", "powershell", "pwsh"})
SHELL_WRAPPERS = frozenset({"env", "command", "exec", "builtin", "nohup", "nice", "time", "xargs"})
PIPE_TO_SHELL_RE = re.compile(
    r"\b(?:curl|wget|fetch|iwr|irm|invoke-webrequest|invoke-restmethod)\b[^|\n]*\|\s*"
    r"(?:[^\s;|&]*[/\\])?(?:sh|bash|zsh|fish|dash|ash|ksh|pwsh|powershell|iex)\b",
    re.IGNORECASE,
)
DANGEROUS_RM_RE = re.compile(
    r"(?:^|[;&|(`$\n])\s*(?:[^\s;|&]*[/\\])?rm\s+(?:-[A-Za-z]*[rR][A-Za-z]*\s+)+(?:/\*?|~(?:/\*?)?|\$HOME(?:/\*?)?)(?:\s|$|[;&|)])",
    re.IGNORECASE,
)
SHELL_SPLIT_RE = re.compile(r"(?:&&|\|\||[;\n|&()`]|\$\()")
APP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ +-]{0,63}$")

# Ollama talks to localhost directly, never through an HTTP proxy.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

Ask = Callable[[str], str]


# ---------------------------------------------------------------- platform

def _is_android() -> bool:
    return "ANDROID_ROOT" in os.environ or "TERMUX_VERSION" in os.environ


def detect_os() -> str:
    if _is_android():
        return "Android (Termux)"
    if sys.platform == "win32":
        return "Windows"
    if sys.platform == "darwin":
        return "macOS"
    if sys.platform.startswith("linux"):
        return "Linux"
    return platform.system() or "Unknown OS"


def _has_hyprland() -> bool:
    return (
        sys.platform.startswith("linux")
        and bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))
        and bool(shutil.which("hyprctl"))
    )


def _normalize_app_key(name: str) -> str:
    key = name.strip().lower()
    for suffix in (".exe", ".app"):
        if key.endswith(suffix):
            key = key[: -len(suffix)]
    return key.strip()


def _allowed_apps() -> frozenset[str]:
    raw = os.environ.get("MARIN_ALLOWED_APPS", "").strip()
    if not raw:
        return DEFAULT_ALLOWED_APPS
    extra = {_normalize_app_key(item) for item in raw.split(",") if item.strip()}
    return frozenset(item for item in extra if item and item not in BLOCKED_EXECUTABLES)


def validate_ollama_url(url: str, allow_remote: bool = False) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid Ollama URL '{url}'. Expected http:// or https:// URL.")
    host = parsed.hostname.lower()
    if not allow_remote and host not in LOCAL_HOSTS:
        raise ValueError(
            f"Refusing non-local Ollama URL '{url}' in restricted mode. "
            "Use localhost/127.0.0.1 or pass --allow-remote-ollama explicitly."
        )
    return url.rstrip("/")


def build_system_prompt(allow_commands: bool = False, has_workspaces: bool = False) -> str:
    os_name = detect_os()
    tool_names = ["get_status", "open_app", "set_volume", "set_brightness"]
    if has_workspaces:
        tool_names.append("switch_workspace")
    tools_desc = ", ".join(tool_names)
    if allow_commands:
        command_rules = (
            f"Prefer the specific tools ({tools_desc}) over run_command. "
            "Use run_command only when no specific tool can do the task; "
            "the user must approve every command. Never use admin or destructive commands: "
            "if a task needs one, tell the user the command to run themselves."
        )
    else:
        command_rules = (
            f"You are running in restricted mode with only these safe tools: {tools_desc}. "
            "Shell command execution is disabled. If the user asks for something outside these tools, "
            "explain politely that restricted mode does not allow it."
        )
    return (
        f"You are Marin, a local assistant running on the user's {os_name} device. "
        "Your replies may be spoken aloud, so keep them short: "
        "one to three plain sentences, no markdown, no lists. "
        f"Use the tools to act on the device. {command_rules} "
        "Don't make up results. If a tool fails or is unsupported on this device, say so."
    )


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


def build_tools(allow_commands: bool = False, has_workspaces: bool | None = None) -> list[dict[str, Any]]:
    if has_workspaces is None:
        has_workspaces = _has_hyprland()
    tools = [
        _tool("get_status", "Current date, time, OS name, and battery level when available."),
        _tool("open_app", "Open an allowed installed app by name, e.g. firefox, chromium, nautilus, spotify.",
              {"name": {"type": "string", "description": "The app's name"}}),
        _tool("set_volume", "Set the speaker volume.",
              {"percent": {"type": "integer", "description": "0 to 100"}}),
        _tool("set_brightness", "Set the screen brightness.",
              {"percent": {"type": "integer", "description": "1 to 100"}}),
    ]
    if has_workspaces:
        tools.append(
            _tool("switch_workspace", "Switch to a Hyprland workspace.",
                  {"number": {"type": "integer", "description": "1 to 10"}})
        )
    if allow_commands:
        tools.append(
            _tool("run_command", "Run a non-admin shell command and get its output. The user must approve it first.",
                  {"command": {"type": "string", "description": "The shell command"}})
        )
    return tools


def _sh(args: list[str], timeout: int = 15) -> str:
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return f"error: {args[0]} is not installed"
    except subprocess.TimeoutExpired:
        return "error: timed out"
    except OSError as e:
        return f"error: {e}"
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        return f"error (exit {r.returncode}): {out[:500]}"
    return out or "done"


def _int(value: Any, lo: int, hi: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"'{value}' is not a number")
    m = re.search(r"-?\d+(?:\.\d+)?", str(value))
    if not m:
        raise ValueError(f"'{value}' is not a number")
    num = int(round(float(m.group())))
    return max(lo, min(hi, num))


def _token_basename(token: str) -> str:
    cleaned = token.strip().strip("\"'`")
    cleaned = cleaned.replace("\\", "/")
    cleaned = cleaned.rsplit("/", 1)[-1]
    return _normalize_app_key(cleaned)


def is_blocked_command(command: str, _depth: int = 0) -> bool:
    """Return True if a command invokes admin/system tools or destructive patterns."""
    if _depth > 3:
        return True
    if PIPE_TO_SHELL_RE.search(command) or DANGEROUS_RM_RE.search(command):
        return True
    for segment in SHELL_SPLIT_RE.split(command):
        segment = segment.strip()
        if not segment:
            continue
        try:
            tokens = shlex.split(segment, posix=True)
        except ValueError:
            tokens = segment.split()
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            # Skip leading environment assignments like FOO=bar cmd
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
                idx += 1
                continue
            name = _token_basename(tok)
            if name in BLOCKED_COMMAND_NAMES:
                return True
            if name in SHELL_WRAPPERS:
                idx += 1
                while idx < len(tokens) and tokens[idx].startswith("-"):
                    idx += 1
                continue
            if name in SHELL_NAMES:
                for flag_i in range(idx + 1, len(tokens) - 1):
                    if tokens[flag_i].lower() in ("-c", "/c", "-command", "-enc", "-encodedcommand"):
                        if tokens[flag_i].lower() in ("-enc", "-encodedcommand"):
                            return True
                        if is_blocked_command(" ".join(tokens[flag_i + 1:]), _depth=_depth + 1):
                            return True
            break
    return False


def get_status() -> str:
    os_name = detect_os()
    now_str = datetime.datetime.now().strftime("It is %A %d %B %Y, %H:%M")
    parts = [f"{now_str} on {os_name}."]

    if _is_android() and shutil.which("termux-battery-status"):
        raw = _sh(["termux-battery-status"], timeout=5)
        if not raw.startswith("error"):
            try:
                info = json.loads(raw)
                pct = info.get("percentage")
                status = str(info.get("status", "")).lower()
                if pct is not None:
                    parts.append(f"Battery {pct}% ({status}).")
            except (json.JSONDecodeError, TypeError):
                pass
    elif sys.platform == "darwin" and shutil.which("pmset"):
        out = _sh(["pmset", "-g", "batt"], timeout=5)
        m = re.search(r"(\d+)%;\s*([^;]+);", out)
        if m:
            parts.append(f"Battery {m.group(1)}% ({m.group(2).strip().lower()}).")
    elif sys.platform == "win32":
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if ps:
            out = _sh(
                [ps, "-NoProfile", "-Command",
                 "Get-CimInstance Win32_Battery | Select-Object -ExpandProperty EstimatedChargeRemaining"],
                timeout=8,
            )
            if not out.startswith("error") and re.fullmatch(r"\d+", out.strip()):
                parts.append(f"Battery {out.strip()}%.")
    else:
        for bat in sorted(glob.glob("/sys/class/power_supply/BAT*")):
            try:
                cap = Path(bat, "capacity").read_text(encoding="utf-8").strip()
                state = Path(bat, "status").read_text(encoding="utf-8").strip().lower()
                parts.append(f"Battery {cap}% ({state}).")
            except OSError:
                pass
    return " ".join(parts)


def open_app(name: str) -> str:
    raw = str(name).strip()
    if not raw or ".." in raw or "/" in raw or "\\" in raw or not APP_NAME_RE.match(raw):
        return f"error: invalid app name '{raw}'"

    allowed = _allowed_apps()
    candidates = [raw]
    lower = raw.lower()
    if lower != raw:
        candidates.append(lower)

    for candidate in candidates:
        key = _normalize_app_key(candidate)
        if key in BLOCKED_EXECUTABLES:
            return f"refused: '{raw}' is not allowed in restricted mode"
        if key not in allowed:
            return f"refused: '{raw}' is not in the allowed apps list"

    if sys.platform == "darwin" and shutil.which("open"):
        for candidate in (raw, raw.title()):
            res = _sh(["open", "-a", candidate], timeout=10)
            if not res.startswith("error"):
                return f"opened {candidate}"
        return f"error: no app called '{raw}' could be opened"

    for candidate in candidates:
        exe = shutil.which(candidate)
        if not exe:
            continue
        if _has_hyprland():
            res = _sh(["hyprctl", "dispatch", "exec", "--", candidate], timeout=10)
            if not res.startswith("error"):
                return res
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            subprocess.Popen([exe], **kwargs)
            return "opened"
        except OSError as e:
            return f"error: {e}"
    return f"error: no allowed app called '{raw}' is installed"


def set_volume(percent: Any) -> str:
    pct = _int(percent, 0, 100)
    if sys.platform == "darwin" and shutil.which("osascript"):
        return _sh(["osascript", "-e", f"set volume output volume {pct}"])
    if sys.platform == "win32":
        if shutil.which("nircmd"):
            return _sh(["nircmd", "setsysvolume", str(round(pct * 655.35))])
        return "error: setting volume on Windows requires nircmd to be installed"
    if _is_android() and shutil.which("termux-volume"):
        return _sh(["termux-volume", "music", str(round(pct * 15 / 100))])
    if shutil.which("wpctl"):
        return _sh(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct}%"])
    if shutil.which("pactl"):
        return _sh(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"])
    if shutil.which("amixer"):
        return _sh(["amixer", "-q", "sset", "Master", f"{pct}%"])
    return "error: no supported volume tool found on this device"


def set_brightness(percent: Any) -> str:
    pct = _int(percent, 1, 100)
    if sys.platform == "darwin":
        if shutil.which("brightness"):
            return _sh(["brightness", f"{pct / 100:.2f}"])
        return "error: setting brightness on macOS requires the 'brightness' CLI"
    if sys.platform == "win32":
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if ps:
            cmd = (
                "(Get-WmiObject -Namespace root/WMI -Class "
                f"WmiMonitorBrightnessMethods).WmiSetBrightness(1, {pct})"
            )
            return _sh([ps, "-NoProfile", "-Command", cmd])
        return "error: PowerShell not found"
    if _is_android() and shutil.which("termux-brightness"):
        return _sh(["termux-brightness", str(round(pct * 255 / 100))])
    if shutil.which("brightnessctl"):
        return _sh(["brightnessctl", "set", f"{pct}%"])
    return "error: no supported brightness tool found on this device"


def switch_workspace(number: Any) -> str:
    num = _int(number, 1, 10)
    if not _has_hyprland():
        return "error: workspace switching is only available on Hyprland"
    return _sh(["hyprctl", "dispatch", "workspace", str(num)])


def run_command(command: str, ask: Ask, allow_commands: bool = False) -> str:
    if not allow_commands:
        return "refused: shell commands are disabled in restricted mode."
    command = str(command).strip()
    if not command:
        return "error: empty command"
    if is_blocked_command(command):
        return "refused: admin or destructive commands are not allowed. Tell the user to run it themselves."
    print(f"\n  Marin wants to run:  {command}")
    if ask("  Allow? [y/N] ").strip().lower() not in ("y", "yes"):
        return "the user declined to run this command"
    shell_cmd = ["cmd", "/c", command] if sys.platform == "win32" else ["bash", "-c", command]
    try:
        r = subprocess.run(shell_cmd, capture_output=True, text=True, timeout=60, check=False)
    except FileNotFoundError:
        return f"error: {shell_cmd[0]} is not installed"
    except subprocess.TimeoutExpired:
        return "error: the command timed out after 60 seconds"
    out = (r.stdout + r.stderr).strip()
    return f"exit code {r.returncode}\n{out[-2000:]}"


def run_tool(name: str, args: dict[str, Any], ask: Ask, allow_commands: bool = False) -> str:
    try:
        if name == "get_status":
            return get_status()
        if name == "open_app":
            return open_app(args.get("name", ""))
        if name == "set_volume":
            return set_volume(args.get("percent"))
        if name == "set_brightness":
            return set_brightness(args.get("percent"))
        if name == "switch_workspace":
            return switch_workspace(args.get("number"))
        if name == "run_command":
            return run_command(args.get("command", ""), ask, allow_commands=allow_commands)
        return f"error: unknown tool '{name}'"
    except Exception as e:  # a broken tool call must never crash Marin
        return f"error: {e}"


# ---------------------------------------------------------------- brain

def _post(body: dict[str, Any], ollama_url: str = OLLAMA_URL) -> dict[str, Any]:
    req = urllib.request.Request(
        f"{ollama_url}/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with _opener.open(req, timeout=600) as r:
        data: Any = json.load(r)
    if not isinstance(data, dict):
        raise RuntimeError("Ollama returned an unexpected response.")
    return data


def ollama_chat(
    messages: list[dict[str, Any]],
    model: str,
    tools: list[dict[str, Any]] | None = None,
    ollama_url: str = OLLAMA_URL,
) -> dict[str, Any]:
    # think=False makes thinking models answer straight away (much faster for voice).
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "tools": tools if tools is not None else build_tools(),
        "stream": False,
        "think": False,
        "keep_alive": "30m",
    }
    for _ in range(2):
        try:
            return _post(body, ollama_url=ollama_url)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            detail_lower = detail.lower()
            if "think" in body and "think" in detail_lower:
                body.pop("think")  # model has no thinking switch: retry without it
                continue
            if "does not support tools" in detail_lower:
                raise RuntimeError(
                    f"'{model}' can't use tools. Pick a model with the 'tools' tag on ollama.com."
                ) from None
            if "not found" in detail_lower:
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


def ask_marin(
    history: list[dict[str, Any]],
    text: str,
    model: str,
    ask: Ask,
    allow_commands: bool = False,
    ollama_url: str = OLLAMA_URL,
) -> str:
    _trim(history)
    start = len(history)
    has_workspaces = _has_hyprland()
    tools = build_tools(allow_commands=allow_commands, has_workspaces=has_workspaces)
    system_prompt = build_system_prompt(allow_commands=allow_commands, has_workspaces=has_workspaces)
    history.append({"role": "user", "content": text})
    try:
        for _ in range(MAX_TOOL_ROUNDS):
            messages = [{"role": "system", "content": system_prompt}, *history]
            resp = ollama_chat(messages, model, tools=tools, ollama_url=ollama_url)
            msg = resp.get("message") or {}
            calls = msg.get("tool_calls") or []
            content = msg.get("content") or ""
            entry: dict[str, Any] = {"role": "assistant", "content": content}
            if calls:
                entry["tool_calls"] = calls
            history.append(entry)
            if not calls:
                return _clean(content) or "Done."
            for call in calls:
                fn = (call or {}).get("function") or {}
                name = fn.get("name") or ""
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                result = run_tool(
                    name,
                    args if isinstance(args, dict) else {},
                    ask,
                    allow_commands=allow_commands,
                )
                print(f"  [{name}] {result[:200]}")
                history.append({"role": "tool", "tool_name": name, "content": result})
    except BaseException:
        # Roll back the incomplete turn so future requests stay valid.
        del history[start:]
        raise
    return "Sorry, that took too many steps."


# ---------------------------------------------------------------- ears and voice

def _recorder_command(out_path: str) -> list[str] | None:
    if sys.platform == "win32":
        if shutil.which("ffmpeg"):
            return [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "dshow", "-i", "audio=default",
                "-ar", "16000", "-ac", "1", out_path,
            ]
        return None
    if sys.platform == "darwin":
        if shutil.which("rec"):
            return ["rec", "-q", "-r", "16000", "-c", "1", "-b", "16", out_path]
        if shutil.which("ffmpeg"):
            return [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "avfoundation", "-i", ":0",
                "-ar", "16000", "-ac", "1", out_path,
            ]
        return None
    if shutil.which("pw-record"):
        return ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", out_path]
    if shutil.which("arecord"):
        return ["arecord", "-q", "-r", "16000", "-c", "1", "-f", "S16_LE", out_path]
    if shutil.which("rec"):
        return ["rec", "-q", "-r", "16000", "-c", "1", "-b", "16", out_path]
    if shutil.which("ffmpeg"):
        return [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "pulse", "-i", "default",
            "-ar", "16000", "-ac", "1", out_path,
        ]
    return None


def _stop_process(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            proc.terminate()
        else:
            proc.send_signal(signal.SIGINT)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _play_wav(path: str) -> None:
    if sys.platform == "win32":
        import winsound  # stdlib on Windows

        winsound.PlaySound(path, winsound.SND_FILENAME)
        return
    if sys.platform == "darwin" and shutil.which("afplay"):
        subprocess.run(["afplay", path], check=False)
        return
    for cmd in (
        ["pw-play", path],
        ["paplay", path],
        ["aplay", "-q", path],
        ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", path],
    ):
        if shutil.which(cmd[0]):
            subprocess.run(cmd, check=False)
            return
    raise RuntimeError("No audio player found on this device.")


def _has_audio_player() -> bool:
    if sys.platform == "win32":
        return True
    if sys.platform == "darwin" and shutil.which("afplay"):
        return True
    return any(shutil.which(bin_name) for bin_name in ("pw-play", "paplay", "aplay", "ffplay"))


class Ears:
    """Push-to-talk speech-to-text with faster-whisper."""

    def __init__(self, size: str, lang: str | None) -> None:
        if _recorder_command("test.wav") is None:
            raise SystemExit(
                "No microphone recorder found. Install PipeWire (pw-record), ALSA (arecord), "
                "SoX (rec), or ffmpeg (see README step 4)."
            )
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            raise SystemExit(
                "faster-whisper isn't installed. Run Marin with the voice virtualenv Python "
                "(README step 4)."
            ) from None
        print(f"Loading Whisper '{size}' (first time downloads it)...")
        self.model = WhisperModel(size, device="cpu", compute_type="int8")
        self.lang = lang

    def listen(self) -> str | None:
        if input("\n[Enter] to talk, q to quit: ").strip().lower() in ("q", "quit"):
            return None
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.wav")
            cmd = _recorder_command(path)
            if not cmd:
                return ""
            rec = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                input("  Listening... [Enter] to stop ")
            finally:
                _stop_process(rec)
            if not os.path.exists(path) or os.path.getsize(path) < 2000:
                return ""
            segments, _ = self.model.transcribe(path, language=self.lang, beam_size=1, vad_filter=True)
            return " ".join(s.text.strip() for s in segments).strip()


class Voice:
    """Text-to-speech with Piper, played through the OS audio backend."""

    def __init__(self, path: Path) -> None:
        self.voice: Any = None
        if not path.exists():
            print(f"(No voice file at {path}, so replies are text only. See README step 4.)")
            return
        if not _has_audio_player():
            print("(No audio player found, so replies are text only.)")
            return
        try:
            from piper import PiperVoice
        except ImportError:
            print("(piper-tts isn't installed, so replies are text only. See README step 4.)")
            return
        self.voice = PiperVoice.load(str(path))

    def say(self, text: str) -> None:
        if not self.voice or not text:
            return
        cleaned = re.sub(r"[*_#`>\[\]]", "", text).strip()
        if not cleaned:
            return
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = os.path.join(tmp, "out.wav")
                with wave.open(out, "wb") as wf:
                    if hasattr(self.voice, "synthesize_wav"):  # piper-tts 1.3+
                        self.voice.synthesize_wav(cleaned, wf)
                    else:  # older piper-tts
                        self.voice.synthesize(cleaned, wf)
                _play_wav(out)
        except Exception as e:
            print(f"(Speech failed: {e})")


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description="Marin, a restricted multi-platform local assistant")
    ap.add_argument("--voice", action="store_true", help="push-to-talk, with spoken replies")
    ap.add_argument("--speak", action="store_true", help="type, but speak the replies")
    ap.add_argument("--model", default=MODEL, help=f"Ollama model (default {MODEL})")
    ap.add_argument(
        "--allow-commands",
        action="store_true",
        help="opt in to user-approved non-admin shell commands (disabled by default)",
    )
    ap.add_argument(
        "--allow-remote-ollama",
        action="store_true",
        help="allow MARIN_OLLAMA_URL to point to a non-localhost host",
    )
    opts = ap.parse_args()

    try:
        ollama_url = validate_ollama_url(OLLAMA_URL, allow_remote=opts.allow_remote_ollama)
    except ValueError as e:
        raise SystemExit(str(e)) from None

    ears = Ears(WHISPER_SIZE, WHISPER_LANG) if opts.voice else None
    voice = Voice(VOICE_PATH) if (opts.voice or opts.speak) else None
    history: list[dict[str, Any]] = []
    mode = "commands enabled (approval required)" if opts.allow_commands else "restricted mode"
    print(f"Marin online ({opts.model}, {detect_os()}, {mode}). Type q to quit.")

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
            reply = ask_marin(
                history,
                text,
                opts.model,
                input,
                allow_commands=opts.allow_commands,
                ollama_url=ollama_url,
            )
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError):
            print(f"Can't reach Ollama at {ollama_url}. Make sure Ollama is running.")
            continue
        except json.JSONDecodeError:
            print("Ollama returned invalid JSON.")
            continue
        except RuntimeError as e:
            print(e)
            continue
        except (EOFError, KeyboardInterrupt):
            break
        print(f"Marin: {reply}")
        if voice:
            voice.say(reply)
    print("\nMarin offline.")


if __name__ == "__main__":
    main()
