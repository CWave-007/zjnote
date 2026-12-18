"""zjnote 命令行入口。

子命令分组：
  doctor / version                      环境与配置体检
  provider list|check                   多源模型状态
  llm route|ping                        路由表与连通性
  cache stats|ls|rm|purge|export|pin    长期缓存管理（用户可手删）
  cost report|budget                    token 用量与上限
  index build|verify|stats              检索索引
  search / ask                          检索与问答
  paper list|show                       论文池
  survey ...                            综述切片/版本/提案
  notes ...                             用户笔记
  recommend run                         每日推荐
  meta backfill                         元数据受控回填（doc_type/标题清洗/中文元数据）
  qa ...                                质量门（gold set + flash judge）
  serve / desktop                       本地服务 / 桌面窗口
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from zjnote import __version__


def _load_settings():
    """懒导入 settings（B1-13）：`--version` / `--help` / 纯 argparse 路径不拖 `zjnote.config`。

    为什么值得：本机（WSL/9p）上 `zjnote.config` 的导入链（typing/dataclasses/inspect +
    settings_store）实测约 20 ms，而 `--version` 的全部预算只有 150 ms。
    `load_settings` 的**语义**没变（还是每次新建 Settings 对象），只是从"模块导入时绑定"
    变成"首次调用时导入"；对调用方完全透明。
    """
    from zjnote.config import load_settings

    return load_settings()


# ---------------------------------------------------------------------------
# 输出小工具
# ---------------------------------------------------------------------------

def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _table(rows: list[list[str]], headers: list[str]) -> None:
    if not rows:
        print("（空）")
        return
    widths = [len(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(str(c)))
    print("  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print("  ".join(str(c).ljust(widths[i]) for i, c in enumerate(r)))


# ---------------------------------------------------------------------------
# doctor / version
# ---------------------------------------------------------------------------

def cmd_version(args) -> int:
    s = _load_settings()
    print(f"zjnote {__version__}")
    print(f"库根   : {s.library_root}")
    print(f"数据目录: {s.data_dir}")
    return 0


def cmd_doctor(args) -> int:
    # v1.36.0（K2）：`doctor --keys` —— 逐 profile 打印 key 的**尾 4 位 + 来源**（永不打印明文）。
    # 为什么要它：本轮的 key bug 是"界面显示 6eda、运行时用 fdb"这种**静默分叉**，
    # 只有把"到底用了哪把、从哪来的"说出来，才可能被发现。
    if getattr(args, "keys", False):
        import hashlib as _hl
        from zjnote.config import load_settings as _ls, resolve_secret as _rs
        _s = _ls()
        print("api key 体检（只显示尾 4 位与来源；不打印明文）")
        _used = set()
        for _name, _p in (_s.providers or {}).items():
            _ref = str((_p or {}).get("api_key_ref") or "")
            _k = _rs(_ref) or ""
            _src = ("secret" if _ref.startswith("secret:") else
                    "env" if _ref.startswith("env:") else
                    "file" if _ref.startswith("file:") else "plain")
            _fp = _hl.sha256(_k.encode()).hexdigest()[:8] if _k else "-"
            print(f"  {_name:20} ref={_ref:28} tail4={_k[-4:] if _k else '（空）':6} "
                  f"source={_src:6} sha8={_fp}")
            if _k:
                _used.add(_k[-4:])
        for _w in (_s.raw.get("_key_warnings") or []):
            print(f"  ⚠ {_w}")
        for _r in ("translate", "figure_ocr", "ask", "notes_gen"):
            try:
                _rt = _s.route(_r)
                print(f"  路由 {_r:12} → {_rt.get('profile')} / {_rt.get('model')}")
            except Exception:
                pass
        return 0

    from zjnote.core import store
    from zjnote.llm import budget, providers

    s = _load_settings()
    print(f"zjnote {__version__}")
    rows = []
    rows.append(["库根", str(s.library_root), "✓" if s.library_root.is_dir() else "✗ 不存在"])
    rows.append(["数据目录", str(s.data_dir), "✓ 可写" if _writable(s.data_dir) else "✗ 不可写"])
    rows.append(["索引库", str(s.db_path), _file_state(s.db_path)])
    rows.append(["缓存目录", str(s.cache_dir), "✓" if s.cache_dir.exists() else "（未建）"])
    for name in ("papers", "notes", "domains"):
        p = s.library_root / name
        n = len(list(p.iterdir())) if p.is_dir() else 0
        rows.append([f"{name}/", str(p), f"{n} 项"])
    _table(rows, ["项", "路径", "状态"])

    print("\nprovider：")
    prows = []
    for p in providers.list_profiles(s):
        prows.append([p["profile"], "启用" if p["enabled"] else "禁用", p["key_masked"],
                      ",".join(p["models"])[:40]])
    _table(prows, ["profile", "状态", "密钥", "模型"])

    conn = store.connect(s)
    migrated = store.migrate(s, conn)
    st = store.stats(conn)
    b = budget.check(s, conn)
    print(f"\n索引库：documents={st['documents']} chunks={st['chunks']} "
          f"page_layout={st['page_layout']} notes={st['notes']} "
          f"survey_runs={st['survey_runs']} cache={st['llm_cache']}")
    if migrated:
        print(f"迁移已应用：{migrated}")
    print(f"用量：今日 {b['used_today']:,}/{b['daily_cap']:,} token · "
          f"本月 {b['used_month']:,}/{b['monthly_cap']:,} token → "
          f"{'✓ 可用' if b['ok'] else '⚠ ' + b['reason']}")
    if st.get("by_type"):
        print("chunk 分布：" + ", ".join(f"{k}={v}" for k, v in sorted(st["by_type"].items())))
    conn.close()
    return 0


def _writable(p: Path) -> bool:
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


def _file_state(p: Path) -> str:
    if not p.exists():
        return "（未建，首次 index 时创建）"
    return f"{p.stat().st_size / 1024 / 1024:.1f} MB"


# ---------------------------------------------------------------------------
# provider
# ---------------------------------------------------------------------------

def cmd_provider(args) -> int:
    from zjnote.llm import providers

    s = _load_settings()
    if args.provider_cmd == "list":
        _table([[p["profile"], "启用" if p["enabled"] else "禁用", p["label"], p["key_masked"],
                 ",".join(p["models"])] for p in providers.list_profiles(s)],
               ["profile", "状态", "说明", "密钥", "模型"])
        return 0
    if args.provider_cmd == "check":
        names = [args.name] if args.name else [p["profile"] for p in providers.list_profiles(s)]
        rc = 0
        for n in names:
            r = providers.check(s, n, probe_chat=args.chat)
            icon = {"ok": "✓", "disabled": "–", "no_key": "✗", "auth_error": "✗",
                    "unreachable": "✗", "http_error": "✗", "chat_error": "⚠"}.get(r["health"], "?")
            print(f"{icon} {n}: {r['health']} — {r.get('detail','')[:120]}")
            if r.get("models"):
                print(f"   模型: {', '.join(r['models'][:8])}")
            if r.get("chat"):
                c = r["chat"]
                print(f"   chat 探针: {c['model']} → {'OK' if c['ok'] else 'FAIL ' + c['detail'][:120]}")
            if r["health"] != "ok":
                rc = 1
        return rc
    return 2


# ---------------------------------------------------------------------------
# llm
# ---------------------------------------------------------------------------

def cmd_llm(args) -> int:
    from zjnote.llm import providers
    from zjnote.llm.client import LLM, LLMError

    s = _load_settings()
    if args.llm_cmd == "route":
        rows = []
        for task, r in sorted(s.routes.items()):
            rows.append([task, r.get("profile", ""), r.get("model", ""), r.get("thinking", "off"),
                         str(r.get("max_tokens", "")), "是" if r.get("json") else ""])
        _table(rows, ["任务", "profile", "model", "thinking", "max_tokens", "json"])
        return 0
    if args.llm_cmd == "ping":
        r = providers.check(s, args.name or "deepseek-official", probe_chat=True)
        _print(r)
        return 0 if r["health"] == "ok" else 1
    if args.llm_cmd == "echo":
        with LLM(s) as llm:
            try:
                res = llm.chat("echo", [{"role": "user", "content": args.text}],
                               max_tokens=64, thinking="off", use_cache=args.cache)
            except LLMError as e:
                print(f"✗ {e}", file=sys.stderr)
                return 1
        print(f"{res.profile}/{res.model} cached={res.cached} {res.latency_ms}ms "
              f"in={res.tokens_in} out={res.tokens_out} reasoning={res.reasoning_tokens}")
        print(res.text)
        return 0
    return 2


# ---------------------------------------------------------------------------
# cache / cost
# ---------------------------------------------------------------------------


def cmd_figures_prune(args) -> int:
    """删除**孤儿侧车**：页面上已经没有对应图卡时，侧车里的热区没有落脚点。

    为什么必须有这个命令（第六十二轮，用户可见缺陷）：
    实测 QIEO `2609.30914 p7` —— 该页只有表格、没有任何图卡，却留着一份 `p7.zh.json`
    （27 条"图内文字"）。前端拿侧车的 `crop_rect` 与版面 `fig` 求 IoU，找不到卡就永远 <0.95，
    于是这一页一直显示「图区已更新 · 点此重算」；用户点重算也只能算出一份同样无卡可落的侧车。
    规则：**侧车只在"这一页确实有图卡"时才有意义**；没有卡的页把侧车移走（备份到 `.bak`，不删审计痕迹）。
    """
    import json as _json
    from pathlib import Path as _Path

    from zjnote.reading import figures as F
    from zjnote.reading import layout as L

    s = _load_settings()
    root = s.data_dir / "figures"
    files = sorted(root.glob("*/p*.zh.json"))
    if getattr(args, "doc", ""):
        safe = args.doc.replace("/", "__")
        files = [f for f in files if f.parent.name == safe]
    moved = kept = 0
    for f in files:
        try:
            d = _json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        doc_id = d.get("doc_id") or f.parent.name.replace("__", "/")
        page = int(d.get("page") or 0)
        if not page:
            continue
        # 只读**缓存里的版面**（不触发重算）：prune 是清理动作，不该为了判断"有没有卡"
        # 花几分钟重算整页。没有缓存的页一律保留（无法判断 ⇒ 不动）。
        try:
            from zjnote.core import store as _store
            _c = _store.connect(s)
            _row = _c.execute(
                "SELECT blocks_json FROM page_layout WHERE doc_id=? AND page=?",
                (doc_id, page)).fetchone()
            _c.close()
            _raw = (_row[0] if not isinstance(_row, dict) else _row.get("blocks_json")) if _row else None
            if not _raw:
                kept += 1
                continue
            pb = _json.loads(_raw)
        except Exception:
            continue
        cards = [b.get("fig") for b in pb.get("blocks") or []
                 if (b.get("fig") or {}).get("idx") is not None]
        if cards:
            kept += 1
            continue
        bak = f.parent / (f.name + ".bak")
        try:
            f.replace(bak)
            moved += 1
            print(f"  孤儿侧车已移走: {doc_id} p{page} → {bak.name}", flush=True)
        except Exception as e:                               # noqa: BLE001
            print(f"  移走失败 {doc_id} p{page}: {type(e).__name__}: {e}", flush=True)
    print(f"figures prune: 移走 {moved} / 保留 {kept}")
    return 0


def cmd_figures(args) -> int:
    """图内文字 sidecar 的批处理（v1.16.0，R14-P2）。

    `refresh` 会按**当前算法**重算 sidecar（OCR 定位、吸附版本升级后必须重算）。
    LLM 部分走长期缓存：已算过的页**不花钱、不联网**，只重跑本地的 OCR/匹配。
    """
    import json as _json
    from pathlib import Path as _Path

    from zjnote.llm.client import LLM
    from zjnote.reading import figures as F

    s = _load_settings()
    root = s.data_dir / "figures"
    files = sorted(root.glob("*/p*.zh.json"))
    if getattr(args, "doc", ""):
        safe = args.doc.replace("/", "__")
        files = [f for f in files if f.parent.name == safe]
    if getattr(args, "limit", 0):
        files = files[: int(args.limit)]
    # v1.28.0（第六十八轮）：**没有侧车的页也要补建**。
    # 旧实现只遍历已存在的 `p*.zh.json` ⇒ "之前没有卡、现在有了卡"的页永远不会有侧车
    # （实测 PipeDRAM p11：按图区兜底建出 2 张卡后，该页**完全没有侧车**，热区/翻译全缺）。
    if getattr(args, "doc", ""):
        try:
            import json as _json2
            from zjnote.core import store as _st2
            from zjnote.reading import layout as _L2
            _safe = args.doc.replace("/", "__")
            _have = {int(f.name[1:].split(".")[0]) for f in files
                     if f.name.startswith("p") and f.name[1:].split(".")[0].isdigit()}
            _c2 = _st2.connect(s)
            _rows2 = _c2.execute("SELECT page FROM page_layout WHERE doc_id=? ORDER BY page",
                                 (args.doc,)).fetchall()
            _c2.close()
            _added = 0
            for _r2 in _rows2:
                _pg2 = int(_r2[0] if not isinstance(_r2, dict) else _r2["page"])
                if _pg2 in _have:
                    continue
                try:
                    _pb2 = _L2.page_blocks(s, args.doc, _pg2) or {}
                except Exception:
                    continue
                _hasfig = any((b.get("fig") or {}).get("idx") is not None
                              for b in _pb2.get("blocks") or [])
                if not _hasfig:
                    continue
                try:
                    F.analyze_page(s, LLM(s), args.doc, _pg2, target="zh", force=True)
                    _added += 1
                    print(f"  {args.doc} p{_pg2}: 补建侧车（该页原有卡无侧车）", flush=True)
                except Exception as _e2:                       # noqa: BLE001
                    print(f"  {args.doc} p{_pg2}: 补建失败 {type(_e2).__name__}: {_e2}", flush=True)
            if _added:
                files = sorted(root.glob("*/p*.zh.json"))
                files = [f for f in files if f.parent.name == _safe]
        except Exception:
            pass
    # ===== 第四十四轮 A5k：**预算耗尽时拒绝重算**（否则会把已有译文冲掉）=====
    # 现场（2026-11-25）：当日 token 预算用尽后仍跑 `figures refresh --force`，
    # `analyze_page(force=True)` 绕开 LLM 缓存去调用模型、调用失败 ⇒ 侧车被写成
    # `stage=recognized` + 空译文，**1,054 页**的图内文字译文被冲掉（6,139 条 prose）。
    # 规则：重算前先看预算，超了就直接退出、一个文件都不碰。
    try:
        from zjnote.core import store as _store_b
        from zjnote.llm import budget as _budget_b
        _bc = _store_b.connect(s)
        try:
            _chk = _budget_b.check(s, _bc)
        finally:
            _bc.close()
        if not _chk.get("ok", True):
            print(f"figure sidecar: **拒绝重算** —— {_chk.get('reason') or '预算已用尽'}；"
                  f"现有侧车保持不动（避免把已有译文冲掉）")
            return 2
    except Exception:
        pass
    llm = LLM(s)
    done = failed = skipped = 0
    for f in files:
        try:
            d = _json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            failed += 1
            continue
        doc_id = d.get("doc_id") or f.parent.name.replace("__", "/")
        page = int(d.get("page") or 0)
        if not page:
            failed += 1
            continue
        # v1.28.0（第六十一轮）：**新鲜度必须按当前版面判**，不能只看 snap_version。
        # 签名里还含图区 rect 与版面 fig rect；几何规则一改，侧车就与图卡错位
        # （实测 SCORAS p11 的 IoU 只有 0.717），旧实现却因为版本号没变而"跳过"。
        if (not getattr(args, "force", False)) and F.sidecar_fresh(s, doc_id, page, d):
            # 新鲜度过了也要**顺手把 manifest/计数刷一遍**（`renderable()` 口径变过：
            # 补上前端的两条过滤后，旧 sidecar 里的 texts_renderable 会偏大）。
            try:
                # 顺带补打"合并框"标记（口径变了也能在旧侧车上生效，无需重跑 OCR）
                try:
                    F.mark_merged_texts(s, doc_id, page, d.get("regions") or [])
                except Exception:
                    pass
                if F.refresh_manifest_only(s, doc_id, page, d):
                    print(f"  {doc_id} p{page}: manifest/计数已刷新（未重跑 OCR）", flush=True)
            except Exception:
                pass
            skipped += 1
            continue
        try:
            res = F.analyze_page(s, llm, doc_id, page, target=d.get("target") or "zh", force=True)
            st = [r.get("snap_stats") or {} for r in res.get("regions") or []]
            prec = sum(int(x.get("precise") or 0) for x in st)
            tot = sum(int(x.get("texts") or 0) for x in st)
            print(f"  {doc_id} p{page}: 精确 {prec}/{tot}", flush=True)
            done += 1
        except Exception as e:
            print(f"  {doc_id} p{page}: 失败 {type(e).__name__}: {e}", flush=True)
            failed += 1
    print(f"figure sidecar: 重算 {done} / 跳过 {skipped} / 失败 {failed}（snap_version={F._SNAP_VERSION}）")
    return 0 if not failed else 1


def cmd_cache(args) -> int:
    from zjnote.core import store
    from zjnote.llm import budget as budget_mod
    from zjnote.llm import cache as cache_mod

    s = _load_settings()
    conn = store.connect(s)
    store.migrate(s, conn)
    c = cache_mod.Cache(s, conn)
    try:
        if args.cache_cmd == "stats":
            st = c.stats()
            print(f"条目 {st['entries']} / {cache_mod.human_bytes(st['bytes'])} / "
                  f"命中 {st['hits']} 次 / 缓存 token {st['tokens_total']:,}")
            _table([[t["task"], t["entries"], cache_mod.human_bytes(t["bytes"]), t["hits"],
                     t["tokens_in"], t["tokens_out"]]
                    for t in st["by_task"]],
                   ["任务", "条目", "体积", "命中", "in_tok", "out_tok"])
        elif args.cache_cmd == "ls":
            _table([[r["key"][:12], r["task"], r["model"], cache_mod.human_bytes(r["bytes"] or 0),
                     r["hits"], "★" if r["pinned"] else "", r["created_at"]]
                    for r in c.ls(task=args.task, limit=args.limit)],
                   ["key", "任务", "模型", "体积", "命中", "pin", "创建"])
        elif args.cache_cmd == "rm":
            ok = c.rm(args.key)
            print("已删除" if ok else "未找到该 key")
            return 0 if ok else 1
        elif args.cache_cmd == "purge":
            if not (args.task or args.profile or args.older_than or args.all):
                print("需指定 --task / --profile / --older-than / --all（防误删）", file=sys.stderr)
                return 2
            n = c.purge(task=args.task, profile=args.profile,
                        older_than_days=args.older_than,
                        include_pinned=args.all or args.include_pinned)
            print(f"已清除 {n} 条（受 pin 保护的条目默认保留；--include-pinned 可强制）")
        elif args.cache_cmd == "pin":
            print("已更新" if c.pin(args.key, not args.unpin) else "未找到该 key")
        elif args.cache_cmd == "export":
            n = c.export(Path(args.out))
            print(f"已导出 {n} 条 → {args.out}")
        elif args.cache_cmd == "calls":
            _table([[r["at"], r["task"], r["model"], "hit" if r["cached"] else "miss",
                     r["latency_ms"], r["tokens_in"], r["tokens_out"]]
                    for r in conn.execute(
                        "SELECT * FROM llm_calls ORDER BY call_id DESC LIMIT ?", (args.limit,))],
                   ["时间", "任务", "模型", "缓存", "ms", "in", "out"])
        return 0
    finally:
        conn.close()
        _ = budget_mod  # 保持导入用于类型提示


def cmd_cost(args) -> int:
    from zjnote.core import store
    from zjnote.llm import budget

    s = _load_settings()
    conn = store.connect(s)
    store.migrate(s, conn)
    try:
        if args.cost_cmd == "report":
            r = budget.report(conn, days=args.days)
            print(f"自 {r['since']} 起：调用 {r['calls']} 次（命中缓存 {r['cached']} 次），"
                  f"合计 {r['tokens_total']:,} token（in {r['tokens_in']:,} / out {r['tokens_out']:,}）")
            _table([[t["task"], t["calls"], t["cached"], t["tokens_in"], t["tokens_out"],
                     t["tokens_total"], t["avg_latency_ms"]] for t in r["by_task"]],
                   ["任务", "调用", "命中", "in_tok", "out_tok", "合计", "均延迟ms"])
        else:
            b = budget.check(s, conn)
            print(json.dumps(b, ensure_ascii=False, indent=2))
        return 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def cmd_demo(args) -> int:
    """`zjnote demo reproduce`：固定样例跑通并可对比（v1.14.0 P3）。"""
    import json as _json
    from pathlib import Path as _P
    from zjnote.qa import reproduce as _rep
    s = _load_settings()
    docs = [x.strip() for x in (getattr(args, "docs", "") or "").split(",") if x.strip()] or None
    runs = []
    for i in range(max(1, int(getattr(args, "runs", 1)))):
        r = _rep.reproduce(s, label=getattr(args, "label", ""), docs=docs,
                           with_steps=bool(getattr(args, "with_steps", False)))
        runs.append(r)
        print(f"[demo] run {i+1}: {_json.dumps(r['metrics'], ensure_ascii=False)}", flush=True)
    out = {"version": getattr(__import__("zjnote"), "__version__", "dev"),
           "runs": runs, "compare": _rep.compare(runs)}
    dst = _P(getattr(args, "out", "") or "data/qa/repro-latest.json")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(_json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(_json.dumps(out["compare"], ensure_ascii=False, indent=2))
    return 0


def cmd_translate(args) -> int:
    """`zjnote translate all|stale`（v1.47.0 / B3-03 / MC05-H6）。

    · `translate all --doc ID`：**整篇翻译**入口，顺序不变量 = 建表 → 翻译 → 自动补译
      （与导入同步路径/增强任务/批量共用 `import_.translate_all_pages`，不另写一套）。
    · `translate stale`：术语 stale 页补译。**默认 dry-run（零字节写出）**；
      只有显式 `--apply` 才重译，且先落审计 `data/audit/translate-stale-*.jsonl`
      （before/after 可回滚；审计打不开就一页都不改）。
    """
    sub = str(getattr(args, "translate_cmd", "") or "")
    s = _load_settings()
    if sub == "all":
        from zjnote.ingest import import_ as imp
        pages = []
        for tok in str(getattr(args, "pages", "") or "").replace("，", ",").split(","):
            tok = tok.strip()
            if tok:
                try:
                    pages.append(int(tok))
                except ValueError:  # r48-silent-ok: 非法页码忽略（其余页码照翻，不中断整篇）
                    pass
        r = imp.translate_all_pages(s, str(args.doc), target=str(args.target or "zh"),
                                    pages=pages or None)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if not r.get("failed_pages") else 1

    # ---- stale ----
    apply = bool(getattr(args, "apply", False))
    if apply and bool(getattr(args, "dry_run", False)):
        print("✗ --apply 与 --dry-run 不能同时给（默认就是 dry-run；真要写只给 --apply）",
              file=sys.stderr)
        return 2
    from zjnote.reading import docterms as dt
    only = str(getattr(args, "doc", "") or "")
    limit = int(getattr(args, "limit", 0) or 0)
    scan = dt.stale_docs(s, limit=limit, only_doc=only)
    out: dict = {"mode": "apply" if apply else "dry-run", **scan}
    if not apply:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if not scan.get("docs"):
        out.update({"retranslated": 0, "failed": 0, "stale_left": 0,
                    "audit": "", "ok": True})
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    from zjnote.llm.client import LLM
    rows: list[dict] = []
    retranslated = failed = left = 0
    audit = ""
    with LLM(s) as llm:
        for item in scan["docs"]:
            r = dt.retranslate_stale(s, llm, item["doc_id"], limit=limit,
                                     target=str(args.target or "zh"),
                                     audit_dir=s.data_dir)
            rows.append(r)
            retranslated += int(r.get("retranslated") or 0)
            failed += int(r.get("failed") or 0)
            left += int(r.get("stale_left") or 0)
            audit = audit or str(r.get("audit") or "")
    out.update({"rows": rows, "retranslated": retranslated, "failed": failed,
                "stale_left": left, "audit": audit,
                "ok": failed == 0 and left == 0})
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if (failed == 0 and left == 0) else 1


def cmd_meta(args) -> int:
    """`zjnote meta backfill`：受控回填 `doc_type`/`meta_status` + 清洗异常标题 + 补中文元数据。

    两档语义（task-49 红线）：
      · **默认/--dry-run**：只读规划并打印"将改哪些字段"，**零字节写出**（真库只允许这一档）；
      · **--apply**：真写 `meta.json` + `documents` 行，先落审计
        `data/audit/meta-backfill-*.jsonl`（before/after，可回滚）；审计打不开就整批中止。
    """
    from zjnote.ingest import metadata as meta_mod

    apply = bool(getattr(args, "apply", False))
    if apply and bool(getattr(args, "dry_run", False)):
        print("✗ --apply 与 --dry-run 不能同时给（默认就是 dry-run；真要写只给 --apply）",
              file=sys.stderr)
        return 2
    s = _load_settings()
    r = meta_mod.backfill(s, apply=apply, limit=int(getattr(args, "limit", 0) or 0),
                          only_doc=str(getattr(args, "doc", "") or ""))
    if bool(getattr(args, "json", False)):
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(meta_mod.format_summary(r))
    if apply and not r.get("ok"):
        return 1
    return 0


# ---------------------------------------------------------------------------
# 重子命令组：按需懒加载（B1-13）
#
# 为什么（实测见 `.work/r50/analysis/b1-13-cli-lazy.md`）：这些模块的 `register()` 在
# `build_parser()` 里**全部 eager 导入**，本机（WSL/9p）每个模块导入约 10–25 ms，
# 10 个加起来 ≈ 250–300 ms —— 即使只跑 `zjnote --version` 也要付。B1-13 把它们改成：
#
#   1. 默认只挂**轻量占位子命令**（名字 + help 字符串），`zjnote --help` / 用法行 /
#      非法命令报错里的候选列表与旧版**逐字一致**（占位只声明，不 import）；
#   2. 真正要执行某个组时，`main()` 按首个非选项参数只导入**那一个**模块并真实注册；
#   3. 占位表与真实 `register()` 的一致性由 `tests/test_round50_cli_lazy.py` 钉住
#      （help 文案/顺序/模块归属逐项对照），防止表漂移。
#
# ⚠️ 改这张表 = 改 `zjnote --help` 输出，必须同步跑该测试。
_LAZY_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("zjnote.core.cli", (("cite", "引用渲染（GB/T 7714 / BibTeX / IEEE / APA）"),
                         ("bib", "导出 bib/domains/<domain>.bib（复用 v0.1 export_bib）"))),
    ("zjnote.rag.cli", (("index", "检索索引 build/verify/stats"),
                        ("search", "全文检索"),
                        ("ask", "带引用核验的问答"))),
    ("zjnote.ingest.cli", (("ingest", "入库与库健康度"),)),
    ("zjnote.survey.cli", (("survey", "综述：切片 / 编译 / 版本 / 提案 / 建议"),)),
    ("zjnote.notes.cli", (("notes", "用户笔记"),)),
    ("zjnote.reading.cli", (("reading", "版面 / 翻译 / 图译 / 定位"),)),
    ("zjnote.recommend.cli", (("recommend", "每日推荐与画像"),)),
    ("zjnote.qa.cli", (("qa", "质量门（gold set + flash 评审）"),)),
    ("zjnote.api.cli", (("serve", "启动本地 Web 工作台"),
                        ("desktop", "以桌面窗口启动（pywebview）"),
                        ("api", "导出 OpenAPI 契约"))),
    ("zjnote.collect", (("collections", "手动分类：新建/改名/加文章/迁移旧分类/写综述"),)),
)

_ALL_COMMAND_MODULES: tuple[str, ...] = tuple(mod for mod, _ in _LAZY_GROUPS)
_CMD_MODULE: dict[str, str] = {cmd: mod for mod, cmds in _LAZY_GROUPS for cmd, _ in cmds}


class CommandImportError(RuntimeError):
    """子命令模块懒加载失败。

    B1-13 红线：懒导入失败必须**显式报错**（点名模块 + 原因），既不静默丢子命令，
    也不退化成 `NameError`/`argparse` 的"未知命令"。
    """


def _import_and_register(sub, mod: str) -> None:
    """真实注册一个重子命令组；任何失败都转成显式 `CommandImportError`。"""
    import importlib

    try:
        m = importlib.import_module(mod)
    except Exception as e:  # noqa: BLE001 - 统一转成显式错误
        raise CommandImportError(
            f"子命令模块 {mod} 加载失败：{type(e).__name__}: {e}") from e
    register = getattr(m, "register", None)
    if not callable(register):
        raise CommandImportError(f"子命令模块 {mod} 缺少 register()（注册约定被破坏）")
    try:
        register(sub)
    except Exception as e:  # noqa: BLE001 - 注册期失败同样必须显式
        raise CommandImportError(
            f"子命令注册失败 {mod}: {type(e).__name__}: {e}") from e


def _materialize_for(argv) -> set[str]:
    """从 argv 推出"要真实注册的模块集合"（首个非选项参数即顶层子命令）。

    `--version` / `--help` / 本文件内的轻量子命令 → 空集（不导入任何重模块）；
    `zjnote qa ...` → 只导入 `zjnote.qa.cli`；未知命令 → 空集（交给 argparse 报错，
    候选列表来自占位表，与旧版逐字一致）。
    """
    for tok in argv:
        if tok == "--":
            break
        if tok.startswith("-"):
            continue
        mod = _CMD_MODULE.get(tok)
        return {mod} if mod else set()
    return set()


def build_parser(materialize=None) -> argparse.ArgumentParser:
    """构造 CLI 解析器（B1-13：默认只做轻量声明，重子命令组用占位 + 按需物化）。

    materialize:
      · `None`（默认）→ **全量真实注册**，与 v1.46.0 旧行为一致（兼容外部直接调用者）；
      · 模块名集合 → 只真实注册这些模块，其余挂占位（`main()` 走这条，--version 路径零重导入）。
    """
    p = argparse.ArgumentParser(prog="zjnote", description="本地优先的科研阅读与问答工作台")
    p.add_argument("--version", action="version", version=f"zjnote {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    _d = sub.add_parser("doctor", help="环境体检")
    _d.add_argument("--keys", action="store_true", help="只看 api key（尾4/来源），不打印明文")
    _d.set_defaults(func=cmd_doctor)

    dm = sub.add_parser("demo", help="固定样例复现（可复制性验收）")
    dms = dm.add_subparsers(dest="demo_cmd", required=True)
    rp = dms.add_parser("reproduce", help="跑 5 篇样例的 版面→翻译→图译 并落 run.json")
    rp.add_argument("--runs", type=int, default=1, help="重复几次（报均值/极差）")
    rp.add_argument("--label", default="", help="给这次运行起名（如 nanhu）")
    rp.add_argument("--docs", default="", help="逗号分隔覆盖样例集")
    rp.add_argument("--with-steps", action="store_true",
                    help="额外跑 ask / recommend / survey 三步（ask 会调用 LLM，耗时+计费）")
    rp.add_argument("--out", default="data/qa/repro-latest.json")
    rp.set_defaults(func=cmd_demo)
    sub.add_parser("version", help="版本与路径").set_defaults(func=cmd_version)

    sp = sub.add_parser("provider", help="多源模型状态")
    sps = sp.add_subparsers(dest="provider_cmd", required=True)
    sps.add_parser("list").set_defaults(func=cmd_provider)
    c = sps.add_parser("check")
    c.add_argument("name", nargs="?")
    c.add_argument("--chat", action="store_true", help="附带一次最小 chat 探针")
    c.set_defaults(func=cmd_provider)

    sp = sub.add_parser("llm", help="路由与连通性")
    sps = sp.add_subparsers(dest="llm_cmd", required=True)
    sps.add_parser("route").set_defaults(func=cmd_llm)
    pn = sps.add_parser("ping")
    pn.add_argument("name", nargs="?")
    pn.set_defaults(func=cmd_llm)
    ec = sps.add_parser("echo")
    ec.add_argument("text", nargs="?", default="回复两个字：可用")
    ec.add_argument("--cache", action="store_true", help="启用缓存（用于验证命中）")
    ec.set_defaults(func=cmd_llm)

    fg = sub.add_parser("figures", help="图内文字 sidecar（重算/诊断）")
    fgs = fg.add_subparsers(dest="figures_cmd", required=True)
    fr = fgs.add_parser("refresh", help="按当前算法重算 sidecar（LLM 走缓存，不花钱）")
    fr.add_argument("--doc", default="", help="只处理某篇（doc_id）")
    fr.add_argument("--limit", type=int, default=0, help="只处理前 N 个")
    fr.add_argument("--force", action="store_true", help="即使版本一致也重算")
    fr.set_defaults(func=cmd_figures)
    fp = fgs.add_parser("prune", help="移走孤儿侧车（页面上已无图卡）")
    fp.add_argument("--doc", default="", help="只处理某篇（doc_id）")
    fp.set_defaults(func=cmd_figures_prune)

    sp = sub.add_parser("cache", help="长期缓存管理")
    sps = sp.add_subparsers(dest="cache_cmd", required=True)
    sps.add_parser("stats").set_defaults(func=cmd_cache)
    cl = sps.add_parser("ls")
    cl.add_argument("--task")
    cl.add_argument("--limit", type=int, default=30)
    cl.set_defaults(func=cmd_cache)
    cr = sps.add_parser("rm")
    cr.add_argument("key")
    cr.set_defaults(func=cmd_cache)
    cp = sps.add_parser("purge")
    cp.add_argument("--task")
    cp.add_argument("--profile")
    cp.add_argument("--older-than", type=int, dest="older_than")
    cp.add_argument("--all", action="store_true")
    cp.add_argument("--include-pinned", action="store_true")
    cp.set_defaults(func=cmd_cache)
    cpin = sps.add_parser("pin")
    cpin.add_argument("key")
    cpin.add_argument("--unpin", action="store_true")
    cpin.set_defaults(func=cmd_cache)
    ce = sps.add_parser("export")
    ce.add_argument("--out", default="data/cache-export.jsonl")
    ce.set_defaults(func=cmd_cache)
    cc = sps.add_parser("calls")
    cc.add_argument("--limit", type=int, default=30)
    cc.set_defaults(func=cmd_cache)

    mt = sub.add_parser("meta", help="元数据回填（受控；默认 dry-run）")
    mts = mt.add_subparsers(dest="meta_cmd", required=True)
    mb = mts.add_parser("backfill",
                        help="回填 doc_type/meta_status + 清洗异常标题 + 补中文元数据")
    mb.add_argument("--dry-run", action="store_true",
                    help="只打印将改字段（**默认行为**；真库只允许这一档）")
    mb.add_argument("--apply", action="store_true",
                    help="真写 meta.json + DB（先落审计 data/audit/meta-backfill-*.jsonl）")
    mb.add_argument("--limit", type=int, default=0, help="最多改 N 篇（dry-run 同口径截断）")
    mb.add_argument("--doc", default="", help="只处理这一篇（doc_id）")
    mb.add_argument("--json", action="store_true", help="机读输出")
    mb.set_defaults(func=cmd_meta)

    # v1.47.0（B3-03）：整篇翻译 / 术语 stale 补译（顺序不变量 + 自动补译的执行入口）
    tp = sub.add_parser("translate", help="整篇翻译（先建术语表）与 stale 页补译")
    tps = tp.add_subparsers(dest="translate_cmd", required=True)
    ta = tps.add_parser("all", help="整篇翻译：建表 → 翻译（terms_wait）→ 自动补译 stale 页")
    ta.add_argument("--doc", required=True, help="doc_id（domain/pid）")
    ta.add_argument("--target", default="zh")
    ta.add_argument("--pages", default="", help="逗号分隔页码（缺省=整篇）")
    ta.set_defaults(func=cmd_translate)
    ts = tps.add_parser("stale", help="术语 stale 页补译（**默认 dry-run**，--apply 才写）")
    ts.add_argument("--dry-run", action="store_true",
                    help="只列出应补译的文档/页（**默认行为**，零字节写出）")
    ts.add_argument("--apply", action="store_true",
                    help="真重译 stale 页（先落审计 data/audit/translate-stale-*.jsonl）")
    ts.add_argument("--doc", default="", help="只处理这一篇（doc_id）")
    ts.add_argument("--limit", type=int, default=0, help="每篇最多处理 N 页（0=全部）")
    ts.add_argument("--target", default="zh")
    ts.set_defaults(func=cmd_translate)

    sp = sub.add_parser("cost", help="token 用量与上限")
    sps = sp.add_subparsers(dest="cost_cmd", required=True)
    cr = sps.add_parser("report")
    cr.add_argument("--days", type=int, default=30)
    cr.set_defaults(func=cmd_cost)
    sps.add_parser("budget").set_defaults(func=cmd_cost)

    _register_extra(sub, materialize=materialize)
    return p


def _register_extra(sub, materialize=None) -> None:
    """注册依赖较重的子命令组（B1-13：默认只挂占位，真正要跑时才导入）。

    模块归属 / 注册顺序 / help 文案见 `_LAZY_GROUPS`；`materialize=None` 表示全量真实注册。
    """
    want = set(_ALL_COMMAND_MODULES) if materialize is None else set(materialize)
    for mod, cmds in _LAZY_GROUPS:
        if mod in want:
            _import_and_register(sub, mod)          # 失败 → CommandImportError（显式）
            continue
        # 占位：只声明名字 + help，不 import 模块。让 `zjnote --help`、用法行、
        # 非法命令的候选列表与旧版逐字一致，同时零导入成本。
        for name, help_ in cmds:
            sub.add_parser(name, help=help_)


def main(argv=None) -> int:
    argv = list(sys.argv[1:]) if argv is None else list(argv)
    try:
        parser = build_parser(materialize=_materialize_for(argv))
    except CommandImportError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        return 130
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        from zjnote.config import redact
        print(f"✗ {redact(msg)}", file=sys.stderr)
        if "--debug" in (argv or sys.argv) or True:
            import traceback
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
