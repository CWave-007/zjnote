#!/usr/bin/env python3
"""批量修复**碎裂标题**（v1.31.0 / 第三十轮）。**零模型调用。**

用法：
    python3 scripts/fix_titles.py                 # 干跑：只列出会改什么（默认）
    python3 scripts/fix_titles.py --apply         # 真改（先备份 meta.json → meta.json.bak）
    python3 scripts/fix_titles.py --apply --arxiv # 前面都不行时再问 arXiv 要官方标题（联网，可选）
    python3 scripts/fix_titles.py --doc <doc_id>  # 只看/只改一篇

改什么：`papers/<domain>/<pid>/meta.json` 的 `title` + `documents.title`，
并把该篇的 `meta` 检索块重写（`index.index_document(with_pdf=False)`），
保证文献池、检索、分类三处**同一份标题**。

为什么不改主题/摘要/笔记：本脚本只碰标题，**不做任何模型调用**，
所以不会动正文、不会重算分类、不会重生成笔记。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / ".pylibs"), str(ROOT)]

from zjnote.config import load_settings                     # noqa: E402
from zjnote.core import files as F                          # noqa: E402
from zjnote.core import store                               # noqa: E402
from zjnote.ingest import titlefix as TF                    # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _arxiv_title(ax: str) -> str:
    """可选的最后兜底：arXiv 官方标题（公开接口，无 LLM）。失败返回空串。"""
    if not ax:
        return ""
    try:
        import urllib.request
        url = f"http://export.arxiv.org/api/query?id_list={ax}&max_results=1"
        with urllib.request.urlopen(url, timeout=20) as r:
            xml = r.read().decode("utf-8", "replace")
        import re
        m = re.search(r"<entry>.*?<title>(.*?)</title>", xml, re.S)
        if not m:
            return ""
        return " ".join(m.group(1).split())
    except Exception:
        return ""


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真改（默认干跑）")
    _guard.add_allow_real(ap)
    ap.add_argument("--arxiv", action="store_true", help="允许联网取 arXiv 官方标题兜底")
    ap.add_argument("--doc", default="", help="只处理这一篇")
    a = ap.parse_args(argv)
    _guard.gate_write("fix_titles", write=a.apply, allow_real=a.allow_real)

    s = load_settings()
    conn = store.connect(s, readonly=not a.apply)  # dry-run 只读打开
    try:
        rows = list(conn.execute(
            "SELECT doc_id, title, arxiv, pdf_path FROM documents ORDER BY doc_id"))
        todo = []
        for r in rows:
            did = r["doc_id"]
            if a.doc and did != a.doc:
                continue
            cur = str(r["title"] or "")
            if not TF.looks_garbled(cur):
                continue
            pdf = r["pdf_path"] or ""
            title, src = TF.best_title(cur, pdf)
            if src == "keep" and a.arxiv:
                at = _arxiv_title(str(r["arxiv"] or ""))
                if at and not TF.looks_garbled(at):
                    title, src = at, "arxiv"
            todo.append({"doc_id": did, "old": cur, "new": title, "src": src,
                         "arxiv": str(r["arxiv"] or "")})
        if not todo:
            print("[fix_titles] 没有需要修的标题（全部通过碎裂判据）")
            return 0
        print(f"[fix_titles] 待修 {len(todo)} 篇（{'APPLY' if a.apply else 'DRY-RUN'}）")
        for t in todo:
            print(f"\n  {t['doc_id']}  ({t['src']})")
            print(f"    旧: {t['old']!r}")
            print(f"    新: {t['new']!r}")
        if not a.apply:
            print("\n[fix_titles] 干跑结束；确认后加 --apply")
            return 0
        fixed = 0
        for t in todo:
            if t["src"] == "keep" or not t["new"] or t["new"] == t["old"]:
                print(f"  - 跳过（无更好候选）：{t['doc_id']}")
                continue
            dom, pid = F.split_doc_id(t["doc_id"])
            mp = F.paper_dir(s, dom, pid) / "meta.json"
            if not mp.is_file():
                print(f"  ! 缺 meta.json：{mp}")
                continue
            try:
                meta = json.loads(mp.read_text(encoding="utf-8")) or {}
            except Exception as e:                             # noqa: BLE001
                print(f"  ! meta 读不动（{type(e).__name__}）：{mp}")
                continue
            bak = mp.with_suffix(".json.bak")
            if not bak.exists():
                shutil.copy2(mp, bak)
            meta["title"] = t["new"]
            F.atomic_write(mp, json.dumps(meta, ensure_ascii=False, indent=1) + "\n")
            conn.execute("UPDATE documents SET title=? WHERE doc_id=?", (t["new"], t["doc_id"]))
            conn.commit()
            # 检索块里的标题也要跟着改（否则搜索仍命中旧串）；
            # ⚠️ 还必须刷 `documents.meta_json`（DB 里的 meta 快照）——否则 `qa tails` 的 T7
            # 会报"meta_json 快照与 meta.json 不一致"（2026-11-13 实测 13 行，全是本轮改标题的）。
            try:
                from zjnote.rag import index as idx
                idx.ensure_document_row(s, t["doc_id"])
                idx.index_document(s, t["doc_id"], with_pdf=False)
            except Exception as e:                             # noqa: BLE001
                print(f"  ! 重写 meta 块/快照失败（不影响标题）：{type(e).__name__}: {e}")
            fixed += 1
        print(f"\n[fix_titles] 已修 {fixed} 篇（备份 *.meta.json.bak 或 meta.json.bak 保留原值）")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
