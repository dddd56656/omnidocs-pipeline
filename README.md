# omnidocs-pipeline

智能文档结构化、超长文本 Diff 清洗与知识图谱三元组导出流水线（纯 Python 核心 + 可选 PDF / OCR / VLM / Celery / Neo4j 扩展）。

> [!NOTE]
> **单机已验证 vs 多服务蓝图边界**：PDF 逐页提取（`pypdf`）、SHA-256 缓存清单、低文本与嵌入图片检测、MockOCR 回退、结构化 Markdown 导出、滑动窗口去模板与增量 Diff 清洗、离线双语三元组提取与 JSONL/GraphML/Cypher 导出均已在 Python 3.11.5 单机直接跑通；Redis + Celery OCR Worker + Neo4j 5 Community 容器编排位于 [`deploy/`](deploy/)，未在本机拉起外部容器。

## 核心能力

| 模块 | 文件 | 职责与实现亮点 |
| --- | --- | --- |
| PDF 提取与缓存 | [`omnidocs/pdf_extractor.py`](omnidocs/pdf_extractor.py) | 基于 `pypdf` 逐页提取正文与大纲目录，自动识别低文本/疑似纯图页，记录嵌入图片尺寸与 SHA-256 摘要，维护 `manifest.json` 缓存清单支持命中跳过与 `--force` 强刷 |
| OCR / VLM 适配 | [`omnidocs/ocr_adapter.py`](omnidocs/ocr_adapter.py) | 统一 `OCRAdapter` 接口：内置 `MockOCRAdapter`（单机/CI 回退）、`TesseractOCRAdapter`、`PaddleOCRAdapter`（懒加载）、`MiniCPMVHttpAdapter`（OpenAI Vision 兼容 HTTP） |
| Markdown 结构化 | [`omnidocs/md_structurer.py`](omnidocs/md_structurer.py) | 纯标准库输出 YAML frontmatter + `## 第 N 页` 锚点，自动规整标题、列表、GFM 表格、围栏代码块（含语言推断）与图片/低文本提示 |
| 长文本清洗与 Diff | [`omnidocs/diff_cleaner.py`](omnidocs/diff_cleaner.py) | NFKC/零宽字符归一化、页码与日期掩码哈希、跨页滑动窗口页眉/页脚/模板剔除、精确重复行去重、有界滑动窗口近似重复段落去重、`difflib.unified_diff` 增量更新报告 |
| 三元组与图谱导出 | [`omnidocs/triple_extractor.py`](omnidocs/triple_extractor.py) | 离线中英双语规则提取器 + 可插拔 OpenAI 兼容 LLM 适配器（失败可回退规则）；支持导出 JSONL、GraphML（XML）与无插件纯 Cypher `UNWIND ... MERGE` 脚本 |
| 合成样例与 CLI | [`omnidocs/sample_builder.py`](omnidocs/sample_builder.py) / [`omnidocs/cli.py`](omnidocs/cli.py) | 纯 Python 生成 3 页合成 PDF（含 1 个纯图低文本页），零版权风险；提供 `extract` / `clean-diff` / `triples` / `demo` 子命令 |

## 架构总览

```mermaid
flowchart LR
    PDF["PDF / 文本修订版"] --> EXT["pdf_extractor.py<br/>pypdf + SHA-256 缓存"]
    EXT -->|"低文本页"| OCR["ocr_adapter.py<br/>Mock / Tesseract / PaddleOCR / MiniCPM-V"]
    OCR --> EXT
    EXT --> MD["md_structurer.py<br/>YAML + ## 第 N 页"]
    MD --> CLEAN["diff_cleaner.py<br/>归一化哈希 + 滑动窗口去模板 + difflib"]
    CLEAN --> KG["triple_extractor.py<br/>规则 / OpenAI 兼容 LLM"]
    KG --> JSONL["triples.jsonl"]
    KG --> GRAPHML["triples.graphml"]
    KG --> CYPHER["triples.cypher"]
```

## 快速开始

### 环境依赖

- Python `>= 3.10`（已在 Python `3.11.5` 实测）
- 核心清洗 / Markdown 结构化 / 规则三元组提取：**纯标准库，零外部强依赖**
- PDF 提取与 `demo`：仅需 `pypdf`（`pip install -e ".[pdf]"`；可选 `Pillow` 读取额外图像格式尺寸）

### 一键运行端到端演示

```bash
python -m pip install -e ".[pdf]"
python -m omnidocs.cli demo --out-dir demo_output
```

### 常用 CLI 命令

```bash
# 1) 逐页提取 PDF 为结构化 Markdown（二次运行命中 SHA-256 缓存）
python -m omnidocs.cli extract samples/sample_knowledge.pdf \
  --out-md demo_output/out.md \
  --cache-dir .omnidocs_cache \
  --extract-images demo_output/images \
  --ocr mock

# 2) 超长文本去模板 + 去重 + 增量 Diff 报告
python -m omnidocs.cli clean-diff samples/sample_doc_v1.txt samples/sample_doc_v2.txt \
  --out-md demo_output/diff_report.md \
  --out-cleaned demo_output/cleaned_v2.md \
  --out-json demo_output/diff_summary.json

# 3) 提取知识图谱三元组并导出 JSONL / GraphML / Cypher
python -m omnidocs.cli triples demo_output/cleaned_v2.md \
  --out-dir demo_output \
  --extractor rule
```

切换 OpenAI 兼容大模型（DeepSeek / vLLM / Ollama）提取三元组、以及 Tesseract / PaddleOCR / MiniCPM-V 与 Docker Compose 部署步骤，见 [`docs/ARCHITECTURE_AND_STEPS.md`](docs/ARCHITECTURE_AND_STEPS.md)。

## 已验证运行结果（2026-12-18，Python 3.11.5 + pypdf 5.3.0）

### 单元测试（`unittest`，兼容 `pytest`）

```text
python -m unittest discover -s tests -v
...
Ran 15 tests in 1.299s

OK
```

覆盖范围：合成 PDF 提取与低文本纯图页检测、嵌入图片保存、SHA-256 缓存 miss/hit/force、Mock/Tesseract/PaddleOCR/MiniCPM-V 适配与 HTTP 载荷校验、Markdown frontmatter/标题/列表/GFM 表格/代码块推断、归一化与页码掩码哈希、滑动窗口页眉页脚剔除与精确/近似去重、中英双语规则与 Mock OpenAI 三元组抽取、JSONL/GraphML XML/Cypher 转义校验、CLI 全部 4 个子命令及 `deploy/celery_worker.py` 同步回退入口。

### 端到端 Demo 输出摘要（`python -m omnidocs.cli demo --out-dir demo_output`）

```json
{
  "pdf": {
    "file": "sample_knowledge.pdf",
    "sha256_prefix": "9d312c6350860f8c",
    "pages": 3,
    "chars_total": 919,
    "low_text_pages": [3],
    "image_count": 1,
    "first_run_cache_hit": false,
    "second_run_cache_hit": true
  },
  "clean_diff": {
    "boilerplate_removed_v1": 16,
    "boilerplate_removed_v2": 16,
    "exact_duplicates_removed_v2": 2,
    "near_duplicates_removed_v2": 0,
    "added_lines": 9,
    "removed_lines": 0,
    "hunks_count": 3,
    "similarity_ratio": 0.88
  },
  "triples": {
    "count": 16,
    "sample": [
      "(OmniDocs流水线) -[USES]-> (pypdf)",
      "(文本清洗器) -[USES]-> (difflib)",
      "(清洗器) -[USES]-> (滑动窗口算法)",
      "(增量Diff报告) -[EXPORTS_TO]-> (Markdown与JSON)",
      "(OmniDocs流水线) -[USES]-> (OCR适配器)"
    ]
  }
}
```

> **说明**：`samples/sample_knowledge.pdf` 使用标准 Helvetica 字体纯 Python 生成（ASCII 正文 + 2x2 嵌入图片页），确保跨平台无字体依赖提取；中文页眉/页脚/表格清洗与中英双语三元组抽取由 `samples/sample_doc_v1.txt` 与 `samples/sample_doc_v2.txt` 完整验证（4 页 × 2 行页眉 + 4 页 × 2 行页脚 = 精确剔除 16 行模板）。

## 目录结构

```text
omnidocs-pipeline/
├── .github/workflows/ci.yml      # GitHub Actions CI（Python 3.11/3.12）
├── deploy/
│   ├── Dockerfile                # Python 3.11 + Tesseract 可选镜像
│   ├── docker-compose.yml        # Redis 7 + Celery OCR Worker + Neo4j 5 Community
│   ├── celery_worker.py          # 异步任务蓝图 + 同步可测入口
│   └── neo4j_import.cypher       # 约束/索引 + APOC/CSV/验证查询模板
├── docs/
│   └── ARCHITECTURE_AND_STEPS.md # 架构图、单机 vs 多服务边界与部署步骤
├── omnidocs/                     # 核心 Python 包
├── samples/                      # 无版权合成文本与生成 PDF 样例
├── tests/test_omnidocs.py        # unittest / pytest 兼容测试套件
├── pyproject.toml
├── LICENSE                       # MIT License (2026 苏炜炜)
└── README.md
```

## 开源协议

[MIT License](LICENSE) © 2026 苏炜炜
