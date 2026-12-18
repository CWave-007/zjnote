#!/usr/bin/env python3
"""生成每仓一页的独立核算报告 `opensource/audit/<repo>.md`。

数据来源（全部是**实测产物**，不手写）：
  · `opensource/repos/labs-<name>/.generated.json`：源 commit、文件清单与 sha256、补丁、允许的上行引用；
  · `opensource/audit/verify-last.json`：独立 venv 里的安装/导入/自检/pytest 结果与耗时；
  · 仓内 `src/**/*.py` 行数（规模）。

人工结论写在 `CONCLUDED` 里（下面这张表），其余全部自动生成 —— 这样"结论"与"证据"分得清。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
OS = ROOT / "opensource"
REPOS = OS / "repos"
AUDIT = OS / "audit"

# 人工结论（每条都对应契约测试里能判定的行为；不要在生成物里改）
CONCLUDED: dict[str, dict[str, str]] = {
    "core": {
        "verdict": "可独立开源：存储/配置/引用三层都能在空库根上自证",
        "why": "契约测试覆盖 迁移幂等、设置项读写、真源原子写、note 小节与标注往返、三种引用样式的黄金串、memo 失效、设置落盘；全部与主仓 v1.44.28 输出逐字一致。",
        "limit": "独立安装后库根默认 = 当前工作目录（必须设 `ZJNOTE_HOME`，否则 `secrets.json` 也跟着 cwd）。`core/meminfo.py`（跨仓缓存登记表）不随本仓发布。",
    },
    "llm": {
        "verdict": "可独立开源：用本机假的 OpenAI 兼容端点就能验证路由/缓存/预算/熔断/降级",
        "why": "契约测试起 127.0.0.1 假服务端，验证 正文与 usage 解析、二次请求命中缓存且不打上游、改参数即换缓存键、`use_cache=False` 双向绕过、预算闸门在缓存之后、500 重试 3 次、超时触发熔断并可恢复、prompt 渲染黄金值。",
        "limit": "熔断命中不写 `llm_calls`（F-02）；亚秒 timeout 被升成 300s（F-06）；`PROMPT_VERSION` 会被 `isupper()` 当成模板取到（F-03）；`_BREAKER` 是进程级全局（F-18）。",
    },
    "taxonomy": {
        "verdict": "可独立开源：门类数据随包、分类可解释、搬移有回滚尝试（回滚不完整）",
        "why": "契约测试验证 taxonomy.yaml 落在包目录内（与 cwd 无关）、16 门类/177 方向全带关键词、明显命中给 top1+置信度、空泛输入必须 unclassified、弱命中仍弃权、两次调用（清缓存后）结果一致、`move_paper` 真搬移后目录/meta/索引三处一致。",
        "limit": "`PyYAML` 是硬依赖（缺 yaml 的兜底解析会崩，F-01）；搬移失败的回滚只回目录不回索引（F-04）；无 PDF 的库跨方向改分类必失败（F-07）；关键词裸子串匹配有误判（F-08）。",
    },
    "reading": {
        "verdict": "可独立开源：吃已抽好的页行数据即可产出块语义/译文/像素路，无需主仓",
        "why": "契约测试用主仓实测固化的 `DEMO_PAGE`（12 行单栏）验证 7 个块的角色序列与首块文本、block_id 稳定、渲染 PNG 与页尺寸、`ink_boxes` 像素路、题注/代码样判定黄金值、段落切分空转、翻译契约（路由/词表注入/prompt 版本键/预算错误/空文本短路）。",
        "limit": "取词→聚行判栏在 labs-rag（本仓输入是 `page_layout` 行）；页面自愈重排需 labs-rag（未装则 lv 回落、跳过）；`batch.py`（批处理驱动）不随仓发布；OCR 需 `ocr` extra。",
    },
    "rag": {
        "verdict": "可独立开源：判栏/索引/检索/引用自检/历史全离线可证",
        "why": "契约测试验证双栏判定（gutter 0.47、28 行、栏号 {0,1}）、阅读序（左栏整栏在前）、单栏不误判、合成库建索引 3 块、检索命中第 1 页并带标题/分数、无命中返回空、引用落地 strong/weak 与重叠率 0.667、内置 resource 闸门可用、问答历史往返。",
        "limit": "`answer` 需要 LLM；`rag/cli.py` 不随仓发布；内置副本 `_compat/resource.py` 与主仓 `qa/resource.py` 逐字节相同（sha256 在 .generated.json）。",
    },
    "survey": {
        "verdict": "可独立开源：切片/合并/对比/大纲/骨架编译在无模型时也有确定输出",
        "why": "契约测试验证切片入选集合与 fingerprint/spec_hash 确定性、合并去重与编号首次出现序、版本对比三态、大纲快照落在库根内、大纲校验三条中文问题、分类黄金 topic/置信度、`use_llm=False` 的骨架文稿（引言/参考文献/白名单）、legacy 基线 sha256 与归档 TSV。",
        "limit": "`compare/merge/batch` 存在隐藏建 LLM 的路径（F-09）；`compile.py` 的 locked 重试缺 `import time`（F-10）；同秒两次保存会覆盖快照（F-11）。",
    },
    "ingest": {
        "verdict": "可独立开源：元数据核验的离线层（XML/meta 标签/CSL-JSON/BibTeX）与笔记双写全部可证",
        "why": "契约测试验证 arXiv Atom 与 abs 页解析黄金值、坏输入返回空 dict、CSL-JSON/BibTeX 归一（DOI 小写、bibkey 入 zotero_key）、标题碎裂判定与元数据标题过滤、入库诊断的 hard/soft/warnings 六段结构、笔记建/改/删/列表与 annotations.md 落盘。",
        "limit": "Crossref/arXiv 实抓需要网络（未测）；`zip_in.run` 依赖 v0.1 冻结脚本；`classify` 迁移依赖 PDF（F-07）；`meta.json` 有非原子写路径（F-12）。",
    },
    "bibverify": {
        "verdict": "可独立开源（第四十七轮 D1 解耦后新增）：元数据可信度层自成一体",
        "why": "契约测试验证 arXiv Atom/abs 页解析黄金值、坏输入返回空、标题碎裂判定与元数据标题过滤、DOI 语法/提取/arXiv-DOI 判定、norm_title 与 title_sim 黄金值、作者匹配与 person_key 归一；并**用 AST 断言**本仓不再 import 任何 zjnote/labs_ingest 模块（这就是它能拆出来的原因）。",
        "limit": "Crossref/arXiv 实抓需要网络（契约测试只覆盖离线解析层）；`authors` 的 PDF 词级兜底依赖 labs-reading（未装则退回 pdfplumber 文本层）；`authors_llm` 模块从不存在（已删死分支）。",
    },
    "recommend": {
        "verdict": "可独立开源：画像/经典检索词/配额/去重键/分数分解全部可复算",
        "why": "契约测试验证画像聚合（tags 频次前 12、domain 篇数前 3）、stated 隔离、关键词分隔符拆解、经典检索词来自 taxonomy（不是猜 slug）、方向检索式黄金值、配额与引用门槛、三档去重键、`log10(1+cites)×rel×type` 可复算、`run_daily` 排序与条目键集、已在库/已推过两道闸门、补充位去重、缓存与断网锚点兜底、关闭即 disabled、历史持久化。",
        "limit": "`fetch`/`classics` 联网路径需网络；去重窗口实际读进程全局 settings（F-20）；`classics` 有 `items` 未定义死代码与写死的 `evidence.source`（F-21）；arXiv 走明文 http（F-22）。",
    },
}


def human(n: int) -> str:
    return f"{n}"


def main() -> int:
    verify = {}
    vf = AUDIT / "verify-last.json"
    if vf.exists():
        for r in json.loads(vf.read_text(encoding="utf-8"))["results"]:
            verify[r["repo"]] = r
    AUDIT.mkdir(exist_ok=True)
    for d in sorted(REPOS.glob("labs-*")):
        gen = json.loads((d / ".generated.json").read_text(encoding="utf-8"))
        name = gen["repo"].removeprefix("labs-")
        v = verify.get(name, {})
        src = d / "src" / gen["package"]
        py = [p for p in src.rglob("*.py") if "__pycache__" not in p.parts]
        loc = sum(len(p.read_text(encoding="utf-8", errors="replace").splitlines()) for p in py)
        data = [p for p in src.rglob("*") if p.is_file() and p.suffix not in (".py", ".pyc")]
        tests = 0
        tf = d / "tests" / "test_contract.py"
        if tf.exists():
            tests = sum(1 for ln in tf.read_text(encoding="utf-8").splitlines()
                        if ln.startswith("def test_") or ln.strip().startswith("def test_"))
        c = CONCLUDED.get(name, {})
        ok = bool(v.get("ok"))
        st = v.get("steps", {})
        pytest_info = st.get("pytest", {}) if isinstance(st.get("pytest"), dict) else {}
        lines = [
            f"# labs-{name} 独立核算",
            "",
            f"**结论：{c.get('verdict', '（待补）')}**　—— 独立部署验收：{'✓ 通过' if ok else '✗ 未通过'}"
            f"（耗时 {v.get('sec', '?')} s）",
            "",
            f"- 包名：`{gen['package']}`　版本：`{gen['version']}`　源 commit：`{gen['source_commit'][:12]}`",
            f"- 规模：{len(py)} 个模块 / {loc} 行；随包数据/资源 {len(data)} 个文件",
            f"- 依赖：{', '.join('labs-' + x for x in gen['deps']) if gen['deps'] else '无（仅标准库）'}"
            f"　实际引用：{', '.join(gen['actual_deps']) or '—'}",
            f"- 契约测试：{tests} 个测试函数（`opensource/contracts/{name}.test.py`；"
            f"带 parametrize 的函数会展开成更多用例，实际通过数见下方 pytest 明细）",
            "",
            "## 凭什么这么说（证据）",
            "",
            c.get("why", ""),
            "",
            "## 独立环境验收明细（干净 venv，离线安装）",
            "",
            f"| 步骤 | 结果 |",
            f"|---|---|",
            f"| `pip install --no-index --no-deps --no-build-isolation .` | {st.get('install', '—')} |",
            f"| `import {gen['package']}`（且 `zjnote` 不可见） | {st.get('import', '—')} |",
            f"| `python -m {gen['package']} --selftest` | {st.get('selftest', '—')} |",
            f"| `pytest tests -q` | {'exit=' + str(pytest_info.get('code')) + '，' + str(pytest_info.get('sec')) + ' s' if pytest_info else '—'} |",
            "",
            "## 独立使用的边界（已实测的退化与缺陷）",
            "",
            c.get("limit", ""),
            "",
            "## 生成记录",
            "",
            f"- 源文件：{len(gen['files'])} 项（逐文件 sha256 见 `.generated.json`；`build_repos.py --check` 会挡住手改）",
            f"- 补丁：{len(gen.get('patches') or [])} 处"
            + ("　→　" + "；".join(f"`{p['file']}`：{p['why']}" for p in gen.get("patches") or []) if gen.get("patches") else ""),
            f"- 允许的上行引用（可选增强）：{len(gen.get('allow_upward') or [])} 处"
            + ("　→　" + "；".join(f"`{a['from']}`→`{a['to']}`（{a['why']}）" for a in gen.get("allow_upward") or []) if gen.get("allow_upward") else ""),
            "",
            "> 本页由 `opensource/audit/make_pages.py` 生成（人工结论来自脚本里的 `CONCLUDED` 表），"
            "数字全部取自 `.generated.json` 与 `verify-last.json`。",
        ]
        (AUDIT / f"{name}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"✓ audit/{name}.md（{tests} 项契约测试，{'通过' if ok else '未通过'}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
