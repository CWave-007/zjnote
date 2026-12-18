"""结构门（零 LLM 成本）：前端接线、API 契约、发布就绪。

为什么需要它：v0.1 曾发生"标签页切换整体失效"（CSS author 规则压过 UA 的 [hidden]）
与"前端调用的端点后端根本不存在"两类事故，都是零成本可测的。
本模块把这类检查做成可复跑的门，纳入 `zjnote qa web` / `zjnote qa all`。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from zjnote.config import Settings

WEB = Path(__file__).resolve().parent.parent.parent / "web"
RE_API = re.compile(r"""["'`]/(api/v1/[A-Za-z0-9_\-./{}$]*)(?:\?|\b)""")


def _strip_js_comments(text: str) -> str:
    """去掉 // 行注释与 /* */ 块注释：注释里举例的代码不该被当成真实调用（E35 的假阳性就来自这里）。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    out = []
    for line in text.split("\n"):
        cut = None
        i = 0
        while True:
            j = line.find("//", i)
            if j < 0:
                break
            if j > 0 and line[j - 1] == ":":      # http:// 这类不当注释
                i = j + 2
                continue
            cut = j
            break
        out.append(line if cut is None else line[:cut])
    return "\n".join(out)


def _w88_frontend_state_contract(src: str) -> list[str]:
    """W88（P1-3a）：前端「以页内序号为键的字典」契约——键必须带 page / 写前必须 docGen 守卫。

    历史（`.work/r48/analysis/p1-scan-b-contract-geom-state.md` §1 A1-A3）：B34/B35 只修了
    跨文档串数据，本轮发现**同文档跨页**仍会串：
      - `_figErr` 键 = 页内 fig_idx、`st.tblZh` 键 = 页内 block_id，翻页不清 → 同名块串提示/表头；
      - `_figZh` / `_figCache` 键 = 页码、无 docGen 守卫 → 换文档瞬间 in-flight 响应污染新文档。
    返回违规清单（空 = 通过）。做成纯函数，便于测试用「坏字符串」直接验证门可红。
    """
    code = _strip_js_comments(src)
    bad: list[str] = []

    # (1) `st.tblZh` 写入键必须带 page（block_id 是页内序号，每页 b0 起 → 跨页重号）。
    if "st.tblZh" in code:
        if re.search(r"st\.tblZh\[\s*blockId\s*\]", code):
            bad.append("st.tblZh 仍以裸 blockId 为键（页内序号跨页重号→串表头译文），应改 `${st.page}:${blockId}`")
        if "${st.page}:${blockId}" not in code:
            bad.append("st.tblZh 写入键未带 page 前缀（缺 `${st.page}:${blockId}`）")

    # (2) `_figErr` 键必须带 page（键 = 页内 fig_idx，每篇每页都从 0/1 起 → 翻页即重号）。
    if "_figErr" in code:
        if "_figErrKey" not in code or "${st.page}:${idx}" not in code:
            bad.append("_figErr 键未带 page（缺 `_figErrKey = (idx) => `${st.page}:${idx}``）")
        if re.search(r"_figErr\.(?:set|delete|has|get)\((?!_figErrKey\()", code):
            bad.append("_figErr 的 set/delete/has/get 未统一走 _figErrKey（键可能只有页内 idx，跨页串数据）")

    # (3) `_figZh` / `_figCache` 写入前必须有 docGen 守卫（换文档瞬间 in-flight 响应写进新文档）。
    if "_figZh" in code or "_figCache" in code:
        if "const _docAt = st.docGen" not in code:
            bad.append("_figZh/_figCache 写入路径缺 `const _docAt = st.docGen`（换文档时 in-flight 响应会写进新文档）")
        if "if (_docAt !== st.docGen)" not in code:
            bad.append("_figZh/_figCache 写入路径缺 docGen 守卫 `if (_docAt !== st.docGen) return`")
    return bad


def _py_code_only(src: str) -> str:
    """只保留 Python **代码骨架**：注释与字符串字面量内容抹成空格（位置/newline 保持不变）。

    为什么不能裸 grep：W62 要判"任务体里用的是启动快照还是当前配置"，而 `app.py` 里大量
    注释/文档串在**引用旧实现**（`# 旧实现直接用 ... s ...`、示例 `jobs.submit("x", llm)`），
    裸 grep 既会假红（注释举例）也会假绿（注释里写了 `_live()` 被当真实调用）。
    位置保持等长 → 调用点偏移与原文一致，便于回溯。
    tokenize 不通过（测试用的坏片段）时退回"只删整行注释"。
    """
    import io
    import tokenize as _tk
    try:
        toks = list(_tk.generate_tokens(io.StringIO(src).readline))
    except (SyntaxError, IndentationError, _tk.TokenError, ValueError):
        return re.sub(r"(?m)^[ \t]*#.*$", "", src)
    buf = [list(line) for line in src.splitlines(keepends=True)]

    def _blank(srow: int, scol: int, erow: int, ecol: int) -> None:
        for r in range(srow, erow + 1):
            if r - 1 >= len(buf):
                continue
            line = buf[r - 1]
            c0 = scol if r == srow else 0
            c1 = ecol if r == erow else len(line)
            for c in range(c0, min(c1, len(line))):
                if line[c] not in "\r\n":
                    line[c] = " "

    for t in toks:
        if t.type in (_tk.COMMENT, _tk.STRING):
            _blank(t.start[0], t.start[1], t.end[0], t.end[1])
    return "".join("".join(x) for x in buf)


def _split_call_args(text: str) -> list[str]:
    """按**顶层**逗号切实参（括号/引号里的逗号不切）。"""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < len(text):
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    if "".join(buf).strip():
        parts.append("".join(buf))
    return parts


def _iter_calls(code: str, func_re: str):
    """产出 `func_re(...)` 的 **(调用点偏移, 顶层实参文本列表)**；括号配平（字符串感知）。"""
    pat = re.compile(rf"(?<![\w.])(?:{func_re})\s*\(")
    for m in pat.finditer(code):
        start = m.end()
        i, depth, quote = start, 1, ""
        while i < len(code) and depth:
            ch = code[i]
            if quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote:
                    quote = ""
            elif ch in "\"'":
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            i += 1
        if depth == 0:
            yield m.start(), _split_call_args(code[start:i - 1])


def _nearest_def_body(code: str, name: str, before: int) -> str | None:
    """取 `before` 之前**最近**那个 `def name(...)` 的函数体文本（缩进判界）。

    为什么按"最近的前一个"找：`_run` 在 app.py 里有 5 个同名嵌套函数，按第一个匹配会解析到
    完全无关的那个（如 `_refresh_slices._run`）→ 假红。Python 同作用域先定义后引用，所以
    提交点之前最近的那个才是被提交的任务函数。
    """
    lines = code.splitlines()
    best: tuple[int, int] | None = None
    for m in re.finditer(rf"(?m)^([ \t]*)def\s+{re.escape(name)}\s*\(", code):
        if m.start() >= before:
            continue
        best = (m.start(), len(m.group(1)))
    if best is None:
        return None
    start_line = code.count("\n", 0, best[0])
    base = best[1]
    body: list[str] = []
    for ln in lines[start_line + 1:]:
        if not ln.strip():
            body.append(ln)
            continue
        if len(ln) - len(ln.lstrip()) <= base:
            break
        body.append(ln)
    return "\n".join(body)


# W62 的"长任务入口"清单：这些函数**以传入的 settings 决定模型/路由**，拿到启动快照就是
# v1.24.0 那个病灶。分析文档（`.work/r48/analysis/p1-scan-b-contract-geom-state.md` C1-C3）
# 点名要覆盖 `merge.propose` / `merge.apply` / `triggers.analyze` / `LLM`；其余是同类入口，
# 一并纳入（宁可多拦一个真入口，也不要再留一个假绿口子）。
_W62_LONG_TASK_FNS = (
    "merge.propose", "merge.apply", "triggers.analyze",
    "LLM", "rank.run_daily",
    "compile_mod.compile_slice", "compare_mod.generate_candidates",
    "batch_mod.run", "notes_gen.generate_note",
)


def _w62_live_settings(src: str) -> list[str]:
    """W62（v1.24.0 R23-A；第 48 轮 P1-3b 扩判据）：**长任务必须用"当前配置"**，不许用启动快照。

    历史事故：`create_app()` 里 `s = load_settings()` 是进程启动快照，用户设置页改了路由后，
    7 处长任务仍用旧模型（版本元数据也写旧 profile/model）。第一版门只查字面 `LLM(s)` +
    `def job()/def run()` 首行，于是 `jobs.submit(... lambda: merge.propose(s, slug))` 这类
    **lambda 快照**整类漏网（第 48 轮 P1 扫描 C1/C2 就是它），且 `"def run(():",` 是 typo 永不匹配。

    现判据（`src` = `zjnote/api/app.py` 源码；返回违规清单，空 = 通过）：
      ① 全文件：`LLM(s)` = 用启动快照建模型客户端 → 红（`LLM(settings)` 多为函数形参，
        只在 ②a 里按"任务体传快照"拦，避免对 `_llm_preflight(settings, …)` 假红）；
      ② 对**每一处** jobs 相关 `.submit(...)`（含 `jobs_mod.submit` / `_jobs_boot.submit`）：
         a) 任务体把 `s`/`settings` 传给 `_W62_LONG_TASK_FNS` 里的入口 → 红；
         b) 任务体必须能读到"当前配置"：出现 `_live()`，或引用 `x = _live()` 得到的变量
            （请求时取一次也算"当前"：排队前刚读的配置，例外见报告"残余盲区"）；
            提交的是具名函数时，解析其 `def` 体再判。
    `jobs.submit` 一处都扫不到也判红（解析失败 = 门禁不成立，不许假绿）。
    """
    code = _py_code_only(src)
    bad: list[str] = []

    if not code.strip():
        return ["W62 读不到 app.py 源码（门禁不成立）"]

    # ① 进程启动快照直接建模型（v1.24.0 的原始病灶，继续全文件拦）。
    #    只拦 `LLM(s)`：`s` 是 `create_app` 闭包里的**唯一**启动快照名；`LLM(settings)` 里的
    #    `settings` 多为**函数形参**（如 `_llm_preflight(settings, …)`，调用方传的是当前配置），
    #    全文件拦会假红。任务体里传 `settings` 的情况由 ②a（LLM 在长任务入口清单里）兜住。
    for m in re.finditer(r"(?<![\w.])LLM\s*\(\s*s\s*[,)]", code):
        bad.append("app.py 仍有 `LLM(s)`（启动快照建模型 → 改路由不生效），应为 LLM(_live())")

    # ② "当前配置"变量：x = _live()（请求时取一次同样算当前配置；任务体内再取更稳）
    live_names = sorted(set(re.findall(r"([A-Za-z_]\w*)\s*=\s*_live\(", code)))
    live_ref = (re.compile("|".join(rf"(?<![\w.]){re.escape(n)}\b" for n in live_names))
                if live_names else None)

    def _reads_live(text: str) -> bool:
        return "_live(" in text or bool(live_ref and live_ref.search(text))

    def _scan_body(body: str, where: str, snippet_src: str) -> None:
        for fn in _W62_LONG_TASK_FNS:
            for _pos, _args in _iter_calls(body, re.escape(fn)):
                _all_args = ",".join(_args)
                _m = re.search(r"(?<![\w.])(?:s|settings)(?![\w])", _all_args)
                if _m:
                    bad.append(f"{where}：任务体把启动快照 `{_m.group(0)}` 传给了 {fn}()"
                               f"（长任务改路由/改配置不生效，应用 `_live()` 的结果）")
        if not _reads_live(body):
            snippet = " ".join(snippet_src.strip().split())[:60]
            bad.append(f"{where}：任务体没取当前配置（缺 `cur = _live()`），"
                       f"实际任务体：{snippet}")

    n = 0
    for pos, args in _iter_calls(code, r"[\w]*jobs[\w]*\.submit"):
        n += 1
        where = f"jobs.submit 第 {n} 处"
        if len(args) < 2:
            bad.append(f"{where}：解析不出任务函数（jobs.submit 至少要 名字 + 任务体）")
            continue
        body = args[1].strip()
        if re.fullmatch(r"[A-Za-z_]\w*", body):
            db = _nearest_def_body(code, body, pos)
            if db is None:
                bad.append(f"{where}：提交的具名任务 `{body}` 找不到 def（无法断言它用当前配置）")
            else:
                _scan_body(db, f"{where}（{body}()）", db)
        else:
            _scan_body(body, where, body)
    if n == 0:
        bad.append("app.py 里一处 jobs.submit 都没解析到（W62 解析失败，门禁不成立）")
    return bad


def check_web(settings: Settings) -> dict:
    checks: list[dict] = []
    failures: list[str] = []

    index = WEB / "index.html"
    app = WEB / "js" / "app.js"
    if not index.exists():
        return {"gate": "web", "pass": False, "failures": [f"缺 {index}"], "checks": []}
    html = index.read_text(encoding="utf-8")

    # 1) 导航 ↔ 视图 一一对应
    nav = set(re.findall(r'data-view="([^"]+)"', html))
    views = set(re.findall(r'id="view-([^"]+)"', html))
    checks.append({"check": "nav↔view", "detail": f"nav={sorted(nav)} view={sorted(views)}"})
    if nav != views:
        failures.append(f"导航与视图不匹配：仅导航 {sorted(nav - views)}，仅视图 {sorted(views - nav)}")

    # 1b) v1.28.0（R27-⑨）：**任务条不许再有"轮询 N 次后永久早退"**。
    # 事故：`if (taskPolls++ > 120) { scheduleTasks(60000); return; }` —— 计数永不重置，
    # 越过 120 之后每次醒来都立刻 return（不 fetch、不更新 DOM），任务条**永久冻结**在
    # 最后一次文本上（用户实测："任务中止后顶部栏卡住『1 个后台任务 · outline:…』"，
    # 而服务端那条任务其实早就 done）。这是纯前端状态机缺陷，浏览器门很难复现
    # （要等 120 次轮询 ≈ 1 小时），所以放在结构门做**静态不变量**。
    _app_src = app.read_text(encoding="utf-8") if app.exists() else ""
    # 只查**代码**，不查注释（注释里会引用旧实现，第一版误报过）
    _code_lines = [ln for ln in _app_src.splitlines()
                   if not ln.strip().startswith(("//", "*", "/*"))]
    _taskpolls = "taskPolls" in "\n".join(_code_lines)
    if _taskpolls:
        failures.append("app.js 里又出现了 taskPolls 计数（会造成任务条永久冻结，见 R27-⑨）")
    checks.append({"check": "taskbar-no-freeze",
                   "detail": "代码中已无 taskPolls" if not _taskpolls else "发现 taskPolls"})

    # 2) app.js 里 import 的模块都存在
    if app.exists():
        src = app.read_text(encoding="utf-8")
        for m in re.findall(r'from\s+"\./([A-Za-z0-9_]+)\.js"', src):
            if not (WEB / "js" / f"{m}.js").exists():
                failures.append(f"app.js 引用了不存在的模块 {m}.js")
        checks.append({"check": "modules", "detail": "见 failures"})

    # 3) 前端调的每个 /api/v1 路径都在 OpenAPI 里
    #    api.js 用 BASE + "相对路径" 的写法，所以既要认字面 /api/v1，也要认 req("/x") 的组合
    api_paths, api_err = _openapi_paths()
    called: set[str] = set()
    double_prefix: list[str] = []
    for js in sorted((WEB / "js").rglob("*.js")):
        text = js.read_text(encoding="utf-8")
        for m in RE_API.findall(text):
            pp = m.rstrip("/")
            if pp:
                called.add(pp if pp.startswith("/") else "/" + pp)
        for m in re.findall(r'req\(\s*[`"\']([^`"\']+)', _strip_js_comments(text)):
            path = m.split("?")[0].split("${")[0].rstrip("/")
            if not path.startswith("/"):
                continue
            if path.startswith("/api/v1"):
                # 撤回上一轮的"去重"：req() 内部已经拼了 BASE=/api/v1（web/js/api.js:6,12），
                # 再传 /api/v1/... 实际会打到 /api/v1/api/v1/... → 404。
                # 上一轮我把这里改成"去重"，等于把真 bug 从门禁里抹掉（E35），现在必须报红。
                double_prefix.append(f"{js.name}: req(\"{path}\")")
            called.add("/api/v1" + path)
    called = {c for c in called if c.count("/") >= 3}
    checks.append({"check": "api-contract", "detail": f"前端调用 {len(called)} 个端点"
                                                     + (f"（OpenAPI 读取失败：{api_err}）" if api_err else "")})
    if double_prefix:
        failures.append(f"req() 传入了已带 /api/v1 前缀的路径（会打成双前缀 404）：{double_prefix[:4]}")
    if api_err:
        # 量不到即红：OpenAPI 取不到时不能把"读不到"伪装成"端点不存在"
        failures.append(f"无法读取 OpenAPI 路由表（{api_err}），API 契约检查不成立")
    else:
        missing = sorted({c for c in called if not _match_path(c, api_paths)})
        if missing:
            failures.append(f"前端调用了不存在的端点：{missing[:6]}")

    # 3b) W11（v1.10.0）：api.<member>( 必须在 api 对象字面量里存在
    #     历史事故：ask.js 调 api.askAsync(...)，而 askAsync 只是模块级导出 → 运行期 TypeError，
    #     界面把异常伪装成"模型不可用"（E35）。这类"按钮一按就炸"必须静态可测。
    api_members, api_members_err = _api_object_members()
    bad_members: list[str] = []
    if api_members_err:
        failures.append(f"无法解析 web/js/api.js 的 api 对象（{api_members_err}），JS-API 契约检查不成立")
    else:
        for js in sorted((WEB / "js").rglob("*.js")):
            text = js.read_text(encoding="utf-8")
            for m in re.findall(r"\bapi\.([A-Za-z_$][\w$]*)\s*\(", text):
                if m not in api_members:
                    bad_members.append(f"{js.name}: api.{m}()")
        checks.append({"check": "js-api-contract",
                       "detail": f"api 对象成员 {len(api_members)} 个；越界调用 {len(set(bad_members))} 处"})
        if bad_members:
            failures.append(f"调用了 api 对象上不存在的成员：{sorted(set(bad_members))[:5]}")

    # 3b2) W61（v1.23.0，R22-①）：**"用了 util 导出却没 import"必须静态报红**。
    #
    # 历史事故（用户实测）：`reader/rail.js` 只 import 了 `esc`，诊断分支里裸调 `toast(...)`；
    # 而 `index.html` 有 `<div id="toast">` → 浏览器给同名**全局变量**（那个 DIV）→
    # 调用它就是 `TypeError: toast is not a function`，直接把全局报错栏点亮。
    # 这类错误的共同点：**运行期才炸、且藏在低频分支里**。所以必须有静态门：
    # 凡"util.js 导出的名字被调用、但该模块既没 import 也没本地定义"→ 判红。
    util_exports = _util_exports()
    missing_imports: list[str] = []
    implicit_globals: list[str] = []
    if not util_exports:
        failures.append("无法解析 web/js/util.js 的导出名，util 导入门禁不成立")
    else:
        for js in sorted((WEB / "js").rglob("*.js")):
            if js.name == "util.js":
                continue
            text = js.read_text(encoding="utf-8")
            code = _strip_js_comments(text)
            imported: set[str] = set()
            for m in re.finditer(r'import\s*\{([^}]*)\}\s*from\s*"[^"]*util\.js"', text):
                imported |= {x.strip().split(" as ")[-1].strip() for x in m.group(1).split(",") if x.strip()}
            local = set(re.findall(
                r"\b(?:function|const|let|var)\s+([A-Za-z_$][\w$]*)", code))
            for name in sorted(util_exports - imported - local):
                if re.search(rf"(?<![\w.$]){re.escape(name)}\s*\(", code):
                    line = code.splitlines().index(
                        next(ln for ln in code.splitlines()
                             if re.search(rf"(?<![\w.$]){re.escape(name)}\s*\(", ln))) + 1
                    missing_imports.append(f"{js.relative_to(WEB)}:{line} → {name}()")
                    # 同时提示：这个名字在页面里是不是被某个 id 抢成了全局变量
                    if f'id="{name}"' in (WEB / "index.html").read_text(encoding="utf-8"):
                        implicit_globals.append(f"{name}（<div id=\"{name}\"> 会让它变成全局 DOM 对象）")
    checks.append({"check": "util-imports",
                   "detail": f"util 导出 {len(util_exports)} 个；未导入即调用 {len(missing_imports)} 处"})
    if missing_imports:
        failures.append(f"调用了 util 导出但没 import（运行期必炸）：{missing_imports[:4]}"
                        + (f"；且这些名字被 HTML id 抢成全局：{implicit_globals[:3]}" if implicit_globals else ""))

    # 3b3) W62（v1.24.0，R23-A；第 48 轮 P1-3b 扩判据）：**长任务必须用"当前配置"**，不许用启动快照。
    #
    # 历史事故（用户实测）：在设置里把 `survey_compile` 换成南湖 Kimi-K3，编译却仍用 deepseek-flash，
    # 连版本元数据都写着旧 profile/model。根因：`create_app()` 里 `s = load_settings()` 是**进程启动快照**，
    # 而 7 处长任务（翻译×4、图内文字、综述编译、大纲、导入）都用 `LLM(s)`。
    # 第一版门只查字面 `LLM(s)` + `def job()/def run()` 首行 ⇒ `lambda: merge.propose(s, slug)`
    # 这类**lambda 快照**整类漏网（第 48 轮 P1 扫描 C1/C2），且 `"def run(():",` 是 typo 永不匹配。
    # 现判据收进纯函数 `_w62_live_settings`（见其 docstring），便于用坏字符串单测证明"门可红"。
    try:
        _app_src = (WEB.parent / "zjnote" / "api" / "app.py").read_text(encoding="utf-8")
    except OSError:
        _app_src = ""
    _bad_live: list[str] = _w62_live_settings(_app_src) if _app_src else [
        "W62 读不到 zjnote/api/app.py，无法校验'长任务用当前配置'"]
    checks.append({"check": "live-settings",
                   "detail": f"长任务用当前配置：违规 {len(_bad_live)} 处"})
    if _bad_live:
        failures.append(f"W62 长任务仍可能用进程启动快照（改路由不生效）：{_bad_live[:3]}")

    # 3b4) W88（P1-3a）：前端状态键契约——以页内序号为键的字典必须带 page 前缀 / 写前 docGen 守卫。
    #  历史：B34/B35 只修了跨文档串数据，同文档跨页仍会串（`_figErr`/`st.tblZh` 键=页内序号且翻页不清；
    #  `_figZh`/`_figCache` 键=页码但无 docGen 守卫）。纯函数见 `_w88_frontend_state_contract`。
    _w88_bad: list[str] = []
    _w88_files = 0
    for _js in sorted((WEB / "js").rglob("*.js")):
        try:
            _txt = _js.read_text(encoding="utf-8")
        except OSError:
            continue
        if not any(_k in _txt for _k in ("st.tblZh", "_figErr", "_figZh", "_figCache")):
            continue
        _w88_files += 1
        _w88_bad.extend(f"{_js.name}: {v}" for v in _w88_frontend_state_contract(_txt))
    checks.append({"check": "frontend-state-keys",
                   "detail": f"检查 {_w88_files} 个含状态键的 JS 文件；违规 {len(_w88_bad)} 处"})
    if _w88_bad:
        failures.append(f"W88 前端状态键契约违规：{_w88_bad[:4]}")


    # 3c) W14b（v1.11.0）：阅读器文案不得再出现"逐句"（v1.9.0 已取消句级翻译）
    stale_words = []
    for f in (WEB / "index.html", *(WEB / "js").rglob("*.js")):
        try:
            txt = f.read_text(encoding="utf-8")
        except OSError:
            continue
        for m in re.finditer(r"[^\n]*逐句[^\n]*", txt):
            line = m.group(0)
            stripped = line.strip()
            # 注释里的历史说明不算（代码注释解释"为什么取消句级"是合理的）；
            # 只拦**用户可见**的文案：HTML 文本节点 / JS 里会写进 DOM 的字符串
            if stripped.startswith(("//", "*", "/*", "*/")):
                continue
            if any(k in line for k in ("已取消", "v1.9", "历史", "不再")):
                continue
            stale_words.append(f"{f.name}: {line.strip()[:48]}")
    checks.append({"check": "wording", "detail": f"残留「逐句」{len(stale_words)} 处"})
    if stale_words:
        failures.append(f"文案仍是旧口径（应改「逐段」）：{stale_words[:3]}")

    # 4) 关键 DOM id 在 HTML 中存在（防止 JS 选择器写错）
    #    排除 JS 自己动态注入的 id（模板字符串里 id="x"）
    ids_needed, dynamic = set(), set()
    for js in sorted((WEB / "js").rglob("*.js")):
        text = js.read_text(encoding="utf-8")
        ids_needed |= set(re.findall(r'\$\("#([A-Za-z0-9_\-]+)"\)', text))
        dynamic |= set(re.findall(r'id="([A-Za-z0-9_\-]+)"', text))
    html_ids = set(re.findall(r'id="([^"]+)"', html)) | dynamic
    missing_ids = sorted(ids_needed - html_ids)
    checks.append({"check": "dom-ids", "detail": f"{len(ids_needed)} 个选择器"})
    if missing_ids:
        failures.append(f"JS 选择了 HTML 里不存在的 id：{missing_ids[:8]}")

    # 5) [hidden] 守卫（v0.1 事故 E14 的回归门）
    css = (WEB / "css" / "app.css").read_text(encoding="utf-8") if (WEB / "css" / "app.css").exists() else ""
    if "hidden" not in css and "[hidden]" not in css:
        # 本版用 .view.active 控制显隐，只要没有 author display 规则压过 hidden 即可
        pass
    if re.search(r"\.view\{[^}]*display\s*:\s*flex", css) and "[hidden]" not in css:
        failures.append("CSS 用 .view 覆盖了 display，但缺 [hidden]{display:none} 守卫")

    ok = not failures
    return {"gate": "web", "pass": ok, "checks": checks, "failures": failures}


def _util_exports() -> set[str]:
    """解析 `web/js/util.js` 的导出名（named export）。"""
    f = WEB / "js" / "util.js"
    try:
        text = f.read_text(encoding="utf-8")
    except OSError:
        return set()
    names: set[str] = set()
    for m in re.finditer(r"export\s+(?:async\s+)?(?:function|const|let|var)\s+([A-Za-z_$][\w$]*)",
                         text):
        names.add(m.group(1))
    for m in re.finditer(r"export\s*\{([^}]*)\}", text):
        names |= {x.strip().split(" as ")[-1].strip() for x in m.group(1).split(",") if x.strip()}
    return names


def _api_object_members() -> tuple[set[str], str]:
    """解析 web/js/api.js 里 `export const api = { ... }` 的成员名（键名或 `键: 值` 形式的键）。"""
    p = WEB / "js" / "api.js"
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        return set(), str(exc)
    start = text.find("export const api")
    if start < 0:
        return set(), "没找到 `export const api`"
    brace = text.find("{", start)
    if brace < 0:
        return set(), "没找到 api 对象字面量"
    depth, i, body = 0, brace, []
    while i < len(text):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                break
        body.append(ch)
        i += 1
    raw = "".join(body)
    members = set(re.findall(r"(?:^|[,{\s])([A-Za-z_$][\w$]*)\s*(?::|\(|,)", raw))
    return members, ""


def _openapi_paths() -> tuple[set[str], str]:
    """返回 (路径集合, 错误文本)。错误必须外传：空集合会被误读成"所有端点都不存在"。"""
    try:
        from zjnote.api.app import create_app
        from zjnote.config import load_settings
        spec = create_app(load_settings()).openapi()
        return set((spec.get("paths") or {}).keys()), ""
    except Exception as exc:  # noqa: BLE001 —— 环境缺依赖/CDN 都要能报出来
        return set(), f"{type(exc).__name__}: {exc}"[:160]


def _match_path(called: str, paths: set[str]) -> bool:
    if called in paths:
        return True
    # 带路径参数：/api/v1/cache/{key} 这类前缀匹配
    for p in paths:
        pre = p.split("{")[0]
        if pre and called.startswith(pre):
            return True
    # query-only 端点：/api/v1/cache?task=... → /api/v1/cache
    return called in {p.split("?")[0] for p in paths}


def write_report(settings: Settings, payload: dict) -> Path:
    import time
    d = settings.library_root / "notes" / "reports" / "qa"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{time.strftime('%Y-%m-%d')}-web.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return p

if __name__ == "__main__":
    from zjnote.config import load_settings
    import json as _json
    print(_json.dumps(check_web(load_settings()), ensure_ascii=False)[:400])
