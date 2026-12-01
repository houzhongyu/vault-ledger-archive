"""Optional local Ollama / OpenAI-compatible VLM adapter with strict localhost privacy guard."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engine.pii_guard import is_local_vlm_url


@dataclass(frozen=True)
class LocalVLMConfig:
    endpoint: str = ""
    model: str = "qwen2.5vl:7b"
    mode: str = "auto"  # auto | ollama | openai_compat | offline
    timeout_sec: float = 8.0
    allow_lan: bool = False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block all HTTP redirects (301/302/303/307/308) to prevent SSRF redirect bypass."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        raise urllib.error.URLError(f"HTTP {code} redirect blocked by local-only privacy policy")


class LocalVLMAdapter:
    """Connects strictly to local Ollama/Qwen VLM endpoints with deterministic offline fallback."""

    def __init__(self, config: LocalVLMConfig | None = None) -> None:
        self.config = config or LocalVLMConfig(mode="offline")

    def extract_text_from_image(self, image_path: Path, fallback_text: str = "") -> dict[str, Any]:
        """Attempt local VLM OCR if configured & safe; otherwise return deterministic fallback."""
        if self.config.mode == "offline" or not self.config.endpoint.strip():
            return {
                "text": fallback_text,
                "provider": "offline_deterministic",
                "used_vlm": False,
                "note": "纯本地离线模式（零外部网络请求）。",
            }

        allowed, reason = is_local_vlm_url(self.config.endpoint, allow_lan=self.config.allow_lan)
        if not allowed:
            return {
                "text": fallback_text,
                "provider": "offline_deterministic_blocked_remote",
                "used_vlm": False,
                "note": f"已拦截非本地端点并回退离线解析：{reason}",
            }

        try:
            b64_img = base64.b64encode(image_path.read_bytes()).decode("ascii")
            prompt = (
                "请准确提取这张票据、发票或证件照片中的文字字段（类型、发票号、日期、对方名称、项目、金额、税额、到期日），"
                "严格按画面真实内容输出，看不清的字段写“无法确认”，禁止猜测。"
            )
            endpoint = self.config.endpoint.rstrip("/")
            if self.config.mode == "ollama" or (
                self.config.mode == "auto" and ("11434" in endpoint or endpoint.endswith("/api/generate"))
            ):
                url = endpoint if endpoint.endswith("/api/generate") else f"{endpoint}/api/generate"
                payload = {
                    "model": self.config.model,
                    "prompt": prompt,
                    "images": [b64_img],
                    "stream": False,
                }
                text = self._post_json(url, payload, extractor=lambda d: str(d.get("response", "")).strip())
                provider = "local_vlm_ollama"
            else:
                url = endpoint if endpoint.endswith("/chat/completions") else f"{endpoint}/v1/chat/completions"
                payload = {
                    "model": self.config.model,
                    "temperature": 0,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt},
                                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_img}"}},
                            ],
                        }
                    ],
                }
                text = self._post_json(
                    url,
                    payload,
                    extractor=lambda d: str(d["choices"][0]["message"]["content"]).strip(),
                )
                provider = "local_vlm_openai_compat"

            if text:
                return {
                    "text": text,
                    "provider": provider,
                    "used_vlm": True,
                    "note": f"已通过本地 VLM ({self.config.model}) 完成离线识别。",
                }
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError, OSError) as exc:
            return {
                "text": fallback_text,
                "provider": "offline_deterministic_fallback",
                "used_vlm": False,
                "note": f"本地 VLM 不可用（{exc.__class__.__name__}），已自动降级为确定性本地解析。",
            }

        return {
            "text": fallback_text,
            "provider": "offline_deterministic_fallback",
            "used_vlm": False,
            "note": "本地 VLM 返回空文本，已自动降级为确定性本地解析。",
        }

    def _post_json(self, url: str, payload: dict[str, Any], extractor: Any) -> str:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirectHandler(),
        )
        with opener.open(req, timeout=self.config.timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        return extractor(parsed)
