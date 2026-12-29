# -*- coding: utf-8 -*-
"""FShare v1.2.0 隔离端到端回归：回收站/搜索/分享链接。"""
import hashlib
import io
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile

BASE = sys.argv[1].rstrip("/")
PWD = "e2e-test-pwd"
MASTER = hashlib.sha256(("fshare:" + PWD).encode("utf-8")).hexdigest()[:40]
PASS = 0


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    global PASS
    PASS += 1
    print("PASS:", msg)


def request(method, path, body=None, raw=None, share_token=None, master=True, expected=None):
    headers = {}
    data = None
    if raw is not None:
        data = raw
        headers["Content-Type"] = "application/octet-stream"
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if master:
        headers["X-Fshare-Token"] = MASTER
    if share_token:
        headers["X-Share-Token"] = share_token
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        payload = e.read()
        if expected is not None and e.code == expected:
            return e.code, payload, dict(e.headers)
        raise AssertionError(f"{method} {path} -> {e.code}: {payload.decode('utf-8', 'replace')}")


def j(method, path, body=None, share_token=None, master=True, expected=None):
    code, raw, headers = request(method, path, body=body, share_token=share_token,
                                 master=master, expected=expected)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        data = {"_raw": raw[:200]}
    return code, data, headers


def q(base_path, **params):
    return base_path + "?" + urllib.parse.urlencode(params)


# 1. 基础与上传
code, data, _ = j("GET", "/api/ping", master=False)
check(code == 200 and data.get("ok"), "ping 免鉴权成功")

code, data, _ = j("GET", "/api/list?share=0&path=")
check(data["ok"] and data["path"] == "", "列共享根目录成功")

request("PUT", q("/api/upload", share=0, path="", name="a.txt"), raw=b"hello-a")
request("PUT", q("/api/upload", share=0, path="", name="报告.txt"), raw="中文内容".encode("utf-8"))
j("POST", "/api/mkdir", {"share": 0, "path": "", "name": "sub"})
request("PUT", q("/api/upload", share=0, path="sub", name="b.txt"), raw=b"hello-b")
request("PUT", q("/api/upload", share=0, path="sub", name="c.txt"), raw=b"hello-c")

code, data, _ = j("GET", "/api/list?share=0&path=")
names = [e["name"] for e in data["entries"]]
check("a.txt" in names and "报告.txt" in names and "sub" in names, "上传文件和中文文件可见")
check(".fshare_trash" not in names, "列表不显示回收站目录")

# 2. 搜索
code, data, _ = j("GET", q("/api/search", share=0, q="报告"))
check(any(e["name"] == "报告.txt" for e in data["entries"]), "中文搜索命中")
code, data, _ = j("GET", q("/api/search", share=0, q="b.txt"))
check(any(e["rel"] == "sub/b.txt" for e in data["entries"]), "深层文件搜索命中并返回相对路径")
code, data, _ = j("GET", q("/api/search", share=0, q="不存在的关键词xyz"))
check(data["entries"] == [], "无结果搜索返回空列表")

# 3. 回收站：删除、列表、还原
j("POST", "/api/delete", {"share": 0, "paths": ["a.txt"]})
code, data, _ = j("GET", "/api/list?share=0&path=")
check("a.txt" not in [e["name"] for e in data["entries"]], "删除后原列表不可见")
code, trash, _ = j("GET", "/api/trash/list?share=0")
check(len(trash["entries"]) == 1 and trash["entries"][0]["original"] == "a.txt", "回收站记录原路径")
tid = trash["entries"][0]["id"]
j("POST", "/api/trash/restore", {"share": 0, "id": tid})
code, raw, _ = request("GET", q("/file", share=0, path="a.txt", dl=1))
check(raw == b"hello-a", "还原后文件内容一致")

# 目录删除/还原
j("POST", "/api/delete", {"share": 0, "paths": ["sub"]})
code, trash, _ = j("GET", "/api/trash/list?share=0")
dir_item = next(x for x in trash["entries"] if x["dir"] and x["original"] == "sub")
j("POST", "/api/trash/restore", {"share": 0, "id": dir_item["id"]})
code, raw, _ = request("GET", q("/file", share=0, path="sub/b.txt", dl=1))
check(raw == b"hello-b", "目录还原后内部文件完整")

# 彻底删除
j("POST", "/api/delete", {"share": 0, "paths": ["a.txt"]})
code, trash, _ = j("GET", "/api/trash/list?share=0")
tid = next(x["id"] for x in trash["entries"] if x["original"] == "a.txt")
j("POST", "/api/trash/purge", {"share": 0, "id": tid})
code, trash, _ = j("GET", "/api/trash/list?share=0")
check(all(x["id"] != tid for x in trash["entries"]), "彻底删除后回收站无记录")

# 4. 无密码单文件分享
code, created, _ = j("POST", "/api/shares/create", {
    "share": 0, "path": "报告.txt", "password": "", "expire_days": 7,
    "max_downloads": 0, "allow_zip": False, "note": "中文文件"
})
link1 = created["link"]
check(link1["url"].startswith("/s/") and not link1.get("password_hash"), "创建无密码分享")
lid1 = link1["id"]
code, info, _ = j("GET", q("/api/share/info", id=lid1), master=False)
check(info["active"] and not info["need_password"], "访客信息显示无需提取码")
code, data, _ = j("GET", q("/api/share/list", id=lid1), master=False)
check(data["single_file"] and data["entries"][0]["name"] == "报告.txt", "访客可列单文件分享")
code, raw, _ = request("GET", q("/api/share/file", id=lid1, path="", dl=1), master=False)
check(raw == "中文内容".encode("utf-8"), "访客下载文件内容正确")

# 5. 提取码、目录分享、ZIP、下载次数
code, created, _ = j("POST", "/api/shares/create", {
    "share": 0, "path": "sub", "password": "1234", "expire_days": 7,
    "max_downloads": 5, "allow_zip": True, "note": "目录"
})
link2 = created["link"]
lid2 = link2["id"]
code, info, _ = j("GET", q("/api/share/info", id=lid2), master=False)
check(info["need_password"], "目录分享需要提取码")
j("GET", q("/api/share/list", id=lid2), master=False, expected=401)
code, _, _ = j("POST", "/api/share/verify", {"id": lid2, "password": "bad"},
               master=False, expected=403)
code, verified, headers = j("POST", "/api/share/verify",
                            {"id": lid2, "password": "1234"}, master=False)
stoken = verified["token"]
check(bool(stoken) and "Set-Cookie" in headers, "正确提取码返回 token 和 Cookie")
code, data, _ = j("GET", q("/api/share/list", id=lid2), share_token=stoken, master=False)
check({e["name"] for e in data["entries"]} == {"b.txt", "c.txt"}, "提取码后可列目录")
code, raw, _ = request("GET", q("/api/share/zip", id=lid2, path=""),
                       share_token=stoken, master=False)
check(raw[:2] == b"PK", "目录 ZIP 下载为有效 ZIP 头")
zf = zipfile.ZipFile(io.BytesIO(raw))
check({"sub/b.txt", "sub/c.txt"} <= set(zf.namelist()), "ZIP 保留目录结构")
code, raw, _ = request("GET", q("/api/share/file", id=lid2, path="b.txt", dl=1),
                       share_token=stoken, master=False)
check(raw == b"hello-b", "分享 token 可下载目录内文件")
code, links, _ = j("GET", "/api/shares")
meta2 = next(x for x in links["links"] if x["id"] == lid2)
check(meta2["downloads"] >= 2, "下载次数已记录（ZIP+文件）")

# 6. 越权：分享 token 不能跳出分享根，也不能走写接口
j("GET", q("/api/share/file", id=lid2, path="../config.json"),
  share_token=stoken, master=False, expected=403)
j("GET", q("/api/share/file", id=lid2, path="b.txt/../../config.json"),
  share_token=stoken, master=False, expected=403)
j("POST", "/api/mkdir", {"share": 0, "path": "sub", "name": "hacker"},
  share_token=stoken, master=False, expected=401)

# 7. 下载次数上限
code, created, _ = j("POST", "/api/shares/create", {
    "share": 0, "path": "sub/c.txt", "expire_days": 1, "max_downloads": 1
})
lid3 = created["link"]["id"]
request("GET", q("/api/share/file", id=lid3, path="", dl=1), master=False)
j("GET", q("/api/share/file", id=lid3, path="", dl=1), master=False, expected=403)

# 8. 撤销
j("POST", "/api/shares/revoke", {"id": lid2, "revoked": True})
j("GET", q("/api/share/list", id=lid2), share_token=stoken, master=False, expected=403)
code, links, _ = j("GET", "/api/shares")
check(any(x["id"] == lid2 and x["revoked"] for x in links["links"]), "管理列表显示已撤销")

# 9. 分享管理删除
j("POST", "/api/shares/delete", {"id": lid1})
j("GET", q("/api/share/info", id=lid1), master=False, expected=404)

print(f"ALL_TESTS_PASS={PASS}")
