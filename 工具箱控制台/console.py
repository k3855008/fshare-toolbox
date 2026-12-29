#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
工具箱控制台 —— 一个页面管所有本机小工具（启停 / 开机自启 / 打开面板）

设计目标：以后加新工具只改 tools.json，不碰代码。
每个工具一条记录：id / name / desc / port / kind / cwd / start(命令数组) / home / settings / autostart(启动项名)

kind 三种：
  managed —— 可启停的普通程序，start 是启动命令，autostart 是 HKCU Run 里的项名
  monitor —— 只按端口看在线状态，不启停
  service —— Windows 服务，service 是服务名，启停用 sc，自启=服务启动类型（自动/手动）

只用标准库。Windows 上跑：pythonw console.py
"""
import base64
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from license.validator import (
        ActivationStatus, OnlineValidator, activate as license_activate,
        check_activation as license_check, _load_activation_data,
    )
    from license.hardware_id import get_machine_code
    from license.config import (
        APP_NAME as LICENSE_APP_NAME,
        PRODUCT_KEY as LICENSE_PRODUCT_KEY,
        PURCHASE_URL as LICENSE_PURCHASE_URL,
        HOMEPAGE_URL as LICENSE_HOMEPAGE_URL,
        ONLINE_ENABLED as LICENSE_ONLINE_ENABLED,
        TRIAL_DAYS as LICENSE_TRIAL_DAYS,
    )
    LICENSE_AVAILABLE = True
    LICENSE_IMPORT_ERROR = ""
except Exception as _license_exc:  # 授权模块异常不能让 pythonw 控制台直接起不来
    LICENSE_AVAILABLE = False
    LICENSE_IMPORT_ERROR = repr(_license_exc)

if "__compiled__" in globals() or getattr(sys, "frozen", False):
    ROOT = os.path.dirname(os.path.abspath(sys.executable))
else:
    ROOT = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(ROOT)          # 工具箱根目录的上级目录
CONFIG_PATH = os.path.join(ROOT, "tools.json")
WEB_DIR = os.path.join(ROOT, "web")
FSHARE_CFG = os.path.join(BASE, "局域网文件互通", "server", "config.json")
FSHARE_DIR = os.path.join(BASE, "局域网文件互通")
PACKAGE_DIR = os.path.join(BASE, "软件安装包")
DDNS_CFG = os.path.join(BASE, "DDNS助手", "config.json")
VERSION = "1.7.0"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
TASK_PREFIX = "ToolboxBoot_"
TASK_DIR = os.path.join(ROOT, "tasks")

# 关键：父进程是 pythonw（没有控制台），每次起 netstat/taskkill/schtasks 都会
# 弹一个黑色控制台窗口闪一下并抢焦点。统一加 CREATE_NO_WINDOW 关掉它。
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
DETACH = (0x00000200 | NOWIN) if os.name == "nt" else 0       # NEW_PROCESS_GROUP | CREATE_NO_WINDOW


def run_hidden(args, timeout=10, **kw):
    return subprocess.run(args, capture_output=True, timeout=timeout,
                          creationflags=NOWIN, **kw)


def is_admin():
    """当前进程是不是管理员：服务启停需要管理员权限。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


ADMIN = is_admin()


# ----------------------------------------------------------------- 授权
def license_snapshot(wait=0.0, force_refresh=False):
    """返回给前端的授权状态；默认只读本地缓存，不阻塞控制台轮询。"""
    if not LICENSE_AVAILABLE:
        return {
            "available": False,
            "locked": False,
            "status": "module_error",
            "is_activated": False,
            "machine_code": "",
            "message": "授权模块加载失败：%s" % LICENSE_IMPORT_ERROR,
            "purchase_url": "",
            "homepage_url": "",
            "online_enabled": False,
        }

    machine_code = get_machine_code()
    validator = OnlineValidator()
    activation_code = ""
    try:
        activation_code = _load_activation_data(machine_code).get("activation_code", "")
    except Exception:
        activation_code = ""

    if force_refresh:
        validator.revalidate(machine_code, activation_code)
        validator.wait_for_validation(max(0.1, float(wait or 5.0)))
    elif wait > 0:
        validator.wait_for_validation(float(wait))

    info = license_check()
    data = info.to_dict()
    locked = not (info.is_activated or info.status == ActivationStatus.TRIAL)
    data.update({
        "available": True,
        "locked": locked,
        "app_name": LICENSE_APP_NAME,
        "product_key": LICENSE_PRODUCT_KEY,
        "trial_days": LICENSE_TRIAL_DAYS,
        "purchase_url": LICENSE_PURCHASE_URL + machine_code,
        "homepage_url": LICENSE_HOMEPAGE_URL,
        "online_enabled": LICENSE_ONLINE_ENABLED,
        "server_online": bool(validator.is_validated and not validator.offline_mode),
    })
    return data


def license_is_locked():
    """试用结束且未激活时，控制台写操作进入只读模式。"""
    if not LICENSE_AVAILABLE:
        return False
    try:
        return bool(license_snapshot().get("locked"))
    except Exception:
        # 授权模块自身异常不阻断用户管理本机工具；异常会显示在授权状态里。
        return False


def start_license_validation():
    if not LICENSE_AVAILABLE:
        return
    try:
        machine_code = get_machine_code()
        code = _load_activation_data(machine_code).get("activation_code", "")
        OnlineValidator().start_background_validation(machine_code, code)
    except Exception as e:
        print("[授权] 启动在线校验失败: %s" % e)


# ----------------------------------------------------------------- 配置
def load_raw():
    with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_raw(cfg):
    """原子写回 tools.json（UTF-8、缩进 2，保留中文）。"""
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


def _load_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default if default is not None else {}


def _save_json(path, cfg):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


DDNS_PROVIDERS = ("dnspod", "aliyun", "cloudflare")


def _clean_ddns_domain(d, default_ttl=600):
    if not isinstance(d, dict):
        return None
    name = str(d.get("name") or "").strip().lower().rstrip(".")
    if not name or "." not in name:
        return None
    provider = d.get("provider")
    if provider not in DDNS_PROVIDERS:
        provider = "dnspod"
    try:
        ttl = int(d.get("ttl") or default_ttl or 600)
    except (TypeError, ValueError):
        ttl = int(default_ttl or 600)
    return {"name": name, "provider": provider, "ttl": ttl,
            "enabled": bool(d.get("enabled", True))}


def merge_ddns_domains(old_domains, incoming, default_ttl=600):
    """向导只新增/更新域名，不删除 DDNS 面板里管理的域名。

    向导表单是打开时的快照；若之后在 DDNS 面板增删过域名，旧表单全量
    提交会把新域名抹掉（表现为“添加域名保存后刷新消失”）。因此以磁盘
    现有列表为底按域名合并：已存在域名保留各自 TTL，仅更新服务商/启用
    状态；提交中的新域名追加；未提交的旧域名一律保留。删除域名统一在
    DDNS 助手面板操作。
    """
    merged = []
    index = {}
    for d in old_domains or []:
        item = _clean_ddns_domain(d, default_ttl)
        if not item or item["name"] in index:
            continue
        index[item["name"]] = len(merged)
        merged.append(item)
    for d in incoming or []:
        item = _clean_ddns_domain(d, default_ttl)
        if not item:
            continue
        if item["name"] in index:
            pos = index[item["name"]]
            # 向导不提交 TTL，更新时保留该域名原有 TTL，避免被全局值重置
            merged[pos]["provider"] = item["provider"]
            merged[pos]["enabled"] = item["enabled"]
        else:
            index[item["name"]] = len(merged)
            merged.append(item)
    return merged


def _mask(s):
    """半明文掩码：留前 3 位 + 末位，中间打码；≤4 位全打码。"""
    s = str(s or "")
    if not s:
        return ""
    if len(s) <= 4:
        return "••••"
    return s[:3] + "••••" + s[-1]


def _expand(s, pyw):
    if not isinstance(s, str):
        return s
    return s.replace("{base}", BASE).replace("{pythonw}", pyw)


def _placeholder(s, pyw):
    """界面保存时把绝对路径收回 {base}/{pythonw}，配置可移植、也好读。"""
    if not isinstance(s, str) or not s:
        return s
    try:
        if BASE and s.lower().startswith(BASE.lower()):
            s = "{base}" + s[len(BASE):]
        if pyw and s.lower().startswith(pyw.lower()):
            s = "{pythonw}" + s[len(pyw):]
    except Exception:
        pass
    return s


def expand_tools(cfg, pyw):
    tools = []
    for t in cfg.get("tools") or []:
        t = dict(t)
        t["cwd"] = _expand(t.get("cwd") or ROOT, pyw)
        if isinstance(t.get("start"), list):
            t["start"] = [_expand(x, pyw) for x in t["start"]]
        elif isinstance(t.get("start"), str):
            t["start"] = _expand(t["start"], pyw)
        if t.get("app"):
            t["app"] = _expand(t["app"], pyw)
        if t.get("folder"):
            t["folder"] = _expand(t["folder"], pyw)
        tools.append(t)
    return tools


def split_cmdline(s):
    """把界面上的一整行启动命令拆成 argv；正确处理带空格的引号路径。"""
    s = (s or "").strip()
    if not s:
        return []
    toks = shlex.split(s, posix=False)
    out = []
    for t in toks:
        if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
            t = t[1:-1]
        out.append(t)
    return out


def join_cmdline(start):
    if not start:
        return ""
    if isinstance(start, str):
        return start
    try:
        return subprocess.list2cmdline([str(x) for x in start])
    except Exception:
        return " ".join(str(x) for x in start)


def slug_id(name):
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "").strip().lower()).strip("-_")
    return (s[:24] or "tool") + "-" + uuid.uuid4().hex[:4]


def normalize_tool(data, old=None):
    """校验并生成一条可写回 tools.json 的工具配置。old 用于保留未编辑字段。"""
    old = old or {}
    t = {k: v for k, v in old.items()}

    name = str(data.get("name") or "").strip()
    if not name:
        raise ValueError("名称必填")
    t["name"] = name

    tid = str(data.get("id") or old.get("id") or "").strip()
    if not tid:
        tid = slug_id(name)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", tid):
        raise ValueError("标识只能用英文、数字、-、_（1–48 位）")
    t["id"] = tid

    t["desc"] = str(data.get("desc") or "").strip()

    port_raw = str(data.get("port") or "").strip()
    port = 0
    if port_raw:
        try:
            port = int(port_raw)
        except ValueError:
            raise ValueError("端口必须是数字")
        if not (1 <= port <= 65535):
            raise ValueError("端口范围 1–65535")
    t["port"] = port

    home = str(data.get("home") or "").strip()
    settings = str(data.get("settings") or "").strip()
    if port and not home:
        home = f"http://127.0.0.1:{port}"
    t["home"] = home
    t["settings"] = settings
    t["app"] = str(data.get("app") or "").strip()      # 可选：本机程序 exe，卡片上的“打开”
    t["folder"] = str(data.get("folder") or old.get("folder") or "").strip()  # 可选：安装包/资料目录

    cwd = str(data.get("cwd") or "").strip()
    start_cmd = str(data.get("start_cmd") or "").strip()
    autostart_name = str(data.get("autostart") or "").strip()

    # ---------- 三种卡片类型
    kind = str(data.get("kind") or "").strip().lower()
    if kind not in ("managed", "monitor", "service"):
        kind = "service" if data.get("service") else ("managed" if start_cmd else "monitor")

    if kind == "service":
        service = str(data.get("service") or old.get("service") or "").strip()
        if not service:
            raise ValueError("Windows 服务卡片必须填服务名（如 RustDesk）")
        t["kind"] = "service"
        t["service"] = service
        t.pop("start", None)
        t.pop("cwd", None)
        t["autostart"] = ""     # 服务自启看服务自己的启动类型，不写 HKCU Run
        _pyw = RAW_CFG.get("pythonw") or sys.executable
        if t.get("app"):
            t["app"] = _placeholder(t["app"], _pyw)
        if t.get("folder"):
            t["folder"] = _placeholder(t["folder"], _pyw)
        return t

    t.pop("service", None)
    if start_cmd:
        t["kind"] = "managed"
        t["start"] = split_cmdline(start_cmd)
        if not t["start"]:
            raise ValueError("启动命令无法解析")
        t["cwd"] = cwd or "{base}"
        t["autostart"] = autostart_name or tid
    else:
        # 只监控端口：不能启停、不能自启（因为没有启动命令）
        t["kind"] = "monitor"
        t.pop("start", None)
        t["cwd"] = cwd
        t["autostart"] = ""
    t.pop("managed", None)   # 是否可启停由 kind 决定，不存冗余字段

    # 写回时把本机绝对路径收回占位符
    pyw = RAW_CFG.get("pythonw") or sys.executable
    t["cwd"] = _placeholder(t.get("cwd") or "", pyw)
    if isinstance(t.get("start"), list):
        t["start"] = [_placeholder(x, pyw) for x in t["start"]]
    if t.get("app"):
        t["app"] = _placeholder(t["app"], pyw)
    if t.get("folder"):
        t["folder"] = _placeholder(t["folder"], pyw)
    return t


def resolve_pyw(cfg):
    """配置里指定的 pythonw 若不存在（换过机器/重装过 Python），跟随当前程序解释器，
    不再死守一个失效路径导致后台工具起不来。"""
    raw = str(cfg.get("pythonw") or "").strip()
    if raw and os.path.exists(raw):
        return raw
    return sys.executable


def detect_interpreters():
    """列出本机可用的 Python 解释器，供界面下拉选择；exists 标记文件是否真的在。"""
    cands = []
    seen = set()

    def add(path, kind):
        if not path:
            return
        ap = os.path.normpath(path)
        if ap.lower() in seen:
            return
        seen.add(ap.lower())
        cands.append({"path": ap, "kind": kind, "exists": os.path.exists(ap)})

    add(sys.executable, "当前程序")
    try:
        r = run_hidden(["py", "-3", "-c", "import sys;print(sys.executable)"], timeout=5)
        out = r.stdout.decode("gbk", "ignore").strip()
        if out:
            add(out, "py 启动器")
    except Exception:
        pass
    homes = [os.environ.get("LOCALAPPDATA", ""),
             os.environ.get("ProgramFiles", ""),
             os.environ.get("ProgramFiles(x86)", "")]
    for home in homes:
        if not home:
            continue
        for ver in ("Python310", "Python311", "Python312", "Python313", "Python314"):
            for exe in ("pythonw.exe", "python.exe"):
                add(os.path.join(home, "Programs", "Python", ver, exe), "已安装")
                add(os.path.join(home, "Programs", ver, exe), "已安装")
                add(os.path.join(home, ver, exe), "已安装")
    # 下拉里只列真实存在的解释器；失效的历史路径不列出来添乱
    return [c for c in cands if c["exists"]]


RAW_CFG = load_raw()
PYW = resolve_pyw(RAW_CFG)
PORT = int(RAW_CFG.get("console_port") or 8700)
TOOLS = expand_tools(RAW_CFG, PYW)


def reload_tools():
    global RAW_CFG, PYW, PORT, TOOLS
    RAW_CFG = load_raw()
    PYW = resolve_pyw(RAW_CFG)
    PORT = int(RAW_CFG.get("console_port") or PORT)
    TOOLS = expand_tools(RAW_CFG, PYW)


# ----------------------------------------------------------------- 进程探测
def port_open(port, host="127.0.0.1", timeout=0.35):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, int(port))) == 0
    except Exception:
        return False
    finally:
        s.close()


def port_pid(port):
    """用 netstat 找监听某端口的 PID（本机工具都是自己起的，够用）。"""
    try:
        r = run_hidden(["netstat", "-ano", "-p", "TCP"], timeout=8)
        out = r.stdout.decode("gbk", "ignore")      # 中文 Windows 的 netstat 是 GBK
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[-2].upper() != "LISTENING":
            continue
        local = parts[1]
        if local.rsplit(":", 1)[-1] != str(port):
            continue
        try:
            return int(parts[-1])
        except ValueError:
            continue
    return None


def lan_ipv4():
    """取本机首选局域网 IPv4；UDP connect 不会真正发包。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    finally:
        s.close()
    try:
        return socket.gethostbyname(socket.gethostname())
    except Exception:
        return "127.0.0.1"


def fshare_port():
    fs = _load_json(FSHARE_CFG, {})
    try:
        return int(fs.get("port") or 8686)
    except (TypeError, ValueError):
        return 8686


def _safe_base_apk(rel_or_path):
    """把控制台给出的 APK 路径限制在工具箱根目录内。"""
    s = str(rel_or_path or "").strip().replace("\\", "/")
    if not s:
        return None
    if os.path.isabs(s):
        path = os.path.abspath(s)
    else:
        path = os.path.abspath(os.path.join(BASE, *s.split("/")))
    base_abs = os.path.abspath(BASE)
    try:
        if os.path.commonpath([base_abs, path]) != base_abs:
            return None
    except ValueError:
        return None
    if os.path.isfile(path) and path.lower().endswith(".apk"):
        return path
    return None


def _scan_apk_dir(folder, depth=2):
    """扫描安装包目录：默认看当前层和一级子目录，避免扫进深层构建目录。"""
    out = []
    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        return out
    root_depth = folder.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(folder):
        cur_depth = dirpath.rstrip(os.sep).count(os.sep) - root_depth
        if cur_depth >= depth:
            dirnames[:] = []
        for name in filenames:
            if name.lower().endswith(".apk"):
                path = os.path.join(dirpath, name)
                if os.path.isfile(path):
                    out.append(path)
    return out


def discover_tool_apks(t):
    """发现卡片对应安装目录里的 APK，供手机扫码下载。"""
    if not t:
        return []
    tid = str(t.get("id") or "").lower()
    name = str(t.get("name") or "").lower()
    dirs = []

    folder = t.get("folder") or ""
    if folder and os.path.isdir(folder):
        dirs.append(folder)

    # 软件安装包按工具 id / 常见英文目录名分子目录，例如 Syncthing、RustDesk。
    if os.path.isdir(PACKAGE_DIR):
        try:
            children = [os.path.join(PACKAGE_DIR, x) for x in os.listdir(PACKAGE_DIR)]
        except OSError:
            children = []
        for d in children:
            if not os.path.isdir(d):
                continue
            base = os.path.basename(d).lower()
            if tid and (tid in base or base in tid):
                dirs.append(d)
            elif base and base in name:
                dirs.append(d)
        if tid == "fshare" or "fshare" in name:
            dirs.append(FSHARE_DIR)

    if tid == "fshare" and os.path.isdir(FSHARE_DIR):
        dirs.append(FSHARE_DIR)

    paths = []
    seen = set()
    for d in dirs:
        for p in _scan_apk_dir(d, depth=2):
            real = os.path.realpath(p)
            if real in seen:
                continue
            seen.add(real)
            paths.append(p)

    items = []
    port = fshare_port()
    ip = lan_ipv4()
    for p in sorted(paths, key=lambda x: os.path.getmtime(x), reverse=True)[:12]:
        rel = os.path.relpath(p, BASE).replace(os.sep, "/")
        q = urllib.parse.urlencode({"src": "toolbox", "p": rel})
        items.append({
            "name": os.path.basename(p),
            "rel": rel,
            "size": os.path.getsize(p),
            "url": f"http://{ip}:{port}/apk?{q}",
        })
    return items


def apk_qr_data_uri(text):
    try:
        import base64
        import io
        import qrcode
        img = qrcode.make(text, box_size=8, border=2)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return ""


def autostart_on(value):
    if not value or os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, value)
            return True
    except Exception:
        return False


def autostart_set(t, enable):
    value = t.get("autostart") or ""
    if not value:
        raise RuntimeError("这个工具没有启动命令，只监控端口时不能设开机自启")
    if not t.get("start"):
        raise RuntimeError("请先填写启动命令，才能设置开机自启")
    if os.name != "nt":
        raise RuntimeError("只支持 Windows")
    import winreg
    if enable:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.SetValueEx(k, value, 0, winreg.REG_SZ, run_cmd_for(t))
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, value)
    except FileNotFoundError:
        pass


def run_argv_for(t):
    """返回绝对化后的启动 argv。开机任务默认 cwd 是 system32，相对脚本必须补全。"""
    cwd = t.get("cwd") or ""
    out = []
    for p in t.get("start") or []:
        q = str(p)
        if (cwd and q and not os.path.isabs(q)
                and not q.startswith("-") and not q.isdigit()):
            looks_file = (
                bool(re.search(r"\.(py|pyw|exe|bat|cmd|js|vbs|ps1)$", q, re.I))
                or ("\\" in q) or ("/" in q)
            )
            if looks_file:
                ap = os.path.normpath(os.path.join(cwd, q))
                if os.path.exists(ap):
                    q = ap
        out.append(q)
    return out


def run_cmd_for(t):
    try:
        return subprocess.list2cmdline(run_argv_for(t))
    except Exception:
        return " ".join(run_argv_for(t))


# ------------------------------------------------- SYSTEM 开机计划任务
_task_exists_cache = {}


def boot_task_name(t):
    tid = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(t.get("id") or "tool")).strip("-_.")
    return TASK_PREFIX + (tid[:40] or "tool")


def _decode_proc(r):
    raw = (r.stdout or b"") + (r.stderr or b"")
    for enc in ("gbk", "utf-8", "mbcs"):
        try:
            return raw.decode(enc).strip()
        except Exception:
            pass
    return raw.decode("gbk", "ignore").strip()


def boot_task_exists(t, force=False):
    if os.name != "nt" or not t.get("start"):
        return False
    name = boot_task_name(t)
    now = time.time()
    if not force and name in _task_exists_cache:
        ts, val = _task_exists_cache[name]
        if now - ts < 5:
            return val
    try:
        r = run_hidden(["schtasks", "/Query", "/TN", name], timeout=6)
        val = r.returncode == 0
    except Exception:
        val = False
    _task_exists_cache[name] = (now, val)
    return val


def boot_task_xml(t, name):
    from xml.sax.saxutils import escape

    argv = run_argv_for(t)
    if not argv:
        raise RuntimeError("没有启动命令，不能创建开机计划任务")
    cwd = t.get("cwd") or os.path.dirname(argv[0]) or ""
    args = subprocess.list2cmdline(argv[1:])
    desc = "Doubao Toolbox boot task: %s" % (t.get("name") or t.get("id") or name)
    return f'''<?xml version="1.0" encoding="utf-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>{escape(desc)}</Description>
    <URI>\\{escape(name)}</URI>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger>
      <Enabled>true</Enabled>
      <Delay>PT15S</Delay>
    </BootTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>S-1-5-18</UserId>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(argv[0])}</Command>
      <Arguments>{escape(args)}</Arguments>
      <WorkingDirectory>{escape(cwd)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
'''


def boot_task_install(t):
    if os.name != "nt":
        raise RuntimeError("只支持 Windows")
    if not ADMIN:
        raise PermissionError("需要管理员权限注册系统开机任务")
    name = boot_task_name(t)
    os.makedirs(TASK_DIR, exist_ok=True)
    xml_path = os.path.join(TASK_DIR, re.sub(r"[^A-Za-z0-9_.-]", "_", name) + ".xml")
    with open(xml_path, "w", encoding="utf-16") as f:
        f.write(boot_task_xml(t, name))
    r = run_hidden(
        ["schtasks", "/Create", "/TN", name, "/XML", xml_path, "/F"],
        timeout=20)
    if r.returncode != 0:
        raise RuntimeError("计划任务注册失败：" + _decode_proc(r))
    _task_exists_cache[name] = (time.time(), True)
    return name


def boot_task_delete(t):
    if os.name != "nt":
        return
    name = boot_task_name(t)
    try:
        run_hidden(["schtasks", "/Delete", "/TN", name, "/F"], timeout=10)
    except Exception:
        pass
    _task_exists_cache[name] = (time.time(), False)


def boot_task_run(t):
    name = boot_task_name(t)
    r = run_hidden(["schtasks", "/Run", "/TN", name], timeout=15)
    if r.returncode != 0:
        raise RuntimeError("计划任务启动失败：" + _decode_proc(r))
    return name


def boot_task_end(t):
    name = boot_task_name(t)
    try:
        run_hidden(["schtasks", "/End", "/TN", name], timeout=10)
    except Exception:
        pass


def autostart_mode(t):
    if tool_kind(t) != "managed" or not t.get("start"):
        return "off"
    if boot_task_exists(t):
        return "boot"
    if autostart_on(t.get("autostart")):
        return "login"
    return "off"


def find(tool_id):
    for t in TOOLS:
        if t["id"] == tool_id:
            return t
    raise KeyError(tool_id)


def tool_kind(t):
    """兼容旧配置：没有 kind 时按有没有启动命令推断。"""
    k = (t.get("kind") or "").strip().lower()
    if k in ("managed", "monitor", "service"):
        return k
    if t.get("service"):
        return "service"
    return "managed" if t.get("start") else "monitor"


# ----------------------------------------------------------------- Windows 服务
def _sc_output(r):
    raw = (r.stdout or b"") + (r.stderr or b"")
    for enc in ("gbk", "utf-8", "mbcs"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("gbk", "ignore")


def _sc_denied(out):
    low = (out or "").lower()
    return ("拒绝访问" in low or "access is denied" in low or "失败 5" in low
            or "失败:5" in low or "error 5" in low)


def service_state(name):
    """返回 running / stopped / starting / stopping / paused / missing / unknown。"""
    try:
        out = _sc_output(run_hidden(["sc", "query", name], timeout=8))
    except Exception:
        return "unknown"
    up = out.upper()
    if "1060" in up or "指定的服务未安装" in out or "DOES NOT EXIST" in up:
        return "missing"
    if "RUNNING" in up:
        return "running"
    if "START_PENDING" in up:
        return "starting"
    if "STOP_PENDING" in up:
        return "stopping"
    if "PAUSED" in up:
        return "paused"
    if "STOPPED" in up:
        return "stopped"
    return "unknown"


def service_start_type(name):
    """返回 auto / manual / disabled / unknown。"""
    try:
        out = _sc_output(run_hidden(["sc", "qc", name], timeout=8))
    except Exception:
        return "unknown"
    up = out.upper()
    if "AUTO_START" in up:
        return "auto"
    if "DEMAND_START" in up:
        return "manual"
    if "DISABLED" in up:
        return "disabled"
    return "unknown"


def _wait_service(name, target, seconds=15):
    for _ in range(int(seconds / 0.4)):
        time.sleep(0.4)
        if service_state(name) == target:
            return True
    return False


def service_start(t):
    name = t.get("service") or ""
    if not name:
        raise RuntimeError("没填服务名")
    st = service_state(name)
    if st == "running":
        return {"ok": True, "msg": "服务已经在运行"}
    if st == "missing":
        raise RuntimeError(f"服务 {name} 不存在")
    out = _sc_output(run_hidden(["sc", "start", name], timeout=25))
    if _sc_denied(out):
        raise RuntimeError("启动服务需要管理员权限：请用“启动控制台.bat”（会请求管理员）重开控制台")
    if _wait_service(name, "running"):
        return {"ok": True, "msg": "服务已启动"}
    return {"ok": False, "msg": "已发出启动指令，但服务还没进入运行状态：" + out.strip()[:160]}


def service_stop(t):
    name = t.get("service") or ""
    if not name:
        raise RuntimeError("没填服务名")
    st = service_state(name)
    if st == "stopped":
        return {"ok": True, "msg": "服务本来就是停止状态"}
    if st == "missing":
        raise RuntimeError(f"服务 {name} 不存在")
    out = _sc_output(run_hidden(["sc", "stop", name], timeout=25))
    if _sc_denied(out):
        raise RuntimeError("停止服务需要管理员权限：请用“启动控制台.bat”（会请求管理员）重开控制台")
    if _wait_service(name, "stopped", 20):
        return {"ok": True, "msg": "服务已停止"}
    return {"ok": False, "msg": "已发出停止指令，但服务还没停下：" + out.strip()[:160]}


def service_restart(t):
    service_stop(t)
    time.sleep(0.8)
    return service_start(t)


def service_autostart(t, enable):
    name = t.get("service") or ""
    if not name:
        raise RuntimeError("没填服务名")
    mode = "auto" if enable else "demand"
    out = _sc_output(run_hidden(["sc", "config", name, "start=", mode], timeout=20))
    if _sc_denied(out):
        raise RuntimeError("修改服务启动类型需要管理员权限：请用“启动控制台.bat”重开控制台")
    if "FAILED" in out.upper() or "失败" in out:
        raise RuntimeError("修改失败：" + out.strip()[:160])
    return service_start_type(name)


# ----------------------------------------------------------------- 启停
def start_tool(t):
    if port_open(t.get("port") or 0):
        return {"ok": True, "msg": "已经在跑了"}
    if not t.get("start"):
        raise RuntimeError("没配启动命令")
    if boot_task_exists(t):
        boot_task_run(t)
    else:
        flags = 0
        if os.name == "nt":
            flags = DETACH | NOWIN            # 新进程组，并禁止弹黑窗
        subprocess.Popen(t["start"], cwd=t["cwd"], creationflags=flags,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, close_fds=True)
    for _ in range(40):                      # 最多等 8 秒看端口起来没
        time.sleep(0.2)
        if port_open(t.get("port") or 0):
            return {"ok": True, "msg": "已启动"}
    return {"ok": False, "msg": "进程起来了但端口没响应，去日志里看看"}


def syncthing_home(t):
    """从工作目录或 syncthing.exe 路径定位实例 home（其下有 config/config.xml）。"""
    candidates = []
    cwd = t.get("cwd") or ""
    if cwd:
        candidates.append(cwd)
    start = t.get("start") or []
    if isinstance(start, str):
        start = split_cmdline(start)
    for item in start:
        item = str(item or "")
        if item.lower().endswith("syncthing.exe"):
            candidates.append(os.path.dirname(item))
    for d in candidates:
        if d and os.path.exists(os.path.join(d, "config", "config.xml")):
            return d
    return ""


def syncthing_graceful_shutdown(t, wait_sec=9):
    """Syncthing 是监控父进程 + 工作子进程；只杀监听端口的子进程会被父进程拉起。
    优先调用本机 REST shutdown，让整棵进程树正常退出。"""
    port = t.get("port") or 0
    home = syncthing_home(t)
    if not port or not home or not port_open(port):
        return False
    try:
        import urllib.request
        import xml.etree.ElementTree as ET

        cfg_path = os.path.join(home, "config", "config.xml")
        root = ET.parse(cfg_path).getroot()
        key_node = root.find(".//gui/apikey")
        api_key = (key_node.text or "").strip() if key_node is not None else ""
        if not api_key:
            return False

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/rest/system/shutdown",
            data=b"",
            method="POST",
            headers={"X-API-Key": api_key},
        )
        try:
            urllib.request.urlopen(req, timeout=3).read()
        except Exception:
            # Syncthing 可能在返回 HTTP 响应前关闭连接；以端口释放为准。
            pass

        for _ in range(int(wait_sec * 5)):
            if not port_open(port):
                return True
            time.sleep(0.2)
        return not port_open(port)
    except Exception:
        return False


def stop_tool(t):
    port = t.get("port") or 0
    pid = port_pid(port)
    if not pid:
        if boot_task_exists(t):
            boot_task_end(t)
        return {"ok": True, "msg": "本来就没在跑"}

    boot_managed = boot_task_exists(t)
    if syncthing_graceful_shutdown(t):
        if boot_managed:
            boot_task_end(t)
        return {"ok": True, "msg": "已停止"}

    if boot_managed:
        # 先通知任务计划程序结束任务实例，避免强杀后被失败重启策略拉起。
        boot_task_end(t)
        for _ in range(20):
            time.sleep(0.25)
            if not port_open(port):
                return {"ok": True, "msg": "已停止"}

    pid = port_pid(port) or pid
    r = run_hidden(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=15)
    for _ in range(25):
        time.sleep(0.2)
        if not port_open(port):
            if boot_managed:
                boot_task_end(t)
            return {"ok": True, "msg": "已停止"}
    msg = (r.stdout or r.stderr or b"").decode("gbk", "ignore").strip()
    return {"ok": False, "msg": "停不掉：" + (msg or "看任务管理器")}


# ----------------------------------------------------------------- HTTP
# ------------------------------------------------------------- 环境自检
# 把踩过的坑固化成一条条检查：新电脑装完先跑一遍，能直接看出卡在哪。
_DIAG_PS = r'''
$ErrorActionPreference='SilentlyContinue'
$o=[ordered]@{}
$o.admin=$false
try{$o.admin=([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)}catch{}
$v6=@(Get-NetIPAddress -AddressFamily IPv6 | Where-Object { $_.IPAddress -notlike 'fe80*' -and $_.IPAddress -ne '::1' })
$o.v6_pref=@($v6 | Where-Object {$_.AddressState -eq 'Preferred'} | ForEach-Object { $_.IPAddress })
$o.v6_dep=@($v6 | Where-Object {$_.AddressState -eq 'Deprecated'} | ForEach-Object { $_.IPAddress })
$o.v6_tmp=@($v6 | Where-Object {$_.SuffixOrigin -eq 'Random'} | ForEach-Object { $_.IPAddress })
$o.v6_route=[bool](Get-NetRoute -AddressFamily IPv6 -DestinationPrefix '::/0')
$o.portproxy=@(netsh interface portproxy show v6tov4 | Where-Object { $_ -match '21118' } | ForEach-Object { $_.Trim() })
$ip=(Get-CimInstance Win32_Service -Filter "Name='iphlpsvc'")
if($ip){$o.iphlpsvc=($ip.State.ToString()+'/'+$ip.StartMode)}else{$o.iphlpsvc=''}
$o.listen=@{}
foreach($p in 8686,8690,8700,21118){ $o.listen["$p"]=[bool](Get-NetTCPConnection -State Listen -LocalPort $p) }
$rd=(Get-CimInstance Win32_Service -Filter "Name='RustDesk'")
if($rd){$o.rustdesk=($rd.State.ToString()+'/'+$rd.StartMode)}else{$o.rustdesk=''}
$o.ac_sleep=$null
$ln=powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE | Select-String -Pattern '当前交流电源设置索引' | Select-Object -First 1
if($ln){$o.ac_sleep=(($ln.Line -split ':')[-1]).Trim()}
$ie=Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
$o.proxy_enable=[int]$ie.ProxyEnable
$o.proxy_server=[string]$ie.ProxyServer
$o.vnic=@(Get-NetAdapter | Where-Object { $_.Status -eq 'Up' -and $_.InterfaceDescription -match 'VMware|VirtualBox|Hyper-V|TAP|Loopback|Tailscale|ZeroTier|Wintun' } | ForEach-Object { $_.Name })
$o.av=@(Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct | ForEach-Object {
  $ap=[string]$_.pathToSignedProductExe
  $exists=$true
  if($ap -match '^[A-Za-z]:[\\/]' -or $ap -match '\.exe'){
    $exe=$ap.Trim('"')
    if($exe -match '^(.+?\.exe)'){ $exe=$Matches[1] }
    if($exe){ $exists=Test-Path -LiteralPath $exe }
  }
  [pscustomobject]@{ name=[string]$_.displayName; path=$ap; exists=[bool]$exists }
})
$o|ConvertTo-Json -Depth 5 | Out-File -FilePath '__OUT__' -Encoding utf8
'''


def _ps_json(script, timeout=45):
    """跑 PowerShell 并把结果写成 UTF-8 文件再读，避开控制台编码乱码。"""
    tmp = os.path.join(os.environ.get("TEMP") or ".", "tbdiag_%s.json" % uuid.uuid4().hex)
    try:
        script = script.replace("__OUT__", tmp)
        enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        run_hidden(["powershell", "-NoProfile", "-NonInteractive",
                    "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
                   timeout=timeout)
        with open(tmp, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception as e:
        return {"_error": str(e)}
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass


def _diag_domains():
    """从 DDNS 助手配置里取要检查的域名。"""
    try:
        p = os.path.join(BASE, "DDNS助手", "config.json")
        with open(p, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return [d.get("name") for d in (cfg.get("domains") or [])
                if d.get("enabled", True) and d.get("name")]
    except Exception:
        return []


FW_PREFIX = "TB-Allow-"

# 防火墙全量扫描较慢（NetSecurity 逐条关联），打开端口弹窗时做一次并短缓存；
# 自己增删规则后立即失效，避免界面还显示旧状态。
_FW_CACHE = {"ts": 0.0, "data": {}}
_FW_CACHE_TTL = 20


def invalidate_fw_cache():
    _FW_CACHE["ts"] = 0.0


def _netsh(args, timeout=25):
    """执行 netsh；规则名一律用英文，避免控制台编码把中文搞成乱码。"""
    if not ADMIN:
        raise RuntimeError("这个操作要管理员权限：请用「启动控制台.bat」重开控制台（会弹 UAC）")
    r = subprocess.run(["netsh"] + args, capture_output=True, timeout=timeout,
                       stdin=subprocess.DEVNULL, creationflags=NOWIN)
    out = ((r.stdout or b"") + (r.stderr or b"")).decode("gbk", "replace").strip()
    bad = r.returncode != 0 and "确定" not in out and "Ok" not in out
    if bad:
        raise RuntimeError(out or ("netsh 退出码 %d" % r.returncode))
    return out


def own_fw_ports(ports):
    """只判断本工具自己的 TB-Allow-<port> 入站规则是否存在。
    不做全量 PortFilter 枚举：那会对每条防火墙规则发一次 CIM 查询，规则多时卡几十秒。"""
    own = set()
    for p in ports:
        try:
            r = subprocess.run(
                ["netsh", "advfirewall", "firewall", "show", "rule",
                 "name=%s%d" % (FW_PREFIX, p)],
                capture_output=True, timeout=8, stdin=subprocess.DEVNULL,
                creationflags=NOWIN)
            out = ((r.stdout or b"") + (r.stderr or b"")).decode("gbk", "replace")
            if r.returncode == 0 and (FW_PREFIX + str(p)) in out:
                own.add(p)
        except Exception:
            continue
    return own


def pp_ports():
    """已经做过 IPv6→IPv4 转发的端口。"""
    try:
        r = subprocess.run(["netsh", "interface", "portproxy", "show", "v6tov4"],
                           capture_output=True, timeout=10, stdin=subprocess.DEVNULL,
                           creationflags=NOWIN)
        txt = (r.stdout or b"").decode("gbk", "replace")
    except Exception:
        return {}
    out = {}
    # 列顺序：侦听地址 侦听端口 连接地址 连接端口
    # 例如 “::  21118  127.0.0.1  21118”，第 3 列才是转发目标地址。
    for line in txt.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0].startswith("::"):
            try:
                lport = int(parts[1])
                out[lport] = "%s:%s" % (parts[2], parts[3])
            except Exception:
                pass
    return out


def fw_add(port):
    name = "%s%d" % (FW_PREFIX, port)
    # 同名规则先清一次，避免重复点击产生多条同名规则
    try:
        _netsh(["advfirewall", "firewall", "delete", "rule", "name=%s" % name])
    except Exception:
        pass
    _netsh(["advfirewall", "firewall", "add", "rule",
            "name=%s" % name, "dir=in", "action=allow",
            "protocol=TCP", "localport=%d" % port, "profile=any"])
    invalidate_fw_cache()
    return "已放行 TCP %d（入站，所有网络类型）" % port


def fw_del(port):
    _netsh(["advfirewall", "firewall", "delete", "rule",
            "name=%s%d" % (FW_PREFIX, port)])
    invalidate_fw_cache()
    return "已撤销 %d 的防火墙放行" % port


def pp_add(port):
    _netsh(["interface", "portproxy", "add", "v6tov4",
            "listenport=%d" % port, "listenaddress=::",
            "connectport=%d" % port, "connectaddress=127.0.0.1"])
    # 转发靠 IP Helper 服务，没开就开起来
    try:
        st = subprocess.run(["sc", "query", "iphlpsvc"], capture_output=True,
                            timeout=15, creationflags=NOWIN)
        body = ((st.stdout or b"") + (st.stderr or b"")).decode("gbk", "replace")
        if "RUNNING" not in body:
            subprocess.run(["sc", "config", "iphlpsvc", "start=", "auto"],
                           capture_output=True, timeout=15, creationflags=NOWIN)
            subprocess.run(["sc", "start", "iphlpsvc"], capture_output=True,
                           timeout=20, creationflags=NOWIN)
    except Exception:
        pass
    return "已加 IPv6→IPv4 转发：[::]:%d → 127.0.0.1:%d" % (port, port)


def pp_del(port):
    _netsh(["interface", "portproxy", "delete", "v6tov4",
            "listenport=%d" % port, "listenaddress=::"])
    return "已删除 %d 的转发规则" % port


def listen_addrs():
    """{端口: [监听地址]}，用来区分“只监听本机”和“对外开放”。"""
    ps = ("Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | "
          "ForEach-Object { \"$($_.LocalPort)`t$($_.LocalAddress)\" }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, timeout=10, stdin=subprocess.DEVNULL,
                           creationflags=NOWIN)
        txt = (r.stdout or b"").decode("utf-8", "replace")
    except Exception:
        return {}
    out = {}
    for line in txt.splitlines():
        parts = line.split("\t")
        if len(parts) == 2 and parts[0].strip().isdigit():
            out.setdefault(int(parts[0].strip()), []).append(parts[1].strip())
    return out


_LISTEN_CACHE = {"ts": 0.0, "data": {}}
_LISTEN_TTL = 5.0


def listen_detail():
    """{端口: {"addrs": [监听地址], "paths": [进程 exe 路径]}}。
    比 listen_addrs 多拿进程路径，用来识别 Windows 弹窗创建的“按程序放行”规则。
    一次 PowerShell+逐进程查询约 3s，自检和端口弹窗会连续调用，做 5s 短缓存。"""
    now = time.time()
    if _LISTEN_CACHE["data"] and now - _LISTEN_CACHE["ts"] < _LISTEN_TTL:
        return _LISTEN_CACHE["data"]
    script = r'''
$ErrorActionPreference='SilentlyContinue'
$rows = @()
Get-NetTCPConnection -State Listen | ForEach-Object {
  $path = ''
  try { $path = (Get-Process -Id $_.OwningProcess -ErrorAction Stop).Path } catch {}
  $rows += [pscustomobject]@{ port=[int]$_.LocalPort; addr=[string]$_.LocalAddress; path=[string]$path }
}
$rows | ConvertTo-Json -Depth 3 -Compress | Out-File -FilePath '__OUT__' -Encoding utf8
'''
    data = _ps_json(script, timeout=20)
    if isinstance(data, dict) and "_error" in data:
        return {}
    rows = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
    out = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            p = int(r.get("port"))
        except (TypeError, ValueError):
            continue
        slot = out.setdefault(p, {"addrs": [], "paths": []})
        addr = str(r.get("addr") or "").strip()
        if addr and addr not in slot["addrs"]:
            slot["addrs"].append(addr)
        path = str(r.get("path") or "").strip()
        if path and path not in slot["paths"]:
            slot["paths"].append(path)
    _LISTEN_CACHE["ts"] = now
    _LISTEN_CACHE["data"] = out
    return out


def _port_spec_covers(spec, port):
    """防火墙 LocalPort 可能是 8686、8686,8687、8600-8700 这类写法。"""
    for tok in str(spec or "").split(","):
        tok = tok.strip()
        if tok.isdigit():
            if int(tok) == port:
                return True
        elif "-" in tok:
            a, _, b = tok.partition("-")
            if a.strip().isdigit() and b.strip().isdigit():
                if int(a) <= port <= int(b):
                    return True
    return False


_FW_NAME_RE = re.compile(r"^\s*(?:规则名称|Rule Name)\s*:\s*(.*\S)\s*$", re.I)
_FW_FIELDS = [
    ("enabled", re.compile(r"^\s*(?:已启用|Enabled)\s*:\s*(.*\S)\s*$", re.I)),
    ("direction", re.compile(r"^\s*(?:方向|Direction)\s*:\s*(.*\S)\s*$", re.I)),
    ("action", re.compile(r"^\s*(?:操作|Action)\s*:\s*(.*\S)\s*$", re.I)),
    ("protocol", re.compile(r"^\s*(?:协议|Protocol)\s*:\s*(.*\S)\s*$", re.I)),
    ("ports", re.compile(r"^\s*(?:本地端口|LocalPort)\s*:\s*(.*\S)\s*$", re.I)),
    ("program", re.compile(r"^\s*(?:程序路径|程序|Program)\s*:\s*(.*\S)\s*$", re.I)),
]


def _fw_enabled(v):
    return str(v or "").strip().lower() in ("yes", "是", "启用", "已启用")


def _fw_inbound(v):
    # 英文 In；简体中文 netsh 实际输出单字“入”（不是“入站”），繁体可能是“輸入”。
    s = str(v or "").strip().lower()
    return s in ("in", "inbound") or "入" in s


def _fw_allow(v):
    s = str(v or "").strip().lower()
    return s in ("allow", "允许") or "允许" in s


def _fw_clean(v):
    # netsh 用大量空格甚至全角空格 U+3000 做列对齐，值前后都可能残留。
    return str(v or "").replace("　", " ").strip()


def parse_netsh_rules(text):
    """解析 `netsh advfirewall firewall show rule name=all verbose` 文本。
    兼容中英文输出、全角空格对齐。返回 port_rules / app_rules。"""
    result = {"port_rules": [], "app_rules": []}

    def _flush(rec):
        if not rec or not rec.get("name"):
            return
        if not _fw_enabled(rec.get("enabled")):
            return
        if not _fw_inbound(rec.get("direction")):
            return
        if not _fw_allow(rec.get("action")):
            return
        proto = _fw_clean(rec.get("protocol"))
        if proto and proto.lower() != "tcp":
            return
        name = _fw_clean(rec["name"])
        ports = _fw_clean(rec.get("ports"))
        program = _fw_clean(rec.get("program"))
        if ports and ports.lower() not in ("any", "任何"):
            result["port_rules"].append({"name": name, "ports": ports})
        elif program and program.lower() not in ("any", "任何"):
            low = program.lower()
            if "\\windows\\system32\\" in low or "\\windows\\syswow64\\" in low:
                return
            result["app_rules"].append({"name": name, "program": program})

    cur = None
    for line in (text or "").splitlines():
        m = _FW_NAME_RE.match(line)
        if m:
            _flush(cur)
            cur = {"name": _fw_clean(m.group(1))}
            continue
        if cur is None:
            continue
        for key, rx in _FW_FIELDS:
            mm = rx.match(line)
            if mm:
                cur[key] = _fw_clean(mm.group(1))
                break
    _flush(cur)
    return result


def scan_inbound_rules():
    """扫描启用的入站允许 TCP 规则。
    返回 {"port_rules": [{name, ports}], "app_rules": [{name, program}]}；
    app_rules 只收端口=Any 的程序级规则（Windows 安全中心“允许访问”多属此类）。

    用一次 `netsh ... show rule name=all verbose` 全量导出后在内存解析（亚秒级，
    普通权限也能读）。旧实现对每条规则逐个 Get-NetFirewallPortFilter 发 CIM 查询，
    规则多时要几十秒。"""
    now = time.time()
    if _FW_CACHE["data"] and now - _FW_CACHE["ts"] < _FW_CACHE_TTL:
        return _FW_CACHE["data"]

    try:
        r = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             "name=all", "verbose"],
            capture_output=True, timeout=20, stdin=subprocess.DEVNULL,
            creationflags=NOWIN)
        text = (r.stdout or b"").decode("gbk", "replace")
        if r.returncode != 0 and not text:
            result = {"port_rules": [], "app_rules": [],
                      "error": (r.stderr or b"").decode("gbk", "replace")[:200]}
            return result
    except Exception as e:
        return {"port_rules": [], "app_rules": [], "error": str(e)}

    result = parse_netsh_rules(text)
    _FW_CACHE["ts"] = now
    _FW_CACHE["data"] = result
    return result


def forward_needed(addrs, has_forward):
    """v6tov4 转发只对“没有原生 IPv6 监听”的对外端口有意义
    （典型：只绑 IPv4 的 RustDesk，外网走 IPv6 域名时要靠 portproxy 转进 127.0.0.1）。
    已转发、仅本机、没在监听、或已存在 :: / 公网 IPv6 监听的双栈程序都不需要。"""
    if has_forward:
        return False
    addrs = [a for a in (addrs or []) if a]
    if not addrs or all(a in ("127.0.0.1", "::1") for a in addrs):
        return False
    # IPv6 地址一定含冒号；::1 已在上面的仅本机分支排除，剩下的 :: 或全局 v6 即原生支持
    return not any(":" in a for a in addrs)


def netrule_state():
    try:
        pp = pp_ports()
    except Exception:
        pp = {}
    try:
        listen = listen_detail()
    except Exception:
        listen = {}
    ports = {int(t["port"]) for t in TOOLS if t.get("port")}
    ports |= set(pp) | {8686, 21118}
    # netsh 读取规则不需要管理员；只有增删规则/转发才需要（写接口里单独拦）。
    scan = scan_inbound_rules()
    scan_error = scan.get("error")
    port_rules = scan.get("port_rules") or []
    app_rules = scan.get("app_rules") or []
    items = []
    for p in sorted(ports):
        info = listen.get(p) or {}
        addrs = info.get("addrs") or []
        paths = info.get("paths") or []
        local_only = bool(addrs) and all(a in ("127.0.0.1", "::1") for a in addrs)
        own_name = "%s%d" % (FW_PREFIX, p)
        own = False
        other = ""
        for rule in port_rules:
            if not _port_spec_covers(rule.get("ports"), p):
                continue
            name = str(rule.get("name") or "")
            if name == own_name:
                own = True
            elif not other:
                other = name
        # 端口级没规则时，再认“按程序放行”：监听进程 exe 与规则程序路径一致
        if not own and not other and not local_only:
            low_paths = {str(x).lower() for x in paths if x}
            for ar in app_rules:
                prog = str(ar.get("program") or "").strip().lower()
                if prog and prog in low_paths:
                    other = str(ar.get("name") or "程序放行规则")
                    break
        items.append({"port": p,
                      "firewall": bool(own or other),
                      "own": own,
                      "other": other,
                      "proc_paths": paths[:2],
                      "forward": p in pp, "forward_to": pp.get(p, ""),
                      "need_forward": forward_needed(addrs, p in pp),
                      "listening": bool(addrs), "local_only": local_only})
    return {"ok": True, "admin": ADMIN, "scan_error": scan_error, "items": items}


def _probe_ipv6_out(timeout=2.5):
    """真去连一次 IPv6 公网目标，证明不是只有路由表摆着好看。
    三个目标并发探测：串行时 IPv6 不通要吃满 3×timeout，自检会白等七八秒。"""
    from concurrent.futures import ThreadPoolExecutor
    targets = [("2400:3200::1", 53), ("240c::6666", 53), ("2001:4860:4860::8888", 53)]

    def _one(hp):
        host, port = hp
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return host, None
        except Exception as e:
            return host, str(e)[:36]

    with ThreadPoolExecutor(max_workers=len(targets)) as ex:
        results = list(ex.map(_one, targets))
    ok = [h for h, err in results if err is None]
    if ok:
        return True, "已连通 %s:53，IPv6 确实能出网" % ok[0]
    tried = ["%s（%s）" % (h, err) for h, err in results]
    return False, "连不通任何一个 IPv6 目标：%s" % "、".join(tried)


def _safe_netrule_state():
    try:
        return netrule_state()
    except Exception as e:
        return {"admin": ADMIN, "items": [], "error": str(e)}


def diagnose():
    # 几段采集互不依赖，并发执行：总耗时≈最慢的一段，而不是逐段相加
    # （旧版串行：网络总览 PS 4s + 监听/防火墙 3~4s + IPv6 探测 2.5s，约 10s）。
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as ex:
        f_d = ex.submit(_ps_json, _DIAG_PS)
        f_nr = ex.submit(_safe_netrule_state)
        f_doms = ex.submit(_diag_domains)
        f_probe = ex.submit(_probe_ipv6_out)
        d = f_d.result() or {}
        nr = f_nr.result()
        try:
            _doms = f_doms.result()
        except Exception:
            _doms = []
        _probe = f_probe.result()

    items = []

    def add(i, name, level, detail, fix=""):
        items.append({"id": i, "name": name, "level": level, "detail": detail, "fix": fix})

    if d.get("_error"):
        add("ps", "自检脚本", "fail", "执行 PowerShell 自检失败：%s" % d["_error"], "")
        return {"ok": False, "items": items, "summary": _diag_sum(items)}

    pref = [x for x in (d.get("v6_pref") or []) if x]
    dep = [x for x in (d.get("v6_dep") or []) if x]
    tmp = [x for x in (d.get("v6_tmp") or []) if x]

    if pref:
        add("ipv6", "本机 IPv6", "ok", "可用地址 %d 个：%s" % (len(pref), "、".join(pref[:3])))
    else:
        add("ipv6", "本机 IPv6", "fail", "没有可用的全局 IPv6 地址，整套外网访问都建立在 IPv6 上",
            "登录光猫/路由器开启 IPv6（IPV6 开关 + 前缀下发 PD）；仍不行就联系运营商开通 IPv6")

    if d.get("v6_route"):
        add("route6", "IPv6 默认路由", "ok", "系统里有 IPv6 默认路由")
    else:
        add("route6", "IPv6 默认路由", "fail", "没有 IPv6 默认路由，IPv6 出不去",
            "路由器里勾选“获取 IPv6 地址 / 前缀”，必要时把 IPv6 模式设为 Native/DHCPv6")

    # 有路由 ≠ 真能出网。光猫只下发地址不开通上网时，路由表照样有，但一个包都出不去。
    # 探测已在开头与其他采集并发完成。
    if pref:
        v6ok, v6msg = _probe
        if v6ok:
            add("v6out", "IPv6 出网实测", "ok", v6msg)
        else:
            add("v6out", "IPv6 出网实测", "fail", v6msg,
                "有地址但出不了网：光猫/路由器只开了“获取地址”没开 IPv6 上网，或运营商侧没开通；重启光猫再试")
    else:
        add("v6out", "IPv6 出网实测", "warn", "本机没有全局 IPv6，跳过实测",
            "先解决上一项「本机 IPv6」")

    # 入方向没法自证：自己连自己成功，不代表公网上的别人连得进来。
    if _doms:
        add("reach", "外网能否连进来", "warn",
            "这一项本机证明不了（自己连自己成功≠公网可达）",
            "用手机切到流量（关掉 WiFi），浏览器打开 http://%s:8686 —— 能出文件列表就是通的" % _doms[0])
    else:
        add("reach", "外网能否连进来", "warn", "还没配置域名，无法给出验证地址",
            "先在 DDNS 助手里添加域名")

    if dep:
        add("prefix", "旧前缀残留", "warn",
            "有 %d 个已作废(Deprecated)地址，说明前缀最近变过" % len(dep),
            "正常现象；DDNS 会自动换新地址。若外网仍打不开，点一次“立即更新”")
    else:
        add("prefix", "旧前缀残留", "ok", "没有作废地址，前缀稳定")

    if tmp:
        add("temp", "隐私临时地址", "warn", "有 %d 个临时地址（会定期变化）" % len(tmp),
            "DDNS 已自动避开临时地址；要更稳可在网卡属性里关闭“临时 IPv6 地址”")
    else:
        add("temp", "隐私临时地址", "ok", "没有临时地址")

    # 防火墙 / 转发统一走开头并发取到的 netrule_state：端口规则、按程序放行、
    # portproxy 一起认，不再写死某个规则名。
    # 仅本机监听或根本没在监听的端口不要求入站放行，避免误报。
    need_fwd = [it for it in nr.get("items", []) if it.get("need_forward")]
    fwd_on = [it for it in nr.get("items", []) if it.get("forward")]
    if need_fwd:
        names = "、".join(str(it["port"]) for it in need_fwd)
        add("v6fwd", "IPv6 端口转发", "warn",
            "端口 %s 只监听 IPv4，外网走 IPv6 域名可能连不进来" % names,
            "点主页「端口放行 / 转发」→「一键放行 + 按需转发」自动补 v6→v4 转发")
    elif fwd_on:
        add("v6fwd", "IPv6 端口转发", "ok",
            "已有 IPv6→IPv4 转发：%s" % "、".join(str(it["port"]) for it in fwd_on))

    iph = d.get("iphlpsvc") or ""
    if iph.startswith("Running"):
        add("iphlpsvc", "IP Helper 服务", "ok", "状态 %s（端口转发依赖它）" % iph)
    else:
        add("iphlpsvc", "IP Helper 服务", "fail", "状态异常：%s" % (iph or "不存在"),
            "端口转发靠它：管理员执行 sc config iphlpsvc start= auto 再 sc start iphlpsvc")

    if nr.get("scan_error"):
        add("firewall", "防火墙规则", "warn",
            "读取防火墙规则失败：%s" % str(nr["scan_error"])[:120],
            "用「启动控制台.bat」管理员重开后再自检")
    else:
        exposed = [it for it in nr.get("items", [])
                   if (it.get("listening") or it.get("forward")) and not it.get("local_only")]
        blocked = [it for it in exposed if not it.get("firewall")]
        if blocked:
            names = "、".join(str(it["port"]) for it in blocked)
            fix = ("点主页「端口放行 / 转发」→「一键放行 + 按需转发」自动建规则；"
                   "纯 IPv4 服务（如 RustDesk）会同时补上 IPv6 转发")
            if not nr.get("admin"):
                fix = "当前不是管理员：先用「启动控制台.bat」重开（会弹 UAC），再" + fix
            add("firewall", "防火墙规则", "fail",
                "以下对外端口没有启用的入站规则：%s" % names, fix)
        elif exposed:
            def _fw_name(it):
                if it.get("own"):
                    return "%s（TB 规则）" % it["port"]
                return "%s（%s）" % (it["port"], it.get("other") or "程序放行规则")
            add("firewall", "防火墙规则", "ok",
                "对外端口均已放行：%s" % "、".join(_fw_name(it) for it in exposed))
        else:
            add("firewall", "防火墙规则", "ok", "当前没有需要对外放行的监听端口")

    listen = d.get("listen") or {}
    for t in TOOLS:
        port = t.get("port") or 0
        if not port:
            continue
        up = bool(listen.get(str(port)))
        add("listen_%s" % port, "%s 端口 %s" % (t.get("name") or t["id"], port),
            "ok" if up else "warn",
            "正在监听" if up else "没有在监听",
            "" if up else "点这张卡的「启动」；若启动后仍不监听，看程序日志")

    rd = d.get("rustdesk") or ""
    if not rd:
        add("rustdesk", "RustDesk 服务", "warn", "系统里没有 RustDesk 服务",
            "打开 RustDesk 点「启动服务」，或覆盖安装一次（服务才是无人值守的关键）")
    elif rd.startswith("Running") and "Auto" in rd:
        add("rustdesk", "RustDesk 服务", "ok", "已运行且开机自动（%s）" % rd)
    else:
        add("rustdesk", "RustDesk 服务", "warn", "状态 %s" % rd,
            "设为自动并启动；否则重启电脑后没人登录就连不上")

    for name in _diag_domains():
        try:
            ips = {ai[4][0].split("%")[0] for ai in socket.getaddrinfo(name, None, socket.AF_INET6)}
        except Exception:
            ips = set()
        if not ips:
            add("dns_%s" % name, "域名 %s" % name, "fail", "解析不到 AAAA 记录",
                "在 DNSPod 添加该域名的 AAAA 记录，或检查 DDNS 助手是否在跑")
        elif ips & set(pref):
            add("dns_%s" % name, "域名 %s" % name, "ok", "指向当前地址 %s" % "、".join(sorted(ips)))
        elif ips & set(dep):
            add("dns_%s" % name, "域名 %s" % name, "fail",
                "还指向已作废的旧地址 %s" % "、".join(sorted(ips)),
                "在 DDNS 面板点“立即更新”；更新失败多半是服务商 Token 失效，去后台重新生成")
        else:
            add("dns_%s" % name, "域名 %s" % name, "warn",
                "指向 %s，和本机地址不一致" % "、".join(sorted(ips)),
                "可能刚切换、DNS 有缓存；等 10 分钟再看，仍不一致就点“立即更新”")

    slp = d.get("ac_sleep")
    if slp in ("0x00000000", "0"):
        add("sleep", "插电时睡眠", "ok", "插电永不休眠，远程能随时连上")
    elif slp:
        try:
            sec = int(slp, 16)
        except Exception:
            sec = 0
        add("sleep", "插电时睡眠", "fail",
            "插电 %d 分钟后会睡眠，睡眠后远程必然连不上" % (sec // 60),
            "电源选项里把“睡眠”设为“从不”，并关掉“允许计算机关闭此设备以节约电源”")
    else:
        add("sleep", "插电时睡眠", "warn", "读不到电源设置", "手动检查：电源和睡眠 → 从不")

    if d.get("proxy_enable"):
        add("proxy", "系统代理", "warn",
            "开着代理 %s，DDNS 更新可能被代理拦截" % (d.get("proxy_server") or ""),
            "DDNS 出问题时可临时关代理；或把 dnsapi.cn 加入直连规则")
    else:
        add("proxy", "系统代理", "ok", "没有开启系统代理")

    vnic = [x for x in (d.get("vnic") or []) if x]
    if vnic:
        add("vnic", "虚拟网卡", "warn", "存在 %s" % "、".join(vnic),
            "虚拟网卡可能让程序挑错地址；DDNS 已按系统实际出口挑选，一般不用管")
    else:
        add("vnic", "虚拟网卡", "ok", "没有活动的虚拟网卡")

    av_raw = d.get("av") or []
    if isinstance(av_raw, dict):
        av_raw = [av_raw]
    av_active, av_stale = [], []
    for a in av_raw:
        if isinstance(a, str):
            if a.strip():
                av_active.append(a.strip())
            continue
        if not isinstance(a, dict):
            continue
        nm = str(a.get("name") or "").strip()
        if not nm:
            continue
        path = str(a.get("path") or "")
        is_file = bool(re.match(r"^[A-Za-z]:[\\/]", path)) or ".exe" in path.lower()
        # 只有明确是本地 exe 路径且文件不存在时，才判为卸载残留；
        # windowsdefender:// 这类 URI 或取不到路径的一律按“仍登记”处理，避免漏报。
        if is_file and a.get("exists") is False:
            av_stale.append(nm)
        else:
            av_active.append(nm)

    third_party = [n for n in av_active if "defender" not in n.lower()]
    if third_party:
        add("av", "安全软件", "warn", "检测到 %s" % "、".join(third_party),
            "安全软件可能拦防火墙修改或误报程序；装不上时先临时退出它再试")
    elif av_active:
        add("av", "安全软件", "ok", "仅 Windows Defender，没有第三方安全软件")
    else:
        add("av", "安全软件", "ok", "没有第三方安全软件")

    if av_stale:
        add("av_stale", "已卸载杀软的残留登记", "warn",
            "Windows 安全中心仍登记着 %s，但其主程序文件已不存在" % "、".join(av_stale),
            "这是卸载残留、并非仍在运行；重启后通常自动刷新，受保护的注册项可忽略，不影响使用")

    return {"ok": True, "items": items, "summary": _diag_sum(items)}


def _diag_sum(items):
    s = {"ok": 0, "warn": 0, "fail": 0}
    for it in items:
        s[it["level"]] = s.get(it["level"], 0) + 1
    return s


class Handler(BaseHTTPRequestHandler):
    server_version = "Toolbox/" + VERSION

    def log_message(self, fmt, *args):
        pass

    # ---------- 小工具
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    # ---------- 路由
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        p = u.path
        q = urllib.parse.parse_qs(u.query)
        if p in ("/", "/index.html"):
            return self._send(200, open(os.path.join(WEB_DIR, "index.html"), "rb").read(),
                              "text/html; charset=utf-8")
        if p == "/api/tools":
            fs_port = fshare_port()
            return self._json({"ok": True, "version": VERSION, "port": PORT,
                               "self_port": PORT, "admin": ADMIN,
                               "lan_ip": lan_ipv4(),
                               "fshare_port": fs_port,
                               "fshare_running": port_open(fs_port),
                               "license": license_snapshot(),
                               "tools": [self._tool_state(t) for t in TOOLS]})
        if p == "/api/apks":
            tid = (q.get("id") or [""])[0].strip()
            tool = next((x for x in TOOLS if str(x.get("id")) == tid), None)
            if not tool:
                return self._json({"ok": False, "error": "工具不存在"}, 404)
            port = fshare_port()
            return self._json({
                "ok": True,
                "port": port,
                "lan_ip": lan_ipv4(),
                "fshare_running": port_open(port),
                "apks": discover_tool_apks(tool),
            })
        if p == "/api/apk-qr":
            rel = (q.get("rel") or [""])[0]
            path = _safe_base_apk(rel)
            if not path:
                return self._json({"ok": False, "error": "APK 路径无效或文件不存在"}, 404)
            port = fshare_port()
            rel_base = os.path.relpath(path, BASE).replace(os.sep, "/")
            download_url = "http://%s:%d/apk?%s" % (
                lan_ipv4(), port,
                urllib.parse.urlencode({"src": "toolbox", "p": rel_base})
            )
            return self._json({
                "ok": True,
                "name": os.path.basename(path),
                "url": download_url,
                "qr": apk_qr_data_uri(download_url),
                "fshare_running": port_open(port),
            })
        if p == "/api/license/status":
            force = (q.get("refresh") or [""])[0] in ("1", "true", "yes")
            return self._json({"ok": True, "license": license_snapshot(wait=5.0 if force else 0.0,
                                                                       force_refresh=force)})
        if p == "/api/settings":
            return self._json({
                "ok": True,
                "pythonw": RAW_CFG.get("pythonw") or "",
                "console_port": PORT,
                "current": sys.executable,
                "configured_exists": bool(PYW) and os.path.exists(PYW),
                "interpreters": detect_interpreters(),
            })
        if p == "/api/wizard":
            fs = _load_json(FSHARE_CFG, {})
            dd = _load_json(DDNS_CFG, {})
            prov = dd.get("providers") or {}
            dp = prov.get("dnspod") or {}
            al = prov.get("aliyun") or {}
            cf = prov.get("cloudflare") or {}
            return self._json({
                "ok": True,
                "pythonw": RAW_CFG.get("pythonw") or "",
                "current": sys.executable,
                "configured_exists": bool(PYW) and os.path.exists(PYW),
                "interpreters": detect_interpreters(),
                "fshare": {
                    "host": fs.get("host") or "0.0.0.0",
                    "has_password": bool(fs.get("password")),
                    "password_masked": _mask(fs.get("password") or ""),
                    "port": fs.get("port") or 8686,
                    "shares": [{"name": s.get("name") or "", "path": s.get("path") or ""}
                               for s in fs.get("shares") or []],
                },
                "ddns": {
                    "bind": dd.get("bind") or "127.0.0.1",
                    "port": dd.get("port") or 8690,
                    "providers": {
                        "dnspod": {"id": dp.get("id") or "", "token_masked": _mask(dp.get("token") or "")},
                        "aliyun": {"ak_masked": _mask(al.get("ak") or ""), "sk_masked": _mask(al.get("sk") or "")},
                        "cloudflare": {"token_masked": _mask(cf.get("token") or "")},
                    },
                    "domains": [{"name": d.get("name") or "", "provider": d.get("provider") or "dnspod",
                                 "enabled": bool(d.get("enabled", True))}
                                for d in dd.get("domains") or []],
                    "panel": {"enabled": bool((dd.get("panel") or {}).get("enabled")),
                              "password_masked": _mask((dd.get("panel") or {}).get("password") or "")},
                },
            })
        if p == "/api/version":
            return self._json({"ok": True, "version": VERSION, "admin": ADMIN})
        if p == "/api/diagnose":
            return self._json(diagnose())
        if p == "/api/netrule":
            return self._json(netrule_state())
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def _tool_state(self, t):
        kind = tool_kind(t)
        port = t.get("port") or 0
        apk_count = len(discover_tool_apks(t))
        if kind == "service":
            name = t.get("service") or ""
            sst = service_state(name)
            stype = service_start_type(name)
            return {
                "id": t["id"], "name": t.get("name") or t["id"],
                "desc": t.get("desc") or "", "port": port,
                "kind": "service", "service": name, "state": sst,
                "service_start": stype,
                "running": sst == "running", "pid": port_pid(port) if (port and port_open(port)) else None,
                "autostart": stype == "auto", "autostart_name": name,
                "auto_mode": "service", "boot_task": "",
                "home": t.get("home") or "", "settings": t.get("settings") or "",
                "app": t.get("app") or "",
                "folder": t.get("folder") or "",
                "folder_exists": bool(t.get("folder")) and os.path.exists(t["folder"]),
                "apk_count": apk_count,
                "managed": True, "start_cmd": "", "cwd": "",
            }
        running = port_open(port) if port else False
        mode = autostart_mode(t)
        return {
            "id": t["id"], "name": t.get("name") or t["id"],
            "desc": t.get("desc") or "", "port": port,
            "kind": kind, "service": "", "state": "running" if running else "stopped",
            "service_start": "",
            "running": running, "pid": port_pid(port) if running else None,
            "autostart": mode != "off",
            "autostart_name": t.get("autostart") or "",
            "auto_mode": mode,
            "boot_task": boot_task_name(t) if mode == "boot" else "",
            "home": t.get("home") or "", "settings": t.get("settings") or "",
            "app": t.get("app") or "",
            "folder": t.get("folder") or "",
            "folder_exists": bool(t.get("folder")) and os.path.exists(t["folder"]),
            "apk_count": apk_count,
            "managed": kind == "managed",
            "start_cmd": join_cmdline(t.get("start")),
            "cwd": t.get("cwd") or "",
        }

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        data = self._body()
        try:
            # 到期/未激活时只保留激活、刷新授权，以及打开面板/目录这类只读跳转。
            license_allowed = u.path in ("/api/license/activate", "/api/license/refresh")
            if (not license_allowed and u.path == "/api/action"
                    and str(data.get("action") or "") in ("open", "open_folder")):
                license_allowed = True
            if not license_allowed and license_is_locked():
                snap = license_snapshot()
                return self._json({
                    "ok": False,
                    "code": "license_required",
                    "error": "试用已结束，请激活后再启动、停止或修改配置；查看状态和打开面板不受影响。",
                    "license": snap,
                }, 403)

            if u.path == "/api/license/activate":
                code = str(data.get("code") or "").strip()
                if not code:
                    return self._json({"ok": False, "error": "请先粘贴激活码或卡密"})
                info = license_activate(code)
                snap = license_snapshot()
                return self._json({
                    "ok": bool(info.is_activated),
                    "license": snap,
                    "message": info.message,
                    "error": "" if info.is_activated else info.message,
                })

            if u.path == "/api/license/refresh":
                snap = license_snapshot(wait=5.0, force_refresh=True)
                return self._json({"ok": True, "license": snap})

            if u.path == "/api/relaunch-elevated":
                if ADMIN:
                    return self._json({"ok": True, "msg": "当前已经是管理员权限"})
                bat = os.path.join(ROOT, "启动控制台.bat")
                if not os.path.exists(bat):
                    return self._json({"ok": False, "error": "没找到 启动控制台.bat"}, 500)
                try:
                    import ctypes
                    ctypes.windll.shell32.ShellExecuteW(None, "runas", bat, "", ROOT, 1)
                except Exception as e:
                    return self._json({"ok": False, "error": "请求管理员重启失败：%s" % e}, 500)
                return self._json({"ok": True, "msg": "请在 UAC 窗口点“是”，控制台会自动重启"})

            if u.path == "/api/netrule":
                act = (data.get("action") or "").strip()
                if act in ("allow_all", "fix_all"):
                    if not ADMIN:
                        return self._json({"ok": False,
                                           "error": "需要管理员权限：点上方“以管理员重启”，或用 启动控制台.bat 重开"}, 403)
                    # 复用统一状态：仅本机端口不加公网入站规则；已有 TB 或其他
                    # 防火墙规则（含按程序放行）的端口不重复创建。
                    # fix_all 额外给“只监听 IPv4、外网要走 IPv6”的端口补 v6tov4 转发。
                    do_forward = act == "fix_all"
                    state = netrule_state()
                    allowed, fwd_added, skipped, failed = [], [], [], []
                    for it in state.get("items") or []:
                        p = it.get("port")
                        if not p:
                            continue
                        if it.get("local_only"):
                            skipped.append(str(p))
                            continue
                        fw_ok = bool(it.get("firewall"))
                        if not fw_ok:
                            try:
                                fw_add(p)
                                allowed.append(p)
                                fw_ok = True
                            except Exception as e:
                                failed.append("放行 %s：%s" % (p, str(e)[:60]))
                        if do_forward and it.get("need_forward") and not it.get("forward"):
                            try:
                                pp_add(p)
                                fwd_added.append(p)
                            except Exception as e:
                                failed.append("转发 %s：%s" % (p, str(e)[:60]))
                    parts = []
                    if allowed:
                        parts.append("新放行 " + "、".join(str(x) for x in allowed))
                    if fwd_added:
                        parts.append("新增 IPv6→IPv4 转发 " + "、".join(str(x) for x in fwd_added))
                    if skipped:
                        parts.append("仅本机端口跳过 " + "、".join(skipped))
                    if failed:
                        parts.append("失败：" + "；".join(failed))
                    if not parts:
                        msg = "无需改动：对外端口均已放行"
                        if do_forward:
                            msg += "，需要 IPv6 转发的也已配置"
                    else:
                        msg = "；".join(parts)
                    return self._json({**netrule_state(), "ok": not failed, "msg": msg})
                try:
                    port = int(data.get("port") or 0)
                except Exception:
                    port = 0
                if not (0 < port < 65536):
                    return self._json({"ok": False, "error": "端口填错了，应该是 1～65535"}, 400)
                if not ADMIN and act in ("allow", "unallow", "forward", "unforward"):
                    return self._json({"ok": False,
                                       "error": "需要管理员权限：用「启动控制台.bat」重开控制台（会弹 UAC）"}, 403)
                if act == "allow":
                    msg = fw_add(port)
                elif act == "unallow":
                    msg = fw_del(port)
                elif act == "forward":
                    msg = pp_add(port)
                elif act == "unforward":
                    msg = pp_del(port)
                else:
                    return self._json({"ok": False, "error": "未知动作"}, 400)
                return self._json({**netrule_state(), "msg": msg})
            if u.path == "/api/action":
                t = find(data.get("id") or "")
                act = data.get("action")
                kind = tool_kind(t)
                if kind == "service":
                    if act == "start":
                        return self._json({"ok": True, **service_start(t)})
                    if act == "stop":
                        return self._json({"ok": True, **service_stop(t)})
                    if act == "restart":
                        return self._json({"ok": True, **service_restart(t)})
                if act == "start":
                    return self._json({"ok": True, **start_tool(t)})
                if act == "stop":
                    return self._json({"ok": True, **stop_tool(t)})
                if act == "restart":
                    if not t.get("start"):
                        return self._json({"ok": False, "error": "这是仅监控卡片，没配启动命令，不能重启；可先停止进程，再手动启动或补全启动命令"}, 400)
                    stop_tool(t)
                    return self._json({"ok": True, **start_tool(t)})
                if act == "open_folder":
                    folder = t.get("folder") or ""
                    if not folder or not os.path.exists(folder):
                        return self._json({"ok": False,
                                           "error": "目录不存在：%s" % folder}, 400)
                    try:
                        if os.path.isdir(folder):
                            if hasattr(os, "startfile"):
                                os.startfile(folder)
                            else:
                                subprocess.Popen(["explorer", folder], creationflags=DETACH)
                        else:
                            # 配成单个文件时打开资源管理器并选中它
                            subprocess.Popen(
                                'explorer /select,"%s"' % os.path.normpath(folder),
                                creationflags=DETACH, close_fds=True)
                        return self._json({"ok": True, "msg": "已打开目录"})
                    except Exception as e:
                        return self._json({"ok": False, "error": "打开目录失败：%s" % e}, 500)

                if act == "open":
                    app = t.get("app") or ""
                    if app and os.path.exists(app):
                        subprocess.Popen([app], cwd=os.path.dirname(app) or None,
                                         creationflags=DETACH, close_fds=True,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        return self._json({"ok": True, "msg": "已启动程序"})
                    url = data.get("url") or t.get("home")
                    if url:
                        webbrowser.open(url)
                        return self._json({"ok": True, "msg": "已用默认浏览器打开"})
                    return self._json({"ok": False, "error": "这张卡片没配面板地址或程序"}, 400)
                return self._json({"ok": False, "error": "未知动作"}, 400)

            if u.path == "/api/autostart":
                t = find(data.get("id") or "")
                if tool_kind(t) == "service":
                    stype = service_autostart(t, bool(data.get("enable")))
                    return self._json({"ok": True, "enabled": stype == "auto",
                                        "service_start": stype, "auto_mode": "service"})

                mode = str(data.get("mode") or "").strip().lower()
                if not mode:
                    mode = "login" if data.get("enable") else "off"
                if mode not in ("off", "login", "boot"):
                    raise ValueError("自启模式只能是 off/login/boot")
                if mode == "boot":
                    if not ADMIN:
                        return self._json({"ok": False,
                                           "error": "注册系统开机任务需要管理员权限，请用「启动控制台.bat」重开控制台"}, 403)
                    boot_task_install(t)
                    if t.get("autostart"):
                        try:
                            autostart_set(t, False)
                        except Exception:
                            pass
                elif mode == "login":
                    boot_task_delete(t)
                    autostart_set(t, True)
                else:
                    boot_task_delete(t)
                    if t.get("autostart"):
                        autostart_set(t, False)
                return self._json({"ok": True, **self._tool_state(t)})

            if u.path == "/api/wizard/apply":
                pyw = str(data.get("pythonw") or "").strip()
                if pyw and not os.path.exists(pyw):
                    raise ValueError("Python 路径不存在，请在下拉里选一个，或留空跟随当前程序")

                # ---------- FShare 配置
                fs = _load_json(FSHARE_CFG, {})
                fs_in = data.get("fshare") or {}
                host = str(fs_in.get("host") or fs.get("host") or "0.0.0.0").strip()
                if host not in ("127.0.0.1", "0.0.0.0"):
                    host = "0.0.0.0"
                shares = []
                for it in fs_in.get("shares") or []:
                    name = str(it.get("name") or "").strip()
                    path = str(it.get("path") or "").strip()
                    if not path:
                        continue
                    if not os.path.isdir(path):
                        raise ValueError("共享目录不存在：" + path)
                    if not name:
                        name = os.path.basename(path.rstrip("\\/")) or path
                    shares.append({"name": name, "path": path})
                if not shares:
                    raise ValueError("FShare 至少保留一个共享目录")
                fs["host"] = host
                fs_pwd = str(fs_in.get("password") or "").strip()
                if fs_pwd:
                    fs["password"] = fs_pwd
                fs["shares"] = shares
                _save_json(FSHARE_CFG, fs)

                # ---------- DDNS 配置
                dd = _load_json(DDNS_CFG, {})
                dd_in = data.get("ddns") or {}
                bind = str(dd_in.get("bind") or dd.get("bind") or "127.0.0.1").strip()
                if bind not in ("127.0.0.1", "0.0.0.0"):
                    bind = "127.0.0.1"
                prov = dd.setdefault("providers", {})
                prov_in = dd_in.get("providers") or {}

                def _set_prov(pname, keys):
                    dst = prov.setdefault(pname, {})
                    src = prov_in.get(pname) or {}
                    for k in keys:
                        v = str(src.get(k) or "").strip()
                        if v:
                            dst[k] = v

                _set_prov("dnspod", ["id", "token"])
                _set_prov("aliyun", ["ak", "sk"])
                _set_prov("cloudflare", ["token"])
                dd["bind"] = bind
                # 向导表单可能是旧快照：按域名合并，不删除 DDNS 面板里新增的
                # 域名；要删域名去 DDNS 助手面板，避免保存向导时把域名覆盖丢失。
                dd["domains"] = merge_ddns_domains(
                    dd.get("domains"),
                    dd_in.get("domains"),
                    int(dd.get("ttl") or 600))
                old_panel = dd.get("panel") or {}
                panel_in = dd_in.get("panel") or {}
                panel_pwd = str(panel_in.get("password") or "").strip()
                dd["panel"] = {
                    "enabled": bool(panel_in.get("enabled", old_panel.get("enabled", False))),
                    "password": panel_pwd if panel_pwd else str(old_panel.get("password") or ""),
                }
                _save_json(DDNS_CFG, dd)

                # ---------- 控制台 Python 解释器
                if pyw:
                    RAW_CFG["pythonw"] = pyw
                save_raw(RAW_CFG)
                reload_tools()

                started = []
                if bool(data.get("start", True)):
                    for tid in ("fshare", "ddns"):
                        try:
                            r = start_tool(find(tid))
                            started.append({"id": tid, **r})
                        except Exception as e:
                            started.append({"id": tid, "ok": False, "msg": str(e)})
                return self._json({"ok": True, "started": started})

            if u.path == "/api/settings":
                pyw = str(data.get("pythonw") or "").strip()
                if pyw and not os.path.exists(pyw):
                    raise ValueError("这个 Python 路径不存在，请在下拉里选一个，或留空跟随当前程序")
                try:
                    cport = int(data.get("console_port") or 8700)
                except (TypeError, ValueError):
                    raise ValueError("控制台端口要填数字")
                if not (1 <= cport <= 65535):
                    raise ValueError("控制台端口要在 1～65535 之间")
                old_port = PORT
                RAW_CFG["pythonw"] = pyw
                RAW_CFG["console_port"] = cport
                save_raw(RAW_CFG)
                reload_tools()
                return self._json({"ok": True, "restart_needed": cport != old_port})

            if u.path == "/api/all":
                act = data.get("action")
                out = []
                for t in TOOLS:
                    kind = tool_kind(t)
                    if kind == "monitor":
                        continue
                    try:
                        if kind == "service":
                            r = service_start(t) if act == "start" else service_stop(t)
                        else:
                            r = start_tool(t) if act == "start" else stop_tool(t)
                    except Exception as e:
                        r = {"ok": False, "msg": str(e)}
                    out.append({"id": t["id"], **r})
                return self._json({"ok": True, "items": out})

            if u.path == "/api/tool/save":
                old_id = str(data.get("old_id") or data.get("id") or "").strip()
                raw_tools = RAW_CFG.setdefault("tools", [])
                old = next((x for x in raw_tools if x.get("id") == old_id), None)
                nt = normalize_tool(data, old)
                clash = next((x for x in raw_tools if x.get("id") == nt["id"] and x is not old), None)
                if clash:
                    raise ValueError("标识 id 已存在：" + nt["id"])
                old_exp = expand_tools({"tools": [old]}, PYW)[0] if old is not None else None
                old_boot = False
                if old_exp is not None:
                    try:
                        old_boot = boot_task_exists(old_exp, force=True)
                    except Exception:
                        old_boot = False
                # 自启项改名/改成“仅监控”时，清掉旧的注册表启动项，避免留孤儿
                if old is not None:
                    old_name = old.get("autostart") or ""
                    new_name = nt.get("autostart") or ""
                    if old_name and old_name != new_name:
                        try:
                            if autostart_on(old_name):
                                autostart_set(old_exp, False)
                        except Exception:
                            pass
                # ID 变更或改成非可启停卡片时，清理旧 SYSTEM 任务；同 ID 稍后按新命令重建。
                if old_exp is not None and old_boot:
                    if old.get("id") != nt["id"] or nt.get("kind") != "managed" or not nt.get("start"):
                        try:
                            boot_task_delete(old_exp)
                        except Exception:
                            pass
                if old is not None:
                    idx = raw_tools.index(old)
                    raw_tools[idx] = nt
                else:
                    raw_tools.append(nt)
                save_raw(RAW_CFG)
                reload_tools()
                saved = find(nt["id"])
                if saved.get("kind") == "managed" and saved.get("start"):
                    if old_boot or boot_task_exists(saved, force=True):
                        boot_task_install(saved)
                else:
                    try:
                        boot_task_delete(saved)
                    except Exception:
                        pass
                return self._json({"ok": True, "tool": self._tool_state(saved)})

            if u.path == "/api/tool/delete":
                tid = str(data.get("id") or "").strip()
                old = next((x for x in RAW_CFG.get("tools", []) if x.get("id") == tid), None)
                if not old:
                    raise KeyError(tid)
                # 顺手清掉它的开机启动项，避免删了卡片还留注册表
                try:
                    exp = expand_tools({"tools": [old]}, PYW)[0]
                    if autostart_on(exp.get("autostart")):
                        autostart_set(exp, False)
                    boot_task_delete(exp)
                except Exception:
                    pass
                RAW_CFG["tools"] = [x for x in RAW_CFG.get("tools", []) if x.get("id") != tid]
                save_raw(RAW_CFG)
                reload_tools()
                return self._json({"ok": True})

            return self._json({"ok": False, "error": "not found"}, 404)
        except KeyError:
            return self._json({"ok": False, "error": "没有这个工具 id"}, 400)
        except ValueError as e:
            return self._json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            return self._json({"ok": False, "error": str(e)}, 500)


def main():
    global PORT
    if len(sys.argv) > 1:
        try:
            PORT = int(sys.argv[1])
        except ValueError:
            pass
    srv = None
    for p in range(PORT, PORT + 10):
        if port_open(p):
            if p == PORT:
                print(f"端口 {PORT} 已经在监听，可能控制台已经开着了。")
                webbrowser.open(f"http://127.0.0.1:{PORT}")
                return
            print(f"端口 {p} 已被占用，试下一个…")
            continue
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            PORT = p
            break
        except OSError as e:
            print(f"端口 {p} 绑定失败（{e}），试下一个…")
    if srv is None:
        print("启动失败：8700 起连续 10 个端口都被占用，请先关掉占用的程序")
        return
    srv.allow_reuse_address = False
    start_license_validation()
    print(f"工具箱控制台 v{VERSION}  http://127.0.0.1:{PORT}")
    print(f"  权限：{'管理员（可启停 Windows 服务）' if ADMIN else '普通权限（Windows 服务只能看状态，启停请用 启动控制台.bat）'}")
    for t in TOOLS:
        if tool_kind(t) == "service":
            st = service_state(t.get("service") or "")
            print(f"  - {t.get('name')}（服务 {t.get('service')}）{st}")
            continue
        st = "运行中" if port_open(t.get("port") or 0) else "未运行"
        print(f"  - {t.get('name')}（端口 {t.get('port')}）{st}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
