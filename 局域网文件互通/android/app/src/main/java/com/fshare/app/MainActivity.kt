package com.fshare.app

import android.app.Activity
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.database.Cursor
import android.graphics.Color
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.DocumentsContract
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.text.InputType
import android.util.Log
import android.view.Gravity
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.webkit.MimeTypeMap
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.HorizontalScrollView
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.core.content.FileProvider
import androidx.recyclerview.widget.GridLayoutManager
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.RecyclerView
import java.io.File
import java.io.FileOutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 原生文件浏览：目录、图片网格、大图预览、多选、上传、下载、新建、删除、重命名。
 * 电脑端只当文件服务器（fshare.py），界面全在手机本地。
 */
class MainActivity : Activity() {

    private lateinit var rv: RecyclerView
    private lateinit var emptyView: TextView
    private lateinit var pathBar: LinearLayout
    private lateinit var pathScroll: android.widget.HorizontalScrollView
    private lateinit var shareBar: LinearLayout
    private lateinit var bottomBar: View
    private lateinit var selectBar: View
    private lateinit var selInfo: TextView
    private lateinit var progressRow: View
    private lateinit var progressBar: ProgressBar
    private lateinit var progressText: TextView
    private lateinit var connectPanel: View
    private lateinit var profileList: LinearLayout
    private lateinit var tvRoute: TextView
    private lateinit var routeChip: TextView
    private lateinit var tvScan: TextView
    private lateinit var scanList: LinearLayout
    private lateinit var btnUp: Button

    /** 一台已保存的电脑：名称 / 内网 / 外网 / 密码 / 智能选线 / 机器名 / 上次线路 */
    private data class PcProfile(
        var id: String,
        var label: String,
        var lan: String,
        var wan: String,
        var pwd: String,
        var smart: Boolean,
        var srvName: String,
        var route: String
    )

    private var profiles = mutableListOf<PcProfile>()
    private var activeId = ""

    private val prefs by lazy { getSharedPreferences("fshare", Context.MODE_PRIVATE) }

    private var shares: List<String> = emptyList()
    private var shareIndex = 0
    private var relPath = ""
    private var entries: List<Entry> = emptyList()
    private var grid = false
    private var selectMode = false
    private val selected = LinkedHashSet<String>()
    private val adapter = FileAdapter()
    private var canUpload = true
    private var canDelete = true

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        bind()
        wire()
        restore()
    }

    // ------------------------------------------------------------ 初始化
    private fun bind() {
        rv = findViewById(R.id.rv)
        emptyView = findViewById(R.id.empty)
        pathBar = findViewById(R.id.pathBar)
        pathScroll = findViewById(R.id.pathScroll)
        shareBar = findViewById(R.id.shareBar)
        bottomBar = findViewById(R.id.bottomBar)
        selectBar = findViewById(R.id.selectBar)
        selInfo = findViewById(R.id.selInfo)
        progressRow = findViewById(R.id.progressRow)
        progressBar = findViewById(R.id.progressBar)
        progressText = findViewById(R.id.progressText)
        connectPanel = findViewById(R.id.connectPanel)
        profileList = findViewById(R.id.profileList)
        tvRoute = findViewById(R.id.tvRoute)
        routeChip = findViewById(R.id.routeChip)
        tvScan = findViewById(R.id.tvScan)
        scanList = findViewById(R.id.scanList)
        btnUp = findViewById(R.id.btnUp)

        rv.layoutManager = LinearLayoutManager(this)
        rv.adapter = adapter
        grid = prefs.getBoolean("grid", false)
    }

    private fun wire() {
        btnUp.setOnClickListener {
            if (relPath.isEmpty()) toast("已经在共享根目录") else load(parentOf(relPath))
        }
        findViewById<Button>(R.id.btnRefresh).setOnClickListener { refreshNow() }
        findViewById<Button>(R.id.btnMore).setOnClickListener { showMore() }
        findViewById<Button>(R.id.btnUpload).setOnClickListener { chooseUpload() }
        findViewById<Button>(R.id.btnMkdir).setOnClickListener { askMkdir() }
        findViewById<Button>(R.id.btnSelect).setOnClickListener {
            if (entries.isEmpty()) return@setOnClickListener
            selectMode = true
            syncBars()
            adapter.notifyDataSetChanged()
        }
        findViewById<Button>(R.id.btnAll).setOnClickListener { toggleSelectAll() }
        findViewById<Button>(R.id.btnDl).setOnClickListener { downloadSelected() }
        findViewById<Button>(R.id.btnOrganize).setOnClickListener { organizeSelected() }
        findViewById<Button>(R.id.btnShare).setOnClickListener { shareSelected() }
        findViewById<Button>(R.id.btnDel).setOnClickListener { deleteSelected() }
        findViewById<Button>(R.id.btnCancel).setOnClickListener { exitSelect() }

        findViewById<Button>(R.id.btnConnect).setOnClickListener { openProfileDialog() }
        tvRoute.setOnClickListener { activeProfile()?.let { connect(it) } }
        routeChip.setOnClickListener { showRouteSwitch() }
        findViewById<Button>(R.id.btnScan).setOnClickListener { scanLan() }
        findViewById<Button>(R.id.btnCloseConnect).setOnClickListener {
            if (Api.base.isBlank()) toast("先连接电脑") else connectPanel.visibility = View.GONE
        }
    }

    private fun restore() {
        loadProfiles()
        renderProfileList()
        val p = activeProfile()
        if (p == null) {
            connectPanel.visibility = View.VISIBLE
        } else {
            connect(p)
        }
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
                            o.optString("wan"), o.optString("pwd"), o.optBoolean("smart", true),
                            o.optString("srvName"), o.optString("route")
                        )
                    )
                }
            } catch (e: Exception) {
                profiles.clear()
            }
        }
        // 老版本只存了单台：迁移成第一条档案
        if (profiles.isEmpty()) {
            val addr = prefs.getString("addr", "").orEmpty()
            val wan = prefs.getString("wan", "").orEmpty()
            if (addr.isNotBlank() || wan.isNotBlank()) {
                profiles.add(
                    PcProfile(
                        newId(), "我的电脑", addr, wan,
                        prefs.getString("pwd", "").orEmpty(),
                        prefs.getBoolean("smart", true),
                        prefs.getString("srvName", "").orEmpty(),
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
                    .put("wan", p.wan).put("pwd", p.pwd).put("smart", p.smart)
                    .put("srvName", p.srvName).put("route", p.route)
            )
        }
        prefs.edit().putString("profiles", arr.toString())
            .putString("active_id", activeId).apply()
    }

    /** 渲染已保存电脑列表：点一条直接连，长按出 连接/编辑/删除 */
    private fun renderProfileList() {
        profileList.removeAllViews()
        if (profiles.isEmpty()) {
            val empty = TextView(this)
            empty.text = "还没保存电脑。点下面「添加电脑」，或扫描局域网自动找。\n已保存的电脑长按可编辑地址或修改密码。"
            empty.setTextColor(Color.parseColor("#5E6C7C"))
            empty.textSize = 13f
            empty.setPadding(0, dp(8), 0, dp(8))
            profileList.addView(empty)
            return
        }
        profiles.forEach { p ->
            val row = LinearLayout(this)
            row.orientation = LinearLayout.HORIZONTAL
            row.gravity = Gravity.CENTER_VERTICAL
            val lp = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(58)
            )
            lp.bottomMargin = dp(8)
            row.layoutParams = lp

            val meta = LinearLayout(this)
            meta.orientation = LinearLayout.VERTICAL
            val metaLp = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            meta.layoutParams = metaLp
            val tvLabel = TextView(this)
            tvLabel.text = displayName(p)
            tvLabel.setTextColor(Color.parseColor("#E8EEF6"))
            tvLabel.textSize = 15f
            val addrParts = listOf(p.lan, p.wan).filter { it.isNotBlank() }
            val tvSub = TextView(this)
            tvSub.text = if (addrParts.isEmpty()) "未填地址" else addrParts.joinToString(" · ")
            tvSub.setTextColor(Color.parseColor("#8B9AAB"))
            tvSub.textSize = 12f
            meta.addView(tvLabel)
            meta.addView(tvSub)

            val badge = TextView(this)
            badge.text = when (p.route) {
                "lan" -> "内网"
                "wan" -> "外网"
                else -> "未连"
            }
            badge.textSize = 11f
            badge.setPadding(dp(10), dp(4), dp(10), dp(4))
            badge.setTextColor(
                Color.parseColor(when (p.route) {
                    "lan" -> "#39D98A"
                    "wan" -> "#6FB7FF"
                    else -> "#8B9AAB"
                })
            )

            row.addView(meta)
            row.addView(badge)
            row.setOnClickListener { connect(p) }
            row.setOnLongClickListener { showProfileActions(p); true }
            profileList.addView(row)
        }
    }

    private fun showProfileActions(p: PcProfile) {
        val items = arrayOf("连接这台", "重命名显示名称", "编辑地址 / 密码", "删除记录")
        AlertDialog.Builder(this)
            .setTitle(displayName(p))
            .setItems(items) { _, which ->
                when (which) {
                    0 -> connect(p)
                    1 -> askRenameProfile(p)
                    2 -> openProfileDialog(p)
                    3 -> AlertDialog.Builder(this)
                        .setTitle("删除记录")
                        .setMessage("只是从手机上删掉这台的记录，不会删电脑上的任何文件。")
                        .setPositiveButton("删除") { _, _ ->
                            val wasActive = activeId == p.id
                            profiles.remove(p)
                            if (wasActive) activeId = profiles.firstOrNull()?.id ?: ""
                            saveProfiles()
                            renderProfileList()
                            if (wasActive) updateRouteChip(p)
                            toast("已删除记录")
                        }
                        .setNegativeButton("取消", null)
                        .show()
                }
            }
            .show()
    }

    /** 主界面显示的电脑名：用户没改过默认名时，优先显示服务端机器名。 */
    private fun displayName(p: PcProfile?): String {
        if (p == null) return "未连接"
        val label = p.label.trim()
        if (label.isNotEmpty() && label != "我的电脑") return label
        val srvName = p.srvName.trim()
        if (srvName.isNotEmpty()) return srvName
        return label.ifEmpty { "我的电脑" }
    }

    /** 只修改这台手机上的显示备注，不修改 Windows 系统计算机名。 */
    private fun askRenameProfile(p: PcProfile) {
        val input = EditText(this)
        input.setText(p.label)
        input.setSelection(input.text.length)
        input.hint = "例如：店里台式机、笔记本、监控电脑"
        val lp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        lp.topMargin = dp(12)
        input.layoutParams = lp
        AlertDialog.Builder(this)
            .setTitle("修改电脑名称")
            .setMessage("这个名称只保存在当前手机上，用于区分连接的多台电脑。")
            .setView(input)
            .setPositiveButton("保存") { _, _ ->
                val name = input.text.toString().trim()
                if (name.isEmpty()) {
                    toast("名称不能为空")
                    return@setPositiveButton
                }
                if (name == p.label) return@setPositiveButton
                p.label = name
                saveProfiles()
                renderProfileList()
                updateRouteChip(p)
                toast("已修改电脑名称")
            }
            .setNegativeButton("取消", null)
            .show()
    }

    /** 新增 / 编辑一台电脑；edit 为空就是新增 */
    private fun openProfileDialog(edit: PcProfile? = null) {
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.setPadding(dp(4), dp(4), dp(4), dp(4))

        fun field(hint: String, value: String, password: Boolean = false): EditText {
            val e = EditText(this)
            e.hint = hint
            e.setText(value)
            e.setTextColor(Color.parseColor("#E8EEF6"))
            e.textSize = 15f
            e.setSingleLine(true)
            if (password) e.inputType = InputType.TYPE_TEXT_VARIATION_PASSWORD
            val lp = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
            )
            lp.topMargin = dp(12)
            e.layoutParams = lp
            return e
        }

        val etLabel = field("电脑名称，如 台式机 / 笔记本", edit?.label ?: "")
        val etLan = field("局域网地址  192.168.1.32:8686", edit?.lan ?: "")
        val etWan = field("外网域名（可留空）  example.com:8686", edit?.wan ?: "")
        val etPwd = field("访问密码（没设就留空）", edit?.pwd ?: "", password = true)
        val cbShowPwd = CheckBox(this).apply {
            text = "显示密码"
            setTextColor(Color.parseColor("#8B9AAB"))
            textSize = 13f
        }
        cbShowPwd.setOnCheckedChangeListener { _, on ->
            etPwd.inputType = if (on) {
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
            } else {
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            }
            etPwd.setSelection(etPwd.text.length)
        }
        val cb = CheckBox(this)
        cb.text = "自动选线路（局域网优先，连不上再用域名）"
        cb.setTextColor(Color.parseColor("#B9C6D6"))
        cb.textSize = 13f
        cb.isChecked = edit?.smart ?: true
        val cbLp = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        )
        cbLp.topMargin = dp(12)
        cb.layoutParams = cbLp

        listOf(etLabel, etLan, etWan, etPwd, cbShowPwd, cb).forEach { box.addView(it) }

        AlertDialog.Builder(this)
            .setTitle(if (edit == null) "添加电脑" else "编辑电脑")
            .setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("保存并连接") { _, _ ->
                val label = etLabel.text.toString().trim().ifBlank { "我的电脑" }
                val lan = etLan.text.toString().trim()
                val wan = etWan.text.toString().trim()
                if (lan.isBlank() && wan.isBlank()) {
                    toast("至少填一个地址（局域网或域名）")
                    return@setPositiveButton
                }
                val p = edit ?: PcProfile(newId(), label, lan, wan, etPwd.text.toString(), cb.isChecked, "", "")
                p.label = label
                p.lan = lan
                p.wan = wan
                p.pwd = etPwd.text.toString()
                p.smart = cb.isChecked
                if (profiles.none { it.id == p.id }) {
                    profiles.add(p)
                    activeId = p.id
                }
                saveProfiles()
                renderProfileList()
                connect(p)
            }
            .setNegativeButton("取消", null)
            .show()
    }

    /** 401/403：电脑端改了密码或保存的密码不对时，直接弹框重输，不用再长按进编辑 */
    private var authDialogId: String? = null
    private var updateDialog: AlertDialog? = null
    private var licenseDialog: AlertDialog? = null
    private var licenseInfo: org.json.JSONObject? = null

    private fun askPassword(p: PcProfile) {
        if (isFinishing) return
        if (authDialogId == p.id) return
        authDialogId = p.id
        // 密码框优先：更新提示若还在就先关掉，避免两个弹窗叠加（不写“跳过”，下次检查仍会提示）
        updateDialog?.takeIf { it.isShowing }?.dismiss()

        val pad = dp(18)
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, dp(6), pad, 0)
        }
        val tip = TextView(this).apply {
            text = "电脑端密码可能已修改，或这台电脑保存的密码不正确。\n输入当前密码后会保存并自动重连。"
            textSize = 13f
            setTextColor(Color.parseColor("#9AA8B8"))
        }
        val et = EditText(this).apply {
            hint = "访问密码（电脑端没设密码就清空）"
            setText(p.pwd)
            textSize = 15f
            setTextColor(Color.parseColor("#E8EEF6"))
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            setSelection(text.length)
        }
        val cbShow = CheckBox(this).apply {
            text = "显示密码"
            textSize = 13f
            setTextColor(Color.parseColor("#8B9AAB"))
        }
        cbShow.setOnCheckedChangeListener { _, on ->
            et.inputType = if (on) {
                InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
            } else {
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            }
            et.setSelection(et.text.length)
        }
        val err = TextView(this).apply {
            textSize = 12.5f
            setTextColor(Color.parseColor("#FF7A7A"))
            setPadding(0, dp(8), 0, 0)
        }
        box.addView(tip)
        box.addView(et)
        box.addView(cbShow)
        box.addView(err)

        val dlg = AlertDialog.Builder(this)
            .setTitle("需要密码 · ${p.label}")
            .setView(box)
            .setPositiveButton("保存并重连", null)
            .setNeutralButton("改地址", null)
            .setNegativeButton("取消", null)
            .create()
        dlg.setOnDismissListener { if (authDialogId == p.id) authDialogId = null }
        dlg.show()

        // 覆盖默认点击行为：密码不对时不关闭弹框，直接在框内提示并重试
        dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val pwd = et.text.toString()
            err.text = "正在验证…"
            Thread {
                try {
                    val tok = if (Api.base.isNotBlank()) Api.login(Api.base, pwd) else ""
                    runOnUiThread {
                        if (isFinishing || isDestroyed) return@runOnUiThread
                        p.pwd = pwd
                        saveProfiles()
                        renderProfileList()
                        if (tok.isNotBlank()) Api.token = tok
                        dlg.dismiss()
                        connect(p)
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        if (isFinishing || isDestroyed) return@runOnUiThread
                        err.text = if (e is Api.ApiException && e.isAuth) {
                            "密码不对，请重新输入"
                        } else {
                            "连不上电脑：${e.message ?: "网络错误"}"
                        }
                    }
                }
            }.start()
        }
        dlg.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener {
            dlg.dismiss()
            openProfileDialog(p)
        }
    }

    /** 试用/宽限结束后，服务端只允许浏览下载；写操作返回 license_readonly 时弹激活框。 */
    private fun showLicenseDialog(lic: org.json.JSONObject? = null) {
        if (isFinishing || isDestroyed) return
        licenseDialog?.takeIf { it.isShowing }?.dismiss()

        val mc = lic?.optString("machine_code").orEmpty()
        val message = lic?.optString("message")?.takeIf { it.isNotBlank() }
            ?: "试用和宽限期已结束，当前可浏览和下载文件；激活后可上传、删除、分享和修改设置。"
        val purchaseUrl = lic?.optString("purchase_url").orEmpty()

        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(8), dp(20), 0)
        }
        val input = EditText(this).apply {
            hint = "粘贴激活码 / 卡密"
            minLines = 2
            gravity = android.view.Gravity.TOP
        }
        box.addView(input)

        val negativeText = if (purchaseUrl.isNotBlank()) "购买激活码" else "关闭"
        val dlg = AlertDialog.Builder(this)
            .setTitle("FShare 只读模式")
            .setMessage(message + if (mc.isNotBlank()) "\n\n机器码：$mc" else "")
            .setView(box)
            .setPositiveButton("激活", null)
            .setNeutralButton("复制机器码", null)
            .setNegativeButton(negativeText, null)
            .setCancelable(true)
            .create()
        licenseDialog = dlg
        dlg.setOnDismissListener { if (licenseDialog === dlg) licenseDialog = null }
        dlg.show()
        dlg.findViewById<TextView>(android.R.id.message)?.setTextIsSelectable(true)

        dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val code = input.text.toString().trim()
            if (code.isBlank()) {
                toast("请先粘贴激活码")
                return@setOnClickListener
            }
            val btn = dlg.getButton(AlertDialog.BUTTON_POSITIVE)
            btn.isEnabled = false
            btn.text = "验证中…"
            Thread {
                try {
                    val res = Api.activateLicense(code)
                    runOnUiThread {
                        btn.isEnabled = true
                        btn.text = "激活"
                        if (res.optBoolean("ok")) {
                            licenseInfo = res.optJSONObject("license")
                            toast(res.optString("message", "激活成功"))
                            dlg.dismiss()
                            load(relPath)
                        } else {
                            toast(res.optString("error", "激活失败"))
                        }
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        btn.isEnabled = true
                        btn.text = "激活"
                        toast(e.message ?: "激活失败")
                    }
                }
            }.start()
        }

        dlg.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener {
            if (mc.isNotBlank()) {
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("FShare机器码", mc))
                toast("机器码已复制")
            }
        }

        dlg.getButton(AlertDialog.BUTTON_NEGATIVE).setOnClickListener {
            if (purchaseUrl.isBlank()) {
                dlg.dismiss()
                return@setOnClickListener
            }
            val buyItems = arrayOf("复制购买链接（推荐）", "用系统浏览器打开")
            AlertDialog.Builder(this)
                .setTitle("购买激活码")
                .setItems(buyItems) { _, which ->
                    when (which) {
                        0 -> {
                            copyText("FShare购买链接", purchaseUrl)
                            toast("链接已复制，请用手机自带浏览器打开；不要在微信内置浏览器中打开")
                        }
                        1 -> {
                            try {
                                startActivity(
                                    Intent(Intent.ACTION_VIEW, Uri.parse(purchaseUrl))
                                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                                )
                            } catch (e: Exception) {
                                copyText("FShare购买链接", purchaseUrl)
                                toast("无法调起浏览器，购买链接已复制")
                            }
                        }
                    }
                }
                .show()
        }
    }

    private fun showLicenseCenter() {
        val cached = licenseInfo
        if (cached != null) {
            showLicenseDialog(cached)
            return
        }
        io({
            val res = Api.licenseStatus()
            licenseInfo = res.optJSONObject("license")
            runOnUiThread { showLicenseDialog(licenseInfo) }
        }, { msg ->
            runOnUiThread { toast("授权状态获取失败：$msg") }
        })
    }

    /** 统一成 http://host:port，顺手补上 IPv6 的方括号 */
    private fun normalizeBase(raw: String): String? {
        var a = raw.trim()
        if (a.isEmpty()) return null
        if (!a.startsWith("http://") && !a.startsWith("https://")) a = "http://$a"
        val uri = Uri.parse(a)
        val host = uri.host ?: return null
        if (host.isBlank()) return null
        val port = if (uri.port > 0) uri.port else 8686
        val shown = if (host.contains(":") && !host.startsWith("[")) "[$host]" else host
        return "http://$shown:$port"
    }

    // ------------------------------------------------------------ 连接（智能选线路）
    /** @param force "lan"/"wan" = 强行只用这条线路；空 = 按 smart 自动挑 */
    private fun connect(p: PcProfile, force: String = "") {
        val lan = p.lan.trim()
        val wan = p.wan.trim()
        val pwd = p.pwd
        val smart = p.smart
        if (lan.isEmpty() && wan.isEmpty()) {
            toast("先填地址，例如 192.168.1.32:8686")
            connectPanel.visibility = View.VISIBLE
            return
        }
        if (force == "lan" && lan.isEmpty()) {
            toast("还没填局域网地址")
            connectPanel.visibility = View.VISIBLE
            return
        }
        if (force == "wan" && wan.isEmpty()) {
            toast("还没填外网域名")
            connectPanel.visibility = View.VISIBLE
            return
        }
        // 候选顺序：局域网优先 → 域名兜底；关掉智能就只用填了的那一个
        val cands = ArrayList<Pair<String, String>>()
        when {
            force == "lan" -> cands.add(lan to "局域网")
            force == "wan" -> cands.add(wan to "外网")
            smart -> {
                if (lan.isNotEmpty()) cands.add(lan to "局域网")
                if (wan.isNotEmpty()) cands.add(wan to "外网")
            }
            else -> {
                if (lan.isNotEmpty()) cands.add(lan to "局域网") else cands.add(wan to "外网")
            }
        }

        showProgress(if (force.isNotEmpty()) "正在切到${if (force == "lan") "局域网" else "外网"}…" else "正在选线路…", 0)
        io({
            val knownName = p.srvName
            var base = ""
            var label = ""
            var srvName = ""
            var cost = 0L
            var lastErr = "没有可用地址"
            var pingJson: org.json.JSONObject? = null
            for ((raw, lb) in cands) {
                val b = normalizeBase(raw)
                if (b == null) { lastErr = "$lb 地址格式不对"; continue }
                val t0 = System.currentTimeMillis()
                // 只有一个地址时给足时间（可能是域名，DNS 解析慢）；两个候选时内网给短超时，快速回落
                val timeout = if (cands.size <= 1) 9000 else if (lb == "局域网") 1500 else 9000
                val ping = Api.pingAt(b, timeout)
                if (ping == null) { lastErr = "$lb 连不上（$raw）"; continue }
                val name = ping.optString("name")
                // 内网 IP 可能被别的设备占用，用机器名校验一下
                if (lb == "局域网" && knownName.isNotEmpty() && name.isNotEmpty() && name != knownName) {
                    lastErr = "局域网那台不是你的电脑（$name）"
                    continue
                }
                base = b; label = lb; srvName = name; pingJson = ping
                cost = System.currentTimeMillis() - t0
                break
            }
            if (base.isEmpty()) throw Api.ApiException(lastErr)

            Api.base = base
            Api.token = if (pwd.isBlank()) "" else Api.login(base, pwd)
            // 版本检查接口免登录，提前发：就算密码已改进不了列表，也能收到新版本提示
            checkUpdate()
            val info = Api.info()
            val arr = info.optJSONArray("shares")
            val names = ArrayList<String>()
            if (arr != null) for (i in 0 until arr.length()) names.add(arr.getJSONObject(i).optString("name"))
            canUpload = info.optBoolean("allow_upload", true)
            canDelete = info.optBoolean("allow_delete", true)
            licenseInfo = info.optJSONObject("license")
            // 走域名连上时，服务端会告诉我们内网 IP，顺手把局域网那格填上，下次在家就自动走内网
            var lanToSave = lan
            if (normalizeBase(lan) == null) {
                val ips = pingJson?.optJSONArray("lan_ips")
                val port = pingJson?.optInt("port", 8686) ?: 8686
                if (ips != null && ips.length() > 0) lanToSave = ips.getString(0) + ":" + port
            }
            val finalLan = lanToSave
            runOnUiThread {
                hideProgress()
                shares = names
                if (shares.isEmpty()) {
                    toast("电脑端还没配置共享目录")
                    connectPanel.visibility = View.VISIBLE
                    return@runOnUiThread
                }
                // 回写档案：内网 IP 自动补全、机器名、本次线路
                p.lan = finalLan
                p.wan = wan
                p.srvName = srvName
                p.route = if (label == "局域网") "lan" else "wan"
                activeId = p.id
                saveProfiles()
                renderProfileList()
                prefs.edit()
                    .putString("addr", finalLan)
                    .putString("wan", wan)
                    .putBoolean("smart", smart)
                    .putString("pwd", pwd)
                    .putString("base", Api.base)
                    .putString("srvName", srvName)
                    .putString("route", p.route)
                    .apply()
                updateRouteChip(p)
                tvRoute.text = "已连接：${displayName(p)} · $label · ${base.removePrefix("http://")}（${cost}ms）· 点这里可切换线路或改名"
                connectPanel.visibility = View.GONE
                shareIndex = 0
                buildShareBar()
                load("")
                if (licenseInfo?.optBoolean("readonly") == true) {
                    showLicenseDialog(licenseInfo)
                }
                if (label == "外网" && smart) toast("当前走外网域名，在家连 WiFi 会自动用局域网更快")
            }
        }, { msg ->
            runOnUiThread {
                hideProgress()
                connectPanel.visibility = View.VISIBLE
                toast("连接失败：$msg")
            }
        }, {
            // 401/403：密码被改或不对，直接给修改框，而不是只闪一句 toast
            runOnUiThread {
                hideProgress()
                connectPanel.visibility = View.VISIBLE
                askPassword(p)
            }
        })
    }

    /** 顶栏当前电脑 + 内网/外网小牌子，点一下可切换线路或改名。 */
    private fun updateRouteChip(p: PcProfile?) {
        if (p == null || Api.base.isBlank()) {
            routeChip.visibility = View.GONE
            routeChip.text = ""
            return
        }
        routeChip.visibility = View.VISIBLE
        val routeText = if (p.route == "wan") "外网" else "内网"
        routeChip.text = "${displayName(p)} · $routeText"
        if (p.route == "wan") {
            routeChip.setTextColor(Color.parseColor("#6FB7FF"))
            routeChip.background = android.graphics.drawable.GradientDrawable().apply {
                cornerRadius = dp(13).toFloat()
                setColor(Color.parseColor("#1B2634"))
            }
        } else {
            routeChip.setTextColor(Color.parseColor("#39D98A"))
            routeChip.background = android.graphics.drawable.GradientDrawable().apply {
                cornerRadius = dp(13).toFloat()
                setColor(Color.parseColor("#1C2A24"))
            }
        }
    }

    /** 手动强行切换线路，也提供当前电脑改名入口。 */
    private fun showRouteSwitch() {
        val p = activeProfile()
        if (p == null) {
            toast("先添加一台电脑")
            return
        }
        val cur = p.route
        val items = ArrayList<String>()
        var lanIndex = -1
        var wanIndex = -1
        if (p.lan.isNotEmpty()) {
            lanIndex = items.size
            items.add("强行切到局域网（${p.lan}）" + if (cur == "lan") " · 当前" else "")
        }
        if (p.wan.isNotEmpty()) {
            wanIndex = items.size
            items.add("强行切到外网（${p.wan}）" + if (cur == "wan") " · 当前" else "")
        }
        val autoIndex = items.size
        items.add("重新自动选择（局域网优先）")
        val renameIndex = items.size
        items.add("重命名显示名称")
        val editIndex = items.size
        items.add("编辑地址 / 密码")
        AlertDialog.Builder(this)
            .setTitle("当前电脑：${displayName(p)}")
            .setItems(items.toTypedArray()) { _, which ->
                when (which) {
                    lanIndex -> connect(p, "lan")
                    wanIndex -> connect(p, "wan")
                    renameIndex -> askRenameProfile(p)
                    editIndex -> openProfileDialog(p)
                    autoIndex -> connect(p)
                }
            }
            .show()
    }

    // ------------------------------------------------------------ 自动更新
    /** 连上电脑后问一句有没有新版本，有就提示一键下载 */
    private fun checkUpdate() {
        if (Api.base.isBlank()) return
        io({
            val j = Api.getJson("/api/version?pkg=" + Api.enc(packageName))
            val app = j.optJSONObject("app")
            if (app != null) {
                val vc = app.optInt("versionCode")
                val vn = app.optString("versionName")
                val url = app.optString("url")
                if (vc > BuildConfig.VERSION_CODE && url.isNotBlank() &&
                    prefs.getInt("skip_update", 0) < vc
                ) {
                    runOnUiThread {
                        // 正在要求输密码时不叠更新框；本次不写跳过，连上后下一轮检查还会提示
                        if (authDialogId == null) askUpdate(vc, vn, Api.base + url)
                    }
                }
            }
        }, { _ ->
            // 查版本失败就静默，不打扰
        })
    }

    private fun askUpdate(vc: Int, vn: String, url: String) {
        if (isFinishing || authDialogId != null) return
        try {
            val dlg = AlertDialog.Builder(this)
                .setTitle("发现新版本 $vn")
                .setMessage(
                    "现在是 ${BuildConfig.VERSION_NAME}，电脑上有 $vn。\n\n" +
                        "下载完在通知栏点一下就能安装；覆盖安装不会丢设置和保存位置。"
                )
                .setPositiveButton("立即更新") { _, _ -> downloadUpdate(url, vn) }
                .setNeutralButton("这次跳过") { _, _ ->
                    prefs.edit().putInt("skip_update", vc).apply()
                    toast("已跳过 $vn，下次启动不再提醒")
                }
                .setNegativeButton("以后再说", null)
                .create()
            updateDialog = dlg
            dlg.setOnDismissListener { if (updateDialog === dlg) updateDialog = null }
            dlg.show()
        } catch (ex: Exception) {
            Log.w("FShare", "更新提示失败", ex)
        }
    }

    private fun downloadUpdate(url: String, vn: String) {
        try {
            val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            val req = DownloadManager.Request(Uri.parse(url))
            req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            req.setMimeType("application/vnd.android.package-archive")
            req.setTitle("FShare $vn 更新包")
            req.setDestinationInExternalPublicDir(
                Environment.DIRECTORY_DOWNLOADS,
                "文件互通文件/文件互通更新_$vn.apk"
            )
            dm.enqueue(req)
            toast("正在下载 $vn，完成后点通知栏那条即可安装")
        } catch (ex: Exception) {
            toast("更新包下载失败：${ex.message}")
        }
    }

    /** 和电脑端一致：sha256("fshare:"+密码) 前 40 位 */    private fun token(pwd: String): String {
        val md = MessageDigest.getInstance("SHA-256")
        val bytes = md.digest(("fshare:" + pwd).toByteArray(Charsets.UTF_8))
        return bytes.joinToString("") { "%02x".format(it.toInt() and 0xFF) }.substring(0, 40)
    }

    private fun buildShareBar() {
        shareBar.removeAllViews()
        shares.forEachIndexed { i, name ->
            val b = Button(this)
            b.text = name
            b.textSize = 13f
            b.isAllCaps = false
            b.minimumWidth = 0
            b.minWidth = 0
            b.setPadding(dp(14), 0, dp(14), 0)
            val lp = LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, dp(34))
            lp.marginEnd = dp(8)
            b.layoutParams = lp
            b.backgroundTintList = ColorStateList.valueOf(
                Color.parseColor(if (i == shareIndex) "#3F9CFF" else "#222C37")
            )
            b.setTextColor(if (i == shareIndex) Color.WHITE else Color.parseColor("#8B9AAB"))
            b.setOnClickListener {
                if (i == shareIndex) return@setOnClickListener
                shareIndex = i
                buildShareBar()
                load(prefs.getString("last_$i", "").orEmpty())
            }
            shareBar.addView(b)
        }
    }

    // ------------------------------------------------------------ 目录
    private fun load(rel: String) {
        showProgress("读取目录…", 0)
        io({
            val list = Api.list(shareIndex, rel)
            runOnUiThread {
                hideProgress()
                entries = list
                relPath = rel
                exitSelect()
                render()
                prefs.edit().putString("last_$shareIndex", rel).apply()
            }
        }, { msg ->
            runOnUiThread {
                hideProgress()
                toast("读取失败：$msg")
            }
        }, {
            // 使用过程中电脑端改了密码：列表请求 401，也直接弹重输框
            runOnUiThread {
                hideProgress()
                activeProfile()?.let { askPassword(it) }
            }
        })
    }

    private fun render() {
        buildBreadcrumb()
        val isGrid = grid
        rv.layoutManager = if (isGrid) GridLayoutManager(this, 3) else LinearLayoutManager(this)
        val isEmpty = entries.isEmpty()
        emptyView.visibility = if (isEmpty) View.VISIBLE else View.GONE
        rv.visibility = if (isEmpty) View.GONE else View.VISIBLE
        adapter.notifyDataSetChanged()
        rv.scrollToPosition(0)
    }

    private fun parentOf(rel: String): String =
        if (rel.contains("/")) rel.substringBeforeLast("/") else ""

    /** 顶栏路径：一级一级都能点，点「桌面」直接回共享根，点中间某级直接跳到那一层 */
    private fun buildBreadcrumb() {
        pathBar.removeAllViews()
        if (shares.isEmpty()) {
            addCrumb("还未连接", null)
            return
        }
        val base = shares.getOrElse(shareIndex) { "共享" }
        val parts = if (relPath.isEmpty()) emptyList() else relPath.split("/")
        // 共享根：不在根目录时可点
        addCrumb(base, if (parts.isEmpty()) null else "")
        var acc = ""
        parts.forEachIndexed { i, name ->
            addSep()
            acc = if (acc.isEmpty()) name else "$acc/$name"
            val last = i == parts.size - 1
            addCrumb(name, if (last) null else acc)
        }
        // 路径长了自动滚到最右，先看到当前目录
        pathScroll.post { pathScroll.fullScroll(View.FOCUS_RIGHT) }
    }

    /** target 为 null 表示当前这一级（不可点，白色加粗）；否则点它跳到 target 目录 */
    private fun addCrumb(text: String, target: String?) {
        val tv = TextView(this)
        tv.text = text
        tv.textSize = 14f
        tv.maxLines = 1
        tv.setSingleLine(true)
        tv.setPadding(dp(3), dp(6), dp(3), dp(6))
        if (target == null) {
            tv.setTextColor(Color.parseColor("#E8EEF6"))
            tv.setTypeface(null, android.graphics.Typeface.BOLD)
        } else {
            tv.setTextColor(Color.parseColor("#3F9CFF"))
            tv.setOnClickListener { load(target) }
        }
        pathBar.addView(tv)
    }

    private fun addSep() {
        val tv = TextView(this)
        tv.text = "/"
        tv.textSize = 14f
        tv.setTextColor(Color.parseColor("#5E6C7C"))
        tv.setPadding(dp(1), 0, dp(1), 0)
        pathBar.addView(tv)
    }

    /** 真刷新：重新问一次共享目录 + 重新读当前目录，并给出条数反馈 */
    private fun refreshNow() {
        if (Api.base.isBlank()) {
            toast("先连接电脑")
            return
        }
        val share = shareIndex
        val rel = relPath
        showProgress("刷新中…", 0)
        io({
            val info = Api.info()
            val names = ArrayList<String>()
            val arr = info.optJSONArray("shares")
            if (arr != null) for (i in 0 until arr.length()) names.add(arr.getJSONObject(i).optString("name"))
            licenseInfo = info.optJSONObject("license")
            val list = Api.list(share, rel)
            runOnUiThread {
                hideProgress()
                if (names.isNotEmpty() && names != shares) {
                    shares = names
                    if (share >= shares.size) shareIndex = 0
                    buildShareBar()
                }
                entries = list
                render()
                toast("已刷新，共 ${list.size} 项")
            }
        }, { msg ->
            runOnUiThread {
                hideProgress()
                toast("刷新失败：$msg")
            }
        })
    }

    // ------------------------------------------------------------ 交互
    private fun open(e: Entry) {
        when {
            e.dir -> load(e.rel)
            e.kind == "image" -> openViewer(e)
            e.kind == "text" -> openText(e)
            e.kind == "video" || e.kind == "audio" -> openMediaStream(e)
            else -> previewCached(e)
        }
    }

    /**
     * 单击文件只做临时预览：文件进 cacheDir，不写入下载目录/相册；
     * 用户在多选状态下点“下载”才走正式保存链路。
     */
    private fun previewCached(e: Entry) {
        showProgress("正在打开：${e.name}", 0)
        Thread {
            var tmp: File? = null
            try {
                val mime = mimeOf(e.name)
                val safeName = e.name.replace(Regex("[^A-Za-z0-9._-]"), "_").take(90)
                tmp = File(cacheDir, "preview_${System.currentTimeMillis()}_$safeName")
                FileOutputStream(tmp).use { o ->
                    Api.downloadTo(shareIndex, e.rel, o) { p ->
                        runOnUiThread { showProgress("正在打开：${e.name}  $p%", p) }
                    }
                }
                val uri = FileProvider.getUriForFile(
                    this, "$packageName.fileprovider", tmp
                )
                val view = Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(uri, mime)
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                val canOpen = packageManager.queryIntentActivities(view, 0).isNotEmpty()
                runOnUiThread {
                    hideProgress()
                    if (canOpen) {
                        try {
                            startActivity(Intent.createChooser(view, "用哪个应用打开 ${e.name}"))
                        } catch (ex: Exception) {
                            fallbackOpen(e)
                        }
                    } else {
                        fallbackOpen(e)
                    }
                }
            } catch (ex: Exception) {
                Log.w("FShare", "下载后打开失败", ex)
                runOnUiThread {
                    hideProgress()
                    toast("打开失败：${ex.message ?: "网络错误"}")
                }
            }
        }.start()
    }

    /** 系统无法直接预览时，不自动落盘；由用户明确选择是否正式下载。 */
    private fun fallbackOpen(e: Entry) {
        if (e.kind == "text") {
            openText(e)
            return
        }
        try {
            AlertDialog.Builder(this)
                .setTitle("不能直接预览")
                .setMessage("手机上没有能打开此文件的应用。需要下载到「下载 › 文件互通文件」后再用其他应用打开吗？")
                .setPositiveButton("下载") { _, _ -> download(e) }
                .setNegativeButton("取消", null)
                .show()
        } catch (ex: Exception) {
            Log.w("FShare", "提示失败", ex)
        }
    }

    /** 文本类直接在 App 里当记事本看，不先下载 */
    private fun openText(e: Entry) {
        val i = Intent(this, TextActivity::class.java)
        i.putExtra("share", shareIndex)
        i.putExtra("rel", e.rel)
        i.putExtra("name", e.name)
        startActivityForResult(i, REQ_PREVIEW_ACTION)
    }

    private fun openViewer(e: Entry) {
        val imgs = entries.filter { it.kind == "image" }
        val idx = imgs.indexOfFirst { it.rel == e.rel }.coerceAtLeast(0)
        val intent = Intent(this, ViewerActivity::class.java)
        intent.putExtra("share", shareIndex)
        intent.putExtra("index", idx)
        intent.putStringArrayListExtra("rels", ArrayList(imgs.map { it.rel }))
        intent.putStringArrayListExtra("names", ArrayList(imgs.map { it.name }))
        intent.putExtra(ViewerActivity.EXTRA_CAN_DELETE, canDelete)
        startActivityForResult(intent, REQ_PREVIEW_ACTION)
    }

    private fun openMediaStream(e: Entry) {
        val mime = if (e.kind == "audio") "audio/*" else "video/*"
        try {
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(Uri.parse(Api.fileUrl(shareIndex, e.rel, false)), mime)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            startActivity(intent)
        } catch (ex: Exception) {
            // 个别播放器不能直接吃带鉴权参数的网络地址，走临时缓存预览；仍不写入下载目录。
            previewCached(e)
        }
    }

    private fun enterSelect(rel: String) {
        selectMode = true
        selected.add(rel)
        syncBars()
        adapter.notifyDataSetChanged()
    }

    private fun toggleSelect(rel: String) {
        if (selected.contains(rel)) selected.remove(rel) else selected.add(rel)
        if (selected.isEmpty()) exitSelect() else {
            syncBars()
            adapter.notifyDataSetChanged()
        }
    }

    private fun exitSelect() {
        selectMode = false
        selected.clear()
        syncBars()
        adapter.notifyDataSetChanged()
    }

    private fun syncBars() {
        bottomBar.visibility = if (selectMode) View.GONE else View.VISIBLE
        selectBar.visibility = if (selectMode) View.VISIBLE else View.GONE
        selInfo.text = "选${selected.size}"
        findViewById<Button>(R.id.btnDel).visibility = if (canDelete) View.VISIBLE else View.GONE
        findViewById<Button>(R.id.btnOrganize).apply {
            isEnabled = selected.isNotEmpty()
            alpha = if (selected.isNotEmpty()) 1f else 0.42f
        }
        findViewById<Button>(R.id.btnShare).apply {
            isEnabled = selected.isNotEmpty()
            alpha = if (selected.isNotEmpty()) 1f else 0.42f
            text = if (selected.size > 1) "分享${selected.size}" else "分享"
        }
    }

    private fun toggleSelectAll() {
        if (selected.size >= entries.size) selected.clear()
        else entries.forEach { selected.add(it.rel) }
        if (selected.isEmpty()) exitSelect() else {
            syncBars()
            adapter.notifyDataSetChanged()
        }
    }

    private fun shareSelected() {
        if (selected.isEmpty()) {
            toast("请先选择文件或文件夹")
            return
        }
        if (selected.size == 1) {
            val rel = selected.first()
            val name = entries.firstOrNull { it.rel == rel }?.name
                ?: rel.substringAfterLast('/')
            askCreateShare(rel, name)
        } else {
            askCreateMultiShare(selected.toList())
        }
    }

    private fun organizeSelected() {
        val rels = selected.toList()
        if (rels.isEmpty()) {
            toast("请先选择文件或文件夹")
            return
        }
        val labels = mutableListOf("压缩为 ZIP", "批量改名", "复制到其他文件夹", "移动到其他文件夹")
        val singleEntry = if (rels.size == 1) {
            entries.firstOrNull { it.rel == rels.first() }
        } else null
        val singleDir = singleEntry?.dir == true
        val singleArchive = singleEntry?.let { !it.dir && isArchiveName(it.name) } == true
        if (singleArchive) labels.add(1, "解压文件…")
        if (singleDir) labels.add("为此文件夹创建收集链接")
        AlertDialog.Builder(this)
            .setTitle("已选 ${rels.size} 项")
            .setItems(labels.toTypedArray()) { _, which ->
                when (labels[which]) {
                    "压缩为 ZIP" -> compressSelected(rels)
                    "解压文件…" -> singleEntry?.let { extractEntry(it) }
                    "批量改名" -> askBatchRename(rels)
                    "复制到其他文件夹" -> showDestPicker("copy", rels, shareIndex, "")
                    "移动到其他文件夹" -> showDestPicker("move", rels, shareIndex, "")
                    "为此文件夹创建收集链接" -> askCreateCollect(
                        rels.first(),
                        rels.first().substringAfterLast('/')
                    )
                }
            }
            .show()
    }

    private fun downloadSelected() {
        val targets = entries.filter { selected.contains(it.rel) && !it.dir }
        if (targets.isEmpty()) {
            toast("选中的都是文件夹，没有可下载的文件")
            return
        }
        targets.forEach { download(it, quiet = true) }
        val imgCnt = targets.count { it.kind == "image" }
        val fileCnt = targets.size - imgCnt
        toast(
            when {
                imgCnt == targets.size -> "正在把 ${targets.size} 张图片存进相册「文件互通图片」"
                imgCnt == 0 -> "正在保存 ${targets.size} 个文件到 文件管理 › 下载 › 文件互通文件"
                else -> "正在保存 ${targets.size} 个：$imgCnt 张进相册，其余进 下载 › 文件互通文件"
            }
        )
        // 有图有文件时给两个出口，方便下完直接去看
        try {
            AlertDialog.Builder(this)
                .setTitle("开始下载 ${targets.size} 项")
                .setMessage(
                    (if (imgCnt > 0) "图片 → 相册 › 文件互通图片\n" else "") +
                        (if (fileCnt > 0) "文件 → 文件管理 › 下载 › 文件互通文件\n" else "") +
                        "\n下完点下面直接看文件夹。"
                )
                .setPositiveButton(if (fileCnt > 0) "打开下载目录" else "打开相册") { _, _ ->
                    if (fileCnt > 0) openDownloadFolder() else openAlbum()
                }
                .setNegativeButton("关闭", null)
                .show()
        } catch (ex: Exception) {
            Log.w("FShare", "下载提示失败", ex)
        }
        exitSelect()
    }

    private fun download(e: Entry, quiet: Boolean = false) {
        // 图片：默认直接进相册（Pictures/FShare），相册里能直接看到
        if (e.kind == "image" && albumOn()) {
            saveImageToAlbum(e)
            return
        }
        // 用户选过文件夹：按选定的目录存
        val tree = treeUri()
        if (tree.isNotBlank()) {
            saveToTree(e, tree)
            return
        }
        // 默认：系统下载器 -> 下载/FShare（有通知、可断点续传）
        try {
            val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            val req = DownloadManager.Request(Uri.parse(Api.fileUrl(shareIndex, e.rel, true)))
            req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "文件互通文件/" + e.name)
            req.setTitle(e.name)
            dm.enqueue(req)
            if (!quiet) toast("正在保存到 文件管理 › 下载 › 文件互通文件")
        } catch (ex: Exception) {
            toast("下载失败：${ex.message}")
        }
    }

    // ------------------------------------------------------------ 保存位置
    private fun albumOn() = prefs.getBoolean("save_album", true)

    private fun treeUri(): String = prefs.getString("save_tree", "").orEmpty()

    private fun mimeOf(name: String): String {
        val ext = name.substringAfterLast('.', "").lowercase()
        // md/log/ini 这些系统表里没有，统一按 text/plain，手机记事本才认得
        if (ext in TEXT_MIME_EXT) return "text/plain"
        return MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)
            ?: "application/octet-stream"
    }

    private fun whereText(): String {
        val t = treeUri()
        if (t.isBlank()) return "文件管理 › 下载 › 文件互通文件"
        return try {
            val id = DocumentsContract.getTreeDocumentId(Uri.parse(t))
            val tail = id.substringAfterLast(':').substringAfterLast('/')
            if (tail.isBlank()) "你选的文件夹" else "你选的文件夹（$tail）"
        } catch (ex: Exception) {
            "你选的文件夹"
        }
    }

    private fun openSettings() {
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.setPadding(dp(20), dp(6), dp(20), dp(4))

        val tvImg = TextView(this)
        tvImg.textSize = 13f
        tvImg.setTextColor(Color.parseColor("#E9F0F8"))
        box.addView(tvImg)

        val tvWhere = TextView(this)
        tvWhere.textSize = 13f
        tvWhere.setTextColor(Color.parseColor("#8B9AAB"))
        tvWhere.setPadding(0, dp(6), 0, dp(10))
        box.addView(tvWhere)

        fun refresh() {
            tvImg.text = "图片：" + if (albumOn()) "存进相册「文件互通图片」（手机相册里直接能看到）"
            else "和普通文件一样，存到下面这个位置"
            tvWhere.text = "其他文件（含压缩包、APK）：" + whereText()
        }

        val cbAlbum = CheckBox(this)
        cbAlbum.text = "图片直接存进相册"
        cbAlbum.isChecked = albumOn()
        cbAlbum.setTextColor(Color.parseColor("#E9F0F8"))
        cbAlbum.textSize = 14f
        cbAlbum.setOnCheckedChangeListener { _, v ->
            prefs.edit().putBoolean("save_album", v).apply()
            refresh()
        }
        box.addView(cbAlbum)

        val btnTree = Button(this)
        btnTree.text = "选择其他文件夹…"
        btnTree.isAllCaps = false
        btnTree.setOnClickListener {
            try {
                val i = Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
                i.addFlags(
                    Intent.FLAG_GRANT_READ_URI_PERMISSION or
                        Intent.FLAG_GRANT_WRITE_URI_PERMISSION or
                        Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
                )
                startActivityForResult(i, REQ_TREE)
            } catch (ex: Exception) {
                toast("这台手机不支持选择目录")
            }
        }
        box.addView(btnTree)

        val btnReset = Button(this)
        btnReset.text = "恢复默认（文件管理 › 下载 › 文件互通文件）"
        btnReset.isAllCaps = false
        btnReset.setOnClickListener {
            prefs.edit().putString("save_tree", "").apply()
            refresh()
            toast("已恢复默认保存位置")
        }
        box.addView(btnReset)

        refresh()

        AlertDialog.Builder(this)
            .setTitle("保存位置")
            .setView(ScrollView(this).apply { addView(box) })
            .setNeutralButton("打开相册") { _, _ -> openAlbum() }
            .setPositiveButton("完成", null)
            .show()
    }

    private fun openAlbum() {
        try {
            val i = Intent(Intent.ACTION_VIEW)
            i.setDataAndType(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, "image/*")
            startActivity(i)
        } catch (ex: Exception) {
            toast("这台手机没有可打开的相册")
        }
    }

    /** 打开「下载/文件互通文件」；选过自定义目录就打开那个目录 */
    private fun openDownloadFolder() {
        val tree = treeUri()
        if (tree.isNotBlank()) {
            try {
                val t = Uri.parse(tree)
                val doc = DocumentsContract.buildDocumentUriUsingTree(
                    t, DocumentsContract.getTreeDocumentId(t)
                )
                if (openDirWithFilesApp(doc)) return
            } catch (ex: Exception) {
                Log.w("FShare", "打开自定义目录失败", ex)
            }
        }
        try {
            val folderId = Uri.encode("primary:Download/文件互通文件")
            val uri = Uri.parse("content://com.android.externalstorage.documents/document/$folderId")
            if (openDirWithFilesApp(uri)) return
        } catch (ex: Exception) {
            Log.w("FShare", "打开默认下载目录失败", ex)
        }
        try {
            startActivity(Intent(DownloadManager.ACTION_VIEW_DOWNLOADS))
        } catch (ex: Exception) {
            toast("请用系统「文件管理」打开 下载/文件互通文件")
        }
    }

    /**
     * 打开一个文件夹：优先点名系统「文件管理」，避免弹出一堆网盘候选（百度网盘也注册了目录链接）。
     * 都点不到时才退回系统候选列表。
     */
    private fun openDirWithFilesApp(uri: Uri): Boolean {
        val dirType = DocumentsContract.Document.MIME_TYPE_DIR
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
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
                    setPackage(pkg)
                })
                return true
            } catch (ex: Exception) {
                // 这台手机没这个包，试下一个
            }
        }
        return try {
            startActivity(Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, dirType)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
            })
            true
        } catch (ex: Exception) {
            false
        }
    }

    private fun saveImageToAlbum(e: Entry) {
        if (Build.VERSION.SDK_INT < 29 &&
            checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(android.Manifest.permission.WRITE_EXTERNAL_STORAGE), REQ_PERM)
            toast("请允许存储权限，然后再点一次保存")
            return
        }
        showProgress("存入相册：${e.name}", 0)
        Thread {
            try {
                val mime = mimeOf(e.name)
                if (Build.VERSION.SDK_INT >= 29) {
                    val values = ContentValues().apply {
                        put(MediaStore.Images.Media.DISPLAY_NAME, e.name)
                        put(MediaStore.Images.Media.MIME_TYPE, mime)
                        put(MediaStore.Images.Media.RELATIVE_PATH, Environment.DIRECTORY_PICTURES + "/文件互通图片")
                        put(MediaStore.Images.Media.IS_PENDING, 1)
                    }
                    val uri = contentResolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
                        ?: throw Exception("系统拒绝写入相册")
                    try {
                        val out = contentResolver.openOutputStream(uri)
                            ?: throw Exception("打不开相册写入通道")
                        out.use { o ->
                            Api.downloadTo(shareIndex, e.rel, o) { p ->
                                runOnUiThread { showProgress("存入相册：${e.name}  $p%", p) }
                            }
                        }
                        val done = ContentValues()
                        done.put(MediaStore.Images.Media.IS_PENDING, 0)
                        contentResolver.update(uri, done, null, null)
                    } catch (ex: Exception) {
                        contentResolver.delete(uri, null, null)
                        throw ex
                    }
                } else {
                    val dir = File(
                        Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_PICTURES),
                        "文件互通图片"
                    )
                    if (!dir.exists()) dir.mkdirs()
                    val f = File(dir, e.name)
                    FileOutputStream(f).use { o ->
                        Api.downloadTo(shareIndex, e.rel, o) { p ->
                            runOnUiThread { showProgress("存入相册：${e.name}  $p%", p) }
                        }
                    }
                    MediaScannerConnection.scanFile(
                        this, arrayOf(f.absolutePath), arrayOf(mime), null
                    )
                }
                runOnUiThread {
                    hideProgress()
                    toast("已存进相册：图片 › 文件互通图片 › ${e.name}")
                }
            } catch (ex: Exception) {
                Log.w("FShare", "存相册失败", ex)
                runOnUiThread {
                    hideProgress()
                    toast("存相册失败：${ex.message}")
                }
            }
        }.start()
    }

    private fun saveToTree(e: Entry, tree: String) {
        showProgress("保存到所选文件夹：${e.name}", 0)
        Thread {
            try {
                val t = Uri.parse(tree)
                val parent = DocumentsContract.buildDocumentUriUsingTree(
                    t, DocumentsContract.getTreeDocumentId(t)
                )
                val doc = DocumentsContract.createDocument(contentResolver, parent, mimeOf(e.name), e.name)
                    ?: throw Exception("目标文件夹不可写")
                val out = contentResolver.openOutputStream(doc)
                    ?: throw Exception("打不开目标文件")
                out.use { o ->
                    Api.downloadTo(shareIndex, e.rel, o) { p ->
                        runOnUiThread { showProgress("保存：${e.name}  $p%", p) }
                    }
                }
                runOnUiThread {
                    hideProgress()
                    toast("已保存到" + whereText() + "：" + e.name)
                }
            } catch (ex: Exception) {
                Log.w("FShare", "保存到目录失败", ex)
                runOnUiThread {
                    hideProgress()
                    toast("保存失败：${ex.message}")
                }
            }
        }.start()
    }

    private fun deletePaths(rels: List<String>) {
        if (rels.isEmpty()) {
            toast("先勾选要删的内容")
            return
        }
        AlertDialog.Builder(this)
            .setTitle("删除 ${rels.size} 项")
            .setMessage("文件会移入电脑端 FShare 回收站；回收站关闭时才会永久删除。确定吗？")
            .setPositiveButton("删除") { _, _ ->
                showProgress("正在删除…", 0)
                io({
                    Api.delete(shareIndex, rels)
                    runOnUiThread {
                        hideProgress()
                        exitSelect()
                        load(relPath)
                    }
                }, { msg ->
                    runOnUiThread {
                        hideProgress()
                        toast("删除失败：$msg")
                    }
                })
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun deleteSelected() = deletePaths(selected.toList())

    private fun askMkdir() {
        val input = EditText(this)
        input.hint = "文件夹名称"
        input.setText("新建文件夹")
        val box = LinearLayout(this)
        box.setPadding(dp(20), dp(8), dp(20), 0)
        box.addView(input, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        ))
        AlertDialog.Builder(this)
            .setTitle("新建文件夹")
            .setView(box)
            .setPositiveButton("创建") { _, _ ->
                val name = input.text.toString().trim()
                if (name.isEmpty()) return@setPositiveButton
                io({
                    Api.mkdir(shareIndex, relPath, name)
                    runOnUiThread { load(relPath) }
                }, { msg -> runOnUiThread { toast("创建失败：$msg") } })
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun isArchiveName(name: String): Boolean {
        return Regex("(?i).*\\.(zip|tar|tar\\.gz|tgz|tar\\.bz2|tbz2|tar\\.xz|txz|gz|bz2|xz|7z|rar)$").matches(name)
    }

    private fun compressSelected(rels: List<String>) {
        if (rels.isEmpty()) {
            toast("请先选择文件或文件夹")
            return
        }
        val firstName = rels.first().substringAfterLast('/')
        val defaultName = if (rels.size == 1) {
            firstName.substringBeforeLast('.', firstName) + ".zip"
        } else {
            (if (relPath.isEmpty()) shares.getOrElse(shareIndex) { "FShare压缩包" }
             else relPath.substringAfterLast('/')) + ".zip"
        }
        val input = EditText(this).apply { setText(defaultName) }
        val box = LinearLayout(this).apply {
            setPadding(dp(20), dp(8), dp(20), 0)
            addView(input)
        }
        AlertDialog.Builder(this)
            .setTitle("压缩 ${rels.size} 项到当前目录")
            .setView(box)
            .setPositiveButton("压缩") { _, _ ->
                val name = input.text.toString().trim()
                if (name.isEmpty()) return@setPositiveButton
                showProgress("正在压缩…", 0)
                ioResult({
                    Api.postJson("/api/compress", org.json.JSONObject()
                        .put("share", shareIndex)
                        .put("paths", org.json.JSONArray(rels))
                        .put("dest", relPath)
                        .put("name", name))
                }, { msg ->
                    runOnUiThread { hideProgress(); toast("压缩失败：$msg") }
                }) { r ->
                    runOnUiThread {
                        hideProgress()
                        toast("已生成 ${r.optString("name")}（${r.optInt("files")} 个文件）")
                        exitSelect()
                        load(relPath)
                    }
                }
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun archiveOutputName(name: String): String {
        val low = name.lowercase()
        val tarSuffixes = listOf(".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".txz", ".tar")
        tarSuffixes.firstOrNull { low.endsWith(it) }?.let {
            return name.dropLast(it.length).ifBlank { "解压结果" }
        }
        val dot = name.lastIndexOf('.')
        return if (dot > 0) name.substring(0, dot) else name.ifBlank { "解压结果" }
    }

    private fun extractEntry(e: Entry) {
        if (e.dir || !isArchiveName(e.name)) return
        val parent = if (e.rel.contains('/')) e.rel.substringBeforeLast('/') else ""
        val input = EditText(this).apply {
            setText(archiveOutputName(e.name))
            setSelection(text.length)
        }
        val dialog = AlertDialog.Builder(this)
            .setTitle("解压文件")
            .setMessage("可修改解压文件夹名称，并选择解压位置。")
            .setView(input)
            .setPositiveButton("当前目录") { _, _ ->
                val folderName = input.text.toString().trim()
                if (folderName.isEmpty()) {
                    toast("文件夹名称不能为空")
                    return@setPositiveButton
                }
                submitExtract(e, shareIndex, parent, folderName)
            }
            .setNeutralButton("其他目录") { _, _ ->
                val folderName = input.text.toString().trim()
                if (folderName.isEmpty()) {
                    toast("文件夹名称不能为空")
                    return@setNeutralButton
                }
                showExtractFolderPicker(e, folderName, shareIndex, parent)
            }
            .setNegativeButton("取消", null)
            .create()
        dialog.show()
    }

    private fun submitExtract(e: Entry, targetShare: Int, dest: String, folderName: String) {
        showProgress("正在解压…", 0)
        ioResult({
            Api.postJson("/api/extract", org.json.JSONObject()
                .put("share", shareIndex)
                .put("path", e.rel)
                .put("target_share", targetShare)
                .put("dest", dest)
                .put("name", folderName))
        }, { msg ->
            runOnUiThread { hideProgress(); toast("解压失败：$msg") }
        }) { r ->
            runOnUiThread {
                hideProgress()
                toast("已解压到 ${r.optString("name")}（${r.optInt("files")} 个文件）")
                exitSelect()
                val outRel = r.optString("rel")
                val parent = if (outRel.contains('/')) outRel.substringBeforeLast('/') else ""
                shareIndex = r.optInt("share", targetShare)
                buildShareBar()
                load(parent)
            }
        }
    }

    private fun showExtractSharePicker(e: Entry, folderName: String) {
        ioResult({ Api.shareNames() }, { msg -> runOnUiThread { toast("读取共享失败：$msg") } }) { names ->
            runOnUiThread {
                AlertDialog.Builder(this)
                    .setTitle("选择目标共享")
                    .setItems(names.toTypedArray()) { _, which ->
                        showExtractFolderPicker(e, folderName, which, "")
                    }
                    .show()
            }
        }
    }

    private fun showExtractFolderPicker(e: Entry, folderName: String, targetShare: Int, path: String) {
        showProgress("读取文件夹…", 0)
        ioResult({
            val names = Api.shareNames()
            val dirs = Api.list(targetShare, path).filter { it.dir }
            names to dirs
        }, { msg ->
            runOnUiThread { hideProgress(); toast("读取目录失败：$msg") }
        }) { result ->
            runOnUiThread {
                hideProgress()
                val names = result.first
                val dirs = result.second
                data class Pick(val label: String, val run: () -> Unit)
                val picks = ArrayList<Pick>()
                if (path.isNotEmpty()) {
                    val parent = if (path.contains('/')) path.substringBeforeLast('/') else ""
                    picks.add(Pick("⬆ 上一级") { showExtractFolderPicker(e, folderName, targetShare, parent) })
                }
                dirs.forEach { d ->
                    picks.add(Pick("📁 ${d.name}") {
                        showExtractFolderPicker(e, folderName, targetShare, d.rel)
                    })
                }
                picks.add(Pick("＋ 新建文件夹") {
                    askExtractMkdir(e, folderName, targetShare, path)
                })
                picks.add(Pick("✅ 解压到这个文件夹") {
                    submitExtract(e, targetShare, path, folderName)
                })
                val title = "解压到：" + names.getOrElse(targetShare) { "共享" } +
                    (if (path.isEmpty()) "" else "/$path")
                AlertDialog.Builder(this)
                    .setTitle(title)
                    .setItems(picks.map { it.label }.toTypedArray()) { _, which -> picks[which].run() }
                    .setNeutralButton("切换共享") { _, _ -> showExtractSharePicker(e, folderName) }
                    .setNegativeButton("取消", null)
                    .show()
            }
        }
    }

    private fun askExtractMkdir(e: Entry, folderName: String, targetShare: Int, path: String) {
        val input = EditText(this).apply {
            hint = "新文件夹名称"
            setText("新建文件夹")
            setSelection(text.length)
        }
        AlertDialog.Builder(this)
            .setTitle("新建文件夹")
            .setView(input)
            .setPositiveButton("创建并进入") { _, _ ->
                val name = input.text.toString().trim()
                if (name.isEmpty()) {
                    toast("文件夹名称不能为空")
                    return@setPositiveButton
                }
                showProgress("正在创建文件夹…", 0)
                ioResult({
                    Api.postJson("/api/mkdir", org.json.JSONObject()
                        .put("share", targetShare)
                        .put("path", path)
                        .put("name", name))
                }, { msg ->
                    runOnUiThread { hideProgress(); toast("创建失败：$msg") }
                }) {
                    runOnUiThread {
                        hideProgress()
                        val newPath = if (path.isEmpty()) name else "$path/$name"
                        toast("文件夹已创建")
                        showExtractFolderPicker(e, folderName, targetShare, newPath)
                    }
                }
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun renameEntry(e: Entry) {
        val input = EditText(this)
        input.setText(e.name)
        val dot = e.name.lastIndexOf('.')
        if (!e.dir && dot > 0) input.setSelection(0, dot) else input.setSelection(e.name.length)
        val box = LinearLayout(this)
        box.setPadding(dp(20), dp(8), dp(20), 0)
        box.addView(input, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        ))
        AlertDialog.Builder(this)
            .setTitle("重命名")
            .setView(box)
            .setPositiveButton("确定") { _, _ ->
                val name = input.text.toString().trim()
                if (name.isEmpty() || name == e.name) return@setPositiveButton
                io({
                    Api.rename(shareIndex, e.rel, name)
                    runOnUiThread {
                        exitSelect()
                        load(relPath)
                    }
                }, { msg -> runOnUiThread { toast("改名失败：$msg") } })
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun askRename() {
        val rel = selected.firstOrNull() ?: return
        val e = entries.firstOrNull { it.rel == rel } ?: return
        renameEntry(e)
    }

    private fun openEntryActions(e: Entry) {
        val labels = mutableListOf(
            "创建分享链接",
            "复制到其他文件夹",
            "移动到其他文件夹"
        )
        if (!e.dir && isArchiveName(e.name)) labels.add("解压文件…")
        if (canDelete) {
            labels.add("重命名")
            labels.add("删除")
        }
        if (!e.dir) labels.add("保存到手机")
        if (e.dir) labels.add("创建收集链接")
        AlertDialog.Builder(this)
            .setTitle(e.name)
            .setItems(labels.toTypedArray()) { _, which ->
                when (labels[which]) {
                    "创建分享链接" -> askCreateShare(e.rel, e.name)
                    "复制到其他文件夹" -> showDestPicker("copy", listOf(e.rel), shareIndex, "")
                    "移动到其他文件夹" -> showDestPicker("move", listOf(e.rel), shareIndex, "")
                    "解压文件…" -> extractEntry(e)
                    "重命名" -> renameEntry(e)
                    "删除" -> deletePaths(listOf(e.rel))
                    "保存到手机" -> download(e)
                    "创建收集链接" -> askCreateCollect(e.rel, e.name)
                }
            }
            .show()
    }

    // ------------------------------------------------------------ 搜索 / 回收站 / 分享
    private fun askSearch() {
        val input = EditText(this)
        input.hint = "搜索当前共享里的文件名"
        val box = LinearLayout(this)
        box.setPadding(dp(20), dp(8), dp(20), 0)
        box.addView(input)
        AlertDialog.Builder(this)
            .setTitle("搜索：" + shares.getOrElse(shareIndex) { "" })
            .setView(box)
            .setPositiveButton("搜索") { _, _ ->
                val q = input.text.toString().trim()
                if (q.isEmpty()) {
                    toast("请输入关键词")
                    return@setPositiveButton
                }
                showProgress("搜索中…", 0)
                io({
                    val (list, truncated) = Api.search(shareIndex, q)
                    runOnUiThread {
                        hideProgress()
                        if (list.isEmpty()) {
                            toast("没有找到匹配文件")
                            return@runOnUiThread
                        }
                        val rows = list.map { e ->
                            val sub = if (e.dir) e.rel else e.rel + " · " + fmtSize(e.size)
                            ThumbRow(
                                e.name,
                                sub,
                                if (!e.dir && e.kind == "image") Api.thumbUrl(shareIndex, e.rel) else null,
                                iconOf(e)
                            )
                        }
                        AlertDialog.Builder(this)
                            .setTitle("找到 ${list.size} 项" + if (truncated) "（结果已截断）" else "")
                            .setAdapter(ThumbListAdapter(rows)) { _, which -> open(list[which]) }
                            .setPositiveButton("关闭", null)
                            .show()
                    }
                }, { msg ->
                    runOnUiThread {
                        hideProgress()
                        toast("搜索失败：$msg")
                    }
                })
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun openTrash() {
        if (Api.base.isBlank()) {
            toast("先连接电脑")
            return
        }
        showProgress("读取回收站…", 0)
        io({
            val items = Api.trashList(shareIndex)
            runOnUiThread {
                hideProgress()
                showTrashDialog(items)
            }
        }, { msg ->
            runOnUiThread {
                hideProgress()
                toast("回收站读取失败：$msg")
            }
        })
    }

    private fun showTrashDialog(items: List<TrashItem>) {
        if (items.isEmpty()) {
            AlertDialog.Builder(this).setTitle("回收站").setMessage("当前共享的回收站是空的").setPositiveButton("知道了", null).show()
            return
        }
        val rows = items.map {
            val where = it.original.ifBlank { it.name }
            val sub = "$where · ${fmtTime(it.deletedAt)}" +
                if (it.dir) "" else " · ${fmtSize(it.size)}"
            ThumbRow(
                it.name,
                sub,
                if (!it.dir && it.kind == "image") Api.trashThumbUrl(shareIndex, it.id) else null,
                iconOfKind(it.kind, it.dir)
            )
        }
        AlertDialog.Builder(this)
            .setTitle("回收站（${items.size}）")
            .setAdapter(ThumbListAdapter(rows)) { _, which ->
                val item = items[which]
                AlertDialog.Builder(this)
                    .setTitle(item.name)
                    .setMessage("原位置：${item.original}\n删除时间：${fmtTime(item.deletedAt)}")
                    .setPositiveButton("还原") { _, _ -> trashRestore(item.id) }
                    .setNegativeButton("彻底删除") { _, _ -> trashPurge(item.id) }
                    .setNeutralButton("取消", null)
                    .show()
            }
            .setNeutralButton("清空回收站") { _, _ ->
                AlertDialog.Builder(this)
                    .setTitle("清空回收站？")
                    .setMessage("清空后不能再还原。")
                    .setPositiveButton("清空") { _, _ -> trashEmpty() }
                    .setNegativeButton("取消", null)
                    .show()
            }
            .setPositiveButton("关闭", null)
            .show()
    }

    private fun trashRestore(id: String) {
        showProgress("还原中…", 0)
        io({
            Api.trashRestore(shareIndex, id)
            runOnUiThread {
                hideProgress()
                toast("已还原")
                load(relPath)
                openTrash()
            }
        }, { msg -> runOnUiThread { hideProgress(); toast("还原失败：$msg") } })
    }

    private fun trashPurge(id: String) {
        showProgress("删除中…", 0)
        io({
            Api.trashPurge(shareIndex, id)
            runOnUiThread {
                hideProgress()
                toast("已彻底删除")
                openTrash()
            }
        }, { msg -> runOnUiThread { hideProgress(); toast("删除失败：$msg") } })
    }

    private fun trashEmpty() {
        showProgress("清空中…", 0)
        io({
            Api.trashEmpty(shareIndex)
            runOnUiThread {
                hideProgress()
                toast("回收站已清空")
                openTrash()
            }
        }, { msg -> runOnUiThread { hideProgress(); toast("清空失败：$msg") } })
    }

    private fun openShares() {
        if (Api.base.isBlank()) {
            toast("先连接电脑")
            return
        }
        showProgress("读取分享…", 0)
        io({
            val links = Api.shareLinks()
            runOnUiThread {
                hideProgress()
                showSharesDialog(links)
            }
        }, { msg -> runOnUiThread { hideProgress(); toast("分享列表失败：$msg") } })
    }

    private fun shareStatus(it: ShareLink): String {
        val now = System.currentTimeMillis() / 1000
        val expired = it.expireAt != null && it.expireAt < now
        val usedUp = it.maxDownloads > 0 && it.downloads >= it.maxDownloads
        val collectFull = it.mode == "collect" && it.maxUploads > 0 && it.uploads >= it.maxUploads
        return when {
            it.revoked -> "已撤销"
            expired -> "已过期"
            usedUp -> "次数用完"
            collectFull -> "收集已满"
            else -> "有效"
        }
    }

    private fun showSharesDialog(links: List<ShareLink>) {
        if (links.isEmpty()) {
            AlertDialog.Builder(this).setTitle("我的分享").setMessage("还没有分享链接。\n可在文件菜单或“更多”里分享当前目录。").setPositiveButton("知道了", null).show()
            return
        }
        val labels = links.map {
            val limit = when {
                it.mode == "collect" ->
                    "上传 ${it.uploads}/${if (it.maxUploads > 0) it.maxUploads.toString() else "不限"}"
                it.mode == "multi" ->
                    "清单 ${it.itemCount} 项 · 下载 ${it.downloads}/${if (it.maxDownloads > 0) it.maxDownloads.toString() else "不限"}"
                else ->
                    if (it.maxDownloads > 0) "下载 ${it.downloads}/${it.maxDownloads} 次" else "下载 ${it.downloads} 次"
            }
            val expire = if (it.expireAt == null) "永久" else fmtTime(it.expireAt)
            val icon = when (it.mode) {
                "collect" -> "📥 "
                "multi" -> "📚 "
                else -> if (it.isDir) "📁 " else "📄 "
            }
            "$icon${it.name}  [${shareStatus(it)}]\n$limit · 到期 $expire"
        }.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("我的分享（${links.size}）")
            .setItems(labels) { _, which -> showShareActions(links[which]) }
            .setPositiveButton("关闭", null)
            .show()
    }

    private fun showShareActions(link: ShareLink) {
        val url = Api.shareUrl(link.id)
        val actions = arrayListOf("复制链接", "系统分享")
        actions.add(if (link.revoked) "恢复分享" else "撤销分享")
        actions.add("删除分享记录")
        AlertDialog.Builder(this)
            .setTitle(link.name)
            .setItems(actions.toTypedArray()) { _, which ->
                when (actions[which]) {
                    "复制链接" -> copyText("FShare 分享链接", url)
                    "系统分享" -> shareText(url)
                    "撤销分享" -> setShareRevoked(link.id, true)
                    "恢复分享" -> setShareRevoked(link.id, false)
                    "删除分享记录" -> AlertDialog.Builder(this)
                        .setTitle("删除分享记录？")
                        .setMessage("链接将立即失效。")
                        .setPositiveButton("删除") { _, _ -> deleteShare(link.id) }
                        .setNegativeButton("取消", null)
                        .show()
                    else -> Unit
                }
            }
            .setNegativeButton("关闭", null)
            .show()
    }

    private fun setShareRevoked(id: String, revoked: Boolean) {
        io({
            Api.setShareRevoked(id, revoked)
            runOnUiThread {
                toast(if (revoked) "已撤销" else "已恢复")
                openShares()
            }
        }, { msg -> runOnUiThread { toast("操作失败：$msg") } })
    }

    private fun deleteShare(id: String) {
        io({
            Api.deleteShare(id)
            runOnUiThread {
                toast("已删除")
                openShares()
            }
        }, { msg -> runOnUiThread { toast("删除失败：$msg") } })
    }

    private fun showDestPicker(action: String, rels: List<String>, targetShare: Int, path: String) {
        showProgress("读取文件夹…", 0)
        ioResult({
            val names = Api.shareNames()
            val dirs = Api.list(targetShare, path).filter { it.dir }
            names to dirs
        }, { msg ->
            runOnUiThread { hideProgress(); toast("读取目录失败：$msg") }
        }) { result ->
            runOnUiThread {
                hideProgress()
                val names = result.first
                val dirs = result.second
                data class Pick(val label: String, val run: () -> Unit)
                val picks = ArrayList<Pick>()
                if (path.isNotEmpty()) {
                    val parent = if (path.contains('/')) path.substringBeforeLast('/') else ""
                    picks.add(Pick("⬆ 上一级") { showDestPicker(action, rels, targetShare, parent) })
                }
                dirs.forEach { e ->
                    picks.add(Pick("📁 ${e.name}") {
                        showDestPicker(action, rels, targetShare, e.rel)
                    })
                }
                picks.add(Pick("✅ 选择当前文件夹") { showConflictPicker(action, rels, targetShare, path) })
                val title = (if (action == "move") "移动" else "复制") + " ${rels.size} 项到：" +
                    names.getOrElse(targetShare) { "共享" } +
                    (if (path.isEmpty()) "" else "/$path")
                AlertDialog.Builder(this)
                    .setTitle(title)
                    .setItems(picks.map { it.label }.toTypedArray()) { _, which -> picks[which].run() }
                    .setNeutralButton("切换共享") { _, _ -> showTargetSharePicker(action, rels) }
                    .setNegativeButton("取消", null)
                    .show()
            }
        }
    }

    private fun showTargetSharePicker(action: String, rels: List<String>) {
        ioResult({ Api.shareNames() }, { msg -> runOnUiThread { toast("读取共享失败：$msg") } }) { names ->
            runOnUiThread {
                AlertDialog.Builder(this)
                    .setTitle("选择目标共享")
                    .setItems(names.toTypedArray()) { _, which ->
                        showDestPicker(action, rels, which, "")
                    }
                    .show()
            }
        }
    }

    private fun showConflictPicker(action: String, rels: List<String>, targetShare: Int, dest: String) {
        val labels = arrayOf("同名自动改名（推荐）", "覆盖同名文件", "跳过同名文件")
        val values = arrayOf("rename", "overwrite", "skip")
        AlertDialog.Builder(this)
            .setTitle("同名文件处理")
            .setItems(labels) { _, which ->
                submitMoveCopy(action, rels, targetShare, dest, values[which])
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun submitMoveCopy(action: String, rels: List<String>, targetShare: Int, dest: String, conflict: String) {
        showProgress(if (action == "move") "正在移动…" else "正在复制…", 0)
        ioResult({
            Api.moveCopy(shareIndex, rels, targetShare, dest, action, conflict)
        }, { msg ->
            runOnUiThread { hideProgress(); toast("操作失败：$msg") }
        }) { j ->
            runOnUiThread {
                hideProgress()
                val done = j.optInt("moved") + j.optInt("copied")
                val skipped = j.optInt("skipped")
                val failed = j.optInt("failed")
                val msg = buildString {
                    append(if (action == "move") "已移动 " else "已复制 ")
                    append(done).append(" 项")
                    if (skipped > 0) append("，跳过 ").append(skipped)
                    if (failed > 0) append("，失败 ").append(failed)
                }
                if (failed > 0) {
                    val errs = j.optJSONArray("results")?.let { arr ->
                        (0 until arr.length()).mapNotNull { i ->
                            val o = arr.optJSONObject(i)
                            if (o != null && !o.optBoolean("ok", true)) {
                                (o.optString("name").ifBlank { o.optString("path") }) +
                                    "：" + o.optString("error")
                            } else null
                        }.take(5).joinToString("\n")
                    }.orEmpty()
                    AlertDialog.Builder(this).setTitle("部分失败").setMessage(msg + "\n\n" + errs)
                        .setPositiveButton("知道了", null).show()
                } else {
                    toast(msg)
                }
                exitSelect()
                load(relPath)
            }
        }
    }

    private fun openStorageCleanup() {
        showProgress("扫描空间和重复文件…", 0)
        ioResult({
            Api.getJson("/api/storage/overview?share=$shareIndex&top=30&dup_limit=80")
        }, { msg ->
            runOnUiThread { hideProgress(); toast("扫描失败：$msg") }
        }) { d ->
            runOnUiThread {
                hideProgress()
                val paths = ArrayList<String>()
                val labels = ArrayList<String>()
                d.optJSONArray("duplicates")?.let { gs ->
                    for (i in 0 until gs.length()) {
                        val g = gs.optJSONObject(i) ?: continue
                        g.optJSONArray("files")?.let { fs ->
                            for (j in 0 until fs.length()) {
                                val f = fs.optJSONObject(j) ?: continue
                                val p = f.optString("path")
                                if (p.isNotBlank() && paths.size < 120) {
                                    paths.add(p); labels.add("重复 · ${fmtSize(f.optLong("size"))}\n$p")
                                }
                            }
                        }
                    }
                }
                d.optJSONArray("largest")?.let { fs ->
                    for (i in 0 until fs.length()) {
                        val f = fs.optJSONObject(i) ?: continue
                        val p = f.optString("path")
                        if (p.isNotBlank() && paths.size < 160) {
                            paths.add(p); labels.add("大文件 · ${fmtSize(f.optLong("size"))}\n$p")
                        }
                    }
                }
                val disk = d.optJSONObject("disk")
                val summary = "可用 ${fmtSize(disk?.optLong("free") ?: 0)} / 共 ${fmtSize(disk?.optLong("total") ?: 0)}\n" +
                    "统计 ${fmtSize(d.optLong("total_size"))}，${d.optInt("total_files")} 个文件；" +
                    "重复可省 ${fmtSize(d.optLong("duplicate_waste"))}。\n勾选后删除会进入电脑端回收站。"
                if (paths.isEmpty()) {
                    AlertDialog.Builder(this).setTitle("空间清理").setMessage(summary + "\n\n没有可清理的大文件或重复文件。")
                        .setPositiveButton("知道了", null).show()
                    return@runOnUiThread
                }
                val checked = BooleanArray(paths.size)
                AlertDialog.Builder(this)
                    .setTitle("空间清理 / 重复文件")
                    .setMessage(summary)
                    .setMultiChoiceItems(labels.toTypedArray(), checked) { _, which, isChecked -> checked[which] = isChecked }
                    .setPositiveButton("删除选中") { _, _ ->
                        val selected = paths.filterIndexed { i, _ -> checked[i] }
                        if (selected.isEmpty()) { toast("未选择文件"); return@setPositiveButton }
                        AlertDialog.Builder(this).setTitle("确认删除？")
                            .setMessage("${selected.size} 项将移入回收站。")
                            .setPositiveButton("删除") { _, _ ->
                                showProgress("正在移入回收站…", 0)
                                ioResult({
                                    Api.postJson("/api/delete", org.json.JSONObject()
                                        .put("share", shareIndex).put("paths", org.json.JSONArray(selected)))
                                }, { msg -> runOnUiThread { hideProgress(); toast("删除失败：$msg") } }) {
                                    runOnUiThread { hideProgress(); toast("已移入回收站"); load(relPath) }
                                }
                            }.setNegativeButton("取消", null).show()
                    }
                    .setNegativeButton("关闭", null).show()
            }
        }
    }

    private fun openSecurityCenter() {
        showProgress("读取日志和设备…", 0)
        ioResult({
            val devices = Api.getJson("/api/auth/devices")
            val logs = Api.getJson("/api/logs?limit=80")
            org.json.JSONObject().put("devices", devices).put("logs", logs)
        }, { msg ->
            runOnUiThread { hideProgress(); toast("读取失败：$msg") }
        }) { all ->
            runOnUiThread {
                hideProgress()
                val ds = all.optJSONObject("devices")?.optJSONArray("devices")
                val ls = all.optJSONObject("logs")?.optJSONArray("logs")
                val sb = StringBuilder("登录设备：\n")
                if (ds == null || ds.length() == 0) sb.append("无独立会话（未设密码或旧令牌登录）\n")
                else for (i in 0 until ds.length()) {
                    val d = ds.optJSONObject(i) ?: continue
                    sb.append("· ${d.optString("device_name")} ${if (d.optBoolean("current")) "（当前）" else ""}\n")
                    sb.append("  ${d.optString("ip")}\n")
                }
                sb.append("\n最近操作：\n")
                if (ls == null || ls.length() == 0) sb.append("暂无\n")
                else for (i in 0 until minOf(30, ls.length())) {
                    val l = ls.optJSONObject(i) ?: continue
                    sb.append("${l.optString("time")} ${l.optString("action")}\n")
                }
                val scroll = ScrollView(this).apply {
                    addView(TextView(this@MainActivity).apply {
                        text = sb.toString(); textSize = 13f; setPadding(dp(18), dp(8), dp(18), dp(8))
                    })
                }
                AlertDialog.Builder(this)
                    .setTitle("日志 / 登录安全")
                    .setView(scroll)
                    .setPositiveButton("失效所有登录") { _, _ ->
                        AlertDialog.Builder(this).setTitle("确认？")
                            .setMessage("所有手机、网页和 PC 都需要重新输入密码。")
                            .setPositiveButton("失效") { _, _ ->
                                ioResult({ Api.postJson("/api/auth/revoke-all", org.json.JSONObject()) },
                                    { msg -> toast("操作失败：$msg") }) { r ->
                                    r.optString("token").takeIf { it.isNotBlank() }?.let { Api.token = it }
                                    toast("已失效全部登录")
                                }
                            }.setNegativeButton("取消", null).show()
                    }
                    .setNeutralButton("失效全部分享") { _, _ ->
                        AlertDialog.Builder(this).setTitle("确认？")
                            .setMessage("所有分享链接会立即停用，记录保留。")
                            .setPositiveButton("失效") { _, _ ->
                                ioResult({ Api.postJson("/api/shares/revoke-all", org.json.JSONObject()) },
                                    { msg -> toast("操作失败：$msg") }) { r ->
                                    toast("已失效 ${r.optInt("revoked")} 个分享")
                                }
                            }.setNegativeButton("取消", null).show()
                    }
                    .setNegativeButton("关闭", null).show()
            }
        }
    }

    private fun askBatchRename(rels: List<String>) {
        val findEdit = EditText(this).apply { hint = "查找文字（可留空）" }
        val replaceEdit = EditText(this).apply { hint = "替换为" }
        val regexBox = CheckBox(this).apply { text = "使用正则表达式" }
        val ignoreCaseBox = CheckBox(this).apply { text = "忽略大小写" }
        val prefixEdit = EditText(this).apply { hint = "前缀" }
        val suffixEdit = EditText(this).apply { hint = "后缀（扩展名前）" }
        val numberBox = CheckBox(this).apply { text = "添加序号"; isChecked = true }
        val startEdit = EditText(this).apply {
            hint = "起始序号"; inputType = InputType.TYPE_CLASS_NUMBER; setText("1")
        }
        val padEdit = EditText(this).apply {
            hint = "序号位数"; inputType = InputType.TYPE_CLASS_NUMBER; setText("2")
        }
        var seqPosition = "suffix"
        val positionBtn = Button(this)
        fun refreshPosition() {
            positionBtn.text = "序号位置：" + if (seqPosition == "suffix") "后缀" else "前缀"
        }
        positionBtn.setOnClickListener {
            seqPosition = if (seqPosition == "suffix") "prefix" else "suffix"
            refreshPosition()
        }
        refreshPosition()

        var extMode = "keep"
        val extBtn = Button(this)
        fun extLabel() = when (extMode) {
            "lower" -> "扩展名：转小写"
            "upper" -> "扩展名：转大写"
            else -> "扩展名：保持不变"
        }
        extBtn.text = extLabel()
        extBtn.setOnClickListener {
            extMode = when (extMode) {
                "keep" -> "lower"
                "lower" -> "upper"
                else -> "keep"
            }
            extBtn.text = extLabel()
        }

        var conflict = "rename"
        val conflictBtn = Button(this)
        fun conflictLabel() = if (conflict == "rename") "重名：自动改名" else "重名：跳过"
        conflictBtn.text = conflictLabel()
        conflictBtn.setOnClickListener {
            conflict = if (conflict == "rename") "skip" else "rename"
            conflictBtn.text = conflictLabel()
        }

        var sortBy = "manual"
        val sortBtn = Button(this)
        fun sortLabel() = when (sortBy) {
            "name_asc" -> "排序：名称升序"
            "name_desc" -> "排序：名称降序"
            "time_asc" -> "排序：时间从旧到新"
            "time_desc" -> "排序：时间从新到旧"
            "size_asc" -> "排序：大小从小到大"
            "size_desc" -> "排序：大小从大到小"
            else -> "排序：按选择顺序"
        }
        val sortModes = listOf("manual", "name_asc", "name_desc", "time_asc", "time_desc", "size_asc", "size_desc")
        sortBtn.text = sortLabel()
        sortBtn.setOnClickListener {
            sortBy = sortModes[(sortModes.indexOf(sortBy) + 1) % sortModes.size]
            sortBtn.text = sortLabel()
        }
        val templateEdit = EditText(this).apply {
            hint = "命名模板，如 {date}_{index}；可用 {name}{date}{time}"
        }
        val cleanSpacesBox = CheckBox(this).apply { text = "清理多余空格" }
        val stripAdBox = CheckBox(this).apply { text = "去掉结尾广告括号" }
        val exifBox = CheckBox(this).apply { text = "照片优先按 EXIF 拍摄时间"; isChecked = true }

        fun applyTemplate(name: String) {
            templateEdit.setText("")
            cleanSpacesBox.isChecked = false
            stripAdBox.isChecked = false
            exifBox.isChecked = true
            sortBy = "manual"; sortBtn.text = sortLabel()
            when (name) {
                "seq" -> {
                    findEdit.setText(".*"); replaceEdit.setText("")
                    regexBox.isChecked = true; ignoreCaseBox.isChecked = false
                    prefixEdit.setText(""); suffixEdit.setText("")
                    numberBox.isChecked = true
                    startEdit.setText("1"); padEdit.setText("2")
                    seqPosition = "suffix"; refreshPosition()
                    extMode = "keep"; extBtn.text = extLabel()
                }
                "nameSeq" -> {
                    findEdit.setText(""); replaceEdit.setText("")
                    regexBox.isChecked = false; ignoreCaseBox.isChecked = false
                    prefixEdit.setText(""); suffixEdit.setText("")
                    numberBox.isChecked = true
                    startEdit.setText("1"); padEdit.setText("2")
                    seqPosition = "suffix"; refreshPosition()
                    extMode = "keep"; extBtn.text = extLabel()
                }
                "prefix" -> {
                    findEdit.setText(""); replaceEdit.setText("")
                    regexBox.isChecked = false
                    if (prefixEdit.text.isNullOrBlank()) prefixEdit.setText("前缀_")
                    suffixEdit.setText("")
                    numberBox.isChecked = false
                    extMode = "keep"; extBtn.text = extLabel()
                    prefixEdit.requestFocus()
                    prefixEdit.setSelection(prefixEdit.text.length)
                }
                "suffix" -> {
                    findEdit.setText(""); replaceEdit.setText("")
                    regexBox.isChecked = false
                    prefixEdit.setText("")
                    if (suffixEdit.text.isNullOrBlank()) suffixEdit.setText("_备份")
                    numberBox.isChecked = false
                    extMode = "keep"; extBtn.text = extLabel()
                    suffixEdit.requestFocus()
                    suffixEdit.setSelection(suffixEdit.text.length)
                }
                "replace" -> {
                    numberBox.isChecked = false
                    findEdit.requestFocus()
                }
                "exifDate" -> {
                    findEdit.setText(""); replaceEdit.setText("")
                    regexBox.isChecked = false
                    prefixEdit.setText(""); suffixEdit.setText("")
                    numberBox.isChecked = true
                    startEdit.setText("1"); padEdit.setText("2")
                    seqPosition = "suffix"; refreshPosition()
                    sortBy = "time_asc"; sortBtn.text = sortLabel()
                    templateEdit.setText("{date}_{index}")
                    exifBox.isChecked = true
                    extMode = "keep"; extBtn.text = extLabel()
                }
                "clean" -> {
                    findEdit.setText(""); replaceEdit.setText("")
                    regexBox.isChecked = false
                    prefixEdit.setText(""); suffixEdit.setText("")
                    numberBox.isChecked = false
                    cleanSpacesBox.isChecked = true
                    stripAdBox.isChecked = true
                    extMode = "keep"; extBtn.text = extLabel()
                }
                "lowerExt", "upperExt" -> {
                    findEdit.setText(""); replaceEdit.setText("")
                    regexBox.isChecked = false
                    prefixEdit.setText(""); suffixEdit.setText("")
                    numberBox.isChecked = false
                    extMode = if (name == "lowerExt") "lower" else "upper"
                    extBtn.text = extLabel()
                }
            }
        }

        val templateRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(2), 0, dp(8))
        }
        listOf(
            "纯序号01" to "seq",
            "原名_01" to "nameSeq",
            "加前缀" to "prefix",
            "加后缀" to "suffix",
            "查找替换" to "replace",
            "扩展名小写" to "lowerExt",
            "扩展名大写" to "upperExt",
            "拍摄时间" to "exifDate",
            "清理文件名" to "clean"
        ).forEach { (label, tpl) ->
            val b = Button(this).apply {
                text = label
                textSize = 12f
                isAllCaps = false
                minWidth = 0
                minimumWidth = 0
                setPadding(dp(12), 0, dp(12), 0)
                setOnClickListener { applyTemplate(tpl) }
            }
            templateRow.addView(b, LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, dp(40)
            ).apply { marginEnd = dp(6) })
        }
        val templateScroll = HorizontalScrollView(this).apply {
            isHorizontalScrollBarEnabled = false
            addView(templateRow)
        }

        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(8), dp(20), 0)
            addView(templateScroll)
            addView(findEdit); addView(replaceEdit)
            addView(regexBox); addView(ignoreCaseBox)
            addView(prefixEdit); addView(suffixEdit)
            addView(numberBox); addView(startEdit); addView(padEdit)
            addView(positionBtn); addView(sortBtn); addView(templateEdit)
            addView(cleanSpacesBox); addView(stripAdBox); addView(exifBox)
            addView(extBtn); addView(conflictBtn)
        }
        val scroll = ScrollView(this).apply { addView(box) }

        fun ruleJson() = org.json.JSONObject()
            .put("find", findEdit.text.toString())
            .put("replace", replaceEdit.text.toString())
            .put("regex", regexBox.isChecked)
            .put("ignore_case", ignoreCaseBox.isChecked)
            .put("prefix", prefixEdit.text.toString())
            .put("suffix", suffixEdit.text.toString())
            .put("numbering", numberBox.isChecked)
            .put("seq_start", startEdit.text.toString().toIntOrNull() ?: 1)
            .put("seq_pad", padEdit.text.toString().toIntOrNull() ?: 2)
            .put("seq_position", seqPosition)
            .put("ext_mode", extMode)
            .put("sort_by", sortBy)
            .put("name_template", templateEdit.text.toString())
            .put("clean_spaces", cleanSpacesBox.isChecked)
            .put("strip_ad", stripAdBox.isChecked)
            .put("use_exif_date", exifBox.isChecked)

        AlertDialog.Builder(this)
            .setTitle("批量改名 ${rels.size} 项")
            .setView(scroll)
            .setPositiveButton("预览") { _, _ ->
                showProgress("生成预览…", 0)
                ioResult({
                    Api.batchRenamePreview(shareIndex, rels, ruleJson(), conflict)
                }, { msg ->
                    runOnUiThread { hideProgress(); toast("预览失败：$msg") }
                }) { j ->
                    runOnUiThread {
                        hideProgress()
                        val arr = j.optJSONArray("results") ?: org.json.JSONArray()
                        val items = org.json.JSONArray()
                        val lines = ArrayList<String>()
                        var changed = 0
                        var failed = 0
                        for (i in 0 until arr.length()) {
                            val o = arr.optJSONObject(i) ?: continue
                            val st = o.optString("status")
                            if (st == "renamed") {
                                changed++
                                items.put(
                                    org.json.JSONObject()
                                        .put("path", o.optString("path"))
                                        .put("name", o.optString("new_name"))
                                )
                            } else if (st == "failed" || st == "invalid") {
                                failed++
                            }
                            if (lines.size < 15) {
                                lines.add(
                                    o.optString("old_name") + " → " +
                                        o.optString("new_name") +
                                        if (o.optString("error").isNotBlank()) "（${o.optString("error")}）" else ""
                                )
                            }
                        }
                        val summary = "可改名 $changed 项，问题 $failed 项。\n\n" + lines.joinToString("\n")
                        if (changed == 0) {
                            AlertDialog.Builder(this)
                                .setTitle("没有可执行的改名")
                                .setMessage(summary)
                                .setPositiveButton("知道了", null)
                                .show()
                        } else {
                            AlertDialog.Builder(this)
                                .setTitle("确认执行 $changed 项？")
                                .setMessage(summary)
                                .setPositiveButton("执行改名") { _, _ ->
                                    submitBatchRename(items, conflict)
                                }
                                .setNegativeButton("返回修改", null)
                                .show()
                        }
                    }
                }
            }
            .setNeutralButton("撤销上次") { _, _ -> undoBatchRename() }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun submitBatchRename(items: org.json.JSONArray, conflict: String) {
        showProgress("正在批量改名…", 0)
        ioResult({
            Api.batchRenameItems(shareIndex, items, conflict)
        }, { msg ->
            runOnUiThread { hideProgress(); toast("改名失败：$msg") }
        }) { j ->
            runOnUiThread {
                hideProgress()
                val renamed = j.optInt("renamed")
                val skipped = j.optInt("skipped")
                val unchanged = j.optInt("unchanged")
                val failed = j.optInt("failed")
                val msg = buildString {
                    append("已改名 ").append(renamed).append(" 项")
                    if (skipped > 0) append("，跳过 ").append(skipped)
                    if (unchanged > 0) append("，无变化 ").append(unchanged)
                    if (failed > 0) append("，失败 ").append(failed)
                }
                if (failed > 0) {
                    val errs = j.optJSONArray("results")?.let { arr ->
                        (0 until arr.length()).mapNotNull { i ->
                            val o = arr.optJSONObject(i)
                            if (o != null && o.optString("status") == "failed") {
                                o.optString("old_name").ifBlank { o.optString("path") } +
                                    "：" + o.optString("error")
                            } else null
                        }.take(8).joinToString("\n")
                    }.orEmpty()
                    AlertDialog.Builder(this).setTitle("部分失败").setMessage(msg + "\n\n" + errs)
                        .setPositiveButton("知道了", null).show()
                } else {
                    toast(msg)
                }
                if (renamed > 0) {
                    exitSelect()
                    load(relPath)
                }
            }
        }
    }

    private fun undoBatchRename() {
        AlertDialog.Builder(this)
            .setTitle("撤销最近一批改名？")
            .setMessage("若原文件名已被占用，对应项目会失败。")
            .setPositiveButton("撤销") { _, _ ->
                showProgress("正在撤销…", 0)
                ioResult({ Api.undoBatchRename(shareIndex) }, { msg ->
                    runOnUiThread { hideProgress(); toast("撤销失败：$msg") }
                }) { j ->
                    runOnUiThread {
                        hideProgress()
                        toast("已撤销 ${j.optInt("undone")} 项")
                        exitSelect()
                        load(relPath)
                    }
                }
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun askCreateMultiShare(paths: List<String>) {
        val pwd = EditText(this).apply { hint = "提取码（可留空）" }
        val note = EditText(this).apply { hint = "备注（可留空）" }
        var expireDays = 7
        var maxDownloads = 0
        val expiryOptions = linkedMapOf("1 天" to 1, "7 天" to 7, "30 天" to 30, "90 天" to 90, "永久" to 0)
        val countOptions = linkedMapOf("不限次数" to 0, "1 次" to 1, "5 次" to 5, "10 次" to 10, "50 次" to 50)
        val expiryBtn = Button(this)
        val countBtn = Button(this)
        val zipBox = CheckBox(this).apply { text = "允许一键打包 ZIP"; isChecked = true }
        fun refresh() {
            expiryBtn.text = "有效期：" + expiryOptions.entries.first { it.value == expireDays }.key
            countBtn.text = "下载次数：" + countOptions.entries.first { it.value == maxDownloads }.key
        }
        expiryBtn.setOnClickListener {
            val vals = expiryOptions.values.toList()
            expireDays = vals[(vals.indexOf(expireDays) + 1) % vals.size]
            refresh()
        }
        countBtn.setOnClickListener {
            val vals = countOptions.values.toList()
            maxDownloads = vals[(vals.indexOf(maxDownloads) + 1) % vals.size]
            refresh()
        }
        refresh()
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(8), dp(20), 0)
            addView(pwd); addView(note); addView(expiryBtn); addView(countBtn); addView(zipBox)
        }
        AlertDialog.Builder(this)
            .setTitle("创建清单分享：${paths.size} 项")
            .setView(box)
            .setPositiveButton("创建链接") { _, _ ->
                showProgress("创建分享…", 0)
                ioResult({
                    Api.createMultiShare(
                        shareIndex, paths, pwd.text.toString().trim(), expireDays,
                        maxDownloads, zipBox.isChecked, note.text.toString().trim()
                    )
                }, { msg -> runOnUiThread { hideProgress(); toast("创建失败：$msg") } }) { link ->
                    runOnUiThread {
                        hideProgress()
                        showLinkCreated(link.optString("id"), pwd.text.toString().trim())
                    }
                }
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun askCreateCollect(path: String, displayName: String) {
        val pwd = EditText(this).apply { hint = "提取码（可留空）" }
        val note = EditText(this).apply { hint = "备注（可留空）" }
        var expireDays = 7
        var maxUploads = 0
        var maxSize = 0
        val expiryOptions = linkedMapOf("1 天" to 1, "7 天" to 7, "30 天" to 30, "90 天" to 90, "永久" to 0)
        val countOptions = linkedMapOf("不限数量" to 0, "10 个" to 10, "50 个" to 50, "100 个" to 100, "500 个" to 500)
        val sizeOptions = linkedMapOf("不限大小" to 0, "10 MB" to 10, "100 MB" to 100, "1 GB" to 1024)
        val expiryBtn = Button(this)
        val countBtn = Button(this)
        val sizeBtn = Button(this)
        fun refresh() {
            expiryBtn.text = "有效期：" + expiryOptions.entries.first { it.value == expireDays }.key
            countBtn.text = "数量上限：" + countOptions.entries.first { it.value == maxUploads }.key
            sizeBtn.text = "单文件上限：" + sizeOptions.entries.first { it.value == maxSize }.key
        }
        expiryBtn.setOnClickListener {
            val vals = expiryOptions.values.toList(); expireDays = vals[(vals.indexOf(expireDays) + 1) % vals.size]; refresh()
        }
        countBtn.setOnClickListener {
            val vals = countOptions.values.toList(); maxUploads = vals[(vals.indexOf(maxUploads) + 1) % vals.size]; refresh()
        }
        sizeBtn.setOnClickListener {
            val vals = sizeOptions.values.toList(); maxSize = vals[(vals.indexOf(maxSize) + 1) % vals.size]; refresh()
        }
        refresh()
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(8), dp(20), 0)
            addView(pwd); addView(note); addView(expiryBtn); addView(countBtn); addView(sizeBtn)
        }
        AlertDialog.Builder(this)
            .setTitle("收集链接：$displayName")
            .setView(box)
            .setPositiveButton("创建链接") { _, _ ->
                showProgress("创建收集链接…", 0)
                ioResult({
                    Api.createCollectShare(
                        shareIndex, path, pwd.text.toString().trim(), expireDays,
                        maxUploads, maxSize, note.text.toString().trim()
                    )
                }, { msg -> runOnUiThread { hideProgress(); toast("创建失败：$msg") } }) { link ->
                    runOnUiThread {
                        hideProgress()
                        showLinkCreated(link.optString("id"), pwd.text.toString().trim())
                    }
                }
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun showLinkCreated(id: String, password: String) {
        val url = Api.shareUrl(id)
        AlertDialog.Builder(this)
            .setTitle("链接已创建")
            .setMessage(url + if (password.isNotBlank()) "\n提取码：$password" else "")
            .setPositiveButton("复制") { _, _ -> copyText("FShare 分享链接", url) }
            .setNeutralButton("系统分享") { _, _ -> shareText(url) }
            .setNegativeButton("关闭", null)
            .show()
    }

    private fun askCreateShare(path: String, displayName: String) {
        val pwd = EditText(this).apply { hint = "提取码（可留空）"; inputType = InputType.TYPE_CLASS_TEXT }
        val note = EditText(this).apply { hint = "备注（可留空）" }
        var expireDays = 7
        var maxDownloads = 0
        val expiryOptions = linkedMapOf("1 天" to 1, "7 天" to 7, "30 天" to 30, "90 天" to 90, "永久" to 0)
        val countOptions = linkedMapOf("不限次数" to 0, "1 次" to 1, "5 次" to 5, "10 次" to 10, "50 次" to 50, "100 次" to 100)
        val expiryBtn = Button(this)
        val countBtn = Button(this)
        val zipBox = CheckBox(this).apply { text = "允许目录打包 ZIP"; isChecked = true }
        fun refreshButtons() {
            expiryBtn.text = "有效期：" + expiryOptions.entries.first { it.value == expireDays }.key
            countBtn.text = "下载次数：" + countOptions.entries.first { it.value == maxDownloads }.key
        }
        expiryBtn.setOnClickListener {
            val vals = expiryOptions.values.toList()
            expireDays = vals[(vals.indexOf(expireDays) + 1) % vals.size]
            refreshButtons()
        }
        countBtn.setOnClickListener {
            val vals = countOptions.values.toList()
            maxDownloads = vals[(vals.indexOf(maxDownloads) + 1) % vals.size]
            refreshButtons()
        }
        refreshButtons()
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(8), dp(20), 0)
            addView(pwd); addView(note); addView(expiryBtn); addView(countBtn); addView(zipBox)
        }
        AlertDialog.Builder(this)
            .setTitle("分享：$displayName")
            .setView(box)
            .setPositiveButton("创建链接") { _, _ ->
                showProgress("创建分享…", 0)
                io({
                    val link = Api.createShare(
                        shareIndex, path,
                        pwd.text.toString().trim(),
                        expireDays, maxDownloads, zipBox.isChecked,
                        note.text.toString().trim()
                    )
                    val url = Api.shareUrl(link.id)
                    runOnUiThread {
                        hideProgress()
                        AlertDialog.Builder(this)
                            .setTitle("分享链接已创建")
                            .setMessage(url + if (pwd.text.isNotBlank()) "\n提取码：${pwd.text}" else "")
                            .setPositiveButton("复制") { _, _ -> copyText("FShare 分享链接", url) }
                            .setNeutralButton("系统分享") { _, _ -> shareText(url) }
                            .setNegativeButton("关闭", null)
                            .show()
                    }
                }, { msg -> runOnUiThread { hideProgress(); toast("创建失败：$msg") } })
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun copyText(label: String, text: String) {
        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        cm.setPrimaryClip(ClipData.newPlainText(label, text))
        toast("已复制")
    }

    private fun shareText(text: String) {
        val intent = Intent(Intent.ACTION_SEND)
            .setType("text/plain")
            .putExtra(Intent.EXTRA_TEXT, text)
        startActivity(Intent.createChooser(intent, "分享链接"))
    }

    private fun showMore() {
        val items = ArrayList<String>()
        val licMode = licenseInfo?.optString("mode").orEmpty()
        val licLabel = when (licMode) {
            "activated" -> "授权状态：已激活"
            "trial" -> "授权状态：试用中"
            "grace" -> "授权状态：宽限期"
            "readonly" -> "授权状态：只读模式，点此激活"
            else -> "授权 / 激活"
        }
        items.add(licLabel)
        items.add(if (grid) "切换为列表" else "切换为图片网格")
        items.add("刷新当前目录")
        items.add("搜索当前共享")
        items.add("空间清理 / 重复文件")
        items.add("日志 / 登录安全")
        items.add("回收站")
        items.add("我的分享链接")
        if (selected.size == 1) {
            items.add("重命名选中的 1 项")
            items.add("分享选中的 1 项")
        }
        items.add("分享当前目录")
        items.add("创建文件收集链接（上传到当前目录）")
        items.add("打开下载目录")
        items.add("打开相册")
        items.add("保存位置设置")
        items.add("我的电脑（多台切换）")
        items.add("添加电脑")
        items.add("切换线路（内网 / 外网）")
        AlertDialog.Builder(this)
            .setItems(items.toTypedArray()) { _, which ->
                when (items[which]) {
                    licLabel -> showLicenseCenter()
                    "刷新当前目录" -> load(relPath)
                    "搜索当前共享" -> askSearch()
                    "空间清理 / 重复文件" -> openStorageCleanup()
                    "日志 / 登录安全" -> openSecurityCenter()
                    "回收站" -> openTrash()
                    "我的分享链接" -> openShares()
                    "分享当前目录" -> askCreateShare(
                        relPath,
                        if (relPath.isEmpty()) shares.getOrElse(shareIndex) { "共享根" }
                        else relPath.substringAfterLast('/')
                    )
                    "创建文件收集链接（上传到当前目录）" -> askCreateCollect(
                        relPath,
                        if (relPath.isEmpty()) shares.getOrElse(shareIndex) { "共享根" }
                        else relPath.substringAfterLast('/')
                    )
                    "分享选中的 1 项" -> {
                        val rel = selected.firstOrNull()
                        val target = entries.firstOrNull { it.rel == rel }
                        if (rel != null && target != null) askCreateShare(rel, target.name)
                    }
                    "我的电脑（多台切换）" -> { renderProfileList(); connectPanel.visibility = View.VISIBLE }
                    "添加电脑" -> openProfileDialog()
                    "切换线路（内网 / 外网）" -> showRouteSwitch()
                    "重命名选中的 1 项" -> askRename()
                    "保存位置设置" -> openSettings()
                    "打开下载目录" -> openDownloadFolder()
                    "打开相册" -> openAlbum()
                    else -> {
                        grid = !grid
                        prefs.edit().putBoolean("grid", grid).apply()
                        render()
                    }
                }
            }
            .show()
    }

    // ------------------------------------------------------------ 上传
    private fun chooseUpload() {
        if (!canUpload) {
            toast("电脑端关闭了上传")
            return
        }
        val items = arrayOf("从相册选（可多选）", "从视频里选（可多选）", "从文件选（可多选）")
        AlertDialog.Builder(this)
            .setTitle("上传到：" + if (relPath.isEmpty()) shares.getOrElse(shareIndex) { "" } else relPath)
            .setItems(items) { _, which ->
                pickFiles(
                    when (which) {
                        0 -> "image"
                        1 -> "video"
                        else -> "any"
                    }
                )
            }
            .show()
    }

    private fun pickFiles(kind: String) {
        val type = when (kind) {
            "image" -> "image/*"
            "video" -> "video/*"
            else -> "*/*"
        }
        val doc = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            this.type = type
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
        }
        try {
            startActivityForResult(doc, REQ_PICK)
            return
        } catch (e: Exception) {
            Log.w("FShare", "OPEN_DOCUMENT 不可用", e)
        }
        val get = Intent(Intent.ACTION_GET_CONTENT).apply {
            this.type = type
            addCategory(Intent.CATEGORY_OPENABLE)
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
        }
        try {
            startActivityForResult(Intent.createChooser(get, "选择要上传的文件"), REQ_PICK)
        } catch (e: Exception) {
            toast("这台手机的选文件界面打不开")
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == REQ_PREVIEW_ACTION && resultCode == RESULT_OK) {
            if (data?.getBooleanExtra(ViewerActivity.EXTRA_CHANGED, false) == true) {
                load(relPath)
            }
            val rel = data?.getStringExtra(TextActivity.EXTRA_ACTION_REL)
            val target = rel?.let { r -> entries.firstOrNull { it.rel == r } }
            if (target != null) openEntryActions(target)
            super.onActivityResult(requestCode, resultCode, data)
            return
        }
        if (requestCode == REQ_TREE && resultCode == RESULT_OK) {
            val uri = data?.data
            if (uri != null) {
                try {
                    contentResolver.takePersistableUriPermission(
                        uri,
                        Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                    )
                } catch (ex: Exception) {
                    Log.w("FShare", "持久化目录授权失败", ex)
                }
                prefs.edit().putString("save_tree", uri.toString()).apply()
                toast("保存位置已设为：" + whereText())
            }
            super.onActivityResult(requestCode, resultCode, data)
            return
        }
        if (requestCode == REQ_PICK) {
            val uris = ArrayList<Uri>()
            if (resultCode == RESULT_OK && data != null) {
                val clip = data.clipData
                if (clip != null) {
                    for (i in 0 until clip.itemCount) uris.add(clip.getItemAt(i).uri)
                } else {
                    data.data?.let { uris.add(it) }
                }
            }
            if (uris.isNotEmpty()) uploadAll(uris)
        }
        super.onActivityResult(requestCode, resultCode, data)
    }

    private fun uploadAll(uris: List<Uri>) {
        val target = relPath
        showProgress("准备上传 ${uris.size} 个文件…", 0)
        // 注意：进度条必须在主线程更新，否则部分机型会抛
        // "Only the original thread that created a view hierarchy can touch its views"
        Thread {
            var ok = 0
            uris.forEachIndexed { idx, uri ->
                val name = queryName(uri) ?: ("upload_" + System.currentTimeMillis())
                try {
                    val size = querySize(uri)
                    val ins = contentResolver.openInputStream(uri)
                        ?: throw Exception("打不开这个文件")
                    var lastPct = -1
                    Api.upload(shareIndex, target, name, ins, size) { pct ->
                        if (pct != lastPct) {
                            lastPct = pct
                            runOnUiThread { showProgress("(${idx + 1}/${uris.size}) $name  $pct%", pct) }
                        }
                    }
                    ok++
                } catch (e: Exception) {
                    Log.w("FShare", "上传失败 $name", e)
                    runOnUiThread { toast("$name 上传失败：${e.message}") }
                }
            }
            val n = ok
            runOnUiThread {
                hideProgress()
                toast("已上传 $n/${uris.size} 个文件")
                // 上传目标是发起时的目录，回到这个目录让用户马上看到结果
                load(target)
            }
        }.start()
    }

    private fun queryName(uri: Uri): String? {
        try {
            contentResolver.query(uri, null, null, null, null)?.use { c: Cursor ->
                val i = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (i >= 0 && c.moveToFirst()) return c.getString(i)
            }
        } catch (e: Exception) {
            Log.w("FShare", "取文件名失败", e)
        }
        return uri.lastPathSegment?.substringAfterLast('/')
    }

    private fun querySize(uri: Uri): Long {
        try {
            contentResolver.query(uri, null, null, null, null)?.use { c: Cursor ->
                val i = c.getColumnIndex(OpenableColumns.SIZE)
                if (i >= 0 && c.moveToFirst() && !c.isNull(i)) return c.getLong(i)
            }
        } catch (e: Exception) {
            // 忽略
        }
        return -1
    }

    // ------------------------------------------------------------ 局域网扫描
    private fun scanLan() {
        scanList.removeAllViews()
        tvScan.text = "正在扫描局域网里的电脑…"
        Thread {
            val found = LinkedHashMap<String, String>()
            var sock: DatagramSocket? = null
            try {
                sock = DatagramSocket()
                sock.broadcast = true
                sock.soTimeout = 350
                val msg = "FSHARE_DISCOVER".toByteArray()
                val broadcast = InetAddress.getByName("255.255.255.255")
                repeat(3) {
                    sock.send(DatagramPacket(msg, msg.size, broadcast, 8687))
                    Thread.sleep(120)
                }
                val buf = ByteArray(2048)
                val deadline = System.currentTimeMillis() + 1600
                while (System.currentTimeMillis() < deadline) {
                    try {
                        val p = DatagramPacket(buf, buf.size)
                        sock.receive(p)
                        val text = String(p.data, 0, p.length, Charsets.UTF_8)
                        val port = Regex("\"port\"\\s*:\\s*(\\d+)").find(text)?.groupValues?.get(1) ?: "8686"
                        val name = Regex("\"host\"\\s*:\\s*\"([^\"]*)\"").find(text)?.groupValues?.get(1).orEmpty()
                        found["${p.address.hostAddress}:$port"] = name
                    } catch (e: Exception) {
                        // 超时继续
                    }
                }
            } catch (e: Exception) {
                runOnUiThread { tvScan.text = "扫描失败：" + (e.message ?: "网络异常") }
            } finally {
                sock?.close()
            }
            runOnUiThread {
                scanList.removeAllViews()
                if (found.isEmpty()) {
                    tvScan.text = "没扫到。看电脑端窗口的地址，手动填 IP:端口。"
                    return@runOnUiThread
                }
                tvScan.text = "找到 ${found.size} 台，点一下保存并连接："
                found.forEach { (hp, name) ->
                    val b = Button(this)
                    b.text = if (name.isBlank()) hp else "$name（$hp）"
                    b.isAllCaps = false
                    b.textSize = 14f
                    b.setOnClickListener {
                        val cur = activeProfile()
                        val draft = PcProfile(
                            newId(),
                            name.ifBlank { "我的电脑" },
                            hp, "",
                            cur?.pwd ?: "",
                            cur?.smart ?: true,
                            name, ""
                        )
                        openProfileDialog(draft)
                    }
                    scanList.addView(b)
                }
            }
        }.start()
    }

    // ------------------------------------------------------------ 进度 / 工具
    private fun showProgress(text: String, pct: Int) {
        progressRow.visibility = View.VISIBLE
        progressText.text = text
        progressBar.progress = pct
    }

    private fun hideProgress() {
        progressRow.visibility = View.GONE
    }

    private fun io(
        work: () -> Unit,
        onError: (String) -> Unit,
        onAuth: ((Api.ApiException) -> Unit)? = null
    ) {
        Thread {
            try {
                work()
            } catch (e: Exception) {
                Log.w("FShare", "网络错误", e)
                if (e is Api.ApiException && e.isLicenseReadonly) {
                    runOnUiThread {
                        hideProgress()
                        showLicenseDialog(e.license)
                    }
                } else if (e is Api.ApiException && e.isAuth) {
                    if (onAuth != null) {
                        // 调用方自己处理（连接、列表需要额外复位面板状态）
                        onAuth(e)
                    } else {
                        // 其余所有请求（上传/下载/新建/删除/重命名等）统一弹密码框，
                        // 不能只闪一句“需要密码”，否则用户停在列表里无法就地恢复。
                        runOnUiThread {
                            hideProgress()
                            val p = activeProfile()
                            if (p != null) askPassword(p)
                            else toast("需要密码，请返回重新连接")
                        }
                    }
                } else {
                    onError(e.message ?: "网络错误")
                }
            }
        }.start()
    }

    private fun <T> ioResult(
        work: () -> T,
        onError: (String) -> Unit,
        onSuccess: (T) -> Unit
    ) {
        io({
            val result = work()
            runOnUiThread { onSuccess(result) }
        }, onError)
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun toast(msg: String) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (connectPanel.visibility == View.VISIBLE && Api.base.isNotBlank()) {
            connectPanel.visibility = View.GONE
            return
        }
        if (selectMode) {
            exitSelect()
            return
        }
        if (relPath.isNotEmpty()) {
            load(parentOf(relPath))
            return
        }
        super.onBackPressed()
    }

    private data class ThumbRow(
        val title: String,
        val sub: String,
        val imageUrl: String?,
        val emoji: String
    )

    private class DialogRowHolder(view: View) {
        val thumb: ImageView = view.findViewById(R.id.thumb)
        val icon: TextView = view.findViewById(R.id.icon)
        val name: TextView = view.findViewById(R.id.name)
        val sub: TextView = view.findViewById(R.id.sub)
    }

    private inner class ThumbListAdapter(
        private val rows: List<ThumbRow>
    ) : android.widget.BaseAdapter() {
        override fun getCount(): Int = rows.size
        override fun getItem(position: Int): Any = rows[position]
        override fun getItemId(position: Int): Long = position.toLong()

        override fun getView(position: Int, convertView: View?, parent: ViewGroup?): View {
            val view = convertView ?: layoutInflater.inflate(R.layout.item_dialog_thumb, parent, false)
            val h = (view.tag as? DialogRowHolder) ?: DialogRowHolder(view).also { view.tag = it }
            val row = rows[position]
            h.name.text = row.title
            h.sub.text = row.sub
            val url = row.imageUrl
            if (url != null) {
                h.thumb.visibility = View.VISIBLE
                h.icon.visibility = View.GONE
                ImageLoader.load(url, h.thumb, dp(84)) {
                    if (h.thumb.tag == url) {
                        h.thumb.visibility = View.GONE
                        h.icon.visibility = View.VISIBLE
                        h.icon.text = row.emoji
                    }
                }
            } else {
                h.thumb.visibility = View.GONE
                h.icon.visibility = View.VISIBLE
                h.icon.text = row.emoji
            }
            return view
        }
    }

    // ------------------------------------------------------------ 列表适配器
    private inner class FileAdapter : RecyclerView.Adapter<FileAdapter.VH>() {

        inner class VH(val root: View) : RecyclerView.ViewHolder(root) {
            val thumb: ImageView = root.findViewById(R.id.thumb)
            val icon: TextView = root.findViewById(R.id.icon)
            val name: TextView = root.findViewById(R.id.name)
            val sub: TextView = root.findViewById(R.id.sub)
            val check: TextView = root.findViewById(R.id.check)
        }

        override fun getItemCount(): Int = entries.size

        override fun getItemViewType(position: Int): Int = if (grid) 1 else 0

        override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): VH {
            val layout = if (viewType == 1) R.layout.item_grid else R.layout.item_file
            return VH(LayoutInflater.from(parent.context).inflate(layout, parent, false))
        }

        override fun onBindViewHolder(h: VH, position: Int) {
            val e = entries[position]
            val isSel = selected.contains(e.rel)

            if (grid) {
                val w = rv.width - rv.paddingLeft - rv.paddingRight
                val side = if (w > 0) w / 3 - dp(6) else dp(118)
                val lp = h.root.layoutParams
                lp.height = side
                h.root.layoutParams = lp
            }

            h.name.text = e.name
            h.root.setBackgroundResource(if (isSel) R.drawable.bg_sel else R.drawable.bg_card)
            h.check.setBackgroundResource(if (isSel) R.drawable.chk_on else R.drawable.chk_off)
            h.check.text = if (isSel) "✓" else ""

            if (e.kind == "image") {
                h.thumb.visibility = View.VISIBLE
                h.icon.visibility = View.GONE
                val url = Api.thumbUrl(shareIndex, e.rel)
                ImageLoader.load(url, h.thumb, dp(120)) {
                    if (h.thumb.tag == url) {
                        h.thumb.visibility = View.GONE
                        h.icon.visibility = View.VISIBLE
                        h.icon.text = "🖼"
                    }
                }
            } else {
                ImageLoader.cancel(h.thumb)
                h.thumb.visibility = View.GONE
                h.icon.visibility = View.VISIBLE
                h.icon.text = iconOf(e)
            }

            if (grid) {
                h.sub.visibility = View.GONE
            } else {
                h.sub.visibility = View.VISIBLE
                h.sub.text = if (e.dir) "文件夹" else fmtSize(e.size) + " · " + fmtTime(e.mtime)
            }

            h.root.setOnClickListener {
                if (selectMode) toggleSelect(e.rel) else open(e)
            }
            h.root.setOnLongClickListener {
                if (!selectMode) enterSelect(e.rel)
                true
            }
            h.check.setOnClickListener {
                if (selectMode) toggleSelect(e.rel) else enterSelect(e.rel)
            }
        }
    }

    private fun iconOf(e: Entry): String = iconOfKind(e.kind, e.dir)

    private fun iconOfKind(kind: String?, dir: Boolean): String = when {
        dir -> "📁"
        kind == "image" -> "🖼"
        kind == "video" -> "🎬"
        kind == "audio" -> "🎵"
        kind == "text" -> "📝"
        kind == "doc" -> "📄"
        kind == "archive" -> "🗜"
        kind == "code" -> "📜"
        kind == "app" -> "📦"
        else -> "📦"
    }

    private fun fmtSize(n: Long): String = when {
        n < 1024 -> "$n B"
        n < 1024 * 1024 -> "${n / 1024} KB"
        n < 1024L * 1024 * 1024 -> String.format(Locale.US, "%.1f MB", n / 1024.0 / 1024.0)
        else -> String.format(Locale.US, "%.2f GB", n / 1024.0 / 1024.0 / 1024.0)
    }

    private fun fmtTime(ts: Long): String {
        if (ts <= 0) return ""
        return SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.CHINA).format(Date(ts * 1000))
    }

    companion object {
        private const val REQ_PICK = 2001
        private const val REQ_TREE = 2002
        private const val REQ_PERM = 2003
        private const val REQ_PREVIEW_ACTION = 2004
        // 这类扩展名统一当纯文本交给手机记事本 / 文本阅读器
        private val TEXT_MIME_EXT = setOf(
            "txt", "md", "markdown", "log", "csv", "tsv", "json", "xml", "yml", "yaml",
            "ini", "conf", "cfg", "properties", "sql", "bat", "cmd", "ps1", "sh", "py",
            "js", "ts", "java", "kt", "c", "h", "cpp", "hpp", "cs", "go", "rs", "php",
            "html", "htm", "css", "vue", "toml"
        )
    }
}
