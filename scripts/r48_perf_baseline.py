#!/usr/bin/env python3
"""第四十八轮 P0-4：三条目标路径 + 启动/首屏的**性能基线 / 对比**工具（零第三方依赖）。

## 为什么是"又"一支性能脚本

本机（WSL + Windows 盘 9p）历史上有 **4 次性能结论被自我推翻**：
  · "37× 加速"实为测量工具自己改了被测系统状态；
  · "9p 比 tmpfs 慢"实为文件系统口径不同；
  · "worktree 缺配置所以慢"假阳性；
  · "老化变慢 107%"实为噪声。
由此固化的纪律，本脚本逐条落实：

1. **测量工具不得改变被测系统状态** —— 只读探针默认只跑只读；任何写库探针
   （整页翻译 / 图内文字 / 导入 / 批量翻译）必须显式 `--allow-write`；冷启动探针
   （spawn 服务、spawn python）必须显式 `--allow-start`。
2. **冷 / 热分开** —— 每个指标都带 `phase`：`cold` / `warm` / `single`；
   报告里分列，绝不把冷样本混进热统计。
3. **先做 A/A 噪声带** —— `--aa` 用**同刻配对交替**（A、B 交替各采一次）量出
   同版本自身的相对噪声带 ε；没有 A/A 带时退化判断只给 3% 底线并标记 `weak`。
4. **同刻配对交替** —— `--aa` 的每个样本对（A_i, B_i）相邻采集，抵消 9p 抖动趋势。
5. **报采样次数** —— 每个指标都记 `n`，判定要求 `n >= --min-n`，单次数字标 `UNJUDGED`。
6. **不拿单次数字下结论** —— 对比只对 `cold` 且 n=1 的指标打 `UNJUDGED`；
   绝对值另有 `--abs-floor-ms` 地板（防微秒级端点被相对噪声误判）。

## 测量矩阵（对应 task-4 的五个测量对象）

| group | 指标 id | 含义 | 门禁 |
|---|---|---|---|
| read | `read.health` / `read.papers` / `read.papers_page2` / `read.search` / `read.settings` | 回归哨兵：性能改动不许把它们弄慢 | 无 |
| read | `read.layout` | 阅读器打开页的首个 API（版面） | 无 |
| read | `read.translation_cached` | 5 篇 ×5 页：`GET /doc/translation` 有 sidecar 的路径（首帧中文的来源） | 无 |
| read | `read.translation_nocache` | 冷页（无 sidecar）：`GET /doc/translation` 的 `available=false` 快路径 | 无 |
| write | `write.translate_blocks.cold` / `.warm` | 冷页 `POST /doc/translate/blocks` 首请求 vs 后续（LLM 整页翻译） | `--allow-write` |
| write | `write.figures.cold` / `.warm` | `GET /doc/figures` 冷（首次识别）/ 热（sidecar 命中），默认只识别不调模型 | `--allow-write` |
| write | `write.import.total` / `write.import.item_total` / `write.import.step.N` | 单篇本地 PDF 导入：总耗时 + job result 的 `timings` 分步 | `--allow-write` + `--import-pdf` |
| write | `write.batch_translate.total` / `.page` | 整篇翻译 15 页：总耗时 + 由 job 进度轮询推出的每页耗时 | `--allow-write` |
| start | `start.import_module.cold` / `.warm` | `import zjnote.api.app` 冷（本工具首个子进程）/ 热（后续子进程） | `--allow-start` |
| start | `start.boot_wall` | `start.sh --boot --trace` 端到端冷启（含等 health 200） | `--allow-start` |
| start | `start.http_health.cold` | 冷启就绪后**第一发** health | `--allow-start` |
| start | `start.trace.<stage>` | `start.sh --trace` 每个阶段的累计毫秒（直接解析 trace 文件） | `--allow-start` |
| frontend | `frontend.<measure>` | 由 `window.__perfProbe()` 导出的 Performance mark/measure（首屏、点击图内文字→首帧） | `--frontend-marks` |

## 用法

```bash
# 0) 只看计划（不联网、不落盘）——开发/门禁期间安全
python3 scripts/r48_perf_baseline.py --dry-run

# 1) 只读基线（安全；可在门禁并行时跑，但结论要标注 I/O 争用）
python3 scripts/r48_perf_baseline.py --out .work/r48/perf/baseline-ro.json

# 2) A/A 噪声带（同版本自身，配对交替；只做只读探针）
python3 scripts/r48_perf_baseline.py --aa --out .work/r48/perf/aa.json

# 3) 正式基线（三条路径 + 启动/首屏；写库与 spawn 需显式授权）
python3 scripts/r48_perf_baseline.py \
    --allow-write --import-pdf data/import/incoming/1706.03762.pdf \
    --allow-start --out .work/r48/perf/r48-baseline.json

# 4) 改造后对比（阈值 = max(基线里的 A/A 噪声带, 3%)）
python3 scripts/r48_perf_baseline.py --allow-write --allow-start \
    --out .work/r48/perf/r48-after.json \
    --compare-baseline .work/r48/perf/r48-baseline.json
```

退出码：`0` 正常；`2` 参数错误；`3` 服务不可达；`4` 对比发现 REGRESS（可作 CI 门）。

## 可测性边界（写进报告，不当结论）

* 本工具**不读 sqlite**：样本（文档/页）来自 `--lib/data/translations`、`data/figures`
  的 sidecar 文件，避免打开真库（WAL 也会写）。
* `import zjnote.api.app` 的"冷"只是**本工具首个子进程**；9p/页缓存无法在不提权的情况下
  清空，所以冷/热只能作为**同机同刻相对量**，不能跨天比绝对值。
* 整篇翻译（导入路径）在 `import_.py` 的页循环里**没有 per-page 打点**，
  所以"每页耗时"用批量翻译端点（`on_page` 进度可轮询）量；导入路径只量总耗时与分步 timings。
* "点击图内文字→首帧""打开页→首块中文可读"发生在**浏览器 DOM**，后端计时量不到；
  故前端 mark 由 `--frontend-marks` 注入（设计见 `.work/r48/perf/frontend-marks-design.md`）。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import platform
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TOOL_VERSION = "1.0.0"
SCHEMA = "r48-perf-baseline/1"
DEFAULT_BASE = "http://127.0.0.1:8788"

# 退化判定：阈值 = max(基线 A/A 噪声带 ε, 相对底线 3%)，且绝对差 > abs_floor_ms。
REL_FLOOR = 0.03
ABS_FLOOR_MS = 5.0

# ---------------------------------------------------------------- 固定样本（可用 --docs / --pin 覆盖）
# 说明：都按"5 篇 ×5 页"口径；选的是**sidecar 稳定存在**的文档，便于跨版本复跑。
# 索引侧不读 sqlite，全部从 --lib 下的 sidecar 目录发现，缺失时按发现规则回退。
TR_DOCS = [
    "ml.multimodal__2501.07451",                 # 88 页 sidecar（p1–p5 全有）
    "ic.general__intelligent-computing-the-latest-advances-challenges-and-fut-3570e5",
    "net.dc-network__2609.23301",
    "ml.agent__2611.17323",
    "net.disaggregation__2610.17644",
]
TR_PAGES = [1, 2, 3, 4, 5]

# 冷页样本：这些 (doc, page) 在 --lib 下**没有** sidecar，是真"冷页"。
# 2608.10605 全篇只有 p7/p24 两个 sidecar，p1–p5 必为冷页（且它自带 18 页图内文字侧车，
# 说明文档在库、版面可读）。
COLD_TR_CASES = [("ml.efficiency__2608.10605", p) for p in (1, 2, 3, 4, 5)]

# 图内文字：冷 = 有图卡但无图内文字 sidecar 的页；热 = 已有 sidecar 的页。
FIG_DOC = "ml.efficiency__2605.15284"           # 36 页有图内文字侧车
FIG_COLD_CANDIDATES = [1, 4, 5, 9, 10, 11, 12, 13, 14]   # 该文档缺侧车且大概率有图卡的页
FIG_WARM_PAGE = 2                                # 该文档已有 p2.zh.json（stage=translated）

# 整篇翻译 15 页：用 88 页那篇，force=true 强制重译前 15 页（页级串行基线）。
BATCH_DOC = "ml.multimodal__2501.07451"
BATCH_PAGES = 15

# 只读探针：id -> (group, 生成 cases 的函数名)。cases 里每项是一次"测量单元"。
# 单 case 探针按 --n 取热样本；多 case（5×5 矩阵）按 --matrix-reps 取热重复。


class ProbeError(RuntimeError):
    """单个探测失败：不中断整轮，记进 notes / skipped。"""


# ---------------------------------------------------------------- HTTP（只用 urllib）
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_req(base: str, method: str, path: str, *, body=None, timeout: float = 60.0) -> dict:
    """发一次请求，返回 {ms, status, json, bytes}。`ms` = 客户端观察到的时间（含读满 body）。"""
    url = base.rstrip("/") + path
    data = None
    headers = {"Accept": "application/json", "Cache-Control": "no-cache"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    t0 = time.perf_counter()
    status = 0
    raw = b""
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read()
            status = int(r.status)
    except urllib.error.HTTPError as e:                     # 4xx/5xx 也算一次完整样本
        raw = e.read() or b""
        status = int(e.code)
    except Exception as e:                                  # noqa: BLE001
        raise ProbeError(f"{method} {path} 失败：{type(e).__name__}: {e}") from e
    ms = (time.perf_counter() - t0) * 1000.0
    try:
        j = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except Exception:                                       # noqa: BLE001
        j = None
    return {"ms": ms, "status": status, "json": j, "bytes": len(raw)}


def http_ok(base: str, method: str, path: str, *, body=None, timeout: float = 60.0) -> tuple[dict, dict]:
    r = http_req(base, method, path, body=body, timeout=timeout)
    if not (200 <= r["status"] < 300):
        raise ProbeError(f"{method} {path} -> HTTP {r['status']}"
                         + (f"（{str((r['json'] or {}).get('error') or '')[:120]}）" if r["json"] else ""))
    return r, (r["json"] or {})


# ---------------------------------------------------------------- 统计
def _pct(sorted_vals: list[float], p: float) -> float:
    """nearest-rank 百分位（n=1 时返回该值；不插值，避免"算出来的漂亮数字"）。"""
    if not sorted_vals:
        return float("nan")
    k = max(1, int(round((p / 100.0) * len(sorted_vals) + 0.4999)))
    return sorted_vals[min(k, len(sorted_vals)) - 1]


def stats_of(values: list[float]) -> dict | None:
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return None
    out = {
        "n": len(vals),
        "min": round(vals[0], 3),
        "p50": round(_pct(vals, 50), 3),
        "p90": round(_pct(vals, 90), 3),
        "max": round(vals[-1], 3),
        "mean": round(sum(vals) / len(vals), 3),
    }
    out["stdev"] = round(statistics.pstdev(vals), 3) if len(vals) > 1 else 0.0
    return out


# ---------------------------------------------------------------- 采集器
class Collector:
    """指标表：一个指标 = (group, unit) + 一串带 phase 的样本。

    刻意不用 dict[str, list[float]]：冷/热必须能分开统计，而"phase"写在样本上
    才能保证 `--aa` 配对时不会把冷样本算进热噪声带。
    """

    def __init__(self) -> None:
        self.metrics: dict[str, dict] = {}
        self.notes: list[dict] = []
        self.skips: dict[str, str] = {}

    def add(self, mid: str, group: str, ms: float, phase: str = "warm", meta: dict | None = None) -> None:
        m = self.metrics.get(mid)
        if m is None:
            m = {"id": mid, "group": group, "unit": "ms", "samples": []}
            self.metrics[mid] = m
        m["samples"].append({"ms": round(float(ms), 3), "phase": phase, **({"meta": meta} if meta else {})})

    def note(self, level: str, msg: str, **extra) -> None:
        self.notes.append({"level": level, "msg": msg, **extra})

    def skip(self, mid: str, reason: str) -> None:
        self.skips[mid] = reason

    def phases(self, mid: str) -> dict[str, list[float]]:
        out: dict[str, list[float]] = {}
        for s in self.metrics.get(mid, {}).get("samples") or []:
            ph = str(s.get("phase") or "warm")
            out.setdefault(ph, []).append(float(s["ms"]))
        return out

    def to_json(self, meta: dict) -> dict:
        metrics = {}
        for mid, m in sorted(self.metrics.items()):
            per = {}
            for ph, vals in sorted(self.phases(mid).items()):
                st = stats_of(vals)
                if st:
                    per[ph] = st
            metrics[mid] = {
                "id": mid, "group": m["group"], "unit": m["unit"],
                "stats": per,
                "samples": m["samples"],
            }
        return {
            "schema": SCHEMA,
            "tool": {"name": "r48_perf_baseline", "version": TOOL_VERSION,
                     "python": platform.python_version(), "argv": sys.argv[1:]},
            **meta,
            "metrics": metrics,
            "skipped": self.skips,
            "notes": self.notes,
            "wall_clock_s": meta.get("wall_clock_s", 0.0),
        }


# ---------------------------------------------------------------- 样本发现（只读文件系统）
def _tr_dir(lib: Path, doc: str) -> Path:
    return lib / "data" / "translations" / doc


def _fig_dir(lib: Path, doc: str) -> Path:
    return lib / "data" / "figures" / doc


def tr_pages(lib: Path, doc: str) -> set[int]:
    d = _tr_dir(lib, doc)
    if not d.is_dir():
        return set()
    return {int(m.group(1)) for f in d.iterdir() for m in [re.match(r"^p(\d+)\.json$", f.name)] if m}


def fig_pages(lib: Path, doc: str) -> set[int]:
    d = _fig_dir(lib, doc)
    if not d.is_dir():
        return set()
    return {int(m.group(1)) for f in d.iterdir()
            for m in [re.match(r"^p(\d+)\.zh\.json$", f.name)] if m}


def discover_tr_docs(lib: Path, want: int = 5) -> list[str]:
    """固定样本缺失时按"sidecar 页数多 → 目录名"回退，保证可复跑且确定性。"""
    d = lib / "data" / "translations"
    if not d.is_dir():
        return []
    rows = []
    for sub in sorted(d.iterdir()):
        if not sub.is_dir():
            continue
        pages = tr_pages(lib, sub.name)
        if {1, 2, 3, 4, 5} <= pages:
            rows.append((len(pages), sub.name))
    rows.sort(key=lambda r: (-r[0], r[1]))
    return [name for _, name in rows[:want]]


def discover_fig_warm(lib: Path) -> list[tuple[str, int]]:
    """已有图内文字 sidecar 的 (doc, page)，优先固定文档。"""
    if FIG_WARM_PAGE in fig_pages(lib, FIG_DOC):
        return [(FIG_DOC, FIG_WARM_PAGE)]
    d = lib / "data" / "figures"
    if not d.is_dir():
        return []
    out = []
    for sub in sorted(d.iterdir(), key=lambda p: p.name):
        if sub.is_dir():
            for pg in sorted(fig_pages(lib, sub.name)):
                out.append((sub.name, pg))
                if len(out) >= 3:
                    return out
    return out


def discover_fig_cold(lib: Path, limit: int) -> list[tuple[str, int]]:
    """有图卡但无图内文字 sidecar 的候选页（从固定文档起，再全库回退）。"""
    have = fig_pages(lib, FIG_DOC)
    cand = [(FIG_DOC, p) for p in FIG_COLD_CANDIDATES if p not in have]
    if len(cand) >= limit:
        return cand[:limit]
    d = lib / "data" / "figures"
    if d.is_dir():
        for sub in sorted(d.iterdir(), key=lambda p: p.name):
            if not sub.is_dir():
                continue
            pages = fig_pages(lib, sub.name)
            if not pages:
                continue
            mx = max(pages)
            for p in range(1, min(mx, 6) + 1):
                if p not in pages and (sub.name, p) not in cand:
                    cand.append((sub.name, p))
                    if len(cand) >= limit:
                        return cand
    return cand[:limit]


def cold_tr_cases(lib: Path, limit: int) -> list[tuple[str, int]]:
    """无 sidecar 的冷页（固定样本优先，再按全库缺页回退）。"""
    out = [(doc, p) for doc, p in COLD_TR_CASES if p not in tr_pages(lib, doc)]
    if len(out) >= limit:
        return out[:limit]
    d = lib / "data" / "translations"
    if d.is_dir():
        for sub in sorted(d.iterdir(), key=lambda p: p.name):
            if not sub.is_dir():
                continue
            pages = tr_pages(lib, sub.name)
            if not pages:
                continue
            for p in range(1, min(max(pages), 8) + 1):
                if p not in pages and (sub.name, p) not in out:
                    out.append((sub.name, p))
                    if len(out) >= limit:
                        return out
    return out[:limit]


# ---------------------------------------------------------------- 读探针
def _run_http_cases(ctx, c: Collector, mid: str, group: str, cases: list[dict],
                    reps: int, cold_first: bool, timeout: float, judge_keys: tuple[str, ...] = ()) -> None:
    """对一组 case 采 1 轮冷 + reps 轮热。

    case 形如 {"path": "/api/v1/health", "meta": {...}}；`judge_keys` 用于把响应里的
    自证字段（如 `available/from_sidecar/stage`）写进 meta —— 防止"以为在测缓存命中，
    其实打到了空响应"。
    """
    if not cases:
        c.skip(mid, "no cases resolved")
        return
    # 预热/冷样本：每个 case 的**第一次**请求（服务端可能是首触，如 realign 缓存未命中）
    for i, case in enumerate(cases):
        if cold_first:
            try:
                r, j = http_ok(ctx.base, "GET", case["path"], timeout=timeout)
                meta = dict(case.get("meta") or {})
                for k in judge_keys:
                    if isinstance(j, dict) and k in j:
                        meta[k] = j.get(k)
                c.add(mid, group, r["ms"], phase="cold", meta=meta)
            except ProbeError as e:
                c.note("warn", f"{mid} cold case#{i} 失败：{e}", case=case.get("meta"))
        else:
            try:                                              # 无冷相位的探针先丢弃一发做预热
                http_ok(ctx.base, "GET", case["path"], timeout=timeout)
            except ProbeError:
                pass
    # 热样本：reps 轮 × 全部 case
    ok_any = False
    for _ in range(max(1, reps)):
        for case in cases:
            try:
                r, j = http_ok(ctx.base, "GET", case["path"], timeout=timeout)
            except ProbeError as e:
                c.note("warn", f"{mid} warm 失败：{e}", case=case.get("meta"))
                continue
            meta = dict(case.get("meta") or {})
            for k in judge_keys:
                if isinstance(j, dict) and k in j:
                    meta[k] = j.get(k)
            c.add(mid, group, r["ms"], phase="warm", meta=meta)
            ok_any = True
    if not ok_any:
        c.skip(mid, "all warm samples failed")


def read_probe_specs(ctx) -> list[dict]:
    """只读探针清单。顺序固定（回归哨兵在前，重活在后）。"""
    docs = ctx.tr_docs
    specs: list[dict] = [
        {"id": "read.health", "path": "/api/v1/health", "reps": ctx.n, "cold": True,
         "meta": {"note": "回归哨兵：健康检查",
                  "cold_note": "cold=本工具首个探针请求；服务此刻已运行，"
                               "真正的冷启 health 见 start.http_health.cold"}},
        {"id": "read.papers", "path": "/api/v1/papers?per=40", "reps": ctx.n, "cold": True,
         "meta": {"note": "回归哨兵：文献池首屏"}},
        {"id": "read.papers_page2", "path": "/api/v1/papers?per=40&page=2", "reps": ctx.n,
         "cold": True, "meta": {"note": "回归哨兵：文献池翻页"}},
        {"id": "read.search",
         "path": "/api/v1/search?q=silicon%20photonics&limit=12", "reps": ctx.n, "cold": True,
         "meta": {"note": "回归哨兵：检索"}},
        {"id": "read.settings", "path": "/api/v1/settings", "reps": ctx.n, "cold": True,
         "meta": {"note": "回归哨兵：设置页（含用量记忆）"}},
    ]
    # 版面：5 篇各取第 1 页（矩阵；热的重复 2 轮）
    specs.append({
        "id": "read.layout", "group": "read", "reps": ctx.matrix_reps, "cold": True,
        "cases": [{"path": f"/api/v1/doc/layout?doc_id={_q(doc)}&page=1", "meta": {"doc": doc, "page": 1}}
                  for doc in docs],
        "judge": ("page", "pages"),
        "meta": {"note": "阅读器打开页的首个 API（版面）"},
    })
    # 译文缓存：5 篇 ×5 页
    specs.append({
        "id": "read.translation_cached", "group": "read", "reps": ctx.matrix_reps, "cold": True,
        "cases": [{"path": "/api/v1/doc/translation?doc_id=" + _q(doc) + f"&page={p}&target=zh",
                   "meta": {"doc": doc, "page": p}}
                  for doc in docs for p in TR_PAGES],
        "judge": ("available", "from_sidecar"),
        "meta": {"note": "有 sidecar 的译文缓存路径（首帧中文来源）；要求 available=true"},
    })
    # 冷页：无 sidecar 的快路径
    cold = ctx.cold_tr_cases
    specs.append({
        "id": "read.translation_nocache", "group": "read", "reps": ctx.matrix_reps, "cold": True,
        "cases": [{"path": "/api/v1/doc/translation?doc_id=" + _q(doc) + f"&page={p}&target=zh",
                   "meta": {"doc": doc, "page": p}}
                  for doc, p in cold],
        "judge": ("available", "from_sidecar"),
        "meta": {"note": "冷页（无 sidecar）：应 available=false 且毫秒级返回"},
    })
    return specs


def _q(s: str) -> str:
    """URL query 值编码：doc_id 含 `/` 与 `.`，只需转义 & # 等保留字符。"""
    return urllib.request.quote(str(s), safe="/._-")


def run_read(ctx, c: Collector) -> None:
    for spec in read_probe_specs(ctx):
        cases = spec.get("cases")
        if cases is None:
            if not ctx.selected(spec["id"]):
                continue
            cases = [{"path": spec["path"], "meta": spec.get("meta") or {}}]
        else:
            if not ctx.selected(spec["id"]):
                continue
        try:
            _run_http_cases(ctx, c, spec["id"], "read", cases, reps=spec["reps"],
                            cold_first=spec["cold"], timeout=ctx.timeout,
                            judge_keys=spec.get("judge") or ())
        except Exception as e:                                # noqa: BLE001
            c.note("error", f"{spec['id']} 整体失败：{type(e).__name__}: {e}")


# ---------------------------------------------------------------- 写探针（--allow-write）
def run_translate_blocks(ctx, c: Collector) -> None:
    """冷页 `POST /doc/translate/blocks`（整页 LLM 翻译）首请求 vs 后续（LLM 缓存命中）。"""
    mid = "write.translate_blocks"
    if not ctx.selected(mid):
        return
    if not ctx.allow_write:
        c.skip(mid, "写探针需 --allow-write")
        return
    pages = ctx.cold_tr_cases[:ctx.write_cold_max]
    if not pages:
        c.skip(mid, "没有可用冷页（sidecar 已覆盖）")
        return
    timeout = max(ctx.timeout, 240.0)
    for doc, p in pages:
        body = {"doc_id": doc, "page": p, "target": "zh"}
        phase = "cold"
        for rep in range(1 + ctx.matrix_reps):
            try:
                r, j = http_ok(ctx.base, "POST", "/api/v1/doc/translate/blocks",
                               body=body, timeout=timeout)
            except ProbeError as e:
                c.note("warn", f"{mid} {doc} p{p} 失败：{e}")
                break
            meta = {"doc": doc, "page": p, "rep": rep}
            if isinstance(j, dict):
                st = j.get("stats") or {}
                meta.update({"blocks": len(j.get("blocks") or []),
                             "cached": st.get("cached"), "failed": st.get("failed")})
            c.add(mid, "write", r["ms"], phase=phase, meta=meta)
            phase = "warm"                                  # 首请求冷，其余按热记
    # 冷/热拆成两个指标更好读：把同一批样本按 phase 另存一份别名指标（统计量已在 samples 里）
    _split_phases(c, mid, "write.translate_blocks.cold", "write.translate_blocks.warm")


def _split_phases(c: Collector, mid: str, cold_id: str, warm_id: str) -> None:
    """把一个指标的冷/热样本**拆成两个指标**（报告表里冷热分列），原指标不再保留。"""
    src = c.metrics.pop(mid, None) or {}
    for s in list(src.get("samples") or []):
        target = cold_id if s.get("phase") == "cold" else warm_id
        c.add(target, "write", float(s["ms"]), phase=str(s.get("phase") or "warm"),
              meta=s.get("meta"))


def run_figures(ctx, c: Collector) -> None:
    """`GET /doc/figures&translate=false`：冷（首次识别）/ 热（sidecar 命中）。

    为什么默认 `translate=false`：只识别是**本地 OCR**，不烧 token；带翻译的路径
    （translate=true）会调模型，成本高、波动大，是 P2-4 的加速对象，基线里单独用
    `--figures-llm` 才跑。
    """
    mid = "write.figures"
    if not ctx.selected(mid):
        return
    if not ctx.allow_write:
        c.skip(mid, "写探针需 --allow-write")
        return
    timeout = max(ctx.timeout, 240.0)
    # ---- 热：已有 sidecar 的页，命中应为毫秒级
    warm = discover_fig_warm(ctx.lib)
    if not warm:
        c.skip("write.figures.warm", "没有已识别的图内文字 sidecar")
    else:
        doc, p = warm[0]
        for rep in range(ctx.n):
            path = f"/api/v1/doc/figures?doc_id={_q(doc)}&page={p}&target=zh&translate=false"
            try:
                r, j = http_ok(ctx.base, "GET", path, timeout=timeout)
            except ProbeError as e:
                c.note("warn", f"write.figures.warm 失败：{e}")
                break
            meta = {"doc": doc, "page": p, "rep": rep}
            if isinstance(j, dict):
                meta.update({"regions": len(j.get("regions") or []), "stage": j.get("stage")})
            c.add("write.figures.warm", "write", r["ms"], phase="warm", meta=meta)
    # ---- 冷：无 sidecar 的页，首次识别（OCR + 写 sidecar）
    cold = discover_fig_cold(ctx.lib, ctx.fig_cold_max)
    if not cold:
        c.skip("write.figures.cold", "没有可用的冷页候选")
        return
    for doc, p in cold:
        path = f"/api/v1/doc/figures?doc_id={_q(doc)}&page={p}&target=zh&translate=false"
        try:
            r, j = http_ok(ctx.base, "GET", path, timeout=timeout)
        except ProbeError as e:
            c.note("warn", f"write.figures.cold {doc} p{p} 失败：{e}")
            continue
        regs = len((j or {}).get("regions") or []) if isinstance(j, dict) else 0
        meta = {"doc": doc, "page": p, "regions": regs,
                "stage": (j or {}).get("stage") if isinstance(j, dict) else None}
        # 0 图区 = 这页没有图卡，不是一次有效的"OCR 冷样本"；单独记，报告里说明会被剔除
        mid_eff = "write.figures.cold" if regs > 0 else "write.figures.cold.empty"
        c.add(mid_eff, "write", r["ms"], phase="cold", meta=meta)
    if not c.metrics.get("write.figures.cold"):
        c.skip("write.figures.cold",
               "候选页都返回 0 图区（这些页没有图卡，不是有效 OCR 冷样本）")
    if ctx.figures_llm and ctx.selected("write.figures.llm"):
        _run_figures_llm(ctx, c)


def _run_figures_llm(ctx, c: Collector) -> None:
    """带翻译的图内文字（translate=true）：会调模型，`--figures-llm` 才跑。"""
    cold = discover_fig_cold(ctx.lib, ctx.fig_cold_max)
    timeout = max(ctx.timeout, 300.0)
    for doc, p in cold:
        path = f"/api/v1/doc/figures?doc_id={_q(doc)}&page={p}&target=zh&translate=true"
        try:
            r, j = http_ok(ctx.base, "GET", path, timeout=timeout)
        except ProbeError as e:
            c.note("warn", f"write.figures.llm 失败：{e}")
            continue
        st = (j or {}).get("stats") or {} if isinstance(j, dict) else {}
        c.add("write.figures.llm.cold", "write", r["ms"], phase="cold",
              meta={"doc": doc, "page": p, "translated": st.get("translated"),
                    "untranslated": st.get("untranslated"), "stage": (j or {}).get("stage")})


def run_import(ctx, c: Collector) -> None:
    """单篇本地 PDF 导入（不选整篇翻译）：POST /import -> 轮询 job -> 读 result 的 timings。"""
    mid = "write.import"
    if not ctx.selected(mid):
        return
    if not ctx.allow_write:
        c.skip(mid, "写探针需 --allow-write")
        return
    if not ctx.import_pdf:
        c.skip(mid, "未指定 --import-pdf（导入会写真实库，必须显式给样本文件）")
        return
    pdf = Path(ctx.import_pdf)
    if not pdf.is_file():
        c.skip(mid, f"--import-pdf 不存在：{pdf}")
        return
    # 只读预检（**默认不做**，`--import-precheck` 才做）：
    # `/import/check` 会调 `_existing_doc()` 扫 papers/ 下全部文档目录——本机 9p 实测 ~22s。
    # 放在导入测量**之前**会把 1400 个目录的 dentry/页缓存全部预热，直接把被测的导入过程"变快"，
    # 违反纪律①（测量工具不得改变被测系统状态）。需要知道"是否已在库"时显式开，并接受该偏差。
    dup = None
    if ctx.import_precheck:
        try:
            _, j = http_ok(ctx.base, "POST", "/api/v1/import/check",
                           body={"files": [pdf.name]}, timeout=max(ctx.timeout, 180.0))
            items = (j or {}).get("items") or []
            if items:
                dup = bool(items[0].get("duplicate"))
        except ProbeError as e:
            c.note("warn", f"import/check 失败（不影响测量）：{e}")
    else:
        c.note("info", "import 未做重复预检（避免 22s 目录扫描预热缓存从而污染导入测量）",
               switch="--import-precheck")
    try:
        raw = pdf.read_bytes()
        b64 = base64.b64encode(raw).decode("ascii")
    except OSError as e:
        c.skip(mid, f"读不了 --import-pdf：{e}")
        return
    # **不许用原文件名上传**：服务端会把它写进 data/import/incoming/<name> 并在导入成功后
    # 删除（v1.31.0 的暂存件清理）。若直接复用原文件名，样本 PDF 会被当成暂存件吃掉。
    # 加 r48perf-<sha8>- 前缀后 arXiv 号仍在名字里（重复预检照常），且与既有暂存件不会撞。
    import hashlib as _hl
    stage_name = f"r48perf-{_hl.sha256(raw).hexdigest()[:8]}-{pdf.name}"
    for sample_i in range(ctx.import_n):
        body = {"files": [{"name": stage_name, "b64": b64}],
                "domain": "auto", "note": "none", "translate": False,
                "target": "zh", "force": True}
        t0 = time.perf_counter()
        try:
            _, j = http_ok(ctx.base, "POST", "/api/v1/import", body=body, timeout=ctx.timeout)
        except ProbeError as e:
            c.note("warn", f"import 提交失败：{e}")
            break
        jid = (j or {}).get("job_id")
        if not jid:
            c.note("warn", f"import 未返回 job_id：{str(j)[:160]}")
            break
        job = _wait_job(ctx, jid, timeout=ctx.import_timeout)
        wall_ms = (time.perf_counter() - t0) * 1000.0
        if job is None:
            c.note("warn", f"import job {jid} 超时未完成（>{ctx.import_timeout}s）")
            break
        c.add("write.import.total", "write", wall_ms, phase="cold",
              meta={"pdf": str(pdf), "staged_name": stage_name,
                    "duplicate_precheck": dup, "sample": sample_i,
                    "job_status": job.get("status"), "deduped": (j or {}).get("deduped")})
        res = job.get("result") or {}
        items = res.get("items") or []
        if not items:
            c.note("warn", "import job 无 items（结果为空）", job_status=job.get("status"))
            continue
        it = items[0] or {}
        if it.get("total_s") is not None:
            c.add("write.import.item_total", "write", float(it["total_s"]) * 1000.0,
                  phase="cold", meta={"ok": it.get("ok"), "partial": it.get("partial"),
                                      "duplicate": bool(it.get("duplicate")),
                                      "doc_id": it.get("doc_id")})
        for idx, step in enumerate(it.get("timings") or []):
            c.add(f"write.import.step.{idx}", "write", float(step.get("s") or 0) * 1000.0,
                  phase="cold", meta={"step": step.get("step"), "idx": idx})
        if it.get("ok") is False:
            c.note("warn", f"import 样本返回 ok=false：{str(it.get('error'))[:160]}")


def _derive_page_ms(page_marks: list[tuple[int, float, str]]) -> list[dict]:
    """把 job 进度标记（page_no, 相对秒, msg）折成**每页耗时**（第一页从任务开始算）。

    纯函数，便于离线校验：轮询间隔决定分辨率（默认 100ms），所以每页耗时有量化误差；
    报告里 `poll_ms` 会一起落盘，避免把量化误差读成真实差异。
    """
    out: list[dict] = []
    prev = 0.0
    for page_no, t_rel, msg in page_marks:
        out.append({"page": page_no, "ms": round(max(0.0, (t_rel - prev) * 1000.0), 3),
                    "msg": msg})
        prev = t_rel
    return out


def _wait_job(ctx, job_id: str, *, timeout: float, poll: float = 0.2) -> dict | None:
    """轮询 job 到终态（不是 running/queued/cancelling）。"""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            _, j = http_ok(ctx.base, "GET", f"/api/v1/jobs/{_q(job_id)}", timeout=max(10.0, ctx.timeout))
        except ProbeError:
            time.sleep(poll)
            continue
        last = j
        st = str((j or {}).get("status") or "")
        if st not in ("queued", "running", "cancelling", "cancelled-pending"):
            return j
        time.sleep(poll)
    return last if (last and str(last.get("status")) not in ("queued", "running")) else None


def run_batch_translate(ctx, c: Collector) -> None:
    """整篇翻译 15 页：POST /batch/translate(force=true) -> 轮询进度 -> 总耗时 + 每页耗时。

    每页耗时只能**从 job 进度轮询推**（`on_page` 的消息里有 `p<N>`）；轮询间隔
    `--poll-ms` 会带来量化误差（默认 100 ms），报告里如实标注。
    """
    mid = "write.batch_translate"
    if not ctx.selected(mid):
        return
    if not ctx.allow_write:
        c.skip(mid, "写探针需 --allow-write")
        return
    doc = ctx.batch_doc or BATCH_DOC
    body = {"doc_ids": [doc], "force": True, "target": "zh",
            "mode": "full", "max_pages": ctx.batch_pages}
    t0 = time.perf_counter()
    try:
        _, j = http_ok(ctx.base, "POST", "/api/v1/batch/translate", body=body, timeout=ctx.timeout)
    except ProbeError as e:
        c.skip(mid, f"batch/translate 提交失败：{e}")
        return
    jid = (j or {}).get("job_id")
    if not jid:
        # 409 = 预算估算没通过；报告里要能看见原因
        c.skip(mid, f"batch/translate 未启动：{str(j)[:200]}")
        return
    page_marks: list[tuple[int, float, str]] = []      # (page_no, 相对秒, msg)
    deadline = time.time() + ctx.import_timeout
    last_done = 0
    last = None
    while time.time() < deadline:
        try:
            _, jj = http_ok(ctx.base, "GET", f"/api/v1/jobs/{_q(jid)}", timeout=max(10.0, ctx.timeout))
        except ProbeError:
            time.sleep(ctx.poll_ms / 1000.0)
            continue
        last = jj
        done = int((jj or {}).get("progress_done") or 0)
        if done > last_done:
            last_done = done
            msg = str((jj or {}).get("progress_msg") or "")
            m = re.search(r"\bp(\d+)\b", msg)
            page_no = int(m.group(1)) if m else done
            page_marks.append((page_no, time.perf_counter() - t0, msg))
        st = str((jj or {}).get("status") or "")
        if st not in ("queued", "running", "cancelling"):
            break
        time.sleep(ctx.poll_ms / 1000.0)
    total_ms = (time.perf_counter() - t0) * 1000.0
    status = str((last or {}).get("status") or "")
    c.add("write.batch_translate.total", "write", total_ms, phase="cold",
          meta={"doc": doc, "pages": ctx.batch_pages, "status": status,
                "pages_seen": len(page_marks), "poll_ms": ctx.poll_ms})
    for row in _derive_page_ms(page_marks):
        c.add("write.batch_translate.page", "write", row["ms"], phase="cold",
              meta={"page": row["page"], "msg": row["msg"], "poll_ms": ctx.poll_ms})
    # 覆盖检查：轮询间隔内若一页已翻完，会**漏采页面标记** → 每页耗时会少算一页。
    # 不掩盖：把漏采数与轮询间隔一起落盘/告警，避免把量化误差当真实差异。
    done_final = int((last or {}).get("progress_done") or 0)
    if done_final > len(page_marks):
        c.note("warn", f"batch_translate 进度轮询漏采 {done_final - len(page_marks)} 页"
                       f"（poll=${{}}ms）".replace("${}", str(ctx.poll_ms)),
               pages_seen=len(page_marks), progress_done=done_final, poll_ms=ctx.poll_ms)
    if status not in ("done", "finished", "ok", ""):
        c.note("warn", f"batch_translate 终态为 {status}（可能被暂停/失败）",
               result=str((last or {}).get("error") or "")[:160])


# ---------------------------------------------------------------- 启动探针（--allow-start）
_IMPORT_CODE = ("import time,sys;"
                "t=time.perf_counter();"
                "import zjnote.api.app;"
                "print('%.3f' % ((time.perf_counter()-t)*1000))")


def _py_env(lib: Path) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{lib}:{lib / '.pylibs'}" + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.setdefault("ZJNOTE_HOME", str(lib))
    # 度量进程**只读**块缓存（与 scripts/baseline_snapshot.py 同口径）：不许与服务工作线程抢写
    env.setdefault("ZJNOTE_BLOCKS_CACHE_WRITE", "0")
    return env


def run_import_module(ctx, c: Collector) -> None:
    mid = "start.import_module"
    if not ctx.selected(mid):
        return
    if not ctx.allow_start:
        c.skip(mid, "启动探针需 --allow-start（spawn 子进程）")
        return
    env = _py_env(ctx.lib)
    for i in range(1 + ctx.n):
        try:
            r = subprocess.run([sys.executable, "-c", _IMPORT_CODE], cwd=str(ctx.lib),
                               env=env, capture_output=True, text=True, timeout=180)
        except subprocess.TimeoutExpired:
            c.note("warn", f"{mid} 子进程超时（>180s）")
            break
        out = (r.stdout or "").strip().splitlines()
        if r.returncode != 0 or not out:
            c.note("warn", f"{mid} 子进程失败：rc={r.returncode} err={(r.stderr or '')[-200:]}")
            break
        try:
            ms = float(out[-1])
        except ValueError:
            c.note("warn", f"{mid} 输出不可解析：{out[-1][:120]}")
            break
        c.add(mid, "start", ms, phase="cold" if i == 0 else "warm",
              meta={"subprocess": i, "note": "cold=本工具首个子进程（页缓存预热不可控）"})


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def run_service_boot(ctx, c: Collector) -> None:
    """`start.sh --boot --trace` 冷启到 health 200；解析 trace 分阶段。

    状态保护（纪律①）：start.sh 会写 `data/.port` / `data/.server.pid` 与 trace 日志。
    本探针在调用前后**备份并恢复**这两个文件，只额外留下 trace 日志（证据）。
    绝不调用 `start.sh --stop`（它会杀掉本目录**所有** zjnote serve，包括正在跑的门禁实例）。
    """
    mid = "start.boot_wall"
    if not ctx.selected(mid) and not ctx.selected("start.trace."):
        return
    if not ctx.allow_start:
        c.skip(mid, "冷启动探针需 --allow-start（spawn 服务，会占用 9p I/O）")
        return
    script = ctx.lib / "start.sh"
    if not script.is_file():
        c.skip(mid, f"找不到 {script}")
        return
    data = ctx.lib / "data"
    port_file, pid_file = data / ".port", data / ".server.pid"
    bak = {}
    for f in (port_file, pid_file):
        bak[f] = f.read_bytes() if f.is_file() else None
    traces_before = set((data / "logs").glob("start-trace-*.log")) if (data / "logs").is_dir() else set()
    env = _py_env(ctx.lib)
    env.pop("ZJNOTE_DATA_DIR", None)      # 显式黑名单：否则 start.sh 与服务的 data 目录会错位
    try:
        for i in range(max(1, ctx.start_n)):
            port = _free_port()
            t0 = time.perf_counter()
            cmd = ["bash", str(script), "--boot", "--trace", "--no-open", "--port", str(port)]
            try:
                r = subprocess.run(cmd, cwd=str(ctx.lib), env=env, capture_output=True,
                                   text=True, timeout=ctx.boot_timeout)
            except subprocess.TimeoutExpired:
                c.note("warn", f"{mid} start.sh --boot 超时（>{ctx.boot_timeout}s）")
                break
            wall_ms = (time.perf_counter() - t0) * 1000.0
            stdout = r.stdout or ""
            ready = re.search(r"ZJNOTE_READY version=(\S+) port=(\d+) pid=(\d+)", stdout)
            if not ready:
                c.note("warn", f"{mid} 未拿到 ZJNOTE_READY（rc={r.returncode}）："
                               f"{(r.stderr or stdout or '')[-300:]}",
                       stage="boot")
                break
            real_port = int(ready.group(2))
            pid = int(ready.group(3))
            if ctx.selected(mid):
                c.add(mid, "start", wall_ms, phase="cold",
                      meta={"port_requested": port, "port_actual": real_port, "pid": pid,
                            "sample": i, "note": "start.sh --boot 端到端（含等 health 200）"})
            # 冷启就绪后的第一发 health（此时才是"服务活着"的第一手观察）
            if ctx.selected("start.http_health"):
                try:
                    rq = http_req(ctx.base if ctx.base_port == real_port
                                  else f"http://127.0.0.1:{real_port}",
                                  "GET", "/api/v1/health", timeout=10.0)
                    c.add("start.http_health.cold", "start", rq["ms"], phase="cold",
                          meta={"port": real_port, "status": rq["status"]})
                except ProbeError as e:
                    c.note("warn", f"start.http_health 失败：{e}")
            # trace 解析
            if ctx.selected("start.trace."):
                _parse_trace(ctx, c, data, traces_before, ready.group(1))
            _kill_our_server(ctx, c, real_port, pid)
            _restore_files(bak)
            time.sleep(0.5)
    finally:
        _restore_files(bak)


def _restore_files(bak: dict) -> None:
    for f, content in bak.items():
        try:
            if content is None:
                f.unlink(missing_ok=True)
            else:
                f.write_bytes(content)
        except OSError:
            pass


def _pid_on_port(port: int) -> int:
    """按 /proc 找监听该端口的 `zjnote serve` 进程（只认 cmdline 同时含两者）。

    为什么要它：`start.sh` 用 `setsid nohup "$PY" -m zjnote serve &`，`$!` 有可能是
    setsid 包装进程；包装进程退出后真正的服务仍在监听 —— 只 kill(READY 里的 pid)
    会留下孤儿实例。这里做兜底，**绝不**用 `start.sh --stop`（它会杀掉本目录所有服务）。
    """
    for d in Path("/proc").glob("[0-9]*"):
        try:
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if "-m zjnote serve" not in cmd or f"--port {port}" not in cmd:
            continue
        try:
            return int(d.name)
        except ValueError:
            continue
    return 0


def _kill_our_server(ctx, c: Collector, port: int, pid: int) -> None:
    """只杀**本次 spawn** 的 pid（绝不用 start.sh --stop）。"""
    target = pid
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(target, sig)
        except OSError:
            pass
        for _ in range(30):
            if not _port_alive(port):
                return
            time.sleep(0.2)
        # pid 不是真正的监听者（setsid 包装）→ 按端口找到真 pid 再杀
        real = _pid_on_port(port)
        if real and real != target:
            c.note("info", f"冷启实例 pid={pid} 不是监听者，按端口 {port} 找到 pid={real}")
            target = real
    if _port_alive(port):
        c.note("error", f"冷启实例 port={port} 仍在监听（pid={pid}）")


def _port_alive(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _trace_stage_slug(name: str) -> str:
    """trace 阶段名 → **稳定**的指标 id 后缀（跨次可对比）。

    为什么必须归一：start.sh 的阶段名里带动态值（`pick-port（41803）`、
    `daemon-ready（4s）`、`parse-args（port=… daemon=1 boot=1）`）。若原样当指标 id，
    每次端口/等待秒数不同 ⇒ id 不同 ⇒ 对比时全是 MISSING/NEW，等于无法对比。
    规则：括号内容**含数字** ⇒ 丢掉括号（它是动态量）；否则保留（如 `（戳记命中）`
    是分支标记，必须保留，否则两种代码路径会被混成一个指标）；中文/空格 → `-`。
    """
    s = str(name or "").strip()
    m = re.match(r"^(.*?)[（(](.*)[）)]\s*$", s)
    if m and re.search(r"\d", m.group(2)):
        s = m.group(1).strip()
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "-", s).strip("-")
    return s or "stage"


def _parse_trace(ctx, c: Collector, data: Path, before: set, version: str) -> None:
    logs = data / "logs"
    if not logs.is_dir():
        return
    cands = [p for p in logs.glob("start-trace-*.log") if p not in before]
    if not cands:
        c.note("warn", "没找到新的 start-trace 文件（--trace 未生效？）")
        return
    latest = max(cands, key=lambda p: p.stat().st_mtime)
    stages: list[tuple[str, float]] = []
    try:
        for line in latest.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"\[trace\] \+(\d+)ms (.+)$", line.strip())
            if m:
                stages.append((m.group(2).strip(), float(m.group(1))))
    except OSError:
        return
    for name, ms in stages:
        c.add(f"start.trace.{_trace_stage_slug(name)}", "start", ms, phase="cold",
              meta={"stage": name, "trace_file": str(latest), "version": version,
                    "note": "累计毫秒（从 start.sh 进程启动算起）"})
    c.note("info", f"trace 已解析：{latest}（{len(stages)} 阶段）",
           trace=str(latest), stages=[s[0] for s in stages])


# ---------------------------------------------------------------- 前端 mark 注入
def load_frontend_marks(ctx, c: Collector) -> None:
    """消费 `window.__perfProbe()` 导出的 JSON（格式见 .work/r48/perf/frontend-marks-design.md）。

    支持两种形态：{"measures":[{"name":..,"ms":..,"phase":..}]} 或 {"zj:trans.firstzh": 342.1}
    接受裸 map 是为了手写/临时采集也用得上。
    """
    if not ctx.frontend_marks:
        c.skip("frontend", "未提供 --frontend-marks")
        return
    path = Path(ctx.frontend_marks)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        c.skip("frontend", f"--frontend-marks 解析失败：{e}")
        return
    items: list[dict] = []
    if isinstance(data, dict) and isinstance(data.get("measures"), list):
        items = [x for x in data["measures"] if isinstance(x, dict)]
    elif isinstance(data, dict):
        items = [{"name": k, "ms": v} for k, v in data.items() if isinstance(v, (int, float))]
    elif isinstance(data, list):
        items = [x for x in data if isinstance(x, dict)]
    if not items:
        c.skip("frontend", "mark 文件里没有可用的 measures")
        return
    for it in items:
        name = str(it.get("name") or "").strip()
        try:
            ms = float(it.get("ms"))
        except (TypeError, ValueError):
            continue
        if not name:
            continue
        mid = "frontend." + re.sub(r"^zj:", "", name).strip()
        phase = str(it.get("phase") or ("cold" if "cold" in mid else "warm"))
        c.add(mid, "frontend", ms, phase=phase, meta={"source": str(path)})
    c.note("info", f"前端 mark 已注入 {len(items)} 条（{path}）")


# ---------------------------------------------------------------- 环境快照 / 争用标记
def host_snapshot(lib: Path) -> dict:
    snap: dict = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu_count": os.cpu_count(),
        "cwd": os.getcwd(),
        "lib": str(lib),
    }
    try:
        snap["loadavg"] = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        snap["loadavg"] = None
    try:
        mem = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition(":")
            mem[k.strip()] = v.strip()
        avail_kb = int(str(mem.get("MemAvailable", "0 kB")).split()[0])
        snap["mem_available_mb"] = round(avail_kb / 1024.0, 1)
    except (OSError, ValueError, IndexError):
        snap["mem_available_mb"] = None
    try:
        du = shutil.disk_usage(str(lib))
        snap["disk_free_gb"] = round(du.free / (1024 ** 3), 2)
    except OSError:
        snap["disk_free_gb"] = None
    return snap


def contention_check(ctx, c: Collector) -> dict:
    """采集时的争用证据：内存/负载/后台任务数。结论必须能看出"是否与门禁并行"。"""
    info: dict = {}
    try:
        _, j = http_ok(ctx.base, "GET", "/api/v1/health", timeout=5.0)
        info["service_version"] = (j or {}).get("version")
        info["service_build"] = (j or {}).get("build")
        st = (j or {}).get("stats") or {}
        info["documents"] = st.get("documents")
    except ProbeError as e:
        info["health_error"] = str(e)
    try:
        _, j = http_ok(ctx.base, "GET", "/api/v1/jobs", timeout=10.0)
        jobs = (j or {}).get("jobs") or []
        busy = [x for x in jobs if str(x.get("status")) in ("running", "queued")]
        info["jobs_busy"] = len(busy)
        info["jobs_busy_names"] = [str(x.get("name"))[:40] for x in busy[:5]]
    except ProbeError:
        info["jobs_busy"] = None
    host = host_snapshot(ctx.lib)
    info["host"] = host
    load = (host.get("loadavg") or [0])[0] or 0
    mem = host.get("mem_available_mb") or 0
    reasons = []
    if mem and mem < ctx.min_available_mb:
        reasons.append(f"MemAvailable {mem}MB < {ctx.min_available_mb}MB")
    if load and host.get("cpu_count") and load > float(host["cpu_count"]) * 1.5:
        reasons.append(f"loadavg1 {load} > 1.5×CPU")
    if info.get("jobs_busy"):
        reasons.append(f"服务有 {info['jobs_busy']} 个后台任务在跑")
    info["contended"] = bool(reasons)
    info["contended_reasons"] = reasons
    if reasons:
        c.note("warn", "采集期存在 I/O/内存争用：结论只做『不劣化』判断，不做加速宣称",
               reasons=reasons)
    return info


# ---------------------------------------------------------------- A/A 噪声带
def run_aa(ctx, c: Collector) -> dict:
    """同刻配对交替 A/A：同一目标上相邻采 A、B 各一发，量出**同版本自身**的相对噪声带。

    返回 {metric_id: {"epsilon_rel", "n_pairs", "median_abs_rel", "samples_a":.., ..}}。
    规则：ε = p95(|A_i−B_i| / ((A_i+B_i)/2))，再取 max(ε, 3%) —— 3% 是"低于它不判"的底线。
    """
    specs = [s for s in read_probe_specs(ctx) if ctx.selected(s["id"])]
    out: dict[str, dict] = {}
    for spec in specs:
        cases = spec.get("cases")
        if cases is None:
            cases = [{"path": spec["path"], "meta": spec.get("meta") or {}}]
        if not cases:
            continue
        # 预热：先跑一轮（服务端首触/客户端连接建立都不该算进噪声带）
        for case in cases:
            try:
                http_ok(ctx.base, "GET", case["path"], timeout=ctx.timeout)
            except ProbeError:
                pass
        pairs: list[tuple[float, float]] = []
        failed = 0
        for _ in range(ctx.n):
            for case in cases:
                try:
                    a, _ = http_ok(ctx.base, "GET", case["path"], timeout=ctx.timeout)
                    b, _ = http_ok(ctx.base, "GET", case["path"], timeout=ctx.timeout)
                except ProbeError:
                    failed += 1
                    continue
                pairs.append((float(a["ms"]), float(b["ms"])))
        rels = [abs(a - b) / max(1e-9, (a + b) / 2.0) for a, b in pairs]
        if len(pairs) < 3:
            c.skip(spec["id"], f"A/A 有效配对不足（{len(pairs)} < 3）")
            continue
        rels.sort()
        eps = max(REL_FLOOR, _pct(rels, 95))
        out[spec["id"]] = {
            "epsilon_rel": round(eps, 4),
            "n_pairs": len(pairs),
            "median_abs_rel": round(_pct(rels, 50), 4),
            "p95_abs_rel": round(_pct(rels, 95), 4),
            "mean_a_ms": round(statistics.fmean([a for a, _ in pairs]), 3),
            "mean_b_ms": round(statistics.fmean([b for _, b in pairs]), 3),
            **({"failed_pairs": failed} if failed else {}),
        }
    if out:
        worst = max(v["epsilon_rel"] for v in out.values())
        c.note("info", f"A/A 噪声带：{len(out)} 个指标，最宽 ε={worst:.1%}（已取 max(ε,3%)）")
    else:
        c.note("warn", "A/A 未产生任何有效噪声带（服务不可达或配对数不足）")
    return out


# ---------------------------------------------------------------- 对比 / 判定
def _primary(s: dict, phase_pref=("warm", "cold", "single")) -> tuple[str, dict] | tuple[None, None]:
    stats = s.get("stats") or {}
    for ph in phase_pref:
        if ph in stats:
            return ph, stats[ph]
    if stats:
        ph = sorted(stats)[0]
        return ph, stats[ph]
    return None, None


def compare_baseline(ctx, cur: dict, base: dict) -> list[dict]:
    """逐指标 before/after 判定。

    阈值 = max(基线 JSON 里的 A/A ε（该指标或全局最宽）, 3%)；
    另需 |Δ| > --abs-floor-ms。判定四态：
      REGRESS / BETTER / NOISE / UNJUDGED(n 不足或单次样本) / MISSING(基线没有)
    """
    base_metrics = base.get("metrics") or {}
    cur_metrics = cur.get("metrics") or {}
    base_aa = base.get("aa") or {}
    # 该指标没有自己的 A/A 带时，用**所有 A/A 指标 ε 的中位数**兜底。
    # 为什么不用最大值：最大值会被最抖的那个指标（通常是 4–8ms 的 health）拉宽，
    # 等于给所有指标放水、可能放过真退化；中位数更贴近"本机典型噪声"。
    _eps_vals: list[float] = []
    for v in base_aa.values():
        try:
            _eps_vals.append(float(v.get("epsilon_rel") or 0))
        except (TypeError, ValueError):
            pass
    global_eps = float(statistics.median(_eps_vals)) if _eps_vals else 0.0
    rows: list[dict] = []
    for mid in sorted(set(base_metrics) | set(cur_metrics)):
        b = base_metrics.get(mid)
        c = cur_metrics.get(mid)
        row = {"metric": mid, "verdict": "MISSING", "reason": ""}
        if b is None:
            row.update(verdict="NEW", reason="基线无此指标")
            rows.append(row)
            continue
        if c is None:
            row.update(verdict="MISSING", reason="本次未采到（探针未跑/被跳过）")
            rows.append(row)
            continue
        bph, bs = _primary(b)
        cph, cs = _primary(c)
        row.update(base_phase=bph, cur_phase=cph,
                   base_p50=(bs or {}).get("p50"), cur_p50=(cs or {}).get("p50"),
                   base_n=(bs or {}).get("n"), cur_n=(cs or {}).get("n"))
        if not bs or not cs:
            row.update(verdict="UNJUDGED", reason="缺统计量")
            rows.append(row)
            continue
        bn, cn = int(bs.get("n") or 0), int(cs.get("n") or 0)
        if bn < ctx.min_n or cn < ctx.min_n:
            row.update(verdict="UNJUDGED",
                       reason=f"n 不足（base {bn} / cur {cn}，要求 ≥{ctx.min_n}）——单次数字不下结论")
            rows.append(row)
            continue
        b50, c50 = float(bs["p50"]), float(cs["p50"])
        delta = c50 - b50
        rel = delta / b50 if b50 > 0 else 0.0
        eps = max(REL_FLOOR, float((base_aa.get(mid) or {}).get("epsilon_rel") or global_eps or 0.0))
        row.update(delta_ms=round(delta, 3), delta_rel=round(rel, 4), epsilon_rel=round(eps, 4),
                   band_source=("aa" if mid in base_aa
                                else ("aa-global-median" if global_eps else "floor-3%")))
        if abs(delta) <= ctx.abs_floor_ms:
            row.update(verdict="NOISE", reason=f"|Δ| {abs(delta):.1f}ms ≤ 地板 {ctx.abs_floor_ms}ms")
        elif rel > eps:
            row.update(verdict="REGRESS", reason=f"+{rel:.1%} > ε {eps:.1%}")
        elif rel < -eps:
            row.update(verdict="BETTER", reason=f"{rel:.1%} < -ε {eps:.1%}")
        else:
            row.update(verdict="NOISE", reason=f"{rel:+.1%} 在 ε {eps:.1%} 内")
        rows.append(row)
    return rows


# ---------------------------------------------------------------- 渲染
def phase_cell(stats: dict, phase: str) -> str:
    s = stats.get(phase)
    if not s:
        return "—"
    return f"{s['n']} / {s['p50']:.1f} / {s['p90']:.1f} / {s['max']:.1f}"


def render_metrics_table(metrics: dict) -> str:
    lines = [
        "| 指标 | group | cold: n/p50/p90/max (ms) | warm: n/p50/p90/max (ms) |",
        "|---|---|---|---|",
    ]
    for mid in sorted(metrics):
        m = metrics[mid]
        st = m.get("stats") or {}
        lines.append(f"| `{mid}` | {m.get('group')} | {phase_cell(st, 'cold')} | "
                     f"{phase_cell(st, 'warm')} |")
    return "\n".join(lines)


def render_compare_table(rows: list[dict]) -> str:
    lines = [
        "| 指标 | 基线 p50 (n) | 本次 p50 (n) | Δ% | ε | 判定 | 说明 |",
        "|---|---|---|---|---|---|---|",
    ]
    order = {"REGRESS": 0, "BETTER": 1, "NOISE": 2, "UNJUDGED": 3, "MISSING": 4, "NEW": 5}
    for r in sorted(rows, key=lambda x: (order.get(x["verdict"], 9), x["metric"])):
        bp = f"{r['base_p50']:.1f} ({r['base_n']})" if r.get("base_p50") is not None else "—"
        cp = f"{r['cur_p50']:.1f} ({r['cur_n']})" if r.get("cur_p50") is not None else "—"
        dr = f"{r['delta_rel']:+.1%}" if r.get("delta_rel") is not None else "—"
        eps = f"{r['epsilon_rel']:.1%}" if r.get("epsilon_rel") is not None else "—"
        lines.append(f"| `{r['metric']}` | {bp} | {cp} | {dr} | {eps} | **{r['verdict']}** | "
                     f"{r.get('reason') or ''} |")
    return "\n".join(lines)


def write_report(ctx, payload: dict, rows: list[dict] | None) -> tuple[Path, Path]:
    """落 JSON + Markdown（默认 .work/r48/perf/）。"""
    out = Path(ctx.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md = out.with_suffix(".md")
    parts = [
        f"# R48 性能基线（{payload.get('generated_at')}）",
        "",
        f"- 工具：`scripts/r48_perf_baseline.py` v{TOOL_VERSION}；schema `{SCHEMA}`",
        f"- 目标：`{payload.get('target', {}).get('base')}`；库：`{payload.get('target', {}).get('lib')}`",
        f"- 模式：allow_write={ctx.allow_write}，allow_start={ctx.allow_start}，"
        f"aa={ctx.aa}，n={ctx.n}，matrix_reps={ctx.matrix_reps}，rounds={ctx.rounds}",
        f"- 服务：{payload.get('env', {}).get('service_version')} "
        f"build={payload.get('env', {}).get('service_build')}；争用："
        f"{'**有** ' + str(payload.get('env', {}).get('contended_reasons')) if payload.get('env', {}).get('contended') else '无'}",
        "",
        "## 采样矩阵",
        "",
        render_metrics_table(payload.get("metrics") or {}),
        "",
    ]
    if rows:
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
        parts += [
            "## 与基线对比（阈值 = max(A/A ε, 3%) 且 |Δ| > 地板）",
            "",
            "判定计数：" + "，".join(f"{k}={v}" for k, v in sorted(counts.items())),
            "",
            render_compare_table(rows),
            "",
        ]
    aa = payload.get("aa") or {}
    if aa:
        parts += ["## A/A 噪声带（同刻配对交替）", "",
                  "| 指标 | ε(相对) | 配对数 n | 中位 \\|Δ\\| | 说明 |", "|---|---|---|---|---|"]
        for mid in sorted(aa):
            v = aa[mid]
            parts.append(f"| `{mid}` | {v['epsilon_rel']:.1%} | {v['n_pairs']} | "
                         f"{v['median_abs_rel']:.1%} | 取 max(p95,3%) |")
        parts.append("")
    skipped = payload.get("skipped") or {}
    if skipped:
        parts += ["## 跳过（及原因）", ""] + [f"- `{k}`：{v}" for k, v in sorted(skipped.items())] + [""]
    notes = payload.get("notes") or []
    if notes:
        parts += ["## 运行备注", ""] + [f"- [{n.get('level')}] {n.get('msg')}" for n in notes] + [""]
    md.write_text("\n".join(parts) + "\n", encoding="utf-8")
    return out, md


# ---------------------------------------------------------------- 参数 / 主流程
class Ctx:
    def __init__(self, a) -> None:
        self.base = a.base.rstrip("/")
        try:
            self.base_port = int(urllib.request.urlparse(self.base).port or 80)
        except Exception:                                   # noqa: BLE001
            self.base_port = 0
        self.lib = Path(a.lib).resolve()
        self.n = max(1, int(a.n))
        self.matrix_reps = max(1, int(a.matrix_reps))
        self.rounds = max(1, int(a.rounds))
        self.timeout = float(a.timeout)
        self.allow_write = bool(a.allow_write)
        self.allow_start = bool(a.allow_start)
        self.aa = bool(a.aa)
        self.dry_run = bool(a.dry_run)
        self.out = a.out
        self.only = [x.strip() for x in (a.only or "").split(",") if x.strip()]
        self.skip_ids = [x.strip() for x in (a.skip or "").split(",") if x.strip()]
        self.min_n = max(1, int(a.min_n))
        self.min_available_mb = float(a.min_available_mb)
        self.abs_floor_ms = float(a.abs_floor_ms)
        self.write_cold_max = max(1, int(a.write_cold_max))
        self.fig_cold_max = max(1, int(a.fig_cold_max))
        self.figures_llm = bool(a.figures_llm)
        self.import_pdf = a.import_pdf or ""
        self.import_n = max(1, int(a.import_n))
        self.import_precheck = bool(getattr(a, "import_precheck", False))
        self.import_timeout = float(a.import_timeout)
        self.batch_doc = a.batch_doc or ""
        self.batch_pages = max(1, int(a.batch_pages))
        self.poll_ms = max(20, int(a.poll_ms))
        self.start_n = max(1, int(a.start_n))
        self.boot_timeout = float(a.boot_timeout)
        self.frontend_marks = a.frontend_marks or ""
        self.compare = a.compare_baseline or ""
        # 样本解析
        docs = [x.strip() for x in (a.docs or "").split(",") if x.strip()] or TR_DOCS
        have = [d for d in docs if tr_pages(self.lib, d) >= set(TR_PAGES)]
        missing = [d for d in docs if d not in have]
        self.tr_docs = have
        self.tr_docs_missing = missing
        if len(self.tr_docs) < len(docs):
            fallback = discover_tr_docs(self.lib, want=len(docs) - len(have))
            self.tr_docs += [d for d in fallback if d not in self.tr_docs]
        self.tr_docs = self.tr_docs[: len(docs)] or discover_tr_docs(self.lib, want=5)
        self.cold_tr_cases = cold_tr_cases(self.lib, self.write_cold_max)

    def selected(self, mid: str) -> bool:
        for p in self.skip_ids:
            if mid == p or mid.startswith(p):
                return False
        if not self.only:
            return True
        for p in self.only:
            if mid == p or mid.startswith(p):
                return True
        return False


def build_payload(ctx: Ctx, c: Collector, *, aa: dict, env: dict, wall_s: float) -> dict:
    return c.to_json({
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "target": {"base": ctx.base, "lib": str(ctx.lib)},
        "mode": {"allow_write": ctx.allow_write, "allow_start": ctx.allow_start,
                 "aa": ctx.aa, "n": ctx.n, "matrix_reps": ctx.matrix_reps,
                 "rounds": ctx.rounds, "min_n": ctx.min_n,
                 "abs_floor_ms": ctx.abs_floor_ms, "rel_floor": REL_FLOOR},
        "samples": {
            "tr_docs": ctx.tr_docs,
            "tr_docs_missing_pinned": ctx.tr_docs_missing,
            "cold_tr_cases": ctx.cold_tr_cases,
            "fig_warm": discover_fig_warm(ctx.lib),
            "fig_cold_candidates": discover_fig_cold(ctx.lib, ctx.fig_cold_max),
            "batch_doc": ctx.batch_doc or BATCH_DOC,
            "batch_pages": ctx.batch_pages,
            "import_pdf": ctx.import_pdf or None,
        },
        "env": env,
        "aa": aa,
        "wall_clock_s": round(wall_s, 2),
    })


def dry_run_plan(ctx: Ctx) -> int:
    """不联网、不落盘：打印将采什么（样本解析结果 + 门禁状态）。"""
    c = Collector()
    specs = read_probe_specs(ctx)
    print(f"# r48_perf_baseline --dry-run  (tool v{TOOL_VERSION}, schema {SCHEMA})")
    print(f"# base={ctx.base}  lib={ctx.lib}  allow_write={ctx.allow_write} "
          f"allow_start={ctx.allow_start} aa={ctx.aa}")
    print(f"# service check: skipped (dry-run 不联网)")
    if ctx.tr_docs_missing:
        print(f"! 固定样本缺失（已回退发现）：{ctx.tr_docs_missing}")
    print("\n## 只读探针")
    for spec in specs:
        cases = spec.get("cases")
        n_cases = len(cases) if cases is not None else 1
        reps = spec["reps"]
        cold = 1 if spec["cold"] else 0
        est = cold * n_cases + reps * n_cases
        print(f"  {spec['id']:<28} cases={n_cases:<3} cold={cold} reps={reps:<2} "
              f"→ 预计样本 {est}")
        for case in (cases or [])[:8]:
            print(f"      {case['path']}")
        if cases and len(cases) > 8:
            print(f"      … 共 {len(cases)} 个 case")
    print("\n## 写探针（需 --allow-write）")
    print(f"  write.translate_blocks  cold_pages={len(ctx.cold_tr_cases)} "
          f"({[f'{d} p{p}' for d, p in ctx.cold_tr_cases]}) reps={ctx.matrix_reps} allow_write={ctx.allow_write}")
    print(f"  write.figures.cold      candidates={discover_fig_cold(ctx.lib, ctx.fig_cold_max)} allow_write={ctx.allow_write}")
    print(f"  write.figures.warm      {discover_fig_warm(ctx.lib)} n={ctx.n} allow_write={ctx.allow_write}")
    print(f"  write.import            pdf={ctx.import_pdf or '（未指定 --import-pdf）'} "
          f"n={ctx.import_n} allow_write={ctx.allow_write}")
    print(f"  write.batch_translate   doc={ctx.batch_doc or BATCH_DOC} pages={ctx.batch_pages} "
          f"poll_ms={ctx.poll_ms} allow_write={ctx.allow_write}")
    print("\n## 启动/首屏（需 --allow-start）")
    print(f"  start.import_module     cold=1 warm={ctx.n} allow_start={ctx.allow_start}")
    print(f"  start.boot_wall         starts={ctx.start_n} timeout={ctx.boot_timeout}s "
          f"allow_start={ctx.allow_start}（会 spawn 服务；调用前后备份/恢复 data/.port、data/.server.pid）")
    print(f"  start.trace.*           解析 data/logs/start-trace-<ts>.log 的每个阶段")
    print(f"\n## 前端 mark")
    print(f"  --frontend-marks={ctx.frontend_marks or '（未提供）'} → 指标 frontend.<measure>")
    if ctx.compare:
        try:
            base = json.loads(Path(ctx.compare).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            print(f"\n! --compare-baseline 读不了：{e}")
            return 2
        bm = base.get("metrics") or {}
        print(f"\n## 对比基线：{ctx.compare}（{len(bm)} 指标，"
              f"A/A 带 {len(base.get('aa') or {})} 项，生成于 {base.get('generated_at')}）")
        for mid in sorted(bm)[:20]:
            print(f"  {mid}")
    print(f"\n# 预计 JSON → {ctx.out}")
    return 0


def preflight(ctx: Ctx) -> int:
    """非 dry-run 前置：服务必须可达（启动探针例外？不——启动探针也要拿基准版本号）。"""
    try:
        r, j = http_ok(ctx.base, "GET", "/api/v1/health", timeout=5.0)
    except ProbeError as e:
        print(f"[r48-perf] 服务不可达：{e}\n"
              f"  先确认服务在跑（./start.sh --health-version 或 curl {ctx.base}/api/v1/health）"
              f"；只想看计划用 --dry-run。", file=sys.stderr)
        return 3
    print(f"[r48-perf] 目标服务 OK：version={j.get('version')} build={j.get('build')} "
          f"library={j.get('library')} ({r['ms']:.0f}ms)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="R48 性能基线/对比工具（三路径 + 启动/首屏；冷热分开、A/A 噪声带）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="纪律：写库探针需 --allow-write；spawn 探针需 --allow-start；先 --dry-run 看计划。")
    ap.add_argument("--base", default=DEFAULT_BASE, help=f"服务地址（默认 {DEFAULT_BASE}）")
    ap.add_argument("--lib", default=str(Path(__file__).resolve().parents[1]),
                    help="库根（默认=本仓库根）；用于发现 sidecar 样本与跑 start.sh")
    ap.add_argument("--n", type=int, default=9, help="单 case 探针的热样本数（默认 9，即 1 冷+9 热）")
    ap.add_argument("--matrix-reps", type=int, default=2,
                    help="多 case 矩阵探针的热重复轮数（默认 2；矩阵本身有 5×5=25 个 case）")
    ap.add_argument("--rounds", type=int, default=1, help="整套矩阵重复轮数（冷样本只在第 1 轮采）")
    ap.add_argument("--out", default=".work/r48/perf/r48-perf.json", help="输出 JSON 路径")
    ap.add_argument("--stdout", action="store_true", help="同时把 JSON 打到 stdout")
    ap.add_argument("--dry-run", action="store_true", help="只打印测量计划（不联网/不落盘）")
    ap.add_argument("--aa", action="store_true",
                    help="A/A 噪声带模式：同刻配对交替采两路同版本样本（只做只读探针）")
    ap.add_argument("--compare-baseline", default="", help="与给定基线 JSON 对比并判定退化")
    ap.add_argument("--allow-write", action="store_true",
                    help="允许写库探针（整页翻译/图内文字/导入/批量翻译）")
    ap.add_argument("--allow-start", action="store_true",
                    help="允许 spawn 探针（import zjnote.api.app / start.sh 冷启）")
    ap.add_argument("--only", default="", help="只跑匹配前缀的指标（逗号分隔）")
    ap.add_argument("--skip", default="", help="跳过匹配前缀的指标（逗号分隔）")
    ap.add_argument("--docs", default="", help="覆盖译文矩阵的 5 篇文档（逗号分隔）")
    ap.add_argument("--import-pdf", default="", help="单篇导入探针的 PDF 路径")
    ap.add_argument("--import-n", type=int, default=1, help="导入样本数（默认 1；每次会真写库）")
    ap.add_argument("--import-precheck", action="store_true",
                    help="导入前做重复预检（read-only，但会扫 papers/ 全部目录 ~22s，"
                         "预热缓存 → 污染导入测量；默认关）")
    ap.add_argument("--import-timeout", type=float, default=1800.0, help="导入/批量翻译任务超时秒")
    ap.add_argument("--batch-doc", default="", help=f"整篇翻译探针的文档（默认 {BATCH_DOC}）")
    ap.add_argument("--batch-pages", type=int, default=BATCH_PAGES, help="整篇翻译页数（默认 15）")
    ap.add_argument("--poll-ms", type=int, default=100, help="job 进度轮询间隔 ms（默认 100）")
    ap.add_argument("--start-n", type=int, default=3, help="冷启动样本数（默认 3；每次 spawn 一个服务）")
    ap.add_argument("--boot-timeout", type=float, default=180.0, help="单次冷启超时秒")
    ap.add_argument("--frontend-marks", default="", help="window.__perfProbe() 导出的 JSON 路径")
    ap.add_argument("--write-cold-max", type=int, default=5, help="最多测几个冷页整页翻译（默认 5）")
    ap.add_argument("--fig-cold-max", type=int, default=3, help="最多测几个冷页图内文字（默认 3）")
    ap.add_argument("--figures-llm", action="store_true", help="追加 translate=true 的图内文字（会调模型）")
    ap.add_argument("--timeout", type=float, default=60.0, help="单请求超时秒（默认 60）")
    ap.add_argument("--min-n", type=int, default=3, help="判定所需最小样本数（默认 3）")
    ap.add_argument("--min-available-mb", type=float, default=1500.0,
                    help="MemAvailable 低于该值记争用告警（默认 1500MB）")
    ap.add_argument("--abs-floor-ms", type=float, default=ABS_FLOOR_MS,
                    help="退化判定的绝对差地板（默认 5ms，防微秒端点被相对噪声误判）")
    ap.add_argument("--list-probes", action="store_true", help="列出所有指标 id 后退出")
    a = ap.parse_args(argv)

    if a.list_probes:
        for spec in read_probe_specs(Ctx(a)):
            print(spec["id"])
        for mid in ("write.translate_blocks.cold", "write.translate_blocks.warm",
                    "write.figures.cold", "write.figures.warm", "write.figures.llm.cold",
                    "write.import.total", "write.import.item_total", "write.import.step.N",
                    "write.batch_translate.total", "write.batch_translate.page",
                    "start.import_module", "start.boot_wall", "start.http_health.cold",
                    "start.trace.<stage>", "frontend.<measure>"):
            print(mid)
        return 0

    ctx = Ctx(a)
    if ctx.dry_run:
        return dry_run_plan(ctx)
    rc = preflight(ctx)
    if rc:
        return rc

    c = Collector()
    env = contention_check(ctx, c)
    aa: dict = {}
    t_start = time.perf_counter()
    if ctx.aa:
        if ctx.allow_write or ctx.allow_start:
            c.note("warn", "--aa 只做只读探针；--allow-write/--allow-start 被忽略"
                           "（写库/冷启会改变下一路的状态，配对采样不成立）")
        aa = run_aa(ctx, c)
        # A/A 也顺带留一份热样本（同一批 A 路样本），便于直接看当前版本热指标
        run_read(ctx, c)
    else:
        for r_i in range(ctx.rounds):
            if r_i:
                c.note("info", f"--rounds 第 {r_i + 1} 轮：冷样本不再采（首轮已采）")
            run_read(ctx, c)
            run_translate_blocks(ctx, c)
            run_figures(ctx, c)
            run_import(ctx, c)
            run_batch_translate(ctx, c)
            run_import_module(ctx, c)
            run_service_boot(ctx, c)
        load_frontend_marks(ctx, c)
    wall_s = time.perf_counter() - t_start
    env["host_after"] = host_snapshot(ctx.lib)      # 与开始对比：采集本身是否压出内存/负载变化

    payload = build_payload(ctx, c, aa=aa, env=env, wall_s=wall_s)
    rows = None
    if ctx.compare:
        try:
            base = json.loads(Path(ctx.compare).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            print(f"[r48-perf] --compare-baseline 读不了：{e}", file=sys.stderr)
            rc = 2
        else:
            rows = compare_baseline(ctx, payload, base)
            payload["compare"] = {"baseline": ctx.compare, "rows": rows}
    out_json, out_md = write_report(ctx, payload, rows)

    print("\n## 指标（n/p50/p90/max，ms）")
    print(render_metrics_table(payload["metrics"]))
    if rows:
        print("\n## 与基线对比")
        print(render_compare_table(rows))
        regress = [r for r in rows if r["verdict"] == "REGRESS"]
        if regress:
            print(f"\n!! {len(regress)} 项超出噪声带（见上表），退出码 4", file=sys.stderr)
            rc = 4
    print(f"\n[r48-perf] 完成：{out_json}  +  {out_md}  （{wall_s:.1f}s）")
    if a.stdout:
        print(json.dumps(payload, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
