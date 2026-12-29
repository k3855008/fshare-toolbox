# -*- coding: utf-8 -*-
"""
DDNS 助手（自用版）
=====================
用途：家里是动态 IPv6，把域名 AAAA 记录自动跟到最新地址。
特点：单文件、只用 Python 标准库（二维码可选 qrcode+Pillow）、自带网页面板、带一键诊断。

启动：  python ddns.py            （或双击 启动DDNS.bat）
面板：  http://127.0.0.1:8690
"""

import base64
import ctypes
import hashlib
import hmac
import ipaddress
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 可选库探测：缺了不影响上报，只是二维码/图像处理功能降级
try:
    import PIL  # noqa: F401
    HAS_PIL = True
except Exception:
    HAS_PIL = False
try:
    import qrcode  # noqa: F401
    HAS_QR = True
except Exception:
    HAS_QR = False


def probe_optional():
    global HAS_PIL, HAS_QR
    try:
        import PIL  # noqa: F401
        HAS_PIL = True
    except Exception:
        HAS_PIL = False
    try:
        import qrcode  # noqa: F401
        HAS_QR = True
    except Exception:
        HAS_QR = False


def wheel_dirs():
    """本地离线 whl 候选目录：与三个工具目录同级的「可选依赖」优先。"""
    base = os.path.dirname(ROOT)
    parent = os.path.dirname(base)
    cands = [
        os.path.join(parent, "可选依赖"),
        os.path.join(parent, "软件安装包", "可选依赖"),
        os.path.join(base, "可选依赖"),
        ROOT,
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
        proc = _hidden(cmd, timeout=240)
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

if "__compiled__" in globals() or getattr(sys, "frozen", False):
    ROOT = os.path.dirname(os.path.abspath(sys.executable))
else:
    ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "config.json")
STATE_PATH = os.path.join(ROOT, "state.json")
LOG_DIR = os.path.join(ROOT, "logs")
WEB_DIR = os.path.join(ROOT, "web")
VERSION = "1.4.2"

TASK_NAME = "DDNS助手"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "DDNS助手"

# 说明：schtasks /SC ONLOGON 建任务要管理员权限，普通账户会 Access is denied；
# 所以一键开关走 HKCU\...\Run（当前用户登录即启动，不需要管理员），
# 同时兼容以前用 安装开机自启.ps1 建的计划任务（能查到就算已开）。

# 本进程是 pythonw（无控制台），起 schtasks 会闪一个黑色控制台窗口并抢焦点，
# 所以所有子进程都加 CREATE_NO_WINDOW。
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0


def _hidden(args, timeout=10, **kw):
    return subprocess.run(args, capture_output=True, timeout=timeout,
                          creationflags=NOWIN, **kw)


def _launch_cmd() -> str:
    if "__compiled__" in globals() or getattr(sys, "frozen", False):
        return f'"{sys.executable}" --no-browser'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(pyw):
        pyw = sys.executable
    return f'"{pyw}" "{os.path.abspath(__file__)}" --no-browser'


def _run_value() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            v, _ = winreg.QueryValueEx(k, RUN_VALUE)
            return v or ""
    except Exception:
        return ""


def _task_exists() -> bool:
    try:
        return _hidden(["schtasks", "/Query", "/TN", TASK_NAME]).returncode == 0
    except Exception:
        return False


def task_exists(name: str = TASK_NAME) -> bool:
    if os.name != "nt":
        return False
    return bool(_run_value()) or _task_exists()


def set_autostart(enable: bool) -> None:
    """开机（登录）自启开关：写/删 HKCU Run 项；若存在旧计划任务一并清理。"""
    if os.name != "nt":
        raise RuntimeError("开机自启只支持 Windows")
    import winreg
    if enable:
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, _launch_cmd())
        except Exception as e:
            raise RuntimeError(f"写注册表失败：{e}")
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, RUN_VALUE)
    except FileNotFoundError:
        pass
    except Exception as e:
        raise RuntimeError(f"删注册表失败：{e}")
    if _task_exists():
        _hidden(["schtasks", "/Delete", "/F", "/TN", TASK_NAME])

PROVIDER_NAMES = {
    "dnspod": "DNSPod / 腾讯云",
    "aliyun": "阿里云 DNS",
    "cloudflare": "Cloudflare",
    "dryrun": "测试模式（不真的改 DNS）",
}

DEFAULT_CONFIG = {
    "port": 8690,
    "bind": "127.0.0.1",
    "interval": 20,
    "verify_every": 900,
    "retry_after": 300,
    "ttl": 600,
    "report_on_start": True,
    "clean_dupes": True,
    "fshare_port": 8686,
    "ipv6": {"mode": "auto", "interface": "", "url": ""},
    "providers": {
        "dnspod": {"id": "", "token": ""},
        "aliyun": {"ak": "", "sk": ""},
        "cloudflare": {"token": ""},
    },
    "domains": [],
    "webhook": {"url": "", "fail_times": 3, "on_recover": True},
    "panel": {"enabled": False, "password": ""},
}

STATE_LOCK = threading.Lock()
STATE = {
    "started": time.time(),
    "last_addr": "",
    "last_change": 0,
    "last_report": {},
    "last_check": 0,
    "next_check": 0,
    "history": [],
    "candidates": [],
    "last_error": "",
    "reported_once": False,
    "fail_streak": 0,
}

# ------------------------------------------------------------------ 基础工具


def now_ts():
    return time.time()


def fmt_ts(ts):
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S")


def log(msg, tag="info"):
    line = "%s [%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), tag, msg)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        path = os.path.join(LOG_DIR, "ddns-%s.log" % datetime.now().strftime("%Y%m%d"))
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        print(line, flush=True)
    except Exception:
        pass


def read_tail(path, lines):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = f.readlines()
        return data[-lines:]
    except Exception:
        return []


def cleanup_logs(keep_days=7):
    try:
        files = sorted(f for f in os.listdir(LOG_DIR) if f.startswith("ddns-"))
        for name in files[:-keep_days]:
            os.remove(os.path.join(LOG_DIR, name))
    except Exception:
        pass


# ------------------------------------------------------------------ 配置


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        for k, v in saved.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    except FileNotFoundError:
        save_config(cfg)
    except Exception as e:
        log("读取配置失败，用默认配置：%s" % e, "warn")
    # 容错：domains 必须是列表，单个对象/异常结构时退化为空列表，避免面板接口报错
    if not isinstance(cfg.get("domains"), list):
        cfg["domains"] = []
    return cfg


def save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)
    try:
        CONFIG_MTIME[0] = os.path.getmtime(CONFIG_PATH)
    except OSError:
        pass


CONFIG_MTIME = [None]


def sync_config_from_disk():
    """外部（控制台向导、手动改文件）改了 config.json 时自动重载，
    避免内存里的旧配置下次保存时把外部改动覆盖掉。"""
    global CONFIG
    try:
        m = os.path.getmtime(CONFIG_PATH)
    except OSError:
        return
    if CONFIG_MTIME[0] is not None and abs(m - CONFIG_MTIME[0]) < 1e-9:
        return
    CONFIG = load_config()
    CONFIG_MTIME[0] = m


def load_state():
    global STATE
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        for k in ("last_addr", "last_change", "last_report", "history", "reported_once", "fail_streak", "last_error"):
            if k in saved:
                STATE[k] = saved[k]
    except Exception:
        pass


def save_state():
    try:
        with STATE_LOCK:
            data = dict(STATE)
            data["history"] = STATE["history"][-200:]
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_PATH)
    except Exception as e:
        log("保存状态失败：%s" % e, "warn")


CONFIG = load_config()

# ------------------------------------------------------------------ 面板鉴权
# 面板默认只绑 127.0.0.1；这里加一个可选密码，主要是防止本机其他登录用户打开面板改配置。
# 关闭密码（enabled=false 或密码为空）时，所有接口不校验。
PANEL_TOKEN = ""


def mask_secret(s):
    """半明文掩码：留前 3 位 + 末位，中间打码；≤4 位全打码。"""
    s = str(s or "")
    if not s:
        return ""
    if len(s) <= 4:
        return "••••"
    return s[:3] + "••••" + s[-1]


def refresh_panel_token():
    global PANEL_TOKEN
    panel = CONFIG.get("panel") or {}
    pwd = str(panel.get("password") or "")
    if panel.get("enabled") and pwd:
        PANEL_TOKEN = hashlib.sha256(("ddns:" + pwd).encode("utf-8")).hexdigest()[:40]
    else:
        PANEL_TOKEN = ""


refresh_panel_token()

# 面板 HTTP 服务句柄：监听地址改了就在线换绑，不用退出进程
HTTPD_LOCK = threading.Lock()
HTTPD = None


def rebind_server():
    """按 CONFIG 里的 bind/port 重新绑定面板监听地址。"""
    global HTTPD
    bind = CONFIG.get("bind") or "127.0.0.1"
    port = int(CONFIG.get("port") or 8690)
    with HTTPD_LOCK:
        old = HTTPD
        try:
            new = ThreadingHTTPServer((bind, port), Handler)
        except OSError as e:
            log("重新绑定监听地址失败（%s:%d）：%s" % (bind, port, e), "error")
            return False
        HTTPD = new
    if old:
        old.shutdown()
        old.server_close()
    threading.Thread(target=new.serve_forever, daemon=True).start()
    log("面板监听地址已切换到 %s:%d" % (bind, port), "ok")
    return True

# ------------------------------------------------------------------ HTTP 客户端

_SSL_CTX = ssl.create_default_context()

# ---------------------------------------------------------------- 抗 DNS 劫持
# 部分地区运营商会把 dnsapi.cn 等域名劫持到自己的服务器，DDNS 更新会静默失败
# （表现成莫名其妙的 "Token 验证失败"）。这里对关键域名改用 DoH 解析拿真实 IP。

_DOH_HOSTS = {
    "dnsapi.cn",
    "dnspod.tencentcloudapi.com",
    "api.dnspod.cn",
    "dns.aliyuncs.com",
    "alidns.aliyuncs.com",
    "api.cloudflare.com",
}
_DOH_CACHE = {}
_DOH_LOCK = threading.Lock()
_DOH_TTL = 600
_DOH_STAT = {"ok": 0, "fail": 0, "last": ""}
_ORIG_GAI = socket.getaddrinfo
_DOH_ON = {"on": False}

_DOH_CTX = ssl.create_default_context()
_DOH_CTX.check_hostname = False
_DOH_CTX.verify_mode = ssl.CERT_NONE

# 按可用性排序：阿里（国内必通）→ DNSPod 自家 → Cloudflare
_DOH_ENDPOINTS = (
    "https://223.5.5.5/resolve?name=%s&type=A",
    "https://120.53.53.53/resolve?name=%s&type=A",
    "https://1.1.1.1/dns-query?name=%s&type=A",
)


def _doh_lookup(host, timeout=5):
    """走 DoH 取 A 记录，返回真实 IP 列表；全失败返回空。"""
    for tmpl in _DOH_ENDPOINTS:
        url = tmpl % urllib.parse.quote(host)
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/dns-json"})
            with urllib.request.urlopen(req, timeout=timeout, context=_DOH_CTX) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            ips = []
            for ans in (data.get("Answer") or []):
                if int(ans.get("type", 0) or 0) != 1:
                    continue
                ip = str(ans.get("data", "")).strip()
                try:
                    ipaddress.IPv4Address(ip)
                except Exception:
                    continue
                if ip not in ips:
                    ips.append(ip)
            if ips:
                return ips
        except Exception:
            continue
    return []


def _doh_ips(host):
    host = (host or "").lower()
    now = time.time()
    with _DOH_LOCK:
        c = _DOH_CACHE.get(host)
        if c and now - c["ts"] < _DOH_TTL and c["ips"]:
            return list(c["ips"])
    ips = _doh_lookup(host)
    with _DOH_LOCK:
        if ips:
            _DOH_CACHE[host] = {"ips": ips, "ts": now}
            _DOH_STAT["ok"] += 1
            _DOH_STAT["last"] = "%s -> %s" % (host, ",".join(ips))
        else:
            _DOH_STAT["fail"] += 1
            _DOH_STAT["last"] = "%s -> DoH 失败，回退系统 DNS" % host
    return ips


def _gai(host, port, family=0, type=0, proto=0, flags=0):
    try:
        if host and str(host).lower() in _DOH_HOSTS:
            ips = _doh_ips(host)
            if ips:
                socktype = type or socket.SOCK_STREAM
                prot = proto or socket.IPPROTO_TCP
                return [(socket.AF_INET, socktype, prot, "", (ip, port)) for ip in ips]
    except Exception:
        pass
    return _ORIG_GAI(host, port, family, type, proto, flags)


def install_doh():
    if _DOH_ON["on"]:
        return
    try:
        socket.getaddrinfo = _gai
        _DOH_ON["on"] = True
        log("已启用 DoH 加密解析（规避本地 DNS 异常）", "boot")
    except Exception as e:
        log("启用 DoH 失败：%s" % e, "warn")


def doh_status():
    with _DOH_LOCK:
        return {"on": _DOH_ON["on"], "ok": _DOH_STAT["ok"],
                "fail": _DOH_STAT["fail"], "last": _DOH_STAT["last"]}


class ProviderError(Exception):
    pass


def http_raw(url, method="GET", data=None, headers=None, timeout=15, json_body=None):
    headers = dict(headers or {})
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        return e.code, body
    except Exception:
        # 连接层失败：可能 DoH 选中了坏 IP，清缓存后用新解析重试一次
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if host in _DOH_HOSTS:
            with _DOH_LOCK:
                _DOH_CACHE.pop(host, None)
            req2 = urllib.request.Request(url, data=data, method=method, headers=headers)
            with urllib.request.urlopen(req2, timeout=timeout, context=_SSL_CTX) as r2:
                return r2.status, r2.read().decode("utf-8", "replace")
        raise


def http_json(url, method="GET", data=None, headers=None, timeout=15, json_body=None):
    code, body = http_raw(url, method, data, headers, timeout, json_body)
    try:
        parsed = json.loads(body)
    except Exception:
        parsed = None
    if code >= 400:
        msg = ""
        if isinstance(parsed, dict):
            msg = (
                parsed.get("Message")
                or parsed.get("message")
                or (parsed.get("status") or {}).get("message")
                or (parsed.get("error") or {}).get("message")
                or ""
            )
        raise ProviderError(msg or ("HTTP %s：%s" % (code, body[:160])))
    if parsed is None:
        raise ProviderError("返回内容不是 JSON：%s" % body[:160])
    return parsed


# ------------------------------------------------------------------ IPv6 检测

_CAND_CACHE = {"ts": 0, "list": []}


def _run_hidden(args, timeout=8):
    flags = 0x08000000 if os.name == "nt" else 0
    p = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=flags)
    return p.stdout.decode("utf-8", "replace")


def enumerate_ipv6(force=False):
    """列出本机所有全局 IPv6（排除 fe80 / fd00 / 回环）"""
    if not force and time.time() - _CAND_CACHE["ts"] < 20:
        return _CAND_CACHE["list"]
    out = []
    if os.name == "nt":
        # 优先走原生 API（毫秒级）。原来每轮起一次 PowerShell 要 1.9 秒，
        # 20 秒一轮等于一天烧掉两小时 CPU，老机器上风扇都响。
        try:
            out = _enum6_winapi()
        except Exception as e:
            log("原生读网卡失败，回退 PowerShell：%s" % e, "warn")
        if not out:
            try:
                out = _enum6_ps()
            except Exception as e:
                log("枚举网卡失败：%s" % e, "warn")
    if not out:
        # 兜底：系统解析本机名
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET6):
                ip = info[4][0].split("%")[0]
                try:
                    addr = ipaddress.IPv6Address(ip)
                except Exception:
                    continue
                if addr.is_global and ip not in [c["addr"] for c in out]:
                    out.append({"addr": ip, "iface": "本机", "suffix": "", "prefix": "", "state": ""})
        except Exception:
            pass
    _CAND_CACHE["ts"] = time.time()
    _CAND_CACHE["list"] = out
    return out


class _SockAddr(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]


class _UnicastAddr(ctypes.Structure):
    pass


_UnicastAddr._fields_ = [
    ("Length", ctypes.c_ulong),
    ("Flags", ctypes.c_ulong),
    ("Next", ctypes.POINTER(_UnicastAddr)),
    ("Address", _SockAddr),
    ("PrefixOrigin", ctypes.c_int),
    ("SuffixOrigin", ctypes.c_int),
    ("DadState", ctypes.c_int),
    ("ValidLifetime", ctypes.c_ulong),
    ("PreferredLifetime", ctypes.c_ulong),
    ("LeaseLifetime", ctypes.c_ulong),
    ("OnLinkPrefixLength", ctypes.c_ubyte),
]


class _AdapterAddrs(ctypes.Structure):
    pass


_AdapterAddrs._fields_ = [
    ("Length", ctypes.c_ulong),
    ("IfIndex", ctypes.c_ulong),
    ("Next", ctypes.POINTER(_AdapterAddrs)),
    ("AdapterName", ctypes.c_char_p),
    ("FirstUnicastAddress", ctypes.POINTER(_UnicastAddr)),
    ("FirstAnycastAddress", ctypes.c_void_p),
    ("FirstMulticastAddress", ctypes.c_void_p),
    ("FirstDnsServerAddress", ctypes.c_void_p),
    ("DnsSuffix", ctypes.c_wchar_p),
    ("Description", ctypes.c_wchar_p),
    ("FriendlyName", ctypes.c_wchar_p),
    ("PhysicalAddress", ctypes.c_ubyte * 8),
    ("PhysicalAddressLength", ctypes.c_ulong),
    ("Flags", ctypes.c_ulong),
    ("Mtu", ctypes.c_ulong),
    ("IfType", ctypes.c_ulong),
    ("OperStatus", ctypes.c_int),
    ("Ipv6IfIndex", ctypes.c_ulong),
    ("ZoneIndices", ctypes.c_ulong * 16),
    ("FirstPrefix", ctypes.c_void_p),
    ("TransmitLinkSpeed", ctypes.c_ulonglong),
    ("ReceiveLinkSpeed", ctypes.c_ulonglong),
    ("FirstWinsServerAddress", ctypes.c_void_p),
    ("FirstGatewayAddress", ctypes.c_void_p),
    ("Ipv4Metric", ctypes.c_ulong),
    ("Ipv6Metric", ctypes.c_ulong),
    ("Luid", ctypes.c_ulonglong),
    ("Dhcpv4Server", _SockAddr),
    ("CompartmentId", ctypes.c_ulong),
    ("NetworkGuid", ctypes.c_ubyte * 16),
    ("ConnectionType", ctypes.c_int),
    ("TunnelType", ctypes.c_int),
    ("Dhcpv6Server", _SockAddr),
    ("Dhcpv6ClientDuid", ctypes.c_ubyte * 130),
    ("Dhcpv6ClientDuidLength", ctypes.c_ulong),
    ("Dhcpv6Iaid", ctypes.c_ulong),
    ("FirstDnsSuffix", ctypes.c_void_p),
]

_ORIGIN_PREFIX = {0: "Other", 1: "Manual", 2: "WellKnown", 3: "Dhcp", 4: "RouterAdvertisement"}
_ORIGIN_SUFFIX = {0: "Other", 1: "Manual", 2: "WellKnown", 3: "Dhcp", 4: "Link", 5: "Random"}
_DAD_STATE = {0: "Invalid", 1: "Tentative", 2: "Duplicate", 3: "Deprecated", 4: "Preferred"}


def _enum6_winapi():
    """直接问系统要网卡地址表，不启任何子进程。"""
    iphlpapi = ctypes.WinDLL("iphlpapi.dll")
    fn = iphlpapi.GetAdaptersAddresses
    fn.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
                   ctypes.POINTER(_AdapterAddrs), ctypes.POINTER(ctypes.c_ulong)]
    fn.restype = ctypes.c_ulong

    flags = 0x02 | 0x04 | 0x08  # 跳过 anycast / multicast / dns，只要单播
    size = ctypes.c_ulong(15 * 1024)
    buf = None
    for _ in range(4):
        raw = ctypes.create_string_buffer(size.value)
        ret = fn(0, flags, None,
                 ctypes.cast(raw, ctypes.POINTER(_AdapterAddrs)), ctypes.byref(size))
        if ret == 0:
            buf = raw
            break
        if ret != 111:  # ERROR_BUFFER_OVERFLOW 就扩缓冲重来
            raise OSError("GetAdaptersAddresses 返回 %d" % ret)
    if buf is None:
        raise OSError("GetAdaptersAddresses 多次重试仍失败")

    out = []
    p = ctypes.cast(buf, ctypes.POINTER(_AdapterAddrs))
    while p:
        a = p.contents
        iface = a.FriendlyName or ""
        u = a.FirstUnicastAddress
        while u:
            ua = u.contents
            sa = ua.Address
            if sa.lpSockaddr and sa.iSockaddrLength >= 28:
                fam = ctypes.cast(sa.lpSockaddr, ctypes.POINTER(ctypes.c_ushort)).contents.value
                if fam == 23:  # AF_INET6
                    ip = str(ipaddress.IPv6Address(ctypes.string_at(sa.lpSockaddr + 8, 16)))
                    try:
                        if not ipaddress.IPv6Address(ip).is_global:
                            u = ua.Next
                            continue
                    except Exception:
                        u = ua.Next
                        continue
                    out.append({
                        "addr": ip,
                        "iface": iface,
                        "suffix": _ORIGIN_SUFFIX.get(ua.SuffixOrigin, ""),
                        "prefix": _ORIGIN_PREFIX.get(ua.PrefixOrigin, ""),
                        "state": _DAD_STATE.get(ua.DadState, ""),
                    })
            u = ua.Next
        p = a.Next
    return out


def _enum6_ps():
    """老办法，仅当原生读取失败时兜底。"""
    ps = _run_hidden([
        "powershell", "-NoProfile", "-Command",
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "Get-NetIPAddress -AddressFamily IPv6 -ErrorAction SilentlyContinue | "
        "Where-Object { $_.AddressState -eq 'Preferred' } | "
        "Select-Object IPAddress,InterfaceAlias,"
        "@{n='SuffixOrigin';e={$_.SuffixOrigin.ToString()}},"
        "@{n='PrefixOrigin';e={$_.PrefixOrigin.ToString()}},"
        "@{n='AddressState';e={$_.AddressState.ToString()}} | "
        "ConvertTo-Json -Compress"
    ])
    arr = json.loads(ps) if ps.strip() else []
    if isinstance(arr, dict):
        arr = [arr]
    out = []
    for a in arr:
        ip = str(a.get("IPAddress", "")).split("%")[0]
        try:
            if not ipaddress.IPv6Address(ip).is_global:
                continue
        except Exception:
            continue
        out.append({
            "addr": ip,
            "iface": a.get("InterfaceAlias") or "",
            "suffix": a.get("SuffixOrigin") or "",
            "prefix": a.get("PrefixOrigin") or "",
            "state": a.get("AddressState") or "",
        })
    return out


def preferred_source():
    """走一次 UDP connect（不发包），拿到系统实际会用的源地址"""
    for target in ("2400:3200::1", "2401:4:1000::1", "2001:4860:4860::8888", "240c::6666"):
        try:
            s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            s.settimeout(0.8)
            s.connect((target, 53))
            ip = s.getsockname()[0].split("%")[0]
            s.close()
            if ip and ip != "::1":
                return ip
        except Exception:
            continue
    return ""


def fetch_from_url(url):
    if not url:
        return ""
    try:
        code, body = http_raw(url, timeout=10)
        text = body.strip().splitlines()[0].strip() if body.strip() else ""
        try:
            ipaddress.IPv6Address(text)
            return text
        except Exception:
            return ""
    except Exception as e:
        log("从 URL 取地址失败：%s" % e, "warn")
        return ""


def pick_address(cfg=None):
    cfg = cfg or CONFIG
    mode = (cfg.get("ipv6") or {}).get("mode", "auto")
    if mode == "url":
        addr = fetch_from_url((cfg.get("ipv6") or {}).get("url", ""))
        if addr:
            return addr
    cands = enumerate_ipv6()
    if mode == "interface":
        fixed = (cfg.get("ipv6") or {}).get("interface", "").strip()
        if fixed and any(c["addr"] == fixed for c in cands):
            return fixed
    if not cands:
        return ""
    # 优先稳定的 SLAAC / 链路层地址，排除隐私临时地址（会天天变，写进 DNS 就是坑）
    # 再排除 Deprecated：前缀更换后旧地址仍然存在，写进 DNS 会让外网连不上
    fresh = [c for c in cands if str(c.get("state", "")).lower() in ("", "preferred")]
    cands = fresh or cands
    stable = [c for c in cands if str(c.get("suffix", "")).lower() not in ("random", "temporary", "5", "6")]
    pool = stable or cands
    pref = preferred_source()
    if pref:
        if any(c["addr"] == pref for c in pool):
            return pref
        # 系统出口地址通常是隐私临时地址：回到同一 /64 网段取稳定地址
        try:
            pnet = ipaddress.IPv6Network(pref + "/64", strict=False)
            same = [c for c in pool if ipaddress.IPv6Address(c["addr"]) in pnet]
            if same:
                return same[0]["addr"]
        except Exception:
            pass
    return pool[0]["addr"]


# ------------------------------------------------------------------ 服务商


def split_domain(fqdn, roots):
    fqdn = fqdn.rstrip(".").lower()
    best = ""
    for r in roots:
        r = str(r).rstrip(".").lower()
        if not r:
            continue
        if fqdn == r or fqdn.endswith("." + r):
            if len(r) > len(best):
                best = r
    if not best:
        raise ProviderError("服务商账号里找不到 %s 所属的主域名，请先在服务商添加该域名" % fqdn)
    sub = fqdn[: -len(best)].rstrip(".")
    return best, (sub or "@")


# ---- DNSPod -------------------------------------------------------

_DNSPOD_DOMAIN_CACHE = {"ts": 0, "list": []}


def dnspod_call(pcfg, path, fields, allow_codes=("1",)):
    pid = str(pcfg.get("id", "")).strip()
    # 密钥里常混进空格、换行、逗号，先洗干净再说
    raw = str(pcfg.get("token", ""))
    tok = "".join(ch for ch in raw if ch in "0123456789abcdefABCDEF")
    # 提前校验：不然密钥少一位，DNSPod 只会回一句含糊的“Token 验证失败”，
    # 让人误以为是密钥过期，白折腾半天。
    if not pid.isdigit():
        raise ProviderError("DNSPod 的 ID 填错了，应该是纯数字，当前是「%s」" % pid)
    if len(tok) != 32:
        raise ProviderError(
            "DNSPod 密钥不完整：当前 %d 位，标准是 32 位十六进制（%s）。"
            "请回 dnspod.cn → 密钥管理 重新完整复制一次"
            % (len(tok), ("少了 %d 位" % (32 - len(tok))) if len(tok) < 32 else "多了 %d 位" % (len(tok) - 32)))
    data = dict(fields)
    data["login_token"] = "%s,%s" % (pid, tok)
    data["format"] = "json"
    data["lang"] = "cn"
    body = urllib.parse.urlencode(data).encode("utf-8")
    res = http_json(
        "https://dnsapi.cn/" + path,
        method="POST",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    st = res.get("status") or {}
    # 10 = 记录列表为空，属于正常情况
    if str(st.get("code")) not in allow_codes:
        raise ProviderError(st.get("message") or "DNSPod 返回错误")
    return res


def dnspod_zones(pcfg, refresh=False):
    if not refresh and time.time() - _DNSPOD_DOMAIN_CACHE["ts"] < 600 and _DNSPOD_DOMAIN_CACHE["list"]:
        return _DNSPOD_DOMAIN_CACHE["list"]
    res = dnspod_call(pcfg, "Domain.List", {"type": "all", "offset": 0, "length": 3000})
    names = [d.get("name", "") for d in (res.get("domains") or [])]
    _DNSPOD_DOMAIN_CACHE.update(ts=time.time(), list=names)
    return names


def dnspod_upsert(pcfg, fqdn, rtype, value, ttl, clean=True):
    root, sub = split_domain(fqdn, dnspod_zones(pcfg))
    res = dnspod_call(pcfg, "Record.List", {
        "domain": root, "sub_domain": sub, "record_type": rtype, "offset": 0, "length": 100,
    }, allow_codes=("1", "10"))
    recs = res.get("records") or []
    if not recs:
        dnspod_call(pcfg, "Record.Create", {
            "domain": root, "sub_domain": sub, "record_type": rtype,
            "record_line": "默认", "value": value, "ttl": str(ttl),
        })
        return "新建 %s → %s" % (fqdn, value)
    first = recs[0]
    action = "无变化"
    if first.get("value") != value:
        dnspod_call(pcfg, "Record.Modify", {
            "domain": root, "record_id": first.get("id"), "sub_domain": sub,
            "record_type": rtype, "record_line": "默认", "value": value, "ttl": str(ttl),
        })
        action = "更新 %s → %s" % (fqdn, value)
    elif str(first.get("ttl")) != str(ttl):
        dnspod_call(pcfg, "Record.Modify", {
            "domain": root, "record_id": first.get("id"), "sub_domain": sub,
            "record_type": rtype, "record_line": "默认", "value": value, "ttl": str(ttl),
        })
        action = "刷新 TTL"
    if clean and len(recs) > 1:
        for extra in recs[1:]:
            try:
                dnspod_call(pcfg, "Record.Remove", {
                    "domain": root, "record_id": extra.get("id"),
                })
            except Exception:
                pass
        action += "（清掉 %d 条重复）" % (len(recs) - 1)
    return action


# ---- 阿里云 -------------------------------------------------------

_ALIYUN_DOMAIN_CACHE = {"ts": 0, "list": []}


def _pe(v):
    return urllib.parse.quote(str(v), safe="~")


def aliyun_call(pcfg, action, params):
    common = {
        "Action": action,
        "Format": "JSON",
        "Version": "2015-01-09",
        "AccessKeyId": pcfg.get("ak", ""),
        "SignatureMethod": "HMAC-SHA1",
        "SignatureVersion": "1.0",
        "SignatureNonce": uuid.uuid4().hex,
        "Timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    allp = dict(common)
    allp.update(params or {})
    query = "&".join("%s=%s" % (_pe(k), _pe(v)) for k, v in sorted(allp.items()))
    to_sign = "GET&%2F&" + _pe(query)
    sig = base64.b64encode(
        hmac.new((pcfg.get("sk", "") + "&").encode("utf-8"), to_sign.encode("utf-8"), hashlib.sha1).digest()
    ).decode()
    url = "https://alidns.aliyuncs.com/?" + query + "&Signature=" + _pe(sig)
    return http_json(url)


def aliyun_zones(pcfg, refresh=False):
    if not refresh and time.time() - _ALIYUN_DOMAIN_CACHE["ts"] < 600 and _ALIYUN_DOMAIN_CACHE["list"]:
        return _ALIYUN_DOMAIN_CACHE["list"]
    res = aliyun_call(pcfg, "DescribeDomains", {"PageSize": 100, "PageNumber": 1})
    names = [d.get("DomainName", "") for d in ((res.get("Domains") or {}).get("Domain") or [])]
    _ALIYUN_DOMAIN_CACHE.update(ts=time.time(), list=names)
    return names


def aliyun_upsert(pcfg, fqdn, rtype, value, ttl, clean=True):
    root, sub = split_domain(fqdn, aliyun_zones(pcfg))
    res = aliyun_call(pcfg, "DescribeDomainRecords", {
        "DomainName": root, "PageSize": 100, "PageNumber": 1,
    })
    recs = (res.get("DomainRecords") or {}).get("Record") or []
    mine = [r for r in recs if r.get("RR") == sub and r.get("Type") == rtype]
    if not mine:
        aliyun_call(pcfg, "AddDomainRecord", {
            "DomainName": root, "RR": sub, "Type": rtype, "Value": value, "TTL": ttl,
        })
        return "新建 %s → %s" % (fqdn, value)
    first = mine[0]
    action = "无变化"
    if first.get("Value") != value:
        aliyun_call(pcfg, "UpdateDomainRecord", {
            "RecordId": first.get("RecordId"), "RR": sub, "Type": rtype,
            "Value": value, "TTL": ttl,
        })
        action = "更新 %s → %s" % (fqdn, value)
    if clean and len(mine) > 1:
        for extra in mine[1:]:
            try:
                aliyun_call(pcfg, "DeleteDomainRecord", {"RecordId": extra.get("RecordId")})
            except Exception:
                pass
        action += "（清掉 %d 条重复）" % (len(mine) - 1)
    return action


# ---- Cloudflare ---------------------------------------------------

_CF_ZONE_CACHE = {"ts": 0, "list": []}


def cf_call(pcfg, path, method="GET", body=None):
    headers = {"Authorization": "Bearer " + pcfg.get("token", "")}
    res = http_json("https://api.cloudflare.com/client/v4" + path, method=method,
                    headers=headers, json_body=body)
    if not res.get("success"):
        errs = res.get("errors") or []
        msg = "; ".join(str(e.get("message")) for e in errs if isinstance(e, dict)) or "Cloudflare 返回错误"
        raise ProviderError(msg)
    return res.get("result")


def cf_zones(pcfg, refresh=False):
    if not refresh and time.time() - _CF_ZONE_CACHE["ts"] < 600 and _CF_ZONE_CACHE["list"]:
        return _CF_ZONE_CACHE["list"]
    res = cf_call(pcfg, "/zones?per_page=50")
    zones = [{"name": z.get("name", ""), "id": z.get("id", "")} for z in (res or [])]
    _CF_ZONE_CACHE.update(ts=time.time(), list=zones)
    return zones


def cf_upsert(pcfg, fqdn, rtype, value, ttl, clean=True):
    zones = cf_zones(pcfg)
    names = [z["name"] for z in zones]
    root, _sub = split_domain(fqdn, names)
    zone_id = ""
    for z in zones:
        if z["name"].lower() == root:
            zone_id = z["id"]
            break
    if not zone_id:
        raise ProviderError("Cloudflare 里找不到域名 %s" % root)
    recs = cf_call(pcfg, "/zones/%s/dns_records?type=%s&name=%s" % (zone_id, rtype, fqdn)) or []
    payload = {"type": rtype, "name": fqdn, "content": value, "ttl": int(ttl or 1), "proxied": False}
    if not recs:
        cf_call(pcfg, "/zones/%s/dns_records" % zone_id, method="POST", body=payload)
        return "新建 %s → %s" % (fqdn, value)
    first = recs[0]
    action = "无变化"
    if first.get("content") != value:
        cf_call(pcfg, "/zones/%s/dns_records/%s" % (zone_id, first.get("id")), method="PUT", body=payload)
        action = "更新 %s → %s" % (fqdn, value)
    if clean and len(recs) > 1:
        for extra in recs[1:]:
            try:
                cf_call(pcfg, "/zones/%s/dns_records/%s" % (zone_id, extra.get("id")), method="DELETE")
            except Exception:
                pass
        action += "（清掉 %d 条重复）" % (len(recs) - 1)
    return action


# ---- 测试模式 -----------------------------------------------------

_DRYRUN_VALUES = {}


def dryrun_upsert(pcfg, fqdn, rtype, value, ttl, clean=True):
    old = _DRYRUN_VALUES.get((fqdn, rtype))
    _DRYRUN_VALUES[(fqdn, rtype)] = value
    if not old:
        return "测试模式：新建 %s → %s" % (fqdn, value)
    if old != value:
        return "测试模式：更新 %s %s → %s" % (fqdn, old, value)
    return "测试模式：无变化"


UPSERT = {
    "dnspod": dnspod_upsert,
    "aliyun": aliyun_upsert,
    "cloudflare": cf_upsert,
    "dryrun": dryrun_upsert,
}


def provider_ready(name):
    if name == "dryrun":
        return True
    p = (CONFIG.get("providers") or {}).get(name) or {}
    if name == "dnspod":
        return bool(p.get("id") and p.get("token"))
    if name == "aliyun":
        return bool(p.get("ak") and p.get("sk"))
    if name == "cloudflare":
        return bool(p.get("token"))
    return False


def do_upsert(domain_conf, addr):
    provider = domain_conf.get("provider") or "dnspod"
    fn = UPSERT.get(provider)
    if not fn:
        raise ProviderError("不认识的服商：%s" % provider)
    if not provider_ready(provider):
        raise ProviderError("%s 还没填密钥，去「服务商配置」里填" % PROVIDER_NAMES.get(provider, provider))
    ttl = int(domain_conf.get("ttl") or CONFIG.get("ttl") or 600)
    return fn(CONFIG["providers"].get(provider) or {}, domain_conf["name"], "AAAA", addr, ttl,
              bool(CONFIG.get("clean_dupes", True)))


# ------------------------------------------------------------------ 通知


def notify(text, ok=False):
    """提醒。有 webhook 就推送，没有也会在本机弹气泡——失败了必须让人知道。"""
    hook = (CONFIG.get("webhook") or {}).get("url", "").strip()
    if hook:
        try:
            http_raw(hook, method="POST",
                     json_body={"msgtype": "text", "text": {"content": text}, "content": text},
                     headers={"Content-Type": "application/json"}, timeout=10)
            log("已发通知：%s" % text, "notify")
        except Exception as e:
            log("通知失败：%s" % e, "warn")
    try:
        _balloon("DDNS 助手", text, "Info" if ok else "Warning")
    except Exception as e:
        log("本机气泡失败：%s" % e, "warn")
    log("提醒：%s" % text, "notify")


def _balloon(title, text, kind="Warning"):
    """用 Windows 托盘气泡提醒，不依赖任何第三方模块。"""
    if os.name != "nt":
        return
    esc = lambda s: str(s).replace("'", "''")[:220]
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "Add-Type -AssemblyName System.Drawing;"
        "$n=New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon=[System.Drawing.SystemIcons]::%s;"
        "$n.Visible=$true;"
        "$n.ShowBalloonTip(10000,'%s','%s',[System.Windows.Forms.ToolTipIcon]::%s);"
        "Start-Sleep -Seconds 11;$n.Dispose()"
    ) % ("Info" if kind == "Info" else "Warning", esc(title), esc(text), kind)
    subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     stdin=subprocess.DEVNULL, creationflags=NOWIN)


# ------------------------------------------------------------------ 一次检测/上报


def do_check(force=False, reason="定时"):
    addr = pick_address()
    with STATE_LOCK:
        STATE["last_check"] = now_ts()
    if not addr:
        with STATE_LOCK:
            STATE["last_error"] = "本机没有可用的全局 IPv6 地址"
        log("没检测到全局 IPv6（网卡没开 IPv6 / 光猫没下发）", "warn")
        return False

    with STATE_LOCK:
        old = STATE["last_addr"]
        changed = addr != old
        if changed:
            STATE["last_addr"] = addr
            STATE["last_change"] = now_ts()
        # 上次失败过就必须重试：地址没变也要重推，否则失败状态永远修不回来。
        # 但失败重试要退避到 5 分钟一次，免得 20 秒一次把 DNSPod 打到封 IP。
        last_ok_ts = (STATE.get("last_report") or {}).get("time", 0) or 0
        retry_after = max(30, int(CONFIG.get("retry_after") or 300))
        retry_due = (STATE.get("fail_streak", 0) > 0
                     and now_ts() - last_ok_ts >= retry_after)
        need = (changed or force or not STATE.get("reported_once") or retry_due)
        STATE["candidates"] = enumerate_ipv6(force=True)
    if changed:
        log("地址变化：%s → %s" % (old or "（空）", addr), "change")

    if not need:
        return True

    domains = [d for d in (CONFIG.get("domains") or []) if d.get("enabled", True)]
    if not domains:
        with STATE_LOCK:
            STATE["last_error"] = "还没有添加域名"
        log("还没有添加域名，先加一个再上报", "warn")
        return False

    results = []
    ok_all = True
    for d in domains:
        name = d.get("name", "")
        try:
            action = do_upsert(d, addr)
            results.append({"name": name, "ok": True, "msg": action})
            log("[%s] %s" % (name, action), "ok")
        except Exception as e:
            ok_all = False
            results.append({"name": name, "ok": False, "msg": str(e)})
            log("[%s] 失败：%s" % (name, e), "error")

    with STATE_LOCK:
        STATE["last_report"] = {
            "time": now_ts(), "ok": ok_all, "addr": addr,
            "items": results, "reason": reason,
        }
        STATE["reported_once"] = True
        STATE["last_error"] = "" if ok_all else "；".join(r["msg"] for r in results if not r["ok"])
        STATE["history"].insert(0, {
            "time": now_ts(), "addr": addr, "old": old, "changed": changed,
            "ok": ok_all, "items": results,
        })
        STATE["history"] = STATE["history"][:200]
        if ok_all:
            streak = STATE.get("fail_streak", 0)
            STATE["fail_streak"] = 0
        else:
            STATE["fail_streak"] = STATE.get("fail_streak", 0) + 1
            streak = STATE["fail_streak"]
    save_state()

    if not ok_all:
        limit = max(1, int((CONFIG.get("webhook") or {}).get("fail_times", 3)))
        # 到阈值提醒一次，之后每 12 次（失败退避后约 1 小时）再提一次，不刷屏也不沉默
        if streak == limit or (streak > limit and (streak - limit) % 12 == 0):
            notify("DDNS 上报失败 %d 次：%s" % (streak, STATE.get("last_error") or "看日志"))
    else:
        # streak 是清零前的失败次数：>0 说明这次是“从失败中恢复”
        recovered = streak > 0
        moved = bool(old) and old != addr
        if (recovered or moved) and (CONFIG.get("webhook") or {}).get("on_recover", True):
            notify("DDNS 已恢复正常：%s" % addr if recovered
                   else "DDNS 已更新：%s" % addr, ok=True)
    return ok_all


def resolve_aaaa(fqdn):
    try:
        infos = socket.getaddrinfo(fqdn, None, socket.AF_INET6)
        return sorted({i[4][0].split("%")[0] for i in infos})
    except Exception:
        return []


def verify_once():
    """定期核对 DNS 里是不是当前地址，不一致就补报一次"""
    addr = STATE.get("last_addr") or ""
    if not addr:
        return
    bad = []
    for d in [x for x in (CONFIG.get("domains") or []) if x.get("enabled", True)]:
        got = resolve_aaaa(d["name"])
        if got and addr not in got:
            bad.append("%s（DNS=%s）" % (d["name"], ",".join(got)))
    if bad:
        log("核对发现解析不一致，补报一次：%s" % "；".join(bad), "warn")
        do_check(force=True, reason="核对补报")


# ------------------------------------------------------------------ 一键诊断


def port_open(host, port, timeout=1.5):
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


def _probe_ipv6_out(timeout=2.5):
    """真去连一次 IPv6 公网目标，别只看路由表。"""
    for host, port in (("2400:3200::1", 53), ("240c::6666", 53), ("2001:4860:4860::8888", 53)):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True, "已连通 %s:%d，IPv6 确实能出网" % (host, port)
        except Exception:
            continue
    return False, "连不通任何 IPv6 公网目标（光猫可能只下发了地址没开通上网）"


def diagnose():
    items = []

    def add(name, ok, detail=""):
        items.append({"name": name, "ok": bool(ok), "detail": detail})

    cands = enumerate_ipv6(force=True)
    addr = pick_address()
    add("本机全局 IPv6", bool(addr), ("当前选用：%s" % addr) if addr else "没有检测到，检查光猫/路由是否开启 IPv6")
    add("候选地址数量", len(cands) > 0, "共 %d 个：%s" % (len(cands), "、".join(c["addr"] for c in cands[:4])) if cands else "一个都没有")
    if addr:
        ok6, msg6 = _probe_ipv6_out()
        add("IPv6 能否出网", ok6, msg6)

    if addr:
        try:
            ipaddress.IPv6Address(addr)
            add("备用地址是否全局", True, "2000::/3 内，可对外")
        except Exception:
            add("备用地址是否全局", False, "地址格式不对")
        cur = next((x for x in cands if x["addr"] == addr), None)
        stable = cur and str(cur.get("suffix", "")).lower() not in ("random", "temporary", "5", "6")
        add("地址是否稳定", bool(stable),
            "接口标识固定，重启路由也不变，适合写进域名" if stable
            else "这是隐私临时地址（会天天变），建议固定用稳定地址，或在网卡上关掉临时地址")

    domains = [d for d in (CONFIG.get("domains") or []) if d.get("enabled", True)]
    if not domains:
        add("域名配置", False, "还没添加域名")
    for d in domains:
        got = resolve_aaaa(d["name"])
        if not got:
            add("解析 %s" % d["name"], False, "查不到 AAAA，可能还没创建记录，或本地 DNS 没刷新")
        elif addr and addr in got:
            add("解析 %s" % d["name"], True, "已指向当前地址")
        else:
            add("解析 %s" % d["name"], False, "解析到 %s，当前是 %s" % (",".join(got), addr))

    fp = int(CONFIG.get("fshare_port") or 8686)
    add("FShare 端口 %d（本机）" % fp, port_open("127.0.0.1", fp),
        "本机在监听" if port_open("127.0.0.1", fp) else "没在监听，先启动 FShare 服务")

    if addr:
        try:
            code, body = http_raw("http://[%s]:%d/api/ping" % (addr, fp), timeout=4)
            add("FShare 用自己的 IPv6 访问", code == 200, "HTTP %s" % code)
        except Exception as e:
            add("FShare 用自己的 IPv6 访问", False, str(e))
    if domains and addr:
        host = domains[0]["name"]
        try:
            code, body = http_raw("http://%s:%d/api/ping" % (host, fp), timeout=6)
            add("用域名访问 FShare（本机视角）", code == 200, "HTTP %s，若这里失败但手机能连，多半是路由 NAT 环回问题" % code)
        except Exception as e:
            add("用域名访问 FShare（本机视角）", False, str(e))
    return items


# ------------------------------------------------------------------ 后台线程


def scheduler():
    cleanup_logs(int(CONFIG.get("log_keep_days", 7) or 7))
    log("DDNS 助手启动，版本 %s，端口 %s" % (VERSION, CONFIG.get("port")), "boot")
    with STATE_LOCK:
        STATE["next_check"] = now_ts()
        STATE["next_verify"] = now_ts() + int(CONFIG.get("verify_every") or 900)
    while True:
        try:
            if now_ts() >= STATE.get("next_verify", 0):
                verify_once()
                with STATE_LOCK:
                    STATE["next_verify"] = now_ts() + int(CONFIG.get("verify_every") or 900)
            if now_ts() >= STATE.get("next_check", 0):
                report_on_start = bool(CONFIG.get("report_on_start", True))
                with STATE_LOCK:
                    first = not STATE.get("reported_once")
                do_check(force=first and report_on_start, reason="启动" if first else "定时")
                interval = max(5, int(CONFIG.get("interval") or 20))
                with STATE_LOCK:
                    STATE["next_check"] = now_ts() + interval
                save_state()
        except Exception as e:
            log("调度异常：%s" % e, "error")
            with STATE_LOCK:
                STATE["last_error"] = str(e)
                STATE["next_check"] = now_ts() + 30
        time.sleep(1)


# ------------------------------------------------------------------ Web 服务


def mask_config():
    cfg = json.loads(json.dumps(CONFIG))
    panel = cfg.get("panel") or {}
    pwd = str(panel.get("password") or "")
    cfg["panel"] = {
        "enabled": bool(panel.get("enabled")),
        "password_set": bool(pwd),
        "password_masked": mask_secret(pwd),
    }
    cfg["bind"] = CONFIG.get("bind") or "127.0.0.1"
    prov = cfg.get("providers") or {}
    for name in ("dnspod", "aliyun", "cloudflare"):
        p = prov.get(name) or {}
        for k in list(p.keys()):
            v = str(p.get(k) or "")
            p[k] = ""
            p["has_" + k] = bool(v)
            if v:
                # 给面板显示"现在是啥"：ID/AK 这类不算机密的露头尾，密钥只露尾
                if k in ("id", "ak"):
                    p["mask_" + k] = v if len(v) <= 10 else v[:4] + "••" + v[-2:]
                else:
                    p["mask_" + k] = ("••" + v[-4:]) if len(v) > 8 else "••" + v[-2:]
    return cfg


def secrets_for(provider):
    """面板点「填入现有值」时取回明文（只给 127.0.0.1 用）。"""
    p = (CONFIG.get("providers") or {}).get(provider) or {}
    allow = {"dnspod": ("id", "token"), "aliyun": ("ak", "sk"), "cloudflare": ("token",)}
    keys = allow.get(provider, tuple(p.keys()))
    return {k: str(p.get(k) or "") for k in keys}


def merge_config(new_cfg):
    """保存配置：密钥留空表示保持原值"""
    old = CONFIG
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    for k, v in old.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    for k, v in (new_cfg or {}).items():
        if k == "providers":
            continue
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    prov = new_cfg.get("providers") or {}
    for name in ("dnspod", "aliyun", "cloudflare"):
        src = prov.get(name) or {}
        dst = cfg["providers"].setdefault(name, {})
        for key in list(dst.keys()):
            val = src.get(key)
            if val is None:
                continue
            val = str(val).strip()
            if val:
                dst[key] = val
    # 域名列表清洗（兼容单个对象误传、列表里混入非对象等畸形提交，避免 500）
    raw_domains = cfg.get("domains")
    if isinstance(raw_domains, dict):
        raw_domains = [raw_domains]
    elif not isinstance(raw_domains, list):
        # 完全没带 domains 时 cfg 已从 old 继承；这里仅在类型畸形时回退旧列表，避免被清空
        raw_domains = old.get("domains") if isinstance(old.get("domains"), list) else []
    cleaned = []
    for d in raw_domains:
        if not isinstance(d, dict):
            continue
        name = str(d.get("name", "")).strip().lower().rstrip(".")
        if not name or "." not in name:
            continue
        provider = d.get("provider") if d.get("provider") in UPSERT else "dnspod"
        cleaned.append({
            "name": name,
            "provider": provider,
            "ttl": int(d.get("ttl") or cfg.get("ttl") or 600),
            "enabled": bool(d.get("enabled", True)),
        })
    cfg["domains"] = cleaned
    old_panel = old.get("panel") or {}
    new_panel = new_cfg.get("panel") or {}
    new_pwd = str(new_panel.get("password") or "").strip()
    cfg["panel"] = {
        "enabled": bool(new_panel.get("enabled", old_panel.get("enabled", False))),
        "password": new_pwd if new_pwd else str(old_panel.get("password") or ""),
    }
    cfg["port"] = int(cfg.get("port") or 8690)
    bind = str(cfg.get("bind") or "127.0.0.1").strip()
    if bind not in ("127.0.0.1", "0.0.0.0"):
        bind = "127.0.0.1"
    cfg["bind"] = bind
    cfg["interval"] = max(5, min(3600, int(cfg.get("interval") or 20)))
    cfg["ttl"] = max(60, min(86400, int(cfg.get("ttl") or 600)))
    try:
        fp = int(cfg.get("fshare_port") or 8686)
        cfg["fshare_port"] = fp if 1 <= fp <= 65535 else 8686
    except Exception:
        cfg["fshare_port"] = 8686
    return cfg


class Handler(BaseHTTPRequestHandler):
    server_version = "DDNSHelper/" + VERSION

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code=200, extra=None):
        self._send(code, json.dumps(obj, ensure_ascii=False), extra=extra)

    def token_ok(self):
        if not PANEL_TOKEN:
            return True
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if (q.get("k") or [""])[0] == PANEL_TOKEN:
            return True
        if (self.headers.get("X-Ddns-Token") or "") == PANEL_TOKEN:
            return True
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, val = part.strip().partition("=")
            if name == "ddns_token" and val == PANEL_TOKEN:
                return True
        return False

    def do_GET(self):
        sync_config_from_disk()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                index = os.path.join(WEB_DIR, "index.html")
                if os.path.exists(index):
                    with open(index, "rb") as f:
                        self._send(200, f.read(), "text/html; charset=utf-8")
                else:
                    self._send(500, "缺少 web/index.html", "text/plain; charset=utf-8")
                return
            if not self.token_ok():
                self._json({"ok": False, "error": "需要密码"}, 401)
                return
            if path == "/api/state":
                now = now_ts()
                with STATE_LOCK:
                    st = dict(STATE)
                    st["next_in"] = max(0, int(st.get("next_check", 0) - now))
                    st["uptime"] = int(now - STATE["started"])
                st["config"] = mask_config()
                st["providers"] = PROVIDER_NAMES
                st["version"] = VERSION
                st["optional"] = {"pil": HAS_PIL, "qrcode": HAS_QR}
                st["now"] = now
                # 防御：domains 万一为 dict/None 时切片会抛 unhashable type: 'slice'，
                # 导致整个 /api/state 500、面板一直转圈。这里只认列表且元素必须是 dict。
                _state_domains = CONFIG.get("domains")
                if not isinstance(_state_domains, list):
                    _state_domains = []
                _resolve = {}
                for d in _state_domains[:8]:
                    if isinstance(d, dict) and d.get("name"):
                        _resolve[d["name"]] = resolve_aaaa(d["name"])
                st["resolve"] = _resolve
                self._json(st)
                return
            if path == "/api/autostart":
                self._json({"ok": True, "enabled": task_exists(), "supported": os.name == "nt",
                            "task": TASK_NAME})
                return
            if path == "/api/secrets":
                prov = (query.get("provider") or [""])[0]
                if prov not in PROVIDER_NAMES:
                    self._json({"ok": False, "error": "没有这个服务商"}, 400)
                    return
                self._json({"ok": True, "provider": prov, "values": secrets_for(prov)})
                return
            if path == "/api/logs":
                n = int((query.get("lines") or ["200"])[0])
                files = sorted(f for f in os.listdir(LOG_DIR) if f.startswith("ddns-")) if os.path.isdir(LOG_DIR) else []
                lines = []
                for name in files[-3:]:
                    lines += read_tail(os.path.join(LOG_DIR, name), 400)
                self._json({"lines": lines[-n:]})
                return
            if path == "/api/history":
                with STATE_LOCK:
                    self._json({"history": STATE["history"][:100]})
                return
            if path == "/api/diag":
                self._json({"items": diagnose()})
                return
            if path == "/api/qr":
                text = (query.get("text") or [""])[0]
                png = make_qr(text)
                if png:
                    self._send(200, png, "image/png")
                else:
                    self._send(404, "没有 qrcode 库", "text/plain; charset=utf-8")
                return
            if path == "/api/export":
                body = json.dumps(CONFIG, ensure_ascii=False, indent=2)
                self._send(200, body, "application/json; charset=utf-8", {
                    "Content-Disposition": "attachment; filename=ddns-config.json"
                })
                return
            self._send(404, "not found", "text/plain; charset=utf-8")
        except Exception as e:
            log("GET %s 出错：%s" % (path, e), "error")
            self._json({"ok": False, "error": str(e)}, 500)

    def do_POST(self):
        sync_config_from_disk()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            payload = {}
        try:
            if path == "/api/login":
                panel = CONFIG.get("panel") or {}
                pwd = str(payload.get("password") or "")
                if not panel.get("enabled") or pwd == str(panel.get("password") or ""):
                    self._json({"ok": True, "token": PANEL_TOKEN}, 200,
                               {"Set-Cookie": "ddns_token=%s; Path=/" % PANEL_TOKEN})
                else:
                    self._json({"ok": False, "error": "密码错误"}, 401)
                return
            if not self.token_ok():
                self._json({"ok": False, "error": "需要密码"}, 401)
                return
            if path == "/api/install-optional":
                ok, msg = install_optional(["qrcode", "Pillow"])
                probe_optional()
                self._json({"ok": ok, "msg": msg,
                            "optional": {"pil": HAS_PIL, "qrcode": HAS_QR}})
                return
            if path == "/api/config":
                _raw = payload.get("domains")
                if isinstance(_raw, dict):
                    _raw_iter = [_raw]
                elif isinstance(_raw, list):
                    _raw_iter = _raw
                else:
                    _raw_iter = []
                _raw_names = [str((d or {}).get("name", "")) for d in _raw_iter
                             if isinstance(d, dict)]
                new_cfg = merge_config(payload)
                old_bind, old_port = CONFIG.get("bind"), CONFIG.get("port")
                for k in ("port", "bind"):
                    CONFIG[k] = new_cfg[k]
                for k in ("interval", "ttl", "report_on_start", "clean_dupes", "verify_every",
                          "retry_after", "fshare_port", "ipv6", "providers", "domains", "webhook"):
                    CONFIG[k] = new_cfg[k]
                save_config(CONFIG)
                refresh_panel_token()
                rebound = False
                if (CONFIG.get("bind"), CONFIG.get("port")) != (old_bind, old_port):
                    rebound = rebind_server()
                _names = "、".join(d.get("name", "") for d in (CONFIG.get("domains") or []))
                _ua = str(self.headers.get("User-Agent") or "")[:60]
                log("配置已保存：提交 %d 个 [%s] → 落盘 %d 个 [%s] 来源=%s" % (
                    len(_raw_names), "、".join(_raw_names),
                    len(CONFIG.get("domains") or []), _names, _ua), "ok")
                self._json({"ok": True, "rebound": rebound})
                return
            if path == "/api/autostart":
                try:
                    set_autostart(bool(payload.get("enable")))
                    self._json({"ok": True, "enabled": task_exists()})
                except Exception as e:
                    self._json({"ok": False, "error": str(e)}, 500)
                return
            if path == "/api/check":
                ok = do_check(force=True, reason="手动")
                self._json({"ok": ok, "state": {"last_addr": STATE.get("last_addr"),
                                                "last_report": STATE.get("last_report")}})
                return
            if path == "/api/test":
                name = (payload.get("provider") or "").strip()
                try:
                    if name == "dnspod":
                        zones = dnspod_zones(CONFIG["providers"]["dnspod"], refresh=True)
                        self._json({"ok": True, "msg": "DNSPod 连接正常，账号下有 %d 个域名：%s" % (len(zones), "、".join(zones[:5]))})
                    elif name == "aliyun":
                        zones = aliyun_zones(CONFIG["providers"]["aliyun"], refresh=True)
                        self._json({"ok": True, "msg": "阿里云连接正常，账号下有 %d 个域名：%s" % (len(zones), "、".join(zones[:5]))})
                    elif name == "cloudflare":
                        zones = cf_zones(CONFIG["providers"]["cloudflare"], refresh=True)
                        self._json({"ok": True, "msg": "Cloudflare 连接正常，账号下有 %d 个域名：%s" % (len(zones), "、".join(z["name"] for z in zones[:5]))})
                    elif name == "dryrun":
                        self._json({"ok": True, "msg": "测试模式可用（不会真的改 DNS）"})
                    else:
                        self._json({"ok": False, "msg": "不认识的服商"})
                except Exception as e:
                    self._json({"ok": False, "msg": str(e)})
                return
            if path == "/api/import":
                cfg = merge_config(payload)
                for k in list(CONFIG.keys()):
                    CONFIG[k] = cfg[k]
                save_config(CONFIG)
                refresh_panel_token()
                self._json({"ok": True})
                return
            self._json({"ok": False, "error": "not found"}, 404)
        except Exception as e:
            log("POST %s 出错：%s" % (path, e), "error")
            self._json({"ok": False, "error": str(e)}, 500)


def make_qr(text):
    if not text:
        return None
    try:
        import io
        import qrcode
        img = qrcode.make(text)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None


def open_browser(url):
    try:
        if os.name == "nt":
            os.startfile(url)  # noqa
        else:
            import webbrowser
            webbrowser.open(url)
    except Exception:
        pass


def main():
    global HTTPD
    load_state()
    install_doh()
    port = int(CONFIG.get("port") or 8690)
    bind = CONFIG.get("bind") or "127.0.0.1"
    try:
        HTTPD = ThreadingHTTPServer((bind, port), Handler)
    except OSError:
        log("端口 %d 已被占用：可能已经有一个 DDNS 助手在跑了，直接开 %s" % (port, "http://127.0.0.1:%d" % port), "warn")
        open_browser("http://127.0.0.1:%d" % port)
        return
    threading.Thread(target=scheduler, daemon=True).start()
    threading.Thread(target=HTTPD.serve_forever, daemon=True).start()
    log("面板地址：http://%s:%d" % ("127.0.0.1" if bind in ("0.0.0.0", "::") else bind, port), "boot")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.2, lambda: open_browser("http://127.0.0.1:%d" % port)).start()
    threading.Event().wait()


if __name__ == "__main__":
    main()
