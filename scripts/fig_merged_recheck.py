#!/usr/bin/env python3
"""重算已有侧车的 `merged` 标记（v1.37.1 · M1 配套回填，幂等，零 LLM 调用）。

背景
----
`figures.mark_merged_texts()` 现在**跳过 `snap=="words"` 的条目**（理由见该函数内注释：
词层吸附后的 `box_page` 是"连续不跳词序列"的包围盒，框里的空格是排版间距而非"两段被并"；
旧判据会圈进不属于这条文字的邻居词，实测把 `Scheduler`、`Calib. Corpus`、`w/o CPU`
这类正常标签判成并框，后果是**整条热区不画、译文看不见**）。
存量侧车不会自己重算，这个脚本补上。

范围（为什么不必扫全库）
----------------------
M1 只放宽了**跳过条件**，阈值与判据一字未改，重算的候选集 `todo` 必然是原集合的子集
⇒ 重算结果只能是"解除"，不可能新增。所以不含 `merged` 的侧车无需处理（也就不必读它们的
PDF 词层 —— 那是 200–800 ms/页）。`--all` 可强制全量重算，用于验证"新增 0"这条结论。

写法与 `_persist()` 对齐
----------------------
清旧标记 → 调同一个 `mark_merged_texts()` → 只在内容确有变化时用
`figures.write_sidecar()`（原子写）落盘。不碰 `stats`/`stage`/译文/`snap`/`box_page`。

用法
----
  python3 scripts/fig_merged_recheck.py                 # dry-run，只报数
  python3 scripts/fig_merged_recheck.py --apply         # 真写
  python3 scripts/fig_merged_recheck.py --limit 20      # 先拿 20 页试
  python3 scripts/fig_merged_recheck.py --all           # 全量重算（验证不新增）
"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings            # noqa: E402
from zjnote.reading import figures as FG           # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _marked(data: dict) -> int:
    n = 0
    for r in data.get("regions") or []:
        for t in r.get("texts") or []:
            if t.get("merged") is True:
                n += 1
    return n


def _tag_ids(data: dict) -> set[tuple[int, int]]:
    """带 `box_tightened` 标记的条目下标集合。

    为什么要它：踩过的坑 —— 某条收紧**成功但框数值没变**（例如 `w/o CPU`，它的框本来就
    等于真词 union），`_box_sig` 比较不出差异 → 判定"无变化"→ 不写盘 → 标记丢失，
    审计时看起来像"没收紧过"。把标记本身也纳入"有变化"的判据。
    """
    return {(ri, ti) for ri, r in enumerate(data.get("regions") or [])
            for ti, t in enumerate(r.get("texts") or [])
            if t.get("box_tightened") is True}


def _box_sig(data: dict) -> dict[tuple[int, int], tuple]:
    """每条 `(region, text)` 的框指纹 —— 用来判断"框被收紧"也算**有变化**。

    踩过的坑：`touched` 一开始只统计 `merged` 条数变化，于是"框被收紧、标记没动"的页
    被判定为"无变化"、**不写盘** —— 收紧白算了。
    """
    out = {}
    for ri, r in enumerate(data.get("regions") or []):
        for ti, t in enumerate(r.get("texts") or []):
            out[(ri, ti)] = tuple(round(float(v), 4) for v in (t.get("box_page") or []))
    return out


def _merged_ids(data: dict) -> set[tuple[int, int]]:
    """当前被标 merged 的 `(region 序号, text 序号)` 集合。"""
    out = set()
    for ri, r in enumerate(data.get("regions") or []):
        for ti, t in enumerate(r.get("texts") or []):
            if t.get("merged") is True:
                out.add((ri, ti))
    return out


def _clear(data: dict) -> Counter:
    """清掉旧标记，返回"被解除的条目按 snap 分组"的计数（核验用）。"""
    by = Counter()
    for r in data.get("regions") or []:
        for t in r.get("texts") or []:
            if t.get("merged") is True:
                by[str(t.get("snap") or "")] += 1
            t.pop("merged", None)
            t.pop("merged_axis", None)
    return by


def main() -> int:
    apply_ = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("fig_merged_recheck", write=apply_, allow_real=allow_real)
    full = "--all" in sys.argv
    limit = 0
    for i, a in enumerate(sys.argv):
        if a == "--limit" and i + 1 < len(sys.argv):
            limit = int(sys.argv[i + 1])
    s = load_settings()
    base = Path(s.data_dir) / "figures"
    files = sorted(p for d in base.iterdir() if d.is_dir() for p in d.glob("p*.zh.json"))
    print(f"侧车 {len(files)} 个 | 模式={'apply' if apply_ else 'dry-run'}"
          f" | 范围={'全量' if full else '仅含 merged'} | limit={limit or '—'}")

    scanned = touched = errs = reverted_all = tightened_all = deduped_all = 0
    before_all = after_all = 0
    freed = Counter()
    grew = []
    t0 = time.time()
    for p in files:
        if limit and touched >= limit:
            break
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:                                  # noqa: BLE001
            errs += 1
            print(f"  ! 读不了 {p}: {type(e).__name__}")
            continue
        scanned += 1
        b = _marked(data)
        if not b and not full:
            continue
        before_ids = _merged_ids(data)          # v1.37.1：**只许缩小，不许扩大**
        before_boxes = _box_sig(data)
        before_tags = _tag_ids(data)
        before_all += b
        freed += _clear(data)
        doc_id = str(data.get("doc_id") or "")
        page = int(data.get("page") or 0)
        if not doc_id or not page:
            errs += 1
            print(f"  ! 缺 doc_id/page：{p}")
            continue
        try:
            FG.mark_merged_texts(s, doc_id, page, data.get("regions") or [])
        except Exception as e:                                  # noqa: BLE001
            errs += 1
            print(f"  ! 重算失败 {doc_id} p{page}: {type(e).__name__}: {e}")
            continue
        # **安全阀**：重算结果里"原本没有、现在才有"的 merged 一律撤销。
        # 理由：收紧逻辑只对 `snap=="words"` 生效，若某条原本可见的条目因为
        # "收紧后仍有洞"被新标 merged，就等于把用户本来看得见的译文藏了起来 —— 这是退化。
        # 框的收紧保留（那是改善），标记撤销（不退化）。
        after_ids = _merged_ids(data)
        reverted = 0
        for (ri, ti) in sorted(after_ids - before_ids):
            t = data["regions"][ri]["texts"][ti]
            t.pop("merged", None)
            t.pop("merged_axis", None)
            reverted += 1
        if reverted:
            reverted_all += reverted
        # v1.37.1（M2b）：**同一段文字被识别两次只留一条**（见 `figures._dedupe_texts`）。
        # 必须在撤销之后做：`_merged_ids` 用 (region, text) **下标**定位，删条目前后下标会错位。
        dropped = 0
        try:
            dropped = FG._dedupe_texts(data.get("regions") or [])
        except Exception:                        # noqa: BLE001
            pass
        if dropped:
            deduped_all += dropped
            # **删了条目就必须重建 manifest**：`build_manifest()` 会把 `texts_total` /
            # `texts_renderable` 按图区实有文字重算，`analyze_page` 里是先 `_persist()`
            # 再 `build_manifest()` 再 `_persist()`；回填脚本不走那条路径，必须自己做，
            # 否则 W59（图内文字清单契约）会红 —— 实测就是这么红的：
            # `p9.zh.json#0: manifest texts_total 16 ≠ 图区实有 15`。
            try:
                FG.build_manifest(data, FG._page_figure_rects(s, doc_id, page),
                                  binding_missing=bool(data.get("binding_missing")))
            except Exception:                    # noqa: BLE001
                pass
        a = _marked(data)
        after_all += a
        if a > b:
            grew.append((doc_id, page, b, a))
        tightened = sum(1 for k, v in _box_sig(data).items()
                        if k in before_boxes and v != before_boxes[k])
        tightened_all += tightened
        tagged = len(_tag_ids(data) - before_tags)
        if a != b or tightened or dropped or tagged:
            touched += 1
            if apply_:
                try:
                    FG.write_sidecar(p, data)
                except Exception as e:                          # noqa: BLE001
                    errs += 1
                    print(f"  ! 写失败 {p}: {type(e).__name__}")
    dt = time.time() - t0
    print()
    print(f"扫描 {scanned} 页 / 需重算 {touched} 页 / 错误 {errs} | 用时 {dt:.1f}s")
    print(f"merged 条数：{before_all} → {after_all}（解除 {before_all - after_all}，新增 {len(grew)} 页）")
    print("解除条目按旧 snap 分组：" + (", ".join(f"{k or '(空)'}={v}" for k, v in freed.most_common()) or "无"))
    print(f"框被收紧：{tightened_all} 条")
    if deduped_all:
        print(f"同区重复条目去除：{deduped_all} 条（同一段文字被识别两次 → 只留词层那条）")
    if reverted_all:
        print(f"安全阀撤销的新增 merged：{reverted_all} 条（原本可见，收紧后仍有洞 → 保留可见，不隐藏）")
    if grew:
        print("⚠️ 出现了新增标记（M1 理应只减不增），前 5 页：")
        for d, pg, b, a in grew[:5]:
            print(f"    {d} p{pg}: {b} → {a}")
    if not apply_:
        print("\n（dry-run 未写盘；确认无误后加 --apply）")
    return 0 if not errs and not grew else 1


if __name__ == "__main__":
    sys.exit(main())
