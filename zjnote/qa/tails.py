"""遗留尾巴审计（v1.18.0，R17-⑤）：`zjnote qa tails`。

为什么需要（用户原话）："不要只做定点测试，做更广泛的抽查，我不要再看到历史原因留下的各种尾巴"。

本模块不针对某一个功能，而是**横向扫全库**，专抓"历史实现留下的不一致"，分四类：

| 编号 | 类别 | 典型尾巴 |
|---|---|---|
| T1 | DB ↔ 文件 | `documents` 有行但 `meta.json` 没了；裁图没有 `.rect` 戳；sidecar 没有对应图卡；译文 sidecar 用旧 block 号 |
| T2 | 遗留口径 | `page_layout.lv` 落后；`survey_slices` 指向已不存在的切片；`survey_runs.allowed` 里的引用键解析不了；`doc_tax.topic` 不在门类库里；`collection_docs` 脏引用 |
| T3 | 运行时垃圾 | `jobs` 里堆着上百条 terminated 记录；`ask_threads` 里的门禁残留 |
| T4 | 抽样不变量 | 抽样页上的重复块 / 空页 / junk 比例异常 / 图卡退化 / 热区精确率 / 译文完整性 |

设计口径：
  · 每条给**分子/分母/比率**，不给"看起来还行"；
  · 严重项设阈值（红），信息项只报告（黄）；
  · 抽样 seed 固定，任何人复跑得到同一批页。
"""
from __future__ import annotations

import json
import random
import re
import sqlite3
from pathlib import Path

# ---- 阈值（"量不到即红"）----
LIMITS = {
    "orphan_crop_ratio": 0.02,        # 无 .rect 戳 / 无对应图卡的裁图
    "stale_sidecar_ratio": 0.10,      # snap_version 落后的 sidecar
    "dangling_slice": 0,              # 指向不存在论文的切片
    "dangling_tax_topic": 0,          # 不在门类库里的方向
    "dangling_collection_doc": 0,     # 集合里指向不存在论文
    "dup_block_pages": 0.02,          # 同页重复块
    "empty_page_ratio": 0.02,         # 有行但零块
    "junk_heavy_ratio": 0.03,         # junk 占块数 >60% 的页
    "degenerate_fig": 0.05,           # 裁图退化成空白/纯色
    "stale_jobs": 150,                # 堆着的 terminated 任务条数（保留策略是 120 条）
}


def _rows(conn, sql, args=()):
    return conn.execute(sql, args).fetchall()


def scan(settings, *, sample: int = 200, seed: int = 20261104) -> dict:
    from zjnote.reading import layout as _layout
    from zjnote.reading import figures as _figs
    from zjnote.ingest import taxonomy as _tax

    conn = sqlite3.connect(str(Path(settings.data_dir) / "index.sqlite"), timeout=30)
    conn.row_factory = sqlite3.Row
    out: dict = {"stats": {}, "failures": [], "rows": [], "offenders": {}}
    papers = Path(settings.papers_dir)
    figs_dir = Path(settings.data_dir) / "figures"
    tr_dir = Path(settings.data_dir) / "translations"

    # ---------------- T1：DB ↔ 文件 ----------------
    docs = _rows(conn, "SELECT doc_id, domain, paper_id FROM documents")
    missing_meta, meta_src_missing = [], []
    for r in docs:
        pdir = papers / r["domain"] / r["paper_id"]
        if not pdir.is_dir():
            missing_meta.append(r["doc_id"])
        elif not (pdir / "meta.json").exists():
            meta_src_missing.append(r["doc_id"])
    out["stats"]["docs"] = len(docs)
    out["stats"]["docs_missing_dir"] = len(missing_meta)
    out["stats"]["docs_missing_meta"] = len(meta_src_missing)
    out["offenders"]["docs_missing_dir"] = missing_meta[:8]
    out["offenders"]["docs_missing_meta"] = meta_src_missing[:8]
    if missing_meta:
        out["failures"].append(f"T1 {len(missing_meta)} 篇文献在库里但目录不存在"
                               f"（例：{missing_meta[:3]}）")

    # T1b：**路径列**逐行对照磁盘（v1.19.0 第 9 轮补）。迁移只改了 doc_id/pdf_path，
    # `native_ref` 全库 1389 行仍是旧目录、33 行 pdf_path 是空串——上面按 domain/paper_id
    # 重算路径的检查抓不到这两类，只有读列本身才会露出来。
    path_rows = _rows(conn, "SELECT doc_id, domain, paper_id, native_ref, pdf_path, note_path,"
                            " has_pdf, has_note FROM documents")
    bad_ref, bad_pdf, bad_note, retired = [], [], [], []
    RETIRED_DOMS = ("optical-interconnect", "model-perf", "dc-network")
    for r in path_rows:
        want_dir = papers / r["domain"] / r["paper_id"]
        if (r["native_ref"] or "") != str(want_dir):
            bad_ref.append(f"{r['doc_id']}->{str(r['native_ref'] or '')[-40:]}")
        if r["has_pdf"] and not Path(r["pdf_path"] or "").is_file():
            bad_pdf.append(r["doc_id"])
        if r["has_note"] and not Path(r["note_path"] or "").is_file():
            bad_note.append(r["doc_id"])
        for col in (r["native_ref"] or "", r["pdf_path"] or "", r["note_path"] or ""):
            if any(f"/{d}/" in col for d in RETIRED_DOMS):
                retired.append(f"{r['doc_id']}::{col[-40:]}")
                break
    out["stats"].update({"path_rows": len(path_rows), "path_ref_stale": len(bad_ref),
                         "path_pdf_bad": len(bad_pdf), "path_note_bad": len(bad_note),
                         "path_retired_domain": len(retired)})
    out["offenders"].update({"path_ref_stale": bad_ref[:8], "path_pdf_bad": bad_pdf[:8],
                             "path_note_bad": bad_note[:8], "path_retired_domain": retired[:8]})
    if bad_ref:
        out["failures"].append(f"T1b {len(bad_ref)} 行 native_ref 与磁盘目录不一致（例：{bad_ref[:2]}）")
    if bad_pdf:
        out["failures"].append(f"T1b {len(bad_pdf)} 行 has_pdf=1 但 pdf_path 指向的文件不存在"
                               f"（例：{bad_pdf[:3]}）")
    if bad_note:
        out["failures"].append(f"T1b {len(bad_note)} 行 has_note=1 但 note_path 不存在"
                               f"（例：{bad_note[:3]}）")
    if retired:
        out["failures"].append(f"T1b {len(retired)} 处路径里仍含已退役的旧领域目录（例：{retired[:2]}）")

    # T1c：缓存目录名必须等于**现行 doc_id**（`/`→`__`）。迁移后实测 5 个目录还带更早的
    # 领域前缀（`dc-network__2401.02669` 其实是 `ml.attention/2401.02669`）——错位会让图卡、
    # 译文静默丢失，而按 doc_id 重算路径的检查完全看不见。
    _live = {r["paper_id"]: r["doc_id"] for r in _rows(conn, "SELECT doc_id, paper_id FROM documents")}
    bad_cache = []
    for base_dir, tag in ((figs_dir, "figures"), (tr_dir, "translations")):
        if not base_dir.is_dir():
            continue
        for d in base_dir.iterdir():
            if not d.is_dir() or "__" not in d.name:
                bad_cache.append(f"{tag}/{d.name}")
                continue
            pid = d.name.split("__", 1)[1]
            want = _live.get(pid)
            if want and d.name != want.replace("/", "__"):
                bad_cache.append(f"{tag}/{d.name}→{want.replace('/', '__')}")
    out["stats"]["cache_dirs_misnamed"] = len(bad_cache)
    out["offenders"]["cache_dirs_misnamed"] = bad_cache[:8]
    if bad_cache:
        out["failures"].append(f"T1c {len(bad_cache)} 个缓存目录名与现行 doc_id 不一致"
                               f"（图卡/译文会静默丢失，例：{bad_cache[:2]}）")

    # T8：图内文字 sidecar 的**几何不变量**（v1.19.0 第 9 轮）。
    # 实测 bug：`_ocr_only_items` 把 OCR 的**裁图像素**直接喂给"归一化→页坐标"的换算函数，
    # sidecar 里出现 `box_page=[8.17, 4.17, 340.46, 12.40]`（页宽的 300 倍）——前端按页宽换算后
    # 就是一个铺满图卡的巨框，正好复现用户报的"大文本块盖住小字"。坐标越界属于硬错误。
    geo_bad, dup_region, zero_size = [], [], []
    for f in (figs_dir.glob("*/p*.zh.json") if figs_dir.is_dir() else []):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            geo_bad.append(f"{f.parent.name}/{f.name}:unparsable")
            continue
        ids = [str(r.get("region_id")) for r in d.get("regions") or []]
        if len(ids) != len(set(ids)):
            dup_region.append(f"{f.parent.name}/{f.name}:{ids}")
        for r in d.get("regions") or []:
            for t in r.get("texts") or []:
                bp = t.get("box_page") or []
                if len(bp) != 4:
                    # v1.44.19：**"没有框"不等于"越界"**。侧车里有三类合法的无框条目：
                    # ① `box_dropped=outside_region`（框落在图区外，`_sanitize_regions` 摘掉）；
                    # ② `box_dropped=no_ink`（框底没有墨迹，前端本就不画——`fig_drop_blank_boxes`）；
                    # ③ `snap=unlocated`（OCR 没能定位回来）。
                    # 它们 `renderable()` 都为 False，**根本不会渲染**，也就不可能"渲染成巨框"。
                    # 旧判据把它们一并算成越界（实测 753 条全属这三类），属于误报。
                    if t.get("box_dropped") or str(t.get("snap")) == "unlocated":
                        continue
                    geo_bad.append(f"{f.name}:{r.get('region_id')}:len={len(bp)}")
                    continue
                try:
                    vals = [float(v) for v in bp]
                except Exception:
                    geo_bad.append(f"{f.name}:{r.get('region_id')}:nan")
                    continue
                if any(v < -0.02 or v > 1.02 for v in vals):
                    geo_bad.append(f"{f.parent.name}/{f.name}:{r.get('region_id')}"
                                   f":{[round(v, 2) for v in vals]}")
                elif vals[2] - vals[0] <= 0 or vals[3] - vals[1] <= 0:
                    zero_size.append(f"{f.parent.name}/{f.name}:{r.get('region_id')}")
    out["stats"].update({"fig_sidecars_geo_bad": len(geo_bad),
                         "fig_sidecars_dup_region": len(dup_region),
                         "fig_sidecars_zero_size": len(zero_size)})
    out["offenders"].update({"fig_sidecars_geo_bad": geo_bad[:6],
                             "fig_sidecars_dup_region": dup_region[:6]})
    if geo_bad:
        out["failures"].append(f"T8 {len(geo_bad)} 条图内文字框的页坐标越界（会渲染成巨框）"
                               f"（例：{geo_bad[:2]}）")
    if dup_region:
        out["failures"].append(f"T8 {len(dup_region)} 个 sidecar 里出现重复 region_id（同一图区两份热区）"
                               f"（例：{dup_region[:2]}）")

    # T9：图内文字 sidecar **不许有内部错误**（v1.20.0，R19-①）。
    # 旧实现把异常塞进 `snap_stats.error` / `extra_translate_error` 就当"识别完成"落盘，
    # 前端只看到"18 处已译"与"未识别"并存——用户报的那页就是这么来的（`_labels` 未绑定）。
    err_side = []
    for f in (figs_dir.glob("*/p*.zh.json") if figs_dir.is_dir() else []):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:
            err_side.append(f"{f.parent.name}/{f.name}:unparsable:{type(e).__name__}")
            continue
        for r in d.get("regions") or []:
            st = r.get("snap_stats") or {}
            for k in ("error", "extra_translate_error", "translation_error"):
                if r.get(k) or st.get(k):
                    err_side.append(f"{f.parent.name}/{f.name}:{r.get('region_id')}:{k}")
    out["stats"]["fig_sidecars_with_error"] = len(err_side)
    out["offenders"]["fig_sidecars_with_error"] = err_side[:8]
    if err_side:
        out["failures"].append(f"T9 {len(err_side)} 份图内文字 sidecar 带着内部错误落盘"
                               f"（前端会表现为「已译」与「未识别」并存，例：{err_side[:2]}）")

    # 裁图 / 戳 / sidecar
    crops = list(figs_dir.glob("*/p*_*.png"))
    crop_nostamp = [str(p.name) for p in crops if not p.with_suffix(".rect").exists()]
    stamp_nocrop = [str(p.name) for p in figs_dir.glob("*/p*_*.rect")
                    if not p.with_suffix(".png").exists()]
    sidecars = list(figs_dir.glob("*/p*.zh.json"))
    stale_side = []
    for s in sidecars:
        try:
            d = json.loads(s.read_text(encoding="utf-8"))
        except Exception:
            stale_side.append(str(s.name))
            continue
        if int(d.get("snap_version") or 0) != int(_figs._SNAP_VERSION):
            stale_side.append(f"{s.parent.name}/{s.name}")
    out["stats"].update({"crops": len(crops), "crops_no_stamp": len(crop_nostamp),
                         "stamps_no_crop": len(stamp_nocrop),
                         "sidecars": len(sidecars), "sidecars_stale": len(stale_side)})
    out["offenders"]["crops_no_stamp"] = crop_nostamp[:8]
    out["offenders"]["stamps_no_crop"] = stamp_nocrop[:8]
    out["offenders"]["sidecars_stale"] = stale_side[:8]
    if crops and len(crop_nostamp) / len(crops) > LIMITS["orphan_crop_ratio"]:
        out["failures"].append(f"T1 {len(crop_nostamp)}/{len(crops)} 张裁图没有 .rect 戳"
                               f"（无法判断是否过期）")
    if sidecars and len(stale_side) / len(sidecars) > LIMITS["stale_sidecar_ratio"]:
        out["failures"].append(f"T1 {len(stale_side)}/{len(sidecars)} 份图内文字 sidecar 版本落后"
                               f"（跑 `zjnote figures refresh`）")

    # 译文 sidecar：必须带 block_id（v1.13.0 前的文件没有）
    tr_files = list(tr_dir.glob("*/p*.json"))
    tr_noid, tr_empty = 0, 0
    for f in tr_files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        bl = d.get("blocks") or []
        if bl and not any(b.get("block_id") for b in bl):
            tr_noid += 1
        # 第四十三轮：只把"**该有**译文却空着"的页算空译。跳过块（`skipped` = 表格/代码/junk/
        # meta/参考文献范围）与空源块按设计没有译文，旧口径把它们算进来 ⇒ 永远有 3 页"空译"清不掉，
        # 而实际检查发现那 3 页的 3 个块分别是 table / 空源 figure / skip_reason=meta。
        need = [b for b in bl if not b.get("skipped")
                and (b.get("source") or b.get("text") or "").strip()]
        if need and not any((b.get("target") or b.get("zh") or b.get("text_zh") or "").strip()
                            for b in need):
            tr_empty += 1
    out["stats"].update({"tr_files": len(tr_files), "tr_without_block_id": tr_noid,
                         "tr_empty": tr_empty})
    if tr_noid:
        out["failures"].append(f"T1 {tr_noid} 份译文 sidecar 没有 block_id（旧格式，会对错块）")

    # ---------------- T2：遗留口径 ----------------
    lv_rows = {int(r["lv"] or 0): int(r["n"]) for r in
               _rows(conn, "SELECT lv, COUNT(*) n FROM page_layout GROUP BY lv")}
    out["stats"]["page_layout_by_lv"] = lv_rows
    lag = sum(n for lv, n in lv_rows.items() if lv < _layout._layout_version())
    out["stats"]["pages_layout_lag"] = lag

    # 切片 ↔ 论文
    dangling_slices = []
    for r in _rows(conn, "SELECT slug, kind, papers_cnt FROM survey_slices"):
        if int(r["papers_cnt"] or 0) <= 0:
            dangling_slices.append(f'{r["slug"]}(空)')
    # doc_tax 里的方向必须在门类库里
    known = {t["slug"] for t in _tax.topics()}
    dangling_tax = [r["doc_id"] for r in
                    _rows(conn, "SELECT doc_id, topic FROM doc_tax"
                                " WHERE topic IS NOT NULL AND topic != ''")
                    if r["topic"] not in known]
    # collections 脏引用
    dag_col = [r["doc_id"] for r in
               _rows(conn, "SELECT d.doc_id FROM collection_docs d"
                           " LEFT JOIN documents m ON m.doc_id=d.doc_id WHERE m.doc_id IS NULL")]
    out["stats"].update({"dangling_slices": len(dangling_slices),
                         "dangling_tax_topic": len(dangling_tax),
                         "dangling_collection_docs": len(dag_col)})
    out["offenders"].update({"dangling_slices": dangling_slices[:8],
                             "dangling_tax_topic": dangling_tax[:8],
                             "dangling_collection_docs": dag_col[:8]})
    if len(dangling_slices) > LIMITS["dangling_slice"]:
        out["failures"].append(f"T2 {len(dangling_slices)} 个切片是空的：{dangling_slices[:3]}")
    if len(dangling_tax) > LIMITS["dangling_tax_topic"]:
        out["failures"].append(f"T2 {len(dangling_tax)} 篇的 doc_tax.topic 不在门类库里"
                               f"（例：{dangling_tax[:3]}）")
    if len(dag_col) > LIMITS["dangling_collection_doc"]:
        out["failures"].append(f"T2 手动分类里有 {len(dag_col)} 条指向不存在的论文"
                               f"（例：{dag_col[:3]}）")

    # 旧标签是否还活着（`待分类` 这类垃圾类）
    tags_alive: dict[str, int] = {}
    for r in _rows(conn, "SELECT tags_json FROM documents"):
        try:
            for t in json.loads(r["tags_json"] or "[]"):
                tags_alive[str(t)] = tags_alive.get(str(t), 0) + 1
        except Exception:
            pass
    out["stats"]["legacy_tags"] = tags_alive
    if "待分类" in tags_alive:
        out["rows"].append({"check": "T2", "note": f"旧标签「待分类」仍挂在 "
                                                   f"{tags_alive['待分类']} 篇上（应迁为手动分类）"})

    # ---------------- T3：运行时垃圾 ----------------
    jobs_rows = {r["status"]: int(r["n"]) for r in
                 _rows(conn, "SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
    out["stats"]["jobs_by_status"] = jobs_rows
    terminated = sum(n for s, n in jobs_rows.items()
                     if s in ("done", "error", "timeout", "interrupted", "cancelled"))
    out["stats"]["jobs_terminated"] = terminated
    if terminated > LIMITS["stale_jobs"]:
        out["rows"].append({"check": "T3", "note": f"jobs 表堆了 {terminated} 条已结束任务"
                                                   f"（{jobs_rows}），需要按保留策略清理"})
    # T2b：`col--<slug>` 切片必须对应真实分类（v1.19.0 第 10 轮）。
    # 旧 `collect.delete` 只删分类与成员表，切片留在 `survey_slices` 里 → 综述页多一个点不开的空切片
    # （实测 V40 门跑完留下 `col--v40`）。
    col_orphans = [r["slug"] for r in _rows(
        conn, "SELECT slug FROM survey_slices WHERE kind='col' AND"
              " substr(slug, 6) NOT IN (SELECT slug FROM collections)")]
    out["stats"]["orphan_col_slices"] = len(col_orphans)
    out["offenders"]["orphan_col_slices"] = col_orphans[:8]
    if col_orphans:
        out["failures"].append(f"T2b {len(col_orphans)} 个分类切片没有对应分类：{col_orphans[:3]}")
    out["stats"]["ask_threads"] = int(_rows(conn, "SELECT COUNT(*) c FROM ask_threads")[0]["c"])
    out["stats"]["survey_runs"] = {r["mode"]: int(r["n"]) for r in
                                   _rows(conn, "SELECT mode, COUNT(*) n FROM survey_runs"
                                               " GROUP BY mode")}
    conn.close()

    # ---------------- T4：抽样不变量 ----------------
    conn = sqlite3.connect(str(Path(settings.data_dir) / "index.sqlite"), timeout=30)
    conn.row_factory = sqlite3.Row
    pages = _rows(conn, "SELECT doc_id, page FROM page_layout WHERE lv>=21 ORDER BY doc_id, page")
    conn.close()
    rnd = random.Random(seed)
    picked = rnd.sample(pages, min(sample, len(pages)))
    n_pages = dup_pages = empty_pages = junk_pages = junk_legit_pages = 0
    fig_total = fig_bad = 0
    role_hist: dict[str, int] = {}
    for r in picked:
        did, pg = r["doc_id"], int(r["page"])
        try:
            pb = _layout.page_blocks(settings, did, pg)
        except Exception:
            continue
        blocks = pb.get("blocks") or []
        n_pages += 1
        if not blocks and pb.get("lv"):
            empty_pages += 1
        for b in blocks:
            role_hist[str(b.get("role"))] = role_hist.get(str(b.get("role")), 0) + 1
        if blocks:
            junk_blocks = [b for b in blocks if b.get("junk") or b.get("role") == "junk"]
            junk = len(junk_blocks)
            # v1.18.0（R17-⑤）口径修正：**图文页天然 junk 多**——图里的刻度/图例被收进图卡后
            # 会标成 junk（这是设计），实测 `model-perf/2605.06544 p21`（13 块里 10 块是
            # 图表刻度标签 + 1 张 Figure 11）、`2309.06180 p10`（两张分面图）都属于正常。
            # 因此"junk 过多"只在**没有图卡、也不是参考文献页**时才算缺陷。
            has_fig = any(b.get("unit") == "figure" for b in blocks)
            ref_heavy = sum(1 for b in blocks if b.get("role") == "reference") >= 3
            # v1.27.0：**公式页/表格页同样天然 junk 多**。实测（T4 抽样）
            # `ml.moe/2610.00558 p18` 是公式附录（28/33 块是 `g(mA+el)−g(mA)=` 这类公式碎片）、
            # `ml.serving/2609.17475 p19` 是表格附录（40/49 块是 `153,600 / 131,071`、`9.732`
            # 这类单元格数值 + 3 个 table 块）。它们不是"正文被误判成 junk"，而是"本来就没有正文"。
            # 判据：junk 块里 ≥80% 是**非散文**（数字/公式/极短标签）⇒ 该页不算缺陷页。
            def _non_prose(t: str) -> bool:
                t = (t or "").strip()
                if not t:
                    return True
                if re.search(r"[=\u2212\u2211\u220f\u2264\u2265^_]", t):
                    return True                       # 公式特征
                if len(t.split()) <= 3 and not re.search(r"[a-z]{4,}", t):
                    return True                       # 数字/编号/极短标签
                return False

            _np = sum(1 for b in junk_blocks if _non_prose(b.get("text") or ""))
            junk_legit = junk > 0 and _np >= 0.8 * junk
            if junk_legit:
                junk_legit_pages += 1
            if junk / len(blocks) > 0.6 and not has_fig and not ref_heavy and not junk_legit:
                junk_pages += 1
            seen: dict[str, int] = {}
            dup = 0
            for b in blocks:
                if b.get("junk") or b.get("role") in ("reference", "caption"):
                    continue
                key = "".join((b.get("text") or "").split()).lower()
                if len(key) < 40:
                    continue
                if key in seen:
                    dup += 1
                else:
                    seen[key] = 1
            if dup:
                dup_pages += 1
        for b in blocks:
            f = b.get("fig") or {}
            if b.get("unit") != "figure" or not f.get("img"):
                continue
            fig_total += 1
            chk = f.get("check") or {}
            if chk.get("ok") is False:
                fig_bad += 1
    # ---- T5：译文完整性（抽样"已译页"；v1.18.0 R17-⑤）----
    # 为什么单列：v1.17.0 修过"摘要段没译文"，但当时只验了一篇；这里是**全库抽样**——
    # 已译页里仍可能有可见块拿不到译文（旧 sidecar 用位置号对不上、翻译中途失败留空壳）。
    tr_pages: list[tuple[Path, dict]] = []
    try:
        for f in sorted((Path(settings.data_dir) / "translations").glob("*/p*.json"))[:400]:
            try:
                tr_pages.append((f, json.loads(f.read_text(encoding="utf-8"))))
            except Exception:
                continue
        if tr_pages:
            rnd2 = random.Random(seed + 1)
            tr_pages = rnd2.sample(tr_pages, min(40, len(tr_pages)))
    except Exception:
        tr_pages = []
    tr_checked = tr_blocks = tr_missing = 0
    tr_offenders: list[str] = []
    for f, d in tr_pages:
        doc = str(d.get("doc_id") or f.parent.name.replace("__", "/"))
        page = int(d.get("page") or 0)
        if not page:
            m = re.search(r"p(\d+)\.json$", f.name)
            page = int(m.group(1)) if m else 0
        try:
            pb = _layout.page_blocks(settings, doc, page)
        except Exception:
            continue
        blocks = [b for b in pb.get("blocks") or []
                  if (b.get("role") or "") in ("body", "heading", "title", "abstract")
                  and not b.get("junk")]
        if not blocks:
            continue
        # 只统计"该有译文却没有"的块：sidecar 里带 skip_reason（机构行/公式/乱码/表格/代码）
        # 的条目是故意留空的，算成缺译会永远修不完（与 `translate.stale_pages` 同口径）。
        tgt: dict[str, dict] = {}
        for b in d.get("blocks") or []:
            bid = b.get("block_id")
            if bid:
                tgt[str(bid)] = b
        tr_checked += 1
        miss = 0
        for b in blocks:
            tr_blocks += 1
            ent = tgt.get(str(b.get("block_id")))
            if ent is None:
                miss += 1
                continue
            if str(ent.get("target") or ent.get("zh") or ent.get("text_zh") or "").strip():
                continue
            if ent.get("skipped") or ent.get("skip_reason"):
                continue
            miss += 1
        tr_missing += miss
        if miss:
            tr_offenders.append(f"{doc} p{page} 缺 {miss}/{len(blocks)}")
    stats4 = {"sampled_pages": n_pages, "tr_pages_checked": tr_checked,
              "tr_blocks": tr_blocks, "tr_blocks_missing": tr_missing,
              "dup_block_pages": dup_pages,
              "empty_pages": empty_pages, "junk_heavy_pages": junk_pages,
              "junk_heavy_legit_pages": junk_legit_pages,
              "figs": fig_total, "figs_degenerate": fig_bad}
    out["stats"].update(stats4)
    out["stats"]["role_hist"] = dict(sorted(role_hist.items(), key=lambda x: -x[1]))
    for key, lim, label in (("dup_block_pages", "dup_block_pages", "同页重复块"),
                            ("empty_pages", "empty_page_ratio", "有行但零块"),
                            ("junk_heavy_pages", "junk_heavy_ratio", "junk 占块数 >60%")):
        rate = stats4[key] / max(1, n_pages)
        if rate > LIMITS[lim]:
            out["failures"].append(f"T4 {label}：{stats4[key]}/{n_pages} 页（{rate:.1%}，"
                                   f"阈值 ≤{LIMITS[lim]:.0%}）")
    if tr_blocks:
        tr_rate = tr_missing / tr_blocks
        if tr_rate > 0.02:
            out["failures"].append(
                f"T5 已译页仍有可见块没译文：{tr_missing}/{tr_blocks}（{tr_rate:.1%}，阈值 ≤2%）"
                f"例：{tr_offenders[:3]}")
        elif tr_missing:
            out["rows"].append({"check": "T5", "note": f"已译页缺译 {tr_missing}/{tr_blocks}"
                                                       f"（{tr_rate:.1%}，阈值内）例：{tr_offenders[:2]}"})
    if fig_total and fig_bad / fig_total > LIMITS["degenerate_fig"]:
        out["failures"].append(f"T4 图卡退化：{fig_bad}/{fig_total} 张裁图像素校验不通过")

    # ---------------- T7：meta.json ↔ 索引行一致 ----------------
    # v1.19.0 第 9 轮实测：1323 行的 `documents.meta_json` 是**旧快照**（缺 tax、domain 还是旧值），
    # 5 行 venue 与 meta 不一致（meta 已升级成会议、索引仍写 arXiv）→ 列表页显示预印本、
    # 引用却是会议。这类"两边各说一套"的错位肉眼看不出来，只能逐行比。
    try:
        # 注意：T4/T5 段会把 `conn` 关掉，这里必须**自开一个连接**（否则报
        # "Cannot operate on a closed database"——第 9 轮实测被 T7 自己抓到）
        _c7 = sqlite3.connect(str(Path(settings.data_dir) / "index.sqlite"), timeout=30)
        _c7.row_factory = sqlite3.Row
        mism = {"venue": [], "doi": [], "year": [], "meta_json": []}
        for r in _rows(_c7, "SELECT doc_id, domain, paper_id, venue, doi, year, meta_json"
                            " FROM documents"):
            mp = papers / r["domain"] / r["paper_id"] / "meta.json"
            if not mp.exists():
                continue
            try:
                m = json.loads(mp.read_text(encoding="utf-8", errors="replace") or "{}")
            except Exception:
                mism["meta_json"].append(f"{r['doc_id']}::unparsable")
                continue
            if (m.get("venue") or "").strip() != (r["venue"] or "").strip():
                mism["venue"].append(f"{r['doc_id']}::{(r['venue'] or '')[:20]}")
            if (m.get("doi") or "").strip() != (r["doi"] or "").strip():
                mism["doi"].append(r["doc_id"])
            if str(m.get("year") or "") != (str(r["year"]) if r["year"] not in (None, "") else ""):
                mism["year"].append(r["doc_id"])
            try:
                dbm = json.loads(r["meta_json"] or "{}")
            except Exception:
                dbm = None
            if dbm != m:
                mism["meta_json"].append(r["doc_id"])
        _c7.close()
        out["stats"].update({"meta_venue_mismatch": len(mism["venue"]),
                             "meta_doi_mismatch": len(mism["doi"]),
                             "meta_year_mismatch": len(mism["year"]),
                             "meta_json_stale": len(mism["meta_json"])})
        out["offenders"].update({f"meta_{k}_mismatch": v[:8] for k, v in mism.items()})
        for k, label in (("venue", "venue"), ("doi", "doi"), ("year", "year"),
                         ("meta_json", "meta_json 快照")):
            if mism[k]:
                out["failures"].append(f"T7 {len(mism[k])} 行的 {label} 与 meta.json 不一致"
                                       f"（例：{mism[k][:2]}）")
    except Exception as exc:
        out["failures"].append(f"T7 量测失败：{type(exc).__name__}: {exc}")

    # ---------------- T8：书目核验台账（第四十五轮 · P0 红线）----------------
    # 用户 2026-11-25："文献引用的数据绝对不允许有任何谬误……必须准确"。
    # 门禁口径（三条都必须为 0）：
    #   ① `bib_bad_doi`：DOI 语法非法（占位符 `XX.XX/XXX.XX` / 页码串拼出来的假 DOI）；
    #   ② `bib_reason_missing`：`needs_review` 却没有写原因（等于"不知道为什么要人看"）；
    #   ③ `bib_missing`：整篇没有核验台账（= 从未核验过，历史尾巴）。
    # 不要求 `needs_review` 为 0 —— 有些文献（内部报告/无 DOI 的会议论文）外部源确实查不到，
    # 要求归零只会逼着人去编造。但它必须**逐条有原因**、且篇数可枚举。
    try:
        from zjnote.ingest.bibverify import doi_syntax_ok as _doi_ok
        _c8 = sqlite3.connect(str(Path(settings.data_dir) / "index.sqlite"), timeout=30)
        _c8.row_factory = sqlite3.Row
        cnt = {"verified": 0, "needs_review": 0, "unverified": 0, "missing": 0,
               "bad_doi": 0, "reason_missing": 0}
        bad_doi, no_reason, missing = [], [], []
        for r in _rows(_c8, "SELECT doc_id, domain, paper_id, doi, meta_json FROM documents"):
            mp = papers / r["domain"] / r["paper_id"] / "meta.json"
            m = {}
            if mp.exists():
                try:
                    m = json.loads(mp.read_text(encoding="utf-8", errors="replace") or "{}")
                except Exception:
                    m = {}
            bib = (m.get("bib") or {}) if isinstance(m.get("bib"), dict) else {}
            st = str(bib.get("status") or "")
            if st in ("verified", "needs_review", "unverified"):
                cnt[st] += 1
            else:
                cnt["missing"] += 1
                if len(missing) < 8:
                    missing.append(r["doc_id"])
            if st == "needs_review" and not str(bib.get("reason") or "").strip():
                cnt["reason_missing"] += 1
                if len(no_reason) < 8:
                    no_reason.append(r["doc_id"])
            _d = str(m.get("doi") or r["doi"] or "").strip()
            if _d and not _doi_ok(_d):
                cnt["bad_doi"] += 1
                if len(bad_doi) < 8:
                    bad_doi.append(f"{r['doc_id']}::{_d[:24]}")
        _c8.close()
        out["stats"].update({f"bib_{k}": v for k, v in cnt.items()})
        out["offenders"].update({"bib_bad_doi": bad_doi, "bib_no_reason": no_reason,
                                 "bib_missing": missing})
        if cnt["bad_doi"]:
            out["failures"].append(f"T8 {cnt['bad_doi']} 篇的 DOI 语法非法（假 DOI 绝不允许）"
                                   f"（例：{bad_doi[:2]}）")
        if cnt["reason_missing"]:
            out["failures"].append(f"T8 {cnt['reason_missing']} 篇标了 needs_review 却没写原因"
                                   f"（例：{no_reason[:2]}）")
        if cnt["missing"]:
            out["failures"].append(f"T8 {cnt['missing']} 篇没有书目核验台账（跑 "
                                   f"`scripts/bib_verify.py --scope needing --apply`）"
                                   f"（例：{missing[:2]}）")
    except Exception as exc:
        out["failures"].append(f"T8 量测失败：{type(exc).__name__}: {exc}")

    # ---------------- T9（**只统计、不判红**）：图内文字"译了但落不了位" ----------------
    # 第四十五轮实测（抽样 250 个侧车）：已译条目里 **36.2%** 无法渲染
    # （`snap=unlocated` / 框非法 —— OCR 没能把文字定位回页面）。
    # 这正是用户 ①"48 处一处未译"的真因：**不是没译，是译了看不见**。
    # 目前不做硬门禁：先让这个数进报表（可趋势化），修法（OCR 定位）单独立项，
    # 避免"阈值一调就绿"的自欺。
    try:
        import glob as _glob
        import random as _rand
        from zjnote.reading.figures import renderable as _renderable
        _files = _glob.glob(str(Path(settings.data_dir) / "figures" / "*" / "p*.zh.json"))
        _rand.seed(4504)
        _pick = _rand.sample(_files, min(120, len(_files))) if _files else []
        _tr = _lost = 0
        for _f in _pick:
            try:
                _j = json.loads(Path(_f).read_text(encoding="utf-8", errors="replace") or "{}")
            except Exception:
                continue
            for _r in (_j.get("regions") or []):
                for _t in (_r.get("texts") or []):
                    # ⚠ 只统计**真的翻了**的条目：`kind=symbol`（坐标刻度 `1.23`）的
                    # target 与 source 相同，本来就不该铺热区（`renderable()` 故意排除它们）。
                    # 把它们算进"译了但落不了位"会得出 36.2% 这种吓人的假数
                    # （实测 hpс.heterogeneous/2610.14280 p8：89 条全是刻度数字）。
                    if not str(_t.get("target") or "").strip():
                        continue
                    if str(_t.get("kind") or "") == "symbol":
                        continue
                    if str(_t.get("target") or "").strip() == str(_t.get("source") or "").strip():
                        continue
                    _tr += 1
                    try:
                        if not _renderable(_t):
                            _lost += 1
                    except Exception:
                        pass
        out["stats"].update({"fig_text_translated": _tr, "fig_text_unrenderable": _lost,
                             "fig_text_lost_rate": round(_lost / _tr, 4) if _tr else 0.0})
    except Exception as exc:
        out["stats"]["fig_text_lost_rate"] = -1.0

    # ---------------- T10（**硬门**）：图内文字侧车**内部不许自相矛盾** ----------------
    # 为什么加（第四十五轮实测）：2026-11-20 03:15 那次"孤儿区域清理"把 **133 页**的
    # `regions` 清成空数组，却没重算 `stats` —— 文件里 0 条区域、`stats.texts` 仍写着
    # 44/73/98 条。这种侧车**看起来"有内容"**：门禁按 stats 统计（W35 的译出率）、
    # 页面上也确实"这一页有图内文字"，但一条也铺不出来，而且**没有任何红灯**。
    # 判据取两个**可精确核对**的等式（派生值必须等于内容，与 `figures._recount` 同口径）：
    #   stats.regions == len(regions)  且  stats.texts == Σ len(region.texts)
    # 只判"自相矛盾"，不判"少"（OCR 覆盖不足走 W35，别混在一处）。
    try:
        _bad2, _empty_lying, _nfiles = fig_sidecar_stats_mismatch(settings)
        out["stats"].update({"fig_sidecar_stats_mismatch": len(_bad2),
                             "fig_sidecar_empty_but_stats": _empty_lying,
                             "fig_sidecars_scanned": _nfiles})
        if _bad2:
            out["failures"].append(
                f"T10 {len(_bad2)} 份图内文字 sidecar 的 stats 与实际内容不一致"
                f"（其中 {_empty_lying} 份 regions 为空却报有文本）：" + "；".join(_bad2[:5]))
    except Exception as exc:                                  # noqa: BLE001
        out["stats"]["fig_sidecar_stats_mismatch"] = -1
        out["failures"].append(f"T10 扫描失败：{type(exc).__name__}: {exc}")

    return {"gate": "tails", "pass": not out["failures"], **out}


def fig_sidecar_stats_mismatch(settings) -> tuple[list[str], int, int]:
    """T10 的可复用判据：侧车的 `stats` 必须等于**内容本身**。

    返回 `(不一致清单, 「regions 为空却报有文本」的份数, 扫描份数)`。
    抽出来是为了能单测（`scan()` 要连库，判据本身只需要 data_dir）。
    口径与 `figures._recount()` 一致：`stats.regions == len(regions)`、
    `stats.texts == Σ len(region.texts)`。只判自相矛盾，不判内容多少。
    """
    import glob as _glob2
    files = _glob2.glob(str(Path(settings.data_dir) / "figures" / "*" / "p*.zh.json"))
    bad: list[str] = []
    empty_lying = 0
    for f in files:
        try:
            j = json.loads(Path(f).read_text(encoding="utf-8", errors="replace") or "{}")
        except Exception:
            continue
        regs = j.get("regions") or []
        st = j.get("stats") or {}
        n_reg, n_tx = len(regs), sum(len(r.get("texts") or []) for r in regs)
        sr, stx = int(st.get("regions") or 0), int(st.get("texts") or 0)
        if sr != n_reg or stx != n_tx:
            bad.append(f"{j.get('doc_id') or '?'} p{j.get('page')}: "
                       f"regions={n_reg}/stats.regions={sr}, texts={n_tx}/stats.texts={stx}")
            if n_reg == 0 and stx > 0:
                empty_lying += 1
    return bad, empty_lying, len(files)


def scan_frontend(settings, *, port: int = 8788) -> dict:
    """T6：**前端死控件 / 控制台报错**（v1.18.0，R17-⑤）。

    为什么需要：历史门禁只覆盖"被点名的那几个按钮"（V10 四按钮、V13 阅读器工具条），
    其它视图的按钮有没有接线没人管（用户原话就是"历史原因留下的尾巴"）。
    做法：给 `EventTarget.prototype.addEventListener` 打桩，记录**哪些元素**注册过
    click/change 处理器；再遍历 DOM 里所有 `button[id]`/`select[id]`，凡是"既没有监听器、
    也没有 onclick/onchange、也不是表单提交按钮"的判为**死控件**。
    这条不依赖任何产品代码配合（打桩在页面脚本之前注入）。
    """
    import os
    import time as _t
    from pathlib import Path as _P

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_P.home() / ".cache" / "ms-playwright"))
    try:
        from zjnote.qa import browser as _brw
        ld, err = _brw._ensure_libs(settings)          # noqa: SLF001  复用同一套系统库自举
        if ld:
            os.environ["LD_LIBRARY_PATH"] = ld + (":" + os.environ["LD_LIBRARY_PATH"]
                                                  if os.environ.get("LD_LIBRARY_PATH") else "")
    except Exception:
        err = "库自举失败"
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:                             # noqa: BLE001
        return {"skipped": True, "reason": f"playwright 不可用：{type(e).__name__}: {e}",
                "views": [], "failures": []}
    hook = """
      window.__bound = new WeakSet();
      const AEL = EventTarget.prototype.addEventListener;
      EventTarget.prototype.addEventListener = function (type, fn, opt) {
        try { if (type === 'click' || type === 'change' || type === 'input' ||
                   type === 'submit' || type === 'keydown') window.__bound.add(this); } catch (e) {}
        return AEL.call(this, type, fn, opt);
      };
    """
    views = ["papers", "reader", "ask", "survey", "notes", "recommend", "settings"]
    base = f"http://127.0.0.1:{port}"
    out_views, failures = [], []
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(headless=True)
            ctx = br.new_context(viewport={"width": 1440, "height": 950})
            ctx.add_init_script(hook)
            try:
                for v in views:
                    page = ctx.new_page()
                    errs: list[str] = []
                    page.on("console", lambda m, e=errs: e.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda e, ee=errs: ee.append(str(e)))
                    try:
                        # v1.18.0（R17-⑤）：**不要用 networkidle**。门禁串行跑时机器很忙，
                        # `networkidle` 在 45s 内等不到配额就会假红（实测 settings 视图超时，
                        # 而人工打开只要 1s）。改成 domcontentloaded + 等"视图就绪"的显式条件。
                        page.goto(f"{base}/#{v}", wait_until="domcontentloaded", timeout=60000)
                        try:
                            page.wait_for_function(
                                "() => { const el = document.querySelector('#nav button.active');"
                                " return !!el; }", timeout=30000)
                        except Exception:
                            pass
                        _t.sleep(2.4)
                        info = page.evaluate("""() => {
                          const b = window.__bound;
                          // v1.18.0（R17-⑤）口径：**按钮必须有处理器**（它是"动作"）；
                          // select/input 是"取值"控件，通常在提交时被读，没有监听器属正常，
                          // 只作信息项上报（绝不把它们算缺陷，否则 9 个设置页输入框全是假红）。
                          const btns = [...document.querySelectorAll('button[id]')];
                          const vals = [...document.querySelectorAll('select[id], input[id]')];
                          const vis = (el) => el.offsetParent !== null;
                          const dead = [], bare = [];
                          for (const el of btns) {
                            if (el.disabled || el.type === 'submit' || !vis(el)) continue;
                            if (b.has(el) || el.onclick) continue;
                            dead.push('button#' + el.id);
                          }
                          for (const el of vals) {
                            if (el.disabled || !vis(el)) continue;
                            if (el.type === 'checkbox' || el.type === 'radio') continue;
                            if (b.has(el) || el.onclick || el.onchange || el.oninput) continue;
                            bare.push(el.tagName.toLowerCase() + '#' + el.id);
                          }
                          return {buttons: btns.filter(vis).length, dead, bare_value_controls: bare,
                                  title: document.title};
                        }""")
                        out_views.append({"view": v, **info, "console_errors": errs[:4]})
                        if errs:
                            failures.append(f"T6 {v} 视图控制台报错：{errs[0][:120]}")
                        if info["dead"]:
                            failures.append(f"T6 {v} 视图有 {len(info['dead'])} 个可见按钮没处理器："
                                            f"{info['dead'][:5]}")
                        if info.get("bare_value_controls"):
                            out_views[-1]["bare_note"] = (f"{len(info['bare_value_controls'])} 个"
                                                          f"取值控件无监听器（提交时读取，属正常）")
                    except Exception as e:                 # noqa: BLE001
                        failures.append(f"T6 {v} 视图量测失败：{type(e).__name__}: {str(e)[:100]}")
                    finally:
                        page.close()
            finally:
                br.close()
    except Exception as e:                                 # noqa: BLE001
        return {"skipped": True, "reason": f"{type(e).__name__}: {e}", "views": out_views,
                "failures": failures}
    return {"skipped": False, "views": out_views, "failures": failures,
            "dead_total": sum(len(v.get("dead") or []) for v in out_views)}


def report_markdown(result: dict) -> str:
    st = result.get("stats") or {}
    lines = ["# 遗留尾巴审计（zjnote qa tails）", "",
             f"- 结论：**{'通过' if result.get('pass') else '未通过'}**", "",
             "## T1 DB ↔ 文件", "",
             "| 指标 | 值 |", "|---|---|",
             f"| 文献行 / 缺目录 / 缺 meta | {st.get('docs')} / "
             f"{st.get('docs_missing_dir')} / {st.get('docs_missing_meta')} |",
             f"| 裁图 / 无 .rect 戳 / 戳无图 | {st.get('crops')} / "
             f"{st.get('crops_no_stamp')} / {st.get('stamps_no_crop')} |",
             f"| 图内文字 sidecar / 版本落后 | {st.get('sidecars')} / "
             f"{st.get('sidecars_stale')} |",
             f"| 译文 sidecar / 无 block_id / 空壳 | {st.get('tr_files')} / "
             f"{st.get('tr_without_block_id')} / {st.get('tr_empty')} |", "",
             "## T2 遗留口径", "",
             "| 指标 | 值 |", "|---|---|",
             f"| page_layout 版本分布 | {st.get('page_layout_by_lv')} |",
             f"| 空切片 / 悬空方向 / 悬空集合成员 | {st.get('dangling_slices')} / "
             f"{st.get('dangling_tax_topic')} / {st.get('dangling_collection_docs')} |",
             f"| 旧标签 | {st.get('legacy_tags')} |", "",
             "## T3 运行时垃圾", "",
             f"- jobs：{st.get('jobs_by_status')}（已结束 {st.get('jobs_terminated')} 条）",
             f"- 问答线程：{st.get('ask_threads')} · 综述版本：{st.get('survey_runs')}", "",
             "## T4 抽样不变量（seed 固定）", "",
             "| 指标 | 值 |", "|---|---|",
             f"| 抽样页 | {st.get('sampled_pages')} |",
             f"| 同页重复块 / 零块 / junk 过多 | {st.get('dup_block_pages')} / "
             f"{st.get('empty_pages')} / {st.get('junk_heavy_pages')} |",
             f"| 图卡 / 退化 | {st.get('figs')} / {st.get('figs_degenerate')} |",
             f"| 已译页抽检 / 缺译块 | {st.get('tr_pages_checked')} / {st.get('tr_blocks_missing')}"
             f"（共 {st.get('tr_blocks')} 块）|",
             f"| 角色分布 | {st.get('role_hist')} |", ""]
    rows = result.get("rows") or []
    if rows:
        lines += ["## 提示项（只报告）", ""] + [f"- {r.get('note')}" for r in rows] + [""]
    if result.get("failures"):
        lines += ["## 失败项", ""] + [f"- {f}" for f in result["failures"]] + [""]
    off = result.get("offenders") or {}
    if any(off.values()):
        lines += ["## 样例", ""]
        for k, v in off.items():
            if v:
                lines.append(f"- `{k}`：{v}")
    return "\n".join(lines) + "\n"
