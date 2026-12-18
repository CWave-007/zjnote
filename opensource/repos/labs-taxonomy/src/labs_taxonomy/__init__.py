"""学科门类库（taxonomy / 可解释分类 / 文件重定位）（labs_taxonomy）。

规范化学科门类树 + 可解释打分分类（arxiv 类目 + 关键词，标题加权，置信度不足即 unclassified） + 按门类把文件搬进目录（原子搬移 + 回滚记录）。门类是数据（yaml），可自行扩展。

由 opensource/build_repos.py 从主仓生成，请勿手改；改主仓或 repos.yml 后重跑。
"""
__version__ = "1.54.0"
