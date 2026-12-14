# JARVIS

A local assistant for Omarchy (Arch Linux + Hyprland). Everything runs offline on the laptop:

- **Brain:** Ollama
- **Ears:** faster-whisper
- **Voice:** Piper

## What it can do

| Ask it to… | How |
|---|---|
| Tell the time or the battery level | `get_status` |
| Open an app ("open chromium") | `hyprctl dispatch exec` |
| Set the volume or brightness | `wpctl`, `brightnessctl` |
| Switch workspace ("go to workspace 3") | `hyprctl` |
| Anything else in the terminal | `run_command`, **only after you type `y`** |

**Safety:**
- JARVIS shows every shell command and runs it only if you type `y`.
- It refuses `sudo`, `su`, `doas`, `pkexec` and `run0` outright. For those it tells you the command to run yourself.

## 1. The brain

```
sudo pacman -S ollama
sudo systemctl enable --now ollama
ollama pull qwen3.8
```

Any model with the **tools** tag on ollama.com works:

```
JARVIS_MODEL=gpt-oss:20b python jarvis.py
```

## 2. Get the code

```
cd ~/Projects
gh repo clone TomaByteCode/jarvis JARVIS
```

## 3. Talk to it by typing

```
cd ~/Projects/JARVIS
python jarvis.py
```

This needs only Python and Ollama: no pip and no extra packages. Type `q` to quit.

## 4. Voice

Omarchy's Python is too new for some voice packages, so the voice setup uses Python 3.12 through `uv`:

```
sudo pacman -S uv
cd ~/Projects/JARVIS
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python faster-whisper piper-tts
.venv/bin/python -m piper.download_voices en_GB-alan-medium
.venv/bin/python jarvis.py --voice
```

- In voice mode you press **Enter**, speak, and press **Enter** again.
- Use `--speak` instead of `--voice` to type your questions but hear the answers.
- The voice is `en_GB-alan-medium`, a British male voice. It must be downloaded into this folder.

**If it says "Didn't catch that":**
- The mic may be muted. Check the F4 key light, or run `wpctl set-mute @DEFAULT_AUDIO_SOURCE@ 0`.
- To test the mic: run `pw-record test.wav`, talk, press Ctrl+C, then run `pw-play test.wav`.

## 5. A shortcut key (optional)

Add this line to `~/.config/hypr/bindings.conf`:

```
bind = SUPER CTRL, J, exec, $terminal -e ~/Projects/JARVIS/.venv/bin/python ~/Projects/JARVIS/jarvis.py --voice
```

If that key is already taken, pick another. **Super+K** shows which keys are in use.

## Settings

| Variable | Default | What it does |
|---|---|---|
| `JARVIS_MODEL` | `qwen3.8` | Ollama model |
| `JARVIS_WHISPER` | `small` | Whisper model size; `base` is faster, `medium` is more accurate |
| `JARVIS_LANG` | detect | Speech language, e.g. `en` or `cs` |
| `JARVIS_VOICE` | `en_GB-alan-medium.onnx` next to `jarvis.py` | Path to the Piper voice file |
| `JARVIS_OLLAMA_URL` | `http://127.0.0.1:11434` | Address of Ollama |

## Roadmap

- [x] Typing mode with tools and a safety check on commands
- [x] Push-to-talk voice mode
- [ ] "Hey Jarvis" wake word (openWakeWord has a ready-made `hey_jarvis` model)
- [ ] Phone remote over Tailscale
- [ ] Let it see the screen: `grim` screenshots plus a vision model
- [ ] Run the model on the GPU (Vulkan), for faster answers
