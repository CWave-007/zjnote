"""测试夹具：造一个临时知识库（含真实可解析的小 PDF），全部离线运行。

设计原则：
  · 不依赖网络、不依赖真实 LLM（需要 LLM 的地方用 FakeLLM）；
  · 不碰用户真实库（ZJNOTE_HOME 指向 tmp_path）；
  · PDF 用手工构造的合法 PDF（pdfminer 可解析），保证版面/定位链路真的被覆盖。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# 手工构造最小合法 PDF（含两行文本）
# ---------------------------------------------------------------------------

def make_pdf(lines: list[str], path: Path) -> Path:
    objs: list[bytes] = []

    def add(body: str) -> int:
        objs.append(body.encode("latin-1"))
        return len(objs)

    font = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    # 内容流：每行 16pt 行距
    cmds = ["BT", "/F1 12 Tf", "72 720 Td"]
    for i, ln in enumerate(lines):
        esc = ln.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        if i:
            cmds.append("0 -16 Td")
        cmds.append(f"({esc}) Tj")
    cmds.append("ET")
    stream = "\n".join(cmds)
    content = add(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    page = add("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
               f" /Contents {content} 0 R /Resources << /Font << /F1 {font} 0 R >> >> >>")
    pages = add("<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    catalog = add(f"<< /Type /Catalog /Pages {pages} 0 R >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objs)+1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs)+1} /Root {catalog} 0 R >>\nstartxref\n"
            f"{xref_pos}\n%%EOF\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return path


def make_pdf_items(items: list[tuple[float, float, str]], path: Path) -> Path:
    """按给定 (x, y, text) 手绘文字，用于构造"双栏版式"测试件。"""
    objs: list[bytes] = []

    def add(body: str) -> int:
        objs.append(body.encode("latin-1"))
        return len(objs)

    font = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    cmds = ["BT", "/F1 10 Tf"]
    for x, y, text in items:
        esc = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        cmds.append(f"1 0 0 1 {x} {y} Tm ({esc}) Tj")
    cmds.append("ET")
    stream = "\n".join(cmds)
    content = add(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    add("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
        f" /Contents {content} 0 R /Resources << /Font << /F1 {font} 0 R >> >> >>")
    add("<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    catalog = add("<< /Type /Catalog /Pages 2 0 R >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs)+1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs)+1} /Root {catalog} 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return path


# ---------------------------------------------------------------------------
# v1.52.0：单元测试用 FakeLLM/桩替身；能力预检的“真实 chat 探活”在测试里关闭（只走快查），
# 真实探活由 tests/test_v152_capability.py 的专门用例/离线包 Windows probe 覆盖。
import os as _os_test
_os_test.environ.setdefault("ZJNOTE_CAP_PROBE", "0")

# fake LLM
# ---------------------------------------------------------------------------

class FakeResult:
    def __init__(self, text: str, cached: bool = False):
        self.text = text
        self.cached = cached
        self.usage = {"prompt_tokens": 10, "completion_tokens": 5}
        self.tokens_in = 10
        self.tokens_out = 5
        self.cost_usd = 0.0001
        self.model = "fake-model"
        self.profile = "fake"
        self.latency_ms = 1
        self.key = "k"
        self.reasoning_tokens = 0


class FakeLLM:
    """按 task 返回预置文本；记录调用次数以断言缓存/降级行为。"""

    def __init__(self, mapping: dict[str, str] | None = None,
                 raise_on: dict[str, BaseException] | None = None):
        self.mapping = mapping or {}
        self.raise_on = raise_on or {}
        self.calls: list[tuple[str, str]] = []
        self.conn = None

    def chat(self, task, messages, **kw):
        self.calls.append((task, str(messages)[:200]))
        if task in self.raise_on:
            raise self.raise_on[task]
        return FakeResult(self.mapping.get(task, "FAKE"))

    def chat_json(self, task, messages, **kw):
        import json as _json
        self.calls.append((task, str(messages)[:200]))
        if task in self.raise_on:
            raise self.raise_on[task]
        return _json.loads(self.mapping.get(task, "{}")), FakeResult("json")

    def vision(self, task, prompt, images, **kw):
        self.calls.append((task, prompt[:100]))
        return FakeResult(self.mapping.get(task, "[]"))

    def vision_json(self, task, prompt, images, **kw):
        self.calls.append((task, prompt[:100]))
        return _json.loads(self.mapping.get(task, "[]")), FakeResult("[]")

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


# ---------------------------------------------------------------------------
# 临时库
# ---------------------------------------------------------------------------

PAPERS = [
    {
        "domain": "optical-interconnect",
        "id": "2024-chen-cpo-engine",
        "meta": {
            "id": "2024-chen-cpo-engine", "title": "Co-Packaged Optics Engine for 51.2T Switches",
            "authors": ["Wei Chen", "Li Zhang"], "year": 2024, "venue": "OFC 2024",
            "doi": "10.1364/OFC.2024.M1A.1", "bibkey": "chen2024cpo", "domain": "optical-interconnect",
            "tags": ["cpo", "silicon-photonics"], "status": "read", "added": "2026-10-20",
            "pub_type": "inproceedings", "pages": "1-3",
        },
        "note": (
            "## TL;DR\n本文提出一种共封装光学引擎，面向 51.2T 交换机的低功耗互连方案。\n\n"
            "## 核心贡献\n- 提出 8 通道硅光引擎，功耗降低 35%。\n- 给出 51.2T 交换机的封装可行性验证。\n\n"
            "## 存疑与局限\n样机温控依赖外部制冷，长期可靠性未测。\n"
        ),
        "pdf_lines": [
            "Co-Packaged Optics Engine for 51.2T Switches",
            "Wei Chen, Li Zhang",
            "Abstract: We demonstrate a co-packaged optics engine achieving 35 percent",
            "lower power for 51.2T datacenter switches with 8 silicon photonic channels.",
        ],
    },
    {
        "domain": "model-perf",
        "id": "2025-wang-moe-routing",
        "meta": {
            "id": "2025-wang-moe-routing", "title": "Load-Balanced MoE Routing for LLM Serving",
            "authors": ["Hao Wang"], "year": 2025, "venue": "arXiv preprint",
            "arxiv": "2501.00001", "bibkey": "wang2025moe", "domain": "model-perf",
            "tags": ["moe", "llm"], "status": "unread", "added": "2026-10-25",
            "pub_type": "preprint",
        },
        "note": (
            "## TL;DR\n提出一种负载均衡的 MoE 路由，把专家负载不均衡度降低到 3% 以内。\n\n"
            "## 核心贡献\n- 用在线统计替换静态容量因子。\n\n"
            "## 存疑与局限\n只在单机 8 卡验证。\n"
        ),
        "pdf_lines": [
            "Load-Balanced MoE Routing for LLM Serving",
            "Hao Wang",
            "Abstract: We reduce expert load imbalance below 3 percent by online statistics",
            "replacing static capacity factors in mixture-of-experts inference.",
        ],
    },
]


@pytest.fixture()
def library(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "lib"
    for p in PAPERS:
        pdir = root / "papers" / p["domain"] / p["id"]
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "meta.json").write_text(json.dumps(p["meta"], ensure_ascii=False, indent=2),
                                        encoding="utf-8")
        (pdir / "note.md").write_text(p["note"], encoding="utf-8")
        make_pdf(p["pdf_lines"], pdir / "paper.pdf")
    (root / "domains").mkdir(parents=True, exist_ok=True)
    (root / "domains" / "registry.md").write_text(
        "| slug | 全称 | 别名 | 建立 |\n|---|---|---|---|\n"
        "| `optical-interconnect` | 光互连 | cpo | 2026-10-14 |\n"
        "| `model-perf` | 模型性能 | moe | 2026-10-14 |\n", encoding="utf-8")
    (root / "notes" / "surveys").mkdir(parents=True, exist_ok=True)
    (root / "zjnote.json").write_text(json.dumps({
        "providers": {
            "fake": {"base_url": "http://127.0.0.1:1/v1", "api_key_ref": "env:FAKE_KEY",
                     "enabled": True, "models": {"fake-model": {"json": True, "vision": True}},
                     "pricing": {"in_miss": 1, "in_hit": 0.1, "out": 2}},
        },
        "routes": {k: {"profile": "fake", "model": "fake-model", "thinking": "off"}
                   for k in ("translate", "ask", "query_rewrite", "rerank", "verify_claim",
                             "survey_compile", "notes_gen", "qa_judge", "figure_ocr", "recommend")},
        "budget": {"daily_usd": 100, "monthly_usd": 1000},
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("ZJNOTE_HOME", str(root))
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(root / "data"))
    monkeypatch.setenv("FAKE_KEY", "test-key")
    return root


@pytest.fixture()
def settings(library):
    from zjnote.config import load_settings
    s = load_settings(library)
    from zjnote.core import store
    conn = store.connect(s)
    store.migrate(s, conn)
    conn.close()
    return s


@pytest.fixture()
def indexed(settings):
    """建好索引的库（PDF 只抽 2 篇，秒级）。"""
    from zjnote.rag import index
    stats = index.build(settings, rebuild=True, workers=2)
    return settings, stats


@pytest.fixture()
def fake_llm() -> FakeLLM:
    return FakeLLM()


# ---------------------------------------------------------------------------
# 会话级护栏：**测试不许改真库配置**（v1.42.6 / 第四十二轮 D30）
# ---------------------------------------------------------------------------
# 病灶实测：跑一次 `pytest` 之后，真库 `zjnote.json` 多出 `translate:
# {skip_refs:true, skip_appendix:true, doc_terms:false}` —— 有测试用
# `create_app(load_settings())` 建了**真库** client 并走了设置写入路径。
# 光靠"每个测试自己用临时库"挡不住（老测试没这么做），所以这里在**会话层**兜底：
# 开始拍快照，结束原样还原；同时把 `ZJNOTE_HOME` 指到临时目录兜住新建进程。
@pytest.fixture(scope="session", autouse=True)
def _guard_real_config():
    root = Path(__file__).resolve().parents[1]
    backups: dict[Path, bytes | None] = {}
    for name in ("zjnote.json", "secrets.json"):
        f = root / name
        backups[f] = f.read_bytes() if f.is_file() else None
    yield
    for f, data in backups.items():
        try:
            if data is None:
                if f.exists():
                    f.unlink()
            else:
                cur = f.read_bytes() if f.is_file() else b""
                if cur != data:
                    f.write_bytes(data)
        except OSError:
            pass


@pytest.fixture(autouse=True)
def _reset_process_local_state():
    """测试间隔离：清掉**进程级**状态，避免"单跑绿、全量红"的顺序依赖。

    R48 实测：`zjnote/reading/_writes._local.depth` 与 `layout._HEALED` 是模块级/线程级状态，
    任一测试异常路径或并发窗口留下残留，就会让后续用例的表现与单独运行不同
    （`test_cache_hit_path_repairs_and_persists` 全量跑红、单跑绿就是这么来的）。
    这里只清"可安全重建的进程内状态"，不碰任何业务数据。
    """
    try:
        from zjnote.reading import _writes as _w
        _d = int(getattr(_w._local, "depth", 0) or 0)
        if _d:
            # 记录"谁把只读计数留在了 main thread"——单跑绿/全量红的根因就在这里。
            import os as _os
            with open("/tmp/readonly_leak.log", "a", encoding="utf-8") as _f:
                _f.write(f"{_os.environ.get('PYTEST_CURRENT_TEST','?')} depth={_d}\n")
        _w._local.depth = 0
    except Exception:                                            # noqa: BLE001
        pass
    try:
        from zjnote.reading import layout as _lo
        _lo._HEALED.clear()
        _lo._CARDIMG_HEALED.clear() if hasattr(_lo, "_CARDIMG_HEALED") else None
    except Exception:                                            # noqa: BLE001
        pass
    yield
    try:
        from zjnote.reading import _writes as _w2
        _w2._local.depth = 0
    except Exception:                                            # noqa: BLE001
        pass


@pytest.fixture(scope="session", autouse=True)
def _guard_real_library():
    """会话级护栏：测试**不许写**用户真库（sqlite 关键表 + data/ 侧车 + papers 抽样）。

    与上面的 `_guard_real_config` 互补：那条只兜 `zjnote.json`/`secrets.json` 两个配置文件，
    对 sqlite 表、`data/figures` 图卡、`data/diag/memo`、`page_layout`、jobs 表全部失守
    （P0-6 三起"隔离失效"事故的污染面）。这条在**开场拍指纹、结束比对**，有变化 → 让本会话
    **直接失败**（不是静默还原）。白名单：`data/index.sqlite-wal/shm`、`data/logs/**`、
    `.pytest_cache/**`、`**/__pycache__/**`（见 `tests/_isolation.py::DEFAULT_WHITELIST`）。

    复用 `tests/_isolation.py` 的核心指纹函数（与 `scripts/r48_isolate_probe.py` 同一口径）。
    """
    import sys as _sys
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[1]
    db = root / "data" / "index.sqlite"
    if not db.is_file():
        yield
        return
    _sys.path.insert(0, str(root))
    from tests._isolation import DEFAULT_WHITELIST, diff_dicts, snapshot

    before = snapshot(root, db, list(DEFAULT_WHITELIST))
    yield
    after = snapshot(root, db, list(DEFAULT_WHITELIST))
    changed = diff_dicts(before, after)
    if changed:
        pytest.fail(
            "真库在测试会话中被改写（隔离失效）！指纹变化：\n  "
            + "\n  ".join(changed[:80])
            + ("\n  …" if len(changed) > 80 else "")
        )
