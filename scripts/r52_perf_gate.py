#!/usr/bin/env python3
"""R52 性能门：**真实浏览器**测文献池翻页（空闲 / 后台写入时），不达标即失败。

口径：
  · 浏览器：Windows Chrome 无头（与产品截图/探针同一渲染链路），页面内 `?perf=1` 用真实
    `performance.now()` 计时，结果经诊断端点回传（**不用 --virtual-time-budget**，避免假时钟）；
  · 场景A 空闲：只开服务 + 浏览器；
  · 场景B 后台写入：真的跑一次产品导入（小 PDF，`translate=False`），导入进行中测翻页；
  · 结束后删除测试导入的文档、停服务（不污染真库）。

阈值（用户确认的硬门；可用 CLI 覆盖）：
  idle p95 ≤150ms、load p95 ≤300ms、单次 max ≤800ms；首次加载 ≤2000ms。

用法：python3 scripts/r52_perf_gate.py [--port 8789] [--soft]
"""
from __future__ import annotations
import argparse, json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PY = sys.executable


def _env(**kw):
    e = dict(os.environ)
    e["PYTHONPATH"] = f"{ROOT}:{ROOT/'.pylibs'}"
    e.update({k: str(v) for k, v in kw.items()})
    return e


def _health(port: int, timeout: float = 90) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(1.5)
    return False


def _small_pdfs() -> list[Path]:
    """候选小 PDF（多返回几个：9p/清库竞态下首个可能已消失）。"""
    cands = []
    for p in (ROOT / "papers").glob("*/*/paper.pdf"):
        try:
            n = p.stat().st_size
        except OSError:
            continue
        if 150_000 < n < 3_000_000 and p.is_file():
            cands.append((n, p))
    return [p for _n, p in sorted(cands)]


def _small_pdf() -> Path | None:
    c = _small_pdfs()
    return c[0] if c else None


def _run_harness(port: int, out: str, timeout: int = 120) -> dict:
    r = subprocess.run([PY, str(ROOT / "scripts" / "r52_perf_browser.py"),
                        "--port", str(port), "--out", out, "--timeout", str(timeout)],
                       capture_output=True, text=True, env=_env())
    try:
        return json.loads((Path(out)).read_text(encoding="utf-8"))
    except Exception:
        return {"error": "harness output missing", "stdout": (r.stdout or "")[-300:],
                "stderr": (r.stderr or "")[-300:]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8789)
    ap.add_argument("--idle-p95", type=float, default=150.0)
    ap.add_argument("--load-p95", type=float, default=300.0)
    ap.add_argument("--max-spike", type=float, default=800.0)
    ap.add_argument("--api-p95", type=float, default=300.0, help="服务端 /papers 单次 P95 上限")
    ap.add_argument("--initial-ms", type=float, default=2000.0)
    ap.add_argument("--soft", action="store_true", help="只报告不判失败（基线测量用）")
    ap.add_argument("--out", default=".work/r52/perf-gate.json")
    a = ap.parse_args()
    from zjnote.qa import render as _render
    if not _render.chrome_ok():
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps({"skipped": "本机没有 Windows Chrome（需图形/Chrome 才能测 UI 延迟）"},
                                          ensure_ascii=False), encoding="utf-8")
        print(json.dumps({"skipped": "no chrome"}, ensure_ascii=False))
        return 0
    pdf = _small_pdf()
    result = {"idle": {}, "load": {}, "import_doc": "", "errors": []}
    srv = None
    doc_id = ""
    try:
        srv = subprocess.Popen(
            [PY, "-m", "zjnote", "serve", "--host", "127.0.0.1", "--port", str(a.port)],
            cwd=str(ROOT), env=_env(ZJNOTE_DIAG=1, ZJNOTE_STAY=1),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not _health(a.port):
            result["errors"].append("server not healthy")
            raise SystemExit(3)
        result["idle"] = _run_harness(a.port, ".work/r52/perf-gate-idle.json")
        if pdf is not None:
            tmpdir = Path(tempfile.mkdtemp(prefix="zjperfgate-"))
            tmp = tmpdir / "gate-sample.pdf"
            for cand in _small_pdfs():
                try:
                    shutil.copy2(cand, tmp)
                    pdf = cand
                    break
                except OSError:
                    continue
            code = (
                "import json,sys,pathlib;sys.path.insert(0,sys.argv[1]);"
                "from zjnote.config import load_settings;"
                "from zjnote.ingest import import_ as I;"
                "s=load_settings();"
                "r=I.import_pdf(s,pathlib.Path(sys.argv[2]),domain='unclassified',"
                "note='none',translate=False);"
                "print(json.dumps({'doc_id':r.get('doc_id'),'ok':r.get('ok')}))"
            )
            imp = subprocess.Popen([PY, "-c", code, str(ROOT), str(tmp)],
                                   cwd=str(ROOT), env=_env(),
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            time.sleep(3)                      # 让导入真正进入写阶段
            result["load"] = _run_harness(a.port, ".work/r52/perf-gate-load.json")
            try:
                out, _ = imp.communicate(timeout=300)
                doc_id = (json.loads((out or "").strip().splitlines()[-1]).get("doc_id") or "")
            except Exception as e:                                   # noqa: BLE001
                result["errors"].append(f"import: {type(e).__name__}: {e}")
            result["import_doc"] = doc_id
        checks = {
            "idle_p95": (result["idle"].get("p95"), a.idle_p95),
            "idle_initial": (result["idle"].get("initial_ms"), a.initial_ms),
            "idle_spike": (result["idle"].get("max"), a.max_spike),
            "load_p95": (result["load"].get("p95"), a.load_p95),
            "load_spike": (result["load"].get("max"), a.max_spike),
            "idle_api_p95": (result["idle"].get("api_p95"), a.api_p95),
            "load_api_p95": (result["load"].get("api_p95"), a.api_p95),
        }
        fails = []
        for k, (got, limit) in checks.items():
            if got is None:
                fails.append(f"{k}: 无数据")
            elif float(got) > float(limit):
                fails.append(f"{k}: {got} > {limit}")
        result["checks"] = {k: {"got": v[0], "limit": v[1]} for k, v in checks.items()}
        result["fails"] = fails
    finally:
        if doc_id:
            subprocess.run([PY, "-m", "zjnote", "ingest", "delete", doc_id, "--i-know", "--force"],
                           cwd=str(ROOT), env=_env(), capture_output=True)
        if srv is not None:
            srv.terminate()
            try:
                srv.wait(timeout=10)
            except Exception:
                srv.kill()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"idle": {k: result["idle"].get(k) for k in ("initial_ms", "p50", "p95", "max")},
                      "load": {k: result["load"].get(k) for k in ("initial_ms", "p50", "p95", "max")},
                      "fails": result.get("fails"), "errors": result.get("errors")},
                     ensure_ascii=False))
    if a.soft:
        return 0
    return 0 if not result.get("fails") and not result.get("errors") else 1


if __name__ == "__main__":
    raise SystemExit(main())
