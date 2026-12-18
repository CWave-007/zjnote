#!/usr/bin/env python3
"""kb.py —— Library 知识库 CLI 统一入口。

子命令：
  stats         概览统计
  index         重建/更新检索索引（--rebuild 全量）
  search <q>    全文检索（BM25/n-gram）
  ask <q>       带出处 RAG 问答
  cite          引用渲染（--keys --style）
  lint          漂移检查
  dashboard     生成仪表盘（离线静态版）
  serve         启动本地 Web GUI（交互版，含全文检索/AI问答）

用法示例：
  python3 scripts/kb.py stats
  python3 scripts/kb.py search "CPO 封装"
  python3 scripts/kb.py ask "硅光调制器进展"
  python3 scripts/kb.py cite --keys all --style gbt7714

规范真源：docs/2026-10-14-知识库架构规范.md §11。v1.0 冻结。
"""
from __future__ import annotations

import argparse
import sys

import common
import dashboard
import index_build
import lint
import search
import serve as serve_mod
import cite as cite_mod
import ask as ask_mod


def cmd_stats(args) -> int:
    if not common.INDEX_DB.exists():
        print("索引库不存在，请先运行 kb.py index")
        return 1
    import sqlite3
    conn = sqlite3.connect(str(common.INDEX_DB))
    papers = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    domains = conn.execute("SELECT COUNT(DISTINCT domain) FROM papers").fetchone()[0]
    conn.close()
    print(f"论文数: {papers}")
    print(f"领域数: {domains}")
    print(f"索引块数: {chunks}")
    return 0


def cmd_index(args) -> int:
    stats = index_build.build_index(rebuild=args.rebuild, with_embed=not args.no_embed)
    print("索引:", stats)
    return 0


def cmd_search(args) -> int:
    results = search.search(args.query, args.limit)
    if args.json:
        import json
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        if not results:
            print(f"无匹配: {args.query}")
        for r in results:
            pos = (f"p{r['page']}:{r['char_start']}-{r['char_end']}"
                   if r["page"] else f"offset {r['char_start']}-{r['char_end']}")
            print(f"[{r['rank']}] {r['title'] or r['source_path']} @{r['source_path']}#{pos} (score={r['score']})")
            print(f"    {r['text']}")
    return 0


def cmd_ask(args) -> int:
    result = ask_mod.answer(args.query, args.limit, model=args.model)
    if args.json:
        import json
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result["answer"])
        if result["chunks"]:
            print("-" * 60)
            print("引用片段:")
            for c in result["chunks"]:
                pos = f"p{c['page']}" if c["page"] else f"offset {c['char_start']}"
                print(f"  · {c['source_path']} ({pos})")
    return 0


def cmd_cite(args) -> int:
    for line in cite_mod.cite(args.keys, args.style):
        print(line)
    return 0


def cmd_lint(args) -> int:
    issues = lint.lint()
    if args.json:
        import json
        print(json.dumps({"issues": issues}, ensure_ascii=False, indent=2))
    else:
        if not issues:
            print("未发现问题 ✅")
        else:
            print(f"发现 {len(issues)} 个问题:")
            for i in issues:
                print("  " + i)
    return 0 if not issues else 1


def cmd_dashboard(args) -> int:
    return dashboard.main(["-o", args.output])


def cmd_serve(args) -> int:
    return serve_mod.main(["--port", str(args.port), "--host", args.host]
                          + (["--open"] if args.open else []))


def cmd_survey(args) -> int:
    import survey_build
    a = []
    if args.slice:
        a += ["--slice", args.slice]
    else:
        a += ["--all"]
    if args.force:
        a += ["--force"]
    if args.no_llm:
        a += ["--no-llm"]
    if args.dry_run:
        a += ["--dry-run"]
    return survey_build.main(a)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Library 知识库 CLI", prog="kb")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_stats = sub.add_parser("stats", help="概览统计")
    sp_stats.set_defaults(func=cmd_stats)

    sp_index = sub.add_parser("index", help="构建索引")
    sp_index.add_argument("--rebuild", action="store_true")
    sp_index.add_argument("--no-embed", action="store_true")
    sp_index.set_defaults(func=cmd_index)

    sp_search = sub.add_parser("search", help="全文检索")
    sp_search.add_argument("query")
    sp_search.add_argument("--limit", type=int, default=10)
    sp_search.add_argument("--json", action="store_true")
    sp_search.set_defaults(func=cmd_search)

    sp_ask = sub.add_parser("ask", help="RAG 问答")
    sp_ask.add_argument("query")
    sp_ask.add_argument("--limit", type=int, default=5)
    sp_ask.add_argument("--model", default=ask_mod.CHAT_MODEL)
    sp_ask.add_argument("--json", action="store_true")
    sp_ask.set_defaults(func=cmd_ask)

    sp_cite = sub.add_parser("cite", help="引用渲染")
    sp_cite.add_argument("--keys", nargs="+", required=True)
    sp_cite.add_argument("--style", default="gbt7714")
    sp_cite.set_defaults(func=cmd_cite)

    sp_lint = sub.add_parser("lint", help="漂移检查")
    sp_lint.add_argument("--json", action="store_true")
    sp_lint.set_defaults(func=cmd_lint)

    sp_dash = sub.add_parser("dashboard", help="生成仪表盘")
    sp_dash.add_argument("-o", "--output", default=str(common.ROOT / "index" / "dashboard.html"))
    sp_dash.set_defaults(func=cmd_dashboard)

    sp_serve = sub.add_parser("serve", help="启动本地 Web GUI（推荐，见 notes/GUI.md）")
    sp_serve.add_argument("--port", type=int, default=8787)
    sp_serve.add_argument("--host", default="127.0.0.1")
    sp_serve.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    sp_serve.set_defaults(func=cmd_serve)

    sp_surv = sub.add_parser("survey", help="生成领域/主题综述（notes/surveys/，GUI 综述页数据源）")
    sp_surv.add_argument("--slice", help="只生成指定切片（默认 --all）")
    sp_surv.add_argument("--force", action="store_true", help="忽略增量指纹全部重建")
    sp_surv.add_argument("--no-llm", action="store_true", help="纯汇编骨架（离线可跑）")
    sp_surv.add_argument("--dry-run", action="store_true", help="只列切片不写文件")
    sp_surv.set_defaults(func=cmd_survey)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())