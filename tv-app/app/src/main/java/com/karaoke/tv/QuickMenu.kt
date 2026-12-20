package com.karaoke.tv

import android.app.Activity
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.text.TextUtils
import android.util.TypedValue
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast

/**
 * The TV home screen's quick menu (TvHome), for the song OK is held on: Play, Add to playlist
 * (each playlist ticked or not, or a new one), Delete from the library (asked again first).
 * ▲ ▼ move, OK chooses, Back goes back a step, then closes.
 */
class QuickMenu(private val activity: Activity, private val rem: Float, private val actions: TvHome.Actions) {
    var canShare = false
    private enum class Page { MAIN, PLAYLISTS, DELETE }

    private class Item(val icon: Int?, val label: String, val note: String = "", val danger: Boolean = false, val run: () -> Unit)

    private val ink = activity.getColor(R.color.text)
    private val bg = activity.getColor(R.color.bg)
    private val muted = activity.getColor(R.color.muted)
    private val gold = activity.getColor(R.color.gold)
    private val red = Color.rgb(248, 113, 113)

    val view = FrameLayout(activity)
    private val title = TextView(activity)
    private val sub = TextView(activity)
    private val list = LinearLayout(activity)
    private var page = Page.MAIN
    private var song: TvHome.Song? = null
    private var playlists: List<TvHome.Playlist> = emptyList()
    private val mine = HashSet<String>() // the playlists the song is in, as ticked here
    private var items: List<Item> = emptyList()
    private var at = 0
    private var armed = false // OK counts once pressed again after the menu opened (not the hold's)

    val isOpen get() = view.visibility == View.VISIBLE

    private fun px(r: Float) = (r * rem).toInt()

    init {
        view.setBackgroundColor(Color.argb(200, 0, 0, 0))
        view.visibility = View.GONE
        view.isClickable = true
        title.apply {
            setTextSize(TypedValue.COMPLEX_UNIT_PX, 2.4f * rem)
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
            setTextColor(ink)
            oneLine()
        }
        sub.apply { setTextSize(TypedValue.COMPLEX_UNIT_PX, 1.3f * rem); setTextColor(muted); oneLine(); maxLines = 2 }
        list.orientation = LinearLayout.VERTICAL
        val box = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            background = GradientDrawable().apply {
                cornerRadius = 1.6f * rem
                setColor(activity.getColor(R.color.bg_mid))
                setStroke(px(.1f).coerceAtLeast(1), activity.getColor(R.color.glass_line))
            }
            setPadding(px(2.4f), px(2.4f), px(2.4f), px(2.4f))
            elevation = 2f * rem
            addView(title, LinearLayout.LayoutParams(-1, -2))
            addView(sub, LinearLayout.LayoutParams(-1, -2).apply { topMargin = px(.4f) })
            addView(list, LinearLayout.LayoutParams(-1, -2).apply { topMargin = px(1.6f) })
        }
        view.addView(box, FrameLayout.LayoutParams(px(50f), -2, Gravity.CENTER))
    }

    private fun TextView.oneLine() {
        maxLines = 1
        ellipsize = TextUtils.TruncateAt.END
        textDirection = View.TEXT_DIRECTION_FIRST_STRONG
        textAlignment = View.TEXT_ALIGNMENT_TEXT_START
    }

    fun open(s: TvHome.Song, lists: List<TvHome.Playlist>) {
        song = s
        armed = false
        update(lists, fresh = true)
        show(Page.MAIN)
        view.visibility = View.VISIBLE
    }

    fun close() {
        view.visibility = View.GONE
        song = null
    }

    /** The playlists as the page has them now (after a change here, or on another device). */
    fun update(lists: List<TvHome.Playlist>, fresh: Boolean = false) {
        playlists = lists
        val s = song ?: return
        mine.clear()
        lists.filter { s.id in it.songs }.forEach { mine += it.id }
        if (!fresh && isOpen && page == Page.PLAYLISTS) show(Page.PLAYLISTS, at)
    }

    private fun show(p: Page, focus: Int = 0) {
        val s = song ?: return
        page = p
        when (p) {
            Page.MAIN -> {
                title.text = s.title
                sub.text = s.artist
                items = listOfNotNull(
                    if (s.ready) Item(R.drawable.ic_tv_play, "Play") { close(); actions.play(s) } else null,
                    Item(R.drawable.ic_tv_playlist, "Add to playlist",
                        if (mine.isEmpty()) "" else "In ${mine.size}") { show(Page.PLAYLISTS) },
                    Item(R.drawable.ic_tv_delete, "Delete from the library", danger = true) { show(Page.DELETE, 1) },
                    if (canShare && s.ready) Item(R.drawable.ic_tv_share, "Share") { close(); actions.share(s) } else null,
                )
            }
            Page.PLAYLISTS -> {
                title.text = "Add to playlist"
                sub.text = s.title
                items = playlists.map { pl ->
                    val inIt = pl.id in mine
                    Item(if (inIt) R.drawable.ic_tv_check else null, pl.name, "${pl.songs.size}") {
                        if (inIt) mine -= pl.id else mine += pl.id
                        actions.playlist(s, pl.id, !inIt)
                        tell(if (inIt) "Taken out of “${pl.name}”." else "Added to “${pl.name}”.")
                        show(Page.PLAYLISTS, at)
                    }
                } + Item(R.drawable.ic_tv_plus, "New playlist with this song") {
                    actions.newPlaylist(s)
                    show(Page.MAIN, 1)
                } + Item(null, "Done") { show(Page.MAIN, 1) }
            }
            Page.DELETE -> {
                title.text = "Delete from the library?"
                sub.text = "“${s.title}” is deleted from Karaoke on every device and from every playlist."
                items = listOf(
                    Item(R.drawable.ic_tv_delete, "Delete", danger = true) { close(); actions.remove(s) },
                    Item(null, "Cancel") { show(Page.MAIN, 2.coerceAtMost(if (s.ready) 2 else 1)) },
                )
            }
        }
        at = focus.coerceIn(0, items.size - 1)
        draw()
    }

    private fun tell(text: String) = Toast.makeText(activity, text, Toast.LENGTH_SHORT).show()

    private fun draw() {
        list.removeAllViews()
        items.forEachIndexed { i, item ->
            val on = i == at
            val fg = when {
                on -> bg
                item.danger -> red
                else -> ink
            }
            val row = LinearLayout(activity).apply {
                gravity = Gravity.CENTER_VERTICAL
                setPadding(px(1.2f), 0, px(1.2f), 0)
                background = GradientDrawable().apply {
                    cornerRadius = rem
                    setColor(if (on) ink else Color.argb(15, 255, 255, 255))
                }
                addView(ImageView(activity).apply {
                    if (item.icon != null) setImageResource(item.icon)
                    imageTintList = ColorStateList.valueOf(if (on) bg else if (item.danger) red else gold)
                }, LinearLayout.LayoutParams(px(1.8f), px(1.8f)))
                addView(TextView(activity).apply {
                    text = item.label
                    setTextSize(TypedValue.COMPLEX_UNIT_PX, 1.5f * rem)
                    typeface = Typeface.create("sans-serif", Typeface.BOLD)
                    setTextColor(fg)
                    oneLine()
                }, LinearLayout.LayoutParams(0, -2, 1f).apply { marginStart = px(1f) })
                if (item.note.isNotEmpty()) addView(TextView(activity).apply {
                    text = item.note
                    setTextSize(TypedValue.COMPLEX_UNIT_PX, 1.2f * rem)
                    setTextColor(if (on) bg else muted)
                }, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(1f) })
            }
            list.addView(row, LinearLayout.LayoutParams(-1, px(4f)).apply { if (i > 0) topMargin = px(.6f) })
        }
    }

    /** A key while the menu is open: all of the remote's are for it. */
    fun onKey(event: KeyEvent): Boolean {
        when (event.keyCode) {
            KeyEvent.KEYCODE_DPAD_UP, KeyEvent.KEYCODE_DPAD_DOWN -> if (event.action == KeyEvent.ACTION_DOWN) {
                at = (at + if (event.keyCode == KeyEvent.KEYCODE_DPAD_UP) -1 else 1).coerceIn(0, items.size - 1)
                draw()
            }
            KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_NUMPAD_ENTER -> {
                if (event.action == KeyEvent.ACTION_DOWN && event.repeatCount == 0) armed = true
                else if (event.action == KeyEvent.ACTION_UP && armed) items.getOrNull(at)?.run?.invoke()
            }
            KeyEvent.KEYCODE_DPAD_LEFT, KeyEvent.KEYCODE_DPAD_RIGHT, KeyEvent.KEYCODE_MENU, KeyEvent.KEYCODE_SEARCH -> {}
            else -> return false
        }
        return true
    }

    /** Back: a step back, then closed. */
    fun back() {
        if (page == Page.MAIN) close() else show(Page.MAIN, if (page == Page.PLAYLISTS) 1 else 2)
    }
}
