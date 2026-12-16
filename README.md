# opendive

**A local, voice-controlled computer-use agent for Windows.** You talk, it operates your PC.
Speech recognition, the model and the actions all run on your own machine. Nothing is sent to the cloud.

Inspired by cloud voice computer-use products, built to run entirely offline on a consumer GPU.

## Features

- **Hands-free voice**: the mic is always on, voice-activity detection ends each phrase when you pause, and
  faster-whisper `small.en` on the GPU transcribes it in about 0.15 s.
- **Reads the screen like a screen reader**: the Windows UI Automation tree gives the real buttons, fields,
  links and tabs of the window in front, with names, in one call (about 0.1 s), instead of guessing pixels.
- **Acts fast**: it knows exactly where each element is, so the pointer goes straight there (or acts silently through accessibility APIs if you prefer). `open` launches apps, files and URLs in one step.
- **Streams actions**: the model writes one JSON action per line, and each runs as soon as its line is complete.
- **Vision fallback**: if an app has no readable UI tree (games, canvases) it gets a screenshot and clicks by position.
- **See every action live**: the real mouse pointer glides to each target and clicks it, text is typed live, and targets, shortcuts and app launches are highlighted.
- **Live transcript overlay + tray icon**: see what it heard, each step and its answer; no console window needed.
- **Interrupt anytime**: say "stop", press Ctrl+Shift+X, or move the mouse into a screen corner.

## How it works

```
mic -> VAD -> faster-whisper (GPU) -> command
                                        |
      +---------------------------------+
      v
  read UI tree of the active window (UIA)  --(empty?)-->  screenshot
      |
      v
  local VLM (Holo3.1-4B via Ollama) streams JSON actions, one per line
      |
      v
  execute each action (invoke / type / key / open ...) -> re-read screen -> repeat until "done"
```

Default model: **Holo3.1-4B (Q4)**, a 4B vision-language model trained for computer use (Apache 2.0), about 3.7 GB, kept in VRAM.

## Requirements

- Windows 10 or 11
- Python 3.10 to 3.12
- [Ollama](https://ollama.com/download)
- NVIDIA GPU with 6 GB+ VRAM recommended (Whisper falls back to CPU without one)
- About 8 GB free disk space (CUDA libraries ~2.5 GB, model ~3.7 GB)
- A microphone for voice mode

## Setup (once)

```
git clone https://github.com/faizux/opendive.git
cd opendive
setup.bat
```

`setup.bat` creates a virtual environment, installs the packages and pulls the model with Ollama.

## Example speed

Measured on a laptop RTX 2000 Ada (8 GB):

| Step | Time |
|---|---|
| Read the UI tree | 0.1-0.2 s (0.5 s for a long web page) |
| Speech to text | 0.13-0.19 s |
| Time to first action | 0.4-0.9 s (2-4 s if the GPU is power-throttled) |
| "open notepad and type hello" | 4.6 s end to end |
| "open edge, go to wikipedia.org and search for Karachi" | 18-26 s |
| VRAM, model + Whisper | 4.5 GB |

## Use

- **`start.bat`**: voice mode, no console window. A small transcript card appears at the bottom of the
  screen and a round icon in the system tray. Wait for "opendive is listening", then just talk:
  - "open notepad and write a short poem about rain"
  - "go to youtube and search for lo-fi music"
  - "open my downloads folder"
  - "in chrome, open a new tab and go to github"
- The card shows what it heard ("You: ..."), the step it is doing, and its answer. It shrinks to a small
  pill when idle. Clicks go straight through it, it never takes focus, and it is hidden from screenshots,
  so it can't get in the agent's way.
- **Tray icon menu**: Mute/Unmute mic, Hide/Show transcript, Open log, **Quit opendive**.
- If you pause mid-sentence ("open a new tab and ... search for X"), the two parts are joined into one command.
- **`debug.bat`**: same as start.bat but with a console showing the full log (also saved to `opendive.log`).
- **`start.bat --text`**: type commands instead.
- **`start.bat --inspect`**: shows the element list the agent sees for the active window. Use this to check that an app is readable.

The log prints the timing of every round (how long it took to read the UI, when the first action came, total time), so you can see where the time goes.

## See what it's doing

opendive uses your **real mouse pointer**, so you can follow every step:

- The pointer **glides** to each button, link or field (about 180 ms) and **really clicks** there; a ripple marks the click.
- Short text is **typed live**, key by key, into the field (longer text is pasted).
- The target is briefly **outlined** with a label such as `Click · Search Wikipedia`; shortcuts show as keycaps
  (`Ctrl` + `L`); opening an app or URL shows a toast; a faint **scan** outlines the elements it just read.
- The transcript card lists the steps as they happen (✓ done, ● current).
- **Move the mouse yourself during a task and opendive stops**, so it never fights you. Moving it into a
  screen corner or pressing Ctrl+Shift+X also stops it.

Settings in `config.json` → `visual`: `real_mouse` (set `false` to act silently through UI Automation with a
drawn "agent cursor" instead), `cursor_ms`, `live_type_max`, `scan`, `hide_from_capture`.

- `python run.py --demo` shows the effects and glides the pointer over the window in front, without clicking anything.
- Add `--record` to make the overlay visible to screen recorders, e.g. for a demo video.
- `python run.py --overlay "open notepad and type hi"` runs one typed command with everything shown.

## Tuning (`config.json`)

- `llm.model`: switch models. Try `qwen3.5:9b` for harder tasks (slower, about 7 GB, so set `voice.whisper_device` to `cpu` to make it fit), or `ahmadwaqar/holo-3.1:4b` (Q8) for better accuracy.
- `llm.backend`: `"openai"` with `url` `http://localhost:1234` to use LM Studio or llama-server instead of Ollama.
- `voice.vad_silence_ms`: lower is snappier, but may cut you off mid-sentence. `vad_sensitivity`: raise it in a noisy room.
- `agent.max_elements`: fewer elements means a shorter prompt and a faster reply.
- `llm.no_think` (default `true`): Holo3.1/Qwen3.5 otherwise "think" ~70 tokens before every step, even with
  thinking off. Leave it on unless you switch to a model that needs to reason first.
- `agent.debug`: writes every round's full prompt and the model's reply to `last_run.log`.

## Speed tips

- Most of each step is the model generating ~10 tokens, so GPU clock speed matters most. On a laptop,
  plug in and use the maker's Performance mode. If `nvidia-smi` shows the GPU stuck at ~210 MHz while
  the agent runs, it is being power or thermal limited and every step takes 3 to 4 s instead of under 1 s.

## Safety

The agent is told never to type passwords or card numbers, and not to delete, send, buy or submit unless you clearly asked.
It still controls your real mouse and keyboard, so watch it at first. Corner-of-screen fail-safe and Ctrl+Shift+X always work.

## Limits

A 4B local model is much weaker than large cloud models. Simple and medium tasks in normal Windows apps and browsers work well.
Long multi-app workflows, or anything that needs real reasoning, fail more often. Expect about 1 to 2 s per step.
Apps with little accessibility information fall back to screenshot clicking, which is less accurate.

## Roadmap

- Better vision fallback (grounding with element boxes drawn on the screenshot)
- Wake word and push-to-talk options
- Per-app hints and memory of past tasks
- Installer / one-click setup

## Contributing

Issues and pull requests are welcome. Set `agent.debug` to `true` in `config.json` and attach the relevant
part of `last_run.log` when reporting a failed task (check it for anything private first: it contains the
window titles and element names the agent saw).

## License

MIT. See [LICENSE](LICENSE).
