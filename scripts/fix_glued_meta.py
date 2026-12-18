#!/usr/bin/env python3
"""修"粘连"的元数据（标题/作者丢空格）——**证据驱动，不猜**（v1.33.0 / 第 32 轮附带修复）。

## 为什么需要

用户第 ④ 条要"文献引用"能直接复制。实测库里有一批条目的 `meta.json` 标题/作者
**词之间没空格**（`ZEROBUBBLEPIPELINEPARALLELISM`、`AlexanderInterrante-Grant`），
复制出来就是坏的。实测范围：1438 篇里 12 个标题、48 篇的作者列表粘连。

## 为什么不"通用去粘连"

在 `ZEROBUBBLEPIPELINE…` 上猜词边界一定会错（`PaLM`/`TUTEL`/`NCCL` 这类专名没有词形线索），
猜错就是**编造元数据**。这里的做法是**只在能自证时修**：

1. 从版面里取 `role=title` 的块（那是 PDF 真文本，本来就带空格）；
2. 只有 `去空格后与库里标题逐字相同` 才接受 —— 证明"同一串字符，只是丢了空格"；
3. 作者同理：取 `role=affiliation` 块的首行，按逗号拆，只有 `拼回去与库里完全一致` 才接受。

不满足证明条件的一律**跳过并打印**（留给人工），绝不落盘。

用法：
    python3 scripts/fix_glued_meta.py            # 只报告
    python3 scripts/fix_glued_meta.py --apply    # 落盘（meta.json + documents 行）
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
# P1-9b：脚本隔离守卫（读真实库允许；写真实库需 --allow-real，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))

CJK = re.compile(r"[\u4e00-\u9fff]")


def _glued_title(t: str) -> bool:
    t = (t or "").strip()
    return bool(t) and len(t) > 20 and " " not in t and not CJK.search(t)


def _glued_name(a: str) -> bool:
    a = str(a or "")
    return bool(a) and " " not in a and len(re.findall(r"[a-z][A-Z]", a)) >= 2


def _flat(s: str) -> str:
    return re.sub(r"\s+", "", (s or "")).lower()


def _letters(s: str) -> str:
    """只比**字母序列**（忽略空格/连字符/上下标/脚注标记）。

    作者行里本来就混着上标编号（`Pratyush Patel 1, Esha Choukse 2`、`∗` `†` `‡`），
    要求"逐字相同"会把它们全判成不可自证（实测 48 篇粘连作者一篇都修不了）。
    只比字母序列仍是强证明：**同一串字母、同一顺序**，只是被去掉了空格。
    """
    return re.sub(r"[^A-Za-z\u4e00-\u9fff]", "", (s or "")).lower()


def _clean_name(n: str) -> str:
    """去掉上标编号/脚注符号与多余空白：`Pratyush Patel 1` → `Pratyush Patel`。"""
    n = re.sub(r"[0-9*†‡§¶∗⋆#]+", " ", n or "")
    return re.sub(r"\s+", " ", n).strip(" ,;")


# 版面标题**自己**也可能坏（换行被当空格）。实测两个必须拒的例子：
#   `ZERO BUBBLE PIPELINE P ARALLELISM`（`PARALLELISM` 被行尾拆成 `P ARALLELISM`）
#   `VIDUR: A LARGE -SCALE SIMULATION …`（`LARGE-SCALE` 断行后留下 ` -`）
# 判据：出现"空格贴连字符""连续空格"，或出现**非 A/I 的单字母词**（编号变量是 `N`/`k` 这类，不是单词）
_BAD_ADJ = re.compile(r"\s-|-\s|\s{2,}")
_SINGLE_OK = {"a", "i"}


_INST_RE = re.compile(r"universit|institut|laborator|college|academy|\binc\b|ltd|gmbh|"
                      r"corp|cent(?:er|re)|school|department|research\s+group", re.I)


def _cand_ok_auth(names: list[str]) -> bool:
    """每个名字至少 2 个字符、含大写字母、且**不是机构名**。

    机构名混进作者位是真实事故：`ml.efficiency/moe-hub` 的 meta 里最后一位就带着
    `Peking University, Shanghai Qi Zhi Institute` —— 若照抄，引用会写成"作者 = 北京大学"。
    """
    return all(len(n) >= 2 and re.search(r"[A-Z]", n) and not _INST_RE.search(n) for n in names)


def _cand_ok(cand: str) -> bool:
    if not cand or _BAD_ADJ.search(cand):
        return False
    for tok in re.findall(r"[A-Za-z]+", cand):
        if len(tok) == 1 and tok.lower() not in _SINGLE_OK:
            return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    _guard.add_allow_real(ap)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sync-json", action="store_true",
                    help="只把 documents.meta_json 与磁盘 meta.json 对齐（修历史不同步）")
    args = ap.parse_args()
    _guard.gate_write("fix_glued_meta", write=args.apply, allow_real=args.allow_real)

    from zjnote.config import load_settings
    from zjnote.reading import layout as layout_mod

    s = load_settings()
    db = Path(s.data_dir) / "index.sqlite"
    con = sqlite3.connect(str(db), timeout=20)
    if args.sync_json:
        # `documents.meta_json` 是 meta.json 的**快照列**（T7 门禁会逐行比对）。
        # 本脚本 v1.33.0 第一版只改了 title/authors_json，漏了这列 → tails 门禁当场判红 9 行。
        n = 0
        for doc_id, meta_json in con.execute("SELECT doc_id, meta_json FROM documents").fetchall():
            domain, pid = doc_id.split("/", 1)
            mp = Path(settings.papers_dir) / domain / pid / "meta.json"
            if not mp.is_file():
                continue
            try:
                disk = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:
                continue
            if json.loads(meta_json or "{}") != disk:
                con.execute("UPDATE documents SET meta_json=? WHERE doc_id=?",
                            (json.dumps(disk, ensure_ascii=False), doc_id))
                n += 1
        con.commit()
        con.close()
        print(f"meta_json 已同步 {n} 行")
        return 0
    rows = con.execute("SELECT doc_id, title, meta_json FROM documents").fetchall()

    fixed_t: list[tuple[str, str, str]] = []
    fixed_a: list[tuple[str, str, list[str]]] = []
    skipped: list[str] = []

    for doc_id, title, meta_json in rows:
        if args.limit and (len(fixed_t) + len(fixed_a)) >= args.limit:
            break
        try:
            meta = json.loads(meta_json or "{}")
        except Exception:
            continue
        want_t = _glued_title(meta.get("title") or title or "")
        authors = [str(x) for x in (meta.get("authors") or [])]
        want_a = bool(authors) and all(_glued_name(x) for x in authors[:3])
        if not want_t and not want_a:
            continue
        try:
            blocks = layout_mod.page_blocks(s, doc_id, 1).get("blocks") or []
        except Exception as e:                                  # noqa: BLE001
            skipped.append(f"{doc_id}: 版面不可读（{type(e).__name__}）")
            continue
        if want_t:
            cand = next((str(b.get("text") or "").strip() for b in blocks
                         if str(b.get("role") or "") == "title" and str(b.get("text") or "").strip()), "")
            if cand and _cand_ok(cand) and _flat(cand) == _flat(meta.get("title") or title or ""):
                fixed_t.append((doc_id, meta.get("title") or title or "", cand))
            else:
                why = "候选不合格" if (cand and not _cand_ok(cand)) else "无法自证"
                skipped.append(f"{doc_id}: 标题{why}（版面={cand[:60]!r}）")
        if want_a:
            aff = next((str(b.get("text") or "") for b in blocks
                        if str(b.get("role") or "") == "affiliation"), "")
            head = aff.split("\n")[0]
            names = [_clean_name(x) for x in head.split(",")]
            names = [x for x in names if x]
            # 作者行常常带出机构（`…, Minyi Guo Peking University, Shanghai Qi Zhi Institute`）：
            # 取"字母序列与库里作者**恰好相等**"的**最长前缀**，机构名自然被切掉。
            want = _letters("".join(authors))
            acc, keep = "", 0
            for i, nm in enumerate(names):
                acc += nm
                if _letters(acc) == want:
                    keep = i + 1
                    break
            names = names[:keep]
            if len(names) >= 2 and _cand_ok_auth(names) and _letters("".join(names)) == want:
                fixed_a.append((doc_id, head, names))
            else:
                skipped.append(f"{doc_id}: 作者无法自证（版面={head[:70]!r}）")

    print(f"可自证修复：标题 {len(fixed_t)} 篇、作者 {len(fixed_a)} 篇；跳过 {len(skipped)} 篇")
    for doc_id, old, new in fixed_t[:20]:
        print(f"  T {doc_id}\n     - {old}\n     + {new}")
    for doc_id, _head, names in fixed_a[:20]:
        print(f"  A {doc_id}\n     + {', '.join(names)}")
    for s_ in skipped[:20]:
        print(f"  · {s_}")

    if not args.apply:
        print("\n（只报告；加 --apply 落盘）")
        return 0

    for doc_id, _old, new in fixed_t:
        domain, pid = doc_id.split("/", 1)
        mp = Path(settings.papers_dir) / domain / pid / "meta.json"
        if not mp.is_file():
            continue
        meta = json.loads(mp.read_text(encoding="utf-8"))
        meta["title"] = new
        mp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        con.execute("UPDATE documents SET title=? WHERE doc_id=?", (new, doc_id))
    for doc_id, _head, names in fixed_a:
        domain, pid = doc_id.split("/", 1)
        mp = ROOT / "papers" / domain / pid / "meta.json"
        if not mp.is_file():
            continue
        meta = json.loads(mp.read_text(encoding="utf-8"))
        meta["authors"] = names
        mp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        con.execute("UPDATE documents SET authors_json=? WHERE doc_id=?",
                    (json.dumps(names, ensure_ascii=False), doc_id))
    con.commit()
    con.close()
    print(f"已落盘：标题 {len(fixed_t)}、作者 {len(fixed_a)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
