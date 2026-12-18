"""v1.51.0 · P4：设置页「删除来源」UI + 后端删除语义安全化。

## 背景（用户口径）

设置页可以「＋ 新增来源」，但**没有删除入口**——加错了来源只能手改 `zjnote.json`。
后端 `DELETE /api/v1/providers/{profile}` 已存在，前端 `api.providerDelete` 也已存在但从未被调用；
且旧后端语义只有"存在性"一道门（v1.42.0 补的 404），**删除会造成两种静默破坏**：

1. 删掉一个被 `routes` 引用的来源 ⇒ 相关任务（翻译/问答/综述…）运行期 400/回退，
   用户当场看不到原因（"保存成功但翻译全失败"）；
2. 删掉最后一个 `enabled` 来源 ⇒ 全产品没有可用模型，AI 功能整体不可用；
3. demo 包里 `deepseek-official` 是唯一内置来源，删掉 = 开箱即用能力归零。

## 本文件钉住的契约

后端（`zjnote/api/app.py::provider_delete`）：
  · 不存在 → 404（保留 v1.42.0 语义）；
  · 被 `cfg.routes` 引用 → 409 `provider_in_use`，`routes` 列出任务名，配置与密钥一字不改；
  · 删除后没有其它 enabled 来源 → 409 `last_provider`（至少保留一个来源）；
  · demo 包删唯一内置来源 `deepseek-official` → 409 `demo_builtin_provider`（明确提示，不静默删空）；
  · 用户新增的来源（demo 下同样）不被硬编码禁用 → 200 且 providers/secrets 同时删除；
  · **成功路径写"磁盘原文 − 该来源"**，不得把内置默认来源（nanhuinfer 等）顺手写进用户配置。

前端（`web/js/settings.js::renderForm`）：
  · 有危险按钮（`id=pf-del` / `data-provider-delete`，`.danger` 样式复用 app.css）；
  · `window.confirm` 文案含 label + profile，并说明密钥一并删除、不可恢复；
  · 取消/Escape → 不产生任何请求（`confirm` 在 `api.providerDelete` 之前，false 直接 return）；
  · 请求期间按钮 `disabled` + loading 文案（"删除中…"）；
  · 成功 → toast + 清空选中 + `loadSettings()` 重拉（表单/列表以服务端为准）；
  · 失败 → toast 显示**后端错误**（409 的 `error` 原样 + `routes` 任务名），按钮复位。

隔离：全部在 `tmp_path` 上的副本库跑（`ZJNOTE_HOME` 指向 tmp），绝不碰真库。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_JS = ROOT / "web/js/settings.js"
API_JS = ROOT / "web/js/api.js"
INDEX_HTML = ROOT / "web/index.html"
NODE = shutil.which("node")

OFFICIAL = "deepseek-official"


# ---------------------------------------------------------------------------
# 副本库夹具：tmp 上写 zjnote.json / secrets.json，ZJNOTE_HOME 指过去
# ---------------------------------------------------------------------------

def _providers(**extra) -> dict:
    """最小来源表：官方（enabled）+ 自建 my-custom（enabled）+ 备用 spare（enabled）。"""
    base = {
        OFFICIAL: {
            "label": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
            "enabled": True, "api_key_ref": "env:DEEPSEEK_API_KEY",
            "models": {"deepseek-flash": {"label": "Flash"}},
        },
        "my-custom": {
            "label": "我的自建来源", "base_url": "http://127.0.0.1:9/v1",
            "enabled": True, "models": {"m1": {"label": "M1"}},
        },
        "spare": {
            "label": "备用来源", "base_url": "http://127.0.0.1:8/v1",
            "enabled": True, "models": {"s1": {"label": "S1"}},
        },
    }
    base.update(extra)
    return base


def _make_home(tmp_path, monkeypatch, *, providers, routes=None, demo=False,
               secrets=None) -> Path:
    """造一个**副本库**（tmp），返回 home；`ZJNOTE_HOME` 指过去（配置/密钥都落副本）。"""
    home = tmp_path / "home"
    (home / "data" / "logs").mkdir(parents=True, exist_ok=True)
    cfg = {"version": 1, "providers": providers, "routes": routes or {}}
    if demo:
        cfg["demo"] = True
    (home / "zjnote.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    if secrets is not None:
        (home / "secrets.json").write_text(json.dumps(secrets, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
    monkeypatch.setenv("ZJNOTE_HOME", str(home))
    monkeypatch.setenv("ZJNOTE_DATA_DIR", str(home / "data"))
    from zjnote import settings_store as SS
    SS.invalidate()
    return home


def _client(home):
    """只读 app 的 TestClient（不跑启动期写库，路由照常）。

    先对**副本库**跑一次 migrate：`GET /settings` 会读 `llm_calls` 等表算用量，
    空库下会 500（与本文件要验证的删除语义无关，但会污染断言）。
    """
    from starlette.testclient import TestClient

    from zjnote.api.app import create_app
    from zjnote.config import load_settings
    from zjnote.core import store

    s = load_settings(root=home, ignore_env=True)
    conn = store.connect(s)
    try:
        store.migrate(s, conn)
    finally:
        conn.close()
    app = create_app(s, readonly=True)
    return TestClient(app)


def _disk(home: Path) -> dict:
    cfg = json.loads((home / "zjnote.json").read_text(encoding="utf-8"))
    secrets = {}
    sp = home / "secrets.json"
    if sp.is_file():
        secrets = json.loads(sp.read_text(encoding="utf-8"))
    return {"cfg": cfg, "secrets": secrets, "cfg_bytes": (home / "zjnote.json").read_bytes(),
            "secrets_bytes": sp.read_bytes() if sp.is_file() else b""}


# ---------------------------------------------------------------------------
# ① 后端：未被引用且非最后 → 200；providers/secrets 同时删除
# ---------------------------------------------------------------------------

def test_delete_unreferenced_provider_200_removes_provider_and_secret(tmp_path, monkeypatch):
    home = _make_home(tmp_path, monkeypatch, providers=_providers(),
                      routes={"ask": {"profile": OFFICIAL, "model": "deepseek-flash",
                                      "thinking": "off"}},
                      secrets={"my-custom": "sk-custom-secret-123", OFFICIAL: "sk-official"})
    before = _disk(home)
    c = _client(home)

    r = c.delete("/api/v1/providers/my-custom")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("ok") is True, body
    assert body.get("removed") == "my-custom", body

    after = _disk(home)
    assert "my-custom" not in (after["cfg"].get("providers") or {}), "providers 条目没删掉"
    assert "my-custom" not in after["secrets"], "secrets 条目没删掉（密钥残留）"
    # 其它来源/密钥一字不动
    assert set(after["cfg"]["providers"]) == set(before["cfg"]["providers"]) - {"my-custom"}
    assert after["secrets"].get(OFFICIAL) == "sk-official"
    # §写回语义：磁盘原文 - 该来源。**不得**把内置默认来源顺手写进用户配置
    assert "nanhuinfer" not in after["cfg"]["providers"], \
        "删除把内置默认来源（nanhuinfer）写进了用户配置——read_config() 的合并结果被落盘了"


def test_after_success_settings_endpoint_no_longer_lists_provider(tmp_path, monkeypatch):
    """成功后重拉 `/settings`（= 前端 `loadSettings()`）不再列出该来源。"""
    home = _make_home(tmp_path, monkeypatch, providers=_providers(),
                      routes={"ask": {"profile": OFFICIAL, "model": "deepseek-flash"}},
                      secrets={"my-custom": "sk-custom-secret-123"})
    c = _client(home)
    names = {p["profile"] for p in c.get("/api/v1/settings").json().get("providers") or []}
    assert "my-custom" in names, names
    assert c.delete("/api/v1/providers/my-custom").status_code == 200
    names2 = {p["profile"] for p in c.get("/api/v1/settings").json().get("providers") or []}
    assert "my-custom" not in names2, names2


# ---------------------------------------------------------------------------
# ② 后端：被 route 引用 → 409，列出任务，配置/密钥不变
# ---------------------------------------------------------------------------

def test_delete_provider_used_by_routes_409_lists_tasks(tmp_path, monkeypatch):
    home = _make_home(tmp_path, monkeypatch, providers=_providers(),
                      routes={
                          "ask": {"profile": "my-custom", "model": "m1", "thinking": "off"},
                          "tldr": {"profile": "my-custom", "model": "m1", "thinking": "off"},
                          # 其它任务仍用官方：删 my-custom 后还剩可用来源，排除 last_provider 干扰
                      },
                      secrets={"my-custom": "sk-custom-secret-123"})
    before = _disk(home)
    c = _client(home)

    r = c.delete("/api/v1/providers/my-custom")
    assert r.status_code == 409, f"被路由引用却返回 {r.status_code}：{r.text}"
    body = r.json()
    assert body.get("ok") is False, body
    assert body.get("code") == "provider_in_use", body
    assert sorted(body.get("routes") or []) == ["ask", "tldr"], body
    assert body.get("error") == "来源被 2 个任务路由使用，请先改路由", body
    assert body.get("hint"), "409 必须给可执行的下一步（改路由）"

    after = _disk(home)
    assert after["cfg_bytes"] == before["cfg_bytes"], "409 时配置被改动了（必须原子不动）"
    assert after["secrets_bytes"] == before["secrets_bytes"], "409 时密钥被改动了"


# ---------------------------------------------------------------------------
# ③ 后端：最后一个 enabled 来源 → 409
# ---------------------------------------------------------------------------

def test_delete_last_enabled_provider_409(tmp_path, monkeypatch):
    home = _make_home(tmp_path, monkeypatch, providers={
        OFFICIAL: {"label": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
                   "enabled": False, "models": {"deepseek-flash": {}}},
        "only-one": {"label": "唯一启用", "base_url": "http://127.0.0.1:9/v1",
                     "enabled": True, "models": {"m1": {}}},
    }, routes={}, secrets={"only-one": "sk-only"})
    before = _disk(home)
    c = _client(home)

    r = c.delete("/api/v1/providers/only-one")
    assert r.status_code == 409, f"删最后一个启用来源却返回 {r.status_code}：{r.text}"
    body = r.json()
    assert body.get("code") == "last_provider", body
    assert "至少保留一个来源" in str(body.get("error") or ""), body
    assert body.get("hint"), "409 必须给可执行的下一步"

    after = _disk(home)
    assert after["cfg_bytes"] == before["cfg_bytes"], "409 时配置被改动了"
    assert after["secrets_bytes"] == before["secrets_bytes"], "409 时密钥被改动了"


# ---------------------------------------------------------------------------
# ④ 后端：不存在 → 404（保留）
# ---------------------------------------------------------------------------

def test_delete_missing_provider_404(tmp_path, monkeypatch):
    home = _make_home(tmp_path, monkeypatch, providers=_providers(), routes={})
    c = _client(home)
    r = c.delete("/api/v1/providers/no-such-provider")
    assert r.status_code == 404, r.text
    body = r.json()
    assert body.get("ok") is False, body
    assert "来源不存在" in str(body.get("error") or ""), body
    assert "no-such-provider" in str(body.get("error") or ""), body


# ---------------------------------------------------------------------------
# ⑤ 后端：demo 包唯一内置来源 → 明确 409（不静默删到无模型）
# ---------------------------------------------------------------------------

def test_delete_demo_builtin_provider_409(tmp_path, monkeypatch):
    home = _make_home(tmp_path, monkeypatch, demo=True, providers={
        OFFICIAL: {"label": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
                   "enabled": True, "models": {"deepseek-flash": {}}},
    }, routes={})
    before = _disk(home)
    c = _client(home)

    r = c.delete(f"/api/v1/providers/{OFFICIAL}")
    assert r.status_code == 409, f"demo 删唯一内置来源却返回 {r.status_code}：{r.text}"
    body = r.json()
    assert body.get("code") == "demo_builtin_provider", body
    assert "demo" in str(body.get("error") or "").lower(), body
    # V51-405：demo 里它同时被默认路由使用 → 文案要提示"先改路由"，并列出任务
    assert "任务路由" in str(body.get("error") or ""), body
    assert body.get("routes"), "demo 409 应列出被引用的任务（默认路由全指向它）"
    assert "ask" in (body.get("routes") or []), body
    assert body.get("hint"), "demo 409 必须说明替代做法"
    after = _disk(home)
    assert after["cfg_bytes"] == before["cfg_bytes"], "409 时配置被改动了"


def test_delete_demo_user_added_provider_allowed(tmp_path, monkeypatch):
    """**不许硬编码**成"只有 deepseek 能删"：demo 下用户自建来源照常可删（有其它可用来源）。"""
    home = _make_home(tmp_path, monkeypatch, demo=True, providers={
        OFFICIAL: {"label": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
                   "enabled": True, "models": {"deepseek-flash": {}}},
        "my-custom": {"label": "自建", "base_url": "http://127.0.0.1:9/v1",
                      "enabled": True, "models": {"m1": {}}},
    }, routes={"ask": {"profile": OFFICIAL, "model": "deepseek-flash"}},
        secrets={"my-custom": "sk-custom"})
    c = _client(home)
    r = c.delete("/api/v1/providers/my-custom")
    assert r.status_code == 200, r.text
    after = _disk(home)
    assert "my-custom" not in after["cfg"]["providers"]
    assert "my-custom" not in after["secrets"]


# ---------------------------------------------------------------------------
# ⑥ 后端：只在默认配置里、磁盘没声明的来源 → 明确 409（不许假成功）
# ---------------------------------------------------------------------------

def test_default_nanhuinfer_removed_and_unknown_delete_404(tmp_path, monkeypatch):
    """v1.52.0：过期内置 `nanhuinfer` 不再出现在默认来源；删不存在的来源必须 404（不假成功）。"""
    home = _make_home(tmp_path, monkeypatch, providers={
        OFFICIAL: {"label": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
                   "enabled": True, "models": {"deepseek-flash": {}}},
    }, routes={})
    before = _disk(home)
    c = _client(home)
    names = {p["profile"] for p in c.get("/api/v1/settings").json().get("providers") or []}
    assert "nanhuinfer" not in names, f"过期内置来源不应再出现：{names}"
    r = c.delete("/api/v1/providers/nanhuinfer")
    assert r.status_code == 404, r.text
    assert r.json().get("code") == "not_found", r.text
    assert _disk(home)["cfg_bytes"] == before["cfg_bytes"], "404 不得改配置"


def test_delete_declared_builtin_provider_200_tombstone_and_radd_clears(tmp_path, monkeypatch):
    """v1.52.0（用户确认）：内置 `deepseek-official` 可删；写 tombstone 防复活；重新保存可解除。"""
    all_tasks = ("translate", "figure_ocr", "ask", "query_rewrite", "rerank",
                 "verify_claim", "survey_compile", "notes_gen", "tldr", "recommend",
                 "qa_judge")
    home = _make_home(tmp_path, monkeypatch, providers={
        OFFICIAL: {"label": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
                   "enabled": False, "models": {"deepseek-flash": {}}},
        "spare": {"label": "备用来源", "base_url": "http://127.0.0.1:8/v1",
                  "enabled": True, "models": {"s1": {}}},
    }, routes={t: {"profile": "spare", "model": "s1", "thinking": "off"} for t in all_tasks})
    c = _client(home)
    r = c.delete(f"/api/v1/providers/{OFFICIAL}")
    assert r.status_code == 200, f"内置来源被路由全部让出且另有启用来源，应可删除：{r.text}"
    body = r.json()
    assert body.get("ok") is True and body.get("removed") == OFFICIAL, body
    raw = _disk(home)["cfg"]
    assert OFFICIAL not in (raw.get("providers") or {}), raw
    assert OFFICIAL in (raw.get("provider_tombstones") or []), raw
    # 重新读取：默认配置不得把已删内置来源复活
    c2 = _client(home)
    names = {p["profile"] for p in c2.get("/api/v1/settings").json().get("providers") or []}
    assert OFFICIAL not in names, names
    # 用户重新保存后解除 tombstone，来源可再次出现
    r2 = c2.put(f"/api/v1/providers/{OFFICIAL}", json={
        "label": "DeepSeek 官方", "base_url": "https://api.deepseek.com",
        "models": ["deepseek-flash"], "enabled": False})
    assert r2.status_code == 200, r2.text
    raw2 = _disk(home)["cfg"]
    assert OFFICIAL not in (raw2.get("provider_tombstones") or []), raw2
    names2 = {p["profile"] for p in c2.get("/api/v1/settings").json().get("providers") or []}
    assert OFFICIAL in names2, names2


# ---------------------------------------------------------------------------
# ⑦ 前端静态契约：renderForm 里的危险按钮 / 确认文案 / 在途与刷新语义
# ---------------------------------------------------------------------------

def _js() -> str:
    return SETTINGS_JS.read_text(encoding="utf-8")


def test_renderform_has_danger_delete_button():
    src = _js()
    i_render = src.index("function renderForm(")
    i_del = src.index('id="pf-del"')
    i_save = src.index('$("#pf-save").onclick')
    assert i_render < i_del < i_save, "删除按钮必须渲染在 renderForm() 的表单操作区里"
    assert 'data-provider-delete' in src, "按钮缺 data-provider-delete（可测性/门禁锚点）"
    # 危险样式复用既有 app.css（不新增 CSS 文件）
    seg = src[i_del - 260:i_del + 120]
    assert "danger" in seg, f"删除按钮必须带 .danger 危险样式：{seg!r}"
    # 「仅当 provider 存在」：renderForm 的空态提前 return 必须在按钮之前
    i_guard = src.index("if (!p) {", i_render)
    assert i_guard < i_del, "renderForm 的 provider 空态守卫必须在删除按钮之前"


def test_confirm_text_mentions_label_profile_and_secret_irreversible():
    src = _js()
    i = src.index("async function deleteProviderFlow") if "async function deleteProviderFlow" in src \
        else src.index("deleteProviderFlow")
    block = src[i:src.index("// <<< PF_DELETE_BLOCK")] if "// <<< PF_DELETE_BLOCK" in src else src[i:]
    assert "window.confirm(" in block, "删除必须有二次确认（window.confirm）"
    c = block.index("window.confirm(")
    tail = block[c:c + 700]
    assert "label" in tail and "profile" in tail, "确认文案必须含 label 与 profile 标识"
    assert "密钥" in tail, "确认文案必须说明会删除该来源的密钥"
    assert "不可恢复" in tail, "确认文案必须说明不可恢复"
    # 取消不请求：confirm 结果判空后直接 return，且 return 在 api.providerDelete 之前
    assert "api.providerDelete(" in block, "必须真的调用既有 api.providerDelete"
    assert block.index("api.providerDelete(") > c, "先确认再发请求（顺序反了会背地里删）"
    i_ret = block.index("return;")
    assert i_ret < block.index("api.providerDelete("), "取消必须直接 return，不得继续发请求"


def test_inflight_loading_and_success_refresh_wiring():
    src = _js()
    i = src.index("PF_DELETE_BLOCK")
    block = src[i:src.index("// <<< PF_DELETE_BLOCK")]
    assert "btn.disabled = true" in block, "请求期间必须禁用按钮"
    assert "删除中" in block, "请求期间必须有 loading 文案"
    assert "st.selected" in block and 'st.selected = ""' in block, "成功后必须清空选中"
    assert "loadSettings()" in block, "成功后必须重拉配置（表单/列表刷新）"
    assert "toast(" in block, "成功/失败都必须有 toast"
    assert "删除失败" in block, "失败 toast 必须点名「删除失败」"
    assert ".routes" in block or "routes" in block, "409 必须把后端 routes 任务名展示出来"
    assert "btn.disabled = false" in block, "失败必须把按钮复位（否则再也删不了）"


def test_api_provider_delete_exists():
    src = API_JS.read_text(encoding="utf-8")
    assert "providerDelete:" in src, "api.providerDelete 必须存在"
    i = src.index("providerDelete:")
    assert "DELETE" in src[i:i + 200], "providerDelete 必须发 DELETE"


def test_settings_page_serves_delete_button_js(tmp_path, monkeypatch):
    """TestClient 真取页面与脚本：设置页确实挂载了带删除按钮的 settings.js。"""
    home = _make_home(tmp_path, monkeypatch, providers=_providers(), routes={})
    c = _client(home)
    page = c.get("/")
    assert page.status_code == 200, page.text[:200]
    assert 'id="set-provider-form"' in page.text, "设置页缺来源表单容器"
    assert "/js/app.js" in page.text, "前端入口脚本缺失"
    js = c.get("/js/settings.js")
    assert js.status_code == 200, js.text[:200]
    assert 'id="pf-del"' in js.text, "服务端提供的 settings.js 里没有删除按钮"
    assert "data-provider-delete" in js.text


# ---------------------------------------------------------------------------
# ⑧ 前端行为（node harness：抽真实函数体跑，不依赖浏览器/服务）
# ---------------------------------------------------------------------------

_HARNESS = r"""
const fs = require("fs");
const raw = fs.readFileSync(process.env.SETTINGS_JS, "utf8");
const a = raw.indexOf("// >>> PF_DELETE_BLOCK");
const b = raw.indexOf("// <<< PF_DELETE_BLOCK");
if (a < 0 || b < 0) { console.error("缺少 PF_DELETE_BLOCK 边界标记"); process.exit(2); }
const block = raw.slice(a, b);

async function scenario(mode) {
  const calls = { del: [], confirm: [], whilePending: null };
  const btn = { disabled: false, textContent: "删除来源", attrs: {},
                setAttribute(k, v) { this.attrs[k] = v; },
                removeAttribute(k) { delete this.attrs[k]; } };
  let resolveDel = null;
  const api = {
    providerDelete: (p) => {
      calls.del.push(p);
      calls.whilePending = { disabled: btn.disabled, text: btn.textContent };
      if (mode === "fail") {
        const e = new Error("来源被 2 个任务路由使用，请先改路由");
        e.status = 409;
        e.data = { ok: false, code: "provider_in_use", routes: ["ask", "tldr"],
                   error: "来源被 2 个任务路由使用，请先改路由" };
        return Promise.reject(e);
      }
      if (mode === "dbl") {
        // 在途 promise：双击场景要证明第二个请求根本没发出去
        return new Promise((res) => { resolveDel = res; });
      }
      return Promise.resolve({ ok: true, removed: p });
    },
  };
  const st = { selected: "my-custom" };
  const toasts = [];
  const toast = (msg, ok = true) => { toasts.push({ msg: String(msg), ok }); };
  let loaded = 0;
  const loadSettings = async () => { loaded += 1; };
  const window = { confirm: (msg) => { calls.confirm.push(String(msg)); return mode !== "cancel"; } };
  const document = { getElementById: () => null };
  const factory = new Function("api", "toast", "st", "loadSettings", "window", "document",
    block + "\n; return deleteProviderFlow;");
  const deleteProviderFlow = factory(api, toast, st, loadSettings, window, document);
  if (mode === "dbl") {
    const p1 = deleteProviderFlow("my-custom", "我的自建来源", btn);
    const p2 = deleteProviderFlow("my-custom", "我的自建来源", btn);   // 在途重复调用：必须被忽略
    resolveDel({ ok: true, removed: "my-custom" });
    await Promise.all([p1, p2]);
  } else {
    await deleteProviderFlow("my-custom", "我的自建来源", btn);
  }
  return { calls, toasts, loaded, st, btn, confirmText: calls.confirm[0] || "" };
}

(async () => {
  const out = {};
  out.cancel = await scenario("cancel");
  out.ok = await scenario("ok");
  out.fail = await scenario("fail");
  out.dbl = await scenario("dbl");
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { console.error(e && e.stack || String(e)); process.exit(1); });
"""


@pytest.mark.skipif(NODE is None, reason="本机没有 node，跳过前端行为 harness")
def test_delete_flow_behaviour_node_harness(tmp_path, monkeypatch):
    harness = tmp_path / "pf_delete_harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")
    import os
    env = dict(os.environ, SETTINGS_JS=str(SETTINGS_JS))
    proc = subprocess.run([NODE, str(harness)], capture_output=True, text=True,
                          timeout=120, env=env)
    assert proc.returncode == 0, f"harness 失败：{proc.stderr[-2000:]}"
    out = json.loads(proc.stdout)

    # 取消（window.confirm=false，等同 Escape/点"取消"）：不发请求、不 toast、不刷新
    cancel = out["cancel"]
    assert cancel["calls"]["del"] == [], "取消后仍然发了删除请求"
    assert cancel["toasts"] == [], "取消后不该有 toast"
    assert cancel["loaded"] == 0, "取消后不该重拉配置"
    assert cancel["btn"]["disabled"] is False, "取消后按钮不该被禁用"
    assert "我的自建来源" in cancel["confirmText"] and "my-custom" in cancel["confirmText"], \
        cancel["confirmText"]
    assert "密钥" in cancel["confirmText"] and "不可恢复" in cancel["confirmText"], \
        cancel["confirmText"]

    # 成功：只发一次、在途 disabled+loading、清选中、toast、重拉
    ok = out["ok"]
    assert ok["calls"]["del"] == ["my-custom"], ok["calls"]["del"]
    assert ok["calls"]["whilePending"]["disabled"] is True, "请求在途按钮必须 disabled"
    assert "删除中" in ok["calls"]["whilePending"]["text"], ok["calls"]["whilePending"]["text"]
    assert ok["toasts"] and ok["toasts"][0]["ok"] is True, ok["toasts"]
    assert "我的自建来源" in ok["toasts"][0]["msg"], ok["toasts"][0]["msg"]
    assert ok["st"]["selected"] == "", "成功后必须清空选中"
    assert ok["loaded"] == 1, "成功后必须 loadSettings() 重拉一次"

    # 失败（409 被路由引用）：后端原因 + 任务名可见；按钮复位；不刷新（保持现场可再试）
    fail = out["fail"]
    assert fail["calls"]["del"] == ["my-custom"], fail["calls"]["del"]
    assert fail["toasts"] and fail["toasts"][0]["ok"] is False, fail["toasts"]
    msg = fail["toasts"][0]["msg"]
    assert "删除失败" in msg, msg
    assert "来源被 2 个任务路由使用，请先改路由" in msg, f"没把后端错误显示出来：{msg}"
    assert "ask" in msg and "tldr" in msg, f"没把被引用的任务列出来：{msg}"
    assert fail["btn"]["disabled"] is False, "失败后按钮必须复位"
    assert fail["btn"]["textContent"] == "删除来源", fail["btn"]["textContent"]
    assert fail["loaded"] == 0, "失败后不应刷新表单（用户要能看到现场）"

    # 双击：在途期间第二次调用必须被忽略（只发一个请求、只弹一次确认）
    dbl = out["dbl"]
    assert dbl["calls"]["del"] == ["my-custom"], f"双击发了 {len(dbl['calls']['del'])} 个删除请求"
    assert len(dbl["calls"]["confirm"]) == 1, "双击弹了两次确认框"
    assert dbl["loaded"] == 1, "双击只应触发一次重拉"


# ---------------------------------------------------------------------------
# ⑨ 删除后「无来源」的空状态不能白屏（V51-403）
# ---------------------------------------------------------------------------

def test_empty_provider_state_tells_user_to_add_source():
    """删空/无来源时 UI 必须明确"先新增来源"，不允许白屏（列表区 + 表单区都要有文案）。"""
    src = _js()
    assert "还没有模型来源" in src and "新增来源" in src, "来源列表空态缺引导文案"
    # renderForm 的 provider 空态
    i = src.index("function renderForm(")
    assert "选一个来源" in src[i:i + 400], "表单空态缺引导文案"

