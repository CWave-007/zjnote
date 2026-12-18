"""qa 子命令：gold 评估 / 四道门 / 一键全跑。"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from zjnote.config import load_settings

# `qa accept --subset` 的 choices。静态声明（不在 register 期导入 zjnote.qa.accept，B1-13）；
# 与 `zjnote.qa.accept.SUBSETS` 的一致性由 tests/test_round50_cli_lazy.py 断言。
_ACCEPT_SUBSETS = ("demo", "full", "release")


def register(sub) -> None:
    p = sub.add_parser("qa", help="质量门（gold set + flash 评审）")
    ps = p.add_subparsers(dest="qa_cmd", required=True)

    # R50-B4-09：**默认评估冻结基线**（只读、零 LLM）；`--build` 才重生成（受控：必须写理由）。
    g = ps.add_parser("gold", help="评估冻结 gold 基线（--build 才重生成）")
    g.add_argument("--build", action="store_true",
                   help="重生成 zjnote/gold/*.json（受控：必须 --reason，打印 diff，进审计日志）")
    g.add_argument("--reason", default="",
                   help="--build 的理由（写进 .work/r50/gold-build.log；缺省拒绝重建）")
    g.add_argument("--budget-s", type=float, default=None,
                   help="retrieval 总体预算秒数（默认 900；耗尽=红，不静默跳过样本）")
    g.add_argument("--no-progress", action="store_true", help="不打印进度（stderr）")
    g.set_defaults(func=_gold)
    ps.add_parser("retrieval", help="检索门（零 LLM 成本）").set_defaults(func=_retrieval)
    ps.add_parser("grounding", help="引用核验门").set_defaults(func=_grounding)

    t = ps.add_parser("translate", help="翻译质量门（flash judge）")
    t.add_argument("--sample", type=int, default=12)
    t.set_defaults(func=_translate)

    s = ps.add_parser("survey", help="综述质量门（flash judge）")
    s.set_defaults(func=_survey)

    a = ps.add_parser("all", help="全部四道门")
    a.add_argument("--limit", type=int, default=50)
    a.set_defaults(func=_all)

    ps.add_parser("web", help="结构门（前端接线 / API 契约 / DOM id）").set_defaults(func=_web)

    r = ps.add_parser("reader", help="阅读器结构门（V1–V6 + G1–G8；V5/V6 需服务在跑）")
    r.add_argument("--ids", default="", help="逗号分隔的 doc_id，缺省用人工基准集")
    r.add_argument("--allow-skip-render", action="store_true",
                   help="无 Chrome/服务时允许跳过 V5/V6（CI 用；本机验收不要开）")
    r.add_argument("--fast", action="store_true",
                   help="有界模式：跳过 LLM 侧车刷新（结构/渲染门照跑；翻译质量由 translate/gold 门覆盖，"
                        "9p 慢盘上全量刷新会 >30min）")
    r.set_defaults(func=_reader_gate)

    u = ps.add_parser("ui", help="逐页 UI 门（7 视图 + V7/V8；V7/V8 需服务在跑）")
    u.add_argument("--views", default="", help="逗号分隔，缺省=全部 7 个视图")
    u.add_argument("--port", type=int, default=0)
    u.add_argument("--allow-skip-render", action="store_true",
                   help="无 Chrome/服务时允许跳过 V7/V8（CI 用；本机验收不要开）")
    u.set_defaults(func=_ui)
    pa = ps.add_parser("para", help="段落/水印硬门（W1 水印零入侵 / W2 段落纯净，10 篇抽样）")
    pa.add_argument("--ids", default="", help="逗号分隔的 doc_id，缺省用 10 篇抽样")
    pa.set_defaults(func=_para_gate)
    ps.add_parser("tasks", help="后台任务与问答历史硬门（W7 落库可恢复 / W8 历史可回溯）"
                 ).set_defaults(func=_tasks_gate)
    ps.add_parser("release", help="发布就绪检查（密钥/AGPL/路径/大文件）").set_defaults(func=_release)
    br = ps.add_parser("browser", help="真实浏览器交互门（Playwright：双标签路由/悬停浮层/问答页减负）")
    # v1.28.0（R27）：支持只跑指定门，便于定位（默认全跑，门禁入口行为不变）
    br.add_argument("--only", default="", help="只跑指定门（逗号分隔，如 V64,V65）")
    br.set_defaults(func=_browser)
    # v1.18.0（R17-①b）：结构不变量审计（用户质问"门控只覆盖视觉发现的问题"）
    au = ps.add_parser("audit", help="结构不变量审计（A1 题注守恒 / A3 题注校真 / A2 A4 A6 报告）")
    au.add_argument("--sample", type=int, default=120, help="抽样页数（默认 120）")
    au.add_argument("--seed", type=int, default=20261104, help="抽样随机种子（可复跑）")
    au.add_argument("--only", default="", help="逗号分隔的不变量，如 A1,A3")
    au.set_defaults(func=_audit)
    # v1.18.0（R17-⑤）：遗留尾巴审计（DB↔文件 / 遗留口径 / 运行时垃圾 / 抽样不变量 / 前端死控件）
    tl = ps.add_parser("tails", help="遗留尾巴审计（横向扫全库；含前端死控件扫描，需服务在跑）")
    tl.add_argument("--sample", type=int, default=120, help="抽样页数（默认 120）")
    tl.add_argument("--seed", type=int, default=20261104)
    tl.add_argument("--no-frontend", action="store_true", help="跳过浏览器扫描")
    tl.set_defaults(func=_tails)
    fg = ps.add_parser("figcov", help="图覆盖门：题注页零图卡比率 ≤10%%（A1 单跑，轻量）")
    fg.add_argument("--sample", type=int, default=120)
    fg.add_argument("--seed", type=int, default=20261104)
    fg.set_defaults(func=_figcov)

    # v1.21.0（§8 自动回收）：`.work/` 下过期 QA 残留（Chrome 探针 profile）默认 2 天前清掉。
    wg = ps.add_parser("gc", help="回收 .work/ 下过期 QA 残留（默认清 2 天前的 Chrome 探针目录）")
    wg.add_argument("--days", type=float, default=None,
                    help="保留天数（默认读 ZJ_WORK_GC_DAYS 或 2；0=只体检不删）")
    wg.add_argument("--dry-run", action="store_true", help="只统计不删")
    wg.add_argument("--max-items", type=int, default=None, help="单次最多删几项")
    wg.add_argument("--budget", type=float, default=None, help="时间预算（秒）")
    wg.set_defaults(func=_gc)

    # R48-P1-11c：8 条硬门接线。子集三档（demo/full/release），`--only` 可单独选中任一门：
    #   silent / publish / tails（轻门，进 demo+full）、repro / perf / pkg（重门，只在 release）。
    #
    # B1-13：这里**不再** eager 导入 `zjnote.qa.accept`（它自己的导入链 ≈ 10 ms，且是
    # `zjnote --version` 老链路上的最后一环）。`--subset` 的 choices 用静态常量声明，
    # 与 `zjnote.qa.accept.SUBSETS` 的一致性由 `tests/test_round50_cli_lazy.py` 钉住。
    ac = ps.add_parser("accept", help="一条命令跑完全部门禁（v1.14.0，可复制性；R48 起含 8 条硬门）")
    ac.add_argument("--subset", default="demo", choices=_ACCEPT_SUBSETS,
                    help="demo=结构门+阅读器/UI（默认）；full=gold 评委+silent/publish/tails 三条轻门；"
                         "release=在 full 之上再跑 repro/perf/pkg 三条重门（慢，缺基线/真库会显式 skip）")
    ac.add_argument("--only", default="",
                    help="逗号分隔的 gate 名（如 silent,publish,tails 或 pkg；缺省=跑该子集全部门）")
    ac.add_argument("--force", action="store_true")
    ac.add_argument("--gap", type=float, default=20.0, help="门与门之间停顿（秒）")
    ac.add_argument("--chrome-gap", type=float, default=3.0, help="两次 Chrome 启动最小间隔")
    # v1.27.0：`ui` 门实测需要 ~1000–1100 s（11 个视图 + 多个真实渲染探针），
    # 旧的 900 s 硬顶会让它**必然超时**（rc 124 且 failures 为空 = 假红）。
    # 超时阀值仍保留（防真挂死），只是给全量门禁一个合理的预算。
    ac.add_argument("--gate-timeout", type=float, default=900.0,
                    help="单门超时秒数（跑全量门禁建议 1800）")
    ac.set_defaults(func=_accept)


def _gc(args) -> int:
    """`.work/` 过期 QA 残留回收（v1.21.0，§8 自动回收的手动入口）。

    默认清 **2 天前** 的 Chrome 探针 profile 与一次性截图；`--dry-run` 只体检。
    """
    from zjnote.qa import workgc

    s = load_settings()
    rep = workgc.sweep(s.library_root, days=args.days, dry_run=args.dry_run,
                       max_items=args.max_items, budget_s=args.budget)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


def _accept(args) -> int:
    # B1-13 红线：懒导入失败必须显式报错（点名模块 + 原因），不许静默/NameError。
    try:
        from zjnote.qa import accept as _acc
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(
            f"zjnote qa accept 不可用：子模块 zjnote.qa.accept 加载失败："
            f"{type(e).__name__}: {e}") from e
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    r = _acc.run(subset=args.subset, only=only or None, force=args.force,
                 gap=args.gap, chrome_gap=args.chrome_gap,
                 gate_timeout=float(getattr(args, "gate_timeout", 0) or 900.0))
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r["pass"] else 1


def _gold_audit_path() -> Path:
    """`qa gold --build` 的审计日志落点（仓库内 `.work/r50/`，可被单测替换）。"""
    return Path(__file__).resolve().parents[2] / ".work" / "r50" / "gold-build.log"


def _gold(args) -> int:
    """gold 门：**默认评估冻结基线**（只读、零 LLM）；`--build` 才重生成。

    旧实现只跑 `goldgen.build_all()` —— 用当前库重生成题再"通过"，门必绿且跑门改工作树
    （R50-B4-09 假绿）。现在 stdout 始终是纯 JSON（`{ok, metrics, failures, baseline}`，
    `pass` 与 `ok` 同值，方便 accept 解析）；进度/摘要走 stderr。
    """
    from zjnote.qa import gold as gold_mod

    s = load_settings()
    want_build = bool(getattr(args, "build", False))
    if not want_build:
        progress = None
        if not getattr(args, "no_progress", False):
            def progress(msg: str) -> None:                  # noqa: D401
                print(f"[gold] {msg}", file=sys.stderr, flush=True)
        r = gold_mod.evaluate(s, budget_s=getattr(args, "budget_s", None),
                              progress=progress)
        print(gold_mod.report_text(r), file=sys.stderr, flush=True)
        out = {"pass": bool(r["ok"]), **r}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if r["ok"] else 1

    # ---- 受控重建（--build）------------------------------------------------
    reason = (getattr(args, "reason", "") or "").strip()
    if not reason:
        msg = ("拒绝重建：`qa gold --build` 会改写 git 跟踪的冻结基线，必须显式给出 "
               "`--reason \"<为什么重生成>\"`（理由进 .work/r50/gold-build.log）。")
        print(msg, file=sys.stderr, flush=True)
        print(json.dumps({"pass": False, "build": False, "error": msg,
                          "hint": "只做评估请直接 `qa gold`（默认评估，不写文件）"},
                         ensure_ascii=False, indent=2))
        return 2
    from zjnote.qa import goldgen

    before = gold_mod.baseline_fingerprints()
    built = goldgen.build_all(s)
    after = gold_mod.baseline_fingerprints()
    diff = {}
    for name in gold_mod.GOLD_NAMES:
        b, a = before.get(name) or {}, after.get(name) or {}
        diff[name] = {"before_sha256": (b.get("sha256") or "")[:16],
                      "after_sha256": (a.get("sha256") or "")[:16],
                      "before_bytes": b.get("bytes"), "after_bytes": a.get("bytes"),
                      "changed": b.get("sha256") != a.get("sha256")}
    changed = sorted(n for n, d in diff.items() if d["changed"])
    entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "reason": reason,
             "changed": changed, "diff": diff, "built": built}
    audit = _gold_audit_path()
    try:
        audit.parent.mkdir(parents=True, exist_ok=True)
        with audit.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:                                   # noqa: BLE001
        entry["audit_error"] = f"{type(e).__name__}: {e}"
    print(json.dumps({"pass": True, "build": True, "reason": reason,
                      "changed": changed, "diff": diff, "built": built,
                      "audit": str(audit)}, ensure_ascii=False, indent=2))
    return 0


def _retrieval(args) -> int:
    from zjnote.qa import judge
    r = judge.retrieval_eval(load_settings())
    print(json.dumps({"pass": r["pass"], "summary": r["summary"]}, ensure_ascii=False, indent=2))
    return 0 if r["pass"] else 1


def _grounding(args) -> int:
    from zjnote.qa import judge
    r = judge.grounding_eval(load_settings())
    print(json.dumps({"pass": r["pass"], "summary": r["summary"]}, ensure_ascii=False, indent=2))
    return 0 if r["pass"] else 1


def _translate(args) -> int:
    from zjnote.qa import judge
    r = judge.translate_eval(load_settings(), sample=args.sample)
    print(json.dumps({"pass": r["pass"], "summary": r["summary"]}, ensure_ascii=False, indent=2))
    return 0 if r["pass"] else 1


def _survey(args) -> int:
    from zjnote.qa import judge
    r = judge.survey_eval(load_settings())
    print(json.dumps({"pass": r["pass"], "summary": r["summary"]}, ensure_ascii=False, indent=2))
    return 0 if r["pass"] else 1


def _web(args) -> int:
    from zjnote.qa import gates
    r = gates.check_web(load_settings())
    gates.write_report(load_settings(), r)
    print(json.dumps({"pass": r["pass"], "checks": r["checks"], "failures": r["failures"]},
                     ensure_ascii=False, indent=2))
    return 0 if r["pass"] else 1


def _para_gate(args) -> int:
    from zjnote.qa import para
    s = load_settings()
    ids = [x.strip() for x in (args.ids or "").split(",") if x.strip()] or None
    r = para.check(s, ids)
    out = s.library_root / "notes" / "reports" / "para_gate.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(para.report_markdown(r), encoding="utf-8")
    print(json.dumps({"pass": r["pass"], "totals": r["totals"],
                      "failures": r["failures"]}, ensure_ascii=False, indent=2)[:2000])
    return 0 if r["pass"] else 1


def _tasks_gate(_args) -> int:
    from zjnote.qa import tasks
    s = load_settings()
    r = tasks.check(s)
    out = s.library_root / "notes" / "reports" / "tasks_gate.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(tasks.report_markdown(r), encoding="utf-8")
    # ⚠️ 不要截断：`qa accept` 要解析这段 JSON 拿 pass/failures。旧实现 `[:2000]` 把 JSON
    # 切在半截 → accept 解析失败 → 只拿到 raw_tail → 门禁状态退化成"看 rc"，
    # 而且真实失败原因（failures 列表）被截掉，排查时完全看不见（v1.19.0 第 9 轮实测）。
    print(json.dumps({"pass": r["pass"], "rows": r["rows"],
                      "failures": r["failures"]}, ensure_ascii=False, indent=2))
    return 0 if r["pass"] else 1



def _browser(args) -> int:
    """真实浏览器交互门（v1.17.0，R16）：Playwright 真点击 / 真悬停 / 真双标签。"""
    import json as _json

    from zjnote.config import load_settings
    from zjnote.qa import browser as _browser_mod

    r = _browser_mod.run(load_settings(), only=str(getattr(args, "only", "") or ""))
    print(_json.dumps({"pass": r.get("pass"), "skipped": r.get("skipped"),
                       "reason": r.get("reason"), "rows": r.get("rows"),
                       "failures": r.get("failures")}, ensure_ascii=False, indent=1))
    if r.get("skipped"):
        print(f"[browser] SKIPPED（环境）：{r.get('reason')}")
        return 0
    return 0 if r.get("pass") else 1


def _audit(args) -> int:
    """结构不变量审计门（v1.18.0，R17-①b）：A1 题注守恒 / A3 题注校真 / A2 A4 A6 报告项。"""
    from zjnote.config import load_settings
    from zjnote.qa import audit as _audit_mod

    s = load_settings()
    sub = [x.strip().upper() for x in (getattr(args, "only", "") or "").split(",") if x.strip()]
    r = _audit_mod.run(s, sample=int(getattr(args, "sample", 120) or 120),
                       seed=int(getattr(args, "seed", 20261104) or 20261104),
                       subset=sub or None)
    out = s.library_root / "notes" / "reports" / "audit_invariants.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_audit_mod.report_markdown(r), encoding="utf-8")
    print(json.dumps({"pass": r["pass"], "stats": r["stats"], "rows": r["rows"],
                      "failures": r["failures"]}, ensure_ascii=False, indent=1)[:3000])
    return 0 if r["pass"] else 1


def _tails(args) -> int:
    """遗留尾巴审计（v1.18.0，R17-⑤）。"""
    from zjnote.config import load_settings
    from zjnote.qa import tails as _tails_mod

    s = load_settings()
    # 先扫前端：那时 120 页 PDF 抽样还没开始跑，浏览器不会被自己人挤（v1.18.0 R17-⑤ 实测：
    # 放在 T4 之后时 `#settings` 会因机器满载而 45s 超时 → 假红）。
    fe = {}
    if not getattr(args, "no_frontend", False):
        fe = _tails_mod.scan_frontend(s)
    r = _tails_mod.scan(s, sample=int(getattr(args, "sample", 120) or 120),
                        seed=int(getattr(args, "seed", 20261104) or 20261104))
    if fe:
        r["frontend"] = fe
        if fe.get("skipped"):
            r.setdefault("rows", []).append({"check": "T6", "note": f"前端扫描跳过：{fe.get('reason')}"})
        else:
            r["failures"] = list(r.get("failures") or []) + list(fe.get("failures") or [])
            r["pass"] = not r["failures"]
    out = s.library_root / "notes" / "reports" / "tails_audit.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_tails_mod.report_markdown(r), encoding="utf-8")
    print(json.dumps({"pass": r["pass"], "stats": r.get("stats"),
                      "rows": r.get("rows"), "failures": r.get("failures"),
                      "frontend": [{k: v.get(k) for k in ("view", "dead", "console_errors")}
                                   for v in ((r.get("frontend") or {}).get("views") or [])]},
                     ensure_ascii=False, indent=1)[:4000])
    return 0 if r["pass"] else 1


def _figcov(args) -> int:
    """图覆盖门（v1.18.0，R17-①）：抽样页"题注页零图卡"比率必须 ≤10%。"""
    from zjnote.config import load_settings
    from zjnote.qa import audit as _audit_mod

    s = load_settings()
    r = _audit_mod.run(s, sample=int(getattr(args, "sample", 120) or 120),
                       seed=int(getattr(args, "seed", 20261104) or 20261104),
                       subset=["A1"])
    print(json.dumps({"pass": r["pass"], "A1": r["stats"], "failures": r["failures"]},
                     ensure_ascii=False, indent=1)[:2000])
    return 0 if r["pass"] else 1


def _release(args) -> int:
    from zjnote.qa import release
    r = release.check(load_settings())
    print(json.dumps(r, ensure_ascii=False, indent=2)[:3000])
    return 0 if r["pass"] else 2


def _all(args) -> int:
    from zjnote.qa import judge
    from zjnote.qa import gates
    s = load_settings()
    web = gates.check_web(s)
    gates.write_report(s, web)
    r = judge.run_all(s, limit=args.limit)
    all_pass = bool(r["all_pass"] and web["pass"])
    print(json.dumps({"all_pass": all_pass,
                      "gates": {k: v.get("summary") for k, v in r["gates"].items()},
                      "web": {"pass": web["pass"], "failures": web["failures"]}},
                     ensure_ascii=False, indent=2))
    return 0 if all_pass else 1


def _ui(args) -> int:
    from zjnote.qa import ui as ui_mod
    s = load_settings()
    views = [v.strip() for v in (args.views or "").split(",") if v.strip()] or None
    r = ui_mod.run(s, views=views, port=args.port or None,
                   allow_skip_render=bool(getattr(args, "allow_skip_render", False)))
    out = s.library_root / "notes" / "reports" / "ui_audit.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(ui_mod.report_markdown(r), encoding="utf-8")
    print(json.dumps({"pass": r["pass"], "failures": r["failures"],
                      "skipped": r.get("skipped") or []}, ensure_ascii=False, indent=2))
    print(f"报告：{out}")
    return 0 if r["pass"] else 1


def _reader_gate(args) -> int:
    from zjnote.qa import reader_gate
    s = load_settings()
    ids = [x.strip() for x in (args.ids or "").split(",") if x.strip()] or None
    r = reader_gate.check(s, ids, allow_skip_render=bool(getattr(args, "allow_skip_render", False)),
                          skip_llm_refresh=bool(getattr(args, "fast", False)))
    # 第四十四轮修（门禁假红）：**不要把 JSON 截断到 4000 字符**。
    # 事故：`accept` 用 `out[index("{"):rindex("}")+1]` 解析子进程输出；截断后 JSON 不完整，
    # 解析失败 ⇒ `pass=None` ⇒ 门被判红，而真实结论可能是绿的（老版 `qa reader` 报的就是这个）。
    # 现在：完整报告落文件，stdout 只打**紧凑摘要**（永远合法 JSON）。
    from pathlib import Path as _P
    out = _P(str(s.data_dir)).parent / "data" / "qa" / "reader-gate.json"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"pass": r["pass"], "failures": r["failures"],
                                   "render": r.get("render"), "docs": r["docs"]},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    brief = {"pass": bool(r["pass"]), "failures": list(r["failures"] or [])[:8],
             "docs_n": len(r["docs"] or []), "detail_file": str(out)}
    print(json.dumps(brief, ensure_ascii=False))
    return 0 if r["pass"] else 1
