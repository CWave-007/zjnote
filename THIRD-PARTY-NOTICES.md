# THIRD-PARTY-NOTICES — zjnote 离线包

- 生成时间：2026-12-18T00:19:18
- 离线包版本：v1.54.0　主程序版本：1.54.0
- 覆盖内容：39 个随包 Python 轮子 + 3 个非轮子组件（PDF.js / VC++ 运行库 / 嵌入式 CPython）
- 信息来源：随包轮子的 `dist-info/METADATA`（PEP 566）与轮内许可文件。**构建过程不联网**：许可标识与文本都从随包的轮子字节里取；取不到的如实标为未知（见 §4），不按上游惯例推断。
- 许可文本：本文件同级的 `licenses/<发行名>-<版本>/`（轮内许可文件**原样字节**复制）；`deps/` 下是安装后的同一批文件。
- 组合分发许可：**AGPL-3.0-or-later**（v1.53.0 L1-B；主程序原创代码另见 MIT `LICENSE`；阅读器/PyMuPDF 组合按 AGPL；见包根 `LICENSE-AGPL-3.0-or-later.txt` / `NOTICE`）。

## 1. Python 轮子

| 发行名 | 版本 | 许可 | 许可文本路径 | 许可标识来源 |
|---|---|---|---|---|
| annotated-doc | 0.0.7 | MIT | `licenses/annotated-doc-0.0.7/` | License-Expression |
| annotated-types | 0.8.0 | MIT | `licenses/annotated-types-0.8.0/` | License-Expression |
| anyio | 4.16.0 | MIT | `licenses/anyio-4.16.0/` | License-Expression |
| certifi | 2026.11.20 | MPL-2.0 | `licenses/certifi-2026.11.20/` | License |
| cffi | 2.1.1 | MIT-0 | `licenses/cffi-2.1.1/` | License-Expression |
| charset-normalizer | 3.5.3 | MIT | `licenses/charset-normalizer-3.5.3/` | License |
| click | 8.5.1 | BSD-3-Clause | `licenses/click-8.5.1/` | License-Expression |
| cryptography | 51.0.0 | Apache-2.0 OR BSD-3-Clause | `licenses/cryptography-51.0.0/` | License-Expression |
| fastapi | 0.162.0 | MIT | `licenses/fastapi-0.162.0/` | License-Expression |
| flatbuffers | 25.12.19 | Apache 2.0 | `licenses/flatbuffers-25.12.19/` | 仓库归档（上游 LICENSE 原文；轮内无许可文本） |
| h11 | 0.16.0 | MIT | `licenses/h11-0.16.0/` | License |
| idna | 3.20 | BSD-3-Clause | `licenses/idna-3.20/` | License-Expression |
| numpy | 2.5.1 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | `licenses/numpy-2.5.1/` | License-Expression |
| onnxruntime | 1.29.0 | MIT License | `licenses/onnxruntime-1.29.0/` | 仓库归档（上游 LICENSE 原文；轮内无许可文本） |
| opencv-python | 5.0.0.93 | Apache 2.0 | `licenses/opencv-python-5.0.0.93/` | License |
| opentelemetry-api | 1.45.3 | Apache-2.0 | `licenses/opentelemetry-api-1.45.3/` | License-Expression |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | `licenses/packaging-26.4/` | License-Expression |
| pdfminer.six | 20260107 | MIT | `licenses/pdfminer-six-20260107/` | License-Expression |
| pdfplumber | 0.11.10 | MIT License | `licenses/pdfplumber-0.11.10/` | Classifier: License |
| pillow | 13.0.0 | MIT-CMU | `licenses/pillow-13.0.0/` | License-Expression |
| pip | 26.3 | MIT | `licenses/pip-26.3/` | License-Expression |
| protobuf | 7.36.2 | 3-Clause BSD License | `licenses/protobuf-7.36.2/` | License |
| pyclipper | 1.4.0 | MIT | `licenses/pyclipper-1.4.0/` | License |
| pycparser | 3.12 | BSD-3-Clause | `licenses/pycparser-3.12/` | License-Expression |
| pydantic | 2.14.4 | MIT | `licenses/pydantic-2.14.4/` | License-Expression |
| pydantic_core | 2.50.5 | MIT | `licenses/pydantic-core-2.50.5/` | License-Expression |
| pymupdf | 1.28.0 | Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License | `licenses/pymupdf-1.28.0/` | License |
| pypdf | 6.14.2 | BSD-3-Clause | `licenses/pypdf-6.14.2/` | License-Expression |
| pypdfium2 | 5.14.0 | BSD-3-Clause, Apache-2.0, dependency licenses | `licenses/pypdfium2-5.14.0/` | License |
| PyYAML | 6.0.3 | MIT | `licenses/pyyaml-6.0.3/` | License |
| rapidocr-onnxruntime | 1.2.3 | Apache-2.0 | `licenses/rapidocr-onnxruntime-1.2.3/` | 仓库归档（上游 LICENSE 原文；轮内无许可文本） |
| requests | 2.32.5 | Apache-2.0 | `licenses/requests-2.32.5/` | License |
| shapely | 2.2.0 | BSD-3-Clause | `licenses/shapely-2.2.0/` | License-Expression |
| six | 1.17.0 | MIT | `licenses/six-1.17.0/` | License |
| starlette | 1.10.0 | BSD-3-Clause | `licenses/starlette-1.10.0/` | License-Expression |
| typing_extensions | 4.16.0 | PSF-2.0 | `licenses/typing-extensions-4.16.0/` | License-Expression |
| typing-inspection | 0.4.5 | MIT | `licenses/typing-inspection-0.4.5/` | License-Expression |
| urllib3 | 2.8.0 | MIT | `licenses/urllib3-2.8.0/` | License-Expression |
| uvicorn | 0.54.0 | BSD-3-Clause | `licenses/uvicorn-0.54.0/` | License-Expression |

## 2. 非轮子组件

| 组件 | 版本 | 许可 | 许可文本路径 | 随包原因 |
|---|---|---|---|---|
| PDF.js (pdfjs-dist, vendored under web/vendor/pdfjs) | 6.4.299 | Apache-2.0 | `/mnt/e/zjnote-v1.54.0-offline/web/vendor/pdfjs/` | web/ 阅读器 PDF 渲染（可选降级：缺 vendor 也能起服务） |
| Microsoft Visual C++ 2015-2022 x64 Redistributable（conda-forge vc14_runtime 再打包） | 14.52.37029 | Microsoft Visual C++ Redistributable（允许随应用分发） | `VC-RUNTIME-NOTICE.txt` | 内置 OCR：onnxruntime 的 msvcp140*.dll 硬依赖；runtime/ 下 9 个 dll |
| CPython（python.org embed-amd64 发行版） | 3.12.10 | PSF-2.0 | `runtime/LICENSE.txt` | 包内解释器（run.bat 直接调用 runtime/python.exe） |

## 3. 未随包组件（对等说明）

- **PyMuPDF（`fitz`）AGPL-3.0-or-later（v1.53.0 L1-B 已随包）**：见第 1 节 `PyMuPDF` 行；组合分发按 AGPL；源码提供：https://github.com/pymupdf/PyMuPDF 与包内/主仓源码。
- **playwright / pywebview / keyring**：质量门与可选桌面壳，不随包发布。

## 4. 已知 unknown 项

无。全部组件的许可标识都从随包文件取到；缺许可文本的组件已在第 1 节标出。
