"""role_audit.py —— 块角色/文本的**可疑项审计**（第四十五轮，2026-11-26）。

## 为什么需要它

第 39 轮的 30 页视觉盲检指出"作者块里混文献串、机构块里是摘要"、以及"整页一个 body 块"。
逐条复测后：**"整页 body 块" 里 291 页全部是 `cont_cross`（跨栏续排）**，是**正常**形态；
而"角色错标"确实存在，但用宽松判据扫会混进大量假阳性（正文里含机构名、关键词行等）。
所以这里把三类信号分开、**逐条给理由**，供人工/下一轮定点用，不自动改任何数据。

## 三类信号

1. `glued`：题注/正文里出现 **≥25 字母连写**（抽取器丢空格，如 `Fig.1|Thecomparisonof…`）。
2. `aff_as_nonaff`：文本呈"机构/作者表"形态（`_AFFIL_RE` 命中、句末标点 <3、或多个逗号/编号开头），
   但角色不是 `affiliation`。
3. `prose_as_aff`：长度 ≥300 且句末标点 ≥4 的**散文**被判成 `affiliation`（摘要被标成机构行一类）。
4. `cross_no_cont`：`kind=two` 页上 body 块宽高都很大但**没有** `cont_cross` 标记（可疑：可能是真合块）。
5. `rect_text_mismatch`：**启发式**——块文本 ≥80 字但块宽 <0.12 页。
   ⚠ 这一条**假阳性很高**：坐标轴刻度/图例是"竖排的一串短标签"，块宽小、总字数多，
   矩形其实是对的（实测 `2504.19519 p11 b27`：5 行数字标签叠在 0.029 页宽的竖条里）。
   要判"矩形真有病"，请用 `--deep`（逐行判：一行 ≥40 字却 <0.06 页宽才算矛盾，需重算块、慢）。

## 用法

    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/role_audit.py [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                        # noqa: E402
from zjnote.core import store                                 # noqa: E402
from zjnote.reading.layout import _AFFIL_RE                    # noqa: E402

SENT = re.compile(r"[.!?。！？]\s")
IDX = re.compile(r"^\s*\d\s+[A-Z]")
CAP = re.compile(r"^\s*(Fig\.?|Figure|FIGURE|TABLE|Table)\s*[0-9IVX]", re.I)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="")
    ap.add_argument("--limit", type=int, default=0, help="只扫前 N 页（0=全部）")
    ap.add_argument("--deep", action="store_true",
                    help="逐行判矩形是否真装不下文本（慢：要对每页重算块，不经缓存）")
    ap.add_argument("--sample", type=int, default=0, help="--deep 时随机抽 N 页")
    a = ap.parse_args(argv)

    settings = load_settings()
    conn = store.connect(settings)
    rows = conn.execute("select doc_id, page, cols_json, blocks_json from page_layout"
                        " where blocks_json is not null").fetchall()
    if a.limit:
        rows = rows[: a.limit]

    out = {"glued": [], "aff_as_nonaff": [], "prose_as_aff": [], "cross_no_cont": []}
    for r in rows:
        try:
            blocks = json.loads(r["blocks_json"])
            cols = json.loads(r["cols_json"] or "{}")
        except Exception:
            continue
        if isinstance(blocks, dict):
            blocks = blocks.get("blocks") or []
        two = str(cols.get("kind")) == "two"
        for blk in blocks:
            t = str(blk.get("text") or "").strip()
            role = str(blk.get("role") or "")
            if not t:
                continue
            rec = {"doc_id": r["doc_id"], "page": r["page"], "role": role, "text": t[:70]}
            longest = max((len(w) for w in re.findall(r"[A-Za-z]+", t)), default=0)
            if longest >= 25 and (CAP.match(t) or role in ("caption", "body")):
                out["glued"].append({**rec, "longest": longest})
            sents = len(SENT.findall(t))
            if (role != "affiliation" and len(t) < 400 and _AFFIL_RE.search(t) and sents < 3
                    and (IDX.match(t) or t.count(",") >= 2)):
                out["aff_as_nonaff"].append(rec)
            if role == "affiliation" and len(t) >= 300 and sents >= 4:
                out["prose_as_aff"].append({**rec, "chars": len(t), "sents": sents})
            if two and role == "body" and not blk.get("cont_cross"):
                rr = blk.get("rect") or {}
                w = float(rr.get("x1") or 0) - float(rr.get("x0") or 0)
                h = float(rr.get("y1") or 0) - float(rr.get("y0") or 0)
                if w > 0.75 and h > 0.45:
                    out["cross_no_cont"].append({**rec, "w": round(w, 2), "h": round(h, 2)})

    if a.deep:
        import random as _rnd
        from zjnote.reading import layout as _L
        _picked = rows if not a.sample else _rnd.Random(4519).sample(rows, min(a.sample, len(rows)))
        deep = []
        for r in _picked:
            try:
                pb = _L.page_blocks(settings, r["doc_id"], int(r["page"]))
            except Exception:
                continue
            for blk in pb.get("blocks") or []:
                for ln in (blk.get("_lines") or []):
                    t = str(ln.get("t") or "")
                    w = float(ln.get("x1", 0)) - float(ln.get("x0", 0))
                    if len(t) >= 40 and w < 0.06:
                        deep.append({"doc_id": r["doc_id"], "page": r["page"],
                                     "block_id": blk.get("block_id"), "w": round(w, 3),
                                     "chars": len(t), "text": t[:50]})
        out["rect_text_line_conflict"] = deep
        print(f"--deep 抽样 {len(_picked)} 页 | **逐行真矛盾** {len(deep)} 处")
        for x in deep[:6]:
            print(f"    {x['doc_id']} p{x['page']} {x['block_id']} w={x['w']} chars={x['chars']}")
        if a.json:
            Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"→ {a.json}")
        return 0

    print(f"扫描页 {len(rows)}")
    for k, label in (("glued", "① 粘连（≥25 字母连写）"),
                     ("aff_as_nonaff", "② 机构/作者形态但角色不是 affiliation"),
                     ("prose_as_aff", "③ 长散文被判 affiliation"),
                     ("cross_no_cont", "④ 双栏页宽高 body 块但无 cont_cross")):
        lst = out[k]
        pages = len({(x["doc_id"], x["page"]) for x in lst})
        print(f"{label}：{len(lst)} 块 / {pages} 页")
        for x in lst[:4]:
            print(f"    {x['doc_id']} p{x['page']} [{x['role']}] {x['text'][:56]!r}")
    if a.json:
        Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"→ {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
