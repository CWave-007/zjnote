"""配置与路径解析。

优先级（高→低）：显式参数 > 环境变量 > <库根>/zjnote.json > 内置默认。

设计要点
--------
1. **库根 = 数据真源目录**（含 papers/ notes/ domains/），代码跟随库根；
   数据目录（索引/缓存/日志）默认在库根 `data/` 下，可用 ZJNOTE_DATA_DIR 覆盖。
2. **密钥不进配置文件**：配置里只放 `api_key_ref`（env:/file:/keyring:），
   实际读取时才解析 → 便于开源与分享配置。
3. 所有 provider/route/budget 都是**数据**，改行为不改代码。
"""
from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# 默认值
# ---------------------------------------------------------------------------

DEFAULT_CONFIG_NAME = "zjnote.json"

DEFAULT_PROVIDERS: dict[str, dict] = {
    "deepseek-official": {
        "base_url": "https://api.deepseek.com",
        "api_key_ref": "env:DEEPSEEK_API_KEY",
        "enabled": True,
        "label": "DeepSeek 官方",
        "models": {
            "deepseek-flash": {
                "label": "DeepSeek-V4.1-Flash",
                "context": 1_000_000,
                "vision": True,
                "json": True,
            },
            "deepseek-v4-pro": {
                "label": "DeepSeek-V4-Pro",
                "context": 1_000_000,
                "vision": False,
                "json": True,
            },
        },
    },
}

# 任务路由：thinking ∈ off|low|high；off = 不发送 thinking 参数（实测省 10 倍 token）
# v1.49.1（可用性修复）——**token 预算整体抬高**。
#
# 现场：用户实测综述编译失败，`llm_calls` 里一次输出 **7543 tokens**，而
# `survey_compile.max_tokens=8000`、thinking=high —— 思考 + 正文共用同一份预算，
# 思考吃掉大半后正文被 `finish_reason=length` 截断，上层只能走兜底
# （"模型没有任何可用输出"）。其它任务的默认上限同样是"按 v1.20 那个年代的小模型"
# 定的（tldr 400 / qa_judge 1500 / ask 3000），对 1M 上下文的模型明显偏低。
#
# 原则：**按任务真实产出的量级**给默认值，留 1.5–2 倍余量；不是盲目无上限
# （预算仍是用户可调的硬上限，见设置页路由表 + `llm/client.py: budget_floor`）。
# 代价口径提醒：max_tokens 只是**上限**，不会因为写大就按上限计费。
DEFAULT_ROUTES: dict[str, dict] = {
    "translate":      {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "off", "max_tokens": 8192, "temperature": 0.2},
    "figure_ocr":     {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "off", "max_tokens": 4096, "vision": True},
    "ask":            {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "low", "max_tokens": 8000},
    "query_rewrite":  {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "off", "max_tokens": 1024},
    "rerank":         {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "off", "max_tokens": 1600},
    "verify_claim":   {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "off", "max_tokens": 1600},
    # 综述编译：单次产出常 6–10k tokens，且 thinking=high 会再吃掉几千 ⇒ 16000
    "survey_compile": {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "high", "max_tokens": 16000},
    # 结构化抽取类：thinking 关闭（实测默认思考会吃掉全部 max_tokens 导致空响应）
    "notes_gen":      {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "off", "max_tokens": 6000},
    "tldr":           {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "off", "max_tokens": 1200},
    "recommend":      {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "off", "max_tokens": 4000},
    "qa_judge":       {"profile": "deepseek-official", "model": "deepseek-flash", "thinking": "off", "max_tokens": 3000, "temperature": 0.0, "json": True},
}

# 用量上限（v1.24.0，R23-D）：**按 token 计**。0 = 不限制。
# 为什么不是美元：金额是"本地用 token × 价目表"算出来的，接内部免费 MaaS 后恒为 0，
# 看不出额度消耗；token 才是供应商 API 给的原始事实。
DEFAULT_BUDGET = {
    # v1.49.1：**默认上限抬高**。各任务 max_tokens 整体抬高后（综述编译 8000→16000），
    # 旧值（300 万/日）对"一天编译几篇综述 + 整篇翻译"的用户偏紧，超限会走 degrade
    # 静默降级（用户侧表现就是"综述又失败了"）。50M/日 ≈ 按 flash 单价约 30 元的量级，
    # 属于"正常人跑不到、真跑到了也该提醒"的位置。0 = 不限制（设置页显式勾选）。
    "daily_tokens": 50_000_000,
    "monthly_tokens": 1_000_000_000,
    "on_exceed": "degrade",    # degrade | refuse
}

DEFAULT_SURVEY = {
    "keep_runs": 5,
    "min_branch_papers": 6,
    "min_theme_papers": 12,
    "max_rep_domain": 30,
    "max_rep_branch": 40,
    "max_rep_theme": 30,
    "max_rep_topic": 30,
    "topic_max_clusters": 12,
    "topic_min_size": 8,
    "tldr_clip_chars": 230,
    "contribution_clip_chars": 180,
    "triggers": {
        "new_papers": 20,
        "stale_days": 90,
        "paradigm_tag_min": 5,
        "paradigm_window_days": 90,
        "topic_drift": 0.3,
        "venues": ["OFC", "ECOC", "CVPR", "NeurIPS", "ICML", "ISSCC", "SIGCOMM", "ASPLOS", "ISCA", "MICRO", "NSDI"],
    },
}

DEFAULT_TRANSLATE = {
    "default_target": "zh",
    "default_source": "en",
    "languages": {"zh": "中文", "en": "English", "ja": "日本語", "de": "Deutsch", "fr": "Français", "es": "Español", "ru": "Русский", "la": "Latina"},
    "figure_enabled": True,
    # v1.19.0（R18-⑥，用户第 3 条）：**翻译范围开关**——参考文献/附录要不要翻，用户可选。
    # 本轮运行置 true（不翻参考文献与附录），默认保持 false（翻全篇），不动用户既有行为。
    "skip_refs": False,
    "skip_appendix": False,
    "concurrency": 4,
}

DEFAULT_RECOMMEND = {
    # v1.39.0（第三十九轮 B44）：**去重窗口默认 30 天**。
    # 旧默认是 0 = 永久去重：`recommend_seen` 变成永久黑名单，而单日候选只有 20 上下
    # （兴趣关键词只有 3 条长短语），于是跑两三次后主区 `items` **恒为 0**，
    # 用户看到的全是 supplement 兜底热门 —— 实测 `data/recommend/2026-11-17.json`：
    # candidates=21 / skipped_in_library=9 / skipped_seen=12 / items=0。
    # **为什么是 7 天而不是 30**：去重窗口必须与候选池规模匹配。
    # 实测本库兴趣画像只有 3 条长短语（`AIDC` / `software-hardware co-optimization…` /
    # `MoE model modeling`），arXiv 单日候选恒在 **21 篇**上下；`build_queries` 的三级回退
    # （短语 AND → 全词 OR → 单最窄词）也抬不动池子。
    # 21 篇的池子配 30 天窗口 ⇒ 前几期推过的十几篇会**连续一个月**把主区压成 0，
    # 这正是用户看到的"推荐老是空的"。7 天让池子按周轮转，主区才可持续有货。
    # 池子大的用户可以把它调大（设置页可改），上限语义不变。
    "suppress_days": 7,
    "classics_enabled": True,
    "classics_recycle_days": 30,
    # 候选池低于这个数时放宽查询（把 AND 降级为 OR、扩类目），见 rank.py 的 `_relax`。
    "min_candidates": 30,
}

DEFAULT_INGEST = {
    # 导入时是否用 Crossref 补全元数据（关闭可显著加快离线导入）
    "crossref": True,
    # 导入后触发综述增量提案的总预算（秒）
    "proposal_budget_s": 90,
}

DEFAULT_RETRIEVAL = {
    "top_k": 30,
    "final_k": 8,
    "weights": {"pdf": 1.0, "note_user": 0.85, "excerpt": 0.9, "note_llm": 0.6, "survey": 0.5, "meta": 0.4, "notes": 0.5},
    "rerank": True,
    "query_rewrite": True,
    "mmr_lambda": 0.7,
}


# ---------------------------------------------------------------------------
# 配置对象
# ---------------------------------------------------------------------------

def _merge(base: dict, override: dict) -> dict:
    """深合并用户配置到默认配置。

    ⚠️ v1.34.0（第 33 轮）**防御性修复**：用户配置里出现**空字典**时（例如 `"providers": {}`），
    不能把默认的 provider 目录整段抹掉。实测事故：某次只写了部分字段的 `zjnote.json`
    （`providers: {}` + 缺 `budget`）之后，运行期"未知模型"校验失去目录依据 →
    `W41` 与 `test_settings_rejects_model_outside_profile` 同时红（"非法模型组合被接受了"）。
    规则：`override[k]` 为空 dict 且 `base[k]` 非空 → **保留默认**（空 = 没配，不是"清空"）。
    """
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            if not v and out[k]:
                continue                      # 空字典不覆盖已有默认（见 docstring）
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


@dataclass
class Settings:
    library_root: Path
    data_dir: Path
    raw: dict[str, Any] = field(default_factory=dict)

    # -- 路径 ---------------------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.data_dir / "index.sqlite"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def blobs_dir(self) -> Path:
        return self.cache_dir / "blobs"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def papers_dir(self) -> Path:
        return self.library_root / "papers"

    @property
    def notes_dir(self) -> Path:
        return self.library_root / "notes"

    @property
    def surveys_dir(self) -> Path:
        return self.notes_dir / "surveys"

    @property
    def surveys_history_dir(self) -> Path:
        return self.surveys_dir / "history"

    @property
    def domains_dir(self) -> Path:
        return self.library_root / "domains"

    @property
    def bib_dir(self) -> Path:
        return self.library_root / "bib"

    # -- 配置块 -------------------------------------------------------------
    @property
    def providers(self) -> dict[str, dict]:
        return self.raw.get("providers", {})

    @property
    def routes(self) -> dict[str, dict]:
        return self.raw.get("routes", {})

    @property
    def routes_explicit(self) -> set[str]:
        """用户显式配置过 max_tokens 的任务集合（v1.50.0；默认值不算）。"""
        try:
            return {str(x) for x in (self.raw.get("_routes_explicit") or [])}
        except Exception:
            return set()

    @property
    def budget(self) -> dict:
        return self.raw.get("budget", {})

    @property
    def survey(self) -> dict:
        return self.raw.get("survey", {})

    @property
    def retrieval(self) -> dict:
        return self.raw.get("retrieval", {})

    @property
    def translate(self) -> dict:
        return self.raw.get("translate", {})

    @property
    def server(self) -> dict:
        return self.raw.get("server", {})

    # 第四十四轮 E2：**思考档统一 3 档**（off/low/high）。历史配置里可能有 `medium`
    # （问答页曾有 4 档），读取时归一化为 `high` —— 方向取"能力保留"：用户设"中"的意图是
    # "要多想一点"，落成 off 会静默降能力（这正是用户报的"设了中、设置页显示不思考"）。
    THINK_ALIAS = {"medium": "high", "mid": "high", "normal": "high"}

    @classmethod
    def normalize_thinking(cls, value: str | None) -> str:
        """把历史思考档归一成当前三档（off/low/high）。第四十五轮 E3。

        背景（用户 2026-11-25 报）：问答页曾有四档（不思考/低/中/高），v1.44.0 统一成三档，
        但 `THINK_ALIAS` 只在**调用路径**（`route()`）里生效 —— 配置里存着 `medium` 时，
        GET 返回的还是 `medium`，设置页那个只认三档的 `<select>` 于是回落到第一项，
        用户看到的就是"设了中、设置页显示不思考"。归一化必须**读写两侧都做**。
        """
        th = str(value or "").strip().lower()
        return cls.THINK_ALIAS.get(th, th)

    def route(self, task: str) -> dict:
        """取任务路由；未定义 → 回落到 ask 的路由，再不行用 deepseek-flash。"""
        r = self.routes.get(task) or self.routes.get("ask") or {
            "profile": "deepseek-official", "model": "deepseek-flash", "thinking": "off",
        }
        r = dict(r)
        th = str(r.get("thinking") or "").strip().lower()
        if th in self.THINK_ALIAS:
            r["thinking"] = self.THINK_ALIAS[th]
        return r

    def provider(self, name: str) -> dict:
        return dict(self.providers.get(name, {}))

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.cache_dir, self.blobs_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# 解析入口
# ---------------------------------------------------------------------------

def _library_root() -> Path:
    env = os.environ.get("ZJNOTE_HOME")
    if env:
        return Path(env).expanduser().resolve()
    # 独立安装（pip install labs-core）时包不在库根内，默认回落到当前工作目录；
# 需要固定库根时设 ZJNOTE_HOME。主仓仍由 zjnote/ 的父目录确定，行为不变。
    return Path.cwd().resolve()


def _read_config_file(root: Path) -> dict:
    p = root / DEFAULT_CONFIG_NAME
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:  # 配置坏了要显式说，不许静默
        raise RuntimeError(f"配置文件解析失败 {p}: {e}") from e


def load_dotenv(root: Path) -> list[str]:
    """从 <库根>/.env 读取 KEY=VALUE 注入环境变量（不覆盖已存在的；只记名字不记值）。

    存在的理由：Windows 双击 start.bat 时用户没有 shell 去 export 密钥，而
    `api_key_ref: env:DEEPSEEK_API_KEY` 需要环境变量。`.env` 已在 .gitignore 里，
    且不在冻结包的产品面内（scripts/repo_tool.py INCLUDE_ROOT_FILES）。
    """
    p = root / ".env"
    if not p.is_file():
        return []
    loaded: list[str] = []
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k.startswith("export "):
            k = k[7:].strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if not k or not v or k in os.environ:
            continue
        os.environ[k] = v
        loaded.append(k)
    return loaded


# v1.51.0（demo 包）：只展示 DeepSeek 官方源。用户自己新增的 profile 必须保留。
# v1.52.0：过期内置 `nanhuinfer` 已移除；这里仍保留通用过滤（防未来内置项泄露），
# 并支持 `provider_tombstones`（用户删除内置来源后防默认复活）。
DEMO_ONLY_PROFILE = "deepseek-official"


def apply_provider_tombstones(cfg: dict, *, user_cfg: dict | None = None) -> dict:
    """把用户显式删除的内置默认来源从合并结果中剔除。

    `provider_tombstones` 只存来源名（不存密钥）。raw 中显式声明的 profile 永远保留
    （兼容旧配置；用户重新添加时 `provider_put` 会清掉 tombstone）。
    """
    if not isinstance(cfg, dict):
        return cfg
    stones = set((user_cfg or {}).get("provider_tombstones") or [])
    if not stones:
        return cfg
    declared = set((user_cfg or {}).get("providers") or {})
    provs = dict(cfg.get("providers") or {})
    hidden = {k for k in provs if k in stones and k not in declared}
    if hidden:
        for k in hidden:
            provs.pop(k, None)
        cfg["providers"] = provs
        cfg.setdefault("_provider_tombstoned", sorted(hidden))
    return cfg


def apply_demo_filter(cfg: dict, *, user_cfg: dict | None = None) -> dict:
    """demo 模式的配置过滤：内置非官方源不出现；用户新增来源照常保留。

    兼容 `provider_tombstones`：若内置 DeepSeek 被删，路由回退到当前第一个可用来源；
    没有可用来源时不伪造提供商，交由 capability 明确报“未配置”。
    """
    if not isinstance(cfg, dict) or not cfg.get("demo"):
        return cfg
    declared = set((user_cfg or {}).get("providers") or {})
    hidden = {k for k in (cfg.get("providers") or {})
              if k != DEMO_ONLY_PROFILE and k not in declared}
    if hidden:
        provs = dict(cfg.get("providers") or {})
        for k in hidden:
            provs.pop(k, None)
        cfg["providers"] = provs
    avail = cfg.get("providers") or {}
    fallback = (DEMO_ONLY_PROFILE if DEMO_ONLY_PROFILE in avail
                else (sorted(avail)[0] if avail else ""))
    routes = {}
    for task, r in (cfg.get("routes") or {}).items():
        r = dict(r or {})
        _prof = str(r.get("profile") or "")
        if _prof in hidden or _prof not in avail:
            if fallback:
                r["profile"] = fallback
                _models = (avail.get(fallback) or {}).get("models") or {}
                if r.get("model") not in _models:
                    r["model"] = (sorted(_models)[0] if isinstance(_models, dict) and _models
                                  else "deepseek-flash")
            else:
                r["profile"] = ""
                r["model"] = ""
        routes[task] = r
    cfg["routes"] = routes
    cfg["_demo_filtered"] = sorted(hidden)
    return cfg


def load_settings(root: Path | None = None, *, ignore_env: bool = False) -> Settings:
    """加载配置。

    `ignore_env=True`：**忽略 `ZJNOTE_DATA_DIR`**，数据目录一律用 `<root>/data`。
    为什么需要（v1.24.0，R23-E）：门禁要在**临时库**里验证"删除文献"，而 `.env` 一旦被本进程读过，
    就会把 `ZJNOTE_DATA_DIR`（指向真库 data）写进 `os.environ`；此时 `load_settings(root=tmp)` 的
    **目录是临时的、数据库却还是真库**——实测让 W63 在真库里留下了切片行。显式隔离必须能赢。
    """
    # v1.54.0：root 允许传 str（probe/CLI/测试/Windows 临时目录）——旧实现在 str 上直接
    # `.resolve()` 报 `'str' object has no attribute 'resolve'`（Windows 探针
    # meta.import-template-pdf 实测）。统一先转 Path；语义不变。
    root = (Path(root).expanduser() if root else _library_root()).resolve()
    load_dotenv(root)
    user_cfg = _read_config_file(root)

    # F-27：默认配置必须**深拷贝**。旧实现把模块级 DEFAULT_* 直接挂进 `settings.raw`，
    # 任何调用方原地改 `settings.raw["recommend"][...]` 都会污染**整个进程**的默认值
    # （实测：一次测试改完，后续 `load_settings()` 读到的就是被改过的值）。
    cfg: dict[str, Any] = {
        "providers": copy.deepcopy(DEFAULT_PROVIDERS),
        "routes": copy.deepcopy(DEFAULT_ROUTES),
        "budget": copy.deepcopy(DEFAULT_BUDGET),
        "survey": copy.deepcopy(DEFAULT_SURVEY),
        "translate": copy.deepcopy(DEFAULT_TRANSLATE),
        "retrieval": copy.deepcopy(DEFAULT_RETRIEVAL),
        "recommend": copy.deepcopy(DEFAULT_RECOMMEND),
        "ingest": copy.deepcopy(DEFAULT_INGEST),
        "server": {"host": "127.0.0.1", "port": 8788, "ask_deadline_s": 300},
    }
    # v1.50.0（V50-203）：记录**用户显式配置**的 max_tokens 来源。
    # 只有用户文件里写过、且不是“旧默认值”的项才算硬上限；旧默认迁移后的值仍按系统默认处理，
    # 允许自动恢复（最多两次 ×2）。这份来源信息只放内存，不写盘、不改变配置语义。
    _explicit_tasks: set[str] = set()
    try:
        _old_max = {
            "translate": 4096, "figure_ocr": 2048, "ask": 3000, "query_rewrite": 512,
            "rerank": 800, "verify_claim": 600, "survey_compile": 8000,
            "notes_gen": 3000, "tldr": 400, "recommend": 1200, "qa_judge": 1500,
        }
        for _t, _r in ((user_cfg.get("routes") or {}).items()):
            if isinstance(_r, dict) and "max_tokens" in _r:
                try:
                    _v = int(_r.get("max_tokens") or 0)
                except Exception:
                    _v = 0
                if _v and _v != _old_max.get(_t):
                    _explicit_tasks.add(str(_t))
    except Exception:
        _explicit_tasks = set()
    cfg["_routes_explicit"] = sorted(_explicit_tasks)

    cfg = _merge(cfg, user_cfg)
    # v1.49.1：**旧库配置的限额迁移**。只升级"值与旧默认值完全相同"的项，
    # 用户自己调过的值一律保留。没有这一步，老用户的 zjnote.json 会继续带着
    # 400/1200/3000/8000 这些旧上限（界面看不出默认值已提高，运行时也仍按旧值）。
    try:
        _old_routes = {
            "translate": 4096, "figure_ocr": 2048, "ask": 3000, "query_rewrite": 512,
            "rerank": 800, "verify_claim": 600, "survey_compile": 8000,
            "notes_gen": 3000, "tldr": 400, "recommend": 1200, "qa_judge": 1500,
        }
        for _task, _old in _old_routes.items():
            _r = (cfg.get("routes") or {}).get(_task)
            if isinstance(_r, dict) and int(_r.get("max_tokens") or 0) == _old:
                _r["max_tokens"] = int(DEFAULT_ROUTES[_task]["max_tokens"])
        _ob = cfg.get("budget") or {}
        if int(_ob.get("daily_tokens") or 0) == 3_000_000:
            _ob["daily_tokens"] = DEFAULT_BUDGET["daily_tokens"]
        if int(_ob.get("monthly_tokens") or 0) == 60_000_000:
            _ob["monthly_tokens"] = DEFAULT_BUDGET["monthly_tokens"]
    except Exception:
        pass

    # v1.52.0：先应用 tombstone（删除内置不复活），再走 demo 过滤。
    try:
        cfg = apply_provider_tombstones(cfg, user_cfg=user_cfg)
        cfg = apply_demo_filter(cfg, user_cfg=user_cfg)
    except Exception:
        pass

    data_dir = Path(
        ("" if ignore_env else os.environ.get("ZJNOTE_DATA_DIR"))
        or (None if ignore_env else user_cfg.get("data_dir"))
        or (root / "data")
    ).expanduser()
    if not data_dir.is_absolute():
        data_dir = (root / data_dir).resolve()

    # v1.36.0（第 35 轮·K1）：**key 单一真源 = <库根>/secrets.json**。
    # 病灶（2026-11-16 实测）：设置页把 key 写进 `secrets.json`（尾号 6eda）并显示"已设置/已连通"，
    # 但 `zjnote.json` 里 provider 的 `api_key_ref` 仍是老的 `env:DEEPSEEK_API_KEY`，
    # `resolve_secret()` 于是去读环境变量（`.env` 的 f6db）——**界面显示 6eda、实际计费 f6db**。
    # 这里在**内存层**统一：`secrets.json` 里有的 profile，一律以 `secret:<profile>` 为准，
    # 并把原引用记进 `_key_warnings` 供 `doctor --keys` / 启动日志告警。不改磁盘、可回滚。
    try:
        _sp = Path(root) / "secrets.json"
        if _sp.is_file():
            _sec = json.loads(_sp.read_text(encoding="utf-8")) or {}
            _provs = cfg.setdefault("providers", {})
            _warn = []
            for _name, _val in _sec.items():
                if not str(_val or "").strip() or _name not in _provs:
                    continue
                _cur = str((_provs.get(_name) or {}).get("api_key_ref") or "")
                if _cur and _cur != f"secret:{_name}":
                    _warn.append(f"{_name}: 配置引用 {_cur} 已忽略，改用 secrets.json（secret:{_name}）")
                _provs[_name] = dict(_provs.get(_name) or {}, api_key_ref=f"secret:{_name}")
            if _warn:
                cfg["_key_warnings"] = _warn
    except Exception:
        pass

    s = Settings(library_root=root, data_dir=data_dir, raw=cfg)
    s.ensure_dirs()
    return s


# ---------------------------------------------------------------------------
# 密钥解析（只在用时解析；永远不写日志）
# ---------------------------------------------------------------------------

_SECRET_FILE_CACHE: dict[str, str] = {}


def resolve_secret(ref: str | None) -> str | None:
    """解析 api_key_ref：env:NAME / file:PATH / keyring:NAME / 明文（不推荐）。"""
    if not ref:
        return None
    if ref.startswith("env:"):
        return os.environ.get(ref[4:].strip()) or None
    if ref.startswith("secret:"):
        # secret:<profile>：读库根 secrets.json（设置页写入；.gitignore 已忽略）
        name = ref[7:].strip()
        try:
            import json as _json
            sp = _library_root() / "secrets.json"
            if sp.is_file():
                d = _json.loads(sp.read_text(encoding="utf-8"))
                val = (d or {}).get(name) or ""
                if val:
                    return str(val).strip()
        except Exception:
            pass
        return os.environ.get(f"{name.upper().replace('-', '_')}_API_KEY") or None
    if ref.startswith("file:"):
        path = ref[5:].strip()
        if path in _SECRET_FILE_CACHE:
            return _SECRET_FILE_CACHE[path]
        p = Path(path).expanduser()
        if not p.exists():
            return None
        val = p.read_text(encoding="utf-8").strip()
        _SECRET_FILE_CACHE[path] = val
        return val
    if ref.startswith("keyring:"):
        try:
            import keyring  # 可选依赖
            return keyring.get_password("zjnote", ref[8:].strip())
        except Exception:
            return None
    return ref  # 明文（仅本地临时用）


def redact(text: str) -> str:
    """把疑似密钥替换掉，用于日志与异常信息。"""
    return re.sub(r"(sk-[A-Za-z0-9]{6})[A-Za-z0-9_-]+", r"\1***", text or "")


def mask_key(key: str | None) -> str:
    if not key:
        return "(未配置)"
    if len(key) <= 12:
        return key[:3] + "***"
    return key[:6] + "***" + key[-4:]
