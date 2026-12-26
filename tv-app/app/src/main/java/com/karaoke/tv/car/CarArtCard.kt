package com.karaoke.tv.car

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RadialGradient
import android.graphics.Rect
import android.graphics.Shader
import android.graphics.Typeface
import java.io.ByteArrayOutputStream
import java.io.File

/** Square car artwork from photos, or monograms in the same colours as the other players. */
object CarArtCard {
    /** The host can stretch a non-square bitmap. Keep the top of portraits (faces)
     * and the middle of wide covers, scaling both axes by exactly the same amount. */
    fun square(source: File, side: Int, pixels: Int, quality: Int): ByteArray {
        val options = BitmapFactory.Options().apply {
            inSampleSize = Integer.highestOneBit((side / pixels).coerceAtLeast(1))
        }
        val photo = BitmapFactory.decodeFile(source.path, options) ?: throw CarError("Unreadable cover photo.")
        try {
            val crop = minOf(photo.width, photo.height)
            val left = (photo.width - crop) / 2
            val size = minOf(crop, pixels)
            val tile = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
            try {
                Canvas(tile).drawBitmap(photo, Rect(left, 0, left + crop, crop),
                    Rect(0, 0, size, size), Paint(Paint.FILTER_BITMAP_FLAG))
                return jpeg(tile, quality)
            } finally {
                tile.recycle()
            }
        } finally {
            photo.recycle()
        }
    }

    private fun jpeg(bitmap: Bitmap, quality: Int): ByteArray = ByteArrayOutputStream().use {
        if (!bitmap.compress(Bitmap.CompressFormat.JPEG, quality, it)) throw CarError("Can't save the car artwork.")
        it.toByteArray()
    }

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

    fun draw(
        px: Int,
        quality: Int,
        seed: String,
        primaryLabel: String,
        secondaryLabel: String = "",
        preferNote: Boolean = false,
        glyph: String = "",
    ): ByteArray {
        val size = px.coerceIn(128, 1024)
        val f = size.toFloat()
        val (h1, h2) = when (glyph) {
            "radio" -> 356 to 18     // crimson → coral, as Home's radio tile
            "dj" -> 278 to 326       // electric violet → magenta
            "surprise" -> 24 to 352  // warm amber → coral
            "shuffle" -> 196 to 238  // bright cyan → indigo
            "singer" -> 334 to 282   // rose → royal purple
            else -> CarBrowse.artHue(seed).let { it to (it + 50) % 360 }
        }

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

            val mode = glyph.ifEmpty { if (preferNote) "note" else "" }
            when (mode) {
                "radio" -> drawRadioEmblem(c, cx, cy, f * 0.14f)
                "dj" -> drawDjEmblem(c, cx, cy, f * 0.14f)
                "surprise" -> drawSurpriseEmblem(c, cx, cy, f * 0.14f)
                "shuffle" -> drawShuffleEmblem(c, cx, cy, f * 0.14f)
                "singer" -> drawSingerEmblem(c, cx, cy, f * 0.14f)
                "note" -> drawNoteEmblem(c, cx, cy, f * 0.13f)
                else -> {
                    val letter = CarBrowse.monogram(primaryLabel, secondaryLabel)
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
                }
            }

            return jpeg(bmp, quality)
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

    /** A radio set: its body, the speaker and the dial (the same icon as on the other screens). */
    private fun drawRadioEmblem(c: Canvas, cx: Float, cy: Float, r: Float) {
        val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.argb(242, 255, 255, 255)
            style = Paint.Style.FILL
        }
        val body = Path().apply {
            addRoundRect(cx - r, cy - r * 0.5f, cx + r, cy + r, r * 0.16f, r * 0.16f, Path.Direction.CW)
        }
        c.drawPath(body, fill)
        val cut = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.argb(255, 120, 24, 40)
            style = Paint.Style.FILL
        }
        c.drawCircle(cx - r * 0.42f, cy + r * 0.3f, r * 0.34f, cut) // the speaker
        c.drawRoundRect(cx + r * 0.12f, cy - r * 0.22f, cx + r * 0.8f, cy - r * 0.08f, r * 0.05f, r * 0.05f, cut) // the dial
        c.drawRoundRect(cx + r * 0.38f, cy - r * 0.22f, cx + r * 0.5f, cy + r * 0.3f, r * 0.05f, r * 0.05f, cut)
        val strap = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = fill.color
            style = Paint.Style.STROKE
            strokeWidth = r * 0.12f
            strokeCap = Paint.Cap.ROUND
        }
        c.drawLine(cx - r * 0.7f, cy - r * 0.5f, cx + r * 0.6f, cy - r * 1.02f, strap) // the aerial
    }

    /** Equalizer bars + sparkle star for DJ Mix cards. */
    private fun drawDjEmblem(c: Canvas, cx: Float, cy: Float, r: Float) {
        val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.argb(242, 255, 255, 255)
            style = Paint.Style.FILL
        }
        val barW = r * 0.28f
        val gap = r * 0.44f
        val heights = floatArrayOf(0.55f, 1.05f, 0.72f)
        for (i in -1..1) {
            val bx = cx + i * gap
            val h = r * heights[i + 1]
            val bottom = cy + r * 0.62f
            c.drawRoundRect(bx - barW / 2f, bottom - h, bx + barW / 2f, bottom, barW / 2f, barW / 2f, fill)
        }
        drawStar(c, cx + r * 0.62f, cy - r * 0.62f, r * 0.32f, fill)
    }

    /** Four-point sparkle cluster for Surprise me cards. */
    private fun drawSurpriseEmblem(c: Canvas, cx: Float, cy: Float, r: Float) {
        val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.argb(242, 255, 255, 255)
            style = Paint.Style.FILL
        }
        drawStar(c, cx - r * 0.08f, cy + r * 0.05f, r * 0.78f, fill)
        drawStar(c, cx + r * 0.62f, cy - r * 0.58f, r * 0.34f, fill)
    }

    private fun drawStar(c: Canvas, x: Float, y: Float, size: Float, paint: Paint) {
        val inner = size * 0.28f
        val p = Path().apply {
            moveTo(x, y - size)
            lineTo(x + inner, y - inner)
            lineTo(x + size, y)
            lineTo(x + inner, y + inner)
            lineTo(x, y + size)
            lineTo(x - inner, y + inner)
            lineTo(x - size, y)
            lineTo(x - inner, y - inner)
            close()
        }
        c.drawPath(p, paint)
    }

    /** Crossing shuffle arrows for Shuffle cards. */
    private fun drawShuffleEmblem(c: Canvas, cx: Float, cy: Float, r: Float) {
        val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.argb(242, 255, 255, 255)
            style = Paint.Style.STROKE
            strokeWidth = r * 0.22f
            strokeCap = Paint.Cap.ROUND
            strokeJoin = Paint.Join.ROUND
        }
        val left = cx - r * 0.72f
        val right = cx + r * 0.56f
        val top = cy - r * 0.45f
        val bottom = cy + r * 0.45f
        c.drawPath(Path().apply {
            moveTo(left, bottom); lineTo(cx - r * 0.18f, bottom); lineTo(cx + r * 0.18f, top); lineTo(right, top)
        }, stroke)
        c.drawPath(Path().apply {
            moveTo(left, top); lineTo(cx - r * 0.18f, top); lineTo(cx + r * 0.18f, bottom); lineTo(right, bottom)
        }, stroke)
        // Arrowheads
        val ah = r * 0.26f
        c.drawPath(Path().apply {
            moveTo(right - ah, top - ah * 0.85f); lineTo(right + ah * 0.45f, top); lineTo(right - ah, top + ah * 0.85f)
        }, stroke)
        c.drawPath(Path().apply {
            moveTo(right - ah, bottom - ah * 0.85f); lineTo(right + ah * 0.45f, bottom); lineTo(right - ah, bottom + ah * 0.85f)
        }, stroke)
    }

    /** Clean microphone emblem for Pick a singer cards. */
    private fun drawSingerEmblem(c: Canvas, cx: Float, cy: Float, r: Float) {
        val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.argb(242, 255, 255, 255)
            style = Paint.Style.FILL
        }
        val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.argb(242, 255, 255, 255)
            style = Paint.Style.STROKE
            strokeWidth = r * 0.18f
            strokeCap = Paint.Cap.ROUND
        }
        // Mic capsule
        c.drawRoundRect(cx - r * 0.30f, cy - r * 0.80f, cx + r * 0.30f, cy + r * 0.10f, r * 0.30f, r * 0.30f, fill)
        // U-cradle
        c.drawArc(cx - r * 0.56f, cy - r * 0.46f, cx + r * 0.56f, cy + r * 0.38f, 0f, 180f, false, stroke)
        // Stand + base
        c.drawLine(cx, cy + r * 0.38f, cx, cy + r * 0.78f, stroke)
        c.drawLine(cx - r * 0.36f, cy + r * 0.78f, cx + r * 0.36f, cy + r * 0.78f, stroke)
    }
}
