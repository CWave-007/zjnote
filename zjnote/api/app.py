"""FastAPI 应用：本地工作台的全部 HTTP 接口。

约定：
  · doc_id 含 "/"，一律走 query 参数（如 ?doc_id=dc-network/2401.02669），避免路径转义坑；
  · 长任务返回 job_id，前端轮询 /api/v1/jobs/{id}（编译一篇综述可能 30-90s）；
  · 所有错误返回 {"error": "...", "hint": "..."}，hint 说"下一步怎么办"。
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import sqlite3
import sys
import threading
from pathlib import Path

# 重依赖懒导入（v1.47.0 B1-06）：fastapi 是**建 app 必须**、但不是「import 本模块」必须。
# 实测（WSL/9p）：`import zjnote.api.app` 2.2 s 里 1.7 s 是 fastapi（0.16x 起经 fastapi.telemetry
# 无条件拖入 opentelemetry ~0.35 s），而模块级只需要 zjnote 自己的轻模块（~0.35 s）。
# 改为在 create_app() 内导入：行为等价（所有真正用 FastAPI 的路径都经过 create_app），
# 模块级只剩常量/纯函数；`app` 仍走 PEP 562 惰性属性（见文件末尾）。
# 懒导入失败照常抛 ModuleNotFoundError（带模块名），不会退化成 NameError —— 见
# tests/test_round50_lazy_import.py。
from zjnote import __version__
from zjnote.api import jobs
import time as _time
from zjnote.config import Settings, load_settings, redact
from zjnote.core import cite as cite_mod
from zjnote.core import files as F
from zjnote.core import store
from zjnote.webdir import web_dir, web_dir_reason

# P1-0（打包可运行性）：`pip install` 后仓库根的 `web/` 不存在，前端会 404。
# 解析顺序：env `ZJNOTE_WEB_DIR` → 仓库根 `web/` → `share/zjnote/web` → 分发元数据。
WEB_DIR = web_dir() or (Path(__file__).resolve().parent.parent.parent / "web")
if not WEB_DIR.is_dir():
    print("[zjnote] 前端未安装/未找到，API 可用但 GUI 404。\n" + web_dir_reason(),
          file=sys.stderr)


def _build_id() -> str:
    """前端构建指纹（v1.16.0，R14-P0）：`index.html` 与所有 js/css 的大小+改动时间。

    为什么要它：静态资源过去没有 Cache-Control，浏览器按"启发式缓存"把旧 JS 留在磁盘，
    用户那边的页面可以几小时都是旧的（本轮用户报"看不到迭代痕迹"的真因之一）。
    指纹用于 ①模块 URL 版本化 ②页面内 `window.__zjnoteBuild` ③build 变化时自动刷新。
    """
    import hashlib as _h
    h = _h.sha1()
    try:
        files = [WEB_DIR / "index.html"]
        for sub in ("js", "css"):
            d = WEB_DIR / sub
            if d.is_dir():
                files.extend(sorted(p for p in d.rglob("*") if p.suffix in (".js", ".css", ".mjs")))
        for f in files:
            try:
                st = f.stat()
                h.update(f"{f.relative_to(WEB_DIR)}:{st.st_size}:{int(st.st_mtime)}".encode())
            except OSError:
                continue
    except Exception:
        pass
    return h.hexdigest()[:12]


def _merge_section(old: dict | None, new: dict | None) -> dict:
    """`PUT /settings` 的**逐层合并**：表单没渲染的同级键必须保留。

    旧写法（`{**old, **new}`）是浅合并，对 `routes` / `translate` 这类两层结构是错的：
    保存一次设置页就会把同级其它键删掉（实测 `routes.ask.max_tokens`、
    `translate.doc_terms` 都是这么丢的），而**经 API 读回来是默认值**，所以看不出丢过。
    """
    out = dict(old or {})
    for k2, v2 in (new or {}).items():
        if isinstance(v2, dict) and isinstance(out.get(k2), dict):
            out[k2] = {**out[k2], **v2}
        else:
            out[k2] = v2
    return out


BUILD_ID = _build_id()

MAX_PAGE_CHARS = 20000
# 单文件上传上限（v1.42.0 D8）：本机 7.8 GB 内存，200 MB 的 PDF 已经是"超大件"，
# 再大就该分册。超限直接在读 body 之前 413，避免把整包读进内存。
_UPLOAD_MAX_BYTES = 200 * 1024 * 1024


def _settings() -> Settings:
    return load_settings()


def _err(msg: str, hint: str = "", code: int = 400, **extra) -> JSONResponse:
    # 模块级 helper 拿不到 create_app 的局部导入，这里单独懒导入（首次调用后走 sys.modules）
    from fastapi.responses import JSONResponse

    body = {"error": redact(msg), "hint": hint}
    if extra:
        body.update(extra)
    return JSONResponse(body, status_code=code)


def _scope_papers_for_outline(target: dict, outline: dict | None) -> tuple[list[dict], set[str], dict]:
    """v1.54.0：大纲 scope 是允许集合的唯一来源；无 scope 才退回整切片。

    返回 (本次范围论文, 允许 ckey 集合, scope 元信息)。outline 的 scope.keys 是抽样/选定
    的显式集合；校验/修复/成文都必须用它，不再拿整切片集合去校验抽样大纲。
    """
    papers = list(target.get("papers") or [])
    sc = (outline or {}).get("scope") or {}
    keys = [str(k) for k in (sc.get("keys") or [])]
    if keys:
        ks = set(keys)
        scoped = [p for p in papers if str(p.get("ckey")) in ks]
        if scoped:
            return scoped, {str(p.get("ckey")) for p in scoped}, dict(sc)
    return papers, {str(p.get("ckey")) for p in papers}, dict(sc)


# ---------------------------------------------------------------------------
# 元数据编辑（v1.48.0 / 第四十九轮 B2-04）
# ---------------------------------------------------------------------------
# 用户诉求：非标准 PDF 的标题/作者/类型/出版社/学位信息只能靠"重导入"纠正，界面只能改分类。
# 这里立一条**白名单写入通道**：字段集合是唯一可写面，未知键一律 400（不改既有字段语义：
# `status/tags/added` 等用户字段与 `pdf_path/fingerprint` 等派生列不在白名单里，只 set 不删）。
META_EDIT_FIELDS = ("title", "authors", "year", "venue", "doi", "arxiv",
                    "doc_type", "meta_status", "publisher", "isbn", "degree", "advisor")
META_EDIT_RESERVED = ("doc_id", "fields", "dry_run")
META_EDIT_YEAR_MIN, META_EDIT_YEAR_MAX = 1800, 2100
# 读-改-写必须串行：两次 PATCH 并发时会各自读到旧 meta 再各自整文件覆盖 —— 后写者会把
# 先写者的字段吞掉（`INSERT OR REPLACE` 的 documents 行同理）。跨进程"最后写入者胜"可接受，
# 但每次都有审计行（谁/何时/before/after），事后能判是谁覆盖了谁。
_META_EDIT_LOCK = threading.Lock()


def _papers_filter_ids(settings: Settings, doc_type: str, meta_status: str) -> set[str]:
    """`/api/v1/papers` 的类型/状态筛选：返回**命中的 doc_id 集合**（DB 侧一次算好）。

    为什么不放进列表主查询：`doc_type/meta_status` 不在覆盖索引
    `idx_documents_list`（0016）里，一旦进主 SELECT 就不再"覆盖"，真库实测 3.4→195 ms。
    默认列表（无筛选）完全不走这里；筛选取一次主表扫描/id 查询（真库 1466 行 ≈ 173 ms），
    属于用户主动操作的合理成本。老库（缺这两列）退化为读 `meta_json` 快照里的同名字段。
    """
    cond, args = [], []
    if meta_status:
        cond.append("meta_status=?")
        args.append(meta_status)
    if doc_type:
        if doc_type in ("unknown", "(未判定)", "null"):
            cond.append("(doc_type IS NULL OR doc_type='' OR doc_type='unknown')")
        else:
            cond.append("doc_type=?")
            args.append(doc_type)
    conn = store.connect(settings, readonly=True)
    try:
        try:
            return {str(x["doc_id"]) for x in conn.execute(
                "SELECT doc_id FROM documents WHERE " + " AND ".join(cond), args)}
        except sqlite3.OperationalError:
            # 前半迁移的老库没有这两列 → 用 meta_json 快照判（只增兼容，不改语义）
            out: set[str] = set()
            for x in conn.execute("SELECT doc_id, meta_json FROM documents"):
                try:
                    snap = json.loads(x["meta_json"] or "{}")
                except Exception:  # r48-silent-ok: 快照坏了就按"未判定"处理
                    snap = {}
                dt_v = str(snap.get("doc_type") or "")
                ms_v = str(snap.get("meta_status") or "")
                if meta_status and ms_v != meta_status:
                    continue
                if doc_type:
                    if doc_type in ("unknown", "(未判定)", "null"):
                        if dt_v not in ("", "unknown"):
                            continue
                    elif dt_v != doc_type:
                        continue
                out.add(str(x["doc_id"]))
            return out
    finally:
        conn.close()


def _meta_edit_clean(raw: dict) -> dict:
    """校验并归一化用户提交的可编辑字段（白名单外的键由调用方先拦成 400）。"""
    from zjnote.ingest import doctype as _dt

    if not isinstance(raw, dict):
        raise ValueError("fields 必须是对象")
    out: dict = {}
    if "title" in raw:
        v = raw["title"]
        if not isinstance(v, str):
            raise ValueError("title 必须是字符串")
        v = v.strip()
        if not v:
            raise ValueError("标题不能为空（空标题会把文献从引用里变成 [标题缺失]）")
        out["title"] = v
    if "authors" in raw:
        v = raw["authors"]
        if isinstance(v, str):
            parts: list = re.split(r"[;；,，、]", v)
        elif isinstance(v, (list, tuple)):
            parts = list(v)
        else:
            raise ValueError("authors 必须是字符串（用 ; 或 , 分隔）或字符串数组")
        names: list[str] = []
        for x in parts:
            if isinstance(x, (dict, list, tuple)):
                raise ValueError("authors 的元素必须是字符串")
            s = str(x or "").strip()
            if s:
                names.append(s)
        out["authors"] = names
    if "year" in raw:
        v = raw["year"]
        if v is None or (isinstance(v, str) and not v.strip()):
            out["year"] = None
        else:
            try:
                y = int(str(v).strip())
            except (TypeError, ValueError):
                raise ValueError(f"year 必须是整数（{META_EDIT_YEAR_MIN}–{META_EDIT_YEAR_MAX}）") from None
            if not (META_EDIT_YEAR_MIN <= y <= META_EDIT_YEAR_MAX):
                raise ValueError(f"year 超出范围（{META_EDIT_YEAR_MIN}–{META_EDIT_YEAR_MAX}）")
            out["year"] = y
    for k in ("venue", "doi", "arxiv", "publisher", "isbn", "degree", "advisor"):
        if k in raw:
            v = raw[k]
            if v is None:
                out[k] = ""
            elif isinstance(v, (dict, list, tuple)):
                raise ValueError(f"{k} 必须是字符串")
            else:
                out[k] = str(v).strip()
    if "doc_type" in raw:
        v = str(raw["doc_type"] or "").strip().lower()
        if v not in _dt.DOC_TYPES:
            raise ValueError(f"doc_type 非法：{raw['doc_type']!r}"
                             f"（可选 {'/'.join(_dt.DOC_TYPES)}）")
        out["doc_type"] = v
    if "meta_status" in raw:
        v = str(raw["meta_status"] or "").strip().lower()
        if v not in _dt.META_STATUSES:
            raise ValueError(f"meta_status 非法：{raw['meta_status']!r}"
                             f"（可选 {'/'.join(_dt.META_STATUSES)}）")
        out["meta_status"] = v
    return out


def _meta_edit_apply(settings: Settings, doc_id: str, updates: dict, *, actor: str = "",
                     client: str = "", dry_run: bool = False) -> dict:
    """写一篇的元数据：**审计先行 → 原子写 meta.json → DB 行 → 派生即时刷新**。

    顺序与纪律（与 `ingest/metadata.py::backfill` 同一套）：
      ① 审计打不开 ⇒ 一个字都不改（先落 `data/audit/meta-edit-*.jsonl`，含谁/何时/before/after）；
      ② `meta.json` 走 `F.atomic_write`（tmp + os.replace），沿用文件原有缩进/末尾换行，
         **未编辑字段逐字节不变**（只 set 不删）；
      ③ `documents` 行与 meta 块由 `index_document(with_pdf=False)` 刷新（共享连接，本函数提交）；
         `INSERT OR REPLACE` 会丢掉页覆盖三列（B2-06 的 `pages_total/pages_indexed/partial_pages`），
         这里写完立即按编辑前的值还原 —— 改元数据不许让 W87 掉覆盖；
      ④ `ref.bib`（存在时）与 `cite._CACHE` 一起刷新，列表/详情/引用**立刻**看到新值；
      ⑤ 失败：DB 回滚 + `meta.json` 原子写回原文 + 审计记一条 failed（不留半改状态）。
    """
    from zjnote.core import files as F
    from zjnote.rag import index as _index

    domain, pid = F.split_doc_id(doc_id)
    pdir = F.paper_dir(settings, domain, pid)
    mpath = pdir / "meta.json"
    if not mpath.is_file():
        raise FileNotFoundError(doc_id)
    with _META_EDIT_LOCK:
        raw_text = mpath.read_text(encoding="utf-8")
        meta = json.loads(raw_text)
        if not isinstance(meta, dict):
            raise ValueError("meta.json 顶层不是对象，拒绝编辑")
        before = {k: meta.get(k) for k in updates}
        changes = [k for k, v in updates.items() if meta.get(k) != v]
        after = dict(before)
        after.update({k: updates[k] for k in changes})
        result: dict = {"ok": True, "doc_id": doc_id, "dry_run": bool(dry_run),
                        "changed": changes, "before": before, "after": after,
                        "audit": "", "refreshed": {}}
        if not changes:
            result["note"] = "提交值与当前值相同，未写任何数据"
            return result
        if dry_run:
            result["note"] = "dry-run：只回 before/after，零字节写出"
            return result

        # ① 审计先行（打不开审计 ⇒ 中止，不改任何数据）
        adir = Path(settings.data_dir) / "audit"
        audit_path = adir / f"meta-edit-{_time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        rec = {"at": _time.strftime("%Y-%m-%dT%H:%M:%S"), "doc_id": doc_id,
               "actor": actor, "client": client, "changes": changes,
               "before": _jsonable(before), "after": _jsonable(after)}
        try:
            adir.mkdir(parents=True, exist_ok=True)
            fh = open(audit_path, "a", encoding="utf-8")
        except OSError as e:
            raise RuntimeError(f"审计文件不可写（已中止，未改任何数据）：{type(e).__name__}: {e}") from e
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fh.flush()
        try:                                            # 审计行先落盘：即使进程随后被杀也有记录
            os.fsync(fh.fileno())
        except OSError:  # r48-silent-ok: fsync 不支持的文件系统不影响"已写进缓冲并 flush"
            pass

        # ② 原子写 meta.json（沿用既有序列化参数：import_ 写 indent=1 + 末尾换行）
        indent = 2 if raw_text.startswith("{\n  ") else 1
        newline = raw_text.endswith("\n")
        conn = None
        try:
            meta.update({k: updates[k] for k in changes})
            F.atomic_write(mpath, json.dumps(meta, ensure_ascii=False, indent=indent)
                           + ("\n" if newline else ""))
            # ③ documents 行 + meta 块（共享连接：事务边界在本函数）
            conn = store.connect(settings)
            cov = None
            try:
                cov = conn.execute(
                    "SELECT pages_total, pages_indexed, partial_pages FROM documents"
                    " WHERE doc_id=?", (doc_id,)).fetchone()
            except sqlite3.OperationalError:               # 老库没有页覆盖三列
                cov = None
            n = _index.index_document(settings, doc_id, conn=conn, with_pdf=False)
            if cov is not None and any(v is not None for v in tuple(cov)):
                conn.execute("UPDATE documents SET pages_total=?, pages_indexed=?,"
                             " partial_pages=? WHERE doc_id=?", tuple(cov) + (doc_id,))
            conn.commit()
            result["audit"] = str(audit_path)
            _had_cov = bool(cov is not None and any(v is not None for v in tuple(cov)))
            result["refreshed"] = {"meta_chunks": n, "page_coverage_preserved": _had_cov,
                                   "ref_bib": False}
        except Exception as e:                              # noqa: BLE001
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:  # r48-silent-ok: 回滚失败不能掩盖原始错误（下面继续写回原文）
                    pass
            try:
                F.atomic_write(mpath, raw_text)             # 文件回到编辑前（要么全改、要么不改）
            except Exception as _re_err:  # r48-silent-ok: 已尽力回滚，错误照原样上抛
                result["rollback_error"] = f"{type(_re_err).__name__}: {_re_err}"
            try:
                fh.write(json.dumps({"at": _time.strftime("%Y-%m-%dT%H:%M:%S"),
                                     "doc_id": doc_id, "status": "failed",
                                     "error": f"{type(e).__name__}: {e}"},
                                    ensure_ascii=False) + "\n")
                fh.flush()
            except Exception:  # r48-silent-ok: 审计失败不能掩盖原始错误
                pass
            raise
        finally:
            try:
                fh.flush()
                fh.close()
            except Exception:  # r48-silent-ok: 关闭失败无法补救，错误已在上层处理
                pass
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # r48-silent-ok: 只读收尾
                    pass

        # ④ 派生刷新：引用缓存 + ref.bib（存在才重写；不存在留给下次导入生成）
        refreshed = result["refreshed"]
        try:
            cite_mod._CACHE.pop(doc_id, None)
            rb = pdir / "ref.bib"
            if rb.is_file():
                bib = cite_mod.render_one(settings, doc_id, "bibtex")
                if bib and bib.lstrip().startswith("@"):
                    F.atomic_write(rb, bib + "\n")
                    refreshed["ref_bib"] = True
        except Exception as e:                              # noqa: BLE001
            refreshed["ref_bib_error"] = f"{type(e).__name__}: {e}"
        try:                                                # 综述切片缓存里的旧标题要失效
            from zjnote.survey import slices as _slices
            _slices.invalidate_papers_cache()
        except Exception:  # r48-silent-ok: 切片缓存失效失败只影响"下次刷新才看到新标题"
            pass
        result["refreshed"] = refreshed
        result["ok"] = True
        return result


def _jsonable(obj):
    """审计/响应里的 JSON 安全投影（meta 里可能有 None/list/标量，这里只做浅整理）。"""
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    if isinstance(obj, (list, tuple)):
        return [_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    return str(obj)


# 综述类任务的任务级时限（供 jobs.submit 的 deadline 用）。
# 超过它就由服务端把任务标 `timeout` 并让顶栏立刻消失——旧实现只有 ask 有 deadline，
# 综述/大纲一旦被供应商挂住，用户只能看着"1 个后台任务"干等（实测 202 s 无任何进度）。
COMPILE_DEADLINE_S = 900.0
OUTLINE_DEADLINE_S = 420.0


def _cap_transient(res: dict) -> bool:
    """探活失败是否属于**瞬时网络/超时**（v1.53.7）。

    现场：南湖 MaaS 偶发 DNS/8s 探活超时；旧实现在入口 409 直接拦住综述编译，
    而几秒后长调用其实能成功。瞬时不等于配置错误：放行让任务自己去调，由任务层
    给出真实失败/重试；配置/鉴权/模型不存在仍硬拦。
    """
    code = str((res or {}).get("code") or "")
    err = str((res or {}).get("error") or "").lower()
    if code != "llm_unreachable":
        return False
    return any(x in err for x in (
        "timed out", "timeout", "name resolution", "temporary failure",
        "connection refused", "network is unreachable", "connection reset",
        "urlopen error", "ssl", "certificate"))


def _llm_preflight(settings, task: str = "survey_compile", *, timeout: int = 12) -> str:
    """轻量探活（保留旧返回：空串=可用，否则失败原因）。v1.52.0 收口到 capability。"""
    try:
        from zjnote.llm import capability
        res = capability.check(settings, [task], probe=True, timeout=timeout)
        if res.get("ok"):
            return ""
        if _cap_transient(res):
            # v1.53.7：瞬时 DNS/超时放行；真实调用失败会由 compile/LLM 层报出并**不落版本**。
            print(f"[preflight] 瞬时不可达，放行由任务层处理：{str(res.get('error'))[:120]}",
                  flush=True)
            return ""
        msg = str(res.get("error") or "模型不可用")
        hint = str(res.get("hint") or "")
        return (msg + ("；" + hint if hint else ""))[:240]
    except Exception as e:                                # noqa: BLE001
        return f"{type(e).__name__}: {str(e)[:180]}"


def _cap_gate(tasks, *, probe: bool = True, timeout: int = 12, status: int = 409):
    """端点入口的 AI 能力闸：返回 None=放行；否则返回 409 JSONResponse（不建 job）。

    v1.54.0：**瞬时网络/探活超时不再硬拦任何 AI 任务**（此前仅 survey_compile 放行）。
    现场：用户侧实测（demo 3 篇）问答复/批注/推荐在探活 8s 抖动时收到 409
    `llm_unreachable`，几秒后同一模型完全可用；这类瞬时错误交给任务层重试/报真实错误
    更诚实。配置/鉴权/模型不存在仍 409 硬拦（`_cap_transient` 只认 timeout/DNS/连接类）。
    """
    from zjnote.llm import capability
    from zjnote import settings_store as _SS
    from fastapi.responses import JSONResponse
    res = capability.check(_SS.current(), list(tasks), probe=probe, timeout=timeout)
    if res.get("ok"):
        return None
    if _cap_transient(res):
        print(f"[cap_gate] 瞬时不可达，放行任务 {list(tasks)}：{str(res.get('error'))[:120]}", flush=True)
        return None
    return JSONResponse(status_code=status, content=capability.as_http_error(res))


def _spend(s, period: str) -> int:
    """今日/本月累计 **token**（v1.24.0：金额口径全站移除，这里只返回 token）。

    v1.22.0（R21-③）：旧实现用 `substr(at,1,10)=date(...)`，**索引用不上** → 每次进设置页
    都全表扫 27 万行（实测 1.5–2.2 s）。现在走 `budget.used()`（`at >= ?` 前缀比较，
    命中 `idx_calls_at`），并经 60 s 记忆复用（与 `/cost` 同一口径）。
    """
    try:
        d = _usage_cached(s)
        return d["used_today"] if period == "day" else d["used_month"]
    except Exception:
        return 0


def _usage_cached(s) -> dict:
    """今日/本月 token 用量（60 s 记忆）。键前缀 `usage:`，与 `/usage` 一起被写路径清掉。"""
    from zjnote.core import memo
    from zjnote.llm import budget

    def _calc():
        conn = store.connect(s)
        try:
            u = budget.used(conn)
        finally:
            conn.close()
        # 键名与 `budget.check()` 保持一致（`used_today`/`used_month`），
        # 前端两个面板才能用同一套字段（v1.24.0 实测：设置页预算面板曾读到 0）。
        return {"used_today": u["today_tokens"], "used_month": u["month_tokens"]}
    return memo.get_swr("usage:totals", 120, _calc)


def _spends_cached(s) -> dict:          # 旧名保留（内部仅 _spend 用，已在 v1.24.0 改为 token）
    return _usage_cached(s)


def _translation_pages(settings: Settings) -> dict[str, int]:
    """`doc_id → 已译页数`（`data/translations/<domain>__<pid>/p*.json` 的文件个数）。

    v1.37.1（P3）：**并行目录读，不加任何缓存**。
    旧的 `Path.glob("*/p*.json")` 在 NTFS/9p 上每次请求约 **134 ms**（94 个目录 / 1179 个
    文件 —— 单个目录 open+getdents 就要 ~1.4 ms，比原生盘慢两个数量级）。
    改成 8 线程并行 scandir 后 **30 ms**（连测 5 次 29.7–33.4 ms），**计数与串行逐条相同**；
    16 线程反而退化到 58 ms（drvfs 争用），所以固定 8。

    为什么不用缓存：列表页要反映"刚翻完这一页"的状态，缓存会引入陈旧窗口；
    这里每次请求都真的读一遍目录，语义与旧实现完全一致。
    """
    from concurrent.futures import ThreadPoolExecutor
    out: dict[str, int] = {}
    root = Path(settings.data_dir) / "translations"
    try:
        with os.scandir(root) as it:
            subs = [(e.name, e.path) for e in it if e.is_dir(follow_symlinks=False)]
    except Exception:
        return out
    if not subs:
        return out

    def _one(item: tuple[str, str]):
        name, path = item
        n = 0
        try:
            with os.scandir(path) as it2:
                for f in it2:
                    fn = f.name
                    if fn.startswith("p") and fn.endswith(".json"):
                        n += 1
        except Exception:
            return None
        return (name.replace("__", "/"), n)

    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for r in ex.map(_one, subs):
                if r:
                    out[r[0]] = r[1]
    except Exception:
        return out
    return out



# ---------------------------------------------------------------------------
# R52：文献池读路径优化（默认开启，`ZJNOTE_PAPERS_FAST=0` 回退旧行为）
# ---------------------------------------------------------------------------
# 背景（实测 2026-12-10，本机 9p、1523 篇）：`/api/v1/papers` 每次请求都做四件"全库级"的事
# ——译文目录全量 scandir（55ms）、page_layout 全表 GROUP BY（39ms）、doc_tax 全表读（25ms）、
# documents 全表行 + Python 逐行过滤（≈30ms），导入/翻译进行中还会被 9p 争用放大（实测尖刺 906ms）。
# 列表页真正需要的只是**当前 40 条**的计数；分类/计数变化都来自写操作，写后失效即可。
_PAPERS_CACHE: dict[str, tuple[float, dict]] = {}
_PAPERS_TTL = 4.0
_TAX_CACHE: dict[str, tuple[float, dict]] = {}
_TAX_TTL = 30.0
_DOCS_CACHE: dict[str, tuple[float, list]] = {}
_DOCS_TTL = 5.0
_COLL_CACHE: dict[str, tuple[float, dict]] = {}
_COLL_TTL = 30.0
_TR_CACHE: dict[str, tuple[float, dict]] = {}
_LP_CACHE: dict[str, tuple[float, dict]] = {}
_COUNT_TTL = 60.0     # 计数缓存：命中直接回；过期时**返回旧值 + 后台刷新**（stale-while-revalidate）
_REFRESH_INFLIGHT: set[str] = set()
_PAPERS_DBVER: list = [None]


def _db_data_version(settings: Settings):
    """库版本令牌：`data_version`（跨连接提交会变）+ 文档行数/最大 rowid 兜底。

    为什么加后两项：`PRAGMA data_version` 在某些只读连接/临时库上取不到或行为不一致
    （实测 doctype 回归测试里新导入的文档对列表不可见）；行数+rowid 是最便宜且必变的兜底。
    """
    try:
        conn = store.connect(settings, readonly=True)
        try:
            try:
                dv = int(conn.execute("PRAGMA data_version").fetchone()[0])
            except Exception:                                        # noqa: BLE001
                dv = 0
            try:
                cnt, mx = conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM documents").fetchone()
                return (dv, int(cnt), int(mx))
            except Exception:                                        # noqa: BLE001
                return (dv,)
        finally:
            conn.close()
    except Exception:                                                # noqa: BLE001
        return None


def _papers_cache_bump() -> None:
    """任何写请求/后台写完成后清空列表快照（1.5s TTL 之外的兜底）。"""
    _PAPERS_CACHE.clear()
    _TAX_CACHE.clear()
    _COLL_CACHE.clear()
    _DOCS_CACHE.clear()
    _TR_CACHE.clear()
    _LP_CACHE.clear()


def _translation_pages_for(settings: Settings, ids: list[str]) -> dict[str, int]:
    """只统计**指定文档**的已译页数（列表页当前 40 条；9p 上目录 open 很贵）。"""
    out: dict[str, int] = {}
    if not ids:
        return out
    root = Path(settings.data_dir) / "translations"
    for did in ids:
        try:
            with os.scandir(root / str(did).replace("/", "__")) as it:
                n = sum(1 for f in it if f.name.startswith("p") and f.name.endswith(".json"))
        except Exception:                                            # noqa: BLE001
            continue
        if n:
            out[did] = n
    return out


def _layout_pages_for(settings: Settings, ids: list[str]) -> dict[str, int]:
    """只查**指定文档**的版面条数（替代全表 75k 行 GROUP BY）。"""
    out: dict[str, int] = {}
    if not ids:
        return out
    conn = None
    try:
        conn = store.connect(settings, readonly=True)
        for i in range(0, len(ids), 400):
            part = ids[i:i + 400]
            ph = ",".join("?" * len(part))
            for r in conn.execute(
                    f"SELECT doc_id, COUNT(*) n FROM page_layout WHERE doc_id IN ({ph})"
                    " GROUP BY doc_id", part):
                out[r["doc_id"]] = int(r["n"])
    except Exception:                                                # noqa: BLE001
        out = {}
    finally:
        if conn is not None:
            conn.close()
    return out


def _swr(cache: dict, key: str, compute):
    """Stale-while-revalidate：过期也**先回旧值**，后台单飞刷新。

    这是"后台任务运行时前端不降级"的关键：导入/翻译会持续写 9p，计数扫描偶发 300–900ms；
    只要曾算过一次，列表页就绝不再吃这个延迟（最坏只显示 ≤1 个刷新周期的旧数字）。
    """
    now = _time.time()
    hit = cache.get(key)
    if hit and (now - hit[0]) < _COUNT_TTL:
        return hit[1]
    if hit is not None:
        if key not in _REFRESH_INFLIGHT:
            _REFRESH_INFLIGHT.add(key)

            def _bg(k=key, c=cache, old=hit[1]):
                try:
                    m = compute()
                    c[k] = (_time.time(), m)
                except Exception:                                # noqa: BLE001
                    pass
                finally:
                    _REFRESH_INFLIGHT.discard(k)
            try:
                import threading as _th
                _th.Thread(target=_bg, name="zjnote-swr", daemon=True).start()
            except Exception:                                    # noqa: BLE001
                _REFRESH_INFLIGHT.discard(key)
        return hit[1]
    m = compute()
    cache[key] = (now, m)
    return m


def _translation_pages_cached(settings: Settings) -> dict[str, int]:
    return _swr(_TR_CACHE, "v", lambda: _translation_pages(settings))


def _layout_pages_cached(settings: Settings) -> dict[str, int]:
    return _swr(_LP_CACHE, "v", lambda: _layout_pages_all(settings))


def _layout_pages_all(settings: Settings) -> dict[str, int]:
    out: dict[str, int] = {}
    conn = None
    try:
        conn = store.connect(settings, readonly=True)
        for r in conn.execute("SELECT doc_id, COUNT(*) n FROM page_layout GROUP BY doc_id"):
            out[r["doc_id"]] = int(r["n"])
    except Exception:                                                # noqa: BLE001
        out = {}
    finally:
        if conn is not None:
            conn.close()
    return out


def _papers_docs_rows(settings: Settings) -> list:
    """documents 列表 12 列的**快照**（5s SWR；写请求 bump）。

    这是列表页最大的固定成本（1523 行 ≈ 22ms + 连接开销）；快照化后翻页只做内存过滤/排序。
    真源仍是 DB：任何 HTTP 写请求会立即失效；后台导入最多 5s 后可见。
    """
    def _compute() -> list:
        conn = store.connect(settings)
        try:
            return [dict(r) for r in conn.execute(
                "SELECT doc_id, domain, paper_id, title, year, venue, status,"
                " tags_json, bibkey, added, has_pdf, has_note FROM documents")]
        finally:
            conn.close()

    now = _time.time()
    hit = _DOCS_CACHE.get("v")
    if hit and now - hit[0] < _DOCS_TTL:
        return hit[1]
    if hit is not None:
        if "docs" not in _REFRESH_INFLIGHT:
            _REFRESH_INFLIGHT.add("docs")

            def _bg():
                try:
                    _DOCS_CACHE["v"] = (_time.time(), _compute())
                finally:
                    _REFRESH_INFLIGHT.discard("docs")
            try:
                import threading as _th
                _th.Thread(target=_bg, name="zjnote-swr-docs", daemon=True).start()
            except Exception:                                    # noqa: BLE001
                _REFRESH_INFLIGHT.discard("docs")
        return hit[1]
    m = _compute()
    _DOCS_CACHE["v"] = (now, m)
    return m


def _papers_collections(settings: Settings) -> dict[str, list[dict]]:
    """doc_id → [{slug,name}]（30s SWR 缓存；写请求 bump）。"""
    def _compute() -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        conn = None
        try:
            conn = store.connect(settings, readonly=True)
            for r in conn.execute("SELECT d.doc_id, c.slug, c.name FROM collection_docs d"
                                  " JOIN collections c ON c.slug=d.slug"):
                out.setdefault(r["doc_id"], []).append({"slug": r["slug"], "name": r["name"]})
        except Exception:                                        # noqa: BLE001
            out = {}
        finally:
            if conn is not None:
                conn.close()
        return out
    now = _time.time()
    hit = _COLL_CACHE.get("v")
    if hit and now - hit[0] < _COLL_TTL:
        return hit[1]
    if hit is not None:
        if "coll" not in _REFRESH_INFLIGHT:
            _REFRESH_INFLIGHT.add("coll")
            def _bg():
                try:
                    _COLL_CACHE["v"] = (_time.time(), _compute())
                finally:
                    _REFRESH_INFLIGHT.discard("coll")
            try:
                import threading as _th
                _th.Thread(target=_bg, name="zjnote-swr-coll", daemon=True).start()
            except Exception:                                    # noqa: BLE001
                _REFRESH_INFLIGHT.discard("coll")
        return hit[1]
    m = _compute()
    _COLL_CACHE["v"] = (now, m)
    return m


def _papers_tax_map(settings: Settings, *, force: bool = False) -> dict[str, dict]:
    """doc_id→ doc_tax 行；按 2s TTL 缓存（写请求会 bump）。"""
    now = _time.time()
    hit = _TAX_CACHE.get("v")
    if hit and not force and now - hit[0] < _TAX_TTL:
        return hit[1]
    try:
        from zjnote.ingest import classify as _clf
        m = _clf.load_tax(settings)
    except Exception:                                                # noqa: BLE001
        m = {}
    _TAX_CACHE["v"] = (now, m)
    return m


def _sort_papers(items: list[dict], sort: str, order: str) -> None:
    """就地排序（v1.29.0 / P6）：**入库/发表 × 升/降**（外加标题），且稳定。

    旧实现只有三个键、且**全是降序**（`reverse=True` 写死），前端也没有排序控件；
    同一 `added` 的文献有 1300+ 篇，没有 tiebreak 时两次请求的先后可能不同 —— 翻页会重复或漏项。
    这里两条都补上：
      ① 先按 `doc_id` 定基础序（稳定排序的底座）；
      ② 缺值（`year` 有 24 篇为空）**永远排最后**，不随升降翻转。

    方向用"多次稳定排序"表达，而不是给字符串取负 —— `added` 是 `YYYY-MM-DD` 字符串，没法取反。
    """
    asc = (order or "desc").lower() == "asc"
    items.sort(key=lambda x: str(x.get("doc_id") or ""))
    if sort == "year":
        items.sort(key=lambda x: int(x.get("year") or 0), reverse=not asc)
        items.sort(key=lambda x: 1 if x.get("year") in (None, "", 0) else 0)
    elif sort == "title":
        items.sort(key=lambda x: (x.get("title") or "").lower(), reverse=not asc)
    else:                                       # 默认按入库时间
        items.sort(key=lambda x: (x.get("added") or ""), reverse=not asc)
        items.sort(key=lambda x: 1 if not x.get("added") else 0)


def _mark_new(items: list[dict], today=None) -> None:
    """标 `added_ts` / `is_new`（v1.29.0 / P7）：**服务端算，单一真源**。

    前端不再自己比日期：用户改了机器时钟、或"今天"跨零点时，两边会算出不同答案。
    判据：入库日期与今天相差 **< 7 天**（今天入库的、昨天的、……第 6 天前都算"一周内上新"）。
    """
    from datetime import date as _date, timedelta as _td
    t = today or _date.today()
    for it in items:
        a = str(it.get("added") or "")
        it["added_ts"] = a[:10]
        try:
            it["is_new"] = (t - _date.fromisoformat(a[:10])) < _td(days=7)
        except Exception:                       # noqa: BLE001
            it["is_new"] = False


def _memo_dir(settings: Settings):
    """统计快照落盘目录（跨重启复用，见 P14）。"""
    from pathlib import Path as _P
    d = _P(settings.data_dir) / "diag" / "memo"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _memo_load(settings: Settings, name: str):
    try:
        import json as _j
        p = _memo_dir(settings) / f"{name}.json"
        if p.exists():
            return _j.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None


def _memo_save(settings: Settings, name: str, val) -> None:
    # v1.47.0（R50 收口）：**测试进程不许写真库派生文件**。memo 快照只是"下次启动先给旧数"
    # 的体验优化；在 pytest 下（`PYTEST_CURRENT_TEST` 存在）直接跳过，既避免 G-ISOLATE
    # 把 `data/diag/memo/*.json` 判成"测试污染真库"，也不影响任何测试断言。
    import os as _os
    if _os.environ.get("PYTEST_CURRENT_TEST"):
        return
    try:
        import json as _j
        p = _memo_dir(settings) / f"{name}.json"
        p.write_text(_j.dumps(val, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _build_cache_stats(settings: Settings) -> dict:
    """缓存体积/命中统计（自建连接：后台线程也会调）。"""
    import time as _t
    from zjnote.core import store as _store
    from zjnote.llm import cache as _cache
    conn = _store.connect(settings)
    try:
        st = _cache.Cache(settings, conn).stats()
        st["human_bytes"] = _cache.human_bytes(st["bytes"])
        st["built_at"] = _t.strftime("%Y-%m-%d %H:%M:%S")
        return st
    finally:
        conn.close()


def _build_usage_report(settings: Settings, days: int = 30) -> dict:
    import time as _t
    from zjnote.core import store as _store
    from zjnote.llm import budget as _budget
    conn = _store.connect(settings)
    try:
        return {"report": _budget.report(conn, days=days),
                "budget": _budget.check(settings, conn),
                "built_at": _t.strftime("%Y-%m-%d %H:%M:%S")}
    finally:
        conn.close()


def _seed_stats_from_snapshots(settings: Settings) -> None:
    """**启动即播种**两条统计（v1.29.0 / P14）。

    真实冷启动实测：`/api/v1/usage` **41.9 s**、`/api/v1/cache` **44.1 s**
    （1.3 GB 库在 9p 挂载上、OS 页缓存还是空的）。这一步做两件事：
      ① 把上一次进程落盘的快照 `seed` 进内存 —— 服务一起来就能**立刻**回答；
      ② 后台重算一遍并覆盖快照 —— 用户看到的是"上次的数"，十几秒后自动变新。
    全程不阻塞启动、失败静默（统计数字再旧也不该拦住人用产品）。
    """
    from zjnote.core import memo as _memo
    n = 0
    try:
        old = _memo_load(settings, "cache_stats")
        if old:
            _memo.seed("cache:stats", old)     # TTL=0：有值就先给，`get_swr` 会去后台重算
            n += 1
        old = _memo_load(settings, "usage_report")
        if old:
            _memo.seed("usage:report:30", old)
            n += 1
    except Exception:
        pass
    return n


def _enhance_fail_reason(x: dict) -> str:
    """阶段二（enhance）失败条目的一句话原因（P6-5）。

    旧实现只取 `note_error / error`，两个都没有就写「未知原因」—— 但"翻译失败 N 页"
    恰恰是最常见的一种失败（`enhance_document` 返回 `ok=False` +
    `translate_failed_pages=[…]`，`note_error` 为空），于是用户看到的是"未知原因"。
    现在按**能拿到的证据**拼一句话：笔记失败 / 翻译失败 N 页 / 具体错误文本。
    """
    x = x or {}
    _ne = str(x.get("note_error") or "").strip()
    _ns = str(x.get("note_status") or "").strip()
    _note_failed = bool(_ne) or _ns.split(":")[0] in ("error", "budget", "no_meta")
    _fp = [p for p in (x.get("translate_failed_pages") or [])]
    _parts: list[str] = []
    if _note_failed:
        _parts.append("笔记失败")
    if _fp:
        _pages = "、".join(str(p) for p in _fp[:8])
        _parts.append(f"翻译失败 {len(_fp)} 页" + (f"（{_pages}）" if _pages else ""))
    if not _parts:
        return str(x.get("error") or "未知原因")[:160]
    _summary = " + ".join(_parts)
    _detail = _ne or str(x.get("error") or "").strip()
    return (f"{_summary} · {_detail[:120]}" if _detail else _summary)[:160]


def _boot_float(name: str, default: float) -> float:
    """启动期可调参数（env 覆盖；测试用它把等待/延迟调短，默认值即产品口径）。"""
    try:
        v = os.environ.get(name)
        return float(v) if v not in (None, "") else float(default)
    except Exception:                                              # noqa: BLE001
        return float(default)


def _boot_int(name: str, default: int) -> int:
    try:
        v = os.environ.get(name)
        return int(float(v)) if v not in (None, "") else int(default)
    except Exception:                                              # noqa: BLE001
        return int(default)


def _wire_figures_jobs_backend() -> None:
    """v1.47.0：把 jobs 钩子注入 reading.figures（保持 reading 不 import api 的分层）。"""
    try:
        from zjnote.api import jobs as _jobs
        from zjnote.reading import figures as _figures
        _figures.set_jobs_backend(submit_dedup=_jobs.submit_dedup,
                                  should_stop=_jobs.should_stop,
                                  progress=_jobs.progress)
    except Exception:                                            # noqa: BLE001  r48-silent-ok: 注入失败时读路径只会 skip（不阻塞）
        pass


def create_app(settings: Settings | None = None, *, readonly: bool = False) -> FastAPI:
    """构建 FastAPI 应用。

    `readonly=True`（P1-1 隔离）：**跳过所有启动期写库** —— `store.migrate` /
    `jobs.mark_interrupted` / `jobs.prune` / 启动侧车扫描 / 后台预热落盘 / workgc 都不跑；
    路由照常注册。供"真库只读回归"或"只看路由表"的测试使用。
    """
    # B1-06：fastapi 的懒导入点。整个模块只有一个 import 段，故意放在 create_app 最前面：
    # ① 模块级 `import zjnote.api.app` 不再付 fastapi 的 9p 代价；② 这里导入失败 =
    # 启动期显式 ModuleNotFoundError（uvicorn 会把 traceback 打全），不是运行期 NameError。
    from fastapi import Body, FastAPI, Query, Request, Response
    from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
    from fastapi.staticfiles import StaticFiles

    # 关键：`from __future__ import annotations` 让路由签名变成**字符串注解**，FastAPI 注册路由
    # 与生成 OpenAPI 时会拿 `函数.__globals__` 去 eval（实测漏了会炸：
    # `PydanticUserError: ForwardRef('Request') is not fully defined`，`/api/openapi.json` 500，
    # 且 `request: Request` 会被当成普通字段）。fastapi 已不在模块级，所以这里把名字**注入模块全局**，
    # 让 lazily-evaluated 注解（`Request`/`Response`/`JSONResponse`…）与旧实现完全等价。
    # 注入发生在建路由之前，因此不影响 `import zjnote.api.app` 的轻量性。
    globals().update({
        "Body": Body, "FastAPI": FastAPI, "Query": Query, "Request": Request,
        "Response": Response, "FileResponse": FileResponse,
        "JSONResponse": JSONResponse, "PlainTextResponse": PlainTextResponse,
        "StaticFiles": StaticFiles,
    })

    s = settings or load_settings()
    _wire_figures_jobs_backend()

    def _live() -> Settings:
        """**当前**配置（热加载）。v1.15.0（R13-③）：问答页切换"来源/模型/思考"后
        必须下一次提问就生效；闭包里的 `s` 是进程启动时的快照，用它就会一直跑旧路由
        （实测：PUT 已写进 zjnote.json，`/api/v1/providers` 与真正提问仍用旧值）。
        """
        try:
            from zjnote import settings_store as _SS
            return _SS.current()
        except Exception:
            return s

    # ================================================================
    # v1.48.0（第四十九轮 R50-B1-04）：**启动期写库不再挡住"能不能打开页面"**。
    #
    # 旧实现把三条**写**同步排在 `create_app` 里：`store.migrate`（新迁移/补列时才写）、
    # `jobs.mark_interrupted`（UPDATE）、`jobs.prune`（DELETE）。只要别处还压着 SQLite
    # 写锁（导入建索引 = 长写事务；或另一进程 BEGIN IMMEDIATE），启动就一路等满 30 s
    # busy timeout —— 合成实验实测 create_app **30.35 s**、端到端就绪 **34.69 s**
    # （空闲 0.07 s / 6.39 s）。而"服务能不能起来"根本不需要这些写完成。
    #
    # 现在的分工：
    #   ① `migrate` 仍然**启动同步跑一次**（语义不变、幂等），但 busy timeout 只给 2.5 s：
    #      拿不到写锁就立刻返回、启动继续，health 报 `migrations: pending`；
    #   ② 失败进后台线程按指数退避重试（1/2/4/8/16/30 s，最多 6 次），每次失败**显式打印**
    #      —— 旧实现 `except: pass` 让"迁移没跑成"完全不可见（任务三列丢过的真因）；
    #   ③ 迁移最终仍会落地：重试线程 + 每次启动 + `/api/v1/doctor` 都会再跑（幂等）。
    # ================================================================
    _mig_busy_s = _boot_float("ZJNOTE_BOOT_MIGRATE_BUSY_S", 2.5)      # ≤3 s（验收口径）
    _mig_retries = _boot_int("ZJNOTE_BOOT_MIGRATE_RETRIES", 6)
    _jobs_delay_s = _boot_float("ZJNOTE_BOOT_JOBS_DELAY_S", 1.5)      # 1–2 s 后跑任务清理
    _boot_ts = _time.strftime("%Y-%m-%dT%H:%M:%S")                    # 进程启动时刻（本地口径）
    _MIG: dict = {"status": "ok" if readonly else "pending", "attempts": 0,
                  "last_error": "", "applied": [], "done_at": 0.0}
    import threading as _thr_boot
    _MIG_LOCK = _thr_boot.Lock()

    def _migrate_once(tag: str) -> bool:
        """跑一次迁移（短 busy timeout）。成功 ⇒ ok；失败 ⇒ 保持 pending 并**显式打印**。"""
        conn = None
        with _MIG_LOCK:
            _MIG["attempts"] += 1
            n = _MIG["attempts"]
        t0 = _time.time()
        try:
            conn = store.connect(s, timeout=_mig_busy_s)
            applied = store.migrate(s, conn)
        except Exception as e:                                     # noqa: BLE001
            ms = int((_time.time() - t0) * 1000)
            _MIG["last_error"] = f"{type(e).__name__}: {e}"
            print(f"[startup] 迁移未完成（{tag}·第 {n} 次·{ms} ms）：{_MIG['last_error']}"
                  f" —— 库里有别的写事务；health.migrations=pending，已转后台重试", flush=True)
            return False
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:                                  # noqa: BLE001
                    pass
        with _MIG_LOCK:
            _MIG.update({"status": "ok", "last_error": "", "applied": list(applied or []),
                         "done_at": _time.time()})
        print(f"[startup] 迁移完成（{tag}·第 {n} 次·{int((_time.time() - t0) * 1000)} ms"
              + (f"·应用 {', '.join(applied)}" if applied else "") + "）", flush=True)
        return True

    def _migrate_retry() -> None:
        """后台重试迁移（指数退避；用尽后 health.migrations=failed，不再静默）。"""
        delays = (1.0, 2.0, 4.0, 8.0, 16.0, 30.0)
        for i in range(max(1, _mig_retries)):
            _time.sleep(min(delays[i] if i < len(delays) else 30.0, 30.0))
            if _MIG["status"] == "ok":
                return
            if _migrate_once(f"后台重试 {i + 1}/{_mig_retries}"):
                return
        if _MIG["status"] != "ok":
            with _MIG_LOCK:
                _MIG["status"] = "failed"
            print(f"[startup] ⚠ 迁移 {_mig_retries} 次后台重试仍未成功"
                  f"（health.migrations=failed，最后错误 {_MIG['last_error']}）；"
                  f"下次启动 / `GET /api/v1/doctor` 会再试（迁移幂等，最终必然落地）", flush=True)

    # v1.30.0（P4）：**启动即迁移**。旧实现只有 `/api/v1/doctor` 与建索引时才 `store.migrate()`，
    # 于是新增迁移（如 `0012` 给 jobs 加 `progress_done/progress_total/progress_msg`）
    # 在"只是重启服务"的路径上**永远不会落地** —— 实测真库里三列一直不存在，
    # 而 `jobs._persist` 吞掉了 INSERT 异常，任务条看着有进度（内存态），重启就丢。
    # 迁移是幂等的（`schema_migrations` 去重 + `_ensure_columns` 补列），放这里最省事也最可靠。
    if not readonly:
        if not _migrate_once("启动同步"):
            _thr_boot.Thread(target=_migrate_retry, name="boot-migrate-retry",
                             daemon=True).start()

    # v1.53.9：离线 demo 库的种子分类（`col--demo`，见 `zjnote/ingest/seed_collections.py`）。
    # 必须在下面的 boot-slices-refresh 之前**同步**跑完：后台重建切片时才能立刻看到 col--demo。
    # 只对「collections 为空 + 库根有 seed-collections.json」的库生效（真实库没有该文件 → 零影响）。
    if not readonly:
        try:
            from zjnote.core import seed_collections as _seed_col
            _seed_r = _seed_col.import_seed_collections(s)
            if _seed_r.get("imported"):
                print(f"[startup] 种子分类已导入：{_seed_r.get('collections')}", flush=True)
        except Exception as _e:                                # noqa: BLE001
            print(f"[startup] 种子分类导入失败（不影响启动）：{type(_e).__name__}: {_e}",
                  flush=True)

    # v1.48.0（第四十九轮 R50-B1-08 / MC02-H3+MC03-H2）：**启动期 FTS 一致性自检 + 自愈**。
    # 为什么放在后端线程：① 只读检查在真库上 ~0.05 s，但一旦失同步要 rebuild（分钟级写），
    # 绝不能挡住"能不能打开页面"（B1-04 的同一纪律）；② 旧 `fts_repair` 用
    # `COUNT(chunks_fts)` 判据（external-content 恒等于内容表）⇒ 失同步永远 repaired=0，
    # 检索静默 0 条、问答只说"未检索到"。现在用 docsize 逐 rowid 比对，失同步即 rebuild，
    # 超预算（默认 10 万块）则**打印可执行指引**而不是静默跳过。
    if not readonly:
        def _boot_fts_check() -> None:
            try:
                from zjnote.rag import index as _idx_boot
                _rep = _idx_boot.repair_fts_if_needed(
                    s, budget_rows=_boot_int("ZJNOTE_FTS_AUTO_REBUILD_MAX_ROWS", 100000))
                if _rep.get("rebuilt"):
                    print(f"[startup] FTS 索引失同步（missing {_rep.get('missing_before')} 行），"
                          f"已自动重建 → missing {_rep.get('missing_after')}"
                          f"（{_rep.get('elapsed_ms')} ms）", flush=True)
                elif _rep.get("skipped_reason"):
                    print(f"[startup] ⚠ FTS 索引检查未通过：{_rep['skipped_reason']}"
                          f" —— 运行 `python3 -m zjnote index verify --fix`", flush=True)
            except Exception as _e:                                # noqa: BLE001
                print(f"[startup] FTS 一致性检查异常（不影响启动）："
                      f"{type(_e).__name__}: {_e}", flush=True)
        _thr_boot.Thread(target=_boot_fts_check, name="boot-fts-check", daemon=True).start()

    # v1.48.1（R50-B1-14）：**可选检索预热**。冷缓存下 9p 上第一次 FTS 检索要 25–90 s；
    # 启动后台跑一次轻量扫描（只读）把倒排页拉进缓存，让用户首查落在热态。
    # 开关 `ZJNOTE_SEARCH_WARM=0` 关闭；失败只打印、不影响启动。
    if not readonly:
        def _boot_search_warm() -> None:
            try:
                from zjnote.rag import retrieve as _ret_boot
                _w = _ret_boot.warmup(s, log=print)
                if not _w.get("ok") and _w.get("skipped"):
                    print(f"[startup] 检索预热跳过：{_w['skipped']}", flush=True)
            except Exception as _e:                                # noqa: BLE001
                print(f"[startup] 检索预热失败（不影响启动）：{type(_e).__name__}: {_e}",
                      flush=True)
        _thr_boot.Thread(target=_boot_search_warm, name="boot-search-warm", daemon=True).start()

    # v1.31.0（第 30 轮补）：**图内文字侧车的自动补偿**。
    # 侧车"曾经写过、后来丢了"（实测同一页连丢两次：裁图在、`p3.zh.json` 不在）时，
    # 用户看到的是"图内文字全没了"，而旧实现只有一条静默告警。这里在启动时扫一遍：
    #   · 用 `data/figures/<doc>/.analyzed.json` 当"写过"的证据（写成功才登记）；
    #   · 有丢失就起一个**有预算上限**（默认 5 页）的后台任务重算，任务可被撤销；
    #   · 打印估算（每页 1 次 OCR + 该页翻译），跑完自停 —— 不做无界循环（$0.42 的教训）。
    def _boot_sidecar_scan() -> None:
        """启动期"侧车丢失扫描 + 排队修复"（v1.45 起默认后台线程）。

        为什么要挪：这一步遍历 `data/figures/` 全部侧车（实测 2,094 份、9p 上 3.9 s），
        与"能不能立刻打开页面"无关；旧实现同步执行 ⇒ 首屏白等 3.9 s。
        开关 `ZJNOTE_BOOT_SCAN_ASYNC=0` 回退到同步（与 v1.44 逐字一致）。
        """
        try:
            from zjnote.reading import figures as _figboot
            _loss = _figboot.scan_missing_sidecars(s)
            if _loss:
                from zjnote.llm import capability as _cap_boot
                _pf = _cap_boot.check(_live(), ["figure_ocr"], probe=False)
                if not _pf.get("ok"):
                    print("[startup] 图内文字侧车丢失 "
                          f"{len(_loss)} 页，但模型不可用（{_pf.get('code')}），跳过自动修复任务；"
                          "配置 Key 后可在阅读器手动重建", flush=True)
                    return
                from zjnote.api import jobs as _jobs_boot

                def _repair_boot():
                    from zjnote.llm.client import LLM
                    with LLM(_live()) as _llm:
                        return _figboot.repair_missing_sidecars(
                            _live(), _llm, _loss, budget_pages=5,
                            should_stop=_jobs_boot.should_stop,
                            on_page=lambda d, t: _jobs_boot.progress(d, t, f"补侧车 {d}/{t} 页"))

                _jid = _jobs_boot.submit(f"修复图内文字侧车 {min(len(_loss), 5)} 页", _repair_boot)
                print(f"[startup] 图内文字侧车丢失 {len(_loss)} 页 → 已排队修复任务 {_jid}"
                      f"（预算 {min(len(_loss), 5)} 页，可撤销）", flush=True)
            else:
                print("[startup] 图内文字侧车无丢失", flush=True)
            # v1.36.0（K5）：**key 分叉告警**挂到启动日志上 —— 本轮 bug 就是"界面显示 6eda、
            # 实际用 f6db"静默发生；只要配置引用与 secrets.json 不一致，启动时就该喊出来。
            try:
                for _w in ((s.raw or {}).get("_key_warnings") or []):
                    print(f"[startup] ⚠ api key 分叉：{_w}", flush=True)
            except Exception:
                pass
        except Exception as _e:                             # noqa: BLE001
            print(f"[startup] 侧车丢失扫描失败（不影响启动）：{type(_e).__name__}: {_e}", flush=True)

    # v1.45（P0）：**默认后台线程**跑上面的扫描；`ZJNOTE_BOOT_SCAN_ASYNC=0` 回退同步。
    # 同时把 key 分叉告警留在**同步**路径上（它是配置问题，必须立刻可见）。
    if not readonly:
        try:
            import os as _os_boot
            if str(_os_boot.environ.get("ZJNOTE_BOOT_SCAN_ASYNC", "1")).strip().lower() in (
                    "1", "true", "yes", "on"):
                import threading as _th_boot
                _th_boot.Thread(target=_boot_sidecar_scan, name="boot-sidecar-scan",
                                daemon=True).start()
            else:
                _boot_sidecar_scan()
        except Exception as _e:                                     # noqa: BLE001
            print(f"[startup] 启动期后台任务未启动（不影响启动）：{type(_e).__name__}: {_e}",
                  flush=True)

    # v1.53.7：启动后台重建切片表（含 set_fingerprint 回填）。
    # 旧库升级后表里没有集合指纹，若不回填，大纲 GET/编译会继续按旧 metadata 指纹误判
    # 「旧论文集」；refresh 实测 ~70s，放后台，不阻塞首屏。
    if not readonly:
        try:
            import threading as _th_sl
            def _boot_slices_refresh() -> None:
                try:
                    from zjnote.survey import slices as _sl_boot
                    _r = _sl_boot.refresh(s)
                    print(f"[startup] 切片表重建完成 {_r}", flush=True)
                except Exception as _e:                             # noqa: BLE001
                    print(f"[startup] 切片表重建失败（不影响启动）：{type(_e).__name__}: {_e}",
                          flush=True)
            _th_sl.Thread(target=_boot_slices_refresh, name="boot-slices-refresh",
                          daemon=True).start()
        except Exception as _e:                                     # noqa: BLE001
            print(f"[startup] 切片表后台重建未启动：{type(_e).__name__}: {_e}", flush=True)

    # 任务落库：绑定库 + 把上次没跑完的任务标成 interrupted（v1.9.0）
    # v1.48.0（R50-B1-04）：**这两条都是写**（UPDATE/DELETE），旧实现同步跑在启动路径上，
    # 库里压着长写事务时启动要等满 30 s。现在 `bind` 仍同步（纯内存 + 起落库线程，微秒级），
    # 两条清理延后 `_jobs_delay_s`（默认 1.5 s）在后台线程跑：启动就绪不依赖它们，
    # 失败只告警一次（不刷屏），下次启动会再来一遍。
    if not readonly:
        try:
            jobs.bind(s)          # 只绑定 settings + 起后台落库线程，**不写库**
        except Exception as _e:                                     # noqa: BLE001
            print(f"[startup] jobs.bind 失败（任务进度不落盘）：{type(_e).__name__}: {_e}",
                  flush=True)

        def _boot_jobs_housekeeping() -> None:
            _time.sleep(max(0.0, _jobs_delay_s))
            # ① 上次没跑完 → interrupted。v1.48.0（MC11-H6）：**只动"启动时刻之前就存在、
            #    且已超过阈值未更新"的行** —— 旧实现无条件 UPDATE 全部 queued/running，
            #    会把另一实例（如实验里 server1 正在导入）的任务、以及本进程启动后刚提交
            #    的任务（启动侧车修复任务）一起误标成 interrupted。
            _stale = _boot_float("ZJNOTE_INTERRUPT_STALE_S", 120.0)
            for attempt in (1, 2, 3):
                try:
                    n = jobs.mark_interrupted(before_ts=_boot_ts, stale_s=_stale)
                    if n == -2:                       # 库正被别的进程写 ⇒ 可能还有实例在跑任务
                        if attempt < 3:
                            _time.sleep(2.5)
                            continue
                        print("[startup] 上次任务状态未清理：启动期间库一直有外部写入"
                              "（可能还有另一个实例在跑任务，不动它的行）", flush=True)
                    elif n > 0:
                        print(f"[startup] 上次未完成任务标记 interrupted：{n} 条"
                              f"（仅限启动前存在且 >{_stale:.0f}s 未更新的）", flush=True)
                    elif n == -1:
                        raise RuntimeError("库不可用或写失败")
                    break
                except Exception as e:                                  # noqa: BLE001
                    if attempt < 3:
                        _time.sleep(2.0)
                        continue
                    print(f"[startup] 后台 mark_interrupted 失败（不影响启动，下次启动重来）："
                          f"{type(e).__name__}: {e}", flush=True)
            # ② 任务历史清理（数量+时间双保留，v1.18.0 R17-⑤）
            for attempt in (1, 2, 3):
                try:
                    r = jobs.prune()
                    if isinstance(r, dict) and r.get("removed"):
                        print(f"[startup] 任务历史清理：{r}", flush=True)
                    break
                except Exception as e:                                  # noqa: BLE001
                    if attempt < 3:
                        _time.sleep(2.0)
                        continue
                    print(f"[startup] 后台 prune 失败（不影响启动，下次启动重来）："
                          f"{type(e).__name__}: {e}", flush=True)

        _thr_boot.Thread(target=_boot_jobs_housekeeping, name="boot-jobs-housekeeping",
                         daemon=True).start()
    # v1.21.0（§8 自动回收）：起服务时**后台**清一批 `.work/` 下 2 天前的 QA 残留。
    # 放后台线程：绝不阻塞启动；`maybe_sweep` 自带 30 分钟节流，重复起服务不会反复扫。
    if not readonly:
        try:
            import threading as _thr

            from zjnote.qa import workgc as _workgc
            _thr.Thread(
                target=lambda: _workgc.maybe_sweep(s.library_root, every_s=1800.0,
                                                   max_items=800, budget_s=120.0),
                daemon=True, name="workgc").start()
            # v1.39.0（第三十九轮 P1）：**周期性内存卫生**（默认每 10 分钟一次）。
            # 为什么需要独立线程而不是挂在任务上：用户"手动翻页/开图卡/看版面"这些操作
            # 不经过后台任务，却同样会累积 MuPDF 内容流缓存与 glibc arena；
            # 实测老化实例 RSS 5.72 GB / 宿主 7.8 GB → `/papers` >90 s。
            # 开销：一次 `gc.collect()+store_shrink+malloc_trim` 约 20–60 ms（空闲时），
            # 只在没有活任务时做，避免和业务抢时间片；`ZJNOTE_MEM_HYGIENE_S=0` 可关闭。
            try:
                _mg = float(os.environ.get("ZJNOTE_MEM_HYGIENE_S") or 600.0)
            except Exception:
                _mg = 600.0
            if _mg > 0:
                def _mem_loop(_every: float = _mg) -> None:
                    from zjnote.core import meminfo as _mi
                    while True:
                        _time.sleep(min(_every, 60.0))
                        try:
                            if _has_live_jobs() > 0:
                                continue                  # 有任务在跑：让路，别抢
                            _mi.hygiene()
                        except Exception:
                            pass
                _thr.Thread(target=_mem_loop, daemon=True, name="mem-hygiene").start()
        except Exception:
            pass
    app = FastAPI(title="zjnote", version=__version__,
                  description="本地优先的科研阅读与问答工作台", docs_url="/api/docs",
                  openapi_url="/api/openapi.json")

    @app.middleware("http")
    async def _no_store_json(request, call_next):
        """JSON 接口一律 `no-store`（v1.15.0，R13-①）。

        为什么必须加：版面/图区 sidecar 会随读时算法更新而变，但响应没有 Cache-Control，
        浏览器按"启发式缓存"把 `/api/v1/doc/layout` 的旧 JSON 留在磁盘缓存里 —— 实测
        重抽后 headless 仍渲染出**旧块表**（页首还挂着已删掉的页眉卡），用户那边也可能
        看到隔夜版面。图片类接口（page.png / figure_img）保持可缓存：它们本来就按 rect 分文件。
        """
        resp = await call_next(request)
        try:
            ctype = resp.headers.get("content-type") or ""
            path = request.url.path
            if path.startswith("/api/") and "json" in ctype:
                resp.headers["Cache-Control"] = "no-store"
            elif path == "/" or path.startswith(("/js/", "/css/")):
                # v1.16.0（R14-P0）：**必须回源校验**。没有它，浏览器会把旧 JS 一直用下去。
                resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        except Exception:
            pass
        return resp

    @app.middleware("http")
    async def _papers_cache_invalidate(request, call_next):
        """R52：任何**写请求**完成后清空文献池快照（1.5s TTL 之外的兜底）。

        为什么放在 middleware：写入口很多（导入/翻译/元数据编辑/删除/批量任务），
        逐处加钩子容易漏；这里只看 method，代价是一次 `dict.clear()`。
        """
        resp = await call_next(request)
        try:
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                _papers_cache_bump()
        except Exception:                                            # noqa: BLE001
            pass
        return resp

    # ------------------------------------------------- 会话生命周期（v1.35.0·P3）
    # 用户 2026-11-15：*"只保留网页界面窗口，不想看到网页打开后 zjnote launcher 或者
    # zjnote server 还在继续工作"*。落地方式（已确认决策：**关闭网页 = 停止服务**）：
    #   · 页面卸载时 `sendBeacon` 发一次"告别" → 服务端在没有后台任务时立刻退出；
    #   · 有任务在跑则记 `_EXIT_WHEN_IDLE`，等任务结束再退（绝不半路掐掉批量翻译）；
    #   · `ZJNOTE_STAY=1` 时永不自动退出（调试/长驻场景的逃生阀）；
    #   · 设置页/菜单里的「停止服务」走 `POST /api/v1/shutdown`（仅回环 + 需 confirm）。
    _PRESENCE = {"bye": 0.0, "exit_at": 0.0, "exit_when_idle": False,
                 "grace": 10.0, "started": _time.time()}

    def _has_live_jobs() -> int:
        try:
            from zjnote.api import jobs as _jm
            return sum(1 for j in _jm.list_jobs(limit=50)
                       if j.get("status") in ("queued", "running"))
        except Exception:
            return 0

    def _leave_now(reason: str) -> None:
        """延迟 0.8 s 退出（先把 HTTP 响应发完），走 `os._exit` 保证不留僵尸线程。"""
        import os as _os
        import threading as _th

        def _die() -> None:
            try:
                print(f"[zjnote] 退出：{reason}", flush=True)
            except Exception:
                pass
            _os._exit(0)

        _th.Timer(0.8, _die).start()

    def _maybe_exit(reason: str) -> bool:
        import os as _os
        if str(_os.environ.get("ZJNOTE_STAY") or "").strip() in ("1", "true", "yes"):
            return False
        if _has_live_jobs() > 0:
            _PRESENCE["exit_when_idle"] = True
            return False
        _leave_now(reason)
        return True

    def _start_exit_monitor() -> None:
        """后台每 5 s 看一眼"排队等退出"（有任务时告别 → 任务结束再退）。"""
        if _PRESENCE.get("monitor"):
            return
        _PRESENCE["monitor"] = True
        import threading as _th

        def _loop() -> None:
            while True:
                _time.sleep(5.0)
                try:
                    if _PRESENCE.get("exit_when_idle") and _has_live_jobs() == 0:
                        _leave_now("后台任务已结束（页面此前已关闭）")
                        return
                    _at = float(_PRESENCE.get("exit_at") or 0.0)
                    if _at and _time.time() >= _at and _has_live_jobs() == 0:
                        _leave_now("网页已关闭（宽限期已过，没有新页面连上）")
                        return
                    if _at and _time.time() >= _at and _has_live_jobs() > 0:
                        _PRESENCE["exit_when_idle"] = True
                        _PRESENCE["exit_at"] = 0.0
                except Exception:
                    continue

        _th.Thread(target=_loop, name="zjnote-exit-monitor", daemon=True).start()

    @app.post("/api/v1/presence")
    def presence(payload: dict = Body(default={})):
        """页面心跳 / 告别。`{"bye": true}` = 最后一个页面已关闭。"""
        _start_exit_monitor()
        if not bool(payload.get("bye")):
            # 心跳 = "页面还活着" → 撤销待退出（刷新/跳转就是靠这条活下来的）
            _PRESENCE["bye"] = 0.0
            _PRESENCE["exit_at"] = 0.0
            return {"ok": True, "auto_exit": str(os.environ.get("ZJNOTE_STAY") or "") == ""}
        import time as _t
        # v1.35.0（P3 修正 2）：**stay 模式必须在告别分支就短路**。
        # 实测教训：加了 10 s 宽限后，`ZJNOTE_STAY=1` 只护住了"立即退出"那条路，
        # 宽限到点仍会 `_leave_now` → 门禁里 Playwright 关页 10 s 后服务被杀，
        # 后面三条活体门全变成 `ERR_CONNECTION_REFUSED`（本轮就是 8/11 而非 10/11 的原因）。
        if str(os.environ.get("ZJNOTE_STAY") or "").strip() in ("1", "true", "yes"):
            return {"ok": True, "exiting": False, "stay": True,
                    "note": "ZJNOTE_STAY=1：不自动退出（调试/门禁模式）"}
        _PRESENCE["bye"] = _t.time()
        live = _has_live_jobs()
        if live:
            _PRESENCE["exit_when_idle"] = True
            return {"ok": True, "exiting": False, "live_jobs": live,
                    "note": f"仍有 {live} 个后台任务在跑，结束后自动退出"}
        # v1.35.0（P3 修正）：**不立刻退出**，给 10 s 宽限。
        # 原因（实测）：刷新页面、站内跳转、门禁里 Playwright 关页都会触发 `pagehide` ——
        # 立刻退出会把"刷新一下服务就没了"变成新 bug。宽限期内只要有**新的心跳**就撤销退出。
        _PRESENCE["exit_at"] = _PRESENCE["bye"] + _PRESENCE["grace"]
        return {"ok": True, "exiting": False, "grace_s": _PRESENCE["grace"],
                "note": f"{_PRESENCE['grace']:.0f}s 内若没有新页面连上就退出"}

    @app.get("/api/v1/presence/state")
    def presence_state():
        """给门禁/排障看的状态（是否已收到告别、是否排队等待退出）。"""
        return {"ok": True, "bye": _PRESENCE["bye"],
                "exit_when_idle": bool(_PRESENCE["exit_when_idle"]),
                "live_jobs": _has_live_jobs(),
                "stay": str(os.environ.get("ZJNOTE_STAY") or "")}

    @app.post("/api/v1/shutdown")
    def shutdown(request: Request, payload: dict = Body(default={})):
        """**停止服务**（仅本机回环 + 必须显式 `confirm:"stop"`）。

        为什么两道闸：这条接口会结束进程，绝不能是个 GET 就能触发的"随便点一下就没了"；
        非回环来源一律 403（防止局域网里别的机器把服务停掉）。
        """
        try:
            host = (request.client.host if request.client else "") or ""
        except Exception:
            host = ""
        if host not in ("127.0.0.1", "::1", "localhost", ""):
            return _err(f"只允许本机调用（来源 {host}）", "", 403)
        if str(payload.get("confirm") or "") != "stop":
            return _err('需要 confirm:"stop" 以防误触', "", 400)
        live = _has_live_jobs()
        if live and not bool(payload.get("force")):
            return _err(f"还有 {live} 个后台任务在跑（要强停请带 force=true）", "", 409)
        _leave_now("用户请求停止服务")
        return {"ok": True, "stopping": True, "live_jobs": live}

    # ---------------------------------------------------------------- health
    # ---- R52 客户端性能诊断（默认关闭；`ZJNOTE_DIAG=1` 时启用）----------------
    # 为什么需要：用户感知的"翻页卡"包含浏览器渲染与并发请求，curl 量不到。
    # 页面在 `?perf=1` 下把真实时钟的翻页耗时 POST 到这里，性能门/回归脚本再读走。
    # 只在显式环境变量下注册，正常使用不改变任何 API 面。
    if str(os.environ.get("ZJNOTE_DIAG") or "") == "1":
        _DIAG_PERF: dict = {"latest": None, "updated_at": ""}

        @app.post("/api/v1/diag/client-perf")
        def diag_client_perf(payload: dict = Body(default={})):
            _DIAG_PERF["latest"] = payload
            _DIAG_PERF["updated_at"] = _time.strftime("%Y-%m-%dT%H:%M:%S")
            return {"ok": True}

        @app.get("/api/v1/diag/client-perf")
        def diag_client_perf_get():
            return dict(_DIAG_PERF)

    @app.get("/api/v1/ready")
    def ready():
        """轻量就绪探针（v1.54.0）：不做任何 COUNT/统计/预算查询；启动器/复用扫描用它。

        `/health` 要跑库统计与预算（冷库 2.8s+，大库/预热时更慢）；启动器每 200ms 轮询健康
        会与 FTS 预热争用，实测出现「后台启动未就绪（90s）→回退前台」。ready 只报版本/pid。
        """
        import zjnote as _z
        return {"ok": True, "version": getattr(_z, "__version__", "unknown"),
                "pid": os.getpid(), "build": "ready"}

    @app.get("/api/v1/health")
    def health():
        """健康检查 + 首页统计。

        v1.22.0（R21-③）：**这条接口是启动阻塞点**（前端 `boot()` 等它才渲染任何视图）。
        旧实现每次跑 8 个 `COUNT(*)` + `chunks` 分组 + 用量汇总，1.3 GB 库放在 `/mnt/e`
        上实测 2.8 s —— 用户看到的就是"点任何页签都要等好几秒"。
        现在：统计与用量上限走 60 s 记忆（写路径会清），版本/构建号仍然实时。
        """
        from zjnote.core import memo

        def _stats():
            conn = store.connect(s)
            try:
                return store.stats(conn)
            finally:
                conn.close()
        st = memo.get_swr("health:stats", 60, _stats)
        from zjnote.llm import budget

        def _budget():
            conn = store.connect(s)
            try:
                return budget.check(s, conn)
            finally:
                conn.close()
        b = memo.get_swr("usage:budget", 60, _budget)
        # v1.36.0（K3）：暴露"实际在用的 key"（只尾 4 位 + 来源），让界面/门禁能核对
        # "设置页显示的那把 == 运行时用的那把"（本轮 bug 正是两者静默分叉）。
        _llm_key: dict = {}
        try:
            from zjnote.config import resolve_secret as _rs
            _cur = _live()
            _pf = str(_cur.route("translate").get("profile") or "")
            _ref = str((_cur.providers.get(_pf) or {}).get("api_key_ref") or "")
            _k = _rs(_ref) or ""
            _llm_key = {"profile": _pf, "tail4": _k[-4:] if _k else "",
                        "source": ("secret" if _ref.startswith("secret:") else
                                   "env" if _ref.startswith("env:") else
                                   "file" if _ref.startswith("file:") else "plain")}
        except Exception:
            _llm_key = {}
        return {"llm_key": _llm_key, "ok": True, "version": __version__, "build": BUILD_ID,
                "library": str(s.library_root),
                "data_dir": str(s.data_dir), "stats": st, "budget": b,
                # v1.48.0（R50-B1-04）：迁移状态（**只增字段**，旧读兼容）。
                #   ok      = 本次启动的迁移已落地；
                #   pending = 启动时库被写锁占着，已转后台重试（服务照常可用）；
                #   failed  = 后台重试用尽（`migrations_last_error` 点名原因，下次启动再试）。
                # 注意：这条**不做任何 provider 全量探测/网络请求** —— 启动首屏的健康路由
                # 必须是纯本地、毫秒级（providers 列表走按需的 `/api/v1/providers`）。
                "migrations": _MIG["status"],
                "migrations_attempts": int(_MIG["attempts"]),
                **({"migrations_last_error": str(_MIG["last_error"])[:300]}
                   if _MIG.get("last_error") else {})}

    @app.get("/api/v1/stats")
    def stats_lite(fresh: bool = False):
        """**顶栏计数**（v1.32.0 / 第 31 轮）：只回 3 个便宜计数，3 s 记忆。

        为什么不复用 `/api/v1/health`：那条要跑 8 个 COUNT + chunks 分组，1.4 GB 库实测 **2.8 s**，
        还得带 token 用量与 build；顶栏要的是"导入完立刻能变"的轻量轮询。
        """
        from zjnote.core import memo

        def _build_lite():
            conn = store.connect(s)
            try:
                row = conn.execute(
                    "SELECT (SELECT COUNT(*) FROM documents), (SELECT COUNT(*) FROM chunks),"
                    " (SELECT COUNT(*) FROM page_layout)").fetchone()
                return {"documents": int(row[0] or 0), "chunks": int(row[1] or 0),
                        "pages": int(row[2] or 0), "at": _time.strftime("%H:%M:%S")}
            finally:
                conn.close()
        key = "stats:lite"
        if fresh:
            try:
                memo.invalidate(key)
            except Exception:
                pass
        return memo.get_swr(key, 3, _build_lite)

    @app.get("/api/v1/doctor")
    def doctor():
        from zjnote.llm import providers
        conn = store.connect(s)
        store.migrate(s, conn)
        # v1.48.0（R50-B1-04）：迁移成功也把 health 状态推回 ok —— 启动时库被写锁占着
        # （health 报 pending/failed）时，用户/门禁点一次 doctor 就能确认迁移已落地。
        try:
            with _MIG_LOCK:
                _MIG.update({"status": "ok", "last_error": ""})
        except Exception:                                          # noqa: BLE001
            pass
        try:
            try:
                from zjnote.reading import figures as _figdoc
                _fig_losses = len(_figdoc.scan_missing_sidecars(s))
            except Exception:
                _fig_losses = -1
            return {"version": __version__, "library": str(s.library_root),
                    "data_dir": str(s.data_dir), "db": str(s.db_path),
                    "fig_sidecar_losses": _fig_losses,
                    "providers": providers.list_profiles(s), "stats": store.stats(conn)}
        finally:
            conn.close()

    # ---------------------------------------------------------------- papers
    @app.get("/api/v1/papers")
    def papers(q: str = "", domain: str = "", status: str = "", per: int = 40,
               page: int = 1, sort: str = "added", order: str = "desc",
               translated: str = "", tax: str = "", collection: str = "",
               doc_type: str = "", meta_status: str = "", response: Response = None):
        # R52（用户诉求：后台任务运行时前端也要快）：把"全库级"统计降到"当前页级"，
        # 并给响应级 1.5s 快照（写请求会 bump）。`ZJNOTE_PAPERS_FAST=0` 完全回退旧行为。
        fast = str(os.environ.get("ZJNOTE_PAPERS_FAST") or "1") != "0"
        _t0 = _time.perf_counter()
        per = max(1, min(per, 200))
        page = max(1, int(page or 1))
        _key = "\x1f".join(str(x) for x in (q, domain, status, per, page, sort, order,
                                           translated, tax, collection, doc_type, meta_status))
        if fast:
            # 后台进程（导入/回填）直接写库不会走 HTTP 中间件；用 data_version 兜底失效，
            # 否则用户会看到"导入完成但列表里还没有新论文"（实测 doctype 回归测试抓到的就是这个）。
            _dv = _db_data_version(s)
            if _dv is not None and _dv != _PAPERS_DBVER[0]:
                _PAPERS_DBVER[0] = _dv
                _papers_cache_bump()
            _hit = _PAPERS_CACHE.get(_key)
            if _hit and (_time.time() - _hit[0]) < _PAPERS_TTL:
                if response is not None:
                    response.headers["Server-Timing"] = 'papers;dur=0.0;desc="cache"'
                return _hit[1]
        rows = _papers_docs_rows(s) if fast else [
            dict(r) for r in (lambda c: (c.execute(
                "SELECT doc_id, domain, paper_id, title, year, venue, status,"
                " tags_json, bibkey, added, has_pdf, has_note FROM documents").fetchall(),
                c.close()))(store.connect(s))[0]]
        _t_db = (_time.perf_counter() - _t0) * 1000
        tax_map = _papers_tax_map(s)
        coll_of: dict[str, list[dict]] = _papers_collections(s)
        allowed_ids = (_papers_filter_ids(s, doc_type, meta_status)
                       if (doc_type or meta_status) else None)
        items = []
        ql = q.strip().lower()
        for r in rows:
            d = dict(r)
            for _k in ("doc_type", "meta_status", "publisher", "degree", "advisor", "isbn"):
                d.setdefault(_k, None)
            _tx = tax_map.get(d["doc_id"]) or {}
            d["tax"] = {"discipline": _tx.get("discipline"), "field": _tx.get("field"),
                        "topic": _tx.get("topic"), "topics": _tx.get("topics") or [],
                        "status": _tx.get("status"), "confidence": _tx.get("confidence"),
                        "source": _tx.get("source")} if _tx else None
            _cols = coll_of.get(d["doc_id"]) or []
            d["collections"] = [c["name"] for c in _cols]
            d["collection_slugs"] = [c["slug"] for c in _cols]
            if domain and d["domain"] != domain:
                continue
            if tax and (d["tax"] or {}).get("topic") != tax:
                continue
            if collection and collection not in d["collection_slugs"]:
                continue
            if status and (d.get("status") or "") != status:
                continue
            if allowed_ids is not None and d["doc_id"] not in allowed_ids:
                continue
            if ql and ql not in (d.get("title") or "").lower() \
                    and ql not in (d.get("paper_id") or "").lower() \
                    and ql not in (d.get("bibkey") or "").lower():
                continue
            try:
                d["tags"] = json.loads(d.pop("tags_json") or "[]")
            except Exception:                                        # noqa: BLE001
                d["tags"] = []
            items.append(d)
        _sort_papers(items, sort, order)
        _mark_new(items)
        # 译文筛选才需要全量计数（少用路径）；默认列表只给当前页补，省掉 9p 全盘扫描。
        if translated:
            tr_full = _translation_pages_cached(s)
            lp_full = _layout_pages_cached(s)
            kept = []
            for d in items:
                _tp = tr_full.get(d["doc_id"], 0)
                d["translated_pages"] = _tp
                d["total_pages"] = lp_full.get(d["doc_id"], 0)
                d["has_translation"] = _tp > 0
                if translated == "1" and _tp <= 0:
                    continue
                if translated == "0" and _tp > 0:
                    continue
                kept.append(d)
            items = kept
        total = len(items)
        start = (page - 1) * per
        page_items = items[start:start + per]
        if not translated:
            _ids = [x["doc_id"] for x in page_items]
            if fast:
                # 先吃全量 SWR 缓存（一次扫描 173 目录，命中后所有页都免费）；
                # 只有新导入/尚未进缓存的 doc 才退化为单篇 40 目录扫描（很少见）。
                tr_full2 = _translation_pages_cached(s)
                tr_p = {i: tr_full2[i] for i in _ids if i in tr_full2}
                _miss = [i for i in _ids if i not in tr_full2]
                if _miss:
                    tr_p.update(_translation_pages_for(s, _miss))
                lp_full2 = _layout_pages_cached(s)
                lp_p = {i: lp_full2[i] for i in _ids if i in lp_full2}
            else:
                tr_p = _translation_pages(s)
                lp_p = _layout_pages_all(s)
            for x in page_items:
                x["translated_pages"] = tr_p.get(x["doc_id"], 0)
                x["total_pages"] = lp_p.get(x["doc_id"], 0)
                x["has_translation"] = x["translated_pages"] > 0
        # v1.48.0（B2-04）：类型/状态 + 出版/学位字段**只给当前页**补（PK 查找，真库 40 条约
        # 0.7 ms）。理由同上：主查询必须留在覆盖索引上（全表加列 3.4→195 ms、全表 json_extract
        # 3.4→~210 ms 都不可接受）；详情页仍从 meta.json 真源直读，所以"编辑后立刻一致"不受影响。
        if page_items:
            conn = None
            try:
                conn = store.connect(s, readonly=True)
                # 分块：`per` 最大 200，但"全选所有"可能一次要整库
                extra: dict[str, dict] = {}
                ids = [x["doc_id"] for x in page_items]
                for i in range(0, len(ids), 400):
                    part = ids[i:i + 400]
                    ph = ",".join("?" * len(part))
                    try:
                        q = ("SELECT doc_id, doc_type, meta_status,"
                             " json_extract(meta_json,'$.publisher') AS publisher,"
                             " json_extract(meta_json,'$.degree') AS degree,"
                             " json_extract(meta_json,'$.advisor') AS advisor,"
                             " json_extract(meta_json,'$.isbn') AS isbn FROM documents"
                             f" WHERE doc_id IN ({ph})")
                        for r in conn.execute(q, part).fetchall():
                            extra[r["doc_id"]] = dict(r)
                    except sqlite3.OperationalError:      # 老库缺 doc_type/meta_status 列
                        q = ("SELECT doc_id,"
                             " json_extract(meta_json,'$.publisher') AS publisher,"
                             " json_extract(meta_json,'$.degree') AS degree,"
                             " json_extract(meta_json,'$.advisor') AS advisor,"
                             " json_extract(meta_json,'$.isbn') AS isbn FROM documents"
                             f" WHERE doc_id IN ({ph})")
                        for r in conn.execute(q, part).fetchall():
                            extra[r["doc_id"]] = dict(r)
                for x in page_items:
                    e = extra.get(x["doc_id"]) or {}
                    x["doc_type"] = e.get("doc_type")
                    x["meta_status"] = e.get("meta_status")
                    x["publisher"] = e.get("publisher")
                    x["degree"] = e.get("degree")
                    x["advisor"] = e.get("advisor")
                    x["isbn"] = e.get("isbn")
            except sqlite3.OperationalError as _e:  # r48-silent-ok: 极老 SQLite 无 JSON1 时字段留 None
                print(f"[papers] meta 派生字段不可读（{type(_e).__name__}: {_e}）；返回空值", flush=True)
            finally:
                if conn is not None:
                    conn.close()
        # v1.48.0（B2-04）：类型/状态 + 出版/学位字段**只给当前页**补（PK 查找，真库 40 条约
        # 0.7 ms）。理由同上：主查询必须留在覆盖索引上（全表加列 3.4→195 ms、全表 json_extract
        # 3.4→~210 ms 都不可接受）；详情页仍从 meta.json 真源直读，所以"编辑后立刻一致"不受影响。
        if page_items:
            conn = None
            try:
                conn = store.connect(s, readonly=True)
                # 分块：`per` 最大 200，但"全选所有"可能一次要整库
                extra: dict[str, dict] = {}
                ids = [x["doc_id"] for x in page_items]
                for i in range(0, len(ids), 400):
                    part = ids[i:i + 400]
                    ph = ",".join("?" * len(part))
                    try:
                        q = ("SELECT doc_id, doc_type, meta_status,"
                             " json_extract(meta_json,'$.publisher') AS publisher,"
                             " json_extract(meta_json,'$.degree') AS degree,"
                             " json_extract(meta_json,'$.advisor') AS advisor,"
                             " json_extract(meta_json,'$.isbn') AS isbn FROM documents"
                             f" WHERE doc_id IN ({ph})")
                        for r in conn.execute(q, part).fetchall():
                            extra[r["doc_id"]] = dict(r)
                    except sqlite3.OperationalError:      # 老库缺 doc_type/meta_status 列
                        q = ("SELECT doc_id,"
                             " json_extract(meta_json,'$.publisher') AS publisher,"
                             " json_extract(meta_json,'$.degree') AS degree,"
                             " json_extract(meta_json,'$.advisor') AS advisor,"
                             " json_extract(meta_json,'$.isbn') AS isbn FROM documents"
                             f" WHERE doc_id IN ({ph})")
                        for r in conn.execute(q, part).fetchall():
                            extra[r["doc_id"]] = dict(r)
                for x in page_items:
                    e = extra.get(x["doc_id"]) or {}
                    x["doc_type"] = e.get("doc_type")
                    x["meta_status"] = e.get("meta_status")
                    x["publisher"] = e.get("publisher")
                    x["degree"] = e.get("degree")
                    x["advisor"] = e.get("advisor")
                    x["isbn"] = e.get("isbn")
            except sqlite3.OperationalError as _e:  # r48-silent-ok: 极老 SQLite 无 JSON1 时字段留 None
                print(f"[papers] meta 派生字段不可读（{type(_e).__name__}: {_e}）；返回空值", flush=True)
            finally:
                if conn is not None:
                    conn.close()
        _out = {"total": total, "page": page, "per": per, "items": page_items}
        if response is not None:
            _parts = [f'db;dur={_t_db:.1f}']
            if fast:
                _parts.append(f'total;dur={(_time.perf_counter() - _t0) * 1000:.1f}')
            response.headers["Server-Timing"] = "papers;dur=%.1f, %s" % (
                (_time.perf_counter() - _t0) * 1000, ", ".join(_parts))
        if fast:
            _PAPERS_CACHE[_key] = (_time.time(), _out)
        return _out

    @app.get("/api/v1/doc/citations")
    def doc_citations(doc_id: str, style: str = ""):
        """**一篇文献的多种引用格式**（v1.33.0 第 32 轮·C；用户第 ④ 条）。

        `style` 为空 → 返回全部（`auto/gbt7714/ieee/acl/bibtex/plain`）；
        指定一个 → 只返回那一个（复制单个风格时更省）。**不返回笔记/分类**，比 `/paper` 轻。
        """
        if not doc_id:
            return _err("缺 doc_id", "")
        from zjnote.core import cite as cite_mod
        # 不存在的 doc 直接 404（旧 `/paper` 也是这样），别让"渲染失败文案"混进可复制字段
        try:
            _dom, _pid = F.split_doc_id(doc_id)
            if not (F.paper_dir(_live(), _dom, _pid) / "meta.json").is_file():
                return _err(f"论文不存在: {doc_id}", "", 404)
        except Exception:
            pass
        styles = list(cite_mod.STYLES)
        want = [style] if style else styles
        out: dict[str, str] = {}
        for st in want:
            if st not in styles:
                return _err(f"不支持的引用风格：{st}（可选 {', '.join(styles)}）", "", 400)
            try:
                out[st] = cite_mod.render_one(_live(), doc_id, st)
            except Exception as e:                              # noqa: BLE001
                out[st] = f"[引用渲染失败: {e}]"
        is_cjk = False
        try:
            is_cjk = bool(cite_mod._is_cjk_record(
                cite_mod._meta_of(_live(), doc_id)))
        except Exception:
            pass
        # v1.37.0（P2e）：把"这条引用缺哪些字段"一并返回 —— 界面用**红色标记**明确信息空缺，
        # 而不是让渲染器编一个占位值（用户红线：不确定就空着，不许编造）。
        _missing: list = []
        try:
            from zjnote.ingest import enrich as _en
            _m = cite_mod._meta_of(_live(), doc_id)
            _missing = _en.missing_fields(_m)
        except Exception:
            _missing = []
        return {"doc_id": doc_id, "styles": styles, "default": "auto",
                "is_cjk": is_cjk, "citations": out, "missing": _missing}

    @app.get("/api/v1/paper")
    def paper(doc_id: str):
        domain, pid = F.split_doc_id(doc_id)
        pdir = F.paper_dir(s, domain, pid)
        if not pdir.is_dir():
            return _err(f"论文不存在: {doc_id}", "先运行 zjnote index build", 404)
        meta = F.load_json(pdir / "meta.json", {}) or {}
        note = ""
        if (pdir / "note.md").exists():
            note = (pdir / "note.md").read_text(encoding="utf-8", errors="replace")
        cites = {}
        # v1.33.0（第 32 轮·C）：多一种 ACL，并给一个 `auto`（中文→GB/T，英文→IEEE）
        for style in ("auto", "gbt7714", "ieee", "acl", "bibtex", "plain"):
            try:
                cites[style] = cite_mod.render_one(s, doc_id, style)
            except Exception as e:
                cites[style] = f"[引用渲染失败: {e}]"
        from zjnote.notes import service as notes_svc
        try:
            from zjnote.ingest import classify as _clf
            tx = (_clf.load_tax(s, [doc_id]) or {}).get(doc_id)
        except Exception:
            tx = None
        # v1.48.0（B2-04）：详情**只增字段**（类型/状态/出版与学位字段 + 可编辑面描述）。
        # 真源是 meta.json；meta 里没有时用 `documents` 列兜底（B2-03 回填写进 DB 的情况）。
        _db_dt, _db_ms = None, None
        try:
            conn = store.connect(s)
            try:
                row = conn.execute("SELECT doc_type, meta_status FROM documents WHERE doc_id=?",
                                   (doc_id,)).fetchone()
                if row:
                    _db_dt, _db_ms = row["doc_type"], row["meta_status"]
            finally:
                conn.close()
        except sqlite3.OperationalError:       # 老库前半迁移：没有这两列
            _db_dt, _db_ms = None, None
        from zjnote.ingest import doctype as _dtm
        return {"doc_id": doc_id, "meta": meta, "note_md": note, "citations": cites,
                "notes": notes_svc.list_notes(s, doc_id=doc_id),
                "tax": tx,
                "doc_type": meta.get("doc_type") or _db_dt,
                "meta_status": meta.get("meta_status") or _db_ms,
                "publisher": meta.get("publisher") or "",
                "isbn": meta.get("isbn") or "",
                "degree": meta.get("degree") or "",
                "advisor": meta.get("advisor") or "",
                # 界面据此渲染「编辑元数据」表单（字段分组 + 下拉选项），不写死在前端
                "meta_edit": {"fields": list(META_EDIT_FIELDS),
                              "doc_types": list(_dtm.DOC_TYPES),
                              "meta_statuses": list(_dtm.META_STATUSES)},
                "has_pdf": bool(F.pdf_path(s, domain, pid, meta))}

    def _refresh_slices(blocking: bool = False):
        """重建切片表（失败不影响主流程，但**必须留下痕迹**）。

        v1.20.0（R19-⓪）：旧实现 `except Exception: pass` —— 切片刷新失败时综述页看不到新分类，
        用户与门禁都只能看到"没有那条切片"，查不出为什么（V40c 就这么红过）。
        现在把失败打到服务日志里，并返回错误串。

        v1.28.0（第六十四轮）：**默认改成后台线程**。现场实测：`slices.refresh()` 内部要跑
        `load_papers()`（本机 `/mnt/e` 上是 **67 s** 量级），而"加入分类/加入论文"的接口是**同步**
        调它 —— 于是页面点一下要卡 20–70 s，门禁 V40c 在这段时间里连 `/api/v1/collections`
        都会超时（实测我的复现脚本 POST 创建分类 120 s 没返回，而随后 `/surveys` 0.98 s 正常）。
        现在接口立刻返回、切片在后台重建；前端与门禁都是轮询 `/api/v1/surveys`，几秒后自然看到。
        `blocking=True` 保留给需要"调用返回即切片就绪"的场景（如 CLI）。
        """
        def _run():
            try:
                from zjnote.survey import slices as _sl
                r = _sl.refresh(s)
                print(f"[slices] refresh ok {r}", flush=True)
                return None
            except Exception as e:                               # noqa: BLE001
                print(f"[slices] refresh FAILED {type(e).__name__}: {e}", flush=True)
                return f"{type(e).__name__}: {e}"

        if blocking:
            return _run()
        try:
            import threading as _th
            _th.Thread(target=_run, name="zjnote-slices-refresh", daemon=True).start()
        except Exception as e:                                   # noqa: BLE001
            print(f"[slices] refresh dispatch FAILED {type(e).__name__}: {e}", flush=True)
        return None

    # ---------------------------------------------------- collections（R17-③）
    @app.get("/api/v1/collections")
    def collections_list(with_docs: bool = False):
        """手动分类列表（用户自己命名的研究分类）。"""
        from zjnote import collect as collect_mod
        return {"items": collect_mod.list_collections(s, with_docs=with_docs)}

    @app.post("/api/v1/collections")
    def collections_create(payload: dict = Body(...)):
        from zjnote import collect as collect_mod
        res = collect_mod.create(s, payload.get("name") or "",
                                 note=payload.get("note") or "",
                                 prompt=payload.get("prompt") or "",
                                 doc_ids=payload.get("doc_ids") or None)
        if res.get("ok"):
            _refresh_slices()      # 新建分类 → 综述页立刻能看到 col-- 切片
        return res if res.get("ok") else _err(res.get("error") or "创建失败", "", 400)

    @app.patch("/api/v1/collections/{slug:path}")
    def collections_update(slug: str, payload: dict = Body(...)):
        from zjnote import collect as collect_mod
        res = collect_mod.update(s, slug, name=payload.get("name"),
                                 note=payload.get("note"), prompt=payload.get("prompt"))
        return res if res.get("ok") else _err(res.get("error") or "更新失败", "", 404)

    @app.delete("/api/v1/collections/{slug:path}")
    def collections_delete(slug: str):
        from zjnote import collect as collect_mod
        res = collect_mod.delete(s, slug)
        if res.get("ok"):
            _refresh_slices()      # 删分类 → 其 col-- 切片同步消失（不留空切片）
        return res if res.get("ok") else _err(res.get("error") or "删除失败", "", 404)

    @app.get("/api/v1/collections/{slug:path}/docs")
    def collections_docs(slug: str):
        from zjnote import collect as collect_mod
        row = collect_mod.get(s, slug)
        if not row:
            return _err(f"分类不存在：{slug}", "", 404)
        return {"slug": slug, "doc_ids": collect_mod.docs_of(s, slug), "collection": row}

    @app.post("/api/v1/collections/{slug:path}/docs")
    def collections_docs_add(slug: str, payload: dict = Body(...)):
        """加入/移出论文：{"doc_ids": [...], "action": "add"|"remove"}。"""
        from zjnote import collect as collect_mod
        dids = [str(x) for x in (payload.get("doc_ids") or []) if x]
        act = str(payload.get("action") or "add")
        if not dids:
            return _err("缺 doc_ids", "")
        res = (collect_mod.add_docs(s, slug, dids) if act == "add"
               else collect_mod.remove_docs(s, slug, dids))
        if res.get("ok"):
            _refresh_slices()      # 成员变化 → 切片篇数/指纹同步
        return res if res.get("ok") else _err(res.get("error") or "操作失败", "", 404)

    @app.post("/api/v1/paper/tax")
    def paper_tax_set(payload: dict = Body(...)):
        """手动指定一篇的学科分类（写 source='manual'，自动重分类不再覆盖）。"""
        from zjnote.ingest import classify as _clf
        did = payload.get("doc_id")
        if not did:
            return _err("缺 doc_id", "")
        res = _clf.set_manual(s, did, topic=payload.get("topic") or "",
                              discipline=payload.get("discipline") or "",
                              field=payload.get("field") or "")
        return res if res.get("ok") else _err(res.get("error") or "设置失败", "", 400)

    @app.patch("/api/v1/paper/meta")
    def paper_meta_edit(payload: dict = Body(...), request: Request = None):
        """**改元数据**（B2-04）：白名单字段 + 校验 + 审计 + 原子写 + 派生刷新。

        为什么要这个端点：非标准 PDF（扫描件/CNKI/自出版/预印本）的标题、作者、年份、
        类型、出版社、ISBN、学位、导师在入库后**只能靠重导入纠正**，而界面此前只能改分类
        （`POST /paper/tax`）。用户诉求「能自己把元数据改对」因此落在这里。

        - 白名单：`title/authors/year/venue/doi/arxiv/doc_type/meta_status/publisher/isbn/degree/advisor`
          （未知键 → 400；`status/tags/added` 等用户字段与派生列不可写，也不被删除）；
        - 校验：空标题拒绝、年份 1800–2100、`doc_type`/`meta_status` 枚举；
        - 只读：`create_app(readonly=True)`（P1-1 隔离 / 真库只读回归）→ 403；
        - `dry_run=true`：只回 before/after，**零字节写出**（不写审计，因为没改数据）；
        - 写入：审计先行 → `meta.json` 原子写（沿用原缩进，未编辑字段逐字节不变）→
          `documents` 行 + meta 块 + `ref.bib` 即时刷新（改完列表/详情/引用立刻一致）。
        """
        if readonly:
            # 只读判据是**建 app 时的开关**（P1-1 隔离）：`_writes.readonly()` 是线程本地的
            # 写原语守卫，HTTP 请求在别的线程执行，不能拿它当 API 级只读判据。
            return _err("只读模式：元数据编辑被拒绝（服务以只读启动）",
                        "以非只读方式启动服务后可写", 403)
        if not isinstance(payload, dict):
            return _err("请求体必须是 JSON 对象", "")
        unknown = sorted(set(payload) - set(META_EDIT_FIELDS) - set(META_EDIT_RESERVED))
        if unknown:
            return _err(f"不允许的字段：{', '.join(unknown)}",
                        f"可编辑字段：{', '.join(META_EDIT_FIELDS)}（只读/派生字段不可写）", 400)
        did = str(payload.get("doc_id") or "").strip()
        if not did:
            return _err("缺 doc_id", "形如 domain/paper_id，见 /api/v1/papers 的 doc_id")
        flat = {k: v for k, v in payload.items() if k not in META_EDIT_RESERVED}
        nested = payload.get("fields")
        if nested is not None:
            if not isinstance(nested, dict):
                return _err("fields 必须是对象", "")
            bad = sorted(set(nested) - set(META_EDIT_FIELDS))
            if bad:
                return _err(f"不允许的字段：{', '.join(bad)}",
                            f"可编辑字段：{', '.join(META_EDIT_FIELDS)}", 400)
            dup = sorted(set(flat) & set(nested))
            if dup:
                return _err(f"字段重复给出：{', '.join(dup)}",
                            "字段放在顶层或 fields 里，二选一")
            raw = dict(nested)
            raw.update(flat)
        else:
            raw = flat
        if not raw:
            return _err("没有可编辑字段", f"可编辑：{', '.join(META_EDIT_FIELDS)}")
        try:
            upd = _meta_edit_clean(raw)
        except ValueError as e:
            return _err(str(e), "", 400)
        try:
            actor = (os.environ.get("USER") or os.environ.get("USERNAME") or "").strip()
        except Exception:  # r48-silent-ok: 环境变量读不到不影响写（审计 actor 退化为空串）
            actor = ""
        client = ""
        try:
            client = str(getattr(request, "client", None).host or "") if request else ""
        except Exception:  # r48-silent-ok: 取不到客户端地址时审计 client 留空
            client = ""
        try:
            res = _meta_edit_apply(_live(), did, upd, actor=actor, client=client,
                                   dry_run=bool(payload.get("dry_run")))
        except FileNotFoundError:
            return _err(f"论文不存在: {did}", "", 404)
        except ValueError as e:
            return _err(str(e), "", 400)
        except RuntimeError as e:
            return _err(str(e), "", 500)
        from zjnote.ingest import doctype as _dtm
        res["doc_types"] = list(_dtm.DOC_TYPES)
        res["meta_statuses"] = list(_dtm.META_STATUSES)
        return res

    @app.get("/api/v1/taxonomy")
    def taxonomy_tree():
        """规范门类树（门类 → 一级 → 方向），供筛选器/改分类下拉使用。"""
        from zjnote.ingest import taxonomy as tax
        out = []
        for d in tax.disciplines():
            fields = []
            for f in d.get("fields") or []:
                topics = [{"slug": t["slug"], "name": t.get("name")}
                          for t in (f.get("topics") or [])]
                fields.append({"slug": f["slug"], "name": f.get("name"), "topics": topics})
            out.append({"slug": d["slug"], "name": d.get("name"), "fields": fields})
        return {"disciplines": out,
                "topics": [{"slug": t["slug"], "name": t.get("name"),
                            "discipline": t["discipline"], "field": t["field"]}
                           for t in tax.topics()]}

    @app.get("/api/v1/pdf")
    def pdf(doc_id: str):
        domain, pid = F.split_doc_id(doc_id)
        p = F.pdf_path(s, domain, pid)
        if not p:
            return _err("该论文没有 PDF", "可在详情页查看笔记与元数据", 404)
        return FileResponse(str(p), media_type="application/pdf",
                            headers={"Content-Disposition": f'inline; filename="{p.name}"'})

    @app.get("/api/v1/doc/page.png")
    def page_png(doc_id: str, page: int = 1, dpi: int = 130, v: str = ""):
        from zjnote.reading import render
        try:
            data = render.page_png(s, doc_id, page, dpi=max(72, min(dpi, 220)))
        except FileNotFoundError as e:
            return _err(str(e), "该论文没有本地 PDF", 404)
        except IndexError as e:
            return _err(str(e), "检查页码范围", 404)
        # v1.16.1（R15-⓪）：整页图同样按"渲染参数"版本化；不带 v 就要回源校验。
        if v:
            hdr = {"Cache-Control": "public, max-age=86400"}
        else:
            hdr = {"Cache-Control": "no-cache, must-revalidate"}
        return Response(content=data, media_type="image/png", headers=hdr)

    @app.get("/api/v1/doc/layout")
    def doc_layout(doc_id: str, page: int | None = None, from_page: int = 1, to_page: int = 0):
        from zjnote.reading import layout as layout_mod
        if page:
            pb = layout_mod.page_blocks(s, doc_id, page)
            # v1.16.0（R14-P1b）：顺手把"译文按内容重对齐"预热掉。
            # V24 要求 `/doc/translation` 首跳 <500ms；重对齐要跑一次 page_blocks，
            # 而这里**已经算过了**，把它塞进缓存，翻译端点就只剩毫秒级。
            try:
                from zjnote.reading import translate as _tr
                _tr.realign_with_blocks(s, doc_id, int(page), pb.get("blocks") or [])
            except Exception:
                pass
            return pb
        pages = []
        hi = to_page or from_page
        for p in range(from_page, hi + 1):
            pb = layout_mod.page_blocks(s, doc_id, p)
            if pb["blocks"]:
                pages.append(pb)
        return {"doc_id": doc_id, "pages": pages}

    @app.post("/api/v1/doc/translate")
    def doc_translate(payload: dict = Body(...)):
        from zjnote.llm.client import LLM
        from zjnote.reading import translate as tr
        doc_id = payload.get("doc_id")
        page = int(payload.get("page") or 1)
        # v1.24.0（R23-A）：**长任务用"当前配置"**，不是进程启动时的快照。
        cur = _live()
        target = payload.get("target") or cur.translate.get("default_target", "zh")
        source = payload.get("source") or cur.translate.get("default_source", "en")
        if not doc_id:
            return _err("缺 doc_id", "")
        _gate = _cap_gate(["translate"])
        if _gate is not None:
            return _gate
        # v1.43.0：`force` 透传 + 落盘。旧实现既不认 `force` 也不写 sidecar，
        # 于是"sidecar 在但整页空译文"（LLM 空返回）的自愈无从下手：
        # 你以为重翻了，其实拿到的是缓存里的空结果（实测 0.9 s 返回、nonempty 仍是 0）。
        # P2-B：`first_n>0` ⇒ **只翻按版面顺序前 N 个该译块**（写半页 sidecar，`complete:false`），
        # 供前端"预取下一页首屏"用；这种请求**不阻塞等文档术语表**（后台建，本次用领域表），
        # 否则预取会白等 15–21 s 的建模、反而拖慢用户。
        try:
            first_n = int(payload.get("first_n") or 0)
        except (TypeError, ValueError):
            first_n = 0
        if first_n > 0:
            # v1.53.0：整页侧车已完整时，预取直接返回缓存，不再为"首屏"重新调模型
            # （旧实现会让已译好的页在预取时重译 → 供应商冷却期把好页写成 partial/带 error）。
            try:
                _oldp = tr.load_overrides(cur, doc_id, page) or {}
                _obp = [b for b in (_oldp.get("blocks") or []) if isinstance(b, dict)]
                if (_oldp.get("complete") is True and not (_oldp.get("pending_ids") or [])
                        and any(str(b.get("target") or "").strip() for b in _obp)
                        and not any(b.get("error") for b in _obp)):
                    _oldp = dict(_oldp)
                    _oldp["from_sidecar"] = True
                    return _oldp
            except Exception:
                pass
            with LLM(cur) as llm:
                res = tr.translate_blocks(cur, llm, doc_id, page, [], target=target,
                                          source=source, first_n=first_n, terms_wait=False,
                                          make_llm=lambda: LLM(cur))
                tr.write_sidecar(cur, doc_id, page, res)
            return res
        with LLM(cur) as llm:
            res = tr.translate_and_save(cur, llm, doc_id, page, target=target,
                                        force=bool(payload.get("force")))
        return res

    @app.post("/api/v1/batch/notes")
    def batch_notes(payload: dict = Body(default={})):
        """**批量精读**（v1.36.0·B2）：把"逐篇生成精读笔记"包成一个后台任务。

        语义**完全复用既有 `notes_gen` 链路**（与单篇精读同一个函数、同一个 note 档位
        `tldr|full`），这里只负责排队与进度，不新增任何生成逻辑、不新造任务类型。
        """
        from zjnote.api import jobs as jobs_mod
        doc_ids = [str(x) for x in (payload.get("doc_ids") or []) if str(x).strip()]
        note = str(payload.get("note") or "tldr")
        if note not in ("tldr", "full"):
            return _err(f"不支持的 note：{note}（可选 tldr/full）", "")
        if not doc_ids:
            return _err("没有要精读的文献", "")
        if bool(payload.get("dry_run")):
            return {"ok": True, "count": len(doc_ids), "note": note, "dry_run": True}
        _gate = _cap_gate(["notes_gen"])
        if _gate is not None:
            return _gate

        def _run():
            cur = _live()
            try:                       # 档位：tldr|full 走既有 notes.kind 配置
                cur.notes["kind"] = note
            except Exception:
                pass
            done = 0
            ok_n = 0
            failed: list[dict] = []
            from zjnote.ingest import notes_gen as _ng
            for did in doc_ids:
                if jobs_mod.should_stop():
                    break
                try:
                    jobs_mod.progress(done, len(doc_ids),
                                      f"{'精读' if note == 'full' else 'TL;DR'} {did}",
                                      unit="篇")
                    rr = _ng.generate_note(cur, did)
                    st = str((rr or {}).get("status") or "") if isinstance(rr, dict) else ""
                    if isinstance(rr, dict) and (rr.get("ok") is False or
                                                 st.split(":")[0] in ("error", "budget", "no_meta")):
                        failed.append({"doc_id": did, "reason": str(rr.get("error") or st)[:160]})
                        jobs_mod.note(msg=f"{did} 失败 {str(rr.get('error') or st)[:80]}")
                    else:
                        ok_n += 1
                except Exception as e:                            # noqa: BLE001
                    failed.append({"doc_id": did, "reason": f"{type(e).__name__}: {str(e)[:120]}"})
                    jobs_mod.note(msg=f"{did} 失败 {type(e).__name__}: {str(e)[:80]}")
                done += 1
                jobs_mod.progress(done, len(doc_ids),
                                  f"已完成 {done}/{len(doc_ids)}", unit="篇")
            out = {"docs": done, "note": note, "total": len(doc_ids), "ok": ok_n,
                   "succeeded": ok_n, "failed": len(failed), "failed_items": failed[:20]}
            if failed and ok_n == 0:
                out["ok"] = False
                out["error"] = (f"批量精读全部失败：{len(failed)}/{len(doc_ids)} 篇没有成功"
                                + (f"（首条原因：{failed[0]['reason']}）" if failed else ""))
            elif failed:
                out["partial"] = True
                out["error"] = f"批量精读部分失败：{len(failed)}/{len(doc_ids)} 篇失败"
            return out

        _name = "批量精读·完整" if note == "full" else "批量精读·TL;DR"
        jid = jobs_mod.submit(_name, _run)
        jobs_mod.progress(0, len(doc_ids), f"{_name} 排队中", jid=jid, unit="篇")
        return {"ok": True, "job_id": jid, "count": len(doc_ids), "note": note}

    @app.post("/api/v1/batch/translate")
    def batch_translate(payload: dict = Body(...)):
        """**文献池批量翻译**（v1.30.0 / P4）。`dry_run=True` 只回计划与预算估算。

        默认**只翻缺译文的页**（没有 sidecar 的页 + sidecar 落后于版面的页）；
        `force=True` 才是"强制重译"（每一页都重翻，且绕开 LLM 缓存）。
        启动前先估算 token，超预算/超单次上限一律**拒绝启动**（v1.29.0 那次 $0.42 自伤循环的教训）。
        """
        from zjnote.reading import batch as batch_mod
        cur = _live()
        doc_ids = [str(x) for x in (payload.get("doc_ids") or []) if str(x).strip()]
        if not doc_ids:
            return _err("缺少 doc_ids（要翻的文献列表）", "")
        target = str(payload.get("target") or cur.translate.get("default_target", "zh"))
        force = bool(payload.get("force"))
        dry = bool(payload.get("dry_run"))
        # v1.36.0（B3）：`mode="body"` = **只翻正文**（跳过参考文献与附录）。
        # 语义直接复用既有 `translate.skip_refs / skip_appendix` 判定（`scope_skip_map`），
        # 不新写章节边界算法；`full`（默认）与旧行为逐字一致。
        mode = str(payload.get("mode") or "full").strip().lower()
        if mode not in ("full", "body"):
            return _err(f"不支持的 mode：{mode}（可选 full/body）", "")
        if mode == "body":
            try:
                cur.translate["skip_refs"] = True
                cur.translate["skip_appendix"] = True
            except Exception:
                pass
        # v1.52.0：非 dry-run 先做能力预检（不扫描/不建 job）；dry-run 仍允许只读估算。
        if not dry:
            _gate = _cap_gate(["translate"])
            if _gate is not None:
                return _gate
        try:
            pl = batch_mod.plan(cur, doc_ids, target=target, force=force,
                                max_pages=int(payload.get("max_pages") or 0), mode=mode)
        except Exception as e:                                  # noqa: BLE001
            return JSONResponse(status_code=500, content={
                "error": f"{type(e).__name__}: {str(e)[:200]}", "retryable": True})
        if dry:
            return pl
        if not pl.get("ok"):
            # 409 = "估算没通过"，前端据此把拒绝理由原样显示（不许静默降级成"小批量跑一点"）
            return JSONResponse(status_code=409, content=pl)

        def _run():
            from zjnote.llm.client import LLM
            live = _live()
            if mode == "body":          # v1.36.0（B3）：任务线程也要吃到同一 mode
                try:
                    live.translate["skip_refs"] = True
                    live.translate["skip_appendix"] = True
                except Exception:
                    pass
            # v1.30.0（P4）：**一起来就把 X/XX 摆出来**。旧实现只在"第一页翻完"才第一次
            # `progress()`，于是最初十几秒任务条显示的是原始任务名（`1 个后台任务 · batch_translate`，
            # 浏览器实测如此）。总页数在计划里已经确定，先报 0/N 最诚实。
            _total = sum(len(d.get("planned") or []) for d in pl.get("docs") or [])
            if _total:
                jobs.progress(0, _total, f"批量翻译 0/{_total} 页 · 准备中", unit="页")
            with LLM(live) as llm:
                def _bt_on_page(d, t, m):
                    # v1.54.0：**逐页检查点**（暂停/撤销在页边界生效）。旧实现只 progress、
                    # 不 checkpoint → 用户点暂停/撤销后要等整篇（15 页/数分钟）跑完才停；
                    # 现在与 survey/recommend 同一套 JobPaused/JobCancelled 协作语义。
                    jobs.checkpoint(f"批量翻译 {d}/{t} 页 · {m}", d, t)

                out = batch_mod.run(
                    live, llm, pl,
                    # v1.35.0（P1）：**单位随任务走**。发起的这一刻就把"页"报上去，
                    # 前端只照读；旧实现前端硬编码"篇"，把 39 页的差事显示成"15/39 篇"。
                    on_page=_bt_on_page,
                    on_doc=lambda row: jobs.note(msg=f"{row['doc_id']} 自检 {row['verdict']}"
                                                    f"（空译 {len(row['empty'])} 页）"))
            # v1.52.0：全失败/0 页不得伪装 done；部分失败显式 partial。
            _failed_pages = sum(len(d.get("failed") or []) for d in (out.get("docs") or []))
            _done_pages = int(out.get("pages_done") or 0)
            if _total and _done_pages == 0 and _failed_pages:
                out["ok"] = False
                out["error"] = f"批量翻译全部失败：{_failed_pages} 页没有成功"
            elif _failed_pages:
                out["partial"] = True
                out["error"] = f"批量翻译部分失败：{_failed_pages} 页失败"
            return out
        jid = jobs.submit("batch_translate", _run)
        # 排队那一刻也要有 X/XX（否则任务条在"排队"期间显示原始任务名）
        _total0 = sum(len(d.get("planned") or []) for d in pl.get("docs") or [])
        if _total0:
            jobs.progress(0, _total0, f"批量翻译 0/{_total0} 页 · 排队中", jid=jid, unit="页")
        return {"ok": True, "job_id": jid, "est": pl["est"], "totals": pl["totals"],
                "cap_tokens": pl["cap_tokens"], "force": force, "target": target}

    @app.get("/api/v1/doc/terms")
    def doc_terms_get(doc_id: str):
        """查看某篇的**文档级术语表**（v1.33.0 / 第 32 轮·D）。"""
        from zjnote.reading import docterms as _dt
        cur = _live()
        data = _dt.load(cur, doc_id)
        return {"doc_id": doc_id, "enabled": _dt.enabled(cur),
                "prompt_version": data.get("prompt_version") or "",
                "terms": data.get("terms") or {},
                "count": len(data.get("terms") or {}),
                "at": data.get("at") or ""}

    @app.post("/api/v1/doc/terms")
    def doc_terms_build(payload: dict = Body(...)):
        """**建模/重建**该篇术语表（每篇一次 LLM 调用；`force` 才重跑）。"""
        from zjnote.llm.client import LLM
        from zjnote.reading import docterms as _dt
        cur = _live()
        doc_id = str(payload.get("doc_id") or "")
        if not doc_id:
            return _err("缺 doc_id", "")
        if not _dt.enabled(cur):
            return _err("文档级术语表已关闭（设置里打开「术语表增强翻译」）", "", 400)
        _gate = _cap_gate(["translate"])
        if _gate is not None:
            return _gate
        force = bool(payload.get("force"))
        thinking = str(payload.get("thinking") or "").strip() or None
        try:
            with LLM(cur) as llm:
                r = _dt.build_terms(cur, llm, doc_id, thinking=thinking, force=force)
            if r.get("error") and not r.get("terms"):
                return JSONResponse(status_code=409, content={
                    "ok": False, "code": "llm_unreachable",
                    "error": f"术语表建模失败：{str(r.get('error'))[:160]}",
                    "hint": "检查模型来源/Key 后重试；已有术语表仍可查看",
                    "doc_id": doc_id, "count": 0})
            return {"ok": True, "doc_id": doc_id, "count": len(r.get("terms") or {}),
                    "cached": bool(r.get("cached")), "model": r.get("model") or "",
                    "error": r.get("error") or ""}
        except Exception as e:                                  # noqa: BLE001
            return JSONResponse(status_code=500, content={
                "error": f"{type(e).__name__}: {str(e)[:200]}", "retryable": True})

    @app.get("/api/v1/doc/terms/status")
    def doc_terms_status(doc_id: str = Query("")):
        """文档术语表**后台建模状态**（P2-B）：交互翻译不再同步等术语表，前端可据此提示。

        返回 `state`：`ready|building|failed|missing|skipped`；
        `missing` = 还没有人请求过（第一次交互翻译会派后台任务）。
        """
        from zjnote.reading import docterms as _dt
        if not doc_id:
            return _err("缺 doc_id", "")
        cur = _live()
        return _dt.build_status(cur, doc_id)

    @app.post("/api/v1/doc/translate/strings")
    def doc_translate_strings(payload: dict = Body(...)):
        """批量短串翻译（v1.10.0）：图表**表头列名**专用。

        A 档口径：只译 caption + 表头，单元格与数值保持原文。
        走 `translate_strings()`（JSON 进 JSON 出，按 prompt 版本缓存，重复调用基本免费）。
        """
        from zjnote.llm.client import LLM
        from zjnote.reading import translate as tr
        items = payload.get("items") or []
        if not isinstance(items, list) or not items:
            return _err("缺 items（字符串数组）", "")
        if len(items) > 40:
            items = items[:40]
        doc_id = payload.get("doc_id") or ""
        domain = ""
        if doc_id:
            from zjnote.core import files as _F
            try:
                domain, _ = _F.split_doc_id(doc_id)
            except Exception:
                domain = ""
        cur = _live()
        _gate = _cap_gate(["translate"])
        if _gate is not None:
            return _gate
        with LLM(cur) as llm:
            zh = tr.translate_strings(cur, llm, items, domain=domain)
        return {"zh": zh, "n": len(zh)}

    @app.get("/api/v1/doc/translation")
    def doc_translation_cached(doc_id: str = Query(""), page: int = Query(1),
                               target: str = Query("zh")):
        """**只读缓存**的整页译文（不调模型）。v1.14.0（P1-3）：阅读器首跳先问这个。

        为什么：旧实现进入阅读器就直接打 `/doc/translate/blocks`，首调会**整页翻译**，
        大页要 30–60s，期间卡片全是英文——用户看到的就是"进去是英文，点一下才有译文"。
        有 sidecar 时这里毫秒级返回，首帧即中文。
        """
        from zjnote.reading import translate as tr
        if not doc_id:
            return _err("缺 doc_id", "")
        d = tr.load_overrides(s, doc_id, int(page))
        if not d or not (d.get("blocks") or d.get("targets")):
            return {"available": False, "doc_id": doc_id, "page": int(page)}
        d = dict(d)
        # v1.16.0（R14-P1）：sidecar 是按位置编号（b0/b1/…）存的，版面重抽后编号会整体挪位，
        # 于是"上一段的译文"被贴到图卡上（用户报的"图与题注分家/Fig.2 两次"）。
        # 返回前按**源文内容**重新对齐到当前版面（`realign_sidecar`），宁可不给，也不给错的。
        try:
            # 带缓存（首跳要求 <500ms；重对齐要跑 page_blocks）
            rc = tr.realign_cached(s, doc_id, int(page))
            if rc:
                d = rc
        except Exception:
            pass
        d["available"] = True
        d["from_sidecar"] = True
        return d

    @app.post("/api/v1/doc/translate/blocks")
    def doc_translate_blocks(payload: dict = Body(...)):
        """**按块翻译**：`indices` 非空 ⇒ **真增量**（只翻这些块，写半页 sidecar）；空 ⇒ 整页。

        历史（v1.39.1 / 第三十九轮 B3）：这里读 `indices` 却**从未使用**，函数体一律整页
        `translate_page` —— 前端的"按 5 块一批、边到边显示"只是**前端幻觉**（第一批就翻完）。
        第四十八轮 P2-B 把这层语义做实（满足"首屏优先"）：

        · `indices` = **版面块下标**（服务端按 `layout.blocks` 下标取块，前端不要先过滤 junk）；
        · 只翻指定块 → `translate_blocks()`（与整页路径**同一条**块级管线，逐块等价）；
        · 结果并进**半页 sidecar**：`complete:false` + `pending_ids`，全部该译块有译文后才 `complete:true`；
        · **术语表不在热路径**：`terms_wait=False` ⇒ 没有文档术语表就后台建（`ensure_build`，同篇单飞），
          本次立刻用领域表先翻；响应带 `terms_pending` 供前端提示；
        · `priority`（"high"/"normal"/"low"）只记录排程意图，不改变翻译内容；
        · 兼容：老前端不传 `indices`（或传 `[]`）⇒ 整页翻译，行为与旧版一致。
        """
        from zjnote.llm.client import LLM
        from zjnote.reading import translate as tr
        doc_id = payload.get("doc_id")
        page = int(payload.get("page") or 1)
        indices = payload.get("indices") or []
        if not isinstance(indices, list):
            return _err("indices 必须是数组（版面块下标）", "")
        target = payload.get("target") or s.translate.get("default_target", "zh")
        source = payload.get("source") or s.translate.get("default_source", "en")
        if not doc_id:
            return _err("缺 doc_id", "")
        _gate = _cap_gate(["translate"])
        if _gate is not None:
            return _gate
        from zjnote.reading import layout as _layout
        cur = _live()                  # v1.24.0（R23-A）：逐块翻译也用当前配置
        blocks = _layout.page_blocks(cur, doc_id, page)["blocks"]
        if not blocks:
            return {"doc_id": doc_id, "page": page, "target": target, "blocks": [],
                    "stats": {"blocks": 0, "translated": 0, "skipped_zh": 0},
                    "complete": False,
                    "partial": False, "pending_ids": [], "requested": [],
                    "terms_pending": False, "terms_sig": "", "explain_ver": 0}
        with LLM(cur) as llm:
            if indices:
                res = tr.translate_blocks(cur, llm, doc_id, page, indices, target=target,
                                          source=source, terms_wait=False,
                                          make_llm=lambda: LLM(cur))
            else:
                res = tr.translate_page(cur, llm, doc_id, page, target=target,
                                        source=source, blocks=blocks, terms_wait=False,
                                        make_llm=lambda: LLM(cur))
        tr.write_sidecar(cur, doc_id, page, res)
        return res

    @app.post("/api/v1/doc/translate/block")
    def doc_translate_block(payload: dict = Body(...)):
        """单块重译（可带"太生硬/术语错"等意见），结果永久落盘。"""
        from zjnote.llm.client import LLM
        from zjnote.reading import translate as tr
        doc_id = payload.get("doc_id")
        page = int(payload.get("page") or 1)
        try:
            index = int(payload.get("block_index"))
        except (TypeError, ValueError):
            return _err("缺 block_index", "")
        cur = _live()                  # v1.24.0（R23-A）
        target = payload.get("target") or cur.translate.get("default_target", "zh")
        source = payload.get("source") or cur.translate.get("default_source", "en")
        if not doc_id:
            return _err("缺 doc_id", "")
        _gate = _cap_gate(["translate"])
        if _gate is not None:
            return _gate
        with LLM(cur) as llm:
            res = tr.retranslate_block(cur, llm, doc_id, page, index, target=target,
                                       source=source, feedback=(payload.get("feedback") or "")[:300],
                                       force=bool(payload.get("force")))
        return res

    @app.post("/api/v1/import/zotero")
    def import_zotero(payload: dict = Body(default={})):
        """从 Zotero 导入（CSL-JSON / BibTeX 文件，v1.26.0 S6）。

        只导**元数据**（Zotero 文件导出拿不到本地 PDF 路径）→ 条目带 `pdf_missing=true`，
        前端提示"待补 PDF"。去重三档：DOI → arXiv → 标题相似度。`dry_run=true` 只预览不落盘。
        """
        from zjnote.ingest import zotero as _Z
        payload = payload or {}
        fmt = str(payload.get("format") or "csljson").lower()
        text = str(payload.get("text") or "")
        if len(text) > 8_000_000:
            return _err("文件太大（>8MB），请只导出需要的条目", "")
        try:
            recs = (_Z.parse_bibtex(text) if fmt in ("bibtex", "bib", "biblatex")
                    else _Z.parse_csl_json(text))
        except Exception as e:
            return _err(f"解析失败：{type(e).__name__}: {str(e)[:120]}", "")
        if not recs:
            return _err("没有解析到条目（请确认导出格式是 CSL JSON 或 BibTeX）", "")
        return _Z.import_records(_live(), recs,
                                 domain=str(payload.get("domain") or "unclassified"),
                                 dry_run=bool(payload.get("dry_run")))

    @app.post("/api/v1/import/zotero/rollback")
    def import_zotero_rollback(payload: dict = Body(default={})):
        from zjnote.ingest import zotero as _Z
        ids = [str(x) for x in ((payload or {}).get("doc_ids") or []) if str(x).strip()]
        if not ids:
            return _err("缺 doc_ids", "")
        return _Z.rollback(_live(), ids)

    @app.get("/api/v1/doc/glossary")
    def doc_glossary(doc_id: str = Query("")):
        """库级术语表（可选按文档领域过滤）+ 该文档的人工覆盖。"""
        from zjnote.core import files as F
        from zjnote.reading import translate as tr
        domain = F.split_doc_id(doc_id)[0] if doc_id else None
        terms = tr.glossary(s, domain)
        return {"domain": domain, "count": len(terms), "terms": terms}

    @app.get("/api/v1/glossary/domain")
    def glossary_domain(domain: str = Query(""), limit: int = 400):
        """**领域术语表**（v1.34.0 第 33 轮·P3）：聚合 + 人工表，0 模型调用。

        数据来源：`data/glossary/<domain>__*.json`（每篇文档术语表）+ `data/glossary/domain__<d>.json`
        （用户点"生成"后的领域表，优先）+ `domains/**/glossary.md`（人工表，最高优先）。
        同一术语多个译法时按**篇数多数票**取主译法，其余进 `alts`（不隐藏分歧）。
        """
        from zjnote.reading import domainterms as _dt
        if not domain:
            return _err("缺 domain", "")
        return _dt.aggregate(_live(), domain, limit=max(20, min(int(limit or 400), 2000)))

    @app.post("/api/v1/glossary/domain/build")
    def glossary_domain_build(payload: dict = Body(...)):
        """**生成**领域术语表（1 次模型调用/领域，落盘缓存）。用户点了才花。"""
        from zjnote.llm.client import LLM
        from zjnote.reading import domainterms as _dt
        cur = _live()
        domain = str(payload.get("domain") or "")
        if not domain:
            return _err("缺 domain", "")
        _gate = _cap_gate(["translate"])
        if _gate is not None:
            return _gate
        force = bool(payload.get("force"))
        thinking = str(payload.get("thinking") or "") or None
        try:
            with LLM(cur) as llm:
                r = _dt.build(cur, llm, domain, force=force, thinking=thinking)
        except Exception as e:                                  # noqa: BLE001
            return JSONResponse(status_code=500, content={
                "ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"})
        if not r.get("ok"):
            return JSONResponse(status_code=409, content=r)
        return r

    @app.get("/api/v1/debug/diag")
    def debug_diag_get(doc_id: str = "", page: int = 0, mode: str = "", layout: str = "",
                       col: int = 0, blocks: int = 0, sentences: int = 0, cards: int = 0,
                       overlaps: int = 0, bad: int = 0, spans: int = 0,
                       w: int = 0, h: int = 0, pdf: str = ""):
        """无头验收用：GET 版诊断上报（sendBeacon / Image 均可，页面关闭也能送达）。"""
        import time as _t
        p = s.data_dir / "logs" / "reader_diag.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": _t.strftime("%Y-%m-%dT%H:%M:%S"), "via": "get", "doc": doc_id,
               "page": page, "mode": mode, "layoutMode": layout, "col": col,
               "blocks": blocks, "sentences": sentences, "cards": cards,
               "overlaps": overlaps, "badRects": [None] * bad, "pagebox": {"w": w, "h": h},
               "textlayerSpans": spans, "pdfError": pdf}
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return Response(content=b"", media_type="image/gif")

    @app.post("/api/v1/debug/trim")
    def debug_trim():
        """把已释放但未归还内核的堆内存退回去（`gc.collect()` + `malloc_trim(0)`）。

        v1.39.0（第三十九轮 P1）：实测"全新进程跑 192 页版面 → RSS 989 MB，
        而 Python 侧缓存总共只有 17.5 MB" ⇒ 内存被 glibc arena 占着没还。
        本端点**只影响分配器状态**，不改变任何对象内容；返回 before/after 便于度量。
        仅回环可访问（与 `/api/v1/shutdown` 同款护栏）。
        """
        from zjnote.core import meminfo
        return meminfo.trim()

    @app.get("/api/v1/debug/mem")
    def debug_mem(deep: int = 1, scan: int = 0):
        """**只读**内存画像：进程 RSS / 线程数 / 每一个模块级缓存的条目数与估算体积。

        v1.39.0（第三十九轮 P1）：用户报"用着用着就变卡"，实测老化实例 RSS 5.72 GB
        而宿主只有 7.8 GB —— 但**没有归因就没法改**。这个端点把 `core/meminfo.py` 的
        登记表量出来，用于"改造前/改造后"的 A/B。
        边界：不触发任何重算、不改任何缓存；`deep=0` 只报条目数（更快）；
        `scan=1` 额外做一次"全模块容器扫描"（兜底找没登记的泄漏点）。
        """
        from zjnote.core import meminfo
        out = meminfo.report(deep=bool(int(deep or 0)))
        try:
            from zjnote.core import memo
            out["memo_keys"] = len(memo.info())
        except Exception:
            out["memo_keys"] = None
        if int(scan or 0):
            out["scan"] = meminfo.scan_modules()
        return out

    @app.post("/api/v1/debug/diag")
    def debug_diag(payload: dict = Body(...)):
        """前端几何自检上报（仅用于无头浏览器验收，落 data/logs/reader_diag.jsonl）。"""
        import time as _t
        p = s.data_dir / "logs" / "reader_diag.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": _t.strftime("%Y-%m-%dT%H:%M:%S"), **(payload or {})}
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return {"ok": True}

    @app.get("/api/v1/doc/figure_img")
    def doc_figure_img(doc_id: str, page: int = 1, idx: int = 0, v: str = ""):
        """图卡用图（v1.12.0，F2）：`data/figures/<doc>/p<page>_<idx>.png`。

        没有现成文件时**不现场渲染整页**——那会把一次卡片渲染变成一次 PDF 光栅化，
        而且没有 rect 也不知道裁哪里。缺失即 404，前端显示"图未生成"占位（可重跑布局）。
        """
        from fastapi.responses import Response
        safe = doc_id.replace("/", "__")
        f = s.data_dir / "figures" / safe / f"p{int(page)}_{int(idx)}.png"
        if not f.exists() and v:
            # 第四十四轮 A5b：**内容指纹兜底**（图卡 idx 归一后，旧文件名还挂着老 idx）。
            # 现场：`2609.30998 p13` 的卡从 idx=1 归一成 0，磁盘上仍是 `p13_1.png`
            # ⇒ 前端请求 `idx=0` 拿到 404 ⇒ 卡片显示"图未生成"、图内文字一条也铺不出来
            # （W65/W66 双红）。前端本来就会带 `v=<内容 sha8>`，这里按 sha8 反查同页任意卡图。
            import hashlib as _h2
            _dir = f.parent
            try:
                for _cand in sorted(_dir.glob(f"p{int(page)}_*.png")):
                    try:
                        if _h2.sha1(_cand.read_bytes()).hexdigest()[:8] == str(v)[:8]:
                            f = _cand
                            break
                    except OSError:
                        continue
            except OSError:
                pass
        if not f.exists():
            return _err("该图尚未生成（重跑布局即可生成）", "zjnote layout --doc " + doc_id, 404)
        # v1.30.0（P0d）：**短读重试**。卡图现在改成原子写（临时文件 + os.replace），
        # 但旧进程/异常中断仍可能留下 0 字节或半截文件；一次读不到就等 120 ms 再读一次，
        # 仍不行才把"坏图"如实报出来（而不是把半截 PNG 当成功返回）。
        data = f.read_bytes()
        for _ in range(2):
            if len(data) >= 512:
                break
            import time as _t2
            _t2.sleep(0.12)
            try:
                data = f.read_bytes()
            except OSError:
                break
        if len(data) < 512:
            return _err(f"卡图文件异常（{len(data)} 字节，可能正在重建）",
                        "稍后重试，或重跑该页布局", 503)
        # v1.16.1（R15-⓪）：**只有带内容指纹且命中时**才允许长缓存。
        # 旧实现无条件 max-age=7d，裁图被原地重写后浏览器仍用旧图（用户看到"两张 fig2"）。
        import hashlib as _h
        sha8 = _h.sha1(data).hexdigest()[:8]
        if v and v == sha8:
            hdr = {"Cache-Control": "public, max-age=31536000, immutable"}
        else:
            hdr = {"Cache-Control": "no-cache, must-revalidate"}
        return Response(data, media_type="image/png", headers={**hdr, "ETag": f'"{sha8}"'})

    @app.get("/api/v1/paper/delete-impact")
    def paper_delete_impact(doc_id: str):
        """删除前的**影响清单**（只读；v1.24.0，R23-E）。"""
        from zjnote.ingest import remove as remove_mod
        return remove_mod.impact(s, doc_id)

    @app.delete("/api/v1/paper")
    def paper_delete(doc_id: str, confirm: str = "", force: bool = False):
        """**彻底删除**一篇文献（不可恢复）。

        必须有 `confirm=<标题前 12 个字符>`（大小写、空白不敏感），否则 400——
        这不是形式主义：删除会同时清掉 PDF / 译文 / 图内文字 / 版面 / 分类归属，
        并把引用它的综述切片标 stale。
        """
        from zjnote.ingest import remove as remove_mod
        imp = remove_mod.impact(s, doc_id)
        if not imp.get("ok"):
            return _err(imp.get("error") or "文献不存在", "", 404)
        if not force:
            want = str(imp.get("confirm_hint") or "").strip().lower()
            got = str(confirm or "").strip().lower()
            if not got or got != want:
                return _err(f"确认串不匹配：请键入标题前 {len(want)} 个字符（当前应为「{imp.get('confirm_hint')}」）",
                            "可用 GET /api/v1/paper/delete-impact 先看影响清单", 400)
        return remove_mod.remove(s, doc_id)

    @app.get("/api/v1/doc/figures")
    def doc_figures(doc_id: str, page: int = 1, target: str = "zh", force: bool = False,
                    translate: bool = True):
        """图内文字（v1.19.0，R18-②：**识别与翻译解耦**）。

        - `translate=false` → 只识别（本地 OCR/吸附），不调模型；
        - `translate=true`（默认）→ 识别后尽力翻译，**翻译失败也返回 200**（带 untranslated 计数）；
        - 只有"连 OCR 都跑不了"才 500，且 body 带 `stage`/`retryable` 供前端决定是否给重试。
        """
        from zjnote.llm.client import LLM
        from zjnote.reading import figures
        try:
            cur = _live()          # v1.24.0（R23-A）：图内文字的模型也读当前配置
            if not translate:
                # v1.53.0（G0.3）：**预览优先复用已译侧车**。
                # 旧实现无条件走本地 OCR 重识别，于是包内预置译文（如 Attention p3 31/26）
                # 首次点击变成 raw 34/0，悬停全是「未译」；而 `_ensureZh` 又常被 raw 缓存挡住。
                # 规则：非强制重建 + 侧车有译文 + （侧车新鲜 或 当前无模型能力）→ 直接返回缓存。
                # 有模型且侧车 stale 时仍走重识别（翻译阶段由调用方决定是否刷新）。
                if not force:
                    try:
                        _sp = (Path(cur.data_dir) / "figures" / str(doc_id).replace("/", "__")
                               / f"p{int(page)}.{target}.json")
                        if _sp.is_file():
                            _sd0 = json.loads(_sp.read_text(encoding="utf-8"))
                            _ok0 = any(
                                str(_t.get("target") or "").strip()
                                for _r in (_sd0.get("regions") or [])
                                for _t in (_r.get("texts") or []))
                            if _ok0:
                                _cap0 = {"ok": False}
                                try:
                                    from zjnote.llm import capability as _cap_mod0
                                    _cap0 = _cap_mod0.check(cur, ["figure_ocr"], probe=False)
                                except Exception:
                                    _cap0 = {"ok": False}
                                try:
                                    _fresh0 = figures.sidecar_fresh(cur, doc_id, page, _sd0)
                                except Exception:
                                    _fresh0 = True
                                if _fresh0 or not _cap0.get("ok"):
                                    _sd0["from_sidecar"] = True
                                    _sd0["cached_stale"] = bool(not _fresh0)
                                    return _sd0
                    except Exception:
                        pass
                # 不翻译时不建 LLM 客户端，避免供应商不可用把识别一起拖下水。
                # P6-1（第四十八轮复审）：这条路是**预览**（页面预取 / 首帧热区），
                # 显式 `persist=False` —— 落盘与否必须由调用方参数决定，不许由后端
                # 猜"识别结果里有没有 source=ocr-only"（本地 OCR 无字的区没有 source，
                # 旧判据会漏判并把预览写进真库，门禁 W67 判红）。
                return figures.analyze_page(cur, None, doc_id, page, target=target,
                                            force=force, translate=False, persist=False)
            # v1.52.0：已落盘且有译文的图内文字侧车是**纯读取**，模型不可用也应能展示；
            # 只有需要真正识别/翻译（无缓存/强制重建）时才做能力闸。
            _cached_ok = False
            _sd = None
            try:
                _sp = (Path(cur.data_dir) / "figures" / str(doc_id).replace("/", "__")
                       / f"p{int(page)}.{target}.json")
                if _sp.is_file():
                    _sd = json.loads(_sp.read_text(encoding="utf-8"))
                    _cached_ok = any(
                        str(_t.get("target") or "").strip()
                        for _r in (_sd.get("regions") or [])
                        for _t in (_r.get("texts") or []))
            except Exception:
                _cached_ok = False
            if force or not _cached_ok:     # 强制重建/无可用缓存才需要模型
                _gate = _cap_gate(["figure_ocr"])
                if _gate is not None:
                    return _gate
            else:
                # v1.52.0（Windows 包实测）：已有译文侧车 + 模型不可用时，**直接返回缓存**，
                # 绝不调用 VLM/重写 sidecar（否则会在无 Key 的包首次打开时把预置译文冲成 partial/空）。
                from zjnote.llm import capability as _cap_mod
                _cap_cached = _cap_mod.check(cur, ["figure_ocr"], probe=False)
                if not _cap_cached.get("ok") and _sd is not None:
                    _sd["from_sidecar"] = True
                    return _sd
            with LLM(cur) as llm:
                _fig_data = figures.analyze_page(cur, llm, doc_id, page, target=target,
                                                 force=force, translate=True)
            # B3-06（R6 / MC-06 H1）：术语表建/换后，图内 stale 页要能自愈——读路径**只投递
            # 后台 jobs 任务**（不阻塞本次请求、不改本次响应、预览/只读区间不派、同篇幂等）。
            # 任务失败/进度在任务条可见，可 `jobs.request_cancel` 撤销（页边界停）。
            try:
                figures.maybe_retranslate_stale(cur, doc_id, target=target)
            except Exception:                                # noqa: BLE001
                pass
            return _fig_data
        except Exception as e:                      # noqa: BLE001
            return JSONResponse(status_code=500, content={
                "error": f"{type(e).__name__}: {str(e)[:200]}",
                "stage": "recognize", "retryable": True,
                "hint": "可先点重试；若持续失败，说明本机 OCR/渲染不可用（与模型无关）"})

    @app.post("/api/v1/doc/figure_rebuild")
    def doc_figure_rebuild(payload: dict = Body(...)):
        """**只重建这一张卡**的图内文字（v1.30.0 / P2b）。

        旧方案只有"重建这一页"：用户点一次失败后没有别的路，而且整页重建的成本是单卡的 N 倍。
        这里只跑 `fig_idx` 那一个区域（≈1 次 OCR + 该区翻译），其余区域一字不动。
        """
        from zjnote.llm.client import LLM
        from zjnote.reading import figures
        doc_id = str(payload.get("doc_id") or "")
        page = int(payload.get("page") or 0)
        fig_idx = int(payload.get("fig_idx") or 0)
        target = str(payload.get("target") or "zh")
        if not doc_id or page <= 0:
            return _err("缺少 doc_id/page", "", 400)
        try:
            cur = _live()
            # v1.52.0：已落盘且有译文的图内文字侧车是**纯读取**，模型不可用也应能展示；
            # 只有需要真正识别/翻译（无缓存/强制重建）时才做能力闸。
            # 单卡重建必须重跑 OCR+翻译，永远需要模型；不因旧侧车有译文而绕过能力闸。
            _gate = _cap_gate(["figure_ocr"])
            if _gate is not None:
                return _gate
            with LLM(cur) as llm:
                return figures.rebuild_region(cur, llm, doc_id, page, fig_idx, target=target)
        except Exception as e:                                  # noqa: BLE001
            return JSONResponse(status_code=500, content={
                "error": f"{type(e).__name__}: {str(e)[:200]}", "retryable": True})

    @app.get("/api/v1/locate")
    def locate(doc_id: str, page: int, cs: int = 0, ce: int = 0, quote: str = ""):
        from zjnote.reading import locator
        return locator.locate(s, doc_id, page, cs, ce, quote=quote or None)

    # ---------------------------------------------------------------- search / ask
    @app.get("/api/v1/search")
    def search(q: str, limit: int = 12, domains: str = ""):
        from zjnote.rag import retrieve
        doms = [d for d in domains.split(",") if d] or None
        # v1.48.0（R50-B1-08/09）：检索会把"结果不可全信"的原因放进 diag
        # （FTS 失同步 / 超预算 / 索引损坏回退）。**只增字段**，旧的 query/count/results 不变；
        # 前端可据此提示"索引异常/结果不完整"，而不是把"0 命中"当成"库里没有"。
        diag: dict = {}
        hits = retrieve.search(s, q, limit=limit, domains=doms, per_doc=1, diag=diag)
        return {"query": q, "count": len(hits), "results": hits,
                "degraded": bool(diag.get("degraded")),
                "degraded_reason": str(diag.get("degraded_reason") or ""),
                "search_ms": diag.get("fts_ms")}

    @app.post("/api/v1/ask")
    def ask(payload: dict = Body(...)):
        """提问：**后台跑**（返回 job_id），切页不打断；完成后答案同时落问答历史。

        payload: {question, limit?, domains?, bg?(默认 true), thread_id?, source?{doc,page,block,para,title}}
        """
        from zjnote.rag import answer as answer_mod
        from zjnote.rag import history as ask_history
        question = (payload.get("question") or "").strip()
        if not question:
            return _err("问题为空", "")
        _gate = _cap_gate(["ask"])
        if _gate is not None:
            return _gate
        limit = int(payload.get("limit") or s.retrieval.get("final_k", 8))
        doms = payload.get("domains") or None
        source = payload.get("source") or {}
        thread_id = payload.get("thread_id") or ""
        bg = payload.get("bg", True)

        def _run() -> dict:
            t0 = _time.time()
            # v1.11.0（R4）：同一 thread 的**上文**要进 prompt，否则"追问"只是另起一问。
            # 只取最近 6 轮的"问题 + 结论要点 + 引用键"（见 answer.compress_history），证据仍重新检索。
            hist: list[dict] = []
            if thread_id:
                try:
                    th = ask_history.thread(s, thread_id) or {}
                    for m in (th.get("messages") or []):
                        ans_obj = m.get("answer") or {}
                        claims = ans_obj.get("claims") or []
                        head = "；".join(str(c.get("text") or "")[:60] for c in claims[:2])
                        keys = []
                        for c in claims:
                            for src in (c.get("sources") or [])[:1]:
                                if isinstance(src, dict) and src.get("doc_id"):
                                    keys.append(f"{src['doc_id']} p{src.get('page')}")
                        role = "user" if m.get("role") == "user" else "assistant"
                        # ask_messages 的用户侧文本列名是 `question`（不是 text）
                        text = m.get("question") if role == "user" else head
                        hist.append({"role": role, "text": text or "", "cites": keys[:6]})
                except Exception:
                    hist = []
            cur = _live()          # v1.15.0（R13-③）：切了路由就按新路由答，不等重启
            # v1.17.0（R16-④）：任务级截止（默认 300s，可在 zjnote.json 的 server.ask_deadline_s 调）。
            # 超时后 answer.ask 在阶段之间返回部分结果，jobs 的看门狗再把任务标成 timeout，
            # 避免"供应商挂住 → 任务条永远挂着"。
            _dl = float((cur.server or {}).get("ask_deadline_s") or 300)
            ans = answer_mod.ask(cur, question, limit=limit, domains=doms, history=hist,
                                 deadline=_time.monotonic() + _dl if _dl > 0 else None)
            data = ans.as_dict() if hasattr(ans, "as_dict") else dict(ans)
            rec = ask_history.append(
                cur, thread_id=thread_id or None, question=question, answer=data,
                source=source, model=data.get("model") or "",
                latency_ms=int((_time.time() - t0) * 1000))
            out = {"thread_id": rec["thread_id"], "message_id": rec["msg_id"], "answer": data}
            # v1.52.0：LLM 调用失败（usage.failed）不得作为正常回答结束；任务标错、保留用户问题。
            _usage = data.get("usage") or {}
            if data.get("refused") and (_usage.get("failed") or str(_usage.get("error_kind") or "")):
                out["ok"] = False
                out["error"] = str(data.get("unanswered") or "模型调用失败")[:200]
            return out

        if not bg:
            try:
                return _run()
            except Exception as e:
                return _err(f"{type(e).__name__}: {e}",
                            "检查 provider 密钥与用量上限（zjnote provider check）", 500)
        _dl2 = float((_live().server or {}).get("ask_deadline_s") or 300)
        # v1.48.0（R50-B1-10 / MC03-H3）：**幂等提交**。旧实现完全不去重 —— 双击 /
        # 双标签页 / 前端重试时同一问题并发提交两次，就建 2 个 thread、4 条 message，
        # 模型调用与费用都翻倍（实测同题并发 2 thread/4 msg）。现在同
        # question+设置指纹在 TTL（默认 60 s，`ZJNOTE_ASK_IDEM_TTL_S` 可调）内复用
        # **进行中/刚完成**的任务，返回同一 job_id 且带 `deduped: true`。
        _fp = jobs.dedupe_key("ask", question, int(limit),
                              sorted(str(d) for d in (doms or [])),
                              str(thread_id or ""), source or {})
        _ttl = float(os.environ.get("ZJNOTE_ASK_IDEM_TTL_S", "60") or 60)
        _jid, _deduped = jobs.submit_dedup("ask", _run, deadline=_dl2,
                                           dedup_key=_fp, dedup_ttl_s=_ttl)
        return {"job_id": _jid, "deduped": bool(_deduped)}

    @app.get("/api/v1/ask/history")
    def ask_history_list(limit: int = 30):
        from zjnote.rag import history as ask_history
        return {"threads": ask_history.threads(s, limit=limit)}

    @app.delete("/api/v1/ask/thread/{thread_id}")
    def ask_thread_delete(thread_id: str):
        from zjnote.rag import history as ask_history
        r = ask_history.delete_thread(s, thread_id)
        if not r.get("deleted") and not r.get("messages"):
            return _err("会话不存在", "", 404)
        return r

    @app.get("/api/v1/ask/thread/{thread_id}")
    def ask_thread(thread_id: str):
        from zjnote.rag import history as ask_history
        return ask_history.thread(s, thread_id) or _err("会话不存在", "", 404)

    # ---------------------------------------------------------------- notes
    @app.get("/api/v1/notes")
    def notes_list(doc_id: str = "", kind: str = "", limit: int = 200):
        from zjnote.notes import service as notes_svc
        return {"items": notes_svc.list_notes(s, doc_id=doc_id or None,
                                             kind=kind or None, limit=limit)}

    @app.post("/api/v1/notes")
    def notes_create(payload: dict = Body(...)):
        from zjnote.notes import service as notes_svc
        try:
            n = notes_svc.create(
                s, doc_id=payload["doc_id"], content=payload.get("content", ""),
                kind=payload.get("kind", "note"), page=payload.get("page"),
                char_start=payload.get("char_start"), char_end=payload.get("char_end"),
                quote=payload.get("quote"), rects=payload.get("rects"),
                tags=payload.get("tags"), origin=payload.get("origin", "user"))
        except KeyError:
            return _err("缺 doc_id", "")
        return n

    @app.patch("/api/v1/notes/{note_id}")
    def notes_update(note_id: str, payload: dict = Body(...)):
        from zjnote.notes import service as notes_svc
        fields = {}
        if "content" in payload:
            fields["content"] = payload["content"]
        if "tags" in payload:
            fields["tags_json"] = json.dumps(payload["tags"], ensure_ascii=False)
        n = notes_svc.update(s, note_id, **fields)
        return n or _err("笔记不存在", "", 404)

    @app.delete("/api/v1/notes/{note_id}")
    def notes_delete(note_id: str):
        """删除笔记。v1.42.0（C3）：不存在 ⇒ **404**（旧实现 200 + `{"deleted": false}`）。"""
        from zjnote.notes import service as notes_svc
        ok = notes_svc.delete(s, note_id)
        if not ok:
            return _err(f"笔记不存在：{note_id}", "刷新列表后重试", 404)
        return {"deleted": True}

    @app.post("/api/v1/notes/sync")
    def notes_sync(payload: dict = Body(default={})):
        from zjnote.notes import service as notes_svc
        doc_id = (payload or {}).get("doc_id")
        if doc_id:
            return notes_svc.import_md(s, doc_id)
        out = []
        for domain, pdir, meta in F.iter_documents(s):
            did = F.doc_id(domain, str(meta.get("id") or pdir.name))
            if (pdir / "annotations.md").exists():
                out.append(notes_svc.import_md(s, did))
        return {"synced": out}

    # ================================================================
    # v1.50.0（F03/F10）：**可恢复任务体 + 跨进程 retry/resume 白名单 factory**
    #
    # 背景：v1.49.x 的 resume/retry 只认进程内 `_RECIPES`；服务重启后配方丢失，
    # 旧文案还让用户"点重试"，而重试同样必败（F03）。v1.50.0 的契约：
    #   · 提交时把**白名单参数**写进 `retry_spec`（jobs 表，绝不写 base64/密钥/闭包）；
    #   · resume/retry 没有内存配方时，由对应 factory 从 retry_spec **重建**；
    #   · factory 必须先 schema 校验（类型/取值域/路径逃逸），不可信参数明确拒绝；
    #   · 重建出来的任务体与路由**共用同一份**实现（不允许出现第二套判据）。
    # 不支持重建的 legacy 任务：jobs 层返回 `code="no_recipe"`，API 映射 409，
    # 文案"该任务无持久化配方，请从原页面重新发起"（不再显示必败的"重试"）。
    # ================================================================
    _ENHANCE_NOTES = ("none", "tldr", "full")
    _DOC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    _SURVEY_MODES = ("full", "candidate")

    def _safe_doc_id(value) -> str:
        """doc_id 白名单校验（形如 `ml.training/2501.00001`；拒绝 `..`/绝对路径/反斜杠）。"""
        s = str(value or "").strip()
        if not _DOC_ID_RE.match(s) or ".." in s:
            return ""
        return s

    def _enhance_retry_spec(items: list[dict], import_key: str) -> dict:
        """增强任务的持久化配方：**只存 doc_id/note/translate/target**（无闭包、无路径）。"""
        clean: list[dict] = []
        for it in (items or []):
            if not isinstance(it, dict):
                continue
            did = _safe_doc_id(it.get("doc_id"))
            if not did:
                continue
            note = str(it.get("note") or "none")
            clean.append({"doc_id": did,
                          "note": note if note in _ENHANCE_NOTES else "none",
                          "translate": bool(it.get("translate")),
                          "target": str(it.get("target") or "zh")[:8]})
        return {"kind": "enhance", "items": clean,
                "import_key": str(import_key or "")[:40]}

    def _survey_compile_factory(spec: dict) -> dict:
        """`retry_spec.kind == "survey_compile"` → 可执行的编译任务配方（白名单校验）。"""
        slug = str(spec.get("slug") or "").strip()
        if not slug or len(slug) > 120:
            raise jobs.FactoryError("综述任务缺少 slug，无法重建")
        if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,119}$", slug):
            raise jobs.FactoryError(f"综述 slug 不合法（疑似路径逃逸）：{slug[:40]}，拒绝重建")
        mode = str(spec.get("mode") or "full")
        if mode not in _SURVEY_MODES:
            raise jobs.FactoryError(f"综述模式不可信：{mode[:20]}，拒绝重建")
        raw_n = spec.get("candidates", 1)
        try:
            candidates = int(raw_n if raw_n is not None else 1)
        except (TypeError, ValueError):
            raise jobs.FactoryError("候选数量不是整数，拒绝重建") from None
        if not (1 <= candidates <= 5):
            raise jobs.FactoryError(f"候选数量越界（{candidates}∉[1,5]），拒绝重建")
        use_llm = bool(spec.get("use_llm", True))
        outline = spec.get("outline") or None
        if outline is not None:
            if not isinstance(outline, dict):
                raise jobs.FactoryError("大纲不是对象，拒绝重建")
            _os = str(outline.get("slug") or "")
            if _os and _os != slug:
                raise jobs.FactoryError(
                    f"大纲属于切片「{_os[:40]}」，与「{slug[:40]}」不一致，拒绝重建")
            groups = outline.get("groups")
            if groups is not None:
                if not isinstance(groups, list):
                    raise jobs.FactoryError("大纲 groups 不是列表，拒绝重建")
                if len(groups) > 200:
                    raise jobs.FactoryError("大纲分组过多（>200），拒绝重建")
            try:
                _osz = len(json.dumps(outline, ensure_ascii=False))
            except (TypeError, ValueError) as e:
                raise jobs.FactoryError(
                    f"大纲不可序列化（{type(e).__name__}），拒绝重建") from None
            if _osz > 512000:
                raise jobs.FactoryError("大纲过大（>500 KB），拒绝重建")
            # 切片归属/论文集合**仍由任务体重新校验**（`outline.validate_outline` +
            # "切片不存在"）：factory 只拒绝结构不可信的入参，不复制业务判据。
        profiles = spec.get("profiles")
        if profiles is not None:
            if (not isinstance(profiles, list) or len(profiles) > 8
                    or not all(isinstance(x, str) for x in profiles)):
                raise jobs.FactoryError("候选 profile 列表不可信，拒绝重建")
            profiles = [str(x)[:60] for x in profiles] or None

        def _run():
            return _run_survey_compile(slug, mode, use_llm, candidates, outline, profiles)

        return {"fn": _run, "args": (), "kwargs": {}, "run": _run,
                "name": f"compile:{slug}", "deadline": COMPILE_DEADLINE_S,
                "job_key": "",
                "retry_spec": {"kind": "survey_compile", "slug": slug, "mode": mode,
                               "use_llm": use_llm, "candidates": candidates,
                               "outline": outline, "profiles": profiles}}

    def _run_survey_compile(slug: str, mode: str, use_llm: bool, candidates: int,
                            outline: dict | None, profiles: list | None,
                            cur: Settings | None = None) -> dict:
        """综述成文的任务体（v1.50.0 从路由抽出）。

        为什么要抽：跨进程 resume/retry 的 factory 必须复用**同一套**切片解析 / 大纲校验 /
        降级判据；在 factory 里复制一份必然漂移（这正是 F03 的根因）。
        """
        from zjnote.survey import compile as compile_mod
        from zjnote.survey import compare as compare_mod
        from zjnote.survey import runs as runs_mod
        from zjnote.survey import slices as slices_mod
        # v1.24.0（R23-A）：**job 内取一次当前配置并全程复用**。
        # 旧实现直接用 create_app 闭包里的 `s`（进程启动快照）→ 在界面上改了
        # `survey_compile` 的路由后，编译仍然跑旧模型（用户实测：换成南湖 Kimi-K3 不生效），
        # 而且版本元数据也把旧 profile/model 写了进去。
        cur = cur or _live()
        papers = slices_mod.load_papers(cur)
        all_slices = slices_mod.build_slices(cur, papers, cur.survey)
        target = next((x for x in all_slices if x["slug"] == slug), None)
        if not target:
            return {"error": f"切片不存在: {slug}"}
        slices_mod.register(cur, [target], cur.survey)
        # v1.28.0（R27-④）：**大纲必须服务端自己校验**（不信前端）。
        # 旧实现只查归属/指纹，`valid=false` 的大纲照样能成文——用户实测：一份校验
        # 失败（同键重复、零子主题）的兜底大纲被拿去写正文，白烧一轮 token。
        _outline_repairs: list[dict] = []
        _scoped_papers, _allowed, _scope_meta = _scope_papers_for_outline(target, outline)
        if outline:
            try:
                from zjnote.survey import outline as _outline_mod
                # D2/D3：先做保守修复（未知 key/重复/leads/空组/超 8 组），再校验；修复不编造。
                outline, _outline_repairs = _outline_mod.sanitize_outline(outline, _allowed)
                _ok, _probs = _outline_mod.validate_outline(outline, _allowed)
            except Exception as _e:                     # noqa: BLE001
                _ok, _probs = False, [f"大纲校验异常：{type(_e).__name__}: {_e}"]
            if not _ok:
                return {"error": "大纲未通过校验，已中止成文（未落版本）："
                                 + "；".join((_probs or [])[:4]),
                        "problems": [{"where": slug + "/outline", "error": p}
                                     for p in (_probs or [])[:12]],
                        "rejected": True, "rejected_reason": "invalid_outline",
                        "action": "repair_outline"}
        if mode == "candidate" and candidates > 1:
            # v1.28.0：候选也要先探活——否则"生成 2 个候选"会先把两份降级稿跑完再报失败，
            # 等于用真金白银换两条 40 分骨架。
            if use_llm:
                _why = _llm_preflight(cur, "survey_compile")
                if _why:
                    return {"error": f"模型不可用，已中止（未消耗候选额度）：{_why}"}
            runs = compare_mod.generate_candidates(
                cur, target, n=candidates, profiles=profiles, use_llm=use_llm)
            return {"candidates": runs, "slug": slug}
        # v1.54.0（D2）：按大纲 scope 限定成文范围；整切片元数据/切片登记仍用 target，
        # 但正文/引用/指标/白名单只覆盖本次范围（run.info.scope 记录范围，UI 明示）。
        compile_target = target
        scope_info = None
        if outline and len(_scoped_papers) != len(target["papers"]):
            compile_target = dict(target)
            compile_target["papers"] = _scoped_papers
            compile_target["title"] = (target.get("title") or slug) + (
                f"（范围 {len(_scoped_papers)}/{len(target['papers'])} 篇）")
            scope_info = {"mode": (_scope_meta or {}).get("mode") or "keys",
                          "count": len(_scoped_papers), "total": len(target["papers"]),
                          "keys": sorted(_allowed)}
        preflight_why = ""
        if use_llm:
            # v1.28.0（R27-④）：**先探活，再编译**。
            # 旧实现不做任何预检：南湖 Kimi-K3 挂掉时，编译会先跑十几分钟、
            # 最后安静地落一份全兜底骨架（实测 2026-11-09 15:53 的 v018 = 40 分）。
            preflight_why = _llm_preflight(cur, "survey_compile")
            if preflight_why:
                return {"error": f"模型不可用，已中止（未落版本、未计费）：{preflight_why}",
                        "llm_unavailable": True}
        _scope_tag = (f"（范围 {scope_info['count']}/{scope_info['total']} 篇）"
                      if scope_info else "")
        jobs.note(msg=f"开始编译（{len(compile_target['papers'])} 篇{_scope_tag}；"
                      + ("按大纲" if outline else "自动骨架，未使用大纲") + "）…")
        _prog_cb = lambda m: jobs.note(msg=str(m))          # noqa: E731
        res = compile_mod.compile_slice(cur, compile_target, llm=None, use_llm=use_llm,
                                        outline=outline, progress_cb=_prog_cb)
        if use_llm:
            jobs.note(msg="模型串联引言 / 子主题 / 小结…")
            from zjnote.llm.client import LLM
            with LLM(cur) as llm:
                res = compile_mod.compile_slice(cur, compile_target, llm=llm, use_llm=True,
                                                outline=outline, progress_cb=_prog_cb)
        jobs.note(msg="统计指标与落盘…")
        # v1.21.0（R20-③）：大纲被拒（跨切片/过期/旧版无归属）时**明确失败**，
        # 不要"照常出一版但把大纲丢掉"——那会静默写出与大纲无关的正文（实测 #v005）。
        _rej = (res.info or {}).get("outline_rejected")
        if _rej:
            return {"error": f"大纲被拒绝：{_rej}（请对当前切片重新生成大纲）",
                    "problems": res.problems, "rejected": True}
        # v1.28.0（R27-④）：**降级稿不写版本库**。
        # 判据来自 compile_slice 的 `llm_sections_ok`：模型一次都没成功写出内容 =
        # 这一版全是程序骨架，既无价值也不该占版本位（更不该让用户看到"40 分"）。
        if use_llm and (res.info or {}).get("llm_degraded"):
            _why = "；".join(
                f"{p.get('where', '?')}：{p.get('error', '')}"
                for p in (res.problems or [])[:4] if p.get("error"))
            return {"error": "模型本次没有任何可用输出（引言/小结/子主题全部走兜底），"
                             "已中止且未落版本——请检查 provider 后重试。"
                             "可用「生成新版本」在模型恢复后再编译。"
                             + (f" 首因：{_why}" if _why else ""),
                    "llm_degraded": True,
                    "problems": res.problems[:12], "info": res.info}
        # v1.54.0：把"是否用了大纲/范围/自动修复"写进 run.info，供 UI/验收区分自动骨架与按大纲稿。
        res.info["outline_used"] = bool(outline)
        res.info["outline_source"] = ((outline or {}).get("source") if outline else "none")
        res.info["outline_repaired"] = len(_outline_repairs or [])
        res.info["outline_repairs"] = (_outline_repairs or [])[:12]
        res.info["scope"] = scope_info
        res.info["slice_total"] = len(target["papers"])
        res.info["scope_count"] = len(compile_target["papers"])
        m = compare_mod.metrics(res.markdown, res.allowed, compile_target["papers"])
        run = runs_mod.save(
            cur, slug=slug, title=compile_target["title"], markdown=res.markdown,
            sections=res.sections, info=res.info, problems=res.problems, metrics=m,
            allowed=res.allowed, mode=mode,
            # 切片成员口径仍用整切片（churn/未纳入统计以切片为准）；本次范围在 info.scope
            input_fingerprint=slices_mod.fingerprint(target["papers"]),
            spec_hash=slices_mod.spec_hash(cur.survey),
            paper_keys=[p["ckey"] for p in target["papers"]],
            doc_ids=[p["doc_id"] for p in target["papers"]],
            profile=cur.route("survey_compile").get("profile", ""),
            model=cur.route("survey_compile").get("model", ""),
            prompt_version=__import__("zjnote.llm.prompts", fromlist=["x"]).PROMPT_VERSION)
        return {"run": run, "metrics": m, "problems": res.problems[:12],
                "info": res.info, "scope": scope_info,
                "outline_used": bool(outline), "outline_repairs": len(_outline_repairs or [])}


    def _propose_after_import() -> dict:
        """批量导入结束后**单独**跑一次综述增量提案（90 s 预算，可撤销）。"""
        cur2 = _live()
        done_n = 0
        errs: list[str] = []
        try:
            from zjnote.survey import merge as _merge, runs as _runs
            from zjnote.core import store as _st
            _c = _st.connect(cur2)
            try:
                slugs = [r["slug"] for r in _c.execute(
                    "SELECT slug FROM survey_slices").fetchall()]
            finally:
                _c.close()
            import time as _t2
            t0 = _t2.time()
            for sl in slugs:
                if jobs.should_stop() or _t2.time() - t0 > 90:
                    break
                try:
                    if not _runs.current(cur2, sl):
                        continue
                    _r = _merge.propose(cur2, sl)
                    if isinstance(_r, dict) and (_r.get("error") or _r.get("ok") is False):
                        errs.append(f"{sl}: {_r.get('error') or 'propose failed'}")
                        continue
                    done_n += 1
                    jobs.progress(done_n, len(slugs), f"提案 {sl}")
                except Exception as e:                         # noqa: BLE001
                    errs.append(f"{sl}: {type(e).__name__}: {str(e)[:80]}")
                    continue
        except Exception as e:                                 # noqa: BLE001  r48-silent-ok: 进度上报失败不影响导入本身；任务结果里另有 failures
            return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}
        if errs and done_n == 0:
            return {"ok": False, "proposed": 0, "errors": errs[:10],
                    "error": f"综述增量提案失败：{errs[0]}"}
        return {"ok": True, "proposed": done_n, "errors": errs[:10], "partial": bool(errs)}

    # r48 P2-A：**跨线程的撤销/进度必须显式带 job_id**。
    # 病灶：`jobs.should_stop()` / `jobs.progress()` 靠**线程本地** `_TLS.jid` 找任务，
    # 一旦进了 `ThreadPoolExecutor`（批量并发 2 / 页级并行池）TLS 就丢了 →
    # `should_stop()` 恒 False（撤销静默失效）、`progress()` 静默不上报（任务条不动）。
    # 所以在**任务线程**里把 jid 取出来，返回绑定好 jid 的闭包给 worker 用。
    # （只读 `jobs._TLS`，不改 jobs.py；W62 门禁要求的 `_live()` 取值不受影响。）
    def _current_job_id() -> str:
        try:
            return str(getattr(getattr(jobs, "_TLS", None), "jid", "") or "")
        except Exception:  # r48-silent-ok: 只读线程本地 jid，取不到就退化为"无任务"（撤销/进度回落到全局默认）
            return ""

    def _stop_checker() -> object:
        _jid = _current_job_id()
        if not _jid:
            return jobs.should_stop
        return lambda: jobs.should_stop(_jid)

    def _progress_fn(jid: str) -> object:
        def _p(done: int, total: int, msg: str = "", unit: str = "") -> None:
            try:
                jobs.progress(done, total, msg, jid=jid, unit=unit)
            except Exception:  # r48-silent-ok: 同上：进度上报是尽力而为，不得因 UI 失败中断导入
                pass
        return _p

    # r48 P2-A：**批量导入跨文档并发上限**（默认 2，上限也是 2）。
    # `ZJNOTE_IMPORT_CONCURRENCY=1` 可一键回到逐篇串行（出问题时不用改代码）。
    def _batch_workers(n_items: int) -> int:
        try:
            env = int(str(os.environ.get("ZJNOTE_IMPORT_CONCURRENCY") or "2").strip())
        except ValueError:
            env = 2
        return max(1, min(2, env, max(1, int(n_items))))

    # r48 P2-A：**阶段二 = 导入增强**（两阶段开关打开时才有活干）：
    # 阶段一只做"可用"（落盘/元数据/索引/分类），精读笔记与整篇翻译在这里补，
    # 进度按"增强 i/N 篇"上报（任务条可见、可撤销）。
    def _run_enhance(items: list[dict], cur2: Settings) -> dict:
        from zjnote.ingest import import_ as imp
        from zjnote.llm import capability as _cap
        # `cur2` 由任务体在**执行时**用 `_live()` 取（W62 门禁：长任务不许吃启动快照）
        total_n = len(items)
        # v1.52.0：提交后 Key 被删/被停用时，任务体二次快查：不空跑、不写假成功。
        _req = sorted({t for it in items
                       for t in ((_cap.requirements_for_import(
                           note=str(it.get("note") or "none"),
                           translate=bool(it.get("translate"))))) })
        if _req:
            _pf = _cap.check(cur2, _req, probe=False)
            if not _pf.get("ok"):
                return {"items": [], "ok": 0, "notes": 0, "translated_pages": 0,
                        "failed_items": [{"doc_id": str(it.get("doc_id") or ""),
                                          "reason": _pf.get("error") or "模型不可用"}
                                         for it in items],
                        "failed": total_n, "total": total_n, "succeeded": 0,
                        "cancelled": False, "ai_unavailable": True,
                        "error": f"增强未开始：{_pf.get('error') or '模型不可用'}"
                                 f"（{_pf.get('hint') or '请先配置可用 Key'}）"}
        _jid = _current_job_id()          # 跨线程撤销/进度要显式带 jid（见上）
        _stop = _stop_checker()
        _prog = _progress_fn(_jid)
        rows: list[dict] = []
        done_n = 0
        try:
            _cp0 = jobs.resume_context(_jid)
            _start_n = int(_cp0.get("done") or 0)
        except Exception:  # r48-silent-ok: 检查点读取失败按从头处理
            _start_n = 0
        try:
            _prog(0, total_n, f"增强 0/{total_n} 篇", unit="篇")
        except Exception:  # r48-silent-ok: 任务进度上报尽力而为，失败不影响增强（结果里另有 ok/failed 计数）
            pass
        for _ei, it in enumerate(items):
            if _ei < _start_n:
                done_n += 1
                continue
            if _stop():
                break
            try:
                jobs.checkpoint(f"增强 {done_n + 1}/{total_n} 篇", done_n, total_n, jid=_jid)
            except Exception as _ce:                           # noqa: BLE001
                if type(_ce).__name__ in ("JobPaused", "JobCancelled"):
                    raise
            did = str(it.get("doc_id") or "")
            _idx = done_n

            def _say(msg: str, _i=_idx) -> None:
                _prog(_i, total_n, f"增强 {_i + 1}/{total_n} 篇 · {msg}")
            try:
                r = imp.enhance_document(cur2, did, note=str(it.get("note") or "none"),
                                        translate=bool(it.get("translate")),
                                        target=str(it.get("target") or "zh"),
                                        progress=_say,
                                        should_stop=_stop)
            except Exception as e:                             # noqa: BLE001
                r = {"ok": False, "doc_id": did,
                     "error": f"{type(e).__name__}: {str(e)[:120]}"}
            rows.append(r)
            done_n += 1
            try:
                jobs.save_checkpoint({"done": done_n}, jid=_jid)
            except Exception:  # r48-silent-ok: 检查点只影响恢复粒度
                pass
            _prog(done_n, total_n, f"增强 {done_n}/{total_n} 篇")
        _failed = [{"doc_id": x.get("doc_id") or "",
                    "reason": _enhance_fail_reason(x)}
                   for x in rows if not x.get("ok")]
        # 收尾把"失败篇数"留在任务条上（否则后台增强失败时用户只看到"完成"，
        # 只能打开文献才发现没有笔记 —— 与 B39 同一条纪律：失败必须上屏）
        try:
            _tail = f"增强 {done_n}/{total_n} 篇"
            if _failed:
                _tail += f" · 失败 {len(_failed)} 篇（见任务结果）"
            _prog(done_n, total_n, _tail)
        except Exception:  # r48-silent-ok: 同上：收尾进度是展示层，任务 result 里已有完整统计
            pass
        # R8（lead 裁决）：**增强完成后补一次切片刷新**。
        # 两阶段下 `has_note` 在阶段一还是 0（笔记由本任务补），而切片页的篇数/红黄绿点
        # 是在**导入 job 结尾**刷新的 —— 那时增强还没跑，统计会短暂偏低。
        # 这里用与导入 job 结尾**同一套** `slices.refresh()`；失败只记 `refresh_error`，
        # 不影响增强主结果（文献/笔记/译文已落盘）。
        _slice_refresh: dict = {}
        _refresh_error = ""
        try:
            from zjnote.survey import slices as _sl_ref2
            _slice_refresh = _sl_ref2.refresh(cur2) or {}
        except Exception as e:                                 # noqa: BLE001
            _refresh_error = f"{type(e).__name__}: {str(e)[:120]}"
        _ok_n = sum(1 for x in rows if x.get("ok"))
        _failed_n = len(_failed)
        _payload = {
            "items": rows, "ok": _ok_n,
            "notes": sum(1 for x in rows
                         if str(x.get("note_status") or "").startswith("written")),
            "translated_pages": sum(int(x.get("translated_pages") or 0) for x in rows),
            "translate_failed_pages": sorted({p for x in rows
                                              for p in (x.get("translate_failed_pages") or [])}),
            "failed_items": _failed,
            "slice_refresh": _slice_refresh,
            "refresh_error": _refresh_error,
            "cancelled": bool(_stop()),
            "total": total_n, "succeeded": _ok_n, "failed": _failed_n,
            "partial": bool(_failed_n and _ok_n),
            "ai_failed": bool(_failed_n and _ok_n),
        }
        # v1.50.0（V50-101a）：增强任务**全部失败**时必须让 job 落 error；
        # 旧实现只返回数字 ok=0，jobs._run 只认 `ok is False`，于是显示“已完成”。
        if total_n > 0 and _ok_n == 0 and _failed_n > 0 and not _payload["cancelled"]:
            _payload["error"] = (
                f"增强全部失败：{_failed_n}/{total_n} 篇没有成功"
                + (f"（首条原因：{_failed[0].get('reason') or '未知'}）" if _failed else "")
            )
        return _payload

    def _run_import_batch(saved: list[Path], arxiv: list[str], metas: dict, opts: dict,
                         import_key: str, _want_propose: bool,
                         cur: Settings | None = None) -> dict:
        """两阶段导入的任务体（v1.50.0 从路由抽出）。"""
        from zjnote.ingest import import_ as imp
        # v1.24.0（R23-A）：导入也用**当前配置**（笔记生成/翻译走的是这里的 settings）
        import threading as _threading
        cur = cur or _live()
        _jid = _current_job_id()      # 任务线程里取一次，worker 线程靠它上报/撤销
        _stop = _stop_checker()
        _prog = _progress_fn(_jid)
        total = len(saved) + len(arxiv)
        # v1.52.0：非两阶段（同步 AI）路径在任务体二次快查；两阶段由 enhance 任务检查。
        if not bool(opts.get("two_phase")):
            from zjnote.llm import capability as _cap2
            _req2 = _cap2.requirements_for_import(
                note=str(opts.get("note") or "none"),
                translate=bool(opts.get("translate")))
            if _req2:
                _pf2 = _cap2.check(cur, _req2, probe=False)
                if not _pf2.get("ok"):
                    return {"items": [], "ok": 0, "failed_items": [
                                {"name": str(x), "reason": _pf2.get("error") or "模型不可用"}
                                for x in (list(saved) + list(arxiv))],
                            "total": total, "succeeded": 0, "failed": total,
                            "cancelled": False, "ai_unavailable": True,
                            "error": f"导入未开始：{_pf2.get('error') or '模型不可用'}"
                                     f"（{_pf2.get('hint') or '请先配置可用 Key'}）"}
        # v1.50.0（V50-102）：检查点 v2 = 已完成 item_key 的**稀疏集合**，不再用
        # `next_idx`（并发乱序时会越过未完成项）。旧任务只有 next_idx 时按连续前缀兼容。
        try:
            _cp = jobs.resume_context(_jid)
            _done_keys = set((_cp.get("items") or {}).keys()) if int(_cp.get("v") or 0) >= 2 else set()
            _start_idx = int(_cp.get("next_idx") or (_cp.get("watermark") or 0)) if not _done_keys else 0
        except Exception:  # r48-silent-ok: 检查点读取失败时按从头处理（只会多导，不会漏导）
            _done_keys, _start_idx = set(), 0
        _ok_idx: set[int] = set()
        _item_keys: dict[int, str] = {}
        _cp_seq = int(_cp.get("seq") or 0) if isinstance(_cp, dict) else 0
        def _item_key(_idx: int, _kind: str, _val: object) -> str:
            if _idx in _item_keys:
                return _item_keys[_idx]
            if _kind == "arxiv":
                _k = "ax:" + re.sub(r"^10\.48550/arXiv\.|^arXiv:|v\d+$", "", str(_val), flags=re.I)
            else:
                try:
                    _k = "sha256:" + hashlib.sha256(Path(_val).read_bytes()).hexdigest()
                except Exception:  # r48-silent-ok: 读不到内容时退回路径（仍比下标稳定）
                    _k = "path:" + str(_val)
            _item_keys[_idx] = _k
            return _k
        def _save_import_cp() -> None:
            # 调用方持 _lk；sparse 集合 + 连续水位；seq 防止旧快照覆盖新快照
            nonlocal _cp_seq
            if len(_ok_idx) > 512:
                raise RuntimeError(
                    "导入批次超过 512 篇，检查点上限无法保证恢复；请拆分批次")
            _cp_seq += 1
            _water = 0
            while _water in _ok_idx:
                _water += 1
            try:
                jobs.save_checkpoint({"v": 2, "total": total,
                                          "items": {_item_keys[i]: True for i in sorted(_ok_idx)},
                                          "watermark": _water, "seq": _cp_seq}, jid=_jid)
            except Exception:  # r48-silent-ok: 检查点只影响恢复粒度
                pass
        # v1.30.0（P5）：**逐篇进度**。旧实现整批只有一句"导入 N 篇"，
        # 用户不知道卡在哪一篇（实测一口气导 14 篇时，界面 5 分钟没有任何变化）。
        # 单篇失败也必须继续并把计数推上去——否则任务条会停在 N-1/N 看起来像卡死。
        # r48 P2-A：并发后这些计数必须加锁；**结果按输入顺序**落在 `out[idx]`。
        out: list = [None] * total
        _st = {"done": 0, "cleaned": 0, "cancelled": False}
        _lk = _threading.Lock()
        _enhance: list[dict] = []

        def _mk_say(label: str, steps: list, last: list):
            def _say(msg: str) -> None:
                # 每步一条中文消息（步骤名进任务条；同时记耗时，便于定位"慢在哪一步"）
                _now = _time.time()
                steps.append((str(msg)[:40], round(_now - last[0], 2)))
                last[0] = _now
                with _lk:
                    _d = _st["done"]
                _prog(_d, total, f"批量入库 {_d}/{total} 篇 · {label} · {msg}")
            return _say

        def _finish(idx: int, r: dict, steps: list, t0: float, label: str,
                    src: Path | None, key: str = "") -> None:
            if isinstance(r, dict):
                r["timings"] = [{"step": s0, "s": s1} for s0, s1 in steps]
                r["total_s"] = round(_time.time() - t0, 2)
            out[idx] = r
            # v1.31.0：**成功的暂存件立即清理**（失败/撤销的保留，方便重试）。
            # 旧实现把 25 个 PDF 永久留在 data/import/incoming（实测堆到 87 MB / 36 个）。
            # ⚠️ 判断依据必须是"这一篇的结果"，不能用 `pdf` 路径去反查 ——
            # 入库会把文件搬到 `papers/<domain>/<pid>/paper.pdf`，与暂存路径永远不等（首版踩到）。
            if isinstance(r, dict) and r.get("ok") and not r.get("cancelled") and src is not None:
                try:
                    src.unlink(missing_ok=True)
                    with _lk:
                        _st["cleaned"] += 1
                except Exception:  # r48-silent-ok: 暂存件清理是收尾优化；删不掉只占磁盘，不影响导入结果
                    pass
            # r48 P2-A：阶段一返回 phase="quick" 的篇 → 收进增强清单（后台补笔记/翻译）
            # v1.52.0（UI 审查 F-07）：只有真的选了笔记/翻译才排增强；纯元数据导入不得创建空增强任务。
            _ai_wanted = (str(opts.get("note") or "none") in ("tldr", "full")
                          or bool(opts.get("translate")))
            if (_ai_wanted and isinstance(r, dict) and r.get("phase") == "quick"
                    and r.get("doc_id")):
                _enhance.append({"doc_id": r["doc_id"], **(r.get("enhance") or {})})
            with _lk:
                _st["done"] = min(total, _st["done"] + 1)
                _d = _st["done"]
                if key and isinstance(r, dict) and r.get("ok") and not r.get("cancelled"):
                    _ok_idx.add(idx)
                    _item_keys[idx] = key
                    _save_import_cp()
                if isinstance(r, dict) and r.get("cancelled"):
                    _st["cancelled"] = True
            _prog(_d, total, f"批量入库 {_d}/{total} 篇 · {label}")

        def _one_file(idx: int, pth: Path) -> None:
            _t0 = _time.time()   # app.py 里 `import time as _time`（没有裸 time）
            _steps: list[tuple[str, float]] = []
            _last = [_t0]
            _key = _item_key(idx, "file", pth)
            try:
                r = imp.import_pdf(cur, pth, progress=_mk_say(pth.name, _steps, _last),
                                   should_stop=_stop, propose=False, **opts)
            except Exception as e:                             # noqa: BLE001
                r = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}",
                     "path": str(pth)}
            _finish(idx, r, _steps, _t0, pth.name, pth, _key)

        def _one_arxiv(idx: int, ax: str) -> None:
            _t0 = _time.time()
            _steps: list[tuple[str, float]] = []
            _last = [_t0]
            m = metas.get(ax) or metas.get(str(ax)) or {}
            _key = _item_key(idx, "arxiv", ax)
            try:
                r = imp.import_arxiv(cur, ax, abstract_hint=str(m.get("abstract") or ""),
                                     title_hint=str(m.get("title") or ""),
                                     progress=_mk_say(str(ax), _steps, _last),
                                     should_stop=_stop, **opts)
            except Exception as e:                             # noqa: BLE001
                r = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}",
                     "arxiv": ax}
            _finish(idx, r, _steps, _t0, str(ax), None, _key)


        # r48 P2-A：**跨文档并发 2**（`ZJNOTE_IMPORT_CONCURRENCY=1` 回退串行）。
        # 顺序语义不变：工作项按"文件在前、arXiv 在后"编号，结果写回 `out[idx]`；
        # 撤销时**未开始的篇不再启动**（与旧 `break` 语义一致），所以尾部可能是 None。
        _work: list[tuple[int, str, object]] = (
            [(i, "file", p) for i, p in enumerate(saved)]
            + [(len(saved) + i, "arxiv", ax) for i, ax in enumerate(arxiv)])
        _workers = _batch_workers(total)

        def _drive(_item: tuple[int, str, object]) -> None:
            _idx, _kind, _val = _item
            _k = _item_key(_idx, _kind, _val)
            if _k in _done_keys:
                return                     # v2：按内容键跳过已完成（并发乱序也安全）
            if _idx < _start_idx:
                return                     # 旧检查点（只有连续水位）兼容
            if _stop():
                return                     # 未开始的篇不再启动（旧 `break` 语义）
            try:
                jobs.checkpoint(f"批量入库 {_idx + 1}/{total} 篇", _idx, total, jid=_jid)
            except Exception as _ce:                           # noqa: BLE001
                if type(_ce).__name__ in ("JobPaused", "JobCancelled"):
                    raise
            if _kind == "file":
                _one_file(_idx, _val)      # type: ignore[arg-type]
            else:
                _one_arxiv(_idx, str(_val))

        if _workers <= 1:
            for _item in _work:
                _drive(_item)
        else:
            from concurrent.futures import ThreadPoolExecutor as _TPE
            with _TPE(max_workers=_workers) as _ex:
                list(_ex.map(_drive, _work))
        out = [x for x in out if isinstance(x, dict)]
        # （暂存件在**逐篇导入里**清理：见上面的 `_finish`。这里只做汇总。）
        # r48 P2-A：**两阶段 → 阶段二排成后台"导入增强"任务**。
        # 只有阶段一真的返回了 `phase=quick` 的篇才排；撤销时不再排。
        enhance_job_id = ""
        if _enhance and not _st["cancelled"]:
            try:
                enhance_job_id = jobs.submit(
                    f"导入增强 {len(_enhance)} 篇",
                    lambda _items=list(_enhance): _run_enhance(_items, _live()),
                    job_key=f"enhance:{import_key}",
                    retry_spec=_enhance_retry_spec(_enhance, import_key))
            except Exception:
                enhance_job_id = ""
        # v1.31.0：**提案搬出关键路径** —— 入库结束后单独排队一个提案任务
        # （沿用原来的 90 s 预算；它是"锦上添花"，不该让每篇多等 2 分钟）。
        # v1.32.0：**只有用户勾了才跑**（默认关）。旧实现无条件触发，用户"不知不觉烧 API"。
        if _want_propose and out and not _st["cancelled"]:
            try:
                jobs.submit("综述增量提案", _propose_after_import, job_key=f"propose:{import_key}")
                out[0] = dict(out[0], propose_queued=True) if isinstance(out[0], dict) else out[0]
            except Exception:
                pass
        # v1.32.0（第 31 轮·G1）：**入库后刷新切片**（篇数 + 红黄绿点）。
        # 旧实现只有"编译/批量注册"才刷新，导入后综述页永远是旧数字（用户实测 778 不动）。
        _slice_refresh = {}
        if not _st["cancelled"] and any(isinstance(x, dict) and x.get("ok") for x in out):
            try:
                from zjnote.survey import slices as _sl_ref
                _slice_refresh = _sl_ref.refresh(_live()) or {}
            except Exception as e:                          # noqa: BLE001
                _slice_refresh = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
        try:
            from zjnote.core import memo as _memo_inv
            _memo_inv.invalidate("health:stats")
            _memo_inv.invalidate("stats:lite")
        except Exception:
            pass

        # v1.32.0：**失败清单**（用户要"最后汇报时提一下哪几篇失败、为什么"）
        _failed_items = []
        for _it in out:
            if not isinstance(_it, dict) or _it.get("ok"):
                continue
            _failed_items.append({
                "name": _it.get("name") or _it.get("doc_id") or _it.get("arxiv") or "",
                "doc_id": _it.get("doc_id") or "",
                "reason": str(_it.get("error") or "未知原因")[:160],
                "rejected": bool(_it.get("rejected")),
            })
        _ok_n = sum(1 for x in out if x.get("ok"))
        _failed_n = sum(1 for x in out if not x.get("ok") and not x.get("partial"))
        _payload = {
            "items": out, "staged_cleaned": _st["cleaned"],
            "failed_items": _failed_items,
            "slice_refresh": _slice_refresh,
            "cancelled": _st["cancelled"],
            # r48 P2-A：两阶段。`enhance_job_id` 是后台"导入增强"任务 id
            # （阶段一的笔记/整篇翻译在它里面跑，进度条显示"增强 i/N 篇"）。
            "phase": ("quick" if _enhance else "full"),
            "enhance_job_id": enhance_job_id,
            "enhance_queued": len(_enhance),
            "ok": _ok_n,
            # v1.26.0（R25-①）：`partial` = 文件与块都在、但元数据/分类要人工补
            # （标题不可信、doc_tax 无行）。前端据此显示「待补元数据」而不是"失败"。
            "partial": sum(1 for x in out if x.get("partial")),
            "failed": _failed_n,
            "total": total, "succeeded": _ok_n,
        }
        # v1.50.0（V50-101a）：**全部失败**才补顶层 error（部分成功保留结果）；
        # 撤销不补 error；不把任意 ok=0 全局判错。
        if total > 0 and _ok_n == 0 and _failed_n > 0 and not _payload["cancelled"]:
            _why = (_failed_items[0].get("reason") if _failed_items else "未知原因")
            _payload["error"] = (
                f"导入全部失败：{_failed_n}/{total} 篇没有成功（首条原因：{_why}）"
            )
        return _payload


    def _import_spec_opts(raw) -> dict:
        """导入选项白名单化（retry_spec 不可信：类型/取值域全部重建）。"""
        out = {"domain": "auto", "note": "none", "translate": False, "target": "zh",
               "two_phase": False}
        if isinstance(raw, dict):
            domain = str(raw.get("domain") or "auto")[:80]
            out["domain"] = (domain if re.match(r"^(auto|[A-Za-z0-9_.-]{1,80})$", domain)
                             else "auto")
            note = str(raw.get("note") or "none")
            out["note"] = note if note in ("none", "tldr", "full") else "none"
            out["translate"] = bool(raw.get("translate"))
            target = str(raw.get("target") or "zh")[:8]
            out["target"] = target or "zh"
            out["two_phase"] = bool(raw.get("two_phase"))
        return out

    def _import_factory(spec: dict) -> dict:
        """`retry_spec.kind == "import"` → 从 `data/import/incoming` 重新定位暂存件。

        契约（V50-105）：
          · retry_spec 只存 staged 文件名 / arxiv / metas / opts / import_key；
          · 文件名必须是**纯文件名**（拒绝 `../`、绝对路径、反斜杠 —— 路径逃逸防线）；
          · 缺文件时抛 `FactoryError`，文案明确可操作（**绝不伪造成功**）；
          · 已成功入库的暂存件会被阶段一清理，缺失属正常：只有"全都没了且无 arXiv"
            才拒绝重建；部分缺失会在结果里显式列出 `missing_staged`。
        """
        cur = _live()
        inc = Path(cur.data_dir) / "import" / "incoming"
        staged = spec.get("staged")
        if staged is None:
            staged = []
        if not isinstance(staged, list) or len(staged) > 256:
            raise jobs.FactoryError("导入任务的暂存清单不可信，拒绝重建")
        names: list[str] = []
        for raw in staged:
            name = str(raw or "").strip()
            if not name:
                continue
            if (Path(name).name != name or "/" in name or "\\" in name
                    or name in (".", "..")):
                raise jobs.FactoryError(
                    "导入任务的暂存文件名不合法（疑似路径逃逸），拒绝重建")
            names.append(name)
        arxiv = spec.get("arxiv")
        arxiv = arxiv if isinstance(arxiv, list) else []
        if len(arxiv) > 256:
            raise jobs.FactoryError("导入任务的 arXiv 清单不可信，拒绝重建")
        ax_clean: list[str] = []
        for raw in arxiv:
            ax = str(raw or "").strip()
            if not ax:
                continue
            if len(ax) > 64 or not re.match(r"^[A-Za-z0-9./_-]+$", ax) or ".." in ax:
                raise jobs.FactoryError(f"arXiv 号不可信：{ax[:32]}，拒绝重建")
            ax_clean.append(ax)
        metas = spec.get("metas")
        metas = metas if isinstance(metas, dict) else {}
        if len(metas) > 256:
            raise jobs.FactoryError("导入任务的 metas 不可信，拒绝重建")
        metas_clean: dict = {}
        for k, v in metas.items():
            if isinstance(v, dict):
                metas_clean[str(k)[:64]] = {"abstract": str(v.get("abstract") or "")[:4000],
                                            "title": str(v.get("title") or "")[:400]}
        opts = _import_spec_opts(spec.get("opts"))
        import_key = str(spec.get("import_key") or "")[:40]
        try:
            found = [n for n in names if (inc / n).is_file()]
        except OSError:
            found = []
        missing = [n for n in names if n not in found]
        if not found and not ax_clean:
            if missing:
                shown = "、".join(missing[:5]) + ("…" if len(missing) > 5 else "")
                raise jobs.FactoryError(
                    f"暂存文件已不存在：{shown}；请重新上传 PDF 后再发起导入"
                    "（已成功入库的文件不会重复导入）")
            raise jobs.FactoryError("导入任务的持久化配方里没有可用的文件/arXiv 号，无法重建")
        saved = [inc / n for n in found]

        def _run():
            res = _run_import_batch(saved, ax_clean, metas_clean, opts, import_key, False)
            if isinstance(res, dict) and missing:
                res = dict(res)
                res["missing_staged"] = missing[:50]
                res["missing_staged_note"] = ("这些暂存文件已不在（多为成功入库后被清理），"
                                              "本次没有重跑，避免伪造成功")
            return res

        return {"fn": _run, "args": (), "kwargs": {}, "run": _run,
                "name": f"导入 {len(saved) + len(ax_clean)} 篇", "deadline": None,
                "job_key": import_key,
                "retry_spec": {"kind": "import", "staged": names, "arxiv": ax_clean,
                               "metas": metas_clean, "opts": opts,
                               "import_key": import_key}}

    def _enhance_factory(spec: dict) -> dict:
        """`retry_spec.kind == "enhance"` → 重建 `_run_enhance` 等价的增强任务。"""
        items = spec.get("items")
        if not isinstance(items, list) or not items:
            raise jobs.FactoryError("增强任务的持久化配方缺少 items，无法重建")
        if len(items) > 512:
            raise jobs.FactoryError("增强任务条目过多（>512），拒绝重建")
        clean: list[dict] = []
        for it in items:
            if not isinstance(it, dict):
                raise jobs.FactoryError("增强任务条目不是对象，拒绝重建")
            did = _safe_doc_id(it.get("doc_id"))
            if not did:
                raise jobs.FactoryError("增强任务里含非法 doc_id（疑似路径逃逸），拒绝重建")
            note = str(it.get("note") or "none")
            clean.append({"doc_id": did,
                          "note": note if note in _ENHANCE_NOTES else "none",
                          "translate": bool(it.get("translate")),
                          "target": str(it.get("target") or "zh")[:8]})
        import_key = str(spec.get("import_key") or "")[:40]

        def _run():
            return _run_enhance(clean, _live())

        return {"fn": _run, "args": (), "kwargs": {}, "run": _run,
                "name": f"导入增强 {len(clean)} 篇", "deadline": None,
                "job_key": f"enhance:{import_key}" if import_key else "",
                "retry_spec": _enhance_retry_spec(clean, import_key)}

    jobs.register_factory("survey_compile", _survey_compile_factory)
    jobs.register_factory("import", _import_factory)
    jobs.register_factory("enhance", _enhance_factory)

    # ---------------------------------------------------------------- surveys
    @app.get("/api/v1/surveys")
    def surveys():
        from zjnote.survey import runs as runs_mod
        return {"slices": runs_mod.list_slugs(s)}

    @app.get("/api/v1/survey")
    def survey(slug: str, run_id: str = ""):
        from zjnote.survey import runs as runs_mod
        run = runs_mod.get_run(s, run_id) if run_id else runs_mod.current(s, slug)
        if not run:
            return _err(f"该切片还没有版本: {slug}", "点击「生成」或运行 zjnote survey compile", 404)
        # v1.54.0：run.info（范围/是否使用大纲/是否自动修复/降级）在落盘 JSON 里；DB 行没有 info 列。
        # 这里从同目录 history JSON 读取，供 UI 明示"范围 60/828""自动骨架·未使用大纲"；旧 run 无 JSON 时忽略。
        try:
            from pathlib import Path as _PathRun
            _rp = _PathRun(str(run.get("path_resolved") or run.get("path") or ""))
            _jp = _rp.with_suffix(".json") if _rp.suffix.lower() == ".md" else _rp
            if _jp.is_file():
                _jinfo = json.loads(_jp.read_text(encoding="utf-8")).get("info")
                if isinstance(_jinfo, dict) and _jinfo:
                    run["info"] = _jinfo
        except Exception:
            pass
        md = runs_mod.read_md(s, run)
        # 渲染期编号：正文 [[@key]] → [[n]]，并给出文末参考文献表（用户反馈"只有标记没有序号"）
        try:
            numbered = runs_mod.number_citations(
                s, md, run=run, doc_ids=json.loads(run.get("doc_ids_json") or "[]"))
        except Exception:
            numbered = {"markdown": md, "refs": []}
        return {"slug": slug, "run": run, "markdown": numbered["markdown"],
                "refs": numbered["refs"], "unresolved": numbered.get("unresolved", 0),
                "citations": numbered.get("citations", 0)}

    @app.get("/api/v1/survey/runs")
    def survey_runs(slug: str):
        from zjnote.survey import runs as runs_mod
        runs = runs_mod.history(s, slug)
        return {"slug": slug, "runs": runs,
                "pinned": sum(1 for r in runs if r.get("pinned")),
                "pin_limit": runs_mod.MAX_PINNED,
                "keep": 5}

    @app.get("/api/v1/survey/churn")
    def survey_churn():
        """切片过期程度（红/黄/绿点）——纯读表，毫秒级。

        v1.28.0（R27-⑦）：用户要的是"综述首页『学科切片』一列上的小圆点"：
        绿 ≤±5%、黄 ±5–10%（建议更新）、红 >±10%（强烈建议更新）。
        口径 = 当前论文集 vs 该切片**当前选用版本**编译时的论文集（对称差 / 基线篇数）。
        数据由 `slices.register()`（论文集合变化时）与 `runs.save()`（新版本时）维护，
        这里只读——因为 `load_papers()` 实测 67 s，页面打开时绝不能再现算。
        """
        from zjnote.survey import runs as runs_mod
        try:
            rows = runs_mod.churn_map(s)
        except Exception as e:                                  # noqa: BLE001
            return {"slices": [], "error": f"{type(e).__name__}: {str(e)[:120]}"}
        return {"slices": rows,
                "thresholds": {"green": 5.0, "yellow": 10.0}}

    @app.post("/api/v1/survey/compile")
    def survey_compile(payload: dict = Body(...)):
        # v1.50.0：任务体搬到 `_run_survey_compile()`（与跨进程 factory 共用同一份实现）。
        slug = payload.get("slug")
        mode = payload.get("mode", "full")
        use_llm = bool(payload.get("use_llm", True))
        n = int(payload.get("candidates") or 1)
        outline = payload.get("outline") or None      # v1.18.0：确认后的大纲（可选）
        if not slug:
            return _err("缺 slug", "")
        if use_llm:
            _gate = _cap_gate(["survey_compile"], timeout=15)
            if _gate is not None:
                return _gate

        # v1.21.0（R20-③）：**跨切片/过期大纲一律拒绝**（用户决策"直接拒绝 + 提示重新生成"）。
        # 旧实现不看归属，把 A 切片的大纲套到 B 切片上会静默写出不匹配的正文
        # （更糟的是它还会先炸 `NameError: allowed`，用户只看到"成文失败"）。
        if outline:
            # v1.53.7：前端编辑后 save() 只回 narrative/groups；服务端必须补齐已存大纲的
            # slug/fingerprint/set_fingerprint/papers/created_at，否则 stale/自愈口径与 GET 不一致。
            try:
                from zjnote.survey import outline_store as _os_g
                _stored_g = _os_g.get(s, slug) or {}
                _so_g = _stored_g.get("outline") or {}
                outline = dict(outline)
                for _k in ("slug", "fingerprint", "set_fingerprint", "papers", "created_at"):
                    if not outline.get(_k):
                        if _so_g.get(_k) not in (None, ""):
                            outline[_k] = _so_g[_k]
                        elif _k == "created_at" and _stored_g.get("created_at"):
                            outline[_k] = _stored_g["created_at"]
            except Exception:
                outline = dict(outline)
            # 判定收口到 `slices.outline_stale()`（门禁 W78-a / 单测直接调它，判定只有一处实现）
            try:
                from zjnote.survey import slices as _sl_g
                _st = _sl_g.outline_stale(s, slug, outline)
                if _st.get("stale"):
                    return _err(str(_st.get("reason") or "大纲已过期，请重新生成"), "", 400)
            except Exception:
                pass
        # v1.54.0（D2/D3）：**服务端编译前预检**——不再把必然失败的大纲放进队列等 9–12 秒。
        # 先做保守修复（未知 key/重复/leads/空组/超 8 组）；修复后仍无效 → 立即 400 + 可操作问题。
        if outline:
            try:
                from zjnote.survey import outline as _ol_pre
                from zjnote.survey import slices as _sl_pre_mod
                _cur_pre = _live()
                _papers_pre = _sl_pre_mod.load_papers(_cur_pre)
                _all_pre = _sl_pre_mod.build_slices(_cur_pre, _papers_pre, _cur_pre.survey)
                _tgt_pre = next((x for x in _all_pre if x["slug"] == slug), None)
                if _tgt_pre is not None:
                    _sp_pre, _allowed_pre, _ = _scope_papers_for_outline(_tgt_pre, outline)
                    outline, _rep_pre = _ol_pre.sanitize_outline(outline, _allowed_pre)
                    _ok_pre, _probs_pre = _ol_pre.validate_outline(outline, _allowed_pre)
                    if not _ok_pre:
                        return JSONResponse(status_code=400, content={
                            "error": "大纲未通过校验，未提交成文："
                                     + "；".join((_probs_pre or [])[:4]),
                            "hint": "请点「打开大纲」修复/重新生成；无效大纲不会进入成文队列。",
                            "problems": [{"where": slug + "/outline", "error": x}
                                         for x in (_probs_pre or [])[:12]],
                            "action": "repair_outline"})
            except Exception as _e:                              # noqa: BLE001
                return JSONResponse(status_code=400, content={
                    "error": f"大纲预检失败：{type(_e).__name__}: {str(_e)[:120]}",
                    "hint": "请重新生成大纲后再成文", "action": "repair_outline"})

        def job():
            cur = _live()          # W62：任务体必须取当前配置，不能用启动快照
            return _run_survey_compile(slug, mode, use_llm, n, outline,
                                       payload.get("profiles") or None, cur=cur)

        # v1.50.0（F03/F10）：把**白名单参数**固化进 retry_spec —— 进程重启后
        # resume/retry 由 factory 重建，不再依赖进程内闭包（也不存任何密钥）。
        return {"job_id": jobs.submit(
            f"compile:{slug}", job, deadline=COMPILE_DEADLINE_S,
            retry_spec={"kind": "survey_compile", "slug": slug, "mode": mode,
                        "use_llm": use_llm, "candidates": n, "outline": outline,
                        "profiles": payload.get("profiles") or None})}

    @app.post("/api/v1/survey/outline")
    def survey_outline(payload: dict = Body(...)):
        """手动分类 → 综述大纲（第一段，v1.18.0 R17-③）。

        返回 job_id；完成后 `GET /api/v1/survey/outline?slug=` 取大纲，
        用户确认（可改名/剔除组）后把 outline 传回 `/api/v1/survey/compile` 成文。
        """
        from zjnote.survey import outline as outline_mod
        from zjnote.survey import runs as runs_mod
        from zjnote.survey import slices as slices_mod
        slug = payload.get("slug")
        if not slug:
            return _err("缺 slug", "")
        use_llm = bool(payload.get("use_llm", True))
        user_prompt = str(payload.get("prompt") or "")
        if use_llm:
            _gate = _cap_gate(["survey_compile"], timeout=15)
            if _gate is not None:
                return _gate

        scope = str(payload.get("scope") or "auto").strip().lower()
        scope_keys = payload.get("keys") or None

        def job():
            # v1.24.0（R23-A）：**job 内取一次当前配置并全程复用**。
            cur = _live()
            papers = slices_mod.load_papers(cur)
            all_slices = slices_mod.build_slices(cur, papers, cur.survey)
            target = next((x for x in all_slices if x["slug"] == slug), None)
            if not target:
                return {"error": f"切片不存在: {slug}"}
            # v1.28.0（R27-④）：先探活再生成大纲（不落盘、不占版本）。
            _pf = _llm_preflight(cur, "survey_compile") if use_llm else ""
            if _pf:
                return {"error": f"模型不可用，已中止（未落盘、未占版本）：{_pf}",
                        "llm_unavailable": True}
            # v1.54.0（D2）：范围 = 唯一允许集合；材料/提示词/校验全部按它，不再 828 篇只给 60 篇。
            _mode = scope if scope in ("auto", "all", "sample", "keys") else "auto"
            if _mode == "auto":
                _mode = "sample" if len(target["papers"]) > outline_mod.SCOPE_LIMIT else "all"
            _scoped = outline_mod.pick_scope_papers(target["papers"], mode=_mode, keys=scope_keys)
            if not _scoped:
                _scoped = list(target["papers"]); _mode = "all"
            allowed = {p["ckey"] for p in _scoped}
            _scope_meta = {"mode": _mode, "keys": [p["ckey"] for p in _scoped],
                           "count": len(_scoped), "total": len(target["papers"]),
                           "limit": outline_mod.SCOPE_LIMIT}
            jobs.note(msg=f"正在生成写作大纲（范围 {len(_scoped)}/{len(target['papers'])} 篇）…")
            llm = None
            if use_llm:
                from zjnote.llm.client import LLM
                llm = LLM(cur)
                llm.__enter__()
            try:
                out = outline_mod.build_outline(cur, target, llm, use_llm=use_llm,
                                               user_prompt=user_prompt, scope=_mode,
                                               scope_keys=scope_keys)
                # 服务端修复 + 校验（D2/D3）：未知 key/重复/leads/空组/超 8 组 → 保守修复；
                # 修复后仍无效 → 自动重生成（带问题反馈，≤2 次）→ 仍无效 → 确定性兜底; 绝不把无效稿当最新。
                out, repairs = outline_mod.sanitize_outline(out, allowed)
                ok, probs = outline_mod.validate_outline(out, allowed)
                auto_retries: list[list[str]] = []
                while (not ok) and use_llm and llm is not None and len(auto_retries) < 2:
                    auto_retries.append(list(probs[:4]))
                    hint = (user_prompt + "\n" if user_prompt else "") + (
                        "上一次大纲未通过校验：" + "；".join(probs[:3])
                        + "。请只使用清单内 ckey、每篇只归一组、组数 3–7；不要输出清单外 key。")
                    jobs.note(msg=f"大纲未通过校验，正在自动重生成（第 {len(auto_retries)} 次）…")
                    out = outline_mod.build_outline(cur, target, llm, use_llm=True,
                                                    user_prompt=hint, scope=_mode,
                                                    scope_keys=scope_keys)
                    out, _r = outline_mod.sanitize_outline(out, allowed)
                    repairs.extend(_r)
                    ok, probs = outline_mod.validate_outline(out, allowed)
                fallback_used = False
                if not ok:
                    # 确定性兜底（按年份分组；不编造）→ 一定合法；标记 fallback，UI/报告可见。
                    out = outline_mod.build_outline(cur, target, None, use_llm=False,
                                                    user_prompt=user_prompt, scope=_mode,
                                                    scope_keys=scope_keys)
                    out, _r = outline_mod.sanitize_outline(out, allowed)
                    repairs.extend(_r)
                    ok, probs = outline_mod.validate_outline(out, allowed)
                    fallback_used = True
            finally:
                if llm is not None:
                    try:
                        llm.__exit__(None, None, None)
                    except Exception:
                        pass
            # 归属：始终用整切片指纹（scope 不使大纲"过期"；范围记在 scope / scope_papers）。
            try:
                out["slug"] = slug
                out["fingerprint"] = slices_mod.fingerprint(target["papers"])
                out["set_fingerprint"] = slices_mod.papers_set_fingerprint(target["papers"])
                out["papers"] = len(target["papers"])
                out["scope"] = _scope_meta
                out["scope_papers"] = len(_scoped)
            except Exception:
                pass
            _title = f"写作大纲 · {target.get('title') or slug}"
            if not ok:
                # 无效稿只归档，不覆盖上一份有效大纲（避免"改坏了回不去"）。
                from zjnote.survey import outline_store as _ostore_arch
                _stored = _ostore_arch.save(
                    cur, slug=slug, title=_title, outline=out, valid=False,
                    problems=probs[:12], papers=len(target["papers"]),
                    fingerprint=out.get("fingerprint") or "",
                    set_fingerprint=out.get("set_fingerprint") or "",
                    profile=cur.route("survey_compile").get("profile", ""),
                    model=cur.route("survey_compile").get("model", ""),
                    prompt=user_prompt, raw_path=str(out.get("_raw_path") or ""),
                    source=str(out.get("source") or "llm"), make_current=False)
                return {"run": None, "valid": False, "problems": probs[:12],
                        "outline": out, "stored": _stored, "kind": "outline",
                        "repairs": repairs[:20], "auto_retries": auto_retries,
                        "fallback_used": fallback_used, "scope": _scope_meta,
                        "action": "repair_outline",
                        "error": "大纲未通过校验："
                                 + "；".join((probs or [])[:4])}
            from zjnote.survey import outline_store as _ostore
            _stored = _ostore.save(
                cur, slug=slug, title=_title, outline=out, valid=True,
                problems=[], papers=len(target["papers"]),
                fingerprint=out.get("fingerprint") or "",
                set_fingerprint=out.get("set_fingerprint") or "",
                profile=cur.route("survey_compile").get("profile", ""),
                model=cur.route("survey_compile").get("model", ""),
                prompt=user_prompt, raw_path=str(out.get("_raw_path") or ""),
                source=str(out.get("source") or "llm"))
            try:
                slices_mod.register(cur, [target], cur.survey)
            except Exception:
                pass
            return {"run": None, "valid": True, "problems": [], "outline": out,
                    "stored": _stored, "kind": "outline", "repairs": repairs[:20],
                    "auto_retries": auto_retries, "fallback_used": fallback_used,
                    "scope": _scope_meta, "papers": len(target["papers"])}

        return {"job_id": jobs.submit(f"outline:{slug}", job, deadline=OUTLINE_DEADLINE_S)}

    @app.get("/api/v1/survey/outline")
    def survey_outline_get(slug: str):
        """取当前大纲（含校验结果）。

        v1.28.0（R27-②）：大纲搬到 `survey_outlines` 后，这里先读新表；
        旧库（大纲还写在 `survey_runs` 里）走 `legacy_current` 兼容，升级后"上次大纲"不丢。
        """
        from zjnote.survey import outline_store as _ostore
        from zjnote.survey import runs as runs_mod
        d = _ostore.get(s, slug)
        if not d:
            # 还没有大纲是**正常状态**（不是错误）：返回 200 + outline=null，
            # 否则每次打开综述页都会在控制台留一条 404（门禁把 console error 当失败）。
            return {"slug": slug, "outline": None, "valid": None, "problems": []}
        _out = d.get("outline") or {}
        # v1.21.0：判"这份大纲还属于当前切片吗"。
        # ⚠️ 必须用**库里已存的指纹**比较：第一版实现现算 `load_papers + build_slices`，
        # 实测这个 GET 直接 90s 超时（综述页每次打开都会调它）——性能回归，当场改掉。
        _stale, _why = False, ""
        try:
            # v1.34.0（P2）：**与 `survey_compile` 用同一个判定**（`slices.outline_stale`）。
            # 旧实现拿 `runs.current().input_fingerprint`（上一个已发布版本）比 —— 导入文献后
            # 页面会一直标"这份大纲已不适用"，而成文接口却已经放行（第 32 轮把它改成"当前切片"）。
            # 两处口径必须一致，否则用户会看到"页面说不能用、点了却能成文"。
            from zjnote.survey import slices as _sl_get
            _st = _sl_get.outline_stale(s, slug, dict(_out or {},
                                                      fingerprint=(_out.get("fingerprint")
                                                                   or d.get("fingerprint") or ""),
                                                      created_at=(_out.get("created_at")
                                                                  or d.get("created_at") or "")))
            _stale, _why = bool(_st.get("stale")), str(_st.get("reason") or "")
            _stale_kind = str(_st.get("stale_kind") or "")
        except Exception:
            _stale_kind = ""
        _sc = ((_out or {}).get("scope") or {})
        return {"slug": slug, "run": None, "outline": _out or None,
                "valid": d.get("valid"), "problems": d.get("problems") or [],
                "papers": d.get("papers"), "created_at": d.get("created_at") or "",
                "source": d.get("source") or "",
                "scope": _sc or None,
                "allowed": [str(k) for k in (_sc.get("keys") or [])] or None,
                "stale": _stale, "stale_reason": _why, "stale_kind": _stale_kind}

    @app.get("/api/v1/survey/outline/context")
    def survey_outline_context(slug: str):
        """**大纲编辑上下文**（v1.34.0 / P2）：论文清单（ckey→标题）+ 当前大纲 + 结构化校验。

        用户 2026-11-14："不知道哪里能改、也不知道该怎么改" —— 根因是大纲面板只显示 ckey，
        既不告诉用户"这篇是哪篇"，也给不出"哪些论文还没被分进任何子主题"。
        只读；`papers` 走 `slices.load_papers_cached()`（冷 9 s / 热 0 ms，导入时失效）。
        """
        from zjnote.survey import outline as _ol
        from zjnote.survey import outline_store as _ostore
        from zjnote.survey import slices as _sl_ctx
        cur = _live()
        papers = _sl_ctx.load_papers_cached(cur)
        all_sl = _sl_ctx.build_slices(cur, papers, cur.survey)
        target = next((x for x in all_sl if x["slug"] == slug), None)
        if not target:
            return _err(f"切片不存在: {slug}", "", 404)
        d = _ostore.get(cur, slug) or {}
        out = d.get("outline") or {}
        # v1.54.0（D2）：当前大纲有 scope 时，允许集合/未分配池/计数都按 scope，不按整切片；
        # papers 仍返回整切片（用于标题映射），前端按 allowed 过滤编辑池。
        _sc = out.get("scope") or {}
        _scope_keys = [str(k) for k in (_sc.get("keys") or [])]
        allowed = _scope_keys or [p["ckey"] for p in target["papers"]]
        allowed_set = set(allowed)
        by_key = {p["ckey"]: p for p in target["papers"]}
        ok, probs = (_ol.validate_outline_detailed(out, allowed_set)
                     if out else (False, []))
        assigned = {k for g in (out.get("groups") or []) for k in (g.get("keys") or [])}
        unassigned = [k for k in allowed if k not in assigned]
        return {
            "slug": slug,
            "title": target.get("title") or slug,
            "papers": [{"ckey": k, "title": by_key[k].get("title") or "",
                        "year": by_key[k].get("year"),
                        "topic": by_key[k].get("topic") or "",
                        "venue": by_key[k].get("venue") or ""} for k in
                       ([p["ckey"] for p in target["papers"]])],
            "count": len(allowed),
            "allowed": allowed,
            "outline_scope": _sc or None,
            "outline": out or None,
            "valid": ok if out else None,
            "problems": probs,
            "unassigned": unassigned,
            "assigned_count": len(assigned),
            "fingerprint": _sl_ctx.fingerprint(target["papers"]),
            "papers_total": len(target["papers"]),
            "created_at": d.get("created_at") or "",
            "source": d.get("source") or "",
        }

    @app.put("/api/v1/survey/outline")
    def survey_outline_put(payload: dict = Body(...)):
        """**保存用户编辑过的大纲**（v1.34.0 / P2）。

        为什么需要：旧实现只能"生成→成文"，用户改的标题/分组只在内存里，刷新就没了。
        这里沿用 `outline_store.save()`（每切片一行 + 快照），`source="user"` 标记来源；
        指纹仍用**当前切片**（这样成文时 `outline_stale` 不会把用户编辑判成旧论文集）。
        服务端**重新校验**后才落盘，并把结构化问题回给前端。
        """
        from zjnote.survey import outline as _ol
        from zjnote.survey import outline_store as _ostore
        from zjnote.survey import slices as _sl_put
        slug = str(payload.get("slug") or "")
        outline = payload.get("outline") or None
        if not slug or not isinstance(outline, dict):
            return _err("缺 slug 或 outline", "")
        cur = _live()
        papers = _sl_put.load_papers_cached(cur)
        all_sl = _sl_put.build_slices(cur, papers, cur.survey)
        target = next((x for x in all_sl if x["slug"] == slug), None)
        if not target:
            return _err(f"切片不存在: {slug}", "", 404)
        # v1.54.0（D2）：用户编辑的大纲沿用其 scope；无 scope 才按整切片。
        _prev = (_ostore.get(cur, slug) or {})
        _prev_out = _prev.get("outline") or {}
        _in_scope = outline.get("scope") if isinstance(outline.get("scope"), dict) else None
        if not _in_scope:
            _in_scope = _prev_out.get("scope") if isinstance(_prev_out.get("scope"), dict) else None
        if _in_scope and isinstance(_in_scope.get("keys"), list) and _in_scope.get("keys"):
            _sp_put, allowed, _sm_put = _scope_papers_for_outline(target, {"scope": _in_scope})
        else:
            _sp_put, allowed, _sm_put = _scope_papers_for_outline(target, None)
            _in_scope = None
        outline = dict(outline)
        if _in_scope:
            outline["scope"] = _in_scope
        outline, repairs = _ol.sanitize_outline(outline, allowed)
        ok, probs = _ol.validate_outline_detailed(outline, allowed)
        try:
            outline["slug"] = slug
            outline["fingerprint"] = _sl_put.fingerprint(target["papers"])
            outline["set_fingerprint"] = _sl_put.papers_set_fingerprint(target["papers"])
            outline["papers"] = len(target["papers"])
            outline["source"] = "user"
            stored = _ostore.save(
                cur, slug=slug, title=f"写作大纲 · {target.get('title') or slug}",
                outline=outline, valid=ok, problems=[p["msg"] for p in probs][:12],
                papers=len(target["papers"]), fingerprint=outline["fingerprint"],
                set_fingerprint=outline["set_fingerprint"],
                profile=cur.route("survey_compile").get("profile", ""),
                model=cur.route("survey_compile").get("model", ""),
                prompt=str(payload.get("prompt") or ""),
                source="user", make_current=bool(ok))
            if ok:
                try:
                    _sl_put.register(cur, [target], cur.survey)
                except Exception:
                    pass
        except Exception as e:                                  # noqa: BLE001
            return JSONResponse(status_code=500, content={
                "error": f"大纲保存失败：{type(e).__name__}: {str(e)[:160]}"})
        return {"slug": slug, "valid": ok, "problems": probs,
                "repairs": repairs[:20], "archived": (not ok),
                "outline": outline, "stored": stored}

    @app.delete("/api/v1/survey/runs/{run_id:path}")
    def survey_run_delete(run_id: str, force: bool = False):
        """删除某个综述版本。

        v1.42.0（C2）：不存在 ⇒ **404**（旧实现 200 + `{"ok": false, "error": …}`，调用方分不清）。
        """
        from zjnote.survey import runs as runs_mod
        r = runs_mod.delete_run(s, run_id, force=force,
                                actor="http:DELETE /api/v1/survey/runs/{run_id}")
        if isinstance(r, dict) and (r.get("error") or "").startswith("没有这个版本"):
            return JSONResponse(r, status_code=404)
        return r

    @app.post("/api/v1/survey/runs/cleanup")
    def survey_runs_cleanup(payload: dict = Body(...)):
        """**批量清理综述过渡版本**（第四十八轮 P1-6 / 扫描 C-03：全库最危险的数据入口）。

        旧实现：一次 POST 按 keep=5 删掉其余全部历史版本，**无 confirm、无 dry-run、
        无审计**，且被删版本不留副本 —— 点错一次即不可恢复、事后无从追查。

        现在的契约（三层）：
          · `dry_run=true` → 200 + 影响清单（run_id/路径/大小/pin/current），文件与 DB 零变化；
          · `confirm` 缺失或 false → **400** + 同一份影响清单 + hint（不删任何东西）；
          · `confirm=true` → 真删；删除前写 `data/audit/survey_deletions.jsonl`，写不进去就中止。
        """
        from zjnote.survey import runs as runs_mod
        payload = payload or {}
        slug = str(payload.get("slug") or "")
        if not slug:
            return _err("缺 slug", "")
        try:
            keep = int(payload.get("keep") or 5)
        except (TypeError, ValueError):
            return _err("keep 必须是整数", "")
        r = runs_mod.cleanup_runs(
            s, slug, keep=keep, archive=bool(payload.get("archive")),
            dry_run=bool(payload.get("dry_run")), confirm=bool(payload.get("confirm")),
            actor="http:POST /api/v1/survey/runs/cleanup")
        if isinstance(r, dict) and r.get("need_confirm"):
            return JSONResponse(status_code=400, content={
                **r,
                "error": r.get("error") or "批量删除综述版本不可恢复，需要显式 confirm=true",
                "hint": r.get("hint") or "先 dry_run=true 拿影响清单，确认后带 confirm=true 重发",
            })
        if isinstance(r, dict) and r.get("audit_failed"):
            return JSONResponse(status_code=500, content=r)
        return r

    @app.post("/api/v1/survey/choose")
    def survey_choose(payload: dict = Body(...)):
        from zjnote.survey import runs as runs_mod
        run_id = payload.get("run_id")
        if not run_id:
            return _err("缺 run_id", "")
        ok = runs_mod.choose(s, run_id)
        return {"chosen": ok, "run_id": run_id}

    @app.post("/api/v1/survey/pin")
    def survey_pin(payload: dict = Body(...)):
        """置顶/取消置顶（v1.22.0：上限 4；返回 count/limit 供前端提示）。"""
        from zjnote.survey import runs as runs_mod
        return runs_mod.pin(s, payload.get("run_id", ""), bool(payload.get("pinned", True)))

    @app.get("/api/v1/survey/diff")
    def survey_diff(run_a: str, run_b: str):
        from zjnote.survey import compare as compare_mod
        from zjnote.survey import runs as runs_mod
        ra, rb = runs_mod.get_run(s, run_a), runs_mod.get_run(s, run_b)
        if not ra or not rb:
            return _err("版本不存在", "")
        return {"a": run_a, "b": run_b,
                "metrics_a": ra.get("metrics"), "metrics_b": rb.get("metrics"),
                "diff": compare_mod.diff(runs_mod.read_md(s, ra), runs_mod.read_md(s, rb))}

    @app.post("/api/v1/survey/propose")
    def survey_propose(payload: dict = Body(...)):
        from zjnote.survey import merge
        slug = payload.get("slug")
        if not slug:
            return _err("缺 slug", "")
        _gate = _cap_gate(["survey_compile"], timeout=15)
        if _gate is not None:
            return _gate
        # P1-3b（第 48 轮）：**任务体里取"当前配置"**。旧实现 `lambda: merge.propose(s, slug)`
        # 闭包捕获的是进程启动快照 `s` —— 用户设置页换了 `survey_compile`（及提案用的）路由后，
        # 提案仍跑旧模型（与 v1.24.0 七处长任务 `LLM(s)` 同族病灶）。`_live()` 必须写在
        # **任务函数体内**（提交时取仍是快照：排队期间改配置照样不生效）。
        def _job():
            cur = _live()
            r = merge.propose(cur, slug)
            # v1.52.0：模型失败/无提案时不能只返回 done；错误显式上抛到任务结果。
            if isinstance(r, dict) and r.get("error") and not r.get("proposals"):
                r = {**r, "ok": False, "error": f"增量提案失败：{r.get('error')}"}
            return r
        return {"job_id": jobs.submit(f"propose:{slug}", _job)}

    @app.delete("/api/v1/survey/proposals")
    def survey_proposals_delete(slug: str, stale_only: bool = True):
        """清掉**已过期**的提案（第四十四轮 D3）。

        用户反馈④：重新生成综述后，页面上还挂着 `outlook modify · 基于 v002`、`intro modify · 基于 v002`
        这类"已过期"卡片，既不能接受也不能删。它们的价值只在"审计"，留 1 条足够。
        这里：`stale_only=true` 只删"基于更早版本"的提案（保留最新 1 条审计），
        `stale_only=false` 时需显式 `force=true` 才删全部。
        """
        from zjnote.survey import merge as _merge
        return _merge.purge_proposals(s, slug, stale_only=stale_only, keep_last=1)

    @app.get("/api/v1/survey/proposals")
    def survey_proposals(slug: str, decision: str = ""):
        from zjnote.survey import merge
        return {"slug": slug, "proposals": merge.list_proposals(s, slug, decision=decision or None)}

    @app.post("/api/v1/survey/decide")
    def survey_decide(payload: dict = Body(...)):
        """裁决一条增量提案（accepted / rejected）。

        v1.39.1（第三十九轮 B45/B46）两处语义修复：
        · **B45**：`decision` 只接受 `accepted` / `rejected`。旧实现把非法值直接透给
          `merge.decide` 里的 `raise ValueError`，接口层不接 ⇒ **HTTP 500**。
          实测传 `"accept"`（少个 ed）就 500，前端只能看到"服务器错误"。
        · **B46**：`entry_id` 找不到时 `merge.decide` 返回 `False`，旧实现包成
          `{"ok": false}` + **HTTP 200** —— 调用方分不清"没这条提案"与"操作成功但没生效"。
          现在明确 **404**。
        """
        from zjnote.survey import merge
        try:
            ok = merge.decide(_live(), payload["entry_id"], payload["decision"],
                              edited_text=payload.get("edited_text"))
        except KeyError as e:
            return _err(f"缺字段: {e}", "")
        except ValueError as e:
            return _err(str(e), "decision 只能是 accepted / rejected")
        if not ok:
            return _err(f"提案不存在：{payload.get('entry_id')}", "可能已被应用或清理", 404)
        return {"ok": True}

    @app.post("/api/v1/survey/apply")
    def survey_apply(payload: dict = Body(...)):
        from zjnote.survey import merge
        slug = payload.get("slug")
        if not slug:
            return _err("缺 slug", "")
        def _job():
            cur = _live()                 # P1-3b：同上，任务体内取当前配置（不用启动快照 `s`）
            return merge.apply(cur, slug)
        return {"job_id": jobs.submit(f"apply:{slug}", _job)}

    @app.get("/api/v1/survey/advice")
    def survey_advice(include_dismissed: bool = False):
        from zjnote.survey import triggers
        return {"advice": triggers.list_advice(s, include_dismissed=include_dismissed)}

    @app.post("/api/v1/survey/advice/analyze")
    def survey_advice_analyze(payload: dict = Body(default={})):
        from zjnote.survey import triggers
        # v1.52.0：triggers.analyze 是纯规则/DB 分析（无 LLM），不得被 AI 能力闸误拦。
        def _job():
            cur = _live()                 # P1-3b：同上，任务体内取当前配置（不用启动快照 `s`）
            return triggers.analyze(cur, (payload or {}).get("slug"))
        return {"job_id": jobs.submit("advice", _job)}

    @app.post("/api/v1/survey/advice/dismiss")
    def survey_advice_dismiss(payload: dict = Body(...)):
        from zjnote.survey import triggers
        return {"ok": triggers.dismiss(s, payload.get("advice_id", ""))}

    # ---------------------------------------------------------------- cache / cost / providers
    @app.get("/api/v1/cache")
    def cache_list(task: str = "", limit: int = 20, fresh: bool = False):
        """v1.22.0（R21-③）：`stats` 是全表聚合（3.2 万行 → 9–11 s），默认走 30 s 记忆。

        页面首屏只需要"有多少条/多大"，几十秒的滞后无感；`fresh=1` 可强制重算。
        `limit` 默认从 100 降到 20（100 行在窄栏里也看不完，白读盘）。
        """
        from zjnote.core import memo
        from zjnote.llm import cache as cache_mod

        def _stats():
            """v1.29.0（P14）：复用 `_build_cache_stats`，算完顺手落盘快照（跨重启秒回）。"""
            st = _build_cache_stats(s)
            _memo_save(s, "cache_stats", st)
            return st
        st = _stats() if fresh else memo.get_swr("cache:stats", 120, _stats)
        conn = store.connect(s)
        try:
            return {"stats": st, "items": cache_mod.Cache(s, conn).ls(task=task or None, limit=limit)}
        finally:
            conn.close()

    @app.delete("/api/v1/cache/{key}")
    def cache_rm(key: str):
        from zjnote.core import memo
        from zjnote.llm import cache as cache_mod
        conn = store.connect(s)
        try:
            memo.invalidate("cache:")
            memo.invalidate("usage:")
            # v1.42.0（C4）：缓存条目不存在 ⇒ **404**（旧实现 200 + `{"deleted": false}`）
            if not cache_mod.Cache(s, conn).rm(key):
                return _err(f"缓存条目不存在：{key[:16]}…", "刷新缓存列表后重试", 404)
            return {"deleted": True}
        finally:
            conn.close()

    @app.post("/api/v1/cache/purge")
    def cache_purge(payload: dict = Body(default={})):
        from zjnote.llm import cache as cache_mod
        p = payload or {}
        if not (p.get("task") or p.get("profile") or p.get("older_than") or p.get("all")):
            return _err("需指定 task / profile / older_than / all（防误删）",
                        "例如 {\"task\":\"translate\"}")
        conn = store.connect(s)
        try:
            from zjnote.core import memo
            memo.invalidate("cache:")
            n = cache_mod.Cache(s, conn).purge(
                task=p.get("task"), profile=p.get("profile"),
                older_than_days=p.get("older_than"),
                include_pinned=bool(p.get("all") or p.get("include_pinned")))
            return {"purged": n}
        finally:
            conn.close()

    @app.get("/api/v1/usage")
    def usage(days: int = 30, fresh: bool = False):
        """**token 用量报表**（v1.24.0，R23-D：原 `/cost` 的金额口径已删除）。

        扫 27 万行调用记录，默认 120 s 记忆（`fresh=1` 强制重算）。
        """
        from zjnote.core import memo
        from zjnote.llm import budget

        def _build():
            """v1.29.0（P14）：复用 `_build_usage_report`，算完顺手落盘快照。"""
            val = _build_usage_report(s, days)
            _memo_save(s, f"usage_report{'' if days == 30 else '_%d' % days}", val)
            return val
        key = f"usage:report:{days}"
        return _build() if fresh else memo.get_swr(key, 120, _build)

    @app.get("/api/v1/cost")
    def cost_alias(days: int = 30, fresh: bool = False):
        """旧路径别名（兼容脚本）；返回的已是 **token** 口径，不含金额。"""
        return usage(days=days, fresh=fresh)

    # ---------------------------------------------------------------- 文献导入
    @app.post("/api/v1/import")
    def import_start(payload: dict = Body(...)):
        """导入：{"files":[{"name":..,"b64":..}], "arxiv":["2401.00001"], "domain":..,
                  "note":"none|tldr|full", "translate":bool, "target":"zh"}"""
        import base64 as _b64
        from zjnote.api import jobs as jobs_mod
        from zjnote.ingest import import_ as imp
        from zjnote.llm import capability
        inc = s.data_dir / "import" / "incoming"
        inc.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        for f in (payload.get("files") or []):
            name = Path(str(f.get("name") or "upload.pdf")).name
            data = f.get("b64") or ""
            if not data:
                continue
            p = inc / name
            # P1-11a/G-NOSILENT A-07：先写唯一临时名再 os.replace —— 旧实现直写会在中断时
            # 留下半截 PDF，后续 import_pdf 把它当坏件（F-12 同族）。
            _raw = _b64.b64decode(data)
            _tmp = p.with_suffix(p.suffix + f".{os.getpid()}.part")
            try:
                _tmp.write_bytes(_raw)
                os.replace(_tmp, p)
            finally:
                try:
                    _tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            saved.append(p)
        # v1.31.0：**staged 模式**（C2 逐文件上传后建任务）——文件已在 incoming 里，不再传 base64
        staged_names = [Path(str(x)).name for x in (payload.get("staged") or []) if str(x).strip()]
        for nm in staged_names:
            pth = inc / nm
            if pth.is_file():
                saved.append(pth)
        arxiv = [str(x).strip() for x in (payload.get("arxiv") or []) if str(x).strip()]
        if not saved and not arxiv:
            return _err("没有要导入的文件或 arXiv 号", "")
        # v1.13.0（T12）：domain 可以是门类 slug 或 "auto"（自动分类到方向）。
        # 自动分类落在 import_ 里做（需要标题/摘要，此时才有）。
        # v1.20.0（R19-③）：推荐条目自带摘要与标题 —— 让它们参与**分类**（旧实现只喂 title，
        # 等于把最强的分类信号丢了）。`metas` 形如 {"2511.03317": {"abstract": "...", "title": "..."}}。
        metas = payload.get("metas") or {}
        # v1.20.0（R19-③）修：`opts` 里不要再带 `tldr` —— `import_pdf/import_arxiv` 没有这个参数，
        # 旧代码会让整批导入直接 `TypeError: import_arxiv() got an unexpected keyword argument 'tldr'`
        # （"一键入库"从来没真正跑通过；`note="tldr"|"full"` 已经覆盖了这个语义）。
        # r48 P2-A 裁决：**Web 导入默认两阶段**（`import_pdf()` 的库级默认仍是同步——
        # 脚本/CLI/既有测试依赖"返回即完整"的语义，不能为 Web 提速改库行为）。
        # 关掉方式：`ZJNOTE_IMPORT_SYNC=1`、`settings.raw.ingest.two_phase=false`、
        # `ZJNOTE_IMPORT_TWO_PHASE=0`（见 `imp.web_two_phase_default`）。
        opts = {"domain": payload.get("domain") or "auto",
                "note": payload.get("note") or "none",
                "translate": bool(payload.get("translate")),
                "target": payload.get("target") or "zh",
                "two_phase": bool(imp.web_two_phase_default(_live()))}

        # v1.31.0（第 30 轮）：**服务端幂等**。同一批文件（文件名 + 前 64KB 指纹 + 选项）
        # 重复提交时复用已有任务 —— 前端锁防不住双标签页/脚本，这里才是最后一道闸。
        import hashlib as _hl2
        # ⚠️ **幂等键只按内容算，不带文件名**。首版把文件名也放进去了，于是"同一批 PDF
        # 因为暂存名不同（`x.pdf` vs `x-<sha8>.pdf`）算成两批"，用户仍能造出两个任务
        # （2026-11-13 实测：连点 4 次 → 2 个任务、两个不同的 import_key）。内容一致就该判同一批。
        _sig_src = "|".join(sorted(
            [f"sha:{_hl2.sha256(p.read_bytes()).hexdigest()}" for p in saved]
            + [f"ax:{a}" for a in sorted(arxiv)]
            + [f"opt:{opts['domain']}:{opts['note']}:{int(bool(opts['translate']))}"
               f":{int(bool(opts['two_phase']))}"]))
        import_key = _hl2.sha1(_sig_src.encode()).hexdigest()[:16]
        # 幂等：优先"还在跑的同批任务"，其次"刚刚（120 s 内）跑完的同批任务"。
        # 真要重导同一批文件，请求里带 `force: true`（前端不提供，脚本/重试时可用）。
        _existing = jobs_mod.find_active(import_key)
        _dedup_reason = "同一批文件已有任务在跑"
        if not _existing and not bool(payload.get("force")):
            _existing = jobs_mod.find_recent(import_key, within_s=120.0)
            _dedup_reason = "同一批文件刚刚导入过（120 s 内）"
        if _existing:
            return {"ok": True, "job_id": _existing, "deduped": True,
                    "import_key": import_key, "count": len(saved) + len(arxiv),
                    "hint": f"{_dedup_reason}，已复用该任务（不会重复入库）；"
                            "确需重导请带 force=true"}

        _want_propose = bool(payload.get("propose"))   # v1.32.0：只有用户勾了才跑提案
        # v1.52.0：AI 导入入口预检。纯元数据导入（note=none/translate=false/propose=false）
        # 不需要模型，继续放行；任一 AI 选项要求真实可用 Key，否则 409 且不建 job。
        _req_tasks = capability.requirements_for_import(
            note=opts["note"], translate=bool(opts["translate"]), propose=_want_propose)
        if _req_tasks:
            _cap = capability.check(_live(), _req_tasks, probe=True, timeout=8)
            if not _cap.get("ok"):
                _body = capability.as_http_error(_cap)
                _body["hint"] = (_body.get("hint") or "") + (
                    "；或选择「仅导入元数据」后重试")
                return JSONResponse(status_code=409, content=_body)

        def run():
            cur = _live()          # W62：任务体必须取当前配置，不能用启动快照
            return _run_import_batch(saved, arxiv, metas, opts, import_key,
                                     _want_propose, cur=cur)

        _total_p5 = len(saved) + len(arxiv)
        # v1.50.0（F03/F10）：持久化配方只存**暂存文件名 / arXiv / metas / opts /
        # import_key** —— 不存 base64、不存绝对路径、不存任何密钥。重启后由
        # `_import_factory` 在 `data/import/incoming` 重新定位（缺文件时明确报错，不伪造成功）。
        _retry_spec = {"kind": "import", "staged": [Path(p).name for p in saved],
                       "arxiv": list(arxiv), "metas": dict(metas),
                       "opts": dict(opts), "import_key": import_key}
        jid = jobs_mod.submit(f"导入 {_total_p5} 篇", run, job_key=import_key,
                              retry_spec=_retry_spec)
        # v1.30.0（P5）：**提交即播下 X/XX**，任务条第一眼就是「批量入库中 0/N 篇」。
        try:
            jobs_mod.progress(0, _total_p5, f"批量入库 0/{_total_p5} 篇", jid=jid)
        except Exception:
            pass
        return {"ok": True, "job_id": jid, "count": _total_p5, "import_key": import_key,
                # r48 P2-A：提交即告诉前端"这一批走两阶段还是同步"（前端提示"增强任务已排队"）
                "two_phase": bool(opts["two_phase"])}

    @app.post("/api/v1/import/upload")
    async def import_upload(request: Request):
        """**逐文件上传**（v1.31.0 / 第 30 轮，C2 方案）。

        为什么不再用 base64 JSON：25 篇 / 87 MB 一次性 base64 后是 ~116 MB 的单请求，
        浏览器要在主线程里编码 + 序列化，客户端 30 s 超时先 abort，服务端却已经建了任务
        —— 用户实测连点 6 次就产生 6 个重复任务、150 次重复入库。
        这里改成**一个文件一个请求**（`application/octet-stream` + `X-Filename`），
        前端用 `XMLHttpRequest.upload.onprogress` 拿到**真实百分比**，
        全部传完再调 `/api/v1/import {staged:[...]}` 建任务。
        """
        import hashlib as _hl
        name = Path(str(request.headers.get("x-filename") or "upload.pdf")).name
        if not name.lower().endswith(".pdf"):
            return _err("只接受 .pdf 文件", "", 400)
        # v1.42.0（第四十二轮 D8·发布素质）：**先看长度再读 body**。
        # 旧实现直接 `await request.body()` —— 上 GB 的上传会被整个读进内存，而本机只有
        # 7.8 GB / 2 GB swap（v1.39.0 实测过一次 OOM 被杀进程）。读 header 是零成本操作。
        try:
            _cl = int(request.headers.get("content-length") or 0)
        except ValueError:
            _cl = 0
        if _cl > _UPLOAD_MAX_BYTES:
            return _err(f"文件过大（{_cl / 1048576:.0f} MB > 上限 200 MB）",
                        "分册上传，或先压缩后重试", 413)
        data = await request.body()
        if not data or len(data) < 16:
            return _err("空文件", "", 400)
        if len(data) > _UPLOAD_MAX_BYTES:      # 无 content-length（chunked）时的兜底
            return _err(f"文件过大（{len(data) / 1048576:.0f} MB > 上限 200 MB）",
                        "分册上传，或先压缩后重试", 413)
        if not data[:5].startswith(b"%PDF"):
            # 只做"像不像 PDF"的粗检；真正的解析校验在导入时做（坏文件不该进库）
            return _err("不是 PDF（缺少 %PDF 头）", "", 400)
        inc = s.data_dir / "import" / "incoming"
        inc.mkdir(parents=True, exist_ok=True)
        # 同名文件不覆盖前先让出名字：加短哈希后缀，避免两次导入互相踩
        sha = _hl.sha256(data[:65536]).hexdigest()[:8]
        stem = Path(name).stem[:80]
        target = inc / f"{stem}-{sha}.pdf"
        tmp = target.with_suffix(".pdf.tmp")
        tmp.write_bytes(data)
        # v1.32.0：**入库前就拒绝坏 PDF**（用户口径："损坏的就别导入进来"）。
        # 实测坏件经 `extract_pdf` 要 55 s 才失败、且会落一条半成品文档；
        # 这里 `pdfplumber.open` 立刻能判，拒掉且**不留在暂存目录**。
        from zjnote.ingest import import_ as _imp_pf
        _pf = _imp_pf.pdf_preflight(tmp)
        if not _pf.get("ok"):
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            return JSONResponse(status_code=422, content={
                "error": f"{name}：{_pf.get('reason') or 'PDF 无法解析'}", "rejected": True,
                "name": name})
        os.replace(tmp, target)
        return {"ok": True, "name": target.name, "bytes": len(data),
                "sha256": _hl.sha256(data).hexdigest()}

    @app.post("/api/v1/import/check")
    def import_check(payload: dict = Body(default={})):
        """重复入库预检（v1.27.0 S4）：返回每条是否已在库，供前端弹「该文献已在库中」。

        只读：不落盘、不建索引、不改库。`files` 只按文件名里的 arXiv 号识别。
        """
        from zjnote.ingest import import_ as imp
        cur = _live()
        payload = payload or {}
        items = imp.check_duplicates(cur, arxiv=payload.get("arxiv") or [],
                                     files=payload.get("files") or [])
        return {"items": items,
                "duplicates": sum(1 for x in items if x.get("duplicate")),
                "unknown": sum(1 for x in items if x.get("unknown"))}

    # ---------------------------------------------------------------- 设置（可写）
    @app.get("/api/v1/settings")
    def settings_get():
        from zjnote import settings_store as SS
        cfg = SS.read_config()
        secrets = SS.read_secrets()
        cur = SS.current()
        # 视图必须基于"生效配置"（默认值 + 用户覆盖），否则默认 provider 的 api_key_ref 看不到
        cfg = {"providers": {**(cur.raw.get("providers") or {}), **(cfg.get("providers") or {})}}
        names = list(dict.fromkeys(list((cfg.get("providers") or {}).keys())
                                   + list((cur.raw.get("providers") or {}).keys())))
        state = {}
        try:
            for r in store.connect(cur).execute("SELECT profile, health, last_check FROM provider_state"):
                state[r["profile"]] = {"health": r["health"], "last_check": r["last_check"]}
        except Exception:
            pass
        return {
            "library_root": str(cur.library_root),
            "config_path": str(SS.config_path()),
            "secrets_path": str(SS.secrets_path()),
            "providers": [SS.provider_view(n, cfg, secrets, state.get(n)) for n in names],
            # 第四十五轮 E3：思考档**读侧也要归一**（历史配置里可能有 medium/mid/normal）。
            # 只改 thinking 一个字段，其它路由字段原样返回。
            "routes": {_t: ({**_r, "thinking": Settings.normalize_thinking(_r.get("thinking"))}
                            if isinstance(_r, dict) and "thinking" in _r else _r)
                       for _t, _r in (cur.raw.get("routes") or {}).items()},
            # v1.22.0（R21-③）：用量数字复用 `/usage` 的 60 s 记忆（原来每次进设置页都重扫一遍
            # 27 万行调用记录，1.5–2.2 s；这里只读"要显示的数字"，语义不变）。
            "budget": {**SS.current().budget, **_usage_cached(cur)},
            # v1.42.4（第四十二轮 D28）：**`doc_terms` 必须回填**。
            # 病灶：设置页的「术语表」勾选框从 GET /settings 的 `translate` 段取值，
            # 而这一段的旧实现只回 `SS.current().translate`（用户覆盖）——`doc_terms`
            # 不在默认表里，于是**界面上永远未勾选**；用户随手点一次「保存」，
            # 前端把未勾选的值写回配置 ⇒ `doc_terms=false` 落盘 ⇒ 术语表功能被静默关掉，
            # `qa tasks` 的 W78-d 每次报"术语表默认关"（本轮 D23 也是这么来的）。
            # 现在回"生效值"（缺省 = 开），与 `reading/docterms.py` 的 `cfg.get("doc_terms", True)` 一致。
            "translate": {**SS.current().translate,
                          "doc_terms": bool(SS.current().translate.get("doc_terms", True))},
            # v1.39.0（第三十九轮 B21）：**能写却读不到 = 界面上不可达**。
            # 实测旧实现：`retrieval` / `survey` / `server` 三段在 PUT 白名单里（写得进磁盘），
            # 但 GET 不返回；`recommend` / `ingest` 两段**连写都写不进去**。
            # 于是 `suppress_days`、`classics_enabled`、`ingest.crossref` 等只能手改 zjnote.json。
            # 现在五段一律返回"生效值"（默认 + 用户覆盖），设置页才有得可读、可回填。
            "retrieval": cur.raw.get("retrieval") or {},
            "survey": cur.raw.get("survey") or {},
            "server": {k: v for k, v in (cur.raw.get("server") or {}).items()
                       if k in ("host", "port", "ask_deadline_s")},
            "recommend": cur.raw.get("recommend") or {},
            "ingest": cur.raw.get("ingest") or {},
            "env_key": bool(os.environ.get("DEEPSEEK_API_KEY")),
        }

    @app.put("/api/v1/settings")
    def settings_put(payload: dict = Body(...)):
        """保存非密钥配置（含任务路由）。

        v1.17.0（R16-③）：**路由要校验"模型属于该来源"**。旧实现照单全收，于是
        "deepseek 来源 + 南湖模型"这种组合能存进去，运行期才 400（静默失败最难查）。
        现在写库前拦掉，并保持原配置不变。
        """
        from zjnote import settings_store as SS
        from zjnote.llm import providers as _prov
        cfg = SS.read_config()
        routes_in = payload.get("routes")
        if isinstance(routes_in, dict):
            merged_routes = {**(cfg.get("routes") or {}), **routes_in}
            for task, r in routes_in.items():
                if not isinstance(r, dict):
                    continue
                if "thinking" in r:
                    # 写侧归一：拒绝把历史档位重新写回磁盘（否则每次保存都在制造同一个 bug）
                    r["thinking"] = Settings.normalize_thinking(r.get("thinking"))
                prof = r.get("profile") or (merged_routes.get(task) or {}).get("profile") or ""
                model = r.get("model") or (merged_routes.get(task) or {}).get("model") or ""
                if not prof or not model:
                    continue
                # v1.52.0（逻辑审查 P2）：路由不得指向已删除/tombstone/不存在的来源，
                # 否则保存成功、运行期才失败；写侧就拦。
                provs_now = cfg.get("providers") or {}
                if prof not in provs_now:
                    return JSONResponse(
                        {"error": f"来源不存在或已删除：{prof}",
                         "hint": "先在设置页新增/启用该来源，或把该任务路由改到现有来源"},
                        status_code=400)
                pv = provs_now.get(prof) or {}
                ms = pv.get("models")
                if isinstance(ms, str):
                    import re as _re_ms
                    ms = [x.strip() for x in _re_ms.split(r"[,，]", ms) if x.strip()]
                else:
                    ms = list(ms) if isinstance(ms, (list, tuple)) else (list(ms.keys()) if isinstance(ms, dict) else [])
                if ms and model not in ms:
                    return JSONResponse(
                        {"error": f"模型 {model} 不属于来源 {prof}（该来源有 {len(ms)} 个模型）",
                         "hint": "请在设置页用来源联动的模型下拉重新选择"}, status_code=400)
        # v1.39.0（第三十九轮 B21）：**未知字段必须拒收**。
        # 旧实现只把白名单里的键写进配置，其余**静默丢弃并返回 ok:true** ——
        # 实测 `PUT {"recommend":{"suppress_days":7}}` 拿到 200 + ok:true，
        # 而 zjnote.json 里根本没有 recommend 段。这是"假成功"，比"没有这个开关"更糟：
        # 脚本/UI/第三方集成都以为保存成功了。现在显式 400 并列出被拒字段。
        allowed = ("budget", "translate", "retrieval", "survey", "routes", "server",
                   "recommend", "ingest")
        unknown = [k for k in (payload or {}) if k not in allowed]
        if unknown:
            return JSONResponse(
                {"error": f"不支持的配置段：{', '.join(sorted(unknown))}",
                 "rejected_keys": sorted(unknown),
                 "hint": f"可写段：{', '.join(allowed)}"}, status_code=400)
        # v1.42.5（第四十二轮 D29 根因）：**逐层合并**，见模块级 `_merge_section()`。
        for k in allowed:
            if k in payload and isinstance(payload[k], dict):
                cfg[k] = _merge_section(cfg.get(k), payload[k])
        SS.write_config(cfg)
        return {"ok": True, "config": cfg}

    @app.put("/api/v1/providers/{profile}")
    def provider_put(profile: str, payload: dict = Body(...)):
        from zjnote import settings_store as SS
        # v1.51.0：只写磁盘原文，不把 read_config() 合并出的内置默认来源落盘。
        # 旧实现会把 nanhuinfer 一并写进 demo 的 zjnote.json，下一次读取就被当成
        # “用户显式声明”而重新出现在来源列表里（P4 残余 R1）。
        cfg = SS.read_config(with_defaults=False)
        provs = cfg.setdefault("providers", {})
        # v1.52.0：新增来源从空白开始；只有真内置来源（默认表里有、且未被 tombstone）
        # 才继承默认模板。旧实现从合并配置起底，导致用户新建同名 `nanhuinfer` 时
        # 继承了过期的 127.0.0.1:8788 / 旧模型 → 测试连接 10054。
        from zjnote.config import DEFAULT_PROVIDERS as _DP
        _is_new = profile not in provs
        if _is_new:
            _merged = (SS.read_config().get("providers") or {}).get(profile) or {}
            if not _merged and profile in (_DP or {}):
                import copy as _copy
                _merged = _copy.deepcopy((_DP or {}).get(profile) or {})
            provs[profile] = dict(_merged)
        # 用户显式重新保存一个来源 ⇒ 解除它的删除 tombstone（防默认复活标记）
        _stones = [str(x) for x in (cfg.get("provider_tombstones") or []) if str(x).strip()]
        if profile in _stones:
            _stones = [x for x in _stones if x != profile]
            if _stones:
                cfg["provider_tombstones"] = _stones
            else:
                cfg.pop("provider_tombstones", None)
        p = provs[profile]
        for k in ("label", "api_style"):
            if k in payload:
                p[k] = str(payload[k])
        if "base_url" in payload:
            _bu = str(payload["base_url"] or "").strip().rstrip("/")
            if _bu:
                import urllib.parse as _upq
                try:
                    _uq = _upq.urlparse(_bu)
                    _uport = _uq.port
                except Exception:
                    _uq, _uport = None, None
                if (_uq is None or _uq.scheme not in ("http", "https") or not _uq.hostname
                        or _uport is not None and not (1 <= int(_uport) <= 65535)
                        or any(ch.isspace() for ch in _bu)):
                    return JSONResponse(
                        {"ok": False, "error": "Base URL 不合法（需要 http(s)://主机[:端口][/路径]）",
                         "hint": "例如 https://api.deepseek.com 或 http://host:port/v1；不能含空格/缺主机名"},
                        status_code=400)
            # 空 base_url：新建**非内置**来源保留空（等用户填）；已有来源不清空旧值
            # （v1.52.0 UI 审查 F-05：旧写法会把同名已有用户来源的 base_url 清空）。
            if _bu or (_is_new and profile not in (_DP or {})):
                p["base_url"] = _bu
        if "models" in payload:
            ms = payload["models"]
            p["models"] = [m.strip() for m in ms if str(m).strip()] if isinstance(ms, list) else \
                [x.strip() for x in str(ms).split(",") if x.strip()]
        if "enabled" in payload:
            p["enabled"] = bool(payload["enabled"])
        # v1.43.1（D37）：**配置变更留痕**。这次事故里"某个来源被停用/URL 被改写"没有任何记录，
        # 只能靠翻备份反推。以后每次写 provider 都记一条（不含密钥），出问题一眼定位是谁改的。
        try:
            from zjnote.core import store as _st
            _rec = {"at": _st.now(), "profile": profile,
                    "changed": {k: ("***" if k == "api_key" else v)
                                for k, v in payload.items() if k != "api_key"},
                    "has_key": bool((payload.get("api_key") or "").strip()),
                    "only_enabled": sorted(payload.keys()) == ["enabled"]}
            _logf = _st.config_dir() / "config-changes.jsonl" if hasattr(_st, "config_dir") else None
            if _logf is None:
                from zjnote.config import _library_root as _lr
                _logf = _lr() / "data" / "logs" / "config-changes.jsonl"
            _logf.parent.mkdir(parents=True, exist_ok=True)
            with _logf.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(_rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
        key = (payload.get("api_key") or "").strip()
        if key:
            secrets = SS.read_secrets()
            secrets[profile] = key
            SS.write_secrets(secrets)
            p["api_key_ref"] = f"secret:{profile}"     # 指向 secrets.json
        if payload.get("clear_key"):
            secrets = SS.read_secrets()
            secrets.pop(profile, None)
            SS.write_secrets(secrets)
            p.pop("api_key_ref", None)
        SS.write_config(cfg)
        try:
            from zjnote.llm.client import breaker_clear as _bc2
            _bc2(profile=profile)
        except Exception:
            pass
        return {"ok": True, "provider": SS.provider_view(profile, cfg, SS.read_secrets(), None)}

    @app.delete("/api/v1/providers/{profile}")
    def provider_delete(profile: str):
        """删除来源（v1.52.0：用户来源/内置来源统一语义）。

        - 404：来源不存在（含已删的 tombstone）；
        - 409 provider_in_use：仍被任务路由引用，返回 routes 列表；
        - 409 demo_builtin_provider：demo 唯一可用内置来源（先加一个再删）；
        - 409 last_provider：最后一个启用来源（先加/启用另一个再删）；
        - 200：写 raw 原文并清理 secrets；**内置默认来源**额外写 `provider_tombstones`，
          防止下次读取默认配置时复活；用户来源不加 tombstone。
        """
        from zjnote import settings_store as SS
        from zjnote.config import DEFAULT_PROVIDERS, DEMO_ONLY_PROFILE

        def _pdel(code: str, msg: str, hint: str, status: int, **extra):
            return JSONResponse({"ok": False, "code": code, "error": redact(msg),
                                 "hint": hint, **extra}, status_code=status)

        cfg = SS.read_config()                        # 生效配置（默认 + 用户，已过 tombstone/demo 过滤）
        raw = SS.read_config(with_defaults=False)     # 磁盘原文：成功路径只改这一份
        provs = cfg.get("providers") or {}
        if profile not in provs:
            return _pdel("not_found", f"来源不存在：{profile}",
                         "刷新来源列表后重试", 404)
        used = sorted(t for t, r in (cfg.get("routes") or {}).items()
                      if isinstance(r, dict) and str(r.get("profile") or "") == profile)
        enabled_rest = [n for n, v in provs.items()
                        if n != profile and bool((v or {}).get("enabled", True))]
        if cfg.get("demo") and profile == DEMO_ONLY_PROFILE and not enabled_rest:
            _why = (f"，当前还被 {len(used)} 个任务路由使用，需先把这些任务改到别的来源"
                    if used else "")
            return _pdel(
                "demo_builtin_provider",
                f"demo 版唯一可用内置来源 {profile} 不能删除：删除后将没有任何可用的模型来源{_why}",
                "先新增一个来源，再到「任务路由」里改用它，然后回来删除这个内置来源；"
                "不需要它时也可以先停用（取消「启用」后保存）",
                409, routes=used)
        if used:
            return _pdel(
                "provider_in_use",
                f"来源被 {len(used)} 个任务路由使用，请先改路由",
                "在「任务路由」把这几个任务改到别的来源，然后回来删除",
                409, routes=used)
        if not enabled_rest:
            return _pdel(
                "last_provider",
                "至少保留一个来源：这是最后一个启用的模型来源，"
                "删除后所有 AI 功能都将不可用",
                "先新增（或启用）另一个来源，再回来删除这一个",
                409)
        # ---- 执行：只写磁盘原文；用户来源与内置来源都允许删除
        raw_provs = raw.get("providers") if isinstance(raw.get("providers"), dict) else {}
        is_builtin = profile in (DEFAULT_PROVIDERS or {})
        raw_provs.pop(profile, None)
        raw["providers"] = raw_provs
        if is_builtin:
            stones = [str(x) for x in (raw.get("provider_tombstones") or []) if str(x).strip()]
            if profile not in stones:
                stones.append(profile)
            raw["provider_tombstones"] = sorted(stones)
        else:
            # 用户来源删掉后不写 tombstone；若历史 tombstone 残留同名，清理掉。
            stones = [str(x) for x in (raw.get("provider_tombstones") or []) if str(x).strip()]
            if profile in stones:
                stones = [x for x in stones if x != profile]
                raw["provider_tombstones"] = stones or None
                if raw["provider_tombstones"] is None:
                    raw.pop("provider_tombstones", None)
        SS.write_config(raw)
        secrets = SS.read_secrets()
        had_secret = profile in secrets
        if had_secret:
            secrets.pop(profile, None)
            SS.write_secrets(secrets)
        try:
            from zjnote.core import store as _st
            _rec = {"at": _st.now(), "profile": profile, "action": "delete",
                    "changed": {"removed": True, "builtin": bool(is_builtin)},
                    "has_key": had_secret}
            _logf = _st.config_dir() / "config-changes.jsonl" if hasattr(_st, "config_dir") else None
            if _logf is None:
                from zjnote.config import _library_root as _lr
                _logf = _lr() / "data" / "logs" / "config-changes.jsonl"
            _logf.parent.mkdir(parents=True, exist_ok=True)
            with _logf.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(_rec, ensure_ascii=False) + "\n")
        except Exception:                                         # noqa: BLE001
            pass
        return {"ok": True, "removed": profile, "secrets_removed": had_secret,
                "remaining": sorted((SS.read_config().get("providers") or {}).keys())}

    @app.post("/api/v1/providers/{profile}/check")
    def provider_check_now(profile: str, payload: dict = Body(default={})):
        """真实连通性测试：拉 `/models`，返回延迟与模型数；错误分级 + 可操作 hint。

        v1.52.0：使用 fresh 生效配置（raw + secrets；`SS.current()` 在写配置后失效重载）；
        校验 base_url 与“指向应用自身端口”的自环；把 URLError/WinError/HTTP 状态翻成
        用户能执行的错误，而不是只回 `URLError: <urlopen error ...>`。
        """
        import socket as _sock
        import time as _t
        import urllib.error as _ue
        import urllib.parse as _up
        import urllib.request as _u
        from zjnote import settings_store as SS
        s2 = SS.current()
        cfg = (s2.raw.get("providers") or {}).get(profile)
        if cfg is None:
            return _err(f"来源不存在：{profile}", "刷新来源列表后重试", 404)
        from zjnote.config import resolve_secret
        payload = payload or {}
        _stored_base = str(cfg.get("base_url") or "").strip().rstrip("/")
        _override_base = str(payload.get("base_url") or "").strip().rstrip("/")
        _override_key = str(payload.get("api_key") or "").strip()
        # v1.52.0（逻辑审查 P1 安全）：不允许把已保存的 Key 发往客户端临时指定的新 Base URL；
        # 测试新地址必须同时提交 Key（或先保存）。
        if _override_base and _override_base != _stored_base and not _override_key:
            return JSONResponse(
                {"ok": False, "health": "need_key",
                 "error": "更改 Base URL 测试时需要同时填写 API Key",
                 "hint": "为避免把已保存的 Key 发往新地址：请重新输入 Key，或先保存配置再测试"},
                status_code=400)
        key = _override_key or resolve_secret(cfg.get("api_key_ref")) or ""
        base = _override_base or _stored_base
        if not key:
            return {"ok": False, "health": "no_key", "error": "没有密钥：请先在设置页填写",
                    "hint": "把该来源的 API Key 粘贴到「密钥」并保存后再点测试连接"}
        if not base:
            return {"ok": False, "health": "no_base_url", "error": "缺少 Base URL",
                    "hint": "填写该来源的 OpenAI 兼容地址（如 https://api.deepseek.com 或 http://host:port/v1）"}
        u = _up.urlparse(base)
        if u.scheme not in ("http", "https") or not u.hostname:
            return {"ok": False, "health": "bad_base_url", "error": "Base URL 格式不合法",
                    "hint": "必须以 http:// 或 https:// 开头，并包含主机名"}
        try:
            app_port = int((s2.raw.get("server") or {}).get("port") or 8788)
        except Exception:
            app_port = 8788
        try:
            _port = int(u.port or (443 if u.scheme == "https" else 80))
        except Exception:
            _port = 0
        if u.hostname in ("127.0.0.1", "localhost", "0.0.0.0", "::1") and _port == app_port:
            return {"ok": False, "health": "bad_base_url",
                    "error": "Base URL 指向 zjnote 应用自身端口",
                    "hint": f"本服务使用 {app_port}；模型网关应是另一个地址/端口，不要把 zjnote 自己当模型来源"}
        t0 = _t.time()
        try:
            req = _u.Request(base + "/models", headers={"Authorization": f"Bearer {key}"})
            with _u.urlopen(req, timeout=12) as r:
                data = json.loads(r.read().decode("utf-8", "replace") or "{}")
            from zjnote.llm.providers import models_from_payload
            ms, caps = models_from_payload(data)
        except _ue.HTTPError as e:
            code = int(e.code or 0)
            if code in (401, 403):
                return {"ok": False, "health": "auth_error",
                        "error": f"鉴权失败（HTTP {code}）：API Key 无效或无权限",
                        "hint": "检查 API Key 是否过期/复制完整；或该 Key 是否有此来源的权限"}
            if code == 404:
                return {"ok": False, "health": "not_found",
                        "error": "接口不存在（HTTP 404）：Base URL 路径可能不对",
                        "hint": "OpenAI 兼容地址通常以 /v1 结尾；检查是否少了 /v1 或多写了 /models"}
            return {"ok": False, "health": "http_error",
                    "error": f"来源返回 HTTP {code}", "hint": "检查 Base URL、账号状态或稍后重试"}
        except _ue.URLError as e:
            reason = getattr(e, "reason", e)
            txt = str(reason)
            if "10054" in txt or isinstance(reason, ConnectionResetError):
                return {"ok": False, "health": "unreachable",
                        "error": "连接被远端重置（WinError 10054）",
                        "hint": "检查 Base URL 是否可达、是否被代理/防火墙拦截；本机网关不要填 zjnote 自己的端口"}
            if "10061" in txt or isinstance(reason, ConnectionRefusedError):
                return {"ok": False, "health": "unreachable",
                        "error": "连接被拒绝（目标端口没有服务）",
                        "hint": "确认模型网关已启动、主机/端口正确，且与本机网络互通"}
            if "timed out" in txt.lower() or isinstance(reason, (_sock.timeout, TimeoutError)):
                return {"ok": False, "health": "unreachable",
                        "error": "连接超时：12 秒内没有响应",
                        "hint": "检查网络/代理、Base URL；内网网关确认可从本机访问"}
            return {"ok": False, "health": "unreachable",
                    "error": f"无法连接：{type(reason).__name__}: {str(reason)[:120]}",
                    "hint": "检查 Base URL 的协议/主机/端口，以及网络是否可达"}
        except Exception as e:
            return {"ok": False, "health": "unreachable",
                    "error": f"{type(e).__name__}: {str(e)[:120]}",
                    "hint": "检查 Base URL 与网络；稍后重试"}
        # v1.52.0（逻辑审查 P2）：测试成功清掉该来源熔断，否则用户看绿灯仍被 600s 冷却拦住。
        try:
            from zjnote.llm.client import breaker_clear as _bc
            _bc(profile=profile)
        except Exception:
            pass
        # v1.14.0（P1-3）：返回全部模型与能力；前端直接写回配置，任务路由可选。
        return {"ok": True, "health": "ok", "latency_ms": int((_t.time() - t0) * 1000),
                "models": ms, "count": len(ms), "capabilities": caps,
                "fetched_at": _t.strftime("%Y-%m-%dT%H:%M:%S")}

    @app.get("/api/v1/providers")
    def providers_list():
        from zjnote.llm import providers
        conn = store.connect(s)
        try:
            rows = conn.execute("SELECT profile, health, last_check, detail FROM provider_state").fetchall()
            state = {r["profile"]: dict(r) for r in rows}
        finally:
            conn.close()
        cur = _live()
        from zjnote.config import DEFAULT_PROVIDERS as _DP
        profs = providers.list_profiles(cur)
        for _p in profs:
            _p["builtin"] = _p.get("profile") in (_DP or {})
            _p["user_defined"] = not _p["builtin"]
        return {"profiles": profs, "state": state,
                "routes": cur.routes}

    @app.post("/api/v1/providers/check")
    def providers_check(payload: dict = Body(default={})):
        """连通性探测（v1.26.0：**用当前配置** + 支持"只探未检测/过期的"）。

        v1.25.0 之前这里有三个问题（用户报"南湖显示未检测"）：
          ① 用启动快照 `s` → 改完配置后探测仍用旧配置（与 W62 同类）；
          ② 只有手动点「测试连接」才会写 `provider_state`，**没有自动探测** → 新来源永远是"未检测"；
          ③ 前端没有"检测中"这一态。
        现在：`cur = _live()`；`payload.only_stale=true` 时只探"没有记录 / 超过 6h / 上次失败"的来源，
        让设置页加载后自动补一次，把"未检测"变成"检测中 → 已连通/失败"。
        """
        from datetime import datetime, timedelta

        from zjnote.llm import providers
        cur = _live()                              # ★ 不用启动快照
        payload = payload or {}
        name = payload.get("name") or "deepseek-official"
        names = [p["profile"] for p in providers.list_profiles(cur)]
        if payload.get("only_stale"):
            state = {}
            try:
                conn = store.connect(cur)
                try:
                    for r in conn.execute("SELECT profile, last_check, health FROM provider_state"):
                        state[r["profile"]] = dict(r)
                finally:
                    conn.close()
            except Exception:
                state = {}
            horizon = datetime.now() - timedelta(hours=6)
            stale = []
            for n_, st_ in [(n, state.get(n)) for n in names]:
                if not st_ or not st_.get("last_check"):
                    stale.append(n_)
                    continue
                try:
                    last = datetime.fromisoformat(str(st_["last_check"]))
                except Exception:
                    stale.append(n_)
                    continue
                if last < horizon or str(st_.get("health") or "") != "ok":
                    stale.append(n_)
            names = stale
            if not names:
                return {"results": [], "skipped": "all_fresh"}
        # v1.26.0（审查修正）：探测**成功**就清掉该来源的熔断 —— 否则用户在设置页点了
        # 「测试连接」看到绿的，回来后仍然被 600 s 冷却挡着（错误文案却教他这么做）。
        def _check(_n: str) -> dict:
            from zjnote.llm import client as _llmc
            r = providers.check(cur, _n, probe_chat=True)
            try:
                if str((r or {}).get("health") or "") == "ok":
                    _llmc.breaker_clear(profile=_n)
            except Exception:
                pass
            return r

        if payload.get("all"):
            return {"results": [_check(n) for n in names]}
        return _check(name)

    @app.get("/api/v1/llm/status")
    def llm_status():
        """v1.52.0：AI 能力快照（不联网、不返回任何 Key）；前端横幅/按钮据此前置提示。"""
        from zjnote.llm import capability
        cur = _live()
        st = capability.status(cur)
        # 附带来源摘要（供“去设置”定位；无 key 值）
        from zjnote.llm import providers as _prov
        profs = []
        for p in _prov.list_profiles(cur):
            profs.append({"profile": p["profile"], "label": p.get("label"),
                          "enabled": p.get("enabled"), "has_key": p.get("has_key"),
                          "health": None})
        return {**st, "providers": profs}

    # ---------------------------------------------------------------- recommend
    @app.get("/api/v1/recommend")
    def recommend_today():
        from zjnote.recommend import rank
        return rank.today(s)

    def _recommend_factory(spec: dict) -> dict:
        """v1.50.0：重启后从 retry_spec 重建推荐任务（只允许白名单参数）。"""
        params = dict(spec or {})
        try:
            limit = max(1, min(50, int(params.get("limit") or 8)))
        except Exception:
            limit = 8
        use_web = bool(params.get("use_web", False))

        def _run():
            from zjnote.recommend import rank
            out = rank.run_daily(_live(), limit=limit, use_web=use_web,
                                 force=True, deadline_s=540.0)
            items = list(out.get("items") or []) + list(out.get("supplement") or [])
            errs = [x for x in items if x.get("llm_error")]
            if errs and not any(str(x.get("tldr") or "").strip() for x in items):
                out["ok"] = False
                out["error"] = f"推荐生成失败：{len(errs)} 条 LLM 调用全部失败"
            return out
        return {"fn": _run, "args": (), "kwargs": {}, "run": _run,
                "name": "recommend", "deadline": 900.0,
                "job_key": "", "retry_spec": {"kind": "recommend",
                                              "limit": limit, "use_web": use_web}}
    jobs.register_factory("recommend", _recommend_factory)

    @app.post("/api/v1/recommend/run")
    def recommend_run(payload: dict = Body(default={})):
        """跑一期推荐。

        v1.39.1（第三十九轮 B47/B48）两处修复：
        1. **改用 `_live()` 而不是启动快照 `s`** —— 旧实现把进程启动时的 Settings 闭包进去，
           于是设置页改了 `recommend.suppress_days` / `classics_enabled` 之后**跑推荐毫无变化**
           （与 v1.24.0 修的"路由热生效"是同一类病灶：快照 vs 当前配置）；
        2. **把 `force` 透传下去** —— 旧实现收了 `{"force":true}` 但从不传给 `run_daily`，
           于是当天已有缓存时永远返回旧结果，看起来"点了没反应"。
        """
        from zjnote.recommend import rank
        cur = _live()
        pf = payload or {}
        _gate = _cap_gate(["recommend"])
        if _gate is not None:
            return _gate

        def _run_rec():
            out = rank.run_daily(cur, limit=int(pf.get("limit", 8)),
                                 use_web=bool(pf.get("use_web", False)),
                                 force=bool(pf.get("force", False)),
                                 deadline_s=540.0)
            # v1.52.0：所有条都 LLM 失败且没有任何 tldr ⇒ 任务标错，不伪装“推荐完成”。
            items = list(out.get("items") or []) + list(out.get("supplement") or [])
            errs = [x for x in items if x.get("llm_error")]
            if errs and not any(str(x.get("tldr") or "").strip() for x in items):
                out["ok"] = False
                out["error"] = f"推荐生成失败：{len(errs)} 条 LLM 调用全部失败"
            return out
        return {"job_id": jobs.submit(
            "recommend", _run_rec, deadline=900.0,
            retry_spec={"kind": "recommend", "limit": int(pf.get("limit", 8)),
                        "use_web": bool(pf.get("use_web", False))})}

    # v1.39.1（第三十九轮 B4）：这里原本**重复注册**了 `GET /api/v1/taxonomy`
    # （第一个在文件前部，带同样的返回结构）。FastAPI 只认先注册的那条，
    # 于是这段代码**运行期永不命中**，还带了个从不生效的 `low_confidence_threshold` 参数。
    # 已删除；若将来需要该参数，请合并进前面那条真正的实现，不要另起一条同路径路由。

    @app.get("/api/v1/profile/interest")
    def profile_interest_get():
        from zjnote.recommend import profile as prof
        cur = prof.effective(s)
        return {"disciplines": cur.get("disciplines") or [], "keywords": cur.get("keywords") or []}

    @app.post("/api/v1/profile/interest")
    def profile_interest_set(payload: dict = Body(...)):
        """声明研究兴趣（stated）：门类 slug 列表 + 关键词。与导入/推荐/综述强联动。

        v1.14.0（P1-4）：**写后回读**再返回——前端拿返回值重绘，勾选就不会"保存后消失"；
        关键词在后端按 `, ， ; ； 、` 再规范化一次（前端切分不全）。
        """
        from zjnote.recommend import profile as prof
        discs = sorted({str(x).strip() for x in (payload.get("disciplines") or [])
                        if str(x).strip()})
        kws = prof.split_keywords([str(x) for x in (payload.get("keywords") or [])])
        prof.upsert(s, "stated", "interest", {"disciplines": discs, "keywords": kws})
        cur = prof.effective(s)
        return {"ok": True, "disciplines": cur.get("disciplines") or [],
                "keywords": cur.get("keywords") or []}

    @app.get("/api/v1/recommend/due")
    def recommend_due(cadence: str = "weekly"):
        """这一期该不该跑（每周一/每日/每月节律，v1.13.0 D4）。"""
        from zjnote.recommend import rank
        return rank.due_info(s, cadence=cadence)

    @app.get("/api/v1/recommend/history")
    def recommend_history(limit: int = 30):
        from zjnote.recommend import rank
        return {"runs": rank.history(s, limit=limit), "keep": rank.KEEP_RUNS}

    @app.get("/api/v1/recommend/history/{day}")
    def recommend_history_one(day: str):
        from zjnote.recommend import rank
        d = rank.get_run(s, day)
        return d or _err("该期推荐不存在", "", 404)

    @app.delete("/api/v1/recommend/history/{day}")
    def recommend_history_delete(day: str):
        """删除某一天的推荐结果。

        v1.42.0（第四十二轮 C6）：不存在 ⇒ **404**。旧实现 200 + `{"deleted": false}`，
        调用方（含脚本）分不清"删掉了"与"本来就没有"。
        """
        from zjnote.recommend import rank
        r = rank.delete_run(s, day)
        if isinstance(r, dict) and not r.get("deleted") and not r.get("rows"):
            return _err(f"没有这一天的推荐：{day}", "刷新历史列表后重试", 404)
        return r

    # ---------------------------------------------------------------- jobs
    def _slug_titles() -> dict:
        """任务显示名要用的"slug → 中文"映射（v1.37.0·T2）。

        来源两处：① 综述切片的标题（`survey_slices.title`）；② 学科方向的中文名
        （`tax__computer_science` → `计算机科学`）。失败就返回空表（显示名退化为英文）。
        """
        out: dict = {}
        try:
            from zjnote.core import store as _st
            _c = _st.connect(_live())
            try:
                for r in _c.execute("SELECT slug, title FROM survey_slices"):
                    if r[0] and r[1]:
                        out[str(r[0])] = str(r[1])
            finally:
                _c.close()
        except Exception:
            pass
        try:
            from zjnote.ingest import taxonomy as _tax
            _tree = _tax.load(_live()) if hasattr(_tax, "load") else None
            for t in ((_tree or {}).get("topics") or []):
                slug = str(t.get("slug") or "")
                name = str(t.get("name") or "")
                if slug and name:
                    out[f"tax__{slug}"] = name
                    out[slug] = name
        except Exception:
            pass
        return out

    # v1.50.0（V50-104/108）：任务控制端点的统一状态码映射。
    # 旧实现所有失败都 200 + `ok:false`，前端只能靠文案猜；现在：
    #   · 任务不存在 → 404；
    #   · **明确的状态冲突**（无持久化配方 / 不是 paused / 已有活动尝试 / 还在运行）→ 409，
    #     响应体仍是 `{ok:false, code, status, error}`，文案可操作（不再显示必败的"重试"）；
    #   · 其余保持 200（成功、已结束等旧契约）。
    _JOB_CONFLICT_CODES = {"no_recipe", "factory_error", "not_paused", "not_in_memory",
                           "busy", "active_attempt"}

    def _job_conflict_or(r, jid: str):
        if not isinstance(r, dict):
            return r
        if (r.get("error") or "") == "任务不存在" or r.get("code") == "not_found":
            return _err(f"任务不存在：{jid}", "刷新任务条后重试", 404)
        if r.get("ok") is False and r.get("code") in _JOB_CONFLICT_CODES:
            return JSONResponse(status_code=409, content=r)
        return r

    @app.get("/api/v1/jobs/{job_id}")
    def job(job_id: str):
        j = jobs.get(job_id)
        if not j:
            return _err("任务不存在", "", 404)
        try:
            j = dict(j)
            j["name_zh"] = jobs.human_name(j.get("name") or "", _slug_titles())
        except Exception:
            j["name_zh"] = j.get("name") or ""
        return j

    @app.post("/api/v1/jobs/{job_id}/cancel")
    def job_cancel(job_id: str):
        """**撤销**一个后台任务（v1.31.0 / 第 30 轮）。

        排队中的任务立刻置 `cancelled`；运行中的只打撤销请求，由任务自己在
        **步骤/页边界**停下（不强杀线程，避免半篇脏文档 / 半页脏译文）。
        """
        # v1.42.0（C7）：任务不存在 ⇒ **404**（旧实现 200 + `{"ok": false, "error": "任务不存在"}`）
        r = jobs.request_cancel(job_id)
        if isinstance(r, dict) and (r.get("error") or "") == "任务不存在":
            return _err(f"任务不存在：{job_id}", "刷新任务条后重试", 404)
        return r

    @app.post("/api/v1/jobs/{job_id}/pause")
    def job_pause(job_id: str):
        """暂停任务（v1.49.x）：协作式，安全边界停下；不产生半篇脏数据。"""
        r = jobs.request_pause(job_id)
        if isinstance(r, dict) and (r.get("error") or "") == "任务不存在":
            return _err(f"任务不存在：{job_id}", "刷新任务条后重试", 404)
        return r

    @app.post("/api/v1/jobs/{job_id}/resume")
    def job_resume(job_id: str):
        """继续已暂停任务（进程内配方 / 重启后从 retry_spec 白名单 factory 重建）。"""
        r = jobs.resume(job_id)
        return _job_conflict_or(r, job_id)

    @app.post("/api/v1/jobs/{job_id}/retry")
    def job_retry(job_id: str):
        """重试失败/暂停/中断任务（同配方新任务；已完成项由继承的检查点跳过）。"""
        r = jobs.retry(job_id)
        return _job_conflict_or(r, job_id)

    @app.post("/api/v1/jobs/{job_id}/ack")
    def job_ack(job_id: str):
        """确认失败（健康徽标不再统计）。"""
        r = jobs.ack_failed(job_id)
        if isinstance(r, dict) and (r.get("error") or "") == "任务不存在":
            return _err(f"任务不存在：{job_id}", "刷新任务条后重试", 404)
        return r

    @app.get("/api/v1/jobs")
    def job_list():
        _items = jobs.list_jobs()
        try:
            _titles = _slug_titles()
            _items = [dict(x, name_zh=jobs.human_name(x.get("name") or "", _titles))
                      for x in _items]
        except Exception:
            pass
        return {"jobs": _items}

    # ---------------------------------------------------------------- static
    if WEB_DIR.is_dir():
        @app.get("/")
        def index():
            """首页：注入构建指纹（v1.16.0，R14-P0）。

            `?v=<build>` 让浏览器把"新前端"当成新 URL；`window.__zjnoteBuild` 供前端与
            `/api/v1/health` 比对，不一致就自动刷新一次（用户永远看不到隔夜前端）。
            """
            from fastapi.responses import HTMLResponse
            try:
                html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            except OSError:
                return _err("index.html 缺失", "", 500)
            html = html.replace(
                '<script type="module" src="/js/app.js"></script>',
                f'<script>window.__zjnoteBuild={BUILD_ID!r};</script>\n'
                f'<script type="module" src="/js/app.js?v={BUILD_ID}"></script>')
            return HTMLResponse(html, headers={"Cache-Control": "no-cache, must-revalidate"})

        for sub in ("js", "css", "vendor"):
            d = WEB_DIR / sub
            if d.is_dir():
                app.mount(f"/{sub}", StaticFiles(directory=str(d)), name=sub)

        @app.get("/assets/{rest:path}")
        def assets(rest: str):
            p = WEB_DIR / "assets" / rest
            if not p.is_file():
                return _err("资源不存在", "", 404)
            return FileResponse(str(p), media_type=mimetypes.guess_type(p.name)[0] or "application/octet-stream")
    else:
        @app.get("/")
        def index_missing():
            return PlainTextResponse(f"前端目录缺失: {WEB_DIR}", status_code=500)

    # v1.22.0（R21-③）：**后台预热统计**。用量/缓存三个聚合各要 5–10 s（1.3 GB 库 + 9p 挂载），
    # 让第一次打开设置页的人等它是不合理的——服务启动后在后台线程先算好，之后（含过期后）
    # 一律 stale-while-revalidate：**永远是旧值秒回 + 后台静默更新**。
    def _warm_stats():
        import threading
        def _run():
            # v1.29.0（P14）：**先播种**（毫秒级，不阻塞）——上次进程落盘的快照立刻可用，
            # 于是"服务刚起来就点设置页"不会再等 40 s；随后这些 key 会被下面的预热覆盖成新值。
            try:
                _seed_stats_from_snapshots(s)
            except Exception:
                pass
            _time.sleep(3)                    # 让启动流程先跑完
            from zjnote.core import memo
            from zjnote.llm import budget, cache as cache_mod
            def _usage_totals():
                c = store.connect(s)
                try:
                    u = budget.used(c)
                finally:
                    c.close()
                # 键名必须与 `_usage_cached()` 一致（同一个 memo key，不一致就会互相覆盖）
                return {"used_today": u["today_tokens"], "used_month": u["month_tokens"]}
            def _stats():
                st = _build_cache_stats(s)
                _memo_save(s, "cache_stats", st)
                return st
            def _cost():
                val = _build_usage_report(s, 30)
                _memo_save(s, "usage_report", val)
                return val
            # 三个聚合并行预热（串行时后者要等前者 10 s，实测首访仍会撞上"还没算完"）
            import threading as _th
            def _slugs():
                from zjnote.survey import runs as _runs
                return _runs.list_slugs(s)
            def _hstats():
                c = store.connect(s)
                try:
                    return store.stats(c)
                finally:
                    c.close()

            def _hbudget():
                c = store.connect(s)
                try:
                    return budget.check(s, c)
                finally:
                    c.close()
            jobs = (("usage:totals", _usage_totals), ("cache:stats", _stats),
                    ("usage:report:30", _cost), ("survey:slugs", _slugs),
                    ("health:stats", _hstats), ("usage:budget", _hbudget))
            ths = []
            for key, fn in jobs:
                def _one(k=key, f=fn):
                    try:
                        memo.get_swr(k, 120, f)
                    except Exception:
                        pass                  # 预热失败不影响服务
                t = _th.Thread(target=_one, name=f"warm:{key}", daemon=True)
                t.start()
                ths.append(t)
            for t in ths:
                t.join(timeout=120)
        threading.Thread(target=_run, name="warm-stats", daemon=True).start()
    if not readonly:
        _warm_stats()          # 预热会把 memo 快照落盘到 data/diag/memo —— 只读态跳过

    return app


def _default_app() -> FastAPI:
    """服务入口用的**真实库** app（惰性创建）。

    为什么不能像旧代码一样在模块底部 `app = create_app()`：那样**任何** `import zjnote.api.app`
    （包括纯 `from zjnote.api.app import create_app` 的测试）都会立刻 `load_settings()` 真库并
    跑 migrate / mark_interrupted / prune / 启动侧车扫描 —— 三起"隔离失效"事故里真库被写的
    一条主路。改成 PEP 562 惰性属性后，只有真正 `app` 被引用（uvicorn `zjnote.api.app:app` /
    `from zjnote.api.app import app`）时才构建。
    """
    return create_app()


def __getattr__(name: str):
    if name == "app":
        g = globals()
        _a = g.get("_app_instance")
        if _a is None:
            _a = g["_app_instance"] = _default_app()
        return _a
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
