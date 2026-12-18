"""种子分类导入（v1.53.9）：离线包 demo 库的可综述演示分类。

为什么需要
----------
离线包内置 3 篇 demo 论文，但低于 taxonomy 切片阈值（一级切片 ≥6 篇）且库里没有
`collections`，所以 `survey_slices=0`、综述页在 zip 里**实际空场**（用户侧全功能复核缺口）。
`col--<slug>` 切片没有最小篇数阈值，因此通用做法是：库根随带一份 `seed-collections.json`，
读侧在 DB `collections` 为空时导入一次，让 3 篇 demo 论文组成 `col--demo` 切片。

机制（不做特例）
----------------
* 数据文件是**通用 manifest**（`schema: zjnote-seed-collections/1`），不写死 demo/doc_id/名称；
  任何库根放一份即可（真实库不放这个文件 → 完全不受影响）。
* 触发条件：① DB `collections` 为空；② 库根存在 `seed-collections.json`；
  ③ 非只读启动（`create_app(readonly=True)` 不写库）；④ 幂等：第二次调用直接跳过。
* 只导入库内真实存在的论文（按 `F.iter_documents` 校验）；某分类一篇都匹配不到则不建空分类。
* 开关：`ZJNOTE_SEED_COLLECTIONS=0` 可显式停用（无需删文件）。
* 触发入口：`zjnote index build`、server 启动（`create_app`）、`zjnote survey slices`
  （`slices.refresh`）——三处走同一个 `import_seed_collections()`。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path

from zjnote.config import Settings
from zjnote.core import files as F
from zjnote.core import store

SEED_FILE = "seed-collections.json"
SEED_SCHEMA = "zjnote-seed-collections/1"
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_ENV_SWITCH = "ZJNOTE_SEED_COLLECTIONS"


def seed_path(settings: Settings) -> Path:
    """库根的种子分类文件路径（`<library_root>/seed-collections.json`）。"""
    return Path(settings.library_root) / SEED_FILE


def _enabled() -> bool:
    return str(os.environ.get(_ENV_SWITCH, "1")).strip().lower() not in ("0", "false", "no", "off")


def validate_seed_obj(obj: object, *, known_doc_ids: set[str] | None = None,
                      require_known: bool = True) -> list[str]:
    """校验种子分类 manifest 对象；返回问题清单（空 = 合法）。

    `known_doc_ids` 给出时，每个 doc_id 都必须真实存在（`require_known=True` 时缺失即报错）。
    纯函数，`build_offline.py --verify` 与单测共用同一组判据（构建器内有一份等价实现，
    因为构建器要能脱离 zjnote 包独立运行）。
    """
    probs: list[str] = []
    if not isinstance(obj, dict):
        return ["seed-collections: 顶层必须是 JSON 对象"]
    schema = str(obj.get("schema") or "")
    if schema != SEED_SCHEMA:
        probs.append(f"seed-collections: schema 应为 {SEED_SCHEMA!r}，实际 {schema!r}")
    cols = obj.get("collections")
    if not isinstance(cols, list) or not cols:
        probs.append("seed-collections: collections 必须是非空数组")
        return probs
    seen_slugs: set[str] = set()
    for i, c in enumerate(cols):
        if not isinstance(c, dict):
            probs.append(f"seed-collections: collections[{i}] 不是对象")
            continue
        slug = str(c.get("slug") or "")
        if not _SLUG_RE.match(slug):
            probs.append(f"seed-collections: collections[{i}].slug 非法：{slug!r}"
                         "（小写字母/数字/连字符，≤40 字符）")
        if slug in seen_slugs:
            probs.append(f"seed-collections: slug 重复：{slug}")
        seen_slugs.add(slug)
        name = str(c.get("name") or "").strip()
        if not name:
            probs.append(f"seed-collections: collections[{i}].name 不能为空")
        for k in ("note", "prompt"):
            if c.get(k) is not None and not isinstance(c.get(k), str):
                probs.append(f"seed-collections: collections[{i}].{k} 必须是字符串")
        dids = c.get("doc_ids")
        if not isinstance(dids, list) or not dids:
            probs.append(f"seed-collections: collections[{i}].doc_ids 必须是非空数组")
            continue
        if len(set(map(str, dids))) != len(dids):
            probs.append(f"seed-collections: collections[{i}].doc_ids 有重复")
        for d in dids:
            if not isinstance(d, str) or "/" not in d:
                probs.append(f"seed-collections: collections[{i}].doc_ids 含非法 doc_id：{d!r}")
                continue
            if known_doc_ids is not None and d not in known_doc_ids:
                if require_known:
                    probs.append(f"seed-collections: {slug} 的论文不在库内：{d}")
    return probs


def validate_seed_file(path: Path, *, known_doc_ids: set[str] | None = None,
                       require_known: bool = True) -> list[str]:
    """读取并校验库根的种子分类文件；不存在返回 `["缺 ..."]`（调用方按需决定是否报错）。"""
    p = Path(path)
    if not p.is_file():
        return [f"缺 {SEED_FILE}：{p}"]
    try:
        obj = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as e:
        return [f"{SEED_FILE} 不可读：{type(e).__name__}: {e}"]
    return validate_seed_obj(obj, known_doc_ids=known_doc_ids, require_known=require_known)


def _known_doc_ids(settings: Settings) -> set[str]:
    return {F.doc_id(domain, str(meta.get("id") or pdir.name))
            for domain, pdir, meta in F.iter_documents(settings)}


def import_seed_collections(settings: Settings, *, conn: sqlite3.Connection | None = None,
                            dry_run: bool = False) -> dict:
    """在 `collections` 为空时导入库根的种子分类（幂等、尽量不打扰真实库）。

    返回 `{"imported": bool, "reason": str, "collections": [{"slug","name","docs"}...],
    "skipped_docs": [...]}`。任何异常都转成 `reason`，**不向上抛**（启动路径不允许被它拖垮）。
    """
    path = seed_path(settings)
    if not path.is_file():
        return {"imported": False, "reason": "no_seed_file", "file": str(path),
                "collections": [], "skipped_docs": []}
    if not _enabled():
        return {"imported": False, "reason": "disabled_by_env", "file": str(path),
                "collections": [], "skipped_docs": []}
    own = conn is None
    conn = conn or store.connect(settings)
    try:
        try:
            n_col = conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0]
        except sqlite3.Error as e:
            return {"imported": False, "reason": f"db_not_ready: {type(e).__name__}: {e}",
                    "file": str(path), "collections": [], "skipped_docs": []}
        if int(n_col or 0) > 0:
            return {"imported": False, "reason": f"collections_not_empty({int(n_col)})",
                    "file": str(path), "collections": [], "skipped_docs": []}
        try:
            obj = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError) as e:
            return {"imported": False, "reason": f"seed_unreadable: {type(e).__name__}: {e}",
                    "file": str(path), "collections": [], "skipped_docs": []}
        known = _known_doc_ids(settings)
        probs = validate_seed_obj(obj, known_doc_ids=known, require_known=False)
        if probs:
            return {"imported": False, "reason": "seed_invalid: " + "; ".join(probs[:4]),
                    "file": str(path), "collections": [], "skipped_docs": []}
        created: list[dict] = []
        skipped: list[str] = []
        now = store.now()
        sort = 0
        for c in obj.get("collections") or []:
            docs = [d for d in c.get("doc_ids") or [] if d in known]
            skipped += [d for d in c.get("doc_ids") or [] if d not in known]
            if not docs:
                continue
            sort += 1
            slug = str(c["slug"])
            if not dry_run:
                conn.execute(
                    "INSERT OR IGNORE INTO collections(slug,name,note,prompt,kind,sort,"
                    "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (slug, str(c.get("name") or slug).strip(), str(c.get("note") or ""),
                     str(c.get("prompt") or ""), "seed", sort, now, now))
                for did in docs:
                    conn.execute("INSERT OR IGNORE INTO collection_docs(slug,doc_id,added_at)"
                                 " VALUES(?,?,?)", (slug, did, now))
            created.append({"slug": slug, "name": str(c.get("name") or slug),
                            "docs": len(docs)})
        if not dry_run and created:
            conn.commit()
            try:
                from zjnote.core import memo
                memo.invalidate("survey:slugs")
            except Exception:                                  # noqa: BLE001 - 记忆失效失败不影响导入
                pass
        return {"imported": bool(created) and not dry_run,
                "reason": ("imported" if created and not dry_run
                           else ("dry_run" if created else "no_matching_docs")),
                "file": str(path), "collections": created, "skipped_docs": skipped}
    finally:
        if own:
            conn.close()
