"""元数据核验（DOI/arXiv/Crossref 交叉核验 + 标题与作者清洗）（labs_bibverify）。

入库前的"元数据可信度"层：标题相似度与碎裂判定、作者姓名对齐与匹配强度、 DOI 语法与 arXiv 号归一、以及 arXiv/Crossref 记录的直接解析（纯函数，离线可测）。 联网核验（Crossref/arXiv API）自带缓存与退避重试，缺网时降级为"仅语法校验"。

由 opensource/build_repos.py 从主仓生成，请勿手改；改主仓或 repos.yml 后重跑。
"""
__version__ = "1.54.0"
