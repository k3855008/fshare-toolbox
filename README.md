# FShare 工具箱（开源社区版）

一套自用的 Windows 局域网小工具合集：手机 / 电脑文件互通、动态 IPv6 DDNS、统一控制台。
纯 Python 标准库为主，Windows 上开箱即用。

> 本仓库只包含自研代码的社区版，**不包含** RustDesk、Syncthing 等第三方软件的安装包，
> 也不包含商业版的在线激活模块。第三方组件许可见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。

## 包含内容

| 目录 | 说明 | 依赖 |
|---|---|---|
| `工具箱控制台/` | 一个网页统一启停、开机自启、看状态管理本机工具 | 仅 Python 标准库 |
| `DDNS助手/` | 动态 IPv6 自动更新域名 AAAA 记录（DNSPod / 阿里云 / Cloudflare） | 仅 Python 标准库；`qrcode`、`Pillow` 可选 |
| `局域网文件互通/server/` | FShare 服务端：局域网 + IPv6 直连的网页文件管理与分享 | 仅 Python 标准库；`Pillow`、`qrcode` 可选 |
| `局域网文件互通/pc客户端/` | Windows 电脑互传客户端（tkinter） | `requests`；`Pillow`、`tkinterdnd2` 可选 |
| `局域网文件互通/android/` | Android 原生客户端（Kotlin） | AndroidX RecyclerView |
| `局域网文件互通/android-shell/` | Android 网页壳客户端（WebView） | 无第三方库 |
| `Syncthing/start_hidden.pyw` | 无窗口拉起 Syncthing 的小启动器 | 需自行安装 [Syncthing](https://syncthing.net/) |

## 快速开始

1. 安装 Python 3.8+（Windows 安装时勾选 Add Python to PATH）。
2. **FShare 服务端**：把 `局域网文件互通/server/config.example.json` 复制为 `config.json`，
   改好 `password` 和 `shares` 共享目录，双击 `局域网文件互通/启动服务.bat`，
   浏览器打开 <http://127.0.0.1:8686>。
3. **DDNS 助手**：把 `DDNS助手/config.example.json` 复制为 `config.json`，填入 DNSPod/阿里云/Cloudflare
   的密钥和域名，双击 `DDNS助手/启动DDNS.bat`，面板 <http://127.0.0.1:8690>。
4. **工具箱控制台**：双击 `工具箱控制台/启动控制台.bat`，面板 <http://127.0.0.1:8700>，
   首次打开在「全局设置」里选 Python 解释器即可。
5. **电脑客户端**：`pip install requests` 后双击 `局域网文件互通/pc客户端/启动电脑客户端.bat`。
6. **Android 端**：用 JDK 17 + Android SDK + Gradle 8.7 编译，见 `android/重新打包.bat`、`android-shell/打包.ps1`
   （签名密钥请自备，不要提交 `keystore.properties` 和 `.jks`）。

## 社区版与商业版

- 社区版：不联网校验、不限功能、不采集机器码。
  - `局域网文件互通/server/fshare_license.py` 是社区版占位实现，直接放行写操作；
  - `工具箱控制台/license/` 是社区版占位实现，始终显示已激活。
- 商业版：带 7 天试用 + 到期只读 + 在线激活（`fshare_toolbox` 产品），模块不在本仓库。

## 许可证

- 本项目自研代码以 **GNU AGPL v3.0** 发布，全文见 [LICENSE](LICENSE)。
- 随包或打包用到的第三方组件及其许可证见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。

## 安全提示

- `config.json`、`pc_config.json`、`*.jks`、`keystore.properties` 等含密码/密钥的文件已在 `.gitignore` 中排除，请勿提交。
- 默认把共享目录开放到 `0.0.0.0:8686`，请设置强密码，并只共享必要的目录，不要整盘共享。
