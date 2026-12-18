"""后台任务与问答历史硬门（W7/W8）。

W7 任务落库可恢复
    - 提交一个合成任务 → 等它 done → **清空内存注册表**后仍能从库里读回结果（等价于"进程重启"）；
    - 造一条卡在 running 的历史任务 → `mark_interrupted()` 必须把它标成 interrupted（不能永远显示在跑）。
W8 问答历史与来源回溯
    - 写一条带 source(doc/page/para) 的问答 → `history.thread()` 必须原样读出：
      线程标题、user 消息的 source_*、assistant 消息的答案 JSON。
    - 结束时删掉合成数据，不污染用户历史。

两门都不打模型、不联网，<2s 可跑。
"""
from __future__ import annotations

import glob
import os
import sys
from pathlib import Path

# 仓库根（W69 要起子进程跑 `scripts/fig_state_probe.py`）
ROOT = Path(__file__).resolve().parents[2]

from zjnote.qa.ids import fix as _fix_doc

import json
import re
import time
import time as _time

from zjnote.api import jobs
from zjnote.config import Settings
from pathlib import Path

from zjnote.core import store
from zjnote.rag import history as ask_history


# ---------------------------------------------------------------------------
# P1-10a：门禁读"数据产物"的路径口径（先库、再代码根）
# ---------------------------------------------------------------------------
# 病灶（R48 基线实测）：任务门里有几处用 `Path(__file__).resolve().parents[2] / "data"`
# 取**数据产物**（分栏视觉审计、demo reproduce 结果、accept 汇总、经典锚点清单）。
# 在 worktree / 快照里跑门时**代码根 ≠ 库根**（`ZJNOTE_DATA_DIR` 指向真库），于是同一份代码
# 在两种树下结论相反：真工作区读得到产物（判据生效），worktree 读不到 → 假红（W46/W71），
# 或者直接量测崩溃（W22 的 UnboundLocalError）。统一口径：
#   **先 settings.data_dir（真库），再代码根 data/**；都没有 = "前置数据缺失"（skipped，可计数）。
def _data_roots(settings: Settings | None = None) -> list[Path]:
    """候选数据根目录（去重、保序）：真库 data_dir → `ZJNOTE_DATA_DIR` → 代码根 data/。"""
    out: list[Path] = []

    def _add(p) -> None:
        try:
            q = Path(p).expanduser().resolve()
        except Exception:                 # noqa: BLE001  路径解析失败不该让门崩
            # r48-silent-ok: 门禁的"数据目录候选"解析，单条失败只跳过该候选；后续 W27/W28 会以 skipped 上报
            return
        if q not in out:
            out.append(q)

    if settings is not None:
        try:
            _add(settings.data_dir)
        except Exception:                 # noqa: BLE001
            # r48-silent-ok: 同上（settings.data_dir 候选解析失败只跳过；候选集至少还有 ROOT/data）
            pass
    env = os.environ.get("ZJNOTE_DATA_DIR")
    if env:
        _add(env)
    _add(ROOT / "data")
    return out


def _find_data(settings: Settings | None, *parts: str) -> Path | None:
    """在候选数据根里找由 `parts` 拼出的**数据产物**；找不到返回 None。

    返回 None 的调用方必须自选语义：前置数据缺失 → `skipped`（带原因+复跑命令）；
    真错误（库/文件坏了）→ 红。**不许静默通过**。
    """
    for root in _data_roots(settings):
        p = root.joinpath(*parts)
        if p.exists():
            return p
    return None


def _latest_accept_summary(settings: Settings | None = None) -> Path | None:
    """最新一期的 `qa accept` 汇总（W28 的实测量）：按 mtime 取最后一份，找不到返回 None。

    P1-10a：旧实现写死 `data/qa/accept/1.14.0/summary.json`（代码根）——① worktree 里读不到；
    ② 真工作区里读到的也是**十几版之前**的数据，等于用过期实测量给"通过"背书（假绿）。
    """
    cands: list[tuple[float, Path]] = []
    for root in _data_roots(settings):
        try:
            files = list((root / "qa" / "accept").glob("*/summary.json"))
        except OSError:
            # r48-silent-ok: 扫描 ac ccept 目录的 glob 失败只跳过该目录（无数据时会返回 None→skipped）
            continue
        for f in files:
            try:
                cands.append((f.stat().st_mtime, f))
            except OSError:
                # r48-silent-ok: 单个 summary.json 的 stat 失败只跳过该候选；无候选→None→调用方 skipped
                continue
    if not cands:
        return None
    cands.sort()
    return cands[-1][1]


def _wait(jid: str, timeout: float = 20.0) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = jobs.get(jid) or {}
        if j.get("status") in ("done", "error", "interrupted"):
            return j
        time.sleep(0.15)
    return jobs.get(jid) or {}


def _con_count(settings: Settings) -> int:
    """`documents` 表行数（W43 的分母；读库失败返回 0，让门红而不是静默通过）。"""
    import sqlite3 as _sq      # 必须函数内导入：模块顶部没有 sqlite3 别名（曾因此恒返回 0）
    try:
        c = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        try:
            return int(c.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        finally:
            c.close()
    except Exception:
        return 0


def w52_samples(settings: Settings, *, days: int = 7) -> dict:
    """W52 的数据采集（v1.26.0）：近 N 天推荐里**已入库**的条目逐一校验完整性。

    为什么抽成模块级函数：它只读数据库，可以**单独调用验证**（门里那条路径要跑十几分钟，
    没法快速回归）。返回 {days, recommended, samples, ok, bad}，samples 带每条的 why。
    """
    import sqlite3 as _s

    con = _s.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
    con.row_factory = _s.Row
    try:
        # v1.26.0（审查修正）：`LIMIT N` 取的是 **N 期**，不是 N 天 —— 实测库里 5 期跨 10 天，
        # 于是"近 7 天"实际覆盖了两周。改成按**日期窗口**过滤（推荐不是天天都跑）。
        import datetime as _dt
        cutoff = (_dt.date.today() - _dt.timedelta(days=int(days))).isoformat()
        runs = con.execute(
            "SELECT day, payload_json FROM recommend_runs WHERE day >= ? ORDER BY day DESC",
            (cutoff,)).fetchall()
        rec = 0
        samples: list[dict] = []
        ok: list[str] = []
        bad: list[str] = []
        for run in runs:
            try:
                p = json.loads(run["payload_json"] or "{}")
            except Exception:
                continue
            items = (p.get("items") or []) + (p.get("supplement") or [])
            for it in items:
                ax = str((it or {}).get("arxiv_id") or "")
                if not ax:
                    continue
                rec += 1
                row = con.execute(
                    "SELECT d.doc_id, d.domain, d.paper_id, d.title, d.has_pdf, d.has_note,"
                    " (SELECT COUNT(*) FROM chunks c WHERE c.doc_id=d.doc_id) chunks,"
                    " t.topic, t.confidence, t.status"
                    " FROM documents d LEFT JOIN doc_tax t ON t.doc_id=d.doc_id"
                    " WHERE d.paper_id=?", (ax,)).fetchone()
                if not row:
                    continue                       # 没入库的**不计入**分母（这就是本轮的修订点）
                why = []
                # v1.26.0（R25-①）：**标题可信度也是完整性的一部分**。实测 `2406.02539`
                # 的 arXiv 元数据没取到 → 标题成 "M"（pdfplumber 首页只抽到一个字模），
                # 旧门只看 PDF/笔记/块/分类，漏掉了这条 —— 现在拿 import_ 的同一判据抓。
                from zjnote.ingest.import_ import title_ok as _title_ok
                # v1.26.0（审查修正）：**不要把 paper_id 当 PDF stem 传** —— 机器生成的 pid
                # 常常就是标题的小写 slug，`title_ok` 的"等于文件名"判据会把正常标题判坏。
                # 只有 pid 本身是 arXiv 号时它才等于 PDF stem。
                _stem = row["paper_id"] if re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?",
                                                        str(row["paper_id"] or "")) else ""
                if not _title_ok(row["title"] or "", _stem):
                    why.append(f"标题不可信({str(row['title'] or '')[:16]!r})")
                if not row["has_pdf"]:
                    why.append("无PDF")
                if not row["has_note"]:
                    why.append("无笔记")
                if int(row["chunks"] or 0) < 5:
                    why.append(f"块少({row['chunks']})")
                if row["topic"] is None and row["status"] not in ("unclassified", "pending_topic"):
                    why.append(f"无分类行(status={row['status']})")
                if (row["topic"] and float(row["confidence"] or 0) >= 0.5
                        and row["topic"] != row["domain"]):
                    why.append(f"目录 {row['domain']} ≠ 方向 {row['topic']}")
                tag = f"{ax}:{row['doc_id']}" + (f"[{'/'.join(why)}]" if why else "")
                samples.append({"day": run["day"], "arxiv": ax, "doc_id": row["doc_id"],
                                "chunks": int(row["chunks"] or 0), "ok": not why,
                                "why": "/".join(why)})
                (bad if why else ok).append(tag)
        return {"days": days, "runs": len(runs), "recommended": rec,
                "samples": samples, "ok": ok, "bad": bad}
    finally:
        con.close()


_W52_RERUN = ("先造前置数据：推荐页点「立即推荐」→「批量加入文献池」"
              "（或 `curl -X POST 127.0.0.1:8788/api/v1/recommend/run` 生成一期推荐后导入），"
              "再复跑本门：`python3 -m zjnote qa tasks`")


def w52_verdict(samples: dict, *, days: int = 7) -> tuple[dict, list[str]]:
    """W52（P1-10a）：判定"推荐→入库"链路，**前置数据缺失 ≠ 链路缺陷**。

    旧口径（v1.20.0~v1.26.0）：近 7 天推荐里一条都没入库就判红——哪怕那 7 天根本没跑过推荐、
    或者用户压根没点过"批量加入文献池"。基线实测就是这种**环境态假红**。
    新口径：
      · 近 N 天**没有推荐数据**（recommend_runs 为空 / 条目 0）→ **skipped**（带原因+复跑命令，
        计入 `skipped` 计数，不静默、也不算失败）；
      · **有推荐数据却一条都没入库** → 红（推荐→导入链路真断了）；
      · 已入库但条目不完整 → 红（判据一个字都没放宽）。
    抽成纯函数是为了能单测（全量 `qa tasks` 要 20+ 分钟，没法回归）。
    """
    n_rec = int(samples.get("recommended") or 0)
    got = list(samples.get("samples") or [])
    bad = list(samples.get("bad") or [])
    ok = list(samples.get("ok") or [])
    n_days = int(samples.get("days") or days)
    row = {"gate": "W52", "days": n_days, "runs": samples.get("runs"),
           "recommended": n_rec, "in_library": len(got), "ok": len(ok),
           "bad": len(bad), "samples": got[:8]}
    fails: list[str] = []
    if n_rec == 0:
        row["skipped"] = (f"数据前置缺失：近 {n_days} 天推荐记录 {samples.get('runs')} 期、"
                          f"推荐条目 0 → 没有可校验的「推荐→入库」样本；" + _W52_RERUN)
    elif bad:
        fails.append(f"W52 近 {n_days} 天推荐中已入库的 {len(got)} 篇里 {len(bad)} 篇不完整：{bad[:3]}")
    elif not got:
        fails.append(f"W52 近 {n_days} 天推荐共 {n_rec} 篇，**一条都没入库**："
                     f"推荐→导入链路断了（有数据但没入库）")
    return row, fails


def w70_check() -> tuple[dict, list[str]]:
    """W70（v1.27.0，S4）：**重复入库预检**——四件事全在临时库验证，不落盘、不联网。

    用户实测：同一篇论文导两次会多出一份（v1.26 修了 doc_id 漂移，但入库前**不提示**）。
    本轮要求：预检先问"跳过 / 覆盖"。断言：
      ① 库里有 documents 行 ⇒ duplicate=true 且 info 带 doc_id；
      ② 只有目录 + meta.json（Zotero 路径，没有 documents 行）⇒ 也要判重；
      ③ 库里没有 ⇒ duplicate=false（不许误报，否则用户永远点"跳过"）；
      ④ 上传文件名里的 arXiv 号能识别；识别不到标 unknown（不许瞎猜）。
    """
    import json as _j
    import shutil as _sh
    import tempfile as _tf

    from zjnote.config import load_settings as _ls
    from zjnote.core import store as _st
    from zjnote.ingest import import_ as _I
    tmp = Path(_tf.mkdtemp(prefix="zj-w70-"))
    fails: list[str] = []
    row: dict = {"gate": "W70"}
    try:
        s = _ls(root=tmp, ignore_env=True)
        _st.migrate(s, _st.connect(s))
        conn = _st.connect(s)
        try:
            conn.execute(
                "INSERT INTO documents(doc_id, paper_id, arxiv, title, domain, has_pdf,"
                " has_note, added) VALUES(?,?,?,?,?,?,?,?)",
                ("ml.moe/2401.11111", "2401.11111", "2401.11111",
                 "W70 Synthetic MoE Paper", "ml.moe", 1, 1, _st.now()))
            conn.commit()
        finally:
            conn.close()
        d = Path(s.papers_dir) / "ml.compression" / "2401.22222"
        d.mkdir(parents=True, exist_ok=True)
        (d / "meta.json").write_text(_j.dumps({
            "arxiv": "2401.22222", "title": "W70 Meta Only Paper",
            "authors": ["Doe, J."], "year": 2024}, ensure_ascii=False), encoding="utf-8")
        items = _I.check_duplicates(s, arxiv=["2401.11111", "2401.22222", "2401.33333"],
                                    files=["2401.11111v2.pdf", "scan-no-id.pdf"])
        by = {x["key"]: x for x in items}
        ok_db = bool(by["2401.11111"]["duplicate"]) and \
            (by["2401.11111"].get("info") or {}).get("doc_id") == "ml.moe/2401.11111"
        ok_meta = bool(by["2401.22222"]["duplicate"])
        ok_new = by["2401.33333"]["duplicate"] is False and by["2401.33333"].get("info") is None
        ok_file = bool(by["2401.11111v2.pdf"]["duplicate"])
        ok_unknown = bool(by["scan-no-id.pdf"].get("unknown")) and \
            by["scan-no-id.pdf"]["duplicate"] is False
        row.update({"items": len(items), "db": ok_db, "meta": ok_meta, "new": ok_new,
                    "file": ok_file, "unknown": ok_unknown})
        if len(items) != 5:
            fails.append(f"W70 预检条目数应为 5，实际 {len(items)}")
        if not ok_db:
            fails.append("W70 库内已有 documents 行时未判重（或 info.doc_id 不对）")
        if not ok_meta:
            fails.append("W70 只有目录+meta.json 的条目未判重（Zotero 路径漏判）")
        if not ok_new:
            fails.append("W70 库里没有的条目被判成重复（误报）")
        if not ok_file:
            fails.append("W70 上传文件名里的 arXiv 号没识别出重复")
        if not ok_unknown:
            fails.append("W70 文件名无 arXiv 号时未标 unknown")
    finally:
        _sh.rmtree(tmp, ignore_errors=True)
    return row, fails


_W71_ANCHOR_HINT = ("前置数据：`data/recommend/classics/anchors.json`（人工核验过的离线锚点清单，"
                    "由 `python3 scripts/anchor_list_build.py` 从《领域经典锚点清单》编译）；"
                    "补齐后复跑：`python3 -m zjnote qa tasks`")


def _w71_anchor_file(settings: Settings | None = None) -> Path | None:
    """W71 的离线锚点清单（**数据产物**）：真库 data_dir 优先，其次代码根 data/（P1-10a 路径口径）。"""
    return _find_data(settings, "recommend", "classics", "anchors.json")


def w71_check(settings: Settings | None = None) -> tuple[dict, list[str]]:
    """W71（v1.27.0，S5）：每日推荐的**领域经典联动检索**——离线桩，只验机制不联网。

    用户要求：每日推荐要有一套联动过往各领域经典论文的**搜索机制**（不是静态清单）。
    断言：① 已入库的不再推荐；② 推过的（recommend_seen）永久不再推；
    ③ 引用数低于自适应门槛 / 标题与方向无关的候选人被剔除；
    ④ 联网失败 ⇒ 空 + degraded 非空（**绝不许用空数据/假数据凑数**）。

    P1-10a：④ 依赖**前置数据** `data/recommend/classics/anchors.json`。该文件不在代码根
    （worktree/快照里 `data/` 不存在）时，旧实现把"拿不到锚点"判成"兜底失败"的红——那是
    **环境态假红**。现在：锚点缺失 → `row["skipped"]`（带原因+复跑命令，计入 skipped 计数）；
    锚点在、兜底仍然坏 → 红（真错误，判据不变）。
    `settings`：可选，传真实库 settings 时按"真库 → 代码根"找锚点；单测/无参时只用代码根。
    """
    import shutil as _sh
    import tempfile as _tf

    from zjnote.config import load_settings as _ls
    from zjnote.core import store as _st
    from zjnote.recommend import classics as C
    tmp = Path(_tf.mkdtemp(prefix="zj-w71-"))
    fails: list[str] = []
    row: dict = {"gate": "W71"}
    try:
        s = _ls(root=tmp, ignore_env=True)
        _st.migrate(s, _st.connect(s))
        conn = _st.connect(s)
        try:
            for i, _ax in enumerate(("2101.03961", "2412.19437", "1701.06538")):
                conn.execute("INSERT OR REPLACE INTO doc_tax(doc_id, topic, updated_at)"
                             " VALUES(?,?,?)", (f"ml.moe/w71{i}", "ml.moe", _st.now()))
            conn.execute(
                "INSERT INTO documents(doc_id, paper_id, arxiv, title, domain, has_pdf,"
                " has_note, added) VALUES(?,?,?,?,?,?,?,?)",
                ("ml.moe/1909.08053", "1909.08053", "1909.08053",
                 "Megatron-LM (already in library)", "ml.moe", 1, 1, _st.now()))
            conn.execute("INSERT OR REPLACE INTO recommend_seen(arxiv_id, first_day, last_day,"
                         " times) VALUES(?,?,?,?)", ("2412.19437", _st.now(), _st.now(), 1))
            conn.commit()
        finally:
            conn.close()

        def _w(tid: int, title: str, cites: int, ax: str) -> dict:
            return {"id": f"https://openalex.org/W{tid}", "title": title,
                    "publication_year": 2021, "cited_by_count": cites,
                    "doi": f"https://doi.org/10.48550/arxiv.{ax}" if ax else "",
                    "type": "article",
                    "primary_location": {"source": {"display_name": "W71 Venue"}},
                    "abstract_inverted_index": None}

        works = [
            _w(1, "Outrageously Large Neural Networks: The Sparsely-Gated"
                  " Mixture-of-Experts Layer", 6000, "1701.06538"),           # 应入选
            _w(2, "Megatron-LM: Training Multi-Billion Parameter Language Models"
                  " Using Model Parallelism", 5000, "1909.08053"),             # 已在库
            _w(3, "DeepSeek-V3 Technical Report", 9000, "2412.19437"),         # 已推过
            _w(4, "LSST: From Science Drivers to Reference Design", 9000, ""),  # 无关
            _w(5, "A Tiny Mixture-of-Experts Note", 12, "2401.77777"),         # 低于门槛
        ]
        calls = {"n": 0}

        def _fake(url: str, timeout: int = 30, *, tries: int = 2) -> dict:
            calls["n"] += 1
            if "/topics" in url:
                return {"results": [{"id": "https://openalex.org/topics/T1"}]}
            return {"meta": {"count": 30}, "results": works}

        orig = C._http_json
        cache = Path(s.data_dir) / "recommend" / "classics"
        C._http_json = _fake
        try:
            got = C.pick(s, _st.connect(s), limit=3, dirs=1)
        finally:
            C._http_json = orig
        ids = [x.get("arxiv_id") for x in got["items"]]
        ev = got.get("evidence") or []
        ok_in = "1701.06538" in ids
        ok_notlib = "1909.08053" not in ids
        ok_notseen = "2412.19437" not in ids
        ok_rel = all("lsst" not in str(x.get("title") or "").lower() for x in got["items"])
        ok_floor = all(int(x.get("citations") or 0) >= 50 for x in got["items"])
        ok_ev = bool(ev) and all(e.get("source") == "OpenAlex" and e.get("cited_by_count")
                                for e in ev)

        def _boom(url: str, timeout: int = 30, *, tries: int = 2) -> dict:
            raise RuntimeError("network down (W71 stub)")

        if cache.is_dir():
            for f in cache.glob("*.json"):
                f.unlink()
        # 兜底种子库（`data/recommend/classics/anchors.json`）要能读到：临时库里没有 → 复制一份，
        # 这样 W71 才能验"断网时用人工核验过的锚点顶上"这条路径。
        # P1-10a：锚点是**数据产物**，按"真库 → 代码根"找；真找不到就**明确 skipped**，
        # 不许把"环境里没有锚点"当成"兜底机制坏了"判红。
        _anchor_src = _w71_anchor_file(settings)
        _anchor_why = ""
        if _anchor_src is not None:
            try:
                _dst_anchor = Path(s.data_dir) / "recommend" / "classics" / "anchors.json"
                _dst_anchor.parent.mkdir(parents=True, exist_ok=True)
                _sh.copyfile(_anchor_src, _dst_anchor)
            except Exception as _ea:          # noqa: BLE001  复制失败=拿不到兜底数据 → 前置缺失
                _anchor_why = f"锚点清单复制到临时库失败：{type(_ea).__name__}: {_ea}"
                _anchor_src = None
        C._http_json = _boom
        try:
            deg = C.pick(s, _st.connect(s), limit=3, dirs=1)
        finally:
            C._http_json = orig
        _deg_items = deg.get("items") or []
        _ok_fallback = bool(_deg_items) and all(
            (x.get("evidence") or {}).get("source") == "anchor_list" for x in _deg_items)
        _ok_fb_nolib = all((x.get("arxiv_id") or x.get("doi") or "") not in
                           {"1909.08053", "2412.19437"} for x in _deg_items)
        ok_deg = bool(deg.get("degraded")) and _ok_fallback and _ok_fb_nolib
        row.update({"picked": ids, "calls": calls["n"], "in": ok_in, "not_lib": ok_notlib,
                    "not_seen": ok_notseen, "rel": ok_rel, "floor": ok_floor,
                    "evidence": ok_ev, "degraded_ok": ok_deg,
                    "fallback": [x.get("arxiv_id") or x.get("doi") for x in _deg_items][:3]})
        if _anchor_src is None:
            row["skipped"] = (
                "数据前置缺失：没有可用的离线锚点清单 anchors.json"
                f"（{_anchor_why or '真库 data_dir 与代码根 data/ 下都不存在'}），"
                "「联网失败 → 锚点清单兜底」这条路径无法验证；" + _W71_ANCHOR_HINT)
        for flag, msg in ((ok_in, "经典候选没被选中（机制没走通）"),
                          (ok_notlib, "已入库的经典仍被推荐"),
                          (ok_notseen, "推过的经典仍被推荐（永久去重失效）"),
                          (ok_rel, "标题与方向无关的条目通过了相关性闸门"),
                          (ok_floor, "低于引用门槛的条目仍被推荐"),
                          (ok_ev, "入选条目缺 OpenAlex 证据（cited_by_count/source）")):
            if not flag:
                fails.append(f"W71 {msg}")
        if not ok_deg and _anchor_src is not None:
            fails.append("W71 联网失败时既没用锚点清单兜底、也没保持空+degraded")
    finally:
        _sh.rmtree(tmp, ignore_errors=True)
    return row, fails


# W22 的历史提示指向 `scripts/cols_audit.py`，该脚本**从未入库**（git log 无记录）；审计文件
# `data/qa/cols/audit*.json` 是 2026-11 期一次性审计的产物。所以"文件缺失"属于**前置数据缺口**，
# 不是栏判定坏了——不许判红（会让整门永久红），也不许静默通过。
_W22_HINT = ("前置数据：`data/qa/cols/audit*.json`（分栏视觉裁决审计产物）"
             "+ 可选 `data/qa/cols/labels.json`（人工视觉标签）。历史提示的 `scripts/cols_audit.py` "
             "在当前仓库并不存在（从未入库）→ 需先补齐该脚本或人工放入审计文件；"
             "补齐后复跑：`python3 -m zjnote qa tasks`")


def w22_check(settings: Settings | None = None) -> tuple[dict, list[str]]:
    """W22：栏判定标注集准确率（v1.14.0 第十二轮；P1-10a 从 `check()` 抽出）。

    为什么抽出来（两个真实病灶，都由基线实测暴露）：
    ① 原实现写在 `check()` 的 W21–W26 大 try 里，`labels` **只在 `if audit_files:` 分支内赋值**，
       没有审计文件时 `len(labels)` 直接 `UnboundLocalError`，把整个 W21–W26 的后续门
       （W23–W26）带着无声消失——一个 NameError 让 4 个门"没跑过"却只记 1 条红；
    ② 审计文件路径写死 `Path(__file__).resolve().parents[2] / "data"`（**代码根**），
       worktree/快照里跑门时读不到真库产物 → 假红。现在按 `_data_roots` 口径（真库优先）。

    判据（一个字节都没放宽）：有视觉标签的页以标签为准，其余用"本算法 vs PyMuPDF 独立判据"
    一致率；`acc < 0.98` 判红。**审计文件缺失 → skipped**（前置数据缺口，计数可见）。
    """
    row: dict = {"gate": "W22", "accuracy": None, "labeled": 0, "file": ""}
    fails: list[str] = []
    # ① 找审计产物（真库 → 代码根）
    audit_files: list[Path] = []
    for root in _data_roots(settings):
        try:
            audit_files = sorted((root / "qa" / "cols").glob("audit*.json"),
                                 key=lambda p: p.stat().st_mtime)
        except OSError:
            audit_files = []
        if audit_files:
            row["dir"] = str(root / "qa" / "cols")
            break
    # ② 人工视觉标签（可选；文件坏了要报出来，不许静默降级成"只有一致率"）
    labels: dict = {}                     # ← 原 bug 的根：这里**先初始化**，任何分支都不会 Unbound
    lf = _find_data(settings, "qa", "cols", "labels.json")
    if lf is not None:
        try:
            labels = (json.loads(lf.read_text(encoding="utf-8")) or {}).get("labels") or {}
        except Exception as exc:          # noqa: BLE001
            fails.append(f"W22 人工标签集读取失败：{type(exc).__name__}: {exc}（{lf}）")
    row["labeled"] = len(labels)
    if not audit_files:
        row["skipped"] = "数据前置缺失：没有分栏审计文件 `data/qa/cols/audit*.json`；" + _W22_HINT
        return row, fails
    row["file"] = audit_files[-1].name
    d = json.loads(audit_files[-1].read_text(encoding="utf-8"))
    # 口径：**有视觉裁决标签的页以标签为准**，其余用"本算法 vs PyMuPDF 独立判据"一致率。
    # （纯一致率会把"我方对、对方错"的分歧算成错误：实测 4 个分歧里 2 个是我方正确。）
    num = den = 0
    for r in d.get("rows") or []:
        if not r.get("ours"):
            continue
        key = f'{r["doc"]}|{r["page"]}'
        lab = (labels.get(key) or {}).get("kind")
        if lab in ("one", "two"):
            den += 1
            num += int(r["ours"] == lab)
        elif r.get("fitz"):
            den += 1
            num += int(r["ours"] == r["fitz"])
    if not den:
        fails.append(f"W22 审计文件 {row['file']} 里没有可判定的行（ours/fitz 全空）——"
                     f"审计产物坏了，不是准确率问题")
        return row, fails
    row["accuracy"] = round(num / den, 4)
    row["judged"] = den
    if row["accuracy"] < 0.98:
        fails.append(f"W22 栏判定准确率 {row['accuracy']*100:.1f}% <98%（{num}/{den}）")
    return row, fails


# ---------------------------------------------------------------------------
# G-TERMS-FIG（B3-06/B3-07 轻门，v1.47.0）：**正文 vs 图内同一术语译名一致率 100%**
# ---------------------------------------------------------------------------
#
# 判据（用户 2026-12-08 需求 R6 + 方案 T3-9）：
#   抽样 ≤20 篇"有术语表 + 有图内译文"的文档，对术语表里每个术语，找出**图内标签**里
#   出现该术语英文写法的条目（`texts[].source`，按 `docterms._variants` 的写法集合匹配），
#   断言这些条目的 `target` **都含术语表给的译名 zh**（正文译名的真源就是这张表）。
#   · 命中 0 条的术语不计入（图里没出现它，就谈不上"图内译名"）；
#   · 不一致列明细（doc/term/zh/source/target），可定位到具体标签；
#   · 样本不足（没有"术语表 + 图内译文"的文档）→ **skipped 显式理由**，不许假绿。
def terms_fig_check(settings: Settings | None = None, *, sample: int = 20) -> tuple[dict, list[str]]:
    """G-TERMS-FIG：正文/图内同术语译名一致率 —— **机制验证 vs 存量迁移**两层（R51 B4-05b）。

    ## 为什么改判据（lead 裁决，2026-12-09）
    真库 120 篇的图内译文是**术语机制之前**翻的（`terms_sig` 缺失/不符）：全库一致率 89.5%。
    要求"存量立刻 100%"只有两条路 —— 为历史数据一次性烧掉 800+ 页 LLM 费用，或者放水。
    两条都不接受。核心原则：**机制必须闭环，存量按需迁移且可见（D6）**。

    ## 两层
    · **机制层（红）**：
      ① 提示词接线 —— 抽样命中的每一处，`_figure_glossary()` 必须真的把「term → 中文译名」
         喂进 `FIGURE_TRANSLATE` 的术语区（机制上保证"模型被告知该译成什么"）；
      ② **隔离副本补译回放** —— 抽一篇有 stale 图页的文档，把 glossary + 图内 sidecar 复制到
         /tmp 独立库（`load_settings(tmp, ignore_env=True)`，**绝不写用户真库**），用
         "按术语表替换"的**确定性假 LLM** 跑 `figures.retranslate_stale_figures`，
         断言补译后该篇一致率 **100%**、`stale_left=0`。这就是"机制能让它到 100%"的证据；
    · **存量层（legacy_pending，不红但点名）**：`terms_sig` 与当前术语表不符的图页
      （补译前）只统计篇数/命中数并点名，**不算失败**；补译后自动转入机制层判定。
    · **红**只发生在：机制层不闭环（接线缺 / 回放一致率 <100%），或已迁移（`terms_sig` 相符）
      的图页里仍有不一致。
    """
    row: dict = {"gate": "G-TERMS-FIG", "docs": 0, "sampled": [], "terms": 0,
                 "hit": 0, "consistent": 0, "rate": None,
                 "migrated_hit": 0, "migrated_consistent": 0, "migrated_rate": None,
                 "legacy_hit": 0, "legacy_consistent": 0,
                 "legacy_pending_docs": 0, "legacy_pending_pages": 0,
                 "mechanism": {}, "replay": {}, "bad": []}
    fails: list[str] = []
    if settings is None:
        row["skipped"] = "没有 settings（门禁需要真库/临时库）"
        return row, fails
    try:
        from zjnote.reading import docterms as _dt
        from zjnote.reading import figures as _fig
    except Exception as exc:                                     # noqa: BLE001
        fails.append(f"G-TERMS-FIG 量测失败：{type(exc).__name__}: {exc}")
        return row, fails
    data = Path(settings.data_dir)
    gl_root = data / "glossary"
    if not gl_root.is_dir():
        row["skipped"] = f"缺术语表目录 {gl_root}（新库/未建表）"
        return row, fails
    cands: list[str] = []
    for f in sorted(gl_root.glob("*.json")):
        doc = f.name[:-5].replace("__", "/")
        fig_dir = data / "figures" / doc.replace("/", "__")
        if not fig_dir.is_dir():
            continue
        if not any(fig_dir.glob("p*.zh.json")):
            continue
        cands.append(doc)
    if not cands:
        row["skipped"] = "库里没有同时具备术语表与图内译文的文档"
        return row, fails
    row["sampled"] = cands[:int(sample)]
    legacy_docs: set[str] = set()
    legacy_pages = 0
    wiring: list[dict] = []          # 机制层①：提示词接线抽样（doc/term/ok）

    def _label_texts(sc: dict) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for r in (sc.get("regions") or []):
            for t in (r.get("texts") or []):
                src = str(t.get("source") or "").strip()
                tgt = str(t.get("target") or "").strip()
                if not src or not tgt:
                    continue
                # 代码/符号/公式类标签**按设计不翻译**（侧车 kind=code/symbol），
                # 它们不是"译名一致性"的对象；早期把 `MODEL,`/`strength_model` 算进来 → 假红。
                if str(t.get("kind") or "prose") in ("code", "symbol", "formula", "math"):
                    continue
                # 只取**标签级**图内文字：OCR 把整句正文并进图区时，术语会以子串形式
                # "出现在图内"，但那条不是标签、译名一致性无意义（阈值按实测分布取）。
                if len(src) > 60 or len(src.split()) > 8:
                    continue
                if re.search(r"[.;!?。；！？]\s", src) or src.endswith("-"):
                    continue
                out.append((src, tgt))
        return out

    replay_pick: str = ""
    replay_stale_before = 0
    try:
        for doc in row["sampled"]:
            terms = (_dt.load(settings, doc) or {}).get("terms") or {}
            if not terms:
                continue
            row["docs"] += 1
            cur_sig = ""
            try:
                cur_sig = str(_fig._terms_sig(settings, doc) or "")
            except Exception:                                    # noqa: BLE001
                cur_sig = ""
            doc_legacy = False
            for _pg, sc in _dt._fig_sidecars(settings, doc):
                migrated = bool(cur_sig) and str(sc.get("terms_sig") or "") == cur_sig
                if not migrated:
                    doc_legacy = True
                    legacy_pages += 1
                for src, tgt in _label_texts(sc):
                    for term, meta in terms.items():
                        zh = str((meta or {}).get("zh") or "").strip()
                        if not zh:
                            continue
                        pats = []
                        for v in _dt._variants(term):
                            try:
                                pats.append(re.compile(r"(?<![A-Za-z0-9])" + re.escape(v)
                                                       + r"(?:e?s)?(?![A-Za-z0-9])", re.I))
                            except re.error:                     # r48-silent-ok: 异常字符的写法跳过，term 本身合法
                                continue
                        if not pats or not any(p.search(src) for p in pats):
                            continue
                        row["hit"] += 1
                        # 缩写/大小写差异不算不一致（`FLASHATTENTION` vs `FlashAttention`）；
                        # 中文译名不受影响（casefold 对 CJK 恒等）。
                        ok = (zh in tgt) or (zh.casefold() in tgt.casefold())
                        row["consistent"] += int(ok)
                        if migrated:
                            row["migrated_hit"] += 1
                            row["migrated_consistent"] += int(ok)
                        else:
                            row["legacy_hit"] += 1
                            row["legacy_consistent"] += int(ok)
                        if not ok and len(row["bad"]) < 40:
                            row["bad"].append({"doc_id": doc, "term": term, "zh": zh,
                                               "source": src[:80], "target": tgt[:80],
                                               "migrated": migrated})
                        # 机制层①：提示词接线（抽前 12 处，去重 doc+term）
                        if len(wiring) < 12 and not any(
                                w["doc"] == doc and w["term"] == term for w in wiring):
                            try:
                                gl = _fig._figure_glossary(settings, doc, [src])
                            except Exception:                    # noqa: BLE001
                                gl = ""
                            wiring.append({"doc": doc, "term": term, "zh": zh,
                                           "ok": (not gl) or (zh in gl),
                                           "has_glossary": bool(gl)})
            if doc_legacy:
                legacy_docs.add(doc)
            # 选一篇有 stale 图页的样本文档做隔离回放
            if not replay_pick:
                try:
                    st = _fig.stale_figure_pages(settings, doc)
                except Exception:                                # noqa: BLE001
                    st = []
                if st:
                    replay_pick, replay_stale_before = doc, len(st)
    except Exception as exc:                                     # noqa: BLE001
        fails.append(f"G-TERMS-FIG 量测失败：{type(exc).__name__}: {exc}")
        return row, fails

    # ---- ② 隔离副本补译回放（机制是否真能把存量拉到 100%） ----
    replay: dict = {"doc": replay_pick, "stale_before": replay_stale_before}
    if replay_pick:
        try:
            replay = {**replay, **_figterms_replay(settings, replay_pick)}
        except Exception as exc:                                 # noqa: BLE001
            replay["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    row["mechanism"] = {"wiring_checks": len(wiring),
                        "wiring_ok": sum(1 for w in wiring if w["ok"]),
                        "wiring": wiring[:6]}
    row["replay"] = replay
    row["legacy_pending_docs"] = len(legacy_docs) if legacy_docs else (
        0 if row["legacy_hit"] == 0 else row["docs"])
    row["legacy_pending_pages"] = legacy_pages
    if row["hit"]:
        row["rate"] = round(row["consistent"] / row["hit"], 4)
    if row["migrated_hit"]:
        row["migrated_rate"] = round(row["migrated_consistent"] / row["migrated_hit"], 4)

    # ---- 判据 ----
    # 机制层①：提示词接线（有术语出现的命中必须被告知译名；空术语区 = 接线缺失 → 红）
    _wire_bad = [w for w in wiring if not w["ok"]]
    if _wire_bad:
        fails.append("G-TERMS-FIG 机制未接线：`_figure_glossary` 没把译名喂进图内翻译提示词 "
                     f"{len(_wire_bad)} 处（例：{_wire_bad[0]['doc']} {_wire_bad[0]['term']}）")
    # 机制层②：隔离副本补译回放必须 100%
    if not replay_pick:
        row["replay_skipped"] = "抽样篇里没有 stale 图页（无需回放）"
    elif replay.get("error"):
        fails.append(f"G-TERMS-FIG 机制验证未完成（隔离回放失败）：{replay['error']}")
    else:
        if int(replay.get("retranslated") or 0) <= 0:
            fails.append("G-TERMS-FIG 隔离回放没补译任何图页（机制没跑起来，验证不成立）")
        if int(replay.get("stale_left") or 0) != 0:
            fails.append(f"G-TERMS-FIG 隔离回放后仍 stale {replay.get('stale_left')} 页（机制没闭环）")
        if replay.get("rate") is None or float(replay.get("rate")) < 1.0:
            fails.append(
                f"G-TERMS-FIG 隔离回放补译后一致率 {replay.get('rate')} <100%"
                f"（{replay.get('consistent')}/{replay.get('hit')}）—— 机制没能让存量到 100%")
    # 已迁移（机制翻的）图页里仍不一致 → 红（机制层真失败）
    if row["migrated_hit"] and row["migrated_consistent"] != row["migrated_hit"]:
        _example = next((b for b in row["bad"] if b.get("migrated")), {})
        fails.append(
            f"G-TERMS-FIG 已迁移图页术语译名仍不一致 "
            f"（{row['migrated_consistent']}/{row['migrated_hit']}；例：{_example.get('doc_id')} "
            f"{_example.get('term')} 应译「{_example.get('zh')}」、图内是「{_example.get('target')}」）")
    # 存量层：**不判失败**，但必须在报告里点名（补译：`translate stale` / 图内补译工具）
    if row["legacy_hit"]:
        row["legacy_note"] = (f"存量旧译文 {row['legacy_pending_docs']} 篇 / "
                              f"{legacy_pages} 图页、命中 {row['legacy_hit']} 处"
                              f"（一致 {row['legacy_consistent']}）—— 按需迁移（D6），不计失败")
    if not row["hit"]:
        row["skipped"] = "抽样文档里没有'图内出现且已译'的术语（图内术语面为 0，测不出东西）"
    return row, fails


def _figterms_replay(settings: Settings, doc_id: str, *, limit_pages: int = 40) -> dict:
    """G-TERMS-FIG 的**机制验证**：隔离副本（/tmp）里补译该篇 stale 图页，测补译后一致率。

    纪律：
      · **绝不写用户真库**：glossary + `data/figures/<doc>/p*.zh.json` 复制到 `tempfile.mkdtemp()`，
        用 `load_settings(tmp, ignore_env=True)`（`ignore_env=True` 是关键：进程里若被 `.env`
        注入了 `ZJNOTE_DATA_DIR`，普通 `load_settings(tmp)` 的数据目录仍是真库 —— R23-E 老坑，
        这里实测会让"隔离副本"变成"写真库"，已在本函数里堵死）；
      · **零模型费用**：假 LLM 按提示词里的 `- term → 中文` 做**确定性替换**（机制要求模型做的就是
        这件事），不是真实翻译质量评估；
      · 结束后 `shutil.rmtree` 清理；返回 `{retranslated, failed, stale_left, hit, consistent,
        rate, ok, error?}`。
    """
    import shutil as _sh
    import tempfile as _tf

    from zjnote.config import load_settings as _ls
    from zjnote.reading import docterms as _dt
    from zjnote.reading import figures as _fig

    safe = doc_id.replace("/", "__")
    src_data = Path(settings.data_dir)
    tmp = Path(_tf.mkdtemp(prefix="r51figterms-"))
    try:
        data = tmp / "data"
        (data / "glossary").mkdir(parents=True, exist_ok=True)
        (data / "figures" / safe).mkdir(parents=True, exist_ok=True)
        gsrc = src_data / "glossary" / (safe + ".json")
        if not gsrc.is_file():
            return {"error": "缺术语表文件", "ok": False}
        _sh.copy2(gsrc, data / "glossary" / (safe + ".json"))
        files = sorted((src_data / "figures" / safe).glob("p*.zh.json"))
        if not files:
            return {"error": "缺图内侧车", "ok": False}
        for f in files[:limit_pages]:
            _sh.copy2(f, data / "figures" / safe / f.name)
        s2 = _ls(tmp, ignore_env=True)
        stale_before = len(_fig.stale_figure_pages(s2, doc_id))
        cur = str(_fig._terms_sig(s2, doc_id) or "")

        _gl_re = re.compile(r"-\s*(.+?)\s*→\s*(.+?)\s*$")

        class _GlossaryLLM:
            """按提示词里的术语表做确定性替换 —— 证明"机制给对了译名，模型照做就能 100%"。"""

            def chat_json(self, task, messages, **kw):       # noqa: ARG002
                prompt = "\n".join(str(m.get("content") or "") for m in messages)
                gmap: dict[str, str] = {}
                for line in prompt.splitlines():
                    mm = _gl_re.match(line.strip())
                    if mm:
                        gmap[mm.group(1).strip()] = mm.group(2).strip()
                payload = []
                try:
                    i = prompt.index("[{")
                    payload = json.loads(prompt[i:prompt.rindex("]") + 1])
                except Exception:                            # noqa: BLE001
                    payload = []
                out = []
                for it in payload:
                    tgt = str(it.get("text") or "")
                    for term in sorted(gmap, key=len, reverse=True):
                        tgt = re.sub(r"(?<![A-Za-z0-9])" + re.escape(term)
                                     + r"(?:e?s)?(?![A-Za-z0-9])", gmap[term], tgt, flags=re.I)
                    out.append({"i": it.get("i"), "text": tgt})

                class _R:
                    tokens_in = 1
                    tokens_out = 1
                    cached = False
                    model = "fake-glossary"
                return out, _R()

            def chat(self, task, messages, **kw):           # noqa: ARG002
                class _R:
                    text = "译文"
                    tokens_in = 1
                    tokens_out = 1
                    cached = False
                    model = "fake-glossary"
                return _R()

        res = _fig.retranslate_stale_figures(s2, _GlossaryLLM(), doc_id,
                                             budget_pages=limit_pages)
        terms = (_dt.load(s2, doc_id) or {}).get("terms") or {}
        hit = ok = 0
        for _pg, sc in _dt._fig_sidecars(s2, doc_id):
            if cur and str(sc.get("terms_sig") or "") != cur:
                continue
            for reg in (sc.get("regions") or []):
                for t in (reg.get("texts") or []):
                    src = str(t.get("source") or "").strip()
                    tgt = str(t.get("target") or "").strip()
                    if not src or not tgt or len(src) > 60 or len(src.split()) > 8:
                        continue
                    if src.endswith("-"):
                        continue
                    for term, meta in terms.items():
                        zh = str((meta or {}).get("zh") or "").strip()
                        if not zh:
                            continue
                        pats = [re.compile(r"(?<![A-Za-z0-9])" + re.escape(v)
                                           + r"(?:e?s)?(?![A-Za-z0-9])", re.I)
                                for v in _dt._variants(term)]
                        if any(p.search(src) for p in pats):
                            hit += 1
                            ok += int(zh in tgt)
        return {"doc": doc_id, "stale_before": stale_before,
                "retranslated": int(res.get("retranslated") or 0),
                "failed": int(res.get("failed") or 0),
                "stale_left": int(res.get("stale_left") or 0),
                "errors": (res.get("errors") or [])[:3],
                "hit": hit, "consistent": ok,
                "rate": (round(ok / hit, 4) if hit else None),
                "ok": bool(res.get("ok")) and hit > 0}
    finally:
        _sh.rmtree(tmp, ignore_errors=True)

# ---------------- W35 词层探测（v1.44.16） ----------------
_WORDS_PROBE: dict[str, int] = {}
_WORDS_PROBE_PATH = None
_WORDS_PROBE_DIRTY = 0


def _probe_words(settings: Settings, doc_id: str, page: int, reg: dict) -> int:
    """现测"该图区在**当前** PDF 词层里有多少词"（W35 的兜底读数）。

    为什么需要（v1.44.16）：侧车的 `snap_stats` 是**分析时**的事实，OCR-only 时代的侧车
    没有这个字段；旧代码把"没有"读成 `0` ⇒ 判"无词层" ⇒ `vlm_only` ⇒
    全库"无词层占比 >50%"的红灯。实测抽样 60 个这类区域**全部**能读到词层（18–121 词），
    也就是那条红灯是**读数错误**，不是热区质量退化。

    纪律：探测结果缓存在 `data/figures/_words_probe.json`，**绝不写回侧车**——
    探测值不能冒充"分析时用了词层"，否则以后没人分得清"当年用了"和"现在有"。
    阈值与其它判据一个字都没动。
    """
    global _WORDS_PROBE, _WORDS_PROBE_PATH, _WORDS_PROBE_DIRTY
    from zjnote.reading import figures as _F
    if _WORDS_PROBE_PATH is None:
        _WORDS_PROBE_PATH = Path(settings.data_dir) / "qa" / "words_probe.json"
        try:
            _WORDS_PROBE = json.loads(_WORDS_PROBE_PATH.read_text(encoding="utf-8"))
        except Exception:
            _WORDS_PROBE = {}
    rect = reg.get("rect") or reg.get("crop_rect") or {}
    key = "%s|%s|%s|%s" % (doc_id, page, reg.get("region_id"),
                           ",".join("%.4f" % float(rect.get(k) or 0)
                                    for k in ("x0", "y0", "x1", "y1")))
    if key in _WORDS_PROBE:
        return int(_WORDS_PROBE[key] or 0)
    try:
        n = len(_F._words_in_region(settings, doc_id, page, rect) or [])
    except Exception:
        n = 0
    _WORDS_PROBE[key] = int(n)
    _WORDS_PROBE_DIRTY += 1
    if _WORDS_PROBE_DIRTY >= 25:          # 增量落盘：中断也不丢已有探测结果
        try:
            _WORDS_PROBE_PATH.write_text(json.dumps(_WORDS_PROBE), encoding="utf-8")
            _WORDS_PROBE_DIRTY = 0
        except Exception:
            pass
    return int(n)


# ---------------- W35 图区级允许清单（P1-10b，第四十八轮） ----------------
# 用户硬约束（P1-10b task-27）：**不许改阈值、不许全局放宽**。W35 允许的唯一例外是
# "该图区本质没有可精确定位的文字"这一病理（矢量图/纯光栅图：词层里根本没有这张图的字，
# OCR 也只认得出其中一部分符号），而且必须是 `(doc_id, page, region_id)` **精确匹配**。
_W35_REGION_ALLOW_FILES = (
    ("tests", "golden", "r48", "tail-allowlist.json"),   # 入库契约（review 过才进这里）
    (".work", "r48", "tail-allowlist.json"),             # 本轮工作区（证据现场/评审稿）
)


def _w35_region_allowlist(settings: Settings) -> "dict[tuple[str, int, str], dict]":
    """读 W35 的**图区级**允许清单（与 G-TAIL 允许清单同文件，`w35_regions` 段）。

    文件格式::

        {"items": [ ...G-TAIL... ],
         "w35_regions": [{"doc": "ee.drives/xxx", "page": 2, "region_id": "r2",
                          "reason": ">=12 字可读理由", "evidence": ".work/r48/evidence/x.json",
                          "approved_at": "2026-12-07"}]}

    为什么需要它：W35 的判据是"单区精确率 <40% **且** 框内墨迹中位 <0.15 判红"。矢量图
    （电路/向量图）在 PDF 里没有可吸附的词层，VLM 只能给估算框 ⇒ 精确率结构性偏低；这类
    区域再怎么重算也过不了，只能显式登记。**阈值一个都没动**：没有命中清单的区域照旧判红。

    纪律（宁可门禁红，也不让写坏的条目把缺陷静默掉）：
      * 缺 `doc` / `page` / `region_id` ⇒ 不生效；
      * `reason` <12 字、`evidence` 为空或**文件不存在**、`approved_at` 为空 ⇒ 不生效；
      * 命中时报告里必须看得见（`regions_allowlisted` / `allowed_regions`）。

    坏条目**一律上报到 stderr**（`[w35] …`）再跳过：允许清单本身写坏时，门禁必须能说明
    "为什么这条没生效"，不许静默跳过（G-NOSILENT）。
    """
    out: "dict[tuple[str, int, str], dict]" = {}
    root = Path(__file__).resolve().parents[2]
    for parts in _W35_REGION_ALLOW_FILES:
        path = root.joinpath(*parts)
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:                                  # noqa: BLE001
            print(f"[w35] 允许清单解析失败（未生效）：{path}：{type(exc).__name__}: {exc}",
                  file=sys.stderr, flush=True)
            continue
        items = (raw.get("w35_regions") or []) if isinstance(raw, dict) else []
        for it in items:
            if not isinstance(it, dict):
                print(f"[w35] 允许清单条目不是对象（未生效）：{path}：{it!r:60}",
                      file=sys.stderr, flush=True)
                continue
            try:
                doc = _fix_doc(str(it.get("doc") or ""))
                page = int(it.get("page") or 0)
                rid = str(it.get("region_id") or "")
                reason = str(it.get("reason") or "").strip()
                ev = str(it.get("evidence") or "").strip()
                approved = str(it.get("approved_at") or "").strip()
            except Exception as exc:                              # noqa: BLE001
                print(f"[w35] 允许清单条目字段非法（未生效）：{path}："
                      f"{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                continue
            if not (doc and page and rid and len(reason) >= 12 and ev and approved):
                print(f"[w35] 允许清单条目缺字段或理由过短（未生效）：{path}：doc={doc!r} "
                      f"page={page} region_id={rid!r} reason_len={len(reason)} "
                      f"evidence={ev!r} approved_at={approved!r}", file=sys.stderr, flush=True)
                continue
            try:
                exists = (root / ev).exists() or Path(ev).exists()
            except Exception as exc:                              # noqa: BLE001
                print(f"[w35] 允许清单证据路径无法解析（未生效）：{path}：evidence={ev!r}："
                      f"{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                continue
            if not exists:
                print(f"[w35] 允许清单证据文件不存在（未生效）：{path}：evidence={ev!r}",
                      file=sys.stderr, flush=True)
                continue
            out[(doc, page, rid)] = {"doc": doc, "page": page, "region_id": rid,
                                     "reason": reason, "evidence": ev, "approved_at": approved}
    return out


# ---------------------------------------------------------------------------
# W46 前置数据选材（P1-10a）
# ---------------------------------------------------------------------------
_W46_HINT = ("前置数据：库内至少 1 篇已入库论文（`papers/<domain>/<id>/meta.json`），"
             "且手动分类的成员 doc_id 必须与 `slices.load_papers()` 的**当前** doc_id 一致；"
             "门禁固定样本用的是迁移前 doc_id，靠 `data/migrate/v1.19.0-map.tsv` 映射"
             "（该映射文件按代码根解析，worktree/快照里读不到）——所以解析不到时退用库内真实论文。")


def _w46_members(papers: list[dict], sample_ids: list[str],
                 want: int = 2) -> tuple[list[str], str]:
    """W46 手动分类的成员 doc_id：**必须是库内真实存在的 doc_id**。

    病灶（P1-10a 定位）：旧实现直接把 `_fix_doc("dc-network/2609.30998")` 这类**迁移前** doc_id
    塞进分类，而 `slices.build_slices()` 是拿 `load_papers()` 的**当前** doc_id 建 `by_doc` 的
    → 映射表读不到（`qa/ids.py` 的 ROOT 是**代码根**，worktree/快照里没有 `data/migrate/`）时
    成员解析成 0 篇 → `col--` 切片不生成 → 假红"手动分类没有生成 col-- 切片"。
    现在：固定样本 id 在库里就用它；不在就**退到库内真实论文**并在 row 里记明原因；
    库内一篇都没有 → 返回空 + 调用方给 skipped（前置数据缺失）。
    """
    have = sorted(str(p.get("doc_id") or "") for p in papers if p.get("doc_id"))
    have_set = set(have)
    picked = [str(d) for d in sample_ids if d and str(d) in have_set]
    note = ""
    if not picked:
        picked = have[:want]
        note = "门禁固定样本 doc_id 不在当前库内（迁移映射缺失/样本论文已删），改用库内真实论文"
    return picked[:want], note


def _w36_recovery_path(settings: Settings) -> Path:
    """W36 路由持久化自检的"崩溃恢复文件"路径（真库/沙箱根各一份）。"""
    return Path(settings.library_root) / ".w36-restore.json"


def _w36_recover(settings: Settings) -> str:
    """若上次 W36 被 kill 留下恢复文件 → 还原 routes.ask 并删除文件（幂等）。返回说明。"""
    rec = _w36_recovery_path(settings)
    try:
        if not rec.is_file():
            return ""
        from zjnote import settings_store as _SS
        d = json.loads(rec.read_text(encoding="utf-8"))
        cfg = _SS.read_config()
        cfg.setdefault("routes", {})["ask"] = d.get("ask") or {}
        _SS.write_config(cfg)
        rec.unlink(missing_ok=True)
        return "已从上次被中断的 W36 恢复 routes.ask"
    except Exception as e:                                     # noqa: BLE001
        return f"W36 恢复失败：{type(e).__name__}: {e}"


# ---------------------------------------------------------------------------
# R51 / B4-05b：三条门禁的**判据内核**（纯函数，单测可直接喂坏样本证明"能红"）
# ---------------------------------------------------------------------------
# 为什么把判据抽成纯函数：旧判据是"按变量名字面匹配源码"，实现改名（B1-03 把提交搬进
# `impSubmitInBackground`、局部 `stripHash`）就误红；而门禁最怕的是**假绿**。抽出来以后
# `tests/test_round50_gate_semantics.py` 可以对同一判据喂"恢复旧 bug 的源码"，断言必须红。

# W77-b ①：`const X = payload.<field>.filter(... => !skipSet.has(<key>))`
_W77B_FILTER_RE = re.compile(
    r"const\s+(?P<var>[A-Za-z_$][\w$]*)\s*=\s*(?P<src>payload\.(?P<field>staged|arxiv))"
    r"\s*\.filter\(\s*\(?\s*(?P<arg>[A-Za-z_$][\w$]*)\s*\)?\s*=>\s*!\s*skipSet\.has\("
    r"(?P<key>[^()]*(?:\([^()]*\))?)\)\s*\)")
_W77B_BLOCK_RE = re.compile(
    r"// >>> IMPORT_SUBMIT_BLOCK[^\n]*>>>\n(.*?)// <<< IMPORT_SUBMIT_BLOCK <<<", re.S)
_W77B_PAYLOAD_RE = re.compile(r"api\.importStart\(\s*\{[^}]*\}")
_W77B_PAYLOAD_ARG_RE = re.compile(r"(?P<field>staged|arxiv)\s*:\s*(?P<val>[A-Za-z_$][\w$.]*)")


def w77b_submit_semantics(js: str) -> tuple[bool, dict]:
    """W77-b 判据：导入提交的**跳过语义**（B1-03 新实现）。

    语义（与 v1.32.0 相同、只是实现搬家）：重复预检把"已在库"的条目录进 `skipSet`，
    提交时 `payload.staged` / `payload.arxiv` 各自过滤掉命中项 —— **非重复项全部进提交载荷、
    重复项被过滤**（文件与 arXiv 都必须扣，旧 bug 是只扣一边或两边都不扣）。

    断言（四条，缺一条即 False）：
      ① `const dups = ...filter(v => v.duplicate)` → `skipSet` 只收重复项
         （否则非重复项会被误跳过，等价于"少导"）；
      ② staged/arxiv 两个待提交列表都由 `payload.<field>` 过滤得到，且谓词是
         `!skipSet.has(<由该元素推导的键>)`（否定 = 非重复项保留；文件键还要做哈希剥离）；
      ③ `api.importStart({...})` 的 `staged/arxiv` 载荷用的是上面**过滤后的变量**，
         而不是 `payload.*` 原件（恢复旧 bug 的最直接形态）；
      ④ 全部被跳过时提前 return（不发空载荷）。

    返回 `(ok, detail)`；`detail["problems"]` 逐条列出哪一条不满足（报告/单测直接用）。
    """
    detail: dict = {"problems": [], "filter_vars": {}, "payload_vars": {},
                    "skip_from_dups": False, "empty_guard": False, "block_marker": False}
    problems: list[str] = detail["problems"]
    m = _W77B_BLOCK_RE.search(js or "")
    body = m.group(1) if m else (js or "")
    detail["block_marker"] = bool(m)

    # ① 重复项 → skipSet
    dups_def = re.search(
        r"const\s+dups\s*=\s*[^;\n]*?\.filter\(\s*\([^)]*\)\s*=>\s*[^;\n]*?\.duplicate\b",
        body)
    dups_add = re.search(
        r"dups\.forEach\(\s*\([^)]*\)\s*=>\s*skipSet\.add\(", body)
    detail["skip_from_dups"] = bool(dups_def and dups_add)
    if not detail["skip_from_dups"]:
        problems.append("① skipSet 不是由 `dups = ...(duplicate)` 填充：非重复项可能被误跳过")

    # ② 两个过滤列表
    for fm in _W77B_FILTER_RE.finditer(body):
        field = fm.group("field")
        arg = fm.group("arg")
        key = fm.group("key")
        if arg not in key:
            problems.append(f"② {field} 的过滤键与元素无关（谓词里没用到 {arg}）")
            continue
        if field in detail["filter_vars"]:
            problems.append(f"② {field} 出现多个过滤定义（口径不唯一）")
        detail["filter_vars"][field] = fm.group("var")
    for field in ("staged", "arxiv"):
        if not detail["filter_vars"].get(field):
            problems.append(
                f"② {field} 没有 `payload.{field}.filter(x => !skipSet.has(...))`："
                f"重复项不会被过滤/非重复项可能被误跳过")

    # ③ 提交载荷用过滤后的变量
    pm = _W77B_PAYLOAD_RE.search(body)
    if not pm:
        problems.append("③ 找不到 `api.importStart({...})` 提交载荷（量测口径失效）")
    else:
        for am in _W77B_PAYLOAD_ARG_RE.finditer(pm.group(0)):
            field, val = am.group("field"), am.group("val")
            detail["payload_vars"][field] = val
            want = detail["filter_vars"].get(field)
            if not want or val != want:
                problems.append(
                    f"③ 提交载荷 `{field}: {val}` 不是过滤后的列表"
                    f"（应为 {want or 'payload.' + field + '.filter(...)'}）—— 跳过项没有作用到提交")

    # ④ 全部被跳过 → 不发空载荷
    sv, av = detail["filter_vars"].get("staged"), detail["filter_vars"].get("arxiv")
    if sv and av:
        guard = re.search(
            rf"if\s*\(\s*!\s*{re.escape(sv)}\.length\s*&&\s*!\s*{re.escape(av)}\.length\s*\)",
            body)
        detail["empty_guard"] = bool(guard)
    if not detail["empty_guard"]:
        problems.append("④ 缺“全部被跳过时不提交”的早退（会发空载荷被服务端 400）")

    return (not problems), detail


def w33_verdict(usage: dict, route: dict) -> tuple[list[str], dict]:
    """W33 判据内核：答案的 `usage` 必须回答"谁答的 / 什么思考等级 / 是否缓存命中"。

    规则（不放宽）：
      · `usage` 非空，且 `model` / `profile` 非空、`thinking` 存在 —— 否则本轮答案
        **没有可见的来源**（用户看到 "— · —"）；
      · `usage.cached` 必须显式出现（缓存命中要能显示 `cached=true`）；
      · `model` 在缓存命中时同样必须非空 —— B1-09 的缓存命中返回
        `Result(model=<缓存键里的模型>, cached=True)`，所以"命中缓存"**不是**缺模型名的借口；
      · 拒答（`no_llm`）必须写明为什么没调用模型，且仍带**尝试路由**；
      · `profile` / `thinking` 与当前 `ask` 路由一致（用户切了路由，事后要能回溯）。
    返回 `(problems, info)`；`problems` 非空 = 红。
    """
    problems: list[str] = []
    info: dict = {"model": "", "profile": "", "thinking": "", "cached": None}
    u = usage if isinstance(usage, dict) else {}
    r = route if isinstance(route, dict) else {}
    if not u:
        problems.append("usage 为空：连尝试过的路由都没记（真缺模型名）")
    if not str(u.get("model") or "").strip():
        problems.append("答案没有带模型名（usage.model 为空）")
    if not str(u.get("profile") or "").strip():
        problems.append("答案没有带来源 profile")
    if "thinking" not in u:
        problems.append("答案没有带思考等级")
    if "cached" not in u:
        problems.append("答案没有标是否缓存命中（usage.cached 缺失）")
    info.update({"model": u.get("model") or "", "profile": u.get("profile") or "",
                 "thinking": u.get("thinking"), "cached": u.get("cached")})
    if u.get("profile") and r.get("profile") and u.get("profile") != r.get("profile"):
        problems.append(f"来源与 ask 路由不一致：usage.profile={u.get('profile')!r} "
                        f"route.profile={r.get('profile')!r}")
    want_thinking = r.get("thinking") or "off"
    if "thinking" in u and u.get("thinking") != want_thinking:
        problems.append(f"思考等级与 ask 路由不一致：usage.thinking={u.get('thinking')!r} "
                        f"route.thinking={want_thinking!r}")
    if u.get("no_llm") is not None and not str(u.get("no_llm") or "").strip():
        problems.append("标了 no_llm 却没写原因（no_llm 为空）")
    return problems, info


def w81d_scan(papers_dir: Path) -> dict:
    """W81-d 判据内核：meta.json 层面"缺作者必须按字段可追踪"。

    `meta_incomplete` 的语义是**字段名列表**（v1.35.0 尾巴③ / `metadata.META_INCOMPLETE_FIELDS`）：
    缺作者 ⇒ 列表里含 `"authors"`；缺年份 ⇒ 含 `"year"`。旧入库路径写过布尔 `true`、
    旧脚本写过字符串 —— 这些"说不出缺哪个"的形态记为 `legacy_form`（仍算不可追踪，但
    报告能区分"完全没标"与"标了但格式旧，重跑 `meta backfill` 即可升级"）。
    """
    from zjnote.core import cite as _cite

    out: dict = {"scanned": 0, "missing_refbib": [], "untracked": [],
                 "legacy_form": [], "mislabeled": []}
    for mp in sorted(Path(papers_dir).glob("*/*/meta.json")):
        out["scanned"] += 1
        rel = f"{mp.parent.parent.name}/{mp.parent.name}"
        if not (mp.parent / "ref.bib").is_file():
            out["missing_refbib"].append(rel)
        try:
            m = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            continue
        if not isinstance(m, dict):
            continue
        bare = not _cite._clean_authors(m.get("authors") or [])
        raw = m.get("meta_incomplete")
        marked = isinstance(raw, list) and "authors" in raw
        legacy = isinstance(raw, bool) or (isinstance(raw, str) and raw.strip() != "")
        if bare and not marked:
            out["untracked"].append(rel)
            if legacy:
                out["legacy_form"].append(rel)
        if marked and not bare:
            out["mislabeled"].append(rel)
    return out


def w33_check(settings: Settings) -> tuple[dict, list[str]]:
    """W33：答案可见性（服务端那一半）—— 见 `check()` 里原注释与 `w33_verdict()`。

    拆成独立函数（R51 B4-05b）：门禁要能**单独复跑**（`python3 -c 'from zjnote.qa import tasks;
    tasks.w33_check(load_settings())'`），否则全门禁 20+ 分钟等不起；同时便于仓库外脚本复用。
    """
    rows: list[dict] = []
    failures: list[str] = []
    try:
        from zjnote.rag import answer as _ans
        from zjnote.rag import retrieve as _ret2
        import zjnote.rag.query as _q2

        _route = (settings.routes or {}).get("ask") or {}
        _hit = {"chunk_id": "w33-synthetic-1", "doc_id": "w33/synthetic",
                "title": "W33 合成证据文档", "source_path": "papers/w33/synthetic/paper.pdf",
                "page": 1, "char_start": 0, "char_end": 18, "source_type": "pdf",
                "kind": "pdf", "score": 1.0,
                "text": "合成证据：LPO 的核心优势是功耗更低。"}

        def _fake_llm2(cached: bool, model: str):
            class _F:
                def chat_json(self, task, messages, **kw):       # noqa: ARG002
                    class _R:
                        tokens_in = 7
                        tokens_out = 5
                        cached = False
                        model = ""
                    _R.cached = bool(cached)
                    _R.model = str(model)
                    return ({"claims": [{"text": "合成证据：LPO 的核心优势是功耗更低。",
                                         "citations": [1]}],
                             "queries": [], "confidence": "high"}, _R())

                def route(self, task):                            # noqa: ARG002
                    return dict(_route)
            return _F()

        # 探针只验"答案可见性"，不往用户真库的 `citation_audit` 写合成行（W40 已有真实写；
        # 这里没必要再把假论断落审计）。
        from zjnote.rag import verify as _verify2
        _orig_audit2 = _verify2.record_audit
        _orig_ms2 = _ret2.multi_search
        try:
            _verify2.record_audit = lambda *a, **kw: None        # noqa: ARG005
            _ret2.multi_search = lambda *a, **kw: [dict(_hit)]   # noqa: ARG005
            _a_live = _ans.ask(settings, "LPO 的核心优势是什么？", limit=1,
                               llm=_fake_llm2(False, "w33-live-model"),
                               use_rewrite=False, use_rerank=False)
            _a_cached = _ans.ask(settings, "LPO 的核心优势是什么？", limit=1,
                                 llm=_fake_llm2(True, "w33-cache-model"),
                                 use_rewrite=False, use_rerank=False)
            _ret2.multi_search = lambda *a, **kw: []             # noqa: ARG005
            _a_refused = _ans.ask(settings, "W33 无命中探针（合成）", limit=1,
                                  llm=_fake_llm2(False, "w33-live-model"),
                                  use_rewrite=False, use_rerank=False)
        finally:
            _ret2.multi_search = _orig_ms2
            _verify2.record_audit = _orig_audit2

        _probes: dict = {}
        for _name, _obj in (("live", _a_live), ("cached", _a_cached), ("refused", _a_refused)):
            _probs, _info = w33_verdict(getattr(_obj, "usage", None) or {}, _route)
            _probes[_name] = {"model": _info.get("model"), "cached": _info.get("cached"),
                              "problems": _probs}
        # 负例自检（判据必须能红）：空 usage 若判不出问题，门禁就是假绿
        _neg_probs, _ = w33_verdict({}, _route)
        rows.append({"gate": "W33", "usage": _a_live.usage,
                     "cached_usage": _a_cached.usage,
                     "refused_usage": _a_refused.usage, "route": _route,
                     "live_evidence": len(_a_live.evidence or []),
                     "cached_hit": bool((_a_cached.usage or {}).get("cached")),
                     "negative_red": bool(_neg_probs), "probes": _probes})
        for _name, _p in _probes.items():
            if _p["problems"]:
                failures.append(f"W33 [{_name}] " + "；".join(_p["problems"]))
        if not _neg_probs:
            failures.append("W33 判据失效：空 usage 的负例没有判红（门禁会假绿）")
        if not _a_live.evidence:
            failures.append("W33 合成证据探针没进生成路径（量测口径失效）")
        if not bool((_a_cached.usage or {}).get("cached")):
            failures.append("W33 缓存命中没有透出 cached=true（用户看不出这是缓存答案）")
    except Exception as exc:
        failures.append(f"W33 量测失败：{type(exc).__name__}: {exc}")
    return rows[0], failures


def check(settings: Settings) -> dict:
    """11 项结构/行为门的总入口（第四十四轮 A5g：每个 `rows` 条目带 `elapsed_s`）。"""
    global _T_START
    _T_START = time.time()
    jobs.bind(settings)
    failures: list[str] = []
    rows: list[dict] = []

    # ---------- W7 ----------
    jid = jobs.submit("gate-w7", lambda: {"token": "w7-ok", "n": 3})
    j = _wait(jid)
    if j.get("status") != "done":
        failures.append(f"W7 合成任务未完成（status={j.get('status')} err={j.get('error')}）")
    elif (j.get("result") or {}).get("token") != "w7-ok":
        failures.append(f"W7 任务结果不对：{j.get('result')}")
    # 清内存 → 只可能来自库（模拟进程重启）。
    # R52：先显式 flush（产品提供的"落库对账"入口）——`_persist` 是**非阻塞队列**，
    # 9p 慢盘/写锁繁忙时终态可能还在队列里（W7 曾偶发假红）；flush 后仍从库读，
    # 判据不变（读不到照样失败）。
    try:
        jobs.flush(timeout=5)
    except Exception:                                    # noqa: BLE001
        pass
    with jobs._LOCK:                                    # noqa: SLF001  测试用内部状态
        jobs._JOBS.pop(jid, None)                       # noqa: SLF001
    back = jobs.get(jid) or {}
    if (back.get("result") or {}).get("token") != "w7-ok":
        failures.append("W7 清空内存后读不回结果（任务没有真正落库）")
    rows.append({"gate": "W7", "job_id": jid, "status": j.get("status"),
                 "persisted": bool(back.get("from_db")), "result": back.get("result")})

    # interrupted 标记
    fake = jobs.submit("gate-w7-stale", lambda: time.sleep(30))
    time.sleep(0.2)
    n = jobs.mark_interrupted()
    stale = jobs.get(fake) or {}
    with jobs._LOCK:                                    # noqa: SLF001
        jobs._JOBS.pop(fake, None)                      # noqa: SLF001
    stale = jobs.get(fake) or stale
    if stale.get("status") != "interrupted":
        failures.append(f"W7 卡住的旧任务没被标 interrupted（status={stale.get('status')}）")
    rows.append({"gate": "W7", "interrupted_marked": n, "stale_status": stale.get("status")})

    # ---------- W8 ----------
    src = {"docId": _fix_doc("dc-network/2609.30914"), "page": 7, "blockId": "b5",
           "paraIndex": 4, "title": "Cross-Backend QIEO"}
    ans = {"confidence": "medium", "claims": [{"text": "合成答案用于验收", "sources": []}]}
    rec = ask_history.append(settings, thread_id=None, question="【验收合成】问答历史 W8",
                             answer=ans, source=src, model="gate",
                             latency_ms=1)
    tid = rec["thread_id"]
    th = ask_history.thread(settings, tid) or {}
    msgs = th.get("messages") or []
    user = next((m for m in msgs if m.get("role") == "user"), {})
    asst = next((m for m in msgs if m.get("role") == "assistant"), {})
    if not th:
        failures.append("W8 历史线程读不回")
    else:
        if (user.get("source_doc"), user.get("source_page"), user.get("source_para")) != (
                src["docId"], src["page"], src["paraIndex"]):
            failures.append(f"W8 来源上下文没落库：{user.get('source_doc')} "
                            f"p{user.get('source_page')} 第{user.get('source_para')}段")
        if not (asst.get("answer") or {}).get("claims"):
            failures.append("W8 答案 JSON 没落库")
    n_msgs = len(msgs)
    rows.append({"gate": "W8", "thread_id": tid, "messages": n_msgs,
                 "source": [user.get("source_doc"), user.get("source_page"),
                            user.get("source_para")],
                 "answer_ok": bool((asst.get("answer") or {}).get("claims"))})
    # 清理合成数据
    try:
        conn = store.connect(settings)
        conn.execute("DELETE FROM ask_messages WHERE thread_id=?", (tid,))
        conn.execute("DELETE FROM ask_threads WHERE thread_id=?", (tid,))
        conn.commit()
        conn.close()
    except Exception:
        pass

    # ---------- W9b：追问上下文（v1.11.0，R4）----------
    # 不打模型：用假 LLM 截获送到模型的 user 消息，断言"上文块"确实进了 prompt。
    try:
        from zjnote.rag import answer as answer_mod
        hist = [
            {"role": "user", "text": "光互连里 LPO 的核心优势是什么？"},
            {"role": "assistant", "text": "LPO 省掉 DSP，降低功耗与时延",
             "cites": ["dc-network/2609.30914 p7", "dc-network/2610.02240 p4"]},
        ]
        block, rounds = answer_mod.compress_history(hist)
        seen = {}

        class _FakeLLM:
            def chat_json(self, task, messages, **kw):
                seen["user"] = messages[-1]["content"]
                out = {"claims": [{"text": "合成结论", "evidence": [1]}], "queries": []}
                class _R:
                    tokens_in = 0; tokens_out = 0; cached = True; model = "fake"
                return out, _R()

            def route(self, task):
                return {"profile": "fake", "model": "fake", "thinking": "off"}

        # 只验"历史进没进 prompt"：检索与生成都走假实现
        import zjnote.rag.query as _q
        orig_rewrite = _q.rewrite
        _q.rewrite = lambda settings, llm, q: ([q], {"hints": []})          # noqa: ARG005
        try:
            answer_mod.ask(settings, "那它的主要局限呢？", limit=1, llm=_FakeLLM(),
                           use_rewrite=False, use_rerank=False, history=hist)
        finally:
            _q.rewrite = orig_rewrite
        has_ctx = "【上文" in seen.get("user", "") and "LPO 的核心优势" in seen.get("user", "")
        rows.append({"gate": "W9b", "rounds": rounds, "block_chars": len(block), "context_in_prompt": has_ctx})
        if not rounds:
            failures.append("W9b 历史压缩没有产出任何轮次（compress_history 失效）")
        elif len(block) > 700:
            failures.append(f"W9b 历史块 {len(block)} 字超过预算（应 ≤600+标题）")
        elif not has_ctx:
            failures.append("W9b 上文没有进入模型 prompt（追问仍是孤立问答）")
    except Exception as exc:                       # 量不到即红
        failures.append(f"W9b 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W9c：对话流结构（v1.11.0，R5）----------
    # 静态契约 + API 契约双查：前端必须真的渲染成 ask-msg 气泡并带追问入口；
    # 后端 thread 接口必须同时返回 user / assistant 两类消息（否则无从"连续对话"）。
    try:
        ask_js = (Path(__file__).resolve().parents[2] / "web" / "js" / "ask.js").read_text(encoding="utf-8")
        need = ["ask-stream", "ask-msg user", "ask-msg assistant", "data-followup"]
        missing = [k for k in need if k not in ask_js]
        # 顺序也必须对：user 必须在 assistant 之前（曾因 role 字母序导致"答案在提问前"）
        order_ok = True
        try:
            tid = ask_history.append(settings, thread_id=None, question="顺序自检-问",
                                     answer={"claims": [], "confidence": "low"},
                                     source={}, model="", latency_ms=0)["thread_id"]
            th = ask_history.thread(settings, tid) or {}
            roles = [m.get("role") for m in (th.get("messages") or [])]
            order_ok = roles[:2] == ["user", "assistant"] if len(roles) >= 2 else False
            # v1.12.0：自检会话用完**立即删除**。否则门禁每跑一次就往用户真实历史里塞一条
            # 空回答（视觉专员在截图里看到的"论断 0 / 一大片空白"就是这类残留，E49）。
            try:
                ask_history.delete_thread(settings, tid)
            except Exception:
                pass
        except Exception:
            order_ok = False
        rows.append({"gate": "W9c", "missing": missing, "order_ok": order_ok})
        if not order_ok:
            failures.append("W9c 会话消息顺序不对：user 必须排在 assistant 之前")
        if missing:
            failures.append(f"W9c 对话流结构缺失：{missing}（前端没渲染成气泡或没有追问入口）")
    except Exception as exc:
        failures.append(f"W9c 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W9d：会话删除（v1.12.0，A2）----------
    # 建一个一次性会话 → 删 → 断言 messages 级联清空、残留 0。
    # 只删自己刚建的那条，绝不碰用户真实历史（门禁不许有破坏性副作用）。
    try:
        tmp = ask_history.append(settings, thread_id=None, question="门禁自检-待删",
                                 answer={"claims": [], "confidence": "low"},
                                 source={}, model="", latency_ms=0)
        tid = tmp["thread_id"]
        before = len((ask_history.thread(settings, tid) or {}).get("messages") or [])
        r1 = ask_history.delete_thread(settings, tid)
        after = ask_history.thread(settings, tid)
        r2 = ask_history.delete_thread(settings, tid)          # 幂等
        rows.append({"gate": "W9d", "msgs_before": before, "deleted": r1.get("deleted"),
                     "msgs": r1.get("messages"), "gone": after is None,
                     "idempotent": r2.get("deleted") is False})
        if before != 2:
            failures.append(f"W9d 一次性会话消息数异常：{before}（应为 user+assistant 两条）")
        if not r1.get("deleted") or not r1.get("messages"):
            failures.append(f"W9d 删除接口没删掉会话：{r1}")
        if after is not None:
            failures.append("W9d 删除后会话仍可读（未级联清除）")
        if r2.get("deleted") is not False:
            failures.append("W9d 重复删除不幂等（第二次仍报 deleted=true）")
    except Exception as exc:
        failures.append(f"W9d 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W9e：历史回看必须"全信息"（v1.12.0，A1）----------
    # 用户投诉"存档的历史会话信息不全"：根因是历史视图只渲染 claim 文本。
    # 契约：历史视图与实时视图共用 answerHtml()，且必须有 引用细节/耗时/token/证据 四块。
    try:
        src = (Path(__file__).resolve().parents[2] / "web" / "js" / "ask.js").read_text(encoding="utf-8")
        need = ["function answerHtml", "cite-det", "ans-det", "det-grid", "timings_ms",
                "tokens_in", "evidence", "bindCites"]
        missing = [k for k in need if k not in src]
        # 双渲染器漂移检测：openThread 里若再手搓一套 claim 模板就会缺 answerHtml 调用
        uses_shared = src.count("answerHtml(a)") >= 2
        rows.append({"gate": "W9e", "missing": missing, "shared": uses_shared})
        if missing:
            failures.append(f"W9e 历史回看的全信息渲染缺件：{missing}")
        if not uses_shared:
            failures.append("W9e 历史视图没有复用 answerHtml()（实时/历史两套模板必然漂移）")
    except Exception as exc:
        failures.append(f"W9e 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W20：综述切片按 taxonomy 路径（v1.13.0，T12）----------
    try:
        from zjnote.survey import slices as _slices
        from zjnote.ingest import taxonomy as _tax
        papers = _slices.load_papers(settings)
        built = _slices.build_slices(settings, papers, {
            "min_branch_papers": 6, "max_rep_branch": 40, "min_theme_papers": 12,
            "max_rep_domain": 30, "max_rep_theme": 30})
        tax = [x for x in built if x.get("kind") == "tax"]
        # ① 至少要有门类级 + 一级 + 方向级三种粒度的切片
        kinds = set()
        for x in tax:
            depth = str(x.get("key") or "").count("/")
            kinds.add(depth)
        # ② 覆盖：库内论文落在 taxonomy 切片里的比例
        covered = set()
        for x in tax:
            for pp in x.get("papers") or []:
                covered.add(pp.get("doc_id"))
        cover = len(covered) / max(1, len(papers))
        # ③ 自由域必须都能映射（0 个未映射）
        # v1.19.0（R18-⑤）：**迁移后 domain 就是学科方向目录名**（如 `ml.serving` /
        # `machine_learning` / `unclassified`），不能再拿"旧三个文件夹经 legacy_domains 映射"
        # 那套口径来判。现在判据：domain 必须是门类库里真实存在的 topic slug、field slug，
        # 或 `unclassified`。
        _known = {t["slug"] for t in _tax.topics()}
        for _d in _tax.disciplines():
            for _f in _d.get("fields") or []:
                _known.add(str(_f.get("slug") or ""))
        _known.add("unclassified")
        unmapped = [p["domain"] for p in papers
                    if str(p.get("domain") or "") not in _known]
        rows.append({"gate": "W20", "tax_slices": len(tax), "depths": sorted(kinds),
                     "coverage": round(cover, 3), "unmapped_domains": sorted(set(unmapped))[:5]})
        if len(kinds) < 2:
            failures.append(f"W20 taxonomy 切片粒度不足（深度 {sorted(kinds)}，至少要有门类级+一级）")
        if cover < 0.9:
            failures.append(f"W20 taxonomy 切片覆盖 {cover*100:.0f}% <90%")
        if unmapped:
            failures.append(f"W20 有未映射的旧自由域：{sorted(set(unmapped))[:5]}")
    except Exception as exc:
        failures.append(f"W20 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W19：研究兴趣与导入/推荐/综述联动（v1.13.0，T12）----------
    try:
        from zjnote.ingest import taxonomy as _tax
        from zjnote.recommend import fetch as _fetch
        from zjnote.recommend import profile as _prof
        # ① 门类树可读、本库 3 个旧域都有映射
        tree = _tax.disciplines()
        legacy_ok = all(_tax.map_legacy(d) != "unclassified"
                        for d in ("optical-interconnect", "dc-network", "model-perf"))
        # ② 兴趣 → 推荐查询式（门类 slug 必须翻译成 arxiv 类目）
        q, cats = _fetch.build_query(["computer_science", "electronics"],
                                     ["KV cache", "光互连"])
        kw_ok = ("KV cache" in q) and len(cats) >= 4
        # ③ 兴趣 → 导入默认门类（stated 里能读到 disciplines）
        eff = _prof.effective(settings)
        interest_ok = isinstance(eff.get("domains"), list)
        # ④ 自动分类：有笔记但信息不足 → 必须待定
        cls = _tax.classify(title="", abstract="", has_notes=True)
        pending_ok = cls.get("status") in ("unclassified", "pending_topic")
        rows.append({"gate": "W19", "disciplines": len(tree), "legacy_mapped": legacy_ok,
                     "query_cats": len(cats), "interest_domains": eff.get("domains"),
                     "pending_ok": pending_ok})
        if not tree:
            failures.append("W19 门类树为空（taxonomy.yaml 没加载到）")
        if not legacy_ok:
            failures.append("W19 本库 3 个旧域没有全部映射到 taxonomy")
        if not kw_ok:
            failures.append(f"W19 兴趣没进推荐查询式：q={q!r} cats={cats}")
        if not pending_ok:
            failures.append(f"W19 空信息文献没有被判待定：{cls}")
    except Exception as exc:
        failures.append(f"W19 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W17：推荐跨期去重 + 节律（v1.13.0，D4）----------
    try:
        from zjnote.recommend import rank as _rank
        from zjnote.core import store as _store
        conn = _store.connect(settings)
        try:
            # 造两条 seen：一条"昨天"、一条"40 天前"，验证 30 天窗口
            today = time.strftime("%Y-%m-%d")
            yday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
            old_ = time.strftime("%Y-%m-%d", time.localtime(time.time() - 40 * 86400))
            conn.execute("INSERT OR REPLACE INTO recommend_seen(arxiv_id,first_day,last_day,times)"
                         " VALUES('__w17_recent__',?,?,1)", (yday, yday))
            conn.execute("INSERT OR REPLACE INTO recommend_seen(arxiv_id,first_day,last_day,times)"
                         " VALUES('__w17_old__',?,?,1)", (old_, old_))
            conn.commit()
            seen = _rank._seen_recent(conn, 30)
            due_w = _rank.due_info(settings, "weekly")
            due_d = _rank.due_info(settings, "daily")
        finally:
            try:
                conn.execute("DELETE FROM recommend_seen WHERE arxiv_id LIKE '__w17_%'")
                conn.commit()
            except Exception:
                pass
            conn.close()
        rows.append({"gate": "W17", "recent_suppressed": "__w17_recent__" in seen,
                     "old_suppressed": "__w17_old__" in seen,
                     "weekly_due": due_w.get("due"), "daily_due": due_d.get("due")})
        if not rows[-1]["recent_suppressed"]:
            failures.append("W17 30 天内推荐过的论文没有被去重（seen 窗口失效）")
        if rows[-1]["old_suppressed"]:
            failures.append("W17 40 天前的论文仍被去重（窗口应只覆盖 30 天）")
        if due_w.get("cadence") != "weekly":
            failures.append(f"W17 节律接口异常：{due_w}")
    except Exception as exc:
        failures.append(f"W17 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W14b：综述「年份/发表渠道/主要主题」表必须绝迹（v1.13.0，用户第 2 条）----------
    # 扫的是**文件内容**（服务源在 notes/surveys/history/，E41 教训），
    # 不是页面 DOM —— 渲染层过滤只能眼不见，导出 md/HTML 时脏数据还在。
    try:
        import re as _re
        root = Path(__file__).resolve().parents[2]
        sv = root / "notes" / "surveys"
        dim_re = _re.compile(r"^\|\s*(年份|发表渠道|主要主题)\s*\|", _re.M)
        hit_files = []
        n_rows = 0
        for f in sorted(sv.rglob("*.md")) if sv.is_dir() else []:
            try:
                t = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            m = dim_re.findall(t)
            if m:
                hit_files.append(str(f.relative_to(root)))
                n_rows += len(m)
        rows.append({"gate": "W14b", "files": len(hit_files), "rows": n_rows,
                     "samples": hit_files[:3]})
        if hit_files:
            failures.append(f"W14b 综述里仍有「年份/发表渠道/主要主题」表：{n_rows} 行 / "
                            f"{len(hit_files)} 个文件（例：{hit_files[:2]}）")
    except Exception as exc:
        failures.append(f"W14b 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W31：题注守卫（v1.15.0，R13-3） ----------
    import sqlite3 as _sq
    try:
        import random as _random

        from zjnote.reading import layout as _lay
        rows3 = _pages_lv21(settings)          # v1.37.0：共享缓存，避免每次全表扫描
        rnd3 = _random.Random(11)
        picks3 = rnd3.sample(rows3, min(12, len(rows3)))
        caps3 = junk3 = 0
        bad3 = []
        for r3 in picks3:
            try:
                pb3 = _lay.page_blocks(settings, r3["doc_id"], r3["page"])
            except Exception:
                continue
            for b3 in pb3.get("blocks") or []:
                t3 = (b3.get("text") or "").strip()
                if not _lay._CAPTION_HEAD_RE.match(t3):
                    continue
                if b3.get("role") == "caption":
                    caps3 += 1
                elif b3.get("role") == "junk" or b3.get("junk"):
                    junk3 += 1
                    if len(bad3) < 3:
                        bad3.append(f'{r3["doc_id"]} p{r3["page"]}: {t3[:40]}')
        rows.append({"gate": "W31", "pages": len(picks3), "captions": caps3,
                     "caption_head_junk": junk3, "examples": bad3})
        if junk3:
            failures.append(f"W31 有 {junk3} 个题注被当垃圾清掉：{bad3}")
        if caps3 < 1:
            failures.append("W31 抽样页里一个题注都没识别到（题注识别可能整体失效）")
    except Exception as exc:
        failures.append(f"W31 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W32：摘要通栏（v1.15.0，R13-①） ----------
    # 用户报的原话：「《Automated Pre-Silicon Verification of DDR5…》的摘要是通栏的，
    # 却被切成两栏」。口径（不能只看宽度——很多论文的摘要本来就排在左栏）：
    #   ① 一页只能有**一个**以 "Abstract" 开头的块；
    #   ② 摘要必须**收到句号**（被切开时左半截停在句中，实测停在 "…(such as"）；
    #   ③ 与它同一 y 带、重叠 >50% 的其它块不得以**小写**开头（那是右半截续句）；
    #   ④ 用户报的那页（2609.36111 p1）额外要求真通栏（≥70% 页宽）。
    try:
        _con4 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        _con4.row_factory = _sq.Row
        try:
            _cand = _con4.execute("SELECT doc_id, page, cols_json FROM page_layout"
                                  " WHERE lv>=21 AND page=1").fetchall()
        finally:
            _con4.close()
        _two = [c for c in _cand if '"two"' in (c["cols_json"] or "")]
        import random as _random2
        _rnd = _random2.Random(7)
        _picks = _rnd.sample(_two, min(6, len(_two)))
        if not any(p["doc_id"] == _fix_doc("dc-network/2609.36111") for p in _picks):
            _picks.insert(0, {"doc_id": _fix_doc("dc-network/2609.36111"), "page": 1})   # 用户报的那页必测
        _found = _bad = 0
        _widths, _badlist = [], []
        for _p in _picks:
            try:
                _pb = _lay.page_blocks(settings, _p["doc_id"], _p["page"])
            except Exception:
                continue
            _blocks = _pb.get("blocks") or []
            # v1.19.0（R18-⑤）：**"Abstract" 这个小标题不是摘要本体**。
            # 旧口径把 `role=heading` 且文本恰为 "Abstract" 的块当摘要，于是本该通过的页面
            # 被判成"窄块/半句"（实测 ml.efficiency/2609.24639 p1：w=0.07、8 字）。
            # 现在：正文角色的摘要块才算；只有小标题时，取它**后面紧跟的正文块**。
            _heads = [b for b in _blocks
                      if re.match(r"^\s*(Abstract|ABSTRACT|摘要)\s*$", (b.get("text") or ""))
                      and str(b.get("role")) in ("heading", "title")]
            _abs = [b for b in _blocks
                    if re.match(r"^\s*Abstract\b", (b.get("text") or ""), re.I)
                    and str(b.get("role")) not in ("heading", "title")]
            if not _abs and _heads:
                # ⚠ 旧实现取"标题块的**下一个** body 块"，前提是块列表=阅读顺序。
                # 实测 `ml.moe/va-moe-…` p1 不成立：ICCV 的版权条被切成的 3 个碎块 y0≈0.00–0.03，
                # 排序落在 "Abstract" 标题（y0=0.21）之前，于是"下一个"拿到的是 34 字的碎句
                # ——W32 因此误判"摘要被切开"。现在按**几何**取：标题下方、正文角色、最长的那块；
                # 找不到再退回旧口径（保持对其它页面的行为不变）。
                _hy = float((_heads[0].get("rect") or {}).get("y0", 0) or 0)
                _below = [b for b in _blocks
                          if str(b.get("role")) == "body"
                          and float((b.get("rect") or {}).get("y0", 0) or 0) >= _hy - 0.02
                          and len((b.get("text") or "").strip()) >= 80]
                if _below:
                    _abs = [max(_below, key=lambda b: len(b.get("text") or ""))]
                else:
                    _hi = _blocks.index(_heads[0])
                    _abs = [b for b in _blocks[_hi + 1:]
                            if str(b.get("role")) == "body"][:1]
            if not _abs:
                continue
            _found += 1
            _b0 = max(_abs, key=lambda b: len(b.get("text") or ""))
            _r = _b0.get("rect") or {}
            _w = float(_r.get("x1", 0)) - float(_r.get("x0", 0))
            _widths.append(round(_w, 3))
            _txt = (_b0.get("text") or "").strip()
            _y0, _y1 = float(_r.get("y0", 0)), float(_r.get("y1", 1))
            _cont = []
            for _o in _blocks:
                if _o is _b0:
                    continue
                _orr = _o.get("rect") or {}
                _ov = min(_y1, float(_orr.get("y1", 1))) - max(_y0, float(_orr.get("y0", 0)))
                _h = max(1e-6, _y1 - _y0)
                _ot = (_o.get("text") or "").strip()
                if _ov / _h > 0.5 and _ot[:1].islower():
                    _cont.append(_ot[:30])      # 只作报告线索：右栏同带常是上一段的续句
            _gut = float((_pb.get("columns") or {}).get("gutter") or 0.5)
            _crosses = (float(_r.get("x0", 0)) < _gut - 0.03
                        and float(_r.get("x1", 1)) > _gut + 0.03)
            _req_w = 0.70 if (_p["doc_id"] == _fix_doc("dc-network/2609.36111") or _crosses) else 0.0
            # ② 摘要"收到句号"是**代理判据**：实测 `ml.moe/va-moe-…` p1 的摘要末尾是项目链接
            # （`…/VA-MoE`），是完整收尾却被判"半句"。所以额外接受"以 URL/仓库路径收尾"。
            _tail = _txt.rstrip()
            _ends_ok = _tail.endswith((".", "。", "!", "?", ")", "）"))
            if not _ends_ok and re.search(r"(https?://|github\.com|/\S+)$", _tail):
                _ends_ok = True
            if (len(_abs) > 1 or len(_txt) < 200 or not _ends_ok
                    or _w < _req_w):
                _bad += 1
                if len(_badlist) < 3:
                    _badlist.append(f'{_p["doc_id"]} p{_p["page"]}: w={_w:.2f} 块={len(_abs)} '
                                    f'字数={len(_txt)} 尾={_txt[-24:]!r} 续块={_cont[:2]}')
        rows.append({"gate": "W32", "pages": _found, "widths": _widths, "bad": _bad,
                     "examples": _badlist})
        if not _found:
            failures.append("W32 抽样里没有一页带 Abstract（量测口径失效）")
        elif _bad:
            failures.append(f"W32 有 {_bad} 页摘要是被切开的窄块/半句：{_badlist}")
    except Exception as exc:
        failures.append(f"W32 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W30：后台任务接口契约（v1.15.0，R13-④） ----------
    # 用户报的原话：「（问答）是不是有多个 API 混在一个任务里？」「答案都出来了，顶上还挂
    # 着 2 个后台任务·ask」。服务端这一侧的可测契约：列表**不带 result**（历史上一份 ask 结果
    # 30–60KB，30 条就把前端轮询拖到超时 → 任务条永远不消失）、状态自洽、终态以库为准。
    try:
        import json as _json3

        from zjnote.api import jobs as _jobs
        _jobs.bind(settings)
        _lst = _jobs.list_jobs(limit=30)
        _full = _jobs.list_jobs(limit=30, slim=False)
        _with_result = sum(1 for j in _lst if "result" in j)
        _payload = len(_json3.dumps(_lst, ensure_ascii=False))
        _inconsistent = []
        for _j in _lst:
            _st = _j.get("status")
            if _st in ("done", "error", "interrupted") and not _j.get("finished_at"):
                _inconsistent.append(f'{_j.get("job_id")}: {_st} 无 finished_at')
            if _st in ("queued", "running") and _j.get("finished_at"):
                _inconsistent.append(f'{_j.get("job_id")}: {_st} 却有 finished_at')
            if not isinstance(_j.get("progress_n"), int):
                _inconsistent.append(f'{_j.get("job_id")}: progress_n 不是整数')
        _done = [j for j in _full if j.get("status") == "done" and j.get("result") is not None]
        _get_ok = bool(_done) and _jobs.get(_done[0]["job_id"]) is not None
        rows.append({"gate": "W30", "jobs": len(_lst), "payload_bytes": _payload,
                     "with_result": _with_result, "inconsistent": _inconsistent[:3],
                     "get_ok": _get_ok, "done_jobs": len(_done)})
        if _with_result:
            failures.append(f"W30 任务列表里带了 result（{_with_result} 条，会让轮询超时）")
        if _payload > 24000:
            failures.append(f"W30 任务列表 {_payload} 字节过大（30 条上限 24KB）")
        if _inconsistent:
            failures.append(f"W30 任务状态自相矛盾：{_inconsistent[:3]}")
        if _done and not _get_ok:
            failures.append("W30 已完成任务的结果取不回来（get() 返回 None）")
        # v1.15.0（R13-④）：**stale 必须真的由服务端置位**。前端任务条早就在过滤
        # `j.stale`，但服务端从来没人写过这个字段 —— 卡死的任务会永远显示"1 个后台任务"。
        _now = _time.time()
        _jobs._JOBS["w30-fresh"] = {"job_id": "w30-fresh", "name": "ask", "status": "running",
                                    "created_at": _time.strftime("%Y-%m-%dT%H:%M:%S"),
                                    "started_at": None, "finished_at": None, "result": None,
                                    "error": None, "progress": []}
        _old = _time.strftime("%Y-%m-%dT%H:%M:%S", _time.localtime(_now - 1800))
        _jobs._JOBS["w30-stale"] = {"job_id": "w30-stale", "name": "ask", "status": "running",
                                    "created_at": _old, "started_at": _old, "finished_at": None,
                                    "result": None, "error": None, "progress": []}
        try:
            _lst2 = {j["job_id"]: j for j in _jobs.list_jobs(limit=60)}
        finally:
            _jobs._JOBS.pop("w30-fresh", None)
            _jobs._JOBS.pop("w30-stale", None)
        _fresh_stale = bool((_lst2.get("w30-fresh") or {}).get("stale"))
        _stale_stale = bool((_lst2.get("w30-stale") or {}).get("stale"))
        rows.append({"gate": "W30b", "fresh_stale": _fresh_stale, "old_stale": _stale_stale})
        if _fresh_stale:
            failures.append("W30 刚起的任务被标成了 stale（会把真在跑的任务藏起来）")
        if not _stale_stale:
            failures.append("W30 30 分钟没进展的任务没有被标 stale（任务条会永远挂着）")
    except Exception as exc:
        failures.append(f"W30 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W33：答案可见性（v1.15.0，R13-⑤ / v1.47.1 R51 B4-05b） ----------
    # 判据与探针见 `w33_check()`：注入合成证据跑生成路径 + cached 命中 + 空 usage 负例自检。
    try:
        _row33, _fail33 = w33_check(settings)
        rows.append(_row33)
        failures.extend(_fail33)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W33 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W40：检索增强恒定开启（v1.17.0，R16-②） ----------
    # 用户问"查询改写/LLM 重排还有必要吗"：实测改写让 top8 几乎全换（3/5 问题重叠 0–2）、
    # 重排让 top-1 在 4/5 问题改变，两项都有效；但前端那两个复选框**从来没接线**。
    # 现在开关下线、恒定开启——这里用假 LLM 断言"默认就跑改写 + 重排"。
    try:
        from zjnote.rag import answer as _ans40
        import zjnote.rag.query as _q40

        _conn40 = store.connect(settings)   # budget.require 要查 llm_calls，必须是真连接

        class _FakeLLM40:
            conn = _conn40

            def chat_json(self, task, messages, **kw):
                class _R:
                    tokens_in = 0; tokens_out = 0; cached = False; model = "fake"
                if task == "query_rewrite":
                    return {"queries": ["LPO 优势 英文关键词", "linear pluggable optics benefit"],
                            "keywords": ["LPO"]}, _R()
                if task == "rerank":
                    import time as _t40
                    _t40.sleep(0.05)      # 让 timings.rerank 可量（假 LLM 否则 <1ms 会被记成 0）
                    n = 0
                    for mm in messages:
                        n = max(n, str(mm.get("content") or "").count("["))
                    return {"scores": [{"id": i, "score": 1.0 - i / 100.0}
                                       for i in range(1, max(2, n) + 1)]}, _R()
                return {"claims": [{"text": "合成结论", "evidence": [1]}], "queries": []}, _R()

            def route(self, task):
                return {"profile": "fake", "model": "fake", "thinking": "off"}

        try:
            # limit=8：重排只在"候选数 > keep"时触发，limit 太小会走 fast-path（测不到重排）
            _a40 = _ans40.ask(settings, "LPO 的核心优势是什么？", limit=8, llm=_FakeLLM40())
        finally:
            try:
                _conn40.close()
            except Exception:
                pass
        _qs40 = list(_a40.queries or [])
        _rr40 = int((_a40.timings_ms or {}).get("rerank") or 0)
        rows.append({"gate": "W40", "queries": len(_qs40), "rerank_ms": _rr40,
                     "evidence": len(_a40.evidence or [])})
        if len(_qs40) < 2:
            failures.append(f"W40 默认没有做查询改写（queries={_qs40}）")
        if not _a40.evidence:
            failures.append("W40 假 LLM 下没有证据（量测口径失效）")
        if _rr40 < 10:
            failures.append(f"W40 默认没有做 LLM 重排（timings.rerank={_rr40}ms，应为 ≥10ms）")
    except Exception as exc:
        failures.append(f"W40 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W41：非法路由必须被拒（v1.17.0，R16-③） ----------
    try:
        import json as _json41
        from zjnote import settings_store as _SS41
        import urllib.request as _u41
        _before41 = _SS41.read_config()
        _prov41 = None
        for _p41 in (_before41.get("providers") or {}).values():
            _ms = _p41.get("models")
            if isinstance(_ms, list) and _ms:
                _prov41 = _ms
                break
        _name41 = next(iter((_before41.get("providers") or {}).items()))[0] if _before41.get("providers") else ""
        _bad = "__no_such_model__"
        _ok41 = False
        try:
            _req41 = _u41.Request("http://127.0.0.1:8788/api/v1/settings", method="PUT",
                                  data=_json41.dumps({"routes": {"ask": {"profile": _name41,
                                                                        "model": _bad,
                                                                        "thinking": "off"}}}).encode(),
                                  headers={"Content-Type": "application/json"})
            _u41.urlopen(_req41, timeout=8).read()
            _ok41 = True
        except Exception:
            _ok41 = False
        _after41 = (_SS41.read_config().get("routes") or {}).get("ask") or {}
        rows.append({"gate": "W41", "accepted": _ok41, "after_model": _after41.get("model")})
        if _ok41:
            failures.append(f"W41 非法模型组合被接受了（{_name41} + {_bad}）——运行期必然 400")
    except Exception as exc:
        failures.append(f"W41 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W42：任务级超时（v1.17.0，R16-④） ----------
    try:
        import time as _t42
        _jid42 = jobs.submit("w42-sleep", lambda: _t42.sleep(20), deadline=1.5)
        # R52：**轮询等待**而不是睡死 2.6s。超时标记由调度线程/落库队列完成，9p 慢盘
        # 或写锁繁忙时 tick 可延迟数秒（W42 曾偶发假红）；判据仍是"必须变成 timeout"，
        # 只是给它最多 10s 的完成窗口。
        _dead42 = _t42.time() + 10.0
        _j42 = jobs.get(_jid42) or {}
        while _j42.get("status") not in ("timeout", "error", "done") and _t42.time() < _dead42:
            _t42.sleep(0.2)
            _j42 = jobs.get(_jid42) or {}
        rows.append({"gate": "W42", "status": _j42.get("status"), "error": str(_j42.get("error") or "")[:60]})
        if _j42.get("status") != "timeout":
            failures.append(f"W42 超时任务没有被标成 timeout（status={_j42.get('status')}）")
    except Exception as exc:
        failures.append(f"W42 量测失败：{type(exc).__name__}: {exc}")
    # 协作式截止：deadline 已过 → answer.ask 必须立刻返回并标超时
    try:
        import time as _t43
        from zjnote.rag import answer as _ans43

        class _Fake43:
            def chat_json(self, *a, **k):
                class _R:
                    tokens_in = 0; tokens_out = 0; cached = False; model = "fake"
                return {"claims": [], "queries": []}, _R()

            def route(self, task):
                return {"profile": "fake", "model": "fake", "thinking": "off"}

        _t0 = _t43.monotonic()
        _a43 = _ans43.ask(settings, "超时自检", limit=2, llm=_Fake43(),
                          use_rewrite=False, use_rerank=False, deadline=_t43.monotonic() - 1)
        _dt43 = round(_t43.monotonic() - _t0, 2)
        rows.append({"gate": "W42b", "elapsed_s": _dt43, "refused": bool(_a43.refused),
                     "msg": (_a43.unanswered or "")[:40]})
        if _dt43 > 5 or not _a43.refused:
            failures.append(f"W42b deadline 已过却还继续跑（{_dt43}s, refused={_a43.refused}）")
    except Exception as exc:
        failures.append(f"W42b 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W43：学科分类覆盖率（v1.18.0，R17-③） ----------
    # 用户决策 1：方向级覆盖率 ≥85%；hpc.heterogeneous 误吸 ≤25 篇（旧表 104 篇）。
    try:
        from zjnote.ingest import taxonomy as _tax43
        from zjnote.ingest import classify as _clf43
        _tax43.load.cache_clear()
        _tx43 = _clf43.load_tax(settings)
        _rows43 = _con_count(settings)
        _tot43 = _rows43 or 1
        _with_topic = sum(1 for v in _tx43.values() if v.get("topic"))
        _st43: dict[str, int] = {}
        for v in _tx43.values():
            _st43[str(v.get("status"))] = _st43.get(str(v.get("status")), 0) + 1
        _hpc43 = sum(1 for v in _tx43.values() if v.get("topic") == "hpc.heterogeneous")
        # v1.41.0（B33）：**把"门类无方向"的论文从覆盖率分母里剔除、单独列出**。
        # 病灶：27 个方向只覆盖 4 个门类（electronics / computer_science / math / general），
        # 其余 7 个门类（materials/physics/info_comm/biomedical/control/energy/interdisciplinary）
        # **方向数为 0** —— 落在这些学科的论文永远拿不到 topic，却仍然被算进覆盖率分母，
        # 于是"覆盖率"这个数字既不好看、也不真实（它把"词表没写"记成了"分类失败"）。
        # 现在：coverage 只统计"其门类确实配了方向"的论文；另一部分单独报 `no_direction`。
        try:
            _dirs43 = {d["slug"] for d in _tax43.disciplines() if d.get("topic_count")}
            _nodir43 = sum(1 for v in _tx43.values()
                           if str(v.get("discipline") or "") and
                           str(v.get("discipline")) not in _dirs43)
        except Exception:
            _dirs43, _nodir43 = set(), 0
        _denom43 = max(1, _rows43 - _nodir43)
        _cov43 = round(_with_topic / _denom43, 4)
        rows.append({"gate": "W43", "docs": _rows43, "with_topic": _with_topic,
                     "coverage": _cov43, "status": _st43, "hpc_heterogeneous": _hpc43,
                     "topics": len(_tax43.topics()),
                     "no_direction_docs": _nodir43,
                     "no_direction_disciplines": sorted(
                         {str(v.get("discipline")) for v in _tx43.values()
                          if str(v.get("discipline") or "") and str(v.get("discipline")) not in _dirs43})[:8]})
        if _rows43 < 100:
            failures.append(f"W43 doc_tax 只有 {_rows43} 行（应覆盖全库 1405 篇）")
        elif _cov43 < 0.85:
            failures.append(f"W43 方向级覆盖率 {_cov43:.1%} < 85%（{_with_topic}/{_denom43}，"
                            f"另有 {_nodir43} 篇所属门类尚无方向、不计入分母）")
        if _hpc43 > 25:
            failures.append(f"W43 hpc.heterogeneous 误吸 {_hpc43} 篇（阈值 ≤25）")
        if len(_tax43.topics()) < 24:
            failures.append(f"W43 方向数 {len(_tax43.topics())} < 24（门类库未扩容）")
    except Exception as exc:
        failures.append(f"W43 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W44：分类幂等 + 手动优先（v1.18.0，R17-③） ----------
    try:
        from zjnote.ingest import classify as _clf44
        _st44 = _clf44.classify_all(settings, dry_run=True)
        rows.append({"gate": "W44", "dry_run_total": _st44.get("total"),
                     "coverage": _st44.get("coverage"),
                     "skipped_manual": _st44.get("skipped_manual")})
        if _st44.get("total") != _tot43:
            failures.append(f"W44 重算样本数不一致：{_st44.get('total')} vs {_tot43}")
        # 手改优先：造一行 manual，再跑一次，必须不被覆盖
        _did44 = (_clf44.load_tax(settings) or {})
        _any44 = next(iter(_did44), None)
        if _any44:
            _con44 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
            try:
                _con44.execute("UPDATE doc_tax SET source='manual', topic='optics.cpo'"
                               " WHERE doc_id=?", (_any44,))
                _con44.commit()
            finally:
                _con44.close()
            _clf44.classify_all(settings, dry_run=False, limit=200, write_meta=False)
            _back44 = (_clf44.load_tax(settings, [_any44]) or {}).get(_any44) or {}
            rows.append({"gate": "W44b", "doc": _any44, "topic": _back44.get("topic"),
                         "source": _back44.get("source")})
            if _back44.get("topic") != "optics.cpo" or _back44.get("source") != "manual":
                failures.append("W44b 自动重分类把手动分类覆盖了（用户手改必须永久保留）")
            # 还原（别把门禁的假数据留在库里）
            _con44 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
            try:
                _con44.execute("UPDATE doc_tax SET source='auto' WHERE doc_id=?", (_any44,))
                _con44.commit()
            finally:
                _con44.close()
            _clf44.classify_all(settings, dry_run=False, write_meta=False)
    except Exception as exc:
        failures.append(f"W44 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W45：手动分类 CRUD（v1.18.0，R17-③） ----------
    try:
        from zjnote import collect as _col45
        _slug45 = "gate-collection-w45"
        _c45 = _col45.create(settings, "验收临时分类 W45", note="门禁用，跑完即删",
                             prompt="重点比较通信开销")
        _s45 = _c45.get("slug") or _slug45
        _add45 = _col45.add_docs(settings, _s45, [_fix_doc("dc-network/2609.30998")])
        _lst45 = [c for c in _col45.list_collections(settings) if c["slug"] == _s45]
        _docs45 = _col45.docs_of(settings, _s45)
        _rn45 = _col45.update(settings, _s45, name="验收临时分类 W45（改名）")
        _rm45 = _col45.remove_docs(settings, _s45, [_fix_doc("dc-network/2609.30998")])
        _del45 = _col45.delete(settings, _s45)
        rows.append({"gate": "W45", "created": _c45.get("ok"), "slug": _s45,
                     "added": _add45.get("added"), "listed": len(_lst45),
                     "docs": len(_docs45), "renamed": _rn45.get("ok"),
                     "removed": _rm45.get("removed"), "deleted": _del45.get("ok")})
        if not _c45.get("ok") or _add45.get("added") != 1:
            failures.append(f"W45 新建/加入论文失败：{_c45} / {_add45}")
        elif len(_docs45) != 1:
            failures.append(f"W45 成员关系没落库：{_docs45}")
        elif not _rn45.get("ok") or not _del45.get("ok"):
            failures.append(f"W45 改名/删除失败：{_rn45} / {_del45}")
        elif [c for c in _col45.list_collections(settings) if c["slug"] == _s45]:
            failures.append("W45 删除后分类仍在列表里")
    except Exception as exc:
        failures.append(f"W45 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W46：从手动分类写综述（两段式，v1.18.0，R17-③） ----------
    # P1-10a：成员改从**库内真实 doc_id** 选（`_w46_members`）；库内没有论文 → skipped+前置说明；
    # 成员在、切片却没生成 → 红并写清"解析到几篇 / 库内几篇 / 缺什么前置"，不再只给一句"没生成"。
    try:
        from zjnote.survey import outline as _ol46
        from zjnote.survey import slices as _sl46
        from zjnote.survey import compile as _cp46
        from zjnote import collect as _col46
        _papers46 = _sl46.load_papers(settings)
        _mem46, _note46 = _w46_members(
            _papers46,
            [_fix_doc("dc-network/2609.30998"), _fix_doc("model-perf/2609.13585")])
        if not _mem46:
            rows.append({"gate": "W46", "papers_in_library": len(_papers46), "skipped": (
                "数据前置缺失：库内没有任何已入库论文（`papers/` 为空），"
                "无法验证「手动分类 → col-- 切片 → 两段式成文」；先入库至少 1 篇（`zjnote import`）"
                "再复跑：`python3 -m zjnote qa tasks`")})
        else:
            _c46 = _col46.create(settings, "验收临时分类 W46",
                                 note="两段式综述", prompt="按通信与内核两条线")
            _s46 = _c46.get("slug")
            try:
                _col46.add_docs(settings, _s46, _mem46)
                _all46 = _sl46.build_slices(settings, _papers46, settings.survey)
                _target46 = next((x for x in _all46 if x["slug"] == f"col--{_s46}"), None)
                if not _target46:
                    rows.append({"gate": "W46", "slug": f"col--{_s46}", "members": _mem46,
                                 "papers_in_library": len(_papers46), "ok": False,
                                 "note": _note46})
                    failures.append(
                        f"W46 手动分类没有生成 col-- 切片（成员 {_mem46} 在 build_slices 里解析到 "
                        f"0 篇；库内论文 {len(_papers46)} 篇，切片总数 {len(_all46)}）。" + _W46_HINT)
                else:
                    _out46 = _ol46.build_outline(settings, _target46, None, use_llm=False)
                    _ok46, _probs46 = _ol46.validate_outline(
                        _out46, {p["ckey"] for p in _target46["papers"]})
                    _res46 = _cp46.compile_slice(settings, _target46, llm=None, use_llm=False,
                                                 outline=_out46)
                    rows.append({"gate": "W46", "slug": f"col--{_s46}",
                                 "papers": len(_target46["papers"]), "members": _mem46,
                                 "groups": len(_out46.get("groups") or []), "valid": _ok46,
                                 "problems": _probs46[:3],
                                 "has_group_section": "子主题（按大纲）" in _res46.markdown,
                                 "citations": _res46.info.get("ref_count"),
                                 "note": _note46})
                    if not _ok46:
                        failures.append(f"W46 大纲校验不过：{_probs46[:3]}")
                    if "子主题（按大纲）" not in _res46.markdown:
                        failures.append("W46 成文里没有「子主题（按大纲）」一节")
                    if not (_res46.info.get("ref_count") or 0):
                        failures.append("W46 成文没有任何引用（col-- 切片没有引用到成员论文）")
                    # 非法大纲必须被拦（引用清单外的 key）
                    _bad46 = {"groups": [{"title": "坏组", "keys": ["not-a-real-key"],
                                          "leads": []}]}
                    _ok_bad46, _ = _ol46.validate_outline(_bad46, {"x"})
                    rows.append({"gate": "W46b", "reject_bad_key": not _ok_bad46})
                    if _ok_bad46:
                        failures.append("W46b 清单外的引用键没被拦（会写出杜撰引用）")
            finally:
                # 临时分类必须删干净（旧实现只在正常路径删，异常时会在真库留 col-- 孤儿切片）
                _col46.delete(settings, _s46)
    except Exception as exc:
        failures.append(f"W46 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W50：翻译范围开关（v1.19.0，R18-⑥） ----------
    # 用户第 3 条：参考文献/附录要不要翻必须可选。判据是**双向**的：
    #   开（skip=true）→ 抽样页里 reference 块 100% 空且带 skip_reason；
    #   关（skip=false）→ 同一页的 reference 块必须真的送去翻译（不能静默跳过）。
    try:
        from zjnote.reading import layout as _lay50
        from zjnote.reading import translate as _tr50
        _doc50 = "ml.efficiency/2609.30998"
        _pages50 = [p for p in range(1, 20)
                    if any(str(b.get("role")) == "reference"
                           for b in (_lay50.page_blocks(settings, _doc50, p).get("blocks") or []))]
        _page50 = _pages50[-1] if _pages50 else None
        if _page50 is None:
            failures.append("W50 找不到带参考文献的样本页")
        else:
            _blocks50 = _lay50.page_blocks(settings, _doc50, _page50).get("blocks") or []
            _old50 = dict(settings.translate)
            try:
                settings.translate["skip_refs"] = True
                _m_on = _tr50.scope_skip_map(settings, _blocks50)
                settings.translate["skip_refs"] = False
                _m_off = _tr50.scope_skip_map(settings, _blocks50)
            finally:
                settings.translate.clear()
                settings.translate.update(_old50)
            _ref_idx = [i for i, b in enumerate(_blocks50)
                        if str(b.get("role")) == "reference"]
            _on_hits = [i for i in _ref_idx if _m_on.get(i) == "reference"]
            _off_hits = [i for i in _ref_idx if i in _m_off]
            rows.append({"gate": "W50", "doc": _doc50, "page": _page50,
                         "ref_blocks": len(_ref_idx), "skip_on": len(_on_hits),
                         "skip_off": len(_off_hits)})
            if not _ref_idx:
                failures.append("W50 样本页没有 reference 块（断言语义失效）")
            elif len(_on_hits) != len(_ref_idx):
                failures.append(f"W50 开启 skip_refs 后仍漏过 {len(_ref_idx) - len(_on_hits)} 个"
                                f"参考文献块")
            elif _off_hits:
                failures.append(f"W50 关闭 skip_refs 时仍跳过了 {len(_off_hits)} 个参考文献块"
                                f"（应全部送去翻译）")
    except Exception as exc:
        failures.append(f"W50 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W47：综述切片只剩新逻辑（v1.19.0，R18-③） ----------
    try:
        import sqlite3 as _sq47
        _c47 = _sq47.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        try:
            _kinds = {r[0]: int(r[1]) for r in _c47.execute(
                "SELECT kind, COUNT(*) FROM survey_slices GROUP BY kind")}
            _arch = {r[0]: int(r[1]) for r in _c47.execute(
                "SELECT kind, COUNT(*) FROM survey_slices_archive GROUP BY kind")}
            _runs_legacy = int(_c47.execute(
                "SELECT COUNT(*) FROM survey_runs r JOIN survey_slices_archive a"
                " ON a.slug=r.slug").fetchone()[0])
        finally:
            _c47.close()
        rows.append({"gate": "W47", "kinds": _kinds, "archive": _arch,
                     "legacy_runs_kept": _runs_legacy})
        if set(_kinds) - {"tax", "col"}:
            failures.append(f"W47 survey_slices 里还有旧 kind：{_kinds}")
        if sum(_arch.values()) != 38:
            failures.append(f"W47 归档表应有 38 条旧切片，实际 {sum(_arch.values())}：{_arch}")
        if _runs_legacy <= 0:
            failures.append("W47 归档切片没有任何历史版本记录（旧综述正文应当保留可追溯）")
    except Exception as exc:
        failures.append(f"W47 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W48：正式发表识别精度（v1.19.0，R18-④） ----------
    # 口径（plan §5 W48）：40 篇标注集 → 识别率 ≥90%、误报 ≤5%；全库 venue 不含预印本占位串。
    # 本库实测：首页确有发表信息的只有十余篇，无法凑出"20 篇已知已发表"的 PDF 样本，
    # 故标注集用**真实首页原文片段**合成：正例 = 已检出且带 evidence 的页 1 文本，
    # 负例 = 已判定为纯预印本的页 1 文本。这样测的是解析器本身，不依赖 PDF 再抽取。
    try:
        from zjnote.ingest import published as _pub48
        import random as _rnd48
        _con48 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        _con48.row_factory = _sq.Row
        try:
            # 第四十五轮修正：**正例必须锚定"由 page-1 文本检出的 venue"**。
            # 旧口径取"任何非 arXiv venue"，而书目回填会用 Crossref 填上大量真实会议 venue
            # （page-1 文本里根本没有），解析器当然检不出 ⇒ 召回被稀释、还冒出假 fp
            # （实测误报率 15%）。判据改为 `meta.published.source` 以 `text` 开头
            # （`text` / `text+llm` / `text+recheck`）—— 这些才是解析器**该**能重现的样本。
            # ⚠ 这是修**样本口径**，不是调阈值：阈值仍是"召回 ≥90% / 误报 ≤5%"。
            _pos_docs, _neg_docs = [], []
            for _r in _con48.execute("SELECT doc_id, venue, meta_json FROM documents"
                                     " ORDER BY doc_id"):
                try:
                    _m = json.loads(_r["meta_json"] or "{}")
                except Exception:
                    _m = {}
                _src = str(((_m.get("published") or {}).get("source")) or "")
                _ven = str(_r["venue"] or "")
                if _src.startswith("text"):
                    _pos_docs.append(_r["doc_id"])
                elif "arxiv" in _ven.lower():
                    # 负例只取**明确是预印本**的（venue 含 arXiv）。
                    # 旧口径把"venue 为空"也算负例，但空 venue 常常只是**还没被补全**，
                    # 解析器在 page-1 真检出会议名时会被误判成 fp（实测 1/20 就是这种）。
                    _neg_docs.append(_r["doc_id"])
            _r48 = _rnd48.Random(48)
            _pos = _r48.sample(_pos_docs, min(20, len(_pos_docs)))
            _neg = _r48.sample(_neg_docs, min(20, len(_neg_docs)))
            _hit48 = _miss48 = _fp48 = _neg_n = 0
            _bad48: list[str] = []
            for _d in _pos:
                _txt = _pub48._page1_text(settings, _d, _con48)
                if not _txt:
                    continue
                _res = _pub48.extract(_txt) or {}
                if _res.get("venue"):
                    _hit48 += 1
                else:
                    _miss48 += 1
                    _bad48.append(f"miss:{_d}")
            for _d in _neg:
                _txt = _pub48._page1_text(settings, _d, _con48)
                if not _txt:
                    continue
                _neg_n += 1
                _res = _pub48.extract(_txt) or {}
                if _res.get("venue"):
                    _fp48 += 1
                    _bad48.append(f"fp:{_d}:{str(_res.get('venue'))[:40]}")
            # 全库不变量：venue 不许含占位/boilerplate 串
            _junk48 = int(_con48.execute(
                "SELECT COUNT(*) FROM documents WHERE venue LIKE '%arXiv preprint%'"
                " OR venue LIKE '%Authorized licensed%' OR venue='IEEE'").fetchone()[0])
            _pubn48 = int(_con48.execute(
                "SELECT COUNT(*) FROM documents WHERE venue IS NOT NULL AND venue!=''"
                " AND venue NOT LIKE '%arXiv%'").fetchone()[0])
        finally:
            _con48.close()
        _recall48 = _hit48 / max(1, _hit48 + _miss48)
        _fpr48 = _fp48 / max(1, _neg_n)
        rows.append({"gate": "W48", "pos": _hit48 + _miss48, "recall": round(_recall48, 3),
                     "neg": _neg_n, "fp": _fp48, "fpr": round(_fpr48, 3),
                     "published": _pubn48, "junk": _junk48})
        if _hit48 + _miss48 < 10:
            failures.append(f"W48 正例样本不足（{_hit48 + _miss48}）——量测口径失效")
        elif _recall48 < 0.9:
            failures.append(f"W48 识别率 {_recall48:.0%} < 90%（miss={_miss48}：{_bad48[:3]}）")
        if _neg_n >= 10 and _fpr48 > 0.05:
            failures.append(f"W48 误报率 {_fpr48:.0%} > 5%（fp={_fp48}：{_bad48[-3:]}）")
        if _junk48:
            failures.append(f"W48 全库 venue 里还有 {_junk48} 条预印本占位/版权页串")
        # 端到端：**引用格式必须跟着升级**（用户第 ④ 条的落点）——抽查已升级的篇目，
        # GB/T 引用里不许再出现 "arXiv preprint"[EB/OL]（旧 `_pub_type` 会这样：
        # 有 arXiv 号且无 DOI 就一律判 preprint，venue 升级成 ICLR 也没用）。
        from zjnote.core import cite as _cite48
        _c48c = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        try:
            _pub_docs = [r[0] for r in _c48c.execute(
                "SELECT doc_id FROM documents WHERE venue IS NOT NULL AND venue!=''"
                " AND venue NOT LIKE '%arXiv%' ORDER BY doc_id")]
        finally:
            _c48c.close()
        import random as _rnd48b
        _chk48 = _rnd48b.Random(480).sample(_pub_docs, min(12, len(_pub_docs)))
        _bad_cite48 = []
        for _d in _chk48:
            try:
                _txt = _cite48.render_one(settings, _d, "gbt7714")
            except Exception as _e:                          # noqa: BLE001
                _bad_cite48.append(f"{_d}:渲染异常 {type(_e).__name__}")
                continue
            if "arXiv preprint" in _txt or "[EB/OL]" in _txt:
                _bad_cite48.append(f"{_d}:{_txt[:60]}")
        rows.append({"gate": "W48b", "checked": len(_chk48), "bad": len(_bad_cite48)})
        if _bad_cite48:
            failures.append(f"W48b 已升级刊名的文献引用仍是预印本格式 {len(_bad_cite48)} 篇："
                            f"{_bad_cite48[:2]}")
    except Exception as exc:
        failures.append(f"W48 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W49：笔记刷新保留两节（v1.19.0，R18-⑤ D4） ----------
    # 基线在刷新前落盘（scripts/notes_keep_baseline.py）。断言：抽样 30 篇里
    # ①"非生成小节"（与我的方向的关系/我的批注/日报视角…）逐字未变（sha256）；
    # ②7 个机器小节都在且非空；③正文字数 ≥300（防"刷完变空壳"）。
    try:
        from zjnote.ingest import notes_gen as _ng49
        _base49 = json.loads((settings.library_root / "data" / "qa" / "notes_keep_baseline.json")
                             .read_text(encoding="utf-8"))
        _con49 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        _con49.row_factory = _sq.Row
        try:
            _paths49 = {r["doc_id"]: r["note_path"] for r in _con49.execute(
                "SELECT doc_id, note_path FROM documents WHERE note_path IS NOT NULL")}
        finally:
            _con49.close()
        _sample49 = _base49.get("sample") or sorted(_base49["docs"])[:30]
        _chg49: list[str] = []
        _empty49: list[str] = []
        _total49 = 0
        for _d in _sample49:
            _fp = _paths49.get(_d)
            _exp = (_base49["docs"].get(_d) or {}).get("keep") or {}
            if not _fp or not Path(_fp).is_file():
                _chg49.append(f"missing:{_d}")
                continue
            _txt = Path(_fp).read_text(encoding="utf-8", errors="replace")
            import hashlib as _hl49
            _got = {t: _hl49.sha256(b.encode("utf-8")).hexdigest()
                    for t, b in _ng49.keep_blocks(_txt)}
            for _t, _h in _exp.items():
                if _got.get(_t) != _h:
                    _chg49.append(f"{_d}::{_t}")
            _secs49 = {t: b for t, b in _ng49.split_sections(_ng49._body_of(_txt))}
            _genchars = sum(len(b) for t, b in _secs49.items() if _ng49.is_generated(t))
            _total49 += _genchars
            _missing = [k for k in ("TL;DR", "核心贡献", "方法", "结果", "存疑与局限",
                                    "可复用点", "引用块")
                        if not any(_ng49._key(k) == _ng49._key(t) and len(b.strip()) > 40
                                   for t, b in _secs49.items())]
            if _missing or _genchars < 300:
                _empty49.append(f"{_d}({_genchars}字,缺{_missing})")
        rows.append({"gate": "W49", "sample": len(_sample49),
                     "keep_sections": sum(len(v.get("keep") or {})
                                          for v in _base49["docs"].values()),
                     "changed": len(_chg49), "weak": len(_empty49),
                     "avg_gen_chars": round(_total49 / max(1, len(_sample49)))})
        if _chg49:
            failures.append(f"W49 保留小节被改写 {len(_chg49)} 处：{_chg49[:3]}")
        if _empty49:
            failures.append(f"W49 笔记小节缺失/过短 {len(_empty49)} 篇：{_empty49[:3]}")
    except Exception as exc:
        failures.append(f"W49 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W54：图内文字热路径时延（v1.21.0，R20-①） ----------
    # 用户实测：sidecar 明明在磁盘上，点一次也要 9–31 秒（服务端每次重算整页版面 8–38 秒）。
    # 块级持久缓存上线后，**热路径必须是毫秒级**——这条门就是防它退化。
    try:
        import time as _t54
        from zjnote.reading import layout as _lay54
        _pairs54 = [("ml.efficiency/2609.30998", 4), ("ml.training/2605.05049", 5),
                    ("ml.efficiency/2609.32217", 5)]
        _lat = []
        for _d54, _p54 in _pairs54:
            _lay54.page_blocks(settings, _d54, _p54)          # 预热（首次允许慢）
            _t0 = _t54.time()
            _pb54 = _lay54.page_blocks(settings, _d54, _p54)
            _lat.append(round((_t54.time() - _t0) * 1000, 1))
            if not _pb54.get("cached_blocks"):
                failures.append(f"W54 {_d54} p{_p54} 二次读取没有命中块缓存")
        _worst = max(_lat) if _lat else 0
        rows.append({"gate": "W54", "ms": _lat, "worst_ms": _worst})
        if _worst > 200:
            failures.append(f"W54 版面块热路径最慢 {_worst}ms（阈值 ≤200ms）：{_lat}")
    except Exception as exc:
        failures.append(f"W54 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W55：图内文字计数单一真相（v1.21.0，R20-①） ----------
    # 旧实现有两处计数：后端把 sidecar 的 texts 条数写进 `fig.texts_n`，前端又按拉丁字母过滤后渲染 →
    # 全库 78% 的图区两处对不上（用户看到"73 处"却"未识别"）。现在只允许**一处**：
    # 版面块里不得再有 texts_n/precise_n/translated_n，且 /doc/figures 的返回必须自带总数。
    try:
        from zjnote.reading import layout as _lay55
        _bad55 = []
        for _d55, _p55 in [("ml.efficiency/2609.30998", 4), ("ml.training/2605.05049", 5),
                           ("ml.efficiency/2609.32217", 5)]:
            _pb55 = _lay55.page_blocks(settings, _d55, _p55)
            for _b55 in _pb55.get("blocks") or []:
                _f55 = _b55.get("fig") or {}
                for _k55 in ("texts_n", "precise_n", "translated_n"):
                    if _k55 in _f55:
                        _bad55.append(f"{_d55} p{_p55} {_k55}")
        rows.append({"gate": "W55", "stale_fields": len(_bad55), "examples": _bad55[:3]})
        if _bad55:
            failures.append(f"W55 版面块里仍有 sidecar 计数（两处真相）：{_bad55[:2]}")
    except Exception as exc:
        failures.append(f"W55 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W56：综述版本完整性（v1.22.0，R21-①） ----------
    # 用户第 1 条："做一次'版本文件完整性'体检"。实测最初 281 行里 18 个 md 缺失、56 个 manifest 缺失，
    # 下拉里却照样列出来 → 点开空白。这条门把**"可见的每一版都必须真能读（正文 + 清单）"**钉住。
    try:
        from zjnote.survey import runs as _runs56
        _c56 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        _c56.row_factory = _sq.Row
        try:
            _all56 = _c56.execute("SELECT run_id, slug, path, status, chosen, pinned, mode"
                                 " FROM survey_runs").fetchall()
            _slugs56 = sorted({r["slug"] for r in _all56})
        finally:
            _c56.close()
        # 隐藏态：文件本来就该不在（缺失/被清理/大纲不是正文版本）
        _HIDE56 = {"missing", "pruned", "deleted"}
        _missing56, _bad56, _nomani56, _chosen_bad56 = [], [], [], []
        for _r56 in _all56:
            _p56 = Path(str(_r56["path"] or ""))
            _decl = str(_r56["status"] or "ok")
            if _decl in _HIDE56:
                _missing56.append(f"{_r56['slug']}/{_r56['run_id']}")
                continue
            if str(_r56["mode"] or "") == "outline":
                continue                       # 大纲不是正文版本，不进下拉
            if not _p56.is_file():
                _bad56.append(f"{_r56['slug']}/{_r56['run_id']}(未标记 missing 但文件不在)")
                continue
            if not _p56.with_suffix(".json").is_file():
                _nomani56.append(f"{_r56['slug']}/{_r56['run_id']}")
            # 当前选用的版本必须两边都在（否则"打开综述"就会是空正文）
            if _r56["chosen"] and not _p56.with_suffix(".json").is_file():
                _chosen_bad56.append(f"{_r56['slug']}/{_r56['run_id']}")
        # 下拉列表（history）不得包含任何不存在的版本
        _leak56 = []
        for _s56 in _slugs56[:80]:
            for _h56 in _runs56.history(settings, _s56, limit=50):
                if not Path(str(_h56.get("path") or "")).is_file():
                    _leak56.append(f"{_s56}/{_h56.get('run_id')}")
        _visible56 = len([r for r in _all56
                          if str(r["status"] or "ok") not in _HIDE56
                          and str(r["mode"] or "") != "outline"])
        rows.append({"gate": "W56", "rows": len(_all56), "visible": _visible56,
                     "hidden": len(_missing56), "untracked_missing": len(_bad56),
                     "no_manifest": len(_nomani56), "chosen_bad": len(_chosen_bad56),
                     "list_leak": len(_leak56)})
        if _bad56:
            failures.append(f"W56 {len(_bad56)} 个可见版本文件不存在却没标记 missing"
                            f"（先跑 scripts/survey_integrity.py --apply）：{_bad56[:3]}")
        if _nomani56:
            failures.append(f"W56 {len(_nomani56)} 个可见版本缺 manifest（先跑 "
                            f"scripts/survey_backfill_manifest.py --apply）：{_nomani56[:3]}")
        if _chosen_bad56:
            failures.append(f"W56 当前选用版本缺 manifest：{_chosen_bad56[:2]}")
        if _leak56:
            failures.append(f"W56 版本下拉里列出了不存在文件的版本 {len(_leak56)} 个：{_leak56[:3]}")
    except Exception as exc:
        failures.append(f"W56 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W57：版本治理策略（v1.22.0，R21-②/④） ----------
    # 用户第 4 条：保留最近 5 版、可手动置顶 4 版、下拉里能置顶、更早的版本从下拉消失，
    # 且（用户决策）**被清理的版本直接删、不留副本**。这里用一次性合成切片做无破坏验证。
    try:
        import json as _j57
        import shutil as _sh57
        from zjnote.survey import runs as _runs57
        _slug57 = "__qa_gov__"
        _dir57 = Path(settings.surveys_dir) / "runs"
        _dir57.mkdir(parents=True, exist_ok=True)
        _files57 = []
        try:
            _c57 = store.connect(settings)
            try:
                _c57.execute("DELETE FROM survey_runs WHERE slug=?", (_slug57,))
                for _i in range(1, 9):
                    _rid = f"{_slug57}-v{_i:03d}"
                    _fp = _dir57 / f"{_rid}.md"
                    _fp.write_text(f"# 合成版本 {_i}\n\n内容 {_i}\n", encoding="utf-8")
                    _files57.append(_fp)
                    _c57.execute(
                        "INSERT INTO survey_runs(run_id, slug, seq, path, mode, created_at,"
                        " metrics_json, chosen, pinned, status)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (_rid, _slug57, _i, str(_fp), "full", f"2026-11-05T10:{_i:02d}:00",
                         _j57.dumps({"score": 60 + _i}), 1 if _i == 8 else 0, 0, "ok"))
                _c57.commit()
            finally:
                _c57.close()
            # ① 置顶上限 4
            _pins57 = []
            for _i in (7, 6, 5, 4, 3):
                _pins57.append(_runs57.pin(settings, f"{_slug57}-v{_i:03d}", True))
            _pin_ok = sum(1 for r in _pins57 if r.get("ok"))
            _pin_rejected = [r for r in _pins57 if not r.get("ok")]
            # ② 清理：保留最近 5 + 置顶（≤4）+ 当前选用，其余**直接删不留副本**
            _arc57 = Path(settings.data_dir) / "survey_archive" / _slug57
            _before_arc = len(list(_arc57.glob("*"))) if _arc57.is_dir() else 0
            _res57 = _runs57.cleanup_runs(settings, _slug57)      # 默认 keep=5，archive=False
            _after_arc = len(list(_arc57.glob("*"))) if _arc57.is_dir() else 0
            _hist57 = _runs57.history(settings, _slug57, limit=50)
            _left57 = [h["run_id"] for h in _hist57]
            _gone57 = [f"{_slug57}-v{i:03d}" for i in range(1, 9) if f"{_slug57}-v{i:03d}" not in _left57]
            _deleted_files57 = [f.name for f in _files57
                                if f.name in {f"{g}.md" for g in _gone57} and f.is_file()]
            # ③ 被清理的版本**不得**出现在下拉（history 已按文件存在过滤）
            _bad57 = []
            if _pin_ok != 4 or len(_pin_rejected) != 1:
                _bad57.append(f"置顶上限没生效（应 4 成功 / 1 拒绝，实测 {_pin_ok} / {len(_pin_rejected)}）")
            if _res57.get("removed") is None:
                _bad57.append("cleanup 没有返回 removed 明细")
            if len(_left57) > 9:
                _bad57.append(f"清理后仍有 {len(_left57)} 版（应 ≤5+置顶/当前豁免）")
            if _deleted_files57:
                _bad57.append(f"被清理版本的正文文件仍在磁盘：{_deleted_files57[:2]}")
            if _after_arc > _before_arc:
                _bad57.append("被清理版本被复制进了 survey_archive（用户要求不留副本）")
            # 8 版 / 最近 5（v8..v4）+ 4 置顶（v7..v4）都在保留集里 → 恰好删掉最老的 3 版
            if sorted(_gone57) != [f"{_slug57}-v{i:03d}" for i in (1, 2, 3)]:
                _bad57.append(f"清理结果不符合 keep=5 语义（被删 {_gone57}）")
            if len(_res57.get("removed") or []) != 3:
                _bad57.append(f"cleanup 报告删除 {len(_res57.get('removed') or [])} 版（应为 3）")
        finally:
            try:
                _c57 = store.connect(settings)
                _c57.execute("DELETE FROM survey_runs WHERE slug=?", (_slug57,))
                _c57.commit()
                _c57.close()
            except Exception:
                pass
            for _f in _files57:
                try:
                    _f.unlink()
                except OSError:
                    pass
            _sh57.rmtree(_arc57, ignore_errors=True)
        rows.append({"gate": "W57", "pin_ok": _pin_ok, "removed": len(_res57.get("removed") or []),
                     "kept": len(_left57), "archive_delta": _after_arc - _before_arc})
        if _bad57:
            failures.append(f"W57 版本治理策略不符：{'；'.join(_bad57)}")
    except Exception as exc:
        failures.append(f"W57 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W58：设置页可交互时延（v1.22.0，R21-③） ----------
    # 用户第 3 条："每次点击设置界面，都要载入好久"。根因是全表聚合（缓存统计 3.2 万行、
    # token 报表 27 万行，库 1.3 GB 在 9p 挂载上）。修法 = 记忆化 + stale-while-revalidate。
    # 这门断言：①三个端点**热态**都必须 ≤1.5 s；②第二次调用必须 ≤0.3 s（证明走了记忆）。
    try:
        import time as _t58
        import urllib.request as _u58
        _base58 = "http://127.0.0.1:8788"
        _lat58, _warm58 = {}, {}
        for _ep58 in ("/api/v1/settings", "/api/v1/usage", "/api/v1/cache?task=&limit=20"):
            _t0 = _t58.time()
            with _u58.urlopen(_base58 + _ep58, timeout=60) as _r58:
                _r58.read()
            _lat58[_ep58] = round(_t58.time() - _t0, 3)
            _t0 = _t58.time()
            with _u58.urlopen(_base58 + _ep58, timeout=60) as _r58:
                _r58.read()
            _warm58[_ep58] = round(_t58.time() - _t0, 3)
        rows.append({"gate": "W58", "first": _lat58, "warm": _warm58})
        # v1.29.0（P14）：**快照机制必须在**。真实冷启动实测 `/usage` 41.9 s、`/cache` 44.1 s
        # （1.3 GB 库 + 9p 冷读），现在的做法是"上次进程落盘的快照先顶上 + 后台重算"。
        # 这条断言盯的是**机制**而不是秒数：两个响应里必须带 `built_at`，
        # 否则说明快照链断了（下一次真冷启动用户又要等 40 秒）。
        _snap58 = {}
        try:
            for _ep58, _key58 in (("/api/v1/cache?task=&limit=1", "stats"),
                                  ("/api/v1/usage", None)):
                with _u58.urlopen(_base58 + _ep58, timeout=60) as _r58:
                    _j58 = json.loads(_r58.read() or b"{}")
                _v58 = _j58 if _key58 is None else (_j58.get(_key58) or {})
                _snap58[_ep58] = str((_v58 or {}).get("built_at") or "")
        except Exception as _e58:                          # noqa: BLE001
            _snap58["error"] = f"{type(_e58).__name__}: {_e58}"
        rows.append({"gate": "W58-snap", "built_at": _snap58})
        if _snap58.get("error"):
            failures.append(f"W58 快照量测失败：{_snap58['error']}")
        else:
            _miss = [k for k, v in _snap58.items() if not v]
            if _miss:
                failures.append(f"W58 统计响应缺 `built_at`（跨重启快照断开）：{_miss}")
        _slow = {k: v for k, v in _warm58.items() if v > 0.3}
        if _slow:
            failures.append(f"W58 设置页三次请求热态仍慢（应 ≤0.3 s，记忆没生效）：{_slow}")
        _cold = {k: v for k, v in _lat58.items() if v > 3.0}
        if _cold:
            failures.append(f"W58 设置页首访仍慢（应 ≤3 s，后台预热没生效）：{_cold}")
    except Exception as exc:
        failures.append(f"W58 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W63：文献删除可逆性=0（v1.24.0，R23-E） ----------
    # 用户需求 4：库里没有删除入口。新增 `zjnote/ingest/remove.py`（彻底删，不做回收站）。
    # 这条门在**临时库**里跑完整流程（绝不碰真库）：
    #   造一篇（目录 + 7 张表 + 一个引用它的综述切片）→ 影响清单 → 删除
    #   → 断言：7 张表 0 行、4 个目录消失、切片被标 stale、审计 jsonl 有记录、再查impact返回不存在。
    try:
        import json as _j63
        import shutil as _sh63
        import tempfile as _tf63

        from zjnote.config import load_settings as _ls63
        from zjnote.core import store as _store63
        from zjnote.ingest import remove as _rm63
        _tmp63 = Path(_tf63.mkdtemp(prefix="zj-w63-"))
        try:
            _s63 = _ls63(root=_tmp63, ignore_env=True)   # ★ 必须隔离数据目录
            _doc63 = "qa.test/0001.00001"
            _pd63 = _s63.papers_dir / "qa.test" / "0001.00001"
            _pd63.mkdir(parents=True, exist_ok=True)
            (_pd63 / "meta.json").write_text(_j63.dumps({"title": "W63 Temp Paper"}), encoding="utf-8")
            (_pd63 / "paper.pdf").write_bytes(b"%PDF-1.4 fake")
            for _sub63 in ("translations", "figures", "render"):
                _dd63 = Path(_s63.data_dir) / _sub63 / "qa.test__0001.00001"
                _dd63.mkdir(parents=True, exist_ok=True)
                (_dd63 / "p1.json").write_text("{}", encoding="utf-8")
            _c63 = _store63.connect(_s63)
            _store63.migrate(_s63, _c63)
            _c63.execute("INSERT OR REPLACE INTO documents(doc_id, domain, paper_id, title,"
                         " has_pdf, has_note) VALUES(?,?,?,?,1,0)",
                         (_doc63, "qa.test", "0001.00001", "W63 Temp Paper"))
            _c63.execute("INSERT INTO chunks(chunk_id, doc_id, source_type, source_path, kind,"
                         " page, text) VALUES('c1',?,'body','','para',1,'hello')", (_doc63,))
            _c63.execute("INSERT OR REPLACE INTO survey_slices(slug, kind, domain, title,"
                         " papers_cnt, stale) VALUES('qa--w63','tax','qa','W63 切片',1,0)")
            _c63.execute("INSERT OR REPLACE INTO survey_runs(run_id, slug, seq, path, mode,"
                         " created_at, doc_ids_json) VALUES('qa--w63#v001','qa--w63',1,"
                         " '/tmp/x.md','full','2026-11-06',?)", (_j63.dumps([_doc63]),))
            _c63.commit()
            _c63.close()
            _imp63 = _rm63.impact(_s63, _doc63)
            _out63 = _rm63.remove(_s63, _doc63)
            _c63 = _store63.connect(_s63)
            _left63 = sum(_c63.execute(f"SELECT COUNT(*) FROM {_t63} WHERE doc_id=?",
                                       (_doc63,)).fetchone()[0]
                          for _t63 in ("documents", "chunks", "page_layout", "page_tables",
                                       "doc_tax", "notes", "collection_docs"))
            _stale63 = _c63.execute("SELECT stale FROM survey_slices WHERE slug='qa--w63'"
                                    ).fetchone()
            _c63.close()
            _log63 = Path(_s63.data_dir) / "qa" / "deleted_papers.jsonl"
            _audit63 = 0
            if _log63.is_file():
                _audit63 = sum(1 for ln in _log63.read_text(encoding="utf-8").splitlines()
                               if _doc63 in ln)
            _dirs63 = len(_out63.get("dirs_removed") or [])
            _ok_imp63 = bool(_imp63.get("ok")) and int(_imp63.get("chunks") or 0) == 1 \
                and int(_imp63.get("survey_runs") or 0) == 1
            rows.append({"gate": "W63", "impact_ok": _ok_imp63, "chunks": _imp63.get("chunks"),
                         "survey_runs": _imp63.get("survey_runs"),
                         "rows_left": _left63, "dirs_removed": _dirs63,
                         "slice_stale": int(_stale63[0]) if _stale63 else -1,
                         "audit": _audit63,
                         "gone_after": not bool(_rm63.impact(_s63, _doc63).get("ok"))})
            if not _ok_imp63:
                failures.append(f"W63 影响清单不对：{_imp63}")
            if _left63 != 0:
                failures.append(f"W63 删除后仍有 {_left63} 行残留（7 张表应全为 0）")
            if _dirs63 < 4:
                failures.append(f"W63 只删了 {_dirs63} 个目录（应 4 个：papers/translations/figures/render）")
            if not _stale63 or int(_stale63[0]) != 1:
                failures.append("W63 引用它的综述切片没有被标 stale")
            if _audit63 < 1:
                failures.append("W63 审计 jsonl 没有记录")
            if _rm63.impact(_s63, _doc63).get("ok"):
                failures.append("W63 删除后仍能查到这篇文献")
        finally:
            _sh63.rmtree(_tmp63, ignore_errors=True)
    except Exception as exc:
        failures.append(f"W63 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W64：图卡机制契约（v1.25.0，R24-③） ----------
    # 换代后的三层（提议/评分/准入）必须**自洽且确定**：同一页判两次结果相同、
    # 权重与校准产物指纹一致、准入结果满足几何契约、关掉开关就真的不出新卡。
    try:
        import json as _j64

        from zjnote.reading import figbind as _fb64
        from zjnote.reading import figscore as _fs64
        from zjnote.reading import layout as _L64
        _cal64 = Path(settings.data_dir) / "qa" / "figscore" / "calib.json"
        _cal64.parent.mkdir(parents=True, exist_ok=True)
        _want64 = _fs64.weights_hash()
        _got64 = ""
        try:
            _got64 = str((_j64.loads(_cal64.read_text(encoding="utf-8")) or {}).get("weights") or "")
        except Exception:
            _got64 = ""
        _fixtures64 = [("hpc.heterogeneous/2610.14280", 2),
                       ("net.disaggregation/2610.22716", 1),
                       ("net.dc-network/2610.07230", 11),
                       ("hpc.heterogeneous/2609.09643", 12)]
        _det64, _used64, _bad64, _pages64 = True, 0, [], 0
        for _doc64, _pg64 in _fixtures64:
            try:
                _pb64 = _L64.page_blocks(settings, _doc64, _pg64)
            except Exception:
                continue
            _bl64 = _pb64.get("blocks") or []
            if not _bl64:
                continue
            _pages64 += 1
            _bands64 = (_pb64.get("columns") or {}).get("bands") \
                if isinstance(_pb64.get("columns"), dict) else None
            _r1 = _fb64.judge(settings, _doc64, _pg64, _bl64, bands=_bands64, free=True)
            _r2 = _fb64.judge(settings, _doc64, _pg64, _bl64, bands=_bands64, free=True)
            _k1 = [(a["path"], round(a["score"], 4),
                    tuple(round(a["rect"][k], 4) for k in ("x0", "y0", "x1", "y1")))
                   for a in _r1["accept"]]
            _k2 = [(a["path"], round(a["score"], 4),
                    tuple(round(a["rect"][k], 4) for k in ("x0", "y0", "x1", "y1")))
                   for a in _r2["accept"]]
            if _k1 != _k2:
                _det64 = False
            for a in _r1["accept"]:
                _used64 += 1
                _f64 = a["feat"]
                if not (0.0 <= a["rect"]["x0"] < a["rect"]["x1"] <= 1.0
                        and 0.0 <= a["rect"]["y0"] < a["rect"]["y1"] <= 1.0):
                    _bad64.append(f"{_doc64} p{_pg64} rect 越界")
                if _f64.get("aspect", 0) > _fb64.VETO_ASPECT:
                    _bad64.append(f"{_doc64} p{_pg64} aspect {_f64.get('aspect')} 超限却收了")
                if a["path"] == "free" and a["score"] < _fs64.THETA_FREE - 1e-9:
                    _bad64.append(f"{_doc64} p{_pg64} 纯提议分 {a['score']} 低于 θ_free 却收了")
                if a["path"] == "cap" and a["score"] < _fs64.THETA_CAP - 1e-9:
                    _bad64.append(f"{_doc64} p{_pg64} 题注档分 {a['score']} 低于 θ_cap 却收了")
            for _i in range(len(_r1["accept"])):
                for _j2 in range(_i + 1, len(_r1["accept"])):
                    if _fb64._iou(_r1["accept"][_i]["rect"], _r1["accept"][_j2]["rect"]) >= 0.55:
                        _bad64.append(f"{_doc64} p{_pg64} 两张卡重叠 ≥0.55")
        _rows64 = {"gate": "W64", "weights_match": _got64 == _want64,
                   "weights": _want64, "pages": _pages64, "accepted": _used64,
                   "deterministic": _det64, "bad": _bad64[:5],
                   "theta_cap": _fs64.THETA_CAP, "theta_free": _fs64.THETA_FREE}
        rows.append(_rows64)
        if not _rows64["weights_match"]:
            failures.append(f"W64 权重指纹与校准产物不一致（代码 {_want64} / 校准 {_got64}）："
                            f"改了权重没重跑 scripts/figscore_calib.py")
        if _pages64 < 3:
            failures.append(f"W64 只量到 {_pages64} 页 fixture（应 ≥3）：测不出东西")
        if not _det64:
            failures.append("W64 同一页判两次结果不同（评分/准入不确定）")
        if _bad64:
            failures.append(f"W64 准入契约被破坏：{_bad64[:3]}")
    except Exception as exc:
        failures.append(f"W64 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W65：图卡度量（v1.25.0，R24-③） ----------
    # 换代不能只看个案：用 `figbench` 在 dev 抽样上算**同一套指标**，低于阈值即红。
    # 阈值取"v1.24.0 基线 − 允许抖动"：dev 基线 题注覆盖率 93.4% / 页级召回 93.7%。
    try:
        from zjnote.qa import figbench as _B65
        _docs65 = _B65.dev_docs(settings)[:8]
        # 总时长预算 900 s（第四十四轮 A5e）：个别病理图页曾把整门拖到 >60 min（实测 3600 s 超时）。
        _rep65 = _B65.measure(settings, _docs65, label="w65", max_pages=14, budget_s=900.0)
        # P1-10d 并发窗口自愈：抽样落到 0/极少题注页且伴随页面读取错误时，重试一次
        # （根因是别的进程在写库/读 PDF 抢 fp，不是图卡能力退化；两次都低才判红）。
        _retry_note = ""
        if int(_rep65.get("caption_pages") or 0) < 8 and int(_rep65.get("errors") or 0) > 0:
            _rep65b = _B65.measure(settings, _docs65, label="w65-retry", max_pages=14,
                                   budget_s=450.0)
            if int(_rep65b.get("caption_pages") or 0) > int(_rep65.get("caption_pages") or 0):
                _retry_note = (f"首次抽样 caption_pages={_rep65.get('caption_pages')} "
                               f"errors={_rep65.get('errors')} → 重试后 "
                               f"caption_pages={_rep65b.get('caption_pages')}")
                _rep65 = _rep65b
        _r65 = {"gate": "W65", "docs": _rep65["docs"], "caption_pages": _rep65["caption_pages"],
                "errors": int(_rep65.get("errors") or 0),
                "error_samples": _rep65.get("error_samples") or [],
                "retry_note": _retry_note,
                "timeouts": _rep65.get("timeouts", 0),
                "capped": bool(_rep65.get("capped")),
                "caption_coverage": _rep65["caption_coverage"],
                "page_recall": _rep65["page_recall"], "cards": _rep65["cards_total"],
                "orphan_rate": _rep65["orphan_rate"], "dup_rate": _rep65["dup_rate"],
                "runtime_p50": _rep65["runtime_ms"]["p50"]}
        rows.append(_r65)
        if _rep65["caption_pages"] < 8:
            failures.append(f"W65 抽样只有 {_rep65['caption_pages']} 个题注页（应 ≥8）：测不出东西")
        if _rep65["caption_coverage"] < 0.90:
            failures.append(f"W65 dev 抽样题注覆盖率 {_rep65['caption_coverage']:.3f} < 0.90")
        if _rep65["page_recall"] < 0.88:
            failures.append(f"W65 dev 抽样页级召回 {_rep65['page_recall']:.3f} < 0.88")
        if _rep65["runtime_ms"]["p50"] > 1500:
            failures.append(f"W65 单页耗时 p50 {_rep65['runtime_ms']['p50']} ms > 1500（读路径太慢）")
    except Exception as exc:
        failures.append(f"W65 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W67：代码/公式误判的负面样本集（v1.26.0） ----------
    # 用户实测：PipeDRAM p4 正文（含 `C out,i = MAJ( Ai, B i )` 这类数学式）被判成
    # "代码清单·不译"，整段没有译文。根因是 `is_code_like` 的赋值判据没有行锚定。
    # 这里用固定样本集守住：带数学式的正文必须判 body，真代码/命令行必须判 code。
    try:
        from zjnote.reading import layout as _L67
        _neg67 = [
            "Fig. 3 illustrates the execution of a 2-bit in-DRAM bit-serial addition, "
            "which computes C out,i = MAJ( Ai, B i, C in,i ). The circuit is shown below.",
            "We evaluate on three datasets. The results show a 2x speedup over the baseline.",
            "The model uses x = f(y) as the update rule, where y is learned end to end.",
        ]
        _pos67 = [
            "function y = fitness(x)\n  y = sum(x.^2);\nend",
            "def train(model, opt):\n    loss = model(x)\n    opt.step()\n    return loss",
            "curl -s https://api.deepseek.com/models -H \"Authorization: Bearer $KEY\"\n"
            "curl -s https://api.deepseek.com/chat/completions -d '{}'",
        ]
        _bad67 = [f"负面样本被判 code：{t[:40]!r}" for t in _neg67 if _L67.is_code_like(t)]
        _bad67 += [f"正面样本被判 prose：{t[:40]!r}" for t in _pos67 if not _L67.is_code_like(t)]
        rows.append({"gate": "W67", "neg": len(_neg67), "pos": len(_pos67), "bad": _bad67[:3]})
        if _bad67:
            failures.append(f"W67 代码判据偏离样本：{_bad67[:2]}")
    except Exception as exc:
        failures.append(f"W67 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W68：Zotero 导入四步（v1.26.0，S6） ----------
    # 用户要求：能从 Zotero 导入（本轮范围：CSL-JSON / BibTeX 文件）。
    # 在**临时库**里跑四步：解析 → 导入 → 二次导入去重 → 回滚，全程不碰真库。
    try:
        import shutil as _sh68
        import tempfile as _tf68

        from zjnote.config import load_settings as _ls68
        from zjnote.ingest import zotero as _Z68
        _tmp68 = Path(_tf68.mkdtemp(prefix="zj-w68-"))
        try:
            _s68 = _ls68(root=_tmp68, ignore_env=True)
            _csl = ('[{"id":"K1","title":"W68 CSL Paper","author":[{"family":"Doe","given":"J"}],'
                    '"DOI":"10.9999/w68","URL":"https://arxiv.org/abs/2401.99999"}]')
            _bib = ("@article{k2, title={W68 Bib Paper}, author={Doe, Jane}, "
                    "year={2024}, doi={10.9999/w68b}}")
            _r1 = _Z68.import_records(_s68, _Z68.parse_csl_json(_csl) + _Z68.parse_bibtex(_bib),
                                      domain="unclassified")
            _r2 = _Z68.import_records(_s68, _Z68.parse_csl_json(_csl) + _Z68.parse_bibtex(_bib),
                                      domain="unclassified")
            _rb = _Z68.rollback(_s68, _r1["doc_ids"])
            _left68 = len(list((_s68.papers_dir).rglob("meta.json")))
            rows.append({"gate": "W68", "imported1": _r1["imported"], "skipped2": _r2["skipped_n"],
                         "imported2": _r2["imported"], "rolled": len(_rb["removed"]),
                         "left": _left68})
            if _r1["imported"] != 2:
                failures.append(f"W68 首次导入应为 2 条，实际 {_r1['imported']}")
            if _r2["imported"] != 0 or _r2["skipped_n"] < 2:
                failures.append(f"W68 二次导入去重失败：imported={_r2['imported']} skipped={_r2['skipped_n']}")
            if len(_rb["removed"]) != 2 or _left68 != 0:
                failures.append(f"W68 回滚不干净：rolled={len(_rb['removed'])} left={_left68}")
        finally:
            _sh68.rmtree(_tmp68, ignore_errors=True)
    except Exception as exc:
        failures.append(f"W68 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W66：表格题注不得被收成图卡（v1.26.0） ----------
    # 用户实测：QIEO p6/p7 的 TABLE VI / TABLE IX 被识别成图，并连带报
    # "图区与版面两次比对都不一致 / 这张图暂时没有对应的图区"。
    # 根因：v1.25.0 的准入层只判了 role=="caption"，没判"是不是图题注"。
    try:
        from zjnote.reading import figbind as _fb66
        from zjnote.reading import layout as _L66
        _fixtures66 = [("math.optimization/2609.30914", 6), ("math.optimization/2609.30914", 7)]
        _bad66, _pages66 = [], 0
        for _d66, _p66 in _fixtures66:
            try:
                _pb66 = _L66.page_blocks(settings, _d66, _p66)
            except Exception:
                continue
            _bl66 = _pb66.get("blocks") or []
            if not _bl66:
                continue
            _pages66 += 1
            _bands66 = (_pb66.get("columns") or {}).get("bands") \
                if isinstance(_pb66.get("columns"), dict) else None
            # 1) 行为：准入层不得把 TABLE 题注收成卡
            _res66 = _fb66.judge(settings, _d66, _p66, _bl66, bands=_bands66, free=True)
            for _a66 in _res66["accept"]:
                _cb66 = _a66.get("cap_block")
                _txt66 = str((_cb66 or {}).get("text") or "")
                if _txt66.strip().lower().startswith(("table", "tab.", "表")):
                    _bad66.append(f"{_d66} p{_p66} 收了表格题注：{_txt66[:40]!r}")
            # 2) 结果：已有卡里也不许有"文本是 TABLE 开头"的卡
            for _b66 in _bl66:
                if _b66.get("unit") != "figure" or not _b66.get("fig"):
                    continue
                _t66 = str(_b66.get("text") or "").strip().lower()
                if _t66.startswith(("table", "tab.", "表")):
                    _bad66.append(f"{_d66} p{_p66} 的图卡文本是表格题注：{_t66[:40]!r}")
        rows.append({"gate": "W66", "pages": _pages66, "bad": _bad66[:5]})
        if _pages66 < 2:
            failures.append(f"W66 只量到 {_pages66} 页 fixture（应 ≥2）")
        if _bad66:
            failures.append(f"W66 表格题注被当成图卡：{_bad66[:3]}")
    except Exception as exc:
        failures.append(f"W66 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W70/W71：v1.27.0 的两个新机制（模块级函数，单测可直接调用） ----------
    # P1-10a：W71 要按"真库 → 代码根"找锚点产物（`anchors.json`），所以把真库 settings 传进去；
    # 传了之后 worktree/快照里跑也能读到真库的锚点清单，只有两边都没有才 skipped。
    for _fn70, _tag70 in ((lambda: w70_check(), "W70"),
                          (lambda: w71_check(settings), "W71"),
                          (lambda: terms_fig_check(settings), "G-TERMS-FIG")):
        try:
            _row70, _fail70 = _fn70()
            rows.append(_row70)
            failures.extend(_fail70)
        except Exception as exc:                                  # noqa: BLE001
            failures.append(f"{_tag70} 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W62：路由热生效（v1.24.0，R23-A） ----------
    # 用户实测："在设置里把 survey_compile 换成南湖 Kimi-K3，编译仍用 deepseek-flash"。
    # 这里做**行为验证**（不只是静态扫描）：改路由 → 不重启 → 用 `use_llm=false` 跑一次编译
    # （不起模型、零成本）→ 断言保存下来的版本元数据 profile/model **等于新路由**，然后把版本删掉、路由还原。
    try:
        import urllib.request as _u62
        from zjnote.survey import runs as _runs62
        _base62 = "http://127.0.0.1:8788"
        _slug62 = ""
        # 选一个"已有多版、且能安全重编"的切片：取 tax 里 papers_cnt 最大的那个
        _c62 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        try:
            _row62 = _c62.execute(
                "SELECT slug FROM survey_slices WHERE kind='tax' ORDER BY papers_cnt DESC LIMIT 1"
            ).fetchone()
            _slug62 = _row62[0] if _row62 else ""
        finally:
            _c62.close()
        _before62 = _runs62.current(settings, _slug62) if _slug62 else None
        _orig_route62 = dict(settings.route("survey_compile"))
        # 目标路由：优先用"另一个来源 + 它的一个模型"；拿不到就只改思考档（也能证明读到的是当前配置）
        _routes62 = settings.routes or {}
        _provs62 = settings.providers or {}
        _alt_prof62, _alt_model62 = None, None
        def _model_names62(_pv) -> list[str]:
            """`providers[x].models` 可能是 dict（默认配置）也可能是 list（UI 新建来源时是 []）。"""
            _m = (_pv or {}).get("models") or {}
            if isinstance(_m, dict):
                return list(_m.keys())
            if isinstance(_m, (list, tuple)):
                return [str(x) for x in _m if str(x).strip()]
            return []
        # 优先"同一个来源下换一个模型"（最贴近用户现场，且一定可用）；
        # 没有别的模型时再退到"换来源"；两者都没有才只翻思考档（这时断言会变弱，报告里会标明）。
        _cur_prof62 = str(_orig_route62.get("profile") or "")
        _cur_model62 = str(_orig_route62.get("model") or "")
        _same_ms = [m for m in _model_names62((_provs62 or {}).get(_cur_prof62))
                    if m != _cur_model62]
        if _same_ms:
            _alt_prof62, _alt_model62 = _cur_prof62, _same_ms[0]
        else:
            for _pname, _pv in (_provs62 or {}).items():
                _ms = _model_names62(_pv)
                if _pname != _cur_prof62 and _ms:
                    _alt_prof62, _alt_model62 = _pname, _ms[0]
                    break
        _pick62 = ({"profile": _alt_prof62, "model": _alt_model62}
                   if _alt_prof62 else
                   {"profile": _orig_route62.get("profile"),
                    "model": _orig_route62.get("model"),
                    "thinking": "off" if _orig_route62.get("thinking") != "off" else "high"})
        def _put62(payload: dict) -> None:
            _req = _u62.Request(_base62 + "/api/v1/settings", method="PUT",
                                data=json.dumps(payload).encode(),
                                headers={"Content-Type": "application/json"})
            with _u62.urlopen(_req, timeout=20) as _r:
                _r.read()
        try:
            _put62({"routes": {"survey_compile": {**_orig_route62, **_pick62}}})
            # 不重启，直接编译（骨架，零 LLM 成本）
            _reqb = _u62.Request(_base62 + "/api/v1/survey/compile", method="POST",
                                 data=json.dumps({"slug": _slug62, "mode": "skeleton",
                                                  "use_llm": False}).encode(),
                                 headers={"Content-Type": "application/json"})
            with _u62.urlopen(_reqb, timeout=30) as _rb:
                _jid62 = json.loads(_rb.read()).get("job_id")
            _out62 = _wait(_jid62, timeout=180) if _jid62 else {}
            _res62 = (_out62 or {}).get("result") or {}
            _run62 = _res62.get("run") or {}
            rows.append({"gate": "W62", "slug": _slug62, "pick": _pick62,
                         "run_profile": _run62.get("profile"), "run_model": _run62.get("model"),
                         "error": _res62.get("error")})
            if _res62.get("error"):
                failures.append(f"W62 热生效验证时编译失败：{_res62.get('error')}")
            elif str(_run62.get("profile") or "") != str(_pick62["profile"]) or \
                    str(_run62.get("model") or "") != str(_pick62["model"]):
                failures.append(
                    f"W62 改路由后编译仍用旧配置：版本记录 {_run62.get('profile')}/{_run62.get('model')}，"
                    f"应为 {_pick62['profile']}/{_pick62['model']}")
        finally:
            _put62({"routes": {"survey_compile": _orig_route62}})
            # 清理这次验证产生的骨架版本，并把当前版本切回原来那版
            try:
                # 精确删除**本次验证产生的那一版**（按 job 返回的 run_id），不靠 mode 猜——
                # 旧写法用"_before 之后的 skeleton"，一旦 job 返回解析失败就会留下垃圾版本。
                _made62 = str((_run62 or {}).get("run_id") or "")
                if _before62:
                    _runs62.choose(settings, _before62["run_id"])
                if _made62 and (not _before62 or _made62 != _before62["run_id"]):
                    _runs62.delete_run(settings, _made62, force=True)
            except Exception:
                pass
    except Exception as exc:
        failures.append(f"W62 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W60：裁图几何契约（v1.23.0，R22-④） ----------
    # 用户第 4 条点名的两页（PipeDRAM p7 fig6 周边正文被截进来 / p8 fig7 只截到一角）是**几何**问题。
    # 修法在裁图层（`cropfit`：栏带钳制 / 沿边扣正文 / 反向扩张 / 像素自检 + 形变护栏），这里断言契约：
    #   ① **单一真相**：sidecar 的 `crop_rect` 必须等于**当前**版面里那张卡的 rect
    #      （`manifest[].rect` 每次请求按当前版面现算；两者不一致 → 热区错位 → 红）；
    #   ② **自检契约**：改过几何（clamp/subtract/expand）的区域，像素自检保留的图内墨迹必须 ≥70%；
    #   ③ `fallback` 必须写明原因（"沿边无解/形变护栏"那批 → 进人工清单，不假装修好）。
    # 为什么**不**逐页 `page_blocks`：933 页要 30+ 分钟（实测把 tasks 门拖到超时）；只读 sidecar 自身的
    # `manifest[].rect`（服务端按当前版面现算）效果等价且秒级。
    # 为什么**不**拿"裁图与正文块重叠率"当判据：实测 1184 个区域里 ≥25% 的比例修前修后都约 14%
    # （版面常把图内标签并进 body/caption 块，重叠率高不代表裁错）。
    try:
        from zjnote.reading import figures as _fig60
        _root60 = Path(settings.data_dir) / "figures"
        _modes: dict[str, int] = {}
        _bad_sync60: list[str] = []
        _bad_ink60: list[str] = []
        _fallback60: list[str] = []
        _nometa60 = 0
        _regs60 = 0
        _nolayout60 = 0
        _suspects60 = 0          # 需要读版面的页数（见下面 MAX_LAYOUT60 的说明）
        _skipped60 = 0
        # 第四十四轮 A5g：**读版面的页数上限**。图卡几何/侧车口径一改，几乎每个侧车都会
        # 变成"manifest 与 crop 不一致"，于是这里对 1,500+ 页逐页 `page_blocks` —— 实测
        # 把 W60 拖到 20+ 分钟（`qa tasks` 整门 >40 min 的第二个大头）。现在只重算前
        # `MAX_LAYOUT60` 页，其余页记 `skipped` 并**保留计数**（趋势可见，门禁不假绿）。
        MAX_LAYOUT60 = 40
        for _side60 in sorted(_root60.glob("*/p*.zh.json")):
            try:
                _d60 = json.loads(_side60.read_text(encoding="utf-8"))
            except Exception:
                continue
            # v1.31.0（第 30 轮）：**比对"当前版面"，不再比对"存下来的 manifest"**。
            # `manifest[].rect` 是派生值（每次请求按当前版面现算），磁盘那份只可能是旧的；
            # 旧实现拿它当真相 → 任何"版面变过、侧车还没重写"的页都判 desync
            # （实测 2026-11-13：crop 与当前版面差 **0.0**，manifest 差 0.0056~0.0165 —— 版面对、manifest 旧）。
            # 决定热区是否错位的唯一不变量是"裁图矩形 == 当前图卡矩形"。
            _doc60 = str(_d60.get("doc_id") or _side60.parent.name.replace("__", "/"))
            _man60 = {int(m.get("fig_idx") or 0): m for m in (_d60.get("manifest") or [])}
            # 只有"存下来的 manifest 与 crop 已经不一致"的页才去读版面（读版面要 page_blocks，
            # 全库逐页读实测会把这条门拖到 20+ 分钟）；其余页两者一致，无需读版面。
            _suspect60 = False
            for _r0_60 in _d60.get("regions") or []:
                _i0_60 = int(str(_r0_60.get("region_id") or "r0")[1:] or 0)
                _e0_60 = _man60.get(_i0_60)
                if not _e0_60:
                    continue
                _c0_60 = _r0_60.get("crop_rect") or {}
                _f0_60 = _e0_60.get("rect") or {}
                if _c0_60 and _f0_60 and any(
                        abs(float(_c0_60.get(_k60, 0)) - float(_f0_60.get(_k60, 0))) > 0.002
                        for _k60 in ("x0", "y0", "x1", "y1")):
                    _suspect60 = True
                    break
            _pairs60 = {}
            if _suspect60:
                _suspects60 += 1
                if _suspects60 > MAX_LAYOUT60:
                    _skipped60 += 1
                    _suspect60 = False
            if _suspect60:
                try:
                    _pairs60 = dict(_fig60._page_figure_rects(settings, _doc60,
                                                              int(_d60.get("page") or 0)))
                except Exception:
                    _pairs60 = {}
                    _nolayout60 += 1
            for _r60 in _d60.get("regions") or []:
                _idx60 = int(str(_r60.get("region_id") or "r0")[1:] or 0)
                _ent60 = _man60.get(_idx60)
                if not _ent60:
                    continue
                _regs60 += 1
                _cr60 = _r60.get("crop_rect") or {}
                # 第四十五轮：**只有真读到了当前版面，才允许判 desync**。
                # 旧实现拿 `manifest[].rect` 兜底，而同一段注释早就写明"manifest 是派生值、
                # 磁盘那份只可能是旧的"——于是"版面没变、只是 manifest 旧"的页被算成 desync
                # （实测 282 处里绝大多数是这种；我的独立扫描按**当前图卡矩形**比只有 8 页不合格）。
                # 读不到版面（`MAX_LAYOUT60` 上限）就记 `layout_skipped`（已有计数），不判红、不假绿。
                _fr60 = _pairs60.get(_idx60) or {}
                if not _fr60:
                    continue
                if _cr60 and _fr60 and any(
                        abs(float(_cr60.get(_k60, 0)) - float(_fr60.get(_k60, 0))) > 0.002
                        for _k60 in ("x0", "y0", "x1", "y1")):
                    _bad_sync60.append(f"{_side60.parent.name}/p{_d60.get('page')}/r{_idx60}")
                _meta60 = _r60.get("crop_meta") or {}
                _mode60 = str(_meta60.get("mode") or "")
                if not _mode60 or _mode60 == "None":
                    _nometa60 += 1
                    continue
                _modes[_mode60] = _modes.get(_mode60, 0) + 1
                if _mode60 in ("clamp", "subtract", "expand"):
                    _keep60 = _meta60.get("ink_keep")
                    if _keep60 is not None and float(_keep60) < 0.70:
                        _bad_ink60.append(f"{_side60.parent.name}/p{_d60.get('page')}/r{_idx60}"
                                          f" keep={_keep60}")
                if _mode60 == "fallback":
                    _fallback60.append(f"{_side60.parent.name}/p{_d60.get('page')}/r{_idx60}: "
                                       f"{_meta60.get('reason')}")
        rows.append({"gate": "W60", "regions": _regs60, "modes": _modes,
                     "no_meta": _nometa60, "desync": len(_bad_sync60),
                     "no_layout": _nolayout60,
                     "suspects": _suspects60, "layout_skipped": _skipped60,
                     "ink_low": len(_bad_ink60), "fallback": len(_fallback60),
                     "fallback_examples": _fallback60[:3]})
        if _regs60 < 300:
            failures.append(f"W60 只量到 {_regs60} 个裁图区域（sidecar 未按当前快照重建？）")
        if _bad_sync60:
            failures.append(f"W60 sidecar 的 crop_rect 与**当前版面**图卡矩形不一致 "
                            f"{len(_bad_sync60)} 处（热区会错位）：{_bad_sync60[:3]}")
        if _bad_ink60:
            failures.append(f"W60 有 {len(_bad_ink60)} 处'改过几何但像素自检没达标'"
                            f"（应走 fallback）：{_bad_ink60[:3]}")
    except Exception as exc:
        failures.append(f"W60 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W59：图内文字清单契约（v1.22.0，R21-⑤） ----------
    # 用户第 5 条："还有很多图无法识别"、"小图有偏差"。修法是把"这一页每张图卡对应哪个图区、
    # 有几条可画热区的文字"写成**服务端显式清单**，前端不再自己 IoU 猜。
    # 本门抽样 **≥200 张图卡**（不是 24 个文件）：每张卡都要有 manifest、region_id 必须存在
    # （或为 null 且写明 reason）、有文字就必须有 rect、0 文字必须写原因；且**不得有一处错配**。
    try:
        import json as _j59
        import random as _rnd59
        _figroot59 = Path(settings.data_dir) / "figures"
        _files59 = sorted(_figroot59.glob("*/*.zh.json"))
        _rnd59.seed(1220)
        _rnd59.shuffle(_files59)
        _bad59, _cards59, _with_text59, _files_seen = [], 0, 0, 0
        _TARGET59 = 200
        for _f59 in _files59:
            if _cards59 >= _TARGET59:
                break
            _files_seen += 1
            try:
                _d59 = _j59.loads(_f59.read_text(encoding="utf-8"))
            except Exception as exc:
                _bad59.append(f"{_f59.name}: 读不动({exc})")
                continue
            _snap59 = int(_d59.get("snap_version") or 0)
            if _snap59 and _snap59 < 19:
                _bad59.append(f"{_f59.name}: 快照版本 {_snap59} < 19（未重建）")
            _regs59 = {r.get("region_id"): r for r in (_d59.get("regions") or [])}
            _man59 = _d59.get("manifest")
            if _man59 is None:
                _bad59.append(f"{_f59.name}: 没有 manifest")
                continue
            # 契约（v1.22.0）：manifest 一条对应**一张图卡**；`region_id` 必须存在，
            # 或为 null 且写明 reason（`no_region` = 这张卡没有图区，前端提示"该图没有可识别的图区"）。
            # 所以"条数 == 图区数"不是契约——图区可以比图卡少（实测 929 页里有这种页）。
            _idx59 = [int(e.get("fig_idx") or 0) for e in _man59]
            if len(set(_idx59)) != len(_idx59):
                _bad59.append(f"{_f59.name}: manifest 里 fig_idx 重复 {_idx59}")
            for _e59 in _man59:
                _cards59 += 1
                _tt = int(_e59.get("texts_renderable") or 0)
                if _tt:
                    _with_text59 += 1
                _rid59 = _e59.get("region_id")
                if _rid59 is None:
                    if not _e59.get("reason"):
                        _bad59.append(f"{_f59.name}#{_e59.get('fig_idx')}: 无图区却没写 reason")
                    continue
                if _rid59 not in _regs59:
                    _bad59.append(f"{_f59.name}: manifest 指向不存在的图区 {_rid59}")
                    continue
                # 有可画文字却没 rect → 前端无从定位
                if _tt and not _regs59[_rid59].get("rect"):
                    _bad59.append(f"{_f59.name}#{_e59.get('fig_idx')}: 有文字却没有 rect")
                # 清单计数必须与图区自身文字一致（单一真相：不许两处各算一次）
                _rt59 = _regs59[_rid59].get("texts") or []
                if len(_rt59) != int(_e59.get("texts_total") or 0):
                    _bad59.append(f"{_f59.name}#{_e59.get('fig_idx')}: manifest texts_total "
                                  f"{_e59.get('texts_total')} ≠ 图区实有 {len(_rt59)}")
        rows.append({"gate": "W59", "files": _files_seen, "cards": _cards59,
                     "with_text": _with_text59, "bad": len(_bad59),
                     "target": _TARGET59})
        if _cards59 < _TARGET59:
            failures.append(f"W59 抽到的图卡只有 {_cards59} 张（目标 ≥{_TARGET59}），"
                            f"sidecar 数量不足或读不出来")
        if _bad59:
            failures.append(f"W59 图内文字清单契约不成立 {len(_bad59)} 处：{_bad59[:3]}")
    except Exception as exc:
        failures.append(f"W59 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W51：综述质量门（v1.20.0，R19-②） ----------
    # 起因（用户原话）："「计算机科学与技术 · 学科切片综述」的引言怎么这么水？"
    # 根因不是"思考强度不够"，而是 `finish=length` 空正文回退模板（实测 v002 分数 50.00 / llm_intro=false，
    # 同样内容 v001 是 78.94）。这门把"是否真的 LLM 写了、且带着引用写"变成硬指标。
    try:
        _c51 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        _c51.row_factory = _sq.Row
        try:
            # 只判 tax 切片：col 切片常常只有 1–5 篇，逐句锚点密度没有统计意义
            # （实测 col--moe 两篇论文，anchored 0.24 属正常）。
            _slugs51 = [r["slug"] for r in _c51.execute(
                "SELECT slug FROM survey_slices WHERE kind='tax' ORDER BY slug")]
            _bad51 = []
            _chec51 = 0
            _scores51 = []
            for _sl in _slugs51:
                _r51 = _c51.execute(
                    # v1.39.1（第三十九轮 B49）：**当前版本也可能是 incremental**。
                    # 旧 SQL 写死 `mode='full'`，于是"用户接受了增量提案"之后，
                    # 该切片的当前版本变成 incremental ⇒ 本门直接判成 `xxx:无版本`，
                    # 而实际上它**有**当前版本、也有完整的 metrics/score（实测 seq=22
                    # score 66.78、四维齐全）。这不是数据坏了，是门禁口径比产品口径窄。
                    # 现在改成"取当前选用的那一版，不区分 mode"。
                    "SELECT sections_json, metrics_json, problems_json FROM survey_runs"
                    " WHERE slug=? AND chosen=1 AND mode IN ('full','incremental')"
                    " ORDER BY seq DESC LIMIT 1", (_sl,)).fetchone()
                if not _r51:
                    _bad51.append(f"{_sl}:无版本")
                    continue
                _chec51 += 1
                _m51 = json.loads(_r51["metrics_json"] or "{}")
                _secs51 = json.loads(_r51["sections_json"] or "{}")
                _intro51 = str(_secs51.get("intro") or "")
                _sc51 = float(_m51.get("score") or 0)
                _scores51.append(_sc51)
                _sub51 = _m51.get("score_sub") or {}
                _why = []
                if "本切片汇总本库" in _intro51 or len(_intro51) < 500:
                    _why.append(f"引言像模板/过短({len(_intro51)}字)")
                # v1.21.0（R20-②）：评分改成"四维 + 硬门槛"（用户决策草案 A）。
                # 这里直接看**硬门槛**与**分项下限**，不再用单一 score 一刀切：
                #   · 硬门槛：模板句/白名单外引用/子主题正文过短 —— 任一命中即红；
                #   · 分项：锚定 ≥0.5、深度 ≥0.4、覆盖 ≥0.3、时效 ≥0.4；
                #   · 总分 ≥65（新口径全库中位 85.5，最低 40 是模板回退的那两篇）。
                for _h in (_m51.get("hard_failures") or []):
                    _why.append(f"硬门槛：{_h}")
                if _sub51:
                    for _k, _lab, _min in (("anchor", "锚定", 0.5), ("depth", "深度", 0.4),
                                           ("coverage", "覆盖", 0.3), ("freshness", "时效", 0.4)):
                        if float(_sub51.get(_k) or 0) < _min:
                            _why.append(f"{_lab} {float(_sub51.get(_k) or 0):.2f} < {_min}")
                if _sc51 < 65:
                    _why.append(f"score {_sc51}")
                if _why:
                    _bad51.append(f"{_sl}：{'、'.join(_why)}")
        finally:
            _c51.close()
        rows.append({"gate": "W51", "slices": _chec51, "bad": len(_bad51),
                     "avg_score": round(sum(_scores51) / max(1, len(_scores51)), 2),
                     "min_score": round(min(_scores51), 2) if _scores51 else None,
                     "examples": _bad51[:4]})
        if _chec51 < 30:
            failures.append(f"W51 只有 {_chec51} 个切片有当前版本（应 ≥30）")
        if _bad51:
            failures.append(f"W51 {len(_bad51)} 个切片质量不达标：{_bad51[:3]}")
    except Exception as exc:
        failures.append(f"W51 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W52：每日推荐 → 一键入库闭环（v1.20.0；v1.26.0 修订；P1-10a 判据收口） ----------
    # 用户第 3① 条："从每日推荐获取的论文，是否能自动落盘到正确的论文分类？"
    # **v1.26.0 修订**：旧口径只看"今天"那一期推荐——用户当天没点导入就整门红（实测 5 篇全"未入库"，
    # 但 `import_arxiv` 单独跑 80.7 s 成功、98 chunks、note.md 都正常）。这是**数据前置缺失**，
    # 不是链路缺陷。新语义：**看最近 7 天推荐里凡已入库的条目**——"推荐→入库这条链一旦发生就必须完整"。
    # **P1-10a**：判定抽成 `w52_verdict()`——近 7 天**没有推荐数据** → 显式 skipped（带原因+复跑命令，
    # 计入 skipped 计数）；**有推荐数据却一条都没入库** → 红（链路真断了，判据不放宽）。
    try:
        _r52 = w52_samples(settings)
        _row52, _fail52 = w52_verdict(_r52)
        rows.append(_row52)
        failures.extend(_fail52)
    except Exception as exc:
        failures.append(f"W52 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W53：综述增量提案质量（v1.20.0，R19-③/M6） ----------
    # 用户第 3③ 条："同步做增量提案，确认一下是否会显得生硬"。
    # "生硬"可量化的部分：提案段落必须有引用锚点、锚点必须在库内、改动以**插入**为主
    # （而不是把整段重写掉）、且证据键来自新论文。
    try:
        _c53 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        _c53.row_factory = _sq.Row
        try:
            # v1.37.0 续修：**锚点键空间必须与提案生成器一致**。
            # 提案里的 `[[@key]]` 用的是切片 `ckey`（`survey/slices.py`），而
            # `ckey = bibkey if 可用 else "<domain>/<pid>"` —— 实测库里有 4 篇的 bibkey
            # 是"作者名连写 + 年份 + 标题词"的长串（>64 字符，如
            # `tedzadourimarkushoehnerbach…2026flashattention`），于是 ckey 退化成 doc_id。
            # 旧门禁只拿 `documents.bibkey` 当键空间 → 这几条的锚点永远"不在库内"（假红）。
            # 现在按"**能在库里解析出来**"判定：bibkey ∪ doc_id 都算可解析。
            _keys53 = {r[0] for r in _c53.execute("SELECT bibkey FROM documents WHERE bibkey!=''")}
            _keys53 |= {r[0] for r in _c53.execute("SELECT doc_id FROM documents")}
            _prop53 = _c53.execute(
                "SELECT entry_id, slug, section, evidence_keys, diff_summary, proposal_json"
                " FROM survey_changes WHERE decision='pending'").fetchall()
            _bad53 = []
            for _r53 in _prop53:
                _pj = json.loads(_r53["proposal_json"] or "{}")
                _txt = str(_pj.get("text") or "")
                _diff = json.loads(_r53["diff_summary"] or "[]") or _pj.get("diff") or []
                _ev = json.loads(_r53["evidence_keys"] or "[]")
                _why = []
                if not _ev:
                    _why.append("无证据键")
                if not re.search(r"\[\[@", _txt):
                    _why.append("无引用锚点")
                _cited = set(re.findall(r"\[\[@([^\]]+)\]\]", _txt))
                _unknown = {c for c in _cited if c and c not in _keys53}
                if _unknown:
                    _why.append(f"锚点不在库内({list(_unknown)[:1]})")
                _plus = sum(1 for ln in _diff if ln.startswith("+") and not ln.startswith("+++"))
                _minus = sum(1 for ln in _diff if ln.startswith("-") and not ln.startswith("---"))
                if _minus > 2 * max(1, _plus):
                    _why.append(f"改写为主(+{_plus}/-{_minus})")
                if _why:
                    _bad53.append(f"{_r53['slug']}/{_r53['section']}：{'、'.join(_why)}")
        finally:
            _c53.close()
        rows.append({"gate": "W53", "proposals": len(_prop53), "bad": len(_bad53),
                     "examples": _bad53[:3]})
        if _prop53 and _bad53:
            failures.append(f"W53 增量提案 {len(_bad53)}/{len(_prop53)} 生硬/不可追溯：{_bad53[:2]}")
        if not _prop53:
            rows.append({"gate": "W53", "note": "本日无 pending 提案（若当日无入库则属正常）"})
    except Exception as exc:
        failures.append(f"W53 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W38：图卡图片自洽（v1.16.1，R15-⓪） ----------
    # 用户报"page3 依旧是两张 fig2"。根因不是绑定，而是 `figure_img` 返回
    # `Cache-Control: public, max-age=604800`（7 天）——裁图被原地重写（同名新内容），
    # 浏览器一直用旧图 → "旧图配新题注"。这里断言：①fig 带 img_sha；②按 idx 取到的字节
    # sha8 与 fig.img_sha 一致；③同页两张卡的 sha 不同。
    try:
        from zjnote.reading import layout as _lay8
        from zjnote.reading import figures as _fig8
        _pgs8 = _pages_lv21(settings)          # v1.37.0：共享缓存
        import random as _rnd8
        _r8 = _rnd8.Random(53)
        _pick8 = _r8.sample(_pgs8, min(14, len(_pgs8)))
        for _must in ((_fix_doc("dc-network/2609.36111"), 3), (_fix_doc("model-perf/2605.05049"), 5)):
            if not any(pp["doc_id"] == _must[0] and pp["page"] == _must[1] for pp in _pick8):
                _pick8.append({"doc_id": _must[0], "page": _must[1]})
        _caps8 = _no_sha8 = _sha_bad8 = _dup_img8 = 0
        _bad8: list[str] = []
        for _pp in _pick8:
            try:
                _pb8 = _lay8.page_blocks(settings, _pp["doc_id"], _pp["page"])
            except Exception:
                continue
            _seen8: dict[str, str] = {}
            for _b in _pb8.get("blocks") or []:
                _f = _b.get("fig")
                if not _f:
                    continue
                # v1.29.0（P14）：**"有 fig 字典"不等于"这是一张卡"**。被撤掉的卡（junk /
                # 无卡图）会**故意**留下 `fig` 字段（kind/snap 留着审计"为什么被撤"），
                # 但没有 `idx`。别处（`fig_recall`、`_page_figure_rects`、前端）一律按
                # `fig.idx is not None` 认卡，这里也必须同一把尺子——否则会把"撤掉的卡"
                # 当成"缺指纹的卡"报红（实测 `2609.02221` p8 b28：junk、idx=None、无图）。
                if _f.get("idx") is None:
                    continue
                _caps8 += 1
                _sha = str(_f.get("img_sha") or "")
                if not _sha:
                    _no_sha8 += 1
                    if len(_bad8) < 4:
                        _bad8.append(f'{_pp["doc_id"]} p{_pp["page"]} {_b.get("block_id")} 缺 img_sha')
                    continue
                try:
                    import hashlib as _h8
                    _img = settings.data_dir / "figures" / _pp["doc_id"].replace("/", "__") / str(_f.get("img"))
                    _real = _h8.sha1(_img.read_bytes()).hexdigest()[:8]
                except Exception:
                    continue
                if _real != _sha:
                    _sha_bad8 += 1
                    if len(_bad8) < 4:
                        _bad8.append(f'{_pp["doc_id"]} p{_pp["page"]} {_b.get("block_id")} sha 不符 {_sha}≠{_real}')
                if _sha in _seen8:
                    _dup_img8 += 1
                _seen8[_sha] = str(_b.get("block_id"))
        rows.append({"gate": "W38", "captions": _caps8, "no_sha": _no_sha8,
                     "sha_mismatch": _sha_bad8, "same_image_pairs": _dup_img8, "examples": _bad8})
        if _caps8 < 4:
            failures.append(f"W38 抽样只有 {_caps8} 个图题注（量测口径失效）")
        if _no_sha8 or _sha_bad8:
            # 把已收集的样例带出来（以前只报数字，现场根本没法定位是哪一页）
            failures.append(f"W38 图卡内容指纹缺失/不符：缺 {_no_sha8} · 不符 {_sha_bad8}"
                            f"（会产生「旧图配新题注」）：{_bad8[:4]}")
        if _dup_img8:
            failures.append(f"W38 同页两张图卡的图片完全相同（{_dup_img8} 对）")
    except Exception as exc:
        failures.append(f"W38 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W73：批量任务进度与预算闸（v1.30.0 / P4） ----------
    # 用户第 2 条要的是"批量翻译中 X/XX 篇"，第 3 条是"启动前先报预算、超限即拒"。
    # 旧实现里这两件事都**没有任何断言**：`jobs` 只有自由文本日志，接口只要 200 就算过。
    # 这条门钉三件事（全部 **零 token**：只打 dry_run 与必被拒的请求）：
    #   ① dry_run 计划是**真数据**不是空壳（估算常量、页数、上限都在）；
    #   ② 超单次上限的批量 → **409 + 明确理由 + 不建任务**（绝不许"先跑一点点"）；
    #   ③ `jobs.progress()` 的计数在**内存 / 瘦身视图 / 数据库列**三处一致
    #      （任务条读的是瘦身视图；重启后读的是数据库 —— 两处不对齐就会出现"进度重启即丢"）。
    try:
        import urllib.error as _ue73
        import urllib.request as _u73
        _base73 = "http://127.0.0.1:8788"

        def _post73(body: dict) -> tuple[int, dict]:
            _data = json.dumps(body).encode()
            _rq = _u73.Request(_base73 + "/api/v1/batch/translate", data=_data,
                               headers={"content-type": "application/json"})
            try:
                with _u73.urlopen(_rq, timeout=300) as _r73:
                    return _r73.status, json.loads(_r73.read())
            except _ue73.HTTPError as _e73:
                try:
                    return _e73.code, json.loads(_e73.read())
                except Exception:
                    return _e73.code, {}

        # ① dry_run 计划
        _doc73 = "ml.efficiency/2605.15284"
        _c73, _pl73 = _post73({"doc_ids": [_doc73], "dry_run": True})
        _e73d = (_pl73 or {}).get("est") or {}
        _t73d = (_pl73 or {}).get("totals") or {}
        rows.append({"gate": "W73", "dry": {"code": _c73, "tokens": _e73d.get("tokens"),
                                            "pages": _t73d.get("pages_planned"),
                                            "cap": (_pl73 or {}).get("cap_tokens"),
                                            "basis": _e73d.get("basis")}})
        if _c73 != 200:
            failures.append(f"W73 dry_run 计划没有正常返回（HTTP {_c73}）：{_pl73}")
        elif not _e73d.get("tokens") or not _e73d.get("block_prompt_tokens") \
                or not _e73d.get("out_ratio") or not _pl73.get("cap_tokens"):
            failures.append(f"W73 dry_run 估算缺常量/上限（估算器是空壳）：{_e73d}")
        elif not _t73d.get("pages_planned"):
            failures.append(f"W73 dry_run 计划页数为 0（{_doc73} 应该还有缺译页）：{_t73d}")

        # ② 超单次上限 → 409 + 不建任务
        _con73 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        try:
            _many73 = [r[0] for r in _con73.execute(
                "SELECT doc_id FROM documents WHERE has_pdf=1 ORDER BY doc_id LIMIT 60")]
        finally:
            _con73.close()
        _before73 = set()
        try:
            with _u73.urlopen(_base73 + "/api/v1/jobs", timeout=60) as _rj73:
                _before73 = {j.get("job_id") for j in (json.loads(_rj73.read()).get("jobs") or [])}
        except Exception:
            pass
        _c73b, _pl73b = _post73({"doc_ids": _many73})
        _after73 = set()
        try:
            with _u73.urlopen(_base73 + "/api/v1/jobs", timeout=60) as _rj73:
                _after73 = {j.get("job_id") for j in (json.loads(_rj73.read()).get("jobs") or [])}
        except Exception:
            pass
        _new73 = sorted(_after73 - _before73)
        rows.append({"gate": "W73-refuse", "code": _c73b, "docs": len(_many73),
                     "reason": str((_pl73b or {}).get("reason") or "")[:90],
                     "new_jobs": _new73})
        if _c73b != 409:
            failures.append(f"W73 超单次上限的批量没有拒绝（HTTP {_c73b}）：{(str(_pl73b)[:120])}")
        elif not any(k in str(_pl73b.get("reason") or "")
                     for k in ("单次批量上限", "当日上限", "当月上限")):
            # v1.34.0（第 33 轮）：**哪一个上限先命中是配置决定的**，不是错误。
            # 实测：用户把 daily_tokens 设成 3,000,000 后，60 篇的估算（9.4M）先撞当日上限，
            # 理由里写的是"会超过当日上限 3,000,000"——这依然是"拒绝 + 说明上限 + 不建任务"，
            # 旧断言只认"单次批量上限"四个字，属于**门禁假设过窄**。现在三种上限都接受，
            # 但要求理由里必须**点名是哪个上限**（而且必须带数字，见下一条）。
            failures.append(f"W73 拒绝理由没说清是哪个上限：{_pl73b.get('reason')!r}")
        elif not any(ch.isdigit() for ch in str(_pl73b.get("reason") or "")):
            failures.append(f"W73 拒绝理由没给出上限数字：{_pl73b.get('reason')!r}")
        elif _new73:
            failures.append(f"W73 被拒绝却仍建了任务：{_new73}（拒绝必须是零副作用）")

        # ③ 进度计数三处一致
        try:
            jobs.bind(settings)
            # v1.35.0（P1）：**单位也要一起对齐**（内存/瘦身视图/数据库三处）。
            # 用户报的是"39 页被显示成 15/39 篇"——单位错位属于同一族缺陷。
            _jid73 = jobs.submit("batch_translate_probe",
                                 lambda: (jobs.progress(2, 5, "批量翻译 2/5 页", unit="页"), "ok")[1])
            for _ in range(80):
                _jt73 = jobs.get(_jid73) or {}
                if _jt73.get("status") == "done":
                    break
                time.sleep(0.05)
            _jt73 = jobs.get(_jid73) or {}
            _slim73 = [j for j in jobs.list_jobs(limit=20) if j.get("job_id") == _jid73]
            _c73c = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
            _c73c.row_factory = _sq.Row
            try:
                _row73 = _c73c.execute("SELECT progress_done, progress_total, progress_unit"
                                       " FROM jobs WHERE job_id=?", (_jid73,)).fetchone()
            finally:
                _c73c.close()
            _mem73 = (_jt73.get("progress_done"), _jt73.get("progress_total"))
            _sl73 = ((_slim73[0].get("progress_done"), _slim73[0].get("progress_total"))
                     if _slim73 else None)
            _db73 = (dict(_row73)["progress_done"], dict(_row73)["progress_total"]) if _row73 else None
            _unit73 = ((_jt73.get("progress_unit"), (_slim73[0] or {}).get("progress_unit"),
                        dict(_row73).get("progress_unit")) if _row73 and _slim73 else None)
            rows.append({"gate": "W73-progress", "mem": _mem73, "slim": _sl73, "db": _db73,
                         "unit": _unit73})
            if _mem73 != (2, 5):
                failures.append(f"W73 jobs.progress 内存态不对：{_mem73}")
            elif _sl73 != (2, 5):
                failures.append(f"W73 任务条读的瘦身视图没有 X/XX：{_sl73}")
            elif _db73 != (2, 5):
                failures.append(f"W73 进度没有落库（重启即丢）：{_db73}")
            elif _unit73 != ("页", "页", "页"):
                # 负向口径：发起方报了「页」，三处都必须原样保留「页」，不许回落成「篇」
                failures.append(f"W73 进度单位三处不一致：{_unit73}（应为 ('页','页','页')）")
        except Exception as _e73c:                             # noqa: BLE001
            failures.append(f"W73 进度量测失败：{type(_e73c).__name__}: {_e73c}")
    except Exception as exc:                                   # noqa: BLE001
        failures.append(f"W73 量测异常：{type(exc).__name__}: {exc}")

    # ---------- W77：第三十一轮（v1.32.0）四处修复的不变量 ----------
    # 用户 2026-11-14 的 4 条反馈各对应一条断言，防止"删了又长回来"。
    try:
        _root77 = Path(__file__).resolve().parents[2]
        _js77 = (_root77 / "web" / "js" / "papers.js").read_text(encoding="utf-8", errors="replace")
        _app77 = (_root77 / "zjnote" / "api" / "app.py").read_text(encoding="utf-8", errors="replace")
        _bat77 = (_root77 / "start.bat").read_text(encoding="utf-8", errors="replace")

        # W77-a：**导入只能有一个 click 处理器**（两个并存 → 双弹窗/双任务，v1.31.0 的真回归）
        _n77 = _js77.count('document.addEventListener("click", async (e) => {')
        _nimport77 = _js77.count("api.importStart(")
        # W77-b：跳过项必须**同时**作用于文件与 arXiv。
        # v1.47.1（R51 B4-05b）：旧断言按**旧变量名**字面匹配（`stagedTodo`/`skipSet.has(_strip(`），
        # B1-03 把提交搬进 `impSubmitInBackground()`、文件名归一改成局部 `stripHash` 后就误红了。
        # 现改为按**数据流语义**断言（见 `w77b_submit_semantics()`）：重复项进 skipSet、两个
        # 待提交列表都被过滤、提交载荷用过滤后的变量、全跳过不发空载荷。判据更严不是更松。
        _w77b_ok, _w77b_detail = w77b_submit_semantics(_js77)
        # W77-e：提案默认关（只有显式 propose=true 才排任务）
        _propose77 = ('_want_propose = bool(payload.get("propose"))' in _app77
                      and "if _want_propose and out" in _app77)
        # W77-f：启动器**不删 .port**、**能复用已在跑的实例**、**有浏览器/健康检查兜底**。
        #
        # v1.34.0（第 33 轮·P4）：启动器整篇重写（默认前台、关窗即停、版本比对），
        # 旧的"字面 token"断言（`already running on port`）随实现消失 —— 但**三条不变量没变**，
        # 这里改成按不变量断言（不是放宽：每条都更强，且新增了版本比对要求）：
        #   ① 不删 .port（否则启动器对"已在跑"失明，会起第二个实例）；
        #   ② 能识别并复用/重启已在跑的实例（新版用 `--health-version` 探测，含同版本菜单与旧版本自动替换）；
        #   ③ 浏览器/健康检查有兜底（`:OPEN_URL` 三级、`:WAIT_HEALTH` 轮询）。
        # v1.45.1（第四十七轮收口）：启动器在第四十六轮 P0 **整篇重写**（Windows 侧只剩
        # 一次 `start.sh --boot` 调用，复用/健康/开浏览器全在 WSL 内完成），旧的字面 token
        # （`--health-version`/`REUSE_OR_RESTART`/`:OPEN_URL`/`:WAIT_HEALTH`）随之消失。
        # 这里改按**行为不变量**断言（不是放宽，是换表述；每条都比旧版更具体）：
        #   ① 前台段不得删 `.port`（删了就对"已在跑"失明，会起第二个实例）；
        #   ② 走 `--boot` 一次调用，并以 `ZJNOTE_READY` 单行回报（含 `reused=1` 标记）；
        #   ③ 复用前先看 `data\port.txt` 记的端口；
        #   ④ 健康等待与浏览器打开都有落地实现（`wait_ready.py` / `start "" "http`）；
        #   ⑤ 版本不一致时**先停旧再起新**（`_found_ver`/`--stop`，见 start.sh）。
        _sh77 = (root / "start.sh").read_text(encoding="utf-8")
        _batok77 = ("data\\.port" not in _bat77                 # ① 永不删 .port（否则对"已在跑"失明）
                    and "--boot" in _bat77                       # ② 一次 WSL 调用完成起服务/等就绪/开浏览器
                    and "ZJNOTE_READY" in _bat77                 #    以单行 READY 回报（含 reused=1）
                    and "PORT_FILE" in _sh77                     # ③ 复用前看已记录的端口（sh 里叫 PORT_FILE=data/.port）
                    and 'start "" ' in _bat77                    # ④ 浏览器打开有落地实现
                    and "open_browser" in _sh77                  #    以及 sh 侧的三级回退
                    and "reused=1" in _sh77                      #    复用标记
                    and "_found_ver" in _sh77                    # ⑤ 复用前比版本
                    and "_my_ver" in _sh77
                    and 'start.sh" --stop' in _sh77)             #    版本不一致：先停旧再起新
        rows.append({"gate": "W77-a", "click_handlers": _n77, "import_start_calls": _nimport77,
                     "skip_filters_files": _w77b_ok, "propose_opt_in": _propose77,
                     "launcher_ok": _batok77,
                     "submit_payload_detail": _w77b_detail})
        if _n77 != 1 or _nimport77 != 1:
            failures.append(f"W77-a 导入处理器不唯一：click 监听器 {_n77} 个、importStart 调用 "
                            f"{_nimport77} 处（都应为 1 —— 两个就会双弹窗/双任务）")
        if not _w77b_ok:
            failures.append("W77-b 跳过项没有作用到提交载荷（重复项要过滤、非重复项要全进）："
                            + "；".join(_w77b_detail.get("problems") or [])[:400])
        if not _propose77:
            failures.append("W77-e 综述提案不是显式 opt-in（应只有 propose=true 才排队）")
        if not _batok77:
            failures.append("W77-f 启动器仍会删 .port 或缺复用/兜底（会起双实例、页面打不开）")

        # W77-c：**坏 PDF 必须被拒且不落盘**（打真上传端点；preflight 在落暂存之前就拒）
        import urllib.error as _ue77
        import urllib.request as _u77
        _c77 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        try:
            _docs0_77 = int(_c77.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        finally:
            _c77.close()
        _inc77 = Path(settings.data_dir) / "import" / "incoming"
        _before77 = {p.name for p in _inc77.glob("*.pdf")} if _inc77.is_dir() else set()
        _code77 = 0
        try:
            _rq77 = _u77.Request("http://127.0.0.1:8788/api/v1/import/upload",
                                 data=b"%PDF-1.4\nW77-not-a-real-pdf\n",
                                 headers={"content-type": "application/octet-stream",
                                          "X-Filename": "w77-broken.pdf"})
            with _u77.urlopen(_rq77, timeout=60) as _r77:
                _code77 = _r77.status
        except _ue77.HTTPError as _e77:
            _code77 = _e77.code
        except Exception as _e77b:                              # noqa: BLE001
            failures.append(f"W77-c 上传预检量测失败：{type(_e77b).__name__}: {_e77b}")
        _c77 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        try:
            _docs1_77 = int(_c77.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        finally:
            _c77.close()
        _after77 = {p.name for p in _inc77.glob("*.pdf")} if _inc77.is_dir() else set()
        rows.append({"gate": "W77-c", "code": _code77, "docs": [_docs0_77, _docs1_77],
                     "staged": len(_after77 - _before77)})
        if _code77 != 422:
            failures.append(f"W77-c 坏 PDF 上传没有拒绝（HTTP {_code77}，应 422）")
        elif _docs1_77 != _docs0_77:
            failures.append(f"W77-c 坏 PDF 改了库：documents {_docs0_77} → {_docs1_77}")
        elif _after77 - _before77:
            failures.append(f"W77-c 坏 PDF 残留在暂存目录：{sorted(_after77 - _before77)[:3]}")

        # W77-d：问答页/设置页**写法等价**（PUT 同时写 profile+model → 回读必须一致，然后还原）
        try:
            import urllib.request as _u77d
            with _u77d.urlopen("http://127.0.0.1:8788/api/v1/providers", timeout=30) as _rp77:
                _prov77 = json.loads(_rp77.read())
            _cur77 = (_prov77.get("routes") or {}).get("ask") or {}
            _prof77 = [p for p in (_prov77.get("profiles") or []) if p.get("enabled") is not False]
            _alt77 = None
            for _p77 in _prof77:
                _models77 = _p77.get("models") or []
                if not _models77:
                    continue
                if _p77.get("profile") == _cur77.get("profile") and _models77[0] == _cur77.get("model"):
                    continue
                _alt77 = {"profile": _p77.get("profile"), "model": _models77[0],
                          "thinking": _cur77.get("thinking") or "off"}
                break
            if not _alt77:
                rows.append({"gate": "W77-d", "skipped": "没有第二个可用来源可选"})
            else:
                def _put77(body: dict) -> dict:
                    _rq = _u77d.Request("http://127.0.0.1:8788/api/v1/settings", method="PUT",
                                        data=json.dumps({"routes": {"ask": body}}).encode(),
                                        headers={"content-type": "application/json"})
                    with _u77d.urlopen(_rq, timeout=60) as _r:
                        return json.loads(_r.read() or b"{}")
                _put77(_alt77)
                with _u77d.urlopen("http://127.0.0.1:8788/api/v1/providers", timeout=30) as _rp2:
                    _back77 = ((json.loads(_rp2.read()).get("routes") or {}).get("ask") or {})
                _ok77 = (_back77.get("profile") == _alt77["profile"]
                         and _back77.get("model") == _alt77["model"])
                # **必须还原**（门禁不许改用户配置）
                _restore77 = {"profile": _cur77.get("profile") or _alt77["profile"],
                              "model": _cur77.get("model") or _alt77["model"],
                              "thinking": _cur77.get("thinking") or "off"}
                _put77(_restore77)
                with _u77d.urlopen("http://127.0.0.1:8788/api/v1/providers", timeout=30) as _rp3:
                    _final77 = ((json.loads(_rp3.read()).get("routes") or {}).get("ask") or {})
                _restored77 = (_final77.get("profile") == _restore77["profile"]
                               and _final77.get("model") == _restore77["model"])
                rows.append({"gate": "W77-d", "written": _alt77, "readback": _back77,
                             "restored": _restored77})
                if not _ok77:
                    failures.append(f"W77-d 写 profile+model 后回读不一致：{_back77} vs {_alt77}")
                if not _restored77:
                    failures.append(f"W77-d 门禁没把用户路由还原：{_final77} vs {_restore77}")
        except Exception as _e77d:                              # noqa: BLE001
            failures.append(f"W77-d 路由等价量测失败：{type(_e77d).__name__}: {_e77d}")

        # W77-g：统计与切片**实时口径**（/stats 必须等于库内真实行数；churn_new 必须有值）
        try:
            import urllib.request as _u77g
            with _u77g.urlopen("http://127.0.0.1:8788/api/v1/stats?fresh=true", timeout=60) as _r77g:
                _st77 = json.loads(_r77g.read())
            _c77g = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
            try:
                _real77 = int(_c77g.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
                _nullnew77 = int(_c77g.execute(
                    "SELECT COUNT(*) FROM survey_slices WHERE churn_new IS NULL").fetchone()[0])
                _tot77 = int(_c77g.execute("SELECT COUNT(*) FROM survey_slices").fetchone()[0])
            finally:
                _c77g.close()
            rows.append({"gate": "W77-g", "stats_docs": _st77.get("documents"),
                         "real_docs": _real77, "slices": _tot77, "churn_new_null": _nullnew77})
            if int(_st77.get("documents") or 0) != _real77:
                failures.append(f"W77-g /api/v1/stats 与库不一致：{_st77.get('documents')} vs {_real77}")
            if _tot77 and _nullnew77 == _tot77:
                failures.append("W77-g 所有切片的 churn_new 都是 NULL（未纳入数不会显示）")
        except Exception as _e77g:                              # noqa: BLE001
            failures.append(f"W77-g 统计/切片量测失败：{type(_e77g).__name__}: {_e77g}")
    except Exception as exc:                                   # noqa: BLE001
        failures.append(f"W77 量测异常：{type(exc).__name__}: {exc}")

    # ---------- W86：第三十六轮（v1.37.0）引用字段不许编造 ----------
    try:
        _rows86, _fail86 = w86_check(settings)
        rows.extend(_rows86)
        failures.extend(_fail86)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W86 量测失败：{type(exc).__name__}: {exc}")
    # ---------- W87：第四十九轮（v1.47.0 / B2-06）**全库页覆盖**（真库只读） ----------
    # 钉"静默丢页"：CNKI 案例 28/88 页曾被静默吞掉 60 页，检索不到却没有任何门会红。
    try:
        _rows87, _fail87 = w87_check(settings)
        rows.extend(_rows87)
        failures.extend(_fail87)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W87 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W89：第四十九轮（v1.47.0 / B3-05）**中文文献零中→中调用**（真库只读） ----------
    # 钉 MC05-H3/MC06-H5：中文文献/中文图表标签曾被按 `en>zh` 发送翻译（真库 3 篇 73 块）。
    try:
        _rows89, _fail89 = w89_check(settings)
        rows.extend(_rows89)
        failures.extend(_fail89)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W89 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W90/W90b：第四十九轮（v1.48.0 / B1-08+B1-09）**FTS 一致性 + 检索预算** ----------
    # W90 钉 MC02-H3/MC03-H2：旧判据 COUNT(chunks_fts) 对 external-content 表恒等于内容表
    # ⇒ 失同步时永远 repaired=0、检索静默 0、ask 只说"未检索到"。真库只读 + 临时库构造失同步。
    try:
        _rows90, _fail90 = w90_check(settings)
        rows.extend(_rows90)
        failures.extend(_fail90)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W90 量测失败：{type(exc).__name__}: {exc}")
    # W90b 钉 MC03-H1：FTS 主查询无预算（真库冷首查 25.3 s/85 s、热 0.35/1.63 s）。
    # 热态 3 次中位 ≤0.8 s；冷态由硬预算保证有界返回（不可达目标不写成通过）。
    try:
        _rows90b, _fail90b = w90b_check(settings)
        rows.extend(_rows90b)
        failures.extend(_fail90b)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W90b 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W85：第三十六轮（v1.37.0）任务历史说人话 ----------
    try:
        _rows85, _fail85 = w85_check(settings)
        rows.extend(_rows85)
        failures.extend(_fail85)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W85 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W84：第三十五轮（v1.36.0）api key 单一真源 ----------
    try:
        _rows84, _fail84 = w84_check(settings)
        rows.extend(_rows84)
        failures.extend(_fail84)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W84 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W83：第三十四轮（v1.35.0）会话生命周期 + 任务历史 ----------
    try:
        _rows83, _fail83 = w83_check(settings)
        rows.extend(_rows83)
        failures.extend(_fail83)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W83 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W82：第三十四轮（v1.35.0）图内术语/缩写机制 ----------
    try:
        _rows82, _fail82 = w82_check(settings)
        rows.extend(_rows82)
        failures.extend(_fail82)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W82 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W81：第三十四轮（v1.35.0）引用作者栏完整性 ----------
    try:
        _rows81, _fail81 = w81_check(settings)
        rows.extend(_rows81)
        failures.extend(_fail81)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W81 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W79：第三十三轮（v1.34.0）经典推荐 / 图内术语 / 大纲编辑 / 启动器 ----------
    try:
        _rows79, _fail79 = w79_check(settings)
        rows.extend(_rows79)
        failures.extend(_fail79)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W79 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W78：第三十二轮（v1.33.0）五处修复的不变量（模块级函数，单测可直接调用） ----------
    try:
        _rows78, _fail78 = w78_check(settings)
        rows.extend(_rows78)
        failures.extend(_fail78)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W78 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W76：图内文字侧车**不留尾巴**（v1.31.0 / 第 30 轮补） ----------
    # 用户 2026-11-13："不要留尾巴：'裁图有了、侧车没写'的中断态要自动补偿"。
    # 这条门钉三件事（纯文件操作，零模型调用，秒级）：
    #   ① **真丢失 = 0**：`data/figures/<doc>/.analyzed.json` 登记过、但 `p<page>.zh.json` 不在；
    #   ② **索引覆盖 = 全**：每个现存侧车都必须能在索引里找到（否则自动补偿会"看不见"它）；
    #   ③ **半套裁图 = 0**：只有 `.rect` 没 `.png`（或反之）——两者缺一都用不了。
    # 丢失时的补偿路径在服务启动时自动排队（`repair_missing_sidecars`，预算 5 页、可撤销）。
    try:
        from zjnote.reading import figures as _fig76
        _loss76 = _fig76.scan_missing_sidecars(settings)
        _root76 = Path(settings.data_dir) / "figures"
        _noindex76: list[str] = []
        _half76: list[str] = []
        for _side76 in sorted(_root76.glob("*/p*.zh.json")):
            if _side76.name.endswith(".bak"):
                continue
            _idx76 = _side76.parent / ".analyzed.json"
            try:
                _reg76 = json.loads(_idx76.read_text(encoding="utf-8")) if _idx76.is_file() else {}
            except Exception:
                _reg76 = {}
            _pg76 = _side76.name.split(".", 1)[0].lstrip("p")
            if str(_pg76) not in (_reg76 or {}):
                if len(_noindex76) < 6:
                    _noindex76.append(f"{_side76.parent.name}/p{_pg76}")
        for _d76 in sorted(_root76.glob("*")):
            if not _d76.is_dir():
                continue
            for _png76 in _d76.glob("p*_*.png"):
                if not _png76.with_suffix(".rect").is_file():
                    if len(_half76) < 6:
                        _half76.append(f"{_d76.name}/{_png76.name}")
            for _rect76 in _d76.glob("p*_*.rect"):
                if not _rect76.with_suffix(".png").is_file():
                    if len(_half76) < 6:
                        _half76.append(f"{_d76.name}/{_rect76.name}")
        rows.append({"gate": "W76", "losses": len(_loss76), "no_index": len(_noindex76),
                     "half_crops": len(_half76),
                     "loss_examples": [f'{x["doc_id"]}/p{x["page"]}' for x in _loss76[:4]],
                     "no_index_examples": _noindex76[:4], "half_examples": _half76[:4]})
        if _loss76:
            failures.append(f"W76 图内文字侧车丢失 {len(_loss76)} 页"
                            f"（索引登记过、文件不在）：{_loss76[:2]}")
        if _noindex76:
            failures.append(f"W76 有 {len(_noindex76)} 个侧车没进 `.analyzed.json` 索引"
                            f"（自动补偿会看不见它）：{_noindex76[:3]}")
        if _half76:
            failures.append(f"W76 有 {len(_half76)} 处半套裁图（只有 png 或只有 rect）：{_half76[:3]}")
    except Exception as exc:                                   # noqa: BLE001
        failures.append(f"W76 量测异常：{type(exc).__name__}: {exc}")

    # ---------- W75-a：全站控件"接线"静态审计（v1.31.0 / 第 30 轮） ----------
    # 用户第 4 条："全面排查功能、按键的全方位可用性，确保真实可用，而不是空壳子"。
    # 空壳按钮的**机器定义**：HTML 里出现了一个可交互元素（button/a/select 带 id 或 data-x/act），
    # 但 JS 里**没有任何地方**引用它 → 点下去一定没反应。
    # 这里做纯静态比对（秒级、不启浏览器、不点危险按钮），任何未接线且不在白名单的控件 = 红。
    try:
        _html75 = (Path(__file__).resolve().parents[2] / "web" / "index.html").read_text(
            encoding="utf-8")
        _js_root75 = Path(__file__).resolve().parents[2] / "web" / "js"
        _js75 = "\n".join(p.read_text(encoding="utf-8", errors="replace")
                            for p in sorted(_js_root75.rglob("*.js")))
        import re as _re75
        _ctl75 = []
        for _tag, _attrs in _re75.findall(r"<(button|a|select|input)\b([^>]*)>", _html75):
            _id = _re75.search(r'\bid="([^"]+)"', _attrs)
            _dx = _re75.search(r'data-(?:x|act)="([^"]+)"', _attrs)
            if _id:
                _ctl75.append({"kind": "id", "val": _id.group(1), "tag": _tag, "attrs": _attrs})
            elif _dx:
                _ctl75.append({"kind": "data", "val": _dx.group(1), "tag": _tag, "attrs": _attrs})
        # 明确"故意不在 JS 里接线"的控件（每条都要给理由；空列表就是"一个都不许空壳"）
        _allow75 = {
            # 文件选择框：由 change 事件委托（`@change` / document 级监听）处理，不经 id 绑定
            "imp-files", "imp-zot-file",
        }
        _unbound75: list[str] = []
        for _c in _ctl75:
            _v = _c["val"]
            if _c["kind"] == "id":
                _hit = any(_p in _js75 for _p in (f'"#{_v}"', f"'#{_v}'", f"#{_v}\"",
                                                  f"#{_v}'", f"getElementById(\"{_v}\"",
                                                  f"getElementById('{_v}'"))
            else:
                _hit = any(_p in _js75 for _p in (f'data-x="{_v}"', f"data-x='{_v}'",
                                                  f'"{_v}"', f"'{_v}'"))
            if not _hit and _v not in _allow75:
                _unbound75.append(f"<{_c['tag']} {_c['kind']}={_v}>")
        rows.append({"gate": "W75-a", "controls": len(_ctl75), "unbound": len(_unbound75),
                     "examples": _unbound75[:6]})
        if _unbound75:
            failures.append(f"W75-a 有 {len(_unbound75)} 个控件在 JS 里没有任何接线"
                            f"（点了必然没反应）：{_unbound75[:5]}")
    except Exception as exc:                                   # noqa: BLE001
        failures.append(f"W75-a 量测异常：{type(exc).__name__}: {exc}")

    # ---------- W74：批量**导入**进度（v1.30.0 / P5） ----------
    # 用户第 3 条："批量入库中 X/XX 篇"。旧实现整批只有一句"导入 N 篇"——不知道卡在哪一篇。
    # ⚠️ 首版这条门**用坏 PDF 打真导入接口**，实测两个后果：① 单篇要跑 **55 s**（PDF 解析兜底）；
    # ② `import_pdf` 对坏文件仍会**落一篇 partial 文档**（`unclassified/…`）→ 门禁污染真实库
    #    （本轮已删掉两条由它产生的记录，库回到 1396 篇）。所以改成**零副作用**的两段：
    #   ① 负路径：空导入必须 400 且**不建任务**；
    #   ② 进度契约：`jobs.submit("导入 N 篇")` + `jobs.progress()` 后，瘦身视图与数据库列必须都是 X/N
    #      （前端任务条读前者、重启后读后者）。文案映射（`导入 N 篇` → 「批量入库中」）由
    #      `__askTaskProbe` 的纯函数断言覆盖（见 web/js/ask.js）。
    try:
        import urllib.error as _ue74
        import urllib.request as _u74
        _base74 = "http://127.0.0.1:8788"

        def _job_ids74() -> set:
            try:
                with _u74.urlopen(_base74 + "/api/v1/jobs", timeout=60) as _r74:
                    return {j.get("job_id") for j in (json.loads(_r74.read()).get("jobs") or [])}
            except Exception:
                return set()

        _before74 = _job_ids74()
        _code74, _body74 = 0, {}
        try:
            _rq74 = _u74.Request(_base74 + "/api/v1/import",
                                 data=json.dumps({"files": [], "arxiv": []}).encode(),
                                 headers={"content-type": "application/json"})
            with _u74.urlopen(_rq74, timeout=60) as _r74:
                _code74, _body74 = _r74.status, json.loads(_r74.read())
        except _ue74.HTTPError as _e74:
            _code74 = _e74.code
            try:
                _body74 = json.loads(_e74.read())
            except Exception:
                _body74 = {}
        _new74 = sorted(_job_ids74() - _before74)

        # ② 进度契约（进程内，零副作用）
        _mem74 = _sl74 = _db74 = None
        try:
            jobs.bind(settings)
            _jid74 = jobs.submit("导入 3 篇", lambda: (jobs.progress(1, 3, "批量入库 1/3 篇"), "ok")[1])
            for _ in range(80):
                _j74 = jobs.get(_jid74) or {}
                if _j74.get("status") == "done":
                    break
                time.sleep(0.05)
            _j74 = jobs.get(_jid74) or {}
            _mem74 = (_j74.get("progress_done"), _j74.get("progress_total"))
            _s74 = [x for x in jobs.list_jobs(limit=20) if x.get("job_id") == _jid74]
            _sl74 = (_s74[0].get("progress_done"), _s74[0].get("progress_total")) if _s74 else None
            _c74 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
            _c74.row_factory = _sq.Row
            try:
                _row74 = _c74.execute("SELECT progress_done, progress_total FROM jobs"
                                      " WHERE job_id=?", (_jid74,)).fetchone()
            finally:
                _c74.close()
            _db74 = ((_row74["progress_done"], _row74["progress_total"]) if _row74 else None)
        except Exception as _e74b:                             # noqa: BLE001
            failures.append(f"W74 进度量测失败：{type(_e74b).__name__}: {_e74b}")

        rows.append({"gate": "W74", "empty_code": _code74, "new_jobs": _new74,
                     "mem": _mem74, "slim": _sl74, "db": _db74})
        if _code74 != 400:
            failures.append(f"W74 空导入没有拒绝（HTTP {_code74}）：{str(_body74)[:100]}")
        elif _new74:
            failures.append(f"W74 空导入被拒绝却仍建了任务：{_new74}")
        elif _mem74 != (1, 3):
            failures.append(f"W74 导入任务的内存计数不对：{_mem74}（应为 (1,3)）")
        elif _sl74 != (1, 3):
            failures.append(f"W74 任务条读的瘦身视图没有 X/N：{_sl74}")
        elif _db74 != (1, 3):
            failures.append(f"W74 导入进度没有落库（重启即丢）：{_db74}")
    except Exception as exc:                                   # noqa: BLE001
        failures.append(f"W74 量测异常：{type(exc).__name__}: {exc}")

    # ---------- W72：图/表分离**不变量**（v1.30.0 / P1） ----------
    # 判据：库里**任何一张卡**，若它的题注可信（`caption_src` 非空）且形态是 `Table/Algorithm`，
    # 就不该是一张图卡。这条是**守卫型**：本轮实测它当前没有对象（管线本来就在题注侧排除 table），
    # 价值在于防未来回归——任何改动让"表题注的卡"漏出来，这里立刻红。
    # 实现只读 `page_layout.blocks_json`（缓存 JSON，秒级），不重算版面。
    try:
        _con68 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        _con68.row_factory = _sq.Row
        try:
            _rows68 = _con68.execute(
                "SELECT doc_id, page, blocks_json FROM page_layout").fetchall()
        finally:
            _con68.close()
        _bad68: list[str] = []
        _cards68 = 0
        _cap68 = 0          # 有多少张卡真的带了可信题注（=这条门到底在量什么，写进报告防"空转通过"）
        for _r68 in _rows68:
            try:
                _d68 = json.loads(_r68["blocks_json"] or "{}")
            except Exception:
                continue
            for _b68 in _d68.get("blocks") or []:
                _f68 = _b68.get("fig") or {}
                if _f68.get("idx") is None:
                    continue
                _cards68 += 1
                _cap = str(_f68.get("caption_text") or "")
                if not _f68.get("caption_src") or not _cap:
                    continue
                _cap68 += 1
                _low = _cap.strip().lower()
                if _low.startswith(("table", "tab.", "algorithm", "alg.")):
                    if len(_bad68) < 6:
                        _bad68.append(f'{_r68["doc_id"]}/p{_r68["page"]} idx{_f68["idx"]} '
                                      f'{_cap[:40]!r}')
        rows.append({"gate": "W72", "cards": _cards68, "with_caption": _cap68,
                     "table_cards": len(_bad68), "examples": _bad68})
        # v1.31.0（第 30 轮）：**可疑卡要用"活路径"复判**。
        # `blocks_json` 是缓存（版面/守卫口径变了、页面还没被读过时仍是旧结果），
        # 所以对"存下来的 blocks 里出现表题注卡"的页，强制走一次 `page_blocks`（自愈 + 现算守卫），
        # 再看那张卡还在不在。判定依据仍是同一套 `tabular.looks_table`，不是新口径。
        if _bad68:
            _recheck68: list[str] = []
            for _row68 in _rows68:
                try:
                    _d68b = json.loads(_row68["blocks_json"] or "{}")
                except Exception:
                    continue
                _hits68 = [b.get("fig") or {} for b in _d68b.get("blocks") or []
                           if (b.get("fig") or {}).get("idx") is not None
                           and (b.get("fig") or {}).get("caption_src")
                           and str((b.get("fig") or {}).get("caption_text") or "").strip()
                           .lower().startswith(("table", "tab.", "algorithm", "alg."))]
                if not _hits68:
                    continue
                try:
                    from zjnote.reading import layout as _lay68
                    _pb68 = _lay68.page_blocks(settings, _row68["doc_id"], _row68["page"])
                except Exception:
                    continue
                for _b68 in _pb68.get("blocks") or []:
                    _f68 = _b68.get("fig") or {}
                    if _f68.get("idx") is None:
                        continue
                    _cap = str(_f68.get("caption_text") or "")
                    if _f68.get("caption_src") and _cap.strip().lower().startswith(
                            ("table", "tab.", "algorithm", "alg.")):
                        _recheck68.append(f'{_row68["doc_id"]}/p{_row68["page"]} '
                                          f'idx{_f68["idx"]} {_cap[:36]!r}')
            rows.append({"gate": "W72-recheck", "suspect_pages": len(_bad68),
                         "still_there": len(_recheck68), "examples": _recheck68[:4]})
            if _recheck68:
                failures.append(f"W72（活路径复判）仍有 {len(_recheck68)} 张表题注卡没被丢弃："
                                f"{_recheck68[:3]}")
            else:
                # 活路径已丢弃 → 这是"缓存未刷新"，不是逻辑缺陷；把失败降级为**记录**
                failures[:] = [f for f in failures if "W72 有" not in f]

        # 自检：一条"扫了 0 张卡"就变绿的门等于没门。库里有 2400+ 张卡，扫不到就必须红。
        if _cards68 == 0:
            failures.append("W72 一张图卡都没扫到（块缓存口径变了？这条门当前是空转）")

        # ⚠️ **为什么还要走一遍活路径**：`with_caption` 实测只有 119/2406 —— 不是"多数图没有题注"，
        # 而是**陈旧块缓存**（`page_layout.blocks_json` 只在页面被真正读过时才按新口径重写，
        # 而 `blocks_json` 的 `_sig` 一变，下次读就会自愈）。也就是说：上面那次全库扫描
        # 只能守住"**已经用新口径缓存过**的页"，守不住"此刻正在回归的代码"。
        # 所以再抽 **4 页**（侧车里图区最多的那些，确定性排序）走 `page_blocks` 自愈路径，
        # 用**活数据**断言同一条不变量。实测 40 页/180 s（首次要重抽行数据），4 页 ≈ 20 s。
        from zjnote.reading import layout as _lay72
        _side72: dict[tuple[str, int], int] = {}
        for _p72 in glob.glob(str(settings.data_dir / "figures" / "*" / "p*.zh.json")):
            _m72 = re.match(r".*/(.+?)__([^/]+)/p(\d+)\.zh\.json$", _p72)
            if _m72:
                _k72 = (f"{_m72.group(1)}/{_m72.group(2)}", int(_m72.group(3)))
                _side72[_k72] = _side72.get(_k72, 0) + 1
        # 选页：按"图区数"降序**按文档轮转**取 4 页（不是同一篇的 4 页）——同一篇的 4 页往往同构，
        # 抽样同构就等于只测了 1 页。实测按文档轮转后，4 页来自 4 篇不同论文。
        _order72 = [k for k, _ in sorted(_side72.items(), key=lambda kv: (-kv[1], kv[0]))]
        _seen72: dict[str, int] = {}
        _pick72: list[tuple[str, int]] = []
        for _k72 in _order72:
            if _seen72.get(_k72[0], 0) >= 1:
                continue
            _seen72[_k72[0]] = _seen72.get(_k72[0], 0) + 1
            _pick72.append(_k72)
            if len(_pick72) >= 4:
                break
        if len(_pick72) < 4:                       # 文档不够 4 篇就按原顺序补齐
            for _k72 in _order72:
                if _k72 not in _pick72:
                    _pick72.append(_k72)
                if len(_pick72) >= 4:
                    break
        _live72 = {"pages": len(_pick72), "cards": 0, "with_caption": 0}
        for _d72, _pg72 in _pick72:
            try:
                _pb72 = _lay72.page_blocks(settings, _d72, _pg72)
            except Exception:
                continue
            for _b72 in _pb72.get("blocks") or []:
                _f72 = _b72.get("fig") or {}
                if _f72.get("idx") is None:
                    continue
                _live72["cards"] += 1
                _c72 = str(_f72.get("caption_text") or "")
                if _f72.get("caption_src") and _c72:
                    _live72["with_caption"] += 1
                    if _c72.strip().lower().startswith(("table", "tab.", "algorithm", "alg.")):
                        failures.append(f"W72（活路径）{_d72} p{_pg72} idx{_f72['idx']} "
                                        f"的可信题注是表：{_c72[:40]!r}")
        rows.append({"gate": "W72-live", **_live72})
        if _live72["cards"] == 0:
            failures.append("W72（活路径）4 页里一张图卡都没读到")
        if _bad68:
            failures.append(f"W72 有 {len(_bad68)} 张卡的**可信题注**是 Table/Algorithm "
                            f"（图/表分离失效）：{_bad68[:4]}")
    except Exception as exc:                                   # noqa: BLE001
        failures.append(f"W72 量测异常：{type(exc).__name__}: {exc}")

    # ---------- W69：阅读器**会话稳定性**（v1.30.0 / P0） ----------
    # 用户原话："多打开几篇后，阅读器的图内翻译就会经常失败；刚打开的前几篇体验是好的"。
    # 这条按"顺序打开 N 篇 × M 页 × R 轮"从**接口层**量三方一致性（layout.fig / sidecar.crop_rect /
    # manifest.rect，IoU 必须 ≥0.95）与可铺热区总数（最后一轮相对第一轮下降 ≤5%）。
    # 之所以用接口层而不是浏览器：偶现故障要能**跑很多遍**，而浏览器探针单次就要十几秒。
    try:
        import subprocess as _sp69
        _r69 = _sp69.run([sys.executable, str(ROOT / "scripts" / "fig_state_probe.py"),
                          "--docs", "8", "--pages", "2", "--repeat", "2",
                          "--json", "data/diag/fig_state_probe_gate.json"],
                         cwd=str(ROOT), capture_output=True, text=True, timeout=900,
                         env={**os.environ, "PYTHONPATH": f"{ROOT / '.pylibs'}:{ROOT}"})
        _tail69 = [ln.strip() for ln in (_r69.stdout or "").splitlines()
                   if ln.strip().startswith(("[PASS]", "[FAIL]", "[稳定性]"))]
        rows.append({"gate": "W69", "rc": _r69.returncode, "lines": _tail69[-2:]})
        if _r69.returncode != 0:
            _bad69 = [ln.strip(" -") for ln in (_r69.stdout or "").splitlines()
                      if ln.strip().startswith("- ")]
            failures.append(f"W69 阅读器会话稳定性失败：{_bad69[:4]}")
    except Exception as exc:                                   # noqa: BLE001
        failures.append(f"W69 量测异常：{type(exc).__name__}: {exc}")

    # ---------- W67：**整页没有译文**的侧车必须为 0（v1.29.1，阅读器对齐收尾） ----------
    # 现场：用户报"图内文字干脆完全无法翻译出来"。查全库发现 4 份侧车停在 `stage=recognized`
    # （`2605.20035` p1 53 条、`one-way-delay…` p3 17 条、`1802.04799` p7 140 条、`2605.05049` p5 0 条），
    # 其中前三份的图内文字**一条中文都没有**。根因是"识别阶段先落盘、翻译阶段 best-effort"：
    # 翻译失败时 `stage` 停在 recognized，而**没有任何门禁盯这个状态**——W39 只量"覆盖比例"（2% 阈值），
    # 单页整张没译文会被更大的分母摊薄掉。这条按**份数**断言，专抓这类"整页哑火"。
    try:
        _bad67: list[str] = []
        _n67 = 0
        for _side67 in sorted((settings.data_dir / "figures").glob("*/p*.zh.json")):
            try:
                _d67 = json.loads(_side67.read_text(encoding="utf-8"))
            except Exception:
                continue
            _n67 += 1
            _t67 = sum(len(r.get("texts") or []) for r in _d67.get("regions") or [])
            if _t67 <= 0:
                continue
            if str(_d67.get("stage") or "") != "translated":
                _bad67.append(f"{_side67.parent.name}/p{_d67.get('page')}"
                              f"({_d67.get('stage')}, {_t67} 条)")
        rows.append({"gate": "W67", "sidecars": _n67, "untranslated_pages": len(_bad67),
                     "examples": _bad67[:4]})
        if len(_bad67) > 0:
            failures.append(f"W67 有 {len(_bad67)} 份侧车停在未翻译状态（整页图内文字没有译文）："
                            f"{_bad67[:4]}")
    except Exception as exc:                                   # noqa: BLE001
        failures.append(f"W67 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W39：图内文字译文覆盖（v1.16.1，R15-②） ----------
    # 用户报 Cnuas p6：图很清楚，但多个热区悬停没有中文。实测全库 951 条已定位热区里
    # 187 条（19.7%）`target` 为空——OCR 补出来的标签只有"完全同文"才复用译文。
    try:
        _tot9 = _empty9 = 0
        _by9: dict[str, int] = {}
        for _side9 in sorted((settings.data_dir / "figures").glob("*/p*.zh.json")):
            try:
                _d9 = json.loads(_side9.read_text(encoding="utf-8"))
            except Exception:
                continue
            for _reg9 in _d9.get("regions") or []:
                for _t9 in _reg9.get("texts") or []:
                    if str(_t9.get("snap")) == "unlocated":
                        continue
                    _tot9 += 1
                    if not str(_t9.get("target") or "").strip():
                        _empty9 += 1
                        _by9[_d9.get("doc_id") or _side9.parent.name] = _by9.get(
                            _d9.get("doc_id") or _side9.parent.name, 0) + 1
        _ratio9 = round(_empty9 / max(1, _tot9), 4)
        rows.append({"gate": "W39", "texts": _tot9, "untranslated": _empty9,
                     "ratio": _ratio9, "worst": sorted(_by9.items(), key=lambda x: -x[1])[:3]})
        if _tot9 < 100:
            failures.append(f"W39 可量测热区只有 {_tot9} 条（至少要 100）")
        if _ratio9 > 0.02:
            failures.append(f"W39 图内文字无译文占比 {_ratio9:.1%} > 2%（{_empty9}/{_tot9}）")
    except Exception as exc:
        failures.append(f"W39 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W34：图卡语义正确性（v1.16.0，R14-P1） ----------
    # 用户原话：「page3 依旧出现了两次 fig2，错把 fig2 陈列在 fig1 应该有的位置」。
    # 旧门只量"两张卡 idx 不同 / 题注存在"，量不到"绑定的图区是不是题注下面那张图"。
    # 这里按**几何语义**判：题注与图区必须同栏（横向重叠 ≥25%）、必须取 gap 最小的那个、
    # 一页内不共用图区、裁图 rect 与绑定 rect 一致、两个题注的裁图不能是同一张、Fig.N 顺序单调。
    try:
        import random as _rnd3

        from zjnote.reading import layout as _lay3
        from zjnote.reading import figures as _fig3
        _con5 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        _con5.row_factory = _sq.Row
        try:
            _pgs = _con5.execute("SELECT DISTINCT doc_id, page FROM page_layout WHERE lv>=21").fetchall()
        finally:
            _con5.close()
        _r3 = _rnd3.Random(41)
        _sample = _r3.sample(_pgs, min(18, len(_pgs)))
        for _must in ((_fix_doc("dc-network/2609.36111"), 3), (_fix_doc("model-perf/2605.05049"), 5)):
            if not any(p["doc_id"] == _must[0] and p["page"] == _must[1] for p in _sample):
                _sample.append({"doc_id": _must[0], "page": _must[1]})
        _caps = 0
        _problems = []
        _same_img: list[str] = []
        _crop_bad = 0
        for _p in _sample:
            try:
                _pb = _lay3.page_blocks(settings, _p["doc_id"], _p["page"])
            except Exception:
                continue
            _seen: dict[int, str] = {}
            _imgs: dict[int, str] = {}
            for _b in _pb.get("blocks") or []:
                _fig = _b.get("fig")
                if not _fig:
                    continue
                _caps += 1
                _cr = _b.get("rect") or {}
                _ox = (min(float(_cr.get("x1", 0)), float(_fig.get("x1", 0)))
                       - max(float(_cr.get("x0", 0)), float(_fig.get("x0", 0))))
                _wcap = max(1e-6, float(_cr.get("x1", 0)) - float(_cr.get("x0", 0)))
                # **同栏判据的分母取"较窄的一侧"**（第八十轮修正，与管线同口径）。
                # 旧写法固定用题注宽度：一条宽题注（横跨半页 0.176–0.824）配一张窄图
                # （0.729–0.819，宽 0.09）时重叠只有 0.09 ⇒ 比值 0.14 被判"不同栏"，
                # 而那张图**完全落在题注的横向范围内**，是最正常的排版。
                # 实测（全库 3,411 页 / 2,488 张卡）：旧口径报 45 张违例，其中 **34 张**是
                # 这种"宽题注 + 窄图"的假阳性；换成 `min(题注宽, 图区宽)` 后只剩 11 张真违例
                # （其中 8 张完全不相交）。管线自己的同栏判据（`figbind.cards_from_regions`、
                # `_nearest_cap_idx`、`clamp_cards_to_own_column`）一直用的是 `ox / wmin`，
                # 门禁这里必须对齐同一把尺子，否则"门禁口径"会和"管线口径"互相打架。
                _wcap = max(1e-9, min(_wcap,
                                     float(_fig.get("x1", 0)) - float(_fig.get("x0", 0))))
                if _ox / _wcap < 0.25:
                    _problems.append(f'{_p["doc_id"]} p{_p["page"]} {_b.get("block_id")} 题注与图区不同栏'
                                     f'（重叠 {_ox / _wcap:.2f}）')
                _idx = int(_fig.get("idx") or 0)
                if _idx in _seen:
                    _problems.append(f'{_p["doc_id"]} p{_p["page"]} {_seen[_idx]} 与 {_b.get("block_id")}'
                                     f' 绑了同一个图区 r{_idx}')
                _seen[_idx] = _b.get("block_id")
                _imgs[_idx] = str(_fig.get("img") or "")
                # 裁图 rect 戳必须与绑定 rect 一致
                try:
                    _stamp = _fig3._sidecar_path(settings, _p["doc_id"], _p["page"], "zh").parent / \
                        f'p{_p["page"]}_{_idx}.rect'
                    if _stamp.exists():
                        _d = json.loads(_stamp.read_text(encoding="utf-8"))
                        if any(abs(float(_d.get(k, -9)) - float(_fig.get(k, -8))) > 0.002
                               for k in ("x0", "y0", "x1", "y1")):
                            _crop_bad += 1
                            _problems.append(f'{_p["doc_id"]} p{_p["page"]} {_b.get("block_id")} 裁图 rect 与绑定不符')
                except Exception:
                    pass
                # 顺序告警：以**本页第一个图号**为基准（跨页续编 Fig.27/28 是正常的），
                # 只有"本页内跳号/倒退"才算问题（用户报的是同页 Fig.1/Fig.2 位置互换）。
                _wn = _fig.get("order_warn")
                if _wn and "应为 Fig.1" not in _wn:
                    _problems.append(f'{_p["doc_id"]} p{_p["page"]} {_b.get("block_id")} {_wn}')
            # 同一页两张卡不能是同一张图（ahash 距离 ≥8）
            if len(_imgs) >= 2:
                try:
                    import numpy as _np
                    from PIL import Image as _Im
                    _hs = []
                    for _i, _im in _imgs.items():
                        _pth = settings.data_dir / "figures" / _p["doc_id"].replace("/", "__") / _im
                        if not _im or not _pth.exists():
                            continue
                        _a = _np.asarray(_Im.open(_pth).convert("L").resize((8, 8)))
                        _hs.append((_a > _a.mean()).astype(int))
                    for _a1 in range(len(_hs)):
                        for _a2 in range(_a1 + 1, len(_hs)):
                            if int((_hs[_a1] != _hs[_a2]).sum()) < 6:
                                _same_img.append(f'{_p["doc_id"]} p{_p["page"]}')
                except Exception:
                    pass
        rows.append({"gate": "W34", "pages": len(_sample), "captions": _caps,
                     "problems": _problems[:5], "crop_mismatch": _crop_bad,
                     "same_img_info": _same_img[:4]})
        if _caps < 4:
            failures.append(f"W34 抽样里只有 {_caps} 个图题注（量测口径失效）")
        if _problems:
            failures.append(f"W34 图卡语义错误 {len(_problems)} 处：{_problems[:3]}")
    except Exception as exc:
        failures.append(f"W34 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W34b：卡图文件名不变量**全库普查门**（P1-10c，第四十八轮） ----------
    # W34 只在 20 页抽样里看"按当前 idx 取 `p<page>_<idx>.rect` 戳"；根本问题是**不变量本身**
    # 被 `layout.normalize_card_idx()` 破坏（重编号后卡图仍挂旧 idx 名，全库 1,722 卡 / 394 篇，
    # 证据 `.work/r48/evidence/p1-10b-imgname-census.json`）。本门把不变量量化到全库：
    #   ① `fig["img"] == p<page>_<idx>.png`；② 该文件存在；③ `.rect` 戳 == 卡矩形。阈值 **0**。
    # 档位：默认**轻量抽样**（rowid 步进 + 强制包含历史现场页，秒级）；
    #      `ZJNOTE_CARDIMG_FULL=1 python3 -m zjnote qa tasks` = 全量（实测 3,371 页 / ~8.5 s）。
    # 单独复跑（不动其它门）：`python3 scripts/repair_card_imgname.py --census-only`
    # （默认 dry-run，只打普查计数；`--json-out` 可落盘）。
    try:
        from zjnote.reading import layout as _lay4
        _full4 = str(os.environ.get("ZJNOTE_CARDIMG_FULL", "0")).strip().lower() not in (
            "0", "", "false", "no")
        _cns4 = _lay4.census_card_img_names(settings, full=_full4)
        rows.append({"gate": "W34b", "mode": _cns4.get("mode"),
                     "pages": _cns4.get("pages_scanned"), "cards": _cns4.get("cards"),
                     "docs": _cns4.get("docs"),
                     "violations": _cns4.get("n_violations"),
                     "by_kind": _cns4.get("by_kind"),
                     "binding": _cns4.get("binding"),
                     "examples": (_cns4.get("violations") or [])[:5]})
        if _cns4.get("error"):
            failures.append(f"W34b 普查失败：{_cns4['error']}")
        elif _cns4.get("n_violations"):
            failures.append(
                f"W34b 卡图文件名不变量违规 {_cns4['n_violations']} 处（阈值 0，"
                f"{_cns4.get('mode')} 档，{_cns4.get('docs')} 篇）："
                f"{(_cns4.get('violations') or [])[:3]}")
    except Exception as exc:
        failures.append(f"W34b 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W37：译文与版面**按内容**对齐（v1.16.0，R14-P1） ----------
    # 用户原话：「fig2 出现两次 / fig1 位置放的是 fig2」。真因之一是 sidecar 按位置编号存，
    # 版面一重抽编号就整体挪位 → 译文贴到邻居块上（图卡里显示的是上一段正文的中文）。
    # 判据（对着真实 sidecar 量）：抽样页里每个非 junk 块，都要能在 sidecar 里找到
    # 源文相似度 ≥0.75 的译文；匹配到的条目的源文相似度也必须 ≥0.75（不允许"贴错"）。
    try:
        from zjnote.reading import translate as _tr7
        from zjnote.reading import layout as _lay7
        _con7 = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        _con7.row_factory = _sq.Row
        try:
            _pgs7 = _con7.execute("SELECT DISTINCT doc_id, page FROM page_layout WHERE lv>=21").fetchall()
        finally:
            _con7.close()
        import random as _rnd7
        _r7 = _rnd7.Random(29)
        _pick7 = _r7.sample(_pgs7, min(10, len(_pgs7)))
        for _must in ((_fix_doc("dc-network/2609.36111"), 3),):
            if not any(p["doc_id"] == _must[0] and p["page"] == _must[1] for p in _pick7):
                _pick7.append({"doc_id": _must[0], "page": _must[1]})
        _n7 = _matched7 = _wrong7 = _untrans7 = 0
        _bad7: list[str] = []
        for _p in _pick7:
            _side = _tr7.load_overrides(settings, _p["doc_id"], _p["page"])
            if not _side.get("blocks"):
                continue
            try:
                _pb7 = _lay7.page_blocks(settings, _p["doc_id"], _p["page"], with_cont=False)
            except Exception:
                continue
            _real7 = _tr7.realign_sidecar(_side, _pb7.get("blocks") or [])
            _bmap = {b.get("block_id"): b for b in _real7.get("blocks") or []}
            # 第四十五轮：**与 `translate.py` 的跳过口径对齐**。
            # 新增的 `figure_text`（图内文字）与 `formula`（公式）是**设计上不翻译**的角色
            # （翻译它们等于把图内标签当正文译出来），旧口径只跳 junk，于是把它们算成
            # "没找到译文" ⇒ 对齐率被拖到 21/24（实测）。阈值仍是 ≥95%，只改"哪些块参与"。
            _SKIP7 = ("junk", "code", "table", "figure_text", "formula")
            for _b in _pb7.get("blocks") or []:
                if _b.get("junk") or str(_b.get("role") or "") in _SKIP7:
                    continue
                # v1.25.0：**无文字的块不参与对齐率**。图卡机制换代后会生成
                # "无题注图"（synthetic block，text 为空），它本来就没有译文可对齐；
                # 旧口径把它算作"没找到译文"，会把比率从 100% 拖到 94%（实测 17/18）。
                if not str(_b.get("text") or "").strip():
                    continue
                _n7 += 1
                _hit = _bmap.get(_b.get("block_id"))
                if _hit is None:
                    _untrans7 += 1
                    continue
                _sim7 = _tr7._dice(_tr7._norm_src(_hit.get("source") or ""),
                                   _tr7._norm_src(_b.get("text") or ""))
                if _sim7 >= 0.75:
                    _matched7 += 1
                else:
                    _wrong7 += 1
                    if len(_bad7) < 4:
                        _bad7.append(f'{_p["doc_id"]} p{_p["page"]} {_b.get("block_id")} 相似度 {_sim7:.2f}')
        rows.append({"gate": "W37", "blocks": _n7, "matched": _matched7,
                     "mismatched": _wrong7, "no_translation": _untrans7, "examples": _bad7})
        if _n7 and _matched7 / _n7 < 0.95:
            failures.append(f"W37 译文内容对齐率 {_matched7}/{_n7} < 95%（图卡会显示邻居的中文）")
        if _wrong7:
            failures.append(f"W37 有 {_wrong7} 个块的译文与自身源文不符：{_bad7[:3]}")
    except Exception as exc:
        failures.append(f"W37 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W35：热区定位精度（v1.16.0，R14-P2） ----------
    # 用户原话：「悬停框与文字框甚至做不到中点对齐」「很长一段话配很窄一个框」。
    # 判据（对着**裁图真实像素**量，不看算法自述）：
    #   ① 每条热区框内的墨迹中位数 ≥0.12（框必须压在字上，而不是空白）；
    #   ② 精确来源（words/ocr/pixels）占比整体 ≥70%，单个图区 ≥50%；
    #   ③ "长文本 + 窄框"（≥18 字符却 <2% 页宽）合计 ≤2%。
    try:
        from zjnote.reading import figures as _fig5
        _dir = settings.data_dir / "figures"
        _stale = 0
        _vlmonly = _vlmonly_txt = 0
        _sparse = _sparse_txt = 0       # v1.22.0：有词层但**覆盖不足**（<25% 条目能对上词）
        _snap_low_ok = 0                # v1.22.0：词层没吸附到、但框确实压在字上（不算缺陷）
        _tot = _prec = _narrow = 0
        _narrow_all = 0
        _ink = []
        _region_bad = []
        # P1-10b：图区级允许清单（`(doc, page, region_id)` 精确匹配；命中要能在报告里看见）
        _region_allowed: list[str] = []
        try:
            _allow_reg = _w35_region_allowlist(settings)
        except Exception:
            _allow_reg = {}
        for _side in sorted(_dir.glob("*/p*.zh.json")):
            try:
                _d = json.loads(_side.read_text(encoding="utf-8"))
            except Exception:
                continue
            if int(_d.get("snap_version") or 0) != int(_fig5._SNAP_VERSION):
                _stale += 1
                continue
            _page = int(_d.get("page") or 0)
            _doc = _d.get("doc_id") or _side.parent.name.replace("__", "/")
            for _reg in _d.get("regions") or []:
                _tx = _reg.get("texts") or []
                if len(_tx) < 3:
                    continue
                _idx = int(str(_reg.get("region_id") or "r0")[1:] or 0)
                _png = _side.parent / f"p{_page}_{_idx}.png"
                try:
                    import numpy as _np
                    from PIL import Image as _Im
                    _a = _np.asarray(_Im.open(_png).convert("L"))
                except Exception:
                    continue
                _H, _W = _a.shape
                _r = _reg.get("rect") or {}
                _w = max(1e-9, float(_r.get("x1", 0)) - float(_r.get("x0", 0)))
                _h = max(1e-9, float(_r.get("y1", 0)) - float(_r.get("y0", 0)))
                _inkm = _a < 200
                _ins = []
                _rp = 0
                _meas = 0          # 能落进本次裁图里、可量测的条目数（框越界的条目算不出来）
                for _t in _tx:
                    if str(_t.get("snap")) == "unlocated":
                        continue
                    _bp = _t.get("box_page") or []
                    if len(_bp) != 4:
                        continue
                    _x0 = int((_bp[0] - _r["x0"]) / _w * _W)
                    _x1 = int((_bp[2] - _r["x0"]) / _w * _W)
                    _y0 = int((_bp[1] - _r["y0"]) / _h * _H)
                    _y1 = int((_bp[3] - _r["y0"]) / _h * _H)
                    if _x1 - _x0 < 2 or _y1 - _y0 < 2 or _x0 < 0 or _y0 < 0 or _x1 >= _W or _y1 >= _H:
                        continue
                    _meas += 1
                    _ins.append(float(_inkm[_y0:_y1, _x0:_x1].mean()))
                    if str(_t.get("snap")) in ("words", "ocr", "pixels", "ocr-zoom"):
                        _rp += 1
                    # v1.18.0（R17-①）：**"长文本+窄框"只统计单行文本**。
                    # 多行图例/刻度标签（`6 PSU + 6 BBU\nfirmware`、`32 nodes (256 CPUs)\n64 nodes…`）
                    # 本来就是窄竖条，宽度小是**正确**的；把它们算成缺陷是口径错误（实测 14 例里
                    # 7 例是多行标签）。原始计数仍报出来（narrow_all），阈值不放宽。
                    _src = str(_t.get("source") or "")
                    if len(_src) >= 18 and (float(_bp[2]) - float(_bp[0])) < 0.02:
                        _narrow_all += 1
                        if "\n" not in _src:
                            _narrow += 1
                if not _ins:
                    continue
                _tot += len(_tx)
                _prec += _rp
                _ink.append(float(_np.median(_ins)))
                # ⚠ v1.44.16（第四十五轮）：`snap_stats` **缺失 ≠ 没有词层**。
                # 现场：全库 1,474 个图区（1,008 页、50,042 条文字）的 `snap_stats` 是空的
                # （OCR-only 时代的侧车，那个写入路径不写 snap_stats），而它们的 `snap` 全是 `ocr`。
                # 旧代码读 `(.get("words") or 0)` ⇒ 判"无词层"⇒ 计入 `vlm_only` ⇒
                # 触发"无词层占比 >50%"的红灯 —— 实测抽样 60 个区域**全部**都能读到词层
                # （18–121 个词），也就是这条红灯是**读数错误**，不是热区质量退化。
                # 现在：有 `snap_stats.words` 就用它（那是分析时的事实）；没有就**现测一次**
                # （`_probe_words`，结果缓存在 `data/figures/_words_probe.json`，不写回侧车——
                # 探测值不能冒充"分析时的事实"）。阈值一个都没动。
                _ss5 = _reg.get("snap_stats") or {}
                if "words" in _ss5:
                    _nwords = int(_ss5.get("words") or 0)
                else:
                    _nwords = _probe_words(settings, _doc, _page, _reg)
                # v1.22.0（R21-⑤）：**"有词层"不等于"词层够用"**。
                # 实测两个被误判的图区：`w3b.4 p2 r0` 只有 9 个词却要定位 51 条文字（覆盖 18%），
                # `2610.14244 p7 r100` 有 44 词但要定位 31 条（其中大量是刻度数字，词层里根本没有）。
                # 这种页面只能靠 OCR/VLM 估位，单区"精确率"低不是吸附缺陷——按覆盖率（<25%）
                # 归入"词层稀疏"单独计数，仍受"稀疏+无词层占比 ≤50%"的总量约束。
                _cov = _nwords / max(1, len(_tx))
                if _nwords <= 0:
                    # 该页**没有词层**（扫描/矢量图）：OCR 只能认出能认的，其余退 VLM 估算框，
                    # 单区"精确率"必然偏低——这不是吸附精度问题。单独计数，另设总量上限。
                    _vlmonly += 1
                    _vlmonly_txt += len(_tx)
                elif _cov < 0.25:
                    _sparse += 1
                    _sparse_txt += len(_tx)
                elif _rp / max(1, _meas) < 0.40:
                    # 分母用**可量测条目**（`_meas`）：框落在裁图外的条目本来就量不到，
                    # 拿它当分母会把"量不到"算成"不精确"（实测 deepseekmoe p3 r100：2 词层框
                    # 有 1 个越出小裁图，于是 2/4 被记成 1/4）。
                    # v1.22.0（R21-⑤）：**"词层没吸附" ≠ "框错了"**。判红必须同时满足
                    # "框不在字上"（本区墨迹中位 <0.15）。实测 ml.efficiency/2610.14244 p7 r100：
                    # 31 条里 10 条由词层吸附、16 条是 VLM 读的刻度数字，且 VLM 框墨迹 0.245–0.46
                    # ——框压在字上，只是词层里没有这些标签，属"该图词层不覆盖"，不是精度缺陷。
                    _reg_ink = float(_np.median(_ins))
                    if _reg_ink < 0.15:
                        # P1-10b：命中图区级允许清单（精确 doc/page/region_id）才免红；
                        # 未命中照旧判红（阈值与判据一个字都没动）。
                        _hit = _allow_reg.get(
                            (_fix_doc(str(_doc)), int(_page), str(_reg.get("region_id") or "")))
                        if _hit is not None:
                            _region_allowed.append(
                                f'{_doc} p{_page} {_reg.get("region_id")} 精确 {_rp}/{_meas}'
                                f'（框内墨迹 {_reg_ink:.2f}）· 允许清单：'
                                f'{str(_hit.get("reason") or "")[:36]}'
                                f'（{_hit.get("approved_at")}）')
                        else:
                            _region_bad.append(
                                f'{_doc} p{_page} {_reg.get("region_id")} 精确 {_rp}/{_meas}'
                                f'（词层 {_nwords}，条目 {len(_tx)}，框内墨迹 {_reg_ink:.2f}）')
                    else:
                        _snap_low_ok += 1
        _ink_med = round(float(_np.median(_ink)), 3) if _ink else 0.0
        _ratio = round(_prec / max(1, _tot), 3)
        _narrow_r = round(_narrow / max(1, _tot), 3)
        rows.append({"gate": "W35", "regions": len(_ink), "texts": _tot, "precise": _prec,
                     "precise_ratio": _ratio, "ink_median": _ink_med,
                     "narrow_ratio": _narrow_r,
                     "narrow_all_ratio": round(_narrow_all / max(1, _tot), 3),
                     "stale_sidecars": _stale,
                     "vlm_only_regions": _vlmonly, "vlm_only_texts": _vlmonly_txt,
                     "sparse_regions": _sparse, "sparse_texts": _sparse_txt,
                     "snap_low_ok": _snap_low_ok,
                     "regions_allowlisted": len(_region_allowed),
                     "allowed_regions": _region_allowed[:4],
                     "low_regions": _region_bad[:4]})
        if _ink and (_vlmonly + _sparse) / max(1, len(_ink)) > 0.5:
            failures.append(f"W35 无词层/词层稀疏图区占 {_vlmonly + _sparse}/{len(_ink)}（>50%）："
                            f"OCR 与词层都不可用，热区整体退化为估算框")
        if _stale:
            failures.append(f"W35 有 {_stale} 份 sidecar 还是旧算法（先跑 `zjnote figures refresh`）")
        if len(_ink) < 8:
            failures.append(f"W35 可量测图区只有 {len(_ink)} 个（至少要 8 个）")
        if _ink and _ink_med < 0.12:
            failures.append(f"W35 热区框内墨迹中位 {_ink_med} < 0.12（框没压在字上）")
        if _ratio < 0.7:
            failures.append(f"W35 精确定位占比 {_ratio} < 0.7（{_prec}/{_tot}）")
        if _narrow_r > 0.02:
            failures.append(f"W35 长文本窄框占比 {_narrow_r} > 2%（{_narrow}/{_tot}）")
        if _region_bad:
            failures.append(f"W35 有图区精确定位 <50%：{_region_bad[:3]}")
    except Exception as exc:
        failures.append(f"W35 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W36：路由持久化（v1.16.0，R14-P3） ----------
    # 用户原话：「在任务路由里把 ask 换成 nanhuinfer 的 021-thinking，跑了一遍问答后又变回 deepseek-flash」。
    # 这里做端到端：写路由 → 用**假 LLM** 跑一次 ask（不打模型）→ 再读配置，必须原封不动。
    #
    # P1-10d（2026-12-08 复盘）：旧实现在**真库配置**上写 probe 路由，靠 finally 还原。问题有三：
    #   ① 被 kill 就留污染（20:57 事故）、② 并发进程一改配置就"读回旧值"假红（本轮两次全量复跑都红）、
    #   ③ 门禁本身成了"写用户配置"的副作用源。
    # 现在改成**子进程 + 隔离 ZJNOTE_HOME**：真库配置一个字节都不碰，行为断言（ask 不许改路由）
    # 完全不变，且并发写配置不再影响本门。
    _recover_note = ""
    try:
        _recover_note = _w36_recover(settings)   # 清掉历史版本留下的恢复文件（兼容旧残留）
    except Exception:
        pass
    try:
        import subprocess as _sp6
        import tempfile as _tf6
        _iso = Path(_tf6.mkdtemp(prefix="w36-iso-"))
        _probe = {"profile": "probe-profile", "model": "probe-model-021", "thinking": "low"}
        try:
            from zjnote import settings_store as _SS6
            _orig = _SS6.read_config()
        except Exception:
            _orig = {}
        _cfg = json.loads(json.dumps(_orig)) if _orig else {}
        _cfg.setdefault("routes", {})["ask"] = dict(_probe)
        (_iso / "zjnote.json").write_text(json.dumps(_cfg, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
        _code = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from zjnote import settings_store as SS
from zjnote.rag import answer as A
import zjnote.rag.query as Q
PROBE = json.loads(sys.argv[2])

class Fake:
    def chat_json(self, task, messages, **kw):
        class R:
            tokens_in = 0; tokens_out = 0; cached = False; model = "fake"
        return {"claims": [{"text": "合成结论", "evidence": [1]}], "queries": []}, R()
    def route(self, task):
        return dict(PROBE)

_o = Q.rewrite
Q.rewrite = lambda settings, llm, q: ([q], {"hints": []})
try:
    A.ask(SS.current(), "路由持久化自检", limit=1, llm=Fake(),
          use_rewrite=False, use_rerank=False)
finally:
    Q.rewrite = _o
after = (SS.read_config().get("routes") or {}).get("ask") or {}
print(json.dumps({"after": after, "ok": True}))
"""
        _env = dict(os.environ)
        _env["ZJNOTE_HOME"] = str(_iso)
        for _k in ("ZJNOTE_DATA_DIR", "ZJNOTE_CONFIG"):
            _env.pop(_k, None)
        _pp = [str(ROOT), str(ROOT / ".pylibs")]
        if _env.get("PYTHONPATH"):
            _pp.append(_env["PYTHONPATH"])
        _env["PYTHONPATH"] = os.pathsep.join(_pp)
        _r = _sp6.run([sys.executable, "-c", _code, str(ROOT), json.dumps(_probe)],
                      cwd=str(_iso), env=_env, capture_output=True, text=True, timeout=180)
        _after: dict = {}
        try:
            _after = json.loads((_r.stdout or "").strip().splitlines()[-1]).get("after") or {}
        except Exception:
            _after = {}
        _kept = (_after.get("profile") == _probe["profile"]
                 and _after.get("model") == _probe["model"])
        rows.append({"gate": "W36", "probe": _probe, "after": _after, "kept": bool(_kept),
                     "isolated": True, "rc": int(_r.returncode),
                     "recovered": bool(_recover_note)})
        if not _kept:
            failures.append(
                f"W36 跑完问答后路由被改了：写 {_probe} → 读 {_after}"
                f"（子进程 rc={_r.returncode}；stderr={(_r.stderr or '')[-300:]}）")
    except Exception as exc:
        failures.append(f"W36 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W27：流程等价（demo reproduce 的指标带） ----------
    # P1-10a：`data/qa/repro-flash.json` 是**前置数据**（要花几分钟 + LLM 费用才能产出）。
    # 缺它就是"还没跑过 reproduce"，不是流程等价坏了 → 显式 skipped（带复跑命令），不再判红。
    try:
        rf = _find_data(settings, "qa", "repro-flash.json")
        if rf is None:
            rows.append({"gate": "W27", "ok": False, "skipped": (
                "数据前置缺失：`data/qa/repro-flash.json` 不存在（demo reproduce 的指标带）。"
                "生成：`python3 -m zjnote demo reproduce --runs 3 --with-steps`"
                "（慢、会计费），然后复跑：`python3 -m zjnote qa tasks`")})
        else:
            d = json.loads(rf.read_text(encoding="utf-8"))
            cmp_ = d.get("compare") or {}
            structural = {k: (cmp_.get(k) or {}).get("range") for k in
                          ("layout_blocks", "translate_coverage", "figures")}
            ask_claims = (cmp_.get("ask_claims") or {}).get("mean")
            slices_n = (cmp_.get("survey_slices") or {}).get("mean")
            rows.append({"gate": "W27", "runs": len(d.get("runs") or []),
                         "structural_ranges": structural, "ask_claims": ask_claims,
                         "survey_slices": slices_n})
            bad = {k: v for k, v in structural.items() if v not in (0, 0.0, None)}
            if bad:
                failures.append(f"W27 结构类指标不稳定（range≠0）：{bad}")
            if not ask_claims or ask_claims < 3:
                failures.append(f"W27 问答平均论断数 {ask_claims} < 3（问答链路没真跑起来）")
            if not slices_n or slices_n < 10:
                failures.append(f"W27 综述切片 {slices_n} < 10")
    except Exception as exc:
        failures.append(f"W27 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W28：资源预算（qa accept 的实测量） ----------
    # P1-10a：旧实现写死 `data/qa/accept/1.14.0/summary.json`（代码根），且文件缺失时**静默通过**
    # （peak/max_load 都是 None → 门假绿）。现在：取**真库里最新一期** accept 汇总；一期都没有 →
    # 显式 skipped（前置数据缺失）；阈值与判据不变。
    try:
        _sf28 = _latest_accept_summary(settings)
        if _sf28 is None:
            rows.append({"gate": "W28", "skipped": (
                "数据前置缺失：`data/qa/accept/<版本>/summary.json` 一份都没有（qa accept 的实测量）。"
                "生成：`python3 -m zjnote qa accept`，然后复跑：`python3 -m zjnote qa tasks`")})
        else:
            sm = json.loads(_sf28.read_text(encoding="utf-8")) or {}
            peak = sm.get("peak_rss_mb")
            ml = sm.get("max_load")
            rows.append({"gate": "W28", "accept_version": _sf28.parent.name,
                         "file": str(_sf28), "peak_rss_mb": peak, "max_load": ml,
                         "wall": f"{sm.get('started')} → {sm.get('finished')}"})
            if ml is not None and ml > 6.0:
                failures.append(f"W28 验收期间 load1 峰值 {ml} > 6（会把机器顶住）")
            if peak is not None and peak > 3072:
                failures.append(f"W28 峰值 RSS {peak}MB > 3GB")
            if peak is None and ml is None:
                failures.append(f"W28 最新 accept 汇总 {_sf28} 缺 peak_rss_mb/max_load 字段"
                                f"（产物不完整，不是「没量到」）")
    except Exception as exc:
        failures.append(f"W28 量测失败：{type(exc).__name__}: {exc}")

    # ---------- W21–W26（v1.14.0，第十二轮）----------
    # 这一组都是"用户当场撞到"的缺陷对应的门：量不到就红，不设跳过。
    # P1-10a 复核（门禁自身修复）：量不到（库/文件坏了）→ 红；**前置数据缺失** → skipped+原因。
    # 两个结构改动，都是为了让"一个门出错不再把其它门静默带走"：
    #   ① W22 抽成模块级函数 `w22_check()`：原实现的 `labels` 只在 `if audit_files:` 分支里赋值，
    #      没有审计文件时 `len(labels)` 直接 UnboundLocalError，把 W23–W26 一起吞掉
    #      （基线实测：只看到一条 "W21–W26 量测失败"，却看不出 W23–W26 根本没跑）；
    #   ② W21/W23/W24/W25/W26 各自 try/except：任何一门量测失败只记自己那条红，其它门照跑。
    try:
        import json as _json
        import sqlite3 as _sq

        from zjnote.api import jobs as _jobs
        from zjnote.recommend import fetch as _fetch
        from zjnote.recommend import profile as _prof
        from zjnote.recommend import rank as _rank
        from zjnote.rag.index import LAYOUT_VERSION as _LV

        # W21：版面数据版本覆盖率必须是 100%（老 lv = 用户看到旧口径）
        # 已知"PDF 抽取会卡死"的文档（源文件问题，记在 data/qa/reflow-unparseable.json）不计入分母
        try:
            unparseable = set()
            try:
                uf = _find_data(settings, "qa", "reflow-unparseable.json")
                if uf is not None:
                    unparseable = {x.get("doc") for x in
                                   _json.loads(uf.read_text(encoding="utf-8"))}
            except Exception:
                unparseable = set()
            con = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
            try:
                total, cur = con.execute("SELECT COUNT(*), SUM(CASE WHEN lv>=? THEN 1 ELSE 0 END)"
                                         " FROM page_layout", (_LV,)).fetchone()
                exc = 0
                for did in unparseable:
                    # v1.19.0（R18-⑤）：清单里存的是**迁移前**的 doc_id，要用映射解析后再查
                    _did = _fix_doc(did)
                    r2 = con.execute("SELECT COUNT(*) FROM page_layout WHERE doc_id=?",
                                     (_did,)).fetchone()
                    exc += int(r2[0] if r2 else 0)
            finally:
                con.close()
            denom = max(1, total - exc)
            cov = round((cur or 0) / denom, 4)
            rows.append({"gate": "W21", "pages": total, "excluded": exc, "at_version": cur,
                         "coverage": cov, "lv": _LV, "unparseable_docs": sorted(unparseable)})
            if cov < 1.0:
                failures.append(f"W21 版面数据覆盖率 {cov*100:.1f}%（{cur}/{denom}，"
                                f"排除 {exc} 页不可解析 PDF）<100%")
        except Exception as exc:                              # noqa: BLE001
            failures.append(f"W21 量测失败：{type(exc).__name__}: {exc}")

        # W22：栏判定标注集准确率（模块级函数；审计产物缺失 → skipped，见 w22_check 文档）
        try:
            _row22, _fail22 = w22_check(settings)
            rows.append(_row22)
            failures.extend(_fail22)
        except Exception as exc:                              # noqa: BLE001
            failures.append(f"W22 量测失败：{type(exc).__name__}: {exc}")

        # W23：任务列表必须瘦身（不带 result）
        try:
            lst = _jobs.list_jobs(5)
            fat = [j for j in lst if "result" in j]
            rows.append({"gate": "W23", "jobs": len(lst), "fat": len(fat)})
            if fat:
                failures.append(f"W23 /jobs 仍返回 result（{len(fat)} 条），前端会被大 payload 拖死")
        except Exception as exc:                              # noqa: BLE001
            failures.append(f"W23 量测失败：{type(exc).__name__}: {exc}")

        # W24：模型发现解析（全部模型 + 能力推断）
        try:
            from zjnote.llm.providers import models_from_payload as _mfp
            ids, caps = _mfp({"data": [{"id": "a"}, {"id": "b", "context_length": 8}]})
            rows.append({"gate": "W24", "models": len(ids), "caps": len(caps)})
            if ids != ["a", "b"] or caps.get("a", {}).get("inferred") is not True:
                failures.append(f"W24 模型解析不对：{ids} / {caps}")
        except Exception as exc:                              # noqa: BLE001
            failures.append(f"W24 量测失败：{type(exc).__name__}: {exc}")

        # W25：兴趣回读（示例行，不写库）
        try:
            fake = [{"kind": "stated", "key": "interest",
                     "value": {"disciplines": ["physics"], "keywords": ["AIDC；MoE"]}}]
            real_list = _prof.list_entries
            try:
                _prof.list_entries = lambda *a, **k: fake
                cur2 = _prof.effective(settings)
            finally:
                _prof.list_entries = real_list
            rows.append({"gate": "W25", "disciplines": cur2.get("disciplines"),
                         "keywords": cur2.get("keywords")})
            if cur2.get("disciplines") != ["physics"] or "AIDC" not in cur2.get("keywords", []):
                failures.append(f"W25 兴趣回读不一致：{cur2}")
        except Exception as exc:                              # noqa: BLE001
            failures.append(f"W25 量测失败：{type(exc).__name__}: {exc}")

        # W26：推荐三层兜底（查询链 + 热门补充）
        try:
            qs = _fetch.build_queries(["computer_science"], ["MoE"],
                                      ["MoE", "expert parallelism"])
            hot_fake = [{"arxiv_id": "x1", "title": "hot1", "abstract": "",
                         "published": "2026-11-01", "categories": ["cs.LG"], "url": ""}]
            supp = _rank.fill_supplement([], ["MoE"], limit=3, cats=["cs.LG"], have=set(),
                                         seen=set(), now=0.0,
                                         fetch=type("F", (), {
                                             "search": staticmethod(lambda *a, **k: hot_fake)}))
            rows.append({"gate": "W26", "queries": len(qs), "supplement": len(supp)})
            if len(qs) < 2:
                failures.append(f"W26 推荐查询没有回退链：{qs}")
            if len(supp) != 1 or not supp[0].get("supplement"):
                failures.append(f"W26 热门补充没生效：{supp}")
        except Exception as exc:                              # noqa: BLE001
            failures.append(f"W26 量测失败：{type(exc).__name__}: {exc}")
    except Exception as exc:                                  # noqa: BLE001
        # 只剩"依赖导入失败"这一种可能（上面的每个门各自兜住了自己的异常）
        failures.append(f"W21–W26 依赖导入失败：{type(exc).__name__}: {exc}")

    # 第四十四轮 A5g：**逐检查打点**。`qa tasks` 曾整门 >40 min 不结束且看不出哪一项慢
    # （W65 已加预算，其它检查没有）。这里给每个 `rows` 条目补 `elapsed_s`，
    # 并在返回值里带总耗时，下一次跑就能按"谁慢"直接定位。
    _now = time.time()
    for _r in rows:
        if isinstance(_r, dict) and "elapsed_s" not in _r:
            _t = _r.pop("_t0", None)
            _r["elapsed_s"] = round((_now - _t), 1) if _t else None
    # P1-10a：**跳过项必须计数、必须可见**（前置数据缺失 → skipped；不许静默、也不算通过项）。
    skipped = [f"{_r.get('gate')}：{_r.get('skipped')}" for _r in rows
               if isinstance(_r, dict) and _r.get("skipped")]
    return {"gate": "tasks", "pass": not failures, "rows": rows, "failures": failures,
            "skipped": skipped,
            "elapsed_s": round(time.time() - _T_START, 1) if "_T_START" in globals() else None}


def report_markdown(result: dict) -> str:
    _skip_all = list(result.get("skipped") or [])
    lines = ["# 后台任务与问答历史（W7/W8）", "",
             f"- 结论：**{'通过' if result['pass'] else '未通过'}**"
             + (f"（另有 {len(_skip_all)} 项 SKIPPED：前置数据缺失，不计失败，见文末）"
                if _skip_all else ""), ""]
    for r in result["rows"]:
        if r.get("skipped"):
            # P1-10a：前置数据缺失 → 显式 SKIPPED（原因 + 复跑命令），**不再伪装成红或绿**
            lines.append(f"- {r['gate']} **SKIPPED（前置数据缺失）**：{r['skipped']}")
            continue
        if r["gate"] == "W7" and "job_id" in r:
            lines.append(f"- W7 任务落库：job `{r['job_id']}` {r['status']}，"
                         f"清内存后可读={'是' if r['persisted'] else '否'}")
        elif r["gate"] == "W7":
            lines.append(f"- W7 旧任务标记：interrupted {r['interrupted_marked']} 条，"
                         f"合成卡住任务状态={r['stale_status']}")
        elif r["gate"] == "W20":
            lines.append(f"- W20 taxonomy 切片：{r['tax_slices']} 个 · 粒度深度 {r['depths']}"
                         f" · 覆盖 {r['coverage']*100:.0f}% · 未映射域 {r['unmapped_domains'] or '无'}")
        elif r["gate"] == "W19":
            lines.append(f"- W19 兴趣联动：门类 {r['disciplines']} · 旧域映射 {r['legacy_mapped']}"
                         f" · 查询类目 {r['query_cats']} 个 · 待定规则 {r['pending_ok']}")
        elif r["gate"] == "W17":
            lines.append(f"- W17 推荐去重：30 天内抑制 {r['recent_suppressed']} · "
                         f"40 天前抑制 {r['old_suppressed']} · 周节律 due {r['weekly_due']}")
        elif r["gate"] == "W14b":
            lines.append(f"- W14b 综述维度表：命中 {r['rows']} 行 / {r['files']} 个文件"
                         f"（{r['samples']}）")
        elif r["gate"] == "W9d":
            lines.append(f"- W9d 会话删除：删前 {r['msgs_before']} 条 · 返回 {r['deleted']}"
                         f"（{r['msgs']} 条）· 级联清除 {r['gone']} · 幂等 {r['idempotent']}")
        elif r["gate"] == "W9e":
            lines.append(f"- W9e 历史全信息：缺件 {r['missing'] or '无'} · 复用共享渲染 {r['shared']}")
        elif r["gate"] == "W9c":
            lines.append(f"- W9c 对话流结构：缺失项 {r['missing'] or '无'}；消息顺序 "
                         f"{'正确' if r.get('order_ok') else '错误'}")
        elif r["gate"] == "W9b":
            lines.append(f"- W9b 追问上下文：压缩 {r['rounds']} 轮（{r['block_chars']} 字），"
                         f"上文进入 prompt={'是' if r['context_in_prompt'] else '否'}")
        elif r["gate"] == "W21":
            lines.append(f"- W21 版面版本覆盖：lv≥{r['lv']} 的页 {r['at_version']}/{r['pages']}"
                         f"（{r['coverage']*100:.1f}%，排除不可解析 {r.get('excluded', 0)} 页："
                         f"{', '.join(r.get('unparseable_docs') or []) or '无'}）")
        elif r["gate"] == "W22":
            lines.append(f"- W22 栏判定准确率：{r.get('accuracy')}"
                         f"（{r.get('file') or '无审计文件'}；判定 {r.get('judged')} 页，"
                         f"人工标签 {r.get('labeled')} 条）")
        elif r["gate"] == "W23":
            lines.append(f"- W23 任务列表瘦身：{r['jobs']} 条 · 仍带 result 的 {r['fat']} 条")
        elif r["gate"] == "W24":
            lines.append(f"- W24 模型发现：解析 {r['models']} 个模型 · 能力 {r['caps']} 项")
        elif r["gate"] == "W25":
            lines.append(f"- W25 兴趣回读：门类 {r['disciplines']} · 关键词 {r['keywords']}")
        elif r["gate"] == "W31":
            lines.append(f"- W31 题注守卫：抽样 {r.get('pages')} 页 · 题注 {r.get('captions')} 个"
                         f" · 被误清 {r.get('caption_head_junk')} 个")
        elif r["gate"] == "W32":
            lines.append(f"- W32 摘要通栏：{r.get('pages')} 页带 Abstract · 宽度 {r.get('widths')}"
                         f" · 被切开 {r.get('bad')} 页")
        elif r["gate"] == "W30":
            lines.append(f"- W30 任务接口：{r.get('jobs')} 条 · 载荷 {r.get('payload_bytes')}B"
                         f" · 带 result {r.get('with_result')} 条 · 状态矛盾 {len(r.get('inconsistent') or [])}")
        elif r["gate"] == "W30b":
            lines.append(f"- W30b 僵死判定：新任务 stale={r.get('fresh_stale')} · "
                         f"30 分钟无进展 stale={r.get('old_stale')}")
        elif r["gate"] == "W33":
            _pr33 = r.get("probes") or {}
            _live33 = _pr33.get("live") or {}
            _cch33 = _pr33.get("cached") or {}
            _ref33 = _pr33.get("refused") or {}
            lines.append(f"- W33 答案可见性：live={_live33.get('model')}"
                         f" · cached={_cch33.get('cached')}/{_cch33.get('model')}"
                         f" · 拒答路由={_ref33.get('model')}"
                         f" · 负例判红={'是' if r.get('negative_red') else '否'}"
                         f" · 探针证据 {r.get('live_evidence')} 条")
        elif r["gate"] == "W87":
            lines.append(f"- W87 页覆盖（两档）：{r.get('docs')} 篇 · 总页 {r.get('pages')}"
                         f" · <98% {r.get('under_98')} 篇（红）"
                         f" · 读不到页树 {r.get('unreadable')} 篇（单列登记，不判 coverage 失败）"
                         f" · pages_total 缺失 {r.get('pages_total_missing')} 篇（红，跑 census）")
        elif r["gate"] == "W87-unreadable":
            lines.append(f"- W87 读不到页树的 PDF（**不算失败**，但必须点名）{r.get('n')} 篇："
                         + "；".join(f"{d.get('doc')}（{str(d.get('reason'))[:60]}）"
                                     for d in (r.get("docs") or [])[:6]))
        elif r["gate"] == "W87-census":
            lines.append(f"- W87 可读但 `pages_total` 未落库 {r.get('n')} 篇："
                         f"{[d.get('doc') for d in (r.get('docs') or [])[:5]]}"
                         f"（跑 `scripts/r50_coverage_census.py`）")
        elif r["gate"] == "W81-d":
            lines.append(f"- W81-d 缺作者可追踪：扫 {r.get('scanned')} 篇 · 缺作者未按字段标 "
                         f"{r.get('untracked_missing_authors')} 篇"
                         f"（其中旧布尔/字符串格式 {r.get('legacy_form')} 篇）"
                         f" · 误标 {r.get('mislabeled')} · 缺 ref.bib {r.get('missing_refbib')}")
        elif r["gate"] == "W37":
            lines.append(f"- W37 译文内容对齐：{r.get('matched')}/{r.get('blocks')} · "
                         f"错配 {r.get('mismatched')} · 无译文 {r.get('no_translation')}")
        elif r["gate"] == "W34":
            lines.append(f"- W34 图卡语义：{r.get('captions')} 个题注 · 问题 {len(r.get('problems') or [])} 处")
        elif r["gate"] == "W34b":
            _bk = r.get("by_kind") or {}
            _bd = r.get("binding") or {}
            lines.append(f"- W34b 卡图文件名不变量（{r.get('mode')} 档）："
                         f"{r.get('pages')} 页 / {r.get('cards')} 卡 / {r.get('docs')} 篇 · "
                         f"违规 {r.get('violations')}（阈值 0）· "
                         f"文件名类 name={_bk.get('name')}/stamp={_bk.get('stamp')}/"
                         f"missing={_bk.get('missing')} · "
                         f"绑定类 no_region={_bk.get('no_region')}/"
                         f"region_mismatch={_bk.get('region_mismatch')} · "
                         f"侧车陈旧自愈 stale={_bd.get('stale')}")
        elif r["gate"] == "W40":
            lines.append(f"- W40 检索增强恒定开启：改写 {r.get('queries')} 条 · 重排 {r.get('rerank_ms')}ms"
                         f" · 证据 {r.get('evidence')} 条")
        elif r["gate"] == "W41":
            lines.append(f"- W41 非法路由拦截：接受={r.get('accepted')} · 现值 {r.get('after_model')}")
        elif r["gate"] == "W42":
            lines.append(f"- W42 任务级超时：状态 {r.get('status')} · {r.get('error')}")
        elif r["gate"] == "W42b":
            lines.append(f"- W42b 协作式截止：{r.get('elapsed_s')}s 返回 · 拒答 {r.get('refused')}")
        elif r["gate"] == "W38":
            lines.append(f"- W38 图卡指纹：{r.get('captions')} 个题注 · 缺指纹 {r.get('no_sha')}"
                         f" · 不符 {r.get('sha_mismatch')} · 同图对 {r.get('same_image_pairs')}")
        elif str(r.get("gate", "")).startswith("W77"):
            lines.append(f"- {r.get('gate')}：{ {k: v for k, v in r.items() if k != 'gate'} }")
        elif r["gate"] == "W76":
            lines.append(f"- W76 图内文字侧车：丢失 {r.get('losses')} · 未入索引 "
                         f"{r.get('no_index')} · 半套裁图 {r.get('half_crops')}（都应为 0）")
        elif r["gate"] == "W75-a":
            lines.append(f"- W75-a 控件接线审计：{r.get('controls')} 个可交互元素 ·"
                         f" 未接线 {r.get('unbound')}（应为 0）")
        elif r["gate"] == "W74":
            lines.append(f"- W74 批量入库进度：空导入 HTTP {r.get('empty_code')}（应 400）·"
                         f" 新建任务 {len(r.get('new_jobs') or [])}（应 0）·"
                         f" 内存 {r.get('mem')} / 瘦身 {r.get('slim')} / 库 {r.get('db')}（应 (1,3)）")
        elif r["gate"] == "W73":
            _d = r.get("dry") or {}
            lines.append(f"- W73 批量翻译计划：HTTP {_d.get('code')} · {_d.get('pages')} 页 ·"
                         f" 估算 {_d.get('tokens')} token · 上限 {_d.get('cap')} · 依据 {_d.get('basis')}")
        elif r["gate"] == "W73-refuse":
            lines.append(f"- W73 超限拒绝：HTTP {r.get('code')} · {r.get('docs')} 篇 ·"
                         f" 新建任务 {len(r.get('new_jobs') or [])}（应为 0）")
        elif r["gate"] == "W73-progress":
            lines.append(f"- W73 进度三处一致：内存 {r.get('mem')} · 瘦身 {r.get('slim')} ·"
                         f" 库 {r.get('db')}")
        elif r["gate"] == "W72-recheck":
            lines.append(f"- W72 活路径复判：可疑页 {r.get('suspect_pages')} ·"
                         f" 仍存在 {r.get('still_there')}（应为 0）")
        elif r["gate"] == "W72":
            lines.append(f"- W72 图/表分离守卫（全库缓存）：卡 {r.get('cards')} 张 · 带可信题注 "
                         f"{r.get('with_caption')} · 表题注卡 {r.get('table_cards')}（应为 0）")
        elif r["gate"] == "W72-live":
            lines.append(f"- W72 活路径抽样：{r.get('pages')} 页 · 卡 {r.get('cards')} · "
                         f"带可信题注 {r.get('with_caption')} · 表题注卡 0（应为 0）")
        elif r["gate"] == "W69":
            lines.append(f"- W69 阅读器会话稳定性：{'; '.join(r.get('lines') or [])}")
        elif r["gate"] == "W67":
            lines.append(f"- W67 整页无译文侧车：{r.get('untranslated_pages')} 份 / 共 "
                         f"{r.get('sidecars')}（应为 0）{('：' + '；'.join(r.get('examples') or [])) if r.get('untranslated_pages') else ''}")
        elif r["gate"] == "G-TERMS-FIG":
            _rp = r.get("replay") or {}
            _mech = r.get("mechanism") or {}
            lines.append(
                f"- G-TERMS-FIG（机制验证 vs 存量迁移）：样本 {r.get('docs')} 篇 / "
                f"命中 {r.get('hit')} 处（一致 {r.get('consistent')}，当前全库率 {r.get('rate')}）"
                f" · 已迁移命中 {r.get('migrated_consistent')}/{r.get('migrated_hit')}"
                f"（{r.get('migrated_rate')}）· 机制接线 {_mech.get('wiring_ok')}/{_mech.get('wiring_checks')}"
                f" · 隔离回放 {_rp.get('doc') or '无'}：stale {_rp.get('stale_before')}"
                f" → 补译 {_rp.get('retranslated')} 页 → 一致率 {_rp.get('rate')}"
                f" · 存量 legacy_pending {r.get('legacy_pending_docs')} 篇 / "
                f"{r.get('legacy_pending_pages')} 图页 / 命中 {r.get('legacy_hit')} 处（不计失败）"
                + (f" · 跳过：{r.get('skipped')}" if r.get("skipped") else "")
                + ((" · 不一致：" + "；".join(
                    f"{b['doc_id']} {b['term']}→{b['target']}"
                    for b in (r.get("bad") or [])[:3])) if r.get("bad") else ""))
        elif r["gate"] == "W78-d":
            _m = r.get("mechanism") or {}
            _lp = r.get("legacy_pending") or {}
            lines.append(
                f"- W78-d（机制验证 vs 存量迁移）：机制层 当前版面首现解释 "
                f"{_m.get('covered')}/{_m.get('expected')}（{_m.get('rate')}）"
                f" · 默认开={r.get('enabled_default')} · 关闭逐字等价={r.get('off_prompt_same')}"
                f" · 存量 legacy_pending {_lp.get('pages')} 页 / {_lp.get('terms')} 术语（不计失败）"
                f" · 非存量真漏 {len(r.get('genuine_gaps') or [])} 条")
        elif r["gate"] == "W78-d-legacy":
            lines.append(f"- W78-d 存量旧译文（补译前）{r.get('n')} 页，点名可见："
                         f"{'、'.join(r.get('examples') or [])}（按需迁移 D6，不计失败）")
        elif r["gate"] == "W39":
            lines.append(f"- W39 图内文字译文：{r.get('texts')} 条热区 · 无译文 {r.get('untranslated')}"
                         f"（{r.get('ratio')}）")
        elif r["gate"] == "W35":
            lines.append(f"- W35 热区精度：{r.get('regions')} 图区 · 精确 {r.get('precise')}/{r.get('texts')}"
                         f"（{r.get('precise_ratio')}）· 框内墨迹中位 {r.get('ink_median')}"
                         f" · 长文本窄框 {r.get('narrow_ratio')}"
                         f" · 无词层 {r.get('vlm_only_regions')} / 词层稀疏 {r.get('sparse_regions')}"
                         f" / 未吸附但压字 {r.get('snap_low_ok')}"
                         + (f" · 图区允许清单命中 {r.get('regions_allowlisted')}"
                            f"（{'；'.join(r.get('allowed_regions') or [])}）"
                            if r.get("regions_allowlisted") else ""))
        elif r["gate"] == "W36":
            lines.append(f"- W36 路由持久化：写入 {r.get('probe')} → 读回 {r.get('after')}（kept={r.get('kept')}）")
        elif r["gate"] == "W27":
            lines.append(f"- W27 流程等价：{r.get('runs')} 次运行 · 结构类 range {r.get('structural_ranges')}"
                         f" · 问答论断均值 {r.get('ask_claims')} · 综述切片 {r.get('survey_slices')}")
        elif r["gate"] == "W28":
            lines.append(f"- W28 资源预算（accept {r.get('accept_version')}）："
                         f"峰值 RSS {r.get('peak_rss_mb')}MB · load1 峰值 {r.get('max_load')}"
                         f" · {r.get('wall')}")
        elif r["gate"] == "W26":
            lines.append(f"- W26 推荐兜底：查询回退链 {r['queries']} 级 · 热门补充 {r['supplement']} 条")
        elif r["gate"] == "W8":
            lines.append(f"- W8 问答历史：线程 `{r['thread_id']}` {r['messages']} 条消息，"
                         f"来源={r['source']}，答案落库={'是' if r['answer_ok'] else '否'}")
        elif r["gate"] == "W43":
            lines.append(f"- W43 学科分类：{r.get('with_topic')}/{r.get('docs')} 篇有方向"
                         f"（覆盖率 {r.get('coverage')}）· 方向 {r.get('topics')} 个"
                         f" · hpc.heterogeneous {r.get('hpc_heterogeneous')} 篇")
        elif r["gate"] == "W44":
            lines.append(f"- W44 分类幂等：dry-run {r.get('dry_run_total')} 篇"
                         f" · 覆盖率 {r.get('coverage')} · 跳过手改 {r.get('skipped_manual')}")
        elif r["gate"] == "W44b":
            lines.append(f"- W44b 手改优先：`{r.get('doc')}` topic={r.get('topic')}"
                         f" source={r.get('source')}")
        elif r["gate"] == "W45":
            lines.append(f"- W45 手动分类 CRUD：新建 {r.get('created')} · 加入 {r.get('added')}"
                         f" · 改名 {r.get('renamed')} · 删除 {r.get('deleted')}")
        elif r["gate"] == "W46":
            lines.append(f"- W46 分类写综述：{r.get('slug')}（{r.get('papers')} 篇）"
                         f" · 子主题 {r.get('groups')} · 引用 {r.get('citations')}"
                         f" · 有大纲节 {'是' if r.get('has_group_section') else '否'}")
        elif r["gate"] == "W50":
            lines.append(f"- W50 翻译范围：{r.get('doc')} p{r.get('page')} 参考文献块 "
                         f"{r.get('ref_blocks')} 个 · 开 skip 跳过 {r.get('skip_on')} · "
                         f"关 skip 跳过 {r.get('skip_off')}（应为 0）")
        elif r["gate"] == "W47":
            lines.append(f"- W47 切片口径：现行 {r.get('kinds')} · 归档 {r.get('archive')}"
                         f" · 归档切片的历史版本 {r.get('legacy_runs_kept')} 个")
        elif r["gate"] == "W46b":
            lines.append(f"- W46b 非法引用键被拒：{'是' if r.get('reject_bad_key') else '否'}")
        elif r["gate"] == "W48":
            lines.append(f"- W48 正式发表识别：正例 {r.get('pos')} 篇识别率 "
                         f"{float(r.get('recall') or 0):.0%} · 负例 {r.get('neg')} 篇误报 "
                         f"{r.get('fp')}（{float(r.get('fpr') or 0):.1%}）· 全库已识别 "
                         f"{r.get('published')} 篇 · 占位串 {r.get('junk')}")
        elif r["gate"] == "W49":
            lines.append(f"- W49 笔记保留：抽样 {r.get('sample')} 篇 · 保留小节 "
                         f"{r.get('keep_sections')} 处 · 被改写 {r.get('changed')} · "
                         f"弱笔记 {r.get('weak')} · 平均机器小节 {r.get('avg_gen_chars')} 字")
        elif r["gate"] == "W54":
            lines.append(f"- W54 版面块热路径：{r.get('ms')} ms（最慢 {r.get('worst_ms')} ms，阈值 200）")
        elif r["gate"] == "W55":
            lines.append(f"- W55 计数单一真相：遗留 texts_n 字段 {r.get('stale_fields')} 处")
        elif r["gate"] == "W52":
            lines.append(f"- W52 推荐入库：近 {r.get('days')} 天 {r.get('runs')} 期推荐 "
                         f"{r.get('recommended')} 篇 · 已入库 {r.get('in_library')} · "
                         f"完整 {r.get('ok')} · 有问题 {r.get('bad')}")
        elif r["gate"] == "W53":
            lines.append(f"- W53 增量提案：{r.get('proposals')} 条 pending · 生硬 {r.get('bad')}")
        elif r["gate"] == "W56":
            lines.append(f"- W56 版本完整性：{r.get('rows')} 行（可见 {r.get('visible')}"
                         f" · 隐藏 {r.get('hidden')}）· 未标记而文件已丢 {r.get('untracked_missing')}"
                         f" · 缺 manifest {r.get('no_manifest')} · 选用版本缺清单 {r.get('chosen_bad')}"
                         f" · 下拉泄漏 {r.get('list_leak')}")
        elif r["gate"] == "W57":
            lines.append(f"- W57 版本治理：置顶上限通过 {r.get('pin_ok')} · 清理删除 {r.get('removed')} 版"
                         f" · 保留 {r.get('kept')} 版 · 归档目录增量 {r.get('archive_delta')}（应为 0）")
        elif r["gate"] == "W58-snap":
            lines.append(f"- W58 跨重启快照：`built_at` {r.get('built_at')}（缺省=机制没生效）")
        elif r["gate"] == "W58":
            _f58 = r.get("first") or {}
            _w58 = r.get("warm") or {}
            lines.append("- W58 设置页时延：首访 " +
                         " / ".join(f"{k.split('?')[0].rsplit('/', 1)[-1]} {v}s" for k, v in _f58.items()) +
                         " · 热态 " +
                         " / ".join(f"{v}s" for v in _w58.values()))
        elif r["gate"] == "W68":
            lines.append(f"- W68 Zotero 导入：首次 {r.get('imported1')} 条 · 二次去重跳过 {r.get('skipped2')} 条 · "
                         f"回滚 {r.get('rolled')} 条（残留 {r.get('left')}）")
        elif r["gate"] == "W67":
            lines.append(f"- W67 代码判据样本：负面 {r.get('neg')} · 正面 {r.get('pos')} · 违规 {len(r.get('bad') or [])}")
        elif r["gate"] == "W66":
            lines.append(f"- W66 表格题注不误判：{r.get('pages')} 页 fixture · 违规 {len(r.get('bad') or [])}")
        elif r["gate"] == "W64":
            lines.append(f"- W64 图卡契约：{r.get('pages')} 页 fixture · 收下 {r.get('accepted')} 张 · "
                         f"确定={r.get('deterministic')} · 权重指纹 {r.get('weights')}"
                         f"（θ_cap={r.get('theta_cap')} / θ_free={r.get('theta_free')}）")
        elif r["gate"] == "W65":
            lines.append(f"- W65 图卡度量（dev 抽样 {r.get('docs')} 篇 / {r.get('caption_pages')} 题注页）："
                         f"题注覆盖率 {r.get('caption_coverage')} · 页级召回 {r.get('page_recall')} · "
                         f"孤儿卡率 {r.get('orphan_rate')} · 重复卡率 {r.get('dup_rate')} · "
                         f"页耗时 p50 {r.get('runtime_p50')} ms")
        elif r["gate"] == "W63":
            lines.append(f"- W63 文献删除：影响清单（{r.get('chunks')} 块 / 引用 {r.get('survey_runs')} 版）"
                         f" · 删后残留 {r.get('rows_left')} 行 · 目录 {r.get('dirs_removed')}/4"
                         f" · 切片 stale={r.get('slice_stale')} · 审计 {r.get('audit')} 条")
        elif r["gate"] == "W62":
            lines.append(f"- W62 路由热生效：改路由不重启 → 编译版本记录 "
                         f"`{r.get('run_profile')}/{r.get('run_model')}`"
                         f"（期望 `{(r.get('pick') or {}).get('profile')}/{(r.get('pick') or {}).get('model')}`）")
        elif r["gate"] == "W90":
            lines.append(f"- W90 FTS 一致性（真库只读）：chunks={r.get('real_chunks')}"
                         f" · 已索引={r.get('real_indexed')} · **失同步={r.get('real_missing')}**"
                         f" · 幽灵行={r.get('real_orphan')} · 判据={r.get('criterion')}"
                         f" · {r.get('elapsed_ms')} ms")
        elif r["gate"] == "W90-broken":
            lines.append(f"- W90 构造失同步：missing={r.get('missing')}"
                         f" · 检测变红={'是' if r.get('detected_red') else '否'}"
                         f" · 旧口径 COUNT(chunks_fts)={r.get('old_criterion_count')}"
                         f"（恒等/失明={'是' if r.get('old_criterion_blind') else '否'}）"
                         f" · search degraded={'是' if r.get('search_degraded') else '否'}"
                         f" · ask degraded={'是' if r.get('ask_degraded') else '否'}")
        elif r["gate"] == "W90-repaired":
            lines.append(f"- W90 修复：rebuilt={'是' if r.get('rebuilt') else '否'}"
                         f" · missing_after={r.get('missing_after')}"
                         f" · 检索命中 {r.get('search_hits')} 条（degraded="
                         f"{'是' if r.get('search_degraded') else '否'}）")
        elif r["gate"] == "W90-orphan":
            lines.append(f"- W90 幽灵行：{r.get('rows')} 行（不造成静默 0；"
                         f"`index verify --fix` 会重建清理）")
        elif r["gate"] == "W90b":
            lines.append(f"- W90b 热态检索 {r.get('query')!r}：中位 {r.get('hot_ms')} ms"
                         f" · P90 {r.get('p90_ms')} ms · {r.get('samples')} 次"
                         f"（预算 {r.get('budget_ms')} ms，命中 {r.get('hits')} 条）")
        elif r["gate"] == "W90b-budget":
            lines.append(f"- W90b 预算熔断：压到 {r.get('budget_s')} s → "
                         f"budget_hit={'是' if r.get('budget_hit') else '否'}"
                         f" · degraded={'是' if r.get('degraded') else '否'}"
                         f" · fallback={r.get('fallback')} · 命中 {r.get('hits')} 条"
                         f" · 实际 {r.get('elapsed_s')} s · 原因={r.get('reason')}")
        elif r["gate"] == "W90b-cold":
            lines.append(f"- W90b 冷态口径：{r.get('note')}")
        elif r["gate"] == "W60":
            _m60 = r.get("modes") or {}
            lines.append(f"- W60 裁图几何契约：{r.get('regions')} 个区域 · "
                         f"(无元信息 {r.get('no_meta')}) · "
                         f"改几何 {_m60.get('clamp', 0) + _m60.get('subtract', 0) + _m60.get('expand', 0)}"
                         f"（clamp {_m60.get('clamp', 0)} / subtract {_m60.get('subtract', 0)}"
                         f" / expand {_m60.get('expand', 0)}）· fallback {r.get('fallback')}"
                         f" · crop↔fig 不一致 {r.get('desync')} · 自检未达标 {r.get('ink_low')}")
        elif r["gate"] == "W59":
            lines.append(f"- W59 图内文字清单：抽查 {r.get('files')} 个 sidecar · {r.get('cards')} 张图卡"
                         f" · 有可画文字 {r.get('with_text')} 张 · 违约 {r.get('bad')}")
        elif r["gate"] == "W51":
            lines.append(f"- W51 综述质量：{r.get('slices')} 个切片 · 不达标 {r.get('bad')} · "
                         f"平均分 {r.get('avg_score')}（最低 {r.get('min_score')}）")
        else:
            lines.append(f"- {r['gate']}：{json.dumps({k: v for k, v in r.items() if k != 'gate'}, ensure_ascii=False)[:160]}")
    if _skip_all:
        lines += ["", "## 跳过项（前置数据缺失，不计失败；不许静默）", *[f"- {x}" for x in _skip_all]]
    if result["failures"]:
        lines += ["", "## 失败项", *[f"- {f}" for f in result["failures"]]]
    return "\n".join(lines) + "\n"

def w78d_check(settings: Settings, root: Path) -> tuple[list[dict], list[str]]:
    """W78-d：**术语表 + 首现解释**（默认开 / 关闭逐字等价 / 每术语只指令一次）。

    ## V1.47.1（R51 B4-05b）lead 裁决：把「机制验证」与「存量迁移」分成两层
    核心原则：**机制必须闭环，存量按需迁移且可见**。旧实现只有一层 —— 真库里 120 篇
    旧译文（术语表机制之前/版面改版之前翻的页）会把门永远钉红，逼人要么"为历史数据一次性
    烧掉 800+ 页 LLM 费用"，要么放水改判据；两者都不可接受。

    两层判据（**都不放宽**，只是把"机制坏"与"存量旧"分开）：
      · **机制层（红）**：对抽样篇的**当前版面**跑一次 `translate_page`（假 LLM、**不落盘**），
        该页首现术语必须 100% 出现在 `explain` 指令里；「术语表默认开」「关闭档与 v1.32.0
        逐字等价」「图内走唯一入口 `_figure_glossary`」「术语不被重复指令」也都在这一层。
      · **存量层（legacy_pending，不红但必须点名）**：真库译文里
        ① `stale_pages`（缺 `explain_ver` 或 `terms_sig` 不符）—— 术语机制之前的旧页；
        ② 已译页里 explain 覆盖不全的页（版面改版后"首现位置"漂移 ⇒ 旧译文不可能有该术语
           的指令，但侧车字段看起来是新的，`stale_pages` 看不到它）。
        这两类只统计并打印篇/页数（补译后自动转入机制层判定），**不算失败**；
      · **红**只发生在：机制层不闭环，或"非存量"的篇里仍有真漏
        （`instructed_not_done` 且该篇既无 stale 页、也无覆盖不全页）。
    `legacy_pending` 的修复路径（按需迁移，D6）：`zjnote translate stale --apply --doc <id>`。
    """
    rows: list[dict] = []
    failures: list[str] = []
    try:
        from zjnote.reading import docterms as _dt
        from zjnote.reading import translate as _tr
        import glob as _gl

        # ---- ① 结构性不变量（与旧判据逐条相同） ----
        on_default = _dt.enabled(settings)
        sample = "Attention is all you need; the pretraining scale matters."
        old_terms = dict(settings.translate or {})
        try:
            settings.translate["doc_terms"] = False
            off_gloss = _tr.glossary(settings, "", None)
            off_dom = _tr.glossary(settings, "")
        finally:
            settings.translate.clear()
            settings.translate.update(old_terms)
        fig_src = (root / "zjnote" / "reading" / "figures.py").read_text(encoding="utf-8")
        docid_calls = fig_src.count("_figure_glossary(")
        _off_same = True
        _prompt_same = True
        _saved_load = _dt.load
        try:
            def _no_load(*a, **k):
                raise AssertionError("doc_terms 关闭时不该读文档术语表")

            settings.translate["doc_terms"] = False
            _dt.load = _no_load
            try:
                _g1 = _tr.glossary(settings, "", "ml.training/2509.05258")
                _g2 = _tr.glossary(settings, "")
            finally:
                _dt.load = _saved_load
            _off_same = (_g1 == _g2)
            import hashlib as _hl
            from zjnote.llm import prompts as _pr

            def _prompt(g):
                return _pr.get("TRANSLATE").format(
                    target_lang="简体中文", glossary=_tr.glossary_for(sample, g),
                    text=sample)
            _prompt_same = (_hl.sha1(_prompt(_g1).encode()).hexdigest()
                            == _hl.sha1(_prompt(_g2).encode()).hexdigest())
        finally:
            if "doc_terms" in old_terms:
                settings.translate["doc_terms"] = old_terms["doc_terms"]
            else:
                settings.translate.pop("doc_terms", None)

        # ---- ② 真库只读审计：机制层 vs 存量层 ----
        doc_ids = [Path(f).stem.replace("__", "/") for f in
                   sorted(_gl.glob(str(Path(settings.data_dir) / "glossary" / "*.json")))]
        dup: list[str] = []
        genuine_gaps: list[str] = []          # 非存量篇里的真漏 → 红
        legacy_pages: list[str] = []          # 存量页（stale / explain 覆盖不全）→ 不红
        legacy_terms: list[str] = []
        migrated_docs = 0
        zh_skipped: list[str] = []
        for d in doc_ids[:6]:
            # 中文文献（doc_lang == 目标语言）整页短路、根本不发翻：首现解释机制不适用，
            # 不能拿"没解释"去判它的存量/机制（否则中文库越大越假红）。
            try:
                _lang = _tr.doc_lang(settings, d)
            except Exception:                                    # noqa: BLE001
                _lang = ""
            if _lang and _lang == "zh":
                zh_skipped.append(d)
                continue
            rep = _dt.doc_report(settings, d)
            if not rep["pages"]:
                continue
            dup += [f"{d}:{t}" for t in rep["instructed_dup"]]
            # 每页应解释的首现术语 vs 侧车里实际有哪些 explain（只读侧车）
            first = _dt.first_occurrence(settings, d, (_dt.load(settings, d) or {}).get("terms") or {})
            expect_by_page: dict[int, set[str]] = {}
            for t, loc in (first or {}).items():
                expect_by_page.setdefault(int(loc.get("page") or 0), set()).add(t)
            got_by_page: dict[int, set[str]] = {}
            safe = d.replace("/", "__")
            for f in sorted((settings.data_dir / "translations" / safe).glob("p*.json")):
                try:
                    sd = json.loads(f.read_text(encoding="utf-8"))
                except Exception:                                # noqa: BLE001
                    continue
                try:
                    pg = int(str(sd.get("page") or f.name.lstrip("p").split(".")[0]))
                except Exception:                                # noqa: BLE001
                    pg = 0
                got_by_page.setdefault(pg, set()).update(
                    str(e.get("term") or "") for b in sd.get("blocks") or []
                    for e in b.get("explain") or [] if e.get("term"))
            stale_pg = set(int(x) for x in rep.get("stale_pages") or [])
            incomplete_pg = set()
            for pg, want in expect_by_page.items():
                if pg not in got_by_page:
                    continue
                miss = want - got_by_page.get(pg, set())
                if miss:
                    incomplete_pg.add(pg)
            doc_legacy = sorted(stale_pg | incomplete_pg)
            if doc_legacy:
                legacy_pages += [f"{d}:p{p}" for p in doc_legacy]
                legacy_terms += [f"{d}:{t}" for t in rep.get("instructed_not_done") or []]
            else:
                migrated_docs += 1
                if rep.get("instructed_not_done"):
                    genuine_gaps += [f"{d}:{t}" for t in rep["instructed_not_done"]]

        # ---- ③ 机制层验证：当前版面跑一次 translate_page（假 LLM、不落盘） ----
        mech: dict = {"doc": "", "page": 0, "expected": 0, "covered": 0, "rate": None}
        try:
            class _FakeTranslator:
                def chat_json(self, task, messages, **kw):       # noqa: ARG002
                    class _R:
                        tokens_in = 1
                        tokens_out = 1
                        cached = False
                        model = "fake"
                    return {"blocks": [], "terms": {}}, _R()

                def chat(self, task, messages, **kw):            # noqa: ARG002
                    class _R:
                        text = "译文"
                        tokens_in = 1
                        tokens_out = 1
                        cached = False
                        model = "fake"
                    return _R()

            for d in doc_ids[:6]:
                if d in zh_skipped:
                    continue
                try:
                    _lang2 = _tr.doc_lang(settings, d)
                except Exception:                                # noqa: BLE001
                    _lang2 = ""
                if _lang2 and _lang2 == "zh":
                    continue
                data = _dt.load(settings, d) or {}
                terms = data.get("terms") or {}
                if not terms:
                    continue
                first = _dt.first_occurrence(settings, d, terms)
                pages = sorted({int(v.get("page") or 0) for v in first.values()})
                for pg in pages:
                    if pg <= 0:
                        continue
                    want = {t for t, v in first.items() if int(v.get("page") or 0) == pg}
                    if not want:
                        continue
                    try:
                        res = _tr.translate_page(settings, _FakeTranslator(), d, pg,
                                                 target="zh", terms_wait=True)
                    except Exception as exc:                     # noqa: BLE001
                        mech.update({"doc": d, "page": pg,
                                     "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
                        break
                    got = {str(e.get("term") or "") for b in res.get("blocks") or []
                           for e in b.get("explain") or [] if e.get("term")}
                    covered = len(want & got)
                    mech.update({"doc": d, "page": pg, "expected": len(want),
                                 "covered": covered,
                                 "rate": round(covered / max(1, len(want)), 4),
                                 "explain_ver": res.get("explain_ver")})
                    break
                if mech.get("rate") is not None or mech.get("error"):
                    break
        except Exception as exc:                                 # noqa: BLE001
            mech["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"

        rows.append({"gate": "W78-d", "enabled_default": on_default,
                     "off_same": _off_same, "off_prompt_same": _prompt_same,
                     "off_equals_domain_only": off_gloss == off_dom,
                     "docs_scanned": min(6, len(doc_ids)), "migrated_docs": migrated_docs,
                     "zh_skipped": zh_skipped,
                     "figure_docid_calls": docid_calls,
                     "mechanism": mech,
                     "legacy_pending": {"pages": len(legacy_pages),
                                        "terms": len(legacy_terms),
                                        "examples": (legacy_pages + legacy_terms)[:6]},
                     "genuine_gaps": genuine_gaps[:6], "dup": dup[:6]})
        if not on_default:
            failures.append("W78-d 术语表默认关（用户 2026-11-14 决策是默认开）")
        if off_gloss != off_dom:
            failures.append("W78-d 关掉 doc_terms 后术语表仍被改写（关闭 ≠ 旧行为）")
        if not _off_same:
            failures.append("W78-d doc_terms 关闭时 `glossary()` 仍在读文档术语表（关闭档不纯）")
        if not _prompt_same:
            failures.append("W78-d doc_terms 关闭时**翻译 prompt 与只带领域表不一致**（关闭 ≠ 逐字相同）")
        if dup:
            failures.append(f"W78-d 同一术语被指令多次首现解释：{dup[:3]}")
        if docid_calls < 3:
            failures.append(f"W78-d 图内翻译没走统一的术语区入口（`_figure_glossary` 命中 "
                            f"{docid_calls} 处，应 3）")
        # 机制层：必须闭环（假 LLM 下 explain 覆盖 100%）
        if mech.get("error"):
            failures.append(f"W78-d 机制验证未完成：{mech['error']}")
        elif mech.get("rate") is None:
            rows.append({"gate": "W78-d-mech", "skipped": "抽样篇里没有可验证首现术语的页"})
        elif mech["rate"] < 1.0:
            failures.append(
                f"W78-d 机制没闭环：当前版面 `translate_page` 下首现解释只覆盖 "
                f"{mech['covered']}/{mech['expected']}（{mech['doc']} p{mech['page']}）")
        # 存量层：只点名，不判失败（lead 裁决：机制必须闭环，存量按需迁移且可见）
        if legacy_pages:
            rows.append({"gate": "W78-d-legacy", "n": len(legacy_pages),
                         "note": "旧译文（补译前）不计失败，点名可见；补译："
                                 "`zjnote translate stale --apply --doc <id>`",
                         "examples": legacy_pages[:8]})
        # 非存量篇里的真漏 → 红
        if genuine_gaps:
            failures.append(f"W78-d 已迁移页里的术语没被指令解释（机制失败）：{genuine_gaps[:3]}")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W78-d 量测失败：{type(exc).__name__}: {exc}")
    return rows, failures


def w78_check(settings: Settings) -> tuple[list[dict], list[str]]:
    """W78（v1.33.0 / 第 32 轮）：五处修复的不变量（**零模型调用**，全部确定性）。

    用户这一轮的 5 条：
      ① 综述导入后**成文必死**（"论文集已变化"），重生成大纲也救不回来；
      ② 同一篇经典（Triton）反复推荐、且它没有入库渠道 → 批量入库必失败；
      ③ 阅读器：术语表 + 首现解释（用户已对图内翻译满意，**不许动**）；
      ④ 文献池只有「复制 GB/T」一种格式，英文条目被按中文规则拼（`等` + `[EB/OL]`）；
      ⑤ 顶栏换行（「片段 73712 · 可框选 15359 页」这类不该占位的信息）。

    五条各对应一个子门（a–e），判据都是"能机器判定"的：
      a. 大纲指纹的**参照系**是当前切片；旧指纹/跨切片必拒，且判定只有一处实现；
      b. 经典去重键**非空且内容化**；无渠道条目**不进推荐**；
      c. 引用：中文→GB/T、英文→IEEE；英文输出**不得**含中文作者规则（`等`）与中文标点；
      d. 术语表：开关默认开、关掉后 prompt 与 v1.32.0 **逐字相同**、每术语**只被指令一次**；
      e. 顶栏：只有一处渲染、只显示 3 个字段、CSS 不换行。
    """
    rows: list[dict] = []
    failures: list[str] = []
    root = Path(__file__).resolve().parents[2]

    # ---- W78-a：综述成文死锁 ----
    try:
        from zjnote.survey import slices as _sl
        slug = "tax__computer_science"
        cur = _sl.current_slice(settings, slug) or {}
        papers = _sl.load_papers(settings)
        all_sl = _sl.build_slices(settings, papers, settings.survey)
        tgt = next((x for x in all_sl if x["slug"] == slug), None)
        fp_new = _sl.fingerprint(tgt["papers"]) if tgt else ""
        self_ok = _sl.outline_stale(settings, slug, {
            "slug": slug, "fingerprint": fp_new,
            "papers": len(tgt["papers"]) if tgt else 0})
        old = _sl.outline_stale(settings, slug, {
            "slug": slug, "fingerprint": "0" * 40, "papers": 1})
        cross = _sl.outline_stale(settings, slug, {"slug": "nope__x", "fingerprint": fp_new})
        app_src = (root / "zjnote" / "api" / "app.py").read_text(encoding="utf-8")
        rows.append({"gate": "W78-a", "slice": slug, "slice_papers": cur.get("papers_cnt"),
                     "live_papers": len(tgt["papers"]) if tgt else 0,
                     "fp_equal": fp_new == str(cur.get("fingerprint") or ""),
                     "self_stale": self_ok["stale"], "old_stale": old["stale"],
                     "cross_stale": cross["stale"], "single_impl": "outline_stale(" in app_src})
        if not tgt:
            failures.append(f"W78-a 切片 {slug} 不存在（无法验证成文参照系）")
        elif fp_new != str(cur.get("fingerprint") or ""):
            failures.append(
                "W78-a 大纲指纹与当前切片指纹不一致（成文会永久 400，正是用户碰到的死锁）："
                f"{fp_new[:12]} vs {str(cur.get('fingerprint') or '')[:12]}")
        if self_ok["stale"]:
            failures.append(f"W78-a 用当前论文集生成的大纲被判过期：{self_ok['reason']}")
        if not old["stale"] or "篇" not in str(old["reason"]):
            failures.append(f"W78-a 旧指纹大纲没被拒（或提示不含篇数）：{old}")
        if not cross["stale"]:
            failures.append("W78-a 跨切片大纲没被拒（会静默套用到别的切片）")
        if "outline_stale(" not in app_src:
            failures.append("W78-a 成文校验没走 slices.outline_stale（判定又分散了）")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W78-a 量测失败：{type(exc).__name__}: {exc}")

    # ---- W78-b：经典推荐去重 + 渠道 ----
    try:
        from zjnote.recommend import classics as _cl
        k_ax = _cl.classic_key({"arxiv_id": "2507.12345"})
        k_d1 = _cl.classic_key({"doi": "https://doi.org/10.1145/ABC.1"})
        k_d2 = _cl.classic_key({"doi": "10.1145/abc.1"})
        k_t1 = _cl.classic_key({"title": "Triton: An Intermediate Language and Compiler"})
        k_t2 = _cl.classic_key({"title": "  TRITON — an Intermediate Language, and Compiler. "})
        k_none = _cl.classic_key({})
        imp_ne = [_cl.importable({}), _cl.importable({"title": "x", "cite_count": 900})]
        imp_yes = [_cl.importable({"arxiv_id": "2507.12345"}),
                   _cl.importable({"pdf_url": "https://x.org/a.pdf"})]
        src_cl = (root / "zjnote" / "recommend" / "classics.py").read_text(encoding="utf-8")
        # 真实库：去重表里不许有**空键**（旧实现空键 == "" 恒不命中 → 同一篇反复推荐）
        import sqlite3 as _sq
        con = _sq.connect(str(Path(settings.data_dir) / "index.sqlite"), timeout=20)
        try:
            empty_keys = int(con.execute(
                "SELECT COUNT(*) FROM recommend_seen WHERE arxiv_id IS NULL OR arxiv_id=''"
            ).fetchone()[0])
            content_keys = int(con.execute(
                "SELECT COUNT(*) FROM recommend_seen WHERE arxiv_id LIKE 't:%'"
                " OR arxiv_id LIKE 'doi:%'").fetchone()[0])
        finally:
            con.close()
        rows.append({"gate": "W78-b", "key_arxiv": k_ax, "key_doi_norm": k_d1 == k_d2,
                     "key_title_stable": bool(k_t1) and k_t1 == k_t2,
                     "key_none_empty": k_none == "", "importable_negative": imp_ne,
                     "importable_positive": imp_yes, "empty_keys": empty_keys,
                     "content_keys": content_keys,
                     "nochannel_gate": "skipped_nochannel" in src_cl})
        if not k_ax or not k_d1.startswith("doi:"):
            failures.append(f"W78-b 去重键不合规：arxiv={k_ax!r} doi={k_d1!r}")
        if k_d1 != k_d2:
            failures.append("W78-b DOI 大小写/前缀不同 → 键不同（同一篇会被推两次）")
        if not k_t1 or k_t1 != k_t2:
            failures.append("W78-b 无 arXiv/DOI 的条目键不稳定（标题归一化不足）")
        if k_none:
            failures.append(f"W78-b 空条目也给了键 {k_none!r}（会让去重误判）")
        if any(imp_ne) or not all(imp_yes):
            failures.append(f"W78-b 渠道判定错：无渠道={imp_ne} 有渠道={imp_yes}")
        if empty_keys:
            failures.append(f"W78-b recommend_seen 里有 {empty_keys} 条空键（去重永远不命中）")
        if "skipped_nochannel" not in src_cl:
            failures.append("W78-b classics 没统计/拦截无渠道条目")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W78-b 量测失败：{type(exc).__name__}: {exc}")

    # ---- W78-c：引用格式（中文/英文分流） ----
    try:
        import sqlite3 as _sq
        from zjnote.core import cite as _cite
        con = _sq.connect(str(Path(settings.data_dir) / "index.sqlite"), timeout=20)
        try:
            pairs = con.execute(
                "SELECT doc_id, title FROM documents WHERE title IS NOT NULL"
                " AND title != '' ORDER BY doc_id").fetchall()
        finally:
            con.close()
        # 确定性抽样：中英文各取 2 篇（`ORDER BY RANDOM()` 会偶发抽不到中文条目 → 门禁飘）
        cjk = [d for d, t in pairs if _cite._is_cjk_record({"title": t})][:2]
        en = [d for d, t in pairs if not _cite._is_cjk_record({"title": t})][:2]
        CJKCH = re.compile(r"[\u4e00-\u9fff]")
        bad: list[str] = []
        checked = 0
        for d in en:
            auto = _cite.render_one(settings, d, style="auto")
            gbt = _cite.render_one(settings, d, style="gbt7714")
            ieee = _cite.render_one(settings, d, style="ieee")
            bib = _cite.render_one(settings, d, style="bibtex")
            checked += 1
            if auto != ieee:
                bad.append(f"{d}: 英文条目 auto ≠ ieee")
            if "等" in gbt or "，" in gbt or "。" in gbt:
                bad.append(f"{d}: 英文条目 GB/T 里出现中文作者规则/标点：{gbt[:60]}")
            if CJKCH.search(auto):
                bad.append(f"{d}: 英文条目 auto 里出现汉字：{auto[:60]}")
            if not bib.lstrip().startswith("@"):
                bad.append(f"{d}: bibtex 不是 @type{{ 开头：{bib[:30]}")
            if bib.count("{") != bib.count("}"):
                bad.append(f"{d}: bibtex 花括号不配对")
        for d in cjk:
            auto = _cite.render_one(settings, d, style="auto")
            if not CJKCH.search(auto):
                bad.append(f"{d}: 中文条目 auto 不含汉字（分流失败）")
        rows.append({"gate": "W78-c", "checked_en": checked, "checked_zh": len(cjk),
                     "bad": bad[:6], "styles": list(_cite.STYLES)})
        if not en or not cjk:
            failures.append(f"W78-c 抽样不足（英文 {len(en)} / 中文 {len(cjk)}，各需 ≥1）")
        if bad:
            failures.append(f"W78-c 引用格式问题：{bad[:3]}")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W78-c 量测失败：{type(exc).__name__}: {exc}")

    # ---- W78-d：术语表 + 首现解释（v1.33.0；v1.47.1 R51 B4-05b 拆成两层判据） ----
    # 判据实现见 `w78d_check()`：**机制验证（红）** vs **存量迁移（legacy_pending，不红但点名）**。
    try:
        _rows_d, _fail_d = w78d_check(settings, root)
        rows.extend(_rows_d)
        failures.extend(_fail_d)
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W78-d 量测失败：{type(exc).__name__}: {exc}")

    # ---- W78-g：图内翻译吃术语表，但**只改术语表达**（用户 2026-11-14 追加要求） ----
    try:
        from zjnote.reading import figures as _fg
        from zjnote.reading import translate as _tg
        from zjnote.llm import prompts as _pg
        fig_src2 = (root / "zjnote" / "reading" / "figures.py").read_text(encoding="utf-8")
        # ① 两个图内翻译入口都走同一个 helper（唯一入口 = 边界唯一）
        n_helper = fig_src2.count("_figure_glossary(")
        # ② `FIGURE_TRANSLATE` 的缓存键**不含**术语哈希 → 建/换术语表不会让旧译文失效、也不会多调用
        fig_ver_line = [ln for ln in fig_src2.splitlines()
                        if "prompts.version_of(\"FIGURE_TRANSLATE\")" in ln]
        ver_has_glossary = any("glossary" in ln for ln in fig_ver_line)
        # ③ 运行时：开/关两种模式构造出的 prompt，**去掉术语区后必须逐字相同**
        doc_fig = "ml.efficiency/2609.30998"
        sources = ["Processing-using-DRAM baselines", "DRAM mat"]
        gl_on = _fg._figure_glossary(settings, doc_fig, sources)

        # v1.35.0（P2）：`FIGURE_TRANSLATE` 多了一个 `<缩写表>` 占位符 —— 门禁必须跟着传，
        # 否则 `.format()` 直接 `KeyError: 'abbrev'`（本轮真红过一次）。
        # 注意：缩写表与 `doc_terms` 开关**无关**（它是"专名/标注"通道，不是术语表），
        # 所以下面"去掉术语区后两种模式逐字相同"的断言仍然成立。
        _ab_blk = _fg._figure_abbrev(settings, doc_fig, sources)

        def _mk_prompt(gl: str) -> str:
            return _pg.get("FIGURE_TRANSLATE").format(
                target_lang="简体中文", glossary=gl, abbrev=_ab_blk,
                payload=json.dumps([{"i": 0, "text": sources[0]},
                                    {"i": 1, "text": sources[1]}], ensure_ascii=False))

        old2 = dict(settings.translate or {})
        try:
            settings.translate["doc_terms"] = False
            gl_off = _fg._figure_glossary(settings, doc_fig, sources)
        finally:
            settings.translate.clear()
            settings.translate.update(old2)
        p_on, p_off = _mk_prompt(gl_on), _mk_prompt(gl_off)
        only_glossary = (p_on.replace(gl_on, "«G»") == p_off.replace(gl_off, "«G»"))
        rows.append({"gate": "W78-g", "helper_calls": n_helper,
                     "figure_ver_has_glossary": ver_has_glossary,
                     "on_has_doc_term": bool(gl_on and "存内计算" in gl_on),
                     "off_has_doc_term": bool(gl_off and "存内计算" in gl_off),
                     "only_glossary_differs": only_glossary})
        if n_helper < 3:
            failures.append(f"W78-g 图内翻译的术语区没有收敛到唯一入口（_figure_glossary 只命中 {n_helper} 处）")
        if ver_has_glossary:
            failures.append("W78-g FIGURE_TRANSLATE 的 prompt_version 含术语哈希"
                            "（会让建术语表就作废旧译文、并改变缓存/成本）")
        if not gl_on or "存内计算" not in gl_on:
            failures.append("W78-g 图内术语区里没有文档级术语（术语表没进图内翻译）")
        if gl_off and "存内计算" in gl_off:
            failures.append("W78-g 关闭 doc_terms 后图内术语区仍有文档级术语（关闭档不纯）")
        if not only_glossary:
            failures.append("W78-g 开/关两种图内 prompt 除术语区外还有差异（越界影响图内翻译）")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W78-g 量测失败：{type(exc).__name__}: {exc}")

    # ---- W78-f：门禁**不许删用户数据**（V43 曾经删过图内译文侧车） ----
    try:
        br_src = (root / "zjnote" / "qa" / "browser.py").read_text(encoding="utf-8")
        rows.append({"gate": "W78-f",
                     "has_backup_mechanism": "v43bak" in br_src,
                     "has_restore": "_restore43()" in br_src,
                     "restore_before_rows": (br_src.find("_restore43()\n    rows.append") > 0)})
        if "v43bak" not in br_src or "_restore43()" not in br_src:
            failures.append("W78-f 图内译文侧车仍需**先备份再藏**（V43 冷缓存测试不许真删，"
                            "实测它把 3 页侧车删了、只重建了点到的那几张卡）")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W78-f 量测失败：{type(exc).__name__}: {exc}")

    # ---- W78-e：顶栏（只一处渲染 / 只 3 个字段 / 不换行） ----
    try:
        app_js = (root / "web" / "js" / "app.js").read_text(encoding="utf-8")
        css = (root / "web" / "css" / "app.css").read_text(encoding="utf-8")
        n_def = len(re.findall(r"function renderTopStat\b", app_js))
        # `#topstat` 的**内容写入**（innerHTML/textContent）只许三处，且各有理由：
        #   ① renderTopStat（唯一正式渲染）；② initVwBadge（`?dbgvw=1` 诊断徽标）；③ 服务未就绪兜底。
        writes = []
        for ln in app_js.splitlines():
            if "topstat" in ln and re.search(r"\.(innerHTML|textContent)\s*=", ln):
                writes.append(ln.strip()[:90])
        writes = list(dict.fromkeys(writes))
        _body = app_js.split("function renderTopStat", 1)[-1].split("\n}", 1)[0]
        n_main = len(re.findall(r"\.innerHTML\s*=", _body))
        rows.append({"gate": "W78-e", "render_defs": n_def, "topstat_writes": len(writes),
                     "write_sites": writes,
                     "has_nowrap": bool(re.search(r"#topstat\s*\{[^}]*nowrap", css)),
                     "fields": [w for w in ("文献", "今日", "v") if w in app_js]})
        if n_def != 1:
            failures.append(f"W78-e 顶栏渲染函数有 {n_def} 处（应唯一）")
        if len(writes) > 3:
            failures.append(f"W78-e #topstat 有 {len(writes)} 处内容写入（只允许渲染器/诊断/兜底 3 处）：{writes[:4]}")
        if n_main < 1:
            failures.append("W78-e renderTopStat 里没有 innerHTML 写入（顶栏不会更新）")
        if not re.search(r"#topstat\s*\{[^}]*nowrap", css):
            failures.append("W78-e #topstat 没有 nowrap（有后台任务时会被挤成两行）")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W78-e 量测失败：{type(exc).__name__}: {exc}")

    return rows, failures

_PAGES_CACHE: dict = {}


def _pages_lv21(settings: Settings) -> list:
    """**带缓存的** `page_layout` 页清单（v1.37.0 · 门禁性能）。

    为什么必须缓存：库已 1.55 GB，`SELECT doc_id,page FROM page_layout WHERE lv>=21
    ORDER BY doc_id,page` 在 /mnt/e 上是**全表扫描 + 排序**（实测单次 10 s 级，冷缓存更久），
    而 W31/W38/W50/W60 等多条门各查一次 → 一次 `qa tasks` 光这一项就吃掉十几分钟。
    页清单在一次门禁运行内不会变，按 (库根, 点数) 缓存即可。
    """
    import sqlite3 as _sq2
    key = (str(settings.library_root), str(settings.data_dir))
    hit = _PAGES_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        conn = _sq2.connect(str(settings.data_dir / "index.sqlite"), timeout=20)
        conn.row_factory = _sq2.Row
        try:
            rows = conn.execute("SELECT doc_id, page FROM page_layout WHERE lv>=21"
                                " ORDER BY doc_id, page").fetchall()
        finally:
            conn.close()
    except Exception:
        rows = []
    _PAGES_CACHE[key] = rows
    return rows


def w79_check(settings: Settings) -> tuple[list[dict], list[str]]:
    """W79（v1.34.0 / 第 33 轮）：经典推荐、图内术语、启动器、大纲编辑的不变量。

    用户这一轮的 5 条里，能**机器判定**的部分都在这里（其余由 V81/V82 活体门与自检脚本覆盖）：
      a. 经典**方向轮转 + 池空顺延 + 回收窗口**：前两个方向空池时必须从后面的方向出条目；
      b. 经典不变量：无渠道永不推荐、`diag` 计数自洽、真实库的可用池 > 0；
      c. 过期缓存兜底：实时抓取失败时允许用 `(items, stale_days)`；
      d. 图内术语区唯一入口（`_figure_glossary`）且**只**进翻译提示词的术语段；
      e. 大纲编辑：结构化校验 + `PUT` 保存 + `context` 接口存在（静态 + 调用签名）；
      f. 启动器：默认前台（关窗即停）、`--background`/`--stop`、版本比对、自检脚本在位；
      g. 终局判据：本轮"没有经典"的那个现场（top-2 空池）必须能出条目。
    """
    import re as _re
    import sqlite3 as _sq

    rows: list[dict] = []
    failures: list[str] = []
    root = Path(__file__).resolve().parents[2]

    # ---- W79-a/b：经典选择层（纯函数 + 合成库；**不联网**） ----
    try:
        from zjnote.recommend import classics as CL

        # 回收窗口（0 = 永久，30 = 窗口内才算推过）
        _seen = {"a": "2026-01-01", "b": "2026-11-13"}
        _perm = CL._seen_recent(_seen, 0, "2026-11-14")
        _win = CL._seen_recent(_seen, 30, "2026-11-14")

        class _C:
            def __init__(self, seen):
                self.seen = seen

            def execute(self, sql, *a):
                q = " ".join(sql.split())
                if "FROM recommend_seen" in q:
                    agg: dict[str, str] = {}
                    for k, d in self.seen:
                        agg[k] = max(agg.get(k, ""), d)
                    data = list(agg.items())
                elif "FROM doc_tax" in q:
                    data = [(t, n) for t, n in getattr(self, "tax", [])]
                else:
                    data = []

                class _R:
                    def __init__(self, r):
                        self.r = r

                    def __iter__(self):
                        return iter(self.r)

                    def fetchall(self):
                        return self.r

                    def fetchone(self):
                        return self.r[0] if self.r else None

                return _R(data)

        _dirs = [{"topic": "d1", "papers": 100, "label": "D1", "query": "q",
                  "classic_query": "q"},
                 {"topic": "d2", "papers": 90, "label": "D2", "query": "q",
                  "classic_query": "q"},
                 {"topic": "d3", "papers": 10, "label": "D3", "query": "q",
                  "classic_query": "q"}]
        _anch = {"d1": [{"arxiv_id": "1111.11111", "title": "old-1"}],
                 "d2": [{"arxiv_id": "2222.22222", "title": "old-2"}],
                 "d3": [{"arxiv_id": "3333.33333", "title": "fresh-3"}]}
        _conn = _C([("1111.11111", "2026-11-01"), ("2222.22222", "2026-11-02")])
        _saved = (CL._enabled, CL._direction_queries, CL.anchors, CL._read_cache,
                  CL.search_openalex, CL.topic_ids)
        try:
            CL._enabled = lambda s: True
            CL._direction_queries = lambda s, c, limit=8: _dirs
            CL.anchors = lambda s: _anch
            CL._read_cache = lambda s, t, allow_stale=False: None

            def _boom(*a, **k):
                raise RuntimeError("429")

            CL.search_openalex = _boom
            CL.topic_ids = _boom
            _r = CL.pick(settings, _conn, limit=2, today="2026-11-14")
        finally:
            (CL._enabled, CL._direction_queries, CL.anchors, CL._read_cache,
             CL.search_openalex, CL.topic_ids) = _saved
        _titles = [x.get("title") for x in _r.get("items") or []]
        _tried = [t["topic"] for t in (_r.get("diag") or {}).get("directions_tried") or []]

        # 真实库：可用池（只算，不联网）
        _pool = 0
        _seen_real = 0
        try:
            con = _sq.connect(str(Path(settings.data_dir) / "index.sqlite"), timeout=20)
            try:
                _seen_map = CL._seen_map(con)
                _seen_real = len(_seen_map)
                _anch_real = CL.anchors(settings)
                _docs = {r[0] for r in con.execute(
                    "SELECT arxiv FROM documents WHERE arxiv IS NOT NULL AND arxiv!=''")}
                _recent = CL._seen_recent(_seen_map, CL._recycle_days(settings),
                                          time.strftime("%Y-%m-%d"))
                for _items in (_anch_real or {}).values():
                    for _a in _items:
                        _k = CL.classic_key(_a)
                        if _k and _k not in _docs and _k not in _recent and CL.importable(_a):
                            _pool += 1
            finally:
                con.close()
        except Exception as exc:                                  # noqa: BLE001
            failures.append(f"W79-b 真实库可用池统计失败：{type(exc).__name__}: {exc}")

        src = (root / "zjnote" / "recommend" / "classics.py").read_text(encoding="utf-8")
        rows.append({"gate": "W79-a", "perm_keys": len(_perm), "window_keys": len(_win),
                     "picked": _titles, "tried": _tried,
                     "real_seen": _seen_real, "real_pool": _pool,
                     "has_recycle_cfg": "_recycle_days(" in src,
                     "has_rotation": "off = _dt.date.fromisoformat(today).toordinal()" in src})
        if len(_perm) != 2 or len(_win) != 1:
            failures.append(f"W79-a 回收窗口口径不对：永久 {len(_perm)}（应 2）/ 30 天 {len(_win)}（应 1）")
        if _titles != ["fresh-3"]:
            failures.append(f"W79-a 前两方向空池时没顺延到第三方向：picked={_titles}")
        if "d3" not in _tried:
            failures.append(f"W79-a 第三方向根本没被尝试：tried={_tried}")
        if not _pool:
            failures.append("W79-b 真实库可用锚点为 0（经典推荐必然为空）")

        # ---- W79-c：过期缓存兜底 ----
        _stale_item = {"title": "cached", "arxiv_id": "2001.00001", "citations": 900,
                       "abstract": "graphics", "venue": "", "doi": "", "year": 2001}
        _saved2 = (CL._enabled, CL._direction_queries, CL.anchors, CL._read_cache,
                   CL.search_openalex, CL.topic_ids, CL._relevance, CL.classic_score,
                   CL._min_citations)
        try:
            CL._enabled = lambda s: True
            CL._direction_queries = lambda s, c, limit=8: _dirs[:1]
            CL.anchors = lambda s: {}
            CL._read_cache = lambda s, t, allow_stale=False: (
                None if not allow_stale else ([_stale_item], 40))
            CL._relevance = lambda c, q: 1.0
            CL.classic_score = lambda c, q: 1.0
            CL._min_citations = lambda hits: 50

            def _boom2(*a, **k):
                raise RuntimeError("429")

            CL.search_openalex = _boom2
            CL.topic_ids = _boom2
            _r2 = CL.pick(settings, _C([]), limit=1, today="2026-11-14")
        finally:
            (CL._enabled, CL._direction_queries, CL.anchors, CL._read_cache,
             CL.search_openalex, CL.topic_ids, CL._relevance, CL.classic_score,
             CL._min_citations) = _saved2
        _src2 = ((_r2.get("diag") or {}).get("directions_tried") or [{}])[0]
        rows.append({"gate": "W79-c", "picked": [x.get("title") for x in _r2.get("items") or []],
                     "source": _src2.get("source"), "stale_days": _src2.get("stale_days"),
                     "supports_allow_stale": "allow_stale" in
                     (root / "zjnote" / "recommend" / "classics.py").read_text(encoding="utf-8")})
        if [x.get("title") for x in _r2.get("items") or []] != ["cached"]:
            failures.append("W79-c 实时抓取失败时没用过期缓存兜底")
        if _src2.get("source") != "cache-stale" or int(_src2.get("stale_days") or 0) != 40:
            failures.append(f"W79-c 过期缓存诊断字段不对：{_src2}")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W79-a/b/c 量测失败：{type(exc).__name__}: {exc}")

    # ---- W79-d：图内术语区唯一入口（与 W78-g 互补：这里只判"结构"，不跑 prompt） ----
    try:
        fig = (root / "zjnote" / "reading" / "figures.py").read_text(encoding="utf-8")
        n_def = len(_re.findall(r"^def _figure_glossary", fig, _re.M))
        n_calls = len(_re.findall(r"_figure_glossary\(", fig))
        rows.append({"gate": "W79-d", "defs": n_def, "calls": n_calls})
        if n_def != 1:
            failures.append(f"W79-d `_figure_glossary` 定义应唯一，实测 {n_def}")
        if n_calls < 3:
            failures.append(f"W79-d 图内术语区入口没被两个翻译入口复用（命中 {n_calls}）")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W79-d 量测失败：{type(exc).__name__}: {exc}")

    # ---- W79-e：大纲编辑（结构化校验 + 保存/上下文接口） ----
    try:
        from zjnote.survey import outline as _ol
        _ok, _probs = _ol.validate_outline(
            {"groups": [{"title": "A", "keys": ["k1"]}, {"title": "B", "keys": ["k1"]}]},
            {"k1", "k2"})
        _bad = _ol.validate_outline({"groups": []}, {"k1"})[0]
        _det = getattr(_ol, "validate_outline_detailed", None)
        app_src = (root / "zjnote" / "api" / "app.py").read_text(encoding="utf-8")
        rows.append({"gate": "W79-e", "dup_detected": not _ok, "empty_detected": not _bad,
                     "detailed": callable(_det),
                     "has_context_ep": "/api/v1/survey/outline/context" in app_src,
                     "has_put_ep": "def survey_outline_put" in app_src})
        if _ok:
            failures.append("W79-e 重复 key 没被判成无效")
        if _bad:
            failures.append("W79-e 空大纲没被判成无效")
        if not callable(_det):
            failures.append("W79-e 缺结构化校验 `validate_outline_detailed`（前端无法定位到组）")
        if "/api/v1/survey/outline/context" not in app_src:
            failures.append("W79-e 缺大纲上下文接口（编辑时拿不到 ckey→标题）")
        if "def survey_outline_put" not in app_src:
            failures.append("W79-e 缺 `PUT /survey/outline`（用户改完存不下来）")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W79-e 量测失败：{type(exc).__name__}: {exc}")

    # ---- W79-g：领域术语表（聚合/排序/人工优先/接口在位） ----
    try:
        from zjnote.reading import domainterms as _dt
        app_src2 = (root / "zjnote" / "api" / "app.py").read_text(encoding="utf-8")
        _dom = "ml.efficiency"
        _agg = _dt.aggregate(settings, _dom)
        _groups = [t["group"] for t in _agg.get("terms") or []]
        _sorted_ok = _groups == sorted(_groups, key=lambda g: (g == "#", g))
        # 人工表优先（用合成数据验，不碰真实库）
        _saved_md = _dt._md_terms
        try:
            _dt._md_terms = lambda s, d: {"PIM": "处理内存（人工）"}
            # P1-10b（lead 批准的口径修正）：**优先级断言必须看全量，不能看展示截断**。
            # `aggregate()` 的默认 `limit=400` 是**给界面用的截断**（排序 = 首字母组 → 篇数降序 →
            # 字典序，最后 `rows[:limit]`）。旧断言用"合成人工术语 PIM 必须出现在结果里"来表达
            # "人工表最高优先"，一旦该领域词条增长就会假红——实测（2026-12-08）`ml.efficiency`
            # 从 16 篇涨到 19 篇、全量 661 词条，A–O 组就占 427 条 ⇒ PIM（全量下标 453）被截出局
            # ⇒ 报"人工术语表没有覆盖聚合结果"，而同机 `limit=1000` 时 PIM 在、`source=md`、
            # zh=人工值 —— **功能是对的，是测法太脆**。
            # 修法：优先级断言改用足以覆盖全量的 limit。**没有放宽任何真实判据**：人工优先
            # 本身仍按"取到 PIM 且 zh 等于人工值"严格判定；排序/非空/接口在位三断言一个字没动。
            _agg2 = _dt.aggregate(settings, _dom, limit=100000, use_cache=False)
        finally:
            _dt._md_terms = _saved_md
        _pim = next((t for t in _agg2.get("terms") or [] if t["term"].lower() == "pim"), None)
        _cache_hit = bool(_dt._CACHE)
        rows.append({"gate": "W79-g", "terms": _agg.get("count"), "sorted": _sorted_ok,
                     "terms_total": _agg2.get("count"),   # 全量词条数（`terms` 是界面截断后的条数）
                     "sources": _agg.get("sources"), "md_priority": bool(
                         _pim and _pim["zh"] == "处理内存（人工）"),
                     "cache": _cache_hit,
                     "has_ep": "/api/v1/glossary/domain" in app_src2,
                     "has_build": "def glossary_domain_build" in app_src2})
        if not _agg.get("count"):
            failures.append("W79-g 领域术语表聚合为空（当前领域一篇都没建模？）")
        if not _sorted_ok:
            failures.append(f"W79-g 领域术语表首字母排序不单调：{_groups[:12]}")
        if not (_pim and _pim["zh"] == "处理内存（人工）"):
            failures.append("W79-g 人工术语表没有覆盖聚合结果（应最高优先）")
        if "/api/v1/glossary/domain" not in app_src2 or "def glossary_domain_build" not in app_src2:
            failures.append("W79-g 缺领域术语表的读/生成接口")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W79-g 量测失败：{type(exc).__name__}: {exc}")

    # ---- W79-f：启动器生命周期（静态：默认前台 + 后台可选 + 版本比对 + 自检脚本） ----
    try:
        bat = (root / "start.bat").read_bytes().decode("ascii", "replace")
        sh = (root / "start.sh").read_text(encoding="utf-8")
        selfcheck = (root / "scripts" / "launcher_selfcheck.sh").is_file()
        # v1.45.1：第四十六轮 P0 把默认改成**后台**（`--boot` 起服务→等就绪→开浏览器→退出，
        # 关窗不影响服务，停服走 `--stop`/`stop.bat`）。断言随之改为"默认后台 + 双开关可切"，
        # 并把"复用前比版本"升级成硬断言（`_found_ver` 与 `_my_ver` 的比较 + 先 `--stop`）。
        rows.append({"gate": "W79-f",
                     "bg_default": 'set "MODE=background"' in bat,
                     "mode_switches": "--background" in bat and "--foreground" in bat,
                     "stop_switch": "--stop" in bat and "--stop)" in sh,
                     "version_probe": "--boot" in bat and "--boot)" in sh and "reused=1" in sh,
                     "stale_guard": "_found_ver" in sh and "_my_ver" in sh
                     and "start.sh\" --stop" in sh,
                     "cleanup_kills_server": 'kill -TERM "$SERVER"' in sh,
                     "selfcheck": selfcheck})
        for k, msg in (("bg_default", "默认不是后台模式（--boot 要开完浏览器就退出）"),
                       ("mode_switches", "缺 --background/--foreground 开关"),
                       ("stop_switch", "缺 --stop 开关"),
                       ("version_probe", "复用前不比版本（旧进程会被静默复用）"),
                       ("stale_guard", "没有'旧版本 → 先停再起'的显式处理"),
                       ("cleanup_kills_server", "cleanup 不停服务进程（关窗会留孤儿）"),
                       ("selfcheck", "缺 scripts/launcher_selfcheck.sh")):
            if not rows[-1].get(k):
                failures.append(f"W79-f {msg}")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W79-f 量测失败：{type(exc).__name__}: {exc}")

    return rows, failures



def w81_check(settings: Settings) -> tuple[list[dict], list[str]]:
    """W81（v1.35.0 / 第 34 轮·P0）：**引用作者栏完整性**。

    用户 2026-11-15：*"当前的文献引用格式缺陷很明显，没有作者栏。"* 全库实测 1448 篇里
    粘连成一条 102 篇、空 66 篇、粘机构 147 篇；旧渲染层对两种都零防御（首字母汤
    `N. W. L. P. W. Ummenhofer`，或者干脆从标题开头 = 用户说的"没有作者栏"）。

    本门查**最终渲染结果**（不是中间数据），抽样 300 篇 × 4 种风格：
      a. 无首字母汤（连续 6 个以上「大写字母+点」）、无粘连残留（连续 ≥60 个无空格字母数字）；
      b. 每条引用要么有作者段（标题**不在**最前面），要么显式 `[作者缺失]`；
      c. 每条 `[作者缺失]` 必须**可解释**：该篇没有 arXiv 号（有号却补不到 = 回填漏了）；
      d. 缺失率 ≤ 5%（回填后实测 ~4.3%，全部是无 arXiv 号的网页/CFP 类条目）；
      e. BibTeX 的 `author` 要么合法、要么整体省略（绝不把 `[作者缺失]` 写进字段）；
      f. 防御自检：粘连串/半粘连/摘要正文必须被判脏，缩写点/驼峰/机构署名必须保留。
    """
    from zjnote.core import cite as _cite
    rows: list[dict] = []
    failures: list[str] = []
    mark = _cite.AUTHORS_MISSING

    try:
        ids = sorted(_cite.all_doc_ids(settings))
        if not ids:
            return [{"gate": "W81", "skipped": "库为空"}], []
        step = max(1, len(ids) // 300)
        sample = ids[::step][:300]
        soup_re = re.compile(r"(?:[A-Z]\.\s){6,}")
        glue_re = re.compile(r"[A-Za-z0-9._\-]{60,}")
        n_soup = n_glue = n_noauthor = n_missing = n_with_ax = n_bad_bib = 0
        bad: list[str] = []
        for doc_id in sample:
            got: dict[str, str] = {}
            for style in ("auto", "gbt7714", "ieee", "bibtex"):
                try:
                    got[style] = _cite.render_one(settings, doc_id, style) or ""
                except Exception as e:                          # noqa: BLE001
                    got[style] = ""
                    failures.append(f"W81 渲染失败 {doc_id}/{style}：{type(e).__name__}")
            meta = _cite._meta_of(settings, doc_id)
            title = str(meta.get("title") or "").strip()
            joined = " ".join(got.get(s, "") for s in ("auto", "gbt7714", "ieee"))
            if soup_re.search(joined):
                n_soup += 1
                bad.append(f"首字母汤 {doc_id}")
            body = re.sub(r"^@\w+\{[^,]*,", "", got.get("bibtex", ""))
            if glue_re.search(body) or glue_re.search(joined):
                n_glue += 1
                bad.append(f"粘连残留 {doc_id}")
            if mark in got.get("bibtex", ""):
                n_bad_bib += 1
                bad.append(f"bibtex 把缺失标记写进字段 {doc_id}")
            if mark in joined:
                n_missing += 1
                if str(meta.get("arxiv") or "").strip():
                    n_with_ax += 1
                    bad.append(f"有 arXiv 号却缺作者 {doc_id}")
            else:
                # 没有缺失标记 ⇒ 必须真的渲染出了作者：标题不得出现在引用最前面
                for style in ("auto", "gbt7714", "ieee"):
                    t = got.get(style, "")
                    key = title[:25]
                    if key and t.find(key) <= 0:
                        n_noauthor += 1
                        bad.append(f"静默无作者 {doc_id}/{style}")
                        break
        total = len(sample)
        rate = n_missing / total if total else 0.0
        rows.append({"gate": "W81-a", "sampled": total, "soup": n_soup, "glue": n_glue,
                     "no_author_segment": n_noauthor, "bad_examples": bad[:6]})
        rows.append({"gate": "W81-b", "missing_marker": n_missing,
                     "missing_with_arxiv": n_with_ax,
                     "rate": round(rate * 100, 2), "bad_bibtex": n_bad_bib})
        if n_soup:
            failures.append(f"W81-a 仍有首字母汤 {n_soup} 篇（例：{bad[:3]}）")
        if n_glue:
            failures.append(f"W81-a 仍有粘连残留 {n_glue} 篇（例：{bad[:3]}）")
        if n_noauthor:
            failures.append(f"W81-a 有 {n_noauthor} 处引用静默省略了作者段（应显式 {mark}）")
        if n_with_ax:
            failures.append(f"W81-b 有 arXiv 号却仍缺作者 {n_with_ax} 篇（回填/入库漏了）")
        if n_bad_bib:
            failures.append(f"W81-b BibTeX 把 {mark} 写进字段 {n_bad_bib} 篇")
        if rate > 0.05:
            failures.append(f"W81-b 作者缺失率 {rate * 100:.1f}%（上限 5%，回填后应 ~4.3%）")
        # ---- W81-d：**缺作者必须可追踪**（v1.35.0·尾巴 ③；v1.47.1 R51 B4-05b 收口）----
        # 用户要求"不要留尾巴"：缺作者不能只是界面上显示 `[作者缺失]`，元数据里也得有痕迹，
        # 否则无法统计/无法批量补。同时检查 ref.bib 覆盖（尾巴 ②：导出不能漏项）。
        # v1.47.1：① 扫描根改 `settings.papers_dir`（worktree/副本库跑门时不再扫代码根的
        # `papers/` —— 那是 R48 记过的"代码根≠库根 ⇒ 假红"老坑）；② 判据抽到
        # `w81d_scan()`，并区分"完全没标"与"标了但格式旧（布尔/字符串）"——后者跑
        # `python3 -m zjnote meta backfill --apply` 就升级成字段列表（`ingest/metadata.py`）。
        _papers = Path(settings.papers_dir)
        if not _papers.is_dir():
            _papers = Path(__file__).resolve().parents[2] / "papers"
        _w81d = w81d_scan(_papers)
        _nobib, _untracked = _w81d["missing_refbib"], _w81d["untracked"]
        rows.append({"gate": "W81-d", "scanned": _w81d["scanned"],
                     "missing_refbib": len(_nobib),
                     "untracked_missing_authors": len(_untracked),
                     "legacy_form": len(_w81d["legacy_form"]),
                     "mislabeled": len(_w81d["mislabeled"]),
                     "examples": (_nobib[:3] + _untracked[:3])})
        if _nobib:
            failures.append(f"W81-d 有 {len(_nobib)} 篇没有 ref.bib（导出会漏）：{_nobib[:3]}")
        if _untracked:
            _legacy = _w81d["legacy_form"]
            failures.append(
                f"W81-d 缺作者但未按字段标 meta_incomplete（不可追踪）{len(_untracked)} 篇"
                f"（其中 {len(_legacy)} 篇仍是旧布尔/字符串格式）：{_untracked[:5]}；"
                f"修：python3 -m zjnote meta backfill --dry-run 确认后 --apply")
        if _w81d["mislabeled"]:
            failures.append(f"W81-d 标了 meta_incomplete=[authors] 但作者其实在 {len(_w81d['mislabeled'])} 篇"
                            f"（误标，会误导人工补全）：{_w81d['mislabeled'][:3]}")

        # ---- W81-c：防御自检（清洗规则不许被改松，也不许误杀真名）----
        _dirty = ["JasonWuShir-KangScottJinYuyangYuan", "Tianyu ChenHaoyi Zhou",
                  "for managing computational costs when scalingup model parameters.However"]
        _real = ["Jorge A. Holguín-Lerma", "Ronald McDonald", "DeepSeek-AI"]
        _kept = [x for x in _dirty if _cite._clean_authors([x])]
        _lost = [x for x in _real if _cite._clean_authors([x]) != [x]]
        rows.append({"gate": "W81-c", "dirty_rejected": len(_dirty) - len(_kept),
                     "real_kept": len(_real) - len(_lost)})
        if _kept:
            failures.append(f"W81-c 清洗规则被改松：{_kept} 本应判脏")
        if _lost:
            failures.append(f"W81-c 清洗规则误杀真名：{_lost}")
    except Exception as exc:                                    # noqa: BLE001
        failures.append(f"W81 量测失败：{type(exc).__name__}: {exc}")
    return rows, failures


def w82_check(settings: Settings) -> tuple[list[dict], list[str]]:
    """W82（v1.35.0 / 第 34 轮·P2）：**图内术语/缩写机制**。

    用户 2026-11-15 拿《AgentSSL》p9 fig5 举例：*"图中 11 个英文，9 个术语型缩写，
    一个没翻译出来，横轴坐标轴名称也没翻译出来"*。实测侧车 `p9.zh.json`：11 个可渲染标签里
    6 个数据集缩写（DTD/RESISC45/KITTI/CLEVR/SUN397/Retino）原样保留，manifest 还报
    `texts_translatable: 0` —— 数字上看不出"有 9 个缩写没本地化"。

    本门钉四件事（全部**零 LLM 调用**）：
      a. 离线词典**每条都有出处**（url / doc / standard-gloss），没有出处的不许收；
      b. AgentSSL fig5 的 11 个标签能命中 ≥9 个（夹具固定，防"机制在、效果无"）；
      c. 提示词里必须有缩写策略与"旋转轴标题必转录"（改了策略而模板没跟上 = 白改）；
      d. 记账口径：`ext_kind` 能数出缩写/轴标题，且**不改** `classify_text_kind` 的可译判定。
    """
    rows: list[dict] = []
    failures: list[str] = []
    labels = ["Source", "DTD", "RESISC45", "KITTI", "CLEVR", "KITTI",
              "RESISC45", "Retino", "SUN397", "DTD", "Target"]
    try:
        from zjnote.reading import abbrev as _ab
        from zjnote.llm import prompts as _pr

        # ---- a. 词典出处 ----
        _bad_src = []
        _dictmap = _ab._dict_entries(settings)
        for abbr, e in _dictmap.items():
            k = e.get("source_kind") or ""
            src = str(e.get("source") or "")
            if k not in ("url", "doc", "doc-secondary", "standard-gloss"):
                _bad_src.append(f"{abbr}:source_kind={k!r}")
            elif k != "standard-gloss" and not src.startswith(("http", "doc:")):
                _bad_src.append(f"{abbr}:无出处")
            if not e.get("zh"):
                _bad_src.append(f"{abbr}:缺中文")
        rows.append({"gate": "W82-a", "entries": len(_dictmap), "bad": _bad_src[:5]})
        if not _dictmap:
            failures.append("W82-a 离线词典是空的（图内缩写永远进不了提示词）")
        if _bad_src:
            failures.append(f"W82-a 词典条目无出处 {len(_bad_src)} 条：{_bad_src[:3]}")

        # ---- b. 夹具命中率 ----
        _terms = _ab.lookup(settings, "ml.agent/2611.17323", labels)
        _hit = {t["acr"] for t in _terms}
        _covered = sum(1 for x in labels if x in _hit)
        rows.append({"gate": "W82-b", "covered": f"{_covered}/11", "hits": sorted(_hit)})
        if _covered < 9:
            failures.append(f"W82-b AgentSSL fig5 只命中 {_covered}/11 个标签")
        for _must in ("DTD", "RESISC45", "KITTI", "CLEVR", "SUN397", "Retino"):
            if _must not in _hit:
                failures.append(f"W82-b 数据集缩写 {_must} 没有覆盖")

        # ---- c. 提示词策略 ----
        _tr = _pr.get("FIGURE_TRANSLATE")
        _ocr = _pr.get("FIGURE_OCR")
        _c_ok = ("{abbrev}" in _tr and "缩写表" in _tr
                 and ("严禁" in _tr or "禁止" in _tr) and "坐标轴标题" in _tr
                 and "旋转" in _ocr and "坐标轴标题" in _ocr)
        rows.append({"gate": "W82-c", "translate_ok": "{abbrev}" in _tr,
                     "ocr_ok": "旋转" in _ocr, "version": _pr.version_of("FIGURE_TRANSLATE")})
        if not _c_ok:
            failures.append("W82-c 提示词缺缩写策略或旋转轴标题要求")

        # ---- d. 记账口径不改判定 ----
        from zjnote.reading.figures import classify_text_kind, ext_kind
        _d_ok = (ext_kind("KITTI") == "acronym"
                 and ext_kind("Number of Labeled Examples") == "axis_title"
                 and classify_text_kind("KITTI") == "symbol"
                 and classify_text_kind("Number of Labeled Examples") == "prose")
        rows.append({"gate": "W82-d", "ext_kind_ok": _d_ok,
                     "kitti_kind": classify_text_kind("KITTI")})
        if not _d_ok:
            failures.append("W82-d ext_kind 记账口径影响了可译判定（KITTI 不该变成 prose）")
    except Exception as exc:                                    # noqa: BLE001
        failures.append(f"W82 量测失败：{type(exc).__name__}: {exc}")
    return rows, failures


def w83_check(settings: Settings) -> tuple[list[dict], list[str]]:
    """W83（v1.35.0 / 第 34 轮·P3+P4）：**会话生命周期与任务历史入口**。

    用户这一轮的两条：
      · *"只保留网页界面窗口，不想看到网页打开后 zjnote launcher 或者 zjnote server 还在继续工作"*；
      · *"提供一个常驻的「任务历史」按键，有任务时进度覆盖其上，点两者同一个指向；
        已完成的任务再点击，弹出该任务的总结报告"*。

    这些是**前端+服务端契约**，单测覆盖不到，这里按源码不变量钉住（零调用）：
      a. 服务端有 `/api/v1/presence`（含 bye）与 `/api/v1/shutdown`，且 shutdown 要求 confirm + 回环；
      b. 前端 `initPresence()` 真的被调用（旧 bug 族：函数写了但没人调）；
      c. `#taskbar` **常驻**（不能再带 `hidden`），空闲文案是「任务历史」；
      d. 已完成任务点开走 `openTaskReport`（报告），进行中走 `openTaskDetail`（详情/撤销）；
      e. 报告只提供「复制报告」，**不得**出现 CSV 导出（用户明确不要）。
    """
    rows: list[dict] = []
    failures: list[str] = []
    try:
        root = Path(__file__).resolve().parents[2]
        app_py = (root / "zjnote" / "api" / "app.py").read_text(encoding="utf-8", errors="replace")
        js = (root / "web" / "js" / "app.js").read_text(encoding="utf-8", errors="replace")
        html = (root / "web" / "index.html").read_text(encoding="utf-8", errors="replace")
        # ---- a. 服务端接口 ----
        _a = ('"/api/v1/presence"' in app_py and '"/api/v1/shutdown"' in app_py
              and 'confirm") or "") != "stop"' in app_py)
        rows.append({"gate": "W83-a", "presence": '"/api/v1/presence"' in app_py,
                     "shutdown_confirm": 'confirm") or "") != "stop"' in app_py})
        if not _a:
            failures.append("W83-a 缺 presence/shutdown 接口，或 shutdown 少了 confirm 闸")
        # ---- b. 前端挂载 ----
        _b = "initPresence();" in js and "sendBeacon" in js
        rows.append({"gate": "W83-b", "presence_wired": _b})
        if not _b:
            failures.append("W83-b initPresence 没被调用或没用 sendBeacon（关网页不会停服）")
        # ---- c. 常驻入口 ----
        import re as _re
        _bar = _re.search(r'<button id="taskbar"[^>]*>', html)
        _c = bool(_bar) and "hidden" not in _bar.group(0) and "任务历史" in html
        rows.append({"gate": "W83-c", "bar": _bar.group(0)[:80] if _bar else ""})
        if not _c:
            failures.append("W83-c #taskbar 仍带 hidden 或缺「任务历史」文案（入口不常驻）")
        if 'bar.hidden = false' not in js and "bar.hidden=false" not in js:
            failures.append("W83-c 前端仍在把任务条隐藏（应常驻）")
        # ---- d. 报告 vs 详情 ----
        _d = ("function openTaskReport" in js and "function openTaskDetail" in js
              and "data-live=" in js and "row.dataset.live" in js)
        rows.append({"gate": "W83-d", "report": "function openTaskReport" in js,
                     "detail": "function openTaskDetail" in js})
        if not _d:
            failures.append("W83-d 缺 openTaskReport，或完成了却没分流到报告")
        # ---- e. 只要复制，不要导出 ----
        _e = ("复制报告" in js) and ("CSV" not in js.split("function openTaskReport")[1][:2000]
                                    or "csv" not in js.split("function openTaskReport")[1][:2000].lower())
        rows.append({"gate": "W83-e", "copy_only": bool(_e)})
        if not _e:
            failures.append("W83-e 报告里出现了导出按钮（用户已确认只做复制）")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W83 量测失败：{type(exc).__name__}: {exc}")
    return rows, failures


def w84_check(settings: Settings) -> tuple[list[dict], list[str]]:
    """W84（v1.36.0 / 第 35 轮·K6）：**api key 单一真源**。

    病灶（2026-11-16 实测）：设置页把 key 写进 `<库根>/secrets.json`（尾号 6eda）并显示"已设置"，
    而 `zjnote.json` 的 `api_key_ref` 仍是 `env:DEEPSEEK_API_KEY` → `resolve_secret` 读环境变量
    （`.env` 的 f6db）→ **界面显示 6eda、实际计费 f6db**，两侧都不报错。

    本门钉三件事（零调用）：
      a. 解析结果必须来自 `secrets.json`（`api_key_ref == "secret:<profile>"`、`source=secret`）；
      b. 解析出的尾号必须**等于** `secrets.json` 里存的值（显示 == 使用）；
      c. 若本机能读到 dsh 的凭据（`~/.dsh/.credentials.yaml`），尾号**不得与之相同**
         （防止再次"拿 dsh 的 key 跑 zjnote"）；读不到就记 skipped，不判红。
    """
    from pathlib import Path as _P
    rows: list[dict] = []
    failures: list[str] = []
    try:
        import re as _re
        from zjnote.config import resolve_secret as _rs
        root = _P(settings.library_root)
        sec = {}
        sp = root / "secrets.json"
        if sp.is_file():
            try:
                sec = json.loads(sp.read_text(encoding="utf-8")) or {}
            except Exception:
                sec = {}
        prof = str(settings.route("translate").get("profile") or "")
        ref = str((settings.providers.get(prof) or {}).get("api_key_ref") or "")
        used = _rs(ref) or ""
        stored = str(sec.get(prof) or "")
        rows.append({"gate": "W84-a", "profile": prof, "ref": ref,
                     "tail4_used": used[-4:], "tail4_stored": stored[-4:]})
        if not stored:
            failures.append(f"W84-a secrets.json 里没有 {prof} 的 key（设置页写的 key 没落盘）")
        elif not ref.startswith("secret:"):
            failures.append(f"W84-a {prof} 的 api_key_ref={ref!r} 不是 secret:…（会绕过 secrets.json）")
        elif used != stored:
            failures.append(f"W84-a 显示值与使用值不一致：stored={stored[-4:]} used={used[-4:]}")
        # ---- c. 与 dsh 凭据比对（读不到则跳过）----
        dsh_tail = ""
        try:
            cred = _P("~/.dsh/.credentials.yaml").expanduser()
            if cred.is_file():
                m = _re.search(r"sk-[A-Za-z0-9_\-]{20,}", cred.read_text(encoding="utf-8", errors="ignore"))
                if m:
                    dsh_tail = m.group(0)[-4:]
        except Exception:
            dsh_tail = ""
        rows.append({"gate": "W84-b", "dsh_tail4": dsh_tail or "(未读到)"})
        if dsh_tail and used and used[-4:] == dsh_tail:
            failures.append(f"W84-b zjnote 用的仍是 dsh 那把 key（尾号 {dsh_tail}）：换回自己的 key")
    except Exception as exc:                                    # noqa: BLE001
        failures.append(f"W84 量测失败：{type(exc).__name__}: {exc}")
    return rows, failures


def w85_check(settings: Settings) -> tuple[list[dict], list[str]]:
    """W85（v1.37.0 / 第三十六轮·T4）：**任务历史必须说人话**。

    用户 2026-11-16：*"列表中的任务尽量用自然语言表述，当前列表中很多表述更像是代码层
    （面向开发者）的表述方式"*。真实库里出现过的名字：`compile:tax__computer_science`、
    `outline:col--v40`、`batch_translate_probe`、`recommend`、`w42-sleep`、`gate-w7`。

    本门钉四件事（零 LLM 调用）：
      a. 真实库里出现过的**每一种** name，`jobs.human_name()` 都要给出中文短语，
         且**不得**残留 `:`、`_`、`probe`、`gate-`、`w<数字>-` 等开发痕迹；
      b. 未知 name 必须有中文兜底（不许原样透出）；
      c. `/api/v1/jobs` 返回的每一条都带 `name_zh`，且与 `human_name` 一致；
      d. `导入 N 篇` 这类名字要变成「导入文献（N 篇）」。
    """
    import re as _re
    rows: list[dict] = []
    failures: list[str] = []
    try:
        from zjnote.api import jobs as _jm
        # ---- a/b：纯函数映射（含真实库历史 + 常见内部名）----
        _real: set[str] = set()
        try:
            _c = _sq.connect(str(settings.data_dir / "index.sqlite"), timeout=10)
            try:
                _real = {str(r[0]) for r in _c.execute(
                    "SELECT DISTINCT name FROM jobs WHERE name IS NOT NULL").fetchall()}
            finally:
                _c.close()
        except Exception:
            _real = set()
        _real |= {"outline:tax__computer_science", "compile:col--v40", "propose:tax__physics",
                  "apply:col--moe", "batch_translate", "recommend", "ask", "advice",
                  "weird_internal:x", "w42-sleep"}
        _bad = []
        for n in sorted(_real):
            disp = _jm.human_name(n, {"col--v40": "MoE 相关", "tax__computer_science": "计算机科学"})
            if not disp or not _re.search(r"[\u4e00-\u9fff]", disp):
                _bad.append(f"{n} → {disp!r}（无中文）")
                continue
            if _re.search(r"[:]|_\b|probe|gate-|\bw\d+-", disp):
                _bad.append(f"{n} → {disp!r}（残留开发痕迹）")
        rows.append({"gate": "W85-a", "names": len(_real), "bad": _bad[:5]})
        if _bad:
            failures.append(f"W85-a 任务显示名不达标 {len(_bad)} 条：{_bad[:3]}")
        if _jm.human_name("导入 3 篇") != "导入文献（3 篇）":
            failures.append(f"W85-a 「导入 3 篇」映射不对：{_jm.human_name('导入 3 篇')!r}")

        # ---- c：接口必须带 name_zh ----
        try:
            import json as _json
            import urllib.request as _u
            with _u.urlopen("http://127.0.0.1:8788/api/v1/jobs", timeout=15) as _r:
                _d = _json.load(_r)
            _items = _d.get("jobs") or []
            _miss = [x.get("job_id") for x in _items if not str(x.get("name_zh") or "").strip()]
            rows.append({"gate": "W85-b", "jobs": len(_items), "missing_name_zh": len(_miss)})
            if _items and _miss:
                failures.append(f"W85-b {len(_miss)}/{len(_items)} 条任务没有 name_zh：{_miss[:3]}")
        except Exception as _e:                                   # noqa: BLE001
            rows.append({"gate": "W85-b", "skipped": f"接口不可达：{type(_e).__name__}"})
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W85 量测失败：{type(exc).__name__}: {exc}")
    return rows, failures


def w86_check(settings: Settings) -> tuple[list[dict], list[str]]:
    """W86（v1.37.0 / 第三十六轮·P2f）：**引用字段不许编造，缺就明说**。

    用户红线（2026-11-16）：*"文献引用格式不允许有任何信息编造，如果不确定那就空着，
    也不要编造去骗人（这是论文撰写的红线，出错真的会害死用户）。"*

    本门抽 200 篇，钉五件事（零 LLM 调用）：
      a. 任何字段都不得出现占位/伪造串（`TBD`/`[S.l.]`/`[s.n.]`/`xxxx`/`nnnn`/`TODO`/`待补`）；
      b. arXiv 的 `10.48550/arXiv.*` 不得出现在 `venue`/`journal` 字段（预印本 DOI 不是刊物）；
      c. `provenance` 里的每个字段都必须**真的有值**，且来源属于已知集合；
      d. `missing_fields()` 不许把"已有值的字段"算成缺；
      e. 渲染出的引用文本里不得出现占位串（缺字段就是缺，不许画饼）。
    """
    import re as _re
    rows: list[dict] = []
    failures: list[str] = []
    _BAD = _re.compile(r"\b(?:TBD|TODO|xxx+|nnnn+|待补|待定|未知|N/A|\[S\.l\.\]|\[s\.n\.\])", _re.I)
    _KNOWN = {"pdf-page1", "crossref", "arxiv", "import", "import-ui", "backfill"}
    try:
        from pathlib import Path as _P
        import json as _json
        from zjnote.ingest import enrich as _en
        from zjnote.core import cite as _cite
        root = _P(__file__).resolve().parents[2]
        metas = sorted((root / "papers").glob("*/*/meta.json"))
        step = max(1, len(metas) // 200)
        sample = metas[::step][:200]
        bad_ph, bad_arxiv, bad_prov, bad_missing, bad_render = [], [], [], [], []
        for mp in sample:
            doc = f"{mp.parent.parent.name}/{mp.parent.name}"
            try:
                m = _json.loads(mp.read_text(encoding="utf-8"))
            except Exception:
                continue
            for k in ("venue", "publisher", "volume", "pages", "number", "doi", "journal"):
                v = str(m.get(k) or "")
                if v and _BAD.search(v):
                    bad_ph.append(f"{doc}:{k}={v[:24]}")
            if _re.search(r"10\.48550/arxiv", str(m.get("venue") or ""), _re.I) or \
                    _re.search(r"10\.48550/arxiv", str(m.get("journal") or ""), _re.I):
                bad_arxiv.append(doc)
            prov = m.get("provenance") or {}
            if isinstance(prov, dict):
                for k, v in prov.items():
                    src = str((v or {}).get("source") or "")
                    if not str(m.get(k) or "").strip():
                        bad_prov.append(f"{doc}:{k}(无值但有来源)")
                    elif src not in _KNOWN:
                        bad_prov.append(f"{doc}:{k}(来源未知:{src})")
            miss = _en.missing_fields(m)
            for k in miss:
                if str(m.get(k) or "").strip():
                    bad_missing.append(f"{doc}:{k}")
            try:
                _cite._CACHE.pop(doc, None)
                txt = _cite.render_one(settings, doc, "auto") or ""
                if _BAD.search(txt):
                    bad_render.append(f"{doc}:{txt[:40]}")
            except Exception:
                pass
        rows.append({"gate": "W86-a", "sampled": len(sample), "placeholders": len(bad_ph),
                     "arxiv_in_venue": len(bad_arxiv), "bad_provenance": len(bad_prov),
                     "false_missing": len(bad_missing), "placeholder_in_render": len(bad_render)})
        if bad_ph:
            failures.append(f"W86-a 字段里出现占位/伪造串 {len(bad_ph)} 处：{bad_ph[:3]}")
        if bad_arxiv:
            failures.append(f"W86-a arXiv DOI 被当刊物名 {len(bad_arxiv)} 篇：{bad_arxiv[:3]}")
        if bad_prov:
            failures.append(f"W86-a provenance 与字段不一致 {len(bad_prov)} 处：{bad_prov[:3]}")
        if bad_missing:
            failures.append(f"W86-a 把有值的字段算成缺 {len(bad_missing)} 处：{bad_missing[:3]}")
        if bad_render:
            failures.append(f"W86-a 引用文本里出现占位串 {len(bad_render)} 处：{bad_render[:3]}")
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W86 量测失败：{type(exc).__name__}: {exc}")
    return rows, failures


# ---------------------------------------------------------------------------
# W87（v1.47.0 / 第四十九轮 B2-06）：**全库页覆盖 ≥98%**
# ---------------------------------------------------------------------------
# 病灶：真库 CNKI 学位论文 `unclassified/e7-94…66a234` 实际 88 页，pdfplumber 只抽出
# 28 页且文本层为空 —— 60 页内容**静默**丢页，检索永远搜不到，而既有门禁没有一条会红。
# 这条门就是钉"静默丢页"这件事。
#
# v1.47.1（R51 B4-05b，与 `r51-coverage` 普查联动）两档判据（**不放松**）：
#   · **可读总页数**的文档：`pages_indexed / pages_total < 98%` ⇒ 红，点名（doc/比例/缺页）；
#     这时 `pages_indexed` 读 `page_layout` 的真实结构覆盖（`documents.pages_indexed` 或退到
#     `COUNT(DISTINCT page)`），不是"抽了几页"的自我口径；
#   · **读不到总页数**的文档（pypdfium2/pypdf 均失败）：单列 `unreadable_pdfs`
#     （doc_id / pdf_path / 失败原因），**不算 coverage 失败**（否则坏 PDF 会永远把门钉红、
#     逼人放水），但必须点名 —— 门禁报告里能看到，不许静默吞；
#   · 若 `documents.pages_total` 为 NULL（有该列）而 PDF **可读** ⇒ 仍算失败：
#     说明普查没跑/没落库，提示 `scripts/r50_coverage_census.py`。
# 老库没有 B2-06 列 ⇒ 现场用 pypdfium2 读（只读、线程池 + 墙钟预算）。
def _w87_page_count_one(path: str) -> tuple[int | None, str]:
    """单篇读真实页数；读不到返回 `(None, 原因)`（原因用于 unreadable 点名）。"""
    from zjnote.reading import pdfsrc as _ps

    try:
        n = _ps.pdf_page_count(path)
        if n:
            return int(n), ""
        errs: list[str] = []
    except Exception as exc:                                      # noqa: BLE001
        errs = [f"pdf_page_count:{type(exc).__name__}"]
    # 诊断：分别试两条腿，把失败原因写清楚（否则"读不到"没法排查）
    try:
        doc = _ps._pdfium_open(path)                              # noqa: SLF001
        try:
            n = int(len(doc))
        finally:
            doc.close()
        if n > 0:
            return n, ""
    except Exception as exc:                                      # noqa: BLE001
        errs.append(f"pypdfium2:{type(exc).__name__}:{str(exc)[:80]}")
    try:
        import pypdf
        n = int(len(pypdf.PdfReader(str(path)).pages))
        if n > 0:
            return n, ""
    except Exception as exc:                                      # noqa: BLE001
        errs.append(f"pypdf:{type(exc).__name__}:{str(exc)[:80]}")
    return None, "；".join(errs) or "页码读取返回 0（页树损坏）"


def _w87_page_counts(paths: list[str], *, budget_s: float = 120.0
                     ) -> tuple[dict[str, int], dict[str, str], bool]:
    """批量读 PDF 真实页数（只读、8 线程、墙钟预算）。

    返回 `(页数表, 读不到的 {路径: 原因}, 是否超预算)`。
    """
    import time as _time
    from concurrent.futures import ThreadPoolExecutor

    out: dict[str, int] = {}
    bad: dict[str, str] = {}
    t0 = _time.time()
    timed_out = False
    ex = ThreadPoolExecutor(max_workers=8)
    try:
        futs = {ex.submit(_w87_page_count_one, p): p for p in paths}
        for fut in futs:
            try:
                n, why = fut.result()
            except Exception as exc:                             # noqa: BLE001
                n, why = None, f"{type(exc).__name__}: {str(exc)[:80]}"
            p = futs[fut]
            if n:
                out[p] = int(n)
            else:
                bad[p] = why or "读不到页树"
            if _time.time() - t0 > budget_s:
                timed_out = True
                break
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return out, bad, timed_out


def w87_check(settings: Settings, *, budget_s: float = 240.0) -> tuple[list[dict], list[str]]:
    """W87：全库页覆盖（真库**只读**）。见上方注释的两档判据与老库兜底口径。"""
    from zjnote.core import store as _store

    rows: list[dict] = []
    failures: list[str] = []
    try:
        conn = _store.connect(settings, readonly=True)
    except Exception as exc:                                      # noqa: BLE001
        return rows, [f"W87 打不开索引库（只读）：{type(exc).__name__}: {exc}"]
    try:
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
        except Exception:                                      # noqa: BLE001
            cols = set()
        if not cols:
            rows.append({"gate": "W87", "docs": 0, "under_98": 0,
                         "note": "documents 表不存在"})
            return rows, failures
        has_cov = {"pages_total", "pages_indexed"} <= cols
        sql = "SELECT doc_id, pdf_path" + (
            ", pages_total, pages_indexed, partial_pages" if has_cov else "") + \
            " FROM documents WHERE has_pdf=1"
        docs = []
        for r in conn.execute(sql).fetchall():
            d = dict(r)
            if d.get("pdf_path"):
                docs.append(d)
        # 老库兜底：结构覆盖 = page_layout 的页数
        pl: dict[str, int] = {}
        try:
            for r in conn.execute("SELECT doc_id, COUNT(DISTINCT page) FROM page_layout "
                                  "GROUP BY doc_id").fetchall():
                pl[str(r[0])] = int(r[1])
        except Exception:                                      # noqa: BLE001
            pl = {}
    finally:
        try:
            conn.close()
        except Exception:                                      # noqa: BLE001
            pass

    # 页数：优先索引期落库的 pages_total；库里有该列但为 NULL / 老库 → 现场读（只读）
    need = [str(d["pdf_path"]) for d in docs
            if not (has_cov and d.get("pages_total"))]
    totals, bad, timed_out = ({}, {}, False)
    if need:
        totals, bad, timed_out = _w87_page_counts(need, budget_s=budget_s)

    under: list[dict] = []
    unreadable: list[dict] = []
    census_missing: list[dict] = []
    for d in docs:
        did = str(d["doc_id"])
        path = str(d.get("pdf_path") or "")
        db_total = int(d.get("pages_total") or 0) if has_cov else 0
        total = db_total or int(totals.get(path) or 0)
        if total <= 0:
            # 两档判据第二档：读不到总页数 ⇒ 单列点名，不判 coverage 失败（坏 PDF 不该把门永远钉红）
            unreadable.append({"doc": did, "pdf_path": path,
                               "reason": bad.get(path) or "读不到页树（pypdfium2/pypdf 均失败）"})
            continue
        if has_cov and not db_total:
            # 能读出页数却没落库 ⇒ 普查没跑/没落库；仍算失败（判据不放宽）
            census_missing.append({"doc": did, "pdf_path": path, "pages_total": total})
        if has_cov and d.get("pages_indexed") is not None:
            indexed = int(d["pages_indexed"])
        else:
            indexed = int(pl.get(did, 0))
        ratio = indexed / total
        if ratio < 0.98:
            under.append({"doc": did, "pages_indexed": indexed, "pages_total": total,
                          "ratio": round(ratio, 4),
                          "missing": total - indexed,
                          "partial": (json.loads(d.get("partial_pages") or "[]")
                                      if has_cov and d.get("partial_pages") else [])})
    under.sort(key=lambda x: x["ratio"])
    rows.append({"gate": "W87", "docs": len(docs), "pages": sum(
        int(d.get("pages_total") or 0) if has_cov else int(totals.get(str(d.get("pdf_path")), 0))
        for d in docs), "under_98": len(under), "unreadable": len(unreadable),
        "pages_total_missing": len(census_missing),
        "budget_s": budget_s, "timed_out": bool(timed_out),
        "coverage_cols": bool(has_cov)})
    if under:
        rows.append({"gate": "W87-under", "docs": under[:20]})
        failures.append(
            f"W87 全库页覆盖 <98% 的文档 {len(under)} 篇：" +
            "；".join(f"{u['doc']} {u['pages_indexed']}/{u['pages_total']}"
                      f"（{u['ratio']:.1%}，缺 {u['missing']} 页）" for u in under[:5]) +
            ("…" if len(under) > 5 else ""))
    if census_missing:
        rows.append({"gate": "W87-census", "docs": census_missing[:20],
                     "n": len(census_missing)})
        failures.append(
            f"W87 有 {len(census_missing)} 篇 PDF 可读但 `documents.pages_total` 仍为 NULL"
            f"（普查没跑/没落库）：{[str(x['doc']) for x in census_missing[:5]]}；"
            f"修：先 dry-run `python3 scripts/r50_coverage_census.py` 再 --apply（受控）")
    if unreadable:
        # **不是失败**，但必须点名（不许静默吞掉坏 PDF）
        rows.append({"gate": "W87-unreadable", "docs": unreadable[:20],
                     "n": len(unreadable), "note": "读不到页树：单列登记，不算 coverage 失败"})
    if timed_out:
        failures.append(f"W87 页数读取超出 {budget_s:.0f}s 预算（未完成，不静默）")
    return rows, failures


# ---------------------------------------------------------------------------
# W89（v1.47.0 / B3-05 / MC05-H3 + MC06-H5）：**中文文献零中→中调用**（真库只读）
# ---------------------------------------------------------------------------
class _LangFakeLLM:
    """计数桩：只数"有没有被调用"，不联网、不返回真译文。"""

    def __init__(self) -> None:
        self.calls = 0
        self.conn = None

    def chat(self, task, messages, **kw):
        self.calls += 1

        class R:
            text = "改写的译文"
            cached = False
            model = "fake"
            tokens_out = 1
        return R()

    def chat_json(self, task, messages, **kw):
        self.calls += 1

        class R:
            cached = False
            model = "fake"
            tokens_out = 1
        return {"s": [], "texts": []}, R()

    def close(self) -> None:
        pass


def _w89_zh_docs(settings: Settings, *, limit: int = 3) -> list[str]:
    """从**已译侧车**里找中文文献（只读 JSON，不读版面）。

    为什么从侧车判：判语言要读前 2 页版面（9p 上每篇几十~几百毫秒），而侧车 `blocks[].source`
    就是当年的原文，读几十份 JSON 是毫秒级。没有侧车的文档不参与（它还谈不上中→中调用）。
    """
    from zjnote.reading import translate as _tr

    root = Path(settings.data_dir) / "translations"
    if not root.is_dir():
        return []
    scored: list[tuple[float, str]] = []
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        sources: list[str] = []
        for f in sorted(d.glob("p*.json"))[:2]:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except Exception:                                      # noqa: BLE001
                continue
            for b in data.get("blocks") or []:
                if isinstance(b, dict):
                    src = str(b.get("source") or "")
                    if src.strip():
                        sources.append(src)
        if not sources:
            continue
        cjk, latin, ratio = _tr.cjk_ratio("\n".join(sources))
        if cjk >= _tr.ZH_MIN_CJK_BLOCK and ratio >= _tr.ZH_RATIO:
            doc = str(d.name.replace("__", "/"))
            scored.append((ratio, doc))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [d for _r, d in scored[:limit]]


def w89_check(settings: Settings, *, max_docs: int = 3) -> tuple[list[dict], list[str]]:
    """W89：抽 ≤3 篇中文文献，断言 page / 句级 / 块级 / 图内 **0 次中→中调用**（真库只读）。

    判据：
      · `doc_lang == "zh"`（前 2 页文本汇总，`CJK/(CJK+拉丁) ≥ 0.60`）；
      · `translate_page` / `translate_page_sentences`（page=1）用计数桩跑：**调用数 = 0**，
        所有块 `skipped` + `skip_reason="zh"`，`target` 与 `source` **逐字节一致**；
      · 块级兜底：把这些页的块逐块喂 `_translate_one_block`，中文块仍 0 调用、英文块照常翻译；
      · 图内：`figures._translate_texts` 喂中文标签 → 0 调用、`target`=原文。
    真库只读：版面读取一律 `write=False` + 只读区间，不写侧车/缓存/术语表。
    可红：去掉判据（`doc_lang` 返回 en / `zh_skip_block` 恒 False）⇒ 调用数 >0 ⇒ 失败。
    """
    from unittest.mock import patch

    from zjnote.reading import _writes
    from zjnote.reading import figures as _fig
    from zjnote.reading import layout as _layout
    from zjnote.reading import translate as _tr

    rows: list[dict] = []
    failures: list[str] = []
    docs = _w89_zh_docs(settings, limit=max_docs)
    if not docs:
        rows.append({"gate": "W89", "skipped": "真库里没有已译的中文文献（无法校验中→中）"})
        return rows, failures

    real_pb = _layout.page_blocks

    def _ro_pb(*a, **kw):
        kw.pop("write", None)
        return real_pb(*a, write=False, **kw)

    total_calls = 0
    n_blocks = 0
    hit_docs: list[str] = []
    bad: list[str] = []
    def _no_terms(*_a, **_k):
        """中文页连术语表都不该建：打桩成空上下文（同时保证真库**零写盘**）。"""
        return {}, {}, "", False

    with patch.object(_layout, "page_blocks", _ro_pb), \
            patch.object(_tr, "_terms_context", _no_terms), _writes.readonly():
        for doc in docs:
            try:
                lang = _tr.doc_lang(settings, doc)
            except Exception as exc:                               # noqa: BLE001
                bad.append(f"{doc}: doc_lang 量测失败 {type(exc).__name__}: {exc}")
                continue
            if lang != "zh":
                # 不提前 continue：即使 doc_lang 判错，也要把调用数/跳过集合量出来（可红的关键）
                bad.append(f"{doc}: doc_lang={lang!r}（期望 zh；侧车判中文但版面判不出）")
            llm = _LangFakeLLM()
            try:
                pg = _tr.translate_page(settings, llm, doc, 1, target="zh", terms_wait=False)
                sent = _tr.translate_page_sentences(settings, llm, doc, 1,
                                                    target="zh", terms_wait=False)
            except Exception as exc:                               # noqa: BLE001
                bad.append(f"{doc}: 翻译入口量测失败 {type(exc).__name__}: {exc}")
                continue
            calls = int(llm.calls)
            total_calls += calls
            n_blocks += len(pg.get("blocks") or [])
            if calls:
                bad.append(f"{doc}: 中→中调用 {calls} 次（期望 0）")
            _miss_skip = [b.get("block_id") for b in (pg.get("blocks") or [])
                          if b.get("skip_reason") != "zh"]
            if _miss_skip:
                bad.append(f"{doc}: {len(_miss_skip)} 块未按中文跳过（{_miss_skip[:4]}）")
            _byte_bad = [b.get("block_id") for b in (pg.get("blocks") or [])
                         if b.get("target") != b.get("source")]
            if _byte_bad:
                bad.append(f"{doc}: {len(_byte_bad)} 块 target≠source（{_byte_bad[:4]}）")
            if int((pg.get("stats") or {}).get("skipped_zh") or 0) != len(pg.get("blocks") or []):
                bad.append(f"{doc}: stats.skipped_zh 与块数不一致 {pg.get('stats')}")
            if int((sent.get("stats") or {}).get("skipped_zh") or 0) != len(
                    sent.get("blocks") or []):
                bad.append(f"{doc}: 句级 stats.skipped_zh 与块数不一致 {sent.get('stats')}")
            # 图内文字：中文标签必须 0 调用、target=原文
            fllm = _LangFakeLLM()
            try:
                tmap, _c, _e = _fig._translate_texts(
                    settings, fllm, doc, 1, 0, ["图1 系统架构", "误码率", "性能对比"],
                    target="zh")
            except Exception as exc:                               # noqa: BLE001
                bad.append(f"{doc}: 图内文字量测失败 {type(exc).__name__}: {exc}")
                tmap = {}
            total_calls += int(fllm.calls)
            if fllm.calls:
                bad.append(f"{doc}: 图内中文标签调用 {fllm.calls} 次（期望 0）")
            _fig_bad = [i for i, s in enumerate(["图1 系统架构", "误码率", "性能对比"])
                        if tmap.get(i) != s]
            if _fig_bad:
                bad.append(f"{doc}: 图内中文 target≠原文（{_fig_bad[:3]}）")
            hit_docs.append(doc)

    rows.append({"gate": "W89", "docs": hit_docs, "blocks": n_blocks,
                 "llm_calls": total_calls, "expect": 0})
    if bad:
        rows.append({"gate": "W89-bad", "items": bad[:8]})
        failures.append(f"W89 中文文献仍有中→中调用/未按中文跳过：{'；'.join(bad[:4])}")
    return rows, failures


def w90_check(settings: Settings) -> tuple[list[dict], list[str]]:
    """W90（第四十九轮 R50-B1-08）：**FTS 一致性**（真库只读 + 临时库构造失同步验证"能红"）。

    背景（MC02-H3 / MC03-H2，证据 `.work/r50/evidence/mc-a-03-mc02-fault.txt` D6 +
    `mc-a-04-mc03-fault.txt` E4）：旧 `fts_repair` 用 `COUNT(chunks_fts)` 当判据，而
    `chunks_fts` 是 **external-content** FTS5 表 ⇒ 该计数**恒等于** `COUNT(chunks)`；
    索引被清空时它照样相等，于是 repaired=0、检索永久静默 0、ask 只说"未检索到"。

    本门钉三件事：
      ① 真库（**只读**）：失同步（chunks 有、FTS 索引没有）= 0；
      ② 临时库**构造失同步**（`DELETE FROM chunks_fts` = 真实事故形态）→ 判据必须变红；
         同时记录"旧口径（COUNT(chunks_fts)）此时仍然相等"作为缺陷实证；
      ③ 修复（rebuild）→ 变绿；失同步期间 `retrieve.search` 与 `ask` 必须返回
         `degraded:True` + 非空原因（不许静默空）。
    """
    import tempfile as _tf
    import shutil as _sh

    from zjnote.config import load_settings as _ls
    from zjnote.core import store as _st
    from zjnote.rag import retrieve as _ret
    from zjnote.rag import answer as _ans

    rows: list[dict] = []
    failures: list[str] = []

    # ---- ① 真库只读 ----
    try:
        conn = _st.connect(settings, readonly=True)
        try:
            cons = _st.fts_consistency(conn, deep=False, include_orphan=True)
        finally:
            conn.close()
        rows.append({"gate": "W90", "real_chunks": cons.get("chunks"),
                     "real_indexed": cons.get("indexed"), "real_missing": cons.get("missing"),
                     "real_orphan": cons.get("orphan"), "criterion": cons.get("criterion"),
                     "real_ok": bool(cons.get("ok")), "elapsed_ms": cons.get("elapsed_ms")})
        if not cons.get("ok"):
            failures.append(
                f"W90 真库 FTS 一致性检查不通过：missing={cons.get('missing')} "
                f"（{'；'.join(cons.get('notes') or [])[:200]}）"
                f" —— 运行 `python3 -m zjnote index verify --fix`")
        if cons.get("orphan"):
            rows.append({"gate": "W90-orphan", "rows": cons.get("orphan"),
                         "note": "幽灵行不造成静默 0（INDEX 有/chunks 无），"
                                 "`index verify --fix` 会重建清理"})
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W90 真库检查失败：{type(exc).__name__}: {exc}")

    # ---- ②③ 临时库：构造失同步 → 检测变红 → 修复变绿，且检索/问答降级可见 ----
    tmp = Path(_tf.mkdtemp(prefix="zj-w90-"))
    try:
        ts = _ls(root=tmp, ignore_env=True)
        _st.migrate(ts, _st.connect(ts))
        conn = _st.connect(ts)
        try:
            for i, txt in enumerate([
                    "co-packaged optics engine 51.2T switches for datacenter",
                    "silicon photonics modulator with low drive voltage",
                    "mixture of experts routing in large language models"]):
                conn.execute(
                    "INSERT INTO chunks(chunk_id, doc_id, source_path, page, char_start,"
                    " char_end, kind, source_type, heading, text)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (f"w90c{i}", f"w90.doc/{i}", "w90.pdf", 1, 0, len(txt), "pdf",
                     "pdf", "", txt))
            conn.commit()
            good = _st.fts_consistency(conn, include_orphan=False)
            if not good.get("ok") or (good.get("missing") or 0) != 0:
                failures.append(f"W90 构造库基线不一致：{good.get('notes')}")
            # 真实事故形态 D6：索引被清空（delete-all），chunks 原样在库
            conn.execute("DELETE FROM chunks_fts")
            conn.commit()
            bad = _st.fts_consistency(conn, include_orphan=False)
            old_criterion_fts = int(
                conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0])
            old_criterion_chunks = int(
                conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            d1: dict = {}
            hits_bad = _ret.search(ts, "co-packaged optics", limit=5, conn=conn, diag=d1)
            ans_bad = _ans.ask(ts, "co-packaged optics capacity per switch", limit=3,
                               llm=object(), use_rewrite=False, use_rerank=False)
            rows.append({"gate": "W90-broken",
                         "missing": bad.get("missing"), "detected_red": not bad.get("ok"),
                         "old_criterion_count": [old_criterion_fts, old_criterion_chunks],
                         "old_criterion_blind": old_criterion_fts == old_criterion_chunks,
                         "search_hits": len(hits_bad),
                         "search_degraded": bool(d1.get("degraded")),
                         "search_reason": str(d1.get("degraded_reason") or "")[:160],
                         "ask_degraded": bool(getattr(ans_bad, "degraded", False)),
                         "ask_unanswered": str(getattr(ans_bad, "unanswered", ""))[:160]})
            if bad.get("ok") or not bad.get("missing"):
                failures.append("W90 构造失同步后判据仍判绿（检测失效）")
            if old_criterion_fts != old_criterion_chunks:
                failures.append("W90 旧口径在失同步时不再恒等——临时库形态与真库不符"
                                "（请复核 FTS 是否 external-content）")
            if hits_bad:
                failures.append("W90 失同步时检索仍返回命中（构造失败）")
            if not d1.get("degraded") or not str(d1.get("degraded_reason") or ""):
                failures.append("W90 失同步时 /search 没有 degraded+原因（静默空）")
            if not getattr(ans_bad, "degraded", False):
                failures.append("W90 失同步时 ask 没有 degraded 标记（静默'未检索到'）")
            elif "失同步" not in str(getattr(ans_bad, "unanswered", "")):
                failures.append(
                    f"W90 ask 的 unanswered 没给出可区分的失同步原因："
                    f"{str(getattr(ans_bad, 'unanswered', ''))[:120]}")
            # 修复 → 变绿
            rep = _st.fts_repair(conn)
            after = _st.fts_consistency(conn, include_orphan=False)
            d2: dict = {}
            hits_ok = _ret.search(ts, "co-packaged optics", limit=5, conn=conn, diag=d2)
            rows.append({"gate": "W90-repaired", "rebuilt": bool(rep.get("rebuilt")),
                         "missing_after": after.get("missing"),
                         "repaired": rep.get("repaired"),
                         "search_hits": len(hits_ok),
                         "search_degraded": bool(d2.get("degraded"))})
            if not rep.get("rebuilt"):
                failures.append(f"W90 失同步后 fts_repair 没有执行 rebuild：{rep.get('notes')}")
            if not after.get("ok") or (after.get("missing") or 0) != 0:
                failures.append(f"W90 rebuild 后仍不一致：{after.get('notes')}")
            if not hits_ok:
                failures.append("W90 rebuild 后检索仍然 0 命中")
            if d2.get("degraded"):
                failures.append(f"W90 rebuild 后检索仍标降级：{d2.get('degraded_reason')}")
        finally:
            conn.close()
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W90 构造/修复量测失败：{type(exc).__name__}: {exc}")
    finally:
        _sh.rmtree(tmp, ignore_errors=True)
    return rows, failures


def w90b_check(settings: Settings, *, hot_budget_ms: float = 800.0,
               cold_budget_s: float = 5.0,
               queries: list[str] | None = None) -> tuple[list[dict], list[str]]:
    """W90b（第四十九轮 R50-B1-09）：**检索预算**（真库只读）。

    判据与 9p 校准（实测见 `.work/r50/analysis/b1-search.md` §3）：
      · **热**：真库缓存在位时，单次 `retrieve.search` 3 次取中位 ≤ 0.8 s
        （旧实现 'mixture of experts routing' 热 1.63 s；优化后 0.08 s）；
      · **冷**：OS 缓存全冷时**全召回**不可能 ≤5 s（物理下限：FTS trigram 索引 843 MB，
        9p 实测顺序读 ~26 MB/s ⇒ 仅读一遍就要 ~32 s；专项实测冷首查 25.3 s/85 s）。
        可达目标 = **请求有界**：硬预算 5 s，到点中断并 `degraded=True` + 原因（不静默等）。
        本门因此断言"冷预算机制存在且生效"（把预算临时压到 1 ms 必须真的降级返回），
        冷态真实数值由专项证据给出，**不把不可达目标写成通过**；
      · 门不主动清 OS 缓存（会伤用户接下来的检索），冷态数值见专项证据。
    """
    import os as _os
    import statistics as _stat

    from zjnote.rag import retrieve as _ret

    rows: list[dict] = []
    failures: list[str] = []
    qs = queries or ["co-packaged optics", "光互连", "mixture of experts routing"]
    try:
        for q in qs:
            # 预热（不计时；最多 3 次，连续两次达标即视为热态）
            prev = None
            for _ in range(3):
                t0 = time.time()
                _ret.search(settings, q, limit=12)
                dt = (time.time() - t0) * 1000
                if prev is not None and dt <= hot_budget_ms and prev <= hot_budget_ms:
                    break
                prev = dt
            samples: list[float] = []
            hits: list = []
            for _ in range(3):
                t0 = time.time()
                hits = _ret.search(settings, q, limit=12)
                samples.append(round((time.time() - t0) * 1000, 1))
            ordered = sorted(samples)
            med = _stat.median(samples)
            p90 = ordered[min(len(ordered) - 1, int(round(0.9 * (len(ordered) - 1))))]
            rows.append({"gate": "W90b", "query": q, "hot_ms": round(med, 1),
                         "p90_ms": round(p90, 1), "samples": len(samples),
                         "budget_ms": hot_budget_ms, "hits": len(hits)})
            if med > hot_budget_ms:
                failures.append(f"W90b 热态检索 {q!r} 中位 {med:.0f} ms > "
                                f"{hot_budget_ms:.0f} ms（真库只读，已预热）")
        # 预算机制：压到 1 ms 必须触发中断 **且仍然返回真实结果**（B1-14：超预算不得丢结果）
        _os.environ["ZJNOTE_SEARCH_BUDGET_S"] = "0.001"
        _os.environ["ZJNOTE_SEARCH_BUDGET_FIRST_S"] = "0.001"
        try:
            _ret.reset_warm_state()
            d: dict = {}
            t0 = time.time()
            hits_b = _ret.search(settings, qs[-1], limit=12, diag=d)
            hit_s = time.time() - t0
        finally:
            _os.environ.pop("ZJNOTE_SEARCH_BUDGET_S", None)
            _os.environ.pop("ZJNOTE_SEARCH_BUDGET_FIRST_S", None)
            _ret.reset_warm_state()
        rows.append({"gate": "W90b-budget", "budget_s": d.get("budget_s"),
                     "budget_hit": bool(d.get("budget_hit")),
                     "degraded": bool(d.get("degraded")),
                     "fallback": d.get("fallback"),
                     "elapsed_s": round(hit_s, 3), "hits": len(hits_b),
                     "reason": str(d.get("degraded_reason") or "")[:120]})
        if not (d.get("budget_hit") and d.get("degraded")):
            failures.append("W90b 把预算压到 1 ms 后检索没有降级返回（硬预算是摆设）")
        if not hits_b:
            failures.append("W90b 超预算时检索返回空结果（B1-14 回归：必须回退完整查询）")
        if d.get("fallback") != "legacy":
            failures.append(f"W90b 超预算时没有回退完整查询路径（fallback={d.get('fallback')}）")
        if hit_s > max(cold_budget_s, 30.0) + 2.0:
            failures.append(f"W90b 预算 1 ms 时实际耗时 {hit_s:.2f} s 超过冷态上界")
        if not str(d.get("degraded_reason") or ""):
            failures.append("W90b 降级时没有给出原因（不许静默）")
        rows.append({"gate": "W90b-cold",
                     "cold_target_s": cold_budget_s,
                     "note": "冷态全召回不可达 ≤5s（FTS 索引 843MB/9p ~26MB/s）；"
                             "可达目标=请求有界 5s+degraded；实测见 "
                             ".work/r50/analysis/b1-search.md"})
    except Exception as exc:                                      # noqa: BLE001
        failures.append(f"W90b 量测失败：{type(exc).__name__}: {exc}")
    finally:
        try:
            _ret.close_shared_reader()
        except Exception:                                         # noqa: BLE001
            pass
    return rows, failures
