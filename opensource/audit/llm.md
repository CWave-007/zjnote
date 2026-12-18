# labs-llm 独立核算

**结论：可独立开源：用本机假的 OpenAI 兼容端点就能验证路由/缓存/预算/熔断/降级**　—— 独立部署验收：✓ 通过（耗时 19.1 s）

- 包名：`labs_llm`　版本：`1.45.0`　源 commit：`b78cb1c2aa39`
- 规模：7 个模块 / 1594 行；随包数据/资源 0 个文件
- 依赖：labs-core　实际引用：core
- 契约测试：15 个测试函数（`opensource/contracts/llm.test.py`；带 parametrize 的函数会展开成更多用例，实际通过数见下方 pytest 明细）

## 凭什么这么说（证据）

契约测试起 127.0.0.1 假服务端，验证 正文与 usage 解析、二次请求命中缓存且不打上游、改参数即换缓存键、`use_cache=False` 双向绕过、预算闸门在缓存之后、500 重试 3 次、超时触发熔断并可恢复、prompt 渲染黄金值。

## 独立环境验收明细（干净 venv，离线安装）

| 步骤 | 结果 |
|---|---|
| `pip install --no-index --no-deps --no-build-isolation .` | ok |
| `import labs_llm`（且 `zjnote` 不可见） | 1.45.0 /tmp/zjnote-verify-f72iknv1/venv-llm/lib/python3.14/site-packages/labs_llm/__init__.py |
| `python -m labs_llm --selftest` | ok |
| `pytest tests -q` | exit=0，10.3 s |

## 独立使用的边界（已实测的退化与缺陷）

熔断命中不写 `llm_calls`（F-02）；亚秒 timeout 被升成 300s（F-06）；`PROMPT_VERSION` 会被 `isupper()` 当成模板取到（F-03）；`_BREAKER` 是进程级全局（F-18）。

## 生成记录

- 源文件：8 项（逐文件 sha256 见 `.generated.json`；`build_repos.py --check` 会挡住手改）
- 补丁：0 处
- 允许的上行引用（可选增强）：0 处

> 本页由 `opensource/audit/make_pages.py` 生成（人工结论来自脚本里的 `CONCLUDED` 表），数字全部取自 `.generated.json` 与 `verify-last.json`。
