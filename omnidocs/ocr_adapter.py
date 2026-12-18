"""Pluggable OCR / VLM adapters with graceful offline fallback."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .models import OCRResult

TransportFn = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]


def _default_http_json_post(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


class OCRAdapter(ABC):
    """Abstract OCR/VLM interface for low-text or scanned PDF pages."""

    name: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if this backend can execute in the current host."""

    @abstractmethod
    def extract_image(
        self,
        image_bytes: bytes,
        *,
        filename: str = "page.png",
        page_number: int = 1,
    ) -> OCRResult:
        """Extract text from image bytes belonging to a PDF page."""


class MockOCRAdapter(OCRAdapter):
    """Deterministic offline OCR fallback for single-host runs and CI tests."""

    name = "mock"

    def __init__(
        self,
        responses: dict[str, str] | None = None,
        default_template: str = "[MOCK-OCR] Page {page_number} image {filename} ({size} bytes) pending real OCR/VLM backend.",
    ) -> None:
        self.responses = dict(responses or {})
        self.default_template = default_template

    def is_available(self) -> bool:
        return True

    def extract_image(
        self,
        image_bytes: bytes,
        *,
        filename: str = "page.png",
        page_number: int = 1,
    ) -> OCRResult:
        page_key = f"page:{page_number}"
        if filename in self.responses:
            text = self.responses[filename]
        elif page_key in self.responses:
            text = self.responses[page_key]
        else:
            text = self.default_template.format(
                page_number=page_number,
                filename=filename,
                size=len(image_bytes),
            )
        return OCRResult(
            text=text,
            backend=self.name,
            confidence=1.0 if (filename in self.responses or page_key in self.responses) else 0.0,
            metadata={"filename": filename, "page_number": page_number, "size_bytes": len(image_bytes)},
            warnings=[] if (filename in self.responses or page_key in self.responses) else ["mock_fallback_used"],
        )


class TesseractOCRAdapter(OCRAdapter):
    """CLI wrapper around Tesseract OCR (`tesseract <file> stdout`)."""

    name = "tesseract"

    def __init__(self, lang: str = "chi_sim+eng", psm: int = 3, binary: str = "tesseract") -> None:
        self.lang = lang
        self.psm = psm
        self.binary = binary

    def is_available(self) -> bool:
        return shutil.which(self.binary) is not None

    def extract_image(
        self,
        image_bytes: bytes,
        *,
        filename: str = "page.png",
        page_number: int = 1,
    ) -> OCRResult:
        if not self.is_available():
            raise RuntimeError(f"Tesseract binary '{self.binary}' not found in PATH.")

        suffix = Path(filename).suffix or ".png"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(image_bytes)
            tmp_path = Path(tmp.name)

        try:
            proc = subprocess.run(
                [self.binary, str(tmp_path), "stdout", "-l", self.lang, "--psm", str(self.psm)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=60,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"Tesseract failed (exit {proc.returncode}): {proc.stderr.strip()}")
            return OCRResult(
                text=proc.stdout.strip(),
                backend=self.name,
                confidence=None,
                metadata={"lang": self.lang, "psm": self.psm, "page_number": page_number},
                warnings=[proc.stderr.strip()] if proc.stderr.strip() else [],
            )
        finally:
            tmp_path.unlink(missing_ok=True)


class PaddleOCRAdapter(OCRAdapter):
    """Lazy optional wrapper around PaddleOCR (`pip install paddleocr paddlepaddle`)."""

    name = "paddleocr"

    def __init__(self, lang: str = "ch", use_angle_cls: bool = True) -> None:
        self.lang = lang
        self.use_angle_cls = use_angle_cls
        self._engine: Any = None

    def is_available(self) -> bool:
        return importlib.util.find_spec("paddleocr") is not None

    def _get_engine(self) -> Any:
        if self._engine is None:
            if not self.is_available():
                raise RuntimeError("PaddleOCR is not installed. Run: pip install paddleocr paddlepaddle")
            from paddleocr import PaddleOCR  # type: ignore[import-not-found]

            self._engine = PaddleOCR(use_angle_cls=self.use_angle_cls, lang=self.lang)
        return self._engine

    def extract_image(
        self,
        image_bytes: bytes,
        *,
        filename: str = "page.png",
        page_number: int = 1,
    ) -> OCRResult:
        engine = self._get_engine()
        suffix = Path(filename).suffix or ".png"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(image_bytes)
            tmp_path = Path(tmp.name)

        try:
            raw_result = engine.ocr(str(tmp_path), cls=self.use_angle_cls)
            lines: list[str] = []
            scores: list[float] = []
            for block in raw_result or []:
                for item in block or []:
                    if len(item) >= 2 and isinstance(item[1], (list, tuple)) and item[1]:
                        lines.append(str(item[1][0]))
                        if len(item[1]) >= 2 and isinstance(item[1][1], (int, float)):
                            scores.append(float(item[1][1]))
            avg_conf = (sum(scores) / len(scores)) if scores else None
            return OCRResult(
                text="\n".join(lines).strip(),
                backend=self.name,
                confidence=avg_conf,
                metadata={"lang": self.lang, "page_number": page_number, "line_count": len(lines)},
            )
        finally:
            tmp_path.unlink(missing_ok=True)


class MiniCPMVHttpAdapter(OCRAdapter):
    """OpenAI-vision-compatible HTTP client for MiniCPM-V (vLLM / Ollama / llama.cpp)."""

    name = "minicpm-v"

    def __init__(
        self,
        endpoint: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        prompt: str = "请忠实转录图片中的全部文字与表格，保留换行结构，输出纯 Markdown。",
        timeout: float = 60.0,
        transport: TransportFn | None = None,
    ) -> None:
        self.endpoint = endpoint or os.getenv("MINICPMV_ENDPOINT", "")
        self.model = model or os.getenv("MINICPMV_MODEL", "openbmb/MiniCPM-V-2_6")
        self.api_key = api_key if api_key is not None else os.getenv("MINICPMV_API_KEY", "")
        self.prompt = prompt
        self.timeout = timeout
        self._transport = transport or _default_http_json_post

    def is_available(self) -> bool:
        return bool(self.endpoint)

    def _mime_from_filename(self, filename: str) -> str:
        ext = Path(filename).suffix.lower()
        return {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".bmp": "image/bmp",
        }.get(ext, "image/png")

    def extract_image(
        self,
        image_bytes: bytes,
        *,
        filename: str = "page.png",
        page_number: int = 1,
    ) -> OCRResult:
        if not self.endpoint:
            raise RuntimeError("MINICPMV_ENDPOINT is not configured.")

        encoded = base64.b64encode(image_bytes).decode("ascii")
        mime = self._mime_from_filename(filename)
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": self.prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
                    ],
                }
            ],
            "temperature": 0.0,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            data = self._transport(self.endpoint, payload, headers, self.timeout)
        except urllib.error.URLError as exc:
            raise RuntimeError(f"MiniCPM-V request failed: {exc}") from exc

        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("MiniCPM-V response contained no choices.")
        content = choices[0].get("message", {}).get("content", "")
        if isinstance(content, list):
            text = "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        else:
            text = str(content)

        return OCRResult(
            text=text.strip(),
            backend=self.name,
            confidence=None,
            metadata={"endpoint": self.endpoint, "model": self.model, "page_number": page_number},
        )


def build_ocr_adapter(
    backend: str = "mock",
    *,
    allow_mock_fallback: bool = False,
    **kwargs: Any,
) -> OCRAdapter:
    """Instantiate an OCR adapter by backend name."""
    normalized = backend.strip().lower()
    mapping: dict[str, type[OCRAdapter]] = {
        "mock": MockOCRAdapter,
        "tesseract": TesseractOCRAdapter,
        "paddle": PaddleOCRAdapter,
        "paddleocr": PaddleOCRAdapter,
        "minicpm": MiniCPMVHttpAdapter,
        "minicpm-v": MiniCPMVHttpAdapter,
        "minicpmv": MiniCPMVHttpAdapter,
    }
    if normalized not in mapping:
        raise ValueError(f"Unsupported OCR backend '{backend}'. Choose from: {', '.join(sorted(mapping))}")

    adapter = mapping[normalized](**kwargs)
    if not adapter.is_available() and allow_mock_fallback:
        return MockOCRAdapter(
            default_template=(
                f"[MOCK-OCR fallback from {normalized}] "
                "Page {page_number} image {filename} ({size} bytes)."
            )
        )
    return adapter
