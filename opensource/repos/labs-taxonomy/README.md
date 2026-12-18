# labs-taxonomy

> 学科门类库：一棵可扩展的规范门类树 + 可解释的规则分类 + 按门类原子搬移文献。
> 版本 `1.54.0` · 包名 `labs_taxonomy` · 2 个模块（约 1,221 行）· 依赖 `labs-core` · 许可 MIT
> 子仓：<https://github.com/CWave-007/zjnote-labs-taxonomy> ｜ 主仓：<https://github.com/CWave-007/zjnote>

## 1. 定位与在 zjnote 中的位置

本仓回答三个问题：**一篇文献属于哪个学科方向**（`taxonomy.classify`）、**门类体系长什么样**
（`taxonomy.load/topics/path_of`）、**改分类后如何把文件安全搬到新目录**（`relocate.move_paper`）。
全部门类数据是一份随包发布的 YAML（`src/labs_taxonomy/data/taxonomy.yaml`），不是写死在代码里的 if-else。

- **依赖**：`labs-core`（`Settings`、`files`、`store`、原子写）。不 import 主仓 `zjnote`。
- **被依赖**：`labs-survey`（`tax--` 学科切片、全量分类）、`labs-ingest`（导入落目录与分类）、
  `labs-recommend`（按方向取关键词/别名与查询式），见 `opensource/repos.yml` 的 `deps`。
- **主仓同源模块**：`zjnote/ingest/taxonomy.py`、`zjnote/ingest/relocate.py` 与
  `zjnote/data/taxonomy.yaml`；本仓是构建器生成的派生快照。
- **独立安装后能做**：离线加载门类树并做可解释分类；查询某方向的标准映射；
  在任意 `ZJNOTE_HOME` 指向的 zjnote 库根内按新门类搬移文献（目录 + `meta.json` + 索引表）。
  `classify` 不联网、不调模型；`move_paper` 只动本库文件与 SQLite。

## 2. 开源参考与依据

### 2.1 标准出处：记录在数据里，而不是口号

`taxonomy.yaml`（`version: 3`）顶层 `standards` 列出 6 项出处，每项含版次/发布方/URL/角色/备注：

| 角色 | 标准/目录 | 在映射中的用途 |
|---|---|---|
| primary | GB/T 13745-2009《学科分类与代码》 | 门类/一级的 3 位/5 位代码近似映射 |
| primary | 教育部《研究生教育学科专业目录（2022 年）》 | 门类/一级的 4 位学科代码近似映射 |
| primary | arXiv Category Taxonomy | 节点 `arxiv_cats` 与类目加分 |
| primary | ACM CCS 2012 | CS/EE 相关 field 的 CCS 节点路径 |
| reference | UNESCO ISCED-F 2013 | 仅文档对照，不参与分类 |
| reference | OECD Frascati Manual 2015（FORD） | 仅门类级 `oecd_ford` 参考 |

**关键声明（可核查）**：`mapping_policy.disclaimer` 与 `standard_codes()["disclaimer"]` 都写明
「近似映射、非官方认定（approximate mapping, not an official attribution）；本分类为 zjnote
自建规则体系，标准映射仅用于检索、统计与互操作参考」。本仓不是按上述标准做的官方认定，
映射强度用 `strong/medium/weak/cross/mixed/none` 标注，弱映射必须写 `mapping.note`。

### 2.2 门类树：三层结构、稳定 slug、可扩展

- 层级为 **discipline（门类）→ field（一级）→ topic（方向）**，共 **16 门类 / 77 一级 / 177 方向**
  （其中 `unclassified` 是哨兵节点）；`path_of(slug)` 返回 `discipline/field/topic` 三级路径。
- 节点字段 `slug` 是稳定 ID（写入 DB、切片 key、目录名）；`name` 为中文名；`aliases` 作为同义词
  随节点保存（供检索/展示/外部对照，不参与打分）；`keywords` 与 `arxiv_cats` 才是 `classify` 的输入。
- 旧 `documents.domain` 通过 `legacy_domains` 映射到 topic（如 `optical-interconnect → optics.cpo`）；
  未知值返回 `unclassified`，不猜测。
- 设计与扩容依据写在 YAML 注释里：v1.18.0 按自库 1,405 篇语料的术语分布扩方向，目标方向级覆盖率
  ≥85%、误吸 ≤25 篇；v2.0.0 以可执行自检 `scripts/taxonomy_audit.py --strict` 为前置门槛
  （门类 ≥14、一级 ≥75、方向 ≥110 等），一次性覆盖主流理工科；既有 slug 不删不改。
- v1.53.8 只补「标准映射 / 出处 / 方法学 / 评估」，**不改**分类公式、权重、阈值与既有 slug。

### 2.3 分类方法：自建专家词表 + 加权规则打分，不是训练模型

方法学在 `docs/user/classification.md` 有完整记录，代码与之一致：

- 输入：`title`、`abstract`、可选 `tldr`、可选 `cats`；归一化为小写并去空白（兼容 PDF 粘连标题）。
- 词权重：`spec = 1 + 0.6×(词数-1)`，`rare` 按关键词挂在多少个方向上取 1.0 / 0.45 / 0.2；
  泛词降权到 0.2；每层只取权重最高的 top-cap 命中求和。
- 得分：方向关键词（标题 2.0 / 摘要 1.0 / tldr 0.5）+ 一级关键词（0.8 / 0.4）+ 门类关键词（0.3 / 0.15）
  + arXiv 类目命中 **+0.35**。
- 置信度：`conf = round(top1 / (top1 + top2 + 0.3), 3)`，阈值 `low_confidence_threshold = 0.55`；
  阈值不足时按「并列方向（差 ≤15%）→ multi」「有方向分量 → pending_topic」「无明显线索 → unclassified」
  分流，**不硬分**。文档与界面统一称「规则匹配度（非概率，未校准）」。
- 设计理由：需要可解释（候选分数 + 命中理由）、可手改（`source='manual'` 不被覆盖）、可随数据扩展；
  不需要训练语料与 IDF，也不声明概率校准。

### 2.4 评测口径：外部标签不足时降级为覆盖率，不宣称准确率

`docs/user/classification-evaluation.md` 记录了 v1.53.8 的外部标签评估（只读快照 1,524 行）：

- 库内**没有** arXiv 主类目列，仅能从 `title/meta_json` 零星提取到 14 行，其中有效标签 12 行；
  低于 `--min-labels 30`，脚本判定 `degraded_to_coverage=true`，accuracy/macro-F1 不作结论。
- 降级主结果：topic 覆盖 92.6%、field/discipline 覆盖 99.6%、classified+multi 92.6%、
  pending_topic 7.0%、unclassified 0.4%；27 条 smoke 样例供人工复核（非 gold）。
- 人工 gold set 仍是计划（≥300 篇、双标等），文档明确「未伪称已完成」，因此本仓不对外宣称准确率。

### 2.5 依据边界与现状

- `classify` 不依赖任何外部 ML/NLP 库或在线服务；仅 `PyYAML` 为**可选**加速（缺失时走内置解析器）。
- `cats` 加分存在，但**当前主导入/重分类路径不传 arXiv 类目**：`classify_all` 传 `cats=[]`，
  导入与 Zotero 路径也不传；`tldr` 在 `classify_all` 中由 `note.md` 的 TL;DR 提供。
- 库内 `documents` 无 arXiv 主类目列，是 2.4 评估降级的根因。

## 3. 机制与正确性保障

- **数据随包、缺件显式失败**：构建器把 `TAXO_PATH` 指到 `labs_taxonomy/data/taxonomy.yaml`；
  找不到时抛 `TaxonomyDataMissing`（附候选位置与修复提示），不会返回空树静默降级；
  可用 `ZJNOTE_TAXONOMY` 指定自定义门类文件。测试 `test_taxonomy_data_ships_inside_package`
  断言路径确实落在已安装包目录内且与 cwd 无关。
- **分类不变量**：哨兵 `unclassified` 零关键词、零类目，避免自己参与打分；
  空标题/空文本必须落 `unclassified`；弱命中低于阈值必须弃权且给出候选与含阈值的原因；
  `lru_cache` 只加速、不改变结论（清缓存后逐字段一致）。
- **回归黄金值**（`tests/test_contract.py`，当前 **12 个用例**全部通过）：
  16 门类 / 177 方向、`optics.cpo` 置信度 0.867 与候选分 15.05、`ml.serving` 0.677、
  `index structure → 置信度 0.42 < 0.55`、无 PyYAML 与有 PyYAML 结果逐字一致等。
- **搬移事务性**：`move_paper` 走「目录 → meta → 侧车 → 索引」并带补偿回滚：
  索引用 `BEGIN IMMEDIATE` + 最多 20 次锁重试；失败时把目录、`meta.json`、侧车目录与索引一起撤回，
  撤回不完整会如实返回 `rolled_back: false`；目标已存在、源目录缺失、同门类 no-op 都有显式返回值。
  只有 `documents` 确实声明了 PDF 才校验 PDF 存在，避免「仅元数据+笔记」的文献被误回滚。
- **共享校验/审计工具**：`scripts/taxonomy_audit.py --strict`（结构 + 标准码 + slug 不变）、
  `scripts/taxonomy_eval.py`（只读 DB 的外部标签/覆盖率评估）、`scripts/standards_catalog.py`（冻结码表）；
  主仓有 `tests/test_v1538_taxonomy_standards.py`（17 例）等回归。
- **失败不留半套**：`relocate` 在索引失败后会把目录改回，调用方据此中止后续写 `doc_tax`，
  文献保持可打开；侧车 JSON 内的 `doc_id` 也同步改写，避免门禁与反查不一致。

## 4. 快速开始

### 安装（本地源码模式，依赖仓先装）

```bash
pip install -e ../labs-core
pip install -e .
# 需要 YAML 快速解析时可加：pip install -e ".[pyyaml]"
# 若包已发布到你的索引：pip install labs-taxonomy
```

### 自检

```bash
python -m labs_taxonomy --selftest     # 输出门类数/默认方向并断言；不联网、不写库
python -m pytest tests -q              # 契约测试，全部使用 tmp_path 与合成 PDF
```

### 最小用法

```python
from labs_taxonomy import taxonomy as tx

tree = tx.load()
print(len(tree["disciplines"]), "个门类", len(tx.topics()), "个方向")

r = tx.classify(title="Co-packaged optics for 1.6T optical interconnects",
                cats=["physics.optics"])
print(r["topic"], r["confidence"], r["status"], r["reason"])
# optics.cpo 0.867 classified 关键词/类目加权打分

print(tx.path_of("optics.cpo")["path"])            # electronics/photonics/optics.cpo
print(tx.standard_codes("optics.cpo")["disclaimer"])  # 近似映射、非官方认定
```

在 zjnote 库根内改分类并搬文件：

```python
import os
os.environ["ZJNOTE_HOME"] = "/path/to/your/library"
from labs_core.config import load_settings
from labs_taxonomy import relocate

s = load_settings()
print(relocate.move_paper(s, "ml.serving/demo-paper", "optics.cpo"))
# {'ok': True, 'doc_id': 'optics.cpo/demo-paper', 'moved': True, ...}
```

## 5. 依赖与兼容

- Python `>=3.11`；运行时依赖 `labs-core==1.54.0`；可选 `pyyaml`（`PyYAML>=6`）。
- 与主仓同号策略：包版本 `1.54.0`，依赖用 `==1.54.0` 精确钉住；`.generated.json` 记录
  源 commit 与逐文件哈希。
- 不依赖网络、不依赖模型密钥；无操作系统特定代码。

## 6. 边界与非目标

- 不是统计/深度学习分类器，不提供概率校准或置信区间；「匹配度」不是准确率。
- 不是官方标准分类：所有标准映射均为近似映射，不构成 GB/T、教育部目录、arXiv 或 ACM CCS 的认定。
- 不负责导入、PDF 解析、索引与检索；搬移只处理「已有文献改门类」，不做批量目录迁移。
- 不负责语义级/跨语言理解；`cats`、`tldr` 加分存在，但主路径未接 arXiv 类目，效果以实际调用为准。
- `computing` 在 v1.53.8 标为 `mixed`（待拆树）；标准体系对机械/土木/环境工程等存在覆盖盲区，
  这些都记录在 `docs/user/classification.md`。
- 当前无人工 gold set，不宣称分类准确率；smoke 样例不是评测集。

## 7. 许可与引用

- 本仓许可 **MIT**（`LICENSE`、`NOTICE`）；原创代码版权 `2026 zjnote contributors`。
- PyMuPDF（AGPL）不在本仓依赖内；按主仓 `NOTICE` / `SOURCE-OFFER.md` 的口径，
  含 `labs-reading` 的模块组合或离线包按 **AGPL-3.0-or-later** 履行义务。
- 主仓：<https://github.com/CWave-007/zjnote> ｜ 子仓：<https://github.com/CWave-007/zjnote-labs-taxonomy>

## 8. 来源与维护

本仓是主仓 zjnote 的派生快照：`opensource/build_repos.py` 从 `zjnote/` 复制同名模块，并把仓内导入
改写为绝对 `labs_*`；唯一补丁是把 `TAXO_PATH` 指向包内 `data/`。生成记录见 `.generated.json`。
主仓是唯一真源：bug 修在主仓，重跑生成器后再发布；门类数据可直接改本仓 YAML 做本地实验，
但提交回主仓时请同步 `zjnote/data/taxonomy.yaml`。
