"""像素级视觉量测（W3）：不信"元素宽度"，只看**墨迹**。

为什么需要：上一轮用 `article 元素宽度 == wrap 宽度` 判"综述铺满"，元素是满宽的，
但正文列被 `max-width:76ch` 卡在 828px —— 宽屏右侧 42%–68% 是空白，指标却全绿。

指标定义（口径固定，不许按结果调）：
  ink_right    正文区每行最右墨迹像素的中位数
  blank_cols   **正文列内部**连续 ≥120px 的纯背景竖条数量（阈值 0）
               —— 双栏正文的栏间距、正文与信息栏之间的缝属于结构留白，不计入
  ink_ratio    正文区墨迹像素占比（信息密度）

用法：
  from zjnote.qa.vis import measure_png, annotate
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from PIL import Image

BG_TOL = 12
BLANK_MIN = 120          # 连续空白列阈值（px）
LEFT_GUTTER = 300        # 左侧导航/切片栏宽度（不算正文区）


def _ink_pred(px, bg):
    def ink(x: int, y: int) -> bool:
        c = px[x, y]
        return (abs(c[0] - bg[0]) > BG_TOL or abs(c[1] - bg[1]) > BG_TOL
                or abs(c[2] - bg[2]) > BG_TOL)
    return ink


def _as_cols(v) -> int:
    """CSS 的 columnCount 可能是 "auto"/"2" 等字符串 → 归一化成整数。"""
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return 1
    return max(1, min(n, 4))


def column_spans(rects: dict | None, cols: int, gap: float, width: int) -> list[tuple[int, int]]:
    """把正文区切成"文字列"区间：双栏时按列宽与栏间距切，避免把栏缝当空白。"""
    art = (rects or {}).get("article") or {}
    x0 = int(art.get("x0") or LEFT_GUTTER)
    x1 = int(art.get("x1") or width - 1)
    n = max(1, int(cols or 1))
    if n == 1:
        return [(x0, x1)]
    total = x1 - x0
    col_w = max(1, int((total - gap * (n - 1)) / n))
    out = []
    for i in range(n):
        a = x0 + i * (col_w + int(gap))
        out.append((a, min(x1, a + col_w)))
    return out


def _panel_border_x(px, w: int, h: int, *, right_frac: float = 0.55) -> int | None:
    """从右侧往左找"信息栏左边框"：一整列接近全高的深色细线。

    为什么不依赖探针 rects：headless 的 `--dump-dom` 与 `--screenshot` 两次运行的布局
    可能不一致（左侧栏渲染时机不同），用探针 rects 去套截图会整片误判。像素自己认边界最稳。
    """
    lo = int(w * right_frac)
    need = int((h - 120) * 0.55)
    best = None
    for x in range(w - 2, lo, -1):
        run = 0
        best_run = 0
        for y in range(60, h - 20, 2):
            c = px[x, y]
            dark = (c[0] + c[1] + c[2]) / 3 < 235
            run = run + 2 if dark else 0
            best_run = max(best_run, run)
        if best_run >= need:
            best = x
            break
    return best


def measure_png(png: Path, *, rects: dict | None = None, cols: int = 1,
                gap: float = 0, left: int = LEFT_GUTTER) -> dict:
    im = Image.open(png).convert("RGB")
    w, h = im.size
    px = im.load()
    bg = px[4, 4]
    ink = _ink_pred(px, bg)

    # 正文区间：优先用**像素上认出来的**信息栏边框，其次探针 rects，最后整幅
    border = _panel_border_x(px, w, h)
    art = (rects or {}).get("article") or {}
    # v1.49：综述改为"居中纸页"，探针 article rect 才是正文区间；
    # 像素边框检测会把右栏边界误当正文右边界 → 优先用探针 rect。
    if art:
        ax0 = int(art.get("x0") or left)
        ax1 = int(art.get("x1") or w - 1)
        src = "probe"
    elif border:
        ax0 = left
        ax1 = border - 1
        src = "pixel"
    else:
        ax0 = left
        ax1 = w - 1
        src = "full"
    ax0 = max(ax0, left // 2)

    rights, lefts, ink_px, text_rows = [], [], 0, 0
    col_has_ink = [False] * w
    span = max(1, len(range(ax0, ax1 + 1, 2)))
    for y in range(60, h - 20, 3):
        row = [x for x in range(ax0, ax1 + 1, 2) if ink(x, y)]
        if len(row) >= 4:
            rights.append(row[-1])
            lefts.append(row[0])
            ink_px += len(row)
            text_rows += 1          # 只统计"有文字的行"
        for x in row:
            col_has_ink[x] = True
    # 墨迹率口径：**文字行内的横向密度**（ink / 文字行数 × 每行采样数）。
    # 早先用"整幅面积"当分母，行距/字号一变（1.92 行高、15.5px）就会假性偏低。
    total_px = max(1, text_rows * span)
    rights.sort()
    # 用 p90 而不是中位数：两栏正文时每行最右墨迹分属不同栏，中位数会被左栏行数带偏
    # （实测两栏铺满时中位数 898px、实际右栏到 1350px → 误报"右侧空白 637px"）
    ink_right = rights[min(len(rights) - 1, int(len(rights) * 0.9))] if rights else 0
    lefts.sort()
    ink_left = lefts[min(len(lefts) - 1, int(len(lefts) * 0.1))] if lefts else ax0

    # 只在"文字列内部"找空洞：栏缝/信息栏缝隙是结构留白，不算缺陷
    blank_cols: list[int] = []
    for (cx0, cx1) in column_spans(rects, cols, gap, w):
        cur = 0
        first = True
        for x in range(cx0, cx1 + 1):
            if not col_has_ink[x]:
                cur += 1
            else:
                if not first and cur >= BLANK_MIN:
                    blank_cols.append(cur)
                cur = 0
                first = False
        # 列尾的空白不算（那是列宽不足，由 ink_right/right_blank 反映）
    # 信息栏区域（article 右边界到视口右缘）的墨迹密度：用来区分"空白"与"内容栏"
    panel_ink = 0
    panel_px = 0
    if ax1 + 8 < w - 2:
        for y in range(60, h - 20, 4):
            row = [x for x in range(ax1 + 4, w - 2, 2) if ink(x, y)]
            panel_ink += len(row)
            panel_px += len(range(ax1 + 4, w - 2, 2))
    return {
        "panel_ink_ratio": round(panel_ink / max(1, panel_px), 4),
        "width": w, "height": h,
        "article_x0": ax0, "article_x1": ax1, "cols": cols, "bounds_from": src,
        "ink_right": ink_right, "ink_left": ink_left,
        "right_blank_px": max(0, ax1 - ink_right),
        "right_blank_pct": round(max(0, ax1 - ink_right) / max(1, ax1 - ax0) * 100, 1),
        "blank_cols": len(blank_cols), "blank_max": max(blank_cols or [0]),
        "ink_ratio": round(ink_px / max(1, total_px), 3),
    }


def column_ink(png: Path, rects: dict, *, top: int = 60, bottom: int = 20) -> dict:
    """三栏各自墨迹密度（W10 用）：证明"每一栏都有内容"，而不是"某一栏是空壳"。

    rects 形如 {"left": {"x0":0,"x1":320}, "main": {...}, "right": {...}}（视口像素）。
    """
    im = Image.open(png).convert("RGB")
    w, h = im.size
    px = im.load()
    bg = px[4, 4]
    ink = _ink_pred(px, bg)
    out = {}
    for name, r in (rects or {}).items():
        if not r:
            continue
        x0 = max(0, int(r.get("x0") or 0))
        x1 = min(w - 1, int(r.get("x1") or 0))
        if x1 - x0 < 8:
            out[name] = 0.0
            continue
        hit = tot = 0
        for y in range(top, h - bottom, 4):
            for x in range(x0 + 2, x1 - 1, 3):
                tot += 1
                if ink(x, y):
                    hit += 1
        out[name] = round(hit / max(1, tot), 4)
    return out


def annotate(png: Path, m: dict) -> Path:
    """标出正文区右边界（红线）与信息栏区间，便于视觉子代理一眼定位。"""
    im = Image.open(png).convert("RGB")
    px = im.load()
    w, h = im.size
    for y in range(0, h, 2):
        for x in range(max(0, m["ink_right"]), min(w, m["ink_right"] + 2)):
            px[x, y] = (220, 40, 40)
    out = png.with_name(png.stem + "-annot.png")
    im.save(out)
    return out


def measure_view(hash_url: str, *, tag: str, width: int, probe: dict | None = None) -> dict:
    """截图 + 量测：**一次 Chrome 运行同时出图与探针**。

    历史坑：截图与探针分两次 Chrome 跑，布局可能不同（`--screenshot` 单独用时视口与
    `--dump-dom` 不同），导致"图是 1120px 宽、探针说正文 2132px"这种自相矛盾；
    更糟的是重拍若写到同一路径可能没被覆盖（旧图被当成新证据）。
    """
    import hashlib
    import sys as _sys
    from pathlib import Path as _P

    _sys.path.insert(0, str(_P(__file__).resolve().parents[2]))
    from zjnote.qa import render as _render

    out = _P(".work/shots")
    out.mkdir(parents=True, exist_ok=True)
    png = out / f"{tag}-{width}.png"
    png.unlink(missing_ok=True)
    win_path = f"X:\\Library\\.work\\shots\\{tag}-{width}.png"
    url = hash_url + ("&" if "?" in hash_url else "?") + "probe=2"
    r = _render.probe(url, width=width, height=1200, shot_path=win_path) or {}
    if not png.exists() or png.stat().st_size < 40_000:
        return {"error": "截图失败（未生成或过小）", "png": str(png)}
    digest = hashlib.md5(png.read_bytes()).hexdigest()[:12]
    v7 = (r.get("v7") or {})
    m = measure_png(png, rects=v7.get("rects"), cols=_as_cols(v7.get("cols")),
                    gap=float(v7.get("colGap") or 0))
    m.update({"struct": (r.get("struct") or None), "lineFit": (r.get("lineFit") or None),
              "v7": (v7 or None),
              "png": str(png), "annot": str(annotate(png, m)), "md5": digest,
              "probe_viewport": (r.get("_viewport") or {}).get("w"),
              "probe_cols": v7.get("cols")})
    return m
