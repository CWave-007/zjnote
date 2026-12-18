"""R53 token 门自检：P1 后当前 CSS 应绿；构造破损 CSS 仍应红（门能力保留）。"""
from __future__ import annotations
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def test_token_gate_green_on_current_css():
    import r53_gate_token as G
    res = G.run()
    assert res["gate"] == "G-R53-01"
    assert res["ok"] is True, "P1 完成后当前 CSS 应通过 token 门"


def test_token_gate_red_on_broken_css(tmp_path, monkeypatch):
    """门仍能变红：缺 token 的合成 CSS 必须被拒（防止"永远绿"）。"""
    import r53_gate_token as G
    p = tmp_path / "app.css"
    p.write_text(":root{--bg:#F4F6F8}", encoding="utf-8")
    monkeypatch.setattr(G, "CSS", p)
    assert G.run()["ok"] is False


def test_token_gate_green_on_synthetic_css(tmp_path, monkeypatch):
    import r53_gate_token as G
    css = ":root{\n" + "\n".join(f"{k}:{v};" for k, v in G.NEW.items()) + "\n" + \
          "--panel:#FFFFFF; --hl:#FDE68A; --hl-weak:#FECACA; --side:250px;\n}\n" + \
          "@media (prefers-reduced-motion: reduce){ *{transition:none} }\n"
    p = tmp_path / "app.css"; p.write_text(css, encoding="utf-8")
    monkeypatch.setattr(G, "CSS", p)
    assert G.run()["ok"] is True
