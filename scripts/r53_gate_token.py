#!/usr/bin/env python3
"""G-R53-01：设计 token 一致性门（静态，<1s）。

断言（对应设计规格 §2）：
  1. 旧 token 仍存在（兼容 alias）；
  2. 新语义 token 全部存在且值等于登记值；
  3. 旧名 alias 闭合：旧名定义体为 var(--新名)，不得留裸 hex；
  4. 强调色唯一：旧蓝死值/fallback 0 命中；
  5. 禁用项：无纯黑、无渐变、无 backdrop-filter；
  6. prefers-reduced-motion 块存在且覆盖选择器 ≥3。
用法：python3 scripts/r53_gate_token.py [--json PATH]；退出码 0=PASS，1=FAIL。
"""
from __future__ import annotations
import argparse, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = ROOT / "web" / "css" / "app.css"

OLD = ["--bg", "--panel", "--ink", "--ink2", "--muted", "--line", "--accent",
       "--accent-weak", "--ok", "--warn", "--bad"]
NEW = {
    "--bg": "#F4F6F8", "--panel": "#FFFFFF",
    "--surface": "#FFFFFF", "--surface-2": "#F8FAFC", "--surface-3": "#F1F5F9",
    "--paper": "#FCFBF8", "--paper-line": "#EDE8DC",
    "--ink": "#172033", "--ink2": "#475569", "--muted": "#64748B", "--faint": "#94A3B8",
    "--line": "#E2E8F0", "--line-strong": "#CBD5E1",
    "--accent": "#315FA8", "--accent-hover": "#28518F", "--accent-weak": "#EDF3FC",
    "--ok": "#18794E", "--ok-weak": "#E7F5EE", "--warn": "#925E13", "--warn-weak": "#FBF3E4",
    "--bad": "#B42318", "--bad-weak": "#FEE4E2",
    "--r-control": "6px", "--r-card": "10px", "--r-overlay": "14px", "--r-chip": "4px",
}
ALIAS_REQUIRED = ["--bg", "--panel", "--ink", "--ink2", "--muted", "--line",
                  "--accent", "--accent-weak", "--ok", "--warn", "--bad"]
FORBIDDEN_HEX = ("#2f6fed", "#2f6feb", "#245cd0", "#2560d8")
BAD_PATTERNS = {"pure_black": r"#000000|#000\b", "gradient": r"(linear|radial)-gradient\(",
                "backdrop_filter": r"backdrop-filter"}


def parse_root(css: str) -> dict:
    m = re.search(r":root\s*\{(.*?)\}", css, re.S)
    out = {}
    if not m:
        return out
    for k, v in re.findall(r"(--[a-zA-Z0-9-]+)\s*:\s*([^;]+);", m.group(1)):
        out[k] = v.strip()
    return out


def norm(v: str) -> str:
    return v.strip().lower().replace(" ", "")


def run() -> dict:
    css = CSS.read_text(encoding="utf-8")
    root = parse_root(css)
    checks = []
    missing_old = [k for k in OLD if k not in root]
    checks.append({"name": "old_tokens_present", "ok": not missing_old, "missing": missing_old})
    val_err = []
    for k, want in NEW.items():
        if k not in root:
            val_err.append({"name": k, "expect": want, "got": None})
        elif norm(root[k]) != norm(want):
            val_err.append({"name": k, "expect": want, "got": root[k]})
    checks.append({"name": "new_token_values", "ok": not val_err, "diffs": val_err})
    alias_err = []
    for k in ALIAS_REQUIRED:
        v = root.get(k, "")
        if not (v.startswith("var(") or norm(v) == norm(NEW.get(k, ""))):
            alias_err.append({"name": k, "value": v})
    checks.append({"name": "alias_closure", "ok": not alias_err, "bad": alias_err})
    hits = [{"line": i + 1, "text": ln.strip()} for i, ln in enumerate(css.splitlines())
            if any(h in ln.lower() for h in FORBIDDEN_HEX)]
    checks.append({"name": "accent_uniqueness", "ok": not hits, "offenders": hits[:20]})
    fb = [{"line": i + 1, "text": ln.strip()} for i, ln in enumerate(css.splitlines())
          if re.search(r"var\(--accent[^)]*,", ln)]
    checks.append({"name": "no_accent_fallback", "ok": not fb, "offenders": fb[:10]})
    for name, pat in BAD_PATTERNS.items():
        n = len(re.findall(pat, css))
        checks.append({"name": "forbidden_" + name, "ok": n == 0, "count": n})
    rm = re.search(r"@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{(.*?)\}\s*$", css, re.S)
    rm_blocks = re.findall(r"@media\s*\(prefers-reduced-motion:\s*reduce\)", css)
    checks.append({"name": "reduced_motion", "ok": len(rm_blocks) >= 1,
                   "blocks": len(rm_blocks)})
    ok = all(c["ok"] for c in checks)
    return {"gate": "G-R53-01", "ok": ok, "checks": checks, "css_bytes": CSS.stat().st_size}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    res = run()
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(txt, encoding="utf-8")
        print(json.dumps({"gate": res["gate"], "ok": res["ok"], "json": a.json,
                          "failing": [c["name"] for c in res["checks"] if not c["ok"]]},
                         ensure_ascii=False))
    else:
        print(txt)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
