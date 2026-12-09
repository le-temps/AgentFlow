"""Model gateway: OpenAI-compatible chat/completions and responses calls."""

import json
import os
import urllib.request
from pathlib import Path

from agentflow.infra import time_context


def _load_local_env():
    """Load only model settings from an ignored local .env file."""
    path = Path(__file__).resolve().parents[4] / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        key = key.strip()
        if separator and (key.startswith("AGENTFLOW_MODEL_") or key in {"AGENTFLOW_EXTERNAL_AGENTS", "AGENTFLOW_TIMEZONE"}) and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


_load_local_env()


def model(prompt, on_delta=None, model_name=None, timeout_seconds=None):
    key = os.getenv("AGENTFLOW_MODEL_API_KEY")
    if not key:
        raise RuntimeError("Set AGENTFLOW_MODEL_API_KEY to run agent tasks")
    base = os.getenv("AGENTFLOW_MODEL_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    name = model_name or os.getenv("AGENTFLOW_MODEL_NAME", "gpt-4o-mini")
    style = os.getenv("AGENTFLOW_MODEL_API_STYLE", "chat_completions")
    if style not in {"chat_completions", "responses"}:
        raise ValueError(f"Unsupported model API style: {style}")
    clock = time_context.reminder(time_context.sample())
    payload = ({"model": name, "instructions": clock, "input": prompt, "stream": bool(on_delta)} if style == "responses"
               else {"model": name, "messages": [{"role": "system", "content": clock},
                                                   {"role": "user", "content": prompt}],
                     "temperature": 0.2, "stream": bool(on_delta)})
    request = urllib.request.Request(
        base + ("/responses" if style == "responses" else "/chat/completions"),
        json.dumps(payload).encode(),
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=min(timeout_seconds or 90, 90)) as response:
        if on_delta:
            parts = []
            for line in response:
                if not line.startswith(b"data: ") or line.strip() == b"data: [DONE]":
                    continue
                event = json.loads(line[6:])
                if style == "responses":
                    if event.get("type") in {"error", "response.failed", "response.incomplete"}:
                        raise RuntimeError(str(event.get("error") or event.get("response", {}).get("error")
                                               or "Response stream failed"))
                    delta = event.get("delta", "") if event.get("type") == "response.output_text.delta" else ""
                else:
                    delta = event["choices"][0].get("delta", {}).get("content") or ""
                if delta:
                    parts.append(delta)
                    on_delta(delta)
            return "".join(parts)
        data = json.load(response)
        if style == "responses":
            if data.get("status") not in {None, "completed"}:
                raise RuntimeError(f"Model response status: {data['status']}")
            return "".join(part.get("text", "") for item in data.get("output", [])
                           if item.get("type") == "message" for part in item.get("content", [])
                           if part.get("type") == "output_text")
        return data["choices"][0]["message"]["content"]
