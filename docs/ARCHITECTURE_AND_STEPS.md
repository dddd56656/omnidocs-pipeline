# OmniDocs Pipeline 架构说明与部署步骤

本文档明确区分**单机可直接验证的核心链路**与**多服务容器化扩展蓝图**，确保每一条命令、每一项能力都可复核、无夸大。

## 1. 数据流与模块职责

```mermaid
flowchart LR
    PDF["PDF 文件"] --> EXT["pdf_extractor.py<br/>(pypdf + SHA-256 缓存)"]
    EXT -->|"低文本 / 纯图页"| OCR["ocr_adapter.py<br/>(Mock / Tesseract / PaddleOCR / MiniCPM-V)"]
    OCR --> EXT
    EXT --> MD["md_structurer.py<br/>(YAML Frontmatter + ## 第 N 页)"]
    MD --> CLEAN["diff_cleaner.py<br/>(归一化哈希 + 滑动窗口去模板 + difflib Diff)"]
    CLEAN --> KG["triple_extractor.py<br/>(规则提取 / OpenAI 兼容 LLM)"]
    KG --> OUT1["triples.jsonl"]
    KG --> OUT2["triples.graphml"]
    KG --> OUT3["triples.cypher (Neo4j)"]

    EXT -.->|"多机异步可选"| CELERY["deploy/celery_worker.py + Redis"]
    OUT3 -.->|"多服务可选"| NEO4J["Neo4j 5 Community"]
```

## 2. 单机运行 vs 多服务部署边界

| 能力模块 | 单机直接运行（本机已验证） | 多服务部署（蓝图已提供，未在本机拉起容器） | 说明 |
| --- | --- | --- | --- |
| PDF 逐页文本提取 & 嵌入图片元数据 | `pypdf` 本地同步执行 | Celery Worker 并行分片 | 无硬依赖除 PDF 模式需 `pypdf` |
| SHA-256 缓存清单 (`manifest.json`) | 本地文件系统目录 | 共享卷 / 对象存储 | 同一文件同参数二次执行直接命中缓存 |
| 低文本 / 扫描页 OCR 回退 | `MockOCRAdapter` / 本机 Tesseract | PaddleOCR GPU 容器 / MiniCPM-V HTTP 推理服务 | 接口统一为 `OCRAdapter` |
| Markdown 结构化导出 | 纯 Python 标准库 | 无需独立服务 | 自动识别标题、列表、表格、代码块与图片提示 |
| 超长文本去模板 / 去重 / Diff 摘要 | 纯 Python 标准库 | 无需独立服务 | 支持 `## 第 N 页`、`=== PAGE N ===`、`\f` 分页 |
| 三元组提取与图谱导出 | 离线双语规则提取器 + JSONL/GraphML/Cypher | OpenAI 兼容远程 LLM（或本地 Ollama/vLLM） | 离线或接口失败可配置回退规则引擎 |
| 异步任务队列 | `run_extract_pipeline_sync()` 同步调用 | Redis 7 + Celery 5 Worker | 见 `deploy/docker-compose.yml` |
| 图数据库持久化与查询 | 导出可独立执行的纯 Cypher `MERGE` 脚本 | Neo4j 5 Community 容器 | 支持纯 Cypher / APOC JSONL / CSV 三种导入路径 |

## 3. 单机从零运行步骤

### 3.1 安装依赖

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate

# 仅运行 clean-diff / triples 纯标准库能力可跳过 pypdf；运行 PDF 提取与 demo 需安装 pypdf：
pip install -e ".[pdf]"
```

### 3.2 一键运行端到端演示

```bash
python -m omnidocs.cli demo --out-dir demo_output
```

产物清单：
- `demo_output/sample_knowledge.md`：带 YAML frontmatter、`## 第 N 页` 锚点、表格、代码块、图片提示与第 3 页 MockOCR 补全结果的结构化 Markdown。
- `demo_output/cache/manifest.json`：SHA-256 缓存清单（`demo` 内部连续执行两次，第二次命中缓存）。
- `demo_output/images/`：第 3 页提取出的嵌入图片文件。
- `demo_output/cleaned_v2.md`：去除跨页页眉/页脚/页码模板及重复行/段落后的清洗文本。
- `demo_output/diff_report.md` 与 `demo_output/diff_summary.json`：`difflib` 增量 Diff 报告与统计。
- `demo_output/triples.jsonl` / `triples.graphml` / `triples.cypher`：三种知识图谱导出格式。

### 3.3 分步 CLI 调用

```bash
# 1) PDF 提取（可加 --ocr tesseract/paddle/minicpmv --allow-mock-fallback）
python -m omnidocs.cli extract samples/sample_knowledge.pdf \
  --out-md demo_output/out.md \
  --cache-dir .omnidocs_cache \
  --extract-images demo_output/images \
  --ocr mock

# 2) 长文本清洗 + 增量 Diff
python -m omnidocs.cli clean-diff samples/sample_doc_v1.txt samples/sample_doc_v2.txt \
  --out-md demo_output/diff_report.md \
  --out-cleaned demo_output/cleaned_v2.md \
  --out-json demo_output/diff_summary.json

# 3) 三元组抽取（离线规则或 OpenAI 兼容端点）
python -m omnidocs.cli triples demo_output/cleaned_v2.md \
  --out-dir demo_output \
  --extractor rule
```

## 4. 切换真实 OCR / VLM 后端

### 4.1 Tesseract（CPU 离线）

1. 安装系统二进制（Ubuntu: `sudo apt-get install tesseract-ocr tesseract-ocr-chi-sim`；Windows 安装后加入 `PATH`）。
2. 执行时加 `--ocr tesseract`。

### 4.2 PaddleOCR（本地 Python 推理）

1. 安装：`pip install -e ".[ocr]"`（GPU 环境按 PaddlePaddle 官方文档选择对应 wheel）。
2. 执行时加 `--ocr paddleocr`。

### 4.3 MiniCPM-V（OpenAI Vision 兼容 HTTP）

```bash
export MINICPMV_ENDPOINT="http://127.0.0.1:8000/v1/chat/completions"
export MINICPMV_MODEL="openbmb/MiniCPM-V-2_6"
export MINICPMV_API_KEY="optional-local-key"
python -m omnidocs.cli extract path/to/scanned.pdf --out-md out.md --ocr minicpmv
```

## 5. 切换 OpenAI 兼容 LLM 三元组提取

```bash
export LLM_BASE_URL="https://api.deepseek.com/v1"   # 或本地 Ollama: http://127.0.0.1:11434/v1
export LLM_API_KEY="your_api_key"
export LLM_MODEL="deepseek-chat"
python -m omnidocs.cli triples demo_output/cleaned_v2.md --out-dir demo_output --extractor openai
```

如未配置 `LLM_API_KEY` 或请求异常，默认会回退至离线 `RuleTripleExtractor`；加 `--no-fallback` 可改为严格报错退出。

## 6. 多服务 Docker Compose 部署（Redis + Celery + Neo4j）

> [!NOTE]
> `deploy/docker-compose.yml` 面向具备 Docker Engine 与 Compose v2 的独立部署机；仓库核心测试与 `demo` 不依赖这些容器。

```bash
# 1) 启动 Redis、Celery OCR Worker 与 Neo4j 5 Community
NEO4J_AUTH=neo4j/请替换为强密码 docker compose -f deploy/docker-compose.yml up -d --build

# 2) 查看服务健康状态
docker compose -f deploy/docker-compose.yml ps

# 3) 将生成的 Cypher 导入 Neo4j（无需 APOC 插件）
docker exec -i omnidocs-neo4j cypher-shell -u neo4j -p '请替换为强密码' < demo_output/triples.cypher

# 4) 或参考 deploy/neo4j_import.cypher 使用 APOC JSONL / LOAD CSV 导入
```

## 7. 已知边界与设计取舍

1. **样例 PDF 编码**：内置 `samples/sample_knowledge.pdf` 由 `omnidocs/sample_builder.py` 纯 Python 生成，使用标准 Type1 Helvetica 字体，因此 PDF 正文采用 ASCII 英文以保证无字体依赖跨平台 100% 正确提取；中文长文本清洗、表格、重复模板与中英双语三元组抽取由 `samples/sample_doc_v1.txt` / `sample_doc_v2.txt` 完整覆盖。
2. **规则提取器定位**：离线 `RuleTripleExtractor` 保证零 API 成本与可复现测试，适合作为基线与回退层；面对开放域复杂长难句时应切换至 `OpenAICompatibleTripleExtractor` 并辅以人工抽检。
3. **无外部数据库依赖**：单机测试与 CI 不启动 Redis/Neo4j/VLM 推理服务，外部 HTTP 适配通过可注入 `transport` 在单元测试中验证请求体构造与响应解析。
