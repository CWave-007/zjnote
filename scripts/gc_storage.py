#!/usr/bin/env python3
"""分层存储回收（保守版）：只删「明确过期且可证明可弃」的东西。

设计约束（来自本项目教训）：
  · `/mnt/e` 是 drvfs/NTFS：一次性 `rm -rf` 上百万文件会把 WSL 拖死（E34，2026-10-31 load 170）
    → 本脚本**分批 + 批间 sleep**，随时 Ctrl-C，可重复运行（幂等、断点续删）。
  · 主进程不能被打断：默认 **dry-run**，必须显式 `--apply` 才动手；
    `--tier b`（一次性 DB 快照，不可逆）另需 `--yes-irreversible`。
  · 删除前**逐条重验**判据（隔离件必须存在健康兄弟文件；保护前缀一律拒删），判据不成立就跳过。
  · 任何实际删除都写审计清单 `notes/reports/storage_gc_<ts>.json`。

用法：
  python3 scripts/gc_storage.py                        # 体检（快：抽样估算）
  python3 scripts/gc_storage.py --exact                # 体检（慢：全量精确，1.4M 文件约 20-40 分钟）
  python3 scripts/gc_storage.py --tier a --apply       # 清理 A 层（零风险）
  python3 scripts/gc_storage.py --tier a --apply --batch 20 --sleep 0.5
  python3 scripts/gc_storage.py --tier b               # 体检 B 层（一次性 DB 快照）
  python3 scripts/gc_storage.py --tier b --apply --yes-irreversible

分层定义见 docs/2026-11-05-存储瘦身分析与方案.md §5。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / ".work"
PAPERS = ROOT / "papers"
DATA = ROOT / "data"
REPORT_DIR = ROOT / "notes" / "reports"

# Chrome 探针 profile 的三种命名（zjnote/qa/render.py、zjnote/qa/ui.py、scripts/cdp_shot.py）
PROFILE_PATTERNS = ("prof-*", "prof-probe-*", "cdp-prof-*")

# 第二道闸：这些路径前缀一律拒删（主进程/主任务依赖）
PROTECTED_PREFIXES = (
    "notes", "docs", "memory", "zjnote", "web", "tests", "scripts", "skills",
    "domains", "bib", "index", "new", "code",
    ".jspace", ".pylibs", ".pw-browsers", ".github",
    "archive/v1.",            # 72 个源码快照 = 本项目唯一版本链（无 git）
    "data/index.sqlite",      # 活库
    "data/figures",           # 图区 PNG 不现场重渲染（无 rect 无法重建），sidecar 是 LLM 买来的
    "data/translations",      # 翻译缓存 = LLM 花钱买的
    "data/survey_archive", "data/cache", "data/vendor", "data/recommend", "data/logs",
)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def human(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def tree_size(path: Path) -> tuple[int, int]:
    """返回 (字节数, 文件数)。os.scandir 手写遍历，可中断、不吃 du 的 drvfs 开销。"""
    total = files = 0
    stack = [str(path)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total, files


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def is_protected(path: Path) -> bool:
    """papers/ 下除隔离件外一律保护；其余按前缀保护。"""
    try:
        rel = path.relative_to(ROOT).as_posix()
    except ValueError:
        return True
    if rel.startswith("papers/"):
        return not (".corrupt-" in path.name and path.is_file())
    return any(rel == p or rel.startswith(p.rstrip("/") + "/") or rel.startswith(p)
               for p in PROTECTED_PREFIXES)


# ---------------------------------------------------------------------------
# A 层：零风险（纯临时 / 可证明冗余）
# ---------------------------------------------------------------------------

def live_chrome_profiles() -> set[str] | None:
    """查正在被 Chrome 使用的 profile 目录名（best-effort；查不到返回 None）。

    与 `zjnote/qa/render.py:87-100` 同口径：只认命令行里 `Library\\...prof-*` 的自有实例。
    返回 set 时，命中的目录一律跳过；返回 None 表示无法判定（调用方按"保守"处理）。
    """
    cmd = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" "
           "| Select-Object -ExpandProperty CommandLine")
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                            "-Command", cmd],
                           capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    names: set[str] = set()
    for line in (r.stdout or "").splitlines():
        for tok in line.replace('"', " ").split():
            if "user-data-dir" in tok and "prof-" in tok:
                names.add(Path(tok.split("=", 1)[-1].replace("\\", "/")).name)
    return names


def collect_profile_dirs(min_age_hours: float,
                         before_ts: float | None = None) -> list[dict]:
    """收集无头 Chrome 探针 profile。

    双重保留判据（任一不满足即保留，绝不删）：
      · mtime 早于 `before_ts`（`--before YYYY-MM-DD` 的当日 00:00）——保护当前轮次还在用的目录；
      · mtime 早于 `now - min_age_hours`（`--min-age-hours`）——保护正在跑的门禁。
    """
    if not WORK.is_dir():
        return []
    cutoff = time.time() - min_age_hours * 3600
    if before_ts is not None:
        cutoff = min(cutoff, before_ts)
    seen: dict[str, Path] = {}
    for pat in PROFILE_PATTERNS:
        for p in WORK.glob(pat):
            if p.is_dir():
                seen[str(p)] = p
    out: list[dict] = []
    for key in sorted(seen):
        p = seen[key]
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        if mtime > cutoff:
            if before_ts is not None and mtime >= before_ts:
                why = "mtime 不早于 --before（当前轮次保留）"
            else:
                why = "mtime 在最近 %gh 内（可能正被门禁使用）" % min_age_hours
        else:
            why = ""
        out.append({"path": p, "bytes": None, "files": None, "skip": why,
                    "mtime": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")})

    # 第三道闸：A1 **只允许**动 `.work/` 下的 profile 目录，任何越界即整层拒绝
    stray = [it["path"] for it in out if not _under(it["path"], WORK)]
    if stray:
        raise SystemExit(f"❌ A1 目标越界（只允许 .work/ 下）：{stray[:3]}")

    # 第四道闸：正在被 Chrome 使用的目录一律跳过
    live = live_chrome_profiles()
    if live is None:
        print("   ⚠️ 无法查询运行中的 Chrome（降级为仅靠 mtime 判据）")
    else:
        print(f"   运行中的自有 Chrome 实例：{len(live)} 个")
    for it in out:
        if it["skip"] or not live:
            continue
        if it["path"].name in live:
            it["skip"] = "正在被 Chrome 使用"
    return out


def collect_quarantine() -> list[dict]:
    """`*.corrupt-<ts>` 隔离件：仅当同目录存在健康同名文件（%PDF 头）时才可删。"""
    out: list[dict] = []
    if not PAPERS.is_dir():
        return out
    for d in PAPERS.rglob("*"):
        if not d.is_dir():
            continue
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        files = {e.name: e for e in entries if e.is_file(follow_symlinks=False)}
        for name, e in files.items():
            if ".corrupt-" not in name:
                continue
            base = files.get(name.split(".corrupt-")[0])
            reason = ""
            if base is None:
                reason = "无健康兄弟文件（保留待人工判定）"
            else:
                try:
                    with open(base.path, "rb") as fh:
                        if fh.read(4) != b"%PDF":
                            reason = "兄弟文件不是 PDF（保留）"
                except OSError:
                    reason = "兄弟文件不可读（保留）"
            try:
                size = e.stat(follow_symlinks=False).st_size
            except OSError:
                size = 0
            out.append({"path": Path(e.path), "bytes": size, "files": 1, "skip": reason})
    return out


# ---------------------------------------------------------------------------
# B 层：一次性历史快照（不可逆，需显式二次确认）
# ---------------------------------------------------------------------------

B_TARGETS = [
    ("archive/v1.19.0-backup/index-before.sqlite",
     "v1.19.0 迁移前的一次性 DB 快照；活库已迁移并验收，映射留证在 data/migrate/*.tsv"),
    ("data/migrate/drill/data/index.pre.sqlite",
     "2026-11-04 迁移演练副本（演练产物，不是活库）"),
    ("data/migrate/drill/data/index.sqlite",
     "2026-11-04 迁移演练副本（演练产物，不是活库）"),
]


def collect_b() -> list[dict]:
    out: list[dict] = []
    for rel, why in B_TARGETS:
        p = ROOT / rel
        if p.is_file():
            out.append({"path": p, "bytes": p.stat().st_size, "files": 1,
                        "skip": "", "why": why})
    drill_papers = DATA / "migrate" / "drill" / "papers"
    if drill_papers.is_dir():
        out.append({"path": drill_papers, "bytes": None, "files": None, "skip": "",
                    "why": "演练用 papers 副本（与 papers/ 语料重复）"})
    return out


# ---------------------------------------------------------------------------
# 计量（dry-run 抽样估算 / --exact 全量）
# ---------------------------------------------------------------------------

def measure_all(items: list[dict], *, exact: bool, sample_n: int = 60) -> dict:
    todo = [it for it in items if not it["skip"] and it["bytes"] is None]
    if not todo:
        return {"exact": True, "bytes": sum(it["bytes"] or 0 for it in items),
                "files": sum(it["files"] or 0 for it in items), "sampled": 0}
    if exact:
        for it in todo:
            it["bytes"], it["files"] = tree_size(it["path"])
        return {"exact": True, "bytes": sum(it["bytes"] or 0 for it in items),
                "files": sum(it["files"] or 0 for it in items), "sampled": 0}
    random.seed(7)
    pick = random.sample(todo, min(sample_n, len(todo)))
    tb = tn = 0
    for it in pick:
        b, n = tree_size(it["path"])
        tb += b
        tn += n
    mean_b = tb / len(pick) if pick else 0
    mean_n = tn / len(pick) if pick else 0
    return {"exact": False, "bytes": int(mean_b * len(todo)),
            "files": int(mean_n * len(todo)), "sampled": len(pick),
            "per_item_mb": mean_b / 1048576}


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------

def _native_delete(path: Path) -> bool:
    """用 Windows 原生 `rd /s /q` 删目录（比 WSL 侧 shutil.rmtree 快约 30%，
    且不产生 drvfs 的逐文件往返——E34 的 load 170 就是 WSL 侧删出来的）。
    返回 True 表示调用成功（仍需调用方复查是否真的没了）。"""
    if os.name == "nt":
        target = str(path)
    else:
        target = "X:\\Library\\" + path.relative_to(ROOT).as_posix().replace("/", "\\")
    try:
        subprocess.run(["cmd.exe", "/c", "rd", "/s", "/q", target],
                       capture_output=True, timeout=600)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def remove_dir(path: Path) -> None:
    """优先原生删除，失败或残留则回退 shutil.rmtree。"""
    _native_delete(path)
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)


def run_layer(items: list[dict], *, label: str, apply: bool, batch: int, sleep: float,
              measure: bool = True, jobs: int = 1) -> dict:
    """执行一层。

    `measure=False` 时不做事前树遍历（省一半时间），审计里的体积记为空，
    由调用方以抽样均值折算并在清单里标 `estimated`。
    """
    res = {"label": label, "bytes": 0, "files": 0, "deleted": [],
           "skipped": [], "errors": [], "measured": bool(measure)}
    todo = []
    for it in items:
        if it["skip"]:
            res["skipped"].append([str(it["path"].relative_to(ROOT)), it["skip"]])
        elif is_protected(it["path"]):
            res["skipped"].append([str(it["path"].relative_to(ROOT)), "命中保护前缀"])
        else:
            todo.append(it)

    def one(it: dict) -> tuple[int, int, str | None]:
        p: Path = it["path"]
        try:
            b = n = 0
            if apply and measure:
                b, n = tree_size(p)
            if apply:
                if p.is_dir():
                    remove_dir(p)
                else:
                    p.unlink()
            return b, n, None
        except OSError as e:
            return 0, 0, str(e)

    if apply and jobs > 1:
        with ThreadPoolExecutor(max_workers=jobs) as ex:
            futs = {ex.submit(one, it): it for it in todo}
            for i, fut in enumerate(as_completed(futs), 1):
                it = futs[fut]
                b, n, err = fut.result()
                res["bytes"] += b
                res["files"] += n
                if err:
                    res["errors"].append([str(it["path"].relative_to(ROOT)), err])
                else:
                    res["deleted"].append(str(it["path"].relative_to(ROOT)))
                if i % max(1, batch) == 0:
                    print(f"  [{label}] {i}/{len(todo)}  {human(res['bytes'])}", flush=True)
                    if sleep:
                        time.sleep(sleep)
    else:
        for i, it in enumerate(todo, 1):
            b, n, err = one(it)
            res["bytes"] += b
            res["files"] += n
            if err:
                res["errors"].append([str(it["path"].relative_to(ROOT)), err])
            else:
                res["deleted"].append(str(it["path"].relative_to(ROOT)))
            if apply and i % max(1, batch) == 0:
                print(f"  [{label}] {i}/{len(todo)}  {human(res['bytes'])}", flush=True)
                if sleep:
                    time.sleep(sleep)
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="分层存储回收（默认 dry-run）")
    ap.add_argument("--tier", choices=["a", "b", "all"], default="all")
    ap.add_argument("--only", choices=["a1", "a2", "b"], default=None,
                    help="只做某一项（a1=Chrome profile / a2=损坏件隔离副本 / b=DB 快照）")
    ap.add_argument("--apply", action="store_true", help="真的删（缺省只体检）")
    _guard.add_allow_real(ap)
    ap.add_argument("--yes-irreversible", action="store_true",
                    help="B 层确认旗（一次性 DB 快照，删了不可恢复）")
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--jobs", type=int, default=1,
                    help="并发删除数（原生 rd；1=串行，2-3 在 SSD/NTFS 上一般安全）")
    ap.add_argument("--no-measure", action="store_true",
                    help="不做事前树遍历（省约一半时间），审计体积按抽样均值折算")
    ap.add_argument("--sleep", type=float, default=0.5)
    ap.add_argument("--exact", action="store_true", help="体检时全量精确计量（慢）")
    ap.add_argument("--min-age-hours", type=float, default=2.0,
                    help="profile 目录 mtime 在此时间内视为「可能还在用」，跳过")
    ap.add_argument("--before", default=None, metavar="YYYY-MM-DD",
                    help="只清 mtime 早于该日 00:00 的 profile（早于当日的一切保留）")
    ap.add_argument("--allow-a-recent", action="store_true",
                    help="连最近刚用的 profile 也删（不建议：可能打断正在跑的门禁）")
    a = ap.parse_args()
    _guard.gate_write("gc_storage", write=a.apply, allow_real=a.allow_real)

    dry = not a.apply
    if a.tier == "b" and a.apply and not a.yes_irreversible:
        print("❌ B 层是不可逆的一次性 DB 快照删除，必须同时给 --yes-irreversible", file=sys.stderr)
        return 2

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    report = {"ts": ts, "dry_run": dry, "tier": a.tier, "before": a.before,
              "layers": []}

    before_ts = None
    if a.before:
        try:
            before_ts = datetime.strptime(a.before, "%Y-%m-%d").timestamp()
        except ValueError:
            print(f"❌ --before 需 YYYY-MM-DD：{a.before}", file=sys.stderr)
            return 2
        print(f"截止：只清 mtime < {a.before} 00:00 的 profile（该日及以后全部保留）")

    if a.tier in ("a", "all"):
        layers = [
            ("A1 Chrome 探针 profile", collect_profile_dirs(
                0 if a.allow_a_recent else a.min_age_hours, before_ts)),
            ("A2 损坏件隔离副本", collect_quarantine()),
        ]
        if a.only:
            layers = [(lbl, its) for lbl, its in layers
                      if lbl.startswith(a.only.upper())]
        for label, items in layers:
            if not items:
                print(f"\n== {label}: 无")
                continue
            if label.startswith("A1"):
                by_date: dict[str, list[int]] = {}
                for it in items:
                    d = it.get("mtime", "?")
                    slot = by_date.setdefault(d, [0, 0])
                    slot[0 if it["skip"] else 1] += 1
                print("\n   按日期（删除 / 保留）：" + "  ".join(
                    f"{d}: {v[0]}/{v[1]}" for d, v in sorted(by_date.items())))
            est = measure_all(items, exact=a.exact)
            skipped_mb = sum(it["bytes"] or 0 for it in items if it["skip"])
            print(f"\n== {label}: {len(items)} 项，可删 {len(items) - sum(1 for i in items if i['skip'])} 项")
            tail = "（全量精确）" if est["exact"] else \
                   f"（抽样 {est['sampled']} 项估算，均值 {est.get('per_item_mb', 0):.1f} MB/项）"
            print(f"   预计回收 {human(est['bytes'])} / {est['files']:,} 文件 {tail}")
            if skipped_mb:
                print(f"   跳过 {human(skipped_mb)}（判据不成立或最近在用）")
            res = run_layer(items, label=label, apply=a.apply,
                            batch=a.batch, sleep=a.sleep,
                            measure=not a.no_measure, jobs=a.jobs)
            if a.apply:
                report["layers"].append(res)
                print(f"   → 已删 {human(res['bytes'])} / {res['files']:,} 文件"
                      + (f"；失败 {len(res['errors'])}" if res["errors"] else ""))
            else:
                print("   （dry-run：加 --apply 执行）")

    if a.tier in ("b", "all") and a.only in (None, "b"):
        items = collect_b()
        if items:
            print(f"\n== B 一次性 DB 快照 / 演练副本: {len(items)} 项")
            tot = 0
            for it in items:
                b = it["bytes"] if it["bytes"] is not None else tree_size(it["path"])[0]
                tot += b
                print(f"   · {it['path'].relative_to(ROOT)}  {human(b)}")
                print(f"     {it.get('why', '')}")
            print(f"   合计 {human(tot)}")
            if a.apply and a.yes_irreversible:
                res = run_layer(items, label="B 一次性快照", apply=True,
                                batch=a.batch, sleep=a.sleep,
                                measure=not a.no_measure, jobs=a.jobs)
                report["layers"].append(res)
                print(f"   → 已删 {human(res['bytes'])}")
            else:
                print("   （dry-run：需 --apply --yes-irreversible 才执行）")
        else:
            print("\n== B 一次性 DB 快照: 无")

    total = sum(l["bytes"] for l in report["layers"])
    if a.apply:
        print(f"\n合计已回收: {human(total)}")
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        out = REPORT_DIR / f"storage_gc_{ts}.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"审计清单: {out.relative_to(ROOT)}")
    else:
        print("\n（dry-run：未删除任何文件，未写清单）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
