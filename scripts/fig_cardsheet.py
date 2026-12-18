"""图卡接触表（contact sheet）：把 N 张"图卡裁图"拼成一张带编号的大图，供视觉专员批量判定。

## 为什么需要它

用户对 ⑥ 下半场的验收口径是"**每张图全量视觉校验**"。逐张读图的成本是 1 次 `read_image`/张，
483 张就是 483 次——既慢又贵。把 20 张拼成一张（4 列 × 5 行、每格带编号），
一次 `read_image` 就能判定 20 张，25 张表覆盖全样本，成本降到 1/20。

编号与元数据的映射写成同名 `.json`，视觉专员只需回 `{"7": "正文", "12": "无图", ...}`，
本工具的另一半（`--report`）把它合回 `doc/page/idx`。

## 用法

    # 1) 从体检明细（`figpollute_audit.py` 的 JSONL）挑出要看的卡，生成接触表
    python3 scripts/fig_cardsheet.py --from-audit /tmp/figpollute20d.jsonl \
        --kind card_over_text,caption_inside_card --out-dir /tmp/sheets --per-sheet 20

    # 2) 视觉结论回填（把专员的 JSON 合回具体卡片）
    python3 scripts/fig_cardsheet.py --report /tmp/sheets/sheet01.json --verdict /tmp/v1.json

每格左上角画编号；`--cell` 控制单格像素（默认 460×340，图内小字仍可辨认）。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                      # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:                                            # pragma: no cover
    print("需要 Pillow", file=sys.stderr)
    raise


def _font(size: int):
    for cand in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(cand).is_file():
            try:
                return ImageFont.truetype(cand, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _collect(audit: str, kinds: set[str]) -> list[dict]:
    rows = []
    seen = set()
    for line in Path(audit).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get("kind") not in kinds:
            continue
        key = (d.get("doc_id"), d.get("page"), d.get("idx"))
        if key in seen or d.get("idx") is None:
            continue
        seen.add(key)
        rows.append({"doc_id": d["doc_id"], "page": int(d["page"]), "idx": int(d["idx"]),
                     "why": d.get("kind"), "over": d.get("over"),
                     "img": d.get("img")})
    return rows


def _cards_from_db(top_fig: int, docs_arg: str) -> list[dict]:
    """全量模式：按"图卡数最多的 N 篇"（或指定文档）把**所有**卡都取出来。"""
    import sqlite3
    settings = load_settings()
    con = _guard.sqlite_ro(settings.data_dir / "index.sqlite", timeout=30)
    con.row_factory = sqlite3.Row
    try:
        if docs_arg:
            docs = [d.strip() for d in docs_arg.split(",") if d.strip()]
        else:
            cnt: dict[str, int] = {}
            for r in con.execute("SELECT doc_id, blocks_json FROM page_layout"
                                 " WHERE blocks_json LIKE '%\"fig\":%'"):
                cnt[r["doc_id"]] = cnt.get(r["doc_id"], 0) + r["blocks_json"].count('"fig":')
                del r
            docs = [d for d, _ in sorted(cnt.items(), key=lambda kv: -kv[1])[:top_fig]]
        out: list[dict] = []
        for doc in docs:
            rows = con.execute("SELECT page, blocks_json FROM page_layout"
                               " WHERE doc_id=? AND blocks_json IS NOT NULL ORDER BY page",
                               (doc,)).fetchall()
            for r in rows:
                try:
                    blocks = json.loads(r["blocks_json"]).get("blocks") or []
                except Exception:
                    continue
                for b in blocks:
                    f = b.get("fig") or {}
                    if isinstance(f.get("idx"), int):
                        out.append({"doc_id": doc, "page": int(r["page"]), "idx": int(f["idx"]),
                                    "why": "all", "over": None, "img": f.get("img")})
                del blocks, r
        return out
    finally:
        con.close()


def _card_png(figroot: Path, c: dict) -> Path:
    """定位这张卡的裁图。

    ⚠️ **不能按 `p{page}_{idx}.png` 拼**：`settle_card_identity` 会给"缺身份的真卡"
    补发一个**最小空闲 idx**，而它的裁图文件名还是当年那张（如 `p16_300.png` 配 idx=0）。
    服务端把真实文件名存在 `fig.img` 里，前端也用它（`rail.js` 的 `data-img`），
    所以这里必须**优先用 `img`**，回退才按 idx 拼 —— 否则会把好卡显示成"缺裁图"占位符。
    """
    root = figroot / c["doc_id"].replace("/", "__")
    img = str(c.get("img") or "").strip()
    if img and (root / img).is_file():
        return root / img
    return root / f"p{c['page']}_{c['idx']}.png"


def _build_sheets(cards: list[dict], out_dir: Path, per_sheet: int, cell: tuple[int, int]) -> list[Path]:
    settings = load_settings()
    figroot = Path(settings.data_dir) / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    cw, ch = cell
    cols = 4
    rows_n = max(1, math.ceil(per_sheet / cols))
    sheets: list[Path] = []
    f_label = _font(26)
    for si in range(0, len(cards), per_sheet):
        chunk = cards[si:si + per_sheet]
        sheet = Image.new("RGB", (cols * cw, rows_n * ch), "white")
        draw = ImageDraw.Draw(sheet)
        meta = {}
        for k, c in enumerate(chunk):
            n = k + 1
            c["n"] = n
            meta[str(n)] = {"doc_id": c["doc_id"], "page": c["page"], "idx": c["idx"],
                            "why": c["why"]}
            px, py = (k % cols) * cw, (k // cols) * ch
            png = _card_png(figroot, c)
            draw.rectangle([px, py, px + cw - 1, py + ch - 1], outline="#bbbbbb")
            draw.text((px + 6, py + 4), f"#{n}", fill="#cc0000", font=f_label)
            if not png.is_file():
                draw.text((px + 10, py + ch // 2), f"(缺裁图 p{c['page']}_{c['idx']}.png)",
                          fill="#888888", font=_font(20))
                continue
            try:
                im = Image.open(png).convert("RGB")
            except Exception:
                continue
            avail_w, avail_h = cw - 12, ch - 40
            sc = min(avail_w / im.width, avail_h / im.height, 1.0)
            if sc < 1.0:
                im = im.resize((max(1, int(im.width * sc)), max(1, int(im.height * sc))),
                               Image.LANCZOS)
            sheet.paste(im, (px + 6, py + 34))
        out = out_dir / f"sheet{si // per_sheet + 1:02d}.png"
        sheet.save(out)
        (out_dir / f"sheet{si // per_sheet + 1:02d}.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        sheets.append(out)
    print(f"[接触表] {len(cards)} 张卡 → {len(sheets)} 张表（每表 ≤{per_sheet}，{cell[0]}×{cell[1]}/格）")
    for s in sheets:
        print(f"   {s}  +  {s.with_suffix('.json').name}")
    return sheets


def _report(sheet_json: str, verdict: str) -> None:
    meta = json.loads(Path(sheet_json).read_text(encoding="utf-8"))
    v = json.loads(Path(verdict).read_text(encoding="utf-8"))
    print(f"{'#':>3}  {'判定':<12} doc/page/idx")
    for k, val in sorted(v.items(), key=lambda kv: int(kv[0])):
        m = meta.get(str(k))
        if not m:
            continue
        print(f"{k:>3}  {str(val):<12} {m['doc_id'].split('/')[-1][:40]} p{m['page']} r{m['idx']} ({m['why']})")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-audit", default="", help="figpollute_audit.py 的 JSONL 明细")
    ap.add_argument("--kind", default="card_over_text,caption_inside_card",
                    help="逗号分隔：要看的污染类型")
    ap.add_argument("--out-dir", default="/tmp/sheets")
    ap.add_argument("--per-sheet", type=int, default=20)
    ap.add_argument("--cell", default="460x340", help="单格宽x高，如 460x340")
    ap.add_argument("--from-db", action="store_true",
                    help="全量模式：把 --top-fig 篇文档的全部图卡都拼表")
    ap.add_argument("--top-fig", type=int, default=20, help="全量模式下取图卡最多的 N 篇")
    ap.add_argument("--docs", default="", help="全量模式：逗号分隔的 doc_id")
    ap.add_argument("--report", default="", help="回填模式：sheetNN.json")
    ap.add_argument("--verdict", default="", help="回填模式：视觉结论 JSON")
    args = ap.parse_args()

    if args.report:
        _report(args.report, args.verdict)
        return 0
    if args.from_db:
        cards = _cards_from_db(args.top_fig, args.docs)
    elif not args.from_audit:
        print("需要 --from-audit / --from-db / --report", file=sys.stderr)
        return 2
    else:
        kinds = {k.strip() for k in args.kind.split(",") if k.strip()}
        cards = _collect(args.from_audit, kinds)
    if not cards:
        print("没有匹配的卡", file=sys.stderr)
        return 2
    w, h = (int(x) for x in args.cell.lower().split("x"))
    _build_sheets(cards, Path(args.out_dir), args.per_sheet, (w, h))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
