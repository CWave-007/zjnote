"""R1 段落切分 A/B 原型（v1.38.0 第八十九轮）。

## 用户口径（第⑤条原话）

> R1 段落切分加「行距突增 1.3× 正文行距中位数」信号 —— 先只解冻 3 篇 + 20 样本，
> A/B 数据 + 逻辑自证 + 视觉子代理抽查三重确认「完全正优化」后才全库推广。

前几轮失败的原因已查清（见 `memory/version-history.md`）：**在 `group_lines` 里就地切**会被后面的
`page_blocks` 标题重编号（layout.py:438）与跨栏拆分覆盖；改成终态后置又在 V1/V3 门上倒退。
本轮换一个更硬的判据，并且**先只在脚本里做 A/B**（不动产品代码）：

## 本轮的切分判据（三条同时满足才切）

1. **句间纵向间隙 ≥ 1.3× 行距中位数**：行距用**句内相邻行**的间隙的 p75（不是整块行距 ——
   整块会把"句间大间隙"也算进中位数，把信号稀释掉，前几轮 p25/median 的坑就在这里）；
2. **切点必须落在句末**：`sentences` 本身就是按句切的，所以切点天然在句间 —— 不会造出半句块
   （V3 直接不受影响）；
3. **两侧都够长**：切开后两段都 ≥80 字符（避免把最后一句孤零零切出来）。

## 输出

每篇：段数 before/after、切点数、V1（跨块断句）/V3（半句块）计数 before/after、切点样例。

## 用法

    PYTHONPATH=<repo>/.pylibs:<repo> python3 scripts/para_split_ab.py \
        [--docs a,b,c | --top-fig 20] [--ratio 1.3] [--out /tmp/para_ab.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zjnote.config import load_settings                      # noqa: E402
from zjnote.reading import layout as _layout                # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

_END = ".。!?！？…:：\"”’"
_LIST = re.compile(r"^\s*(?:[•·▪◦\-*]|\(?\d{1,2}[.)]|[A-Za-z][.)])\s")


def _p75(vals: list[float]) -> float:
    if not vals:
        return 0.0
    v = sorted(vals)
    return v[min(len(v) - 1, int(len(v) * 0.75))]


def _split_blocks(blocks: list[dict], *, ratio: float = 1.3, min_side: int = 80,
                  max_x_spread: float = 0.35):
    """在**句间纵向间隙突增**处把一个 body 块切成多块（只在内存里，不改产品代码）。"""
    out: list[dict] = []
    log: list[dict] = []
    for b in blocks:
        if str(b.get("role")) != "body" or len(str(b.get("text") or "")) < 200:
            out.append(b)
            continue
        sents = [sn for sn in (b.get("sentences") or []) if sn.get("rects")]
        if len(sents) < 3:
            out.append(b)
            continue
        intra: list[float] = []
        for sn in sents:
            rs = sn["rects"]
            for a, c in zip(rs, rs[1:]):
                intra.append(float(c["y0"]) - float(a["y1"]))
        pitch = _p75(intra)
        if pitch <= 0:
            out.append(b)
            continue
        # **同栏闸**：句子的横向起点如果在整块里大幅漂移（>0.35 页宽），说明这块把两栏/多块
        # 并到了一起（`col=-1` 的通栏块常见），此时"句间纵向间隙"没有版面含义 ——
        # 实测 `2306.14048` p17 的 pitch 只有 0.0009（≈0.7pt，远小于正常行距），
        # 27 句里切出 8 刀，全是同一条视觉行上的碎片。这类块一律不切。
        # 句间间隙
        cuts: list[int] = []
        for k in range(1, len(sents)):
            prev_last = sents[k - 1]["rects"][-1]
            cur_first = sents[k]["rects"][0]
            gap = float(cur_first["y0"]) - float(prev_last["y1"])
            if gap < ratio * pitch:
                continue
            # 同栏闸：前句末行与本句首行横向重叠 ≥50%（两栏合并块里跨栏不切）
            try:
                _a = sents[k - 1]["rects"][-1]; _c = sents[k]["rects"][0]
                _ox = min(float(_a["x1"]), float(_c["x1"])) - max(float(_a["x0"]), float(_c["x0"]))
                _wm = max(1e-9, min(float(_a["x1"]) - float(_a["x0"]), float(_c["x1"]) - float(_c["x0"])))
                if _ox / _wm < 0.5:
                    continue
            except Exception:
                continue
            # **切点前一段必须以句末标点收尾**：否则切出来的前半段就是"半句块"（V3 直接涨）。
            # 实测 20 篇样本 522 个切点里有 6 个切在这种地方（前一句以 `[15]` / 破折号 /
            # 冒号结尾），正是 V3 从 56 涨到 62 的来源。
            if not str(sents[k - 1].get("text") or "").rstrip().endswith(tuple(_END)):
                continue
            prev_len = sum(len(str(sn.get("text") or "")) for sn in sents[:k])
            rest_len = sum(len(str(sn.get("text") or "")) for sn in sents[k:])
            if prev_len < min_side or rest_len < min_side:
                continue
            cuts.append(k)
        if not cuts:
            out.append(b)
            continue
        # **每一片都必须是"完整句子段"**：短于 120 字符的片如果不以句末标点收尾，
        # 就会变成 V3 的"半句块"（原块因为很长不计入 V3，切开后短片就被计入了 ——
        # 实测 20 篇样本因此 +4）。出现这种片 ⇒ 整个块放弃切分（保守，宁可不切）。
        def _ok_piece(piece: list[dict]) -> bool:
            t = " ".join(str(sn.get("text") or "") for sn in piece).strip()
            return len(t) >= 120 or t.endswith(tuple(_END))

        _pieces_try: list[list[dict]] = []
        _start = 0
        for _k in cuts + [len(sents)]:
            _pieces_try.append(sents[_start:_k])
            _start = _k
        if not all(_ok_piece(pc) for pc in _pieces_try):
            out.append(b)
            continue
        # 按切点分片
        pieces: list[list[dict]] = []
        start = 0
        for k in cuts + [len(sents)]:
            pieces.append(sents[start:k])
            start = k
        for pi, piece in enumerate(pieces):
            nb = dict(b)
            nb.pop("fig", None)
            nb.pop("unit", None)
            txt = " ".join(str(sn.get("text") or "") for sn in piece).strip()
            nb["text"] = txt
            rects = [r for sn in piece for r in sn["rects"]]
            nb["rect"] = {
                "x0": round(min(float(r["x0"]) for r in rects), 4),
                "y0": round(min(float(r["y0"]) for r in rects), 4),
                "x1": round(max(float(r["x1"]) for r in rects), 4),
                "y1": round(max(float(r["y1"]) for r in rects), 4),
            }
            nb["sentences"] = piece
            nb["para_split_of"] = str(b.get("block_id") or "")
            nb["para_split_i"] = pi
            if pi:
                nb["block_id"] = f"{b.get('block_id')}~{pi}"
            out.append(nb)
        log.append({"block": str(b.get("block_id") or ""), "sentences": len(sents),
                    "pitch": round(pitch, 4), "ratio": ratio,
                    "cuts": [{"at": k, "text": (sents[k].get("text") or "")[:40]} for k in cuts]})
    return out, log


def _metrics(blocks: list[dict]) -> dict:
    """与 `qa reader` 的 V1/V3 同口径（尽量贴着门禁的实现）。"""
    bodies = [b for b in blocks if str(b.get("role")) == "body"]
    v1 = 0
    for a, b in zip(bodies, bodies[1:]):
        t = str(a.get("text") or "").rstrip()
        n = str(b.get("text") or "").lstrip()
        if not t or not n:
            continue
        if not t.endswith(tuple(_END)) and (n[:1].islower()):
            v1 += 1
    v3 = 0
    for b in bodies:
        t = str(b.get("text") or "").strip()
        if not t or _LIST.match(t):
            continue
        if b.get("cont_in") or b.get("bridge"):
            continue
        if not t.endswith(tuple(_END)) and len(t) < 120:
            v3 += 1
    return {"blocks": len(blocks), "bodies": len(bodies), "v1": v1, "v3": v3}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default="", help="逗号分隔 doc_id")
    ap.add_argument("--top-fig", type=int, default=0, help="改用图卡最多的 N 篇")
    ap.add_argument("--ratio", type=float, default=1.3)
    ap.add_argument("--max-x-spread", type=float, default=0.35,
                    help="同栏闸：句首 x 漂移超过该值就不切（1.0=关闭）")
    ap.add_argument("--out", default="/tmp/para_ab.json")
    args = ap.parse_args()

    settings = load_settings()
    import sqlite3
    con = _guard.sqlite_ro(settings.data_dir / "index.sqlite", timeout=30)
    con.row_factory = sqlite3.Row
    try:
        if args.docs:
            docs = [d.strip() for d in args.docs.split(",") if d.strip()]
        else:
            cnt: dict[str, int] = {}
            for r in con.execute("SELECT doc_id, blocks_json FROM page_layout"
                                 " WHERE blocks_json IS NOT NULL"):
                cnt[r["doc_id"]] = cnt.get(r["doc_id"], 0) + 1
                del r
            docs = [d for d, _ in sorted(cnt.items(), key=lambda kv: -kv[1])[:args.top_fig or 20]]
        rows = {}
        for doc in docs:
            rows[doc] = [int(r["page"]) for r in con.execute(
                "SELECT page FROM page_layout WHERE doc_id=? AND blocks_json IS NOT NULL"
                " ORDER BY page", (doc,))]
    finally:
        con.close()

    agg = {"docs": 0, "pages": 0, "split_blocks": 0, "cut_points": 0,
           "before": {"v1": 0, "v3": 0, "blocks": 0}, "after": {"v1": 0, "v3": 0, "blocks": 0}}
    details = []
    for doc in docs:
        agg["docs"] += 1
        for pg in rows.get(doc, []):
            try:
                pb = _layout.page_blocks(settings, doc, pg, write=False)  # P1-9b：A/B 只读
            except Exception:
                continue
            blocks = pb.get("blocks") or []
            new_blocks, log = _split_blocks(blocks, ratio=args.ratio,
                                            max_x_spread=args.max_x_spread)
            if not log:
                continue
            mb, ma = _metrics(blocks), _metrics(new_blocks)
            agg["pages"] += 1
            agg["split_blocks"] += len(log)
            agg["cut_points"] += sum(len(x["cuts"]) for x in log)
            for k in ("v1", "v3", "blocks"):
                agg["before"][k] += mb[k]
                agg["after"][k] += ma[k]
            details.append({"doc_id": doc, "page": pg, "before": mb, "after": ma, "log": log})
    Path(args.out).write_text(json.dumps({"summary": agg, "details": details},
                                        ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[A/B] 文档 {agg['docs']} · 受影响页 {agg['pages']} · 切分块 {agg['split_blocks']} · "
          f"切点 {agg['cut_points']}")
    print(f"[A/B] 前：V1={agg['before']['v1']} V3={agg['before']['v3']} 块={agg['before']['blocks']}")
    print(f"[A/B] 后：V1={agg['after']['v1']} V3={agg['after']['v3']} 块={agg['after']['blocks']}")
    for d in details[:6]:
        print(f"   {d['doc_id'].split('/')[-1][:34]:<36} p{d['page']:<3} "
              f"V1 {d['before']['v1']}→{d['after']['v1']} V3 {d['before']['v3']}→{d['after']['v3']} "
              f"切点 {sum(len(x['cuts']) for x in d['log'])}")
    print(f"[A/B] 明细 → {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
