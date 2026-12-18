#!/usr/bin/env python3
"""学科树结构与标准映射自检（第四十五轮 P2 地基 + v1.53.8 标准对齐）。

用户裁决 2026-11-25：学科树要**一次覆盖主流理工科**，不做事后查漏补缺。
要做到这一点，先把"什么算合格"写成可执行的自检，再按它扩树。

结构判据（v1.53.8 保留，任一条不满足即失败）：
  1. 门类（discipline）≥ 14
  2. 一级方向（field）≥ 75
  3. 方向节点（topic）≥ 110
  4. 每个门类级 keywords ≥ 8；每个一级级 keywords ≥ 10
  5. 每个一级**至少 1 个 topic**（否则粗分类没有落点）
  6. slug 全局唯一（门类/一级/方向各自唯一，且 topic slug 不重复）
  7. `legacy_domains` 里的每个目标都真实存在
  8. `default_topic` 存在于 topic 列表里

标准映射判据（v1.53.8 新增；只校验"映射是否完整/合法/有出处"，不评分类正确性）：
  9. 顶层 `standards` 含 4 个必选标准（GB/T 13745-2009、教育部 2022、arXiv、ACM CCS 2012），
     必填字段（name/issuer/version/url）齐全；`mapping_policy.disclaimer` 含"近似映射/非官方认定"。
 10. 门类：除 `general`（系统保留）外全部有 GB/T 主码 + 教育部主码 + arXiv 主类目；
     强度 `mixed/cross` 允许多主码，其余恰 1 主码；`weak/cross/mixed` 必须有 `mapping.note`。
 11. 一级：除 `general/pending` 外全部有 GB/T 二级主码 + 教育部一级主码 + arXiv 主类目；
     `strong/medium/weak/cross/mixed` 必须有 `mapping.note`（weak/cross/mixed 强制）；
 12. ACM CCS：CS/EE 相关 12 个门类下的 60 个 field 必须有节点路径且路径在冻结目录内；
     其余 17 个 field（materials/physics/chemistry/general）必须为空（CCS 不适用）。
 13. 代码合法性：GB/T 3/5 位且在冻结目录（5 位前缀须为合法一级）；教育部 4 位且在目录；
     arXiv 在官方类目集合；ACM 路径在官方 SKOS 抽取的冻结路径集合；名称与代码一致。
 14. `slug` 集合不变：16 门类 / 77 一级 / 177 方向与基线完全一致（v1.53.8 不改树、不删 slug）。
 15. `unclassified`、`general/pending` 的 standard_codes 必须为空（不伪造标准码）；
     topic 不单独写 standard_codes，必须继承所属 field（helper `taxonomy.standard_codes` 校验）。

用法：
    python3 scripts/taxonomy_audit.py            # 打印现状 + 逐条判定
    python3 scripts/taxonomy_audit.py --strict   # 不达标即非零退出（门禁用）
    python3 scripts/taxonomy_audit.py --json out.json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".pylibs"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from zjnote.ingest import taxonomy as tax          # noqa: E402

try:
    from standards_catalog import (                # noqa: E402
        ACM_CCS_PATHS, ACM_CCS_TOP, ARXIV, BASELINE, GBT_L1, GBT_L2, MOE2022, SOURCES,
    )
except Exception as exc:                            # pragma: no cover - 目录缺失时明确报错
    raise SystemExit(f"标准映射目录 scripts/standards_catalog.py 不可用：{exc}")

MIN_DISC, MIN_FIELD, MIN_TOPIC = 14, 75, 110
MIN_DISC_KW, MIN_FIELD_KW = 8, 10
REQUIRED_STANDARDS = ("gbt13745-2009", "moe2022", "arxiv", "acm-ccs-2012")
ACM_DISCIPLINES = {
    "electronics", "electrical", "microelectronics", "computer_science", "computing",
    "info_comm", "control", "energy", "civil_env", "biomedical", "math", "interdisciplinary",
}
EXEMPT_DISC = {"general"}
EXEMPT_FIELDS = {"general/pending"}
EXEMPT_TOPICS = {"unclassified"}
STRENGTHS = {"strong", "medium", "weak", "cross", "mixed", "none"}


def _code_fails(where: str, sc: dict, *, require_gbt: bool, require_moe: bool,
                require_arxiv: bool, require_acm: bool, acm_catalog: set | None = None) -> list[str]:
    """校验一个节点 standard_codes 的代码合法性（不判断映射好坏）。"""
    f: list[str] = []
    gbt = sc.get("gbt13745") or []
    moe = sc.get("moe2022") or []
    arx = sc.get("arxiv") or {}
    acm = sc.get("acm_ccs2012") or []
    if require_gbt and not gbt:
        f.append(f"{where} 缺 GB/T 13745-2009 代码")
    if require_moe and not moe:
        f.append(f"{where} 缺教育部 2022 代码")
    aprim = arx.get("primary") or []
    asec = arx.get("secondary") or []
    if require_arxiv and not aprim:
        f.append(f"{where} 缺 arXiv 主类目")
    if require_acm and not acm:
        f.append(f"{where} 缺 ACM CCS 节点路径")
    for c in gbt:
        code, name, role = str(c.get("code") or ""), str(c.get("name") or ""), c.get("role")
        if role not in ("primary", "secondary"):
            f.append(f"{where} GB/T {code} role 非法：{role!r}")
        if len(code) == 3:
            if code not in GBT_L1:
                f.append(f"{where} GB/T 一级代码不存在：{code}")
            elif GBT_L1[code] != name:
                f.append(f"{where} GB/T 一级代码名称不符：{code} {name!r} != {GBT_L1[code]!r}")
        elif len(code) == 5:
            if code not in GBT_L2:
                f.append(f"{where} GB/T 二级代码不存在：{code}")
            elif GBT_L2[code] != name:
                f.append(f"{where} GB/T 二级代码名称不符：{code} {name!r} != {GBT_L2[code]!r}")
            if code[:3] not in GBT_L1:
                f.append(f"{where} GB/T 二级代码前缀无一级：{code}")
        else:
            f.append(f"{where} GB/T 代码位数非法：{code}")
    for c in moe:
        code, name, role = str(c.get("code") or ""), str(c.get("name") or ""), c.get("role")
        if role not in ("primary", "secondary"):
            f.append(f"{where} 教育部 {code} role 非法：{role!r}")
        if len(code) != 4 or code not in MOE2022:
            f.append(f"{where} 教育部代码不存在/位数非法：{code}")
        elif MOE2022[code] != name:
            f.append(f"{where} 教育部代码名称不符：{code} {name!r} != {MOE2022[code]!r}")
    for c in list(aprim) + list(asec):
        if c not in ARXIV:
            f.append(f"{where} arXiv 类目不存在：{c}")
    if acm_catalog is not None:
        for p in acm:
            if p not in acm_catalog:
                f.append(f"{where} ACM CCS 节点不在冻结目录：{p}")
    return f


def _node_fails(where: str, node: dict, kind: str, disc_slug: str) -> list[str]:
    """校验 mapping 元数据 + 主码唯一性 + 必填说明。"""
    f: list[str] = []
    m = node.get("mapping") or {}
    sc = node.get("standard_codes") or {}
    st = str(m.get("strength") or "")
    if st not in STRENGTHS:
        f.append(f"{where} mapping.strength 非法：{st!r}")
    if m.get("source") not in ("mapped", "self-built"):
        f.append(f"{where} mapping.source 非法：{m.get('source')!r}")
    if m.get("mapping_kind") not in ("approximate", "none"):
        f.append(f"{where} mapping.mapping_kind 非法：{m.get('mapping_kind')!r}")
    if st == "none":
        if m.get("source") != "self-built" or m.get("mapping_kind") != "none":
            f.append(f"{where} strength=none 时 source/mapping_kind 应为 self-built/none")
        for key in ("gbt13745", "moe2022", "acm_ccs2012"):
            if sc.get(key):
                f.append(f"{where} strength=none 但 {key} 非空")
        arx = sc.get("arxiv") or {}
        if arx.get("primary") or arx.get("secondary"):
            f.append(f"{where} strength=none 但 arxiv 非空")
        return f
    if m.get("source") != "mapped" or m.get("mapping_kind") != "approximate":
        f.append(f"{where} 已映射节点应为 source=mapped / mapping_kind=approximate")
    if st in ("weak", "cross", "mixed") and not str(m.get("note") or "").strip():
        f.append(f"{where} strength={st} 必须写 mapping.note")
    for key in ("gbt13745", "moe2022"):
        prim = [c for c in (sc.get(key) or []) if c.get("role") == "primary"]
        if not prim:
            f.append(f"{where} {key} 缺 primary")
        if st not in ("mixed", "cross") and len(prim) != 1:
            f.append(f"{where} {key} 主码应恰为 1 个（strength={st} 时实际 {len(prim)}）")
    return f


def audit_standards() -> dict:
    """标准映射自检（v1.53.8）：只读；返回 fails 与覆盖率指标。"""
    d = tax.load()
    discs = d.get("disciplines") or []
    fails: list[str] = []
    stds = {str(s.get("id")): s for s in tax.standards()}
    pol = tax.mapping_policy()
    # 9) 标准声明 + 声明文案
    for sid in REQUIRED_STANDARDS:
        s = stds.get(sid)
        if not s:
            fails.append(f"顶层 standards 缺必选标准 {sid}")
            continue
        for key in ("name", "issuer", "version", "url"):
            if not str(s.get(key) or "").strip():
                fails.append(f"标准 {sid} 缺字段 {key}")
    for sid in ("unesco-isced-f-2013", "oecd-frascati-2015"):
        if sid not in stds:
            fails.append(f"顶层 standards 缺参考标准 {sid}")
    disc_text = str(pol.get("disclaimer") or "")
    if "近似映射" not in disc_text or "非官方" not in disc_text:
        fails.append("mapping_policy.disclaimer 必须含「近似映射」与「非官方认定」")
    if pol.get("source") != "self-built" or pol.get("mapping_kind") != "approximate":
        fails.append("mapping_policy 应为 source=self-built / mapping_kind=approximate")
    if pol.get("topic_inherit") != "field":
        fails.append("mapping_policy.topic_inherit 应为 field")

    disc_mapped = 0
    field_total = field_mapped = acm_covered = acm_na = 0
    topic_total = topic_inherited = topic_exempt = 0
    strength_counts: Counter = Counter()

    for dc in discs:
        slug = str(dc.get("slug"))
        where = f"门类 {slug}"
        strength_counts[str((dc.get("mapping") or {}).get("strength"))] += 1
        is_exempt = slug in EXEMPT_DISC
        if is_exempt:
            if (dc.get("mapping") or {}).get("strength") != "none":
                fails.append(f"{where} 为豁免门类，mapping.strength 应为 none")
        else:
            disc_mapped += 1
        fails += _node_fails(where, dc, "discipline", slug)
        sc = dc.get("standard_codes") or {}
        fails += _code_fails(where, sc, require_gbt=not is_exempt, require_moe=not is_exempt,
                             require_arxiv=not is_exempt, require_acm=False,
                             acm_catalog=set(ACM_CCS_TOP))
        # 门类级 ACM：必须为顶层节点（或空）；CS/EE 门类非空
        acm = sc.get("acm_ccs2012") or []
        for p in acm:
            if p not in ACM_CCS_TOP:
                fails.append(f"{where} 门类级 ACM 应为顶层节点名：{p!r}")
        if slug in ACM_DISCIPLINES and not acm:
            fails.append(f"{where} 属 CS/EE 门类，门类级 acm_ccs2012 不应为空")
        if slug not in ACM_DISCIPLINES and acm:
            fails.append(f"{where} 非 CS/EE 门类，acm_ccs2012 应为空")
        ford = (dc.get("mapping") or {}).get("oecd_ford")
        if ford is not None:
            if not isinstance(ford, list) or any(x not in (1, 2, 3, 4, 5, 6) for x in ford):
                fails.append(f"{where} oecd_ford 应为 1..6 的列表：{ford!r}")
        for f in dc.get("fields") or []:
            field_total += 1
            key = f"{slug}/{f.get('slug')}"
            fwhere = f"一级 {key}"
            fst = str((f.get("mapping") or {}).get("strength"))
            strength_counts[fst] += 1
            f_exempt = key in EXEMPT_FIELDS
            if f_exempt:
                if fst != "none":
                    fails.append(f"{fwhere} 为豁免 field，mapping.strength 应为 none")
            else:
                field_mapped += 1
            fails += _node_fails(fwhere, f, "field", slug)
            fsc = f.get("standard_codes") or {}
            macm = bool(fsc.get("acm_ccs2012"))
            if slug in ACM_DISCIPLINES:
                acm_covered += 1 if macm else 0
                if not macm:
                    fails.append(f"{fwhere} 属 CS/EE 门类但缺 ACM CCS 节点路径")
            else:
                acm_na += 1
                if macm:
                    fails.append(f"{fwhere} 非 CS/EE 领域但给了 ACM CCS 路径（应留空）")
            fails += _code_fails(fwhere, fsc, require_gbt=not f_exempt, require_moe=not f_exempt,
                                 require_arxiv=not f_exempt,
                                 require_acm=(slug in ACM_DISCIPLINES and not f_exempt),
                                 acm_catalog=set(ACM_CCS_PATHS))
            for t in f.get("topics") or []:
                topic_total += 1
                tslug = str(t.get("slug"))
                twhere = f"方向 {tslug}"
                t_exempt = tslug in EXEMPT_TOPICS or f_exempt
                if t_exempt:
                    topic_exempt += 1
                else:
                    topic_inherited += 1
                if "standard_codes" in t or "mapping" in t:
                    fails.append(f"{twhere} 不应自带 standard_codes/mapping（应继承 field）")
                for c in t.get("arxiv_cats") or []:
                    if c not in ARXIV:
                        fails.append(f"{twhere} arXiv 类目不存在：{c}")
                if t_exempt:
                    z = tax.standard_codes(tslug)
                    if z is None:
                        fails.append(f"{twhere} helper 解析失败")
                    else:
                        zc = z.get("standard_codes") or {}
                        if any(zc.get(k) for k in ("gbt13745", "moe2022", "acm_ccs2012")) \
                                or (zc.get("arxiv") or {}).get("primary"):
                            fails.append(f"{twhere} 豁免 topic 不应有标准码")
                else:
                    z = tax.standard_codes(tslug)
                    if not z or z.get("level") != "topic":
                        fails.append(f"{twhere} helper 未解析为 topic")
                        continue
                    if z.get("inherited_from") != key:
                        fails.append(f"{twhere} 继承来源错：{z.get('inherited_from')} != {key}")
                    if z.get("standard_codes") != fsc:
                        fails.append(f"{twhere} 继承的 standard_codes 与 field 不一致")
                    if not (t.get("arxiv_cats") or []):
                        fails.append(f"{twhere} 缺 arXiv 子类")
    # 14) slug 集合不变
    cur_disc = [str(x.get("slug")) for x in discs]
    cur_fields = [f"{x.get('slug')}/{f.get('slug')}" for x in discs for f in x.get("fields") or []]
    cur_topics = [str(t.get("slug")) for x in discs for f in x.get("fields") or []
                  for t in f.get("topics") or []]
    slug_ok = True
    for label, cur, base in (("门类", cur_disc, BASELINE["disciplines"]),
                             ("一级", cur_fields, BASELINE["fields"]),
                             ("方向", cur_topics, BASELINE["topics"])):
        if set(cur) != set(base):
            slug_ok = False
            miss = sorted(set(base) - set(cur))[:5]
            extra = sorted(set(cur) - set(base))[:5]
            fails.append(f"{label} slug 集合变化：缺 {miss}；多 {extra}")
        if len(cur) != len(set(cur)):
            slug_ok = False
            fails.append(f"{label} slug 有重复")
    return {
        "fails": fails,
        "slug_set_unchanged": slug_ok,
        "disciplines": {"total": len(discs), "mapped": disc_mapped,
                        "exempt": len(discs) - disc_mapped},
        "fields": {"total": field_total, "mapped": field_mapped,
                   "exempt": field_total - field_mapped,
                   "acm_covered": acm_covered, "acm_na": acm_na},
        "topics": {"total": topic_total, "inherited": topic_inherited, "exempt": topic_exempt},
        "strengths": dict(strength_counts),
        "standards": list(stds.keys()),
        "catalog": {"gbt_l1": len(GBT_L1), "gbt_l2": len(GBT_L2), "moe": len(MOE2022),
                    "arxiv": len(ARXIV), "acm_top": len(ACM_CCS_TOP), "acm_paths": len(ACM_CCS_PATHS),
                    "sources": SOURCES},
    }


def audit() -> dict:
    d = tax.load()
    discs = d.get("disciplines") or []
    fields, topics = [], []
    for dc in discs:
        for f in dc.get("fields") or []:
            fields.append((dc, f))
            for t in f.get("topics") or []:
                topics.append((dc, f, t))
    fails: list[str] = []
    if len(discs) < MIN_DISC:
        fails.append(f"门类 {len(discs)} < {MIN_DISC}")
    if len(fields) < MIN_FIELD:
        fails.append(f"一级方向 {len(fields)} < {MIN_FIELD}")
    if len(topics) < MIN_TOPIC:
        fails.append(f"方向节点 {len(topics)} < {MIN_TOPIC}")
    for dc in discs:
        if len(dc.get("keywords") or []) < MIN_DISC_KW:
            fails.append(f"门类 {dc.get('slug')} keywords {len(dc.get('keywords') or [])} < {MIN_DISC_KW}")
        for f in dc.get("fields") or []:
            if len(f.get("keywords") or []) < MIN_FIELD_KW:
                fails.append(f"一级 {dc.get('slug')}/{f.get('slug')} keywords "
                             f"{len(f.get('keywords') or [])} < {MIN_FIELD_KW}")
            if not (f.get("topics") or []):
                fails.append(f"一级 {dc.get('slug')}/{f.get('slug')} 没有任何 topic（粗分类无落点）")
    dslugs = [str(x.get("slug")) for x in discs]
    fslugs = [f"{dc.get('slug')}/{f.get('slug')}" for dc, f in fields]
    tslugs = [str(t.get("slug")) for _, _, t in topics]
    for name, arr in (("门类", dslugs), ("一级", fslugs), ("方向", tslugs)):
        dup = sorted({x for x in arr if arr.count(x) > 1})
        if dup:
            fails.append(f"{name} slug 重复：{dup[:5]}")
    known = set(tslugs) | {str(f.get('slug')) for _, f in fields}
    for src, dst in (d.get("legacy_domains") or {}).items():
        if str(dst) not in known:
            fails.append(f"legacy_domains {src} → {dst} 目标不存在")
    if str(d.get("default_topic")) not in set(tslugs):
        fails.append(f"default_topic={d.get('default_topic')} 不在 topic 列表里")
    st = audit_standards()
    fails += st["fails"]
    return {"disciplines": len(discs), "fields": len(fields), "topics": len(topics),
            "fails": fails,
            "empty_field_disc": [dc.get("slug") for dc in discs
                                 if not any((f.get("topics") or []) for f in dc.get("fields") or [])],
            "standards": st}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true", help="不达标即非零退出")
    ap.add_argument("--json", metavar="PATH", help="把自检结果写成 JSON")
    a = ap.parse_args(argv)
    r = audit()
    st = r["standards"]
    print(f"门类 {r['disciplines']} / 一级 {r['fields']} / 方向 {r['topics']}"
          f"（目标 ≥{MIN_DISC}/{MIN_FIELD}/{MIN_TOPIC}）")
    print(f"标准映射：门类 {st['disciplines']['mapped']}/{st['disciplines']['total']}"
          f"（豁免 {st['disciplines']['exempt']}）；一级 {st['fields']['mapped']}/{st['fields']['total']}"
          f"（豁免 {st['fields']['exempt']}）；方向继承 {st['topics']['inherited']}/{st['topics']['total']}"
          f"（豁免 {st['topics']['exempt']}）；ACM {st['fields']['acm_covered']} 覆盖 / {st['fields']['acm_na']} 不适用")
    print(f"标准出处：{', '.join(st['standards'])}；slug 集合不变：{st['slug_set_unchanged']}")
    print(f"强度分布：{st['strengths']}")
    if r["empty_field_disc"]:
        print(f"整门类没有可用方向的：{r['empty_field_disc']}")
    if a.json:
        Path(a.json).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    if not r["fails"]:
        print("✅ 结构自检 + 标准映射自检全部通过")
        return 0
    print(f"❌ {len(r['fails'])} 项不达标：")
    for f in r["fails"][:30]:
        print("   -", f)
    if len(r["fails"]) > 30:
        print(f"   …（共 {len(r['fails'])} 项）")
    return 1 if a.strict else 0


if __name__ == "__main__":
    raise SystemExit(main())
