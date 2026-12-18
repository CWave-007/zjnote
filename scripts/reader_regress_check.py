#!/usr/bin/env python3
"""11 处点名页的几何回归基线（v1.28.0）。用法：python3 /tmp/regress_check.py"""
import sys
sys.path[:0] = ["<repo>/.pylibs", "<repo>"]
from zjnote.config import load_settings
from zjnote.core import store
from zjnote.reading import layout as L
# 第六十七/六十八轮（均双判 PASS 后更新）：
#   · DDR5 p3 Fig.1：左边界 0.189→0.081（并入左侧两个小框；视觉 PASS）
#   · SCORAS p10：顶边 0.104→0.078（并入图例行；视觉 PASS）
#   · SCORAS p11 Fig.3：顶边 0.412→0.383（并入图例标题行；视觉 PASS）
#   · PipeDRAM p12：左边界 0.043→0.051（底纹过滤后真值随之移动；左侧无文字被切）
BASE = {
 # 第六十一轮：Fig.2 底边 0.4115→0.4096（把"切半行"的正文整行排除，用户口径 0 行正文最优）
 ("math.optimization/2609.30914",6):[(0.072,0.172,0.498,0.410),(0.506,0.064,0.924,0.275)],
 ("ml.efficiency/2609.30998",3):[(0.076,0.458,0.493,0.582),(0.512,0.090,0.923,0.235)],
 ("ml.efficiency/2609.30998",6):[(0.070,0.583,0.494,0.737)],
 ("ml.efficiency/2609.30998",4):[(0.511,0.067,0.920,0.235)],
 ("ml.efficiency/2609.30998",8):[(0.066,0.051,0.927,0.278)],
 ("ml.efficiency/2609.30998",5):[(0.535,0.136,0.978,0.287)],
 # 第六十一轮（双判 PASS 后更新）：p12 由两项新规则修正 ——
 #   ① `clamp_cards_to_own_column`：单栏图不许跨栏（右缘 0.584→0.498，去掉右栏正文残条）；
 #   ② `enforce_card_edges_off_rows` 的"成段正文排除"（顶边 0.461→0.543，去掉 4 行正文）。
 #   视觉复核："顶部正文 0 行、无右侧裁断残条、两子图与图内文字全完整" ⇒ PASS。
 ("ml.efficiency/2609.30998",12):[(0.051,0.543,0.498,0.740)],
 ("ml.compression/2609.36763",4):[(0.091,0.057,0.684,0.263)],
 ("ml.compression/2609.36763",10):[(0.103,0.078,0.481,0.242)],
 # 第六十一轮（双判 PASS 后更新）：Fig.3 底边 0.613→0.610（不再含自己题注的字形上缘）；
 # Fig.4 顶边 0.633→0.636（不再咬进 Fig.3 的题注）、底边 0.818→0.829（把 x 轴刻度行
 # 0.8152–0.8229 与轴标题 n_req 0.8210–0.8289 整行收进卡内）。两张卡视觉专员均判 PASS。
 ("ml.compression/2609.36763",11):[(0.088,0.383,0.903,0.610),(0.088,0.636,0.903,0.829)],
 ("ml.hardware/2609.36111",3):[(0.081,0.049,0.485,0.240),(0.512,0.037,0.931,0.250)],
}
TOL = float(sys.argv[1]) if len(sys.argv) > 1 else 0.004
s = load_settings(); bad = 0
for (doc, pg), want in BASE.items():
    pb = L.page_blocks(s, doc, pg) or {}
    got = sorted(tuple(round(float(f[c]), 3) for c in ("x0","y0","x1","y1"))
                 for b in pb.get("blocks") or [] for f in [b.get("fig") or {}] if f.get("idx") is not None)
    wp = sorted(tuple(round(x,3) for x in r) for r in want)
    ok = len(got)==len(wp) and all(abs(a-b)<=TOL for g,w in zip(got,wp) for a,b in zip(g,w))
    if not ok: bad += 1
    print(("OK  " if ok else "DIFF"), doc.split("/")[-1], "p", pg, "" if ok else f"期望{wp} 实际{got}")
print(f"\n不一致 {bad}/{len(BASE)}")
