package com.karaoke.tv.car

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RadialGradient
import android.graphics.Shader
import android.graphics.Typeface
import java.io.ByteArrayOutputStream

/**
 * Generates sleek square fallback cover artwork for Android Auto songs, artists, and categories
 * that have neither an embedded thumbnail nor a singer portrait (or while offline). Uses the
 * same deterministic hue seed as the web/phone/TV player so cards stay colorful and distinct
 * instead of Android Auto's missing-image warning triangle or a raw blown-up white vector icon.
 */
object CarArtCard {
    private fun hsl(hue: Int, saturation: Float, lightness: Float): Int {
        val h = ((hue % 360) + 360) % 360
        val c = (1f - kotlin.math.abs(2f * lightness - 1f)) * saturation
        val x = c * (1f - kotlin.math.abs((h / 60f) % 2f - 1f))
        val m = lightness - c / 2f
        val (r, g, b) = when {
            h < 60 -> Triple(c, x, 0f)
            h < 120 -> Triple(x, c, 0f)
            h < 180 -> Triple(0f, c, x)
            h < 240 -> Triple(0f, x, c)
            h < 300 -> Triple(x, 0f, c)
            else -> Triple(c, 0f, x)
        }
        return Color.rgb(((r + m) * 255).toInt().coerceIn(0, 255),
            ((g + m) * 255).toInt().coerceIn(0, 255),
            ((b + m) * 255).toInt().coerceIn(0, 255))
    }

    fun draw(px: Int, seed: String, primaryLabel: String, secondaryLabel: String = "", preferNote: Boolean = false): ByteArray {
        val size = px.coerceIn(128, 1024)
        val f = size.toFloat()
        val h1 = CarBrowse.artHue(seed)
        val h2 = (h1 + 50) % 360

        val bmp = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
        try {
            val c = Canvas(bmp)

            // Rich diagonal gradient matching Karaoke's dark jewel-tone palette.
            c.drawRect(0f, 0f, f, f, Paint(Paint.ANTI_ALIAS_FLAG).apply {
                shader = LinearGradient(0f, 0f, f, f,
                    hsl(h1, 0.58f, 0.36f), hsl(h2, 0.64f, 0.14f), Shader.TileMode.CLAMP)
            })

            // Soft upper-left glow for depth.
            c.drawRect(0f, 0f, f, f, Paint(Paint.ANTI_ALIAS_FLAG).apply {
                shader = RadialGradient(f * 0.24f, f * 0.20f, f * 0.72f,
                    Color.argb(64, Color.red(hsl(h1, 0.70f, 0.72f)),
                        Color.green(hsl(h1, 0.70f, 0.72f)),
                        Color.blue(hsl(h1, 0.70f, 0.72f))),
                    Color.TRANSPARENT, Shader.TileMode.CLAMP)
            })

            // Subtle dark bottom vignette so bright colors stay legible on car displays.
            c.drawRect(0f, 0f, f, f, Paint(Paint.ANTI_ALIAS_FLAG).apply {
                shader = LinearGradient(0f, f * 0.55f, 0f, f,
                    Color.TRANSPARENT, Color.argb(95, 6, 6, 12), Shader.TileMode.CLAMP)
            })

            // Subtle outer decorative ring + frosted center medallion.
            val cx = f / 2f
            val cy = f / 2f
            c.drawCircle(cx, cy, f * 0.36f, Paint(Paint.ANTI_ALIAS_FLAG).apply {
                style = Paint.Style.STROKE
                strokeWidth = f * 0.006f
                color = Color.argb(28, 255, 255, 255)
            })
            c.drawCircle(cx, cy, f * 0.25f, Paint(Paint.ANTI_ALIAS_FLAG).apply {
                style = Paint.Style.FILL
                color = Color.argb(36, 255, 255, 255)
            })
            c.drawCircle(cx, cy, f * 0.25f, Paint(Paint.ANTI_ALIAS_FLAG).apply {
                style = Paint.Style.STROKE
                strokeWidth = f * 0.008f
                color = Color.argb(72, 255, 255, 255)
            })

            val letter = if (preferNote) "" else CarBrowse.monogram(primaryLabel, secondaryLabel)
            if (letter.isNotEmpty()) {
                val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                    color = Color.rgb(0xf6, 0xf4, 0xfb)
                    textSize = f * 0.23f
                    textAlign = Paint.Align.CENTER
                    typeface = Typeface.create("sans-serif-medium", Typeface.BOLD)
                    setShadowLayer(f * 0.02f, 0f, f * 0.008f, Color.argb(96, 0, 0, 0))
                }
                val fm = textPaint.fontMetrics
                val baseline = cy - (fm.ascent + fm.descent) / 2f
                c.drawText(letter, cx, baseline, textPaint)
            } else {
                drawNoteEmblem(c, cx, cy, f * 0.13f)
            }

            return ByteArrayOutputStream().also { bmp.compress(Bitmap.CompressFormat.JPEG, 88, it) }.toByteArray()
        } finally {
            bmp.recycle()
        }
    }

    /** Clean, balanced eighth-note glyph centered inside the medallion. */
    private fun drawNoteEmblem(c: Canvas, cx: Float, cy: Float, r: Float) {
        val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.argb(235, 246, 244, 251)
            style = Paint.Style.FILL
        }
        val headX = cx - r * 0.22f
        val headY = cy + r * 0.52f
        c.drawCircle(headX, headY, r * 0.42f, paint)
        val stemLeft = headX + r * 0.20f
        val stemRight = stemLeft + r * 0.22f
        val stemTop = cy - r * 0.92f
        c.drawRect(stemLeft, stemTop, stemRight, headY, paint)
        val flag = Path().apply {
            moveTo(stemLeft, stemTop)
            lineTo(cx + r * 0.92f, stemTop - r * 0.16f)
            lineTo(cx + r * 0.92f, stemTop + r * 0.28f)
            lineTo(stemLeft, stemTop + r * 0.44f)
            close()
        }
        c.drawPath(flag, paint)
    }
}
