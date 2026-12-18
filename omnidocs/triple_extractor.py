"""Pluggable entity/relation triple extractor and JSONL/GraphML/Cypher exporters."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .models import Triple

TransportFn = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]

_PAGE_HEADER_RE = re.compile(
    r"^\s*(?:##\s*第\s*(\d+)\s*页|===\s*PAGE\s+(\d+)\s*===)\s*$",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"^\s*```")
_SENTENCE_SPLIT_RE = re.compile(r"[。；;！!\n]+|(?<!\d)\.(?!\d)\s+")
_TRIM_EDGE_RE = re.compile(r"^[\s\-*•·>:\"'`“”‘’（(【\[]+|[\s,，。；;：:\"'`“”‘’）)】\]]+$")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)

_ENTITY_TYPE_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:neo4j|redis|postgresql|mysql|sqlite|mongodb|elasticsearch)\b|图数据库|数据库", re.IGNORECASE), "Database"),
    (re.compile(r"\b(?:pdf|markdown|md|jsonl|json|graphml|cypher|csv|yaml|xml|html)\b", re.IGNORECASE), "Format"),
    (re.compile(r"\b(?:celery|docker|kubernetes|k8s|nginx|fastapi|flask|worker)\b|服务|队列|集群", re.IGNORECASE), "Service"),
    (re.compile(r"\b(?:pypdf|paddleocr|tesseract|minicpm-?v|openai|deepseek|ollama|python|difflib)\b|模型|引擎|适配器|模块|流水线|解析器|提取器|清洗器", re.IGNORECASE), "Component"),
    (re.compile(r"文档|报告|知识图谱|三元组|索引|清单|摘要|模板", re.IGNORECASE), "Artifact"),
]

_CN_RULES: list[tuple[re.Pattern[str], str, float]] = [
    (
        re.compile(
            r"(?P<s>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,32}?)\s*(?:采用|使用|基于|依赖|集成|调用|接入)\s*(?P<o>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,36})"
        ),
        "USES",
        0.82,
    ),
    (
        re.compile(
            r"(?P<s>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,32}?)\s*(?:部署于|运行在|托管于)\s*(?P<o>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,36})"
        ),
        "DEPLOYED_ON",
        0.84,
    ),
    (
        re.compile(
            r"(?P<s>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,32}?)\s*(?:导出为|转换为|输出为|生成)\s*(?P<o>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,36})"
        ),
        "EXPORTS_TO",
        0.80,
    ),
    (
        re.compile(
            r"(?P<s>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,32}?)\s*(?:存储在|写入|持久化到)\s*(?P<o>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,36})"
        ),
        "STORED_IN",
        0.83,
    ),
    (
        re.compile(
            r"(?P<s>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,32}?)\s*(?:支持|包含|涵盖|提供)\s*(?P<o>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,36})"
        ),
        "SUPPORTS",
        0.74,
    ),
    (
        re.compile(
            r"(?P<s>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,32}?)\s*(?:负责|用于|执行|调度)\s*(?P<o>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,36})"
        ),
        "PERFORMS",
        0.76,
    ),
    (
        re.compile(
            r"(?P<s>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,32}?)\s*(?:属于|隶属于)\s*(?P<o>[A-Za-z0-9\u4e00-\u9fff_\-\./+#]{2,36})"
        ),
        "BELONGS_TO",
        0.78,
    ),
]

_EN_RULES: list[tuple[re.Pattern[str], str, float]] = [
    (
        re.compile(
            r"\b(?P<s>[A-Za-z][A-Za-z0-9_\-\.]{1,30}(?:\s+[A-Za-z0-9_\-\.]+){0,2})\s+(?:uses|depends on|relies on|integrates|is powered by|is built with)\s+(?P<o>[A-Za-z0-9][A-Za-z0-9_\-\./+#]*(?:\s+[A-Za-z0-9_\-\./+#]+){0,2})",
            re.IGNORECASE,
        ),
        "USES",
        0.82,
    ),
    (
        re.compile(
            r"\b(?P<s>[A-Za-z][A-Za-z0-9_\-\.]{1,30}(?:\s+[A-Za-z0-9_\-\.]+){0,2})\s+(?:exports to|outputs|generates|converts to)\s+(?P<o>[A-Za-z0-9][A-Za-z0-9_\-\./+#]*(?:\s+[A-Za-z0-9_\-\./+#]+){0,2})",
            re.IGNORECASE,
        ),
        "EXPORTS_TO",
        0.80,
    ),
    (
        re.compile(
            r"\b(?P<s>[A-Za-z][A-Za-z0-9_\-\.]{1,30}(?:\s+[A-Za-z0-9_\-\.]+){0,2})\s+(?:deployed on|runs on|stores in|persists to)\s+(?P<o>[A-Za-z0-9][A-Za-z0-9_\-\./+#]*(?:\s+[A-Za-z0-9_\-\./+#]+){0,2})",
            re.IGNORECASE,
        ),
        "DEPLOYED_ON",
        0.82,
    ),
    (
        re.compile(
            r"\b(?P<s>[A-Za-z][A-Za-z0-9_\-\.]{1,30}(?:\s+[A-Za-z0-9_\-\.]+){0,2})\s+(?:supports|includes|provides|orchestrates|contains)\s+(?P<o>[A-Za-z0-9][A-Za-z0-9_\-\./+#]*(?:\s+[A-Za-z0-9_\-\./+#]+){0,2})",
            re.IGNORECASE,
        ),
        "SUPPORTS",
        0.74,
    ),
]

_STOP_ENTITIES = {
    "it", "this", "that", "they", "we", "you", "the", "a", "an",
    "它", "这", "那", "我们", "系统默认", "并且", "同时", "通过", "可以", "需要", "如果", "支持", "使用",
    "本段内容", "段内容", "该系统", "系统", "内容", "默认",
}
_CN_CLAUSE_TAIL_RE = re.compile(
    r"(?:用于|以支持|以实现|来实现|解析|补全|移除|提取|降低|完成|验证|调用|并计算|并实现|并在|实现|发出).*$"
)
_EN_CLAUSE_TAIL_RE = re.compile(
    r"\s+(?:for|via|with|to|in|into|on|and|by|which|that)\b.*$",
    re.IGNORECASE,
)
_CN_SUBJECT_PREFIX_RE = re.compile(
    r"^(?:新增特性[：:]|支持|并且|并|且|同时|以及|通过|由|将|把|在|从|为|该|当|若|如果)+"
)
_PREDICATE_MARKERS_RE = re.compile(r"(?:采用|使用|基于|依赖|集成|调用|接入|部署于|运行在|托管于|导出为|转换为|输出为|存储在|写入|持久化到)")


def infer_entity_type(name: str) -> str:
    """Assign a lightweight heuristic entity category."""
    for pattern, entity_type in _ENTITY_TYPE_HINTS:
        if pattern.search(name):
            return entity_type
    return "Entity"


def _clean_entity(raw: str, *, is_object: bool = False) -> str:
    text = _TRIM_EDGE_RE.sub("", raw.strip())
    if "：" in text:
        text = text.split("：")[-1].strip()
    if ":" in text and not text.startswith(("http:", "https:")):
        text = text.split(":")[-1].strip()
    text = _CN_SUBJECT_PREFIX_RE.sub("", text).strip()

    for sep in ("，", ",", "进行", "并", "且", "以及", "等"):
        if sep in text and len(text.split(sep)[0].strip()) >= 2:
            left = text.split(sep)[0].strip()
            if sep in ("，", ",", "并", "且", "以及", "等"):
                text = left

    if is_object:
        cn_trimmed = _CN_CLAUSE_TAIL_RE.sub("", text).strip()
        if len(cn_trimmed) >= 2:
            text = cn_trimmed
        en_trimmed = _EN_CLAUSE_TAIL_RE.sub("", text).strip()
        if len(en_trimmed) >= 2:
            text = en_trimmed

    return _TRIM_EDGE_RE.sub("", text)


def _is_valid_entity(name: str) -> bool:
    if len(name) < 2 or len(name) > 40:
        return False
    if name.lower() in _STOP_ENTITIES:
        return False
    if re.fullmatch(r"[\d\W_]+", name):
        return False
    return True


def _iter_page_sentences(text: str) -> list[tuple[int | None, str]]:
    current_page: int | None = None
    in_fence = False
    results: list[tuple[int | None, str]] = []

    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = raw_line.strip()
        if _FENCE_RE.match(stripped):
            in_fence = not in_fence
            continue
        if in_fence or not stripped:
            continue
        page_match = _PAGE_HEADER_RE.match(stripped)
        if page_match:
            current_page = int(page_match.group(1) or page_match.group(2))
            continue
        if stripped.startswith(("---", "|", ">")) and not stripped.startswith("> **"):
            continue
        if stripped.startswith("#"):
            continue
        for sentence in _SENTENCE_SPLIT_RE.split(stripped):
            s = sentence.strip().lstrip("-*•· ").strip()
            if len(s) >= 6:
                results.append((current_page, s))
    return results


def _deduplicate_triples(triples: Sequence[Triple]) -> list[Triple]:
    best: dict[tuple[str, str, str], Triple] = {}
    for triple in triples:
        key = (triple.subject.lower(), triple.predicate.upper(), triple.object.lower())
        existing = best.get(key)
        if existing is None or triple.confidence > existing.confidence:
            best[key] = triple
    return sorted(
        best.values(),
        key=lambda t: (t.source_page or 0, -t.confidence, t.subject, t.predicate, t.object),
    )


class TripleExtractor(ABC):
    """Abstract interface for entity/relation triple extractors."""

    name: str = "base"

    @abstractmethod
    def extract(self, text: str) -> list[Triple]:
        """Extract normalized knowledge-graph triples from Markdown/text."""


class RuleTripleExtractor(TripleExtractor):
    """Deterministic offline bilingual rule/pattern triple extractor."""

    name = "rule"

    def extract(self, text: str) -> list[Triple]:
        triples: list[Triple] = []
        for page_num, sentence in _iter_page_sentences(text):
            rules = _CN_RULES + _EN_RULES
            for pattern, predicate, confidence in rules:
                for match in pattern.finditer(sentence):
                    raw_subj = match.group("s")
                    if _PREDICATE_MARKERS_RE.search(raw_subj):
                        continue
                    subj = _clean_entity(raw_subj, is_object=False)
                    obj = _clean_entity(match.group("o"), is_object=True)
                    if not _is_valid_entity(subj) or not _is_valid_entity(obj):
                        continue
                    if subj.lower() == obj.lower():
                        continue
                    triples.append(
                        Triple(
                            subject=subj,
                            subject_type=infer_entity_type(subj),
                            predicate=predicate,
                            object=obj,
                            object_type=infer_entity_type(obj),
                            confidence=confidence,
                            source_page=page_num,
                            evidence=sentence[:160],
                            extractor=self.name,
                        )
                    )
        return _deduplicate_triples(triples)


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


def _parse_triples_json(content: str, extractor_name: str) -> list[Triple]:
    candidate = content.strip()
    fence_match = _JSON_FENCE_RE.search(candidate)
    if fence_match:
        candidate = fence_match.group(1).strip()
    parsed = json.loads(candidate)
    items = parsed.get("triples", parsed) if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        raise ValueError("LLM triple output must be a JSON list or {'triples': [...]}.")

    triples: list[Triple] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        subj = str(item.get("subject", "")).strip()
        pred = str(item.get("predicate", "")).strip().upper().replace(" ", "_")
        obj = str(item.get("object", "")).strip()
        if not subj or not pred or not obj:
            continue
        raw_page = item.get("source_page")
        page_num = int(raw_page) if isinstance(raw_page, (int, float)) else None
        raw_conf = item.get("confidence", 0.85)
        conf = float(raw_conf) if isinstance(raw_conf, (int, float)) else 0.85
        triples.append(
            Triple(
                subject=subj,
                subject_type=str(item.get("subject_type") or infer_entity_type(subj)),
                predicate=pred,
                object=obj,
                object_type=str(item.get("object_type") or infer_entity_type(obj)),
                confidence=max(0.0, min(1.0, conf)),
                source_page=page_num,
                evidence=str(item.get("evidence", ""))[:160],
                extractor=extractor_name,
            )
        )
    return _deduplicate_triples(triples)


class OpenAICompatibleTripleExtractor(TripleExtractor):
    """OpenAI-compatible Chat Completions adapter with optional rule-based fallback."""

    name = "openai-compatible"

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 60.0,
        fallback: TripleExtractor | None = None,
        transport: TransportFn | None = None,
    ) -> None:
        raw_base = base_url or os.getenv("LLM_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        self.base_url = raw_base.rstrip("/")
        self.api_key = api_key if api_key is not None else (os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or "")
        self.model = model or os.getenv("LLM_MODEL") or os.getenv("OPENAI_MODEL") or "gpt-4o-mini"
        self.timeout = timeout
        self.fallback = fallback
        self._transport = transport or _default_http_json_post

    @property
    def endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    def extract(self, text: str) -> list[Triple]:
        if not self.api_key and self._transport is _default_http_json_post:
            if self.fallback is not None:
                return self.fallback.extract(text)
            raise RuntimeError("No LLM API key configured (set LLM_API_KEY or OPENAI_API_KEY).")

        system_prompt = (
            "Extract factual knowledge-graph triples from the document. "
            "Return strict JSON: {\"triples\": [{\"subject\": \"...\", \"subject_type\": \"...\", "
            "\"predicate\": \"USES|DEPLOYED_ON|EXPORTS_TO|STORED_IN|SUPPORTS|PERFORMS|BELONGS_TO\", "
            "\"object\": \"...\", \"object_type\": \"...\", \"confidence\": 0.9, "
            "\"source_page\": 1, \"evidence\": \"...\"}]}. "
            "No commentary outside JSON."
        )
        payload = {
            "model": self.model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text[:16000]},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            response = self._transport(self.endpoint, payload, headers, self.timeout)
            content = response["choices"][0]["message"]["content"]
            return _parse_triples_json(str(content), self.name)
        except (urllib.error.URLError, KeyError, IndexError, ValueError, json.JSONDecodeError, RuntimeError) as exc:
            if self.fallback is not None:
                return self.fallback.extract(text)
            raise RuntimeError(f"OpenAI-compatible triple extraction failed: {exc}") from exc


def export_jsonl(triples: Sequence[Triple], path: str | Path) -> Path:
    """Export triples as UTF-8 JSONL."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(t.to_dict(), ensure_ascii=False) for t in triples]
    out.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return out


def export_graphml(triples: Sequence[Triple], path: str | Path) -> Path:
    """Export triples as standard GraphML XML (compatible with NetworkX/Gephi/yEd)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    ns = "http://graphml.graphdrawing.org/xmlns"
    ET.register_namespace("", ns)
    root = ET.Element(f"{{{ns}}}graphml")

    keys = [
        ("d0", "node", "label", "string"),
        ("d1", "node", "entity_type", "string"),
        ("d2", "edge", "predicate", "string"),
        ("d3", "edge", "confidence", "double"),
        ("d4", "edge", "source_page", "int"),
        ("d5", "edge", "evidence", "string"),
        ("d6", "edge", "extractor", "string"),
    ]
    for key_id, target, attr_name, attr_type in keys:
        ET.SubElement(
            root,
            f"{{{ns}}}key",
            {"id": key_id, "for": target, "attr.name": attr_name, "attr.type": attr_type},
        )

    graph = ET.SubElement(root, f"{{{ns}}}graph", {"id": "omnidocs_kg", "edgedefault": "directed"})

    node_ids: dict[str, str] = {}

    def ensure_node(name: str, entity_type: str) -> str:
        norm = name.lower()
        if norm in node_ids:
            return node_ids[norm]
        node_id = f"n{len(node_ids) + 1}"
        node_ids[norm] = node_id
        node_el = ET.SubElement(graph, f"{{{ns}}}node", {"id": node_id})
        d0 = ET.SubElement(node_el, f"{{{ns}}}data", {"key": "d0"})
        d0.text = name
        d1 = ET.SubElement(node_el, f"{{{ns}}}data", {"key": "d1"})
        d1.text = entity_type
        return node_id

    for idx, triple in enumerate(triples, start=1):
        src_id = ensure_node(triple.subject, triple.subject_type)
        dst_id = ensure_node(triple.object, triple.object_type)
        edge_el = ET.SubElement(graph, f"{{{ns}}}edge", {"id": f"e{idx}", "source": src_id, "target": dst_id})
        ET.SubElement(edge_el, f"{{{ns}}}data", {"key": "d2"}).text = triple.predicate
        ET.SubElement(edge_el, f"{{{ns}}}data", {"key": "d3"}).text = f"{triple.confidence:.4f}"
        if triple.source_page is not None:
            ET.SubElement(edge_el, f"{{{ns}}}data", {"key": "d4"}).text = str(triple.source_page)
        ET.SubElement(edge_el, f"{{{ns}}}data", {"key": "d5"}).text = triple.evidence
        ET.SubElement(edge_el, f"{{{ns}}}data", {"key": "d6"}).text = triple.extractor

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(out, encoding="utf-8", xml_declaration=True)
    return out


def _cypher_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    return f"'{escaped}'"


def export_cypher(
    triples: Sequence[Triple],
    path: str | Path,
    *,
    jsonl_filename: str = "triples.jsonl",
) -> Path:
    """Export standalone Neo4j Community Cypher MERGE script + APOC JSONL reference."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    lines = [
        "// OmniDocs Knowledge Graph import script for Neo4j 5 Community",
        "// 1) Schema constraints & index",
        "CREATE CONSTRAINT entity_name_unique IF NOT EXISTS FOR (e:Entity) REQUIRE e.name IS UNIQUE;",
        "CREATE INDEX entity_type_idx IF NOT EXISTS FOR (e:Entity) ON (e.entity_type);",
        "",
        f"// Optional APOC JSONL import (requires APOC plugin and {jsonl_filename} in Neo4j import/):",
        f"// CALL apoc.load.json('file:///{jsonl_filename}') YIELD value AS row",
        "// MERGE (s:Entity {name: row.subject}) SET s.entity_type = row.subject_type",
        "// MERGE (o:Entity {name: row.object}) SET o.entity_type = row.object_type",
        "// MERGE (s)-[r:RELATION {type: row.predicate}]->(o)",
        "// SET r.confidence = row.confidence, r.source_page = row.source_page, r.evidence = row.evidence;",
        "",
        "// 2) Standalone pure-Cypher batch MERGE (works without APOC):",
    ]

    if not triples:
        lines.append("// (no triples extracted)")
    else:
        lines.append("UNWIND [")
        for idx, t in enumerate(triples):
            page_lit = "null" if t.source_page is None else str(t.source_page)
            comma = "," if idx < len(triples) - 1 else ""
            lines.append(
                "  {"
                f"subject: {_cypher_str(t.subject)}, "
                f"subject_type: {_cypher_str(t.subject_type)}, "
                f"predicate: {_cypher_str(t.predicate)}, "
                f"object: {_cypher_str(t.object)}, "
                f"object_type: {_cypher_str(t.object_type)}, "
                f"confidence: {t.confidence:.4f}, "
                f"source_page: {page_lit}, "
                f"evidence: {_cypher_str(t.evidence)}, "
                f"extractor: {_cypher_str(t.extractor)}"
                f"}}{comma}"
            )
        lines.extend(
            [
                "] AS row",
                "MERGE (s:Entity {name: row.subject})",
                "ON CREATE SET s.entity_type = row.subject_type",
                "MERGE (o:Entity {name: row.object})",
                "ON CREATE SET o.entity_type = row.object_type",
                "MERGE (s)-[r:RELATION {type: row.predicate}]->(o)",
                "SET r.confidence = row.confidence,",
                "    r.source_page = row.source_page,",
                "    r.evidence = row.evidence,",
                "    r.extractor = row.extractor;",
                "",
                "// 3) Quick verification",
                "MATCH (s:Entity)-[r:RELATION]->(o:Entity)",
                "RETURN s.name AS subject, r.type AS predicate, o.name AS object, r.source_page AS page",
                "ORDER BY page, subject;",
            ]
        )

    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out
