# opendive

A local, voice-controlled computer-use agent for Windows, in the spirit of OpenAI's Skydive.
You talk, it operates your PC. Everything (speech recognition, the model, the actions) runs on your machine.

## How it's fast

| Skydive-style goal | How opendive does it locally |
|---|---|
| Talk instead of type | Mic is always on; voice-activity detection ends each phrase when you pause; Whisper `small.en` on the GPU transcribes in roughly 0.2 to 0.5 s |
| Understand the screen instantly | Reads the **Windows UI Automation tree** (real buttons, fields, links, with names) in under a second, instead of making the model guess pixels from a screenshot |
| Act instantly | Invokes elements directly through accessibility APIs (no mouse travel). `open` launches apps, files and URLs in one step |
| No waiting for the full reply | The model streams **one JSON action per line**, and each action runs the moment its line is complete |
| Several clicks per thought | The model can chain actions (click field, type, Enter) in one turn |
| Vision when needed | If the UI tree is empty (games, canvas apps) or the model asks to `look`, it gets a screenshot and clicks by 0 to 1000 coordinates |
| Interrupt anytime | Say "stop", press **Ctrl+Shift+X**, or move the mouse into a screen corner. Saying a new command switches to it |

Model: **Holo3.1-4B (Q4)**, a 4B vision-language model trained for computer use (Apache 2.0), about 3.7 GB, kept loaded in VRAM.
Whisper plus Holo fit together in the 8 GB on an RTX A2000 Ada.

## Setup (once)

1. Install **Python 3.11 or 3.12** (tick "Add to PATH") and **Ollama** (you already have it).
2. Double-click **`setup.bat`**. It creates a virtual environment, installs packages, and pulls the model.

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
- Setup needs about 6 GB free on C: (CUDA wheels ~2.5 GB, model ~3.7 GB in Ollama's folder).

## Safety

The agent is told never to type passwords or card numbers, and not to delete, send, buy or submit unless you clearly asked.
It still controls your real mouse and keyboard, so watch it at first. Corner-of-screen fail-safe and Ctrl+Shift+X always work.

## Honest limits vs. Skydive

A 4B local model is much weaker than OpenAI's cloud model. Simple and medium tasks in normal Windows apps and browsers work well.
Long multi-app workflows, or anything that needs real reasoning, will fail more often. Expect about 1 to 2 s per step, not 300 clicks a minute.

## License

MIT. See [LICENSE](LICENSE).
