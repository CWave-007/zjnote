# labs-bibverify — 元数据核验（DOI/arXiv/Crossref 交叉核验 + 标题与作者清洗）

入库前的"元数据可信度"层：标题相似度与碎裂判定、作者姓名对齐与匹配强度、 DOI 语法与 arXiv 号归一、以及 arXiv/Crossref 记录的直接解析（纯函数，离线可测）。 联网核验（Crossref/arXiv API）自带缓存与退避重试，缺网时降级为"仅语法校验"。

- 版本：`1.54.0`（与主仓 zjnote 同源）
- 包名：`labs_bibverify`（4 个模块 / 约 1921 行）
- 依赖：labs-core
- 许可：MIT（见 `LICENSE` / `NOTICE`）

## 安装

```bash
# ① 从源码（本仓 + 同级依赖仓）
pip install -e ../labs-core   # 依赖仓（或 pip install labs-core）
pip install -e .
# ② 已发布到索引时
pip install labs-bibverify
```


## 快速开始

```python
from labs_bibverify import bibverify as BV, arxivmeta, titlefix

print(BV.doi_syntax_ok("10.1145/1234567.7654321"))     # True
print(BV.title_sim("Paged Attention for LLM Serving",
                   "PagedAttention: Efficient Memory Management"))  # 0~1
print(BV.authors_match(["Wei Zhang", "Ana Silva"], ["Wei Zhang", "A. Silva"]))
print(arxivmeta.parse_arxiv_api(xml_text)["title"])
print(titlefix.looks_garbled("E S O L L M"), titlefix.sane_meta_title("Microsoft Word - x.doc"))
```

## 公开接口

- `labs_bibverify.bibverify: norm_title / title_sim / person_key / authors_match / doi_syntax_ok / doi_from_text / is_arxiv_doi`
- `labs_bibverify.bibverify: verify_document（联网核验；断网时降级为语法校验）`
- `labs_bibverify.titlefix: looks_garbled / sane_meta_title / extract_title / best_title`
- `labs_bibverify.authors: extract_authors（三级来源标注 pdf-meta → xmp → pdf-text）`
- `labs_bibverify.arxivmeta: parse_arxiv_api / parse_arxiv_abs_html（纯解析）`

## 自检（不联网、不动你的知识库）

```bash
python -m labs_bibverify --selftest      # 内置冒烟自检
python -m pytest tests -q       # 契约测试（用合成 PDF fixture，绝不读你的 papers/）
```

## 来源与维护

本仓是主仓 **zjnote**（本地科研知识库）的**派生快照**：`opensource/build_repos.py` 从
`zjnote/` 的同名模块复制，并把仓内导入改写为绝对 `labs_*` 形式（相对导入 → 绝对导入）。
生成记录见 `.generated.json`（schema 2：源 commit + `source_dirty`、逐文件 `dst_sha256`（产物哈希）
+ 可选 `src_sha256`、来源类别 `kind`、依赖映射、改动点）。
主仓是唯一真源：bug 修在主仓，重跑生成器再发布。
