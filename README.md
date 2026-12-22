# Marin

A restricted, multi-platform local voice and text assistant. Everything runs offline on your device:

- **Brain:** Ollama (localhost only by default)
- **Ears:** faster-whisper (optional)
- **Voice:** Piper (optional)

Works on **Linux**, **macOS**, **Windows**, and **Android (Termux)**. Text mode uses only the Python standard library and Ollama.

## What it can do

| Ask it to… | How |
|---|---|
| Tell the time, OS, or battery level | `get_status` (Linux `/sys`, macOS `pmset`, Windows PowerShell, Termux) |
| Open an allowed app ("open firefox") | `open_app` (allowlist checked; Hyprland `hyprctl`, macOS `open -a`, Windows/Linux direct launch) |
| Set the volume | `set_volume` (Linux `wpctl`/`pactl`/`amixer`, macOS `osascript`, Windows `nircmd`, Termux `termux-volume`) |
| Set the brightness | `set_brightness` (Linux `brightnessctl`, macOS `brightness`, Windows PowerShell, Termux `termux-brightness`) |
| Switch workspace (Hyprland only) | `switch_workspace` (`hyprctl`) |
| Shell commands *(disabled by default)* | `run_command` — only available if you explicitly pass `--allow-commands`, **and** confirm `y` |

## Restricted Mode (Default)

Marin runs in **restricted mode** by default:

- **No arbitrary shell execution.** `run_command` is disabled unless you explicitly pass `--allow-commands`.
- **App allowlist.** `open_app` only launches apps from a safe default list (or your custom `MARIN_ALLOWED_APPS` list) and always blocks shells, scripting runtimes, transfer tools, and admin utilities.
- **Local-only Ollama.** `MARIN_OLLAMA_URL` must point to `localhost`, `127.0.0.1`, or `::1` unless you explicitly pass `--allow-remote-ollama`.
- **No hidden network access.** Outbound proxy settings are ignored for local Ollama, and there is no telemetry or auto-updating.
- **Even with `--allow-commands`:** admin and destructive commands (`sudo`, `su`, `doas`, `pkexec`, `run0`, `runas`, `chmod`, `chown`, `passwd`, `systemctl`, `reg`, `shutdown`, `reboot`, pipe-to-shell, nested `-c` admin payloads, etc.) are refused, and every other command requires typing `y`.

## 1. The brain (Ollama)

Install Ollama from [ollama.com](https://ollama.com) (or via your package manager), start it, and pull a model that supports **tools**:

```bash
# Linux (Arch)
sudo pacman -S ollama
sudo systemctl enable --now ollama

# macOS (Homebrew)
brew install ollama && ollama serve

# Windows
winget install Ollama.Ollama

# Pull a tool-capable model
ollama pull qwen3.8
```

You can pick any tool-capable model:

```bash
MARIN_MODEL=qwen3:8b python marin.py
```

## 2. Get the code

```bash
gh repo clone TomaByteCode/jarvis Marin
cd Marin
```

## 3. Talk to it by typing

```bash
python3 marin.py
```

On Windows:

```powershell
python marin.py
```

This needs only Python 3 and Ollama—no `pip` or extra packages required. Type `q` to quit.

On **Android (Termux)**, install Python (`pkg install python`), optionally install `termux-api` for battery/volume/brightness, and run `python marin.py`.

## 4. Voice (optional)

Install `uv` (or use `python3 -m venv .venv`) and install the optional voice dependencies:

```bash
# Using uv (recommended, e.g. Python 3.12 on systems with a newer Python)
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python faster-whisper piper-tts
.venv/bin/python -m piper.download_voices en_GB-alan-medium
.venv/bin/python marin.py --voice
```

On Windows:

```powershell
.venv\Scripts\python.exe -m piper.download_voices en_GB-alan-medium
.venv\Scripts\python.exe marin.py --voice
```

- In `--voice` mode, press **Enter**, speak, and press **Enter** again.
- Use `--speak` instead of `--voice` to type your questions and hear spoken replies.
- Audio recording automatically picks the first available tool:
  - **Linux:** `pw-record`, `arecord`, `rec` (SoX), or `ffmpeg`
  - **macOS:** `rec` (SoX) or `ffmpeg`
  - **Windows:** `ffmpeg`
- Audio playback automatically picks:
  - **Linux:** `pw-play`, `paplay`, `aplay`, or `ffplay`
  - **macOS:** `afplay`
  - **Windows:** built-in `winsound` (no extra tool needed)

**If it says "Didn't catch that":**
- Check that your microphone isn't muted (on PipeWire Linux: `wpctl set-mute @DEFAULT_AUDIO_SOURCE@ 0`).
- Test recording separately before retrying `--voice`.

## 5. Shortcut key on Hyprland (optional)

Add to `~/.config/hypr/bindings.conf`:

```ini
bind = SUPER CTRL, J, exec, $terminal -e ~/Projects/Marin/.venv/bin/python ~/Projects/Marin/marin.py --voice
```

## CLI Flags

| Flag | What it does |
|---|---|
| `--voice` | Push-to-talk speech input with spoken replies |
| `--speak` | Text input with spoken replies |
| `--model NAME` | Override Ollama model (default `MARIN_MODEL` / `qwen3.8`) |
| `--allow-commands` | Opt in to user-approved non-admin shell commands (off by default) |
| `--allow-remote-ollama` | Allow `MARIN_OLLAMA_URL` to use a non-localhost host |

## Settings

| Variable | Default | What it does |
|---|---|---|
| `MARIN_MODEL` | `qwen3.8` | Ollama model |
| `MARIN_WHISPER` | `small` | Whisper model size (`base` is faster, `medium` is more accurate) |
| `MARIN_LANG` | detect | Speech language, e.g. `en` or `cs` |
| `MARIN_VOICE` | `en_GB-alan-medium.onnx` next to `marin.py` | Path to the Piper voice file |
| `MARIN_OLLAMA_URL` | `http://127.0.0.1:11434` | Local Ollama server address |
| `MARIN_ALLOWED_APPS` | built-in safe list | Comma-separated custom allowlist for `open_app` (blocked executables remain refused) |

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## Roadmap

- [x] Typing mode with safe built-in tools
- [x] Push-to-talk voice mode
- [x] Restricted mode by default (no arbitrary shell execution, app allowlist, localhost-only Ollama)
- [x] Multi-platform support (Linux, macOS, Windows, Android/Termux)
- [ ] "Hey Marin" wake word
- [ ] Optional remote access over Tailscale
- [ ] Optional vision model screen reading
- [ ] GPU acceleration (Vulkan/Metal/CUDA) for faster answers
