#!/usr/bin/env python3
"""v1.51.0 全库 A/B 性能基准（只读为主；import 用 tmp 库）。

用法：
  PYTHONPATH=<repo>:<repo>/.pylibs python3 scripts/v151_ab_bench.py --label current --out /tmp/ab-current.json
两个仓库分别跑（baseline worktree / current），比较 p50/p95/median。

任务维度：
  enrich      导入元数据补全（PDF 首页/年份证据链）—— dry_run，不写库
  layout      版面块读取（write=False）—— 只算不落盘
  render      页面渲染 PNG（page_image，不落盘）
  retrieve    全库检索（真实 SQLite，只读）
  batch_plan  批量翻译计划估算（3 篇代表论文，只读）
  import      单篇 PDF 导入到 tmp 库（需依赖/离线，可能较慢；默认跳过，--with-import）
不覆盖：真实 LLM 调用（无 Key，按 not_measured 记录，不在本基准里假装通过）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path('<repo>')
SAMPLE_IDS = [
    'ml.attention/1706.03762', 'ml.agent/2309.16609', 'machine_learning/2412.19437',
    'ml.serving/2311.18677', 'ml.training/2301.10343', 'ml.moe/2103.13262',
    'ml.efficiency/2302.13971', 'ml.hardware/2409.03384', 'ml.compression/2306.00978',
    'net.reliability/2410.21680',
]
QUERIES = [
    'mixture of experts routing', 'paged attention kv cache', 'all-to-all collective',
    'transformer attention', 'quantization inference', 'speculative decoding',
    'data center network', 'large language model training', 'silicon photonics',
    'model serving batching', 'retrieval augmented generation', 'graph neural network',
]


def _ms(t0: float) -> float:
    return (time.perf_counter() - t0) * 1000


def _meta_paths():
    out = []
    for did in SAMPLE_IDS:
        d, pid = did.split('/', 1)
        p = ROOT / 'papers' / d / pid
        if (p / 'paper.pdf').is_file() and (p / 'meta.json').is_file():
            out.append((did, p))
    return out


def task_enrich(s) -> list[float]:
    import json
    from zjnote.ingest.enrich import enrich
    out = []
    for did, p in _meta_paths():
        meta = json.loads((p / 'meta.json').read_text(encoding='utf-8'))
        t = time.perf_counter()
        enrich(s, did, dict(meta), use_crossref=False, use_published=True, dry_run=True)
        out.append(_ms(t))
    return out


def task_layout(s) -> list[float]:
    from zjnote.reading import layout
    out = []
    for did, _ in _meta_paths():
        t = time.perf_counter()
        layout.page_blocks(s, did, 1, write=False)
        out.append(_ms(t))
    return out


def task_render(s) -> list[float]:
    from zjnote.reading.render import page_image
    out = []
    for did, _ in _meta_paths()[:3]:
        t = time.perf_counter()
        page_image(s, did, 1, dpi=100)
        out.append(_ms(t))
    return out


def task_retrieve(s) -> list[float]:
    from zjnote.rag import retrieve
    out = []
    for q in QUERIES:
        t = time.perf_counter()
        retrieve.search(s, q, limit=12)
        out.append(_ms(t))
    return out


def task_batch_plan(s) -> list[float]:
    from zjnote.reading import batch
    ids = [d for d, _ in _meta_paths()[:3]]
    t = time.perf_counter()
    batch.plan(s, ids, mode='body')
    return [_ms(t)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--label', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--repeat', type=int, default=3)
    ap.add_argument('--with-import', action='store_true')
    ap.add_argument('--warmup', type=int, default=1)
    a = ap.parse_args(argv)
    os.chdir(ROOT)
    # 不要插 ROOT：baseline worktree 由 PYTHONPATH 决定，数据路径仍用 ROOT。
    from zjnote.config import load_settings
    s = load_settings(ROOT)   # 强制同一真库根；代码版本由 PYTHONPATH 决定
    tasks = {'enrich': task_enrich, 'layout': task_layout, 'render': task_render,
             'retrieve': task_retrieve, 'batch_plan': task_batch_plan}
    result = {'label': a.label, 'version': __import__('zjnote').__version__,
              'library': str(s.library_root), 'repeat': a.repeat, 'tasks': {}}
    for name, fn in tasks.items():
        samples = []
        # 先跑预热（不记账）：9p/NTFS 冷缓存会把 baseline 抹黑成“回归”，必须两边都热态比较。
        for _ in range(max(0, a.warmup)):
            try:
                fn(s)
            except Exception:
                pass
        for _ in range(a.repeat):
            try:
                samples.extend(fn(s))
            except Exception as e:  # noqa: BLE001
                result['tasks'][name] = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
                break
        else:
            vals = sorted(round(x, 1) for x in samples)
            result['tasks'][name] = {
                'ok': True, 'n': len(vals), 'p50': round(statistics.median(vals), 1),
                'p95': vals[min(len(vals) - 1, int(len(vals) * 0.95))],
                'mean': round(statistics.fmean(vals), 1), 'samples': vals,
            }
    if a.with_import:
        # 只测 1 篇，tmp 库，避免污染真库；两版同一路径/同一 PDF。
        tmp = Path(tempfile.mkdtemp(prefix='v151-ab-'))
        try:
            import shutil as _sh
            lib = tmp / 'Library'
            (lib / 'data').mkdir(parents=True)
            (lib / 'papers').mkdir()
            _sh.copy2(ROOT / 'zjnote.json', lib / 'zjnote.json')
            from zjnote.config import load_settings as _ls
            from zjnote.core import store as _store
            s2 = _ls(lib, ignore_env=True)
            # 本地 A/B：关闭 Crossref/arXiv 联网核验，避免网络抖动污染导入耗时
            s2.raw.setdefault("ingest", {})["verify"] = False
            s2.raw.setdefault("ingest", {})["crossref"] = False
            _c = _store.connect(s2); _store.migrate(s2, _c); _c.close()
            from zjnote.ingest.import_ import import_pdf
            did, p = _meta_paths()[0]
            t = time.perf_counter()
            import_pdf(s2, p / 'paper.pdf', domain='ab.test', note='none',
                       translate=False, propose=False)
            result['tasks']['import'] = {'ok': True, 'n': 1, 'p50': round(_ms(t), 1),
                                          'p95': round(_ms(t), 1)}
        except Exception as e:  # noqa: BLE001
            result['tasks']['import'] = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
        finally:
            _sh.rmtree(tmp, ignore_errors=True)
    Path(a.out).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
