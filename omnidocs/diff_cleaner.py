"""Ultra-long-text cleaning, sliding-window boilerplate removal, and diff summary engine."""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata
from collections import defaultdict, deque
from collections.abc import Iterable, Iterator, Sequence

from .models import BoilerplateEntry, CleanResult, DiffReport

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
_MULTI_WS_RE = re.compile(r"\s+")
_CN_PAGE_RE = re.compile(r"第\s*\d+\s*页(?:\s*/\s*共\s*\d+\s*页)?")
_EN_PAGE_RE = re.compile(r"\bpage\s*\d+(?:\s*(?:of|/)\s*\d+)?\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b\d{4}[-/\.]\d{1,2}[-/\.]\d{1,2}\b")
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_PAGE_MARKER_RE = re.compile(
    r"^\s*(?:##\s*第\s*\d+\s*页\s*|===\s*PAGE\s+\d+\s*===)\s*$",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"^\s*```")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_WORD_OR_CJK_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]")


def normalize_line(line: str, *, mask_numbers: bool = False) -> str:
    """Normalize a single line using NFKC, zero-width stripping, and whitespace collapse."""
    text = unicodedata.normalize("NFKC", line)
    text = _ZERO_WIDTH_RE.sub("", text)
    text = text.replace("\u3000", " ").strip()
    text = _MULTI_WS_RE.sub(" ", text)
    if mask_numbers:
        text = _CN_PAGE_RE.sub("第#页", text)
        text = _EN_PAGE_RE.sub("page #", text)
        text = _ISO_DATE_RE.sub("#-#-#", text)
        text = _TIME_RE.sub("#:#", text)
    return text.lower()


def line_hash(line: str, *, mask_numbers: bool = False) -> str:
    """Return a stable truncated SHA-256 hash for a normalized line."""
    normalized = normalize_line(line, mask_numbers=mask_numbers)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def iter_normalized_lines(lines: Iterable[str], *, mask_numbers: bool = False) -> Iterator[tuple[str, str]]:
    """Streaming generator yielding (raw_line, normalized_line) for ultra-long inputs."""
    for raw in lines:
        cleaned = raw.rstrip("\r\n")
        yield cleaned, normalize_line(cleaned, mask_numbers=mask_numbers)


def split_into_pages(text: str) -> list[tuple[str | None, list[str]]]:
    """Split text into (page_marker_or_None, lines) segments.

    Recognizes `## 第 N 页`, `=== PAGE N ===`, and form-feed (`\\f`) delimiters.
    """
    normalized_text = text.replace("\r\n", "\n").replace("\r", "\n")
    if "\f" in normalized_text:
        chunks = normalized_text.split("\f")
        return [(f"=== PAGE {idx} ===", chunk.split("\n")) for idx, chunk in enumerate(chunks, start=1)]

    pages: list[tuple[str | None, list[str]]] = []
    current_marker: str | None = None
    current_lines: list[str] = []

    for line in normalized_text.split("\n"):
        if _PAGE_MARKER_RE.match(line):
            if current_marker is not None or any(l.strip() for l in current_lines):
                pages.append((current_marker, current_lines))
            current_marker = line.strip()
            current_lines = []
        else:
            current_lines.append(line)

    if current_marker is not None or current_lines:
        pages.append((current_marker, current_lines))
    return pages


def _detect_boilerplate(
    pages: Sequence[tuple[str | None, list[str]]],
    *,
    window_size: int = 3,
    min_page_ratio: float = 0.5,
    min_occurrences: int = 2,
    rolling_window_pages: int = 5,
    max_boilerplate_len: int = 120,
) -> tuple[set[tuple[int, int]], list[BoilerplateEntry]]:
    """Identify header/footer boilerplate line indices `(page_idx, line_idx)` using sliding windows."""
    if len(pages) < min_occurrences or window_size <= 0:
        return set(), []

    # fingerprint -> list of (page_idx, line_idx, position, sample_text)
    occurrences: dict[str, list[tuple[int, int, str, str]]] = defaultdict(list)

    for page_idx, (_marker, lines) in enumerate(pages):
        non_empty = [
            (line_idx, line)
            for line_idx, line in enumerate(lines)
            if line.strip() and not line.strip().startswith(("```", "#"))
        ]
        if not non_empty:
            continue
        # Clamp margin window on short pages so body lines aren't misclassified as headers/footers.
        margin = min(window_size, max(1, len(non_empty) // 3))
        header_slice = non_empty[:margin]
        header_indices = {idx for idx, _ in header_slice}
        footer_slice = [(idx, l) for idx, l in non_empty[-margin:] if idx not in header_indices]

        for line_idx, line in header_slice:
            norm = normalize_line(line, mask_numbers=True)
            if not norm or len(norm) > max_boilerplate_len:
                continue
            fp = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
            occurrences[fp].append((page_idx, line_idx, "header", line.strip()))

        for line_idx, line in footer_slice:
            norm = normalize_line(line, mask_numbers=True)
            if not norm or len(norm) > max_boilerplate_len:
                continue
            fp = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
            occurrences[fp].append((page_idx, line_idx, "footer", line.strip()))

    drop_coords: set[tuple[int, int]] = set()
    entries: list[BoilerplateEntry] = []
    global_threshold = max(min_occurrences, int(len(pages) * min_page_ratio + 0.9999))

    for fp, hits in occurrences.items():
        distinct_pages = sorted({p for p, _, _, _ in hits})
        is_global = len(distinct_pages) >= global_threshold

        # Also check sliding window of consecutive pages for chapter-scoped running headers/footers.
        is_rolling = False
        if not is_global and rolling_window_pages >= 2 and len(distinct_pages) >= min_occurrences:
            left = 0
            for right in range(len(distinct_pages)):
                while distinct_pages[right] - distinct_pages[left] >= rolling_window_pages:
                    left += 1
                win_count = right - left + 1
                if win_count >= max(min_occurrences, min(3, rolling_window_pages)):
                    is_rolling = True
                    break

        if not (is_global or is_rolling):
            continue

        positions = {pos for _, _, pos, _ in hits}
        label = next(iter(positions)) if len(positions) == 1 else "window"
        for page_idx, line_idx, _, _ in hits:
            drop_coords.add((page_idx, line_idx))
        entries.append(
            BoilerplateEntry(
                fingerprint=fp,
                sample_text=hits[0][3],
                position=label,
                occurrences=len(hits),
                pages=[p + 1 for p in distinct_pages],
            )
        )

    entries.sort(key=lambda e: (-e.occurrences, e.sample_text))
    return drop_coords, entries


def _shingles(text: str, n: int = 3) -> set[str]:
    tokens = _WORD_OR_CJK_RE.findall(normalize_line(text))
    if not tokens:
        return set()
    if len(tokens) < n:
        return {"".join(tokens)}
    return {" ".join(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def clean_text(
    text: str,
    *,
    remove_boilerplate: bool = True,
    dedup_exact_lines: bool = True,
    dedup_near_paragraphs: bool = True,
    window_size: int = 3,
    min_page_ratio: float = 0.5,
    min_occurrences: int = 2,
    rolling_window_pages: int = 5,
    near_dup_window: int = 50,
    near_dup_threshold: float = 0.88,
    min_exact_dedup_len: int = 8,
    min_near_dup_len: int = 30,
) -> CleanResult:
    """Clean ultra-long text by stripping running boilerplate and deduplicating lines/paragraphs."""
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    original_lines = len(raw_lines)
    original_chars = len(text)

    pages = split_into_pages(text)
    drop_coords: set[tuple[int, int]] = set()
    boilerplate_entries: list[BoilerplateEntry] = []

    if remove_boilerplate:
        drop_coords, boilerplate_entries = _detect_boilerplate(
            pages,
            window_size=window_size,
            min_page_ratio=min_page_ratio,
            min_occurrences=min_occurrences,
            rolling_window_pages=rolling_window_pages,
        )

    boilerplate_removed_count = 0
    exact_duplicates_removed = 0
    near_duplicates_removed = 0
    seen_hashes: set[str] = set()
    out_lines: list[str] = []

    for page_idx, (marker, lines) in enumerate(pages):
        if marker is not None:
            if out_lines and out_lines[-1] != "":
                out_lines.append("")
            out_lines.append(marker)

        in_fence = False
        for line_idx, raw_line in enumerate(lines):
            if (page_idx, line_idx) in drop_coords:
                boilerplate_removed_count += 1
                continue

            stripped = raw_line.strip()
            if _FENCE_RE.match(stripped):
                in_fence = not in_fence
                out_lines.append(raw_line.rstrip())
                continue

            if not stripped:
                if out_lines and out_lines[-1] != "":
                    out_lines.append("")
                continue

            # Preserve code blocks, headings, and table separator lines untouched.
            if in_fence or stripped.startswith("#") or _TABLE_SEP_RE.match(stripped):
                out_lines.append(raw_line.rstrip())
                continue

            norm = normalize_line(raw_line)
            if dedup_exact_lines and len(norm) >= min_exact_dedup_len:
                h = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
                if h in seen_hashes:
                    exact_duplicates_removed += 1
                    continue
                seen_hashes.add(h)

            out_lines.append(raw_line.rstrip())

    # Bounded sliding-window near-duplicate paragraph deduplication
    if dedup_near_paragraphs and near_dup_window > 0:
        recent_shingles: deque[set[str]] = deque(maxlen=near_dup_window)
        final_lines: list[str] = []
        para_buf: list[str] = []
        in_fence = False

        def flush_para() -> None:
            nonlocal near_duplicates_removed
            if not para_buf:
                return
            joined = " ".join(l.strip() for l in para_buf).strip()
            if len(joined) >= min_near_dup_len and not joined.startswith(("#", "|", ">", "```", "===")):
                cur = _shingles(joined)
                if cur and any(_jaccard(cur, prev) >= near_dup_threshold for prev in recent_shingles):
                    near_duplicates_removed += 1
                    para_buf.clear()
                    return
                if cur:
                    recent_shingles.append(cur)
            final_lines.extend(para_buf)
            para_buf.clear()

        for line in out_lines:
            stripped = line.strip()
            if _FENCE_RE.match(stripped):
                flush_para()
                in_fence = not in_fence
                final_lines.append(line)
                continue
            if in_fence or not stripped or stripped.startswith(("#", "==", "|")):
                flush_para()
                final_lines.append(line)
                continue
            para_buf.append(line)
        flush_para()
        out_lines = final_lines

    # Collapse consecutive blank lines
    compact: list[str] = []
    for line in out_lines:
        if line == "" and (not compact or compact[-1] == ""):
            continue
        compact.append(line)
    while compact and compact[-1] == "":
        compact.pop()

    cleaned = "\n".join(compact) + ("\n" if compact else "")
    return CleanResult(
        cleaned_text=cleaned,
        original_lines=original_lines,
        cleaned_lines=len(compact),
        original_chars=original_chars,
        cleaned_chars=len(cleaned),
        boilerplate_removed_count=boilerplate_removed_count,
        exact_duplicates_removed=exact_duplicates_removed,
        near_duplicates_removed=near_duplicates_removed,
        page_count=len(pages),
        boilerplate_entries=boilerplate_entries,
    )


def diff_documents(
    old_text: str,
    new_text: str,
    *,
    old_label: str = "old",
    new_label: str = "new",
    context_lines: int = 3,
    sample_limit: int = 10,
    clean_first: bool = True,
    window_size: int = 3,
    min_page_ratio: float = 0.5,
    dedup_exact_lines: bool = True,
) -> tuple[DiffReport, CleanResult, CleanResult]:
    """Clean two document revisions and produce a structured unified-diff report."""
    old_clean = clean_text(
        old_text,
        remove_boilerplate=clean_first,
        dedup_exact_lines=clean_first and dedup_exact_lines,
        dedup_near_paragraphs=clean_first,
        window_size=window_size,
        min_page_ratio=min_page_ratio,
    )
    new_clean = clean_text(
        new_text,
        remove_boilerplate=clean_first,
        dedup_exact_lines=clean_first and dedup_exact_lines,
        dedup_near_paragraphs=clean_first,
        window_size=window_size,
        min_page_ratio=min_page_ratio,
    )

    old_lines = old_clean.cleaned_text.splitlines()
    new_lines = new_clean.cleaned_text.splitlines()
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=old_label,
            tofile=new_label,
            n=context_lines,
            lineterm="",
        )
    )

    added: list[str] = []
    removed: list[str] = []
    hunks = 0
    for line in diff_lines:
        if line.startswith("@@"):
            hunks += 1
        elif line.startswith("+") and not line.startswith("+++"):
            content = line[1:].strip()
            if content:
                added.append(content)
        elif line.startswith("-") and not line.startswith("---"):
            content = line[1:].strip()
            if content:
                removed.append(content)

    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    unchanged = sum(block.size for block in matcher.get_matching_blocks())
    similarity = matcher.ratio()
    unified_str = "\n".join(diff_lines)

    summary_lines = [
        f"# 文档增量清洗与 Diff 摘要 ({old_label} -> {new_label})",
        "",
        "## 清洗统计",
        "",
        "| 指标 | 旧版本 | 新版本 |",
        "| --- | --- | --- |",
        f"| 原始行数 | {old_clean.original_lines} | {new_clean.original_lines} |",
        f"| 清洗后行数 | {old_clean.cleaned_lines} | {new_clean.cleaned_lines} |",
        f"| 移除页眉/页脚/模板行 | {old_clean.boilerplate_removed_count} | {new_clean.boilerplate_removed_count} |",
        f"| 精确重复行去重 | {old_clean.exact_duplicates_removed} | {new_clean.exact_duplicates_removed} |",
        f"| 近似重复段落去重 | {old_clean.near_duplicates_removed} | {new_clean.near_duplicates_removed} |",
        "",
        "## Diff 变更概览",
        "",
        f"- 相似度: `{similarity:.2%}`",
        f"- 变更块 (hunks): `{hunks}`",
        f"- 新增非空行: `{len(added)}`",
        f"- 删除非空行: `{len(removed)}`",
        f"- 未变更行: `{unchanged}`",
    ]

    if added:
        summary_lines.extend(["", "### 新增片段示例"])
        summary_lines.extend([f"- `+ {item}`" for item in added[:sample_limit]])
    if removed:
        summary_lines.extend(["", "### 删除片段示例"])
        summary_lines.extend([f"- `- {item}`" for item in removed[:sample_limit]])
    if new_clean.boilerplate_entries:
        summary_lines.extend(["", "### 识别出的高频模板/页眉页脚（新版本）"])
        for entry in new_clean.boilerplate_entries[:sample_limit]:
            summary_lines.append(
                f"- [{entry.position}] `{entry.sample_text}` (出现 {entry.occurrences} 次，页码 {entry.pages})"
            )

    summary_lines.extend(["", "## Unified Diff", "", "```diff", unified_str or "(no differences)", "```", ""])

    report = DiffReport(
        old_label=old_label,
        new_label=new_label,
        old_clean_stats=old_clean.to_dict(),
        new_clean_stats=new_clean.to_dict(),
        added_lines=len(added),
        removed_lines=len(removed),
        unchanged_lines=unchanged,
        hunks_count=hunks,
        similarity_ratio=similarity,
        added_samples=added[:sample_limit],
        removed_samples=removed[:sample_limit],
        unified_diff=unified_str,
        summary_markdown="\n".join(summary_lines),
    )
    return report, old_clean, new_clean
