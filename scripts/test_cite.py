#!/usr/bin/env python3
"""test_cite.py —— cite.py 三渲染器金标单测（B3 门）。

手造 1 期刊 + 1 会议 + 1 arXiv 预印本记录，比对 BibTeX / GB/T 7714 / IEEE 期望串。
用法：python3 test_cite.py   （全过退出 0，否则 1）
"""
import sys

import cite

# ---- 金标输入 ----------------------------------------------------------------

ARTICLE = {
    "id": "art1", "bibkey": "bi2023accurate",
    "title": "Accurate medium-range global weather forecasting with 3D neural networks",
    "authors": ["Kaifeng Bi", "Lingxi Xie", "Hengheng Zhang", "Xin Chen", "Xiaotao Gu", "Qi Tian"],
    "year": 2023, "venue": "Nature", "pub_type": "article",
    "volume": "619", "issue": "7970", "pages": "533-538",
    "publisher": "Springer", "doi": "10.1038/s41586-023-06185-3",
}

CONF = {
    "id": "conf1", "bibkey": "subramanian2024comprehensive",
    "title": "Comprehensive Performance Modeling and System Design Insights for Foundation Models",
    "authors": ["Shashank Subramanian", "Ermal Rrapaj", "Peter Harrington", "Smeet Chheda"],
    "year": 2024,
    "venue": "SC24-W: Workshops of the International Conference for High Performance Computing, Networking, Storage and Analysis",
    "pub_type": "inproceedings", "pages": "1380-1397",
    "publisher": "IEEE", "doi": "10.1109/scw63240.2024.00179",
}

PREPRINT = {
    "id": "2505.09764", "bibkey": "lei2025fast",
    "title": "FAST: An Efficient Scheduler for All-to-All GPU Communication",
    "authors": ["Yiran Lei", "Dongjoo Lee", "Liangyu Zhao", "Daniar Kurniawan"],
    "year": 2025, "venue": "arXiv preprint", "pub_type": "preprint",
    "arxiv": "10.48550/arXiv.2505.09764",
}

# ---- 金标期望 ----------------------------------------------------------------

EXPECT = {
    # BibTeX：@article/@inproceedings/@misc 分型正确，卷期页齐全
    ("bibtex", "article"): """@article{bi2023accurate,
  title = {Accurate medium-range global weather forecasting with 3D neural networks},
  author = {Kaifeng Bi and Lingxi Xie and Hengheng Zhang and Xin Chen and Xiaotao Gu and Qi Tian},
  year = {2023},
  journal = {Nature},
  volume = {619},
  number = {7970},
  pages = {533-538},
  publisher = {Springer},
  doi = {10.1038/s41586-023-06185-3}
}""",
    ("bibtex", "inproceedings"): """@inproceedings{subramanian2024comprehensive,
  title = {Comprehensive Performance Modeling and System Design Insights for Foundation Models},
  author = {Shashank Subramanian and Ermal Rrapaj and Peter Harrington and Smeet Chheda},
  year = {2024},
  booktitle = {SC24-W: Workshops of the International Conference for High Performance Computing, Networking, Storage and Analysis},
  pages = {1380-1397},
  publisher = {IEEE},
  doi = {10.1109/scw63240.2024.00179}
}""",
    ("bibtex", "preprint"): """@misc{lei2025fast,
  title = {FAST: An Efficient Scheduler for All-to-All GPU Communication},
  author = {Yiran Lei and Dongjoo Lee and Liangyu Zhao and Daniar Kurniawan},
  year = {2025},
  eprint = {2505.09764},
  archiveprefix = {arXiv},
  doi = {10.48550/arXiv.2505.09764},
  note = {arXiv preprint}
}""",
    # GB/T 7714：含 [J]/[C]/[EB/OL] 文献类型标识，卷（期）：页 完整
    ("gbt7714", "article"): "Bi K, Xie L, Zhang H, et al. Accurate medium-range global weather forecasting with 3D neural networks[J]. Nature, 2023, 619(7970): 533-538. DOI:10.1038/s41586-023-06185-3.",
    ("gbt7714", "inproceedings"): "Subramanian S, Rrapaj E, Harrington P, et al. Comprehensive Performance Modeling and System Design Insights for Foundation Models[C]//SC24-W: Workshops of the International Conference for High Performance Computing, Networking, Storage and Analysis. IEEE, 2024: 1380-1397. DOI:10.1109/scw63240.2024.00179.",
    ("gbt7714", "preprint"): "Lei Y, Lee D, Zhao L, et al. FAST: An Efficient Scheduler for All-to-All GPU Communication[EB/OL]. (2025). arXiv preprint arXiv:2505.09764.",
    # IEEE：Authors, "Title," Venue, vol. X, no. Y, pp. Z, Year.
    ("ieee", "article"): 'K. Bi, L. Xie, H. Zhang, et al., "Accurate medium-range global weather forecasting with 3D neural networks," Nature, vol. 619, no. 7970, pp. 533-538, 2023.',
    ("ieee", "inproceedings"): 'S. Subramanian, E. Rrapaj, P. Harrington, et al., "Comprehensive Performance Modeling and System Design Insights for Foundation Models," in SC24-W: Workshops of the International Conference for High Performance Computing, Networking, Storage and Analysis, pp. 1380-1397, 2024.',
    ("ieee", "preprint"): 'Y. Lei, D. Lee, L. Zhao, et al., "FAST: An Efficient Scheduler for All-to-All GPU Communication," arXiv preprint arXiv:2505.09764, 2025.',
}

CASES = {"article": ARTICLE, "inproceedings": CONF, "preprint": PREPRINT}


def main() -> int:
    fails = 0
    for (style, kind), want in EXPECT.items():
        got = getattr(cite, f"_render_{style}")(CASES[kind])
        if got != want:
            fails += 1
            print(f"✗ [{style}/{kind}] 不匹配")
            print("  期望:", want)
            print("  实际:", got)
        else:
            print(f"✓ [{style}/{kind}]")
    if fails:
        print(f"\n共 {fails} 处不匹配")
        return 1
    print("\n金标单测全部通过 ✅（3 记录 × 3 样式）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
