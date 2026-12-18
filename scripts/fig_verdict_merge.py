"""把视觉专员对"接触表"的逐格判定合回具体图卡（`fig_cardsheet.py` 的配套）。

## 输入

* `--sheet-dir <dir>`：`fig_cardsheet.py` 产出的目录（含 `sheetNN.png` + `sheetNN.json`）
* `--verdicts <dir>`：每个表一个文本文件 `sheetNN.txt`，内容是视觉专员的原始回答，
  形如
  ```
  1: OK 流程图与模块标签
  2: PROSE+NOFIG 只有 "sures from Amazon Web Services"
  SUMMARY: OK=18 PROSE=2 ...
  ```

## 输出

* 标准输出：全部判定里**非 OK** 的卡片（doc/page/idx + 标签 + 依据），按文档聚合
* `--out <jsonl>`：每张卡一行（含 OK），便于后续统计与回归对比

## 为什么单独一个工具

视觉专员的回答是**自由文本**，直接人读会漂移（哪一格是哪张卡全靠记忆）；
把"行号 → 卡片"的映射固定成代码，才能做到"每张图全量视觉校验"可复算、可回归。
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

_LINE = re.compile(r"^\s*#?(\d{1,3})\s*[:：]\s*([A-Z][A-Z+_]*)\s*(.*)$")


def _parse(text: str) -> dict[int, tuple[str, str]]:
    out: dict[int, tuple[str, str]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.upper().startswith("SUMMARY"):
            continue
        m = _LINE.match(line)
        if not m:
            continue
        n = int(m.group(1))
        label = m.group(2).strip()
        note = m.group(3).strip().strip("`")
        if n not in out:
            out[n] = (label, note)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sheet-dir", required=True)
    ap.add_argument("--verdicts", required=True)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    sdir = Path(args.sheet_dir)
    vdir = Path(args.verdicts)
    kinds: collections.Counter = collections.Counter()
    per_doc: dict[str, collections.Counter] = {}
    rows: list[dict] = []
    missing: list[str] = []
    for meta_path in sorted(sdir.glob("sheet*.json")):
        sheet = meta_path.stem
        vfile = vdir / f"{sheet}.txt"
        if not vfile.is_file():
            missing.append(sheet)
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        v = _parse(vfile.read_text(encoding="utf-8"))
        for n, m in meta.items():
            got = v.get(int(n))
            if got is None:
                rows.append({**m, "sheet": sheet, "n": int(n), "label": "MISSING", "note": ""})
                kinds["MISSING"] += 1
                continue
            label, note = got
            base = label.split("+")[0] if "+" not in label else label
            kinds[base] += 1
            per_doc.setdefault(m["doc_id"], collections.Counter())[base] += 1
            rows.append({**m, "sheet": sheet, "n": int(n), "label": label, "note": note})

    bad = [r for r in rows if r["label"] not in ("OK",)]
    print(f"[合并] 判定 {len(rows)} 张卡（{len({r.get('sheet') for r in rows})} 张表）· "
          f"缺表 {len(missing)} 张 {missing}")
    print(f"[合并] 分布：{dict(kinds)}")
    if bad:
        print(f"[合并] 非 OK {len(bad)} 张：")
        for r in sorted(bad, key=lambda x: (x["doc_id"], x["page"], x["idx"])):
            print(f"   {r['label']:<14} {r['doc_id'].split('/')[-1][:38]:<40} p{r['page']:<3} "
                  f"r{r['idx']:<4} {r['note'][:60]}")
    if args.out:
        Path(args.out).write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        print(f"[合并] 明细 → {args.out}")
    worst = sorted(per_doc.items(), key=lambda kv: -(kv[1].get("PROSE", 0)
                                                     + kv[1].get("NOFIG", 0)
                                                     + kv[1].get("HEADER", 0)
                                                     + kv[1].get("TRUNC", 0)))
    print("[合并] 按文档（只列有问题的）：")
    for d, c in worst[:12]:
        bad_n = sum(v for k, v in c.items() if k != "OK")
        if bad_n:
            print(f"   {bad_n:>3} 张  {d[:70]:<72} {dict(c)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
