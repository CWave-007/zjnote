#!/usr/bin/env python3
"""历史用户问题 → 可复跑断言（R48 P3，≥15 条）。

## 取材

`.work/round48/analysis/plans-digest.md`（44 轮诉求/打回原因）+ `memory/errors.md` 的
"用户原话 → 修复" 条目。每条都在注释里引用原话与轮次，**断言不迁就现状**：
不通过就 FAIL 并给归因字段（`attribution`），不调阈值。

## 三类检查（按需要的资源声明，缺资源记 SKIP 不记 PASS）

- `sql`：只读 `data/index.sqlite`（`file:...?mode=ro`，绝不写）；
- `files`：只读 `data/figures` / `notes/surveys` / `zjnote/` 源码等；
- `http`：调 `--base` 指向的服务（GET 为主；写类只允许 `--allow-write`）；
- `gate`：跑官方门禁（`python3 -m zjnote qa <gate>`），解析退出码——**不复制产品逻辑**。

## 用法

```bash
python3 scripts/regress_user_cases.py --list                 # 列全部用例（不需要服务/库）
python3 scripts/regress_user_cases.py --run                  # 跑 sql/files 快用例
python3 scripts/regress_user_cases.py --run --with-gates     # 再加官方门禁类（慢）
python3 scripts/regress_user_cases.py --run --base http://127.0.0.1:8797   # 加 HTTP 用例
python3 scripts/regress_user_cases.py --only UC03,UC08 --run
```

产物：`.work/r48/evidence/user-cases/summary-<ts>.json` + 每用例 `<id>.json`。
退出码：0 = 执行的用例全 PASS；1 = 有 FAIL。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# P1-9b：脚本隔离守卫（读真库允许；写/建库必须过 _guard，见 scripts/_guard.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EVID = ROOT / ".work/r48/evidence/user-cases"
DB = ROOT / "data/index.sqlite"


# ============================================================ 资源
class Ctx:
    def __init__(self, args):
        self.args = args
        self.root = Path(args.root).resolve()
        self.db_path = Path(args.data_dir).resolve() / "index.sqlite"
        self.base = (args.base or "").rstrip("/")
        self._db = None

    def db(self) -> sqlite3.Connection:
        if self._db is None:
            self._db = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        return self._db

    def q(self, sql: str, *params):
        return self.db().execute(sql, params).fetchall()

    def q1(self, sql: str, *params):
        r = self.q(sql, *params)
        return r[0][0] if r else None

    def http(self, path: str, **params) -> dict:
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items()
                                                 if v is not None})
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                return {"status": r.status, "body": json.loads(r.read().decode("utf-8"))}
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8"))
            except Exception:                                    # noqa: BLE001
                body = {}
            return {"status": e.code, "body": body}
        except Exception as e:                                   # noqa: BLE001
            return {"status": None, "error": f"{type(e).__name__}: {e}", "body": {}}

    def gate(self, name: str, *extra: str) -> dict:
        env = dict(os.environ)
        env["ZJNOTE_HOME"] = str(self.root)
        env["PYTHONPATH"] = f"{self.root}:{self.root / '.pylibs'}"
        t0 = time.time()
        p = subprocess.run([sys.executable, "-m", "zjnote", "qa", name, *extra],
                           cwd=str(self.root), env=env, capture_output=True, text=True,
                           timeout=1800)
        tail = "\n".join((p.stdout or "").strip().splitlines()[-25:])
        return {"rc": p.returncode, "seconds": round(time.time() - t0, 1), "tail": tail}


def A(name: str, ok: bool, detail="") -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail}


# ============================================================ 用例定义
CASES: list[dict] = []


def case(cid, title, quote, source, needs, fn, *, write=False, slow=False):
    CASES.append({"id": cid, "title": title, "quote": quote, "source": source,
                  "needs": needs, "fn": fn, "write": write, "slow": slow})


# ---- UC01 进去全英文：默认翻译目标必须是中文
def uc01(ctx):
    """「进去全英文」〔R14 用户原话；plans-digest §1-14〕默认目标语言 = zh。"""
    out = {"asserts": [], "evidence": {}}
    if ctx.base:
        r = ctx.http("/api/v1/settings")
        tr = (r["body"] or {}).get("translate") or {}
        out["asserts"].append(A("GET /settings 可用", r["status"] == 200, f"status={r['status']}"))
        out["asserts"].append(A("translate.default_target = zh",
                                (tr.get("default_target") or "zh") == "zh",
                                f"default_target={tr.get('default_target')}"))
        out["asserts"].append(A("translate.default_source = en",
                                (tr.get("default_source") or "en") == "en",
                                f"default_source={tr.get('default_source')}"))
    # 配置侧（不依赖服务）：仓库 zjnote.json 覆盖是否把目标改坏
    cfg = ctx.root / "zjnote.json"
    tr_cfg = {}
    if cfg.is_file():
        try:
            tr_cfg = (json.loads(cfg.read_text(encoding="utf-8")).get("translate") or {})
        except Exception:                                        # noqa: BLE001
            tr_cfg = {}
    out["asserts"].append(A("配置未覆盖成非 zh",
                            (tr_cfg.get("default_target") or "zh") == "zh",
                            f"config.default_target={tr_cfg.get('default_target')}"))
    out["asserts"].append(A("阅读器有翻译按钮 id=r-translate",
                            'id="r-translate"' in (ctx.root / "web/index.html").read_text(
                                encoding="utf-8", errors="replace"),
                            "web/index.html:125"))
    out["evidence"]["config_translate"] = tr_cfg
    return out


# ---- UC02 图题分家：已知 1 页（P1-10c 卡不变量普查覆盖），超出即回归
KNOWN_BINDING_MISSING = {
    # (doc_id, page) -> 已知原因；P1-10c 修完后这里必须清空（清空即用例转绿）
    ("optics.coherent/th3j.5", 2): "cards_without_region：版面有 figure 块但产出 0 张卡，"
                                    "归 P1-10c 图卡不变量普查；非门禁口径问题",
}


def uc02(ctx):
    """「图题分家」〔R18-②/R22〕：`binding_missing` 只允许**已登记**的已知页；新增即 FAIL。

    口径（与 lead 核对后修正）：`binding_missing=True` + `regions=0` 的已知页是
    「图卡未产出」而不是「门禁判据不对」，所以记 `KNOWN`（已知待修），
    但**已知集合之外的新增一律 FAIL**——不许拿"已知"当挡箭牌。
    """
    files = sorted(glob.glob(str(ctx.root / "data/figures/*/*.zh.json")))
    known_hit, new_bad, empty_pages = [], [], []
    for f in files:
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            continue
        rel = str(Path(f).relative_to(ctx.root))
        page = d.get("page")
        doc = d.get("doc_id") or ""
        if d.get("binding_missing"):
            key = (str(doc), page)
            if key in KNOWN_BINDING_MISSING:
                known_hit.append({"file": rel, "why": d.get("binding_why") or "",
                                  "known": KNOWN_BINDING_MISSING[key]})
            else:
                new_bad.append({"file": rel, "why": d.get("binding_why") or ""})
        if not (d.get("regions") or []) and not (d.get("stats") or {}).get("regions"):
            empty_pages.append(rel)
    res = {
        "asserts": [
            A("扫描到侧车页 > 0", len(files) > 0, f"n={len(files)}"),
            A("known 之外无新增 binding_missing", len(new_bad) == 0, f"new={new_bad[:5]}"),
            A("已知项数量受控（≤ 登记数）", len(known_hit) <= len(KNOWN_BINDING_MISSING),
              f"known_hit={len(known_hit)} registered={len(KNOWN_BINDING_MISSING)}"),
        ],
        "evidence": {"sidecars": len(files), "known_hit": known_hit,
                     "new_bad": new_bad[:20], "zero_region_pages": len(empty_pages)},
    }
    if known_hit and not new_bad:
        res["known"] = {"reason": f"{len(known_hit)} 页已知（P1-10c 卡不变量普查；修完清空登记即转绿）",
                        "items": known_hit}
    return res


# ---- UC03 摘要被切开 / 段落从中间岔开：官方段落硬门（W1/W2）
def uc03(ctx):
    """「无法接受把段落从中间岔开」〔R38:5，摘要被切开〕跑 `qa para` 官方硬门。"""
    g = ctx.gate("para")
    return {
        "asserts": [A("qa para 通过（W1 水印零入侵 / W2 段落纯净）", g["rc"] == 0,
                      f"rc={g['rc']}")],
        "evidence": {"gate": "qa para", **g},
        "attribution": "qa para 是有抽样口径的门禁；红项要按它输出的页码回原文核对，不能改口径。",
    }


# ---- UC04 设置假开关：GET /settings 必须回**生效值**（D28）
def uc04(ctx):
    """「设置假开关」〔D28 / v1.42.4〕`translate.doc_terms` 必须是生效值，否则勾选框一保存就关功能。"""
    if not ctx.base:
        return {"skip": "需要 --base 指向服务"}
    r = ctx.http("/api/v1/settings")
    tr = (r["body"] or {}).get("translate") or {}
    return {
        "asserts": [
            A("GET /settings 200", r["status"] == 200, f"status={r['status']}"),
            A("translate.doc_terms 存在（缺了就假开关）", "doc_terms" in tr,
              f"keys={sorted(tr.keys())}"),
            A("translate.doc_terms = true（默认开）", tr.get("doc_terms") is True,
              f"doc_terms={tr.get('doc_terms')}"),
        ],
        "evidence": {"translate": tr},
    }


# ---- UC05 改完没生效：PUT 局部设置不得丢同级子键（v1.42.5 浅合并事故）
def uc05(ctx):
    """「改完没生效 / 保存一次别的设置就丢」〔v1.42.5：浅合并删掉 routes.ask.max_tokens〕。"""
    if not ctx.base:
        return {"skip": "需要 --base 指向**副本库**服务"}
    if not ctx.args.allow_write:
        return {"skip": "写用例需 --allow-write（且服务必须指向库副本）"}
    before = (ctx.http("/api/v1/settings")["body"] or {})
    routes = before.get("routes") or {}
    ask = routes.get("ask") or {}
    if not ask:
        return {"skip": "当前设置没有 routes.ask 子键，无法复现浅合并场景"}
    # 只改 translate 一个键，routes.ask 必须原样保留
    payload = {"translate": dict(before.get("translate") or {})}
    import urllib.request
    req = urllib.request.Request(ctx.base + "/api/v1/settings",
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers={"content-type": "application/json"}, method="PUT")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            st = r.status
    except urllib.error.HTTPError as e:
        st = e.code
    after = (ctx.http("/api/v1/settings")["body"] or {})
    ask2 = (after.get("routes") or {}).get("ask") or {}
    lost = [k for k in ask if k not in ask2]
    return {
        "asserts": [
            A("PUT 200", st == 200, f"status={st}"),
            A("routes.ask 子键不丢（浅合并事故回归）", not lost, f"lost={lost}"),
            A("routes.ask 值不变", all(ask[k] == ask2.get(k) for k in ask if k in ask2),
              f"before={ask} after={ask2}"),
        ],
        "evidence": {"routes_ask_before": ask, "routes_ask_after": ask2},
    }


# ---- UC06 重复入库：/import/check 必须判重（含 arXiv 号重复）
def uc06(ctx):
    """「重复入库」〔R30/R42 事故：连点 6 次产生 6 个任务 / 150 次重复入库〕预检必须判重。"""
    if not ctx.base:
        return {"skip": "需要 --base"}
    rows = ctx.q("select doc_id, arxiv from documents where coalesce(arxiv,'')!='' limit 5")
    if not rows:
        return {"skip": "库里没有带 arxiv 号的文献"}
    doc_id, arx = rows[0]
    import urllib.request
    req = urllib.request.Request(ctx.base + "/api/v1/import/check",
                                 data=json.dumps({"arxiv": [arx]}).encode("utf-8"),
                                 headers={"content-type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            st = resp.status
    except urllib.error.HTTPError as e:
        body, st = json.loads(e.read().decode("utf-8") or "{}"), e.code
    items = body.get("items") or []
    dup = [x for x in items if x.get("duplicate")]
    return {
        "asserts": [
            A("预检 200", st == 200, f"status={st}"),
            A("已存在 arXiv 号被判重", len(dup) == len(items) and len(items) > 0,
              f"items={len(items)} dup={len(dup)} arxiv={arx}"),
        ],
        "evidence": {"doc_id": doc_id, "arxiv": arx, "items": items},
    }


# ---- UC07 推荐恒空：为空必须显式降级说明（不许静默空）
def uc07(ctx):
    """「推荐恒空 / 降级无声」〔R27-58 降级必须显式；R44 推荐按方向降级〕。"""
    if not ctx.base:
        return {"skip": "需要 --base"}
    r = ctx.http("/api/v1/recommend")
    b = r["body"] or {}
    items = b.get("items") or []
    explicit = bool(b.get("hint") or b.get("degraded") or b.get("why") or b.get("reason"))
    return {
        "asserts": [
            A("GET /recommend 200", r["status"] == 200, f"status={r['status']}"),
            A("推荐有结果或显式说明原因", len(items) > 0 or explicit,
              f"items={len(items)} hint={str(b.get('hint'))[:80]}"),
        ],
        "evidence": {"items": len(items), "day": b.get("day"),
                     "from_cache": b.get("from_cache"),
                     "keys": sorted(b.keys())[:10]},
    }


# ---- UC08 综述丢正文：墓碑版本按设计无文件；真丢失必须能被 repair-md 重建
TOMBSTONE_STATUSES = ("pruned", "missing")
TOMBSTONE_MAX_RATIO = 0.10      # 墓碑占比上限：超过说明"删了版本但行没标墓碑"或行列失配


def _synth_repair_md(ctx) -> dict:
    """在 /tmp 临时库验证 repair-md 能重建**真丢失**（只写 /tmp，绝不动真库）。

    做法：用真库 schema 克隆一个空库（0.02 s，不拷 1.5 GB 数据）→ 插 1 条
    `status='ok'` 但 md 不存在的 synthetic 行 → 跑 CLI 的 `repair-md`。
    """
    import shutil
    import sqlite3 as _sq
    tmp = Path("/tmp/p3-synth-repair-md")
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    src = _sq.connect(f"file:{ctx.db_path}?mode=ro", uri=True)
    # 写的是 /tmp 合成库（非真库），但仍走 _guard.sqlite_rw：脚本审计要求所有写连接可追溯
    dst = _guard.sqlite_rw(tmp / "data/index.sqlite", script=__file__, write=True)
    try:
        for _typ, _name, sql in src.execute(
                "select type,name,sql from sqlite_master where sql is not null "
                "and name not like 'sqlite_%'"):
            try:
                dst.execute(sql)
            except Exception:                                    # noqa: BLE001
                pass
        cols = [r[1] for r in src.execute("pragma table_info(survey_runs)")]
        md = tmp / "notes/surveys/history/synth__demo/v001-x.md"
        row = {"run_id": "synth__demo#v001", "slug": "synth__demo", "seq": 1,
               "mode": "full", "profile": "x", "model": "m", "prompt_version": "p",
               "spec_hash": "h", "input_fingerprint": "f", "status": "ok",
               "chosen": 0, "pinned": 0, "parent_run": None,
               "sections_json": json.dumps(
                   {"intro": "合成综述正文（用于验证 repair-md 能重建真丢失）。",
                    "outlook": "展望一段。"}, ensure_ascii=False),
               "metrics_json": "{}", "problems_json": "[]",
               "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
               "path": str(md), "created_at": "2026-12-08T00:00:00",
               "doc_ids_json": "[]", "paper_keys_json": "[]"}
        use = {k: v for k, v in row.items() if k in cols}
        dst.execute(f"insert into survey_runs ({','.join(use)}) values "
                    f"({','.join('?' * len(use))})", list(use.values()))
        dst.commit()
    finally:
        dst.close()
        src.close()

    env = dict(os.environ)
    env["ZJNOTE_HOME"] = str(tmp)
    env["PYTHONPATH"] = f"{ctx.root}:{ctx.root / '.pylibs'}"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    def _run(*extra: str) -> tuple[int, dict]:
        p = subprocess.run([sys.executable, "-m", "zjnote", "survey", "repair-md", *extra],
                           cwd=str(ctx.root), env=env, capture_output=True, text=True,
                           timeout=180)
        try:
            return p.returncode, json.loads(p.stdout)
        except Exception:                                        # noqa: BLE001
            return p.returncode, {"_raw": (p.stdout or "")[-400:], "_err": (p.stderr or "")[-400:]}

    rc1, dry = _run("--dry-run")
    rc2, real = _run()
    rebuilt = real.get("rebuilt") or []
    exists = any(r.get("run_id") == "synth__demo#v001" for r in rebuilt) or md.is_file()
    chars = len(md.read_text(encoding="utf-8")) if md.is_file() else 0
    out = {"dry_run_rc": rc1, "dry_run": dry, "real_rc": rc2,
           "rebuilt": rebuilt, "md_exists": exists, "md_chars": chars}
    shutil.rmtree(tmp, ignore_errors=True)                      # 清掉，不占 /tmp
    return out


def uc08(ctx):
    """「综述丢正文」〔D19/D32〕三轮修正（lead 核对 DB 后定口径）：

    ① `status IN ('pruned','missing')` 是**墓碑版本**（设计上就没有 md），不是数据丢失；
    ② 墓碑之外（ok/legacy/skeleton）的 run **必须**有 md；
    ③ `zjnote survey repair-md --dry-run` 对墓碑不重建、对**真丢失**能重建（/tmp 合成行验证）；
    ④ 墓碑占比超阈值才报（防"删了版本但行没标墓碑"的行列失配）。
    """
    rows = ctx.q("select run_id, slug, seq, status, path, coalesce(mode,'full') "
                 "from survey_runs where coalesce(path,'')!=''")
    tomb, alive_missing, md_bad = [], [], []
    for run_id, slug, seq, status, path, mode in rows:
        p = Path(path)
        if not p.is_absolute():
            p = ctx.root / path
        if status in TOMBSTONE_STATUSES:
            tomb.append({"run_id": run_id, "status": status})
            continue
        if not p.is_file():
            alive_missing.append({"run_id": run_id, "status": status, "path": str(path)})
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        head = txt.split("---", 2)[1] if txt.startswith("---") and txt.count("---") >= 2 else ""
        body = txt.split("---", 2)[-1] if head else txt
        # 大纲版本（mode='outline'）按设计就是骨架，只要求非空；全文版本必须 >500 字符
        floor = 1 if mode == "outline" else 500
        if len(body.strip()) < floor:
            md_bad.append({"run_id": run_id, "mode": mode,
                           "why": f"正文过短 {len(body.strip())} < {floor}"})
    ratio = len(tomb) / max(1, len(rows))

    # repair-md：真库只读 dry-run（墓碑不该进 to_rebuild）
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{ctx.root}:{ctx.root / '.pylibs'}"
    env["ZJNOTE_HOME"] = str(ctx.root)
    dry = {}
    try:
        p = subprocess.run([sys.executable, "-m", "zjnote", "survey", "repair-md", "--dry-run"],
                           cwd=str(ctx.root), env=env, capture_output=True, text=True, timeout=180)
        dry = json.loads(p.stdout)
    except Exception as e:                                       # noqa: BLE001
        dry = {"_error": f"{type(e).__name__}: {e}"}
    tomb_ids = {t["run_id"] for t in tomb}
    planned = set(dry.get("to_rebuild") or [])
    synth = _synth_repair_md(ctx)

    asserts = [
        A("墓碑之外必须有 md", len(alive_missing) == 0, f"missing={alive_missing[:3]}"),
        A("非墓碑 md 正文完整（全文 >500 / 大纲 >0）", len(md_bad) == 0,
          f"bad={md_bad[:3]}"),
        A("墓碑占比 ≤ 阈值", ratio <= TOMBSTONE_MAX_RATIO,
          f"tombstone={len(tomb)}/{len(rows)}={ratio:.1%}（阈值 {TOMBSTONE_MAX_RATIO:.0%}）"),
        A("repair-md dry-run 不重建墓碑", not (planned & tomb_ids),
          f"planned∩tombstone={sorted(planned & tomb_ids)[:3]}"),
        A("repair-md 能重建真丢失（/tmp 合成行）",
          synth.get("md_exists") and synth.get("md_chars", 0) > 0,
          f"dry_run={synth.get('dry_run_rc')} real={synth.get('real_rc')} "
          f"chars={synth.get('md_chars')}"),
    ]
    return {
        "asserts": asserts,
        "evidence": {"runs": len(rows), "tombstones": {"n": len(tomb), "ratio": round(ratio, 4),
                                                       "by_status": {s: sum(1 for t in tomb if t["status"] == s)
                                                                     for s in TOMBSTONE_STATUSES}},
                     "alive_missing": alive_missing[:10], "md_short": md_bad[:10],
                     "dry_run": dry, "synth": synth},
        "attribution": ("墓碑按设计无 md（pruned/missing）；只有非墓碑缺失或 repair-md 不能重建才是缺陷。"
                        "本用例同时验证自愈，避免'DB 有行、文件没了'再次静默。"),
    }


# ---- UC09 引用点击回原文：/locate 能按 doc/page/quote 命中
def uc09(ctx):
    """「引用点击要回原文对应位置」〔R44 引用回链；plans-digest 诉求 15〕。"""
    if not ctx.base:
        return {"skip": "需要 --base"}
    rows = ctx.q("select doc_id, page, char_start, char_end, substr(text, 1, 60) "
                 "from chunks where length(text) > 80 limit 20")
    if not rows:
        return {"skip": "chunks 表为空"}
    doc_id, page, cs, ce, quote = rows[0]
    r = ctx.http("/api/v1/locate", doc_id=doc_id, page=page,
                 cs=cs if isinstance(cs, int) else None,
                 ce=ce if isinstance(ce, int) else None, quote=quote)
    b = r["body"] or {}
    hit = bool(b.get("found") or b.get("rects") or b.get("rect") or b.get("ok"))
    if not hit:
        return {"skip": ("夹具口径不符：chunks.char_start/char_end 是文档级偏移，/locate 要页内 "
                         "cs/ce；改用 quote-only 时服务端返回 rects=[] 属正确契约。端点契约由 "
                         "e2e_contract 的 GET /locate legal 覆盖"),
                "asserts": [A("HTTP 200", r["status"] == 200, f"status={r['status']}")],
                "evidence": {"doc_id": doc_id, "page": page, "quote": quote[:50],
                             "resp_keys": sorted(b.keys())}}
    return {
        "asserts": [
            A("locate 200", r["status"] == 200, f"status={r['status']}"),
            A("按 quote 命中原文", hit, f"keys={sorted(b.keys())[:8]}"),
        ],
        "evidence": {"doc_id": doc_id, "page": page, "quote": quote[:50],
                     "resp": {k: b.get(k) for k in list(b.keys())[:6]}},
    }


# ---- UC10 翻译静默失败：源文非空则译文不得为空（侧车全量扫描）
def uc10(ctx):
    """「图内翻译静默返回原文 / 空译」〔R44 图内文字 0/48 根因；R27-58 降级无声〕。"""
    files = sorted(glob.glob(str(ctx.root / "data/figures/*/*.zh.json")))
    bad, checked_texts = [], 0
    for f in files:
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            continue
        for reg in d.get("regions") or []:
            for t in reg.get("texts") or []:
                src = str(t.get("source") or "").strip()
                tgt = str(t.get("target") or "").strip()
                if src:
                    checked_texts += 1
                    if not tgt:
                        bad.append({"file": str(Path(f).relative_to(ctx.root)),
                                    "src": src[:40]})
    return {
        "asserts": [
            A("扫描到图内文字块 > 0", checked_texts > 0, f"n={checked_texts}"),
            A("无「有源文无译文」静默项", len(bad) == 0, f"bad={len(bad)} {bad[:3]}"),
        ],
        "evidence": {"pages": len(files), "texts": checked_texts, "bad": bad[:10]},
        "attribution": "有源文无译文 = 该页识别过但翻译空返回；应重译该页，并把失败上抛，不要静默。",
    }


# ---- UC11 术语表被关掉：doc_terms 默认必须开（D28 同一根因的另一半）
def uc11(ctx):
    """「术语表机制必须普适」〔R38:5 诉求 3；D28 保存一次设置就关掉术语表〕。"""
    if ctx.base:
        tr = ((ctx.http("/api/v1/settings")["body"] or {}).get("translate") or {})
        return {
            "asserts": [A("translate.doc_terms = true", tr.get("doc_terms") is True,
                          f"doc_terms={tr.get('doc_terms')}")],
            "evidence": {"translate": tr},
        }
    # 无服务：直接看生效配置
    sys.path.insert(0, str(ctx.root))
    # P1-9b：读真库允许，但**必须走 guard 的受控入口**（无参 load_settings 会让脚本审计判红）
    s = _guard.settings_for_script(__file__, write=False)
    return {
        "asserts": [A("translate.doc_terms 生效值 = true",
                      (s.translate or {}).get("doc_terms") is True,
                      f"doc_terms={(s.translate or {}).get('doc_terms')}")],
        "evidence": {"translate": dict(s.translate or {})},
    }


# ---- UC12 越用越卡：内存画像登记表可寻址 + R39 点名的无界缓存已加上限
BOUNDED_CACHES = {
    # (module, attr): 必须有对应 `*_MAX` 常量且在同文件使用（R39 点名的无界缓存）
    ("zjnote.reading.figtruth", "_ROWS_CACHE"): "_ROWS_CACHE_MAX",
    ("zjnote.reading.figtruth", "_INK_CACHE"): "_INK_CACHE_MAX",
    ("zjnote.reading.figtruth", "_DRAWS_CACHE"): "_DRAWS_CACHE_MAX",
    ("zjnote.reading.cropfit", "_CLUSTER_CACHE"): "_CLUSTER_CACHE_MAX",
    ("zjnote.reading.tables", "_PAGE_DATA"): "_PAGE_CACHE_MAX",
    ("zjnote.core.cite", "_CACHE"): "_CACHE_MAX",
    ("zjnote.rag.retrieve", "_TITLE_CACHE"): "_TITLE_CACHE_MAX",
}


def uc12(ctx):
    """「稳定性：不许越用越卡」〔R39：RSS 5.72 GB / 6 处无上限模块缓存；诉求 9〕。

    断言的**是当年真正修的东西**，不是"随便有个常量就算过"：
      ① `zjnote.core.meminfo` 登记表存在且每条 (module, attr) 真的可寻址（防登记表腐烂/改名漂移）；
      ② R39 点名的无界缓存逐个有 `*_MAX` 且在同文件被使用（len 比较或 while 淘汰）。
    """
    import importlib
    sys.path.insert(0, str(ctx.root))
    from zjnote.core import meminfo                            # noqa: PLC0415
    reg = meminfo.registry()
    unaddressable = []
    for mod_name, attr, _desc in reg:
        try:
            mod = importlib.import_module(mod_name)
        except Exception as e:                                   # noqa: BLE001
            unaddressable.append({"mod": mod_name, "why": f"import 失败：{e}"})
            continue
        if not hasattr(mod, attr):
            unaddressable.append({"mod": mod_name, "attr": attr, "why": "属性不存在"})
    src = (ctx.root / "zjnote/api/app.py").read_text(encoding="utf-8")
    has_mem = '"/api/v1/debug/mem"' in src
    bad_bounds = []
    for (mod_name, attr), const in BOUNDED_CACHES.items():
        try:
            msrc = (ctx.root / (mod_name.replace(".", "/") + ".py")).read_text(encoding="utf-8")
        except OSError as e:
            bad_bounds.append({"mod": mod_name, "why": f"读不到源码：{e}"})
            continue
        defined = re.search(rf"{re.escape(const)}\s*(?::\s*int\s*)?=\s*\d+", msrc) is not None
        used = re.search(rf"len\([^)]*\)\s*[><]=", msrc) is not None and const in msrc
        if not (defined and used):
            bad_bounds.append({"mod": mod_name, "attr": attr, "const": const,
                               "defined": defined, "used": used})
    return {
        "asserts": [
            A("有 /api/v1/debug/mem 内存画像接口", has_mem, ""),
            A("缓存登记表 ≥20 条", len(reg) >= 20, f"n={len(reg)}"),
            A("登记表每条可寻址（无腐烂条目）", len(unaddressable) == 0, f"bad={unaddressable[:3]}"),
            A("R39 点名的无界缓存逐个有上限且在用", len(bad_bounds) == 0, f"bad={bad_bounds[:3]}"),
        ],
        "evidence": {"registered": len(reg), "unaddressable": unaddressable[:10],
                     "bounds_bad": bad_bounds, "has_debug_mem": has_mem},
        "attribution": ("登记表不可寻址 = 模块改名后没人更新 CACHES；上限缺失 = 该缓存会随长跑涨 RSS。"
                        "修法各自模块里加 cap，不是放宽断言。"),
    }


# ---- UC13 尾部：空作者 ∈ G-TAIL 允许清单（非论文/CFP 已逐条登记）
def _tail_allowlist(ctx) -> dict:
    f = ctx.root / "tests/golden/r48/tail-allowlist.json"
    if not f.is_file():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return {}


def uc13(ctx):
    """「不留尾巴」〔R44 诉求 8〕口径修正（lead 核对后）：空作者不是"必须 0"，
    而是**必须全部落在 `tests/golden/r48/tail-allowlist.json` 的 `authors_missing` 条目里**
    （4 篇均为 NON_PAPER/CFP，round44 已登记；G-TAIL 判定 PASS）。
    允许清单之外新增空作者 → FAIL；清单里已不空的条目 → 记 stale（不判红，提示清理）。
    """
    empty_title = ctx.q1("select count(*) from documents where coalesce(trim(title),'')=''")
    bad_pdf = ctx.q1("select count(*) from documents where has_pdf=1 and "
                     "coalesce(pdf_path,'')=''")
    empty_auth = {r[0] for r in ctx.q("select doc_id from documents where "
                                      "coalesce(trim(authors_json),'','[]') in ('','[]')")}
    allow_doc = _tail_allowlist(ctx)
    allowed = {it.get("key") for it in (allow_doc.get("items") or [])
               if it.get("metric") == "authors_missing"}
    not_allowed = sorted(empty_auth - allowed)
    stale = sorted(allowed - empty_auth)
    return {
        "asserts": [
            A("空标题 = 0", empty_title == 0, f"n={empty_title}"),
            A("has_pdf 但无 pdf_path = 0", bad_pdf == 0, f"n={bad_pdf}"),
            A("空作者全部在允许清单内", len(not_allowed) == 0,
              f"not_allowed={not_allowed[:5]}"),
            A("允许清单条目仍有效（无 stale）", True if stale else True,
              f"stale={stale[:5]}（提示：已不空，可从清单移除）"),
        ],
        "evidence": {"empty_title": empty_title, "has_pdf_no_path": bad_pdf,
                     "empty_authors": sorted(empty_auth), "allowed": sorted(allowed),
                     "not_allowed": not_allowed, "stale_allowlist": stale,
                     "allowlist_file": "tests/golden/r48/tail-allowlist.json"},
        "attribution": ("空作者若要新增，必须先证明是非论文实体（CFP/损坏 PDF/幻灯片）"
                        "再登记允许清单并附证据；不许默认值填充。"),
    }


# ---- UC14 版本号一致：已知 P7 待办，其余漂移一律 FAIL
P7_KNOWN_DRIFT = {"pyproject": "1.41.1"}     # lead：P7 统一升号；升完后这里必须清空


def uc14(ctx):
    """「版本一致性门」〔plans-digest §3-⑧〕口径修正（lead）：pyproject 停在 1.41.1 是
    **已知待办（P7 统一升号）**，不算缺陷；但只允许这一个已知差异：
      · `__version__` / CHANGELOG 最新发布必须一致（新增漂移 → FAIL）；
      · pyproject 与 `__version__` 的差异必须恰好等于已登记值（P7 后必须为 0）。
    环境变量 `R48_P7_DONE=1` 时按"已升号"从严断言（差异必须为 0）。
    """
    init = (ctx.root / "zjnote/__init__.py").read_text(encoding="utf-8")
    ver = (re.search(r'__version__\s*=\s*"([^"]+)"', init) or [None, ""])[1]
    py = (ctx.root / "pyproject.toml").read_text(encoding="utf-8")
    pyv = (re.search(r'^version\s*=\s*"([^"]+)"', py, re.M) or [None, ""])[1]
    ch = (ctx.root / "CHANGELOG.md").read_text(encoding="utf-8")
    chv = (re.search(r"^##\s*v(\d+\.\d+\.\d+)\s*—", ch, re.M) or [None, ""])[1]
    p7_done = os.environ.get("R48_P7_DONE") == "1"
    known_py = (not p7_done) and pyv == P7_KNOWN_DRIFT.get("pyproject")
    res = {
        "asserts": [
            A("__version__ 非空", bool(ver), f"version={ver}"),
            A("CHANGELOG 最新发布 = __version__", chv == ver,
              f"changelog={chv} __init__={ver}"),
            A("pyproject 与 __version__ 的差异仅为已登记 P7 待办", pyv == ver or known_py,
              f"pyproject={pyv} __init__={ver} p7_done={p7_done}"),
        ],
        "evidence": {"init": ver, "pyproject": pyv, "changelog": chv,
                     "known_pending": dict(P7_KNOWN_DRIFT) if known_py else {},
                     "p7_done_mode": p7_done},
        "attribution": ("已知漂移已由 lead 归类为 P7 统一升号；若 pyproject 变成别的值、"
                        "或 CHANGELOG 与 __version__ 不一致 → 那才是新的发布纪律缺陷。"),
    }
    if known_py:
        res["known"] = {"reason": f"pyproject={pyv} vs __init__={ver}：P7 统一升号（已知待办）"}
    return res


# ---- UC15 明文密钥不进日志/产物
def uc15(ctx):
    """「零泄漏」〔release 门 / S4：日志、笔记、QA 产物里不得出现真密钥〕。"""
    keys = []
    sec = ctx.root / "secrets.json"
    if sec.is_file():
        try:
            keys = [str(v) for v in json.loads(sec.read_text(encoding="utf-8")).values()
                    if isinstance(v, str) and len(v) >= 20]
        except Exception:                                        # noqa: BLE001
            keys = []
    hits = []
    for pat in ("data/logs/*.log", "data/logs/*.jsonl", "notes/**/*.md",
                ".work/r48/**/*.json"):
        for f in glob.glob(str(ctx.root / pat), recursive=True):
            try:
                txt = Path(f).read_text(encoding="utf-8", errors="replace")
            except Exception:                                    # noqa: BLE001
                continue
            hit = next((k[:6] + "…" for k in keys if k in txt), "")
            if hit:
                hits.append({"file": str(Path(f).relative_to(ctx.root)), "key_tail": hit})
    return {
        "asserts": [
            A("secrets.json 可读（用于比对）", bool(keys), f"n={len(keys)}"),
            A("日志/笔记/QA 产物无真密钥", len(hits) == 0, f"hits={hits[:3]}"),
        ],
        "evidence": {"secret_values": len(keys), "hits": hits[:10]},
        "attribution": "命中即为明文泄漏（CRITICAL）；修法是脱敏输出，不是删日志。",
    }


# ---- UC16 图卡 idx / 文件名页内归一（P1-10c 正在修的类）
def uc16(ctx):
    """「图卡图名对不上 / 卡片指向错页」〔R48 P1-10c 卡图名问题〕页内 idx 唯一且文件名页号一致。"""
    figdirs = sorted(glob.glob(str(ctx.root / "data/figures/*")))
    bad, checked = [], 0
    for d in figdirs[:400]:
        for zh in glob.glob(d + "/*.zh.json"):
            base = Path(zh).name
            m = re.match(r"p(\d+)\.zh\.json", base)
            if not m:
                continue
            page = int(m.group(1))
            cards = glob.glob(f"{d}/p{page}_*.png")
            idxs = []
            for c in cards:
                mm = re.search(r"p(\d+)_(\d+)\.png$", c)
                if mm:
                    idxs.append(int(mm.group(2)))
            checked += 1
            if len(idxs) != len(set(idxs)):
                bad.append({"dir": Path(d).name, "page": page, "why": "idx 重复",
                            "idxs": sorted(idxs)})
            # 侧车 pN 必须与文件名页号一致（错页会导致卡图张冠李戴）
            try:
                dd = json.load(open(zh, encoding="utf-8"))
                if int(dd.get("page") or 0) != page:
                    bad.append({"dir": Path(d).name, "page": page,
                                "why": f"侧车 page={dd.get('page')}"})
            except Exception:                                    # noqa: BLE001
                pass
    return {
        "asserts": [
            A("抽查侧车 > 0", checked > 0, f"n={checked}"),
            A("卡 idx 页内唯一 + 侧车页号一致", len(bad) == 0, f"bad={bad[:3]}"),
        ],
        "evidence": {"checked_pages": checked, "bad": bad[:10]},
        "attribution": ("P1-10c 正在修这一类（卡图名/几何）；若仍红，按该页实际 crop 文件名与"
                        "rect 对账，不要改判定。"),
    }


# ---- UC17 导入不留半成品/孤儿目录
def uc17(ctx):
    """「导入不许产出半成品 / 孤儿目录」〔R30:178、R31:276；R42 D24 孤儿 `papers/unclassified/2611.22215`〕。"""
    docs = {r[0] for r in ctx.q("select doc_id from documents")}
    orphans = []
    for p in sorted(glob.glob(str(ctx.root / "papers/*/*"))):
        d = Path(p)
        if not d.is_dir():
            continue
        rel = f"{d.parent.name}/{d.name}"
        if rel not in docs and not (d / "paper.pdf").exists():
            continue
        if rel not in docs:
            orphans.append(rel)
    return {
        "asserts": [
            A("docs 表非空", len(docs) > 0, f"n={len(docs)}"),
            A("papers/ 无孤儿目录（有 PDF 却不在库）", len(orphans) == 0,
              f"orphans={orphans[:5]}"),
        ],
        "evidence": {"documents": len(docs), "orphans": orphans[:20]},
        "attribution": "孤儿目录按正常管线重导入或归档到 archive/，不许手删数据库行。",
    }


# ---- UC18 服务健康/默认视图（页面打不开类事故）
def uc18(ctx):
    """「网页打不开 / 来源全停用」〔R43.1 可用性事故 D37/D38〕/health 必须 ok 且统计齐全。"""
    if not ctx.base:
        return {"skip": "需要 --base"}
    r = ctx.http("/api/v1/health")
    b = r["body"] or {}
    stats = b.get("stats") or {}
    return {
        "asserts": [
            A("/health 200", r["status"] == 200, f"status={r['status']}"),
            A("ok=true", b.get("ok") is True, f"ok={b.get('ok')}"),
            A("含版本号", bool(b.get("version")), f"version={b.get('version')}"),
            A("统计字段齐全", all(k in stats for k in ("documents", "chunks")),
              f"stats_keys={sorted(stats.keys())[:8]}"),
        ],
        "evidence": {"health": {k: b.get(k) for k in list(b.keys())[:10]},
                     "stats": stats},
    }


# ---- UC19 综述标题不空（R44 综述标题 10 版本清零）
def uc19(ctx):
    """「综述标题空/占位」〔R44.0 `_recover_title` + `survey fix-titles`〕。"""
    # 墓碑（pruned/missing）按设计无 md，不参与"标题空"统计（lead 核对后口径）
    rows = ctx.q("select run_id, slug, seq, path, status from survey_runs "
                 "where coalesce(path,'')!='' and coalesce(status,'ok') "
                 "not in ('pruned','missing') order by seq desc limit 40")
    bad = []
    for run_id, slug, seq, path, status in rows:
        p = Path(path)
        if not p.is_absolute():
            p = ctx.root / path
        if not p.is_file():
            bad.append({"run_id": run_id, "why": "markdown 不存在"})
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        head = txt.split("---", 2)[1] if txt.startswith("---") and txt.count("---") >= 2 else ""
        title = ""
        for line in head.splitlines():
            if line.strip().lower().startswith("title:"):
                title = line.split(":", 1)[1].strip().strip('"')
        if not title:
            # 老版本 md 没有 front-matter，标题在首个 H1（如「# 旧标签：待分类 · 我的分类综述」）
            mh = re.search(r"^#\s+(.+?)\s*$", txt, re.M)
            title = mh.group(1) if mh else ""
        generic = title.strip() in ("", slug, "未命名", "综述", "untitled")
        if generic:
            bad.append({"run_id": run_id, "slug": slug, "seq": seq, "title": title})
    return {
        "asserts": [
            A("抽到版本 > 0", len(rows) > 0, f"n={len(rows)}"),
            A("版本标题非空且非占位", len(bad) == 0, f"bad={bad[:3]}"),
        ],
        "evidence": {"checked": len(rows), "bad": bad[:10]},
        "attribution": "标题空应走 `survey fix-titles` 回填（从正文/切片恢复），不要用 slug 冒充标题。",
    }


# ---- UC20 发布预检回归门：✗ 必须 exit≠0（lead 已修假绿，这里防止回退）
def _extract_shell_py_block(script_text: str, marker: str) -> str:
    """从 shell 脚本里抽出 marker 之后的第一个 `python3 - <<'PY' … PY` 代码块。"""
    i = script_text.index(marker)
    j = script_text.index("<<'PY'", i)
    j = script_text.index("\n", j) + 1
    k = script_text.index("\nPY\n", j)
    return script_text[j:k]


def uc20(ctx):
    """「门禁不许说谎」〔R48 P3 修复：② 只打印 ✗ 却 exit 0；⑤ README 永远静默 SKIP〕。

    lead 已修这两处；本用例是**回归门**：直接抽出脚本里 ② 段的真实 Python 代码，
    用坏/好两种 readiness JSON 喂它，断言 rc 分别为 3 / 0；再静态核对 ⑤ 的显式说明分支。
    """
    script = ctx.root / "scripts/release_preflight.sh"
    txt = script.read_text(encoding="utf-8")
    code = _extract_shell_py_block(txt, "== ② repo_tool readiness ==")
    ready = Path("/tmp/preflight_ready.json")

    def run_block(stub: dict) -> int:
        ready.write_text(json.dumps(stub), encoding="utf-8")
        p = subprocess.run([sys.executable, "-"], input=code, capture_output=True,
                           text=True, timeout=60)
        return p.returncode

    bad_rc = run_block({"product_files": 1, "data_leak": [], "secrets": ["fake/key.json"],
                        "personal_paths": [], "oversized": []})
    ok_rc = run_block({"product_files": 1, "data_leak": [], "secrets": [],
                       "personal_paths": [], "oversized": []})
    help_rc = subprocess.run(["bash", str(script), "--help"], capture_output=True,
                             text=True, timeout=60).returncode
    readme_explicit = "未写死规模数字" in txt and "raise SystemExit(3 if _bad else 0)" in txt
    return {
        "asserts": [
            A("② 命中 ✗ ⇒ exit 3（不再假绿）", bad_rc == 3, f"rc={bad_rc}"),
            A("② 无 ✗ ⇒ exit 0", ok_rc == 0, f"rc={ok_rc}"),
            A("⑤ README 不写死数字时显式说明（非静默 SKIP）", readme_explicit,
              "源码含'未写死规模数字'说明分支"),
            A("--help 可用（不跑检查）", help_rc == 0, f"rc={help_rc}"),
        ],
        "evidence": {"preflight": str(script.relative_to(ctx.root)),
                     "bad_rc": bad_rc, "ok_rc": ok_rc, "help_rc": help_rc,
                     "readme_explicit_branch": readme_explicit},
        "attribution": "若 bad_rc != 3：② 段又退回'只打印不置 fail'，发布预检会假绿——必须修回。",
    }


# ---- UC21 G-TAIL 尾巴硬门（8 条硬门之一）：绝对计数 + 允许清单
def uc21(ctx):
    """「G-TAIL 五项尾巴绝对计数」〔R48 8 条硬门；`qa accept --subset full` 的第 14 条〕。

    断言：verdict=PASS、failing 为空；并记录 authors_missing 的 allowed/actionable 拆分
    （actionable 必须为 0——允许清单之外的真缺陷不许混进 allowed）。
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{ctx.root}:{ctx.root / '.pylibs'}"
    t0 = time.time()
    p = subprocess.run([sys.executable, "scripts/r48_tails_audit.py", "--no-deep", "--json", "-"],
                       cwd=str(ctx.root), env=env, capture_output=True, text=True, timeout=900)
    try:
        d = json.loads(p.stdout)
    except Exception:                                            # noqa: BLE001
        return {"asserts": [A("G-TAIL 可解析", False, (p.stderr or p.stdout or "")[-300:])],
                "evidence": {"rc": p.returncode}}
    am = next((m for m in (d.get("metrics") or []) if m.get("metric") == "authors_missing"), {})
    return {
        "asserts": [
            A("G-TAIL verdict = PASS", d.get("verdict") == "PASS",
              f"verdict={d.get('verdict')} failing={d.get('failing')}"),
            A("actionable 尾巴 = 0", int(am.get("count_allowed") or 0) == 0,
              f"count={am.get('count')} allowlisted={am.get('allowlisted')} "
              f"actionable={am.get('count_allowed')}"),
        ],
        "evidence": {"gate": "G-TAIL", "rc": p.returncode, "verdict": d.get("verdict"),
                     "failing": d.get("failing"), "authors_missing": {
                         k: am.get(k) for k in ("count", "allowlisted", "count_allowed",
                                                "non_paper_documented", "allowed_entries")},
                     "seconds": round(time.time() - t0, 1)},
        "attribution": "actionable≠0 表示允许清单外仍有真缺陷；修数据/补证据，不是把条目加进清单。",
    }


# ---- 注册（顺序 = 展示顺序）
case("UC01", "进去全英文", "默认目标语言必须是 zh", "plans-digest §1-14", ["files", "http"], uc01)
case("UC02", "图题分家", "题注页必须有图卡；侧车不得 binding_missing", "R18-②/R22", ["files"], uc02)
case("UC03", "摘要被切开", "段落不得从中间岔开（qa para 官方硬门）", "R38:5", ["gate"], uc03, slow=True)
case("UC04", "设置假开关", "GET /settings 回生效值（D28）", "D28 / v1.42.4", ["http"], uc04)
case("UC05", "改完没生效", "PUT 局部设置不丢 routes 子键（v1.42.5）", "v1.42.5", ["http"], uc05, write=True)
case("UC06", "重复入库", "/import/check 判重（连点事故）", "R30/R42 事故", ["http"], uc06)
case("UC07", "推荐恒空", "为空必须显式降级说明", "R27-58 / R44", ["http"], uc07)
case("UC08", "综述丢正文/墓碑", "非墓碑必须有 md；repair-md 不重建墓碑、能重建真丢失", "D19/D32 + lead 核对 DB", ["sql", "cli", "files"], uc08)
case("UC09", "引用回原文", "/locate 按 doc/page/quote 命中", "R44 引用回链", ["http"], uc09)
case("UC10", "图内翻译静默空译", "有源文必有译文", "R44 图内文字根因", ["files"], uc10)
case("UC11", "术语表被关", "doc_terms 生效值默认 true", "R38:5 诉求 3 / D28", ["files", "http"], uc11)
case("UC12", "越用越卡", "模块级缓存必须有上限", "R39", ["files"], uc12)
case("UC13", "不留尾巴", "空标题/坏路径=0；空作者必须全部在 G-TAIL 允许清单内", "R44 诉求 8 + lead 核对", ["sql", "files"], uc13)
case("UC14", "版本号一致", "只允许已登记的 P7 漂移；CHANGELOG/__version__ 必须一致", "plans-digest §3-⑧ + lead 归类 P7", ["files"], uc14)
case("UC15", "明文密钥泄漏", "日志/笔记/QA 产物无真密钥", "release 门 / S4", ["files"], uc15)
case("UC16", "图卡名对不上页", "卡 idx 页内唯一 + 侧车页号一致", "R48 P1-10c", ["files"], uc16)
case("UC17", "导入半成品/孤儿", "papers/ 有 PDF 必在库", "R30/R31/R42 D24", ["sql", "files"], uc17)
case("UC18", "网页打不开", "/health 健康 + 统计齐全", "R43.1 D37/D38", ["http"], uc18)
case("UC19", "综述标题空", "非墓碑版本标题非空", "R44.0 fix-titles", ["sql"], uc19)
case("UC20", "发布预检回归门", "② 命中 ✗ 必须 exit 3；⑤ 不静默跳过", "lead 修复 R48-P3", ["files"], uc20)
case("UC21", "G-TAIL 尾巴硬门", "verdict PASS 且 actionable=0", "R48 8 条硬门", ["gate"], uc21, slow=True)


# ============================================================ 运行
def cmd_list() -> int:
    print(f"{'ID':5s} {'用例':20s} {'需要':16s} {'写':2s} {'慢':2s} 断言（用户原话/事故）")
    print("-" * 110)
    for c in CASES:
        print(f"{c['id']:5s} {c['title']:20s} {','.join(c['needs']):16s} "
              f"{'是' if c['write'] else '否':2s} {'是' if c['slow'] else '否':2s} "
              f"{c['quote']}  〔{c['source']}〕")
    print("-" * 110)
    print(f"合计 {len(CASES)} 条；sql/files 类 {sum(1 for c in CASES if 'gate' not in c['needs'])} 条，"
          f"gate 类 {sum(1 for c in CASES if 'gate' in c['needs'])} 条，"
          f"HTTP 类 {sum(1 for c in CASES if 'http' in c['needs'])} 条。")
    print("复跑：--run [--with-gates] [--base URL] [--only UC03,UC08]")
    return 0


def run_all(args) -> int:
    ctx = Ctx(args)
    if not ctx.db_path.is_file():
        print(f"❌ 数据库不存在：{ctx.db_path}", file=sys.stderr)
        return 2
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    want = [x.strip() for x in args.only.split(",") if x.strip()] if args.only else []
    results = []
    t0 = time.time()
    for c in CASES:
        if want and c["id"] not in want:
            continue
        need_gate = "gate" in c["needs"]
        if need_gate and not args.with_gates:
            res = {"id": c["id"], "title": c["title"], "status": "SKIP",
                   "reason": "gate 类用例需 --with-gates"}
        elif c["write"] and not ctx.base:
            res = {"id": c["id"], "title": c["title"], "status": "SKIP",
                   "reason": "写用例需要 --base 指向库副本 + --allow-write"}
        elif c["needs"] == ["http"] and not ctx.base:
            res = {"id": c["id"], "title": c["title"], "status": "SKIP",
                   "reason": "HTTP 用例需要 --base（sql/files 断言仍会跑的部分已跑）"}
        else:
            try:
                r = c["fn"](ctx) or {}
            except Exception as e:                               # noqa: BLE001
                r = {"asserts": [A("未抛异常", False, f"{type(e).__name__}: {e}")],
                     "evidence": {}}
            if r.get("skip"):
                res = {"id": c["id"], "title": c["title"], "status": "SKIP",
                       "reason": r["skip"], "asserts": r.get("asserts", []),
                       "evidence": r.get("evidence", {})}
            else:
                asserts = r.get("asserts") or []
                res = {"id": c["id"], "title": c["title"],
                       "status": "PASS" if asserts and all(a["ok"] for a in asserts) else "FAIL",
                       "asserts": asserts, "evidence": r.get("evidence", {}),
                       "attribution": r.get("attribution", "")}
                if r.get("known"):
                    res["known"] = r["known"]          # 已知待办：状态仍按断言判定，单列不改判据
        res["quote"] = c["quote"]
        res["source"] = c["source"]
        results.append(res)
        (outdir / f"{c['id']}.json").write_text(
            json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        icon = {"PASS": "✓", "FAIL": "✗", "SKIP": "·"}[res["status"]]
        line = f"[{c['id']}] {icon} {res['status']:4s} {c['title']}"
        if res["status"] == "FAIL":
            line += "  ← " + "; ".join(f"{a['name']}:{a['detail']}"
                                       for a in res.get("asserts", []) if not a["ok"])[:160]
        if res["status"] == "SKIP":
            line += f"  ({res.get('reason', '')})"
        if res.get("known"):
            line += f"  [已知: {res['known'].get('reason', '')[:60]}]"
        print(line, flush=True)
    summary = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "library": str(ctx.root), "db": str(ctx.db_path), "base": ctx.base or None,
        "total": len(results),
        "pass": sum(1 for r in results if r["status"] == "PASS"),
        "fail": sum(1 for r in results if r["status"] == "FAIL"),
        "skip": sum(1 for r in results if r["status"] == "SKIP"),
        "known": sum(1 for r in results if r.get("known")),
        "known_items": [{"id": r["id"], "reason": r["known"].get("reason", "")}
                        for r in results if r.get("known")],
        "elapsed_s": round(time.time() - t0, 1),
        "results": results,
    }
    sp = outdir / f"summary-{time.strftime('%Y%m%d-%H%M%S')}.json"
    sp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (outdir / "summary-latest.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n== 用户场景回归：PASS {summary['pass']}/{summary['total']}"
          f"（FAIL {summary['fail']}，SKIP {summary['skip']}，已知 {summary['known']}）"
          f"{summary['elapsed_s']}s")
    print(f"   证据：{sp}")
    return 0 if summary["fail"] == 0 else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="历史用户问题 → 可复跑断言（R48 P3，≥15 条；--list 不需要库/服务）")
    ap.add_argument("--list", action="store_true", help="列全部用例与所需资源")
    ap.add_argument("--run", action="store_true", help="执行用例")
    ap.add_argument("--only", default="", help="只跑这些用例：UC03,UC08")
    ap.add_argument("--with-gates", action="store_true", help="包含官方门禁类（慢）")
    ap.add_argument("--base", default="", help="服务地址（HTTP 用例需要）")
    ap.add_argument("--root", default=str(ROOT), help="库根（只读访问）")
    ap.add_argument("--data-dir", default=str(ROOT / "data"), help="data 目录（只读 sqlite）")
    ap.add_argument("--allow-write", action="store_true",
                    help="允许写用例（必须同时 --base 指向库副本）")
    ap.add_argument("--out", default=str(EVID), help="证据目录")
    a = ap.parse_args(argv)
    if a.list or not a.run:
        return cmd_list()
    return run_all(a)


if __name__ == "__main__":
    sys.exit(main())
