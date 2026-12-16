"""Streaming client for a local model. Yields each complete JSON action line as soon as it is written,
so the agent can start acting before the model has finished its reply."""
import json
import re

import requests


class LocalLLM:
    def __init__(self, cfg):
        self.backend = cfg["backend"]
        self.url = cfg["url"].rstrip("/")
        self.model = cfg["model"]
        self.num_ctx = cfg.get("num_ctx", 8192)
        self.temperature = cfg.get("temperature", 0.0)
        # Holo3.1 / Qwen3.5 think before answering even with think=false (its template ignores it), which
        # costs ~70 extra tokens per step. Starting the reply with an empty think block skips that.
        self.no_think = cfg.get("no_think", True)
        self.max_tokens = cfg.get("max_tokens", 300)
        self.s = requests.Session()

    def warmup(self):
        """Load the model into VRAM now and keep it there, so the first command is fast."""
        if self.backend == "ollama":
            self.s.post(f"{self.url}/api/generate", json={
                "model": self.model, "prompt": "", "keep_alive": -1,
                "options": {"num_ctx": self.num_ctx}}, timeout=300).raise_for_status()

    def _stream_tokens(self, messages, image_b64=None):
        if self.backend == "ollama":
            msgs = [dict(m) for m in messages]
            if image_b64:
                msgs[-1]["images"] = [image_b64]
            if self.no_think:
                msgs.append({"role": "assistant", "content": "<think>\n\n</think>\n\n"})
            body = {"model": self.model, "messages": msgs, "stream": True, "keep_alive": -1,
                    "think": False, "options": {"num_ctx": self.num_ctx, "temperature": self.temperature,
                                                "num_predict": self.max_tokens}}
            r = self.s.post(f"{self.url}/api/chat", json=body, stream=True, timeout=300)
            if r.status_code == 400 and "think" in r.text:
                body.pop("think")
                r = self.s.post(f"{self.url}/api/chat", json=body, stream=True, timeout=300)
            r.raise_for_status()
            for line in r.iter_lines():
                if line:
                    chunk = json.loads(line)
                    yield chunk.get("message", {}).get("content", "")
                    if chunk.get("done"):
                        return
        else:  # OpenAI-compatible: LM Studio, llama-server, vLLM
            msgs = [dict(m) for m in messages]
            if image_b64:
                msgs[-1]["content"] = [
                    {"type": "text", "text": msgs[-1]["content"]},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}}]
            body = {"model": self.model, "messages": msgs, "stream": True, "temperature": self.temperature,
                    "max_tokens": self.max_tokens}
            if self.no_think:  # llama-server / vLLM honour this for Qwen-style templates; others ignore it
                body["chat_template_kwargs"] = {"enable_thinking": False}
            r = self.s.post(f"{self.url}/v1/chat/completions", json=body, stream=True, timeout=300)
            r.raise_for_status()
            for line in r.iter_lines():
                if not line or not line.startswith(b"data: "):
                    continue
                data = line[6:]
                if data == b"[DONE]":
                    return
                delta = json.loads(data)["choices"][0].get("delta", {})
                yield delta.get("content") or ""

    def stream_actions(self, messages, image_b64=None, raw_sink=None):
        """Yield dict actions, one per JSON line, as they complete."""
        buf, in_think = "", False
        for tok in self._stream_tokens(messages, image_b64):
            if raw_sink is not None:
                raw_sink.append(tok)
            buf += tok
            # drop any <think>...</think> the model emits
            if "<think>" in buf:
                in_think = True
            if in_think:
                if "</think>" in buf:
                    buf = buf.split("</think>", 1)[1]
                    in_think = False
                else:
                    continue
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                a = _parse_line(line)
                if a:
                    yield a
        a = _parse_line(buf)
        if a:
            yield a


def _parse_line(line):
    line = line.strip().strip("`").strip()
    if line.startswith("json"):
        line = line[4:].strip()
    m = re.search(r"\{.*\}", line)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None
