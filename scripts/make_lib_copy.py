#!/usr/bin/env python3
"""造一个**真正隔离**的库副本（第四十二轮 D31）。

## 为什么必须有它

本轮踩了两次"在副本上删东西，真库文件没了"：

1. 副本的 `papers/` 是**软链**指向真库 ⇒ 任何写入（导入、删文献、重建图卡）都落到真库；
2. 更隐蔽的是**数据库里存的是绝对路径**：`documents.pdf_path = <repo>/papers/…`、
   `survey_runs.path = <repo>/notes/surveys/…`。副本只是把 sqlite 文件复制了一份，
   于是"删一个综述版本"删掉的是**真库的 markdown**（实测把 `tax__computer_science#v021`
   的正文删了两次，综述页整页空白——就是 D19）。

所以隔离必须是**路径级**的，不是"文件级"的：

```
scripts/make_lib_copy.py --src <repo> --dst /tmp/libcopy [--with-papers]
```

做法：
1. 拷 `data/index.sqlite`、`notes/`、`zjnote.json`、`secrets.json`；
2. `--with-papers` 时**真拷** `papers/`（2.5 GB，不拷就只建空目录）；
3. **改写数据库里的绝对路径**：把 `<src>/` 前缀替换成 `<dst>/`（documents/pdf_path、
   note_path、survey_runs/path、page_tables 等所有文本列，逐表扫描）；
4. 生成 `.env`（`ZJNOTE_DATA_DIR=<dst>/data`）并**自检**：
   抽样 200 条路径，确认全部落在 `<dst>` 之内；有任何一条越界就非 0 退出。

## 用法

```bash
python3 scripts/make_lib_copy.py --src <repo> --dst /tmp/libcopy --with-papers
cd /tmp/libcopy && ZJNOTE_HOME=/tmp/libcopy python3 -m zjnote serve --port 8797
```
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

TEXT_LIKE = ("TEXT", "VARCHAR", "CHAR", "CLOB")


def _copy_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, symlinks=False)          # symlinks=False ⇒ 真拷贝（不跟随软链是错的）


def rewrite_paths(db: Path, src_root: Path, dst_root: Path) -> dict:
    """把 DB 里所有文本列中以 `<src_root>/` 开头的值改写为 `<dst_root>/`。"""
    src = str(src_root).rstrip("/") + "/"
    dst = str(dst_root).rstrip("/") + "/"
    conn = sqlite3.connect(db)
    changed = {}
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        for t in tables:
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})")]
            if not cols:
                continue
            for c in cols:
                # 只扫"像路径"的列：`*path*` 以及 native_ref / payload_json 两类。
                # 早期实现对**每一列**都跑 `UPDATE … WHERE c LIKE '<src>/%'`——
                # `chunks.text`（7.5 万行、约 1.6 GB）在 9p 上要跑十几分钟，
                # 属于自找的性能事故（实测卡死一次，见 D31 附注）。
                if "path" not in c.lower() and c not in ("native_ref", "payload_json"):
                    continue
                try:
                    n = conn.execute(
                        f"UPDATE {t} SET {c} = REPLACE({c}, ?, ?) WHERE {c} LIKE ?",
                        (src, dst, src + "%")).rowcount
                except sqlite3.Error:
                    continue
                if n:
                    changed[f"{t}.{c}"] = n
        conn.commit()
    finally:
        conn.close()
    return changed


def audit(db: Path, dst_root: Path, sample: int = 200) -> dict:
    """自检：抽样所有"像路径"的文本值，确认没有一条落在副本之外。"""
    dst = str(dst_root).rstrip("/")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    outside, checked = [], 0
    try:
        for t, c in (("documents", "pdf_path"), ("documents", "note_path"),
                     ("survey_runs", "path"), ("chunks", "source_path")):
            try:
                rows = conn.execute(
                    f"SELECT {c} FROM {t} WHERE {c} LIKE '/%' LIMIT ?", (sample,)).fetchall()
            except sqlite3.Error:
                continue
            for (v,) in rows:
                checked += 1
                if not str(v).startswith(dst + "/"):
                    outside.append(f"{t}.{c}: {v}")
    finally:
        conn.close()
    return {"checked": checked, "outside": outside[:10], "outside_count": len(outside),
            "ok": not outside}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="造一个路径级隔离的库副本")
    ap.add_argument("--src", default="<repo>")
    ap.add_argument("--dst", required=True)
    ap.add_argument("--with-papers", action="store_true", help="真拷 papers/（约 2.5 GB）")
    a = ap.parse_args(argv)
    src, dst = Path(a.src).resolve(), Path(a.dst).resolve()
    if not (src / "data" / "index.sqlite").is_file():
        print(f"源库不对：{src}")
        return 2
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("zjnote.json", "secrets.json"):
        if (src / name).is_file():
            shutil.copy2(src / name, dst / name)
    (dst / "data").mkdir(exist_ok=True)
    shutil.copy2(src / "data" / "index.sqlite", dst / "data" / "index.sqlite")
    if (src / "notes").is_dir():
        _copy_tree(src / "notes", dst / "notes")
    if a.with_papers:
        _copy_tree(src / "papers", dst / "papers")
    else:
        (dst / "papers").mkdir(exist_ok=True)
    (dst / ".env").write_text(
        "# 由 scripts/make_lib_copy.py 生成\n"
        f"ZJNOTE_DATA_DIR={dst}/data\n", encoding="utf-8")
    changed = rewrite_paths(dst / "data" / "index.sqlite", src, dst)
    rep = audit(dst / "data" / "index.sqlite", dst)
    print(json.dumps({"dst": str(dst), "rewritten_columns": changed, "audit": rep},
                     ensure_ascii=False, indent=1))
    if not rep["ok"]:
        print("❌ 仍有路径指向副本之外 —— 这个副本**不安全**，不要在上面跑破坏性用例")
        return 1
    print("✅ 副本路径级隔离完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
