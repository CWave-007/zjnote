#!/usr/bin/env python3
"""R50-B6 视觉验收截图：抽样新论文，拍「首屏页」+「图内文字页」，供视觉专员逐图判定。

前置：服务在 8788 跑（ZJNOTE_STAY=1），本机有 Windows Chrome。
用法：python3 scripts/r50_visual_capture.py --docs a,b,c --out-dir .work/r50/visual
     不传 --docs 时，从 new100 日志里取最近导入成功的文档前 N 篇。
"""
from __future__ import annotations
import argparse, json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from zjnote.config import load_settings                 # noqa: E402
from zjnote.reading import layout                        # noqa: E402
from zjnote.qa import render                             # noqa: E402


def imported_docs() -> list[str]:
    docs = []
    for f in sorted(Path(".work/r50/logs").glob("new100-*.jsonl")):
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("rc") == 0:
                out = str(d.get("out") or "")
                m = re.search(r'"doc_id"\s*:\s*"([^"]+)"', out) or re.search(r"([a-z0-9_.-]+/[a-z0-9_.-]+)", out)
                if m:
                    docs.append(m.group(1))
    return list(dict.fromkeys(docs))


def figure_page(settings, doc: str) -> int | None:
    for p in sorted((Path(settings.data_dir) / "figures" / doc.replace("/", "__")).glob("p*.zh.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if any(reg.get("texts") for reg in (d.get("regions") or [])):
            return int(p.stem[1:].split(".")[0])
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default="")
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--out-dir", default=".work/r50/visual")
    a = ap.parse_args()
    s = load_settings()
    docs = [x.strip() for x in a.docs.split(",") if x.strip()] or imported_docs()[: a.limit]
    out = Path(a.out_dir); out.mkdir(parents=True, exist_ok=True)
    results = []
    for doc in docs:
        rec = {"doc": doc, "shots": []}
        for tag, page in (("first", 1),):
            png = out / f"{doc.replace('/', '__')}_{tag}_p{page}.png"
            # Chrome 在 Windows 侧：`--screenshot=` 必须是 Windows 路径（render.shot 会转回 /mnt/e 检查）
            win = ("E:" + "\\" + "Library" + "\\" + str(png.resolve().relative_to("<repo>")).replace("/", "\\"))
            r = render.shot(f"#reader?doc={doc.replace('/', '%2F')}&page={page}&probe=1",
                            shot_path=win, budget=60000)
            rec["shots"].append({"tag": tag, "page": page, **r})
        fp = figure_page(s, doc)
        if fp:
            png = out / f"{doc.replace('/', '__')}_fig_p{fp}.png"
            r = render.shot(f"#reader?doc={doc.replace('/', '%2F')}&page={fp}&probe=1",
                            shot_path=str(png), budget=60000)
            rec["shots"].append({"tag": "figure", "page": fp, **r})
        results.append(rec)
        print(json.dumps(rec, ensure_ascii=False))
    (out / "manifest.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for r in results for x in r["shots"] if x.get("png") and not x.get("error"))
    print(json.dumps({"docs": len(results), "shots_ok": ok, "out": str(out)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
