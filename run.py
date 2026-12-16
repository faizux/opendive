"""opendive: a local, voice-controlled computer-use agent for Windows.

  pythonw run.py                 voice mode with the on-screen transcript and tray icon, no console (start.bat)
  python run.py                  same, but with a console showing the full log (debug.bat)
  python run.py --no-overlay     voice mode in the console only
  python run.py --text           type commands instead of speaking
  python run.py "open notepad and write a haiku"   run one command and exit
  python run.py --inspect        after 3 s, print what the agent "sees" in the active window
  python run.py --demo           after 3 s, animate the on-screen effects over the active window (acts on nothing)
  python run.py --overlay "a command"   run one command with the transcript and effects shown
  add --record to let screen recorders capture the overlay (it is hidden from screenshots by default)
"""
import argparse
import json
import os
import pathlib
import queue
import re
import sys
import threading
import time

ROOT = pathlib.Path(__file__).parent
LOG_PATH = ROOT / "opendive.log"
STOP_WORDS = re.compile(r"^\W*(stop|cancel|abort|never ?mind|wait stop)\b", re.I)


def load_cfg():
    cfg = json.loads((ROOT / "config.json").read_text())
    return cfg


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def setup_output():
    """With pythonw there is no console: send all output to opendive.log (kept under ~2 MB)."""
    if sys.stdout is None or sys.stderr is None:
        try:
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > 2_000_000:
                os.replace(LOG_PATH, LOG_PATH.with_suffix(".log.1"))
        except OSError:
            pass
        f = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
        f.write(f"\n===== opendive started {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
        sys.stdout = sys.stderr = f
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main():
    setup_output()
    ap = argparse.ArgumentParser()
    ap.add_argument("command", nargs="?")
    ap.add_argument("--text", action="store_true")
    ap.add_argument("--inspect", action="store_true")
    ap.add_argument("--no-tts", action="store_true")
    ap.add_argument("--no-overlay", action="store_true")
    ap.add_argument("--overlay", action="store_true", help="show transcript and effects in --text / command mode")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--record", action="store_true",
                    help="let screen recorders capture the overlay (normally hidden from screenshots)")
    args = ap.parse_args()
    cfg = load_cfg()
    if args.record:
        cfg.setdefault("visual", {})["hide_from_capture"] = False

    from opendive.screen import make_dpi_aware
    make_dpi_aware()

    if args.inspect:
        from opendive.observe import observe
        print("Switch to the window you want to inspect... (3 s)")
        time.sleep(3)
        obs = observe(time_budget=3)
        print(obs.to_text(500))
        print(f"\n{len(obs.elements)} elements in {obs.ms} ms")
        return

    voice_mode = not args.text and not args.command
    use_overlay = args.demo or args.overlay or (voice_mode and not args.no_overlay)
    if not use_overlay:
        run_agent(args, cfg, ui=None)
        return

    # Voice mode with the transcript overlay: Tk needs the main thread, so the agent runs in a worker.
    from opendive.overlay import Overlay
    state = {"ears": None}

    def quit_all():
        log("Quit from tray")
        ui.post("quit")
        threading.Timer(1.5, lambda: os._exit(0)).start()  # in case something hangs on the way out

    def toggle_mic():
        ears = state["ears"]
        if ears:
            ears.enabled = not ears.enabled
            log("Mic " + ("ON" if ears.enabled else "OFF"))
            ui.post("state", "listening" if ears.enabled else "muted")

    ui = Overlay(on_quit=quit_all, on_toggle_mic=toggle_mic, log_path=str(LOG_PATH), visual=cfg.get("visual"))

    def worker():
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            try:
                if args.demo:
                    run_demo(ui, cfg)
                else:
                    run_agent(args, cfg, ui=ui, state=state, toggle_mic=toggle_mic)
                if args.demo or args.command:
                    time.sleep(2.5)
                    ui.post("quit")
            except SystemExit as e:
                ui.post("reply", str(e) or "opendive stopped.")
                time.sleep(8)
                ui.post("quit")
            except Exception as e:
                log(f"crashed: {e!r}")
                ui.post("reply", f"opendive crashed: {e}")
                time.sleep(8)
                ui.post("quit")

    threading.Thread(target=worker, daemon=True).start()
    ui.run()
    os._exit(0)


def run_demo(ui, cfg):
    """Animate the effects over whatever window is in front, without touching anything."""
    from opendive.agent import Agent, describe
    from opendive.observe import observe
    from opendive.screen import Screen

    post = ui.post
    agent = Agent(None, Screen(), cfg["agent"], event=post, visual=cfg.get("visual"))
    post("state", "thinking")
    post("heard", "(demo) showing what opendive does, without acting")
    time.sleep(3)
    obs = observe()
    log(f"demo: {len(obs.elements)} elements in '{obs.window_title}'")
    post("fx", {"kind": "scan", "rects": [e.rect for e in obs.elements]})
    time.sleep(0.6)
    post("state", "acting")
    edits = [e for e in obs.elements if e.kind in ("edit", "document")]
    buttons = [e for e in obs.elements if e.kind in ("button", "hyperlink", "tabitem", "menuitem")]
    plan = [{"do": "open", "target": "edge"}]
    if edits:
        plan.append({"do": "type", "id": edits[0].id, "text": "hello from opendive", "enter": True})
    plan += [{"do": "click", "id": b.id} for b in buttons[:3]]
    plan += [{"do": "key", "keys": "ctrl+l"}, {"do": "scroll", "direction": "down"}]
    from opendive import actions
    for a in plan:
        post("step", describe(a, obs))
        agent._show(a, obs, None)
        el = obs.by_id.get(a.get("id"))
        if agent.real_mouse and el and actions._real_target(el):
            actions._glide(*el.center)          # moves the real pointer, but never clicks
            post("fx", {"kind": "click", "point": el.center})
        time.sleep(0.9)
    post("fx", {"kind": "done"})
    post("reply", "That's what each action looks like.")
    post("state", "listening")


def run_agent(args, cfg, ui=None, state=None, toggle_mic=None):
    from opendive.agent import Agent
    from opendive.llm import LocalLLM
    from opendive.screen import Screen
    from opendive.voice import Mouth

    post = ui.post if ui else (lambda kind, text="": None)
    llm = LocalLLM(cfg["llm"])
    log(f"Loading {cfg['llm']['model']} into VRAM...")
    post("note", "Loading the model")
    try:
        llm.warmup()
    except Exception as e:
        sys.exit(f"Can't reach the model server at {cfg['llm']['url']}: {e}\n"
                 f"Is Ollama running, and did you run: ollama pull {cfg['llm']['model']} ?")

    stop = threading.Event()
    voice_mode = not args.text and not args.command
    ears = None
    if voice_mode:
        from opendive.voice import Ears
        log("Loading speech recognition...")
        post("note", "Loading speech recognition")
        ears = Ears(cfg["voice"], log=log)
        if state is not None:
            state["ears"] = ears
    mouth = Mouth(enabled=cfg["voice"]["tts"] and not args.no_tts, ears=ears)

    def speak(text):
        post("reply", text)
        mouth.say(text)

    agent = Agent(llm, Screen(), cfg["agent"], speak=speak, log=log, stop_flag=stop.is_set, event=post,
                  visual=cfg.get("visual") if ui else None)

    try:
        import keyboard

        def stop_pressed():
            stop.set()
            log("STOP pressed")
            post("note", "Stopping…")

        keyboard.add_hotkey(cfg["hotkeys"]["stop"], stop_pressed)
        if ears:
            def toggle():
                if toggle_mic:
                    toggle_mic()
                else:
                    ears.enabled = not ears.enabled
                    log("Mic " + ("ON" if ears.enabled else "OFF"))
            keyboard.add_hotkey(cfg["hotkeys"]["toggle_mic"], toggle)
    except Exception as e:
        log(f"(global hotkeys unavailable: {e})")

    def idle_state():
        return "muted" if ears and not ears.enabled else "listening"

    def do(cmd):
        stop.clear()
        log(f">>> {cmd}")
        if not voice_mode:
            post("heard", cmd)
            post("state", "thinking")
        result = agent.run(cmd)
        if result:
            speak(result)
        post("state", idle_state())

    if args.command:
        do(args.command)
        time.sleep(3)  # let TTS finish
        return

    if args.text:
        print("Type a command (empty line to quit). Stop a running task with "
              f"{cfg['hotkeys']['stop']} or by moving the mouse into a screen corner.")
        while True:
            cmd = input("> ").strip()
            if not cmd:
                break
            do(cmd)
        return

    # voice mode: a router thread decides whether each phrase is a new command or a "stop"
    commands = queue.Queue()
    busy = threading.Event()

    last = {"text": "", "t": 0.0}

    def router():
        while True:
            text = ears.phrases.get()
            if STOP_WORDS.search(text):
                if busy.is_set():
                    stop.set()
                    log("STOP (voice)")
                    post("note", "Stopping…")
                continue
            now = time.time()
            if busy.is_set() and last["text"] and now - last["t"] < 4.0:
                # you paused mid-sentence ("open a new tab and ... search for X"): this is the rest of
                # the same command, so restart with both parts joined instead of treating it as new
                text = last["text"].rstrip(" .") + " " + text
                log(f"(joined with the previous phrase) {text}")
            last["text"], last["t"] = text, now
            post("heard", text)
            post("state", "thinking")
            if busy.is_set():
                # new instruction while working: stop the current task and switch to the new one
                stop.set()
            commands.put(text)

    ears.start()
    threading.Thread(target=router, daemon=True).start()
    post("state", "listening")
    post("note", "")
    mouth.say("opendive is listening.")
    log(f"Talk normally. Say 'stop' to interrupt. {cfg['hotkeys']['toggle_mic']} mutes the mic, "
        f"{cfg['hotkeys']['stop']} stops a task." + (" Quit from the tray icon." if ui else " Ctrl+C here to quit."))
    while True:
        cmd = commands.get()
        while not commands.empty():  # only act on the latest thing said
            cmd = commands.get()
        busy.set()
        try:
            do(cmd)
        finally:
            busy.clear()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
