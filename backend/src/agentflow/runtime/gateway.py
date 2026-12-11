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
        if separator and (key.startswith("AGENTFLOW_MODEL_") or key.startswith("AGENTFLOW_EMBEDDING_") or key.startswith("AGENTFLOW_RERANK_") or key.startswith("AGENTFLOW_VLM_") or key.startswith("AGENTFLOW_CLAIM_") or key in {"AGENTFLOW_EXTERNAL_AGENTS", "AGENTFLOW_TIMEZONE", "AGENTFLOW_MCP_SERVERS"}) and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


_load_local_env()


def model(prompt, on_delta=None, model_name=None, timeout_seconds=None, cancel_token=None, json_mode=False):
    key = os.getenv("AGENTFLOW_MODEL_API_KEY")
    if not key:
        raise RuntimeError("Set AGENTFLOW_MODEL_API_KEY to run agent tasks")
    base = os.getenv("AGENTFLOW_MODEL_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    name = model_name or os.getenv("AGENTFLOW_MODEL_NAME", "gpt-4o-mini")
    style = os.getenv("AGENTFLOW_MODEL_API_STYLE", "chat_completions")
    if style not in {"chat_completions", "responses"}:
        raise ValueError(f"Unsupported model API style: {style}")
    clock = time_context.reminder(time_context.sample())
    if style == "responses":
        payload = {"model": name, "instructions": clock, "input": prompt, "stream": bool(on_delta)}
        if json_mode:
            payload["text"] = {"format": {"type": "json_object"}}
    else:
        payload = {"model": name, "messages": [{"role": "system", "content": clock},
                                                {"role": "user", "content": prompt}],
                   "temperature": 0.2, "stream": bool(on_delta)}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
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
                if cancel_token is not None:
                    cancel_token.check()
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


def embed(texts, model_name=None):
    """Return dense vectors for `texts` via the OpenAI-compatible /embeddings endpoint.

    Uses AGENTFLOW_EMBEDDING_MODEL (default text-embedding-v1) with the same API
    key and base URL as chat.
    """
    key = os.getenv("AGENTFLOW_MODEL_API_KEY")
    if not key:
        raise RuntimeError("Set AGENTFLOW_MODEL_API_KEY to compute embeddings")
    base = os.getenv("AGENTFLOW_MODEL_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    name = model_name or os.getenv("AGENTFLOW_EMBEDDING_MODEL", "text-embedding-v1")
    payload = {"model": name, "input": texts}
    request = urllib.request.Request(
        base + "/embeddings", json.dumps(payload).encode(),
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=90) as response:
        data = json.load(response)
    return [item.get("embedding") or [] for item in (data.get("data") or [])]


def vision(prompt, images, model_name=None, timeout_seconds=None):
    """Describe one or more PNG regions via an OpenAI-compatible vision model.

    ``images`` are base64-encoded PNG payloads. Used only by the optional PDF
    layout enhancement: when ``AGENTFLOW_VLM_MODEL`` is unset nothing calls it,
    and any failure degrades to the extracted structure.
    """
    key = os.getenv("AGENTFLOW_MODEL_API_KEY")
    if not key:
        raise RuntimeError("Set AGENTFLOW_MODEL_API_KEY to use the vision model")
    base = os.getenv("AGENTFLOW_MODEL_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    name = model_name or os.getenv("AGENTFLOW_VLM_MODEL", "gpt-4o-mini")
    content = [{"type": "text", "text": prompt}]
    for image in images:
        content.append({"type": "image_url",
                        "image_url": {"url": "data:image/png;base64," + image}})
    payload = {"model": name, "messages": [{"role": "user", "content": content}],
               "temperature": 0.2, "max_tokens": 800}
    request = urllib.request.Request(
        base + "/chat/completions", json.dumps(payload).encode(),
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=min(timeout_seconds or 90, 90)) as response:
        data = json.load(response)
    return data["choices"][0]["message"]["content"]


def rerank(query, documents, model_name=None, top_n=None):
    """Re-score `documents` against `query` via a /rerank endpoint.

    Uses AGENTFLOW_RERANK_MODEL (default bge-reranker-v2-m3). Response shape is
    the SiliconFlow/Cohere-style ``{results: [{index, relevance_score}]}``.
    """
    key = os.getenv("AGENTFLOW_MODEL_API_KEY")
    if not key:
        raise RuntimeError("Set AGENTFLOW_MODEL_API_KEY to rerank")
    base = os.getenv("AGENTFLOW_MODEL_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    name = model_name or os.getenv("AGENTFLOW_RERANK_MODEL", "bge-reranker-v2-m3")
    payload = {"model": name, "query": query, "documents": documents}
    if top_n:
        payload["top_n"] = top_n
    request = urllib.request.Request(
        base + "/rerank", json.dumps(payload).encode(),
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=90) as response:
        data = json.load(response)
    return data.get("results") or []
