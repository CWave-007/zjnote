"""文件真源读写：papers/<domain>/<id>/{meta.json, note.md, ref.bib, paper.pdf, annotations.md}。

纪律（沿用 v0.1 规范）：
- meta.json 是书目与策展字段的唯一载体；本模块只做读写，不做联网补齐。
- 一律原子写（tmp + os.replace），避免中途断电留下半截文件。
- 用户字段（status/rating/tags/added）永不被本模块覆盖。
"""
from __future__ import annotations

import json
import threading
import os
import re
from collections.abc import Iterator
from pathlib import Path

from labs_core.config import Settings

NOTE_SECTIONS = ["TL;DR", "核心贡献", "方法", "结果", "与我的方向的关系", "存疑与局限", "可复用点"]

# 允许出现在 chunk 引用键里的引文标记
RE_CIT = re.compile(r"\[\[@([^\]]+)\]\]")


# ---------------------------------------------------------------------------
# 原子写
# ---------------------------------------------------------------------------

def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # v1.21.0（R20-①）：唯一临时名（同 settings_store：固定 `.tmp` 会让并发写互相踩）
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_json(path: Path, obj, *, indent: int = 2, newline: bool = True) -> None:
    """原子写 JSON。`indent`/`newline` 默认值 = 旧行为（2 空格 + 末尾换行），
    需要"逐字节保持原样"的调用点（例如真源 meta.json 原本用 indent=1 且无末尾换行）
    显式传参即可（F-12：把散落的 `write_text(json.dumps(...))` 收敛到这里）。"""
    body = json.dumps(obj, ensure_ascii=False, indent=indent)
    atomic_write(path, body + ("\n" if newline else ""))


def load_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


# ---------------------------------------------------------------------------
# 论文遍历
# ---------------------------------------------------------------------------

def iter_documents(settings: Settings) -> Iterator[tuple[str, Path, dict]]:
    """产出 (domain, paper_dir, meta)。meta.json 缺失的目录跳过。"""
    papers = settings.papers_dir
    if not papers.is_dir():
        return
    for dom in sorted(papers.iterdir()):
        if not dom.is_dir():
            continue
        for pdir in sorted(dom.iterdir()):
            if not pdir.is_dir():
                continue
            meta = load_json(pdir / "meta.json")
            if isinstance(meta, dict):
                yield dom.name, pdir, meta


def doc_id(domain: str, paper_id: str) -> str:
    return f"{domain}/{paper_id}"


def split_doc_id(value: str) -> tuple[str, str]:
    domain, _, pid = (value or "").partition("/")
    return domain, pid


def _safe_component(value: str, *, name: str = "id") -> str:
    """校验单段路径组件（domain / paper_id / 文件名），拒绝目录逃逸。

    v1.50.0（F11）：doc_id 来自 HTTP query/path，旧实现直接 `papers_dir / domain / pid`，
    `../`、反斜杠分隔符、绝对路径都可能逃出库根。这里统一拒绝；合法 ID 逐字不变。
    """
    v = str(value or "").strip()
    if not v or v in (".", "..") or "\x00" in v:
        raise ValueError(f"非法 {name}")
    if v.startswith(("/", "\\")) or ":" in v or "/" in v or "\\" in v:
        raise ValueError(f"非法 {name}: {v[:80]}")
    if v in (".", "..") or any(part in (".", "..") for part in v.split("/")):
        raise ValueError(f"非法 {name}: {v[:80]}")
    return v


def paper_dir(settings: Settings, domain: str, paper_id: str) -> Path:
    domain = _safe_component(domain, name="domain")
    paper_id = _safe_component(paper_id, name="paper_id")
    root = Path(settings.papers_dir).resolve()
    cand = (root / domain / paper_id).resolve()
    if root != cand and root not in cand.parents:
        raise ValueError("doc_id 超出 papers 根目录")
    return cand


def pdf_path(settings: Settings, domain: str, paper_id: str, meta: dict | None = None) -> Path | None:
    pdir = paper_dir(settings, domain, paper_id)
    meta = meta if meta is not None else (load_json(pdir / "meta.json", {}) or {})
    raw = (meta.get("pdf") or "").strip() or "paper.pdf"
    # meta 也可能被外部编辑：只接受 basename，拒绝 ../ 或绝对路径。
    name = Path(raw.replace("\\", "/")).name
    if not name or name in (".", ".."):
        name = "paper.pdf"
    p = pdir / name
    try:
        p = p.resolve()
        if pdir != p and pdir not in p.parents:
            raise ValueError("pdf 路径逃出论文目录")
    except OSError:
        pass
    if p.exists():
        return p
    cands = sorted(pdir.glob("*.pdf"))
    return cands[0] if cands else None


# ---------------------------------------------------------------------------
# note.md 小节
# ---------------------------------------------------------------------------

def note_sections(text: str) -> dict[str, str]:
    """把 note.md 的 `## 标题` 小节切成 {标题: 正文}（保留原始换行）。"""
    out: dict[str, str] = {}
    if not text:
        return out
    cur = None
    buf: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^#{2,3}\s+(.+?)\s*$", line)
        if m:
            if cur:
                out[cur] = "\n".join(buf).strip()
            cur = m.group(1).strip()
            buf = []
        elif cur:
            buf.append(line)
    if cur:
        out[cur] = "\n".join(buf).strip()
    return out


def section(text: str, names: list[str]) -> str:
    secs = note_sections(text)
    for n in names:
        for k, v in secs.items():
            if k.lower() == n.lower():
                return v
    return ""


def clean_section(body: str, limit: int | None = None) -> str:
    """压成单行、去代码围栏与多余空白。"""
    if not body:
        return ""
    body = re.sub(r"```[\s\S]*?```", " ", body)
    body = re.sub(r"^\s*[-*]\s+", "", body, flags=re.M)
    body = re.sub(r"\s*\n\s*", " ", body).strip()
    if limit and len(body) > limit:
        body = body[: limit - 1].rstrip("，。；、 ") + "…"
    return body


# ---------------------------------------------------------------------------
# 用户笔记的 md 落盘（与 SQLite 双向）
# ---------------------------------------------------------------------------

ANNO_BEGIN = "<!-- zjnote:notes:begin -->"
ANNO_END = "<!-- zjnote:notes:end -->"


def render_annotations(entries: list[dict]) -> str:
    lines = [ANNO_BEGIN, "# 我的标注（zjnote 生成，可手改；改后运行 `zjnote notes sync`）", ""]
    for e in entries:
        anchor = ""
        if e.get("kind") == "excerpt" and e.get("page"):
            anchor = f" — p.{e['page']}"
        quote = e.get("quote") or ""
        head = f"## [{e.get('kind','note')}] {e.get('created_at','')}{anchor}"
        lines.append(head)
        if quote:
            lines.append("")
            lines.append("> " + quote.replace("\n", "\n> "))
        lines.append("")
        lines.append(e.get("content", ""))
        lines.append("")
        lines.append(f"<!-- zjnote:note_id={e.get('note_id','')} -->")
        lines.append("")
    lines.append(ANNO_END)
    return "\n".join(lines) + "\n"


def parse_annotations(text: str) -> list[dict]:
    """从 annotations.md 解析回笔记（宽容：缺标记也尽量取正文）。"""
    if not text:
        return []
    body = text
    if ANNO_BEGIN in text and ANNO_END in text:
        body = text.split(ANNO_BEGIN, 1)[1].split(ANNO_END, 1)[0]
    entries: list[dict] = []
    chunks = re.split(r"^##\s+", body, flags=re.M)[1:]
    for ch in chunks:
        lines = ch.splitlines()
        header = lines[0] if lines else ""
        m = re.match(r"\[(excerpt|note)\]\s*(\S*)(?:\s*—\s*p\.(\d+))?", header)
        kind = m.group(1) if m else "note"
        created = m.group(2) if m else ""
        page = int(m.group(3)) if (m and m.group(3)) else None
        rest = "\n".join(lines[1:])
        nid_m = re.search(r"<!--\s*zjnote:note_id=([^\s]+)\s*-->", rest)
        note_id = nid_m.group(1) if nid_m else ""
        rest = re.sub(r"<!--\s*zjnote:note_id=[^\s]+\s*-->", "", rest).strip()
        quote = ""
        qm = re.search(r"^>\s?(.*(?:\n>\s?.*)*)", rest, re.M)
        if qm:
            quote = re.sub(r"^>\s?", "", qm.group(1), flags=re.M).strip()
            rest = rest.replace(qm.group(0), "").strip()
        entries.append({
            "note_id": note_id, "kind": kind, "created_at": created,
            "page": page, "quote": quote, "content": rest.strip(),
        })
    return entries
