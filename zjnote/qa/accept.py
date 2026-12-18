"""`zjnote qa accept`：把全部门禁打包成一条命令（v1.14.0，P3）。

为什么要它：之前"验收"是我在会话里逐条跑，用户看不到也复跑不了——这正是可复制性的缺口。
这里把门禁清单、串行编排、资源记录、结果落盘全部固化，任何人一条命令就能得到同样的判定。

R48-P1-11c（8 条硬门接线）：
  · `FULL` 追加三条**轻门**（秒~半分钟级）：`silent`（G-NOSILENT 静默失败不许新增）、
    `publish`（G-PUBLISH/G-CONSIST 发布面审计）、`tails`（G-TAIL 尾巴绝对计数，--no-deep 便宜口径）；
    原有 `zjnote qa tails` 门改名为 `qa_tails`（否则与 G-TAIL 门同名，会互相覆盖产物/选择歧义）。
  · 新增 `--subset release`：在 full 之上再跑三条**重门** `repro`（G-REPRO）、`perf`（G-PERF）、
    `pkg`（打包安装冒烟）。重门不进 full/demo，避免日常验收被拖慢。
  · `pytest` 门**内嵌 G-ISOLATE**：门前后对真库拍 stat 级指纹并比对（含 `zjnote.json` /
    `secrets.json` 字节哨兵），有变化即该门红并逐条打印差异；缺真库（CI/公开仓）显式 skip 并点名。
  · 判定口径**不放宽**：skip 只是"该门在当前环境不适用"（明确写进 summary.skipped 与日志），
    不产生 pass 证据、也不判红；但**任何一门 real fail/missing/unreadable 仍然整轮红**。

R50-B1-11（MC-12 H1–H4 门禁假绿根治）：
  · **rc 与 pass 双校验**：`pass==true` 必须 `rc==0`，不一致一律判红并把两者落盘（`pass_rc_conflict`）；
  · **缓存键 = 版本 + 代码指纹 + 缓存规格**（`CACHE_SCHEMA`）：`git rev-parse HEAD`，无 git 时用
    `zjnote/__init__.py`+`zjnote/api/app.py` 的 sha256；任一不符**必须重跑**，命中时打印复用原因；
  · **需外部输入的门**（G-PERF/G-BROWSER）：服务不可达/运行实例版本 != 当前代码 → 显式 SKIP 并点名；
  · **G-GATE-SELF**（`gate_self`，进 demo 子集）：用 /tmp 里的人造门跑真编排，自证假绿/旧缓存判红、
    正常门判绿、skip 不写成 pass。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable

# 顺序即执行顺序：先零成本结构门，再吃 Chrome 的重门，最后三条 R48 轻门。
FULL = [
    ("pytest", [PY, "-m", "pytest", "-q"]),
    ("tasks", [PY, "-m", "zjnote", "qa", "tasks"]),
    ("web", [PY, "-m", "zjnote", "qa", "web"]),
    ("para", [PY, "-m", "zjnote", "qa", "para"]),
    # R50-B4-09：gold 门**默认评估**冻结基线（旧命令 `qa gold` 是重生成=假绿）。
    #   `_gold_gate` 在评估前后对 `zjnote/gold/*.json` 拍 sha256 并断言
    #   `git status --porcelain zjnote/gold/` 为空 —— 跑门绝不许改基线。
    ("gold", "_gold_gate"),
    ("release", [PY, "-m", "zjnote", "qa", "release"]),
    ("reader", [PY, "-m", "zjnote", "qa", "reader", "--fast"]),
    ("ui", [PY, "-m", "zjnote", "qa", "ui"]),
    ("browser", [PY, "-m", "zjnote", "qa", "browser"]),
    # R50-B1-07：G-UX —— 用户可感知等待预算，进 demo 子集（`--only ux` 可单跑，约 20s）。
    #   忙时提交：注入在途延迟时 点「开始导入」→ #import-mask 隐藏 ≤1 s（真 Playwright 计时）；
    #   启动预算：空闲 create_app 启动段 ≤3 s、写锁（导入长事务）下 ≤5 s（/tmp 临时库）。
    #   缺 Chrome/服务 → 显式 SKIP 并点名（`zjnote/qa/ux.py`，skip 不写 pass 证据）。
    ("ux", "_ux_gate"),
    # v1.18.0（R17-①b）：结构不变量审计（题注-图卡守恒 / 题注校真）。零 LLM 成本，但吃 PDF 解析。
    ("audit", [PY, "-m", "zjnote", "qa", "audit", "--sample", "120"]),
    # 遗留尾巴审计：横向扫全库（DB↔文件 / 遗留口径 / 运行时垃圾 / 抽样不变量 / 前端死控件）。
    # R48-P1-11c：改名 `qa_tails`，把 `tails` 让给脚本级硬门 G-TAIL（见下方三条）。
    ("qa_tails", [PY, "-m", "zjnote", "qa", "tails", "--sample", "120"]),
    # R48-P1-11c：8 条硬门里的三条轻门。都产出机读 JSON（`--json -` 的 stdout 是纯 JSON）。
    #   silent  ~2s   AST 扫静默 except + 必须修登记 + 白名单 + 基线棘轮
    #   publish ~20s  发布面 64 项审计（版本/证据/生成物/杂物/文档旧事实/GitHub 就绪/数据防火墙）
    #   tails   ~25s  G-TAIL 五项尾巴绝对计数（--no-deep = 图卡只看 snap_version 的便宜口径）
    ("silent", [PY, "scripts/r48_silent_audit.py", "--json", "-"]),
    ("publish", [PY, "scripts/r48_release_audit.py", "--json", "--no-write"]),
    ("tails", [PY, "scripts/r48_tails_audit.py", "--no-deep", "--json", "-"]),
    # R50-B2-08：**类型体系门**（G-TYPE，秒级，进 demo 子集）。4 类×2 样本 + unknown 保底：
    #   判定/写库/引用条目/页覆盖字段/FTS 可检索 一次串起来验（离线夹具，/tmp 自建库，零真库）。
    ("type", "_type_gate"),
    # R50-B1-11：**门禁自检门**（G-GATE-SELF，秒级，进 demo 子集）。
    # 用 /tmp 里的人造门跑真编排，断言"rc=1+pass=true 的假绿门"与"指纹不符的旧缓存 pass"
    # 都会被判红、"正常门"判绿、"skip 门"记 skip 且不写成 pass —— 门禁自身的假绿必须可自证。
    ("gate_self", "_gate_self_check"),
    # R52：**文献池真实浏览器延迟**（空闲/后台导入中）。自带服务与 Chrome 检查；
    # 缺 Chrome 时脚本显式 skip（不写 pass）。阈值见 `scripts/r52_perf_gate.py` 默认值。
    ("perf_papers", [PY, "scripts/r52_perf_gate.py", "--port", "8791"]),
]
# demo 子集：不跑 gold（LLM 评委，花钱且慢），其余结构门 + 阅读器/UI 全覆盖
DEMO = [g for g in FULL if g[0] != "gold"]

# --subset release 的重门（在 full 基础上追加）。
#   repro  快照双跑 + 指纹 check（≈7–8 分钟，且不能与另一份快照并发）
#   perf   性能基线 A/A + compare-baseline（需服务在跑 + 正式基线；缺基线显式 skip）
#   pkg    打包安装冒烟（pip wheel → 校验 taxonomy/web → --target 安装 → 隔离 PYTHONPATH 定位前端）
RELEASE = [
    ("repro", [PY, "scripts/r48_reproduce.py", "--quick"]),
    ("perf", "_perf_gate"),
    ("pkg", "_pkg_gate"),
]
SUBSETS = {"demo": DEMO, "full": FULL, "release": FULL + RELEASE}

# G-ISOLATE：真库指纹白名单（在 zjnote/core/libfp.py::DEFAULT_WHITELIST 基础上追加）
#   data/index.sqlite-wal/-shm、data/logs/** 已含在默认白名单里；
#   这里追加 P1-6 R9 登记的审计日志目录（`qa tasks` W57/W62 的删除会写它，不属于"隔离失效"）。
ISO_EXTRA_WHITELIST = ("data/audit/**",)

# G-PERF：正式性能基线的落点（P0-4 流程采集，见 .work/r48/perf/README.md §推荐流程）。
PERF_BASELINE = ROOT / ".work" / "r48" / "perf" / "r48-baseline.json"

# G-PKG：wheel 内必须命中的资产（P1-0 发布阻断的两类漏打包：taxonomy.yaml 漏 package-data、
# web/ 没进 data-files）。第三项以后是"不能只打一个空壳前端"的下限。
PKG_REQUIRED = (
    "zjnote/data/taxonomy.yaml",
    "share/zjnote/web/index.html",
    "share/zjnote/web/js/app.js",
    "share/zjnote/web/css/app.css",
)
PKG_MIN_WEB_FILES = 20      # web/ 被 git 跟踪 22 个文件（vendor/pdf.js 未入库）；<20 视为打包缩水


def _rel_display(path: Path) -> str:
    """相对 ROOT 展示路径；不在 ROOT 下（测试注入 tmp 基线）时原样展示，绝不抛异常。"""
    try:
        return str(Path(path).relative_to(ROOT))
    except ValueError:
        return str(path)


def _version() -> str:
    try:
        import zjnote
        return str(zjnote.__version__)
    except Exception:
        return "dev"


# ---------------------------------------------------------------------------
# 缓存键：版本 + 代码指纹 + 缓存规格版本（R50-B1-11，MC-12 H2 根治）
# ---------------------------------------------------------------------------

# 缓存规格版本：accept 写盘字段/判定口径一变就 +1；旧产物（无字段）不再被信任。
#   v2：产物落 `version/code_fp/cache_schema`；缺任一字段的旧 pass 产物 → 强制重跑。
#   v3（R50-B4-09）：gold 门口径从"重生成基线"改成"评估冻结基线 + 断言基线未被改写"；
#       旧 v2 的 gold pass 是**假绿**（跑门改基线），绝不能被复用。
CACHE_SCHEMA = 3

# 无 git 时的代码指纹口径（任务书钉死）：版本 + API 契约两个文件。
CODE_FP_FILES = ("zjnote/__init__.py", "zjnote/api/app.py")

# 需外部输入的门（perf/browser）共用的运行实例地址（旧实现两处都写死 8788）。
SERVICE_BASE = os.environ.get("ZJNOTE_SERVICE_BASE", "http://127.0.0.1:8788")


def _code_fingerprint(root: Path | None = None) -> str:
    """代码指纹：`git rev-parse HEAD`；无 git（公开仓/离线包）时退化为两文件 sha256。

    为什么要它：旧缓存键**只有版本号目录**，同一 VERSION 下代码改了重跑会直接复用旧 pass
    （MC-12 实测：门已变红仍判绿，只有 `--force` 才红）。
    """
    base = Path(root) if root is not None else ROOT
    try:
        p = subprocess.run(["git", "-C", str(base), "rev-parse", "HEAD"],
                           capture_output=True, text=True, timeout=15)
        head = (p.stdout or "").strip()
        if p.returncode == 0 and len(head) >= 7:
            return "git:" + head
    except Exception:                                        # noqa: BLE001
        pass
    h = hashlib.sha256()
    for rel in CODE_FP_FILES:
        h.update(rel.encode("utf-8") + b"\0")
        try:
            h.update((base / rel).read_bytes())
        except Exception:                                    # noqa: BLE001
            h.update(b"<missing>")
        h.update(b"\0")
    return "sha256:" + h.hexdigest()


def _cache_key(root: Path | None = None) -> dict:
    """缓存键 = 版本 + 代码指纹 + 缓存规格版本（三者全一致才允许复用旧 pass 产物）。"""
    return {"version": _version(), "code_fp": _code_fingerprint(root),
            "schema": CACHE_SCHEMA}


def _cache_reuse_reason(cached: dict, key: dict) -> str | None:
    """可复用 → 返回"复用原因"（要打印）；不可复用 → None（必须重跑）。

    旧实现只看 `pass and not skipped`：指纹/版本/规格任一不符也照旧复用 = 假绿。
    """
    if not isinstance(cached, dict):
        return None
    if cached.get("skipped") or not cached.get("pass"):
        return None
    if int(cached.get("cache_schema") or 0) != int(key["schema"]):
        return None
    if str(cached.get("version") or "") != str(key["version"]):
        return None
    if str(cached.get("code_fp") or "") != str(key["code_fp"]):
        return None
    return (f"缓存键一致：version={key['version']} code_fp={key['code_fp']} "
            f"schema={key['schema']}")


def _enforce_rc_pass(gate: str, rec: dict) -> None:
    """**rc 与 pass 双校验**（R50-B1-11，MC-12 H1）：`pass==true` 必须 `rc==0`。

    · 不一致一律判红（fail-closed），并把 **两者** 打印/落盘（`pass_rc_conflict`）；
    · `skipped=True` **不是 pass**：强制 `pass=False` 并保留 `skip_reason`（skip 必须点名）；
    · 子进程门与可调用门都过这一关 —— 旧实现"有 pass 字段就信 pass、rc 被完全忽略"。
    """
    if not isinstance(rec, dict):
        return
    if rec.get("skipped"):
        rec["pass"] = False
        if not rec.get("skip_reason"):
            rec["skip_reason"] = str(rec.get("reason") or "（门未给 skip 理由）")
        return
    if "pass" not in rec or rec.get("rc") is None:
        return
    stated = bool(rec["pass"])
    rc_ok = int(rec["rc"]) == 0
    if stated == rc_ok:
        return
    rec["pass"] = False
    rec["pass_rc_conflict"] = {"stated_pass": stated, "rc": int(rec["rc"])}
    print(f"[accept] {gate}: FAIL —— 门自相矛盾：输出 pass={stated} 但进程 rc={int(rec['rc'])}"
          f"（rc 与 pass 不一致时一律判红，不放宽）", flush=True)


def _service_health(timeout: float = 5.0) -> dict:
    """探一次运行实例的 `/api/v1/health`；不可达直接抛（由调用方决定 SKIP 口径）。"""
    with urllib.request.urlopen(SERVICE_BASE + "/api/v1/health", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _skip_if_service_unfit(gate_name: str) -> dict | None:
    """需外部输入的门（G-PERF/G-BROWSER）：服务不可达/版本不符 → **显式 SKIP 并点名**。

    返回 skip 记录（`pass=False + skipped=True + skip_reason`），或 None = 前置条件满足。
    红线：skip 不写通过证据、也不假装已测；但理由必须落进 summary。
    """
    try:
        h = _service_health()
    except Exception as e:                                   # noqa: BLE001
        return {"pass": False, "skipped": True, "rc": 3,
                "skip_reason": (f"服务不可达 {SERVICE_BASE}（{type(e).__name__}: {e}）——"
                                f"{gate_name} 需要服务在跑；显式 SKIP 点名，不计通过证据")}
    got = str((h or {}).get("version") or "")
    want = _version()
    if got != want:
        return {"pass": False, "skipped": True, "rc": 3, "service_version": got,
                "skip_reason": (f"运行实例版本 {got!r} != 当前代码版本 {want!r}（{SERVICE_BASE}）——"
                                f"{gate_name} 拒绝量测旧 daemon；显式 SKIP 点名，不计通过证据")}
    return None


def _rss_mb_now() -> int:
    """**子进程**峰值 RSS（MB）：门禁真正吃内存的是 Chrome/uvicorn，不是这个编排进程。

    `resource.getrusage(RUSAGE_CHILDREN).ru_maxrss` 在 Linux 上单位是 KB，
    取的是所有已回收子进程里的最大值——正好用来做"峰值 ≤3GB"的预算断言。
    """
    try:
        import resource as _r
        return int(_r.getrusage(_r.RUSAGE_CHILDREN).ru_maxrss) // 1024
    except Exception:
        return 0


def _select_gates(subset: str) -> list:
    """按子集取门清单（`release` = full + 重门）；未知子集直接抛，不静默退回 demo。"""
    try:
        return list(SUBSETS[subset])
    except KeyError:
        raise ValueError(f"未知 subset={subset!r}，可选 {sorted(SUBSETS)}") from None


# ---------------------------------------------------------------------------
# G-ISOLATE：真库指纹前后比对（pytest 门内嵌）
# ---------------------------------------------------------------------------

def _iso_whitelist(extra: tuple[str, ...] | None = None) -> list[str]:
    from zjnote.core.libfp import DEFAULT_WHITELIST
    wl = list(DEFAULT_WHITELIST)
    for pat in (extra if extra is not None else ISO_EXTRA_WHITELIST):
        if pat not in wl:
            wl.append(pat)
    return wl


def isolate_begin(root: Path | str | None = None, db: Path | str | None = None,
                  whitelist: list[str] | None = None) -> dict:
    """拍"门执行前"的真库指纹。

    返回 `{"state": "ok"|"skipped"|"error", "reason": str, "cfg": {...}, "snap": dict|None}`。
    **缺真库 = skipped（显式理由）**，不是通过；只有真库存在时才可能判红。
    """
    from zjnote.core.libfp import CONFIG_FILES, snapshot

    cfg = {
        "root": str(Path(root) if root is not None else ROOT),
        "db": str(Path(db) if db is not None
                  else (Path(root) if root is not None else ROOT) / "data" / "index.sqlite"),
        "whitelist": list(whitelist) if whitelist is not None else _iso_whitelist(),
    }
    if not Path(cfg["db"]).is_file():
        return {"state": "skipped", "cfg": cfg, "snap": None,
                "reason": f"缺真库 {cfg['db']}（CI/公开仓形态）——G-ISOLATE 不适用，已显式跳过"}
    t0 = time.time()
    try:
        snap = snapshot(Path(cfg["root"]), Path(cfg["db"]), cfg["whitelist"],
                        config_names=CONFIG_FILES)
    except Exception as e:                                   # noqa: BLE001
        return {"state": "error", "cfg": cfg, "snap": None, "seconds": round(time.time() - t0, 1),
                "reason": f"指纹采集失败 {type(e).__name__}: {e}"}
    return {"state": "ok", "cfg": cfg, "snap": snap, "reason": "",
            "seconds": round(time.time() - t0, 1)}


def isolate_finish(before: dict) -> dict:
    """拍"门执行后"指纹并比对，返回 `{"state": "pass"|"fail"|"skipped"|"error", ...}`。

    比对四段：papers / data / sqlite（stat 级）+ configs（`zjnote.json`/`secrets.json` 字节级）。
    指纹采集本身失败 = **fail-closed**（无法证明干净 ≠ 干净）。
    """
    from zjnote.core.libfp import CONFIG_FILES, diff_dicts, snapshot

    if not before or before.get("state") in ("skipped", "error"):
        return {"state": (before or {}).get("state", "error"),
                "reason": (before or {}).get("reason", "无前置指纹")}
    cfg = before["cfg"]
    t0 = time.time()
    try:
        after = snapshot(Path(cfg["root"]), Path(cfg["db"]), cfg["whitelist"],
                         config_names=CONFIG_FILES)
    except Exception as e:                                   # noqa: BLE001
        return {"state": "error", "seconds": round(time.time() - t0, 1),
                "reason": f"门后指纹采集失败（无法证明真库未被改写）{type(e).__name__}: {e}"}
    changed = diff_dicts(before["snap"], after, sections=("papers", "data", "sqlite", "configs"))
    return {"state": "fail" if changed else "pass",
            "change_count": len(changed), "changes": changed[:80],
            "seconds": round(time.time() - t0, 1),
            "checked": {"papers": True, "data": True, "sqlite": True,
                        "configs": list(CONFIG_FILES)},
            "reason": f"{len(changed)} 处变化（真库被门内进程改写）" if changed else ""}


# ---------------------------------------------------------------------------
# 子进程门：超时 / 失败重试一次 / 机读 JSON 解析（v1.26–v1.27 行为原样保留）
# ---------------------------------------------------------------------------

def _run_subprocess_gate(name: str, cmd: list[str], env: dict,
                         gate_timeout: float, retry_delay: float | None = None) -> dict:
    """跑一条子进程门，返回结果 rec（含 rc/seconds/result/pass/retried/超时信息）。"""
    print(f"[accept] {name}: 开始 {time.strftime('%H:%M:%S')}", flush=True)
    t0 = time.time()
    # v1.26.0：**门级硬超时**。旧实现裸 `subprocess.run` 没有上限 —— 实测 `tasks` 重试阶段
    # 挂住 40 分钟无输出（里面有"等外部条件"的子门），整批验收被一条门拖死。
    # 现在超过 `gate_timeout`（默认 900 s）就杀掉，记为红并写明"超时"，不让它无限等。
    _timed_out = False
    try:
        p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True,
                           timeout=(gate_timeout or None))
    except subprocess.TimeoutExpired as _te:
        _timed_out = True

        class _P:                                   # 伪 CompletedProcess，复用后面的失败路径
            returncode = 124
            stdout = (getattr(_te, "stdout", None) or "")
            stderr = (getattr(_te, "stderr", None) or "")

        p = _P()
    # v1.18.0（R17-⑤）：**失败重试一次**。本机常驻一个 80% CPU 的无关进程，
    # 浏览器门偶发"页面加载超时"（实测 qa ui 在满载时 60s+90s 双双超时，
    # 隔 3 分钟单跑则 1078s→通过）。重试只针对"整门重跑"，且次数写进产物（retried=True），
    # 不做静默放行：两次都失败仍是红。
    retried = False
    retry_timeout = None
    first_tail = ""
    timeout_failures: list[str] = []
    if _timed_out:
        timeout_failures.append(
            f"{name}: 超时（>{gate_timeout:.0f}s 被终止）——多半是门内有'等外部条件'的步骤")
        print(f"[accept] {name}: TIMEOUT {gate_timeout:.0f}s", flush=True)
    elif p.returncode != 0:
        retried = True
        # 记下**第一次失败**的输出尾部：旧实现只保留重试结果，失败了也不知道为什么红
        # （v1.19.0 第 9 轮实测：tasks 门第一次红、重试绿，原始失败信息全丢）。
        first_tail = ((p.stdout or "")[-3000:] + "\n--- stderr ---\n" + (p.stderr or "")[-1200:])
        # 停顿时长默认 45s（v1.18.0 的抗抖动口径）；门禁自检门内嵌调用时传 0 以免空等。
        _delay = 45.0 if retry_delay is None else max(0.0, float(retry_delay))
        print(f"[accept] {name}: 第一次失败，停顿 {_delay:.0f}s 后重试一次", flush=True)
        time.sleep(_delay)
        # v1.48.0（P1-8 / R-17）：重试那次**必须带同一个门级超时**。
        # 旧实现只有首次 `subprocess.run` 有 `timeout=`，失败重试又退回裸 run：
        # 等于把 v1.26.0 修掉的"一条门挂 40 分钟、整批验收被拖死"原样恢复。
        # 超时值随结果落盘成 `retry_timeout`，事后能看出"这次红是不是重试也超时"。
        retry_timeout = gate_timeout
        try:
            p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True,
                               timeout=(gate_timeout or None))
        except subprocess.TimeoutExpired as _rte:
            class _RP:                              # 伪 CompletedProcess，复用失败路径
                returncode = 124
                stdout = (getattr(_rte, "stdout", None) or "")
                stderr = (getattr(_rte, "stderr", None) or "")

            p = _RP()
            timeout_failures.append(f"{name}: 重试仍超时（>{gate_timeout:.0f}s 被终止）")
    # v1.27.0：**统一把 stdout/stderr 规整成 str**。超时路径的伪 CompletedProcess 直接取
    # `TimeoutExpired.stdout/stderr`，那是 **bytes**（即便 subprocess 传了 text=True）；
    # 于是 `{"raw_tail"/"stderr_tail": bytes}` 会在最后写 summary 时抛
    # `TypeError: Object of type bytes is not JSON serializable` —— 整轮验收白跑（实测两次）。
    for _attr in ("stdout", "stderr"):
        _v = getattr(p, _attr, "") or ""
        if isinstance(_v, (bytes, bytearray)):
            setattr(p, _attr, bytes(_v).decode("utf-8", "replace"))
    out = p.stdout or ""
    try:
        body = json.loads(out[out.index("{"):out.rindex("}") + 1])
    except Exception:
        body = {"raw_tail": out[-4000:]}
    rec = {"gate": name, "rc": p.returncode, "seconds": round(time.time() - t0, 1),
           "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "cmd": cmd, "result": body,
           "retried": retried,
           "retry_timeout": retry_timeout,
           "first_failure_tail": first_tail,
           "stderr_tail": (p.stderr or "")[-2000:]}
    if isinstance(body, dict) and "pass" in body:
        rec["pass"] = bool(body["pass"])
    else:
        rec["pass"] = p.returncode == 0
    # R50-B1-11：机读 skip 必须被识别（旧实现只透传 pass，skip 门则按 rc=0 → 判绿）。
    if isinstance(body, dict) and body.get("skipped"):
        rec["skipped"] = True
        rec["skip_reason"] = str(body.get("skip_reason") or body.get("reason") or "")
    rec["_timeout_failures"] = timeout_failures
    # **rc 与 pass 双校验**：pass=true 但 rc≠0（或反过来）→ 判红并打印两者。
    _enforce_rc_pass(name, rec)
    return rec


# ---------------------------------------------------------------------------
# G-PKG：打包安装冒烟（pip wheel → 资产校验 → --target 安装 → 隔离 PYTHONPATH 定位）
# ---------------------------------------------------------------------------

def _pkg_gate(env: dict, gate_timeout: float, outdir: Path) -> dict:
    """`qa accept --subset release --only pkg` 的实现（返回 rec 主体，无公共字段）。"""
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    tmp = Path(tempfile.mkdtemp(prefix="zjnote-pkg-"))
    wheel_dir, target = tmp / "wheel", tmp / "target"
    timeout = min(float(gate_timeout or 600.0), 600.0)
    try:
        wheel_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        p = subprocess.run(
            [PY, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
             "-w", str(wheel_dir), str(ROOT)],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=timeout)
        wheels = sorted(wheel_dir.glob("*.whl"))
        add("wheel_build", p.returncode == 0 and bool(wheels),
            f"rc={p.returncode} 耗 {time.time() - t0:.1f}s wheel={[w.name for w in wheels]} "
            f"stderr_tail={(p.stderr or '')[-600:]}")
        if not wheels:
            return {"pass": False, "rc": p.returncode or 1, "checks": checks,
                    "stderr_tail": (p.stderr or "")[-2000:]}
        whl = wheels[-1]

        with zipfile.ZipFile(whl) as z:
            names = z.namelist()
        for req in PKG_REQUIRED:
            hit = [n for n in names if n.replace("\\", "/").endswith(req)]
            add(f"wheel_asset:{req.split('/')[-1]}", bool(hit), hit[0] if hit else f"缺 {req}")
        web_files = [n for n in names
                     if "share/zjnote/web/" in n.replace("\\", "/") and not n.endswith("/")]
        add("wheel_web_assets", len(web_files) >= PKG_MIN_WEB_FILES,
            f"{len(web_files)} 个前端资产（下限 {PKG_MIN_WEB_FILES}）")

        p2 = subprocess.run(
            [PY, "-m", "pip", "install", "--no-deps", "--no-index",
             "--target", str(target), str(whl)],
            cwd=str(tmp), env=env, capture_output=True, text=True, timeout=timeout)
        add("install_target", p2.returncode == 0 and (target / "zjnote" / "__init__.py").is_file(),
            f"rc={p2.returncode} stderr_tail={(p2.stderr or '')[-600:]}")

        # 隔离解释器：只让 <target> 在 PYTHONPATH 上、清掉全部 ZJNOTE_* 覆盖、cwd 也不在仓库根，
        # 这样 `web_dir()` 只可能走"安装形态"的解析（env 覆盖/仓库根 web/ 都不成立）。
        script = (
            "import json\n"
            "import zjnote\n"
            "from zjnote.webdir import web_dir\n"
            "from zjnote.ingest.taxonomy import load, taxo_path\n"
            "print(json.dumps({'zjnote': zjnote.__file__, 'web_dir': str(web_dir() or ''),"
            " 'taxo': str(taxo_path() or ''), 'taxo_keys': len(load() or {})}))\n")
        iso_env = {k: v for k, v in env.items()
                   if k != "PYTHONPATH" and not k.startswith("ZJNOTE_")}
        iso_env["PYTHONPATH"] = str(target)
        p3 = subprocess.run([PY, "-c", script], cwd=str(tmp), env=iso_env,
                            capture_output=True, text=True, timeout=120)
        info: dict = {}
        if p3.returncode == 0:
            try:
                info = json.loads((p3.stdout or "").strip().splitlines()[-1])
            except Exception:                                # noqa: BLE001
                info = {}
        add("isolated_import", p3.returncode == 0 and bool(info),
            f"rc={p3.returncode} zjnote={info.get('zjnote')} "
            f"stderr_tail={(p3.stderr or '')[-600:]}")
        zj_file = info.get("zjnote") or ""
        add("isolated_import_from_target",
            bool(zj_file) and os.path.abspath(zj_file).startswith(os.path.abspath(str(target))),
            f"zjnote.__file__={zj_file}（必须来自 {target}）")
        found_web = Path(info["web_dir"]) if info.get("web_dir") else None
        add("web_dir_located", bool(found_web) and found_web.is_dir()
            and (found_web / "index.html").is_file(),
            f"web_dir={info.get('web_dir')!r}（隔离 PYTHONPATH 下 webdir 必须命中安装形态）")
        add("web_dir_inside_target",
            bool(found_web) and os.path.abspath(str(found_web)).startswith(
                os.path.abspath(str(target))),
            f"web_dir={info.get('web_dir')!r} target={target}")
        taxo = Path(info["taxo"]) if info.get("taxo") else None
        add("taxonomy_located", bool(taxo) and taxo.is_file()
            and os.path.abspath(str(taxo)).startswith(os.path.abspath(str(target))),
            f"taxo_path={info.get('taxo')!r} keys={info.get('taxo_keys')}")
        ok = all(c["ok"] for c in checks)
        return {"pass": ok, "rc": 0 if ok else 1, "checks": checks,
                "wheel": whl.name, "wheel_bytes": whl.stat().st_size,
                "wheel_entries": len(names), "web_assets": len(web_files),
                "isolated_env": {"PYTHONPATH": str(target), "cwd": str(tmp)}}
    except subprocess.TimeoutExpired as e:
        add("timeout", False, f"{type(e).__name__}: 超过 {timeout:.0f}s")
        return {"pass": False, "rc": 124, "checks": checks}
    except Exception as e:                                   # noqa: BLE001
        add("exception", False, f"{type(e).__name__}: {e}")
        return {"pass": False, "rc": 1, "checks": checks}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# G-GOLD（R50-B4-09）：gold 门 = **评估冻结基线** + 断言"跑门不改基线"
# ---------------------------------------------------------------------------

# 冻结基线（git 跟踪）在仓库内的相对路径；git status 断言只盯这里。
GOLD_DIR_REL = "zjnote/gold"


def _gold_baseline(root: Path | str | None = None) -> dict:
    """冻结基线当前指纹 {name: {sha256, bytes}}（只读；缺失项标 missing）。"""
    from zjnote.qa import gold as gold_mod
    gd = (Path(root) / GOLD_DIR_REL) if root is not None else None
    return gold_mod.baseline_fingerprints(gd)


def _gold_git_status(root: Path | str | None = None) -> str:
    """`git status --porcelain zjnote/gold/` 的原始输出（空 = 干净）。

    不可用/非 git 时返回 `<...>` 形式的说明串 —— 调用方按"无法证明干净"处理（不是干净）。
    """
    try:
        p = subprocess.run(["git", "-C", str(root or ROOT), "status", "--porcelain",
                            GOLD_DIR_REL], capture_output=True, text=True, timeout=60)
    except Exception as e:                                    # noqa: BLE001
        return f"<git 不可用: {type(e).__name__}: {e}>"
    if p.returncode != 0:
        return f"<git rc={p.returncode}: {(p.stderr or '').strip()[:300]}>"
    return (p.stdout or "").strip()


def _gold_changed(before: dict, after: dict) -> list[str]:
    return sorted(n for n in before
                  if (before.get(n) or {}).get("sha256") != (after.get(n) or {}).get("sha256"))


def _gold_gate(env: dict, gate_timeout: float, outdir: Path) -> dict:
    """`qa accept` 的 gold 门：跑 `python -m zjnote qa gold`（默认评估）+ 基线未被改写的硬断言。

    为什么不能只透传子进程 rc：旧实现里 `qa gold` 只重建基线（跑一次改一次工作树），
    门永远绿。现在除了评估本身判绿，还要**证明**冻结文件字节未变、git 工作树干净。
    两者任一不成立即红（fail-closed），并把 before/after 指纹与 git 输出落盘。
    """
    from zjnote.qa import gold as gold_mod

    before = _gold_baseline()
    dirty_before = _gold_git_status()
    # 评估器内部预算是 RETRIEVAL_BUDGET_S（默认 900s）；外层门级超时不能比它更紧，
    # 否则"合法评估被门超时杀掉"会被误读成检索退化。
    timeout = max(float(gate_timeout or 0.0), float(gold_mod.RETRIEVAL_BUDGET_S) + 120.0)
    cmd = [PY, "-m", "zjnote", "qa", "gold"]
    t0 = time.time()
    timed_out = False
    try:
        p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True,
                           timeout=timeout)
        rc, stdout, stderr = p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired as te:
        timed_out = True
        rc = 124
        stdout = (te.stdout or b"") if isinstance(te.stdout, bytes) else (te.stdout or "")
        stderr = (te.stderr or b"") if isinstance(te.stderr, bytes) else (te.stderr or "")
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        stdout = f"{stdout}\n<评估超时：>{timeout:.0f}s 被终止>"
    after = _gold_baseline()
    dirty_after = _gold_git_status()
    changed = _gold_changed(before, after)

    # 解析评估器机读输出（stdout 是纯 JSON；进度/摘要走 stderr）。
    result: dict = {}
    try:
        result = json.loads(stdout[stdout.index("{"):stdout.rindex("}") + 1])
    except Exception:                                        # noqa: BLE001
        result = {}

    checks = [
        {"name": "eval_pass", "ok": rc == 0 and bool(result.get("pass")),
         "detail": f"rc={rc} ok={result.get('ok')!r} elapsed={result.get('elapsed_s')}s"},
        {"name": "baseline_unchanged", "ok": not changed,
         "detail": ("冻结基线字节未变" if not changed else f"被改写: {changed}")},
        {"name": "baseline_clean_before", "ok": not dirty_before,
         "detail": ("git status 为空" if not dirty_before
                    else f"跑到门前基线已不干净: {dirty_before[:500]}")},
        {"name": "baseline_clean_after", "ok": not dirty_after,
         "detail": ("git status --porcelain zjnote/gold/ 为空" if not dirty_after
                    else f"跑门后工作树变脏: {dirty_after[:800]}")},
    ]
    ok = all(c["ok"] for c in checks) and not timed_out
    reason = ""
    if timed_out:
        reason = f"gold 评估超时（>{timeout:.0f}s）"
    elif changed:
        reason = f"gold 门改写了冻结基线 {changed}（禁止：门禁自己破坏基线）"
    elif dirty_after or dirty_before:
        reason = f"冻结基线工作树不干净（前: {dirty_before[:200]!r} 后: {dirty_after[:200]!r}）"
    elif rc != 0 or not result.get("pass"):
        fails = result.get("failures") or []
        reason = (f"gold 评估未过：rc={rc}，失败 {len(fails)} 条；"
                  f"首条={json.dumps(fails[0], ensure_ascii=False)[:300] if fails else '（无明细）'}")
    # 顶层 `gold_baseline` 给缓存复用做新鲜度校验（见 _gold_cache_fresh）。
    return {"pass": bool(ok), "rc": 0 if ok else (124 if timed_out else 1),
            "seconds": round(time.time() - t0, 1), "cmd": cmd,
            "checks": checks, "reason": reason,
            "gold_baseline": {n: v.get("sha256") for n, v in before.items()},
            "gold_baseline_after": {n: v.get("sha256") for n, v in after.items()},
            "changed": changed, "git_status_before": dirty_before,
            "git_status_after": dirty_after,
            "metrics": result.get("metrics") or {},
            "failures": result.get("failures") or [],
            "stdout_tail": stdout[-6000:], "stderr_tail": stderr[-3000:]}


def _gold_cache_fresh(cached: dict) -> tuple[bool, str]:
    """缓存的 gold pass 能否复用：**冻结基线必须与缓存时逐字节一致、工作树干净**。

    否则会出现新的假绿通道：上一轮 gold 绿 → 有人改了基线（或基线被 --build 重生成）
    → 本轮命中缓存直接复用旧 pass，等于没验证。基线变了/脏了就强制重跑。
    """
    if not isinstance(cached, dict) or not cached.get("pass"):
        return False, "缓存不是 pass 产物"
    if not cached.get("gold_baseline"):
        return False, "缓存的 gold 产物没有基线指纹（旧产物，不可信）"
    now = {n: v.get("sha256") for n, v in _gold_baseline().items()}
    old = cached.get("gold_baseline") or {}
    diff = sorted(n for n in now if now.get(n) != old.get(n))
    if diff:
        return False, f"冻结基线已变 {diff}（缓存时的 pass 不代表当前基线）"
    dirty = _gold_git_status()
    if dirty:
        return False, f"冻结基线工作树不干净: {dirty[:300]}"
    return True, "基线指纹与工作树均与缓存时一致"


# ---------------------------------------------------------------------------
# G-UX（R50-B1-07）：用户可感知等待预算（忙时导入关窗 ≤1s + 启动预算）
# ---------------------------------------------------------------------------

def _ux_gate(env: dict, gate_timeout: float, outdir: Path) -> dict:
    """`qa accept --only ux` 的实现：委托 `zjnote/qa/ux.py`。

    三档口径与 G-BROWSER/G-PERF 一致：缺 Chrome/Playwright 或服务不可达/版本不符 →
    `skipped=True + skip_reason`（点名，不算 pass）；量到了但不达标 → fail；全达标 → pass。
    """
    from zjnote.qa import ux as ux_mod

    timeout = min(float(gate_timeout or 180.0), 180.0)
    try:
        r = dict(ux_mod.run(timeout_s=timeout) or {})
    except Exception as e:                                     # noqa: BLE001
        # 门自身崩了必须判红，不能当成 skip（skip 只用于"环境不适用"）。
        return {"pass": False, "skipped": False, "rc": 1,
                "error": f"{type(e).__name__}: {e}"}
    skipped = bool(r.get("skipped"))
    rc = r.get("rc")
    if rc is None:
        rc = 3 if skipped else (0 if r.get("pass") else 1)
    return {"pass": bool(r.get("pass")), "skipped": skipped, "rc": int(rc),
            "skip_reason": str(r.get("skip_reason") or r.get("reason") or ""),
            "checks": r.get("checks") or [], "measure": r.get("measure") or {},
            "load1": r.get("load1"), "ux_seconds": r.get("seconds")}


# ---------------------------------------------------------------------------
# G-PERF：性能基线 A/A + compare-baseline（缺基线显式 skip）
# ---------------------------------------------------------------------------

def _perf_gate(env: dict, gate_timeout: float, outdir: Path) -> dict:
    # 旧口径：缺基线 → skip（`pass=True` 是历史契约，编排层 `_enforce_rc_pass` 会把它改成
    # `pass=False + skipped=True` 落盘，**不写成通过证据**）。
    if not PERF_BASELINE.is_file():
        return {"pass": True, "skipped": True,
                "skip_reason": (f"无正式性能基线 {_rel_display(PERF_BASELINE)}"
                                f"（P0-4 流程尚未采集，见 .work/r48/perf/README.md）；"
                                f"G-PERF 显式跳过——不写成通过证据，也不假装已测")}
    # R50-B1-11（MC-12 H3）：**需外部输入的门**先校验"服务在跑 + 版本 == 当前代码版本"。
    # 旧实现只在 rc=3 时写一句 reason，却仍判红/或按 skip 静默掠过 —— skip 必须点名。
    unfit = _skip_if_service_unfit("G-PERF")
    if unfit is not None:
        return unfit
    out = outdir / "perf-aa.json"
    cmd = [PY, "scripts/r48_perf_baseline.py", "--aa",
           "--compare-baseline", str(PERF_BASELINE), "--out", str(out)]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True,
                           timeout=(gate_timeout or None))
    except subprocess.TimeoutExpired:
        return {"pass": False, "rc": 124, "seconds": round(time.time() - t0, 1),
                "reason": f"perf 门超时（>{gate_timeout:.0f}s 被终止）"}
    body = {"pass": p.returncode == 0, "rc": p.returncode,
            "seconds": round(time.time() - t0, 1), "cmd": cmd,
            "baseline": str(PERF_BASELINE),
            "stdout_tail": (p.stdout or "")[-3000:],
            "stderr_tail": (p.stderr or "")[-2000:], "reason": ""}
    if p.returncode == 4:                                    # compare-baseline 发现 REGRESS
        body["reason"] = "性能退化：compare-baseline 判 REGRESS（exit 4）"
    elif p.returncode == 3:
        # 前置探过了但脚本自己 rc=3（比如刚好掉线）：同样按"外部输入缺失"显式 SKIP 点名。
        body.update({"pass": False, "skipped": True, "skip_reason":
                     (f"perf 门需要服务在跑（scripts/r48_perf_baseline.py rc=3 服务不可达，"
                      f"{SERVICE_BASE}）；显式 SKIP 点名，不计通过证据——release 验收请先启动服务")})
        body.pop("reason", None)
    elif p.returncode != 0:
        body["reason"] = f"perf 门 rc={p.returncode}（见 stdout_tail/stderr_tail）"
    return body


# ---------------------------------------------------------------------------
# 编排
# ---------------------------------------------------------------------------

def run(*, subset: str = "demo", only: set[str] | None = None, force: bool = False,
        gap: float = 20.0, chrome_gap: float = 3.0, outdir: Path | None = None,
        gate_timeout: float = 900.0, iso_root: Path | str | None = None,
        iso_db: Path | str | None = None,
        iso_whitelist: list[str] | None = None,
        gates: list | None = None, sweep_work: bool = True,
        retry_delay: float | None = None, wait_room: bool = True) -> dict:
    """跑一轮验收。

    `iso_root` / `iso_db` / `iso_whitelist` 只给测试注入 tmp 库用；缺省 = 真库（ROOT）。
    `gates` 用显式门清单覆盖子集（G-GATE-SELF 的人造门用它跑**真编排**）；
    `sweep_work=False` 时不做 `.work` 回收（嵌套调用不得删别人的证据）；
    `retry_delay` 覆盖失败重试前的停等（默认 45 s，自检门传 0）；
    `wait_room=False` 跳过资源等待（自检门是秒级轻门，不该被宿主负载拖成几十秒）。
    """
    from zjnote.config import load_settings  # noqa: F401  （保持既有导入时机/副作用）
    from zjnote.qa import resource as res

    gates = list(gates) if gates is not None else _select_gates(subset)
    selected = [(n, s) for n, s in gates if not only or n in only]
    if only and not selected:
        # `--only` 可以点名**当前子集之外**的门（如默认 demo 下 `--only pkg` / `--only perf`）：
        # 旧实现只在子集内选择 → 报"未匹配任何门"红（验收脚本的踩坑点，不是门禁判据放宽）。
        merged: dict[str, object] = {}
        for _bundle in list(SUBSETS.values()) + [gates]:
            for _n, _s in _bundle:
                merged.setdefault(_n, _s)
        selected = [(n, merged[n]) for n in sorted(only) if n in merged]
    version = _version()
    # R50-B1-11（MC-12 H2）：缓存键 = 版本 + 代码指纹 + 缓存规格版本；三者任一不符都重跑。
    key = _cache_key()
    outdir = outdir or (ROOT / "data" / "qa" / "accept" / version)
    outdir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("PYTHONPATH", f"{ROOT / '.pylibs'}:{ROOT}")
    env["ZJ_CHROME_GAP"] = str(chrome_gap)
    env["PYTHONUNBUFFERED"] = "1"

    started = time.strftime("%Y-%m-%dT%H:%M:%S")
    max_load = 0.0
    peak_rss = 0
    first = True
    failures: list[str] = []
    skipped: list[dict] = []
    reused: list[dict] = []
    unmatched: list[str] = []
    if only:
        # 部分命中也要红：`--only pkg,ux` 若 ux 不存在，旧实现会**静默忽略** ux（假绿通道）。
        _matched = {n for n, _s in selected}
        unmatched = sorted(set(only) - _matched)

    for name, spec in selected:
        f = outdir / f"{name}.json"
        if not force and f.exists():
            _cached = None
            try:
                _cached = json.loads(f.read_text(encoding="utf-8"))
            except Exception:                                # noqa: BLE001
                _cached = None
            # **skip 不参与缓存**（上一轮"基线缺失跳过"不能被当成"已通过"），
            # 指纹/版本/规格任一不符也**必须重跑**——旧实现只看 pass 字段 = 假绿通道。
            # 缓存里的 pass/rc 本身也必须自洽（改造前落盘的 rc=1+pass=true 不得被复用）。
            if _cached is not None:
                _enforce_rc_pass(name, _cached)
            why = _cache_reuse_reason(_cached, key) if _cached is not None else None
            if why and name == "gold":
                # R50-B4-09：gold 的"通过"绑在**冻结基线字节**上；基线变了/脏了就不能复用。
                fresh, note = _gold_cache_fresh(_cached)
                if not fresh:
                    print(f"[accept] gold: 旧 pass 产物不能复用 —— {note}", flush=True)
                    why = None
            if why:
                print(f"[accept] {name}: 缓存命中，复用上一轮通过产物 —— {why}", flush=True)
                reused.append({"gate": name, "reason": why})
                continue
            if isinstance(_cached, dict) and _cached.get("pass"):
                print(f"[accept] {name}: 旧 pass 产物**不满足缓存键**（缓存 "
                      f"version={_cached.get('version')!r} code_fp={_cached.get('code_fp')!r} "
                      f"cache_schema={_cached.get('cache_schema')!r}；当前 "
                      f"version={key['version']!r} code_fp={key['code_fp']!r} "
                      f"cache_schema={key['schema']}）→ 强制重跑，不信任旧 pass", flush=True)
        if not first and gap > 0:
            print(f"[accept] 停顿 {gap:.0f}s 让 CPU 回落…", flush=True)
            time.sleep(gap)
        first = False
        if wait_room:
            ok, why = res.wait_for_room(label=name)
            if not ok:
                print(f"[accept] ⚠ 资源吃紧（{why}），仍继续但只跑单线程门", flush=True)

        # G-ISOLATE：只有 pytest 门内嵌真库指纹（其它门本就该只读/或产出行生数据）。
        iso_before = isolate_begin(iso_root, iso_db, iso_whitelist) if name == "pytest" else None
        if iso_before is not None and iso_before.get("state") == "skipped":
            print(f"[accept] pytest: G-ISOLATE SKIPPED — {iso_before.get('reason')}", flush=True)

        if callable(spec) or isinstance(spec, str):
            fn = spec if callable(spec) else globals()[spec]
            t0 = time.time()
            print(f"[accept] {name}: 开始 {time.strftime('%H:%M:%S')}", flush=True)
            try:
                body = dict(fn(env=env, gate_timeout=gate_timeout, outdir=outdir) or {})
            except Exception as e:                           # noqa: BLE001
                body = {"pass": False, "error": f"{type(e).__name__}: {e}"}
            body.setdefault("at", time.strftime("%Y-%m-%dT%H:%M:%S"))
            body.setdefault("seconds", round(time.time() - t0, 1))
            body.setdefault("gate", name)
            body.setdefault("rc", 0 if body.get("pass") else 1)
            rec = body
            if rec.get("_timeout_failures"):
                failures.extend(rec.pop("_timeout_failures"))
            # 可调用门同样要过 **rc/pass 双校验**（旧实现只对子进程门解析 pass 字段）。
            _enforce_rc_pass(name, rec)
        else:
            rec = _run_subprocess_gate(name, spec, env, gate_timeout, retry_delay=retry_delay)
            failures.extend(rec.pop("_timeout_failures", []))

        # CompletedProcess 没有 pid；峰值内存取「运行前后 /proc 里最高 RSS」，粗粒度但足够做预算断言
        max_load = max(max_load, res.load1())
        peak_rss = max(peak_rss, _rss_mb_now())

        if iso_before is not None:
            iso = isolate_finish(iso_before)
            rec["isolation"] = iso
            if iso["state"] == "fail":
                rec["pass"] = False
                failures.append(
                    f"{name}: G-ISOLATE 真库指纹变化 {iso['change_count']} 处（门内进程写了真库）")
                print("[accept] pytest: G-ISOLATE FAIL —— 真库在门执行期间被改写：", flush=True)
                for line in (iso.get("changes") or [])[:20]:
                    print(f"    {line}", flush=True)
            elif iso["state"] == "error":
                rec["pass"] = False
                failures.append(f"{name}: G-ISOLATE 无法证明真库未被改写（{iso.get('reason')}）")
            elif iso["state"] == "skipped":
                print(f"[accept] pytest: G-ISOLATE SKIPPED — {iso.get('reason')}", flush=True)

        rec.setdefault("at", time.strftime("%Y-%m-%dT%H:%M:%S"))
        # 缓存键三字段逐门落盘：下一轮靠它判"能不能复用"，也方便事后复核"为什么重跑了"。
        rec["version"] = version
        rec["code_fp"] = key["code_fp"]
        rec["cache_schema"] = CACHE_SCHEMA
        f.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        if rec.get("skipped"):
            print(f"[accept] {name}: SKIP（{rec.get('skip_reason', '')}）", flush=True)
            skipped.append({"gate": name, "reason": rec.get("skip_reason", "")})
            continue
        print(f"[accept] {name}: {'PASS' if rec['pass'] else 'FAIL'} rc={rec.get('rc')} "
              f"{rec.get('seconds')}s", flush=True)
        conflict = rec.get("pass_rc_conflict")
        if conflict:
            failures.append(f"{name}: rc/pass 不一致（门输出 pass={conflict.get('stated_pass')} "
                            f"但 rc={conflict.get('rc')}）→ 判红")
        if not rec["pass"]:
            failures.append(name)

    # 汇总里必须**逐门落盘**（只写一个 pass 字段的话，事后无法复核是哪一门、跑了多久）。
    # R48-P1-11c：`--only` 时只汇总**被选中**的门——旧实现把未选中的门记为 missing，
    # 导致 `--only <一门>` 永远 pass=False（选择器的聚合 bug，不是门禁判定被放宽）。
    gate_rows = []
    for name, _spec in selected:
        f = outdir / f"{name}.json"
        if not f.exists():
            gate_rows.append({"gate": name, "state": "missing"})
            continue
        try:
            g = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            gate_rows.append({"gate": name, "state": "unreadable"})
            continue
        if g.get("skipped"):
            state = "skip"
        else:
            state = "pass" if g.get("pass") else "fail"
        row = {"gate": name, "state": state, "rc": g.get("rc"), "seconds": g.get("seconds"),
               "at": g.get("at"), "retried": bool(g.get("retried")),
               "retry_timeout": g.get("retry_timeout")}
        if state == "skip":
            row["skip_reason"] = g.get("skip_reason", "")
        iso = g.get("isolation")
        if iso:
            row["isolation"] = iso.get("state")
        gate_rows.append(row)

    # v1.21.0（§8 自动回收）：一轮门禁跑完，顺手清掉 `.work/` 下 2 天前的 Chrome 探针目录。
    # 放在汇总之前：清了多少写进 summary，事后可复核；预算 300s，删不完下次接着删。
    # 位置刻意放在**汇总之后、写盘之前**——即使回收抛错也不能影响门禁判定的落盘。
    work_gc: dict = {}
    if not sweep_work:
        work_gc = {"skipped": "sweep_work=False（G-GATE-SELF/单测内嵌调用，不回收 .work）"}
    else:
        try:
            from zjnote.qa import workgc
            work_gc = workgc.sweep(ROOT, max_items=2000, budget_s=300.0)
            if work_gc.get("deleted"):
                print(f"[accept] .work 回收：{work_gc['deleted']} 项 / "
                      f"{work_gc['bytes'] / 1048576:.1f} MB（保留最近 {work_gc['days']:g} 天）",
                      flush=True)
        except Exception as e:            # 回收失败不影响验收结论
            work_gc = {"error": str(e)}
    if unmatched:
        failures.append(f"--only 未匹配任何门：{','.join(unmatched)}")
    summary = {"version": version, "subset": subset, "started": started,
               "finished": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "max_load": round(max_load, 2), "peak_rss_mb": peak_rss,
               # 缓存键透明化：事后能复核"这一轮的产物绑在哪个 commit/规格上"。
               "code_fp": key["code_fp"], "cache_schema": CACHE_SCHEMA,
               "cache_reused": reused,
               "gates": gate_rows,
               # skip 不是通过：它只是"该门在当前环境不适用"（理由逐门落在 summary.skipped
               # 与 gate_rows[].skip_reason），所以**不算 pass 证据、也不判红**；
               # 但 fail/missing/unreadable 一律整轮红（不放宽任何既有门判定）。
               "pass": (not failures
                        and bool(gate_rows)
                        and all(g["state"] in ("pass", "skip") for g in gate_rows)),
               "failures": failures, "skipped": skipped, "work_gc": work_gc}
    (outdir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    return summary


# ---------------------------------------------------------------------------
# G-GATE-SELF：门禁自身的假绿自检（R50-B1-11，轻量，进 demo 子集）
# ---------------------------------------------------------------------------

def _gate_self_check(env: dict, gate_timeout: float, outdir: Path) -> dict:
    """用 /tmp 里的**人造门**跑真编排，自证 accept 不会假绿。

    断言（逐条落 `checks`，任一不符 → 自己红）：
      1. 正常门（rc=0 + pass=true）→ 判绿；
      2. 缓存命中必须打印**复用原因**（版本 + 代码指纹 + 规格）；
      3. 人为把缓存里的 `code_fp` 改坏（等价"代码已变、门已变红"）→ **不得复用**、必须重跑，
         且重跑后按"rc=1 + pass=true"的假绿门判红；
      4. 人造 skip 门 → 记 skip（`pass=False`），**不写成 pass**，summary 点名；
      5. "pass=false 但 rc=0"的逆向不一致 → fail-closed 判红。
    """
    import contextlib
    import io

    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    tmp = Path(tempfile.mkdtemp(prefix="zjnote-gate-self-"))
    fake = tmp / "fake_gate.py"
    fake.write_text(
        "import json, os, sys\n"
        "mode = os.environ.get('ZJ_GATE_SELF_MODE', 'ok')\n"
        "if mode == 'skip':\n"
        "    print(json.dumps({'pass': True, 'skipped': True,"
        " 'reason': '人造 skip 门：需外部输入不可用'})); sys.exit(0)\n"
        "if mode == 'pass-rc1':\n"
        "    print(json.dumps({'pass': True})); sys.exit(1)\n"
        "if mode == 'fail-rc0':\n"
        "    print(json.dumps({'pass': False})); sys.exit(0)\n"
        "print(json.dumps({'pass': True})); sys.exit(0)\n",
        encoding="utf-8")
    nested_out = tmp / "out"
    gates = [("self_fake", [PY, str(fake)])]
    timeout = min(float(gate_timeout or 120.0), 120.0)

    def _nested(mode: str, *, force: bool) -> tuple[dict, str]:
        old = os.environ.get("ZJ_GATE_SELF_MODE")
        os.environ["ZJ_GATE_SELF_MODE"] = mode
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                s = run(subset="demo", gates=gates, force=force, gap=0.0, chrome_gap=0.0,
                        outdir=nested_out, gate_timeout=timeout, sweep_work=False,
                        retry_delay=0.0, wait_room=False)
        finally:
            if old is None:
                os.environ.pop("ZJ_GATE_SELF_MODE", None)
            else:
                os.environ["ZJ_GATE_SELF_MODE"] = old
        return s, buf.getvalue()

    try:
        # 1. 正常门判绿 + 产物带缓存键
        s_ok, out_ok = _nested("ok", force=True)
        row_ok = (s_ok.get("gates") or [{}])[0]
        rec_ok = json.loads((nested_out / "self_fake.json").read_text(encoding="utf-8"))
        add("honest_gate_green",
            s_ok.get("pass") is True and row_ok.get("state") == "pass"
            and rec_ok.get("pass") is True,
            f"正常门 summary.pass={s_ok.get('pass')} state={row_ok.get('state')} "
            f"rec.pass={rec_ok.get('pass')}")
        add("cache_key_recorded",
            bool(rec_ok.get("code_fp")) and rec_ok.get("version") == s_ok.get("version")
            and int(rec_ok.get("cache_schema") or 0) == CACHE_SCHEMA,
            f"version={rec_ok.get('version')!r} code_fp={rec_ok.get('code_fp')!r} "
            f"cache_schema={rec_ok.get('cache_schema')!r}")

        # 2. 缓存命中：必须打印复用原因（不是旧实现的"已通过，跳过"一句了事）
        s_hit, out_hit = _nested("ok", force=False)
        add("cache_hit_prints_reason",
            s_hit.get("pass") is True and "缓存命中" in out_hit and "code_fp=" in out_hit
            and bool(s_hit.get("cache_reused")),
            f"cache_reused={s_hit.get('cache_reused')}")

        # 3. 缓存里的代码指纹被改坏 + 门已变红 → 必须重跑并按 rc/pass 冲突判红
        stale = json.loads((nested_out / "self_fake.json").read_text(encoding="utf-8"))
        stale.update({"pass": True, "skipped": False,
                      "code_fp": "git:0000000000000000000000000000000000000000"})
        (nested_out / "self_fake.json").write_text(
            json.dumps(stale, ensure_ascii=False, indent=2), encoding="utf-8")
        s_stale, out_stale = _nested("pass-rc1", force=False)
        rec_stale = json.loads((nested_out / "self_fake.json").read_text(encoding="utf-8"))
        row_stale = (s_stale.get("gates") or [{}])[0]
        add("stale_cache_must_rerun_and_red",
            ("强制重跑" in out_stale)
            and s_stale.get("pass") is False and row_stale.get("state") == "fail"
            and rec_stale.get("pass") is False
            and bool(rec_stale.get("pass_rc_conflict"))
            and int(rec_stale.get("rc") or 0) == 1,
            f"rerun={'强制重跑' in out_stale} summary.pass={s_stale.get('pass')} "
            f"state={row_stale.get('state')} rec.pass={rec_stale.get('pass')} "
            f"conflict={rec_stale.get('pass_rc_conflict')}")

        # 4. 人造 skip 门：记 skip、点名理由、不写成 pass
        s_skip, _out_skip = _nested("skip", force=True)
        rec_skip = json.loads((nested_out / "self_fake.json").read_text(encoding="utf-8"))
        row_skip = (s_skip.get("gates") or [{}])[0]
        add("skip_named_not_pass",
            row_skip.get("state") == "skip" and rec_skip.get("pass") is False
            and rec_skip.get("skipped") is True and bool(row_skip.get("skip_reason"))
            and any(x.get("gate") == "self_fake" for x in (s_skip.get("skipped") or [])),
            f"state={row_skip.get('state')} rec.pass={rec_skip.get('pass')} "
            f"skip_reason={row_skip.get('skip_reason')!r}")

        # 5. 逆向不一致（pass=false 但 rc=0）→ fail-closed 判红并落冲突证据
        s_rev, _out_rev = _nested("fail-rc0", force=True)
        rec_rev = json.loads((nested_out / "self_fake.json").read_text(encoding="utf-8"))
        add("reversed_mismatch_fail_closed",
            s_rev.get("pass") is False and rec_rev.get("pass") is False
            and bool(rec_rev.get("pass_rc_conflict")),
            f"summary.pass={s_rev.get('pass')} rec.pass={rec_rev.get('pass')} "
            f"conflict={rec_rev.get('pass_rc_conflict')}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    ok = all(c["ok"] for c in checks)
    return {"pass": bool(ok), "checks": checks, "skipped": False,
            "reason": "" if ok else ("G-GATE-SELF：accept 对假绿/旧缓存/正常门/skip 的判定与期望不符，"
                                     "逐条见 checks")}


# ---------------------------------------------------------------------------
# G-TYPE：类型体系门（第四十九轮 B2-08；轻门，进 demo 子集，<60 s、零真库）
# ---------------------------------------------------------------------------
# 为什么单独一门：B2-01/02 加了 doc_type/meta_status、B2-05 让引用按类型分支、B2-06 加了
# 页覆盖列，但**没有任何门**把这三件事串起来验一遍。历史事故（`core/cite.py:332` 的
# `journal = {arXiv preprint}` 兜底串）正好说明：类型判对了、引用却仍是论文形态，单看
# 哪一侧都发现不了。G-TYPE 用**离线合成样本**把整条链钉住：
#   ① `doctype.detect()` 4 类各 ≥2 份判对（含 unknown 保底）；
#   ② 写入后 `meta.json` 与 `documents.doc_type/meta_status` 一致；
#   ③ `cite.render_one(..., "bibtex")` 条目类型正确（thesis→@mastersthesis/@phdthesis、
#      book→@book、report→@techreport、unknown→@misc），且任何条目不含被禁的 arXiv 兜底串；
#   ④ `documents` 的页覆盖三列存在且可写可读（B2-06 的可观测面）；
#   ⑤ unknown 仍**可被 FTS 检索到**（保底入库不是"丢进黑洞"）。
# 全部在 /tmp 里跑：不打开真库、不读 PDF、不调 LLM（页数/首页文本直接作为规则输入）。
_TYPE_SAMPLES = (
    # (期望 doc_type, meta, 首页文本, 页数, 允许的 BibTeX 条目类型)
    ("paper", {"title": "Co-Packaged Optics Engine for 51.2T Switches",
               "authors": ["Wei Chen", "Li Zhang"], "year": 2024,
               "venue": "Journal of Lightwave Technology", "doi": "10.1109/JLT.2024.1234567",
               "arxiv": "2401.01234", "bibkey": "chen2024cpo"},
     "Abstract: We present a co-packaged optics engine for 51.2T switches. References [1].",
     12, ("@article", "@misc")),
    ("paper", {"title": "Load-Balanced MoE Routing for LLM Serving", "authors": ["Hao Wang"],
               "year": 2025, "arxiv": "2501.00001", "bibkey": "wang2025moe"},
     "Abstract We reduce expert load imbalance below 3 percent by online statistics. References",
     8, ("@article", "@misc")),
    ("thesis", {"title": "面向光互连的硅基调制器研究", "authors": ["李明"], "year": 2022,
                "school": "东南大学", "degree": "硕士", "advisor": "张伟",
                "bibkey": "liming2022"},
     "硕士学位论文 学校代码 10286 分类号 TN256 指导教师：张伟 学位授予单位：东南大学 摘要",
     88, ("@mastersthesis", "@phdthesis")),
    ("thesis", {"title": "硅基光电子器件建模方法研究", "authors": ["王芳"], "year": 2021,
                "school": "浙江大学", "degree": "博士", "advisor": "陈刚",
                "bibkey": "wangfang2021"},
     "博士学位论文 分类号 TN4 指导教师：陈刚 学位授予单位：浙江大学 摘要 本论文研究建模方法",
     156, ("@mastersthesis", "@phdthesis")),
    ("book", {"title": "Silicon Photonics Design", "authors": ["Lukas Chrostowski"],
              "year": 2015, "publisher": "Cambridge University Press",
              "isbn": "978-1-107-08045-2", "bibkey": "chrostowski2015"},
     "Chapter 1 Introduction. This book describes silicon photonics design and fabrication.",
     400, ("@book",)),
    ("book", {"title": "Principles of Digital Communication", "authors": ["Robert Gallager"],
              "year": 2008, "publisher": "Cambridge University Press",
              "isbn": "978-0-521-87907-1", "bibkey": "gallager2008"},
     "Contents Chapter 1 Introduction Chapter 2 Coding for discrete sources.", 300, ("@book",)),
    ("report", {"title": "Optical Interconnect Technology Report 2025", "authors": ["Zhejiang Lab"],
                "year": 2025, "publisher": "Zhejiang Lab", "bibkey": "zjlab2025report"},
     "Technical Report on optical interconnect. 本报告给出白皮书结论。", 30, ("@techreport",)),
    ("report", {"title": "数据中心光互连技术白皮书 2026", "authors": ["中国信通院"],
                "year": 2026, "publisher": "中国信通院", "bibkey": "caict2026"},
     "技术报告：本白皮书给出数据中心光互连的技术路线与产业建议。", 24, ("@techreport",)),
)
_TYPE_UNKNOWN = ({# unknown 保底：无任何类型证据、无作者（= pending），但必须还能被检索到
                  "title": "zeolite specimen scan notes", "authors": [], "year": None,
                  "bibkey": "unknown2026scan"},
                 "page with no type evidence at all, just scanned handwriting", 3)
_TYPE_FORBIDDEN = ("arXiv preprint",)


def _gtype_check() -> dict:
    """G-TYPE 的判定体（返回 `{pass, checks, failures, counts, samples}`）。"""
    import zjnote.core.files as _F
    from zjnote.core import cite as _cite
    from zjnote.core import store as _store
    from zjnote.ingest import doctype as _dt
    from zjnote.rag import index as _index

    checks: list[dict] = []
    failures: list[str] = []

    def add(name: str, ok: bool, detail: str = "") -> bool:
        checks.append({"check": name, "ok": bool(ok), "detail": str(detail)[:300]})
        if not ok:
            failures.append(f"{name}: {detail}"[:400])
        return bool(ok)

    tmp = Path(tempfile.mkdtemp(prefix="zjnote-gtype-"))
    counts: dict[str, int] = {}
    samples: list[dict] = []
    conn = None
    try:
        from zjnote.config import load_settings
        root = tmp / "lib"
        (root / "papers").mkdir(parents=True, exist_ok=True)
        # ignore_env=True：防 `.env` 里的 ZJNOTE_DATA_DIR 把数据目录拽回真库（P1-1 隔离纪律）
        settings = load_settings(root, ignore_env=True)
        conn = _store.connect(settings)
        _store.migrate(settings, conn)

        plan = []
        for i, (want, meta, text, pages, bib_types) in enumerate(_TYPE_SAMPLES):
            plan.append((f"t{i:02d}", want, meta, text, pages, bib_types))
        plan.append(("ux0", "unknown", _TYPE_UNKNOWN[0], _TYPE_UNKNOWN[1],
                     _TYPE_UNKNOWN[2], ("@misc",)))

        for pid, want, meta, text, pages, bib_types in plan:
            counts[want] = counts.get(want, 0) + 1
            did = f"gtype.samples/{pid}"
            # ① 类型判定（生产同一入口；probe=False 保证零 PDF I/O）
            det = _dt.detect(dict(meta), None, text, pages=pages, probe=False)
            got = str(det.get("doc_type") or "")
            add(f"detect[{pid}={want}]", got == want,
                f"detect={got} confidence={det.get('confidence')} signals={det.get('signals')}")
            # ② 写入 meta.json（真源）+ documents 行（与 meta backfill 同一条路径）
            meta2 = dict(meta)
            meta2.update({"id": pid, "domain": "gtype.samples", "doc_type": got,
                          "meta_status": _dt.meta_status(got, meta_incomplete=not meta.get("authors"))})
            pdir = settings.papers_dir / "gtype.samples" / pid
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "meta.json").write_text(
                json.dumps(meta2, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            try:
                nchunks = _index.index_document(settings, did, conn=conn, with_pdf=False)
            except Exception as e:                              # noqa: BLE001
                add(f"index[{pid}]", False, f"{type(e).__name__}: {e}")
                continue
            add(f"index[{pid}]", nchunks > 0, f"meta/note 块 {nchunks} 个")
            row = conn.execute("SELECT doc_type, meta_status, title FROM documents WHERE doc_id=?",
                               (did,)).fetchone()
            add(f"db_doc_type[{pid}]", bool(row) and str(row["doc_type"] or "") == got,
                f"documents.doc_type={row['doc_type'] if row else None} 期望 {got}")
            add(f"db_meta_status[{pid}]", bool(row) and str(row["meta_status"] or "") == meta2["meta_status"],
                f"documents.meta_status={row['meta_status'] if row else None} 期望 {meta2['meta_status']}")
            # ③ 引用条目类型（B2-05 分支）+ 禁兜底串
            _cite._CACHE.pop(did, None)
            try:
                bib = _cite.render_one(settings, did, "bibtex")
            except Exception as e:                              # noqa: BLE001
                bib = ""
                add(f"cite[{pid}]", False, f"{type(e).__name__}: {e}")
            entry = bib.split("{", 1)[0].strip() if bib.startswith("@") else ""
            add(f"cite_type[{pid}={want}]", entry in bib_types,
                f"条目={entry!r} 期望∈{bib_types} key={bib.split('{', 1)[-1].split(',', 1)[0] if bib else ''}")
            # 被禁兜底串只对**非论文**（以及无 arXiv 的论文）生效：paper 有 arXiv 时
            # `howpublished={arXiv preprint}` 是合法惯例（B2-05 修的是"非论文/无 arXiv 也这么写"）。
            bad = [x for x in _TYPE_FORBIDDEN if x in bib] if want != "paper" else []
            add(f"cite_no_forbidden[{pid}]", not bad,
                f"出现被禁串 {bad}" if bad else "无禁用兜底串")
            # ④ 页覆盖字段存在且可写可读（B2-06 的可观测面）
            try:
                _index.write_page_coverage(conn, did, {"pages_total": pages, "pages_indexed": pages,
                                                       "partial_pages": []})
                cov = conn.execute("SELECT pages_total, pages_indexed, partial_pages"
                                   " FROM documents WHERE doc_id=?", (did,)).fetchone()
                ok_cov = bool(cov) and int(cov["pages_total"] or 0) == pages \
                    and int(cov["pages_indexed"] or 0) == pages \
                    and json.loads(cov["partial_pages"] or "[]") == []
                add(f"page_coverage[{pid}]", ok_cov,
                    f"pages_total={cov['pages_total'] if cov else None} "
                    f"pages_indexed={cov['pages_indexed'] if cov else None}")
            except Exception as e:                              # noqa: BLE001
                add(f"page_coverage[{pid}]", False, f"{type(e).__name__}: {e}")
            samples.append({"pid": pid, "doc_id": did, "doc_type": got, "entry": entry,
                            "bit": bib.splitlines()[0][:80] if bib else "",
                            "meta_status": meta2["meta_status"],
                            "confidence": det.get("confidence"),
                            "signals": (det.get("signals") or [])[:4]})
        conn.commit()

        # ⑤ 4 类各 ≥2 份 + unknown 保底可检索（FTS trigram：查询词 ≥3 字符）
        for want in ("paper", "thesis", "book", "report"):
            add(f"count[{want}]", counts.get(want, 0) >= 2,
                f"{want}={counts.get(want, 0)} 份（要求 ≥2）")
        add("count[unknown]", counts.get("unknown", 0) >= 1,
            f"unknown={counts.get('unknown', 0)} 份（保底样本）")
        rows = conn.execute("SELECT c.doc_id FROM chunks_fts f JOIN chunks c ON c.rowid=f.rowid"
                            " WHERE chunks_fts MATCH ? LIMIT 20", ("zeolite",)).fetchall()
        hits = [r["doc_id"] for r in rows]
        add("unknown_retrievable", "gtype.samples/ux0" in hits,
            f"FTS(zeolite) 命中 {hits[:5]}（应含 unknown 样本）")
        unk = conn.execute("SELECT doc_type, meta_status FROM documents"
                           " WHERE doc_id='gtype.samples/ux0'").fetchone()
        add("unknown_fallback_kept",
            bool(unk) and str(unk["doc_type"] or "") == "unknown"
            and str(unk["meta_status"] or "") == "pending",
            f"doc_type={unk['doc_type'] if unk else None} meta_status={unk['meta_status'] if unk else None}")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # r48-silent-ok: 收尾关闭失败不影响判定
                pass
        shutil.rmtree(tmp, ignore_errors=True)

    ok = not failures
    return {"pass": bool(ok), "checks": checks, "failures": failures,
            "counts": counts, "samples": samples, "skipped": False,
            "reason": "" if ok else f"G-TYPE：{len(failures)} 项断言不符（逐条见 failures/checks）"}


def _type_gate(env: dict, gate_timeout: float, outdir: Path) -> dict:
    """`qa accept --only type` 的实现（G-TYPE，B2-08）。"""
    t0 = time.time()
    try:
        body = _gtype_check()
    except Exception as e:                                     # noqa: BLE001
        body = {"pass": False, "error": f"{type(e).__name__}: {e}"}
    body.setdefault("gate", "type")
    body["seconds"] = round(time.time() - t0, 1)
    counts = body.get("counts") or {}
    print(f"[accept] type: 4 类×2 样本 + unknown；dist={counts} "
          f"{'PASS' if body.get('pass') else 'FAIL'} {body['seconds']}s", flush=True)
    for f in (body.get("failures") or [])[:8]:
        print(f"[accept] type: FAIL {f}", flush=True)
    return body
