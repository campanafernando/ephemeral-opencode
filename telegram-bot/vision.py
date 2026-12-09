"""Optional image understanding via an OpenCode Go multimodal model.

The media pipeline stays text-first: images are described by a separate
``chat/completions`` call with ``image_url`` content and the description is
injected into the same prompt as any other normalized media.  No image bytes,
paths or data URLs are logged or persisted.

Default model: ``gemini-4-argon`` (available in OpenCode Go and verified to
accept ``image_url``).  Failures are silent and fall back to the deterministic
"imagem recebida" note in ``media.py``.
"""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any, Mapping, Optional

DEFAULT_VISION_MODEL = "gemini-4-argon"
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
DEFAULT_PROMPT = (
    "Descreva a imagem em português do Brasil, em 1 a 3 frases objetivas. "
    "Se houver texto visível, transcreva o essencial. Não invente detalhes."
)


class VisionDescriber:
    """Callable adapter: ``(path, MediaRef) -> description``."""

    def __init__(
        self,
        llm: Any,
        *,
        model: str = DEFAULT_VISION_MODEL,
        max_bytes: int = DEFAULT_MAX_BYTES,
        prompt: str = DEFAULT_PROMPT,
    ) -> None:
        self._llm = llm
        self.model = model
        self._max_bytes = max(1024, int(max_bytes))
        self._prompt = prompt

    def __repr__(self) -> str:  # noqa: D105 - no key/path
        return f"VisionDescriber(model={self.model!r})"

    def describe_file(self, path: Optional[Path], ref: Any) -> str:
        if path is None:
            return ""
        mime = str(getattr(ref, "mime", "") or "").lower()
        if not mime:
            mime = mimetypes.guess_type(str(path))[0] or "image/jpeg"
        if not mime.startswith("image/"):
            return ""
        try:
            data = Path(path).read_bytes()
        except OSError:
            return ""
        if not data or len(data) > self._max_bytes:
            return ""
        data_url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": self._prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ]
        try:
            result = self._llm.chat(messages)
        except Exception:  # noqa: BLE001 - vision is best-effort
            return ""
        text = str(getattr(result, "text", "") or "").strip()
        return text[:1200]


__all__ = ["DEFAULT_MAX_BYTES", "DEFAULT_PROMPT", "DEFAULT_VISION_MODEL", "VisionDescriber"]
