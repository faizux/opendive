"""The fast loop: observe (UI tree) -> model streams a short batch of actions -> each action runs the
moment its line is complete -> re-observe -> repeat until the model says done."""
import time

import pyautogui

from . import actions
from .actions import ActionError, execute
from .observe import observe

DEBUG_LOG = str(__import__("pathlib").Path(__file__).resolve().parent.parent / "last_run.log")

SYSTEM = """You are opendive, a fast voice-controlled agent operating a Windows 11 PC for the user.
Each turn you get the user's request, what you've done so far, and the current screen as a list of UI
elements with ids (and sometimes a screenshot).

Reply ONLY with JSON objects, ONE PER LINE, no other text. Each line is one action, run immediately.
You may write several lines in one turn when the screen won't change in between
(e.g. click a field, type, press Enter). After an action that changes the screen (opening an app,
navigating, opening a menu), stop writing; you'll get a fresh screen next turn.

Actions:
{"do":"click","id":12}
{"do":"double_click","id":12}            {"do":"right_click","id":12}
{"do":"type","id":5,"text":"hello","enter":true}   (replaces the field's text; omit id to type into the focused place)
{"do":"key","keys":"ctrl+t"}             (any hotkey: enter, esc, tab, ctrl+l, alt+f4, win+d ...)
{"do":"scroll","direction":"down","amount":5}
{"do":"open","target":"notepad"}         (app name, file/folder path, or URL; fastest way to start things.
                                          A URL opens in the browser that is in front, e.g. {"do":"open","target":"wikipedia.org"})
{"do":"focus","window":"part of a window title"}
{"do":"wait","seconds":1}
{"do":"look"}                            (ask for a screenshot next turn when the element list isn't enough)
{"do":"say","text":"..."}                (speak a SHORT update to the user, max one sentence)
{"do":"done","text":"..."}               (task finished; text is the short spoken answer)
{"do":"ask","text":"..."}                (you need the user to clarify; ends the task)
When you have a screenshot you may also click by position: {"do":"click","x":500,"y":300}
where x and y go from 0 to 1000 across the screenshot's width and height.

Be fast and decisive: prefer "open" for apps and URLs, keyboard shortcuts, and typing straight into
search boxes. Don't narrate every step; at most one "say" per task unless asked.
To search a website, type into the site's own search field (an edit element) with "enter":true.
Ignore pop-ups, banners and offers that are not part of the task (e.g. "Set as default", sign-in,
cookie or notification prompts); close them only if they block you. Never change Windows or browser
settings unless the user asked. Check "Done so far": when the request is complete, reply with "done".
Never type passwords, card numbers or other secrets: use "ask" instead. Never delete files, send
messages, buy things or submit forms unless the user's request clearly says to.
If something failed or the screen did not change, try a different approach instead of repeating it."""


class Agent:
    def __init__(self, llm, screen, cfg, speak=print, log=print, stop_flag=None, event=None, visual=None):
        self.llm, self.screen, self.cfg = llm, screen, cfg
        # visual: {"enabled", "cursor_ms", "real_mouse", "scan"}; None when nothing is shown on screen
        self.visual = visual if visual and visual.get("enabled", True) else None
        v = visual or {}
        self.real_mouse = v.get("real_mouse", True)
        actions.MOUSE.update(real=self.real_mouse, ms=int(v.get("cursor_ms", 180)),
                             live_type_max=int(v.get("live_type_max", 40)))
        if self.visual:
            actions.MOUSE["on_click"] = lambda p: self.event("fx", {"kind": "click", "point": p})
        self.speak, self.log = speak, log
        self.stop_flag = stop_flag or (lambda: False)
        self.event = event or (lambda kind, text="": None)  # for the on-screen transcript

    def run(self, request):
        history, want_look = [], False
        last_sig, repeats = None, 0
        seen = {}   # how often each exact action ran in this task
        self.left_at = None   # where we left the pointer; if it moves elsewhere, you took over
        if self.cfg.get("debug"):
            open(DEBUG_LOG, "w", encoding="utf-8").write(f"request: {request}\n")
        t_start = time.time()
        for rnd in range(1, self.cfg["max_rounds"] + 1):
            if self.stop_flag():
                return "Stopped."
            obs = observe(time_budget=self.cfg["observe_budget_s"])
            image_b64, img_size = None, None
            if want_look or len(obs.elements) < self.cfg["auto_look_below"]:
                img, image_b64 = self.screen.capture(cursor=pyautogui.position())
                img_size = img.size
            want_look = False

            if self.visual and self.visual.get("scan", True):
                self.event("fx", {"kind": "scan", "rects": [e.rect for e in obs.elements]})

            hist = "\n".join(history[-12:]) or "(nothing yet)"
            user = (f"User request: {request}\n\nDone so far:\n{hist}\n\n"
                    f"Current screen:\n{obs.to_text(self.cfg['max_elements'])}"
                    + ("\n\n(A screenshot is attached.)" if image_b64 else "")
                    + "\n\nNext actions (JSON lines):")
            messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]

            self.event("state", "thinking")
            t0 = time.time()
            first, n_actions, finished = None, 0, None
            raw = []
            self.log(f"--- round {rnd}: {len(obs.elements)} elements in {obs.ms} ms"
                     + (" + screenshot" if image_b64 else ""))
            try:
                for a in self.llm.stream_actions(messages, image_b64, raw_sink=raw):
                    if first is None:
                        first = time.time() - t0
                        self.log(f"    first action after {first:.2f}s")
                    if self.stop_flag():
                        return "Stopped."
                    do = a.get("do")
                    self.log(f"    -> {a}")
                    if do == "say":
                        said = a.get("text", "")
                        self.speak(said)
                        continue
                    if do in ("done", "ask"):
                        finished = a.get("text") or "Done."
                        break
                    if do == "look":
                        want_look = True
                        break
                    if do == "click" and "x" in a and not img_size:
                        history.append(f"- {a}: ERROR, no screenshot this turn; use ids or look first")
                        break
                    sig = repr(sorted(a.items()))
                    repeats = repeats + 1 if sig == last_sig else 0
                    last_sig = sig
                    if repeats >= 3:
                        self.log("    same action 4 times in a row; giving up")
                        return "I seem to be stuck repeating the same step, so I stopped."
                    seen[sig] = seen.get(sig, 0) + 1
                    if seen[sig] >= 4:
                        self.log("    same action 4 times in this task; giving up")
                        self.event("fx", {"kind": "done"})
                        return "I keep trying the same thing without success, so I stopped."
                    if repeats or seen[sig] >= 2:
                        history.append(f"- NOTE: you already did {a} and it did not finish the task;"
                                       " do something different or reply done")
                    if self._user_took_mouse():
                        self.log("    you moved the mouse; stopping")
                        self.event("fx", {"kind": "done"})
                        return "You moved the mouse, so I stopped. Say the command again to continue."
                    self.event("state", "acting")
                    self.event("step", describe(a, obs))
                    self._show(a, obs, img_size)
                    try:
                        res = execute(a, obs, lambda x, y: self.screen.to_screen(x, y, "rel1000", img_size))
                        self.left_at = pyautogui.position()
                        history.append(f"- {res}")
                        n_actions += 1
                        time.sleep(self.cfg["settle_s"])
                    except pyautogui.FailSafeException:
                        return "Stopped (mouse moved to a corner)."
                    except (ActionError, Exception) as e:
                        history.append(f"- {a}: ERROR {e}")
                        break  # re-observe and let the model adapt
            except Exception as e:
                self.log(f"    model error: {e}")
                history.append(f"- (model error: {e})")
                continue

            self.log(f"    round took {time.time() - t0:.2f}s, {n_actions} action(s)")
            if self.cfg.get("debug"):
                with open(DEBUG_LOG, "a", encoding="utf-8") as f:
                    f.write(f"\n===== round {rnd} =====\n{user}\n----- reply:\n{''.join(raw)}\n")
            if finished:
                self.event("fx", {"kind": "done"})
                self.log(f"=== finished in {time.time() - t_start:.1f}s")
                return finished
            if n_actions == 0 and not want_look and any('"say"' in r for r in ["".join(raw)]):
                # it only talked (e.g. a greeting or a question back): that is the answer, don't loop
                self.event("fx", {"kind": "done"})
                return ""
            if n_actions == 0 and not want_look:
                history.append("- (you produced no valid action; reply with JSON lines only)")
                if self.cfg.get("debug"):
                    self.log("    raw reply: " + "".join(raw)[:400])
        self.event("fx", {"kind": "done"})
        return "I ran out of steps before finishing."

    def _user_took_mouse(self):
        if not self.real_mouse or self.left_at is None:
            return False
        x, y = pyautogui.position()
        return abs(x - self.left_at[0]) + abs(y - self.left_at[1]) > 40

    def _show(self, a, obs, img_size):
        """Show the action on screen just before it runs: the agent cursor glides to the target, which
        gets highlighted; then a click ripple, typing bubble, keycaps or toast. Costs cursor_ms per action."""
        if not self.visual:
            return
        do = a.get("do")
        el = obs.by_id.get(a.get("id")) if isinstance(a.get("id"), int) else None
        point = rect = None
        if el:
            point, rect = el.center, el.rect
        elif do in ("click", "double_click", "right_click") and "x" in a and img_size:
            try:
                point = self.screen.to_screen(float(a["x"]), float(a["y"]), "rel1000", img_size)
            except Exception:
                point = None
        ms = int(self.visual.get("cursor_ms", 200))
        if point:
            verb = {"click": "Click", "double_click": "Double-click", "right_click": "Right-click",
                    "type": "Type", "scroll": "Scroll"}.get(do, str(do).capitalize())
            label = f"{verb} \u00b7 {el.name[:40]}" if el and el.name else verb
            self.event("fx", {"kind": "target", "point": point, "rect": rect, "label": label,
                              "cursor": not self.real_mouse})
            if not self.real_mouse:
                time.sleep(ms / 1000)
        if do in ("click", "double_click", "right_click") and point:
            if not self.real_mouse:
                self.event("fx", {"kind": "click", "point": point})
        elif do == "type" and not self.real_mouse:
            self.event("fx", {"kind": "type", "rect": rect, "text": str(a.get("text", ""))})
            if a.get("enter"):
                self.event("fx", {"kind": "keys", "keys": ["enter"]})
        elif do == "key":
            keys = a.get("keys") or a.get("key") or ""
            keys = keys.replace(" ", "").split("+") if isinstance(keys, str) else list(keys)
            self.event("fx", {"kind": "keys", "keys": keys})
            time.sleep(min(ms, 150) / 1000)
        elif do == "open":
            self.event("fx", {"kind": "toast", "text": f"Opening {a.get('target', '')}\u2026"})
            time.sleep(min(ms, 150) / 1000)
        elif do == "scroll":
            self.event("fx", {"kind": "scroll", "direction": a.get("direction", "down")})
        elif do == "focus":
            self.event("fx", {"kind": "toast", "text": f"Switching to {a.get('window', '')}"})


def describe(a, obs):
    """Short human description of an action, for the on-screen transcript."""
    do = a.get("do")
    el = obs.by_id.get(a.get("id")) if isinstance(a.get("id"), int) else None
    what = f"'{el.name[:40]}'" if el and el.name else (f"the {el.kind}" if el else "")
    if do == "open":
        return f"Opening {a.get('target', '')}"
    if do == "type":
        t = str(a.get("text", ""))
        t = t if len(t) <= 50 else t[:47] + "..."
        return f'Typing "{t}"' + (f" into {what}" if what else "") + (" and pressing Enter" if a.get("enter") else "")
    if do in ("click", "double_click", "right_click"):
        verb = {"click": "Clicking", "double_click": "Double-clicking", "right_click": "Right-clicking"}[do]
        return f"{verb} {what or 'on the screen'}"
    if do == "key":
        return f"Pressing {a.get('keys') or a.get('key')}"
    if do == "scroll":
        return f"Scrolling {a.get('direction', 'down')}"
    if do == "focus":
        return f"Switching to {a.get('window', '')}"
    if do == "wait":
        return "Waiting"
    return str(do)
