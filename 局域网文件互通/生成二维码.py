# -*- coding: utf-8 -*-
"""
生成「扫码连接.png」：左边二维码打开网页版，右边二维码下载安卓 App。
用法：python 生成二维码.py            自动取本机局域网 IP
      python 生成二维码.py 192.168.1.32 8686
"""
import os
import socket
import sys

import qrcode
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "扫码连接.png")


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.1.1", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def font(size: int):
    for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                pass
    return ImageFont.load_default()


def qr_img(text: str, box: int) -> Image.Image:
    q = qrcode.QRCode(version=None, box_size=10, border=2,
                      error_correction=qrcode.constants.ERROR_CORRECT_M)
    q.add_data(text)
    q.make(fit=True)
    img = q.make_image(fill_color="black", back_color="white").convert("RGB")
    return img.resize((box, box), Image.NEAREST)


def main():
    ip = sys.argv[1] if len(sys.argv) > 1 else lan_ip()
    port = sys.argv[2] if len(sys.argv) > 2 else "8686"
    web = f"http://{ip}:{port}/"
    apk = f"http://{ip}:{port}/apk"

    box, pad, top, bottom = 460, 40, 96, 120
    w = box * 2 + pad * 3
    h = top + box + bottom
    canvas = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(canvas)

    d.text((pad + box // 2, 30), "FShare 局域网文件互通", font=font(38), fill="#111", anchor="mm")
    d.text((pad + box // 2, 70), f"网页版：{web}", font=font(22), fill="#444", anchor="mm")
    d.text((pad * 2 + box + box // 2, 70), f"安卓 App：{apk}", font=font(22), fill="#444", anchor="mm")

    canvas.paste(qr_img(web, box), (pad, top))
    canvas.paste(qr_img(apk, box), (pad * 2 + box, top))

    d.text((pad + box // 2, top + box + 40), "扫码打开网页版（不用装）", font=font(24), fill="#0a63c9", anchor="mm")
    d.text((pad * 2 + box + box // 2, top + box + 40), "扫码进安装页（两个版本都在）", font=font(24), fill="#0a63c9", anchor="mm")
    d.text((w // 2, top + box + 88), "手机与电脑需连同一个 WiFi", font=font(20), fill="#888", anchor="mm")

    canvas.save(OUT)
    print("已生成:", OUT)
    print("网页版:", web)
    print("安装包:", apk)


if __name__ == "__main__":
    main()
