#!/usr/bin/env python3
"""ask.py —— 带出处的 RAG 问答（BM25 召回 + LLM 生成）。

流程：query → search.search(BM25) 召回 top-k chunks → 拼提示词 → LLM 生成
     → 强制附出处（source_path+页+区间）；无检索命中则拒绝回答。

嵌入不可用（P4 门失败），故无向量融合，仅 BM25 召回（§8 M2 降级路径）。

用法：
  python3 ask.py "硅光调制器的最新进展是什么？" [--limit 5] [--json]

规范真源：docs/2026-10-14-知识库架构规范.md §8、§11。v1.0 冻结。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request

import common
import search as search_mod

# LLM 用于生成答案的模型（走同一网关 chat 接口）
CHAT_MODEL = "DeepSeek-V4-Flash"

SYSTEM_PROMPT = (
    "你是本地科研知识库的问答助手。你只能基于用户提供的检索片段作答，"
    "不得编造片段之外的事实。每个关键论断必须标注片段编号（如 [1][2]）。"
    "如果片段不足以回答，明确说“知识库中没有足够依据”，不要猜测。"
)


def llm_chat(messages: list[dict], model: str = CHAT_MODEL, timeout: int = 120) -> str:
    """调用网关 chat completions。返回 assistant 文本。"""
    cfg = common.gateway_config()
    url = cfg["base"].rstrip("/") + "/chat/completions"
    payload = json.dumps({"model": model, "messages": messages}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    req.add_header("Authorization", "Bearer " + cfg["key"])
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d["choices"][0]["message"]["content"]


def build_context(chunks: list[dict]) -> str:
    """把检索片段拼成上下文，编号 [n]。"""
    parts = []
    for i, ch in enumerate(chunks, start=1):
        src = ch["source_path"]
        if ch["page"]:
            pos = f"第{ch['page']}页, 字符{ch['char_start']}-{ch['char_end']}"
        else:
            pos = f"字符{ch['char_start']}-{ch['char_end']}"
        parts.append(f"[{i}] 出处:{src}({pos})\n{ch['text']}")
        # 保留出处元数据供最终输出使用
    return "\n\n".join(parts)


def answer(query: str, limit: int = 5, conn=None, model: str = CHAT_MODEL) -> dict:
    """RAG 问答。返回 {'answer','chunks','refused'}。"""
    chunks = search_mod.search(query, limit, conn)
    if not chunks:
        return {"answer": "知识库中没有与问题相关的条目，无法回答。", "chunks": [], "refused": True}

    context = build_context(chunks)
    user_prompt = (
        f"问题：{query}\n\n"
        f"以下是知识库检索到的片段：\n{context}\n\n"
        f"请基于以上片段回答，并标注引用编号。"
    )
    text = llm_chat(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        model=model,
    )
    return {"answer": text, "chunks": chunks, "refused": False}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="带出处的 RAG 问答")
    p.add_argument("query", help="问题")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--model", default=CHAT_MODEL)
    p.add_argument("--json", action="store_true", help="JSON 输出")
    args = p.parse_args(argv)

    try:
        result = answer(args.query, args.limit, model=args.model)
    except Exception as e:
        print(f"回答失败: {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result["answer"])
        print("-" * 60)
        if result["chunks"]:
            print("引用片段：")
            for ch in result["chunks"]:
                src = ch["source_path"]
                pos = f"p{ch['page']}" if ch["page"] else f"offset {ch['char_start']}"
                print(f"  · {src} ({pos})")
    return 0


if __name__ == "__main__":
    sys.exit(main())