# -*- coding: utf-8 -*-
"""无窗口启动工具箱独立 Syncthing 实例。

控制台和 HKCU 开机启动项都调用本文件：
- pythonw.exe 本身没有控制台窗口；
- Syncthing 子进程使用 DETACHED_PROCESS + CREATE_NO_WINDOW；
- 输出写入 syncthing-hidden.log，方便排查；
- 启动前探测 GUI 端口，避免开机项和控制台重复拉起。
"""
import os
import re
import socket
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.join(BASE, "syncthing.exe")
HOME = os.path.join(BASE, "config")
CONFIG = os.path.join(HOME, "config.xml")
LOG = os.path.join(BASE, "syncthing-hidden.log")
DEFAULT_PORT = 8384


def gui_port():
    try:
        with open(CONFIG, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
        m = re.search(r"<gui\b[^>]*>.*?<address>\s*([^<\s]+)\s*</address>", text, re.S | re.I)
        if m:
            addr = m.group(1)
            if ":" in addr:
                return int(addr.rsplit(":", 1)[1])
    except Exception:
        pass
    return DEFAULT_PORT


def port_open(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.35)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def main():
    if not os.path.exists(EXE):
        raise FileNotFoundError(EXE)

    if port_open(gui_port()):
        return 0

    flags = 0
    startupinfo = None
    if os.name == "nt":
        # 不能加 DETACHED_PROCESS：Syncthing 会再派生工作子进程，脱离控制台后
        # 子进程可能重新分配可见控制台窗口。只创建隐藏控制台并允许子进程继承。
        flags = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE

    log_fp = open(LOG, "ab", buffering=0)
    try:
        subprocess.Popen(
            [
                EXE,
                "serve",
                "--home=" + HOME,
                "--no-browser",
            ],
            cwd=BASE,
            stdin=subprocess.DEVNULL,
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            startupinfo=startupinfo,
            close_fds=True,
        )
    finally:
        # 子进程已继承日志句柄；父启动器退出时不影响 Syncthing。
        log_fp.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
