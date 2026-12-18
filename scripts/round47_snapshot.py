#!/usr/bin/env python3
"""第四十七轮"功能完全复刻"快照器：七类全量快照的 `--take` / `--check`。

用法
----
    python3 scripts/round47_snapshot.py --take              # 取基线（写 tests/golden/round47）
    python3 scripts/round47_snapshot.py --check             # 与基线逐字段比对（默认子集，快）
    python3 scripts/round47_snapshot.py --check --full      # 全量比对（批 6 用）
    python3 scripts/round47_snapshot.py --take --out /tmp/x # 写到别处（用于确定性自检）

为什么要沙箱
------------
快照必须**只读真实库**：`papers/` 用符号链接只读，`data/index.sqlite` 用 /tmp 的副本
（每次运行从 pristine 复制，1.5 s），`notes/` 复制一份（编译/大纲可能落盘，不能碰真库）。
这样"取快照"这件事本身对用户数据零风险，且每次运行都从同一个 pristine 起点出发。

七类快照
--------
S1 布局指纹  127 页的块/统计哈希（算法与 .work/os_deploy/fingerprint.py 逐字相同）
S2 分类      每篇 documents 的 classify() 结果（topic/topics/confidence/status/reason…）
S3 引用      每篇 × 4 种样式（gbt7714/apa/ieee/bib）的渲染串
S4 检索      24 条固定 query 的 search() 命中（doc_id/page/score/source_type）
S5 综述      每个切片的 compile_slice(use_llm=False) 渲染哈希 + sections/info/problems/allowed
             + fingerprint + spec_hash + metrics
S6 推荐      画像 + 经典检索词/配额/去重键/分数分解（纯函数，不联网、不依赖当前时间）
S7 API/CLI   全部无路径参数的 GET 端点（规范化后）+ 23 个子命令 --help + 4 个只读命令
S7b 内存     meminfo.report(deep=False) 的报告（键值规范化后）

确定性纪律
----------
· 所有遍历按 key 排序；抽样按 doc_id 排序后取固定位置。
· 时间/耗时/路径/pid/端口一律规范化（见 normalize()）。
· `--take` 必须连跑两次结果完全一致，否则本脚本自身有问题（发布前自检）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent            # 主仓根
REAL_LIB = ROOT
# P0-2b：沙箱默认放**工作区盘**（`/tmp` 是 tmpfs 3.9G，装不下 1.5G pristine + 1.5G work 副本）；
# 环境变量可覆盖；测试可用小 tmp 目录。
_SB_ENV = os.environ.get("ZJNOTE_SNAPSHOT_SANDBOX")
SANDBOX = (Path(_SB_ENV).expanduser() if _SB_ENV else (ROOT / ".work" / "snapshot-sandbox"))
if not SANDBOX.is_absolute():
    SANDBOX = ROOT / SANDBOX
GOLDEN = ROOT / "tests" / "golden" / "round47"
PRISTINE = SANDBOX / "pristine.sqlite"
PRISTINE_STAMP = SANDBOX / ".pristine.ok"
LOCK_PATH = SANDBOX / ".lock"

QUERIES = [
    "paged attention kv cache", "mixture of experts routing", "co-packaged optics",
    "silicon photonics microring", "all-to-all collective communication", "KV cache offload",
    "speculative decoding", "flash attention", "MoE load balancing", "tensor parallelism",
    "pipeline parallelism bubble", "RDMA congestion control", "optical interconnect 1.6T",
    "photonic integrated circuit", "LLM serving throughput", "inference batching",
    "quantization int8 fp8", "disaggregated prefill decode", "prefix caching", "graph neural network",
    "reinforcement learning from human feedback", "diffusion model sampling", "benchmark latency tail",
    "zzz-不存在-的检索词-qwerty",
]

VOLATILE_KEYS = {
    "at", "ts", "now", "time", "updated_at", "created_at", "generated_at", "built_at", "built",
    "elapsed", "elapsed_ms", "ms", "took", "duration", "latency", "latency_ms", "uptime",
    "uptime_s", "last_scan", "scanned_at", "started_at", "finished_at", "mtime", "size_bytes",
    "rss", "mem", "available", "used", "free", "pid", "port", "host", "url", "hostname",
    "fingerprint_at", "as_of", "age_s", "age", "since", "until", "date", "today",
    "version", "zjnote_version", "py_version",
}
ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}[^\"'\s]*")
SEMVER_RE = re.compile(r"\b\d+\.\d+\.\d+\b")          # 版本号出现在**字符串**里（CLI 输出）也要抹平
DATE_ONLY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")       # "2026-12-07" 这种纯日期
# CLI 文本里的"独立数字 token"（计数/体积/token/命中），只对 run: 命令生效。
STANDALONE_NUM_RE = re.compile(r"(?<![\w.])[\d,]+(?:\.\d+)?(?![\w.])")

# 随"日期/时钟/库增长/进程状态"变化的**状态量**：键名保留、值 → 固定占位 <n>。
# 这些不是"行为"，把活库当前状态固进 digest 会让快照隔天/隔库就红。
DYNAMIC_COUNT_KEYS = {
    # 预算/用量（今天/本月累计 in/out/token）
    "today_in", "today_out", "month_in", "month_out", "used_month", "used_today",
    # 库/索引统计（随入库与调用增长）
    "documents", "chunks", "pages", "page_layout", "notes",
    "llm_calls", "llm_cache", "survey_runs", "survey_slices",
    # LLM 用量报告（窗口内累计调用/耗时/token）
    "calls", "cached", "tokens_in", "tokens_out", "tokens_total", "avg_latency_ms",
    # 缓存统计（条目/命中/体积/token）
    "entries", "hits", "bytes", "size_bytes",
    # 综述 churn / 推荐历史 / 论文状态量
    "churn_new", "churn_pct", "churn_sym", "runs", "papers_cnt",
    "candidates", "items_n", "live_jobs", "is_new", "total",
    "translated_pages", "total_pages",
}

# 这些键下的**纯日期值**（如 "2026-12-07"）随日历/运行日期变化 → 固定 <date>。
# 注意：`added`/`added_ts` 是论文的**入库日期**（稳定数据），不在其列——入库日期
# 属于数据契约，不随"今天"漂移；真正随"今天"漂移的是 `day`（今天）/`last_day`（上次运行）。
DYNAMIC_DATE_KEYS = {"day", "last_day"}


def log(msg: str) -> None:
    print(f"[snap] {msg}", flush=True)


def sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()[:32]


def normalize(obj, extra_paths: list[str] | None = None):
    """把"天然易变"的量抹平：时间戳、路径、pid/端口、内存数字。"""
    paths = [str(SANDBOX), str(REAL_LIB)] + list(extra_paths or [])
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if str(k).lower() in VOLATILE_KEYS:
                continue
            out[str(k)] = normalize(v, extra_paths)
        return dict(sorted(out.items()))
    if isinstance(obj, (list, tuple)):
        return [normalize(x, extra_paths) for x in obj]
    if isinstance(obj, str):
        s = obj
        for p in paths:
            if p:
                s = s.replace(p, "<root>")
        s = ISO_RE.sub("<ts>", s)
        s = SEMVER_RE.sub("<ver>", s)                        # 版本号不是行为，不该让基线与发版绑定
        return s
    if isinstance(obj, float):
        return round(obj, 6)
    return obj


def _normalize_dynamic(obj, _path: str, _hits: list[str]):
    """递归实现：归一化单个对象并就地收集命中路径，返回归一化后的对象。"""
    if isinstance(obj, dict):
        out: dict = {}
        for k, v in obj.items():
            path = f"{_path}.{k}" if _path else str(k)
            lk = str(k).lower()
            if lk == "jobs" and isinstance(v, list):
                # 残留任务列表：长度与字段名保留，值统一占位（job_id 随机、内容随历史变化）
                _hits.append(path + "[]")
                out[str(k)] = [{str(f): "<v>" for f in sorted(x)} for x in v]
            elif lk == "by_task" and isinstance(v, list):
                # LLM 用量报告：归一化数值后按 task 名排序，消除"按调用量排序"的抖动
                _hits.append(path + "[]")
                normed = [_normalize_dynamic(x, path, _hits) for x in v]
                normed.sort(key=lambda x: str(x.get("task", "")))
                out[str(k)] = normed
            elif lk == "by_type" and isinstance(v, dict):
                # chunk 分布计数：值统一占位
                _hits.append(path + ".*")
                out[str(k)] = {str(kk): "<n>" for kk in sorted(v)}
            elif lk == "build" and isinstance(v, str):
                # R53：build hash 随 commit 变化，不是行为差异（health 里唯一会变的身份字段）
                _hits.append(path)
                out[str(k)] = "<build>"
            elif lk in DYNAMIC_COUNT_KEYS and isinstance(v, (int, float, bool)):
                _hits.append(path)
                out[str(k)] = "<n>"
            elif lk in DYNAMIC_DATE_KEYS and isinstance(v, str) and DATE_ONLY_RE.fullmatch(v):
                _hits.append(path)
                out[str(k)] = "<date>"
            else:
                out[str(k)] = _normalize_dynamic(v, path, _hits)
        return dict(sorted(out.items()))
    if isinstance(obj, (list, tuple)):
        return [_normalize_dynamic(x, _path, _hits) for x in obj]
    return obj


def normalize_dynamic(obj, _path: str = ""):
    """把"状态量"归一化为固定占位：计数→`<n>`、纯日期→`<date>`、jobs 列表→字段名保留值 `<v>`。

    · 键名保留、数组长度保留、`by_task[]` 按 `task` 名排序（原顺序随调用量抖动）。
    · 每次命中把字段路径追加进返回的 `hits`（`normalized: [...]` 审计用，不静默替换）。
    · 返回 `(归一化后的对象, 命中的字段路径列表)`。
    """
    hits: list[str] = []
    return _normalize_dynamic(obj, _path, hits), hits


def normalize_cli_run(s: str) -> str:
    """`run:` 命令文本的归一化：先走通用 normalize()（时间戳/路径/版本号），
    再把独立数字 token 替换为 `<n>`（计数/体积/token/命中都是状态量）。"""
    s = normalize(s)
    return STANDALONE_NUM_RE.sub("<n>", s)


def _normalize_table_padding(s: str) -> str:
    """表格类 CLI 输出（`doctor` / `cache stats`）的列宽依赖**路径字符串长度** ——
    沙箱目录一换（例如 `/tmp/zjnote-r47` → `<repo>/.work/snapshot-sandbox`），
    列宽/填充空格就变，digest 必红，但那只是排版不是行为。

    只对 `run:` 输出做：① 每行去尾部空白；② 连续 2+ 空格压成 1 个。
    这保留了表头/分隔线的**结构**（列数、字段名、顺序），只抹掉对齐宽度。
    """
    import re as _re
    lines = []
    for line in s.splitlines():
        line = _re.sub(r"[ \t]{2,}", " ", line.rstrip())
        lines.append(line)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 沙箱
# ---------------------------------------------------------------------------

# ---------------- P0-2b：沙箱健壮性（完整性校验 / 并发锁 / work 清理） ----------------
_LOCK_FH = None


def _acquire_lock() -> None:
    """沙箱级互斥：两个快照/门禁进程同时写同一沙箱会让 digest 互相污染。"""
    global _LOCK_FH
    SANDBOX.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:                                     # 非 POSIX：没有 flock 就不做互斥（给出提示）
        print("[snap] ⚠ 平台不支持 fcntl.flock，跳过沙箱互斥锁", file=sys.stderr)
        return
    fh = LOCK_PATH.open("a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            info = LOCK_PATH.read_text(encoding="utf-8", errors="ignore").strip()[:200]
        except OSError:
            info = ""
        fh.close()
        print(f"❌ 另一个快照/门禁进程正在使用沙箱：{SANDBOX}\n   锁信息：{info or '(空)'}\n"
              f"   处理：等它跑完；确认无残留进程后可删 `{LOCK_PATH}` 重试。", file=sys.stderr)
        raise SystemExit(2)
    fh.seek(0); fh.truncate()
    fh.write(f"pid={os.getpid()} started={time.strftime('%Y-%m-%dT%H:%M:%S')} "
             f"cmd={' '.join(sys.argv)} sandbox={SANDBOX}\n")
    fh.flush()
    _LOCK_FH = fh


def _release_lock() -> None:
    global _LOCK_FH
    if _LOCK_FH is not None:
        try:
            import fcntl
            fcntl.flock(_LOCK_FH.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            _LOCK_FH.close()
        except Exception:
            pass
        _LOCK_FH = None


def _head_tail_sha(path: Path, n: int = 65536) -> tuple[str, str]:
    """头/尾 64KB 的 sha256（便宜且能抓"中段未变但头部/尾部损坏"的大部分情形）。"""
    h = hashlib.sha256()
    with path.open("rb") as f:
        h.update(f.read(n))
    head = h.hexdigest()
    h2 = hashlib.sha256()
    size = path.stat().st_size
    with path.open("rb") as f:
        if size > n:
            f.seek(-n, os.SEEK_END)
        h2.update(f.read(n))
    return head, h2.hexdigest()


def _sqlite_probe(path: Path) -> tuple[bool, str]:
    """O(1)+元数据级完整性：文件头 magic / 大小 / sqlite_master 与 documents 行数。

    **不跑 `pragma quick_check`**（1.5GB 在 9p 上要 2+ 分钟）；`--deep-check` 才做全检。
    """
    try:
        if not path.is_file():
            return False, "文件不存在"
        size = path.stat().st_size
        if size < 100 * 1024 * 1024:
            return False, f"文件过小({size} B)"
        with path.open("rb") as f:
            if f.read(16) != b"SQLite format 3\x00":
                return False, "不是 SQLite 文件（magic 不符）"
        import json as _json
        import sqlite3
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            n_master = int(conn.execute("select count(*) from sqlite_master").fetchone()[0])
            n_docs = int(conn.execute("select count(*) from documents").fetchone()[0])
        finally:
            conn.close()
        if n_master <= 0:
            return False, "sqlite_master 为空"
        if n_docs <= 0:
            return False, "documents 表为空"
        return True, f"docs={n_docs} size={size}"
    except Exception as e:                                   # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def _source_stat() -> tuple[int, int]:
    try:
        st = (REAL_LIB / "data" / "index.sqlite").stat()
        return int(st.st_size), int(st.st_mtime_ns)
    except OSError:
        return 0, 0


def _stamp_ok() -> bool:
    try:
        import json as _json
        st = _json.loads(PRISTINE_STAMP.read_text(encoding="utf-8"))
        fst = PRISTINE.stat()
        if (int(st.get("size") or -1) != int(fst.st_size)
                or int(st.get("mtime_ns") or -1) != int(fst.st_mtime_ns)
                or int(st.get("doc_count") or 0) <= 0):
            return False
        head, tail = _head_tail_sha(PRISTINE)
        # **不再用真库 mtime 触发重建**：真库每写一次 jobs/cache 都变，重建 = 2×1.5GB 9p 拷贝，
        # 单次门禁 10+ 分钟（实测）。pristine 只要自身完好就复用；数据落后面由 `--refresh-sandbox`
        # 或"doc_count 变化"提示（prepare_sandbox 里有 ⚠ 警告）。
        return head == st.get("head_sha256") and tail == st.get("tail_sha256")
    except Exception:                                       # noqa: BLE001
        return False


def _write_stamp(deep: bool = False) -> None:
    import json as _json
    fst = PRISTINE.stat()
    doc_count = 0
    if deep:
        ok, why = _sqlite_probe(PRISTINE)
        if not ok:
            raise SystemExit(f"❌ pristine 校验失败：{why}")
        try:
            import re as _re
            m = _re.search(r"docs=(\d+)", why)
            doc_count = int(m.group(1)) if m else 0
        except Exception:
            doc_count = 0
    head, tail = _head_tail_sha(PRISTINE)
    _ssz, _smt = _source_stat()
    PRISTINE_STAMP.write_text(_json.dumps({
        "size": int(fst.st_size), "mtime_ns": int(fst.st_mtime_ns),
        "doc_count": doc_count, "head_sha256": head, "tail_sha256": tail,
        "source_size": _ssz, "source_mtime_ns": _smt,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }, ensure_ascii=False, indent=1), encoding="utf-8")


def _rebuild_pristine() -> None:
    real_db = REAL_LIB / "data" / "index.sqlite"
    if not real_db.is_file():
        raise SystemExit(f"❌ 真实库不存在：{real_db}")
    log(f"复制真实库 → pristine（{real_db.stat().st_size / 1e9:.2f} GB，约 20–30 s）…")
    tmp = PRISTINE.with_suffix(".sqlite.part")
    try:
        shutil.copy(real_db, tmp)
        # 真库可能是**热 WAL**（有未 checkpoint 的事务）：把 -wal/-shm 一起拷过去，
        # pristine 用只读连接打开时会自动 replay；不拷会丢掉最近事务（且裸拷可能撕页）。
        for sfx in ("-wal", "-shm"):
            side = real_db.with_name(real_db.name + sfx)
            if side.is_file():
                try:
                    shutil.copy2(side, PRISTINE.with_name(PRISTINE.name + sfx))
                except OSError:
                    pass
        os.replace(tmp, PRISTINE)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    _write_stamp(deep=True)
    log(f"pristine 校验通过：{PRISTINE_STAMP.read_text(encoding='utf-8').strip()[:160]}")


def clean_sandbox() -> None:
    shutil.rmtree(SANDBOX, ignore_errors=True)
    log(f"沙箱已清空：{SANDBOX}")


def prepare_sandbox(refresh: bool = False, deep_check: bool = False) -> Path:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    # 旧版沙箱残留（/tmp 时代）不自动迁移，直接提示/重建；这里只保证新位置可用。
    _ssz, _smt = _source_stat()
    _st = {}
    try:
        import json as _json2
        _st = _json2.loads(PRISTINE_STAMP.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        _st = {}
    if _st and (_st.get("source_size"), _st.get("source_mtime_ns")) != (_ssz, _smt):
        log(f"⚠ pristine 的数据面落后于真库（源 size/mtime 变了："
            f"{_st.get('source_size')}/{_st.get('source_mtime_ns')} → {_ssz}/{_smt}）；"
            f"刚改过库请加 `--refresh-sandbox` 重建，否则本类比的是旧库。")
    if refresh or not _stamp_ok():
        _rebuild_pristine()
        # 重建后只做元数据级校验；`--deep-check` 才跑 pragma quick_check（1.5GB/9p 约 3.5 min）
    ok, why = _sqlite_probe(PRISTINE)
    if not ok:
        log(f"pristine 校验失败（{why}）→ 自动重建一次…")
        _rebuild_pristine()
        ok, why = _sqlite_probe(PRISTINE)
        if not ok:
            raise SystemExit(
                f"❌ pristine 仍不可用：{why}\n   路径：{PRISTINE}\n"
                f"   处理：`python3 scripts/round47_snapshot.py --clean-sandbox` 后重试。")
    if deep_check:
        import sqlite3
        conn = sqlite3.connect(f"file:{PRISTINE}?mode=ro", uri=True)
        try:
            r = conn.execute("pragma quick_check").fetchone()
        finally:
            conn.close()
        if not r or str(r[0]).lower() != "ok":
            raise SystemExit(f"❌ pristine deep_check 失败：{r}")
    work = SANDBOX / "work"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    (work / "data").mkdir(parents=True)
    shutil.copy(PRISTINE, work / "data" / "index.sqlite")
    papers = work / "papers"
    if not papers.exists():
        papers.symlink_to(REAL_LIB / "papers")
    if (REAL_LIB / "notes").is_dir():
        shutil.copytree(REAL_LIB / "notes", work / "notes")
    # data/qa 下是"病理 PDF 名单"（实测不复制会去重试 9 个会卡 25 s 的 PDF，S1 直接多 4 分钟）
    qa_src = REAL_LIB / "data" / "qa"
    if qa_src.is_dir():
        (work / "data" / "qa").mkdir(parents=True, exist_ok=True)
        for f in qa_src.glob("*.json"):
            if f.stat().st_size < 2_000_000:
                shutil.copy2(f, work / "data" / "qa" / f.name)
    for f in ("zjnote.json", "secrets.json"):
        if (REAL_LIB / f).is_file():
            shutil.copy(REAL_LIB / f, work / f)
    log(f"沙箱就绪：{work}")
    return work


SECRET_ENV_SUFFIX = ("_API_KEY", "_KEY")
SECRET_ENV_NAMES = {"FAKE_KEY", "KB_GATEWAY_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"}


def scrub_secret_env(env: dict) -> dict:
    """清掉密钥类环境变量：`/api/v1/settings` 的 `env_key` 字段会随它变化
    （实测：pytest 里 conftest 设了 FAKE_KEY → 快照与基线差一个布尔值）。
    快照必须与"用户 shell 里没设密钥"的常态一致，否则它会随运行环境抖。"""
    out = dict(env)
    for k in list(out):
        if k in SECRET_ENV_NAMES or k.endswith(SECRET_ENV_SUFFIX):
            out.pop(k, None)
    return out


def sandbox_env(work: Path) -> dict:
    env = scrub_secret_env(dict(os.environ))
    env["ZJNOTE_HOME"] = str(work)
    env.pop("ZJNOTE_DATA_DIR", None)
    env["ZJNOTE_BOOT_SCAN_ASYNC"] = "0"
    env["PYTHONPATH"] = f"{ROOT}:{ROOT / '.pylibs'}"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


# ---------------------------------------------------------------------------
# S1 布局指纹（与 .work/os_deploy/fingerprint.py 逐字相同的算法）
# ---------------------------------------------------------------------------

NAMED_PAGES = [
    ("ml.efficiency/fea-based-mathematical-modeling-and-simulation-for-ipmsm-dri-d725c5", 4),
    ("net.collective/2609.01668", 4),
    ("ic.general/intelligent-computing-the-latest-advances-challenges-and-fut-3570e5", 1),
    ("ml.serving/serving-large-language-models-on-huawei-cloudmatrix384", 17),
    ("unclassified/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a", 2),
    ("ml.attention/2401.02669", 9),
    ("ml.serving/2609.24270", 15),
    ("networks/2605.20982", 6),
]


def s1_layout(work: Path, sample: int) -> dict:
    os.environ["ZJNOTE_META_GEOM"] = "1"
    os.environ["ZJNOTE_BLOCKS_CACHE"] = "0"
    os.environ["ZJNOTE_BLOCKS_CACHE_WRITE"] = "0"
    from zjnote.config import load_settings
    from zjnote.core import store
    from zjnote.reading import layout as L

    s = load_settings()
    c = store.connect(s)
    rows = [(r[0], r[1]) for r in
            c.execute("select doc_id, page from page_layout order by rowid").fetchall()]
    rnd = random.Random(20261202)
    picked = rnd.sample(rows, min(sample, len(rows)))
    picked += [r for r in rows if (r[0], r[1]) in set(NAMED_PAGES)]
    out = {}
    for did, pg in picked:
        key = f"{did}|{int(pg)}"
        if key in out:
            continue
        try:
            pb = L.page_blocks(s, did, int(pg))
        except Exception as e:                                   # noqa: BLE001
            out[key] = f"ERR:{type(e).__name__}"
            continue
        payload = []
        for b in pb.get("blocks") or []:
            rect = b.get("rect") or {}
            payload.append([str(b.get("block_id")), str(b.get("role")),
                            round(float(rect.get("x0") or 0), 4), round(float(rect.get("y0") or 0), 4),
                            round(float(rect.get("x1") or 0), 4), round(float(rect.get("y1") or 0), 4),
                            bool(b.get("cont_cross")), str(b.get("text") or "")])
        cols = pb.get("columns") or {}
        payload.append(["__cols__", str(cols.get("kind")), round(float(cols.get("gutter") or 0), 4)])
        out[key] = hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()[:20]
    return {"kind": "S1", "pages": len(out), "digest": sha(out), "items": out}


# ---------------------------------------------------------------------------
# S2 分类 / S3 引用
# ---------------------------------------------------------------------------

def pick_docs(work: Path, limit: int) -> list[tuple[str, str]]:
    from zjnote.config import load_settings
    from zjnote.core import store
    s = load_settings()
    c = store.connect(s)
    rows = [(r[0], r[1] or "") for r in
            c.execute("select doc_id, title from documents order by doc_id").fetchall()]
    if limit and limit < len(rows):
        step = len(rows) / limit
        rows = [rows[int(i * step)] for i in range(limit)]
    return rows


def s2_classify(work: Path, docs) -> dict:
    from zjnote.ingest import taxonomy as TX
    items = {}
    for did, title in docs:
        r = TX.classify(title=title)
        items[did] = {
            "title_sha": hashlib.sha256(title.encode()).hexdigest()[:16],
            "topic": r.get("topic"), "topics": r.get("topics") or [],
            "status": r.get("status"), "confidence": r.get("confidence"),
            "discipline": r.get("discipline"), "field": r.get("field"),
            "reason": r.get("reason"),
            "warn": r.get("warnings") or [],
        }
    return {"kind": "S2", "count": len(items), "digest": sha(items), "items": items}


def s3_cite(work: Path, docs) -> dict:
    from zjnote.config import load_settings
    from zjnote.core import cite
    s = load_settings()
    items = {}
    for did, _t in docs:
        rec = {}
        for style in ("gbt7714", "apa", "ieee", "bib"):
            try:
                rec[style] = cite.render_one(s, did, style=style)
            except Exception as e:                               # noqa: BLE001
                rec[style] = f"ERR:{type(e).__name__}"
        items[did] = rec
    return {"kind": "S3", "count": len(items), "digest": sha(items), "items": items}


# ---------------------------------------------------------------------------
# S4 检索
# ---------------------------------------------------------------------------

def s4_retrieve(work: Path) -> dict:
    from zjnote.config import load_settings
    from zjnote.rag import retrieve
    s = load_settings()
    items = {}
    for q in QUERIES:
        try:
            hits = retrieve.search(s, q, limit=8)
            items[q] = [{"doc_id": h.get("doc_id"), "page": h.get("page"),
                         "score": round(float(h.get("score") or 0), 6),
                         "source_type": h.get("source_type"), "kind": h.get("kind"),
                         "text_sha": hashlib.sha256((h.get("text") or "").encode()).hexdigest()[:12]}
                        for h in hits]
        except Exception as e:                                   # noqa: BLE001
            items[q] = f"ERR:{type(e).__name__}"
    return {"kind": "S4", "count": len(items), "digest": sha(items), "items": items}


# ---------------------------------------------------------------------------
# S5 综述骨架
# ---------------------------------------------------------------------------

def s5_survey(work: Path, limit_slices: int) -> dict:
    from zjnote.config import load_settings
    from zjnote.survey import compile as K
    from zjnote.survey import slices as S

    s = load_settings()
    papers = S.load_papers(s)
    sl = S.build_slices(s, papers, s.survey)
    sl = sorted(sl, key=lambda x: str(x.get("slug")))
    if limit_slices:
        sl = sl[:limit_slices]
    items = {}
    for target in sl:
        slug = str(target.get("slug"))
        try:
            res = K.compile_slice(s, target, llm=None, use_llm=False)
            m = K.validate_refs(res.markdown, set(res.allowed))
            items[slug] = {
                "md_sha": hashlib.sha256(res.markdown.encode()).hexdigest()[:20],
                "md_len": len(res.markdown),
                "sections": {k: hashlib.sha256(v.encode()).hexdigest()[:12]
                             for k, v in sorted((res.sections or {}).items())},
                "info": normalize(res.info),
                "problems": len(res.problems or []),
                "allowed": len(res.allowed or []),
                "fingerprint": S.fingerprint(target["papers"]),
                "refs": {k: normalize(v) for k, v in sorted((m or {}).items())},
                "title": str(target.get("title") or "")[:80],
                "papers": len(target.get("papers") or []),
            }
        except Exception as e:                                   # noqa: BLE001
            items[slug] = f"ERR:{type(e).__name__}: {str(e)[:120]}"
    return {"kind": "S5", "count": len(items), "digest": sha(items),
            "spec_hash": S.spec_hash(s.survey), "items": items}


# ---------------------------------------------------------------------------
# S6 推荐（纯函数 + 画像，不联网/不依赖当前时间）
# ---------------------------------------------------------------------------

def s6_recommend(work: Path) -> dict:
    from zjnote.config import load_settings
    from zjnote.recommend import classics as CL
    from zjnote.recommend import profile as PF
    from zjnote.recommend import rank as RK

    s = load_settings()
    items: dict = {}
    try:
        items["profile"] = normalize(PF.effective(s))
    except Exception as e:                                       # noqa: BLE001
        items["profile"] = f"ERR:{type(e).__name__}"
    for slug in ("ml.serving", "optics.cpo", "ml.training", "net.collective"):
        try:
            items[f"topic_terms:{slug}"] = normalize(CL._topic_terms(slug))
        except Exception as e:                                   # noqa: BLE001
            items[f"topic_terms:{slug}"] = f"ERR:{type(e).__name__}"
    for n in (0, 4, 8, 10, 12, 16, 24):
        try:
            items[f"quota:{n}"] = CL._quota(n)
        except Exception as e:                                   # noqa: BLE001
            items[f"quota:{n}"] = f"ERR:{type(e).__name__}"
        try:
            items[f"min_cites:{n}"] = CL._min_citations(n)
        except Exception as e:                                   # noqa: BLE001
            items[f"min_cites:{n}"] = f"ERR:{type(e).__name__}"
    for cand in (
            {"arxiv_id": "2507.12345"}, {"doi": "10.1145/1234567.7654321"},
            {"title": "Attention Is All You Need"}):
        try:
            items[f"classic_key:{list(cand)[0]}"] = CL.classic_key(cand)
        except Exception as e:                                   # noqa: BLE001
            items[f"classic_key:{list(cand)[0]}"] = f"ERR:{type(e).__name__}"
    kw = ["paged attention", "serving"]
    now_ts = 1790000000.0
    for aid in ("2501.00001", "2501.00002", "2501.00004"):
        try:
            items[f"score:{aid}"] = RK._score(
                {"arxiv_id": aid, "title": "paged attention serving for LLM inference",
                 "abstract": "we study paged attention and serving", "published": "2025-06-01"},
                kw, now_ts)
        except Exception as e:                                   # noqa: BLE001
            items[f"score:{aid}"] = f"ERR:{type(e).__name__}"
    return {"kind": "S6", "count": len(items), "digest": sha(items), "items": items}


# ---------------------------------------------------------------------------
# S7 API / CLI
# ---------------------------------------------------------------------------

def s7_api(work: Path) -> dict:
    from zjnote.api.app import app

    def routes():
        out = []
        for r in app.routes:
            methods = getattr(r, "methods", None) or set()
            path = getattr(r, "path", "")
            if "GET" not in methods or "{" in path:
                continue
            if path.startswith(("/api/v1/debug", "/openapi", "/docs", "/redoc")):
                continue
            out.append(path)
        return sorted(set(out))

    import uvicorn

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    env = sandbox_env(work)
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "zjnote.api.app:app",
                             "--host", "127.0.0.1", "--port", str(port), "--log-level", "error"],
                            cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    ok = False
    for _ in range(90):
        try:
            with urllib.request.urlopen(f"{base}/api/v1/health", timeout=2) as r:
                if r.status == 200:
                    ok = True
                    break
        except Exception:                                        # noqa: BLE001
            time.sleep(1)
    items: dict = {"__routes__": routes()}
    normalized: list[str] = []
    if ok:
        for path in items["__routes__"]:
            # P0-3b：46 个 GET 里有重查询（/cache、/papers、/health）。30s 在 9p 冷缓存
            # 或机器有负载时会把"慢"误判成 ERR:TimeoutError，而 ERR 字符串也进 digest ⇒
            # 一次挂起就假红。这里 90s + 失败重试一次（仍失败才记 ERR，且记明是超时）。
            body = None
            _last_err = None
            for _try in (1, 2, 3):
                try:
                    # `/api/v1/cache` 会枚举缓存表（全量 6.7 万行），9p 冷缓存下 90 s 会超时；
                    # 240 s 是"慢盘冷读"的经验上限，仍远小于整类超时预算（300 s/页）。
                    with urllib.request.urlopen(base + path, timeout=240) as r:
                        body = r.read()
                    break
                except Exception as _e:                          # noqa: BLE001
                    _last_err = _e
                    if _try == 1:
                        time.sleep(2)
            if body is None:
                items[path] = f"ERR:{type(_last_err).__name__}:{str(_last_err)[:80]}"
                continue
            try:
                data = json.loads(body.decode("utf-8"))
            except Exception:                                    # noqa: BLE001
                # R53：`/` 等 HTML 内嵌 build/版本串会随提交与版本号变化（非行为），先归一化再哈希
                try:
                    txt = body.decode("utf-8", "replace")
                    txt = re.sub(r"v?\d+\.\d+\.\d+", "<ver>", txt)
                    txt = re.sub(r"\b[0-9a-f]{10,40}\b", "<hash>", txt)
                    raw = txt.encode("utf-8")
                except Exception:                                # noqa: BLE001
                    raw = body
                data = f"<{len(raw)} bytes>:{hashlib.sha256(raw).hexdigest()[:12]}"
            norm, hits = normalize_dynamic(normalize(data), str(path))
            items[path] = norm
            normalized.extend(hits)
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except Exception:                                            # noqa: BLE001
        proc.kill()
    if not ok:
        items["__error__"] = "服务没起来"
    return {"kind": "S7a", "count": len(items), "digest": sha(items), "items": items,
            "normalized": sorted(set(normalized))}


CLI_HELP = ["doctor", "demo", "version", "provider", "llm", "figures", "cache", "cost", "cite",
            "bib", "index", "search", "ask", "ingest", "survey", "notes", "reading", "recommend",
            "qa", "serve", "desktop", "api", "collections"]
CLI_RUN = [["version"], ["doctor"], ["index", "stats"], ["cost"], ["cache", "stats"]]


def s7_cli(work: Path) -> dict:
    env = sandbox_env(work)
    items: dict = {}
    for sub in ["--help"] + CLI_HELP:
        cmd = [sys.executable, "-m", "zjnote"] + ([] if sub == "--help" else [sub]) + ["--help"]
        try:
            r = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
            items[f"help:{sub}"] = normalize((r.stdout or "") + (r.stderr or ""))[:4000]
        except Exception as e:                                   # noqa: BLE001
            items[f"help:{sub}"] = f"ERR:{type(e).__name__}"
    for args in CLI_RUN:
        try:
            r = subprocess.run([sys.executable, "-m", "zjnote"] + args, cwd=str(ROOT), env=env,
                               capture_output=True, text=True, timeout=300)
            key = "run:" + " ".join(args)
            items[key] = _normalize_table_padding(
                normalize_cli_run((r.stdout or "") + (r.stderr or "")))[:8000]
            items[key + ":rc"] = r.returncode
        except Exception as e:                                   # noqa: BLE001
            items["run:" + " ".join(args)] = f"ERR:{type(e).__name__}"
    return {"kind": "S7b", "count": len(items), "digest": sha(items), "items": items}


def s7_meminfo(work: Path) -> dict:
    """只比**结构**（登记表的顺序/名字/说明），不比尺寸。
    尺寸天然随"本进程跑过哪些页"变化（`entries`/`bytes_est`），拿它做等价判据会永远红。"""
    from zjnote.core import meminfo
    rep = meminfo.report(deep=False) or {}
    caches = [{"name": c.get("name"), "desc": c.get("desc")} for c in (rep.get("caches") or [])]
    shape = {"caches": caches,
             "keys": sorted(k for k in rep if k not in ("caches", "cache_total_mb_est"))}
    return {"kind": "S7c", "count": len(caches), "digest": sha(shape), "items": shape}


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

SECTIONS = {
    "s1_layout": "S1", "s2_classify": "S2", "s3_cite": "S3", "s4_retrieve": "S4",
    "s5_survey": "S5", "s6_recommend": "S6", "s7_api": "S7a", "s7_cli": "S7b",
    "s7_meminfo": "S7c",
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--take", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--full", action="store_true", help="S2/S3/S5 全量（默认子集）")
    ap.add_argument("--out", default="")
    ap.add_argument("--refresh-sandbox", action="store_true")
    ap.add_argument("--only", default="", help="只跑这几类（逗号分隔：s1,s2,...）")
    ap.add_argument("--baseline", default="", help="--check 时对比的基线目录（默认 tests/golden/round47）")
    ap.add_argument("--deep-check", action="store_true", help="pristine 全量 pragma quick_check（慢，默认关）")
    ap.add_argument("--clean-sandbox", action="store_true", help="清空快照沙箱（pristine/work/锁）后退出")
    args = ap.parse_args(argv)
    if args.clean_sandbox:
        _acquire_lock()
        try:
            clean_sandbox()
        finally:
            _release_lock()
        return 0
    if not (args.take or args.check):
        ap.error("需要 --take 或 --check")

    # --take 写基线；--check 只写临时目录（**绝不允许覆盖基线**，否则一次红就被"自愈"成绿）
    out = Path(args.out) if args.out else (GOLDEN if args.take else (SANDBOX / "check-out"))
    out.mkdir(parents=True, exist_ok=True)
    # 本脚本要能直接 `python3 scripts/...` 跑：自己把主仓与依赖目录塞进 sys.path
    for p in (str(ROOT / ".pylibs"), str(ROOT)):
        if p not in sys.path:
            sys.path.insert(0, p)
    _acquire_lock()
    try:
        work = prepare_sandbox(refresh=args.refresh_sandbox, deep_check=args.deep_check)
    except BaseException:
        shutil.rmtree(SANDBOX / "work", ignore_errors=True)
        _release_lock()
        raise
    try:
        return _run_all(args, out, work)
    finally:
        shutil.rmtree(SANDBOX / "work", ignore_errors=True)
        _release_lock()


def _run_all(args, out: Path, work: Path) -> int:
    _clean = scrub_secret_env(dict(os.environ))
    os.environ.clear()
    os.environ.update(_clean)
    os.environ["ZJNOTE_HOME"] = str(work)          # 之后所有 load_settings() 都落在沙箱
    os.environ.pop("ZJNOTE_DATA_DIR", None)
    docs = pick_docs(work, 0)          # S2/S3 全量（实测 1460 篇只需 ~40 s）
    log(f"文档子集：{len(docs)}（--full={args.full}）")

    only = {x.strip() for x in args.only.split(",") if x.strip()}
    todo = [k for k in SECTIONS if not only or k.split("_")[0] in only or k[:2] in only]
    results: dict[str, dict] = {}
    t0 = time.time()
    for name in todo:
        fn = globals()[name]
        t = time.time()
        try:
            if name == "s1_layout":
                res = fn(work, 120 if args.full else 24)
            elif name in ("s2_classify", "s3_cite"):
                res = fn(work, docs)
            elif name == "s5_survey":
                res = fn(work, 0 if args.full else 6)
            else:
                res = fn(work)
        except Exception as e:                                   # noqa: BLE001
            res = {"kind": SECTIONS[name], "digest": "ERR", "count": 0,
                   "items": {f"__error__": f"{type(e).__name__}: {e}"}}
        res["sec"] = round(time.time() - t, 1)
        results[name] = res
        (out / f"{name}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1,
                                                    sort_keys=True), encoding="utf-8")
        n = res.get("count", res.get("pages", 0))
        log(f"{SECTIONS[name]:4s} {name:14s} n={n:5d} digest={res.get('digest')} "
            f"({res['sec']}s)")
    log(f"总耗时 {time.time() - t0:.1f}s → {out}")

    return _run_checks(args, out, todo, results)


def _run_checks(args, out: Path, todo, results: dict) -> int:
    if args.check:
        bad = 0
        for name in todo:
            base = out if args.take else out
            gold_path = (Path(args.baseline) if args.baseline else GOLDEN) / f"{name}.json"
            if not gold_path.exists():
                print(f"✗ 缺基线：{gold_path}")
                bad += 1
                continue
            gold = json.loads(gold_path.read_text(encoding="utf-8"))
            cur = results[name]
            if gold.get("digest") != cur.get("digest"):
                bad += 1
                print(f"✗ {SECTIONS[name]} {name}：digest 不同（基线 {gold.get('digest')} / 现在 {cur.get('digest')}）")
                gi, ci = gold.get("items") or {}, cur.get("items") or {}
                diffs = [k for k in sorted(set(gi) | set(ci)) if gi.get(k) != ci.get(k)]
                print(f"   不一致条目 {len(diffs)}/{len(set(gi) | set(ci))}，前 5 条：")
                for k in diffs[:5]:
                    g, c = gi.get(k), ci.get(k)
                    gs = json.dumps(g, ensure_ascii=False)[:220] if not isinstance(g, str) else g[:220]
                    cs = json.dumps(c, ensure_ascii=False)[:220] if not isinstance(c, str) else (c or "")[:220]
                    print(f"     - {k}\n         基线: {gs}\n         现在: {cs}")
            else:
                print(f"✓ {SECTIONS[name]} {name}：一致（{cur.get('count', cur.get('pages'))} 项）")
        print(f"\n{'全部一致' if not bad else f'{bad} 类不一致'}")
        return 0 if not bad else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
