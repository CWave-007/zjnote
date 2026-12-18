"""Library 本地科研知识库 —— 公共工具模块。

所有 kb 工具共享：路径解析、JSON/元数据读写、领域注册表、网关嵌入调用。
规范真源：docs/2026-10-14-知识库架构规范.md（v1.0 冻结）。
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------

# ROOT 由脚本所在位置推断：<ROOT>/scripts/common.py
ROOT = Path(__file__).resolve().parent.parent

def _data_home() -> Path:
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base)
    return Path.home() / ".local" / "share"

INDEX_DIR = _data_home() / "Library" / "index"
INDEX_DB = INDEX_DIR / "kb.sqlite"

PAPERS_DIR = ROOT / "papers"
CODE_DIR = ROOT / "code"
DOMAINS_DIR = ROOT / "domains"
BIB_DIR = ROOT / "bib"
NOTES_DIR = ROOT / "notes"
MEMORY_DIR = ROOT / "memory"

# ---------------------------------------------------------------------------
# JSON 读写
# ---------------------------------------------------------------------------

def load_json(path: Path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8"))

def save_json(path: Path, obj) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

# ---------------------------------------------------------------------------
# frontmatter
# ---------------------------------------------------------------------------

_FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.S)

def split_frontmatter(text: str):
    m = _FM_RE.match(text)
    if not m:
        return {}, text
    return _parse_fm(m.group(1)), m.group(2)

def _parse_fm(block: str) -> dict:
    # 极简 YAML 子集：key: value + 缩进 metadata: 映射。足够本库使用。
    out = {}
    cur = None
    for line in block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if ":" not in line:
            continue
        key, _, val = line.strip().partition(":")
        key = key.strip()
        val = val.strip()
        if indent == 0:
            if val == "":
                cur = key
                out[cur] = {}
            else:
                out[key] = val
                cur = None
        else:
            if cur is not None:
                out[cur][key] = val
    return out

# ---------------------------------------------------------------------------
# 领域注册表
# ---------------------------------------------------------------------------

def load_domains() -> list[dict]:
    reg = DOMAINS_DIR / "registry.md"
    text = reg.read_text(encoding="utf-8") if reg.exists() else ""
    _, body = split_frontmatter(text)
    domains = []
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("|") or "slug" in line or set(line) <= set("|-: "):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 2:
            continue
        domains.append({"slug": cells[0].strip("`"), "name": cells[1], "aliases": cells[2], "created": cells[3] if len(cells) > 3 else ""})
    return domains

# ---------------------------------------------------------------------------
# 论文遍历
# ---------------------------------------------------------------------------

def iter_papers():
    """产出 (domain, paper_dir, meta_dict)。"""
    if not PAPERS_DIR.exists():
        return
    for dom in sorted(PAPERS_DIR.iterdir()):
        if not dom.is_dir():
            continue
        for paper in sorted(dom.iterdir()):
            if not paper.is_dir():
                continue
            meta = load_json(paper / "meta.json")
            if meta is None:
                continue
            yield dom.name, paper, meta

def paper_dir(domain: str, pid: str) -> Path:
    return PAPERS_DIR / domain / pid

# ---------------------------------------------------------------------------
# 网关嵌入（D4：POST /embeddings, model=bge-m3）
# ---------------------------------------------------------------------------

def script_config_path() -> Path:
    return ROOT / "scripts" / "config.json"

def gateway_config() -> dict:
    """解析网关配置：环境变量 > scripts/config.json > opencode.json。"""
    base = os.environ.get("KB_GATEWAY_BASE")
    key = os.environ.get("KB_GATEWAY_KEY") or os.environ.get("KB_API_KEY")
    model = os.environ.get("KB_EMBED_MODEL", "bge-m3")
    if base and key:
        return {"base": base, "key": key, "model": model}
    local = script_config_path()
    cfg = load_json(local, {}) or {}
    if cfg.get("base") and cfg.get("key"):
        return {"base": cfg["base"], "key": cfg["key"], "model": cfg.get("model", model)}
    # 回退：读 opencode 配置中的 provider
    oc = Path.home() / ".config" / "opencode" / "opencode.json"
    if oc.exists():
        d = load_json(oc, {})
        provs = d.get("provider", {})
        for _, p in provs.items():
            opts = p.get("options", {})
            if opts.get("baseURL") and opts.get("apiKey"):
                return {"base": opts["baseURL"], "key": opts["apiKey"], "model": model}
    raise RuntimeError("未找到网关配置；请设置 KB_GATEWAY_BASE/KB_GATEWAY_KEY 或 scripts/config.json")

def embed(texts, model=None, timeout=60):
    """调用网关嵌入。成功返回 list[list[float]]；失败抛异常（调用方决定降级）。"""
    if isinstance(texts, str):
        texts = [texts]
    cfg = gateway_config()
    payload = json.dumps({"model": model or cfg["model"], "input": texts}).encode("utf-8")
    req = urllib.request.Request(cfg["base"].rstrip("/") + "/embeddings", data=payload, method="POST")
    req.add_header("Authorization", "Bearer " + cfg["key"])
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    rows = sorted(d["data"], key=lambda x: x["index"])
    return [row["embedding"] for row in rows]

def embeddings_available():
    try:
        vecs = embed(["ping"])
        return len(vecs) == 1
    except Exception:
        return None