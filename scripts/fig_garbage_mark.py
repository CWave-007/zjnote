#!/usr/bin/env python3
"""给已有图内文字侧车补 `garbage` 标记（v1.37.0 续修 · 幂等，零 LLM 调用）。

背景：`figures._persist()` 现在会在落盘前调用 `_mark_garbage()`，但**存量侧车**不会自己重算。
这个脚本对每个侧车做与 `_persist()` **完全相同**的三件事：
  ① 标 `garbage`（判定见 `looks_untranslatable_garbage`：模型原样退回 + 全 token 不在库内语料）；
  ② 按真实数据重算 `stats`（`figures._recount` 等价逻辑，含新增的 `stats.garbage`）；
  ③ 只在**内容确有变化**时才写回（避免 1477 个文件全部 mtime 抖动、也避免打乱缓存签名）。

用法：
  python3 scripts/fig_garbage_mark.py [--apply] [--limit N]
缺省是 dry-run（只统计、不写盘）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

from zjnote.config import load_settings          # noqa: E402
from zjnote.reading import figures as FG         # noqa: E402
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402


def _recount(out: dict) -> None:
    """与 `figures.analyze_page._recount()` 同一口径（这里是批处理版，逻辑逐行对应）。"""
    tot = fill = g = 0
    for r in out.get("regions") or []:
        for t in r.get("texts") or []:
            tot += 1
            if str(t.get("target") or "").strip():
                fill += 1
            if t.get("garbage"):
                g += 1
    st = out.setdefault("stats", {})
    st["texts"] = tot
    st["translated"] = fill
    st["untranslated"] = tot - fill
    if g:
        st["garbage"] = g
    elif "garbage" in st:
        st.pop("garbage", None)
    for r in out.get("regions") or []:
        rt = r.get("texts") or []
        rf = sum(1 for t in rt if str(t.get("target") or "").strip())
        if rt:
            r["untranslated"] = len(rt) - rf
            r["stage"] = ("translated" if rf == len(rt)
                          else ("recognized" if rf == 0 else "partial"))
    if tot:
        out["stage"] = ("translated" if fill == tot
                        else ("recognized" if fill == 0 else "partial"))


def main() -> int:
    apply = "--apply" in sys.argv
    allow_real = "--allow-real" in sys.argv
    _guard.gate_write("fig_garbage_mark", write=apply, allow_real=allow_real)
    limit = 0
    for i, a in enumerate(sys.argv):
        if a == "--limit":
            limit = int(sys.argv[i + 1])
    s = load_settings()
    vocab = FG._kb_vocab()
    print(f"[mark] 词表指纹 {len(vocab)} 条 · {'APPLY' if apply else 'DRY-RUN'}")
    files = sorted((Path(s.data_dir) / "figures").glob("*/p*.zh.json"))
    if limit:
        files = files[:limit]
    changed = marked = 0
    rows = []
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        n0 = 0
        for r in d.get("regions") or []:
            for t in r.get("texts") or []:
                if t.get("garbage"):
                    continue
                if FG.is_garbage_item(t, vocab):
                    t["garbage"] = True
                    t["garbage_why"] = "oov_untranslated"
                    t["kind"] = "garbage"
                    n0 += 1
        before = json.dumps(d, ensure_ascii=False, sort_keys=True)
        _recount(d)
        after = json.dumps(d, ensure_ascii=False, sort_keys=True)
        if n0:
            marked += n0
            rows.append((str(f.relative_to(ROOT)), n0))
        if after != before:
            changed += 1
            if apply:
                f.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"[mark] 扫描 {len(files)} 个侧车 · 新标 garbage {marked} 条 · 内容有变化 {changed} 个"
          f" · {'已写盘' if apply else '未写盘（加 --apply 生效）'}")
    for r in rows:
        print("   ", r[0], "+", r[1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
