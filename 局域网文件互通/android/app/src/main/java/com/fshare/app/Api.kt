package com.fshare.app

import org.json.JSONArray
import org.json.JSONObject
import java.io.InputStream
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

/** 一个文件/文件夹 */
data class Entry(
    val name: String,
    val rel: String,
    val dir: Boolean,
    val size: Long,
    val mtime: Long,
    val kind: String
)

data class TrashItem(
    val id: String,
    val name: String,
    val original: String,
    val dir: Boolean,
    val size: Long,
    val deletedAt: Long,
    val exists: Boolean,
    val kind: String
)

data class ShareLink(
    val id: String,
    val share: Int,
    val path: String,
    val name: String,
    val isDir: Boolean,
    val expireAt: Long?,
    val maxDownloads: Int,
    val downloads: Int,
    val allowZip: Boolean,
    val note: String,
    val createdAt: Long,
    val revoked: Boolean,
    val mode: String = "path",
    val itemCount: Int = 0,
    val uploads: Int = 0,
    val maxUploads: Int = 0,
    val maxFileSize: Int = 0
)

/** 电脑端 fshare.py 的接口封装：所有网络调用都走这里，全部是同步方法，调用方自己放线程 */
object Api {

    var base: String = ""
    var token: String = ""

    class ApiException(
        message: String,
        val code: Int = 0,
        val bizCode: String? = null,
        val license: JSONObject? = null
    ) : Exception(message) {
        /** 401=没带/带了失效令牌（多半是电脑端改了密码）；403=密码不对 */
        val isAuth: Boolean get() = code == 401 || code == 403 && bizCode != "license_readonly"
        val isLicenseReadonly: Boolean get() = bizCode == "license_readonly"
    }

    fun enc(s: String): String = URLEncoder.encode(s, "UTF-8")

    private fun open(pathAndQuery: String, method: String = "GET"): HttpURLConnection {
        if (base.isBlank()) throw ApiException("还没连接电脑")
        val c = URL(base + pathAndQuery).openConnection() as HttpURLConnection
        c.requestMethod = method
        c.connectTimeout = 6000
        c.readTimeout = 30000
        if (token.isNotEmpty()) c.setRequestProperty("X-Fshare-Token", token)
        return c
    }

    private fun readText(c: HttpURLConnection): Pair<Int, String> {
        val code = c.responseCode
        val stream = if (code in 200..299) c.inputStream else c.errorStream
        val text = try {
            stream?.bufferedReader()?.use { it.readText() }.orEmpty()
        } catch (e: Exception) {
            ""
        }
        return code to text
    }

    private fun errorOf(text: String, code: Int): ApiException {
        return try {
            val json = JSONObject(text)
            ApiException(
                json.optString("error").ifBlank { "HTTP $code" },
                code,
                json.optString("code").ifBlank { null },
                json.optJSONObject("license")
            )
        } catch (e: Exception) {
            ApiException("HTTP $code", code)
        }
    }

    fun getJson(pathAndQuery: String): JSONObject {
        val c = open(pathAndQuery)
        try {
            val (code, text) = readText(c)
            if (code !in 200..299) throw errorOf(text, code)
            return JSONObject(text)
        } finally {
            c.disconnect()
        }
    }

    fun postJson(path: String, body: JSONObject, readTimeoutMs: Int = 30000): JSONObject {
        val c = open(path, "POST")
        c.readTimeout = readTimeoutMs
        try {
            c.doOutput = true
            c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            c.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            val (code, text) = readText(c)
            if (code !in 200..299) throw errorOf(text, code)
            return JSONObject(text)
        } finally {
            c.disconnect()
        }
    }

    /** 账号密码登录：成功返回服务端令牌；密码错误抛 code=403 */
    fun login(baseUrl: String, pwd: String): String {
        val c = URL(baseUrl.trimEnd('/') + "/api/login").openConnection() as HttpURLConnection
        try {
            c.requestMethod = "POST"
            c.connectTimeout = 6000
            c.readTimeout = 10000
            c.doOutput = true
            c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            c.outputStream.use {
                it.write(JSONObject().put("password", pwd).toString().toByteArray(Charsets.UTF_8))
            }
            val (code, text) = readText(c)
            if (code !in 200..299) throw errorOf(text, code)
            return JSONObject(text).optString("token")
        } finally {
            c.disconnect()
        }
    }

    /** 探活：返回是否需要密码 */
    fun ping(): JSONObject = getJson("/api/ping")

    /**
     * 探测任意一个地址能不能连（不依赖 Api.base），给“智能线路”用。
     * 连不上/超时返回 null，不抛异常。
     */
    fun pingAt(baseUrl: String, timeoutMs: Int): JSONObject? {
        return try {
            val c = URL(baseUrl.trimEnd('/') + "/api/ping").openConnection() as HttpURLConnection
            c.connectTimeout = timeoutMs
            c.readTimeout = timeoutMs
            try {
                if (c.responseCode !in 200..299) return null
                val text = c.inputStream.bufferedReader().use { it.readText() }
                JSONObject(text)
            } finally {
                c.disconnect()
            }
        } catch (e: Exception) {
            null
        }
    }

    /** 共享目录列表 */
    fun info(): JSONObject = getJson("/api/info")

    fun licenseStatus(): JSONObject = getJson("/api/license/status")

    fun activateLicense(code: String): JSONObject =
        postJson("/api/license/activate", JSONObject().put("code", code))

    fun shareNames(): List<String> {
        val arr = info().optJSONArray("shares") ?: JSONArray()
        val out = ArrayList<String>()
        for (i in 0 until arr.length()) out.add(arr.getJSONObject(i).optString("name"))
        return out
    }

    /** 列目录 */
    fun list(share: Int, rel: String): List<Entry> {
        val j = getJson("/api/list?share=$share&path=${enc(rel)}")
        val arr = j.optJSONArray("entries") ?: JSONArray()
        val out = ArrayList<Entry>(arr.length())
        for (i in 0 until arr.length()) {
            val o = arr.getJSONObject(i)
            out.add(
                Entry(
                    name = o.optString("name"),
                    rel = o.optString("rel"),
                    dir = o.optBoolean("dir"),
                    size = o.optLong("size"),
                    mtime = o.optLong("mtime"),
                    kind = o.optString("kind")
                )
            )
        }
        return out
    }

    fun mkdir(share: Int, rel: String, name: String): JSONObject =
        postJson("/api/mkdir", JSONObject().put("share", share).put("path", rel).put("name", name))

    fun rename(share: Int, rel: String, name: String): JSONObject =
        postJson("/api/rename", JSONObject().put("share", share).put("path", rel).put("name", name))

    fun delete(share: Int, rels: List<String>): JSONObject {
        val arr = JSONArray()
        rels.forEach { arr.put(it) }
        return postJson("/api/delete", JSONObject().put("share", share).put("paths", arr))
    }

    /** 带口令的直链，给缩略图 / 下载器用（下载管理器没有 cookie） */
    fun fileUrl(share: Int, rel: String, download: Boolean): String {
        val sb = StringBuilder(base)
        sb.append("/file?share=").append(share)
        sb.append("&path=").append(enc(rel))
        if (download) sb.append("&dl=1")
        if (token.isNotEmpty()) sb.append("&k=").append(token)
        return sb.toString()
    }

    fun thumbUrl(share: Int, rel: String): String {
        val sb = StringBuilder(base)
        sb.append("/api/thumb?share=").append(share)
        sb.append("&path=").append(enc(rel))
        if (token.isNotEmpty()) sb.append("&k=").append(token)
        return sb.toString()
    }

    fun trashThumbUrl(share: Int, id: String): String {
        val sb = StringBuilder(base)
        sb.append("/api/trash/thumb?share=").append(share)
        sb.append("&id=").append(enc(id))
        if (token.isNotEmpty()) sb.append("&k=").append(token)
        return sb.toString()
    }

    /** 把文件整段读成字节，给文本查看器用 */
    fun getBytes(share: Int, rel: String): ByteArray {
        val c = URL(fileUrl(share, rel, false)).openConnection() as HttpURLConnection
        c.connectTimeout = 8000
        c.readTimeout = 30000
        if (token.isNotEmpty()) c.setRequestProperty("X-Fshare-Token", token)
        try {
            if (c.responseCode !in 200..299) throw ApiException("HTTP ${c.responseCode}", c.responseCode)
            return c.inputStream.use { it.readBytes() }
        } finally {
            c.disconnect()
        }
    }

    /** 把电脑上的文件直接写进调用方给的输出流（相册 / SAF 目录都用它） */
    fun downloadTo(share: Int, rel: String, out: OutputStream, onProgress: (Int) -> Unit = {}) {
        val c = URL(fileUrl(share, rel, true)).openConnection() as HttpURLConnection
        c.connectTimeout = 8000
        c.readTimeout = 60000
        if (token.isNotEmpty()) c.setRequestProperty("X-Fshare-Token", token)
        try {
            if (c.responseCode !in 200..299) throw ApiException("HTTP ${c.responseCode}", c.responseCode)
            val total = c.contentLengthLong
            var got = 0L
            var last = -1
            c.inputStream.use { input ->
                val buf = ByteArray(128 * 1024)
                while (true) {
                    val n = input.read(buf)
                    if (n <= 0) break
                    out.write(buf, 0, n)
                    got += n
                    if (total > 0) {
                        val p = (got * 100 / total).toInt().coerceIn(0, 100)
                        if (p != last) {
                            last = p
                            onProgress(p)
                        }
                    }
                }
            }
            out.flush()
            onProgress(100)
        } finally {
            c.disconnect()
        }
    }

    /** 上传一个文件流，size 未知传 -1 */
    fun upload(
        share: Int,
        rel: String,
        name: String,
        input: InputStream,
        size: Long,
        onProgress: (Int) -> Unit
    ) {
        val q = "/api/upload?share=$share&path=${enc(rel)}&name=${enc(name)}"
        val c = open(q, "PUT")
        try {
            c.doOutput = true
            if (size > 0) c.setFixedLengthStreamingMode(size)
            var sent = 0L
            var last = 0
            c.outputStream.use { out ->
                val buf = ByteArray(64 * 1024)
                while (true) {
                    val n = input.read(buf)
                    if (n <= 0) break
                    out.write(buf, 0, n)
                    sent += n
                    if (size > 0) {
                        val pct = (sent * 100 / size).toInt().coerceIn(0, 99)
                        if (pct != last) {
                            last = pct
                            onProgress(pct)
                        }
                    }
                }
            }
            val (code, text) = readText(c)
            if (code !in 200..299) throw errorOf(text, code)
            onProgress(100)
        } finally {
            c.disconnect()
            try {
                input.close()
            } catch (e: Exception) {
                // 忽略
            }
        }
    }

    // ------------------------------------------------------------ 搜索 / 回收站 / 分享
    private fun parseEntry(o: JSONObject): Entry = Entry(
        name = o.optString("name"),
        rel = o.optString("rel"),
        dir = o.optBoolean("dir"),
        size = o.optLong("size"),
        mtime = o.optLong("mtime"),
        kind = o.optString("kind")
    )

    fun search(share: Int, keyword: String): Pair<List<Entry>, Boolean> {
        val j = getJson("/api/search?share=$share&q=${enc(keyword)}&limit=200")
        val arr = j.optJSONArray("entries") ?: JSONArray()
        val out = ArrayList<Entry>(arr.length())
        for (i in 0 until arr.length()) out.add(parseEntry(arr.getJSONObject(i)))
        return out to j.optBoolean("truncated")
    }

    fun trashList(share: Int): List<TrashItem> {
        val j = getJson("/api/trash/list?share=$share")
        val arr = j.optJSONArray("entries") ?: JSONArray()
        val out = ArrayList<TrashItem>(arr.length())
        for (i in 0 until arr.length()) {
            val o = arr.getJSONObject(i)
            out.add(
                TrashItem(
                    id = o.optString("id"),
                    name = o.optString("name"),
                    original = o.optString("original"),
                    dir = o.optBoolean("dir"),
                    size = o.optLong("size"),
                    deletedAt = o.optLong("deleted_at"),
                    exists = o.optBoolean("exists", true),
                    kind = o.optString("kind")
                )
            )
        }
        return out
    }

    fun trashRestore(share: Int, id: String): JSONObject =
        postJson("/api/trash/restore", JSONObject().put("share", share).put("id", id))

    fun trashPurge(share: Int, id: String): JSONObject =
        postJson("/api/trash/purge", JSONObject().put("share", share).put("id", id))

    fun trashEmpty(share: Int): JSONObject =
        postJson("/api/trash/empty", JSONObject().put("share", share))

    fun shareLinks(): List<ShareLink> {
        val j = getJson("/api/shares")
        val arr = j.optJSONArray("links") ?: JSONArray()
        val out = ArrayList<ShareLink>(arr.length())
        for (i in 0 until arr.length()) {
            val o = arr.getJSONObject(i)
            out.add(
                ShareLink(
                    id = o.optString("id"),
                    share = o.optInt("share"),
                    path = o.optString("path"),
                    name = o.optString("name"),
                    isDir = o.optBoolean("is_dir"),
                    expireAt = if (o.isNull("expire_at")) null else o.optLong("expire_at"),
                    maxDownloads = o.optInt("max_downloads"),
                    downloads = o.optInt("downloads"),
                    allowZip = o.optBoolean("allow_zip", true),
                    note = o.optString("note"),
                    createdAt = o.optLong("created_at"),
                    revoked = o.optBoolean("revoked"),
                    mode = o.optString("mode", "path"),
                    itemCount = o.optInt("item_count", o.optJSONArray("items")?.length() ?: 0),
                    uploads = o.optInt("uploads"),
                    maxUploads = o.optInt("max_uploads"),
                    maxFileSize = o.optInt("max_file_size")
                )
            )
        }
        return out
    }

    fun createShare(
        share: Int,
        path: String,
        password: String,
        expireDays: Int,
        maxDownloads: Int,
        allowZip: Boolean,
        note: String
    ): ShareLink {
        val body = JSONObject()
            .put("share", share)
            .put("path", path)
            .put("password", password)
            .put("expire_days", expireDays)
            .put("max_downloads", maxDownloads)
            .put("allow_zip", allowZip)
            .put("note", note)
        val o = postJson("/api/shares/create", body).getJSONObject("link")
        return ShareLink(
            id = o.optString("id"),
            share = o.optInt("share"),
            path = o.optString("path"),
            name = o.optString("name"),
            isDir = o.optBoolean("is_dir"),
            expireAt = if (o.isNull("expire_at")) null else o.optLong("expire_at"),
            maxDownloads = o.optInt("max_downloads"),
            downloads = o.optInt("downloads"),
            allowZip = o.optBoolean("allow_zip", true),
            note = o.optString("note"),
            createdAt = o.optLong("created_at"),
            revoked = o.optBoolean("revoked")
        )
    }

    fun moveCopy(
        share: Int,
        paths: List<String>,
        targetShare: Int,
        dest: String,
        action: String,
        conflict: String
    ): JSONObject {
        val arr = JSONArray()
        paths.forEach { arr.put(it) }
        val body = JSONObject()
            .put("share", share)
            .put("paths", arr)
            .put("target_share", targetShare)
            .put("dest", dest)
            .put("action", action)
            .put("conflict", conflict)
        return postJson("/api/move-copy", body, 300000)
    }

    fun batchRenamePreview(
        share: Int,
        paths: List<String>,
        rule: JSONObject,
        conflict: String
    ): JSONObject {
        val arr = JSONArray()
        paths.forEach { arr.put(it) }
        val body = JSONObject()
            .put("share", share)
            .put("paths", arr)
            .put("rule", rule)
            .put("conflict", conflict)
        return postJson("/api/batch-rename/preview", body)
    }

    fun batchRenameItems(share: Int, items: JSONArray, conflict: String): JSONObject =
        postJson(
            "/api/batch-rename",
            JSONObject()
                .put("share", share)
                .put("items", items)
                .put("conflict", conflict),
            300000
        )

    fun undoBatchRename(share: Int): JSONObject =
        postJson("/api/batch-rename/undo", JSONObject().put("share", share))

    fun createMultiShare(
        share: Int,
        paths: List<String>,
        password: String,
        expireDays: Int,
        maxDownloads: Int,
        allowZip: Boolean,
        note: String
    ): JSONObject {
        val arr = JSONArray()
        paths.forEach { arr.put(it) }
        val body = JSONObject()
            .put("share", share)
            .put("paths", arr)
            .put("password", password)
            .put("expire_days", expireDays)
            .put("max_downloads", maxDownloads)
            .put("allow_zip", allowZip)
            .put("note", note)
        return postJson("/api/shares/create-multi", body).getJSONObject("link")
    }

    fun createCollectShare(
        share: Int,
        path: String,
        password: String,
        expireDays: Int,
        maxUploads: Int,
        maxFileSizeMb: Int,
        note: String
    ): JSONObject {
        val body = JSONObject()
            .put("share", share)
            .put("path", path)
            .put("password", password)
            .put("expire_days", expireDays)
            .put("max_uploads", maxUploads)
            .put("max_file_size", maxFileSizeMb)
            .put("note", note)
        return postJson("/api/shares/create-collect", body).getJSONObject("link")
    }

    fun setShareRevoked(id: String, revoked: Boolean): JSONObject =
        postJson("/api/shares/revoke", JSONObject().put("id", id).put("revoked", revoked))

    fun deleteShare(id: String): JSONObject =
        postJson("/api/shares/delete", JSONObject().put("id", id))

    fun shareUrl(id: String): String = base.trimEnd('/') + "/s/" + enc(id)
}
