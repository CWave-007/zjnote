# zjnote —— 本地科研工作台
# 用法：make <目标>（所有目标都假设已 source .work/env.sh 或自行设置 PYTHONPATH）
PY ?= python3
export PYTHONPATH := $(CURDIR):$(CURDIR)/.pylibs
PORT ?= 8788

.PHONY: help deps doctor test lint fmt index index-verify serve desktop gold qa qa-ui freeze verify-baseline readiness clean-cache cost

help:            ## 显示可用目标
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

deps:            ## 安装运行依赖到 .pylibs（不污染系统 Python）
	pip install --target .pylibs -r requirements.txt
	pip install --target .pylibs pytest ruff

doctor:          ## 环境体检（库根/数据目录/provider/索引/预算）
	$(PY) -m zjnote doctor

test:            ## 单元测试（离线，不需要密钥）
	$(PY) -m pytest tests -q

lint:            ## 静态检查
	$(PY) -m ruff check zjnote tests

fmt:             ## 自动修复
	$(PY) -m ruff check --fix zjnote tests

index:           ## 建/更新检索索引（断点续跑）
	$(PY) -m zjnote index build --resume --workers 4

index-rebuild:   ## 全量重建索引
	$(PY) -m zjnote index build --rebuild --workers 4

index-verify:    ## 索引完整性校验（锚点/版面/FTS 一致）
	$(PY) -m zjnote index verify

serve:           ## 启动本地工作台
	$(PY) -m zjnote serve --port $(PORT)

desktop:         ## 以桌面窗口启动（需 pywebview）
	$(PY) -m zjnote desktop --port $(PORT)

gold:            ## 重建四套 gold set（检索/核验/翻译/综述）
	$(PY) -m zjnote qa gold

qa-ui:           ## 逐页 UI 门（真渲染：console 错误 / 错误横幅 / 视图串台 / 关键 DOM）
	$(PY) -m zjnote qa ui

qa:              ## 四道质量门（会花少量 token）
	$(PY) -m zjnote qa all

freeze:          ## 冻结当前产品面（清单 + 可复原快照）
	$(PY) scripts/repo_tool.py freeze --tag $(TAG)

verify-baseline: ## 与冻结清单比对漂移
	$(PY) scripts/repo_tool.py verify --tag $(TAG)

readiness:       ## 上架 GitHub 前的就绪扫描
	$(PY) scripts/repo_tool.py readiness

cost:            ## 用量与花费
	$(PY) -m zjnote cost report

clean-cache:     ## 清空全部 LLM 缓存（下一次翻译/问答会重新计费）
	$(PY) -m zjnote cache purge --all
