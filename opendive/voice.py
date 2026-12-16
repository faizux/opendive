"""Hands-free voice, all local.
- Mic is always open; a simple voice-activity detector cuts each phrase when you pause.
- faster-whisper on the GPU turns the phrase into text (~0.2-0.5 s for a short command).
- Windows' built-in text-to-speech answers. The mic ignores audio while it is speaking.
"""
import collections
import queue
import threading
import time

import numpy as np
import sounddevice as sd

SR = 16000
BLOCK = 480  # 30 ms


def _add_cuda_dlls():
    """faster-whisper needs cuBLAS/cuDNN DLLs; the pip nvidia-* packages ship them but Windows won't find them."""
    import os
    import site
    for sp in site.getsitepackages() + [site.getusersitepackages()]:
        for sub in ("cublas", "cudnn", "cuda_runtime"):
            d = os.path.join(sp, "nvidia", sub, "bin")
            if os.path.isdir(d):
                os.add_dll_directory(d)
                os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]


_add_cuda_dlls()


class Ears:
    def __init__(self, cfg, log=print):
        from faster_whisper import WhisperModel
        self.cfg, self.log = cfg, log
        dev = cfg["whisper_device"]
        try:
            self.whisper = WhisperModel(cfg["whisper_model"], device=dev,
                                        compute_type="int8_float16" if dev == "cuda" else "int8")
            # warm-up; same options as _transcribe so the VAD model loads now, not on the first command.
            # transcribe() is lazy: consume the segments or nothing actually runs
            # (first call without VAD so the GPU path really runs and a CUDA/cuDNN problem shows up here)
            for vad in (False, True):
                segs, _ = self.whisper.transcribe(np.zeros(SR, dtype=np.float32), beam_size=1, vad_filter=vad,
                                                  language="en")
                list(segs)
        except Exception as e:
            log(f"Whisper on {dev} failed ({e}); falling back to CPU.")
            self.whisper = WhisperModel(cfg["whisper_model"], device="cpu", compute_type="int8")
        self.phrases = queue.Queue()
        self.enabled = True
        self.muted_until = 0.0
        self._noise = 0.005

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def mute_for(self, seconds):
        self.muted_until = max(self.muted_until, time.time() + seconds)

    def _run(self):
        blocks = queue.Queue()
        stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=BLOCK,
                                callback=lambda d, *_: blocks.put(d[:, 0].copy()))
        stream.start()
        pre = collections.deque(maxlen=10)   # keep 300 ms before speech starts
        speech, silent_ms, talking = [], 0, False
        end_ms = self.cfg["vad_silence_ms"]
        while True:
            b = blocks.get()
            if not self.enabled or time.time() < self.muted_until:
                speech, talking, silent_ms = [], False, 0
                pre.clear()
                continue
            rms = float(np.sqrt(np.mean(b * b)))
            loud = rms > max(self._noise * self.cfg["vad_sensitivity"], 0.004)
            if not talking:
                self._noise = 0.95 * self._noise + 0.05 * rms  # follow background noise
                pre.append(b)
                if loud:
                    talking, speech, silent_ms = True, list(pre), 0
                continue
            speech.append(b)
            silent_ms = 0 if loud else silent_ms + 30
            if silent_ms >= end_ms or len(speech) * 30 > 15000:
                audio = np.concatenate(speech)
                talking, speech = False, []
                pre.clear()
                if len(audio) > SR * 0.35:
                    self._transcribe(audio)

    def _transcribe(self, audio):
        t0 = time.time()
        segs, _ = self.whisper.transcribe(audio, beam_size=1, vad_filter=True, language="en",
                                          condition_on_previous_text=False,
                                          initial_prompt=self.cfg.get("vocabulary") or None)
        text = " ".join(s.text.strip() for s in segs).strip()
        # Whisper sometimes hallucinates these on noise
        if text and text.lower().strip(" .!?") not in ("you", "thank you", "thanks for watching", "bye"):
            self.log(f"[heard in {time.time() - t0:.2f}s] {text}")
            self.phrases.put(text)


class Mouth:
    def __init__(self, enabled=True, ears=None):
        self.enabled, self.ears = enabled, ears
        self.q = queue.Queue()
        if enabled:
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        import pyttsx3
        engine = pyttsx3.init()
        engine.setProperty("rate", 200)
        while True:
            text = self.q.get()
            if self.ears:  # keep the mic from hearing our own voice
                self.ears.mute_for(0.6 + len(text) * 0.07)
            engine.say(text)
            engine.runAndWait()
            if self.ears:
                self.ears.mute_for(0.3)

    def say(self, text):
        print(f"[opendive] {text}")
        if self.enabled and text:
            self.q.put(text)
