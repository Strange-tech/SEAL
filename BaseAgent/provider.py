"""LLM provider layer.

Supports OpenAI, DeepSeek, and Qwen (DashScope) through Chat Completions.

Select a provider with `--provider <deepseek|openai|qwen>` (CLI) or the `PROVIDER`
environment variable. BaseAgent recognizes the official OpenAI endpoint and
otherwise defaults to DeepSeek. Model selection priority:

    1. `--model <id>` CLI flag
    2. per-provider env var (`OPENAI_MODEL`, `DEEPSEEK_MODEL`, or `QWEN_MODEL`)
    3. generic `MODEL` env var (OpenAI and DeepSeek)
    4. provider default model

API keys come from ``OPENAI_API_KEY`` (OpenAI and the legacy DeepSeek setup) and
``DASHSCOPE_API_KEY`` (Qwen).
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    base_url: str
    api_key_env: str
    default_model: str
    model_env: str
    max_tokens: int = 65536
    honor_generic_model: bool = False
    extra_body: dict[str, Any] = field(default_factory=dict)
    supports_image_content: bool = False  # image switch: keep/drop image parts
    max_tokens_field: str = "max_tokens"

    def resolve_base_url(self) -> str:
        override = os.environ.get(f"{self.name.upper()}_BASE_URL")
        if not override and self.name == "deepseek":
            override = os.environ.get("OPENAI_BASE_URL")
        return (override or self.base_url).rstrip("/")

    def resolve_model(self, model: str | None = None) -> str:
        env_model = os.environ.get(self.model_env)
        if not env_model and self.honor_generic_model:
            env_model = os.environ.get("MODEL")
        return model or env_model or self.default_model


PROVIDERS: dict[str, ProviderSpec] = {
    "deepseek": ProviderSpec(
        name="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key_env="OPENAI_API_KEY",  # existing setup stores the DeepSeek key here
        default_model="deepseek-flash",
        model_env="DEEPSEEK_MODEL",
        max_tokens=65536,
        honor_generic_model=True,  # keep reading MODEL env (backward compat)
        extra_body={"reasoning_effort": "low", "temperature": 0.7},
        supports_image_content=True,  # DeepSeek-flash supports image content and v4-pro is text-only
    ),
    "openai": ProviderSpec(
        name="openai",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        default_model="gpt-6.1-sol",
        model_env="OPENAI_MODEL",
        honor_generic_model=True,
        max_tokens_field="max_completion_tokens",
        supports_image_content=True,
    ),
    "qwen": ProviderSpec(
        name="qwen",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key_env="DASHSCOPE_API_KEY",
        default_model="qwen3.8-flash",
        model_env="QWEN_MODEL",
        max_tokens=8192,  # safe default for qwen-plus/max; raise if using qwen3
        honor_generic_model=False,  # MODEL currently holds a DeepSeek name
        extra_body={},
        supports_image_content=True,  # Qwen has vision models
    ),
}


def default_provider() -> str:
    """Recognize the OpenAI endpoint in an existing generic configuration."""
    try:
        if urlsplit(os.environ.get("OPENAI_BASE_URL", "")).hostname == "api.openai.com":
            return "openai"
    except ValueError:
        pass
    return "deepseek"


class Provider:
    """A resolved provider: endpoint + credentials + model + provider-specific body."""

    def __init__(self, name: str, model: str | None = None, api_key: str | None = None):
        key = (name or "").strip().lower()
        if key not in PROVIDERS:
            raise ValueError(f"Unknown provider {name!r}; choose from {sorted(PROVIDERS)}")
        spec = PROVIDERS[key]
        self.name = spec.name
        self.spec = spec

        self.base_url = spec.resolve_base_url()

        self.api_key = api_key or os.environ.get(spec.api_key_env, "")
        if not self.api_key:
            raise ValueError(
                f"Missing API key for provider {self.name!r}; set {spec.api_key_env}"
            )

        self.model = spec.resolve_model(model)
        self.max_tokens = spec.max_tokens

    def send(self, history, tools=None, stream=False) -> dict:
        """Post `history` to the provider and return the parsed response JSON.

        With ``stream=True`` the text reply is echoed to stdout token-by-token as it
        arrives; the returned dict still holds the full, assembled response.
        """
        return _post(self, history, tools, stream=stream)

    def __repr__(self) -> str:
        return f"Provider({self.name!r}, model={self.model!r}, base_url={self.base_url!r})"


def get_provider(
    name: str, *, model: str | None = None, api_key: str | None = None
) -> Provider:
    return Provider(name, model=model, api_key=api_key)


def image_path_to_data_url(image_path: str) -> str:
    """Encode an image file on disk as a ``data:...;base64,...`` URL."""
    path = Path(image_path).expanduser().resolve()
    mime_type, _ = mimetypes.guess_type(path.name)
    if not mime_type:
        mime_type = "application/octet-stream"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{data}"


def _image_url_from_part(part: dict[str, Any]) -> str | None:
    """Extract a data/URL from an ``input_image`` or ``image_url`` content part."""
    image_url = part.get("image_url")
    if isinstance(image_url, dict):
        url = image_url.get("url")
        if isinstance(url, str) and url:
            return url
    elif isinstance(image_url, str) and image_url:
        return image_url

    url = part.get("url")
    if isinstance(url, str) and url:
        return url

    image_path = part.get("image_path")
    if isinstance(image_path, str) and image_path:
        return image_path_to_data_url(image_path)

    return None


def _normalize_content(content: Any, *, supports_images: bool) -> Any:
    """Normalize message content, encoding image paths and honoring the image switch.

    String content passes through unchanged. List content (text/image parts) is
    rebuilt in OpenAI format; image parts are dropped when ``supports_images``
    is False.
    """
    if not isinstance(content, list):
        return content

    parts: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        ptype = part.get("type")
        if ptype in ("text", "input_text"):
            text = part.get("text")
            if isinstance(text, str) and text:
                parts.append({"type": "text", "text": text})
        elif ptype in ("image_url", "input_image"):
            if not supports_images:
                continue  # switch off -> drop image parts
            url = _image_url_from_part(part)
            if url is None:
                continue
            image_url: dict[str, Any] = {"url": url}
            detail = part.get("detail")
            if isinstance(detail, str) and detail:
                image_url["detail"] = detail
            parts.append({"type": "image_url", "image_url": image_url})
        else:
            parts.append(part)  # unknown part type: pass through unchanged
    return parts


def _post(provider: Provider, history, tools, stream=False) -> dict:
    messages = []
    for m in history:
        if m.get("role") == "assistant":
            if m.get("content") is None and not m.get("tool_calls"):
                continue
        content = m.get("content")
        if isinstance(content, list):
            m = {
                **m,
                "content": _normalize_content(
                    content, supports_images=provider.spec.supports_image_content
                ),
            }
        messages.append(m)

    payload: dict[str, Any] = {
        "model": provider.model,
        provider.spec.max_tokens_field: provider.max_tokens,
        "messages": messages,
    }
    payload.update(provider.spec.extra_body)
    if tools:
        payload["tools"] = tools
    if stream:
        payload["stream"] = True

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        provider.base_url + "/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + provider.api_key,
        },
    )
    try:
        resp = urllib.request.urlopen(req)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode(errors='replace')}") from None
    except OSError as e:
        raise RuntimeError(f"Request failed: {e}") from None

    with resp:
        if not stream:
            raw = resp.read()
            try:
                r = json.loads(raw)
            except json.JSONDecodeError as e:
                raise RuntimeError(f"Parse failed: {e}\nRaw response: {raw.decode(errors='replace')}") from None
            if r.get("error"):
                raise RuntimeError(f"API Error [{r['error'].get('type')}]: {r['error'].get('message')}")
            if not r.get("choices"):
                raise RuntimeError(f"Empty response: {raw.decode(errors='replace')}")
            return r
        return _parse_stream(resp)


def _parse_stream(resp) -> dict:
    """Consume an OpenAI-compatible SSE stream and reassemble the response.

    Text tokens are echoed to stdout as they arrive (for a REPL-style UX); tool-call
    argument fragments are accumulated and joined. The returned dict has the same
    shape as the non-streaming path (``choices[0].message`` / ``finish_reason`` /
    ``usage``), so the agent loop can treat it identically.
    """
    content_parts: list[str] = []
    tool_calls: dict[int, dict[str, Any]] = {}
    finish_reason = None
    usage: dict[str, Any] = {}

    for raw_line in resp:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:"):].strip()
        if data == "[DONE]":
            break
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            continue
        if obj.get("error"):
            raise RuntimeError(
                f"API Error [{obj['error'].get('type')}]: {obj['error'].get('message')}"
            )
        if obj.get("usage"):
            usage = obj["usage"]
        for ch in obj.get("choices") or []:
            delta = ch.get("delta") or {}
            text = delta.get("content")
            if isinstance(text, str) and text:
                content_parts.append(text)
                sys.stdout.write(text)
                sys.stdout.flush()
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", 0)
                slot = tool_calls.setdefault(idx, {
                    "id": "",
                    "type": "function",
                    "function": {"name": "", "arguments": ""},
                })
                if tc.get("id"):
                    slot["id"] = tc["id"]
                if tc.get("type"):
                    slot["type"] = tc["type"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
            if ch.get("finish_reason"):
                finish_reason = ch["finish_reason"]

    content = "".join(content_parts) or None
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]

    return {
        "choices": [{"message": message, "finish_reason": finish_reason}],
        "usage": usage,
    }
