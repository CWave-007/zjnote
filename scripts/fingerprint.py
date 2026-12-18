#!/usr/bin/env python3
"""行为指纹：对固定样本页重算"块/统计/译文"，输出 sha256 清单（用于证明重构零漂移）。

入仓版说明
----------
本文件的**核心算法**自 `.work/os_deploy/fingerprint.py`（第四十七轮 G3 参考实现）
逐行搬入，未改一行算法；验证方式：

    diff -u -w .work/os_deploy/fingerprint.py scripts/fingerprint.py

差异只有三处、且全部在算法之外：
  1. 下方 `argparse` 包装（`--out` / `--check` / `--baseline` / `--sample`）；
  2. 样本数 `120` 提为入参 `sample_n`（默认仍是 120，`--sample` 只用于冒烟）；
  3. 输出路径从 `sys.argv[1]` 改为 `--out`，落盘动作从核心函数移到 `main()`。

只读：不写库、不写侧车（ZJNOTE_BLOCKS_CACHE_WRITE=0）。
样本：固定种子抽 120 页（覆盖双栏/单栏、有图卡/无图卡），外加 8 个定点页 → 127 页。

用法
----
    python3 scripts/fingerprint.py --out /tmp/fp.json      # 采集（127 页，~8 min）
    python3 scripts/fingerprint.py --check                 # 与基线比对（不一致 exit 1）
    python3 scripts/fingerprint.py --check --baseline <fp.json>
    python3 scripts/fingerprint.py --sample 10 --out /tmp/fp-smoke.json   # 冒烟

退出码：``0`` = 一致 / ``1`` = 指纹漂移 / ``2`` = 脚本自身异常或基线缺失。
"""
from __future__ import annotations

import argparse
import os, sys, json, hashlib, random, time

DEFAULT_SAMPLE = 120
DEFAULT_OUT = ".work/os_deploy/fp.json"
DEFAULT_BASELINE = ".work/os_deploy/fp_r47_final.json"


def compute(sample_n: int = DEFAULT_SAMPLE) -> dict:
    """核心算法（与参考实现逐行一致）：返回 {"pages", "digest", "items"}，不落盘。"""
    os.environ["ZJNOTE_BLOCKS_CACHE"] = "0"
    os.environ["ZJNOTE_BLOCKS_CACHE_WRITE"] = "0"
    sys.path.insert(0, "<repo>")
    from zjnote.config import load_settings
    from zjnote.core import store
    from zjnote.reading import layout as L

    s = load_settings()
    c = store.connect(s)
    # 两段式：先只取键（cols_json 很大，9p 上全表读会被 I/O 拖死），样本与旧版一致
    rows = [(r[0], r[1]) for r in c.execute("select doc_id, page from page_layout order by rowid").fetchall()]
    print(f"[fp] page_layout 键 {len(rows)} 行", flush=True)
    rnd = random.Random(20261202)
    picked = rnd.sample(rows, sample_n)
    picked += [(r[0], r[1]) for r in rows
               if (r[0], r[1]) in {
                   ("ml.efficiency/fea-based-mathematical-modeling-and-simulation-for-ipmsm-dri-d725c5", 4),
                   ("net.collective/2609.01668", 4),
                   ("ic.general/intelligent-computing-the-latest-advances-challenges-and-fut-3570e5", 1),
                   ("ml.serving/serving-large-language-models-on-huawei-cloudmatrix384", 17),
                   ("unclassified/low-power-edge-detection-based-on-ferroelectric-field-effect-ca3f0a", 2),
                   ("ml.attention/2401.02669", 9),
                   ("ml.serving/2609.24270", 15),
                   ("networks/2605.20982", 6)}]
    out = {}
    for r in picked:
        if len(out) % 16 == 0:
            print(f"[fp] {len(out)}/{len(picked)} …", flush=True)
        did, pg = r[0], int(r[1])
        try:
            pb = L.page_blocks(s, did, pg)
        except Exception as e:
            out[f"{did}|{pg}"] = f"ERR:{type(e).__name__}"
            continue
        blocks = pb.get("blocks") or []
        payload = []
        for b in blocks:
            rect = b.get("rect") or {}
            payload.append([str(b.get("block_id")), str(b.get("role")),
                            round(float(rect.get("x0") or 0), 4), round(float(rect.get("y0") or 0), 4),
                            round(float(rect.get("x1") or 0), 4), round(float(rect.get("y1") or 0), 4),
                            bool(b.get("cont_cross")), str(b.get("text") or "")])
        cols = pb.get("columns") or {}
        payload.append(["__cols__", str(cols.get("kind")), round(float(cols.get("gutter") or 0), 4)])
        out[f"{did}|{pg}"] = hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()[:20]
    res = {"pages": len(out), "digest": hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:32],
           "items": out}
    return res


def compare(baseline: dict, current: dict) -> dict:
    """纯函数：比对两份指纹结果（digest / pages / 逐页 items），返回差异摘要。

    `ok=True` 当且仅当 digest 与 pages 都相等（digest 是 items 的 sha256，
    因此 digest 相等即逐页相等；逐页差异仍逐条列出，便于定位漂移页）。
    """
    base_d, cur_d = baseline.get("digest"), current.get("digest")
    base_p, cur_p = baseline.get("pages"), current.get("pages")
    bi = baseline.get("items") or {}
    ci = current.get("items") or {}
    changed = [k for k in sorted(set(bi) | set(ci)) if bi.get(k) != ci.get(k)]
    differences: list[dict] = []
    if base_d != cur_d:
        differences.append({"field": "digest", "baseline": base_d, "current": cur_d})
    if base_p != cur_p:
        differences.append({"field": "pages", "baseline": base_p, "current": cur_p})
    return {
        "ok": not differences,
        "baseline_digest": base_d,
        "current_digest": cur_d,
        "baseline_pages": base_p,
        "current_pages": cur_p,
        "changed_pages": len(changed),
        "changed_keys": changed[:20],
        "differences": differences,
    }


def write_json(res: dict, path: str) -> None:
    """字节格式与参考实现一致：indent=1 / sort_keys=True / ensure_ascii=False。"""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    open(path, "w", encoding="utf-8").write(json.dumps(res, ensure_ascii=False, indent=1, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="行为指纹（127 页 G3 参考实现入仓版）",
        epilog="退出码：0=一致 / 1=指纹漂移 / 2=脚本自身异常或基线缺失")
    ap.add_argument("--out", default="", help=f"采集结果落盘路径（默认 {DEFAULT_OUT}；--check 时默认 /tmp/fp-check.json，绝不覆盖基线）")
    ap.add_argument("--check", action="store_true", help="与基线比对，不一致 exit 1")
    ap.add_argument("--baseline", default=DEFAULT_BASELINE, help=f"--check 对比的基线（默认 {DEFAULT_BASELINE}）")
    ap.add_argument("--sample", type=int, default=DEFAULT_SAMPLE,
                    help=f"随机采样页数（默认 {DEFAULT_SAMPLE}，与基线口径一致；仅冒烟可改小，改小后 --check 必然 pages 不一致）")
    args = ap.parse_args(argv)
    if args.sample < 1:
        ap.error("--sample 必须 ≥ 1")

    # --check：先确认基线可读（fail fast，别白跑 8 分钟采集），再采集
    baseline: dict = {}
    if args.check:
        if not os.path.exists(args.baseline):
            print(f"[fp] 基线缺失：{args.baseline}", file=sys.stderr)
            return 2
        try:
            baseline = json.loads(open(args.baseline, encoding="utf-8").read())
        except (OSError, ValueError) as exc:
            print(f"[fp] 基线不可读：{args.baseline}（{type(exc).__name__}: {exc}）", file=sys.stderr)
            return 2

    try:
        res = compute(args.sample)
    except Exception as exc:  # noqa: BLE001 - 采集失败要给出可读原因而不是 traceback
        print(f"[fp] 采集失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    # P1-11b/E-07：指纹 JSON 必须能反查"哪一版、哪个 commit、什么时候"采的基线，
    # 否则它只是一串哈希。元数据**不进 digest**（digest 仍只由 items 决定，算法不变）。
    try:
        import subprocess
        from zjnote import __version__ as _ver
        _commit = subprocess.run(["git", "-C", os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=15).stdout.strip() or ""
    except Exception:                                          # noqa: BLE001
        _ver, _commit = "", ""
    res["version"] = _ver
    res["source_commit"] = _commit
    res["taken_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    res["kind"] = "r48-behavior-fingerprint"
    out = args.out or ("/tmp/fp-check.json" if args.check else DEFAULT_OUT)
    write_json(res, out)
    print(f"指纹：{res['pages']} 页 | digest={res['digest']} → {out}")

    if not args.check:
        return 0

    cmp = compare(baseline, res)
    print(f"[fp] check digest={cmp['current_digest']} baseline={cmp['baseline_digest']} "
          f"pages={cmp['current_pages']}/{cmp['baseline_pages']} ok={int(cmp['ok'])}")
    if cmp["ok"]:
        print(f"✓ 指纹一致（{cmp['current_pages']} 页逐页相同）")
        return 0
    print(f"✗ 指纹漂移：{cmp['changed_pages']} 页不同"
          f"（基线 {cmp['baseline_pages']} 页 / 现在 {cmp['current_pages']} 页）")
    for d in cmp["differences"]:
        print(f"   - {d['field']}：基线 {d['baseline']} / 现在 {d['current']}")
    for k in cmp["changed_keys"][:5]:
        print(f"   - 页 {k}：基线 {str((baseline.get('items') or {}).get(k))[:24]}"
              f" / 现在 {str((res.get('items') or {}).get(k))[:24]}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
