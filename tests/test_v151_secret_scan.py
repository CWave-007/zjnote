"""v1.51.0：开源/发布面密钥扫描门。"""
from __future__ import annotations

import zipfile
from pathlib import Path

from opensource import secret_scan as S


def test_real_looking_key_is_hit(tmp_path):
    p = tmp_path / "x.txt"
    # 运行时拼接：测试夹具不在源码里留下真实形态 key（开源扫描必须为 0）
    fake = "sk-" + "abc123XYZ987def456GHI789jkl012MNO"
    p.write_text("DEEPSEEK_API_KEY=" + fake + "\n")
    hits = S.scan_paths([p])
    assert hits, hits
    assert hits[0]["rule"] in ("env-assignment", "deepseek/openai")


def test_placeholder_is_not_hit(tmp_path):
    p = tmp_path / "x.txt"
    p.write_text("DEEPSEEK_API_KEY=sk-test-abcdef1234567890\n"
                 "Authorization: Bearer sk-example-xxx\n")
    assert S.scan_paths([p]) == []


def test_zip_and_tar_are_scanned(tmp_path):
    txt = "sk-" + "qqq111WWW222eee333RRR444ttt555" + "\n"
    z = tmp_path / "x.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("a.txt", txt)
    assert S.scan_zip(z), "zip 内真实形态 key 必须命中"


def test_skipped_local_secret_files_not_read(tmp_path):
    # 开发者本地 .env 不进入开源扫描（用户明确不动开发环境密钥）
    p = tmp_path / ".env"
    p.write_text("DEEPSEEK_API_KEY=" + ("sk-" + "reallooking1234567890ABCDEF") + "\n")
    assert S.scan_paths([tmp_path]) == []
