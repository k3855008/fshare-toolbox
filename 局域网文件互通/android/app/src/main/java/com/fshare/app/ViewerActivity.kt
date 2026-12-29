package com.fshare.app

import android.app.Activity
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.text.InputType
import android.view.MotionEvent
import android.view.View
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast

/** 全屏看图：左右滑动切换，单击左右两侧翻页，点中间显示/隐藏顶栏；底部直接提供文件操作。 */
class ViewerActivity : Activity() {

    private lateinit var img: ImageView
    private lateinit var title: TextView
    private lateinit var hint: TextView
    private lateinit var topBar: View
    private lateinit var actionBar: LinearLayout

    private var share = 0
    private var rels: ArrayList<String> = ArrayList()
    private var names: ArrayList<String> = ArrayList()
    private var index = 0
    private var canDelete = true
    private var changed = false
    private var busy = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_viewer)

        img = findViewById(R.id.img)
        title = findViewById(R.id.vTitle)
        hint = findViewById(R.id.hint)
        topBar = findViewById(R.id.topBar)
        actionBar = findViewById(R.id.actionBar)

        share = intent.getIntExtra("share", 0)
        index = intent.getIntExtra("index", 0)
        canDelete = intent.getBooleanExtra(EXTRA_CAN_DELETE, true)
        intent.getStringArrayListExtra("rels")?.let { rels = it }
        intent.getStringArrayListExtra("names")?.let { names = it }
        if (index !in rels.indices) index = 0

        findViewById<Button>(R.id.vClose).setOnClickListener { finish() }
        findViewById<Button>(R.id.btnShare).setOnClickListener { shareCurrent() }
        findViewById<Button>(R.id.btnCopy).setOnClickListener { pickMoveCopy("copy") }
        findViewById<Button>(R.id.btnMove).setOnClickListener { pickMoveCopy("move") }
        findViewById<Button>(R.id.btnRename).apply {
            visibility = if (canDelete) View.VISIBLE else View.GONE
            setOnClickListener { renameCurrent() }
        }
        findViewById<Button>(R.id.btnDelete).apply {
            visibility = if (canDelete) View.VISIBLE else View.GONE
            setOnClickListener { deleteCurrent() }
        }
        findViewById<Button>(R.id.btnSave).setOnClickListener { saveCurrent() }

        var downX = 0f
        var downY = 0f
        var downAt = 0L
        img.setOnTouchListener { v, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downX = ev.x
                    downY = ev.y
                    downAt = System.currentTimeMillis()
                }
                MotionEvent.ACTION_UP -> {
                    val dx = ev.x - downX
                    val dy = ev.y - downY
                    if (Math.abs(dx) > 70 && Math.abs(dx) > Math.abs(dy)) {
                        step(if (dx < 0) 1 else -1)
                    } else if (Math.abs(dx) < 14 && Math.abs(dy) < 14 &&
                        System.currentTimeMillis() - downAt < 400
                    ) {
                        val w = v.width
                        when {
                            ev.x < w * 0.3f -> step(-1)
                            ev.x > w * 0.7f -> step(1)
                            else -> topBar.visibility =
                                if (topBar.visibility == View.VISIBLE) View.GONE else View.VISIBLE
                        }
                    }
                }
            }
            true
        }

        show()
    }

    private fun step(delta: Int) {
        if (rels.isEmpty()) return
        index = (index + delta + rels.size) % rels.size
        show()
    }

    private fun show() {
        if (rels.isEmpty()) {
            finish()
            return
        }
        val rel = rels[index]
        val name = currentName()
        title.text = name
        hint.text = "${index + 1} / ${rels.size}　左右滑动切换"
        img.setImageResource(R.drawable.ph)
        ImageLoader.load(
            Api.fileUrl(share, rel, false),
            img,
            resources.displayMetrics.widthPixels
        )
    }

    private fun currentRel(): String? = rels.getOrNull(index)

    private fun currentName(): String =
        names.getOrElse(index) { rels.getOrNull(index)?.substringAfterLast('/').orEmpty() }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun setBusy(value: Boolean, waiting: String? = null) {
        busy = value
        for (i in 0 until actionBar.childCount) {
            actionBar.getChildAt(i).isEnabled = !value
        }
        if (waiting != null) toast(waiting)
    }

    private fun markChanged() {
        changed = true
        setResult(RESULT_OK, Intent().putExtra(EXTRA_CHANGED, true))
    }

    private fun finishWithChanged() {
        markChanged()
        finish()
    }

    private fun onError(prefix: String, e: Exception) {
        runOnUiThread {
            setBusy(false)
            toast("$prefix：${e.message ?: "网络错误"}")
        }
    }

    private fun shareCurrent() {
        val rel = currentRel() ?: return
        val displayName = currentName()
        val pwd = EditText(this).apply {
            hint = "提取码（可留空）"
            inputType = InputType.TYPE_CLASS_TEXT
        }
        val note = EditText(this).apply { hint = "备注（可留空）" }
        var expireDays = 7
        var maxDownloads = 0
        val expiryOptions = linkedMapOf("1 天" to 1, "7 天" to 7, "30 天" to 30, "90 天" to 90, "永久" to 0)
        val countOptions = linkedMapOf("不限次数" to 0, "1 次" to 1, "5 次" to 5, "10 次" to 10, "50 次" to 50)
        val expiryBtn = Button(this)
        val countBtn = Button(this)
        val zipBox = CheckBox(this).apply { text = "允许目录打包 ZIP"; isChecked = true }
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
            addView(pwd)
            addView(note)
            addView(expiryBtn)
            addView(countBtn)
            addView(zipBox)
        }
        AlertDialog.Builder(this)
            .setTitle("分享：$displayName")
            .setView(box)
            .setPositiveButton("创建链接") { _, _ ->
                if (busy) return@setPositiveButton
                setBusy(true, "正在创建分享…")
                Thread {
                    try {
                        val link = Api.createShare(
                            share, rel,
                            pwd.text.toString().trim(),
                            expireDays, maxDownloads, zipBox.isChecked,
                            note.text.toString().trim()
                        )
                        val url = Api.shareUrl(link.id)
                        runOnUiThread {
                            setBusy(false)
                            AlertDialog.Builder(this)
                                .setTitle("分享链接已创建")
                                .setMessage(url + if (pwd.text.isNotBlank()) "\n提取码：${pwd.text}" else "")
                                .setPositiveButton("复制") { _, _ -> copyText(url) }
                                .setNeutralButton("系统分享") { _, _ -> shareText(url) }
                                .setNegativeButton("关闭", null)
                                .show()
                        }
                    } catch (e: Exception) {
                        onError("创建失败", e)
                    }
                }.start()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun copyText(text: String) {
        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        cm.setPrimaryClip(ClipData.newPlainText("FShare", text))
        toast("链接已复制")
    }

    private fun shareText(text: String) {
        try {
            val intent = Intent(Intent.ACTION_SEND).apply {
                type = "text/plain"
                putExtra(Intent.EXTRA_TEXT, text)
            }
            startActivity(Intent.createChooser(intent, "分享链接"))
        } catch (e: Exception) {
            copyText(text)
        }
    }

    private fun pickMoveCopy(action: String) {
        val rel = currentRel() ?: return
        showDestPicker(action, rel, share, "")
    }

    private fun showDestPicker(action: String, rel: String, targetShare: Int, path: String) {
        if (busy) return
        setBusy(true, "读取文件夹…")
        Thread {
            try {
                val names = Api.shareNames()
                val dirs = Api.list(targetShare, path).filter { it.dir }
                runOnUiThread {
                    setBusy(false)
                    data class Pick(val label: String, val run: () -> Unit)
                    val picks = ArrayList<Pick>()
                    if (path.isNotEmpty()) {
                        val parent = if (path.contains('/')) path.substringBeforeLast('/') else ""
                        picks.add(Pick("⬆ 上一级") { showDestPicker(action, rel, targetShare, parent) })
                    }
                    dirs.forEach { d ->
                        picks.add(Pick("📁 ${d.name}") {
                            showDestPicker(action, rel, targetShare, d.rel)
                        })
                    }
                    picks.add(Pick("✅ 选择当前文件夹") { showConflictPicker(action, rel, targetShare, path) })
                    val title = (if (action == "move") "移动" else "复制") + "到：" +
                        names.getOrElse(targetShare) { "共享" } +
                        (if (path.isEmpty()) "" else "/$path")
                    AlertDialog.Builder(this)
                        .setTitle(title)
                        .setItems(picks.map { it.label }.toTypedArray()) { _, which -> picks[which].run() }
                        .setNeutralButton("切换共享") { _, _ -> showTargetSharePicker(action, rel) }
                        .setNegativeButton("取消", null)
                        .show()
                }
            } catch (e: Exception) {
                onError("读取目录失败", e)
            }
        }.start()
    }

    private fun showTargetSharePicker(action: String, rel: String) {
        Thread {
            try {
                val names = Api.shareNames()
                runOnUiThread {
                    AlertDialog.Builder(this)
                        .setTitle("选择目标共享")
                        .setItems(names.toTypedArray()) { _, which ->
                            showDestPicker(action, rel, which, "")
                        }
                        .show()
                }
            } catch (e: Exception) {
                onError("读取共享失败", e)
            }
        }.start()
    }

    private fun showConflictPicker(action: String, rel: String, targetShare: Int, dest: String) {
        val labels = arrayOf("同名自动改名（推荐）", "覆盖同名文件", "跳过同名文件")
        val values = arrayOf("rename", "overwrite", "skip")
        AlertDialog.Builder(this)
            .setTitle("同名文件处理")
            .setItems(labels) { _, which ->
                submitMoveCopy(action, rel, targetShare, dest, values[which])
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun submitMoveCopy(action: String, rel: String, targetShare: Int, dest: String, conflict: String) {
        setBusy(true, if (action == "move") "正在移动…" else "正在复制…")
        Thread {
            try {
                val j = Api.moveCopy(share, listOf(rel), targetShare, dest, action, conflict)
                runOnUiThread {
                    setBusy(false)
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
                        AlertDialog.Builder(this)
                            .setTitle("操作未完全成功")
                            .setMessage(msg)
                            .setPositiveButton("知道了", null)
                            .show()
                    } else {
                        toast(msg)
                        if (action == "move") finishWithChanged()
                    }
                }
            } catch (e: Exception) {
                onError(if (action == "move") "移动失败" else "复制失败", e)
            }
        }.start()
    }

    private fun renameCurrent() {
        val rel = currentRel() ?: return
        val oldName = currentName()
        val input = EditText(this).apply { setText(oldName) }
        val dot = oldName.lastIndexOf('.')
        if (dot > 0) input.setSelection(0, dot) else input.setSelection(oldName.length)
        val box = LinearLayout(this).apply {
            setPadding(dp(20), dp(8), dp(20), 0)
            addView(input)
        }
        AlertDialog.Builder(this)
            .setTitle("重命名")
            .setView(box)
            .setPositiveButton("确定") { _, _ ->
                val name = input.text.toString().trim()
                if (name.isEmpty() || name == oldName) return@setPositiveButton
                setBusy(true, "正在改名…")
                Thread {
                    try {
                        Api.rename(share, rel, name)
                        runOnUiThread {
                            setBusy(false)
                            val parent = rel.substringBeforeLast('/', "")
                            val newRel = if (parent.isEmpty()) name else "$parent/$name"
                            rels[index] = newRel
                            names[index] = name
                            markChanged()
                            show()
                            toast("已重命名")
                        }
                    } catch (e: Exception) {
                        onError("改名失败", e)
                    }
                }.start()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun deleteCurrent() {
        val rel = currentRel() ?: return
        val name = currentName()
        AlertDialog.Builder(this)
            .setTitle("删除文件")
            .setMessage("确定删除「$name」吗？\n文件会进入电脑端 FShare 回收站；未开启回收站时会永久删除。")
            .setPositiveButton("删除") { _, _ ->
                setBusy(true, "正在删除…")
                Thread {
                    try {
                        Api.delete(share, listOf(rel))
                        runOnUiThread {
                            setBusy(false)
                            toast("已删除")
                            finishWithChanged()
                        }
                    } catch (e: Exception) {
                        onError("删除失败", e)
                    }
                }.start()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun saveCurrent() {
        val rel = currentRel() ?: return
        val name = currentName()
        try {
            val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            val req = DownloadManager.Request(Uri.parse(Api.fileUrl(share, rel, true)))
            req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "FShare/$name")
            req.setTitle(name)
            dm.enqueue(req)
            Toast.makeText(this, "正在保存到手机「下载/FShare」", Toast.LENGTH_SHORT).show()
        } catch (e: Exception) {
            Toast.makeText(this, "保存失败：" + e.message, Toast.LENGTH_SHORT).show()
        }
    }

    private fun toast(msg: String) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
    }

    companion object {
        const val EXTRA_ACTION_REL = "action_rel"
        const val EXTRA_CHANGED = "changed"
        const val EXTRA_CAN_DELETE = "can_delete"
    }
}
