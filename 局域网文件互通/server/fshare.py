#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FShare —— 局域网手机 / 电脑文件互通（电脑端服务）

纯 Python 标准库实现，Pillow 可选（装了才生成缩略图，手机看图片更省流量）。

启动:
    python fshare.py                 # 读取同目录 config.json
    python fshare.py --port 9000     # 临时改端口
    python fshare.py -c 别的配置.json

接口（手机 App / 网页都用这套）:
    GET  /api/ping                       服务探活（不需要密码）
    POST /api/login                      登录（有密码时）
    GET  /api/info                       共享目录列表 + 服务信息
    GET  /api/list?share=0&path=子目录    列目录
    GET  /api/thumb?share=0&path=a.jpg   缩略图（无 Pillow 时 302 到原图）
    GET  /file?share=0&path=a.jpg&dl=1   下载/预览（支持 Range，可播视频）
    PUT  /api/upload?share=0&path=目录&name=文件名   上传（请求体直接是文件二进制）
    POST /api/mkdir                      {"share":0,"path":"目录","name":"新文件夹"}
    POST /api/compress                   {"share":0,"paths":[...],"dest":"当前目录","name":"可选.zip"}
    POST /api/extract                    {"share":0,"path":"压缩包.zip","target_share":0,"dest":"目标目录","name":"解压文件夹名"}
    POST /api/rename                     {"share":0,"path":"旧名","name":"新名"}
    POST /api/batch-rename/preview       批量重命名预检（规则或手工新名）
    POST /api/batch-rename               执行批量重命名
    POST /api/batch-rename/undo          撤销最近或指定批次
    POST /api/delete                     {"share":0,"paths":["a.jpg","子目录"]}
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import stat
import string
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 二维码仅用于电脑打开下载页时给手机扫；缺失时降级为显示地址文本，不影响下载。
try:
    import base64 as _base64
    import io as _io
    import qrcode as _qrcode
    HAS_QR = True
except Exception:
    HAS_QR = False

APP_NAME = "FShare"
VERSION = "1.7.3"
if "__compiled__" in globals() or getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

try:
    import fshare_license
except Exception as _license_exc:
    fshare_license = None
    LICENSE_IMPORT_ERROR = repr(_license_exc)
else:
    LICENSE_IMPORT_ERROR = ""

WEB_DIR = os.path.join(BASE_DIR, "web")
FSHARE_ROOT = os.path.dirname(BASE_DIR)
TOOLBOX_ROOT = os.path.dirname(FSHARE_ROOT)
PACKAGE_ROOT = os.path.join(TOOLBOX_ROOT, "软件安装包")

# /apk 可列目录：FShare 根目录只看第一层，软件安装包目录可递归（各厂商安装包分子目录）。
APK_LIST_ROOTS = [
    ("fshare", FSHARE_ROOT, False),
    ("packages", PACKAGE_ROOT, True),
]
# 扫码下载允许按相对路径读取的根目录。只允许 .apk，并做目录穿越校验。
APK_SERVE_ROOTS = {
    "toolbox": TOOLBOX_ROOT,
    "fshare": FSHARE_ROOT,
    "packages": PACKAGE_ROOT,
    "server": BASE_DIR,
}


def _safe_apk_path(root: str, rel: str):
    """把相对路径限制在指定根目录内，且必须是 .apk 文件。"""
    if not root or not rel:
        return None
    root_abs = os.path.abspath(root)
    rel = str(rel).replace("\\", "/").lstrip("/")
    target = os.path.abspath(os.path.join(root_abs, *rel.split("/")))
    try:
        if os.path.commonpath([root_abs, target]) != root_abs:
            return None
    except ValueError:
        return None
    if not os.path.isfile(target) or not target.lower().endswith(".apk"):
        return None
    return target


def apk_rel_url(root_id: str, path: str):
    root = APK_SERVE_ROOTS.get(root_id)
    if not root:
        return "/apk"
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    return "/apk?src=%s&p=%s" % (urllib.parse.quote(root_id), urllib.parse.quote(rel))


def list_apk_files():
    """返回安装包列表，按修改时间倒序；不递归 FShare 目录，避免扫到构建产物。"""
    items = []
    seen = set()
    for root_id, root, recursive in APK_LIST_ROOTS:
        if not os.path.isdir(root):
            continue
        if recursive:
            walker = os.walk(root)
            for dirpath, _dirs, files in walker:
                for name in files:
                    if not name.lower().endswith(".apk"):
                        continue
                    path = os.path.join(dirpath, name)
                    real = os.path.realpath(path)
                    if real in seen:
                        continue
                    seen.add(real)
                    try:
                        st = os.stat(path)
                    except OSError:
                        continue
                    items.append({
                        "root": root_id, "name": name, "path": path,
                        "rel": os.path.relpath(path, root).replace(os.sep, "/"),
                        "size": st.st_size, "mtime": st.st_mtime,
                        "url": apk_rel_url(root_id, path),
                    })
        else:
            try:
                names = os.listdir(root)
            except OSError:
                continue
            for name in names:
                if not name.lower().endswith(".apk"):
                    continue
                path = os.path.join(root, name)
                if not os.path.isfile(path):
                    continue
                real = os.path.realpath(path)
                if real in seen:
                    continue
                seen.add(real)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                items.append({
                    "root": root_id, "name": name, "path": path, "rel": name,
                    "size": st.st_size, "mtime": st.st_mtime,
                    "url": apk_rel_url(root_id, path),
                })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def find_apk_file(name: str = "", root_id: str = "", rel: str = ""):
    """优先按 src+p 精确定位；兼容旧的 /apk?f=文件名。"""
    if rel:
        rid = root_id if root_id in APK_SERVE_ROOTS else "toolbox"
        path = _safe_apk_path(APK_SERVE_ROOTS[rid], rel)
        if path:
            return path
    name = os.path.basename(str(name or ""))
    if name:
        for item in list_apk_files():
            if item["name"] == name:
                return item["path"]
        # 兼容只在 server 目录、但未进入列表的历史包。
        path = _safe_apk_path(BASE_DIR, name)
        if path:
            return path
    return None

# /m 手机下载落地页：纯内联样式、无外部 CDN（内网/断网也能开），按 UA 只显示对应区块。
MOBILE_PAGE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<meta name="format-detection" content="telephone=no">
<title>安装 FShare</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:#0f1318;color:#e9f0f8;
 font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",Roboto,sans-serif}
.wrap{max-width:520px;margin:0 auto;padding:22px 16px 30px}
.hd{display:flex;align-items:center;gap:12px;margin-bottom:16px}
.logo{width:44px;height:44px;border-radius:12px;background:linear-gradient(135deg,#3f9cff,#2f6fe0);
 color:#fff;font-size:24px;font-weight:700;display:flex;align-items:center;justify-content:center}
.hd h1{font-size:20px;margin:0}.hd p{margin:0;color:#8fa3b8;font-size:12.5px}
.card{background:#161d26;border:1px solid #223040;border-radius:16px;padding:18px;margin-bottom:14px}
.card h2{font-size:17px;margin:0 0 12px}
.big{display:block;text-align:center;background:#3f9cff;color:#08131f;text-decoration:none;
 font-weight:700;font-size:16px;padding:14px;border-radius:12px;margin:10px 0}
.big:active{background:#2f86e0}
.big.disabled{background:#2a3543;color:#8fa3b8}
.ghost{display:block;text-align:center;border:1px solid #2c3c4e;color:#cfe0f2;text-decoration:none;
 padding:11px;border-radius:12px;margin:10px 0;font-size:14px}
.textlink{display:block;text-align:center;color:#6fb7ff;text-decoration:none;font-size:13.5px;margin-top:12px}
ol.steps{margin:12px 0 0;padding-left:22px;color:#cdd9e6}
ol.steps li{margin:8px 0}
.note{color:#8fa3b8;font-size:12.5px;margin:12px 0 0}
.ok{color:#bfe3c9;background:#16281d;border:1px solid #28503a;border-radius:10px;padding:10px 12px;
 font-size:13.5px;margin:0 0 6px}
.wx{background:#3a2f12;border:1px solid #6b5418;color:#f3d98b;border-radius:10px;
 padding:10px 12px;font-size:13px;margin-bottom:14px}
.qrbox{text-align:center}
.qr{width:220px;height:220px;background:#fff;padding:12px;border-radius:14px}
.url{word-break:break-all;color:#9fb4c8;font-size:12.5px;margin-top:10px;
 background:#0f1620;border:1px solid #223040;border-radius:8px;padding:8px}
.ft{text-align:center;color:#5f7185;font-size:12px;margin-top:18px}
.ua-android #ios,.ua-android #pc{display:none}
.ua-ios #android,.ua-ios #pc{display:none}
.ua-pc #android,.ua-pc #ios{display:none}
</style>
</head>
<body class="@@BODY_CLASS@@">
<div class="wrap">
  <div class="hd">
    <div class="logo">F</div>
    <div><h1>FShare 互联</h1><p>手机 · 电脑 文件互传</p></div>
  </div>
  @@WECHAT@@

  <section id="android" class="card">
    <h2>安卓手机</h2>
    @@APK_AREA@@
    <ol class="steps">
      <li>下载完成后，点通知或下载记录里的安装包，选择「打开」。</li>
      <li>若提示“未知来源”，选择「允许本次安装 / 继续安装」；有安全检测时点「更多信息 → 仍要安装」。</li>
      <li>装好后打开，同一 WiFi 下可自动找到电脑，也可手动输入电脑地址。</li>
    </ol>
    <p class="note">不同品牌（小米/华为/OPPO/vivo）提示字样略有差异，都是系统正常的安装确认，不会清除手机数据。</p>
    <a class="textlink" href="/">不想安装？直接用网页版 →</a>
  </section>

  <section id="ios" class="card">
    <h2>iPhone / iPad</h2>
    <p class="ok">iPhone 不能安装安卓安装包，也<b>不需要安装任何描述文件或越狱</b>。用苹果自带 Safari「添加到主屏幕」即可，这是苹果官方功能，不影响手机安全和保修。</p>
    <ol class="steps">
      <li>若当前在微信里打开，先点右上角 <b>···</b>，选择「在 Safari 中打开」。</li>
      <li>点 Safari 底部的<b>分享</b>按钮（一个方框向上的箭头）。</li>
      <li>在弹出的菜单里选择「添加到主屏幕」，再点右上角「添加」。</li>
      <li>回到手机桌面，点 FShare 图标即可像 App 一样使用。</li>
    </ol>
    <a class="big" href="/">直接打开网页版</a>
    <p class="note">网页版支持浏览、上传、下载和播放；相册自动备份等个别功能需要安卓 App。</p>
  </section>

  <section id="pc" class="card">
    <h2>用手机扫码打开</h2>
    <div class="qrbox">@@QR_AREA@@</div>
    <p class="note">手机扫码后会自动显示对应安装指引；也可以在手机浏览器手动输入上面的地址。</p>
    <a class="ghost" href="/apk">安卓安装包列表</a>
    <a class="textlink" href="/">进入网页版 →</a>
  </section>

  <div class="ft">FShare 私有文件互联 · 文件保存在你自己的电脑上</div>
</div>
</body>
</html>
"""

def probe_pil():
    try:
        from PIL import Image  # type: ignore
        return True
    except Exception:
        return False


HAS_PIL = probe_pil()

IMAGE_EXT = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif", "tif", "tiff", "avif", "svg"}
VIDEO_EXT = {"mp4", "mov", "m4v", "mkv", "avi", "3gp", "webm", "wmv", "flv", "ts"}
AUDIO_EXT = {"mp3", "wav", "flac", "aac", "m4a", "ogg", "ape", "amr", "wma"}
DOC_EXT = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md", "csv", "rtf"}
ARCHIVE_EXT = {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso"}
CODE_EXT = {"py", "js", "ts", "java", "kt", "c", "h", "cpp", "cs", "go", "rs", "php", "html", "css", "json", "xml", "yml", "yaml", "sh", "bat", "ps1"}
# 纯文本：手机端可以直接在 App 里当记事本看，不用先下载
TEXT_EXT = {
    "txt", "md", "markdown", "log", "csv", "tsv", "json", "xml", "yml", "yaml", "ini",
    "conf", "cfg", "properties", "sql", "bat", "cmd", "ps1", "sh", "py", "js", "ts",
    "java", "kt", "c", "h", "cpp", "hpp", "cs", "go", "rs", "php", "html", "htm",
    "css", "vue", "gitignore", "env", "toml", "gradle", "kts",
}

SKIP_NAMES = {
    "$RECYCLE.BIN", "System Volume Information", "desktop.ini", ".DS_Store",
    # Syncthing 内部元数据/版本目录，不作为普通文件展示、搜索或打包下载
    ".stfolder", ".stversions", ".stignore",
}
TRASH_DIR_NAME = ".fshare_trash"
SHARE_PUBLIC_PATHS = {
    "/api/share/info", "/api/share/verify", "/api/share/list",
    "/api/share/file", "/api/share/zip", "/api/share/thumb",
}
OP_LOG_PATH = os.path.join(BASE_DIR, "operation_log.jsonl")
SESSIONS_PATH = os.path.join(BASE_DIR, "login_sessions.json")
LOG_LOCK = threading.RLock()
SESSION_LOCK = threading.RLock()

DEFAULT_CONFIG = {
    "host": "0.0.0.0",
    "port": 8686,
    "discovery_port": 8687,
    "password": "",
    "allow_upload": True,
    "allow_delete": True,
    "allow_download": True,
    "trash_enabled": True,
    "trash_days": 30,
    "trash_max_mb": 10240,
    "thumb_size": 400,
    "verbose": False,
    # 启动时端口被占：自动结束占用进程（系统关键进程除外）。false 时只结束 FShare 自己的残留实例
    "auto_kill_occupier": True,
    "shares": [
        {"name": "桌面", "path": os.path.join(os.path.expanduser("~"), "Desktop")},
        {"name": "下载", "path": os.path.join(os.path.expanduser("~"), "Downloads")},
    ],
}

# 配置文件路径：默认同目录 config.json，main() 里可用 -c 覆盖
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")


# ----------------------------------------------------------------------------- 配置
def load_config(path: str | None = None) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    path = path or CONFIG_PATH
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8-sig") as f:
            user = json.load(f) or {}
        cfg.update(user)
    cfg["port"] = int(cfg.get("port") or 8686)
    # 0 = 关闭自动发现，所以这里不能用 `or`
    cfg["discovery_port"] = int(cfg["discovery_port"]) if cfg.get("discovery_port") not in (None, "") else 8687
    cfg["thumb_size"] = int(cfg.get("thumb_size") or 400)
    cfg["auto_kill_occupier"] = bool(cfg.get("auto_kill_occupier", True))
    cfg["trash_enabled"] = bool(cfg.get("trash_enabled", True))
    try:
        cfg["trash_days"] = max(0, int(cfg.get("trash_days", 30)))
    except (TypeError, ValueError):
        cfg["trash_days"] = 30
    try:
        cfg["trash_max_mb"] = max(100, int(cfg.get("trash_max_mb", 10240)))
    except (TypeError, ValueError):
        cfg["trash_max_mb"] = 10240
    shares = []
    for item in cfg.get("shares") or []:
        if not isinstance(item, dict):
            continue
        p = os.path.abspath(os.path.expanduser(str(item.get("path", ""))))
        if os.path.isdir(p):
            shares.append({"name": str(item.get("name") or os.path.basename(p) or p), "path": p})
    cfg["shares"] = shares
    return cfg


def mask_secret(pwd: str) -> str:
    """半明文掩码：留前 3 位和最后 1 位，中间打码，界面上能认出是已设密码。"""
    pwd = str(pwd or "")
    if not pwd:
        return ""
    if len(pwd) <= 4:
        return "•" * len(pwd)
    return pwd[:3] + "••••" + pwd[-1]


def save_config(cfg: dict) -> None:
    """把配置写回 config.json（保留未编辑的字段，UTF-8 无 BOM，方便手改）。"""
    keep = {k: v for k, v in cfg.items() if k != "shares"}
    keep["shares"] = [{"name": s["name"], "path": s["path"]} for s in cfg.get("shares") or []]
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


AUTOSTART_TASK = "FShare"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

# schtasks /SC ONLOGON 要管理员权限（普通账户报 Access is denied），
# 所以开机自启走 HKCU\...\Run：当前用户登录即后台起 pythonw，不需要提权。
# 仍兼容以前手工建的计划任务（查到就算已开）。

# 本服务常驻在 pythonw（无控制台）里，起 schtasks 会闪一下黑色控制台窗口并抢焦点，
# 所有子进程统一加 CREATE_NO_WINDOW。
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0


def run_hidden(args, timeout=10, **kw):
    return subprocess.run(args, capture_output=True, timeout=timeout,
                          creationflags=NOWIN, **kw)


def wheel_dirs():
    """本地离线 whl 候选目录：与三个工具目录同级的「可选依赖」优先。"""
    base = os.path.dirname(BASE_DIR)
    parent = os.path.dirname(base)
    cands = [
        os.path.join(parent, "可选依赖"),
        os.path.join(parent, "软件安装包", "可选依赖"),
        os.path.join(base, "可选依赖"),
        BASE_DIR,
    ]
    return [c for c in cands if os.path.isdir(c)]


def install_optional(pkgs):
    """用本地 whl 目录离线安装可选库；返回 (是否成功, 末尾输出)。"""
    dirs = wheel_dirs()
    if not dirs:
        return False, "没找到本地 whl 目录（可选依赖文件夹缺失）"
    cmd = [sys.executable, "-m", "pip", "install", "--no-index",
           "--find-links", dirs[0]] + pkgs
    try:
        proc = run_hidden(cmd, timeout=240)
        ok = proc.returncode == 0
        out = proc.stdout or b""
        err = proc.stderr or b""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        return ok, (out + err)[-600:]
    except Exception as e:
        return False, "安装失败：%s" % e


def _launch_cmd() -> str:
    if "__compiled__" in globals() or getattr(sys, "frozen", False):
        # Nuitka 成品不通过 -c 自举；自定义配置走 FSHARE_CONFIG 环境变量。
        return f'"{sys.executable}"'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(pyw):
        pyw = sys.executable
    cmd = f'"{pyw}" "{os.path.abspath(__file__)}"'
    try:
        if os.path.abspath(CONFIG_PATH) != os.path.abspath(os.path.join(BASE_DIR, "config.json")):
            cmd += f' -c "{os.path.abspath(CONFIG_PATH)}"'
    except Exception:
        pass
    return cmd


def _run_value() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, AUTOSTART_TASK)[0] or ""
    except Exception:
        return ""


def _task_exists(name: str) -> bool:
    if os.name != "nt":
        return False
    try:
        return run_hidden(["schtasks", "/Query", "/TN", name]).returncode == 0
    except Exception:
        return False


def task_exists(name: str) -> bool:
    if os.name != "nt":
        return False
    return bool(_run_value()) or _task_exists(name)


def set_autostart(enable: bool) -> str:
    """开机（登录）自启开关：写/删 HKCU Run 项，后台跑 pythonw 不弹黑窗。"""
    if os.name != "nt":
        raise ApiError(400, "开机自启只支持 Windows")
    import winreg
    if enable:
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.SetValueEx(k, AUTOSTART_TASK, 0, winreg.REG_SZ, _launch_cmd())
        except Exception as e:
            raise ApiError(500, f"写注册表失败：{e}")
        return "开"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, AUTOSTART_TASK)
    except FileNotFoundError:
        pass
    except Exception as e:
        raise ApiError(500, f"删注册表失败：{e}")
    if _task_exists(AUTOSTART_TASK):
        run_hidden(["schtasks", "/Delete", "/F", "/TN", AUTOSTART_TASK])
    return "关"


def restart_self() -> None:
    """拉起一个新进程然后自己退出：网页上改完端口/发现端口用它生效。"""
    time.sleep(0.6)
    try:
        env = dict(os.environ)
        env["FSHARE_RESTART_DELAY"] = "1.5"  # 让新进程多等一会儿，等旧 socket 释放
        env["FSHARE_CONFIG"] = CONFIG_PATH
        flags = 0
        if os.name == "nt":
            flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        restart_argv = [sys.executable]
        if "__compiled__" not in globals() and not getattr(sys, "frozen", False):
            restart_argv.append(os.path.abspath(__file__))
        # restart_self() 已在 env 中设置 FSHARE_CONFIG，成品模式不要再传 -c。
        subprocess.Popen(
            restart_argv,
            cwd=BASE_DIR, env=env, creationflags=flags, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception:
        traceback.print_exc()
    finally:
        os._exit(0)


class State:
    cfg: dict = {}
    token: str = ""
    thumb_dir: str = ""


STATE = State()


class ApiError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code = code
        self.msg = msg


# ----------------------------------------------------------------------------- 路径工具
def norm_slashes(s: str) -> str:
    return (s or "").replace("\\", "/")


def is_under(root: str, target: str) -> bool:
    r = os.path.normcase(os.path.abspath(root)).rstrip(os.sep)
    t = os.path.normcase(os.path.abspath(target))
    return t == r or t.startswith(r + os.sep)


def get_share(idx) -> tuple[int, dict]:
    shares = STATE.cfg["shares"]
    try:
        i = int(idx)
    except (TypeError, ValueError):
        raise ApiError(400, "share 参数不正确")
    if i < 0 or i >= len(shares):
        raise ApiError(404, "共享目录不存在，请在电脑端 config.json 里添加")
    return i, shares[i]


def resolve(idx, rel: str = "") -> tuple[int, str, str, str]:
    """返回 (共享序号, 根目录, 绝对路径, 相对路径)"""
    i, share = get_share(idx)
    root = os.path.abspath(share["path"])
    rel = norm_slashes(rel).strip("/")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ApiError(403, "非法路径")
    if parts and parts[0] == TRASH_DIR_NAME:
        raise ApiError(403, "回收站为系统保留目录")
    target = os.path.abspath(os.path.join(root, *parts)) if parts else root
    if not is_under(root, target):
        raise ApiError(403, "非法路径")
    return i, root, target, "/".join(parts)


def join_rel(base: str, name: str) -> str:
    name = norm_slashes(name).strip("/")
    return f"{base}/{name}".strip("/") if base else name


def kind_of(name: str, is_dir: bool) -> str:
    if is_dir:
        return "dir"
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in TEXT_EXT:
        return "text"
    if ext in DOC_EXT:
        return "doc"
    if ext in ARCHIVE_EXT:
        return "archive"
    if ext in CODE_EXT:
        return "code"
    return "file"


def ext_of(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def unique_path(dest: str) -> str:
    if not os.path.exists(dest):
        return dest
    d, base = os.path.split(dest)
    stem, dot, ext = base.rpartition(".")
    if not dot:
        stem, ext = base, ""
    n = 1
    while True:
        cand = os.path.join(d, f"{stem}({n}){'.' + ext if ext else ''}")
        if not os.path.exists(cand):
            return cand
        n += 1


def conflict_target(dest_dir: str, name: str, policy: str) -> tuple[str | None, str]:
    """返回 (目标路径, 动作)；policy=skip 且冲突时目标为 None。"""
    dest = os.path.join(dest_dir, name)
    if not os.path.exists(dest):
        return dest, "create"
    if policy == "skip":
        return None, "skipped"
    if policy == "overwrite":
        return dest, "overwrite"
    return unique_path(dest), "rename"


def _copy_file_safe(src: str, dest: str) -> None:
    tmp = dest + ".fshare-copy-part"
    try:
        shutil.copyfile(src, tmp)
        try:
            shutil.copystat(src, tmp)
        except OSError:
            pass
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def copy_path(src: str, dest: str, policy: str = "rename") -> tuple[str, str]:
    """复制文件/目录。目录同名时合并；返回 (状态, 实际目标路径)。"""
    if os.path.isdir(src):
        if os.path.exists(dest):
            if policy == "skip":
                return "skipped", dest
            if policy == "rename":
                dest = unique_path(dest)
            elif policy == "overwrite" and not os.path.isdir(dest):
                os.remove(dest)
        os.makedirs(dest, exist_ok=True)

        for name in sorted(os.listdir(src)):
            if name in SKIP_NAMES or name.endswith(".fshare-part"):
                continue
            child_src = os.path.join(src, name)
            child_dest, action = conflict_target(dest, name, policy)
            if action == "skipped":
                continue
            if os.path.isdir(child_src):
                copy_path(child_src, child_dest, "overwrite" if action == "overwrite" else "rename")
            else:
                if action == "overwrite" and os.path.isdir(child_dest):
                    shutil.rmtree(child_dest)
                _copy_file_safe(child_src, child_dest)
        return "copied", dest

    target, action = conflict_target(os.path.dirname(dest), os.path.basename(dest), policy)
    if action == "skipped":
        return "skipped", target
    if action == "overwrite" and os.path.isdir(target):
        shutil.rmtree(target)
    _copy_file_safe(src, target)
    return ("renamed" if action == "rename" else "copied"), target


def move_path(src: str, dest: str, policy: str = "rename") -> tuple[str, str]:
    """移动文件/目录；跨盘先复制成功再删源，避免中途失败丢数据。"""
    if os.path.exists(dest):
        if policy == "skip":
            return "skipped", dest
        if policy == "rename":
            dest = unique_path(dest)

    merge_dirs = (
        policy == "overwrite"
        and os.path.isdir(src)
        and os.path.isdir(dest)
    )
    if merge_dirs:
        for name in sorted(os.listdir(src)):
            child_src = os.path.join(src, name)
            child_dest = os.path.join(dest, name)
            move_path(child_src, child_dest, "overwrite")
        try:
            os.rmdir(src)
        except OSError:
            # 源目录里可能有被跳过/占用的文件，保留源目录，不能强删。
            pass
        return "moved", dest

    if policy == "overwrite" and os.path.exists(dest):
        if os.path.isdir(dest) and not os.path.isdir(src):
            shutil.rmtree(dest)
        elif os.path.isfile(dest) and os.path.isdir(src):
            os.remove(dest)

    try:
        os.rename(src, dest)
        return "moved", dest
    except OSError:
        if os.path.isdir(src):
            _, actual = copy_path(src, dest, "overwrite" if policy == "overwrite" else "rename")
            shutil.rmtree(src)
            dest = actual
        else:
            _copy_file_safe(src, dest)
            os.remove(src)
        return "moved", dest


def perform_move_copy(src_share, paths, target_share, dest_rel, action, conflict):
    if action not in ("move", "copy"):
        raise ApiError(400, "操作类型只能是 move 或 copy")
    if conflict not in ("rename", "overwrite", "skip"):
        conflict = "rename"

    _, src_root, _, _ = resolve(src_share, "")
    t_idx, t_root, dest_abs, dest_norm = resolve(target_share, dest_rel)
    if not os.path.isdir(dest_abs):
        raise ApiError(404, "目标文件夹不存在")

    results = []
    counts = {"moved": 0, "copied": 0, "skipped": 0, "failed": 0}

    for raw_rel in paths or []:
        rel = str(raw_rel or "").strip()
        item = {"path": rel, "ok": False}
        try:
            if not rel:
                raise ApiError(400, "路径为空")
            _, _, src_abs, src_norm = resolve(src_share, rel)
            if os.path.abspath(src_abs) == os.path.abspath(src_root):
                raise ApiError(403, "不能操作共享根目录")
            if not os.path.exists(src_abs):
                raise ApiError(404, "源文件不存在")

            name = os.path.basename(src_abs)
            final_dest = os.path.abspath(os.path.join(dest_abs, name))

            if action == "move":
                if os.path.abspath(src_abs) == final_dest:
                    item.update(ok=True, status="skipped", dest=dest_norm)
                    counts["skipped"] += 1
                    results.append(item)
                    continue
                # 不能把文件夹移动到它自己或它的子目录里。
                if os.path.isdir(src_abs) and is_under(src_abs, dest_abs):
                    raise ApiError(400, "不能移动到自身或自身的子目录")
                status, actual_dest = move_path(src_abs, final_dest, conflict)
            else:
                status, actual_dest = copy_path(src_abs, final_dest, conflict)

            if status == "skipped":
                counts["skipped"] += 1
                item.update(ok=True, status="skipped")
            else:
                key = "moved" if action == "move" else "copied"
                counts[key] += 1
                final_name = os.path.basename(actual_dest)
                item.update(ok=True, status=key,
                           dest=join_rel(dest_norm, final_name))
        except Exception as e:
            counts["failed"] += 1
            item.update(ok=False, error=e.msg if isinstance(e, ApiError) else str(e))
        results.append(item)

    return {
        "ok": True,
        "action": action,
        "target_share": t_idx,
        "dest": dest_norm,
        "results": results,
        **counts,
    }


# ----------------------------------------------------------------------------- 批量重命名
RENAME_LOCK = threading.RLock()
RENAME_HISTORY_FILE = os.path.join(BASE_DIR, "rename_history.json")
INVALID_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def split_filename(name: str) -> tuple[str, str]:
    """拆分主名和扩展名；.gitignore 这类点开头文件按无扩展名处理。"""
    if name.startswith(".") and name.count(".") == 1:
        return name, ""
    stem, dot, ext = name.rpartition(".")
    return (stem, ext) if dot else (name, "")


def validate_file_name(name: str) -> str:
    raw = str(name or "")
    if "/" in norm_slashes(raw) or "\\" in raw:
        raise ApiError(400, "新名称不能包含目录分隔符")
    name = raw.strip()
    if not name or name in (".", ".."):
        raise ApiError(400, "文件名不能为空")
    if INVALID_NAME_RE.search(name):
        raise ApiError(400, "文件名不能包含 < > : \" / \\ | ? * 或控制字符")
    if name.endswith(".") or name.endswith(" "):
        raise ApiError(400, "文件名不能以点或空格结尾")
    stem, _ = split_filename(name)
    if stem.upper() in WINDOWS_RESERVED_NAMES:
        raise ApiError(400, f"{name} 是系统保留名称")
    if len(name) > 150:
        raise ApiError(400, "文件名过长（最多 150 个字符）")
    return name


AD_BRACKET_RE = re.compile(
    r"[\[【（(][^\]】）)]*(?:www\.|http|公众号|淘宝|店铺|广告|资源|更多|免费|下载|网址|微信|QQ|群)[^\]】）)]*[\]】）)]\s*$",
    re.IGNORECASE,
)
WHITESPACE_RE = re.compile(r"\s+")


def image_capture_time(abs_path: str) -> str:
    if not HAS_PIL or ext_of(os.path.basename(abs_path)) not in IMAGE_EXT:
        return ""
    try:
        from PIL import Image  # type: ignore
        with Image.open(abs_path) as im:
            exif = im.getexif()
            raw = str(exif.get(36867) or exif.get(36868) or "").strip()
        if not raw:
            return ""
        dt = time.strptime(raw[:19], "%Y:%m:%d %H:%M:%S")
        return time.strftime("%Y%m%d_%H%M%S", dt)
    except Exception:
        return ""


def rename_file_meta(abs_path: str, use_exif: bool = True) -> dict:
    mtime = 0
    try:
        mtime = int(os.stat(abs_path).st_mtime)
    except OSError:
        pass
    fallback = time.strftime("%Y%m%d_%H%M%S", time.localtime(mtime)) if mtime else ""
    taken = image_capture_time(abs_path) if use_exif else ""
    value = taken or fallback
    date_part, _, time_part = value.partition("_")
    return {
        "datetime": value,
        "date": date_part,
        "time": time_part,
        "mtime": mtime,
        "exif": taken,
    }


def prepare_rename_rule(rule: dict | None) -> dict:
    rule = rule if isinstance(rule, dict) else {}
    find = str(rule.get("find") or "")
    regex = bool(rule.get("regex"))
    if regex and find:
        try:
            re.compile(find)
        except re.error as e:
            raise ApiError(400, f"正则表达式无效：{e}")

    def int_value(key, default, low, high):
        try:
            v = int(rule.get(key, default))
        except (TypeError, ValueError):
            v = default
        return max(low, min(high, v))

    return {
        "find": find,
        "replace": str(rule.get("replace") or ""),
        "regex": regex,
        "ignore_case": bool(rule.get("ignore_case")),
        "scope": "full" if rule.get("scope") == "full" else "stem",
        "prefix": str(rule.get("prefix") or ""),
        "suffix": str(rule.get("suffix") or ""),
        "numbering": bool(rule.get("numbering")),
        "seq_start": int_value("seq_start", 1, 0, 10_000_000),
        "seq_pad": int_value("seq_pad", 0, 0, 12),
        "seq_position": "prefix" if rule.get("seq_position") == "prefix" else "suffix",
        "seq_separator": str(rule.get("seq_separator") if rule.get("seq_separator") is not None else "_"),
        "ext_mode": str(rule.get("ext_mode") or "keep"),
        "new_ext": str(rule.get("new_ext") or "").strip().lstrip("."),
        "sort_by": str(rule.get("sort_by") or "manual"),
        "clean_spaces": bool(rule.get("clean_spaces")),
        "strip_ad": bool(rule.get("strip_ad")),
        "name_template": str(rule.get("name_template") or "")[:200],
        "use_exif_date": bool(rule.get("use_exif_date", True)),
    }


def render_name_template(template: str, values: dict) -> str:
    def repl(m):
        return str(values.get(m.group(1), m.group(0)))
    return re.sub(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", repl, template)


def apply_rename_rule(old_name: str, rule: dict, order: int, meta: dict | None = None) -> str:
    stem, ext = split_filename(old_name)
    meta = meta or {}

    if rule.get("clean_spaces"):
        stem = WHITESPACE_RE.sub(" ", stem).strip()
    if rule.get("strip_ad"):
        previous = None
        while previous != stem:
            previous = stem
            stem = AD_BRACKET_RE.sub("", stem).strip(" _-—–·")

    if rule["find"]:
        flags = re.IGNORECASE if rule["ignore_case"] else 0
        target = old_name if rule["scope"] == "full" else stem
        try:
            if rule["regex"]:
                replaced = re.sub(rule["find"], rule["replace"], target, flags=flags)
            elif rule["ignore_case"]:
                replaced = re.sub(re.escape(rule["find"]),
                                  lambda _m: rule["replace"], target, flags=re.I)
            else:
                replaced = target.replace(rule["find"], rule["replace"])
        except re.error as e:
            raise ApiError(400, f"替换规则无效：{e}")
        if rule["scope"] == "full":
            stem, ext = split_filename(replaced)
        else:
            stem = replaced

    num = str(rule["seq_start"] + order)
    if rule["seq_pad"] > 0:
        num = num.zfill(rule["seq_pad"])
    if rule.get("name_template"):
        values = {
            "name": stem,
            "index": num,
            "date": meta.get("date") or "",
            "time": meta.get("time") or "",
            "datetime": meta.get("datetime") or "",
        }
        stem = render_name_template(rule["name_template"], values)

    stem = rule["prefix"] + stem + rule["suffix"]

    if rule["numbering"] and "{index}" not in rule.get("name_template", ""):
        sep = rule["seq_separator"]
        if rule["seq_position"] == "prefix":
            stem = num + (sep if stem and sep else "") + stem
        else:
            stem = stem + (sep if stem and sep else "") + num

    if rule["new_ext"]:
        ext = rule["new_ext"]
    elif rule["ext_mode"] == "lower":
        ext = ext.lower()
    elif rule["ext_mode"] == "upper":
        ext = ext.upper()

    return stem + ("." + ext if ext else "")


def unique_plan_name(parent_abs: str, desired_name: str,
                     assigned_lower: set[str], vacating_lower: set[str]) -> str:
    stem, ext = split_filename(desired_name)
    n = 1
    while True:
        candidate = f"{stem}({n})" + ("." + ext if ext else "")
        candidate_abs = os.path.join(parent_abs, candidate)
        key = os.path.normcase(os.path.abspath(candidate_abs))
        if key not in assigned_lower:
            if not os.path.exists(candidate_abs) or key in vacating_lower:
                return candidate
        n += 1


def build_rename_plan(share_i, paths=None, rule=None, items=None,
                      conflict: str = "rename") -> dict:
    if conflict not in ("rename", "skip"):
        raise ApiError(400, "批量重命名冲突策略只能是自动改名或跳过")

    prepared_rule = prepare_rename_rule(rule) if items is None else None
    raw_entries: list[tuple[str, str]] = []

    if items is not None:
        if not isinstance(items, list) or not items:
            raise ApiError(400, "没有要重命名的项目")
        seen = set()
        for it in items:
            if not isinstance(it, dict):
                continue
            rel = str(it.get("path") or "").strip()
            if not rel or rel in seen:
                continue
            seen.add(rel)
            raw_entries.append((rel, str(it.get("name") or "")))
    else:
        if not isinstance(paths, list) or not paths:
            raise ApiError(400, "没有选择要重命名的项目")
        seen = set()
        ordered_rels = []
        for raw in paths:
            rel = str(raw or "").strip()
            if not rel or rel in seen:
                continue
            seen.add(rel)
            ordered_rels.append(rel)

        meta_by_rel: dict[str, dict] = {}
        sort_by = str(prepared_rule.get("sort_by") or "manual")
        if sort_by != "manual":
            sort_rows = []
            for rel in ordered_rels:
                sort_key = (rel.rsplit("/", 1)[-1].lower(), rel)
                try:
                    _, root, abs_path, _ = resolve(share_i, rel)
                    st = os.stat(abs_path)
                    meta = rename_file_meta(abs_path, prepared_rule.get("use_exif_date", True))
                    meta_by_rel[rel] = meta
                    if sort_by.startswith("time"):
                        sort_key = (meta.get("datetime") or time.strftime("%Y%m%d_%H%M%S", time.localtime(st.st_mtime)), rel)
                    elif sort_by.startswith("size"):
                        sort_key = (st.st_size, rel)
                    elif sort_by.startswith("name"):
                        sort_key = (rel.rsplit("/", 1)[-1].lower(), rel)
                except Exception:
                    pass
                reverse = sort_by.endswith("desc")
                sort_rows.append((sort_key, rel, reverse))
            ordered_rels = [rel for _, rel, _ in sorted(sort_rows, key=lambda x: x[0], reverse=sort_by.endswith("desc"))]

        for order, rel in enumerate(ordered_rels):
            old_name = rel.rsplit("/", 1)[-1]
            meta = meta_by_rel.get(rel)
            if meta is None:
                try:
                    _, _, abs_path, _ = resolve(share_i, rel)
                    meta = rename_file_meta(abs_path, prepared_rule.get("use_exif_date", True))
                except Exception:
                    meta = {}
            try:
                new_name = apply_rename_rule(old_name, prepared_rule, order, meta)
            except ApiError:
                raise
            raw_entries.append((rel, new_name))

    entries: list[dict] = []
    for rel, desired in raw_entries:
        item = {
            "path": rel,
            "old_name": rel.rsplit("/", 1)[-1],
            "new_name": desired,
            "parent_rel": "",
            "status": "invalid",
            "error": "",
            "old_abs": "",
            "new_rel": "",
        }
        try:
            _, root, old_abs, old_rel = resolve(share_i, rel)
            if os.path.abspath(old_abs) == os.path.abspath(root):
                raise ApiError(403, "不能重命名共享根目录")
            if not os.path.exists(old_abs):
                raise ApiError(404, "文件或文件夹不存在")
            parent_abs = os.path.dirname(old_abs)
            parent_rel = old_rel.rsplit("/", 1)[0] if "/" in old_rel else ""
            item.update({
                "old_name": os.path.basename(old_abs),
                "parent_rel": parent_rel,
                "old_abs": old_abs,
            })
            final_name = validate_file_name(desired)
            item["new_name"] = final_name
            item["new_rel"] = join_rel(parent_rel, final_name)
            item["status"] = "pending"
        except ApiError as e:
            item["error"] = e.msg
        except Exception as e:
            item["error"] = str(e)
        entries.append(item)

    # 同目录内查重，并把“本批次会腾走的旧路径”与真正的外部占用区分开。
    groups: dict[str, list[int]] = {}
    for idx, item in enumerate(entries):
        if item.get("old_abs"):
            key = os.path.normcase(os.path.abspath(os.path.dirname(item["old_abs"])))
            groups.setdefault(key, []).append(idx)

    for indexes in groups.values():
        vacating_lower = {
            os.path.normcase(os.path.abspath(entries[i]["old_abs"]))
            for i in indexes
            if entries[i]["status"] == "pending"
            and entries[i]["old_name"] != entries[i]["new_name"]
        }
        assigned_lower: set[str] = set()

        for i in indexes:
            item = entries[i]
            if item["status"] != "pending":
                continue
            old_abs = os.path.abspath(item["old_abs"])
            parent_abs = os.path.dirname(old_abs)
            final_abs = os.path.join(parent_abs, item["new_name"])
            final_key = os.path.normcase(os.path.abspath(final_abs))
            old_key = os.path.normcase(old_abs)

            if item["old_name"] == item["new_name"]:
                item["status"] = "unchanged"
                item["new_rel"] = item["path"]
                assigned_lower.add(final_key)
                continue

            external_exists = os.path.exists(final_abs) and final_key not in vacating_lower
            duplicate = final_key in assigned_lower
            if external_exists or duplicate:
                if conflict == "skip":
                    item["status"] = "skipped"
                    item["error"] = "目标已存在或批次内重名"
                    continue
                final_name = unique_plan_name(
                    parent_abs, item["new_name"], assigned_lower, vacating_lower
                )
                item["new_name"] = final_name
                item["new_rel"] = join_rel(item["parent_rel"], final_name)
                final_abs = os.path.join(parent_abs, final_name)
                final_key = os.path.normcase(os.path.abspath(final_abs))

            item["status"] = "renamed"
            assigned_lower.add(final_key)

    counts = {"renamed": 0, "skipped": 0, "unchanged": 0, "failed": 0}
    for item in entries:
        st = item["status"]
        if st == "renamed":
            counts["renamed"] += 1
        elif st == "skipped":
            counts["skipped"] += 1
        elif st == "unchanged":
            counts["unchanged"] += 1
        else:
            counts["failed"] += 1

    public_results = [{
        "path": x["path"],
        "old_name": x["old_name"],
        "new_name": x["new_name"],
        "new_path": x["new_rel"],
        "status": x["status"],
        "error": x["error"],
    } for x in entries]

    return {
        "ok": True,
        "share": int(share_i) if str(share_i).lstrip("-").isdigit() else share_i,
        "counts": counts,
        "results": public_results,
        "_internal": entries,
    }


def commit_rename_pairs(share_i, pairs: list[dict]) -> dict:
    """两阶段重命名，支持 a<->b 这类互换和目录重命名；失败尽量回滚。"""
    prepared = []
    results = []
    source_keys: set[str] = set()
    for pair in pairs:
        try:
            _, _, old_check, _ = resolve(share_i, str(pair.get("old_rel") or ""))
            source_keys.add(os.path.normcase(os.path.abspath(old_check)))
        except Exception:
            pass

    for pair in pairs:
        old_rel = str(pair.get("old_rel") or "")
        new_rel = str(pair.get("new_rel") or "")
        result = {"path": old_rel, "new_path": new_rel, "ok": False, "status": "failed"}
        try:
            _, root, old_abs, old_norm = resolve(share_i, old_rel)
            _, _, new_abs, new_norm = resolve(share_i, new_rel)
            if os.path.abspath(old_abs) == os.path.abspath(root):
                raise ApiError(403, "不能重命名共享根目录")
            if os.path.dirname(os.path.abspath(old_abs)) != os.path.dirname(os.path.abspath(new_abs)):
                raise ApiError(400, "批量重命名不能改变所在目录")
            if old_norm == new_norm:
                result.update(ok=True, status="unchanged")
                results.append(result)
                continue
            if not os.path.exists(old_abs):
                raise ApiError(404, "源文件不存在")
            if os.path.exists(new_abs):
                new_key = os.path.normcase(os.path.abspath(new_abs))
                # 同批次旧路径会在第一阶段全部腾走；外部占用直接失败。
                if new_key not in source_keys:
                    raise ApiError(409, "目标已存在")
            temp_abs = os.path.join(
                os.path.dirname(old_abs),
                f".fshare-rename-{secrets.token_hex(8)}.tmp"
            )
            prepared.append({
                "old_abs": old_abs, "new_abs": new_abs,
                "old_rel": old_norm, "new_rel": new_norm, "temp_abs": temp_abs,
            })
        except Exception as e:
            result["error"] = e.msg if isinstance(e, ApiError) else str(e)
            results.append(result)

    phase1_done = []
    for op in prepared:
        try:
            os.rename(op["old_abs"], op["temp_abs"])
            phase1_done.append(op)
        except Exception as e:
            results.append({
                "path": op["old_rel"], "new_path": op["new_rel"],
                "ok": False, "status": "failed", "error": str(e),
            })

    committed = []
    for op in phase1_done:
        try:
            if os.path.exists(op["new_abs"]):
                raise FileExistsError("目标已存在")
            os.rename(op["temp_abs"], op["new_abs"])
            committed.append(op)
            results.append({
                "path": op["old_rel"], "new_path": op["new_rel"],
                "old_name": os.path.basename(op["old_rel"]),
                "new_name": os.path.basename(op["new_rel"]),
                "ok": True, "status": "renamed",
            })
        except Exception as e:
            rollback_error = ""
            try:
                if not os.path.exists(op["old_abs"]):
                    os.rename(op["temp_abs"], op["old_abs"])
                else:
                    rollback_error = "原路径已被占用，临时文件：" + op["temp_abs"]
            except Exception as rb:
                rollback_error = f"回滚失败：{rb}；临时文件：{op['temp_abs']}"
            results.append({
                "path": op["old_rel"], "new_path": op["new_rel"],
                "ok": False, "status": "failed",
                "error": (str(e) + ("；" + rollback_error if rollback_error else "")),
            })

    renamed = sum(1 for r in results if r.get("status") == "renamed")
    failed = sum(1 for r in results if r.get("status") == "failed")
    unchanged = sum(1 for r in results if r.get("status") == "unchanged")
    return {
        "renamed": renamed,
        "failed": failed,
        "unchanged": unchanged,
        "results": results,
        "committed": [{"from": op["old_rel"], "to": op["new_rel"]} for op in committed],
    }


def load_rename_history() -> dict:
    data = json_load_safe(RENAME_HISTORY_FILE, {"batches": []})
    if not isinstance(data, dict) or not isinstance(data.get("batches"), list):
        return {"batches": []}
    return data


def save_rename_history(data: dict) -> None:
    json_dump_atomic(RENAME_HISTORY_FILE, data)


def record_rename_batch(share_i, share_root: str, committed: list[dict]) -> str:
    batch_id = secrets.token_hex(6)
    data = load_rename_history()
    data["batches"].insert(0, {
        "id": batch_id,
        "time": int(time.time()),
        "share": int(share_i) if str(share_i).lstrip("-").isdigit() else share_i,
        "share_root": share_root,
        "count": len(committed),
        "ops": committed,
    })
    data["batches"] = data["batches"][:20]
    save_rename_history(data)
    return batch_id


def find_share_for_root(share_i, share_root: str):
    target = os.path.normcase(os.path.abspath(share_root or "")) if share_root else ""
    if target:
        try:
            for i, s in enumerate(STATE.cfg.get("shares", [])):
                if os.path.normcase(os.path.abspath(s.get("path", ""))) == target:
                    return i
        except Exception:
            pass
    try:
        return int(share_i)
    except (TypeError, ValueError):
        return 0


def perform_batch_rename(share_i, paths=None, rule=None, items=None,
                         conflict: str = "rename") -> dict:
    with RENAME_LOCK:
        plan = build_rename_plan(share_i, paths, rule, items, conflict)
        internal = plan.pop("_internal")
        pairs = [{
            "old_rel": x["path"],
            "new_rel": x["new_rel"],
        } for x in internal if x["status"] == "renamed"]

        commit = commit_rename_pairs(share_i, pairs) if pairs else {
            "renamed": 0, "failed": 0, "unchanged": 0, "results": [], "committed": []
        }

        result_by_path = {r.get("path"): r for r in commit.get("results", [])}
        for item in plan["results"]:
            done = result_by_path.get(item["path"])
            if done:
                item["status"] = done["status"]
                item["error"] = done.get("error", "")
                if done.get("new_path"):
                    item["new_path"] = done["new_path"]

        counts = {"renamed": 0, "skipped": 0, "unchanged": 0, "failed": 0}
        for item in plan["results"]:
            st = item["status"]
            if st in counts:
                counts[st] += 1
            else:
                counts["failed"] += 1

        batch_id = ""
        _, share_root, _, _ = resolve(share_i, "")
        if commit.get("committed"):
            batch_id = record_rename_batch(share_i, share_root, commit["committed"])

        return {
            "ok": True,
            "batch_id": batch_id,
            "undo_available": bool(batch_id),
            **counts,
            "results": plan["results"],
        }


def undo_batch_rename(batch_id: str = "") -> dict:
    with RENAME_LOCK:
        data = load_rename_history()
        batches = data.get("batches", [])
        batch = None
        if batch_id:
            batch = next((b for b in batches if b.get("id") == batch_id), None)
        elif batches:
            batch = batches[0]
        if not batch:
            raise ApiError(404, "没有可撤销的重命名记录")

        share_i = find_share_for_root(batch.get("share", 0), batch.get("share_root", ""))
        ops = list(reversed(batch.get("ops") or []))
        pairs = [{"old_rel": op.get("to"), "new_rel": op.get("from")} for op in ops]
        result = commit_rename_pairs(share_i, pairs)

        if result["failed"] == 0:
            data["batches"] = [b for b in batches if b.get("id") != batch.get("id")]
            save_rename_history(data)
        result["ok"] = True
        result["undone"] = result["renamed"]
        result["batch_id"] = batch.get("id")
        return result


def entry_dict(name: str, rel: str, full: str, is_dir: bool, st=None) -> dict:
    try:
        st = st or os.stat(full)
    except OSError:
        st = None
    return {
        "name": name,
        "rel": rel,
        "dir": is_dir,
        "size": 0 if is_dir or st is None else st.st_size,
        "mtime": int(st.st_mtime) if st else 0,
        "kind": kind_of(name, is_dir),
        "ext": "" if is_dir else ext_of(name),
    }


# ----------------------------------------------------------------------------- 回收站
TRASH_LOCK = threading.RLock()


def json_load_safe(path: str, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def json_dump_atomic(path: str, data) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def trash_layout(root: str):
    td = os.path.join(root, TRASH_DIR_NAME)
    return td, os.path.join(td, "files"), os.path.join(td, "index.json")


def trash_items(root: str) -> list[dict]:
    _, _, index_file = trash_layout(root)
    data = json_load_safe(index_file, [])
    return [x for x in data if isinstance(x, dict) and x.get("id")] if isinstance(data, list) else []


def save_trash_items(root: str, items: list[dict]) -> None:
    _, _, index_file = trash_layout(root)
    json_dump_atomic(index_file, items)


def trash_safe_name(name: str) -> str:
    name = os.path.basename(norm_slashes(name)).strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name)
    name = name.strip(". ") or "item"
    return name[:120]


def trash_move(root: str, target: str, rel_norm: str) -> dict:
    if os.path.abspath(target) == os.path.abspath(root):
        raise ApiError(403, "不能删除共享根目录")
    with TRASH_LOCK:
        td, files_dir, _ = trash_layout(root)
        os.makedirs(files_dir, exist_ok=True)
        items = trash_items(root)
        tid = secrets.token_hex(8)
        stored_dest = os.path.join(files_dir, f"{tid}__{trash_safe_name(os.path.basename(target))}")
        if os.path.exists(stored_dest):
            stored_dest = unique_path(stored_dest)
        shutil.move(target, stored_dest)
        is_dir = os.path.isdir(stored_dest)
        size = 0
        if not is_dir:
            try:
                size = os.path.getsize(stored_dest)
            except OSError:
                size = 0
        item = {
            "id": tid,
            "original": rel_norm,
            "name": os.path.basename(target),
            "dir": is_dir,
            "size": size,
            "deleted_at": int(time.time()),
            "stored": os.path.relpath(stored_dest, td).replace("\\", "/"),
        }
        items.append(item)
        save_trash_items(root, items)
        return item


def trash_list(root: str) -> list[dict]:
    td, _, _ = trash_layout(root)
    items = trash_items(root)
    for item in items:
        stored = str(item.get("stored") or "")
        src = os.path.abspath(os.path.join(td, stored))
        item["exists"] = bool(stored) and is_under(td, src) and os.path.exists(src)
        item["kind"] = "dir" if item.get("dir") else kind_of(str(item.get("name") or ""), False)
    items.sort(key=lambda x: int(x.get("deleted_at") or 0), reverse=True)
    return items


def trash_find(root: str, tid: str):
    tid = re.sub(r"[^a-zA-Z0-9_-]", "", str(tid or ""))
    if not tid:
        raise ApiError(400, "回收站记录不正确")
    items = trash_items(root)
    for item in items:
        if item.get("id") == tid:
            return item, items
    raise ApiError(404, "回收站记录不存在")


def trash_restore(root: str, tid: str) -> str:
    with TRASH_LOCK:
        item, items = trash_find(root, tid)
        td, _, _ = trash_layout(root)
        src = os.path.abspath(os.path.join(td, str(item.get("stored") or "")))
        if not is_under(td, src) or not os.path.exists(src):
            raise ApiError(404, "回收站文件已丢失")
        original = str(item.get("original") or item.get("name") or "")
        parts = [p for p in norm_slashes(original).split("/") if p not in ("", ".", "..")]
        if not parts:
            raise ApiError(400, "原始路径无效")
        dest = os.path.abspath(os.path.join(root, *parts))
        if not is_under(root, dest):
            raise ApiError(403, "非法还原路径")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.exists(dest):
            dest = unique_path(dest)
        shutil.move(src, dest)
        items = [x for x in items if x.get("id") != item.get("id")]
        save_trash_items(root, items)
        return os.path.relpath(dest, root).replace("\\", "/")


def trash_purge(root: str, tid: str) -> None:
    with TRASH_LOCK:
        item, items = trash_find(root, tid)
        td, _, _ = trash_layout(root)
        src = os.path.abspath(os.path.join(td, str(item.get("stored") or "")))
        if is_under(td, src) and os.path.exists(src):
            if os.path.isdir(src):
                shutil.rmtree(src, ignore_errors=True)
            else:
                try:
                    os.remove(src)
                except OSError:
                    pass
        save_trash_items(root, [x for x in items if x.get("id") != item.get("id")])


def trash_empty(root: str) -> None:
    with TRASH_LOCK:
        td, files_dir, index_file = trash_layout(root)
        if os.path.isdir(files_dir):
            shutil.rmtree(files_dir, ignore_errors=True)
        os.makedirs(files_dir, exist_ok=True)
        save_trash_items(root, [])
        try:
            if os.path.exists(index_file):
                pass
        except OSError:
            pass


def trash_cleanup_root(root: str, days: int, max_mb: int) -> int:
    td, files_dir, _ = trash_layout(root)
    if not os.path.isdir(td):
        return 0
    removed = 0
    now = int(time.time())
    with TRASH_LOCK:
        items = trash_items(root)
        kept = []
        for item in items:
            expired = days > 0 and now - int(item.get("deleted_at") or 0) > days * 86400
            if expired:
                src = os.path.abspath(os.path.join(td, str(item.get("stored") or "")))
                if is_under(td, src) and os.path.exists(src):
                    if os.path.isdir(src):
                        shutil.rmtree(src, ignore_errors=True)
                    else:
                        try:
                            os.remove(src)
                        except OSError:
                            pass
                removed += 1
            else:
                kept.append(item)
        if removed:
            save_trash_items(root, kept)

        max_bytes = max(100, int(max_mb or 10240)) * 1024 * 1024
        total = 0
        if os.path.isdir(files_dir):
            for dp, _, fns in os.walk(files_dir):
                for fn in fns:
                    try:
                        total += os.path.getsize(os.path.join(dp, fn))
                    except OSError:
                        pass
        if total > max_bytes:
            items = trash_items(root)
            items.sort(key=lambda x: int(x.get("deleted_at") or 0))
            for item in items:
                if total <= max_bytes * 0.9:
                    break
                src = os.path.abspath(os.path.join(td, str(item.get("stored") or "")))
                size = int(item.get("size") or 0)
                if is_under(td, src) and os.path.exists(src):
                    if os.path.isdir(src):
                        shutil.rmtree(src, ignore_errors=True)
                    else:
                        try:
                            os.remove(src)
                        except OSError:
                            pass
                save_trash_items(root, [x for x in trash_items(root) if x.get("id") != item.get("id")])
                total = max(0, total - size)
                removed += 1
    return removed


def trash_cleanup_all() -> None:
    cfg = STATE.cfg or {}
    if not cfg.get("trash_enabled", True):
        return
    days = int(cfg.get("trash_days") or 0)
    max_mb = int(cfg.get("trash_max_mb") or 10240)
    for share in cfg.get("shares") or []:
        try:
            trash_cleanup_root(os.path.abspath(share["path"]), days, max_mb)
        except Exception:
            traceback.print_exc()


def trash_cleanup_loop() -> None:
    time.sleep(30)
    while True:
        try:
            trash_cleanup_all()
        except Exception:
            traceback.print_exc()
        time.sleep(6 * 3600)


# ----------------------------------------------------------------------------- 搜索
def search_root(root: str, keyword: str, type_filter: str = "",
                limit: int = 200, scan_limit: int = 60000):
    kw = str(keyword or "").strip().lower()
    if not kw:
        raise ApiError(400, "请输入搜索关键词")
    if len(kw) > 64:
        raise ApiError(400, "关键词太长")
    try:
        limit = max(1, min(int(limit or 200), 500))
    except (TypeError, ValueError):
        limit = 200
    type_filter = str(type_filter or "").strip().lower()
    hits, scanned = [], 0
    truncated = False
    deadline = time.time() + 8

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_NAMES and d != TRASH_DIR_NAME and not d.endswith(".fshare-part")
        )
        for is_dir, names in ((True, dirnames), (False, filenames)):
            for name in names:
                scanned += 1
                if scanned > scan_limit or time.time() > deadline or len(hits) >= limit:
                    truncated = True
                    break
                if kw not in name.lower():
                    continue
                full = os.path.join(dirpath, name)
                try:
                    is_dir_real = is_dir and os.path.isdir(full)
                    st = os.stat(full)
                except OSError:
                    continue
                kind = kind_of(name, is_dir_real)
                if type_filter and kind != type_filter:
                    continue
                rel = os.path.relpath(full, root).replace("\\", "/")
                hits.append(entry_dict(name, rel, full, is_dir_real, st))
            if truncated:
                break
        if truncated:
            break
    return hits, scanned, truncated


# ----------------------------------------------------------------------------- 分享链接
SHARE_LOCK = threading.RLock()
SHARE_SESSION_SECONDS = 30 * 86400
SHARE_FAIL_LOCK = threading.Lock()
SHARE_FAILS: dict[str, list] = {}


def data_dir() -> str:
    try:
        return os.path.dirname(os.path.abspath(CONFIG_PATH))
    except Exception:
        return BASE_DIR


def share_store_file() -> str:
    return os.path.join(data_dir(), "shares.json")


def load_share_store() -> dict:
    path = share_store_file()
    data = json_load_safe(path, {})
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("links"), list):
        data["links"] = []
    if not data.get("secret"):
        data["secret"] = secrets.token_hex(32)
        json_dump_atomic(path, data)
    return data


def save_share_store(data: dict) -> None:
    json_dump_atomic(share_store_file(), data)


def public_share(link: dict) -> dict:
    return {k: v for k, v in link.items() if k not in ("password_hash", "password_salt")}


def hash_share_password(password: str, salt: str | None = None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", str(password).encode("utf-8"), bytes.fromhex(salt), 120000
    ).hex()
    return salt, digest


def make_share_token(link: dict) -> str:
    payload = {"lid": link["id"], "exp": int(time.time()) + SHARE_SESSION_SECONDS}
    body = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    secret = load_share_store()["secret"]
    sig = hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()
    return body + "." + sig


def verify_share_token(token: str, link_id: str) -> bool:
    try:
        body, sig = str(token or "").split(".", 1)
        secret = load_share_store()["secret"]
        expect = hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expect):
            return False
        padded = body + "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        return payload.get("lid") == link_id and int(payload.get("exp") or 0) > int(time.time())
    except Exception:
        return False


def find_share_link(link_id: str) -> dict | None:
    link_id = str(link_id or "")
    for link in load_share_store().get("links", []):
        if isinstance(link, dict) and link.get("id") == link_id:
            return link
    return None


def ensure_share_active(link: dict | None, download: bool = True) -> dict:
    if not link:
        raise ApiError(404, "分享不存在或已删除")
    if link.get("revoked"):
        raise ApiError(403, "分享已撤销")
    expire_at = link.get("expire_at")
    if expire_at and int(expire_at) < int(time.time()):
        raise ApiError(403, "分享已过期")
    if download:
        max_downloads = int(link.get("max_downloads") or 0)
        if max_downloads > 0 and int(link.get("downloads") or 0) >= max_downloads:
            raise ApiError(403, "下载次数已用完")
        if not STATE.cfg.get("allow_download", True):
            raise ApiError(403, "电脑端已关闭下载")
    return link


def check_share_password(link: dict, password: str) -> bool:
    if not link.get("password_hash"):
        return True
    if not password:
        return False
    _, digest = hash_share_password(password, link.get("password_salt"))
    return hmac.compare_digest(digest, str(link.get("password_hash") or ""))


def share_fail_key(ip: str, link_id: str) -> str:
    return f"{ip}|{link_id}"


def share_fail_locked(ip: str, link_id: str) -> bool:
    key = share_fail_key(ip, link_id)
    now = time.time()
    with SHARE_FAIL_LOCK:
        item = SHARE_FAILS.get(key)
        return bool(item and item[1] > now)


def share_fail_record(ip: str, link_id: str) -> None:
    key = share_fail_key(ip, link_id)
    now = time.time()
    with SHARE_FAIL_LOCK:
        fails, lock_until = SHARE_FAILS.get(key, [0, 0])
        if lock_until > now:
            return
        fails += 1
        lock_until = now + 900 if fails >= 8 else 0
        SHARE_FAILS[key] = [fails, lock_until]


def share_fail_clear(ip: str, link_id: str) -> None:
    with SHARE_FAIL_LOCK:
        SHARE_FAILS.pop(share_fail_key(ip, link_id), None)


def increment_share_downloads(link_id: str) -> None:
    with SHARE_LOCK:
        data = load_share_store()
        for link in data.get("links", []):
            if link.get("id") == link_id:
                link["downloads"] = int(link.get("downloads") or 0) + 1
                save_share_store(data)
                return


def create_share_link(share_i, rel: str, password: str = "", expire_days=7,
                      max_downloads=0, allow_zip: bool = True, note: str = "") -> dict:
    _, root, target, rel_norm = resolve(share_i, rel)
    if not os.path.exists(target):
        raise ApiError(404, "要分享的文件或文件夹不存在")
    is_dir = os.path.isdir(target)
    salt = digest = None
    if str(password or "").strip():
        salt, digest = hash_share_password(str(password).strip())
    try:
        days = int(expire_days)
    except (TypeError, ValueError):
        days = 7
    if days not in (0, 1, 7, 30, 90):
        days = 7
    try:
        max_dl = max(0, int(max_downloads or 0))
    except (TypeError, ValueError):
        max_dl = 0
    now = int(time.time())
    share_name = STATE.cfg["shares"][int(share_i)]["name"]
    link = {
        "id": secrets.token_urlsafe(9),
        "share": int(share_i),
        "path": rel_norm,
        "name": os.path.basename(target) if rel_norm else share_name,
        "is_dir": is_dir,
        "password_salt": salt,
        "password_hash": digest,
        "expire_at": now + days * 86400 if days > 0 else None,
        "max_downloads": max_dl,
        "downloads": 0,
        "allow_zip": bool(allow_zip),
        "note": str(note or "")[:200],
        "created_at": now,
        "revoked": False,
    }
    with SHARE_LOCK:
        data = load_share_store()
        data["links"].insert(0, link)
        save_share_store(data)
    return public_share(link)


def _share_expire_days(expire_days) -> int:
    try:
        days = int(expire_days)
    except (TypeError, ValueError):
        days = 7
    return days if days in (0, 1, 7, 30, 90) else 7


def _share_password_fields(password: str):
    password = str(password or "").strip()
    if not password:
        return None, None
    return hash_share_password(password)


def backup_share_store_once() -> None:
    path = share_store_file()
    backup = path + ".bak_v130"
    if os.path.exists(path) and not os.path.exists(backup):
        try:
            shutil.copy2(path, backup)
        except OSError:
            pass


def create_multi_share_link(share_i, paths, password: str = "", expire_days=7,
                            max_downloads=0, allow_zip: bool = True, note: str = "") -> dict:
    if not isinstance(paths, list) or not paths:
        raise ApiError(400, "请至少选择一个文件或文件夹")
    if len(paths) > 100:
        raise ApiError(400, "一次最多分享 100 项")

    items = []
    seen = set()
    for raw in paths:
        rel = str(raw or "").strip()
        if not rel or rel in seen:
            continue
        seen.add(rel)
        _, _, target, rel_norm = resolve(share_i, rel)
        if not os.path.exists(target):
            raise ApiError(404, f"文件不存在：{rel}")
        is_dir = os.path.isdir(target)
        st = os.stat(target)
        items.append({
            "path": rel_norm,
            "name": os.path.basename(target),
            "dir": is_dir,
            "size": 0 if is_dir else int(st.st_size),
        })
    if not items:
        raise ApiError(400, "没有可分享的有效项目")

    salt, digest = _share_password_fields(password)
    days = _share_expire_days(expire_days)
    try:
        max_dl = max(0, int(max_downloads or 0))
    except (TypeError, ValueError):
        max_dl = 0
    now = int(time.time())
    name = items[0]["name"] if len(items) == 1 else f"已选 {len(items)} 项"
    link = {
        "id": secrets.token_urlsafe(9),
        "mode": "multi",
        "share": int(share_i),
        "path": "",
        "name": name,
        "is_dir": False,
        "items": items,
        "password_salt": salt,
        "password_hash": digest,
        "expire_at": now + days * 86400 if days > 0 else None,
        "max_downloads": max_dl,
        "downloads": 0,
        "allow_zip": bool(allow_zip),
        "note": str(note or "")[:200],
        "created_at": now,
        "revoked": False,
    }
    with SHARE_LOCK:
        backup_share_store_once()
        data = load_share_store()
        data["links"].insert(0, link)
        save_share_store(data)
    return public_share(link)


def create_collect_share_link(share_i, rel: str, password: str = "", expire_days=7,
                              max_uploads=0, max_file_size=0, note: str = "") -> dict:
    _, root, target, rel_norm = resolve(share_i, rel)
    if not os.path.isdir(target):
        raise ApiError(404, "收集链接只能绑定文件夹")

    salt, digest = _share_password_fields(password)
    days = _share_expire_days(expire_days)
    try:
        max_up = max(0, int(max_uploads or 0))
    except (TypeError, ValueError):
        max_up = 0
    try:
        max_size = max(0, int(max_file_size or 0))
    except (TypeError, ValueError):
        max_size = 0

    now = int(time.time())
    share_name = STATE.cfg["shares"][int(share_i)]["name"]
    name = os.path.basename(target) if rel_norm else share_name
    link = {
        "id": secrets.token_urlsafe(9),
        "mode": "collect",
        "share": int(share_i),
        "path": rel_norm,
        "name": name + " 文件收集",
        "is_dir": True,
        "upload_only": True,
        "password_salt": salt,
        "password_hash": digest,
        "expire_at": now + days * 86400 if days > 0 else None,
        "max_uploads": max_up,
        "uploads": 0,
        "max_file_size": max_size,
        "upload_log": [],
        "note": str(note or "")[:200],
        "created_at": now,
        "revoked": False,
    }
    with SHARE_LOCK:
        backup_share_store_once()
        data = load_share_store()
        data["links"].insert(0, link)
        save_share_store(data)
    return public_share(link)


def revoke_share_link(link_id: str, revoked: bool = True) -> dict:
    with SHARE_LOCK:
        data = load_share_store()
        for link in data.get("links", []):
            if link.get("id") == link_id:
                link["revoked"] = bool(revoked)
                save_share_store(data)
                return public_share(link)
    raise ApiError(404, "分享不存在")


def revoke_all_share_links() -> int:
    with SHARE_LOCK:
        data = load_share_store()
        count = 0
        for link in data.get("links", []):
            if not link.get("revoked"):
                link["revoked"] = True
                count += 1
        if count:
            save_share_store(data)
        return count


def delete_share_link(link_id: str) -> None:
    with SHARE_LOCK:
        data = load_share_store()
        before = len(data.get("links", []))
        data["links"] = [x for x in data.get("links", []) if x.get("id") != link_id]
        if len(data["links"]) == before:
            raise ApiError(404, "分享不存在")
        save_share_store(data)


def resolve_multi_share_path(link: dict, sub: str = ""):
    sub = norm_slashes(sub or "").strip("/")
    if not sub:
        raise ApiError(400, "缺少文件路径")
    _, _, target, target_rel = resolve(link["share"], sub)
    for item in link.get("items") or []:
        item_path = norm_slashes(str(item.get("path") or "")).strip("/")
        if not item_path:
            continue
        _, _, item_abs, _ = resolve(link["share"], item_path)
        if target_rel == item_path or is_under(item_abs, target):
            if not os.path.exists(target):
                raise ApiError(404, "分享文件已不存在")
            return item_abs, target, target_rel
    raise ApiError(403, "不在本次分享清单内")


def resolve_share_path(link: dict, sub: str = ""):
    mode = link.get("mode") or "path"
    if mode == "collect":
        raise ApiError(403, "这是文件收集链接，仅支持上传")
    if mode == "multi":
        return resolve_multi_share_path(link, sub)

    base_rel = str(link.get("path") or "")
    _, _, base_abs, _ = resolve(link["share"], base_rel)
    sub = norm_slashes(sub or "").strip("/")
    combined = join_rel(base_rel, sub) if sub else base_rel
    _, _, target, _ = resolve(link["share"], combined)
    if not is_under(base_abs, target):
        raise ApiError(403, "非法分享路径")
    if os.path.isfile(base_abs) and sub:
        raise ApiError(404, "这是单个文件分享")
    inside = "" if os.path.abspath(target) == os.path.abspath(base_abs) else \
        os.path.relpath(target, base_abs).replace("\\", "/")
    return base_abs, target, inside


def list_share_dir(link: dict, sub: str = "") -> dict:
    mode = link.get("mode") or "path"
    if mode == "collect":
        return {
            "ok": True,
            "upload_only": True,
            "name": link.get("name"),
            "path": "",
            "entries": [],
            "can_zip": False,
            "max_uploads": int(link.get("max_uploads") or 0),
            "uploads": int(link.get("uploads") or 0),
            "max_file_size": int(link.get("max_file_size") or 0),
        }

    sub = norm_slashes(sub or "").strip("/")
    if mode == "multi" and not sub:
        entries = []
        for item in link.get("items") or []:
            rel = str(item.get("path") or "")
            try:
                _, _, full, _ = resolve(link["share"], rel)
                exists = os.path.exists(full)
                st = os.stat(full) if exists else None
                entries.append({
                    "name": item.get("name") or os.path.basename(rel),
                    "rel": rel,
                    "dir": bool(item.get("dir")),
                    "size": int(item.get("size") or 0),
                    "mtime": int(st.st_mtime) if st else 0,
                    "kind": kind_of(str(item.get("name") or rel), bool(item.get("dir"))),
                    "exists": exists,
                })
            except ApiError:
                entries.append({
                    "name": item.get("name") or os.path.basename(rel),
                    "rel": rel,
                    "dir": bool(item.get("dir")),
                    "size": int(item.get("size") or 0),
                    "mtime": 0,
                    "kind": "dir" if item.get("dir") else "file",
                    "exists": False,
                })
        return {
            "ok": True,
            "multi": True,
            "single_file": False,
            "name": link.get("name"),
            "path": "",
            "parent": "",
            "entries": entries,
            "can_zip": bool(link.get("allow_zip", True)),
        }

    base_abs, target, inside = resolve_share_path(link, sub)
    if not os.path.exists(target):
        raise ApiError(404, "分享内容不存在")
    if os.path.isfile(target):
        return {
            "ok": True, "single_file": True, "name": link.get("name"),
            "path": "", "entries": [entry_dict(os.path.basename(target), "", target, False)],
            "can_zip": False,
        }
    entries = []
    try:
        names = sorted(os.listdir(target), key=lambda n: n.lower())
    except PermissionError:
        raise ApiError(403, "没有权限读取这个目录")
    for name in names:
        if name in SKIP_NAMES or name == TRASH_DIR_NAME or name.endswith(".fshare-part"):
            continue
        full = os.path.join(target, name)
        try:
            is_dir = os.path.isdir(full)
            rel = join_rel(inside, name)
            entries.append(entry_dict(name, rel, full, is_dir))
        except OSError:
            continue
    entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
    return {
        "ok": True, "single_file": False, "name": link.get("name"),
        "path": inside,
        "parent": inside.rsplit("/", 1)[0] if "/" in inside else "",
        "entries": entries,
        "can_zip": bool(link.get("allow_zip", True)),
    }


def zip_directory_to_temp(target: str):
    import zipfile
    top = os.path.basename(os.path.normpath(target)) or "share"
    zdir = tempfile.mkdtemp(prefix="fshare_share_zip_")
    zpath = os.path.join(zdir, top + ".zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames[:] = [d for d in dirnames if d not in SKIP_NAMES and d != TRASH_DIR_NAME]
            for fn in filenames:
                if fn in SKIP_NAMES or fn.endswith(".fshare-part"):
                    continue
                full = os.path.join(dirpath, fn)
                if not os.path.isfile(full):
                    continue
                arc = os.path.join(top, os.path.relpath(full, target))
                z.write(full, arc)
    return zdir, zpath


def zip_items_to_temp(share_i, items, zip_name: str = "FShare多文件分享"):
    import zipfile
    zdir = tempfile.mkdtemp(prefix="fshare_multi_zip_")
    safe_name = re.sub(r'[\\/:*?"<>|]+', "_", zip_name).strip() or "FShare分享"
    zpath = os.path.join(zdir, safe_name + ".zip")
    used = set()

    def unique_arc(name: str) -> str:
        name = name.replace("\\", "/").lstrip("/")
        stem, slash, tail = name.rpartition("/")
        base, dot, ext = tail.rpartition(".")
        if not dot:
            base, ext = tail, ""
        candidate = name
        n = 1
        while candidate.lower() in used:
            suffix = f"({n})"
            tail_new = f"{base}{suffix}{'.' + ext if ext else ''}"
            candidate = f"{stem}/{tail_new}" if stem else tail_new
            n += 1
        used.add(candidate.lower())
        return candidate

    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
        for item in items or []:
            rel = str(item.get("path") or "")
            _, _, full, rel_norm = resolve(share_i, rel)
            if not os.path.exists(full):
                continue
            top_name = os.path.basename(full)
            if os.path.isfile(full):
                z.write(full, unique_arc(top_name))
            elif os.path.isdir(full):
                for dirpath, dirnames, filenames in os.walk(full):
                    dirnames[:] = [d for d in dirnames if d not in SKIP_NAMES and d != TRASH_DIR_NAME]
                    for fn in filenames:
                        if fn in SKIP_NAMES or fn.endswith(".fshare-part"):
                            continue
                        src = os.path.join(dirpath, fn)
                        if not os.path.isfile(src):
                            continue
                        arc_rel = os.path.relpath(src, full).replace("\\", "/")
                        z.write(src, unique_arc(f"{top_name}/{arc_rel}"))
    return zdir, zpath


ARCHIVE_TAR_SUFFIXES = (
    ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".tar",
)
ARCHIVE_SINGLE_SUFFIXES = (".gz", ".bz2", ".xz")
ARCHIVE_MAX_FILES = 100_000
ARCHIVE_MAX_TOTAL_SIZE = 20 * 1024 ** 3


def archive_kind(name: str) -> str:
    low = str(name or "").lower()
    if low.endswith(".zip"):
        return "zip"
    if low.endswith(ARCHIVE_TAR_SUFFIXES):
        return "tar"
    if low.endswith(".7z") or low.endswith(".rar"):
        return "external"
    if low.endswith(ARCHIVE_SINGLE_SUFFIXES):
        return "stream"
    return ""


def archive_destination_stem(name: str) -> str:
    base = os.path.basename(str(name or ""))
    low = base.lower()
    for suf in ARCHIVE_TAR_SUFFIXES:
        if low.endswith(suf):
            return base[:-len(suf)] or "解压结果"
    stem, ext = split_filename(base)
    if ext.lower() in ("zip", "rar", "7z", "gz", "bz2", "xz"):
        return stem or "解压结果"
    return stem or "解压结果"


def clean_extract_folder_name(custom: str | None, default: str) -> str:
    raw = str(custom if custom is not None else default).strip()
    if not raw:
        raw = str(default or "解压结果")
    # 只允许作为目标目录下的一级文件夹名，不允许调用方传入相对路径。
    normalized = norm_slashes(raw).replace("\\", "/")
    if "/" in normalized or normalized in (".", ".."):
        raise ApiError(400, "解压文件夹名称不能包含路径分隔符")
    parts = validate_archive_member_name(normalized)
    if len(parts) != 1:
        raise ApiError(400, "解压文件夹名称不合法")
    name = parts[0].strip().rstrip(". ")
    if not name:
        name = str(default or "解压结果")
    if len(name) > 120:
        name = name[:120].rstrip(". ") or "解压结果"
    return name


def validate_archive_member_name(name: str) -> list[str]:
    raw = norm_slashes(str(name or "")).replace("\\", "/")
    parts: list[str] = []
    for part in raw.split("/"):
        part = part.strip()
        if not part or part == ".":
            continue
        if part == ".." or re.match(r"^[A-Za-z]:$", part):
            raise ApiError(400, "压缩包包含非法路径")
        if INVALID_NAME_RE.search(part):
            raise ApiError(400, "压缩包包含非法文件名")
        parts.append(part)
    return parts


def unique_member_rel(parts: list[str], assigned: set[str], is_dir: bool = False) -> str:
    rel = "/".join(parts)
    key = rel.lower()
    if is_dir or key not in assigned:
        if not is_dir:
            assigned.add(key)
        return rel

    parent = "/".join(parts[:-1])
    base = parts[-1]
    stem, ext = split_filename(base)
    n = 1
    while True:
        tail = f"{stem}({n})" + (("." + ext) if ext else "")
        candidate_parts = parts[:-1] + [tail]
        candidate = "/".join(candidate_parts)
        if candidate.lower() not in assigned:
            assigned.add(candidate.lower())
            return candidate
        n += 1


def ensure_extract_target(share_root: str, stage_path: str, rel_path: str) -> str:
    abs_path = os.path.abspath(os.path.join(stage_path, *rel_path.split("/")))
    if not is_under(stage_path, abs_path) or not is_under(share_root, abs_path):
        raise ApiError(400, "压缩包路径越界")
    return abs_path


def find_external_extractor(archive_path: str = "") -> tuple[str, str]:
    """返回 (可执行文件, 类型)。优先 7-Zip，RAR 再兼容本机 WinRAR/UnRAR。"""
    low = str(archive_path or "").lower()

    seven_zip = shutil.which("7z") or shutil.which("7z.exe")
    if not seven_zip:
        for cand in (
            r"C:\Program Files\7-Zip\7z.exe",
            r"C:\Program Files (x86)\7-Zip\7z.exe",
        ):
            if os.path.isfile(cand):
                seven_zip = cand
                break
    if seven_zip:
        return seven_zip, "7z"

    if low.endswith(".rar"):
        for cand in (
            shutil.which("unrar") or shutil.which("UnRAR.exe"),
            r"C:\Program Files\WinRAR\UnRAR.exe",
            r"C:\Program Files\WinRAR\Rar.exe",
            r"C:\Program Files (x86)\WinRAR\UnRAR.exe",
            r"C:\Program Files (x86)\WinRAR\Rar.exe",
        ):
            if cand and os.path.isfile(cand):
                kind = "unrar" if os.path.basename(cand).lower().startswith("unrar") else "rar"
                return cand, kind

    # Windows 10/11 自带 bsdtar/libarchive，可兜底处理部分 7z/tar/zip。
    tar_exe = shutil.which("tar") or shutil.which("tar.exe")
    if not tar_exe:
        sys_root = os.environ.get("SystemRoot", r"C:\Windows")
        cand = os.path.join(sys_root, "System32", "tar.exe")
        if os.path.isfile(cand):
            tar_exe = cand
    if tar_exe and (low.endswith(".7z") or low.endswith(".rar")):
        return tar_exe, "bsdtar"

    return "", ""


def count_directory_output(path: str) -> tuple[int, int]:
    count = total = 0
    for dp, _, fns in os.walk(path):
        for fn in fns:
            fp = os.path.join(dp, fn)
            try:
                if os.path.isfile(fp):
                    count += 1
                    total += os.path.getsize(fp)
            except OSError:
                pass
    return count, total


def compress_selected(share_i, paths: list[str], dest_rel: str = "",
                      archive_name: str = "") -> dict:
    import zipfile
    if not isinstance(paths, list) or not paths:
        raise ApiError(400, "请选择要压缩的文件或文件夹")

    resolved: list[tuple[str, str, str]] = []
    for raw in paths:
        rel = str(raw or "").strip()
        if not rel:
            continue
        _, _, abs_path, rel_norm = resolve(share_i, rel)
        if not os.path.exists(abs_path):
            raise ApiError(404, f"不存在：{rel_norm}")
        resolved.append((abs_path, rel_norm, os.path.basename(abs_path)))
    if not resolved:
        raise ApiError(400, "没有可压缩的有效项目")

    if dest_rel:
        _, root, out_dir, dest_norm = resolve(share_i, dest_rel)
        if not os.path.isdir(out_dir):
            raise ApiError(404, "压缩目标目录不存在")
    else:
        _, root, first_abs, first_rel = resolve(share_i, resolved[0][1])
        out_dir = os.path.dirname(first_abs)
        dest_norm = first_rel.rsplit("/", 1)[0] if "/" in first_rel else ""

    raw_name = str(archive_name or "").strip()
    if raw_name:
        name = validate_file_name(raw_name)
        if not name.lower().endswith(".zip"):
            name += ".zip"
    else:
        if len(resolved) == 1:
            base = resolved[0][2]
            stem, _ = split_filename(base)
            name = (stem or "压缩包") + ".zip"
        else:
            dir_name = os.path.basename(out_dir) or "FShare压缩包"
            name = dir_name + ".zip"
    final_path = unique_path(os.path.join(out_dir, name))
    final_name = os.path.basename(final_path)
    tmp_path = final_path + ".fshare-part"
    used_arcs: set[str] = set()
    file_count = total_size = 0

    def arc_name(rel: str) -> str:
        rel = rel.replace("\\", "/").lstrip("/")
        parent, _, base = rel.rpartition("/")
        stem, dot, ext = base.rpartition(".")
        candidate = rel
        n = 1
        while candidate.lower() in used_arcs:
            suffix = f"({n})"
            new_base = f"{stem}{suffix}{'.' + ext if dot else ''}"
            candidate = f"{parent}/{new_base}" if parent else new_base
            n += 1
        used_arcs.add(candidate.lower())
        return candidate

    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=1, allowZip64=True) as z:
            for abs_path, _rel, base in resolved:
                if os.path.abspath(abs_path) == os.path.abspath(final_path):
                    continue
                if os.path.isfile(abs_path):
                    z.write(abs_path, arc_name(base))
                    file_count += 1
                    total_size += os.path.getsize(abs_path)
                elif os.path.isdir(abs_path):
                    top = base
                    for dp, dirnames, filenames in os.walk(abs_path):
                        dirnames[:] = [
                            d for d in dirnames
                            if d not in SKIP_NAMES and d != TRASH_DIR_NAME
                        ]
                        for fn in filenames:
                            if fn in SKIP_NAMES or fn.endswith(".fshare-part"):
                                continue
                            src = os.path.join(dp, fn)
                            if not os.path.isfile(src):
                                continue
                            if os.path.abspath(src) == os.path.abspath(final_path):
                                continue
                            inside = os.path.relpath(src, abs_path).replace("\\", "/")
                            z.write(src, arc_name(f"{top}/{inside}"))
                            file_count += 1
                            try:
                                total_size += os.path.getsize(src)
                            except OSError:
                                pass
        os.replace(tmp_path, final_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise

    rel_out = join_rel(dest_norm, final_name)
    return {
        "ok": True, "rel": rel_out, "name": final_name,
        "size": os.path.getsize(final_path), "files": file_count,
        "source_size": total_size,
    }


def extract_archive_file(share_i, archive_rel: str, target_share=None,
                         dest_rel: str | None = None, output_name: str | None = None) -> dict:
    if not str(archive_rel or "").strip():
        raise ApiError(400, "请选择要解压的压缩包")
    source_i, source_root, archive_path, archive_norm = resolve(share_i, archive_rel)
    if not os.path.isfile(archive_path):
        raise ApiError(404, "压缩包不存在")
    if target_share is None or str(target_share).strip() == "":
        target_share = source_i
    try:
        target_share = int(target_share)
    except (TypeError, ValueError):
        raise ApiError(400, "目标共享无效")
    if dest_rel is None:
        # 兼容旧客户端：未传 dest 时默认解压到压缩包所在目录。
        dest_rel = archive_norm.rsplit("/", 1)[0] if "/" in archive_norm else ""
    _, target_root, target_abs, target_norm = resolve(target_share, str(dest_rel))
    if not os.path.isdir(target_abs):
        raise ApiError(404, "解压目标文件夹不存在")

    kind = archive_kind(os.path.basename(archive_path))
    if not kind:
        raise ApiError(400, "仅支持 ZIP、TAR、TAR.GZ、TGZ、TAR.BZ2、TAR.XZ、GZ；RAR/7Z 需电脑安装 7-Zip")

    default_folder = archive_destination_stem(archive_path)
    folder_name = clean_extract_folder_name(output_name, default_folder)
    final_path = unique_path(os.path.join(target_abs, folder_name))
    stage_path = tempfile.mkdtemp(prefix=".fshare_extract_", dir=target_abs)
    assigned: set[str] = set()
    file_count = dir_count = total_size = 0

    try:
        if kind == "zip":
            import zipfile
            if not zipfile.is_zipfile(archive_path):
                raise ApiError(400, "ZIP 文件已损坏或不是有效 ZIP")
            with zipfile.ZipFile(archive_path) as z:
                infos = z.infolist()
                if len(infos) > ARCHIVE_MAX_FILES:
                    raise ApiError(400, "压缩包文件数量超过 100000 限制")
                declared_size = sum(int(i.file_size or 0) for i in infos)
                if declared_size > ARCHIVE_MAX_TOTAL_SIZE:
                    raise ApiError(400, "解压后总大小超过 20GB 限制")
                for info in infos:
                    if info.flag_bits & 0x1:
                        raise ApiError(400, "加密压缩包暂不支持，请先在电脑上解密")
                    mode = (info.external_attr >> 16) & 0xFFFF
                    if stat.S_ISLNK(mode) or stat.S_ISCHR(mode) or stat.S_ISBLK(mode) or stat.S_ISFIFO(mode):
                        raise ApiError(400, "压缩包包含链接或设备文件，已阻止解压")
                    raw_name = info.filename
                    if not (info.flag_bits & 0x800):
                        try:
                            raw_name = info.filename.encode("cp437").decode("gbk")
                        except (UnicodeEncodeError, UnicodeDecodeError):
                            pass
                    parts = validate_archive_member_name(raw_name)
                    if not parts:
                        continue
                    if info.is_dir():
                        dir_rel = unique_member_rel(parts, assigned, True)
                        os.makedirs(ensure_extract_target(target_root, stage_path, dir_rel), exist_ok=True)
                        dir_count += 1
                        continue
                    if int(info.file_size or 0) > ARCHIVE_MAX_TOTAL_SIZE:
                        raise ApiError(400, "压缩包内单文件过大")
                    rel = unique_member_rel(parts, assigned, False)
                    target = ensure_extract_target(target_root, stage_path, rel)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with z.open(info) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out, 1024 * 1024)
                    file_count += 1
                    total_size += int(info.file_size or os.path.getsize(target))

        elif kind == "tar":
            import tarfile
            with tarfile.open(archive_path, "r:*") as tf:
                members = tf.getmembers()
                if len(members) > ARCHIVE_MAX_FILES:
                    raise ApiError(400, "压缩包文件数量超过 100000 限制")
                declared_size = sum(int(m.size or 0) for m in members)
                if declared_size > ARCHIVE_MAX_TOTAL_SIZE:
                    raise ApiError(400, "解压后总大小超过 20GB 限制")
                for member in members:
                    if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                        raise ApiError(400, "TAR 包含链接或设备文件，已阻止解压")
                    parts = validate_archive_member_name(member.name)
                    if not parts:
                        continue
                    if member.isdir():
                        rel = unique_member_rel(parts, assigned, True)
                        os.makedirs(ensure_extract_target(target_root, stage_path, rel), exist_ok=True)
                        dir_count += 1
                    elif member.isfile():
                        rel = unique_member_rel(parts, assigned, False)
                        target = ensure_extract_target(target_root, stage_path, rel)
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        src = tf.extractfile(member)
                        if src is None:
                            continue
                        with src, open(target, "wb") as out:
                            shutil.copyfileobj(src, out, 1024 * 1024)
                        file_count += 1
                        total_size += int(member.size or os.path.getsize(target))

        elif kind == "stream":
            import bz2
            import gzip
            import lzma
            archive_basename = os.path.basename(archive_path)
            inner_name = archive_basename
            for suf in ARCHIVE_SINGLE_SUFFIXES:
                if archive_basename.lower().endswith(suf):
                    inner_name = archive_basename[:-len(suf)]
                    break
            if not inner_name or inner_name.lower() == archive_basename.lower():
                inner_name += "_解压"
            parts = validate_archive_member_name(inner_name)
            target = ensure_extract_target(target_root, stage_path, "/".join(parts))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            opener = {"gz": gzip.open, "bz2": bz2.open, "xz": lzma.open}[archive_path.lower().rsplit(".", 1)[-1]]
            with opener(archive_path, "rb") as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
            file_count = 1
            total_size = os.path.getsize(target)

        else:
            extractor, tool_kind = find_external_extractor(archive_path)
            if not extractor:
                if archive_path.lower().endswith(".rar"):
                    raise ApiError(415, "RAR 解压需要电脑安装 WinRAR 或 7-Zip；也可先在电脑上解压后上传")
                raise ApiError(415, "7Z 解压需要电脑安装 7-Zip；也可先在电脑上解压后上传")

            if tool_kind == "7z":
                cmd = [extractor, "x", archive_path, f"-o{stage_path}", "-y", "-bso0", "-bsp0"]
                allowed_codes = {0}
            elif tool_kind in ("unrar", "rar"):
                # 目标目录必须以分隔符结尾；-y 全部确认，stdin 置空避免加密包卡在密码输入。
                cmd = [extractor, "x", "-y", "-idq", archive_path, stage_path + os.sep]
                allowed_codes = {0, 1}
            else:
                cmd = [extractor, "-xf", archive_path, "-C", stage_path]
                allowed_codes = {0}

            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=1800,
                stdin=subprocess.DEVNULL,
            )
            if proc.returncode not in allowed_codes:
                detail = proc.stderr.decode("gbk", "replace") or proc.stdout.decode("gbk", "replace")
                detail = " ".join(detail.split())[-300:]
                if "password" in detail.lower() or "密码" in detail:
                    raise ApiError(400, "加密压缩包暂不支持，请先在电脑上解密")
                raise ApiError(400, "解压失败：" + (detail or ("退出码 %s" % proc.returncode)))
            file_count, total_size = count_directory_output(stage_path)

        if file_count == 0 and dir_count == 0:
            raise ApiError(400, "压缩包为空")
        os.rename(stage_path, final_path)
    except Exception:
        shutil.rmtree(stage_path, ignore_errors=True)
        raise

    final_name = os.path.basename(final_path)
    return {
        "ok": True,
        "share": target_share,
        "rel": join_rel(target_norm, final_name),
        "name": final_name,
        "files": file_count,
        "dirs": dir_count,
        "size": total_size,
    }


# ----------------------------------------------------------------------------- 缩略图
def make_thumb(src: str) -> str | None:
    if not HAS_PIL:
        return None
    try:
        # Pillow 是可选依赖，probe_pil() 只负责探测；这里必须在函数内导入 Image。
        from PIL import Image, ImageOps
        st = os.stat(src)
        key = hashlib.sha1(f"{src}|{int(st.st_mtime)}|{st.st_size}|{STATE.cfg['thumb_size']}".encode("utf-8")).hexdigest()
        out = os.path.join(STATE.thumb_dir, key + ".jpg")
        if os.path.exists(out) and os.path.getsize(out) > 0:
            return out
        tmp = out + ".tmp"
        size = STATE.cfg["thumb_size"]
        with Image.open(src) as im:
            # 手机照片的方向写在 EXIF 里；不转置会导致缩略图/预览方向错误。
            im = ImageOps.exif_transpose(im)
            im = im.convert("RGB")
            im.thumbnail((size, size))
            im.save(tmp, "JPEG", quality=82, optimize=True)
        os.replace(tmp, out)
        return out
    except Exception:
        return None


# ----------------------------------------------------------------------------- 网络工具
def local_ips() -> list[str]:
    ips: set[str] = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except Exception:
        pass
    return sorted(ips)


def global_ipv6() -> list[str]:
    """本机可对外的全局 IPv6（fe80/fd00 这些不算）"""
    out: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET6):
            ip = info[4][0].split("%")[0]
            low = ip.lower()
            if low.startswith(("fe80", "fd", "fc", "::1")):
                continue
            out.add(ip)
    except Exception:
        pass
    return sorted(out)


_NET_SNAP = {"ts": 0.0, "v4": [], "v6": []}


def net_snapshot():
    """内网 IPv4 / 公网 IPv6，20 秒缓存（/api/ping 会被手机反复探测）"""
    now = time.time()
    if now - _NET_SNAP["ts"] > 20:
        _NET_SNAP["v4"] = local_ips()
        _NET_SNAP["v6"] = global_ipv6()[:3]
        _NET_SNAP["ts"] = now
    return _NET_SNAP["v4"], _NET_SNAP["v6"]


def discovery_loop(discovery_port: int, http_port: int) -> None:
    """局域网自动发现：手机发广播 FSHARE_DISCOVER，这里回一句端口信息。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("", discovery_port))
    except OSError:
        return
    payload = json.dumps({"app": APP_NAME, "port": http_port, "host": socket.gethostname()}).encode("utf-8")
    while True:
        try:
            data, addr = s.recvfrom(1024)
        except OSError:
            return
        except Exception:
            continue
        if b"FSHARE_DISCOVER" in data.upper():
            try:
                s.sendto(payload, addr)
            except Exception:
                pass


# ----------------------------------------------------------------------------- 操作日志 / 登录设备
SENSITIVE_KEY_RE = re.compile(r"(password|passwd|token|secret|cookie|authorization|k$)", re.I)


def sanitize_log_data(value, depth: int = 0):
    if depth > 4:
        return "..."
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if SENSITIVE_KEY_RE.search(str(k)):
                out[str(k)] = "***"
            else:
                out[str(k)] = sanitize_log_data(v, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_log_data(v, depth + 1) for v in list(value)[:50]]
    if isinstance(value, str):
        return value[:800]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:800]


def add_op_log(action: str, detail=None, ip: str = "", ua: str = "") -> None:
    entry = {
        "ts": int(time.time()),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "action": str(action or "")[:80],
        "ip": str(ip or "")[:64],
        "ua": str(ua or "")[:300],
        "detail": sanitize_log_data(detail or {}),
    }
    line = json.dumps(entry, ensure_ascii=False)
    try:
        with LOG_LOCK:
            with open(OP_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            try:
                if os.path.getsize(OP_LOG_PATH) > 2_000_000:
                    lines = open(OP_LOG_PATH, "r", encoding="utf-8", errors="replace").readlines()
                    with open(OP_LOG_PATH, "w", encoding="utf-8") as f:
                        f.writelines(lines[-1200:])
            except OSError:
                pass
    except OSError:
        pass


def read_op_logs(limit: int = 100, action: str = "", keyword: str = "") -> list[dict]:
    limit = max(1, min(int(limit or 100), 500))
    if not os.path.exists(OP_LOG_PATH):
        return []
    action = (action or "").strip()
    keyword = (keyword or "").strip().lower()
    out = []
    try:
        with open(OP_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if action and item.get("action") != action:
                    continue
                if keyword and keyword not in json.dumps(item, ensure_ascii=False).lower():
                    continue
                out.append(item)
    except OSError:
        return []
    out.reverse()
    return out[:limit]


def auth_epoch(cfg: dict | None = None) -> int:
    try:
        return max(0, int((cfg or STATE.cfg).get("auth_epoch") or 0))
    except (TypeError, ValueError):
        return 0


def global_auth_token(cfg: dict | None = None) -> str:
    cfg = cfg or STATE.cfg
    pwd = str(cfg.get("password") or "")
    epoch = auth_epoch(cfg)
    raw = "fshare:" + pwd + ((":" + str(epoch)) if epoch else "")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def load_login_sessions() -> dict:
    data = json_load_safe(SESSIONS_PATH, {"sessions": []})
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), list):
        return {"sessions": []}
    now = int(time.time())
    kept = []
    changed = False
    for s in data["sessions"]:
        if not isinstance(s, dict) or not s.get("token_hash"):
            changed = True
            continue
        expires = int(s.get("expires_at") or 0)
        if expires and expires < now:
            changed = True
            continue
        kept.append(s)
    result = {"sessions": kept}
    if changed:
        save_login_sessions(result)
    return result


def save_login_sessions(data: dict) -> None:
    json_dump_atomic(SESSIONS_PATH, data)


def public_session(s: dict, current_sid: str = "") -> dict:
    return {
        "sid": s.get("sid"),
        "device_name": s.get("device_name") or "未知设备",
        "device_id": s.get("device_id") or "",
        "ip": s.get("ip") or "",
        "ua": s.get("ua") or "",
        "created_at": s.get("created_at") or 0,
        "last_active": s.get("last_active") or 0,
        "current": bool(current_sid and s.get("sid") == current_sid),
    }


def create_login_session(ip: str, ua: str, device_id: str = "", device_name: str = "") -> tuple[str, dict]:
    token = secrets.token_hex(24)
    now = int(time.time())
    sess = {
        "sid": secrets.token_hex(8),
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "device_id": str(device_id or "")[:120],
        "device_name": str(device_name or "")[:120] or "未知设备",
        "ip": str(ip or "")[:64],
        "ua": str(ua or "")[:300],
        "created_at": now,
        "last_active": now,
        "expires_at": now + 90 * 86400,
    }
    with SESSION_LOCK:
        data = load_login_sessions()
        sessions = data.get("sessions") or []
        if device_id:
            sessions = [x for x in sessions if x.get("device_id") != device_id]
        sessions.append(sess)
        data["sessions"] = sessions[-100:]
        save_login_sessions(data)
    return token, sess


def find_login_session(token: str) -> dict | None:
    if not token:
        return None
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = int(time.time())
    with SESSION_LOCK:
        data = load_login_sessions()
        changed = False
        for s in data.get("sessions") or []:
            if hmac.compare_digest(str(s.get("token_hash") or ""), digest):
                if int(s.get("expires_at") or 0) and int(s["expires_at"]) < now:
                    return None
                if now - int(s.get("last_active") or 0) > 60:
                    s["last_active"] = now
                    changed = True
                if changed:
                    save_login_sessions(data)
                return s
    return None


def revoke_login_session(sid: str) -> bool:
    with SESSION_LOCK:
        data = load_login_sessions()
        before = len(data.get("sessions") or [])
        data["sessions"] = [x for x in data.get("sessions") or [] if x.get("sid") != sid]
        save_login_sessions(data)
        return len(data["sessions"]) < before


def revoke_all_login_sessions() -> int:
    with SESSION_LOCK:
        data = load_login_sessions()
        count = len(data.get("sessions") or [])
        data["sessions"] = []
        save_login_sessions(data)
        return count


# ----------------------------------------------------------------------------- 空间分析
def dir_category(ext: str, is_dir: bool) -> str:
    if is_dir:
        return "folder"
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in DOC_EXT:
        return "doc"
    if ext in ARCHIVE_EXT:
        return "archive"
    if ext in CODE_EXT:
        return "code"
    return "other"


def hash_file_part(path: str, start: int = 0, size: int = 65536) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        f.seek(start)
        remain = size
        while remain > 0:
            chunk = f.read(min(1024 * 1024, remain))
            if not chunk:
                break
            h.update(chunk)
            remain -= len(chunk)
    return h.hexdigest()


def scan_storage(root: str, top_n: int = 40, dup_limit: int = 100) -> dict:
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        raise ApiError(404, "共享目录不存在")
    top_n = max(10, min(int(top_n or 40), 100))
    dup_limit = max(10, min(int(dup_limit or 100), 300))
    categories: dict[str, dict] = {}
    size_groups: dict[int, list[dict]] = {}
    largest: list[dict] = []
    empty_dirs: list[str] = []
    total_files = total_dirs = scanned = 0
    truncated = False
    scan_limit = 120000

    for dp, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in SKIP_NAMES and d != TRASH_DIR_NAME]
        total_dirs += len(dirnames)
        if dp != root and not dirnames and not filenames:
            rel = os.path.relpath(dp, root).replace("\\", "/")
            if rel != ".":
                empty_dirs.append(rel)
        for fn in filenames:
            if fn in SKIP_NAMES or fn.startswith(".fshare-"):
                continue
            full = os.path.join(dp, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if not os.path.isfile(full):
                continue
            scanned += 1
            if scanned > scan_limit:
                truncated = True
                break
            rel = os.path.relpath(full, root).replace("\\", "/")
            ext = ext_of(fn)
            cat = dir_category(ext, False)
            c = categories.setdefault(cat, {"count": 0, "size": 0})
            c["count"] += 1
            c["size"] += st.st_size
            item = {"path": rel, "name": fn, "size": st.st_size, "mtime": int(st.st_mtime)}
            largest.append(item)
            if st.st_size > 0:
                size_groups.setdefault(st.st_size, []).append({**item, "abs": full})
        if truncated:
            break

    largest.sort(key=lambda x: x.get("size") or 0, reverse=True)
    largest = [{k: v for k, v in x.items() if k != "abs"} for x in largest[:top_n]]
    empty_dirs = empty_dirs[:top_n]

    dup_groups = []
    hash_bytes = 0
    hash_budget = 8 * 1024 ** 3
    candidate_groups = [(size, files) for size, files in size_groups.items() if size > 0 and len(files) > 1]
    candidate_groups.sort(key=lambda x: x[0] * (len(x[1]) - 1), reverse=True)
    for size, files in candidate_groups:
        if len(dup_groups) >= dup_limit:
            truncated = True
            break
        partial_map: dict[str, list[dict]] = {}
        for f in files:
            try:
                part_size = min(size, 65536)
                key = f"{part_size}:{hash_file_part(f['abs'], 0, part_size)}"
            except OSError:
                continue
            partial_map.setdefault(key, []).append(f)
        for same_partial in partial_map.values():
            if len(same_partial) < 2:
                continue
            full_map: dict[str, list[dict]] = {}
            for f in same_partial:
                if hash_bytes >= hash_budget:
                    truncated = True
                    break
                try:
                    h = hash_file_part(f["abs"], 0, size)
                    hash_bytes += size
                except OSError:
                    continue
                full_map.setdefault(h, []).append(f)
            for same in full_map.values():
                if len(same) < 2:
                    continue
                items = [{k: v for k, v in f.items() if k != "abs"} for f in same]
                dup_groups.append({
                    "size": size,
                    "count": len(items),
                    "waste": size * (len(items) - 1),
                    "files": items,
                })
                if len(dup_groups) >= dup_limit:
                    break
            if truncated or len(dup_groups) >= dup_limit:
                break

    dup_groups.sort(key=lambda g: g.get("waste") or 0, reverse=True)
    try:
        disk = shutil.disk_usage(root)
        disk_info = {"total": disk.total, "used": disk.used, "free": disk.free}
    except OSError:
        disk_info = {"total": 0, "used": 0, "free": 0}
    total_size = sum(c["size"] for c in categories.values())
    return {
        "ok": True,
        "root": root,
        "disk": disk_info,
        "total_files": scanned,
        "total_dirs": total_dirs,
        "total_size": total_size,
        "categories": categories,
        "largest": largest,
        "empty_dirs": empty_dirs,
        "duplicates": dup_groups[:dup_limit],
        "duplicate_waste": sum(g["waste"] for g in dup_groups),
        "truncated": truncated,
    }


# ----------------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = f"{APP_NAME}/{VERSION}"
    protocol_version = "HTTP/1.1"

    # ---------- 基础输出
    def log_message(self, fmt, *args):  # 精简日志
        if STATE.cfg.get("verbose"):
            sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def send_json(self, obj, code: int = 200, extra_headers: dict | None = None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if getattr(self, "head_only", False):
            return
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_bytes(self, body: bytes, ctype: str, extra: dict | None = None, code: int = 200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if getattr(self, "head_only", False):
            return
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def redirect(self, location: str):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_static(self, name: str):
        safe = os.path.basename(name)
        path = os.path.join(WEB_DIR, safe)
        if not os.path.isfile(path):
            raise ApiError(404, "页面文件缺失: " + safe)
        ext = ext_of(safe)
        ctype = {
            "html": "text/html; charset=utf-8",
            "css": "text/css; charset=utf-8",
            "js": "application/javascript; charset=utf-8",
            "svg": "image/svg+xml",
            "png": "image/png",
            "ico": "image/x-icon",
        }.get(ext, "application/octet-stream")
        with open(path, "rb") as f:
            self.send_bytes(f.read(), ctype, {"Cache-Control": "no-cache"})

    # ---------- 手机下载落地页 /m
    def _latest_apk_name(self):
        """优先 apps.json 声明的原生正式包；否则取最新 APK，排除“网页版”套壳。"""
        try:
            with open(os.path.join(BASE_DIR, "apps.json"), "r", encoding="utf-8-sig") as f:
                idx = json.load(f) or {}
            fname = os.path.basename(str((idx.get("com.fshare.app") or {}).get("file") or ""))
            if fname:
                for d in (os.path.dirname(BASE_DIR), BASE_DIR):
                    if os.path.isfile(os.path.join(d, fname)):
                        return fname
        except (OSError, ValueError, AttributeError):
            pass
        cands = []
        for d in (os.path.dirname(BASE_DIR), BASE_DIR):
            try:
                for name in os.listdir(d):
                    low = name.lower()
                    if low.startswith("fshare") and low.endswith(".apk"):
                        cands.append(os.path.join(d, name))
            except OSError:
                pass
        native = [p for p in cands if "网页" not in os.path.basename(p)]
        pool = native or cands
        if not pool:
            return ""
        return os.path.basename(max(pool, key=lambda x: os.path.getmtime(x)))

    @staticmethod
    def _qr_data_uri(text):
        if not HAS_QR:
            return ""
        try:
            img = _qrcode.make(text, box_size=8, border=2)
            buf = _io.BytesIO()
            img.save(buf, format="PNG")
            return "data:image/png;base64," + _base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            return ""

    def send_mobile_page(self):
        ua = self.headers.get("User-Agent") or ""
        low = ua.lower()
        if "iphone" in low or "ipad" in low or "ipod" in low:
            cls = "ua-ios"
        elif "android" in low:
            cls = "ua-android"
        else:
            cls = "ua-pc"
        wechat = ("micromessenger" in low)

        host = self.headers.get("Host") or "127.0.0.1:%s" % STATE.cfg.get("port", 8686)
        proto = "https" if (self.headers.get("X-Forwarded-Proto") or "").lower() == "https" else "http"
        page_url = "%s://%s/m" % (proto, host)

        apk_name = self._latest_apk_name()
        if apk_name:
            apk_href = "/apk?f=" + urllib.parse.quote(apk_name)
            apk_area = (
                '<a class="big" href="' + apk_href + '">下载安卓安装包</a>'
                '<a class="ghost" href="/apk">查看其它版本</a>'
            )
        else:
            apk_area = '<div class="big disabled">安装包暂未就绪，请联系管理员</div>'

        qr_uri = self._qr_data_uri(page_url) if cls == "ua-pc" else ""
        if qr_uri:
            qr_area = ('<img class="qr" src="' + qr_uri + '" alt="扫码二维码">'
                       '<div class="url">' + page_url + '</div>')
        else:
            qr_area = '<div class="url">' + page_url + '</div>'

        wechat_tip = (
            '<div class="wx">当前在微信内打开，可能无法直接下载。'
            '请点右上角 <b>···</b>，选择「在浏览器打开」后再操作。</div>'
            if wechat else ""
        )

        html = MOBILE_PAGE_HTML
        for key, val in (
            ("BODY_CLASS", cls),
            ("WECHAT", wechat_tip),
            ("APK_AREA", apk_area),
            ("QR_AREA", qr_area),
            ("PAGE_URL", page_url),
        ):
            html = html.replace("@@" + key + "@@", val)
        self.send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")

    # ---------- 鉴权
    def presented_token(self) -> str:
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        token = (q.get("k") or [""])[0]
        if token:
            return token
        token = self.headers.get("X-Fshare-Token") or ""
        if token:
            return token
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, val = part.strip().partition("=")
            if name == "fshare_token":
                return val
        return ""

    def token_ok(self) -> bool:
        self.session = None
        pwd = STATE.cfg.get("password") or ""
        if not pwd:
            return True
        token = self.presented_token()
        if token and hmac.compare_digest(token, STATE.token):
            return True
        sess = find_login_session(token)
        if sess:
            self.session = sess
            return True
        return False

    def request_detail(self, data=None) -> dict:
        detail = {}
        if isinstance(data, dict):
            for key in ("share", "path", "paths", "name", "action", "id", "batch_id",
                        "conflict", "expire_days", "max_downloads", "max_uploads", "note"):
                if key in data:
                    detail[key] = data.get(key)
        return detail

    def require_auth(self):
        # 安装包和安装页公开：新手机没登录也要能装 App，App 内更新走系统下载器也带不了 cookie
        path = urllib.parse.urlparse(self.path).path
        if path in ("/apk", "/m", "/install", "/download",
                    "/settings", "/settings.html", "/web/settings.html"):
            return
        if path.startswith("/s/") or path in SHARE_PUBLIC_PATHS:
            return
        if not self.token_ok():
            raise ApiError(401, "需要密码")

    # ---------- 授权只读门控
    def license_snapshot(self, force_refresh: bool = False):
        if fshare_license is not None:
            try:
                return fshare_license.snapshot(force_refresh=force_refresh)
            except Exception as e:
                traceback.print_exc()
                return {
                    "available": False,
                    "mode": "error",
                    "write_allowed": False,
                    "readonly": True,
                    "is_activated": False,
                    "machine_code": "",
                    "purchase_url": "",
                    "message": "授权校验异常，写操作暂时停用：%s" % e,
                }
        return {
            "available": False,
            "mode": "module_missing",
            "write_allowed": False,
            "readonly": True,
            "is_activated": False,
            "machine_code": "",
            "purchase_url": "",
            "message": "授权模块缺失，写操作暂时停用：%s" % LICENSE_IMPORT_ERROR,
        }

    def license_block_write(self, public: bool = False):
        """只读期拦截写请求；返回 True 表示已拦截并输出响应。"""
        snap = self.license_snapshot()
        if snap.get("write_allowed"):
            return False
        if public:
            body = {
                "ok": False,
                "code": "license_readonly",
                "error": "分享收集功能当前不可用，请联系分享者激活 FShare。",
            }
        else:
            body = {
                "ok": False,
                "code": "license_readonly",
                "error": snap.get("message") or "当前为只读模式，激活后可继续操作。",
                "license": snap,
            }
        self.send_json(body, 403)
        return True

    # ---------- 路由
    def do_GET(self):
        try:
            self.route_get()
        except ApiError as e:
            self.send_json({"ok": False, "error": e.msg}, e.code)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            traceback.print_exc()
            self.send_json({"ok": False, "error": f"服务器内部错误: {e}"}, 500)

    def route_get(self):
        u = urllib.parse.urlparse(self.path)
        p = urllib.parse.unquote(u.path)
        q = urllib.parse.parse_qs(u.query)

        if p in ("/", "/index.html"):
            # 有 web/index.html 就当网页版界面（手机浏览器直接用）；
            # 没有就回落到一行提示，原生 App 不依赖它。
            index = os.path.join(WEB_DIR, "index.html")
            if os.path.isfile(index):
                return self.send_static("index.html")
            msg = f"{APP_NAME} {VERSION} 正在运行，请用手机 App 连接。\n"
            msg += "共享目录: " + "、".join(s["name"] for s in STATE.cfg["shares"]) + "\n"
            return self.send_bytes(msg.encode("utf-8"), "text/plain; charset=utf-8")
        if p in ("/settings", "/settings.html"):
            # 设置页本身不含数据，先发页面；页面里的 /api/config 会要密码
            return self.send_static("settings.html")
        if p.startswith("/web/"):
            return self.send_static(p[len("/web/"):])
        if p == "/api/version":
            # App 启动时问一句：我是不是最新的？不用密码，纯元信息。
            # 版本号来自 server/apps.json（打包脚本会更新），找不到就返回空。
            idx = {}
            try:
                with open(os.path.join(BASE_DIR, "apps.json"), "r", encoding="utf-8-sig") as f:
                    idx = json.load(f) or {}
            except (OSError, ValueError):
                idx = {}
            apps = {}
            for pkg, info in (idx.items() if isinstance(idx, dict) else []):
                if not isinstance(info, dict):
                    continue
                fname = os.path.basename(str(info.get("file") or ""))
                if not fname:
                    continue
                hit = None
                for d in (os.path.dirname(BASE_DIR), BASE_DIR):
                    cand = os.path.join(d, fname)
                    if os.path.isfile(cand):
                        hit = cand
                        break
                if not hit:
                    continue
                apps[pkg] = {
                    "versionCode": int(info.get("versionCode") or 0),
                    "versionName": str(info.get("versionName") or ""),
                    "size": os.path.getsize(hit),
                    "url": "/apk?f=" + urllib.parse.quote(fname),
                }
            want = (q.get("pkg") or [""])[0].strip()
            if want:
                return self.send_json({"ok": True, "pkg": want, "app": apps.get(want)})
            return self.send_json({"ok": True, "apps": apps})

        if p == "/api/ping":
            v4, v6 = net_snapshot()
            return self.send_json({
                "ok": True, "app": APP_NAME, "version": VERSION,
                "need_password": bool(STATE.cfg.get("password")),
                "name": socket.gethostname(),
                # 给手机端“智能线路”用：在家优先连这些内网地址，出去再走域名
                "lan_ips": v4,
                "port": STATE.cfg.get("port", 8686),
                "ipv6": v6,
            })
        if p == "/manifest.webmanifest":
            return self.send_bytes(json.dumps({
                "name": "FShare 文件互通", "short_name": "FShare", "start_url": "/",
                "display": "standalone", "background_color": "#101418", "theme_color": "#101418",
            }, ensure_ascii=False).encode("utf-8"), "application/manifest+json; charset=utf-8")

        if p in ("/m", "/install", "/download"):
            return self.send_mobile_page()

        if p.startswith("/s/"):
            return self.send_share_page(p[3:].strip("/"))

        self.require_auth()

        if p == "/apk":
            # 手机装 App 的公开入口（新手机未登录也要能下载）：
            #   /apk?src=toolbox&p=相对路径  精确下载工具箱目录内 APK
            #   /apk?f=文件名                按文件名兼容旧链接
            #   /apk                         只有一个包直接下发；多个则显示选择页
            apk_items = list_apk_files()
            want_name = (q.get("f") or [""])[0]
            want_src = (q.get("src") or [""])[0]
            want_rel = (q.get("p") or [""])[0]
            if want_name or want_rel:
                hit = find_apk_file(want_name, want_src, want_rel)
                if hit:
                    return self.send_file(hit, download=True)
                raise ApiError(404, "找不到这个安装包")

            if not apk_items:
                raise ApiError(404, "还没找到 APK 安装包")

            if len(apk_items) == 1 and (q.get("list") or [""])[0] != "1":
                return self.send_file(apk_items[0]["path"], download=True)

            token = (q.get("k") or [""])[0]
            cards = []
            for it in apk_items:
                name = it["name"]
                size_mb = it["size"] / 1024.0 / 1024.0
                if "网页版" in name:
                    title = "FShare 网页版（套壳）"
                    desc = "界面和浏览器里的网页版一致，电脑端更新网页后无需重装套壳。"
                    tag = "网页版"
                elif name.lower().startswith("fshare"):
                    title = "FShare 原生版"
                    desc = "原生文件列表、相册保存、分享收集和下载管理。"
                    tag = "FShare"
                else:
                    title = name
                    desc = it.get("rel") or "工具箱安装包目录"
                    tag = "APK"
                href = it["url"]
                if token:
                    href += "&k=" + urllib.parse.quote(token)
                cards.append(
                    '<a class="c" href="' + href + '">'
                    '<div class="row"><span class="n">' + title + '</span>'
                    '<span class="t">' + tag + '</span></div>'
                    '<div class="f">' + name + ' · ' + ("%.1f MB" % size_mb) + '</div>'
                    '<div class="d">' + desc + '</div>'
                    '<div class="b">下载安装</div></a>'
                )
            html = (
                '<!doctype html><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>安卓安装包</title><style>'
                'body{margin:0;padding:18px;background:#0f1318;color:#e9f0f8;'
                'font:15px/1.55 -apple-system,"Segoe UI",Roboto,sans-serif}'
                'h1{font-size:19px;margin:4px 0 2px}p.s{color:#8fa3b8;font-size:13px;margin:0 0 16px}'
                '.c{display:block;padding:14px;margin:0 0 12px;border-radius:14px;background:#161d26;'
                'border:1px solid #223040;color:inherit;text-decoration:none}'
                '.row{display:flex;align-items:center;justify-content:space-between;gap:10px}'
                '.n{font-size:16px;font-weight:600;word-break:break-all}.t{flex:none;font-size:11px;color:#7fd0a0;'
                'border:1px solid #2f5a44;border-radius:6px;padding:1px 6px}'
                '.f{color:#8fa3b8;font-size:12px;margin:4px 0 6px;word-break:break-all}'
                '.d{color:#b9c8d8;font-size:12.5px;word-break:break-all}.b{margin-top:10px;background:#3f9cff;'
                'color:#08131f;text-align:center;padding:9px;border-radius:10px;font-weight:600}'
                '.tip{color:#8fa3b8;font-size:12px;margin-top:14px}'
                '</style>'
                '<h1>安卓安装包</h1>'
                '<p class="s">下载完成后点击通知或下载记录中的文件即可安装；微信内请改用系统浏览器打开。</p>'
                + "".join(cards) +
                '<div class="tip">若提示签名不同或安装失败，按页面提示卸载旧签名版本后再安装；安装前请确认包来源可信。</div>'
            )
            return self.send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")

        if p == "/api/license/status":
            force = (q.get("refresh") or [""])[0] in ("1", "true", "yes")
            return self.send_json({
                "ok": True,
                "license": self.license_snapshot(force_refresh=force),
            })

        if p == "/api/info":
            return self.send_json({
                "ok": True, "app": APP_NAME, "version": VERSION,
                "name": socket.gethostname(),
                "shares": [{"name": s["name"], "path": s["path"]} for s in STATE.cfg["shares"]],
                "allow_upload": bool(STATE.cfg.get("allow_upload")),
                "allow_delete": bool(STATE.cfg.get("allow_delete")),
                "trash_enabled": bool(STATE.cfg.get("trash_enabled", True)),
                "thumb": HAS_PIL,
                "license": self.license_snapshot(),
            })

        if p == "/api/list":
            share_i = (q.get("share") or ["0"])[0]
            rel = (q.get("path") or [""])[0]
            return self.send_json(self.list_dir(share_i, rel))

        if p == "/api/config":
            # 设置页读它（需要密码；设置页自己会先 /api/login 拿 cookie）
            cfg = STATE.cfg
            v4, v6 = net_snapshot()
            return self.send_json({
                "ok": True,
                "app": APP_NAME, "version": VERSION,
                "name": socket.gethostname(),
                "config_file": CONFIG_PATH,
                "home": os.path.expanduser("~"),
                "host": cfg.get("host") or "0.0.0.0",
                "auto_kill_occupier": bool(cfg.get("auto_kill_occupier", True)),
                "port": int(cfg.get("port") or 8686),
                "discovery_port": int(cfg.get("discovery_port") or 0),
                "password_set": bool(cfg.get("password")),
                "password_masked": mask_secret(cfg.get("password")),
                "allow_upload": bool(cfg.get("allow_upload", True)),
                "allow_delete": bool(cfg.get("allow_delete", True)),
                "allow_download": bool(cfg.get("allow_download", True)),
                "thumb_size": int(cfg.get("thumb_size") or 400),
                "shares": [{"name": s["name"], "path": s["path"]} for s in cfg.get("shares") or []],
                "lan_ips": v4, "ipv6": v6,
                "pil": HAS_PIL,
            })

        if p == "/api/autostart":
            return self.send_json({"ok": True, "enabled": task_exists(AUTOSTART_TASK),
                                   "supported": os.name == "nt", "task": AUTOSTART_TASK})

        if p == "/api/browse":
            # 目录选择器：不带 path 列出盘符，带 path 列子目录
            raw = (q.get("path") or [""])[0].strip()
            if not raw:
                roots = []
                if os.name == "nt":
                    for c in string.ascii_uppercase:
                        d = c + ":\\"
                        if os.path.exists(d):
                            roots.append({"name": d, "path": d})
                else:
                    roots = [{"name": "/", "path": "/"}]
                home = os.path.expanduser("~")
                return self.send_json({"ok": True, "path": "", "parent": None, "dirs": [],
                                       "roots": roots, "home": home})
            cur = os.path.abspath(os.path.expanduser(raw))
            if not os.path.isdir(cur):
                raise ApiError(404, "目录不存在：" + raw)
            dirs = []
            try:
                with os.scandir(cur) as it:
                    for e in it:
                        try:
                            if e.name in SKIP_NAMES:
                                continue
                            if e.is_dir(follow_symlinks=False):
                                dirs.append({"name": e.name, "path": e.path})
                        except OSError:
                            continue
            except OSError as ex:
                raise ApiError(403, f"读不了这个目录：{ex}")
            dirs.sort(key=lambda d: d["name"].lower())
            parent = os.path.dirname(cur.rstrip("\\/")) or None
            # 盘符根目录（C:\）没有“上一级”，回到盘符列表
            if parent and (parent == cur or re.fullmatch(r"[A-Za-z]:", parent or "")):
                parent = None
            return self.send_json({"ok": True, "path": cur, "parent": parent, "dirs": dirs, "roots": []})

        if p == "/api/thumb":
            share_i = (q.get("share") or ["0"])[0]
            rel = (q.get("path") or [""])[0]
            _, root, target, _ = resolve(share_i, rel)
            if not os.path.isfile(target):
                raise ApiError(404, "文件不存在")
            thumb = make_thumb(target)
            if thumb:
                with open(thumb, "rb") as f:
                    return self.send_bytes(f.read(), "image/jpeg", {"Cache-Control": "private, max-age=604800"})
            # 不能 302 到 /file：跳转后的地址可能丢掉 URL 里的 k，导致 <img> 401。
            return self.send_file(target, download=False)

        if p == "/file":
            share_i = (q.get("share") or ["0"])[0]
            rel = (q.get("path") or [""])[0]
            dl = (q.get("dl") or ["0"])[0] == "1"
            _, root, target, _ = resolve(share_i, rel)
            if os.path.isdir(target):
                raise ApiError(400, "目标是目录")
            if not os.path.isfile(target):
                raise ApiError(404, "文件不存在")
            return self.send_file(target, download=dl)

        if p == "/api/zip":
            # 批量下载：网页版多选后一次性打包，一次点击拿全部
            if not STATE.cfg.get("allow_download", True):
                raise ApiError(403, "电脑端已关闭下载")
            share_i = (q.get("share") or ["0"])[0]
            rels = [x for x in (q.get("paths") or [""])[0].split("\n") if x.strip()]
            if not rels:
                raise ApiError(400, "没有选中文件")
            files = []  # (磁盘绝对路径, zip 内相对路径)
            used = set()
            only_one_file = (len(rels) == 1)

            def add_file(full, arc):
                arc = arc.replace("\\", "/").lstrip("/")
                base, ext = os.path.splitext(arc)
                cand, n = arc, 1
                while cand.lower() in used:
                    cand = f"{base}({n}){ext}"
                    n += 1
                used.add(cand.lower())
                files.append((full, cand))

            for rel in rels:
                _, root, target, _ = resolve(share_i, rel)
                if os.path.isfile(target):
                    add_file(target, os.path.basename(target))
                elif os.path.isdir(target):
                    # 文件夹递归打包，保留“文件夹名/子目录/文件”结构
                    only_one_file = False
                    top = os.path.basename(os.path.normpath(target)) or "folder"
                    for dirpath, dirnames, filenames in os.walk(target):
                        dirnames[:] = [d for d in dirnames if d not in SKIP_NAMES]
                        for fn in filenames:
                            if fn in SKIP_NAMES or fn.endswith(".fshare-part"):
                                continue
                            full = os.path.join(dirpath, fn)
                            if not os.path.isfile(full):
                                continue
                            inside = os.path.relpath(full, target).replace("\\", "/")
                            add_file(full, top + "/" + inside)

            if not files:
                raise ApiError(400, "没有可下载的文件：选中的文件夹可能是空的")
            if only_one_file and len(files) == 1:
                return self.send_file(files[0][0], download=True)
            import zipfile
            # 中文包名 + 中文顶层目录：解压出来就是一个「文件互通图片 / 文件互通文件」文件夹，
            # 在手机文件管理里一眼能认出是本软件下的。
            def _is_img(path):
                return os.path.splitext(path)[1].lower().lstrip(".") in IMAGE_EXT

            img_cnt = sum(1 for src, _ in files if _is_img(src))
            if img_cnt == len(files):
                stem = f"网页版图片_{len(files)}张"
            elif img_cnt == 0:
                stem = f"网页版文件_{len(files)}个"
            else:
                stem = f"网页版_{len(files)}个"
            zdir = tempfile.mkdtemp(prefix="fshare_zip_")
            zpath = os.path.join(zdir, stem + ".zip")
            try:
                with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                    for src, arc in files:
                        z.write(src, stem + "/" + arc)
                return self.send_file(zpath, download=True)
            finally:
                shutil.rmtree(zdir, ignore_errors=True)

        if p == "/api/search":
            return self.api_search(q)

        if p == "/api/trash/list":
            share_i = (q.get("share") or ["0"])[0]
            _, root, _, _ = resolve(share_i, "")
            return self.send_json({"ok": True, "share": int(share_i), "entries": trash_list(root)})

        if p == "/api/trash/thumb":
            return self.trash_thumb(q)

        if p == "/api/shares":
            links = [public_share(x) for x in load_share_store().get("links", [])]
            return self.send_json({"ok": True, "links": links})

        if p == "/api/storage/overview":
            share_i = (q.get("share") or ["0"])[0]
            _, root, _, _ = resolve(share_i, "")
            return self.send_json(scan_storage(
                root,
                int((q.get("top") or ["40"])[0]),
                int((q.get("dup_limit") or ["100"])[0]),
            ))

        if p == "/api/logs":
            return self.send_json({
                "ok": True,
                "logs": read_op_logs(
                    int((q.get("limit") or ["100"])[0]),
                    (q.get("action") or [""])[0],
                    (q.get("q") or [""])[0],
                ),
            })

        if p == "/api/auth/devices":
            current_sid = str(getattr(self, "session", {}) and self.session.get("sid") or "")
            sessions = [public_session(x, current_sid) for x in load_login_sessions().get("sessions", [])]
            sessions.sort(key=lambda x: x.get("last_active") or 0, reverse=True)
            return self.send_json({"ok": True, "devices": sessions, "auth_epoch": auth_epoch()})

        if p == "/api/share/info":
            return self.share_info((q.get("id") or [""])[0])

        if p == "/api/share/list":
            return self.share_list(q)

        if p == "/api/share/file":
            return self.share_file(q)

        if p == "/api/share/thumb":
            return self.share_thumb(q)

        if p == "/api/share/zip":
            return self.share_zip(q)

        raise ApiError(404, "接口不存在")

    def client_ip(self) -> str:
        return self.client_address[0] if self.client_address else "unknown"

    def share_token_from_request(self, link_id: str) -> str:
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        token = (self.headers.get("X-Share-Token") or "").strip()
        if not token:
            token = (q.get("st") or [""])[0]
        if not token:
            for part in (self.headers.get("Cookie") or "").split(";"):
                name, _, val = part.strip().partition("=")
                if name == "fshare_share":
                    token = val
                    break
        return token

    def require_share_access(self, link_id: str, download: bool = True):
        link = ensure_share_active(find_share_link(link_id), download=download)
        if link.get("password_hash"):
            token = self.share_token_from_request(link_id)
            if not verify_share_token(token, link_id):
                raise ApiError(401, "需要提取码")
        return link

    def api_search(self, q):
        share_i = (q.get("share") or ["0"])[0]
        _, root, _, _ = resolve(share_i, "")
        keyword = (q.get("q") or [""])[0]
        type_filter = (q.get("type") or [""])[0]
        limit = (q.get("limit") or ["200"])[0]
        hits, scanned, truncated = search_root(root, keyword, type_filter, limit)
        return self.send_json({
            "ok": True, "share": int(share_i), "q": keyword,
            "entries": hits, "scanned": scanned, "truncated": truncated,
        })

    def share_info(self, link_id: str):
        link = find_share_link(link_id)
        if not link:
            raise ApiError(404, "分享不存在或已删除")
        active = True
        error = ""
        try:
            ensure_share_active(link)
        except ApiError as e:
            active = False
            error = e.msg
        mode = link.get("mode") or "path"
        info = {
            "ok": True, "id": link["id"], "mode": mode, "name": link.get("name"),
            "is_dir": bool(link.get("is_dir")), "need_password": bool(link.get("password_hash")),
            "allow_zip": bool(link.get("allow_zip", True)), "active": active, "error": error,
        }
        if mode == "multi":
            info["item_count"] = len(link.get("items") or [])
        if mode == "collect":
            info.update({
                "upload_only": True,
                "max_uploads": int(link.get("max_uploads") or 0),
                "uploads": int(link.get("uploads") or 0),
                "max_file_size": int(link.get("max_file_size") or 0),
            })
        return self.send_json(info)

    def share_list(self, q):
        link_id = (q.get("id") or [""])[0]
        link = self.require_share_access(link_id, download=False)
        sub = (q.get("path") or [""])[0]
        data = list_share_dir(link, sub)
        data["id"] = link_id
        data["downloads"] = int(link.get("downloads") or 0)
        data["max_downloads"] = int(link.get("max_downloads") or 0)
        return self.send_json(data)

    def trash_thumb(self, q):
        share_i = (q.get("share") or ["0"])[0]
        tid = (q.get("id") or [""])[0]
        _, root, _, _ = resolve(share_i, "")
        item, _ = trash_find(root, tid)
        if item.get("dir"):
            raise ApiError(415, "文件夹没有缩略图")
        if ext_of(str(item.get("name") or "")) not in IMAGE_EXT:
            raise ApiError(415, "不是图片")
        td, _, _ = trash_layout(root)
        target = os.path.abspath(os.path.join(td, str(item.get("stored") or "")))
        if not is_under(td, target) or not os.path.isfile(target):
            raise ApiError(404, "回收站文件不存在")
        thumb = make_thumb(target)
        if thumb:
            with open(thumb, "rb") as f:
                return self.send_bytes(f.read(), "image/jpeg",
                                       {"Cache-Control": "private, max-age=3600"})
        return self.send_file(target, download=False)

    def share_file(self, q):
        link_id = (q.get("id") or [""])[0]
        link = self.require_share_access(link_id)
        sub = (q.get("path") or [""])[0]
        _, target, _ = resolve_share_path(link, sub)
        if not os.path.isfile(target):
            raise ApiError(404, "文件不存在")
        download = (q.get("dl") or ["1"])[0] != "0"
        # dl=0 是网页里点开大图预览，不应消耗分享下载次数；点“下载”按钮才计数。
        if download:
            increment_share_downloads(link_id)
        return self.send_file(target, download=download)

    def share_thumb(self, q):
        # 缩略图不计入下载次数，也不强制 attachment，否则公开分享页只能显示通用图标。
        link_id = (q.get("id") or [""])[0]
        link = self.require_share_access(link_id)
        sub = (q.get("path") or [""])[0]
        _, target, _ = resolve_share_path(link, sub)
        if not os.path.isfile(target):
            raise ApiError(404, "文件不存在")
        if ext_of(os.path.basename(target)) not in IMAGE_EXT:
            raise ApiError(415, "不是图片")
        thumb = make_thumb(target)
        if thumb:
            with open(thumb, "rb") as f:
                return self.send_bytes(
                    f.read(), "image/jpeg",
                    {"Cache-Control": "private, max-age=604800"}
                )
        return self.send_file(target, download=False)

    def share_zip(self, q):
        link_id = (q.get("id") or [""])[0]
        link = self.require_share_access(link_id)
        if not link.get("allow_zip", True):
            raise ApiError(403, "该分享不允许打包下载")
        mode = link.get("mode") or "path"
        if mode == "collect":
            raise ApiError(403, "收集链接不支持打包下载")

        if mode == "multi":
            zdir, zpath = zip_items_to_temp(link["share"], link.get("items") or [],
                                             str(link.get("name") or "FShare分享"))
        else:
            sub = (q.get("path") or [""])[0]
            _, target, _ = resolve_share_path(link, sub)
            if not os.path.isdir(target):
                raise ApiError(400, "只能打包文件夹")
            zdir, zpath = zip_directory_to_temp(target)

        increment_share_downloads(link_id)
        try:
            return self.send_file(zpath, download=True)
        finally:
            shutil.rmtree(zdir, ignore_errors=True)

    def share_upload(self, q):
        link_id = (q.get("id") or [""])[0]
        link = self.require_share_access(link_id, download=False)
        if (link.get("mode") or "path") != "collect":
            raise ApiError(403, "该链接不是文件收集链接")
        if not STATE.cfg.get("allow_upload", True):
            raise ApiError(403, "电脑端已关闭上传")

        raw_name = (q.get("name") or [""])[0]
        name = os.path.basename(norm_slashes(raw_name)).strip()
        name = re.sub(r"[\x00-\x1f\x7f]+", "_", name)
        if not name or name in (".", "..") or name.startswith(".fshare-part"):
            raise ApiError(400, "文件名无效")

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            raise ApiError(400, "上传内容为空")

        max_bytes = int(link.get("max_file_size") or 0) * 1024 * 1024
        if max_bytes and length > max_bytes:
            raise ApiError(413, f"文件超过 {link.get('max_file_size')} MB 限制")

        # 先占用一个上传名额，避免并发请求同时越过数量上限。
        with SHARE_LOCK:
            data = load_share_store()
            current = None
            for item in data.get("links", []):
                if item.get("id") == link_id:
                    current = item
                    break
            if current is None:
                raise ApiError(404, "分享不存在")
            max_uploads = int(current.get("max_uploads") or 0)
            used = int(current.get("uploads") or 0)
            if max_uploads and used >= max_uploads:
                raise ApiError(403, "收集文件数量已达上限")
            current["uploads"] = used + 1
            save_share_store(data)

        tmp = None
        try:
            _, root, target_dir, rel_norm = resolve(link["share"], str(link.get("path") or ""))
            if not os.path.isdir(target_dir):
                raise ApiError(404, "收集目录不存在")
            dest = unique_path(os.path.join(target_dir, name))
            tmp = dest + ".fshare-part"
            received = 0
            with open(tmp, "wb") as f:
                while received < length:
                    chunk = self.rfile.read(min(1 << 20, length - received))
                    if not chunk:
                        break
                    received += len(chunk)
                    if max_bytes and received > max_bytes:
                        raise ApiError(413, f"文件超过 {link.get('max_file_size')} MB 限制")
                    f.write(chunk)
            if received != length:
                raise ApiError(400, "文件接收不完整")
            os.replace(tmp, dest)
            tmp = None

            with SHARE_LOCK:
                data = load_share_store()
                for item in data.get("links", []):
                    if item.get("id") == link_id:
                        log = item.setdefault("upload_log", [])
                        log.append({
                            "name": os.path.basename(dest),
                            "size": received,
                            "time": int(time.time()),
                        })
                        if len(log) > 200:
                            del log[:-200]
                        save_share_store(data)
                        break

            return self.send_json({
                "ok": True,
                "name": os.path.basename(dest),
                "size": received,
                "path": join_rel(rel_norm, os.path.basename(dest)),
            })
        except Exception:
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            with SHARE_LOCK:
                data = load_share_store()
                for item in data.get("links", []):
                    if item.get("id") == link_id:
                        item["uploads"] = max(0, int(item.get("uploads") or 1) - 1)
                        save_share_store(data)
                        break
            raise

    def send_share_page(self, link_id: str):
        page = os.path.join(WEB_DIR, "share.html")
        if not os.path.isfile(page):
            return self.send_bytes(b"share page missing", "text/plain; charset=utf-8", code=404)
        with open(page, "r", encoding="utf-8") as f:
            html = f.read().replace("__SHARE_ID__", link_id)
        self.send_bytes(html.encode("utf-8"), "text/html; charset=utf-8")

    def list_dir(self, share_i, rel) -> dict:
        i, root, target, rel_norm = resolve(share_i, rel)
        if not os.path.isdir(target):
            raise ApiError(404, "目录不存在")
        entries = []
        try:
            for name in os.listdir(target):
                if name in SKIP_NAMES or name.endswith(".fshare-part"):
                    continue
                full = os.path.join(target, name)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                is_dir = os.path.isdir(full)
                entries.append({
                    "name": name,
                    "rel": join_rel(rel_norm, name),
                    "dir": is_dir,
                    "size": 0 if is_dir else st.st_size,
                    "mtime": int(st.st_mtime),
                    "kind": kind_of(name, is_dir),
                    "ext": "" if is_dir else ext_of(name),
                })
        except PermissionError:
            raise ApiError(403, "没有权限读取这个目录")
        entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
        return {
            "ok": True,
            "share": i,
            "share_name": STATE.cfg["shares"][i]["name"],
            "path": rel_norm,
            "parent": rel_norm.rsplit("/", 1)[0] if "/" in rel_norm else "",
            "entries": entries,
            "allow_upload": bool(STATE.cfg.get("allow_upload")),
            "allow_delete": bool(STATE.cfg.get("allow_delete")),
        }

    def send_file(self, path: str, download: bool = False):
        size = os.path.getsize(path)
        extra_mime = {
            "apk": "application/vnd.android.package-archive",
            "heic": "image/heic",
            "heif": "image/heif",
            "md": "text/markdown; charset=utf-8",
            "txt": "text/plain; charset=utf-8",
            "log": "text/plain; charset=utf-8",
            "csv": "text/csv; charset=utf-8",
            "tsv": "text/tab-separated-values; charset=utf-8",
            "json": "application/json; charset=utf-8",
            "ini": "text/plain; charset=utf-8",
            "conf": "text/plain; charset=utf-8",
            "cfg": "text/plain; charset=utf-8",
            "properties": "text/plain; charset=utf-8",
            "sql": "text/plain; charset=utf-8",
            "yml": "text/plain; charset=utf-8",
            "yaml": "text/plain; charset=utf-8",
            "bat": "text/plain; charset=utf-8",
            "cmd": "text/plain; charset=utf-8",
            "ps1": "text/plain; charset=utf-8",
            "sh": "text/plain; charset=utf-8",
            "kts": "text/plain; charset=utf-8",
            "kt": "text/plain; charset=utf-8",
            "go": "text/plain; charset=utf-8",
            "rs": "text/plain; charset=utf-8",
            "ts": "text/plain; charset=utf-8",
        }
        ctype = extra_mime.get(ext_of(os.path.basename(path))) or mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") and "charset" not in ctype.lower():
            ctype += "; charset=utf-8"
        fname = os.path.basename(path)
        disp = "attachment" if download else "inline"
        range_header = self.headers.get("Range") or ""
        start, end = 0, size - 1
        partial = False
        if range_header.startswith("bytes="):
            m = re.match(r"bytes=(\d*)-(\d*)", range_header)
            if m:
                g1, g2 = m.group(1), m.group(2)
                if g1:
                    start = int(g1)
                    end = int(g2) if g2 else size - 1
                elif g2:
                    start = max(0, size - int(g2))
                    end = size - 1
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                partial = True

        length = end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        # 同时给 ASCII filename 回退：老安卓下载器/下载管理器在 URL 无扩展名时
        # 靠它识别扩展名；现代浏览器优先使用 filename* 的中文名。
        stem, ext = os.path.splitext(fname)
        ascii_stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
        ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_stem).strip("._- ")
        ascii_name = (ascii_stem or "fshare") + (ext if ext.isascii() else "")
        if not ascii_name or ascii_name == ext:
            ascii_name = "fshare" + (ext if ext.isascii() else "")
        self.send_header(
            "Content-Disposition",
            f"{disp}; filename=\"{ascii_name}\"; "
            f"filename*=UTF-8''{urllib.parse.quote(fname)}")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()

        try:
            if getattr(self, "head_only", False):
                return
            with open(path, "rb") as f:
                f.seek(start)
                remain = length
                while remain > 0:
                    chunk = f.read(min(256 * 1024, remain))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remain -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---------- 上传
    def do_PUT(self):
        try:
            u = urllib.parse.urlparse(self.path)
            p = urllib.parse.unquote(u.path)
            q = urllib.parse.parse_qs(u.query)

            if p == "/api/share/upload":
                if self.license_block_write(public=True):
                    return
                return self.share_upload(q)

            self.require_auth()
            if p != "/api/upload":
                raise ApiError(404, "接口不存在")
            if self.license_block_write():
                return
            if not STATE.cfg.get("allow_upload"):
                raise ApiError(403, "电脑端已关闭上传")
            share_i = (q.get("share") or ["0"])[0]
            rel = (q.get("path") or [""])[0]
            name = (q.get("name") or [""])[0]
            overwrite = (q.get("overwrite") or ["0"])[0] == "1"
            name = os.path.basename(norm_slashes(name))
            if not name:
                raise ApiError(400, "缺少文件名")

            _, root, target_dir, rel_norm = resolve(share_i, rel)
            if not os.path.isdir(target_dir):
                raise ApiError(404, "上传目录不存在")
            dest = os.path.join(target_dir, name)
            if not is_under(root, dest):
                raise ApiError(403, "非法路径")
            if os.path.exists(dest) and not overwrite:
                dest = unique_path(dest)

            length = int(self.headers.get("Content-Length") or 0)
            tmp = dest + ".fshare-part"
            received = 0
            try:
                with open(tmp, "wb") as f:
                    while received < length:
                        chunk = self.rfile.read(min(1 << 20, length - received))
                        if not chunk:
                            break
                        f.write(chunk)
                        received += len(chunk)
            except Exception:
                if os.path.exists(tmp):
                    os.remove(tmp)
                raise
            os.replace(tmp, dest)
            rel_dest = join_rel(rel_norm, os.path.basename(dest))
            self.log_message("上传 %s (%d 字节)", rel_dest, received)
            return self.send_json({
                "ok": True, "name": os.path.basename(dest), "rel": rel_dest,
                "size": received, "renamed": os.path.basename(dest) != name,
            })
        except ApiError as e:
            self.send_json({"ok": False, "error": e.msg}, e.code)
        except Exception as e:
            traceback.print_exc()
            self.send_json({"ok": False, "error": f"上传失败: {e}"}, 500)

    # ---------- 其它写操作
    def do_POST(self):
        try:
            u = urllib.parse.urlparse(self.path)
            p = urllib.parse.unquote(u.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                data = {}

            if p == "/api/login":
                pwd = STATE.cfg.get("password") or ""
                ip = self.client_ip()
                ua = self.headers.get("User-Agent") or ""
                if not pwd or str(data.get("password", "")) == pwd:
                    token = STATE.token
                    sid = ""
                    if pwd:
                        token, sess = create_login_session(
                            ip, ua,
                            str(data.get("device_id") or ""),
                            str(data.get("device_name") or ""),
                        )
                        sid = sess.get("sid") or ""
                        add_op_log("login", {"device_name": sess.get("device_name"), "sid": sid}, ip, ua)
                    self.send_response(200)
                    body = json.dumps({"ok": True, "token": token, "sid": sid}).encode("utf-8")
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Set-Cookie", f"fshare_token={token}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                add_op_log("login_failed", {"device_name": data.get("device_name") or ""}, ip, ua)
                raise ApiError(403, "密码不对")

            if p == "/api/share/verify":
                link_id = str(data.get("id") or "")
                ip = self.client_ip()
                if share_fail_locked(ip, link_id):
                    raise ApiError(429, "错误次数过多，请 15 分钟后再试")
                link = ensure_share_active(find_share_link(link_id))
                if not check_share_password(link, str(data.get("password") or "")):
                    share_fail_record(ip, link_id)
                    raise ApiError(403, "提取码不正确")
                share_fail_clear(ip, link_id)
                token = make_share_token(link)
                cookie = (f"fshare_share={token}; Path=/; Max-Age={SHARE_SESSION_SECONDS}; "
                          "HttpOnly; SameSite=Lax")
                return self.send_json(
                    {"ok": True, "token": token},
                    extra_headers={"Set-Cookie": cookie},
                )

            self.require_auth()
            req_ip = self.client_ip()
            req_ua = self.headers.get("User-Agent") or ""

            if p == "/api/license/activate":
                if fshare_license is None:
                    return self.send_json({
                        "ok": False,
                        "error": "授权模块不可用：%s" % LICENSE_IMPORT_ERROR,
                    }, 503)
                ok, message, snap = fshare_license.activate(str(data.get("code") or ""))
                return self.send_json({
                    "ok": ok,
                    "message": message,
                    "error": "" if ok else message,
                    "license": snap,
                }, 200 if ok else 400)

            if p == "/api/license/refresh":
                if fshare_license is None:
                    return self.send_json({"ok": False, "error": "授权模块不可用"}, 503)
                return self.send_json({"ok": True, "license": fshare_license.refresh()})

            if p == "/api/auth/logout":
                sess = getattr(self, "session", None)
                if sess:
                    revoke_login_session(str(sess.get("sid") or ""))
                    add_op_log("logout", {"sid": sess.get("sid")}, req_ip, req_ua)
                return self.send_json({"ok": True}, extra_headers={
                    "Set-Cookie": "fshare_token=; Path=/; Max-Age=0"
                })

            # 只读模式下放行 GET 浏览/下载；POST/PUT 写操作统一在这里拦截。
            if self.license_block_write():
                return

            if p == "/api/auth/revoke":
                sid = str(data.get("sid") or "")
                ok = revoke_login_session(sid)
                add_op_log("device_revoke", {"sid": sid, "ok": ok}, req_ip, req_ua)
                return self.send_json({"ok": ok})

            if p == "/api/auth/revoke-all":
                count = revoke_all_login_sessions()
                cfg = json.loads(json.dumps(STATE.cfg))
                cfg["auth_epoch"] = auth_epoch(cfg) + 1
                save_config(cfg)
                STATE.cfg = load_config()
                STATE.token = global_auth_token()
                add_op_log("all_sessions_revoked", {"sessions": count, "auth_epoch": auth_epoch()}, req_ip, req_ua)
                return self.send_json({"ok": True, "revoked": count, "token": STATE.token})

            if p == "/api/install-pil":
                ok, msg = install_optional(["Pillow"])
                global HAS_PIL
                HAS_PIL = probe_pil()
                return self.send_json({"ok": ok, "msg": msg, "pil": HAS_PIL})

            if p == "/api/config":
                old = STATE.cfg
                cfg = json.loads(json.dumps(old))

                if "shares" in data:
                    shares = []
                    for it in data.get("shares") or []:
                        if not isinstance(it, dict):
                            continue
                        raw_path = str(it.get("path") or "").strip()
                        if not raw_path:
                            continue
                        path = os.path.abspath(os.path.expanduser(raw_path))
                        if not os.path.isdir(path):
                            raise ApiError(400, f"目录不存在：{raw_path}")
                        name = str(it.get("name") or "").strip()
                        shares.append({"name": name or os.path.basename(path.rstrip("\\/")) or path,
                                       "path": path})
                    if not shares:
                        raise ApiError(400, "至少要保留一个共享目录")
                    cfg["shares"] = shares

                for key, lo, hi in (("port", 1, 65535), ("discovery_port", 0, 65535),
                                    ("thumb_size", 80, 2000)):
                    if key not in data:
                        continue
                    try:
                        val = int(data[key])
                    except (TypeError, ValueError):
                        raise ApiError(400, f"{key} 必须是数字")
                    if not (lo <= val <= hi):
                        raise ApiError(400, f"{key} 要在 {lo}~{hi} 之间")
                    cfg[key] = val

                for key in ("allow_upload", "allow_delete", "allow_download"):
                    if key in data:
                        cfg[key] = bool(data[key])

                if "host" in data:
                    host = str(data.get("host") or "0.0.0.0").strip()
                    if host not in ("0.0.0.0", "127.0.0.1"):
                        raise ApiError(400, "监听地址只能选 所有网卡(0.0.0.0) 或 仅本机(127.0.0.1)")
                    cfg["host"] = host
                if "auto_kill_occupier" in data:
                    cfg["auto_kill_occupier"] = bool(data.get("auto_kill_occupier"))

                pwd_changed = False
                if "password" in data:
                    new_pwd = str(data.get("password") or "")
                    if new_pwd != (old.get("password") or ""):
                        cfg["password"] = new_pwd
                        cfg["auth_epoch"] = auth_epoch(old) + 1
                        pwd_changed = True

                save_config(cfg)
                STATE.cfg = load_config()
                STATE.token = global_auth_token()
                if pwd_changed:
                    revoke_all_login_sessions()
                    add_op_log("password_changed", {"auth_epoch": auth_epoch()},
                               self.client_ip(), self.headers.get("User-Agent") or "")
                restart_needed = (
                    int(STATE.cfg.get("port") or 0) != int(old.get("port") or 0)
                    or int(STATE.cfg.get("discovery_port") or 0) != int(old.get("discovery_port") or 0)
                    or str(STATE.cfg.get("host") or "0.0.0.0") != str(old.get("host") or "0.0.0.0")
                )
                print(f"[设置] 已保存：{len(STATE.cfg['shares'])} 个共享目录"
                      + ("，端口有改动需重启" if restart_needed else ""))
                return self.send_json({
                    "ok": True,
                    "restart_needed": restart_needed,
                    "password_set": bool(STATE.cfg.get("password")),
                    "token": STATE.token if pwd_changed else None,
                })

            if p == "/api/autostart":
                enabled = set_autostart(bool(data.get("enable")))
                print(f"[设置] 开机自启已{enabled}")
                return self.send_json({"ok": True, "enabled": task_exists(AUTOSTART_TASK)})

            if p == "/api/restart":
                print("[设置] 收到重启请求，1 秒后重启服务…")
                self.send_json({"ok": True, "msg": "正在重启，约 3 秒后刷新页面"})
                threading.Thread(target=restart_self, daemon=True).start()
                return

            if p == "/api/mkdir":
                if not STATE.cfg.get("allow_upload"):
                    raise ApiError(403, "电脑端已关闭写入")
                _, root, target_dir, rel_norm = resolve(data.get("share", 0), data.get("path", ""))
                name = os.path.basename(norm_slashes(str(data.get("name") or ""))).strip()
                if not name or name in (".", ".."):
                    raise ApiError(400, "文件夹名不能为空")
                dest = os.path.join(target_dir, name)
                if not is_under(root, dest):
                    raise ApiError(403, "非法路径")
                if os.path.exists(dest):
                    raise ApiError(409, "同名文件或文件夹已存在")
                os.makedirs(dest)
                return self.send_json({"ok": True, "rel": join_rel(rel_norm, name)})

            if p == "/api/compress":
                if not STATE.cfg.get("allow_upload"):
                    raise ApiError(403, "电脑端已关闭写入，不能生成压缩包")
                result = compress_selected(
                    data.get("share", 0),
                    data.get("paths") or [],
                    str(data.get("dest") or ""),
                    str(data.get("name") or ""),
                )
                add_op_log("compress", {
                    "share": data.get("share", 0),
                    "paths": data.get("paths") or [],
                    "output": result.get("rel"),
                    "files": result.get("files"),
                    "size": result.get("size"),
                }, req_ip, req_ua)
                return self.send_json(result)

            if p == "/api/extract":
                if not STATE.cfg.get("allow_upload"):
                    raise ApiError(403, "电脑端已关闭写入，不能解压文件")
                extract_path = str(data.get("path") or "")
                target_share = data.get("target_share", data.get("dest_share"))
                dest_rel = data.get("dest", data.get("target_path"))
                if dest_rel is not None:
                    dest_rel = str(dest_rel)
                output_name = data.get("name")
                try:
                    result = extract_archive_file(
                        data.get("share", 0), extract_path,
                        target_share=target_share,
                        dest_rel=dest_rel,
                        output_name=output_name,
                    )
                except Exception as ex:
                    add_op_log("extract_failed", {
                        "share": data.get("share", 0),
                        "path": extract_path,
                        "target_share": target_share if target_share not in (None, "") else data.get("share", 0),
                        "dest": dest_rel,
                        "name": output_name,
                        "error": str(ex)[:300],
                    }, req_ip, req_ua)
                    raise
                add_op_log("extract", {
                    "share": data.get("share", 0),
                    "path": extract_path,
                    "target_share": result.get("share"),
                    "dest": dest_rel,
                    "output": result.get("rel"),
                    "files": result.get("files"),
                    "size": result.get("size"),
                }, req_ip, req_ua)
                return self.send_json(result)

            if p == "/api/rename":
                if not STATE.cfg.get("allow_delete"):
                    raise ApiError(403, "电脑端已关闭删除/重命名权限")
                _, root, target, rel_norm = resolve(data.get("share", 0), data.get("path", ""))
                name = os.path.basename(norm_slashes(str(data.get("name") or ""))).strip()
                if not name or name in (".", ".."):
                    raise ApiError(400, "新名字不能为空")
                dest = os.path.join(os.path.dirname(target), name)
                if not is_under(root, dest):
                    raise ApiError(403, "非法路径")
                if os.path.exists(dest):
                    raise ApiError(409, "同名文件或文件夹已存在")
                os.rename(target, dest)
                parent = rel_norm.rsplit("/", 1)[0] if "/" in rel_norm else ""
                add_op_log("rename", {"share": data.get("share", 0), "path": rel_norm, "name": name},
                           req_ip, req_ua)
                return self.send_json({"ok": True, "rel": join_rel(parent, name)})

            if p == "/api/batch-rename/preview":
                if not STATE.cfg.get("allow_delete"):
                    raise ApiError(403, "电脑端已关闭删除/重命名权限")
                plan = build_rename_plan(
                    data.get("share", 0),
                    data.get("paths") or [],
                    data.get("rule"),
                    data.get("items"),
                    str(data.get("conflict") or "rename"),
                )
                plan.pop("_internal", None)
                return self.send_json(plan)

            if p == "/api/batch-rename":
                if not STATE.cfg.get("allow_delete"):
                    raise ApiError(403, "电脑端已关闭删除/重命名权限")
                result = perform_batch_rename(
                    data.get("share", 0),
                    data.get("paths") or [],
                    data.get("rule"),
                    data.get("items"),
                    str(data.get("conflict") or "rename"),
                )
                add_op_log("batch_rename", {
                    "share": data.get("share", 0),
                    "counts": result.get("counts") if isinstance(result, dict) else {},
                    "batch_id": result.get("batch_id") if isinstance(result, dict) else "",
                }, req_ip, req_ua)
                return self.send_json(result)

            if p == "/api/batch-rename/undo":
                if not STATE.cfg.get("allow_delete"):
                    raise ApiError(403, "电脑端已关闭删除/重命名权限")
                result = undo_batch_rename(str(data.get("batch_id") or ""))
                add_op_log("batch_rename_undo", {"batch_id": data.get("batch_id") or ""}, req_ip, req_ua)
                return self.send_json(result)

            if p == "/api/delete":
                if not STATE.cfg.get("allow_delete"):
                    raise ApiError(403, "电脑端已关闭删除")
                paths = data.get("paths") or []
                if not isinstance(paths, list) or not paths:
                    raise ApiError(400, "没有指定要删除的内容")
                done, failed = [], []
                use_trash = bool(STATE.cfg.get("trash_enabled", True))
                for rel in paths:
                    try:
                        _, root, target, rel_norm = resolve(data.get("share", 0), str(rel))
                        if os.path.abspath(target) == os.path.abspath(root):
                            raise ApiError(403, "不能删除共享根目录")
                        if not os.path.exists(target):
                            raise ApiError(404, "不存在")
                        if use_trash:
                            trash_move(root, target, rel_norm)
                        elif os.path.isdir(target):
                            shutil.rmtree(target)
                        else:
                            os.remove(target)
                        done.append(rel_norm)
                    except Exception as e:
                        failed.append({"path": rel, "error": getattr(e, "msg", str(e))})
                add_op_log("delete", {
                    "share": data.get("share", 0), "paths": done, "failed": failed,
                    "trashed": use_trash,
                }, req_ip, req_ua)
                return self.send_json({"ok": True, "deleted": done, "failed": failed,
                                       "trashed": use_trash})

            if p == "/api/trash/restore":
                share_i = data.get("share", 0)
                _, root, _, _ = resolve(share_i, "")
                rel = trash_restore(root, str(data.get("id") or ""))
                return self.send_json({"ok": True, "rel": rel})

            if p == "/api/trash/purge":
                share_i = data.get("share", 0)
                _, root, _, _ = resolve(share_i, "")
                trash_purge(root, str(data.get("id") or ""))
                return self.send_json({"ok": True})

            if p == "/api/trash/empty":
                share_i = data.get("share", 0)
                _, root, _, _ = resolve(share_i, "")
                trash_empty(root)
                return self.send_json({"ok": True})

            if p == "/api/move-copy":
                result = perform_move_copy(
                    data.get("share", 0),
                    data.get("paths") or [],
                    data.get("target_share", data.get("share", 0)),
                    str(data.get("dest") or ""),
                    str(data.get("action") or "copy"),
                    str(data.get("conflict") or "rename"),
                )
                return self.send_json(result)

            if p == "/api/shares/create-multi":
                if not STATE.cfg.get("allow_download", True):
                    raise ApiError(403, "电脑端已关闭下载，不能创建分享")
                link = create_multi_share_link(
                    data.get("share", 0),
                    data.get("paths") or [],
                    str(data.get("password") or ""),
                    data.get("expire_days", 7),
                    data.get("max_downloads", 0),
                    bool(data.get("allow_zip", True)),
                    str(data.get("note") or ""),
                )
                link["url"] = "/s/" + link["id"]
                return self.send_json({"ok": True, "link": link})

            if p == "/api/shares/create-collect":
                if not STATE.cfg.get("allow_upload", True):
                    raise ApiError(403, "电脑端已关闭上传，不能创建收集链接")
                link = create_collect_share_link(
                    data.get("share", 0),
                    str(data.get("path") or ""),
                    str(data.get("password") or ""),
                    data.get("expire_days", 7),
                    data.get("max_uploads", 0),
                    data.get("max_file_size", 0),
                    str(data.get("note") or ""),
                )
                link["url"] = "/s/" + link["id"]
                return self.send_json({"ok": True, "link": link})

            if p == "/api/shares/create":
                if not STATE.cfg.get("allow_download", True):
                    raise ApiError(403, "电脑端已关闭下载，不能创建分享")
                link = create_share_link(
                    data.get("share", 0),
                    str(data.get("path") or ""),
                    str(data.get("password") or ""),
                    data.get("expire_days", 7),
                    data.get("max_downloads", 0),
                    bool(data.get("allow_zip", True)),
                    str(data.get("note") or ""),
                )
                link["url"] = "/s/" + link["id"]
                add_op_log("share_create", {"id": link.get("id"), "mode": link.get("mode"),
                                            "expire_at": link.get("expire_at")}, req_ip, req_ua)
                return self.send_json({"ok": True, "link": link})

            if p == "/api/shares/revoke-all":
                count = revoke_all_share_links()
                add_op_log("share_revoke_all", {"count": count}, req_ip, req_ua)
                return self.send_json({"ok": True, "revoked": count})

            if p == "/api/shares/revoke":
                link = revoke_share_link(str(data.get("id") or ""),
                                         bool(data.get("revoked", True)))
                add_op_log("share_revoke", {"id": link.get("id"), "revoked": link.get("revoked")},
                           req_ip, req_ua)
                return self.send_json({"ok": True, "link": link})

            if p == "/api/shares/delete":
                sid = str(data.get("id") or "")
                delete_share_link(sid)
                add_op_log("share_delete", {"id": sid}, req_ip, req_ua)
                return self.send_json({"ok": True})

            raise ApiError(404, "接口不存在")
        except ApiError as e:
            self.send_json({"ok": False, "error": e.msg}, e.code)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            traceback.print_exc()
            self.send_json({"ok": False, "error": f"服务器内部错误: {e}"}, 500)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type,X-Fshare-Token")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        # 浏览器/下载管理器常先发 HEAD 探一下，这里只回头不回体
        self.head_only = True
        self.do_GET()


# ----------------------------------------------------------------------------- 启动
class FShareServer(ThreadingHTTPServer):
    """
    Windows 上 SO_REUSEADDR 允许多个进程绑同一端口（会互相抢连接），
    这里显式关掉，保证重复启动时第二个实例直接报错退出。
    """
    allow_reuse_address = False
    allow_reuse_port = False


class FShareServer6(FShareServer):
    """同时收 IPv4 和 IPv6（Windows 默认双栈）：一个端口两边都能连。"""
    address_family = socket.AF_INET6

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except OSError:
            pass
        super().server_bind()


def print_banner(cfg: dict):
    ips = local_ips()
    line = "=" * 60
    print(line)
    print(f" {APP_NAME} {VERSION}  局域网文件互通（电脑端）")
    print(line)
    print(" 共享目录:")
    if cfg["shares"]:
        for i, s in enumerate(cfg["shares"]):
            print(f"   [{i}] {s['name']}  ->  {s['path']}")
    else:
        print("   (无) 请在 config.json 的 shares 里填写电脑上的目录")
    print("\n 手机浏览器打开下面任意一个地址 = 网页版（无需安装）:")
    if ips:
        for ip in ips:
            print(f"   http://{ip}:{cfg['port']}")
    else:
        print("   未检测到局域网 IP，请检查网络连接")
    if ips:
        print(f"\n 装 App（两个版本，可同时装）:  http://{ips[0]}:{cfg['port']}/apk")
    v6 = global_ipv6()
    if v6:
        print("\n 对外（不在家、手机用流量）可试下面地址，需要在路由器放行该端口的 IPv6 入站:")
        for ip in v6[:3]:
            print(f"   http://[{ip}]:{cfg['port']}")
        print(" 提示：地址会变，配合「DDNS 助手」把域名指到这里更省事")
    print(f" 本机访问: http://127.0.0.1:{cfg['port']}")
    print(f" 设置界面: http://127.0.0.1:{cfg['port']}/settings  （改共享目录、密码、端口，不用手改 json）")
    print(f" 密码: {cfg['password'] or '（无，同一局域网内任何人可访问）'}")
    print(f" 上传: {'开' if cfg['allow_upload'] else '关'}    删除: {'开' if cfg['allow_delete'] else '关'}"
          f"    下载: {'开' if cfg.get('allow_download', True) else '关'}")
    print(f" 缩略图: {'开（Pillow 已安装）' if HAS_PIL else '关（未安装 Pillow，图片按原图显示）'}")
    print(f" 自动发现端口: {cfg['discovery_port'] or '关闭（0）'}（手机 App 可自动扫描电脑）")
    print(line + "\n按 Ctrl+C 停止服务\n")


# 这些进程即使占了端口也不能强杀（杀了可能蓝屏、断网、掉登录）
PROTECTED_PROCESSES = {
    "system", "system idle process", "registry", "memory compression",
    "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe",
    "lsass.exe", "lsm.exe", "svchost.exe", "fontdrvhost.exe", "dwm.exe",
}


def listening_pids(port):
    """netstat 找出所有在本机监听指定 TCP 端口的 PID（IPv4/IPv6 都算）。"""
    try:
        r = subprocess.run(["netstat", "-ano", "-p", "TCP"],
                           capture_output=True, timeout=8)
        out = (r.stdout or b"").decode("gbk", "ignore")  # 中文 Windows 的 netstat 是 GBK
    except Exception:
        return []
    pids = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[-2].upper() != "LISTENING":
            continue
        if parts[1].rsplit(":", 1)[-1] != str(port):
            continue
        try:
            pids.add(int(parts[-1]))
        except ValueError:
            pass
    return sorted(pids)


def process_info(pid):
    """返回 (进程名, 命令行)；查不到时对应字段为空字符串。仅在准备结束进程时调用。"""
    if pid in (0, 4):
        return "System", ""
    ps = (
        "$p=Get-CimInstance Win32_Process -Filter \"ProcessId=%d\" -ErrorAction SilentlyContinue;"
        "if($p){[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "Write-Output ($p.Name + [char]9 + $p.CommandLine)}" % pid
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, timeout=15)
        txt = (r.stdout or b"").decode("utf-8", "replace").strip()
        if "\t" in txt:
            name, cmd = txt.split("\t", 1)
            return name.strip(), (cmd or "").strip()
        return (txt or "").strip(), ""
    except Exception:
        return "", ""


def is_protected_process(pid, name):
    if pid in (0, 4):
        return True
    return (name or "").strip().lower() in PROTECTED_PROCESSES


def is_fshare_self(name, cmd):
    """按命令行判断是不是 FShare 自己的实例，避免把同名 pythonw 的 DDNS/控制台误杀。"""
    s = ((name or "") + " " + (cmd or "")).lower()
    if "fshare.py" in s:
        return True
    n = (name or "").lower()
    return n.startswith("fshare") and n.endswith(".exe")


def kill_process_tree(pid):
    """taskkill /F /T 强杀进程及其子进程。返回 (是否成功, 错误文本)。"""
    try:
        r = subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"],
                           capture_output=True, timeout=20)
        if r.returncode == 0:
            return True, ""
        err = (r.stderr or r.stdout or b"").decode("gbk", "ignore").strip()
        return False, err or "taskkill 返回码 %s" % r.returncode
    except Exception as e:
        return False, str(e)


def free_port(port, cfg=None):
    """
    绑定前清理端口占用。
    - 系统关键进程：不杀，返回失败让调用方换端口/报错；
    - FShare 自己的残留实例：直接结束（重复启动、上次没退干净）；
    - 其他程序：cfg["auto_kill_occupier"] 为真时自动结束，否则跳过。
    返回 (端口是否已空闲, 说明文本)。
    """
    cfg = cfg or {}
    auto_other = bool(cfg.get("auto_kill_occupier", True))
    my_pid = os.getpid()
    pids = [p for p in listening_pids(port) if p != my_pid]
    if not pids:
        return True, ""

    killed, skipped, failed = [], [], []
    for pid in pids:
        name, cmd = process_info(pid)
        label = name or "未知程序"

        if is_protected_process(pid, name):
            skipped.append("%s(PID %s) 是系统关键进程，不能自动结束" % (label, pid))
            continue

        self_like = is_fshare_self(name, cmd)
        if not self_like and not auto_other:
            skipped.append("%s(PID %s) 占用端口（已关闭“自动结束其他程序”）" % (label, pid))
            continue

        ok, err = kill_process_tree(pid)
        if ok:
            killed.append("%s %s(PID %s)" % (
                "FShare 残留实例" if self_like else "占用程序", label, pid))
        else:
            failed.append("%s(PID %s) 结束失败：%s" % (label, pid, err or "可能需要管理员权限"))

    # 只有主动结束过进程才需要等它释放端口；没杀时端口不会自己空出来，不白等
    if killed:
        for _ in range(24):
            if not listening_pids(port):
                break
            time.sleep(0.25)
    elif pids:
        time.sleep(0.4)  # 给“占用进程刚好自己退出”留一点时间

    still = listening_pids(port)
    notes = []
    if killed:
        notes.append("已自动结束占用 %s 端口的进程：%s" % (port, "、".join(killed)))
    notes.extend(skipped)
    notes.extend(failed)

    if still:
        notes.append("端口 %s 仍被 PID %s 占用" % (port, "、".join(map(str, still))))
        return False, "；".join(notes)
    return True, "；".join(notes)


def main(argv=None):
    global CONFIG_PATH
    ap = argparse.ArgumentParser(description="FShare 局域网文件互通服务")
    ap.add_argument("-c", "--config", default=None, help="配置文件路径，默认同目录 config.json")
    ap.add_argument("--port", type=int, default=None, help="临时指定端口")
    ap.add_argument("--password", default=None, help="临时指定访问密码")
    ap.add_argument("-v", "--verbose", action="store_true", help="打印每次请求")
    args = ap.parse_args(argv)

    # 网页上点「保存并重启」时，新进程会带这个环境变量，等旧端口彻底释放
    delay = os.environ.get("FSHARE_RESTART_DELAY")
    if delay:
        try:
            time.sleep(float(delay))
        except ValueError:
            pass

    if args.config:
        CONFIG_PATH = os.path.abspath(args.config)
    elif os.environ.get("FSHARE_CONFIG"):
        CONFIG_PATH = os.path.abspath(os.environ["FSHARE_CONFIG"])
    cfg = load_config()
    if args.port:
        cfg["port"] = args.port
    if args.password is not None:
        cfg["password"] = args.password
    if args.verbose:
        cfg["verbose"] = True
    STATE.cfg = cfg
    STATE.token = global_auth_token(cfg)
    STATE.thumb_dir = os.path.join(tempfile.gettempdir(), "fshare_thumbs")
    os.makedirs(STATE.thumb_dir, exist_ok=True)

    if not cfg["shares"]:
        print("警告: 没有可用的共享目录，请编辑 config.json 后重启。")

    print_banner(cfg)
    if int(cfg.get("discovery_port") or 0) > 0:
        threading.Thread(target=discovery_loop, args=(cfg["discovery_port"], cfg["port"]), daemon=True).start()
    threading.Thread(target=trash_cleanup_loop, daemon=True).start()

    host = cfg.get("host") or "0.0.0.0"

    def bind_one(p):
        if host in ("0.0.0.0", "", "*", "::"):
            try:
                return FShareServer6(("::", p), Handler)
            except OSError as e6:
                try:
                    return FShareServer(("0.0.0.0", p), Handler)
                except OSError:
                    raise e6
        return FShareServer((host, p), Handler)

    def is_in_use(e):
        return getattr(e, "errno", None) in (48, 98, 10048, 10013) or "in use" in str(e).lower()

    # 首选端口被占：先自动结束占用进程（系统关键进程除外），避免重复启动/残留导致起不来
    try:
        freed, note = free_port(cfg["port"], cfg)
        if note:
            print(note)
        if not freed:
            print(f"提示：{note}，将尝试后续端口或等待手动处理。")
    except Exception as e:
        print(f"端口占用检查出错（忽略，继续尝试绑定）：{e}")

    httpd, used = None, cfg["port"]
    for p in range(cfg["port"], min(cfg["port"] + 10, 65536)):
        try:
            httpd = bind_one(p)
            used = p
            break
        except OSError as e:
            if is_in_use(e):
                print(f"端口 {p} 被占用，试下一个…")
                continue
            print(f"启动失败: {e}")
            return 1
    if httpd is None:
        print(f"启动失败：{cfg['port']} 起连续 10 个端口都被占用，请先关掉占用的程序")
        return 1

    if used != cfg["port"]:
        old = cfg["port"]
        cfg["port"] = used
        try:
            save_config(cfg)
            print(f"已自动改用端口 {used}（原 {old} 被占用），配置已写回 config.json")
        except Exception as e:
            print(f"已自动改用端口 {used}（原 {old} 被占用），但写配置失败：{e}")

    try:
        httpd.daemon_threads = True
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())
