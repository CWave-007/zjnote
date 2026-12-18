#!/usr/bin/env python3
"""长截图切片（v1.16.0，R14）：视觉专员读 1600×5200 的长图会被压到读不清字，
按 1600×1400 切成带 120px 重叠的 tile，逐块读。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


def tiles(src: Path, out_dir: Path, *, tile_h: int = 1400, overlap: int = 120) -> list[dict]:
    im = Image.open(src)
    W, H = im.size
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    y = 0
    i = 0
    while y < H:
        box = (0, y, W, min(H, y + tile_h))
        t = im.crop(box)
        dst = out_dir / f"{src.stem}-t{i}.png"
        t.save(dst)
        rows.append({"tile": i, "file": str(dst.relative_to(ROOT)), "y0": y, "y1": box[3],
                     "size": t.size, "bytes": dst.stat().st_size})
        i += 1
        if box[3] >= H:
            break
        y = max(0, box[3] - overlap)
    return rows


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("用法: tiles_v1160.py <png> <out_dir>")
        return 2
    src = Path(argv[1])
    if not src.is_absolute():
        src = ROOT / src
    out = Path(argv[2])
    if not out.is_absolute():
        out = ROOT / out
    print(json.dumps(tiles(src, out), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
