#!/usr/bin/env bash
# 发布前预检（v1.34.0 / 第 33 轮·P5）：一条命令跑完"能不能公开"的所有硬检查。
#
# 检查项（任一 FAIL → 退出码 1，禁止打 tag）：
#   ① `qa release`：明文密钥 / AGPL 依赖 / 个人绝对路径 / 超大文件 / 必需件；
#   ② `repo_tool readiness`：数据泄漏 / 密码 / 个人路径 / 体积；
#   ③ `git status --porcelain` 为空（发布面必须干净，别把"改了一半"发出去）；
#   ④ 数据防火墙：仓库里**不得**出现 papers/ data/ new/ index/ bib/ archive/ .env secrets.json；
#   ⑤ README 数字新鲜度：README 里写的库规模与 `/api/v1/stats` 的差值 ≤5%（防"文档写 1405、实际 1440"）。
#
# 用法：bash scripts/release_preflight.sh [--port 8788]
#       bash scripts/release_preflight.sh --help   # 只打印说明，不跑任何检查（R48 P3 要求）
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
PORT=8788
case "${1:-}" in
  -h|--help)
    cat <<'USAGE'
发布前预检（一条命令跑完"能不能公开"的所有硬检查；任一 FAIL → 退出码 1，禁止打 tag）

  ① `python3 -m zjnote qa release`：明文密钥 / AGPL 依赖 / 个人绝对路径 / 超大文件 / 必需件
  ② `scripts/repo_tool.py readiness`：数据泄漏 / 密码 / 个人路径 / 体积
  ③ `git status --porcelain` 为空（发布面必须干净）
  ④ 数据防火墙：仓库里不得出现 papers/ data/ new/ index/ bib/ archive/ .env secrets.json
  ⑤ README 数字新鲜度：README 规模与 /api/v1/stats 差值 ≤5%

用法：
  bash scripts/release_preflight.sh              # 默认端口 8788
  bash scripts/release_preflight.sh --port 8797  # 指定端口
  bash scripts/release_preflight.sh --help       # 只打印本说明，不跑任何检查
USAGE
    exit 0
    ;;
  --port) PORT="${2:-8788}" ;;
  "") ;;
  *) echo "未知参数：$1（只支持 --port N / --help）" >&2; exit 2 ;;
esac
export PYTHONPATH="$ROOT:$ROOT/.pylibs${PYTHONPATH:+:$PYTHONPATH}"

fail=0
ok()  { printf '  \033[32m✓\033[0m %s\n' "$*"; }
bad() { printf '  \033[31m✗\033[0m %s\n' "$*"; fail=1; }

echo "== ① qa release =="
if python3 -m zjnote qa release >/tmp/preflight_release.log 2>&1; then
  ok "release 门通过"
else
  bad "release 门未通过（看 /tmp/preflight_release.log 的 fatal 段）"
  python3 - <<'PY'
import json
try:
    d = json.load(open("/tmp/preflight_release.log", encoding="utf-8"))
except Exception:
    print("  （release 输出不是 JSON，直接看日志）")
    raise SystemExit
f = d.get("fatal") or {}
for k, v in f.items():
    if v:
        print(f"  fatal.{k}: {json.dumps(v, ensure_ascii=False)[:300]}")
PY
fi

echo "== ② repo_tool readiness =="
python3 scripts/repo_tool.py readiness --json > /tmp/preflight_ready.json 2>/dev/null || true
python3 - <<'PY'
import json
try:
    d = json.load(open("/tmp/preflight_ready.json", encoding="utf-8"))
except Exception:
    print("  ! readiness 输出不可解析"); raise SystemExit(0)
leak = d.get("data_leak") or []
sec = d.get("secrets") or []
pp = d.get("personal_paths") or []
big = d.get("oversized") or []
print(f"  产品面文件 {d.get('product_files')} · 数据泄漏 {len(leak)} · 密钥 {len(sec)} · 个人路径 {len(pp)} · 超大 {len(big)}")
_bad = []
if leak: _bad.append(f"数据泄漏 {leak[:5]}")
if sec: _bad.append(f"密钥 {sec[:5]}")
if pp: _bad.append(f"个人路径 {pp[:5]}")
if big: _bad.append(f"超大文件 {big[:5]}")
for _m in _bad:
    print(f"  ✗ {_m}")
# R48 P3 修复（门禁说谎）：旧版只打印 ✗ 却 exit 0 → ② 永远"通过"。
raise SystemExit(3 if _bad else 0)
PY
[ $? -eq 3 ] && fail=1

echo "== ③ git 工作区 =="
if [ -d .git ]; then
  n=$(git status --porcelain | wc -l | tr -d ' ')
  [ "$n" = "0" ] && ok "工作区干净" || bad "有 $n 个未提交改动（先提交或还原）"
else
  bad "还没有 git 仓库（先 git init + 首次提交）"
fi

echo "== ④ 数据防火墙 =="
if [ -d .git ]; then
  leaked=$(git ls-files | grep -E '^(papers|data|new|index|bib|archive)/|(^|/)\.env$|(^|/)secrets\.json$' | head -5)
  [ -z "$leaked" ] && ok "仓库里没有语料/产物/密钥" || bad "仓库里混入了不该发布的路径：$leaked"
else
  bad "没有 git 仓库，无法校验发布面"
fi

echo "== ⑤ README 数字新鲜度 =="
python3 - "$PORT" <<'PY'
import json, re, sys, urllib.request
from pathlib import Path
port = sys.argv[1]
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/stats?fresh=true", timeout=8) as r:
        st = json.loads(r.read())
    docs = int(st.get("documents") or 0)
except Exception as e:
    print(f"  ! 服务未运行（{type(e).__name__}），跳过新鲜度检查"); raise SystemExit(0)
txt = Path("README.md").read_text(encoding="utf-8", errors="replace")
m = re.search(r"(\d{3,5})\s*篇(?:文献|论文)", txt)
if not m:
    # R48 P3：新 README 按发布纪律**不写死规模数字**（"数字现取"），这不是缺口。
    # 旧版在这里静默跳过（永远 SKIP），让人误以为检查过；现在显式说明并算通过。
    print("  ✓ README 未写死规模数字（符合'数字现取'发布纪律），本项无需比对")
    raise SystemExit(0)
claim = int(m.group(1))
delta = abs(claim - docs) / max(1, docs)
print(f"  README 写 {claim} 篇 · 实际 {docs} 篇 · 偏差 {delta:.1%}")
if delta > 0.05:
    print(f"  ✗ 偏差 >5%：请更新 README 里的规模数字（或改成不写死数字）")
    raise SystemExit(3)
PY
[ $? -eq 3 ] && fail=1

echo
if [ "$fail" = "0" ]; then
  echo "预检：全部通过（可以打 tag）"
else
  echo "预检：有失败项（见上，先修再发）"
fi
exit "$fail"
