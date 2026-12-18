#!/usr/bin/env python3
"""v1.53.0：demo 数据修复（受控、幂等、先备份）。

修什么：
  1) 三篇 demo 的 meta/note/ref 规范化（Qwen title/year/bibkey；DeepSeek year/bibkey）——
     把 `sync_demo` 只在 demo 副本打的补丁同步到开发真库，避免"开发目录与包不一致"；
  2) 译文侧车：已 carry 回 target 的块清掉 error/pending/failed，stats/partial/complete 重算
     （Qwen p4 的 600s 冷却污染）；
  3) 清掉 0 区域/0 文本的空图卡侧车（Qwen p12/p36 自动生成）。

用法：python3 scripts/v153_repair_demo_data.py [--apply] [--roots . opensource/offline/demo]
不带 --apply 只打印计划；写前把受影响文件备份到 .work/v153/backup/repair-<ts>/。
"""
from __future__ import annotations
import argparse, importlib.util, json, shutil, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from zjnote.reading import translate as _tr  # noqa: E402

SPEC = importlib.util.spec_from_file_location("sync_demo", ROOT / "opensource/offline/demo/sync_demo.py")
_mod = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(_mod)
PAPERS = _mod.PAPERS


def _docid(spec): return f"{spec['domain']}/{spec['paper_id']}"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-real", action="store_true")
    ap.add_argument("--roots", nargs="*", default=[str(ROOT), str(ROOT / "opensource/offline/demo")])
    a = ap.parse_args(argv)
    ts = time.strftime("%Y%m%d-%H%M%S")
    bdir = ROOT / ".work/v153/backup" / f"repair-{ts}"
    log = {"ts": ts, "apply": bool(a.apply), "changes": []}

    def backup(p: Path):
        if not p.is_file(): return
        rel = p.relative_to(ROOT) if str(p).startswith(str(ROOT)) else p.name
        dst = bdir / str(rel).replace("/", "__").replace("\\", "__")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists(): shutil.copy2(p, dst)

    def note(change):
        log["changes"].append(change)
        print(("APPLY " if a.apply else "PLAN  ") + json.dumps(change, ensure_ascii=False)[:240])

    for root_s in a.roots:
        root = Path(root_s).resolve()
        if not (root / "papers").is_dir():
            print("skip (no papers/):", root); continue
        for spec in PAPERS:
            doc = _docid(spec); base = root / "papers" / doc
            if not base.is_dir():
                continue
            # 1) meta / note / ref
            for fn, patch, kind in [("meta.json", spec.get("meta_patch"), "meta"),
                                    ("ref.bib", spec.get("bib_patch"), "bib"),
                                    ("note.md", spec.get("note_patch"), "note")]:
                if not patch: continue
                p = base / fn
                if not p.is_file(): continue
                before = p.read_text(encoding="utf-8")
                tmp = p.with_name(p.name + ".v153tmp")
                try:
                    if kind == "meta": _mod.patch_meta(p, tmp, spec)
                    elif kind == "bib": _mod.patch_bib(p, tmp, patch)
                    else: _mod.patch_note(p, tmp, patch)
                    after = tmp.read_text(encoding="utf-8")
                except Exception as e:
                    print("FAIL", root, doc, fn, e); tmp.unlink(missing_ok=True); continue
                if after != before:
                    note({"root": str(root), "doc": doc, "file": fn, "kind": kind})
                    if a.apply:
                        backup(p); p.write_text(after, encoding="utf-8")
                tmp.unlink(missing_ok=True)
            # 2) translation sidecars
            tdir = root / "data/translations" / doc.replace("/", "__")
            for f in sorted(tdir.glob("p*.json")) if tdir.is_dir() else []:
                try: d = json.loads(f.read_text(encoding="utf-8"))
                except Exception: continue
                bl = [b for b in (d.get("blocks") or []) if isinstance(b, dict)]
                changed = False
                for b in bl:
                    if str(b.get("target") or "").strip() and (b.get("error") or b.get("pending") or b.get("failed")):
                        b.pop("error", None); b.pop("pending", None); b.pop("failed", None); changed = True
                if not changed: continue
                complete, pending = _tr._compute_complete(bl)
                d["complete"] = bool(complete); d["pending_ids"] = pending; d["partial"] = bool(not complete)
                st = d.setdefault("stats", {})
                st["blocks"] = len(bl)
                st["translated"] = sum(1 for b in bl if str(b.get("target") or "").strip())
                st["pending"] = len(pending or [])
                st["skipped"] = sum(1 for b in bl if b.get("skip_reason"))
                st["failed"] = sum(1 for b in bl if not str(b.get("target") or "").strip() and b.get("error") and not b.get("skip_reason"))
                if complete: d.pop("error", None)
                note({"root": str(root), "doc": doc, "file": f"data/translations/{f.name}", "kind": "sidecar-clean"})
                if a.apply:
                    backup(f); f.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            # 3) empty figure sidecars
            fdir = root / "data/figures" / doc.replace("/", "__")
            for f in sorted(fdir.glob("p*.json")) if fdir.is_dir() else []:
                try: d = json.loads(f.read_text(encoding="utf-8"))
                except Exception: continue
                regs = d.get("regions") or []
                ntx = sum(len(r.get("texts") or []) for r in regs)
                if not regs and not ntx:
                    note({"root": str(root), "doc": doc, "file": f"data/figures/{f.name}", "kind": "remove-empty-figure"})
                    if a.apply:
                        backup(f); f.unlink()
    if a.apply:
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "repair-log.json").write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        print("backup:", bdir)
    print(json.dumps({"apply": bool(a.apply), "changes": len(log["changes"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
