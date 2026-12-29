# 第三方组件许可声明（THIRD-PARTY NOTICES）

本仓库只包含自研代码。整套工具箱对外分发时，如一并分发了下列第三方软件或打包产物，
请保留本文件及其指向的许可证全文，并保持第三方软件的官方原样（不改名、不重打包、不移除声明）。

## 随工具箱分发（不在本仓库内，需单独附带）

| 组件 | 版本 | 许可证 | 上游 / 源码 | 说明 |
|---|---|---|---|---|
| RustDesk（Windows exe / Android apk） | 1.5.5 | AGPL-3.0 | https://github.com/rustdesk/rustdesk （tag `v1.5.5`） | 官方签名原包，未修改。分发时附本仓库 `LICENSE`（AGPL-3.0 全文）并告知源码获取地址 |
| Syncthing（Windows） | 2.2.0 | MPL-2.0 | https://github.com/syncthing/syncthing （tag `v2.2.0`） | 官方发布包。分发时附官方 `LICENSE.txt`、`AUTHORS.txt` 及 `licenses/MPL-2.0.txt` |
| Syncthing-Fork（Android） | 2.2.0.2 | MPL-2.0 | https://github.com/Catfriend1/syncthing-android | 官方签名原包，未修改。分发时附 `licenses/MPL-2.0.txt` 并告知源码获取地址 |

> RustDesk、Syncthing、Syncthing-Fork 均为独立开源软件，与本项目无隶属关系，也不由本项目提供任何担保。

## 随 APK / 打包产物内含的组件

| 组件 | 使用位置 | 许可证 | 许可证文本 |
|---|---|---|---|
| AndroidX RecyclerView 1.3.2、Core、Lifecycle、Annotation 等 | FShare Android 原生版 | Apache-2.0 | `licenses/Apache-2.0.txt` |
| Kotlin 标准库 / kotlinx-coroutines | FShare Android 原生版、网页壳版 | Apache-2.0 | `licenses/Apache-2.0.txt` |
| Python 3.11 运行时 | `FShare电脑互传.exe` | PSF-2.0 | https://docs.python.org/3/license.html |
| requests | `FShare电脑互传.exe` | Apache-2.0 | `licenses/Apache-2.0.txt` |
| urllib3 | `FShare电脑互传.exe` | MIT | https://github.com/urllib3/urllib3/blob/main/LICENSE.txt |
| certifi | `FShare电脑互传.exe` | MPL-2.0 | `licenses/MPL-2.0.txt` |
| idna | `FShare电脑互传.exe` | BSD-3-Clause | https://github.com/kjd/idna/blob/master/LICENSE.rst |
| charset-normalizer | `FShare电脑互传.exe` | MIT | https://github.com/jawah/charset_normalizer/blob/master/LICENSE |
| Pillow | `FShare电脑互传.exe` | MIT-CMU（HPND） | https://github.com/python-pillow/Pillow/blob/main/LICENSE |
| tkinterdnd2 | `FShare电脑互传.exe` | MIT | https://github.com/Eliav2/tkinterdnd2/blob/master/LICENSE |
| Tcl / Tk | `FShare电脑互传.exe` | Tcl/Tk License（BSD 风格） | https://www.tcl.tk/software/tcltk/license.html |
| PyInstaller（bootloader） | `FShare电脑互传.exe` | GPL-2.0-or-later（含 bootloader 例外条款） | https://pyinstaller.org/en/stable/license.html |
| UPX | `FShare电脑互传.exe` | GPL-2.0-or-later（含压缩可执行文件的特别例外） | https://upx.github.io/ |

## 商业版授权模块使用（不在本仓库内）

| 组件 | 许可证 |
|---|---|
| cryptography | Apache-2.0 或 BSD-3-Clause |

## 运行时调用的本机工具（不随包分发）

| 工具 | 许可证 / 说明 |
|---|---|
| 7-Zip | LGPL-2.1-or-later（含 unRAR 限制条款），仅调用用户本机已安装版本 |
| WinRAR / UnRAR | 商业软件，仅调用用户本机已安装版本，用户需自行持有授权 |
| Python | PSF-2.0，用户自行安装 |

## 合规要点

1. 分发 `FShare电脑互传.exe` 时，请同时附带本文件（或至少保留上述许可声明与链接）。
2. 分发 APK 时，请附本文件与 `licenses/Apache-2.0.txt`。
3. 分发 RustDesk / Syncthing / Syncthing-Fork 时，请附对应许可证全文和源码获取地址，保持官方签名原包。
4. 不得将上述第三方软件宣称为本项目自研，也不得使用其商标做推广。
