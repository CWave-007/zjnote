#!/usr/bin/env python3
"""r48_isolate_probe —— 真库隔离探针（G-ISOLATE 原型，快速指纹版）。

用途：在跑任何可能污染真库的测试/脚本**之前**拍指纹，跑完再比对，任何差异 exit 1。
本轮（P0-6）只做**只读**指纹，绝不写真库；修法（P1-1）执行后用它做验收闸。

快速指纹口径（≤60s，适配 9p/drvfs 挂载）：
  (a) papers/  —— 每 domain 前 3 篇的 paper.pdf/note.md 只取 (size, mtime_ns)，
                  外加全部 meta.json 的 (size, mtime_ns) 摘要 + 前 50 篇 meta.json 的 sha256；
  (b) data/     —— 每个关键目录只给 (文件数, 总字节, max(mtime_ns))；translations/figures
                  再各取最近修改的 20 个文件路径+大小；
  (c) sqlite    —— jobs/chunks/documents/page_layout/notes/survey_runs 的 (count, max(rowid))，
                  llm_calls 只取 max(rowid)（其 COUNT(*) 在 9p 上 21s，且 rowid 单调等价）。

模式：
  --snapshot <path>          拍快照写到 <path>（缺省 .work/r48/evidence/probe-before.json）
  --diff <before> <after>    比对两张快照；有差异（且不在白名单）→ 打印差异并 exit 1

白名单（--allow 追加；相对库根，fnmatch 风格）：默认 .pytest_cache/**、**/__pycache__/**、
  data/index.sqlite-wal、data/index.sqlite-shm、data/logs/**、data/.port、data/.server.pid。
  --allow-diag 把 data/diag/** 加入白名单。

P1-1：核心指纹函数已抽到 `tests/_isolation.py`（供 conftest 会话护栏复用），
本脚本只保留 CLI 与输出格式（输出与 P0-6 逐字一致）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tests._isolation import DEFAULT_WHITELIST, diff, snapshot  # noqa: E402


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="真库隔离探针（快速只读指纹 + 前后比对）")
    ap.add_argument("--snapshot", nargs="?", const="", default=None,
                    help="拍快照；可给输出路径，缺省写 .work/r48/evidence/probe-before.json")
    ap.add_argument("--diff", nargs=2, metavar=("BEFORE", "AFTER"),
                    help="比对两张快照，有差异 exit 1")
    ap.add_argument("--root", default=str(REPO_ROOT), help="库根（默认脚本上一级）")
    ap.add_argument("--db", default=None, help="sqlite 路径（默认 <root>/data/index.sqlite）")
    ap.add_argument("--allow", action="append", default=[], metavar="PREFIX",
                    help="追加白名单前缀（可重复）")
    ap.add_argument("--allow-diag", action="store_true",
                    help="把 data/diag/** 加入白名单")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    db_path = Path(args.db).resolve() if args.db else root / "data" / "index.sqlite"
    whitelist = list(DEFAULT_WHITELIST) + list(args.allow)
    if args.allow_diag:
        whitelist.append("data/diag/**")

    if args.diff:
        return diff(Path(args.diff[0]), Path(args.diff[1]))

    if args.snapshot is not None:
        out_path = Path(args.snapshot) if args.snapshot else \
            root / ".work" / "r48" / "evidence" / "probe-before.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        snap = snapshot(root, db_path, whitelist)
        elapsed = time.time() - t0
        out_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        p = snap.get("papers") or {}
        d = snap.get("data") or {}
        s = snap.get("sqlite") or {}
        print(f"✓ 快照已写：{out_path}（{elapsed:.1f}s）")
        print(f"  papers: 抽样 {p.get('sampled_count', 0)} 文件 / meta {p.get('meta_count', 0)} 篇"
              f"（sha 抽样 {p.get('meta_sha_count', 0)}）")
        data_summary = ", ".join(
            f"{k.split('/')[-1]}={v.get('file_count', 0)}" for k, v in d.items()
        )
        print(f"  data:   {data_summary}")
        print(f"  sqlite: {s.get('table_count', 0)} 表（{db_path}）")
        return 0

    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
