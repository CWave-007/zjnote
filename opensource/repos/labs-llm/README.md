# labs-llm — 模型接入层（provider / 路由 / 长缓存 / 预算）

多源 OpenAI 兼容接入：provider 注册、按任务路由、长期响应缓存、 逐次计费与预算闸门、prompt 模板。只用标准库（urllib），不绑定 SDK。

- 版本：`1.54.0`（与主仓 zjnote 同源）
- 包名：`labs_llm`（6 个模块 / 约 2221 行）
- 依赖：labs-core
- 许可：MIT（见 `LICENSE` / `NOTICE`）

## 安装

```bash
# ① 从源码（本仓 + 同级依赖仓）
pip install -e ../labs-core   # 依赖仓（或 pip install labs-core）
pip install -e .
# ② 已发布到索引时
pip install labs-llm
```


## 快速开始

```python
import os
os.environ["ZJNOTE_HOME"] = "/path/to/your/library"
from labs_core.config import load_settings
from labs_llm.client import LLM

s = load_settings()
llm = LLM(s)
# 走配置里 route("ask") 指向的 provider/模型；密钥按 api_key_ref（env:/file:/keyring:）解析
res = llm.chat("ask", [{"role": "user", "content": "用一句话解释 paged attention"}])
print(res.text, res.tokens_out)
```

## 公开接口

- `labs_llm.client: LLM(settings) / chat(task, messages) / chat_json / vision / vision_json / route`
- `labs_llm.providers: provider 注册与模型能力表`
- `labs_llm.cache: 长期响应缓存（按 prompt+model 键）`
- `labs_llm.budget: 预算记账（tokens/金额）与闸门`
- `labs_llm.prompts: 任务 prompt 模板`

## 自检（不联网、不动你的知识库）

```bash
python -m labs_llm --selftest      # 内置冒烟自检
python -m pytest tests -q       # 契约测试（用合成 PDF fixture，绝不读你的 papers/）
```

## 来源与维护

本仓是主仓 **zjnote**（本地科研知识库）的**派生快照**：`opensource/build_repos.py` 从
`zjnote/` 的同名模块复制，并把仓内导入改写为绝对 `labs_*` 形式（相对导入 → 绝对导入）。
生成记录见 `.generated.json`（schema 2：源 commit + `source_dirty`、逐文件 `dst_sha256`（产物哈希）
+ 可选 `src_sha256`、来源类别 `kind`、依赖映射、改动点）。
主仓是唯一真源：bug 修在主仓，重跑生成器再发布。
