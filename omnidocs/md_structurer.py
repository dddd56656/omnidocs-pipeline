"""Convert raw extracted pages into clean structured Markdown with YAML frontmatter."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from .models import DocumentExtraction, PageExtraction

_BULLET_RE = re.compile(r"^\s*[•·▪◦●‣–—\-\*]\s+(.+)$")
_ORDERED_RE = re.compile(r"^\s*(\d+)[\.\)）]\s+(.+)$")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_CN_CHAPTER_RE = re.compile(r"^(第[一二三四五六七八九十百千万0-9]+[章节篇部讲]\s*.*)$")
_CN_ENUM_HEADING_RE = re.compile(r"^([一二三四五六七八九十]+、\s*.+)$")
_NUM_HEADING_RE = re.compile(r"^(\d+(?:\.\d+){1,3})\s+(.+)$")
_TOP_NUM_HEADING_RE = re.compile(r"^(\d+)\.\s+([A-Z\u4e00-\u9fff].{1,40})$")
_SENTENCE_END_RE = re.compile(r"[。！？；;]$|(?<!\d)\.$")
_MULTI_SPACE_SPLIT_RE = re.compile(r"\s{2,}")
_FENCE_RE = re.compile(r"^\s*```")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")

_CODE_LINE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^\s*(?:from\s+\w+(?:\.\w+)*\s+import|import\s+\w+|def\s+\w+\s*\(|class\s+\w+[:\(])"), "python"),
    (re.compile(r"^\s*(?:return\s+|async\s+def\s+|print\(|if\s+__name__\s*==)"), "python"),
    (re.compile(r"^\s*(?:CREATE\s+CONSTRAINT|MERGE\s+\(|MATCH\s+\(|UNWIND\s+\[|LOAD\s+CSV\b)", re.IGNORECASE), "cypher"),
    (re.compile(r"^\s*(?:SELECT\s+.+\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|CREATE\s+TABLE)\b", re.IGNORECASE), "sql"),
    (re.compile(r"^\s*(?:\$\s+)?(?:pip\s+install|python3?\s+-m|docker\s+(?:compose|build|run)|curl\s+-|git\s+(?:init|clone|commit))\b"), "bash"),
    (re.compile(r"^\s*[\{\[]\s*\"[^\"]+\"\s*:"), "json"),
]


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if not text or any(ch in text for ch in ":#\n\r\t\"'[]{},&*!|>%@`") or text.strip() != text:
        return json.dumps(text, ensure_ascii=False)
    if text.lower() in {"true", "false", "null", "yes", "no"}:
        return json.dumps(text, ensure_ascii=False)
    return text


def render_yaml_frontmatter(meta: dict[str, Any]) -> str:
    """Serialize simple flat/list metadata into valid YAML frontmatter (pure stdlib)."""
    lines = ["---"]
    for key, value in meta.items():
        if isinstance(value, list):
            if not value:
                lines.append(f"{key}: []")
            else:
                lines.append(f"{key}:")
                for item in value:
                    lines.append(f"  - {_yaml_scalar(item)}")
        else:
            lines.append(f"{key}: {_yaml_scalar(value)}")
    lines.append("---")
    return "\n".join(lines)


def _infer_code_lang(line: str) -> str | None:
    for pattern, lang in _CODE_LINE_PATTERNS:
        if pattern.search(line):
            return lang
    return None


def _is_heading_candidate(line: str) -> tuple[int, str] | None:
    stripped = line.strip()
    if not stripped:
        return None

    md_match = _MD_HEADING_RE.match(stripped)
    if md_match:
        orig_level = len(md_match.group(1))
        text = md_match.group(2).strip()
        # Shift down under `## 第 N 页` unless already >= 3
        return max(3, min(6, orig_level + 1 if orig_level <= 2 else orig_level)), text

    if len(stripped) > 60 or _SENTENCE_END_RE.search(stripped):
        return None

    if _CN_CHAPTER_RE.match(stripped):
        return 3, stripped
    if _CN_ENUM_HEADING_RE.match(stripped):
        return 3, stripped

    num_match = _NUM_HEADING_RE.match(stripped)
    if num_match:
        depth = num_match.group(1).count(".")
        return min(5, 3 + max(0, depth - 1)), stripped

    top_match = _TOP_NUM_HEADING_RE.match(stripped)
    if top_match and len(stripped) <= 45 and ":" not in stripped and "：" not in stripped:
        return 3, stripped

    return None


def _split_table_row(line: str, mode: str) -> list[str] | None:
    stripped = line.strip()
    if not stripped:
        return None
    if mode == "pipe":
        if "|" not in stripped:
            return None
        inner = stripped.strip("|")
        cells = [cell.strip() for cell in inner.split("|")]
        return cells if len(cells) >= 2 else None
    if mode == "tab":
        if "\t" not in stripped:
            return None
        cells = [cell.strip() for cell in stripped.split("\t")]
        return cells if len(cells) >= 2 else None
    if mode == "spaces":
        if _BULLET_RE.match(stripped) or _ORDERED_RE.match(stripped):
            return None
        if _infer_code_lang(stripped) is not None:
            return None
        cells = [cell.strip() for cell in _MULTI_SPACE_SPLIT_RE.split(stripped) if cell.strip()]
        return cells if len(cells) >= 2 else None
    return None


def _format_gfm_table(rows: list[list[str]]) -> list[str]:
    col_count = max(len(r) for r in rows)
    normalized = [r + [""] * (col_count - len(r)) for r in rows]
    out = ["| " + " | ".join(normalized[0]) + " |"]
    out.append("| " + " | ".join(["---"] * col_count) + " |")
    for row in normalized[1:]:
        out.append("| " + " | ".join(row) + " |")
    return out


def _try_consume_table(lines: list[str], start: int) -> tuple[list[str], int] | None:
    raw = lines[start]
    if not raw.strip() or _infer_code_lang(raw) is not None:
        return None

    for mode in ("pipe", "tab", "spaces"):
        first = _split_table_row(raw, mode)
        if not first:
            continue
        if mode == "pipe" and _TABLE_SEP_RE.match(raw):
            return None
        rows: list[list[str]] = [first]
        idx = start + 1
        while idx < len(lines):
            candidate = lines[idx]
            if not candidate.strip():
                break
            if mode == "pipe" and _TABLE_SEP_RE.match(candidate):
                idx += 1
                continue
            parsed = _split_table_row(candidate, mode)
            if not parsed or len(parsed) != len(first):
                break
            rows.append(parsed)
            idx += 1
        if len(rows) >= 2:
            return _format_gfm_table(rows), idx
    return None


def structure_page_text(text: str) -> str:
    """Structure a single page's plain text into normalized Markdown blocks."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    i = 0
    in_fence = False

    while i < len(lines):
        raw = lines[i].rstrip()
        stripped = raw.strip()

        if _FENCE_RE.match(stripped):
            out.append(stripped)
            in_fence = not in_fence
            i += 1
            continue

        if in_fence:
            out.append(raw)
            i += 1
            continue

        if not stripped:
            if out and out[-1] != "":
                out.append("")
            i += 1
            continue

        # Already-structured Markdown blockquotes
        if stripped.startswith(">"):
            out.append(stripped)
            i += 1
            continue

        # Check contiguous code-like block
        first_lang = _infer_code_lang(raw)
        if first_lang is not None:
            code_block: list[str] = [raw]
            j = i + 1
            while j < len(lines):
                nxt = lines[j].rstrip()
                nxt_stripped = nxt.strip()
                if not nxt_stripped:
                    break
                if (
                    _infer_code_lang(nxt) is not None
                    or nxt.startswith(("    ", "\t"))
                    or re.match(r"^\s*[A-Za-z_]\w*\s*=\s*.+", nxt)
                    or nxt_stripped.endswith(("{", "}", "[", "]", ";", ",", "\\"))
                    or nxt_stripped.startswith(("//", "#", "}", "]", ")"))
                ):
                    code_block.append(nxt)
                    j += 1
                else:
                    break
            if out and out[-1] != "":
                out.append("")
            out.append(f"```{first_lang}")
            out.extend(code_block)
            out.append("```")
            out.append("")
            i = j
            continue

        # Check table block (pipe / tab / multi-space columns)
        table_result = _try_consume_table(lines, i)
        if table_result is not None:
            table_lines, next_idx = table_result
            if out and out[-1] != "":
                out.append("")
            out.extend(table_lines)
            out.append("")
            i = next_idx
            continue

        # Check heading (must not swallow bullet/ordered lines)
        heading = _is_heading_candidate(stripped)
        if heading is not None:
            level, title = heading
            if out and out[-1] != "":
                out.append("")
            out.append(f"{'#' * level} {title}")
            out.append("")
            i += 1
            continue

        # Check unordered/ordered lists
        bullet = _BULLET_RE.match(raw)
        if bullet:
            out.append(f"- {bullet.group(1).strip()}")
            i += 1
            continue

        ordered = _ORDERED_RE.match(raw)
        if ordered:
            out.append(f"{ordered.group(1)}. {ordered.group(2).strip()}")
            i += 1
            continue

        out.append(stripped)
        i += 1

    # Collapse trailing blank lines
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def to_structured_markdown(
    doc: DocumentExtraction,
    *,
    tags: Sequence[str] = ("omnidocs", "pdf-to-markdown"),
    include_outline: bool = True,
) -> str:
    """Render a DocumentExtraction object into full Markdown with YAML frontmatter."""
    frontmatter = render_yaml_frontmatter(
        {
            "title": doc.title,
            "source_file": doc.source_file,
            "sha256": doc.sha256,
            "page_count": doc.page_count,
            "chars_total": doc.chars_total,
            "low_text_pages": doc.low_text_pages,
            "image_count": doc.image_count,
            "ocr_backend": doc.ocr_backend,
            "extracted_at": doc.extracted_at,
            "pipeline": "omnidocs-pipeline",
            "tags": list(tags),
        }
    )

    sections: list[str] = [frontmatter, "", f"# {doc.title}"]

    if include_outline and doc.outline:
        sections.extend(["", "## 文档目录"])
        for item in doc.outline:
            indent = "  " * max(0, item.level - 1)
            suffix = f" (第 {item.page_number} 页)" if item.page_number is not None else ""
            sections.append(f"{indent}- {item.title}{suffix}")

    for page in doc.pages:
        sections.extend(["", f"## 第 {page.page_number} 页"])
        badges: list[str] = []
        if page.is_image_only_hint:
            badges.append("疑似扫描/纯图页")
        elif page.is_low_text:
            badges.append(f"低文本页 ({page.non_ws_char_count} 非空字符)")
        if page.ocr_applied and page.ocr_backend:
            badges.append(f"已触发 OCR ({page.ocr_backend})")
        if badges:
            sections.append("")
            sections.append(f"> **页面提示**: {' | '.join(badges)}")

        if page.images:
            sections.append("")
            for img in page.images:
                if img.error:
                    sections.append(f"> 嵌入图片: `{img.name}` (读取异常: {img.error})")
                else:
                    dims = f"{img.width}x{img.height}" if (img.width and img.height) else "未知尺寸"
                    saved = f", saved=`{img.saved_path}`" if img.saved_path else ""
                    sections.append(
                        f"> 嵌入图片: `{img.name}` ({dims}, {img.size_bytes} bytes, sha256=`{img.sha256[:12]}`{saved})"
                    )

        body = structure_page_text(page.raw_text)
        if body:
            sections.extend(["", body])
        else:
            sections.extend(["", "_（本页未提取到文本内容）_"])

    return "\n".join(sections).rstrip() + "\n"


def pages_to_markdown(
    pages: Sequence[str],
    *,
    title: str = "Untitled Document",
    source_file: str = "raw_pages.txt",
) -> str:
    """Convenience helper converting plain page strings into structured Markdown."""
    page_objs = []
    low_pages: list[int] = []
    total_chars = 0
    for idx, raw in enumerate(pages, start=1):
        text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
        non_ws = len(re.sub(r"\s+", "", text))
        is_low = non_ws < 30
        if is_low:
            low_pages.append(idx)
        total_chars += len(text)
        page_objs.append(
            PageExtraction(
                page_number=idx,
                raw_text=text,
                char_count=len(text),
                non_ws_char_count=non_ws,
                is_low_text=is_low,
                is_image_only_hint=False,
            )
        )
    doc = DocumentExtraction(
        source_file=source_file,
        title=title,
        sha256="",
        page_count=len(page_objs),
        chars_total=total_chars,
        low_text_threshold=30,
        low_text_pages=low_pages,
        image_count=0,
        extracted_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        elapsed_ms=0.0,
        ocr_backend=None,
        pages=page_objs,
    )
    return to_structured_markdown(doc)
