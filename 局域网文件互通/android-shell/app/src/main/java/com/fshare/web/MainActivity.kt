package com.fshare.web

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.app.ProgressDialog
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.MediaStore
import android.view.View
import android.view.inputmethod.EditorInfo
import android.webkit.CookieManager
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import java.io.File
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.URL

class MainActivity : Activity() {

    private lateinit var web: WebView
    private lateinit var et: EditText
    private lateinit var bar: ProgressBar
    private lateinit var tvRoute: TextView
    private lateinit var prefs: android.content.SharedPreferences
    private var pending: ValueCallback<Array<Uri>>? = null

    /** 一台已保存的电脑：名称 / 内网 / 外网 / 智能选线 / 上次线路 */
    private data class PcProfile(
        var id: String,
        var label: String,
        var lan: String,
        var wan: String,
        var smart: Boolean,
        var route: String
    )

    private var profiles = mutableListOf<PcProfile>()
    private var activeId = ""

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        web = findViewById(R.id.web)
        et = findViewById(R.id.et)
        bar = findViewById(R.id.bar)
        tvRoute = findViewById(R.id.tvRoute)
        tvRoute.setOnClickListener { showRouteSwitch() }
        prefs = getSharedPreferences("shell", Context.MODE_PRIVATE)

        setupWeb()

        loadProfiles()
        val active = activeProfile()
        if (active == null) {
            // 第一次打开：先自动扫一下电脑，扫不到再用默认地址
            et.setText(DEFAULT_URL)
            scanServer()
        } else {
            et.setText(active.lan.ifBlank { active.wan }.ifBlank { DEFAULT_URL })
            connectSmart(active)
        }

        findViewById<TextView>(R.id.btnGo).setOnClickListener { go(et.text.toString()) }
        findViewById<TextView>(R.id.btnReload).setOnClickListener { web.reload() }
        findViewById<TextView>(R.id.btnHome).setOnClickListener { go(et.text.toString()) }
        findViewById<TextView>(R.id.btnMenu).setOnClickListener { showMenu() }
        et.setOnEditorActionListener { _, action, _ ->
            if (action == EditorInfo.IME_ACTION_GO || action == EditorInfo.IME_ACTION_DONE) {
                go(et.text.toString())
                true
            } else false
        }

        if (Build.VERSION.SDK_INT <= 28 &&
            checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), REQ_PERM)
        }

        // 连上之后悄悄问一下有没有新版本
        web.postDelayed({ checkUpdate() }, 2000)
    }

    private fun go(raw: String) {
        var u = raw.trim()
        if (u.isEmpty()) {
            toast("先填电脑地址，例如 192.168.1.32:8686")
            return
        }
        u = normUrl(u)
        et.setText(u)
        prefs.edit().putString("url", u).apply()
        if (prefs.getString("route", "").isNullOrEmpty()) {
            prefs.edit().putString("route", "manual").apply()
            updateRouteChip("manual")
        }
        web.loadUrl(u)
    }

    /** 统一成 http://host:port/，顺手给裸 IPv6 补方括号 */
    private fun normUrl(raw: String): String {
        var u = raw.trim()
        if (u.isEmpty()) return u
        if (!u.startsWith("http://") && !u.startsWith("https://")) u = "http://$u"
        val scheme = u.substringBefore("://")
        val rest = u.substringAfter("://").trimEnd('/')
        val slash = rest.indexOf('/')
        var hostPort = if (slash >= 0) rest.substring(0, slash) else rest
        val path = if (slash >= 0) rest.substring(slash + 1) else ""
        if (!hostPort.startsWith("[") && hostPort.count { it == ':' } > 1) hostPort = "[$hostPort]"
        return "$scheme://$hostPort" + if (path.isEmpty()) "/" else "/$path/"
    }

    // ------------------------------------------------------------ 多台电脑档案
    private fun newId(): String = java.util.UUID.randomUUID().toString().substring(0, 8)

    private fun activeProfile(): PcProfile? = profiles.firstOrNull { it.id == activeId }

    private fun loadProfiles() {
        val raw = prefs.getString("profiles", "").orEmpty()
        profiles.clear()
        if (raw.isNotBlank()) {
            try {
                val arr = org.json.JSONArray(raw)
                for (i in 0 until arr.length()) {
                    val o = arr.getJSONObject(i)
                    profiles.add(
                        PcProfile(
                            o.optString("id"), o.optString("label"), o.optString("lan"),
                            o.optString("wan"), o.optBoolean("smart", true), o.optString("route")
                        )
                    )
                }
            } catch (e: Exception) {
                profiles.clear()
            }
        }
        // 老版本单档迁移
        if (profiles.isEmpty()) {
            val lan = prefs.getString("lan", "").orEmpty()
            val wan = prefs.getString("wan", "").orEmpty()
            val url = prefs.getString("url", "").orEmpty()
            if (lan.isNotBlank() || wan.isNotBlank() || url.isNotBlank()) {
                profiles.add(
                    PcProfile(
                        newId(), "我的电脑",
                        lan.ifBlank { url }, wan,
                        prefs.getBoolean("smart", true),
                        prefs.getString("route", "").orEmpty()
                    )
                )
            }
        }
        activeId = prefs.getString("active_id", "").orEmpty()
        if (profiles.isNotEmpty() && profiles.none { it.id == activeId }) activeId = profiles.first().id
    }

    private fun saveProfiles() {
        val arr = org.json.JSONArray()
        profiles.forEach { p ->
            arr.put(
                org.json.JSONObject()
                    .put("id", p.id).put("label", p.label).put("lan", p.lan)
                    .put("wan", p.wan).put("smart", p.smart).put("route", p.route)
            )
        }
        prefs.edit().putString("profiles", arr.toString())
            .putString("active_id", activeId).apply()
    }

    /** 智能线路：先探局域网，连不上再走域名；force="lan"/"wan" 时强行只用那一条 */
    private fun connectSmart(p: PcProfile, force: String = "") {
        val smart = p.smart
        val lan = p.lan
        val wan = p.wan
        if (force == "lan" && lan.isBlank()) {
            toast("还没填局域网地址，先去「线路设置」里填")
            showRouteDialog(p)
            return
        }
        if (force == "wan" && wan.isBlank()) {
            toast("还没填外网域名，先去「线路设置」里填")
            showRouteDialog(p)
            return
        }
        if (!smart && force.isEmpty()) {
            go(et.text.toString())
            return
        }
        if (lan.isBlank() && wan.isBlank()) {
            go(et.text.toString())
            return
        }
        toast(if (force.isEmpty()) "正在选线路…" else "正在切到" + (if (force == "lan") "局域网" else "外网") + "…")
        Thread {
            var target = ""
            var label = ""
            if (force == "lan") {
                if (pingAt(lan, 7000)) { target = lan; label = "局域网" }
            } else if (force == "wan") {
                if (pingAt(wan, 9000)) { target = wan; label = "外网域名" }
            } else {
                if (lan.isNotBlank() && pingAt(lan, 1200)) {
                    target = lan; label = "局域网"
                } else if (wan.isNotBlank() && pingAt(wan, 7000)) {
                    target = wan; label = "外网域名"
                }
            }
            // 走域名连上、又不知道内网地址时，问服务端要内网 IP，下次在家直接走内网
            var lanFill = ""
            if (label == "外网域名" && lan.isBlank()) {
                val pj = pingJson(wan, 5000)
                if (pj != null) {
                    val ips = pj.optJSONArray("lan_ips")
                    val port = if (pj.has("port")) pj.optInt("port", 8686) else 8686
                    if (ips != null && ips.length() > 0) lanFill = ips.getString(0) + ":" + port
                }
            }
            val fill = lanFill
            runOnUiThread {
                if (target.isNotBlank()) {
                    if (fill.isNotBlank()) p.lan = fill
                    go(target)
                    val route = if (label == "局域网") "lan" else "wan"
                    p.route = route
                    activeId = p.id
                    saveProfiles()
                    updateRouteChip(route)
                    toast("已连接：${p.label} · $label")
                } else {
                    if (force.isNotEmpty()) {
                        toast(if (force == "lan") "局域网连不上：确认手机连的是家里 WiFi" else "外网连不上：检查电脑服务和域名解析")
                        return@runOnUiThread
                    }
                    val last = p.lan.ifBlank { p.wan }.ifBlank { prefs.getString("url", "").orEmpty() }
                    toast("局域网和域名都连不上，检查电脑服务")
                    if (last.isNotBlank()) go(last) else go(DEFAULT_URL)
                }
            }
        }.start()
    }

    /** 顶栏下面那条线路状态：内网 / 外网 / 手动，点一下可强行切换 */
    private fun updateRouteChip(route: String) {
        val cur = et.text.toString().trim()
        val target = if (cur.isNotBlank()) cur else prefs.getString("url", "").orEmpty()
        tvRoute.visibility = View.VISIBLE
        when (route) {
            "lan" -> {
                tvRoute.text = "线路：内网 · $target　点我切换"
                tvRoute.setTextColor(0xFF39D98A.toInt())
            }
            "wan" -> {
                tvRoute.text = "线路：外网 · $target　点我切换"
                tvRoute.setTextColor(0xFF6FB7FF.toInt())
            }
            else -> {
                tvRoute.text = "线路：手动 · $target　点我切换"
                tvRoute.setTextColor(0xFF9AA8B8.toInt())
            }
        }
    }

    /** 手动强行切换 */
    private fun showRouteSwitch() {
        val p = activeProfile()
        if (p == null) {
            toast("先添加一台电脑")
            return
        }
        val cur = p.route
        val items = ArrayList<String>()
        if (p.lan.isNotBlank()) items.add("强行切到局域网（${p.lan}）" + if (cur == "lan") " · 当前" else "")
        if (p.wan.isNotBlank()) items.add("强行切到外网（${p.wan}）" + if (cur == "wan") " · 当前" else "")
        items.add("重新自动选择（局域网优先）")
        items.add("编辑这台电脑")
        AlertDialog.Builder(this)
            .setTitle("切换线路 · ${p.label}")
            .setItems(items.toTypedArray()) { _, which ->
                when {
                    items[which].startsWith("强行切到局域网") -> connectSmart(p, "lan")
                    items[which].startsWith("强行切到外网") -> connectSmart(p, "wan")
                    items[which].startsWith("编辑") -> showRouteDialog(p)
                    else -> connectSmart(p)
                }
            }
            .show()
    }

    private fun pingAt(raw: String, timeoutMs: Int): Boolean = pingJson(raw, timeoutMs) != null

    /** 探一下这台电脑，成功返回 ping 的 JSON（含机器名、内网 IP） */
    private fun pingJson(raw: String, timeoutMs: Int): org.json.JSONObject? {
        return try {
            val c = URL(normUrl(raw) + "api/ping").openConnection() as HttpURLConnection
            c.connectTimeout = timeoutMs
            c.readTimeout = timeoutMs
            if (c.responseCode !in 200..299) {
                c.disconnect()
                return null
            }
            val text = c.inputStream.bufferedReader().use { it.readText() }
            c.disconnect()
            org.json.JSONObject(text)
        } catch (e: Exception) {
            null
        }
    }

    /** 新增 / 编辑一台电脑：名称 + 局域网地址 + 外网域名 + 自动选；edit 为空就是新增 */
    private fun showRouteDialog(edit: PcProfile? = null) {
        val density = resources.displayMetrics.density
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        val pad = (18 * density).toInt()
        box.setPadding(pad, pad / 2, pad, 0)
        val tip = TextView(this).apply {
            text = "在家填局域网地址，出门填域名；两个都填就自动选，局域网优先。"
            textSize = 12.5f
            setTextColor(0xFF8B9AAB.toInt())
            setPadding(0, 0, 0, (10 * density).toInt())
        }
        val etLabel = EditText(this).apply {
            hint = "电脑名称，如 台式机 / 笔记本"
            setText(edit?.label ?: "")
            setTextColor(0xFFE8EEF6.toInt())
            setTextSize(15f)
        }
        val etLan = EditText(this).apply {
            hint = "局域网地址  192.168.1.32:8686"
            setText(edit?.lan ?: "")
            setTextColor(0xFFE8EEF6.toInt())
            setTextSize(15f)
        }
        val etWan = EditText(this).apply {
            hint = "外网域名  example.com:8686"
            setText(edit?.wan ?: "")
            setTextColor(0xFFE8EEF6.toInt())
            setTextSize(15f)
        }
        val cb = CheckBox(this).apply {
            text = "自动选线路（局域网优先）"
            textSize = 13f
            isChecked = edit?.smart ?: true
        }
        box.addView(tip)
        box.addView(etLabel)
        box.addView(etLan)
        box.addView(etWan)
        box.addView(cb)
        AlertDialog.Builder(this)
            .setTitle(if (edit == null) "添加电脑" else "编辑电脑")
            .setView(box)
            .setPositiveButton("保存并连接") { _, _ ->
                val label = etLabel.text.toString().trim().ifBlank { "我的电脑" }
                val lan = etLan.text.toString().trim()
                val wan = etWan.text.toString().trim()
                if (lan.isBlank() && wan.isBlank()) {
                    toast("至少填一个地址（局域网或域名）")
                    return@setPositiveButton
                }
                val p = edit ?: PcProfile(newId(), label, lan, wan, cb.isChecked, "")
                p.label = label
                p.lan = lan
                p.wan = wan
                p.smart = cb.isChecked
                if (profiles.none { it.id == p.id }) {
                    profiles.add(p)
                    activeId = p.id
                }
                saveProfiles()
                connectSmart(p)
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun setupWeb() {
        val s = web.settings
        @Suppress("SetJavaScriptEnabled")
        s.javaScriptEnabled = true
        s.domStorageEnabled = true
        s.databaseEnabled = true
        s.useWideViewPort = true
        s.loadWithOverviewMode = true
        s.setSupportZoom(false)
        s.builtInZoomControls = false
        s.mediaPlaybackRequiresUserGesture = false
        s.cacheMode = WebSettings.LOAD_DEFAULT
        s.allowFileAccess = false
        s.allowContentAccess = true
        s.mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
        web.setBackgroundColor(0xFF0F1318.toInt())

        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                return openExternally(request.url.toString())
            }

            @Suppress("OverridingDeprecatedMember", "DEPRECATION")
            override fun shouldOverrideUrlLoading(view: WebView, url: String): Boolean {
                return openExternally(url)
            }
        }

        web.webChromeClient = object : WebChromeClient() {
            override fun onProgressChanged(view: WebView, newProgress: Int) {
                bar.progress = newProgress
                bar.visibility = if (newProgress >= 100) View.GONE else View.VISIBLE
            }

            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?
            ): Boolean {
                pending?.onReceiveValue(null)
                pending = filePathCallback
                return try {
                    val intent = Intent(Intent.ACTION_GET_CONTENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = "*/*"
                        putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                    }
                    startActivityForResult(Intent.createChooser(intent, "选择文件（可多选）"), REQ_FILES)
                    true
                } catch (e: Exception) {
                    pending = null
                    toast("打开文件选择器失败")
                    false
                }
            }
        }

        web.setDownloadListener { url, _, contentDisposition, mimeType, _ ->
            enqueueDownload(url, contentDisposition, mimeType)
        }
    }

    /** 非 http(s) 链接交给系统；http(s) 自己加载 */
    private fun openExternally(url: String): Boolean {
        if (url.startsWith("http://") || url.startsWith("https://")) return false
        return try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            true
        } catch (e: Exception) {
            toast("打不开这个链接")
            true
        }
    }

    // ---------------- 下载：图片进相册，其它进「网页版文件」 ----------------

    private data class DlJob(val url: String, val disposition: String?, val mime: String?)

    private val dlQueue = ArrayDeque<DlJob>()
    private var dlBusy = false
    private var dlBatch = 0
    private var dlOk = 0
    private var dlImg = 0

    /** 网页里连点多个下载时排队，一个下一个，不叠一堆进度框 */
    private fun enqueueDownload(url: String, disposition: String?, mime: String?) {
        if (Build.VERSION.SDK_INT <= 28 &&
            checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), REQ_PERM)
            toast("请先允许存储权限，再点一次下载")
            return
        }
        dlQueue.addLast(DlJob(url, disposition, mime))
        pumpDownload()
    }

    private fun pumpDownload() {
        if (dlBusy) return
        val job = dlQueue.removeFirstOrNull()
        if (job == null) {
            if (dlBatch > 1) {
                toast("已下载 $dlOk/$dlBatch：图片在相册「网页版图片」，其它在 下载/网页版文件")
                try {
                    AlertDialog.Builder(this)
                        .setTitle("已下载 $dlOk/$dlBatch")
                        .setMessage("图片 → 相册 › 网页版图片\n其它 → 文件管理 › 下载 › 网页版文件")
                        .setPositiveButton(if (dlImg > 0 && dlImg == dlOk) "打开相册" else "打开下载目录") { _, _ ->
                            if (dlImg > 0 && dlImg == dlOk) openAlbum() else openDownloads()
                        }
                        .setNegativeButton("关闭", null)
                        .show()
                } catch (e: Exception) {
                }
            }
            dlBatch = 0
            dlOk = 0
            dlImg = 0
            return
        }
        dlBusy = true
        dlBatch++
        runDownload(job)
    }

    private fun runDownload(job: DlJob) {
        val pd = ProgressDialog(this).apply {
            setTitle("下载中")
            isIndeterminate = true
            setCancelable(false)
        }
        pd.show()

        Thread {
            var tmp: File? = null
            try {
                val conn = URL(job.url).openConnection() as HttpURLConnection
                conn.connectTimeout = 15000
                conn.readTimeout = 60000
                conn.instanceFollowRedirects = true
                CookieManager.getInstance().getCookie(job.url)?.let { conn.setRequestProperty("Cookie", it) }

                // 文件名以服务器返回的 Content-Disposition 为准（支持中文 filename*）
                val cd = conn.getHeaderField("Content-Disposition") ?: job.disposition
                val mime = job.mime ?: conn.contentType
                val name = resolveName(job.url, cd, mime)
                runOnUiThread { pd.setMessage(name) }

                val total = conn.contentLengthLong
                if (total > 0) runOnUiThread {
                    pd.isIndeterminate = false
                    pd.max = 100
                }

                tmp = File(cacheDir, "dl_" + System.currentTimeMillis())
                conn.inputStream.use { input ->
                    tmp.outputStream().use { out ->
                        val buf = ByteArray(64 * 1024)
                        var done = 0L
                        var lastPct = -1
                        while (true) {
                            val n = input.read(buf)
                            if (n <= 0) break
                            out.write(buf, 0, n)
                            done += n
                            if (total > 0) {
                                val pct = (done * 100 / total).toInt()
                                if (pct != lastPct) {
                                    lastPct = pct
                                    runOnUiThread { pd.progress = pct }
                                }
                            }
                        }
                    }
                }

                val uri = publish(tmp, name, mime)
                val single = dlBatch <= 1
                runOnUiThread {
                    pd.dismiss()
                    if (uri == null) {
                        toast("保存失败：$name")
                    } else {
                        dlOk++
                        if (kindOf(mime) == "image") dlImg++
                        if (single) {
                            toast(savedHint(name, mime))
                            askOpen(uri, name, mime)
                        }
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    pd.dismiss()
                    toast("下载失败：" + (e.message ?: e.javaClass.simpleName))
                }
            } finally {
                try {
                    tmp?.delete()
                } catch (ignored: Exception) {
                }
                runOnUiThread {
                    dlBusy = false
                    pumpDownload()
                }
            }
        }.start()
    }

    /** 解析 Content-Disposition：优先 RFC5987 的 filename*=UTF-8''xxx，其次 filename="xxx" */
    private fun nameFromDisposition(cd: String?): String? {
        if (cd.isNullOrBlank()) return null
        val star = Regex("filename\\*\\s*=\\s*([^;]+)", RegexOption.IGNORE_CASE).find(cd)
        if (star != null) {
            var v = star.groupValues[1].trim().trim('"')
            val i = v.indexOf("''")
            if (i >= 0) v = v.substring(i + 2)
            try {
                v = java.net.URLDecoder.decode(v, "UTF-8")
            } catch (e: Exception) {
            }
            if (v.isNotBlank()) return v
        }
        val plain = Regex("filename\\s*=\\s*(\"([^\"]*)\"|([^;]+))", RegexOption.IGNORE_CASE).find(cd)
        if (plain != null) {
            val v = plain.groupValues[2].ifBlank { plain.groupValues[3] }.trim().trim('"')
            if (v.isNotBlank()) return v
        }
        return null
    }

    private fun resolveName(url: String, cd: String?, mime: String?): String {
        nameFromDisposition(cd)?.let { if (it.isNotBlank()) return it }
        var guess = URLUtil.guessFileName(url, cd, mime)
        if (!guess.contains('.') && url.contains("/api/zip")) guess += ".zip"
        return guess
    }

    private fun kindOf(mime: String?): String = when {
        mime == null -> "file"
        mime.startsWith("image/") -> "image"
        mime.startsWith("video/") -> "video"
        mime.startsWith("audio/") -> "audio"
        else -> "file"
    }

    private fun savedHint(name: String, mime: String?): String = when (kindOf(mime)) {
        "image" -> "已存进相册：图片 › 网页版图片"
        "video" -> "已存进相册：视频 › 网页版视频"
        "audio" -> "已保存到：音乐 › 网页版音乐"
        else -> if (name.endsWith(".zip", true)) "压缩包已存到：文件管理 › 下载 › 网页版文件" else "已保存到：文件管理 › 下载 › 网页版文件"
    }

    /** 把临时文件落到相册 / 下载目录，返回可直接打开的 Uri */
    private fun publish(tmp: File, name: String, mime: String?): Uri? {
        val kind = kindOf(mime)
        val mimeOrDefault = mime ?: "application/octet-stream"

        if (Build.VERSION.SDK_INT >= 29) {
            val collection = when (kind) {
                "image" -> MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
                "video" -> MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
                "audio" -> MediaStore.Audio.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
                else -> MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
            }
            val relDir = when (kind) {
                "image" -> Environment.DIRECTORY_PICTURES + "/网页版图片"
                "video" -> Environment.DIRECTORY_MOVIES + "/网页版视频"
                "audio" -> Environment.DIRECTORY_MUSIC + "/网页版音乐"
                else -> Environment.DIRECTORY_DOWNLOADS + "/网页版文件"
            }
            val values = ContentValues().apply {
                put(MediaStore.MediaColumns.DISPLAY_NAME, name)
                put(MediaStore.MediaColumns.MIME_TYPE, mimeOrDefault)
                put(MediaStore.MediaColumns.RELATIVE_PATH, relDir)
                put(MediaStore.MediaColumns.IS_PENDING, 1)
            }
            val uri = contentResolver.insert(collection, values) ?: return null
            contentResolver.openOutputStream(uri)?.use { out ->
                tmp.inputStream().use { it.copyTo(out, 64 * 1024) }
            } ?: return null
            val done = ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) }
            contentResolver.update(uri, done, null, null)
            return uri
        }

        @Suppress("DEPRECATION")
        val base = when (kind) {
            "image" -> Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_PICTURES)
            "video" -> Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MOVIES)
            "audio" -> Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MUSIC)
            else -> Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
        }
        val dir = File(base, when (kind) {
            "image" -> "网页版图片"
            "video" -> "网页版视频"
            "audio" -> "网页版音乐"
            else -> "网页版文件"
        }).apply { mkdirs() }
        val target = uniqueFile(dir, name)
        tmp.copyTo(target, overwrite = true)
        MediaScannerConnection.scanFile(this, arrayOf(target.absolutePath), null, null)
        return Uri.fromFile(target)
    }

    private fun uniqueFile(dir: File, name: String): File {
        var f = File(dir, name)
        if (!f.exists()) return f
        val dot = name.lastIndexOf('.')
        val stem = if (dot > 0) name.substring(0, dot) else name
        val ext = if (dot > 0) name.substring(dot) else ""
        var i = 1
        while (f.exists()) {
            f = File(dir, "$stem($i)$ext")
            i++
        }
        return f
    }

    private fun askOpen(uri: Uri, name: String, mime: String?) {
        val isMedia = kindOf(mime) == "image" || kindOf(mime) == "video"
        // 只给「打开文件夹 / 相册」这一个出口，不再问要不要直接打开文件
        AlertDialog.Builder(this)
            .setTitle("下载完成")
            .setMessage(name + "\n\n" + savedHint(name, mime))
            .setPositiveButton(if (isMedia) "打开相册" else "打开所在文件夹") { _, _ ->
                if (isMedia) openAlbum() else openDownloads()
            }
            .setNegativeButton("关闭", null)
            .show()
    }

    // ---------------- 菜单 ----------------

    private fun showMenu() {
        val items = arrayOf(
            "切换线路（内网 / 外网）",
            "我的电脑（多台切换）",
            "添加电脑",
            "编辑当前电脑",
            "扫描电脑（自动找）",
            "保存位置说明",
            "打开相册",
            "打开下载目录",
            "重新连接",
            "关于"
        )
        AlertDialog.Builder(this)
            .setTitle("FShare 网页版")
            .setItems(items) { _, which ->
                when (which) {
                    0 -> showRouteSwitch()
                    1 -> showProfileList()
                    2 -> showRouteDialog(null)
                    3 -> activeProfile()?.let { showRouteDialog(it) } ?: showRouteDialog(null)
                    4 -> scanServer()
                    5 -> showSaveInfo()
                    6 -> openAlbum()
                    7 -> openDownloads()
                    8 -> activeProfile()?.let { connectSmart(it) }
                    9 -> showAbout()
                }
            }
            .show()
    }

    /** 已保存电脑列表：点一台 → 二级菜单 连接 / 编辑 / 删除 */
    private fun showProfileList() {
        if (profiles.isEmpty()) {
            showRouteDialog(null)
            return
        }
        val items = ArrayList<String>()
        profiles.forEach { p ->
            val addr = listOf(p.lan, p.wan).filter { it.isNotBlank() }.joinToString(" · ")
            items.add("${p.label}（${addr.ifBlank { "未填地址" }}）" + if (p.id == activeId) " · 当前" else "")
        }
        AlertDialog.Builder(this)
            .setTitle("我的电脑（${profiles.size} 台）")
            .setItems(items.toTypedArray()) { _, which ->
                val p = profiles[which]
                val acts = arrayOf("连接这台", "编辑", "删除记录")
                AlertDialog.Builder(this)
                    .setTitle(p.label)
                    .setItems(acts) { _, a ->
                        when (a) {
                            0 -> connectSmart(p)
                            1 -> showRouteDialog(p)
                            2 -> AlertDialog.Builder(this)
                                .setTitle("删除记录")
                                .setMessage("只是从手机上删掉这台的记录，不会删电脑上的任何文件。")
                                .setPositiveButton("删除") { _, _ ->
                                    profiles.remove(p)
                                    if (activeId == p.id) activeId = profiles.firstOrNull()?.id ?: ""
                                    saveProfiles()
                                    toast("已删除记录")
                                }
                                .setNegativeButton("取消", null)
                                .show()
                        }
                    }
                    .show()
            }
            .show()
    }

    /** UDP 广播找电脑（和原生版同一套协议，端口 8687） */
    private fun scanServer() {
        toast("正在扫描同一 WiFi 下的电脑…")
        Thread {
            var found: String? = null
            var foundName = ""
            var sock: DatagramSocket? = null
            try {
                sock = DatagramSocket()
                sock.broadcast = true
                sock.soTimeout = 2000
                val payload = "FSHARE_DISCOVER".toByteArray()
                sock.send(DatagramPacket(payload, payload.size, InetAddress.getByName("255.255.255.255"), DISCOVERY_PORT))
                val buf = ByteArray(2048)
                val deadline = System.currentTimeMillis() + 3000
                while (System.currentTimeMillis() < deadline) {
                    val pkt = DatagramPacket(buf, buf.size)
                    try {
                        sock.receive(pkt)
                    } catch (e: Exception) {
                        break
                    }
                    val text = String(pkt.data, 0, pkt.length)
                    if (text.contains("\"port\"")) {
                        val m = Regex("\"port\"\\s*:\\s*(\\d+)").find(text)
                        val port = m?.groupValues?.get(1) ?: "8686"
                        foundName = Regex("\"host\"\\s*:\\s*\"([^\"]*)\"").find(text)?.groupValues?.get(1).orEmpty()
                        found = "http://" + pkt.address.hostAddress + ":" + port + "/"
                        break
                    }
                }
            } catch (e: Exception) {
            } finally {
                try {
                    sock?.close()
                } catch (ignored: Exception) {
                }
            }
            runOnUiThread {
                val url = found
                if (url != null) {
                    toast("找到电脑：$url")
                    val p = activeProfile()
                    if (p != null) {
                        p.lan = url
                        p.route = "lan"
                        saveProfiles()
                        connectSmart(p, "lan")
                    } else {
                        val np = PcProfile(newId(), foundName.ifBlank { "我的电脑" }, url, "", true, "lan")
                        profiles.add(np)
                        activeId = np.id
                        saveProfiles()
                        go(url)
                        updateRouteChip("lan")
                    }
                } else {
                    toast("没扫到：确认电脑服务在开、手机和电脑同一 WiFi，或手动填地址")
                    val cur = et.text.toString().trim()
                    if (!cur.contains(".") || web.url == null) {
                        et.setText(DEFAULT_URL)
                        web.loadUrl(DEFAULT_URL)
                    }
                }
            }
        }.start()
    }

    private fun showSaveInfo() {
        AlertDialog.Builder(this)
            .setTitle("下载存到哪里")
            .setMessage(
                "图片 → 相册「网页版图片」（Pictures/网页版图片）\n" +
                    "视频 → 相册「网页版视频」（Movies/网页版视频）\n" +
                    "音乐 → Music/网页版音乐\n" +
                    "其它文件、压缩包、APK → 文件管理「下载/网页版文件」\n\n" +
                    "多选下载图片时不打包，一张张原图直接进相册「网页版图片」。\n" +
                    "要自选任意保存文件夹，请用原生版 FShare 的“保存位置设置”。"
            )
            .setPositiveButton("打开相册") { _, _ -> openAlbum() }
            .setNegativeButton("关闭", null)
            .show()
    }

    private fun openAlbum() {
        try {
            startActivity(Intent(Intent.ACTION_MAIN).apply {
                addCategory(Intent.CATEGORY_APP_GALLERY)
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            })
        } catch (e: Exception) {
            toast("手机里没找到相册应用，去文件管理看 Pictures/FShare")
        }
    }

    /** 直接打开「下载/网页版文件」这个文件夹；不行再退到系统下载列表 */
    private fun openDownloads() {
        try {
            val folderId = Uri.encode("primary:Download/网页版文件")
            val uri = Uri.parse("content://com.android.externalstorage.documents/document/$folderId")
            if (openDirWithFilesApp(uri)) return
        } catch (e: Exception) {
        }
        try {
            startActivity(Intent(android.app.DownloadManager.ACTION_VIEW_DOWNLOADS))
        } catch (e: Exception) {
            toast("请用系统“文件管理”打开 下载/网页版文件")
        }
    }

    /** 优先点名系统「文件管理」，避免弹出网盘候选（百度网盘也注册了目录链接）；点不到才退回候选列表 */
    private fun openDirWithFilesApp(uri: Uri): Boolean {
        val dirType = "vnd.android.document/directory"
        val pkgs = listOf(
            "com.google.android.documentsui",
            "com.android.documentsui",
            "com.android.fileexplorer",
            "com.mi.android.globalFileexplorer",
            "com.android.filemanager",
            "com.sec.android.app.myfiles"
        )
        for (pkg in pkgs) {
            try {
                startActivity(Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(uri, dirType)
                    setPackage(pkg)
                })
                return true
            } catch (e: Exception) {
                // 没这个包，试下一个
            }
        }
        return try {
            startActivity(Intent(Intent.ACTION_VIEW).apply { setDataAndType(uri, dirType) })
            true
        } catch (e: Exception) {
            false
        }
    }

    // ---------------- 自动更新 ----------------

    private fun checkUpdate() {
        val raw = et.text.toString().trim()
        if (raw.isEmpty()) return
        val root = (if (raw.startsWith("http")) raw else "http://$raw").trimEnd('/')
        Thread {
            try {
                val conn = URL(root + "/api/version?pkg=" + packageName).openConnection() as HttpURLConnection
                conn.connectTimeout = 5000
                conn.readTimeout = 8000
                val text = conn.inputStream.bufferedReader().use { it.readText() }
                conn.disconnect()
                val app = org.json.JSONObject(text).optJSONObject("app") ?: return@Thread
                val vc = app.optInt("versionCode")
                val vn = app.optString("versionName")
                val url = app.optString("url")
                if (vc > BuildConfig.VERSION_CODE && url.isNotBlank() && prefs.getInt("skip_update", 0) < vc) {
                    runOnUiThread { askUpdate(vc, vn, root + url) }
                }
            } catch (e: Exception) {
                // 查不到就算了，不打扰
            }
        }.start()
    }

    private fun askUpdate(vc: Int, vn: String, url: String) {
        AlertDialog.Builder(this)
            .setTitle("发现新版本 $vn")
            .setMessage(
                "现在是 ${BuildConfig.VERSION_NAME}，电脑上有 $vn。\n\n" +
                    "下载完点通知栏那条即可安装，覆盖安装不会丢设置。"
            )
            .setPositiveButton("立即更新") { _, _ -> downloadUpdate(url, vn) }
            .setNeutralButton("这次跳过") { _, _ ->
                prefs.edit().putInt("skip_update", vc).apply()
                toast("已跳过 $vn")
            }
            .setNegativeButton("以后再说", null)
            .show()
    }

    private fun downloadUpdate(url: String, vn: String) {
        try {
            val dm = getSystemService(Context.DOWNLOAD_SERVICE) as android.app.DownloadManager
            val req = android.app.DownloadManager.Request(Uri.parse(url))
            req.setNotificationVisibility(android.app.DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            req.setMimeType("application/vnd.android.package-archive")
            req.setTitle("FShare 网页版 $vn 更新包")
            req.setDestinationInExternalPublicDir(
                Environment.DIRECTORY_DOWNLOADS,
                "文件互通文件/文件互通网页版更新_$vn.apk"
            )
            dm.enqueue(req)
            toast("正在下载 $vn，完成后点通知栏那条即可安装")
        } catch (e: Exception) {
            toast("更新包下载失败：${e.message}")
        }
    }

    private fun showAbout() {
        AlertDialog.Builder(this)
            .setTitle("关于")
            .setMessage(
                "FShare 网页版 1.9（套壳）\n\n" +
                    "• 内容和电脑端网页版完全一样，改网页无需重装 App\n" +
                    "• 可保存多台电脑，菜单「我的电脑（多台切换）」里点一台即切换\n" +
                    "• 线路设置：在家自动走局域网、出门自动走域名，不用手动改地址\n" +
                    "• 顶栏下面常驻一条线路状态（内网 / 外网 / 手动），点它或菜单第一项可强行切换线路\n" +
                    "• 用域名连上后会自动把电脑内网 IP 记下来，下次在家直接走内网\n" +
                    "• 上传支持多选；多选下载图片不打包，原图一张张进相册「网页版图片」\n" +
                    "• 其它文件进 文件管理「下载/网页版文件」，下完告诉你存在哪\n" +
                    "• 启动时自动问电脑有没有新版本，有就提示直接更新\n" +
                    "• 和原生版 FShare（2.11）包名不同，可以同时安装、各用各的\n\n" +
                    "原生版功能更全：自选保存文件夹、纯原生列表更快。"
            )
            .setPositiveButton("好", null)
            .show()
    }

    // ---------------- 回调 ----------------

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == REQ_FILES) {
            val cb = pending
            pending = null
            if (cb == null) {
                super.onActivityResult(requestCode, resultCode, data)
                return
            }
            if (resultCode != RESULT_OK || data == null) {
                cb.onReceiveValue(null)
                return
            }
            val picked = ArrayList<Uri>()
            val clip = data.clipData
            if (clip != null) {
                for (i in 0 until clip.itemCount) picked.add(clip.getItemAt(i).uri)
            }
            data.data?.let { picked.add(it) }
            cb.onReceiveValue(if (picked.isEmpty()) null else picked.toTypedArray())
            return
        }
        super.onActivityResult(requestCode, resultCode, data)
    }

    override fun onBackPressed() {
        if (web.canGoBack()) web.goBack() else super.onBackPressed()
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_SHORT).show()

    companion object {
        private const val REQ_FILES = 3001
        private const val REQ_PERM = 3002
        private const val DISCOVERY_PORT = 8687
        private const val DEFAULT_URL = "http://192.168.1.32:8686/"
    }
}
