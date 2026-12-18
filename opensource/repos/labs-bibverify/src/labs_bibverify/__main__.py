"""labs_bibverify 命令行入口：仅提供 `--selftest`（不联网、不写库）。"""
from __future__ import annotations

import sys

from labs_bibverify import __version__


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in ("--selftest", "-s"):
        print("用法: python -m labs_bibverify --selftest")
        return 2
    print(f"labs_bibverify {__version__} 自检")
    from labs_bibverify import bibverify as BV, titlefix as TF
    xml = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title>'
           '<summary>S</summary><author><name>N</name></author>'
           '<published>2024-05-17T00:00:00Z</published></entry></feed>')
    from labs_bibverify import arxivmeta as AM
    r = AM.parse_arxiv_api(xml)
    print(f"  arXiv 解析={r.get('title')!r} 年份={r.get('year')} DOI 语法={BV.doi_syntax_ok('10.1/x')}")
    assert r.get("title") == "T" and r.get("year") == 2024
    assert TF.looks_garbled("E S O L L M") is True
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
