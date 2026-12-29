# -*- coding: utf-8 -*-
"""
FShare 电脑互传客户端（Windows 原生版） v1.0
-------------------------------------------------
- 连接正在运行 FShare 服务端的电脑（局域网 IP / 外网域名均可）
- 多台电脑档案、局域网扫描、线路自动选择、密码错误就地重输
- 浏览 / 上传文件 / 上传整个文件夹 / 下载（文件夹递归）/ 新建 / 重命名 / 删除
- 拖拽文件或文件夹到窗口即可上传到当前目录，下载统一进指定文件夹
- 仅依赖 requests；tkinterdnd2 可选（没装时只是不能拖拽，按钮功能完整）

接口与手机端、网页端完全一致，服务端仍是 server/fshare.py（默认端口 8686）。
"""

import os
import sys
import io
import json
import re
import time
import socket
import threading
import traceback
import tempfile
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

import requests

# 拖拽是可选增强：缺失时降级为只能点按钮上传，不影响主功能
try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    DND_OK = True
except Exception:
    DND_OK = False

# 类型图标用 Pillow 现画（不依赖系统 emoji 字体，Treeview 里也不会变成单色方块）；
# 实在没有 Pillow 时降级为名称前的 emoji 符号。
try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk
    PIL_OK = True
except Exception:
    PIL_OK = False

# 与服务端 fshare.py 的扩展名分类保持一致；旧服务端不返回 kind 时本地兜底。
EXT_IMAGE = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif", "tif", "tiff", "avif", "svg"}
EXT_VIDEO = {"mp4", "mov", "m4v", "mkv", "avi", "3gp", "webm", "wmv", "flv", "ts"}
EXT_AUDIO = {"mp3", "wav", "flac", "aac", "m4a", "ogg", "ape", "amr", "wma"}
EXT_TEXT = {"txt", "md", "log", "ini", "conf", "cfg", "csv", "tsv", "json", "xml", "yml", "yaml"}
EXT_DOC = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "rtf", "wps", "et", "dps"}
EXT_ARCHIVE = {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso"}
EXT_CODE = {"py", "js", "ts", "java", "kt", "c", "cpp", "h", "go", "rs", "lua", "php",
            "html", "css", "sql", "sh", "bat", "cmd", "ps1", "vue", "json"}
EXT_APP = {"apk", "exe", "msi", "ipa", "dmg", "pkg"}

KIND_LABEL = {
    "dir": "文件夹", "image": "图片", "video": "视频", "audio": "音频",
    "text": "文本", "doc": "文档", "archive": "压缩包", "code": "代码",
    "app": "应用", "file": "文件",
}
# 图标底色 + 方块中间的单字（文件夹单独画形状）
KIND_STYLE = {
    "image": ("#34C759", "图"),
    "video": ("#FF3B30", "视"),
    "audio": ("#FF2D55", "音"),
    "text": ("#5AC8FA", "文"),
    "doc": ("#0A84FF", "档"),
    "archive": ("#AF52DE", "压"),
    "code": ("#64D2FF", "码"),
    "app": ("#FF9500", "装"),
    "file": ("#8E8E93", "件"),
}
# 无 Pillow 时的 emoji 兜底，与手机端 iconOf 对齐
KIND_EMOJI = {
    "dir": "📁", "image": "🖼", "video": "🎬", "audio": "🎵", "text": "📝",
    "doc": "📄", "archive": "🗜", "code": "📜", "app": "📦", "file": "📦",
}


def entry_kind(e):
    """优先用服务端 kind；缺失或为未知 file 时按扩展名再细分（安装包等）。"""
    if e.get("dir"):
        return "dir"
    kind = str(e.get("kind") or "").strip().lower()
    ext = str(e.get("ext") or "").strip().lower().lstrip(".")
    if not ext and "." in e.get("name", ""):
        ext = e["name"].rsplit(".", 1)[-1].lower()
    if ext in EXT_APP:
        return "app"
    if kind and kind not in ("file", ""):
        return kind
    if ext in EXT_IMAGE:
        return "image"
    if ext in EXT_VIDEO:
        return "video"
    if ext in EXT_AUDIO:
        return "audio"
    if ext in EXT_TEXT:
        return "text"
    if ext in EXT_DOC:
        return "doc"
    if ext in EXT_ARCHIVE:
        return "archive"
    if ext in EXT_CODE:
        return "code"
    return "file"

APP_TITLE = "FShare 电脑互传"
APP_VERSION = "1.6.0"
DEFAULT_PORT = 8686


# --------------------------------------------------------------------------- 路径/配置
def _writable_dir(d):
    try:
        tp = os.path.join(d, ".write_test.tmp")
        with open(tp, "w", encoding="utf-8") as f:
            f.write("1")
        os.remove(tp)
        return True
    except Exception:
        return False


def app_dir():
    """绿色版：配置放程序/exe 同目录；若装在 Program Files 等只读位置则回退到 APPDATA。"""
    if getattr(sys, "frozen", False):
        d = os.path.dirname(os.path.abspath(sys.executable))
    else:
        d = os.path.dirname(os.path.abspath(__file__))
    if _writable_dir(d):
        return d
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "FSharePC")
    os.makedirs(d, exist_ok=True)
    return d


CONFIG_PATH = os.path.join(app_dir(), "pc_config.json")
DEFAULT_DOWNLOAD_DIR = os.path.join(os.path.expanduser("~"), "Downloads", "FShare电脑互传")


def default_config():
    return {
        "profiles": [],
        "active_id": "",
        "download_dir": DEFAULT_DOWNLOAD_DIR,
        "share": 0,
        "geometry": "1020x700",
    }


def load_config():
    cfg = default_config()
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            data = json.load(f) or {}
        if isinstance(data, dict):
            cfg.update(data)
        if not isinstance(cfg.get("profiles"), list):
            cfg["profiles"] = []
    except Exception:
        pass
    if not cfg.get("download_dir"):
        cfg["download_dir"] = DEFAULT_DOWNLOAD_DIR
    return cfg


def save_config(cfg):
    try:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception:
        traceback.print_exc()


def new_id():
    return str(int(time.time() * 1000))[-9:]


# --------------------------------------------------------------------------- 工具函数
def human_size(n):
    try:
        n = float(n or 0)
    except Exception:
        return ""
    if n < 1024:
        return "%d B" % n
    units = ["KB", "MB", "GB", "TB"]
    v = n / 1024.0
    for u in units:
        if v < 1024 or u == units[-1]:
            return "%.1f %s" % (v, u)
        v /= 1024.0
    return "%.1f TB" % v


def fmt_time(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(ts)))
    except Exception:
        return ""


def join_rel(parent, name):
    parent = (parent or "").strip("/")
    return (parent + "/" + name) if parent else name


def unique_local_path(path):
    if not os.path.exists(path):
        return path
    d, name = os.path.split(path)
    stem, dot, ext = name.rpartition(".")
    if dot:
        base, ext = stem, "." + ext
    else:
        base, ext = name, ""
    i = 1
    while True:
        cand = os.path.join(d, "%s(%d)%s" % (base, i, ext))
        if not os.path.exists(cand):
            return cand
        i += 1


def normalize_base(raw):
    a = (raw or "").strip()
    if not a:
        return ""
    if not a.startswith("http://") and not a.startswith("https://"):
        a = "http://" + a
    try:
        u = urllib.parse.urlparse(a)
        host = u.hostname or ""
        if not host:
            return ""
        port = u.port or DEFAULT_PORT
        if ":" in host and not host.startswith("["):
            host = "[%s]" % host
        return "http://%s:%d" % (host, port)
    except Exception:
        return ""


def lan_prefixes():
    """枚举本机 IPv4，按 /24 推扫描前缀（家用最常见）。"""
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(("223.5.5.5", 53))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                ips.add(ip)
    except Exception:
        pass
    prefixes = []
    for ip in ips:
        parts = ip.split(".")
        if len(parts) == 4:
            pre = ".".join(parts[:3]) + "."
            if pre not in prefixes:
                prefixes.append(pre)
    return prefixes


# --------------------------------------------------------------------------- 接口客户端
class ApiError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg


class AuthError(ApiError):
    pass


class ProgressReader:
    """包装本地文件对象，让 requests 上传时能回报进度。"""

    def __init__(self, f, total, cb):
        self.f = f
        self.total = total
        self.sent = 0
        self.cb = cb

    def read(self, size=-1):
        b = self.f.read(size)
        if b:
            self.sent += len(b)
            try:
                self.cb(self.sent, self.total)
            except Exception:
                pass
        return b

    def __len__(self):
        return self.total


class Api:
    def __init__(self):
        self.base = ""
        self.token = ""
        self.s = requests.Session()
        self.timeout = 12

    def _headers(self):
        h = {}
        if self.token:
            h["X-Fshare-Token"] = self.token
        return h

    def _check(self, r):
        if r.status_code in (401, 403):
            msg = "需要密码或密码不正确"
            try:
                msg = (r.json() or {}).get("error", msg)
            except Exception:
                pass
            raise AuthError(r.status_code, msg)
        if r.status_code >= 400:
            msg = "服务器返回 %s" % r.status_code
            try:
                msg = (r.json() or {}).get("error", msg)
            except Exception:
                pass
            raise ApiError(r.status_code, msg)
        return r

    def ping(self, base, timeout=3):
        r = requests.get(normalize_base(base) + "/api/ping", timeout=timeout)
        if r.status_code != 200:
            raise ApiError(r.status_code, "ping 失败")
        return r.json()

    def login(self, base, pwd):
        self.base = normalize_base(base)
        self.token = ""
        r = requests.post(self.base + "/api/login", json={"password": pwd or ""},
                          timeout=self.timeout)
        self._check(r)
        data = r.json() or {}
        self.token = data.get("token") or ""
        self.s.headers.update(self._headers())
        return self.token

    def info(self):
        r = self.s.get(self.base + "/api/info", timeout=self.timeout)
        self._check(r)
        return r.json()

    def get_json(self, path, timeout=60):
        r = self.s.get(self.base + path, timeout=timeout)
        self._check(r)
        return r.json()

    def post_json(self, path, data=None, timeout=120):
        r = self.s.post(self.base + path, json=data or {}, timeout=timeout)
        self._check(r)
        return r.json()

    def list_dir(self, share, rel):
        r = self.s.get(self.base + "/api/list",
                       params={"share": share, "path": rel or ""}, timeout=self.timeout)
        self._check(r)
        return r.json()

    def thumb_bytes(self, share, rel):
        r = self.s.get(self.base + "/api/thumb",
                       params={"share": share, "path": rel or ""}, timeout=20)
        self._check(r)
        return r.content

    def mkdir(self, share, path, name):
        r = self.s.post(self.base + "/api/mkdir",
                        json={"share": share, "path": path or "", "name": name},
                        timeout=self.timeout)
        self._check(r)
        return r.json()

    def rename(self, share, path, name):
        r = self.s.post(self.base + "/api/rename",
                        json={"share": share, "path": path, "name": name},
                        timeout=self.timeout)
        self._check(r)
        return r.json()

    def delete(self, share, paths):
        r = self.s.post(self.base + "/api/delete",
                        json={"share": share, "paths": paths}, timeout=self.timeout)
        self._check(r)
        return r.json()

    def move_copy(self, share, paths, target_share, dest, action, conflict):
        r = self.s.post(self.base + "/api/move-copy", json={
            "share": share, "paths": paths, "target_share": target_share,
            "dest": dest or "", "action": action, "conflict": conflict,
        }, timeout=300)
        self._check(r)
        return r.json()

    def batch_rename_preview(self, share, paths, rule, conflict):
        r = self.s.post(self.base + "/api/batch-rename/preview", json={
            "share": share, "paths": paths, "rule": rule, "conflict": conflict,
        }, timeout=120)
        self._check(r)
        return r.json()

    def batch_rename_items(self, share, items, conflict):
        r = self.s.post(self.base + "/api/batch-rename", json={
            "share": share, "items": items, "conflict": conflict,
        }, timeout=300)
        self._check(r)
        return r.json()

    def batch_rename_rule(self, share, paths, rule, conflict):
        r = self.s.post(self.base + "/api/batch-rename", json={
            "share": share, "paths": paths, "rule": rule, "conflict": conflict,
        }, timeout=300)
        self._check(r)
        return r.json()

    def undo_batch_rename(self, share):
        r = self.s.post(self.base + "/api/batch-rename/undo",
                        json={"share": share}, timeout=120)
        self._check(r)
        return r.json()

    def create_share(self, share, path, password="", expire_days=7,
                     max_downloads=0, allow_zip=True, note=""):
        r = self.s.post(self.base + "/api/shares/create", json={
            "share": share, "path": path or "", "password": password,
            "expire_days": expire_days, "max_downloads": max_downloads,
            "allow_zip": allow_zip, "note": note,
        }, timeout=self.timeout)
        self._check(r)
        return (r.json() or {}).get("link") or {}

    def create_multi_share(self, share, paths, password="", expire_days=7,
                          max_downloads=0, allow_zip=True, note=""):
        r = self.s.post(self.base + "/api/shares/create-multi", json={
            "share": share, "paths": paths, "password": password,
            "expire_days": expire_days, "max_downloads": max_downloads,
            "allow_zip": allow_zip, "note": note,
        }, timeout=self.timeout)
        self._check(r)
        return (r.json() or {}).get("link") or {}

    def create_collect_share(self, share, path, password="", expire_days=7,
                            max_uploads=0, max_file_size=0, note=""):
        r = self.s.post(self.base + "/api/shares/create-collect", json={
            "share": share, "path": path or "", "password": password,
            "expire_days": expire_days, "max_uploads": max_uploads,
            "max_file_size": max_file_size, "note": note,
        }, timeout=self.timeout)
        self._check(r)
        return (r.json() or {}).get("link") or {}

    def upload(self, share, remote_dir, name, local_path, done_base=0, grand_total=0,
               progress=None):
        total = os.path.getsize(local_path)
        with open(local_path, "rb") as f:
            reader = ProgressReader(f, total, lambda sent, tot: progress and
                                    progress(done_base + sent, grand_total))
            with self.s.put(
                self.base + "/api/upload",
                params={"share": share, "path": remote_dir or "", "name": name,
                        "overwrite": "0"},
                data=reader,
                headers={"Content-Length": str(total), **self._headers()},
                timeout=max(60, int(total / (2 * 1024 * 1024)) + 60),
            ) as r:
                self._check(r)
                return r.json()

    def download(self, share, rel, dest_path, done_base=0, grand_total=0, progress=None):
        url = self.base + "/file"
        with self.s.get(url, params={"share": share, "path": rel, "dl": "1"},
                        stream=True, timeout=(15, 120)) as r:
            self._check(r)
            total = int(r.headers.get("Content-Length") or 0)
            tmp = dest_path + ".part"
            got = 0
            last_pct = -1
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 18):
                    if not chunk:
                        continue
                    f.write(chunk)
                    got += len(chunk)
                    if progress:
                        cur_total = total or 0
                        pct = int(got * 100 / cur_total) if cur_total else 0
                        if pct != last_pct or got == total:
                            last_pct = pct
                            progress(done_base + got, grand_total or (done_base + total))
            os.replace(tmp, dest_path)
        return dest_path


def scan_network(port=DEFAULT_PORT, timeout=0.6, max_workers=64, progress=None):
    """并发探测本网段所有主机的 FShare ping。返回 [{ip,name,need_password}]。"""
    prefixes = lan_prefixes()
    hosts = []
    for pre in prefixes:
        for i in range(1, 255):
            hosts.append("%s%d:%d" % (pre, i, port))
    found = []
    done = 0
    lock = threading.Lock()

    def one(addr):
        nonlocal done
        try:
            api = Api()
            info = api.ping(addr, timeout=timeout)
            if info.get("ok"):
                ip = addr.split(":")[0]
                with lock:
                    found.append({
                        "ip": ip,
                        "name": info.get("name") or ip,
                        "need_password": bool(info.get("need_password")),
                        "lan_ips": info.get("lan_ips") or [],
                    })
        except Exception:
            pass
        finally:
            with lock:
                done += 1
                if progress and done % 16 == 0:
                    progress(done, len(hosts))

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        list(ex.map(one, hosts))
    if progress:
        progress(len(hosts), len(hosts))
    found.sort(key=lambda x: socket.inet_aton(x["ip"]))
    return found


# --------------------------------------------------------------------------- 模态对话框
class ProfileDialog(tk.Toplevel):
    def __init__(self, master, profile=None):
        super().__init__(master)
        self.title("电脑信息")
        self.resizable(False, False)
        self.result = None
        p = profile or {}
        pad = {"padx": 12, "pady": 6}

        frm = ttk.Frame(self)
        frm.pack(fill="both", expand=True, padx=8, pady=10)

        self.vars = {}
        rows = [
            ("label", "备注名称", p.get("label", ""), "例如：家里台式机"),
            ("lan", "局域网地址", p.get("lan", ""), "例如：192.168.1.32:8686"),
            ("wan", "外网地址(可选)", p.get("wan", ""), "域名或公网地址，例如：fshare.xxx.cn"),
            ("pwd", "访问密码", p.get("pwd", ""), "电脑端没设密码就留空"),
        ]
        for i, (key, label, val, ph) in enumerate(rows):
            ttk.Label(frm, text=label).grid(row=i, column=0, sticky="w", **pad)
            var = tk.StringVar(value=val)
            ent = ttk.Entry(frm, textvariable=var, width=34)
            if key == "pwd":
                ent.config(show="•")
            ent.grid(row=i, column=1, sticky="we", **pad)
            self.vars[key] = var
            if key == "pwd":
                self.show_pwd = tk.BooleanVar(value=False)
                ttk.Checkbutton(frm, text="显示", variable=self.show_pwd,
                                command=lambda e=ent: e.config(
                                    show="" if self.show_pwd.get() else "•")
                                ).grid(row=i, column=2, padx=(0, 8))
            else:
                ttk.Label(frm, text=ph, foreground="#8a97a5").grid(
                    row=i + 4, column=1, sticky="w", padx=12)

        btns = ttk.Frame(frm)
        btns.grid(row=10, column=0, columnspan=3, pady=(12, 4))
        ttk.Button(btns, text="保存", command=self.on_ok).pack(side="left", padx=8)
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="left", padx=8)

        self.transient(master)
        self.grab_set()
        self.update_idletasks()
        self.geometry("+%d+%d" % (master.winfo_rootx() + 80, master.winfo_rooty() + 80))
        self.wait_window()

    def on_ok(self):
        label = self.vars["label"].get().strip()
        lan = self.vars["lan"].get().strip()
        wan = self.vars["wan"].get().strip()
        pwd = self.vars["pwd"].get()
        if not label:
            label = lan or wan or "未命名电脑"
        if not normalize_base(lan) and not normalize_base(wan):
            messagebox.showwarning("提示", "至少填写一个可用地址（IP:端口 或 域名）", parent=self)
            return
        self.result = {
            "id": new_id(),
            "label": label,
            "lan": lan,
            "wan": wan,
            "pwd": pwd,
            "route": "auto",
        }
        self.destroy()


class PasswordDialog(tk.Toplevel):
    def __init__(self, master, label, old_pwd="", on_submit=None):
        super().__init__(master)
        self.title("需要密码 · %s" % label)
        self.resizable(False, False)
        self.on_submit = on_submit
        frm = ttk.Frame(self)
        frm.pack(fill="both", expand=True, padx=18, pady=16)

        ttk.Label(frm, text="电脑端密码可能已修改，或保存的密码不正确。\n输入当前密码后会保存并自动重连。",
                  foreground="#5a6675", justify="left").pack(anchor="w")
        self.var = tk.StringVar(value=old_pwd or "")
        ent = ttk.Entry(frm, textvariable=self.var, width=32, show="•")
        ent.pack(fill="x", pady=(10, 4))
        ent.focus_set()
        ent.icursor("end")

        self.show_pwd = tk.BooleanVar(value=False)
        ttk.Checkbutton(frm, text="显示密码", variable=self.show_pwd,
                        command=lambda: ent.config(show="" if self.show_pwd.get() else "•")
                        ).pack(anchor="w")
        self.err = ttk.Label(frm, text="", foreground="#d33")
        self.err.pack(anchor="w", pady=(6, 0))

        btns = ttk.Frame(frm)
        btns.pack(pady=(12, 0))
        self.ok_btn = ttk.Button(btns, text="保存并重连", command=self.submit)
        self.ok_btn.pack(side="left", padx=8)
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="left", padx=8)
        ent.bind("<Return>", lambda e: self.submit())

        self.transient(master)
        self.grab_set()
        self.update_idletasks()
        self.geometry("+%d+%d" % (master.winfo_rootx() + 100, master.winfo_rooty() + 120))

    def submit(self):
        pwd = self.var.get()
        self.err.config(text="正在验证…")
        self.ok_btn.config(state="disabled")

        def work():
            try:
                if self.on_submit:
                    self.on_submit(pwd)
                self.after(0, self.destroy)
            except AuthError as e:
                self.after(0, lambda: (
                    self.err.config(text="密码不对，请重新输入" if e.code in (401, 403)
                                    else (e.msg or "连接失败")),
                    self.ok_btn.config(state="normal")))
            except Exception as e:
                self.after(0, lambda: (
                    self.err.config(text="连不上电脑：%s" % (e.msg if isinstance(e, ApiError) else e)),
                    self.ok_btn.config(state="normal")))

        threading.Thread(target=work, daemon=True).start()


# --------------------------------------------------------------------------- 主窗口
class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.api = Api()
        self.profiles = self.cfg["profiles"]
        self.active = None
        self.shares = []
        self.share_idx = int(self.cfg.get("share") or 0)
        self.rel = ""
        self.entries = []
        self.busy = False
        self.transfer_lock = threading.Lock()
        self.last_pct = -1
        self._icons = {}
        self._thumbs = {}
        self._thumb_seq = 0
        self._thumb_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="fshare-thumb")

        root.title("%s  v%s" % (APP_TITLE, APP_VERSION))
        root.geometry(self.cfg.get("geometry") or "1020x700")
        root.minsize(880, 580)

        self._build_style()
        self._build_ui()
        self._build_icons()
        self.refresh_profiles()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        if not DND_OK:
            self.set_status("提示：未安装 tkinterdnd2，拖拽上传不可用，可用“上传”按钮。")

    # ------------------------------------------------------------ 样式/布局
    def _build_style(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        base_font = ("Microsoft YaHei UI", 10)
        self.root.option_add("*Font", base_font)
        style.configure(".", font=base_font)
        style.configure("Treeview", rowheight=34, font=base_font)
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("Primary.TButton", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("Bar.TLabel", foreground="#5a6675")

    def _build_ui(self):
        pad = {"padx": 8, "pady": 5}

        # 顶部：电脑连接
        top = ttk.LabelFrame(self.root, text="电脑")
        top.pack(fill="x", padx=10, pady=(10, 6))

        row1 = ttk.Frame(top)
        row1.pack(fill="x", padx=8, pady=6)
        self.cb_profile = ttk.Combobox(row1, state="readonly", width=30)
        self.cb_profile.pack(side="left")
        self.cb_profile.bind("<<ComboboxSelected>>", lambda e: self.on_pick_profile())

        ttk.Button(row1, text="连接", style="Primary.TButton",
                   command=lambda: self.connect_selected()).pack(side="left", padx=(8, 4))
        ttk.Button(row1, text="切换线路", command=self.switch_route).pack(side="left", padx=4)
        ttk.Button(row1, text="局域网扫描", command=self.scan_lan).pack(side="left", padx=4)
        ttk.Button(row1, text="添加", command=self.add_profile).pack(side="left", padx=4)
        ttk.Button(row1, text="编辑", command=self.edit_profile).pack(side="left", padx=4)
        ttk.Button(row1, text="删除", command=self.del_profile).pack(side="left", padx=4)

        self.conn_var = tk.StringVar(value="未连接")
        ttk.Label(top, textvariable=self.conn_var, style="Bar.TLabel").pack(
            anchor="w", padx=10, pady=(0, 6))

        # 第二行：路径
        nav = ttk.Frame(self.root)
        nav.pack(fill="x", padx=10)
        ttk.Button(nav, text="上级", command=self.go_up).pack(side="left", padx=(0, 4))
        ttk.Button(nav, text="刷新", command=self.refresh).pack(side="left", padx=4)

        self.path_var = tk.StringVar()
        ent_path = ttk.Entry(nav, textvariable=self.path_var)
        ent_path.pack(side="left", fill="x", expand=True, padx=8)
        ent_path.bind("<Return>", lambda e: self.jump_path())
        ttk.Button(nav, text="转到", command=self.jump_path).pack(side="left")

        # 工具栏
        tools = ttk.Frame(self.root)
        tools.pack(fill="x", padx=10, pady=6)
        self.btn_upload_files = ttk.Button(tools, text="上传文件", command=self.upload_files)
        self.btn_upload_files.pack(side="left", padx=3)
        self.btn_upload_dir = ttk.Button(tools, text="上传文件夹", command=self.upload_folder)
        self.btn_upload_dir.pack(side="left", padx=3)
        self.btn_download = ttk.Button(tools, text="下载选中", style="Primary.TButton",
                                       command=self.download_selected)
        self.btn_download.pack(side="left", padx=3)
        ttk.Button(tools, text="压缩", command=self.compress_selected).pack(side="left", padx=3)
        ttk.Button(tools, text="解压", command=self.extract_selected).pack(side="left", padx=3)
        ttk.Button(tools, text="整理", command=self.organize_selected).pack(side="left", padx=3)
        ttk.Button(tools, text="改名", command=self.rename_selected_batch).pack(side="left", padx=3)
        ttk.Button(tools, text="分享", command=self.share_selected).pack(side="left", padx=3)
        ttk.Button(tools, text="收集到此目录", command=self.create_collect_current).pack(side="left", padx=3)
        ttk.Button(tools, text="新建文件夹", command=self.mkdir).pack(side="left", padx=3)
        ttk.Button(tools, text="重命名", command=self.rename).pack(side="left", padx=3)
        ttk.Button(tools, text="删除", command=self.delete).pack(side="left", padx=3)
        ttk.Button(tools, text="空间清理", command=self.open_storage_cleanup).pack(side="left", padx=3)
        ttk.Button(tools, text="日志/设备", command=self.open_security_center).pack(side="left", padx=3)
        ttk.Button(tools, text="下载目录", command=self.choose_download_dir).pack(
            side="right", padx=3)

        # 快捷位置条：桌面/下载/各盘符等共享，一行横排（对齐手机端 shareBar）
        self.share_wrap = ttk.Frame(self.root)
        self.share_wrap.pack(fill="x", padx=10, pady=(6, 0))
        self.share_canvas = tk.Canvas(self.share_wrap, height=38, borderwidth=0,
                                      highlightthickness=0, bg=self.root.cget("bg"))
        self.share_hsb = ttk.Scrollbar(self.share_wrap, orient="horizontal",
                                       command=self.share_canvas.xview)
        self.share_canvas.configure(xscrollcommand=self.share_hsb.set)
        self.share_canvas.pack(side="top", fill="x")
        self.share_inner = ttk.Frame(self.share_canvas)
        self._share_win = self.share_canvas.create_window(
            (0, 0), window=self.share_inner, anchor="nw")
        self.share_inner.bind("<Configure>", lambda e: self.share_canvas.configure(
            scrollregion=self.share_canvas.bbox("all")))
        self.share_canvas.bind("<Configure>", lambda e: self.share_canvas.itemconfigure(
            self._share_win, height=e.height))
        self.share_canvas.bind("<MouseWheel>", self._share_wheel)
        ttk.Label(self.share_inner, text="连接后在这里快速切换 桌面 / 下载 / 各盘符",
                  foreground="#98a2b3").pack(side="left", padx=2, pady=9)

        # 文件列表
        mid = ttk.Frame(self.root)
        mid.pack(fill="both", expand=True, padx=10, pady=(2, 6))
        cols = ("kind", "size", "mtime")
        self.tree = ttk.Treeview(mid, columns=cols, selectmode="extended")
        self.tree.heading("#0", text="名称")
        self.tree.heading("kind", text="类型")
        self.tree.heading("size", text="大小")
        self.tree.heading("mtime", text="修改时间")
        self.tree.column("#0", width=470, anchor="w")
        self.tree.column("kind", width=78, anchor="center", stretch=False)
        self.tree.column("size", width=105, anchor="e", stretch=False)
        self.tree.column("mtime", width=145, anchor="center", stretch=False)
        self.tree.tag_configure("dir", foreground="#1f6fe0")
        vsb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self.on_double_click)
        self.tree.bind("<Return>", self.on_double_click)

        if DND_OK:
            try:
                self.tree.drop_target_register(DND_FILES)
                self.tree.dnd_bind("<<Drop>>", self.on_drop)
            except Exception:
                pass

        # 底部进度/状态
        bottom = ttk.Frame(self.root)
        bottom.pack(fill="x", padx=10, pady=(0, 10))
        self.pb = ttk.Progressbar(bottom, mode="determinate", maximum=100)
        self.pb.pack(fill="x")
        self.status_var = tk.StringVar(value="就绪。先添加或扫描一台电脑并连接。")
        ttk.Label(bottom, textvariable=self.status_var, style="Bar.TLabel").pack(
            anchor="w", pady=(4, 0))

    # ------------------------------------------------------------ 线程/UI 辅助
    def ui(self, fn):
        self.root.after(0, fn)

    def set_status(self, text):
        self.status_var.set(text)

    def set_busy(self, busy, text=""):
        self.busy = busy
        if text:
            self.set_status(text)
        if busy:
            self.pb.config(mode="indeterminate")
            self.pb.start(12)
        else:
            self.pb.stop()
            self.pb.config(mode="determinate", value=0)

    def set_progress(self, done, total, text=None):
        if total and total > 0:
            pct = int(done * 100 / total)
            if pct != self.last_pct:
                self.last_pct = pct
                self.pb.config(mode="determinate", value=pct)
        if text:
            self.set_status(text)

    def run_thread(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def selected_entries(self):
        sel = set(self.tree.selection())
        return [e for e in self.entries if e["rel"] in sel]

    # ------------------------------------------------------------ 配置/档案
    def persist(self):
        self.cfg["profiles"] = self.profiles
        self.cfg["active_id"] = self.active["id"] if self.active else ""
        self.cfg["share"] = self.share_idx
        try:
            self.cfg["geometry"] = self.root.geometry()
        except Exception:
            pass
        save_config(self.cfg)

    def refresh_profiles(self):
        labels = [self._profile_text(p) for p in self.profiles]
        self.cb_profile["values"] = labels
        if self.active:
            for i, p in enumerate(self.profiles):
                if p["id"] == self.active["id"]:
                    self.cb_profile.current(i)
                    break
        elif self.profiles:
            aid = self.cfg.get("active_id")
            idx = 0
            for i, p in enumerate(self.profiles):
                if p["id"] == aid:
                    idx = i
                    break
            self.cb_profile.current(idx)
            self.active = self.profiles[idx]

    @staticmethod
    def _profile_text(p):
        addr = p.get("lan") or p.get("wan") or ""
        return "%s  (%s)" % (p.get("label") or "未命名", addr)

    def on_pick_profile(self):
        i = self.cb_profile.current()
        if 0 <= i < len(self.profiles):
            self.active = self.profiles[i]
            self.persist()

    def add_profile(self):
        dlg = ProfileDialog(self.root)
        if dlg.result:
            self.profiles.append(dlg.result)
            self.active = dlg.result
            self.persist()
            self.refresh_profiles()

    def edit_profile(self):
        p = self.current_profile()
        if not p:
            messagebox.showinfo("提示", "先选择一台电脑")
            return
        dlg = ProfileDialog(self.root, p)
        if dlg.result:
            dlg.result["id"] = p["id"]
            dlg.result["route"] = p.get("route", "auto")
            for i, x in enumerate(self.profiles):
                if x["id"] == p["id"]:
                    self.profiles[i] = dlg.result
                    break
            self.active = dlg.result
            self.persist()
            self.refresh_profiles()

    def del_profile(self):
        p = self.current_profile()
        if not p:
            return
        if not messagebox.askyesno("删除", "确定删除电脑「%s」？" % p.get("label")):
            return
        self.profiles = [x for x in self.profiles if x["id"] != p["id"]]
        if self.active and self.active["id"] == p["id"]:
            self.active = self.profiles[0] if self.profiles else None
        self.persist()
        self.refresh_profiles()

    def current_profile(self):
        if self.active:
            return self.active
        i = self.cb_profile.current()
        if 0 <= i < len(self.profiles):
            self.active = self.profiles[i]
            return self.active
        return None

    # ------------------------------------------------------------ 扫描
    def scan_lan(self):
        port = DEFAULT_PORT
        p = self.current_profile()
        if p:
            base = normalize_base(p.get("lan") or p.get("wan"))
            try:
                port = urllib.parse.urlparse(base).port or DEFAULT_PORT
            except Exception:
                pass
        self.set_busy(True, "正在扫描局域网（端口 %d）…" % port)

        def work():
            try:
                found = scan_network(port=port, progress=lambda d, t: self.ui(
                    lambda: self.set_status("扫描中 %d/%d" % (d, t))))
                self.ui(lambda: self.show_scan_result(found, port))
            except Exception as e:
                self.ui(lambda: (self.set_busy(False),
                                 messagebox.showerror("扫描失败", str(e))))

        self.run_thread(work)

    def show_scan_result(self, found, port):
        self.set_busy(False)
        if not found:
            self.set_status("未发现在线的 FShare 电脑，确认对方服务已启动且在同一网段。")
            messagebox.showinfo("扫描结果", "没有发现运行 FShare 的电脑。\n可改用“添加”手动输入 IP。")
            return
        win = tk.Toplevel(self.root)
        win.title("扫描到 %d 台电脑" % len(found))
        win.geometry("420x320")
        win.transient(self.root)
        ttk.Label(win, text="双击选择并填入地址：").pack(anchor="w", padx=12, pady=(10, 4))
        lb = tk.Listbox(win, font=("Microsoft YaHei UI", 10))
        lb.pack(fill="both", expand=True, padx=12)
        for it in found:
            lock = "需密码" if it["need_password"] else "无密码"
            lb.insert("end", "%s    %s    [%s]" % (it["ip"], it["name"], lock))

        def pick(_=None):
            sel = lb.curselection()
            if not sel:
                return
            it = found[sel[0]]
            win.destroy()
            p = self.current_profile()
            lan = "%s:%d" % (it["ip"], port)
            if p:
                p["lan"] = lan
                if not p.get("label") or p["label"].startswith("("):
                    p["label"] = it["name"]
                self.persist()
                self.refresh_profiles()
            else:
                np = {"id": new_id(), "label": it["name"], "lan": lan, "wan": "",
                       "pwd": "", "route": "auto"}
                self.profiles.append(np)
                self.active = np
                self.persist()
                self.refresh_profiles()
            self.connect_selected()

        lb.bind("<Double-Button-1>", pick)
        ttk.Button(win, text="连接选中", command=pick).pack(pady=10)

    # ------------------------------------------------------------ 连接
    def switch_route(self):
        p = self.current_profile()
        if not p:
            messagebox.showinfo("提示", "先添加一台电脑")
            return
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="自动选择（局域网优先）", command=lambda: self.connect(p, "auto"))
        if p.get("lan"):
            menu.add_command(label="强制走局域网", command=lambda: self.connect(p, "lan"))
        if p.get("wan"):
            menu.add_command(label="强制走外网", command=lambda: self.connect(p, "wan"))
        try:
            menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())
        finally:
            menu.grab_release()

    def connect_selected(self, force=""):
        p = self.current_profile()
        if not p:
            messagebox.showinfo("提示", "先添加或扫描一台电脑")
            return
        self.connect(p, force)

    def connect(self, p, force=""):
        if self.busy:
            return
        self.active = p
        self.persist()
        lan, wan = p.get("lan", ""), p.get("wan", "")
        route = force or p.get("route") or "auto"

        cands = []
        if route == "lan":
            cands.append((lan, "局域网"))
        elif route == "wan":
            cands.append((wan, "外网"))
        else:
            if lan:
                cands.append((lan, "局域网"))
            if wan:
                cands.append((wan, "外网"))
        cands = [(a, lb) for a, lb in cands if normalize_base(a)]
        if not cands:
            messagebox.showwarning("提示", "至少填写一个有效地址")
            return

        self.set_busy(True, "正在选择线路…")

        def work():
            last_err = "没有可用地址"
            base = label = srv_name = ""
            need_pwd = False
            for raw, lb in cands:
                b = normalize_base(raw)
                try:
                    timeout = 2 if lb == "局域网" else 8
                    info = self.api.ping(b, timeout=timeout)
                    if not info.get("ok"):
                        continue
                    base, label, srv_name = b, lb, info.get("name") or ""
                    need_pwd = bool(info.get("need_password"))
                    break
                except Exception as e:
                    last_err = "%s：%s" % (lb, e)
            if not base:
                raise ApiError(0, "连不上（%s）" % last_err)

            # 有密码就用保存密码换 token；没密码直接取信息
            if need_pwd or p.get("pwd"):
                self.api.login(base, p.get("pwd", ""))
            else:
                self.api.base = base
                self.api.token = ""
                self.api.s.headers.update({})
            try:
                info = self.api.info()
            except AuthError:
                raise
            self.ui(lambda: self.on_connected(p, label, srv_name, info))

        def err(e):
            if isinstance(e, AuthError):
                self.ui(lambda: self.ask_password(p))
            else:
                self.set_busy(False)
                self.conn_var.set("连接失败")
                self.set_status("连接失败：%s" % (e.msg if isinstance(e, ApiError) else e))

        self.run_thread(lambda: self._guard(work, err))

    def _guard(self, fn, err):
        try:
            fn()
        except Exception as e:
            traceback.print_exc()
            self.ui(lambda: err(e))

    def ask_password(self, p):
        self.set_busy(False)
        self.conn_var.set("需要密码")

        def submit(pwd):
            # 在后台线程里验证；失败抛 AuthError 由对话框保留
            base = self.api.base or normalize_base(p.get("lan") or p.get("wan"))
            self.api.login(base, pwd)
            p["pwd"] = pwd
            self.persist()
            info = self.api.info()
            self.ui(lambda: self.on_connected(p, p.get("route") or "auto",
                                              info.get("name") or "", info))

        PasswordDialog(self.root, p.get("label") or "电脑", p.get("pwd", ""), submit)

    def on_connected(self, p, label, srv_name, info):
        self.set_busy(False)
        self.shares = info.get("shares") or []
        if self.share_idx >= len(self.shares):
            self.share_idx = 0
        self.build_share_bar()
        self.conn_var.set("已连接：%s · %s · %s" % (
            p.get("label"), label, srv_name or self.api.base))
        self.set_status("已连接，正在读取目录…")
        self.rel = ""
        self.persist()
        self.load_dir("")

    # ------------------------------------------------------------ 快捷位置条
    def _share_wheel(self, event):
        try:
            self.share_canvas.xview_scroll(int(-event.delta / 120), "units")
        except Exception:
            pass

    def _update_share_scroll(self):
        try:
            inner_w = self.share_inner.winfo_reqwidth()
            canvas_w = self.share_canvas.winfo_width()
            if inner_w > canvas_w + 4:
                if not self.share_hsb.winfo_ismapped():
                    self.share_hsb.pack(side="bottom", fill="x")
            elif self.share_hsb.winfo_ismapped():
                self.share_hsb.pack_forget()
        except Exception:
            pass

    def build_share_bar(self):
        for w in self.share_inner.winfo_children():
            w.destroy()
        self.share_chips = []
        if not self.shares:
            ttk.Label(self.share_inner,
                      text="连接后在这里快速切换 桌面 / 下载 / 各盘符",
                      foreground="#98a2b3").pack(side="left", padx=2, pady=9)
            self.root.after(60, self._update_share_scroll)
            return
        for i, s in enumerate(self.shares):
            name = str(s.get("name") or ("共享%d" % i))
            active = (i == self.share_idx)
            bg = "#1f6fe0" if active else "#eef1f6"
            fg = "#ffffff" if active else "#33405c"
            lb = tk.Label(
                self.share_inner, text=name, bg=bg, fg=fg, cursor="hand2",
                font=("Microsoft YaHei UI", 10, "bold" if active else "normal"),
                padx=14, pady=5)
            lb.pack(side="left", padx=(0, 8), pady=3)
            lb.bind("<Button-1>", lambda e, idx=i: self.select_share(idx))
            lb.bind("<MouseWheel>", self._share_wheel)
            if not active:
                lb.bind("<Enter>", lambda e, w=lb: w.configure(bg="#dfe6f0"))
                lb.bind("<Leave>", lambda e, w=lb: w.configure(bg="#eef1f6"))
            self.share_chips.append(lb)
        self.root.after(60, self._update_share_scroll)

    def select_share(self, i):
        if not (0 <= i < len(self.shares)):
            return
        # 已在该共享且就在根目录：不重复刷新
        if i == self.share_idx and not self.rel:
            return
        self.share_idx = i
        self.rel = ""
        self.persist()
        self.build_share_bar()
        self.load_dir("")

    # ------------------------------------------------------------ 目录浏览

    def refresh(self):
        if not self.api.base:
            return
        self.load_dir(self.rel)

    def go_up(self):
        if not self.rel:
            return
        parent = self.rel.rsplit("/", 1)[0] if "/" in self.rel else ""
        self.load_dir(parent)

    def jump_path(self):
        rel = self.path_var.get().strip().strip("/")
        self.load_dir(rel)

    def on_double_click(self, _=None):
        es = self.selected_entries()
        if len(es) == 1 and es[0]["dir"]:
            self.load_dir(es[0]["rel"])
        elif len(es) == 1 and not es[0]["dir"]:
            self.preview_selected(es[0])

    def load_dir(self, rel):
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return
        self.set_busy(True, "读取目录…")

        def work():
            try:
                data = self.api.list_dir(self.share_idx, rel)
                self.ui(lambda: self.render_dir(data))
            except AuthError:
                self.ui(lambda: (self.set_busy(False),
                                 self.active and self.ask_password(self.active)))
            except Exception as e:
                self.ui(lambda: (self.set_busy(False),
                                 self.set_status("读取失败：%s" %
                                                 (e.msg if isinstance(e, ApiError) else e))))

        self.run_thread(work)

    # ------------------------------------------------------------ 类型图标
    def _build_icons(self):
        if not PIL_OK:
            return
        try:
            font = None
            for fp in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf",
                       r"C:\Windows\Fonts\segoeui.ttf"):
                if os.path.exists(fp):
                    font = ImageFont.truetype(fp, 11)
                    break
            if font is None:
                font = ImageFont.load_default()
            for kind in list(KIND_STYLE.keys()) + ["dir"]:
                self._icons[kind] = self._draw_icon(kind, font)
        except Exception:
            traceback.print_exc()
            self._icons = {}

    def _draw_icon(self, kind, font):
        s = 20
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        if kind == "dir":
            # 经典黄色文件夹：后片 + 标签耳 + 浅色前片
            d.rounded_rectangle([2, 5, 18, 17], radius=2, fill="#E8A317")
            d.rounded_rectangle([2, 4, 9, 8], radius=2, fill="#E8A317")
            d.rectangle([2, 7, 9, 9], fill="#E8A317")
            d.rounded_rectangle([2, 9, 18, 17], radius=2, fill="#FFCE54")
        else:
            color, ch = KIND_STYLE.get(kind, KIND_STYLE["file"])
            d.rounded_rectangle([2, 2, 18, 18], radius=4, fill=color)
            try:
                box = d.textbbox((0, 0), ch, font=font)
                w, h = box[2] - box[0], box[3] - box[1]
                d.text(((s - w) / 2 - box[0], (s - h) / 2 - box[1] - 1),
                       ch, fill="white", font=font)
            except Exception:
                d.text((7, 4), "?", fill="white", font=font)
        return ImageTk.PhotoImage(img)

    def _icon(self, kind):
        return self._icons.get(kind) or self._icons.get("file")

    def _thumb_key(self, e):
        return "%s|%s|%s|%s|%s" % (
            self.api.base or "", self.share_idx, e.get("rel") or "",
            e.get("mtime") or 0, e.get("size") or 0)

    def _schedule_thumb(self, e, gen):
        if not PIL_OK or not self.api.base or entry_kind(e) != "image":
            return
        iid = e.get("rel") or ""
        key = self._thumb_key(e)
        cached = self._thumbs.get(key)
        if cached is not None:
            try:
                if self.tree.exists(iid):
                    self.tree.item(iid, image=cached)
            except Exception:
                pass
            return

        def work():
            try:
                raw = self.api.thumb_bytes(self.share_idx, iid)
                im = Image.open(io.BytesIO(raw))
                im.load()
                im = ImageOps.exif_transpose(im)
                im.thumbnail((28, 28), Image.LANCZOS)
                if im.mode not in ("RGBA", "RGB"):
                    im = im.convert("RGBA")
                self.ui(lambda: self._apply_thumb(gen, iid, key, im))
            except Exception:
                # 缩略图失败时保留类型图标，不影响文件列表操作。
                pass

        self._thumb_pool.submit(work)

    def _apply_thumb(self, gen, iid, key, im):
        if gen != self._thumb_seq:
            return
        current = next((x for x in self.entries if x.get("rel") == iid), None)
        if current is None or self._thumb_key(current) != key or not self.tree.exists(iid):
            return
        try:
            photo = ImageTk.PhotoImage(im)
        except Exception:
            return
        self._thumbs[key] = photo
        # Treeview 只保留可见行的 PhotoImage 引用；缓存上限防止长时间浏览占内存。
        if len(self._thumbs) > 500:
            for old_key in list(self._thumbs.keys())[:100]:
                self._thumbs.pop(old_key, None)
        try:
            self.tree.item(iid, image=photo)
        except Exception:
            pass

    def render_dir(self, data):
        self.set_busy(False)
        self.rel = data.get("path") or ""
        self.entries = data.get("entries") or []
        self.path_var.set("/" + self.rel)
        self._thumb_seq += 1
        thumb_gen = self._thumb_seq
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for e in self.entries:
            kind = entry_kind(e)
            is_dir = kind == "dir"
            label = KIND_LABEL.get(kind, "文件")
            photo = self._icon(kind) if PIL_OK else None
            if photo is not None:
                text = e["name"]
                image = photo
            else:
                text = KIND_EMOJI.get(kind, "📦") + " " + e["name"]
                image = ""
            self.tree.insert(
                "", "end", iid=e["rel"], text=text, image=image,
                values=(label, "" if is_dir else human_size(e.get("size")),
                        fmt_time(e.get("mtime"))),
                tags=("dir",) if is_dir else ())
            if kind == "image":
                self._schedule_thumb(e, thumb_gen)
        n_dir = sum(1 for e in self.entries if e.get("dir"))
        type_cnt = {}
        for e in self.entries:
            if not e.get("dir"):
                k = KIND_LABEL.get(entry_kind(e), "文件")
                type_cnt[k] = type_cnt.get(k, 0) + 1
        extra = "，".join("%s %d" % (k, v) for k, v in
                          sorted(type_cnt.items(), key=lambda x: -x[1])[:4])
        self.set_status("%d 个文件夹，%d 个文件%s" % (
            n_dir, len(self.entries) - n_dir, ("（" + extra + "）") if extra else ""))

    # ------------------------------------------------------------ 上传
    def on_drop(self, event):
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return
        try:
            paths = list(self.root.tk.splitlist(event.data))
        except Exception:
            paths = [event.data]
        paths = [p for p in paths if p and os.path.exists(p)]
        if paths:
            self.start_upload(paths)

    def upload_files(self):
        if not self._can_write():
            return
        paths = filedialog.askopenfilenames(title="选择要上传的文件（可多选）")
        if paths:
            self.start_upload(list(paths))

    def upload_folder(self):
        if not self._can_write():
            return
        d = filedialog.askdirectory(title="选择要上传的文件夹")
        if d:
            self.start_upload([d])

    def _can_write(self):
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return False
        if self.busy:
            messagebox.showinfo("提示", "当前有传输任务，请等待完成")
            return False
        return True

    def start_upload(self, local_paths):
        if not self.transfer_lock.acquire(blocking=False):
            messagebox.showinfo("提示", "已有传输任务进行中")
            return
        self.last_pct = -1
        self.pb.config(mode="determinate", value=0)

        def work():
            try:
                total = 0
                files = []  # (本地文件, 远端目录rel, 文件名)
                for lp in local_paths:
                    if os.path.isfile(lp):
                        total += os.path.getsize(lp)
                        files.append((lp, self.rel, os.path.basename(lp)))
                    elif os.path.isdir(lp):
                        root_name = os.path.basename(lp.rstrip("\\/"))
                        for r, dirs, fnames in os.walk(lp):
                            for fn in fnames:
                                full = os.path.join(r, fn)
                                rel_dir = os.path.relpath(r, lp)
                                remote_sub = root_name if rel_dir == "." else \
                                    root_name + "/" + rel_dir.replace(os.sep, "/")
                                total += os.path.getsize(full)
                                files.append((full, join_rel(self.rel, remote_sub), fn))
                done = 0
                ensured = set()
                for idx, (full, remote_dir, name) in enumerate(files, 1):
                    self._ensure_remote_dirs(remote_dir, ensured)
                    size = os.path.getsize(full)
                    self.ui(lambda i=idx, n=len(files), nm=name: self.set_status(
                        "上传 %d/%d：%s" % (i, n, nm)))
                    self.api.upload(
                        self.share_idx, remote_dir, name, full,
                        done_base=done, grand_total=total,
                        progress=lambda d, t: self.ui(lambda: self.set_progress(d, t)))
                    done += size
                self.ui(lambda: (self.set_progress(total, total),
                                 self.set_status("上传完成，共 %d 个文件" % len(files)),
                                 self.load_dir(self.rel)))
            except AuthError:
                self.ui(lambda: self.ask_password(self.active))
            except Exception as e:
                self.ui(lambda: messagebox.showerror(
                    "上传失败", e.msg if isinstance(e, ApiError) else str(e)))
                self.ui(lambda: self.set_status("上传中断"))
            finally:
                self.transfer_lock.release()
                self.ui(lambda: self.pb.config(value=0))

        self.run_thread(work)

    def _ensure_remote_dirs(self, remote_rel, ensured):
        """逐级创建远端目录（已存在则忽略 409）。"""
        remote_rel = (remote_rel or "").strip("/")
        if not remote_rel or remote_rel in ensured:
            return
        parts = remote_rel.split("/")
        cur = ""
        for part in parts:
            parent = cur
            cur = join_rel(cur, part)
            if cur in ensured:
                continue
            try:
                self.api.mkdir(self.share_idx, parent, part)
            except ApiError as e:
                if e.code not in (409,):
                    raise
            ensured.add(cur)

    # ------------------------------------------------------------ 下载
    def choose_download_dir(self):
        d = filedialog.askdirectory(title="选择下载保存目录",
                                    initialdir=self.cfg.get("download_dir"))
        if d:
            self.cfg["download_dir"] = d
            self.persist()
            messagebox.showinfo("下载目录", "之后下载的文件都保存到：\n" + d)

    def preview_selected(self, e):
        """双击/回车只做临时预览：下载到系统临时目录后调用本机关联程序打开。"""
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return
        if self.busy:
            messagebox.showinfo("提示", "当前有传输任务，请等待完成")
            return
        if not self.transfer_lock.acquire(blocking=False):
            messagebox.showinfo("提示", "已有传输任务进行中")
            return

        preview_dir = os.path.join(tempfile.gettempdir(), "FShare预览")
        os.makedirs(preview_dir, exist_ok=True)
        safe_name = os.path.basename(e.get("name") or "file").replace("/", "_").replace("\\", "_")
        target = os.path.join(preview_dir, "%d_%s" % (int(time.time() * 1000), safe_name))
        total = e.get("size") or 0
        self.last_pct = -1
        self.set_status("正在打开：%s" % e.get("name"))

        def work():
            try:
                self.api.download(
                    self.share_idx, e["rel"], target,
                    done_base=0, grand_total=total,
                    progress=lambda d, t: self.ui(lambda: self.set_progress(d, t)))
                self.ui(lambda: (
                    self.set_progress(total, total),
                    self.set_status("临时预览：%s" % e.get("name")),
                    os.startfile(target)
                ))
            except AuthError:
                self.ui(lambda: self.ask_password(self.active))
            except Exception as ex:
                self.ui(lambda: messagebox.showerror(
                    "打开失败", ex.msg if isinstance(ex, ApiError) else str(ex)))
                self.ui(lambda: self.set_status("打开失败"))
            finally:
                self.transfer_lock.release()
                self.ui(lambda: self.pb.config(value=0))

        self.run_thread(work)

    def download_selected(self):
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return
        if self.busy:
            messagebox.showinfo("提示", "当前有传输任务，请等待完成")
            return
        es = self.selected_entries()
        if not es:
            messagebox.showinfo("提示", "先在列表里选择要下载的文件或文件夹")
            return
        if not self.transfer_lock.acquire(blocking=False):
            messagebox.showinfo("提示", "已有传输任务进行中")
            return
        dl_dir = self.cfg.get("download_dir") or DEFAULT_DOWNLOAD_DIR
        os.makedirs(dl_dir, exist_ok=True)
        self.last_pct = -1

        def work():
            try:
                # 展开成文件清单：文件夹递归
                tasks = []  # (远端rel, 大小, 本地目标)
                total = 0
                for e in es:
                    if e["dir"]:
                        root_local = os.path.join(dl_dir, e["name"])
                        files = self._collect_remote_files(e["rel"])
                        for rel, size in files:
                            sub = os.path.relpath(rel, e["rel"]).replace("/", os.sep)
                            target = os.path.join(root_local, sub)
                            tasks.append((rel, size, target))
                            total += size
                    else:
                        target = unique_local_path(os.path.join(dl_dir, e["name"]))
                        tasks.append((e["rel"], e.get("size") or 0, target))
                        total += e.get("size") or 0
                done = 0
                for i, (rel, size, target) in enumerate(tasks, 1):
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    self.ui(lambda i=i, n=len(tasks), nm=os.path.basename(rel):
                            self.set_status("下载 %d/%d：%s" % (i, n, nm)))
                    self.api.download(
                        self.share_idx, rel, target,
                        done_base=done, grand_total=total,
                        progress=lambda d, t: self.ui(lambda: self.set_progress(d, t)))
                    done += size
                self.ui(lambda: (self.set_progress(total, total),
                                 self.set_status("下载完成：%s" % dl_dir)))
                if messagebox.askyesno("下载完成", "已保存到：\n%s\n\n是否打开该文件夹？" % dl_dir):
                    os.startfile(dl_dir)
            except AuthError:
                self.ui(lambda: self.ask_password(self.active))
            except Exception as e:
                self.ui(lambda: messagebox.showerror(
                    "下载失败", e.msg if isinstance(e, ApiError) else str(e)))
                self.ui(lambda: self.set_status("下载中断"))
            finally:
                self.transfer_lock.release()
                self.ui(lambda: self.pb.config(value=0))

        self.run_thread(work)

    def _collect_remote_files(self, rel_dir):
        """递归列出远端文件夹内所有文件，返回 [(rel,size)]。"""
        out = []
        data = self.api.list_dir(self.share_idx, rel_dir)
        for e in data.get("entries") or []:
            if e["dir"]:
                out.extend(self._collect_remote_files(e["rel"]))
            else:
                out.append((e["rel"], e.get("size") or 0))
        return out

    # ------------------------------------------------------------ 增删改
    def mkdir(self):
        if not self.api.base:
            return
        name = simpledialog.askstring("新建文件夹", "文件夹名称：", parent=self.root)
        if not name:
            return
        self.run_write(lambda: self.api.mkdir(self.share_idx, self.rel, name.strip()),
                       "文件夹已创建")

    def rename(self):
        es = self.selected_entries()
        if len(es) != 1:
            messagebox.showinfo("提示", "选择一个要重命名的项目")
            return
        e = es[0]
        name = simpledialog.askstring("重命名", "新名称：", initialvalue=e["name"],
                                      parent=self.root)
        if not name or name.strip() == e["name"]:
            return
        self.run_write(lambda: self.api.rename(self.share_idx, e["rel"], name.strip()),
                       "已重命名")

    def delete(self):
        es = self.selected_entries()
        if not es:
            return
        names = "、".join(e["name"] for e in es[:5])
        if len(es) > 5:
            names += " 等 %d 项" % len(es)
        if not messagebox.askyesno("删除确认", "确定删除 %s ？\n文件夹会整体删除，不可恢复。" % names):
            return
        paths = [e["rel"] for e in es]
        self.run_write(lambda: self.api.delete(self.share_idx, paths), "已删除")

    def ask_option(self, title, message, options):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        win.resizable(False, False)
        value = {"v": None}
        ttk.Label(win, text=message, justify="left").pack(padx=18, pady=(16, 10), anchor="w")
        box = ttk.Frame(win)
        box.pack(padx=14, pady=(0, 14), fill="x")

        def choose(v):
            value["v"] = v
            win.destroy()

        for i, (label, val) in enumerate(options):
            ttk.Button(box, text=label, command=lambda v=val: choose(v)).grid(
                row=i // 2, column=i % 2, sticky="ew", padx=4, pady=4)
        for c in range(2):
            box.columnconfigure(c, weight=1)
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        win.grab_set()
        self.root.wait_window(win)
        return value["v"]

    def ask_remote_folder(self, title):
        if not self.shares:
            messagebox.showinfo("提示", "还没有读取到共享目录")
            return None
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        win.geometry("560x430")
        win.grab_set()
        state = {"si": self.share_idx, "path": self.rel or ""}
        result = {"v": None}

        top = ttk.Frame(win)
        top.pack(fill="x", padx=10, pady=8)
        ttk.Label(top, text="共享：").pack(side="left")
        names = [str(s.get("name") or ("共享%d" % i)) for i, s in enumerate(self.shares)]
        cb = ttk.Combobox(top, values=names, state="readonly", width=18)
        cb.current(state["si"])
        cb.pack(side="left", padx=4)
        path_var = tk.StringVar()
        ttk.Label(win, textvariable=path_var, foreground="#5b6675").pack(
            anchor="w", padx=12)

        mid = ttk.Frame(win)
        mid.pack(fill="both", expand=True, padx=10, pady=8)
        lb = tk.Listbox(mid, activestyle="dotbox")
        sb = ttk.Scrollbar(mid, orient="vertical", command=lb.yview)
        lb.configure(yscrollcommand=sb.set)
        lb.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        dirs = []

        def render():
            si = state["si"]
            path = state["path"]
            sname = names[si] if 0 <= si < len(names) else ""
            path_var.set(sname + ("\\" + path.replace("/", "\\") if path else ""))
            lb.delete(0, "end")
            dirs.clear()
            if path:
                lb.insert("end", "⬆ 上一级")
            try:
                data = self.api.list_dir(si, path)
            except Exception as e:
                lb.insert("end", "读取失败：%s" % (e.msg if isinstance(e, ApiError) else e))
                return
            for e in data.get("entries") or []:
                if e.get("dir"):
                    dirs.append(e)
                    lb.insert("end", "📁 " + e.get("name", ""))

        def go_up():
            p = state["path"]
            state["path"] = p[:p.rfind("/")] if "/" in p else ""
            render()

        def enter_dir(_=None):
            sel = lb.curselection()
            if not sel:
                return
            idx = sel[0]
            if state["path"] and idx == 0:
                go_up()
                return
            dir_idx = idx - (1 if state["path"] else 0)
            if 0 <= dir_idx < len(dirs):
                state["path"] = dirs[dir_idx].get("rel") or ""
                render()

        def mkdir_here():
            name = simpledialog.askstring("新建文件夹", "文件夹名称：", parent=win)
            if not name:
                return
            name = name.strip()
            if not name:
                return
            try:
                self.api.mkdir(state["si"], state["path"], name)
            except Exception as e:
                msg = e.msg if isinstance(e, ApiError) else str(e)
                messagebox.showerror("创建失败", msg, parent=win)
                return
            base = state["path"].strip("/")
            state["path"] = (base + "/" if base else "") + name
            render()

        def choose():
            result["v"] = (state["si"], state["path"])
            win.destroy()

        cb.bind("<<ComboboxSelected>>", lambda _: (
            state.update(si=cb.current(), path=""), render()))
        lb.bind("<Double-Button-1>", enter_dir)
        btns = ttk.Frame(win)
        btns.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(btns, text="上一级", command=go_up).pack(side="left")
        ttk.Button(btns, text="新建文件夹", command=mkdir_here).pack(side="left", padx=6)
        ttk.Button(btns, text="取消", command=win.destroy).pack(side="right", padx=4)
        ttk.Button(btns, text="选择当前文件夹", style="Primary.TButton",
                   command=choose).pack(side="right")
        render()
        self.root.wait_window(win)
        return result["v"]

    def ask_share_form(self, mode, title):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        win.resizable(False, False)
        win.grab_set()
        result = {}
        pwd = tk.StringVar()
        days = tk.StringVar(value="7 天")
        max_dl = tk.StringVar(value="0")
        max_up = tk.StringVar(value="0")
        max_size = tk.StringVar(value="0")
        allow_zip = tk.BooleanVar(value=True)
        note = tk.StringVar()

        def add_row(label, widget):
            f = ttk.Frame(win)
            f.pack(fill="x", padx=16, pady=5)
            ttk.Label(f, text=label, width=20, anchor="w").pack(side="left")
            widget(f)

        add_row("提取码（可空）", lambda p: ttk.Entry(p, textvariable=pwd, width=30).pack(side="left"))
        add_row("有效期", lambda p: ttk.Combobox(
            p, textvariable=days, state="readonly", width=28,
            values=["1 天", "7 天", "30 天", "90 天", "永久"]).pack(side="left"))
        if mode == "collect":
            add_row("最多文件数（0不限）", lambda p: ttk.Entry(p, textvariable=max_up, width=30).pack(side="left"))
            add_row("单文件上限 MB（0不限）", lambda p: ttk.Entry(p, textvariable=max_size, width=30).pack(side="left"))
        else:
            add_row("最大下载次数（0不限）", lambda p: ttk.Entry(p, textvariable=max_dl, width=30).pack(side="left"))
            ttk.Checkbutton(win, text="允许一键打包 ZIP", variable=allow_zip).pack(
                anchor="w", padx=18, pady=4)
        add_row("备注（仅自己可见）", lambda p: ttk.Entry(p, textvariable=note, width=30).pack(side="left"))

        def submit():
            day_map = {"1 天": 1, "7 天": 7, "30 天": 30, "90 天": 90, "永久": 0}
            try:
                result.update({
                    "password": pwd.get().strip(),
                    "expire_days": day_map.get(days.get(), 7),
                    "note": note.get().strip(),
                })
                if mode == "collect":
                    result["max_uploads"] = max(0, int(max_up.get() or 0))
                    result["max_file_size"] = max(0, int(max_size.get() or 0))
                else:
                    result["max_downloads"] = max(0, int(max_dl.get() or 0))
                    result["allow_zip"] = bool(allow_zip.get())
                win.destroy()
            except ValueError:
                messagebox.showerror("参数错误", "次数和大小必须是整数", parent=win)

        btns = ttk.Frame(win)
        btns.pack(fill="x", padx=16, pady=14)
        ttk.Button(btns, text="取消", command=win.destroy).pack(side="right", padx=4)
        ttk.Button(btns, text="创建链接", style="Primary.TButton", command=submit).pack(side="right")
        self.root.wait_window(win)
        return result if result else None

    def show_created_link(self, link):
        url = self.api.base.rstrip("/") + "/s/" + str(link.get("id") or "")
        if messagebox.askyesno("链接已创建", url + "\n\n是否复制链接？"):
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self.set_status("分享链接已复制")

    def open_storage_cleanup(self):
        win = tk.Toplevel(self.root)
        win.title("空间清理 / 重复文件")
        win.geometry("820x620")
        win.transient(self.root)
        info = ttk.Label(win, text="正在扫描…", padding=12)
        info.pack(fill="x")
        frame = ttk.Frame(win, padding=(12, 0))
        frame.pack(fill="both", expand=True)
        lb = tk.Listbox(frame, selectmode=tk.EXTENDED)
        sb = ttk.Scrollbar(frame, orient="vertical", command=lb.yview)
        lb.configure(yscrollcommand=sb.set)
        lb.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        paths = []

        def delete_selected():
            idxs = list(lb.curselection())
            selected = [paths[i] for i in idxs if i < len(paths)]
            if not selected:
                messagebox.showinfo("提示", "请先选择文件", parent=win)
                return
            if not messagebox.askyesno("确认", "将选中的 %d 项移入回收站？" % len(selected), parent=win):
                return

            def work():
                try:
                    self.api.delete(self.share_idx, selected)
                    self.ui(lambda: (messagebox.showinfo("完成", "已移入回收站", parent=win), win.destroy(), self.refresh()))
                except Exception as e:
                    msg = e.msg if isinstance(e, ApiError) else str(e)
                    self.ui(lambda: messagebox.showerror("删除失败", msg, parent=win))
            self.run_thread(work)

        btns = ttk.Frame(win, padding=12)
        btns.pack(fill="x")
        ttk.Button(btns, text="删除选中到回收站", command=delete_selected).pack(side="left")
        ttk.Button(btns, text="关闭", command=win.destroy).pack(side="right")

        def work():
            try:
                d = self.api.get_json(
                    "/api/storage/overview?share=%s&top=30&dup_limit=80" % self.share_idx,
                    timeout=300)
                def fill():
                    disk = d.get("disk") or {}
                    info.config(text="可用 %s / 共 %s；统计 %s，%s 个文件；重复可省 %s" % (
                        human_size(disk.get("free") or 0), human_size(disk.get("total") or 0),
                        human_size(d.get("total_size") or 0), d.get("total_files") or 0,
                        human_size(d.get("duplicate_waste") or 0)))
                    rows = []
                    for g in d.get("duplicates") or []:
                        for f in g.get("files") or []:
                            rows.append(("重复 %s  " % human_size(f.get("size") or 0)) + f.get("path", ""))
                            paths.append(f.get("path", ""))
                    for f in (d.get("largest") or [])[:30]:
                        rows.append(("大文件 %s  " % human_size(f.get("size") or 0)) + f.get("path", ""))
                        paths.append(f.get("path", ""))
                    lb.delete(0, "end")
                    for row in rows:
                        lb.insert("end", row)
                    if not rows:
                        lb.insert("end", "没有发现重复文件或大文件")
                self.ui(fill)
            except Exception as e:
                msg = e.msg if isinstance(e, ApiError) else str(e)
                self.ui(lambda: info.config(text="扫描失败：" + msg))
        self.run_thread(work)

    def open_security_center(self):
        win = tk.Toplevel(self.root)
        win.title("操作日志 / 登录设备")
        win.geometry("820x620")
        win.transient(self.root)
        txt = tk.Text(win, wrap="word")
        sb = ttk.Scrollbar(win, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set, state="disabled")
        txt.pack(side="top", fill="both", expand=True, padx=12, pady=(12, 0))
        sb.pack(side="right", fill="y")

        def append(text):
            txt.config(state="normal")
            txt.insert("end", text + "\n")
            txt.config(state="disabled")

        def load():
            def work():
                try:
                    ds = self.api.get_json("/api/auth/devices")
                    ls = self.api.get_json("/api/logs?limit=100")
                    def fill():
                        txt.config(state="normal"); txt.delete("1.0", "end"); txt.config(state="disabled")
                        append("登录设备：")
                        for d in ds.get("devices") or []:
                            append("- %s %s %s" % (d.get("device_name"), d.get("ip"), "（当前）" if d.get("current") else ""))
                        if not ds.get("devices"):
                            append("无独立会话")
                        append("\n最近操作：")
                        for l in ls.get("logs") or []:
                            append("%s  %s  %s" % (l.get("time"), l.get("action"), l.get("ip")))
                    self.ui(fill)
                except Exception as e:
                    msg = e.msg if isinstance(e, ApiError) else str(e)
                    self.ui(lambda: append("读取失败：" + msg))
            self.run_thread(work)

        def revoke_all():
            if not messagebox.askyesno("确认", "所有登录将失效，需要重新输入密码。", parent=win):
                return
            def work():
                try:
                    r = self.api.post_json("/api/auth/revoke-all", {})
                    token = r.get("token") or ""
                    if token:
                        self.api.token = token
                        self.api.s.headers.update(self.api._headers())
                    self.ui(lambda: messagebox.showinfo("完成", "已失效所有登录", parent=win))
                except Exception as e:
                    msg = e.msg if isinstance(e, ApiError) else str(e)
                    self.ui(lambda: messagebox.showerror("失败", msg, parent=win))
            self.run_thread(work)

        def revoke_shares():
            if not messagebox.askyesno("确认", "所有分享链接将立即停用。", parent=win):
                return
            def work():
                try:
                    r = self.api.post_json("/api/shares/revoke-all", {})
                    self.ui(lambda: messagebox.showinfo("完成", "已失效 %s 个分享" % r.get("revoked", 0), parent=win))
                except Exception as e:
                    msg = e.msg if isinstance(e, ApiError) else str(e)
                    self.ui(lambda: messagebox.showerror("失败", msg, parent=win))
            self.run_thread(work)

        btns = ttk.Frame(win, padding=12)
        btns.pack(fill="x")
        ttk.Button(btns, text="刷新", command=load).pack(side="left", padx=3)
        ttk.Button(btns, text="失效所有登录", command=revoke_all).pack(side="left", padx=3)
        ttk.Button(btns, text="失效全部分享", command=revoke_shares).pack(side="left", padx=3)
        ttk.Button(btns, text="关闭", command=win.destroy).pack(side="right")
        load()

    def rename_selected_batch(self):
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return
        es = self.selected_entries()
        if not es:
            messagebox.showinfo("提示", "请先选择文件或文件夹")
            return
        paths = [e["rel"] for e in es]

        win = tk.Toplevel(self.root)
        win.title("批量改名：%d 项" % len(paths))
        win.geometry("860x640")
        win.minsize(720, 520)
        win.transient(self.root)

        find_v = tk.StringVar()
        replace_v = tk.StringVar()
        prefix_v = tk.StringVar()
        suffix_v = tk.StringVar()
        regex_v = tk.BooleanVar(value=False)
        ignore_v = tk.BooleanVar(value=False)
        number_v = tk.BooleanVar(value=True)
        start_v = tk.StringVar(value="1")
        pad_v = tk.StringVar(value="2")
        pos_v = tk.StringVar(value="后缀")
        ext_v = tk.StringVar(value="保持不变")
        new_ext_v = tk.StringVar()
        conflict_v = tk.StringVar(value="自动改名")
        sort_v = tk.StringVar(value="按选择顺序")
        template_v = tk.StringVar()
        clean_spaces_v = tk.BooleanVar(value=False)
        strip_ad_v = tk.BooleanVar(value=False)
        use_exif_v = tk.BooleanVar(value=True)
        summary_v = tk.StringVar(value="设置规则后点“生成预览”。")

        def apply_template(name):
            template_v.set("")
            clean_spaces_v.set(False)
            strip_ad_v.set(False)
            use_exif_v.set(True)
            sort_v.set("按选择顺序")
            if name == "seq":
                find_v.set(".*"); replace_v.set("")
                regex_v.set(True); ignore_v.set(False)
                prefix_v.set(""); suffix_v.set("")
                number_v.set(True); start_v.set("1"); pad_v.set("2"); pos_v.set("后缀")
                ext_v.set("保持不变"); new_ext_v.set("")
            elif name == "nameSeq":
                find_v.set(""); replace_v.set("")
                regex_v.set(False); ignore_v.set(False)
                prefix_v.set(""); suffix_v.set("")
                number_v.set(True); start_v.set("1"); pad_v.set("2"); pos_v.set("后缀")
                ext_v.set("保持不变"); new_ext_v.set("")
            elif name == "prefix":
                find_v.set(""); replace_v.set(""); regex_v.set(False)
                if not prefix_v.get().strip():
                    prefix_v.set("前缀_")
                suffix_v.set(""); number_v.set(False)
                ext_v.set("保持不变"); new_ext_v.set("")
            elif name == "suffix":
                find_v.set(""); replace_v.set(""); regex_v.set(False)
                prefix_v.set("")
                if not suffix_v.get().strip():
                    suffix_v.set("_备份")
                number_v.set(False)
                ext_v.set("保持不变"); new_ext_v.set("")
            elif name == "replace":
                number_v.set(False)
            elif name == "exifDate":
                find_v.set(""); replace_v.set(""); regex_v.set(False)
                prefix_v.set(""); suffix_v.set("")
                number_v.set(True); start_v.set("1"); pad_v.set("2"); pos_v.set("后缀")
                sort_v.set("时间从旧到新")
                template_v.set("{date}_{index}")
                use_exif_v.set(True)
                ext_v.set("保持不变"); new_ext_v.set("")
            elif name == "clean":
                find_v.set(""); replace_v.set(""); regex_v.set(False)
                prefix_v.set(""); suffix_v.set(""); number_v.set(False)
                clean_spaces_v.set(True); strip_ad_v.set(True)
                ext_v.set("保持不变"); new_ext_v.set("")
            elif name in ("lowerExt", "upperExt"):
                find_v.set(""); replace_v.set(""); regex_v.set(False)
                prefix_v.set(""); suffix_v.set(""); number_v.set(False)
                ext_v.set("转小写" if name == "lowerExt" else "转大写")
                new_ext_v.set("")

        form = ttk.Frame(win, padding=12)
        form.pack(fill="x")

        def add_entry(row, col, label, var, width=24):
            ttk.Label(form, text=label).grid(row=row, column=col, sticky="w", padx=(0, 6), pady=3)
            ent = ttk.Entry(form, textvariable=var, width=width)
            ent.grid(row=row, column=col + 1, sticky="w", pady=3)
            return ent

        add_entry(0, 0, "查找", find_v)
        add_entry(0, 2, "替换为", replace_v)
        add_entry(1, 0, "前缀", prefix_v)
        add_entry(1, 2, "后缀", suffix_v)
        ttk.Checkbutton(form, text="正则", variable=regex_v).grid(row=2, column=1, sticky="w")
        ttk.Checkbutton(form, text="忽略大小写", variable=ignore_v).grid(row=2, column=3, sticky="w")
        ttk.Checkbutton(form, text="添加序号", variable=number_v).grid(row=3, column=0, sticky="w")
        add_entry(3, 2, "起始", start_v, 10)
        add_entry(4, 0, "位数", pad_v, 10)
        ttk.Label(form, text="位置").grid(row=4, column=2, sticky="w")
        ttk.Combobox(form, textvariable=pos_v, width=8, state="readonly",
                     values=["后缀", "前缀"]).grid(row=4, column=3, sticky="w")
        ttk.Label(form, text="扩展名").grid(row=5, column=0, sticky="w")
        ttk.Combobox(form, textvariable=ext_v, width=14, state="readonly",
                     values=["保持不变", "转小写", "转大写"]).grid(row=5, column=1, sticky="w")
        add_entry(5, 2, "强制扩展名", new_ext_v, 14)
        ttk.Label(form, text="重名").grid(row=6, column=0, sticky="w")
        ttk.Combobox(form, textvariable=conflict_v, width=14, state="readonly",
                     values=["自动改名", "跳过"]).grid(row=6, column=1, sticky="w")

        tpl_frame = ttk.Frame(form)
        tpl_frame.grid(row=7, column=0, columnspan=4, sticky="w", pady=(10, 0))
        ttk.Label(tpl_frame, text="常用模板：").pack(side="left")
        for label, key in [
            ("纯序号01", "seq"), ("原名_01", "nameSeq"), ("加前缀", "prefix"),
            ("加后缀", "suffix"), ("查找替换", "replace"),
            ("扩展名小写", "lowerExt"), ("扩展名大写", "upperExt"),
            ("拍摄时间", "exifDate"), ("清理文件名", "clean")
        ]:
            ttk.Button(
                tpl_frame, text=label, width=10,
                command=lambda k=key: apply_template(k)
            ).pack(side="left", padx=2)

        ttk.Label(form, text="排序").grid(row=8, column=0, sticky="w", pady=(8, 0))
        ttk.Combobox(form, textvariable=sort_v, width=20, state="readonly", values=[
            "按选择顺序", "名称升序", "名称降序", "时间从旧到新", "时间从新到旧",
            "大小从小到大", "大小从大到小"
        ]).grid(row=8, column=1, sticky="w", pady=(8, 0))
        add_entry(9, 0, "命名模板", template_v, 42)
        ttk.Checkbutton(form, text="清理多余空格", variable=clean_spaces_v).grid(row=10, column=0, sticky="w")
        ttk.Checkbutton(form, text="清理广告括号", variable=strip_ad_v).grid(row=10, column=1, sticky="w")
        ttk.Checkbutton(form, text="EXIF拍摄时间", variable=use_exif_v).grid(row=10, column=2, columnspan=2, sticky="w")

        btns = ttk.Frame(win, padding=(12, 0))
        btns.pack(fill="x")
        preview_btn = ttk.Button(btns, text="生成预览")
        preview_btn.pack(side="left", padx=3)
        execute_btn = ttk.Button(btns, text="执行改名", style="Primary.TButton")
        execute_btn.pack(side="left", padx=3)
        undo_btn = ttk.Button(btns, text="撤销最近一批")
        undo_btn.pack(side="left", padx=3)
        ttk.Button(btns, text="关闭", command=win.destroy).pack(side="right", padx=3)

        ttk.Label(win, textvariable=summary_v, padding=(14, 8)).pack(fill="x")
        table_frame = ttk.Frame(win, padding=(12, 0, 12, 12))
        table_frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(table_frame, columns=("old", "new", "status"), show="headings")
        tree.heading("old", text="原名称")
        tree.heading("new", text="新名称")
        tree.heading("status", text="状态")
        tree.column("old", width=300, anchor="w")
        tree.column("new", width=360, anchor="w")
        tree.column("status", width=110, anchor="w")
        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        status_map = {
            "renamed": "将改名", "skipped": "跳过", "unchanged": "无变化",
            "failed": "失败", "invalid": "无效",
        }

        def collect_rule():
            try:
                start = max(0, int(start_v.get() or 1))
                pad = max(0, min(12, int(pad_v.get() or 0)))
            except ValueError:
                raise ValueError("起始序号和位数必须是整数")
            ext_map = {"保持不变": "keep", "转小写": "lower", "转大写": "upper"}
            sort_map = {
                "按选择顺序": "manual", "名称升序": "name_asc", "名称降序": "name_desc",
                "时间从旧到新": "time_asc", "时间从新到旧": "time_desc",
                "大小从小到大": "size_asc", "大小从大到小": "size_desc",
            }
            return {
                "find": find_v.get(), "replace": replace_v.get(),
                "regex": bool(regex_v.get()), "ignore_case": bool(ignore_v.get()),
                "prefix": prefix_v.get(), "suffix": suffix_v.get(),
                "numbering": bool(number_v.get()),
                "seq_start": start, "seq_pad": pad,
                "seq_position": "prefix" if pos_v.get() == "前缀" else "suffix",
                "ext_mode": ext_map.get(ext_v.get(), "keep"),
                "new_ext": new_ext_v.get().strip().lstrip("."),
                "sort_by": sort_map.get(sort_v.get(), "manual"),
                "name_template": template_v.get(),
                "clean_spaces": bool(clean_spaces_v.get()),
                "strip_ad": bool(strip_ad_v.get()),
                "use_exif_date": bool(use_exif_v.get()),
            }

        def set_rows(results):
            tree.delete(*tree.get_children())
            counts = {"renamed": 0, "skipped": 0, "unchanged": 0, "failed": 0}
            for r in results or []:
                st = r.get("status") or "failed"
                counts[st] = counts.get(st, 0) + 1
                label = status_map.get(st, st)
                if r.get("error"):
                    label += "：" + str(r.get("error"))[:40]
                tree.insert("", "end", values=(
                    r.get("old_name") or r.get("path") or "",
                    r.get("new_name") or "", label))
            summary_v.set(
                "将改名 {renamed} 项，跳过 {skipped} 项，无变化 {unchanged} 项，失败 {failed} 项"
                .format(**counts))

        def run_async(fn, ok):
            preview_btn.config(state="disabled")
            execute_btn.config(state="disabled")
            undo_btn.config(state="disabled")

            def work():
                try:
                    data = fn()
                    if win.winfo_exists():
                        self.ui(lambda: ok(data))
                except AuthError:
                    self.ui(lambda: (self.ask_password(self.active), win.destroy()))
                except Exception as e:
                    msg = e.msg if isinstance(e, ApiError) else str(e)
                    if win.winfo_exists():
                        self.ui(lambda: messagebox.showerror("操作失败", msg, parent=win))
                finally:
                    def enable_buttons():
                        if win.winfo_exists():
                            preview_btn.config(state="normal")
                            execute_btn.config(state="normal")
                            undo_btn.config(state="normal")
                    self.ui(enable_buttons)

            self.run_thread(work)

        def do_preview():
            try:
                rule = collect_rule()
            except ValueError as e:
                messagebox.showwarning("参数错误", str(e), parent=win)
                return
            conflict = "skip" if conflict_v.get() == "跳过" else "rename"
            summary_v.set("正在生成预览…")
            run_async(
                lambda: self.api.batch_rename_preview(self.share_idx, paths, rule, conflict),
                lambda j: set_rows(j.get("results")))

        def do_execute():
            try:
                rule = collect_rule()
            except ValueError as e:
                messagebox.showwarning("参数错误", str(e), parent=win)
                return
            if not messagebox.askyesno("确认执行", "按当前规则执行批量改名？", parent=win):
                return
            conflict = "skip" if conflict_v.get() == "跳过" else "rename"

            def done(j):
                msg = "已改名 %d 项，跳过 %d，无变化 %d，失败 %d" % (
                    j.get("renamed", 0), j.get("skipped", 0),
                    j.get("unchanged", 0), j.get("failed", 0))
                errs = "\n".join(
                    (x.get("old_name") or x.get("path") or "") + "：" + x.get("error", "")
                    for x in (j.get("results") or []) if x.get("status") == "failed")
                if errs:
                    messagebox.showwarning("部分失败", msg + "\n\n" + errs[:1500], parent=win)
                else:
                    messagebox.showinfo("完成", msg, parent=win)
                if j.get("renamed", 0) > 0:
                    win.destroy()
                    self.load_dir(self.rel)
                else:
                    set_rows(j.get("results"))

            run_async(
                lambda: self.api.batch_rename_rule(self.share_idx, paths, rule, conflict),
                done)

        def do_undo():
            if not messagebox.askyesno("撤销改名", "撤销最近一批成功改名？", parent=win):
                return

            def done(j):
                messagebox.showinfo("已撤销", "撤销 %d 项，失败 %d 项" % (
                    j.get("undone", 0), j.get("failed", 0)), parent=win)
                win.destroy()
                self.load_dir(self.rel)

            run_async(lambda: self.api.undo_batch_rename(self.share_idx), done)

        preview_btn.config(command=do_preview)
        execute_btn.config(command=do_execute)
        undo_btn.config(command=do_undo)
        do_preview()

    @staticmethod
    def is_archive_name(name):
        return bool(re.search(
            r"\.(zip|tar|tar\.gz|tgz|tar\.bz2|tbz2|tar\.xz|txz|gz|bz2|xz|7z|rar)$",
            name or "", re.I))

    @staticmethod
    def archive_output_name(name):
        base = os.path.basename(str(name or ""))
        low = base.lower()
        for suf in (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".txz", ".tar"):
            if low.endswith(suf):
                return base[:-len(suf)] or "解压结果"
        stem, ext = os.path.splitext(base)
        if ext.lower() in (".zip", ".rar", ".7z", ".gz", ".bz2", ".xz"):
            return stem or "解压结果"
        return stem or base or "解压结果"

    def compress_selected(self):
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return
        es = self.selected_entries()
        if not es:
            messagebox.showinfo("提示", "请先选择文件或文件夹")
            return
        if len(es) == 1:
            default_name = re.sub(r"\.[^.]+$", "", es[0].get("name") or "压缩包") + ".zip"
        else:
            current = self.rel.rstrip("/").split("/")[-1] if self.rel else "FShare压缩包"
            default_name = current + ".zip"
        name = simpledialog.askstring("压缩为 ZIP", "保存到当前目录的压缩包名称：",
                                      initialvalue=default_name, parent=self.root)
        if not name:
            return
        paths = [e["rel"] for e in es]

        def work():
            r = self.api.post_json("/api/compress", {
                "share": self.share_idx, "paths": paths,
                "dest": self.rel or "", "name": name,
            }, timeout=1800)
            return r

        def ok(r):
            messagebox.showinfo(
                "压缩完成",
                "%s\n包含 %s 个文件，已保存到当前目录。" % (r.get("name"), r.get("files", 0)),
                parent=self.root)
        self.run_write(work, "压缩完成", ok)

    def extract_selected(self):
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return
        es = self.selected_entries()
        if len(es) != 1 or es[0].get("dir") or not self.is_archive_name(es[0].get("name")):
            messagebox.showinfo("提示", "请选择一个 ZIP/TAR/GZ/7Z/RAR 压缩包")
            return
        entry = es[0]
        folder_name = simpledialog.askstring(
            "解压文件夹名称", "解压后的文件夹名称（重名自动编号）：",
            initialvalue=self.archive_output_name(entry.get("name")), parent=self.root)
        if folder_name is None:
            return
        folder_name = folder_name.strip()
        if not folder_name:
            messagebox.showinfo("提示", "文件夹名称不能为空", parent=self.root)
            return

        parent_rel = entry["rel"].rsplit("/", 1)[0] if "/" in entry.get("rel", "") else ""
        choice = messagebox.askyesnocancel(
            "解压位置",
            "“是”解压到压缩包旁边的当前文件夹；\n“否”选择其他文件夹，可在选择窗口新建文件夹。",
            parent=self.root)
        if choice is None:
            return
        if choice:
            target_share, dest_rel = self.share_idx, parent_rel
        else:
            picked = self.ask_remote_folder("选择解压位置（可新建文件夹）")
            if not picked:
                return
            target_share, dest_rel = picked

        def work():
            return self.api.post_json("/api/extract", {
                "share": self.share_idx,
                "path": entry["rel"],
                "target_share": target_share,
                "dest": dest_rel or "",
                "name": folder_name,
            }, timeout=1800)

        def ok(r):
            out_rel = r.get("rel") or ""
            out_parent = out_rel.rsplit("/", 1)[0] if "/" in out_rel else ""
            try:
                self.share_idx = int(r.get("share", target_share))
            except (TypeError, ValueError):
                self.share_idx = target_share
            self.rel = out_parent
            self.build_share_bar()
            self.load_dir(out_parent)
            messagebox.showinfo(
                "解压完成",
                "已解压到文件夹：%s\n位置：%s\n文件 %s 个。"
                % (r.get("name"), out_rel, r.get("files", 0)),
                parent=self.root)
        self.run_write(work, "解压完成", ok)

    def organize_selected(self):
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return
        es = self.selected_entries()
        if not es:
            messagebox.showinfo("提示", "请先选择文件或文件夹")
            return
        labels = ["复制到其他文件夹", "移动到其他文件夹"]
        if len(es) == 1 and es[0].get("dir"):
            labels.append("为此文件夹创建收集链接")
        action = self.ask_option("整理 %d 项" % len(es), "选择操作",
                                 [(x, x) for x in labels])
        if not action:
            return
        if action.startswith("为此文件夹"):
            self.create_collect(es[0]["rel"], es[0].get("name") or "收集目录")
            return
        dest = self.ask_remote_folder("选择目标文件夹")
        if not dest:
            return
        conflict = self.ask_option("同名处理", "遇到同名文件时", [
            ("自动改名（推荐）", "rename"), ("覆盖旧文件", "overwrite"), ("跳过", "skip")])
        if not conflict:
            return
        target_share, dest_path = dest
        paths = [e["rel"] for e in es]
        act = "move" if action.startswith("移动") else "copy"
        self.set_busy(True, "正在%s…" % ("移动" if act == "move" else "复制"))

        def work():
            try:
                r = self.api.move_copy(self.share_idx, paths, target_share,
                                       dest_path, act, conflict)
                msg = "%s %d 项，跳过 %d，失败 %d" % (
                    "移动" if act == "move" else "复制",
                    r.get("moved", 0) + r.get("copied", 0),
                    r.get("skipped", 0), r.get("failed", 0))
                self.ui(lambda: (self.set_busy(False), self.set_status(msg),
                                 self.load_dir(self.rel)))
                if r.get("failed"):
                    errs = "\n".join(
                        (x.get("name") or x.get("path") or "") + "：" + x.get("error", "")
                        for x in (r.get("results") or []) if x.get("status") == "failed")
                    self.ui(lambda: messagebox.showwarning("部分失败", msg + "\n\n" + errs[:1500]))
            except AuthError:
                self.ui(lambda: (self.set_busy(False), self.ask_password(self.active)))
            except Exception as e:
                msg = e.msg if isinstance(e, ApiError) else str(e)
                self.ui(lambda: (self.set_busy(False), messagebox.showerror("操作失败", msg)))

        self.run_thread(work)

    def share_selected(self):
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return
        es = self.selected_entries()
        if not es:
            messagebox.showinfo("提示", "请先选择文件或文件夹")
            return
        if len(es) == 1:
            rel, name = es[0]["rel"], es[0].get("name") or "分享"
            form = self.ask_share_form("single", "分享：" + name)
            if not form:
                return
            self.run_write(lambda: self.api.create_share(
                self.share_idx, rel, form["password"], form["expire_days"],
                form["max_downloads"], form["allow_zip"], form["note"]),
                "分享已创建", on_success=self.show_created_link)
        else:
            form = self.ask_share_form("multi", "清单分享：%d 项" % len(es))
            if not form:
                return
            paths = [e["rel"] for e in es]

            def work():
                try:
                    link = self.api.create_multi_share(
                        self.share_idx, paths, form["password"], form["expire_days"],
                        form["max_downloads"], form["allow_zip"], form["note"])
                    self.ui(lambda: self.show_created_link(link))
                except Exception as e:
                    msg = e.msg if isinstance(e, ApiError) else str(e)
                    self.ui(lambda: messagebox.showerror("创建失败", msg))

            self.run_thread(work)

    def create_collect_current(self):
        if not self.api.base:
            messagebox.showinfo("提示", "请先连接电脑")
            return
        name = self.rel.split("/")[-1] if self.rel else (
            self.shares[self.share_idx].get("name") if self.shares else "当前目录")
        self.create_collect(self.rel or "", str(name or "当前目录"))

    def create_collect(self, path, name):
        form = self.ask_share_form("collect", "收集链接：" + name)
        if not form:
            return

        def work():
            try:
                link = self.api.create_collect_share(
                    self.share_idx, path, form["password"], form["expire_days"],
                    form["max_uploads"], form["max_file_size"], form["note"])
                self.ui(lambda: self.show_created_link(link))
            except AuthError:
                self.ui(lambda: self.ask_password(self.active))
            except Exception as e:
                msg = e.msg if isinstance(e, ApiError) else str(e)
                self.ui(lambda: messagebox.showerror("创建失败", msg))

        self.run_thread(work)

    def run_write(self, fn, ok_msg, on_success=None):
        if self.busy:
            return
        self.set_busy(True, "处理中…")

        def work():
            try:
                result = fn()
                def done():
                    self.set_busy(False)
                    self.set_status(ok_msg)
                    self.load_dir(self.rel)
                    if on_success:
                        on_success(result)
                self.ui(done)
            except AuthError:
                self.ui(lambda: (self.set_busy(False), self.ask_password(self.active)))
            except Exception as e:
                msg = e.msg if isinstance(e, ApiError) else str(e)
                self.ui(lambda: (self.set_busy(False), self.set_status("操作失败：" + msg),
                                 messagebox.showerror("操作失败", msg)))

        self.run_thread(work)

    def on_close(self):
        self.persist()
        self.root.destroy()


# --------------------------------------------------------------------------- 自测
def selftest():
    """不弹窗，验证网络层/鉴权异常解析：python fshare_pc.py --selftest"""
    api = Api()
    info = api.ping("http://127.0.0.1:%d" % DEFAULT_PORT, timeout=4)
    print("ping:", info.get("name"), "need_password=", info.get("need_password"))
    api.base = "http://127.0.0.1:%d" % DEFAULT_PORT
    try:
        data = api.info()
        print("info(无token) 成功，共享数:", len(data.get("shares") or []))
    except AuthError as e:
        print("AuthError 正常: code=%s msg=%s" % (e.code, e.msg))
    print("DND_OK =", DND_OK)


def main():
    if "--selftest" in sys.argv:
        selftest()
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

    root = TkinterDnD.Tk() if DND_OK else tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
