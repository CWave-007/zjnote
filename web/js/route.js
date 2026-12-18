// 任务路由的**单一口径**（v1.17.0，R16-③）
//
// 为什么需要它：设置页与问答页各自把"自己 DOM 里的值"当真相，保存时一次性写 profile/model/thinking
// 三个字段。于是出现实测过的双标签页事故：
//   ①设置页把 ask 改成 flash/low（服务端已生效）→ ②旧的问答页只改了"思考" → 它用**陈旧的**
//   profile/model 一起写入 → 设置页的改动被顶回去（用户看到的"伪变更"）。
//
// 现在的规则：
//   1. **字段级合并**：保存前先读服务端当前 ask 路由，只覆盖本次改动的字段；
//   2. **广播**：保存成功后写 localStorage 时间戳（跨标签页 `storage` 事件）+ 本页自定义事件；
//   3. **订阅**：两端收到广播后重读 `/api/v1/providers` 刷新控件（不触发保存）；
//   4. **护栏**：model ∉ profile.models 直接拒绝并提示（不再写坏配置）。

const ROUTE_EVENT = "zjnote:route";
const ROUTE_TS_KEY = "zjnote.route.ts";

export async function fetchAskRoute() {
  const d = await fetch("/api/v1/providers", { cache: "no-store" }).then((r) => r.json());
  const routes = d.routes || {};
  const ask = routes.ask || {};
  return { providers: d.profiles || [], ask, routes };
}

/** 保存 ask 路由的**若干字段**（只改传进来的键，其余保持服务端当前值）。 */
export async function saveAskFields(patch, { providers = null } = {}) {
  const cur = await fetchAskRoute();
  const next = { ...(cur.ask || {}) };
  for (const k of ["profile", "model", "thinking"]) {
    if (patch[k] !== undefined && patch[k] !== null && patch[k] !== "") next[k] = patch[k];
  }
  const provs = providers || cur.providers || [];
  const p = provs.find((x) => x.profile === next.profile);
  const models = (p && (p.models || [])) || [];
  if (!next.profile) throw new Error("请选择来源");
  if (!next.model) throw new Error("请选择模型");
  if (models.length && !models.includes(next.model)) {
    throw new Error(`模型 ${next.model} 不属于来源 ${next.profile}（该来源有 ${models.length} 个模型）`);
  }
  const r = await fetch("/api/v1/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ routes: { ask: { profile: next.profile, model: next.model,
                                            thinking: next.thinking || "off" } } }),
  }).then((x) => x.json());
  if (r && r.error) throw new Error(r.error);
  broadcastRoute();
  return next;
}

export function broadcastRoute() {
  try { localStorage.setItem(ROUTE_TS_KEY, String(Date.now())); } catch (e) { /* 忽略 */ }
  try { window.dispatchEvent(new CustomEvent(ROUTE_EVENT, { detail: Date.now() })); } catch (e) {}
}

/** 订阅路由变化（本页 + 其它标签页）。回调可能被多次触发，调用方需自己节流。 */
export function subscribeRoute(cb) {
  try {
    window.addEventListener(ROUTE_EVENT, () => cb("local"));
  } catch (e) { /* 忽略 */ }
  try {
    window.addEventListener("storage", (ev) => {
      if (ev && ev.key === ROUTE_TS_KEY) cb("storage");
    });
  } catch (e) { /* 忽略 */ }
}
