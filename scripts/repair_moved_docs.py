"""repair_moved_docs.py —— 修"目录搬了、库里没搬"的文献（第四十五轮 P2 事故善后）。

## 现场

手动改分类（`classify.set_manual` → `relocate.move_paper`）在并发写库时，
`database is locked` 让"索引更新"失败，而**目录已经改名**。结果：
- `documents.pdf_path` 仍指向旧路径（已不存在）⇒ 阅读器报「论文不存在: old/doc_id」；
- 新的 `papers/<new_domain>/<pid>` 目录**完整存在**（pdf 元数据、note、侧车都在）。

旧版 `move_paper` 没有回滚，`set_manual` 又吞掉了失败，于是留下这种"半套"状态。

## 做什么

扫描 `documents` 里 **pdf_path 不存在** 的行，找"同一 pid 在别的 domain 下有目录"的唯一候选，
把索引补完（`documents/chunks/page_layout/page_tables/doc_tax/collection_docs/notes`
全部改指新 doc_id）+ `meta.json.domain` + `data/figures|translations` 侧车目录。
**默认 dry-run**，`--apply` 才写。

## 用法

    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/repair_moved_docs.py [--apply]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                        # noqa: E402
from zjnote.core import files as F                             # noqa: E402
from zjnote.core import store                                  # noqa: E402
from zjnote.ingest import relocate as rel                      # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    _guard.add_allow_real(ap)
    a = ap.parse_args(argv)

    # P1-9b：写真实库需 --allow-real（默认 dry-run 只列影响面）
    settings = _guard.settings_for_script("repair_moved_docs", write=a.apply,
                                          allow_real=a.allow_real)
    conn = store.connect(settings, readonly=not a.apply)  # dry-run 只读打开
    rows = conn.execute("SELECT doc_id, domain, pdf_path FROM documents").fetchall()
    conn.close()
    broken = []
    for r in rows:
        path = Path(str(r["pdf_path"] or ""))
        if path.is_file():
            continue
        dom, pid = F.split_doc_id(str(r["doc_id"]))
        cands = [d for d in (settings.papers_dir.iterdir() if settings.papers_dir.is_dir() else [])
                 if d.is_dir() and d.name != dom and (d / pid / "paper.pdf").is_file()]
        broken.append({"doc_id": r["doc_id"], "missing": str(path),
                       "candidates": [c.name for c in cands]})

    print(f"pdf_path 不存在的文献：{len(broken)}")
    fixed = 0
    for b in broken:
        print(f"  - {b['doc_id']}\n      缺失: {b['missing']}\n      候选: {b['candidates']}")
        if len(b["candidates"]) != 1:
            continue
        dom, pid = F.split_doc_id(b["doc_id"])
        new_dom = b["candidates"][0]
        new_id = F.doc_id(new_dom, pid)
        src = F.paper_dir(settings, dom, pid)
        dst = F.paper_dir(settings, new_dom, pid)
        print(f"      → 补完迁移: {b['doc_id']} → {new_id}（dst 已存在，只补索引/meta/侧车）")
        if not a.apply:
            continue
        try:
            rel._db_move(settings, b["doc_id"], new_id, new_dom, src, dst)
        except Exception as e:                                  # noqa: BLE001
            print(f"      !! 索引更新失败: {type(e).__name__}: {e}")
            continue
        mp = dst / "meta.json"
        try:
            meta = json.loads(mp.read_text(encoding="utf-8")) or {}
            meta["domain"] = new_dom
            mp.write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        except Exception:
            pass
        for base in ("figures", "translations"):
            a_dir = Path(settings.data_dir) / base / b["doc_id"].replace("/", "__")
            n_dir = Path(settings.data_dir) / base / new_id.replace("/", "__")
            if a_dir.is_dir() and not n_dir.exists():
                try:
                    a_dir.rename(n_dir)
                except Exception:
                    pass
        fixed += 1
    print(f"[修复] 补完 {fixed} 篇" if a.apply else f"[dry-run] 可补完 {len([b for b in broken if len(b['candidates'])==1])} 篇")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
