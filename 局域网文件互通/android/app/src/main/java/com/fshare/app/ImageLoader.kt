package com.fshare.app

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Handler
import android.os.Looper
import android.util.LruCache
import android.widget.ImageView
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/**
 * 极简图片加载器：内存 LruCache + 4 线程下载 + 按目标尺寸降采样。
 * 只依赖系统 API，不引第三方图片库。
 */
object ImageLoader {

    private val cache: LruCache<String, Bitmap> =
        object : LruCache<String, Bitmap>((Runtime.getRuntime().maxMemory() / 8).toInt()) {
            override fun sizeOf(key: String, value: Bitmap): Int = value.byteCount
        }

    private val pool = Executors.newFixedThreadPool(4)
    private val main = Handler(Looper.getMainLooper())

    fun load(url: String, target: ImageView, maxPx: Int, onError: (() -> Unit)? = null) {
        target.tag = url
        val hit = cache.get(url)
        if (hit != null) {
            target.setImageBitmap(hit)
            return
        }
        target.setImageResource(R.drawable.ph)
        pool.execute {
            val bm = fetch(url, maxPx)
            main.post {
                if (target.tag != url) return@post
                if (bm != null) {
                    cache.put(url, bm)
                    target.setImageBitmap(bm)
                } else {
                    target.setImageDrawable(null)
                    onError?.invoke()
                }
            }
        }
    }

    fun cancel(target: ImageView) {
        target.tag = null
    }

    private fun fetch(url: String, maxPx: Int): Bitmap? {
        var conn: HttpURLConnection? = null
        return try {
            conn = URL(url).openConnection() as HttpURLConnection
            conn.connectTimeout = 6000
            conn.readTimeout = 25000
            if (Api.token.isNotEmpty()) conn.setRequestProperty("X-Fshare-Token", Api.token)
            val bytes = conn.inputStream.use { it.readBytes() }
            if (bytes.isEmpty()) return null

            val bounds = BitmapFactory.Options()
            bounds.inJustDecodeBounds = true
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
            val opts = BitmapFactory.Options()
            opts.inSampleSize = sampleSize(bounds.outWidth, bounds.outHeight, maxPx)
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)
        } catch (e: Throwable) {
            null
        } finally {
            conn?.disconnect()
        }
    }

    private fun sampleSize(w: Int, h: Int, maxPx: Int): Int {
        if (w <= 0 || h <= 0 || maxPx <= 0) return 1
        var s = 1
        while (w / (s * 2) >= maxPx && h / (s * 2) >= maxPx) s *= 2
        return s
    }
}
