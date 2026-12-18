// 译文匹配（纯函数、无依赖，可在 Node 里单测）
//
// 为什么需要：版面重抽后 block_id 会变，按 id 硬匹配会**整块错位**——不是丢译文，而是
// 把邻居的译文贴到你头上。用户实测（2026-11-03，DDR5 p3）：题注卡里显示的是上一段正文的
// 中文（"动态镜像 MR-RAL 模型预测器…"），题注自己的中文跑到下一张卡上；配着图看就像
// "图与题注分家 / Fig.2 出现了两次"。
//
// 判据顺序：① id 命中 **且源文一致**（关键）→ ② 源文前缀命中 → ③ 同序号 **且源文一致**
//          → ④ 全表里源文最像的那个（≥0.55）→ ⑤ 都没有就返回 null（宁可不译，也不贴错）。
const norm = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]/g, "").slice(0, 24);

function srcOf(x) {
  if (!x) return "";
  const sents = (x.sentences && x.sentences.length)
    ? x.sentences.map((s) => s.source || "").join(" ").trim()
    : "";
  if (sents) return sents;
  // 版面块带 `text`，译文块带 `source`；**两边都可能是空白占位**（实测 `source: " "`），
  // 所以取"更长的那个"，而不是盲目优先 source（那会让所有块退化成空串 → 全部匹配失败）。
  const a = String(x.text || "").trim();
  const b = String(x.source || "").trim();
  return b.length > a.length ? b : a;
}

/** 字符二元组 Dice 相似度（中英混排都稳定；短文本也有可用判别力） */
function dice(a, b) {
  if (!a || !b) return 0;
  if (a === b) return 1;
  if (a.length < 2 || b.length < 2) return 0;
  const grams = (s) => {
    const m = new Map();
    for (let i = 0; i < s.length - 1; i++) {
      const g = s.slice(i, i + 2);
      m.set(g, (m.get(g) || 0) + 1);
    }
    return m;
  };
  const ma = grams(a);
  const mb = grams(b);
  let inter = 0;
  for (const [g, n] of ma) inter += Math.min(n, mb.get(g) || 0);
  return (2 * inter) / (a.length + b.length - 2);
}

function sim(a, b) {
  const x = norm(a);
  const y = norm(b);
  if (!x || !y) return 0;
  if (x === y) return 1;
  if (x.startsWith(y) || y.startsWith(x)) return 0.95;   // 重抽后行数变化，源文常是真前缀
  return dice(x, y);
}

export function makePicker(trBlocks) {
  const byId = new Map();
  const byPrefix = new Map();
  const list = trBlocks || [];
  for (const b of list) {
    if (b.block_id) byId.set(b.block_id, b);
    const k = norm(srcOf(b));
    if (k && !byPrefix.has(k)) byPrefix.set(k, b);
  }
  const hasText = (x) => !!x && (String(x.target || "").trim()
    || (x.sentences || []).some((s) => String(s.target || "").trim()));
  // v1.53.4：空源块（图卡/公式原图卡 text=""）不得按“同序号/兜底”贴邻块译文；
  // 必须源文非空且相似。
  const same = (x, want) => !!x && !!want && sim(srcOf(x), want) >= 0.55;

  return function pick(blocks, i, b) {
    const want = srcOf(b);
    const hit = byId.get(b.block_id);
    if (hasText(hit) && same(hit, want)) return hit;
    const pre = byPrefix.get(norm(want));
    if (hasText(pre)) return pre;
    const seq = list[i];
    if (hasText(seq) && same(seq, want)) return seq;
    let best = null;
    let bestS = 0;
    for (const x of list) {
      if (!hasText(x)) continue;
      const s = sim(srcOf(x), want);
      if (s > bestS) {
        bestS = s;
        best = x;
      }
    }
    if (best && bestS >= 0.55) return best;
    return null;
  };
}

export { sim as _sim };
