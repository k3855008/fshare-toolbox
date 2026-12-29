package com.fshare.app

import android.app.Activity
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.util.Log
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import java.nio.ByteBuffer
import java.nio.charset.Charset
import java.nio.charset.CodingErrorAction

/**
 * 文本查看器：txt / md / json / log / 代码这类文件，点一下直接在手机上看，
 * 不用先下载再去文件管理里找记事本。右上能复制全部，也能存到手机的下载目录。
 */
class TextActivity : Activity() {

    private var share = 0
    private var rel = ""
    private var fileName = ""
    private var content = ""

    private lateinit var bodyView: TextView
    private lateinit var titleView: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        share = intent.getIntExtra("share", 0)
        rel = intent.getStringExtra("rel").orEmpty()
        fileName = intent.getStringExtra("name") ?: rel.substringAfterLast('/')
        setContentView(buildUi())
        loadText()
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun buildUi(): ViewGroup {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#12171D"))
        }

        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundColor(Color.parseColor("#181F27"))
            setPadding(dp(4), 0, dp(6), 0)
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(52)
            )
        }

        val btnBack = Button(this).apply {
            text = "‹"
            textSize = 26f
            setTextColor(Color.parseColor("#E8EEF6"))
            setBackgroundColor(Color.TRANSPARENT)
            isAllCaps = false
            minWidth = 0
            minimumWidth = 0
            minHeight = 0
            minimumHeight = 0
            layoutParams = LinearLayout.LayoutParams(dp(42), dp(40))
            setOnClickListener { finish() }
        }

        titleView = TextView(this).apply {
            text = fileName
            textSize = 14f
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.MIDDLE
            setTextColor(Color.parseColor("#E8EEF6"))
            setPadding(dp(4), 0, dp(4), 0)
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }

        val btnActions = Button(this).apply {
            text = "操作"
            textSize = 12f
            isAllCaps = false
            setTextColor(Color.parseColor("#E8EEF6"))
            setBackgroundColor(Color.TRANSPARENT)
            minWidth = 0
            minimumWidth = 0
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, dp(40)
            )
            setOnClickListener { openActions() }
        }

        val btnCopy = Button(this).apply {
            text = "复制"
            textSize = 12f
            isAllCaps = false
            setTextColor(Color.parseColor("#8B9AAB"))
            setBackgroundColor(Color.TRANSPARENT)
            minWidth = 0
            minimumWidth = 0
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, dp(40)
            )
            setOnClickListener { copyAll() }
        }

        val btnSave = Button(this).apply {
            text = "存到手机"
            textSize = 12f
            isAllCaps = false
            setTextColor(Color.parseColor("#3F9CFF"))
            setBackgroundColor(Color.TRANSPARENT)
            minWidth = 0
            minimumWidth = 0
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, dp(40)
            )
            setOnClickListener { saveToPhone() }
        }

        bar.addView(btnBack)
        bar.addView(titleView)
        bar.addView(btnActions)
        bar.addView(btnCopy)
        bar.addView(btnSave)

        val scroll = ScrollView(this).apply {
            setBackgroundColor(Color.parseColor("#0E1319"))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f
            )
        }

        bodyView = TextView(this).apply {
            text = "正在读取…"
            textSize = 13f
            setTextColor(Color.parseColor("#D6E2EE"))
            typeface = android.graphics.Typeface.MONOSPACE
            setTextIsSelectable(true)
            setPadding(dp(14), dp(12), dp(14), dp(40))
            setLineSpacing(dp(3).toFloat(), 1f)
        }
        scroll.addView(bodyView, ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ))

        root.addView(bar)
        root.addView(scroll)
        return root
    }

    private fun loadText() {
        Thread {
            try {
                val bytes = Api.getBytes(share, rel)
                val text = decode(bytes)
                runOnUiThread {
                    content = text
                    bodyView.text = if (text.isBlank()) "（这个文件是空的）" else text
                    titleView.text = "$fileName · ${fmtSize(bytes.size.toLong())}"
                }
            } catch (e: Exception) {
                Log.w("FShare", "读取文本失败", e)
                runOnUiThread {
                    bodyView.text = "读取失败：${e.message ?: "网络错误"}\n\n可以点右上「存到手机」下载后用记事本打开。"
                }
            }
        }.start()
    }

    /** 先按 UTF-8 严格解码，失败就按 GB18030（记事本常见）解 */
    private fun decode(bytes: ByteArray): String {
        if (bytes.isEmpty()) return ""
        return try {
            val dec = Charsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT)
            dec.decode(ByteBuffer.wrap(bytes)).toString()
        } catch (e: Exception) {
            try {
                Charset.forName("GB18030").decode(ByteBuffer.wrap(bytes)).toString()
            } catch (e2: Exception) {
                String(bytes, Charsets.UTF_8)
            }
        }
    }

    private fun openActions() {
        setResult(
            RESULT_OK,
            Intent().putExtra(EXTRA_ACTION_REL, rel)
        )
        finish()
    }

    private fun copyAll() {
        if (content.isBlank()) {
            toast("内容还没读出来")
            return
        }
        try {
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText(fileName, content))
            toast("已复制全部内容（${content.length} 字）")
        } catch (e: Exception) {
            toast("复制失败：${e.message}")
        }
    }

    /** 下载到 文件管理 › 下载 › 文件互通文件，和列表里下载的落点一致 */
    private fun saveToPhone() {
        try {
            val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            val req = DownloadManager.Request(Uri.parse(Api.fileUrl(share, rel, true)))
            req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "文件互通文件/" + fileName)
            req.setTitle(fileName)
            dm.enqueue(req)
            AlertDialog.Builder(this)
                .setTitle("已开始保存")
                .setMessage("$fileName\n\n存到：文件管理 › 下载 › 文件互通文件")
                .setPositiveButton("知道了", null)
                .show()
        } catch (e: Exception) {
            toast("保存失败：${e.message}")
        }
    }

    private fun fmtSize(n: Long): String = when {
        n < 1024 -> "$n B"
        n < 1024 * 1024 -> "${n / 1024} KB"
        else -> String.format(java.util.Locale.US, "%.1f MB", n / 1024.0 / 1024.0)
    }

    private fun toast(msg: String) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
    }

    companion object {
        const val EXTRA_ACTION_REL = "action_rel"
    }
}

