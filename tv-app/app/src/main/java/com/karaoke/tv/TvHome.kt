package com.karaoke.tv

import android.animation.ValueAnimator
import android.annotation.SuppressLint
import android.app.Activity
import android.content.res.ColorStateList
import android.graphics.Bitmap
import android.graphics.BitmapShader
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.LinearGradient
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.RadialGradient
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.LayerDrawable
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.TextUtils
import android.text.format.DateFormat
import android.util.TypedValue
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.animation.PathInterpolator
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import java.util.Date
import kotlin.math.roundToInt
import org.json.JSONObject

/**
 * The TV's home screen, drawn by Android itself, as smoothly as the TV's own home screen: the
 * web page (karaoke/static/app.js, viewTvLibrary) works out what is on it and sends it here
 * (KaraokeHome.home), and does the rest: Search, Filter, Add a new song, and the songs.
 *
 * As on Netflix: the selected song's name stays at the top, over its picture; under it the lists
 * of songs (the playlists, the songs ready to sing, those being prepared) slide up and down one
 * line at a time, and a frame glides to the selected song. Only the lines near the selected one
 * exist (WINDOW); their views are used again for the next lines.
 */
class TvHome(private val activity: Activity, private val actions: Actions) {
    interface Actions {
        fun play(song: Song)
        fun find()
        fun filter()
        fun add()
        // The quick menu's (OK held on a song):
        fun playlist(song: Song, playlist: String, add: Boolean)
        fun newPlaylist(song: Song)
        fun remove(song: Song)
    }

    class Song(
        val id: String, val title: String, val artist: String, val duration: String,
        val ready: Boolean, val video: Boolean, val prepPct: Int, val prepText: String,
        val hue: Int, val thumb: String, val alt: String, val playlist: String,
    ) {
        val isAdd get() = id == ADD
    }

    class Group(val title: String, val count: String, val playlist: Boolean, val songs: List<Song>)

    /** A playlist, for the quick menu: its songs' ids. */
    class Playlist(val id: String, val name: String, val songs: Set<String>)

    private companion object {
        const val ADD = "add" // "Add a new song" (song ids are longer)
        const val BEFORE = 2 // lines kept above the selected one, and below:
        const val AFTER = 3
        const val SLIDE_MS = 300L
        const val BACKDROP_WAIT_MS = 260L // the backdrop changes once the selection rests
        const val BACKDROP_FADE_MS = 600L
        const val REPEAT_MS = 90L // a held key moves at most this often
        val HOLD_MS = ViewConfiguration.getLongPressTimeout().toLong() // OK held this long: the quick menu
    }

    private enum class Zone { CARDS, FILTER, SEARCH }

    private val main = Handler(Looper.getMainLooper())
    private val ease = PathInterpolator(.2f, .8f, .2f, 1f)
    // The web page's sizes: 1 rem is 1/96 of the screen's width (style.css, html.tv).
    private val width = activity.resources.displayMetrics.widthPixels.toFloat()
    private val rem = width / 96f
    private fun px(r: Float) = (r * rem).roundToInt()

    private val bg = activity.getColor(R.color.bg)
    private val ink = activity.getColor(R.color.text)
    private val muted = activity.getColor(R.color.muted)
    private val faint = activity.getColor(R.color.faint)
    private val gold = activity.getColor(R.color.gold)
    private val glass = activity.getColor(R.color.glass)

    /** The server's address (it ends with /), for the pictures. */
    var server = ""

    val view = FrameLayout(activity)
    // Faded without drawing them apart first (a picture is one paint): on a TV's graphics chip
    // that costs as much as everything else on the screen.
    private val backViews = Array(2) { object : View(activity) { override fun hasOverlappingRendering() = false } }
    private val backArts = Array(2) { ArtDrawable(0f, 0.22f) }
    private var backLayer = 0
    private val filterBtn: LinearLayout
    private val filterText: TextView
    private val searchBtn: LinearLayout
    private val clock: TextView
    private val eyebrowIcon = ImageView(activity)
    private val eyebrow = TextView(activity)
    private val heroTitle = TextView(activity)
    private val meta = TextView(activity)
    private val hint = LinearLayout(activity)
    private val prep = LinearLayout(activity)
    private val prepBar = View(activity)
    private val prepText = TextView(activity)
    private val strip = FrameLayout(activity) // the lines, slid up and down as a whole
    private val ring = View(activity)

    private var groups: List<Group> = emptyList()
    private var playlists: List<Playlist> = emptyList()
    private val menu = QuickMenu(activity, rem, actions)
    private var held: Song? = null // OK is down on it: a press plays it, a hold opens the quick menu
    private val holdTimer = Runnable { held?.let { held = null; openMenu(it) } }
    private var anyReady = false
    private var perRow = 4
    private var grid: HomeGrid? = null
    private var cardW = 0
    private var artH = 0
    private var lineH = 0f
    private val shownLines = HashMap<Int, LineView>()
    private val shownHeads = HashMap<Int, View>()
    private val spareLines = ArrayList<LineView>()
    private var zone = Zone.CARDS
    private var at = 0
    private var col = 0
    private var pendingFocus: String? = null
    private var backId: String? = null
    private var lastMove = 0L
    private val backTimer = Runnable { showBackdrop() }
    private val clockTimer = object : Runnable {
        override fun run() {
            clock.text = DateFormat.getTimeFormat(activity).format(Date())
            main.postDelayed(this, 15_000)
        }
    }

    init {
        view.clipChildren = true
        // The selected song's picture, top right, fading into the page on its left and bottom.
        val back = FrameLayout(activity)
        backViews.forEachIndexed { i, v ->
            v.background = backArts[i]
            v.alpha = 0f
            back.addView(v, FrameLayout.LayoutParams(-1, -1))
        }
        back.addView(View(activity).apply { background = veil() }, FrameLayout.LayoutParams(-1, -1))
        view.addView(back, FrameLayout.LayoutParams(px(56f), px(31.5f), Gravity.END or Gravity.TOP))

        // Top: the name, Filter, Search and the time.
        val brand = LinearLayout(activity).apply {
            gravity = Gravity.CENTER_VERTICAL
            addView(ImageView(activity).apply { setImageResource(R.drawable.logo) }, LinearLayout.LayoutParams(px(3.2f), px(3.2f)))
            addView(label("Karaoke", 1.8f, ink, bold = true), LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(.9f) })
        }
        filterText = label("All songs", 1.3f, ink, bold = true)
        filterBtn = pill(R.drawable.ic_tv_filter, filterText)
        searchBtn = pill(R.drawable.ic_tv_search, label("Search", 1.3f, ink, bold = true))
        clock = label("", 1.6f, muted, bold = true)
        val right = LinearLayout(activity).apply {
            gravity = Gravity.CENTER_VERTICAL
            addView(filterBtn, LinearLayout.LayoutParams(-2, px(3.2f)))
            addView(searchBtn, LinearLayout.LayoutParams(-2, px(3.2f)).apply { marginStart = px(2.4f) })
            addView(clock, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(2.4f) })
        }
        view.addView(brand, FrameLayout.LayoutParams(-2, px(3.2f)).apply { leftMargin = px(4f); topMargin = px(2.4f) })
        view.addView(right, FrameLayout.LayoutParams(-2, px(3.2f), Gravity.END).apply { rightMargin = px(4f); topMargin = px(2.4f) })

        // The selected song: what it is, its name, its singer and length, what OK does.
        val hero = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            val top = LinearLayout(activity).apply {
                gravity = Gravity.CENTER_VERTICAL
                eyebrowIcon.imageTintList = ColorStateList.valueOf(gold)
                addView(eyebrowIcon, LinearLayout.LayoutParams(px(1.3f), px(1.3f)))
                eyebrow.apply {
                    setTextSize(TypedValue.COMPLEX_UNIT_PX, 1.05f * rem)
                    typeface = Typeface.create("sans-serif", Typeface.BOLD)
                    letterSpacing = .14f
                    isAllCaps = true
                    setTextColor(gold)
                }
                addView(eyebrow, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(.6f) })
            }
            addView(top)
            heroTitle.apply {
                setTextSize(TypedValue.COMPLEX_UNIT_PX, 3f * rem)
                typeface = Typeface.create("sans-serif", Typeface.BOLD)
                setTextColor(ink)
                oneLine()
            }
            addView(heroTitle, LinearLayout.LayoutParams(-1, -2).apply { topMargin = px(.1f) })
            val line = LinearLayout(activity).apply {
                gravity = Gravity.CENTER_VERTICAL
                meta.apply { setTextSize(TypedValue.COMPLEX_UNIT_PX, 1.35f * rem); setTextColor(muted); oneLine() }
                addView(meta, LinearLayout.LayoutParams(-2, -2))
                hint.apply {
                    gravity = Gravity.CENTER_VERTICAL
                    addView(label("OK", .95f, Color.BLACK, bold = true).apply {
                        gravity = Gravity.CENTER
                        background = rounded(ink, .5f)
                        setPadding(px(.6f), 0, px(.6f), 0)
                        minWidth = px(2.6f)
                    }, LinearLayout.LayoutParams(-2, px(1.9f)))
                    addView(label("", 1.2f, muted), LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(.8f) })
                }
                addView(hint, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(2.4f) })
                prep.apply {
                    gravity = Gravity.CENTER_VERTICAL
                    val bar = FrameLayout(activity).apply {
                        background = rounded(glass, 1f)
                        prepBar.background = rounded(gold, 1f)
                        addView(prepBar, FrameLayout.LayoutParams(0, -1))
                    }
                    addView(bar, LinearLayout.LayoutParams(px(12f), px(.35f)))
                    prepText.apply { setTextSize(TypedValue.COMPLEX_UNIT_PX, 1.2f * rem); setTextColor(muted) }
                    addView(prepText, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(1f) })
                }
                addView(prep, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(2.4f) })
            }
            addView(line, LinearLayout.LayoutParams(-2, -2).apply { topMargin = px(.4f) })
        }
        view.addView(hero, FrameLayout.LayoutParams(px(62f), -2).apply { leftMargin = px(4f); topMargin = px(6.8f) })

        // The lists of songs, under the title area, which stays.
        val lists = FrameLayout(activity).apply { clipChildren = true }
        strip.clipChildren = false
        ring.background = GradientDrawable().apply {
            cornerRadius = rem
            setStroke(px(.28f), ink)
        }
        ring.outlineProvider = null // no shadow
        ring.translationZ = 1f // over the cards
        ring.visibility = View.INVISIBLE
        strip.addView(ring, FrameLayout.LayoutParams(0, 0))
        lists.addView(strip, FrameLayout.LayoutParams(-1, -1))
        view.addView(lists, FrameLayout.LayoutParams(-1, -1).apply { topMargin = px(15.6f) })
        view.addView(menu.view, FrameLayout.LayoutParams(-1, -1))
    }

    private fun TextView.oneLine() {
        maxLines = 1
        ellipsize = TextUtils.TruncateAt.END
        // Persian names from the right, as the page does (dir="auto").
        textDirection = View.TEXT_DIRECTION_FIRST_STRONG
        textAlignment = View.TEXT_ALIGNMENT_TEXT_START
    }

    private fun label(s: String, size: Float, color: Int, bold: Boolean = false) = TextView(activity).apply {
        text = s
        setTextSize(TypedValue.COMPLEX_UNIT_PX, size * rem)
        setTextColor(color)
        if (bold) typeface = Typeface.create("sans-serif", Typeface.BOLD)
        includeFontPadding = false
        oneLine()
    }

    private fun rounded(color: Int, radius: Float) = GradientDrawable().apply {
        setColor(color)
        cornerRadius = radius * rem
    }

    private fun pill(icon: Int, name: TextView) = LinearLayout(activity).apply {
        gravity = Gravity.CENTER_VERTICAL
        setPadding(px(1.6f), 0, px(1.6f), 0)
        background = rounded(glass, 2f)
        addView(ImageView(activity).apply {
            setImageResource(icon)
            imageTintList = ColorStateList.valueOf(ink)
        }, LinearLayout.LayoutParams(px(1.4f), px(1.4f)))
        addView(name, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(.7f) })
    }

    private fun lit(btn: LinearLayout, on: Boolean) {
        (btn.background as GradientDrawable).setColor(if (on) ink else glass)
        val fg = if (on) bg else ink
        (btn.getChildAt(0) as ImageView).imageTintList = ColorStateList.valueOf(fg)
        (btn.getChildAt(1) as TextView).setTextColor(fg)
        val s = if (on) 1.06f else 1f
        btn.animate().scaleX(s).scaleY(s).setDuration(150).setInterpolator(ease).start()
    }

    /** The page's dark veil over the picture (style.css, .tvl-back::after). */
    private fun veil(): Drawable {
        fun a(alpha: Float) = Color.argb((alpha * 255).roundToInt(), Color.red(bg), Color.green(bg), Color.blue(bg))
        val across = GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, intArrayOf(a(1f), a(.8f), a(.36f), a(.25f), a(.35f)))
        val up = GradientDrawable(GradientDrawable.Orientation.BOTTOM_TOP, intArrayOf(a(1f), a(.62f), a(.18f), a(0f), a(0f)))
        return LayerDrawable(arrayOf(across, up))
    }

    // ---------- what the page sends ----------

    /** The lists, from the page (KaraokeHome.home): kept on the same song. */
    fun setData(json: String) {
        val was = songAt(at, col)?.id // in the lists as they were
        val o = JSONObject(json)
        val list = o.getJSONArray("groups")
        val pls = o.optJSONArray("playlists")
        playlists = (0 until (pls?.length() ?: 0)).map { i ->
            val p = pls!!.getJSONObject(i)
            val ids = p.optJSONArray("songs")
            Playlist(p.getString("id"), p.optString("name"), (0 until (ids?.length() ?: 0)).map { ids!!.getString(it) }.toSet())
        }
        menu.update(playlists)
        groups = (0 until list.length()).map { g ->
            val group = list.getJSONObject(g)
            val songs = group.getJSONArray("songs")
            Group(group.optString("title"), group.optString("count"), group.optBoolean("playlist"),
                (0 until songs.length()).map { i ->
                    val s = songs.getJSONObject(i)
                    val p = s.optJSONObject("prep")
                    Song(s.getString("id"), s.optString("title"), s.optString("artist"), s.optString("duration"),
                        s.optBoolean("ready"), s.optBoolean("video"), p?.optInt("pct") ?: 0, p?.optString("text").orEmpty(),
                        s.optInt("hue"), s.optString("thumb"), s.optString("alt"), s.optString("playlist"))
                })
        }
        anyReady = o.optBoolean("anyReady")
        filterText.text = o.optString("filter", "All songs")
        val newPerRow = o.optInt("perRow", 4).coerceIn(1, 8)
        if (newPerRow != perRow || grid == null) {
            perRow = newPerRow
            spareLines.clear()
            shownLines.values.forEach { strip.removeView(it) }
            shownLines.clear()
        }
        layOut()
        val focus = pendingFocus
        pendingFocus = null
        when {
            focus != null -> focus(focus)
            // Gone (deleted): the song now in its place.
            was != null -> moveTo(find(was) ?: (at.coerceAtMost(grid!!.lines.size - 1) to col), false)
            else -> moveTo(firstSong(), false)
        }
    }

    private fun layOut() {
        val gap = 1.8f * rem
        cardW = ((width - 8f * rem - (perRow - 1) * gap) / perRow).toInt()
        artH = cardW * 9 / 16
        lineH = artH + 5.8f * rem // the cards' names under them, and room between the lines
        grid = HomeGrid(groups.map { it.songs.size }, perRow, 3f * rem, lineH, 1.6f * rem, 1.4f * rem)
        // Every line and list name again: the songs in them may have changed.
        shownLines.values.forEach { recycle(it) }
        shownLines.clear()
        shownHeads.values.forEach { strip.removeView(it) }
        shownHeads.clear()
        ring.layoutParams = FrameLayout.LayoutParams(cardW, artH)
        // As high as all the lines: a view is drawn only within its own bounds, wherever it slid.
        val g = grid!!
        strip.layoutParams = strip.layoutParams.apply { height = ((g.lines.lastOrNull()?.top ?: 0f) + lineH + 4f * rem).toInt() }
    }

    private fun find(id: String): Pair<Int, Int>? {
        val g = grid ?: return null
        g.lines.forEachIndexed { i, l ->
            val songs = groups[l.group].songs
            for (c in 0 until l.count) if (songs[l.from + c].id == id) return i to c
        }
        return null
    }

    /** The first song, not "Add a new song" in front of it. */
    private fun firstSong(): Pair<Int, Int> {
        val g = grid ?: return 0 to 0
        g.lines.forEachIndexed { i, l ->
            val songs = groups[l.group].songs
            for (c in 0 until l.count) if (!songs[l.from + c].isAdd) return i to c
        }
        return 0 to 0
    }

    private fun songAt(line: Int, c: Int): Song? {
        val l = grid?.lines?.getOrNull(line) ?: return null
        return if (c < l.count) groups[l.group].songs[l.from + c] else null
    }

    private fun selected() = if (zone == Zone.CARDS) songAt(at, col) else null

    /** Shown again (KaraokeHome.showHome): on the song [what] (an id), on ":first", ":add",
     *  ":find" (Search) or ":filter"; "" stays where it was. */
    fun focus(what: String) {
        if (grid == null) { pendingFocus = what; return }
        when (what) {
            ":find" -> toButton(Zone.SEARCH)
            ":filter" -> toButton(Zone.FILTER)
            ":first" -> select(firstSong(), false)
            ":add" -> select(find(ADD) ?: firstSong(), false)
            "" -> if (zone == Zone.CARDS) select(at to col, false)
            else -> select(find(what) ?: firstSong(), false)
        }
    }

    fun start() {
        main.removeCallbacks(clockTimer)
        clockTimer.run()
    }

    fun stop() {
        main.removeCallbacks(clockTimer)
        main.removeCallbacks(backTimer)
        main.removeCallbacks(holdTimer)
        held = null
        menu.close()
    }

    // ---------- the lines ----------

    @SuppressLint("ViewConstructor")
    private inner class CardView : LinearLayout(activity) {
        val art = ArtDrawable(rem, 0.5f)
        val artBox = FrameLayout(activity)
        val gen = ImageView(activity)
        val dur = label("", .95f, ink, bold = true)
        val busy = LinearLayout(activity)
        val busyText = label("", 1f, ink)
        val busyBar = View(activity)
        val name = label("", 1.25f, muted, bold = true)
        val sub = label("", 1.05f, faint)
        var song: Song? = null

        init {
            orientation = VERTICAL
            artBox.background = art
            gen.alpha = .35f
            gen.imageTintList = ColorStateList.valueOf(Color.WHITE)
            artBox.addView(gen, FrameLayout.LayoutParams(px(3.4f), px(3.4f), Gravity.CENTER))
            dur.background = rounded(Color.argb(166, 0, 0, 0), .4f)
            dur.setPadding(px(.6f), px(.1f), px(.6f), px(.1f))
            artBox.addView(dur, FrameLayout.LayoutParams(-2, -2, Gravity.END or Gravity.BOTTOM).apply { setMargins(0, 0, px(.7f), px(.7f)) })
            busy.orientation = VERTICAL
            busy.gravity = Gravity.BOTTOM
            busy.setPadding(px(1f), px(1f), px(1f), px(1f))
            busy.background = rounded(Color.argb(158, 7, 6, 12), 1f)
            busy.addView(busyText, LinearLayout.LayoutParams(-1, -2))
            val bar = FrameLayout(activity).apply {
                background = rounded(glass, 1f)
                busyBar.background = rounded(gold, 1f)
                addView(busyBar, FrameLayout.LayoutParams(0, -1))
            }
            busy.addView(bar, LinearLayout.LayoutParams(-1, px(.35f)).apply { topMargin = px(.6f) })
            artBox.addView(busy, FrameLayout.LayoutParams(-1, -1))
            addView(artBox, LayoutParams(cardW, artH))
            addView(name, LayoutParams(-1, -2).apply { topMargin = px(1.1f) })
            addView(sub, LayoutParams(-1, -2).apply { topMargin = px(.25f) })
        }

        fun bind(s: Song?) {
            song = s
            visibility = if (s == null) View.INVISIBLE else View.VISIBLE
            if (s == null) return
            name.text = if (s.isAdd) "Add a new song" else s.title
            sub.text = if (s.isAdd) "With your phone" else s.artist
            name.setTextColor(muted)
            if (s.isAdd) {
                art.plain(Color.argb(56, 167, 139, 250), Color.argb(26, 167, 139, 250))
                gen.setImageResource(R.drawable.ic_tv_plus)
                gen.visibility = View.VISIBLE
                gen.alpha = 1f
                gen.layoutParams = (gen.layoutParams as FrameLayout.LayoutParams).apply { width = px(4.4f); height = px(4.4f) }
                dur.visibility = View.GONE
                busy.visibility = View.GONE
                return
            }
            art.hue(s.hue)
            gen.setImageResource(if (s.video) R.drawable.ic_tv_video else R.drawable.ic_music_note)
            gen.alpha = .35f
            gen.layoutParams = (gen.layoutParams as FrameLayout.LayoutParams).apply { width = px(3.4f); height = px(3.4f) }
            dur.text = s.duration
            dur.visibility = if (s.ready && s.duration.isNotEmpty()) View.VISIBLE else View.GONE
            busy.visibility = if (s.ready) View.GONE else View.VISIBLE
            if (!s.ready) {
                busyText.text = s.prepText
                busyBar.layoutParams = (busyBar.layoutParams as FrameLayout.LayoutParams).apply {
                    width = (cardW - px(2f)) * s.prepPct / 100
                }
            }
            picture(s, cardW, art, gen) { song === s }
        }
    }

    /** The song's picture, else its singer's, else its colours (and its icon) stay. */
    private fun picture(s: Song, w: Int, art: ArtDrawable, icon: View?, still: () -> Boolean) {
        val thumb = server.trimEnd('/') + s.thumb
        val alt = if (s.alt.isEmpty()) "" else server.trimEnd('/') + s.alt
        fun show(b: Bitmap?, singer: Boolean, fade: Boolean) {
            art.picture(b, if (singer) .22f else .5f, fade)
            icon?.visibility = if (b == null) View.VISIBLE else View.INVISIBLE
        }
        val now = Pictures.get(thumb, w)
        val nowAlt = if (alt.isEmpty() || !Pictures.isMissing(thumb)) null else Pictures.get(alt, w)
        if (now != null || nowAlt != null) { show(now ?: nowAlt, now == null, false); return }
        show(null, false, false)
        Pictures.load(thumb, w) { b ->
            if (!still()) return@load
            if (b != null) show(b, false, true)
            else if (alt.isNotEmpty()) Pictures.load(alt, w) { a -> if (still() && a != null) show(a, true, true) }
        }
    }

    @SuppressLint("ViewConstructor")
    private inner class LineView : LinearLayout(activity) {
        val cards = Array(perRow) { CardView() }
        var index = -1

        init {
            orientation = HORIZONTAL
            setPadding(px(4f), 0, px(4f), 0)
            cards.forEachIndexed { i, c ->
                addView(c, LayoutParams(cardW, -2).apply { if (i > 0) marginStart = px(1.8f) })
            }
        }
    }

    private fun recycle(line: LineView) {
        strip.removeView(line)
        line.cards.forEach { it.song = null }
        spareLines += line
    }

    /** Only the lines near line [center] are in the page, each where it belongs. */
    private fun render(center: Int) {
        val g = grid ?: return
        val keep = g.window(center, BEFORE, AFTER)
        shownLines.keys.filter { it !in keep }.forEach { recycle(shownLines.remove(it)!!) }
        val heads = HashSet<Int>()
        for (i in keep) {
            val l = g.lines[i]
            if (l.first) heads += l.group
            if (i in shownLines) continue
            val line = spareLines.removeLastOrNull() ?: LineView()
            line.index = i
            val songs = groups[l.group].songs
            line.cards.forEachIndexed { c, card -> card.bind(if (c < l.count) songs[l.from + c] else null) }
            line.translationY = l.top
            strip.addView(line, FrameLayout.LayoutParams(-1, -2))
            shownLines[i] = line
        }
        shownHeads.keys.filter { it !in heads }.forEach { strip.removeView(shownHeads.remove(it)) }
        for (h in heads) if (h !in shownHeads) {
            val head = header(groups[h])
            head.translationY = g.groupTops[h]
            strip.addView(head, FrameLayout.LayoutParams(-1, -2))
            shownHeads[h] = head
        }
    }

    private fun header(group: Group) = LinearLayout(activity).apply {
        gravity = Gravity.CENTER_VERTICAL
        setPadding(px(4f), 0, px(4f), 0)
        if (group.playlist) addView(ImageView(activity).apply {
            setImageResource(R.drawable.ic_tv_playlist)
            imageTintList = ColorStateList.valueOf(gold)
        }, LinearLayout.LayoutParams(px(1.5f), px(1.5f)).apply { marginEnd = px(.6f) })
        addView(label(group.title, 1.35f, if (group.playlist) ink else muted, bold = true), LinearLayout.LayoutParams(0, -2, 1f))
        addView(label(group.count, 1.15f, muted, bold = true), LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(2f) })
    }

    private fun cardAt(line: Int, c: Int) = shownLines[line]?.cards?.getOrNull(c)

    private fun button(z: Zone) = if (z == Zone.FILTER) filterBtn else searchBtn

    /** Select the card at [to] (line, column). */
    private fun select(to: Pair<Int, Int>, animate: Boolean) {
        if (zone != Zone.CARDS) { lit(button(zone), false); zone = Zone.CARDS }
        moveTo(to, animate)
    }

    /** The card at [to] (line, column) is the one: the lines slide, the frame glides to it
     *  (shown while the cards, not Filter or Search, are selected). */
    private fun moveTo(to: Pair<Int, Int>, animate: Boolean) {
        val g = grid ?: return
        if (g.lines.isEmpty()) return
        cardAt(at, col)?.name?.setTextColor(muted)
        at = to.first.coerceIn(0, g.lines.size - 1)
        col = to.second.coerceIn(0, maxOf(0, g.lines[at].count - 1))
        render(at)
        val y = -g.scrollFor(at, 1.4f * rem, 1.5f * rem)
        val x = 4f * rem + col * (cardW + 1.8f * rem)
        val top = g.lines[at].top
        strip.animate().cancel()
        ring.animate().cancel()
        if (animate && ring.visibility == View.VISIBLE) {
            strip.animate().translationY(y).setDuration(SLIDE_MS).setInterpolator(ease).start()
            ring.animate().translationX(x).translationY(top).setDuration(SLIDE_MS).setInterpolator(ease).start()
        } else {
            strip.translationY = y
            ring.translationX = x
            ring.translationY = top
        }
        val song = songAt(at, col)
        val on = song != null && zone == Zone.CARDS
        ring.visibility = if (on) View.VISIBLE else View.INVISIBLE
        if (on) cardAt(at, col)?.name?.setTextColor(ink)
        showHero(song)
    }

    private fun toButton(z: Zone) {
        if (zone == z) return
        if (zone == Zone.CARDS) {
            cardAt(at, col)?.name?.setTextColor(muted)
            ring.visibility = View.INVISIBLE
        } else lit(button(zone), false)
        zone = z
        lit(button(z), true)
    }

    // ---------- the selected song ----------

    private fun showHero(song: Song?) {
        if (song == null) return
        val okText = hint.getChildAt(1) as TextView
        if (song.isAdd) {
            eyebrowIcon.setImageResource(R.drawable.ic_tv_plus)
            eyebrow.text = "From your phone"
            heroTitle.text = if (anyReady) "Add a new song" else "Add your first song"
            meta.text = "Scan a code with your phone and paste a YouTube link"
            okText.text = "Show the code"
            hint.visibility = View.VISIBLE
            prep.visibility = View.GONE
        } else {
            eyebrowIcon.setImageResource(if (song.video) R.drawable.ic_tv_video else R.drawable.ic_music_note)
            eyebrow.text = when {
                !song.ready -> "Being prepared on the server"
                song.video -> "Music video karaoke"
                else -> "Audio karaoke"
            }
            heroTitle.text = song.title
            meta.text = listOf(song.artist, song.duration).filter { it.isNotEmpty() }.joinToString("   •   ")
            okText.text = "Sing this song   ·   hold OK for more"
            hint.visibility = if (song.ready) View.VISIBLE else View.GONE
            prep.visibility = if (song.ready) View.GONE else View.VISIBLE
            prepText.text = song.prepText
            prepBar.layoutParams = (prepBar.layoutParams as FrameLayout.LayoutParams).apply { width = px(12f) * song.prepPct / 100 }
        }
        // The backdrop changes once the selection rests: a big picture for every song passed on
        // the way would make moving slow.
        main.removeCallbacks(backTimer)
        main.postDelayed(backTimer, BACKDROP_WAIT_MS)
    }

    private fun showBackdrop() {
        val song = songAt(at, col) ?: return
        if (song.id == backId) return
        backId = song.id
        val prev = backViews[backLayer]
        prev.animate().alpha(0f).setDuration(BACKDROP_FADE_MS).setInterpolator(ease).start()
        if (song.isAdd) return
        backLayer = backLayer xor 1
        val next = backViews[backLayer]
        val art = backArts[backLayer]
        art.hue(song.hue)
        picture(song, px(56f), art, null) { backId == song.id }
        next.animate().cancel()
        next.alpha = 0f
        next.animate().alpha(1f).setDuration(BACKDROP_FADE_MS).setInterpolator(ease).start()
    }

    // ---------- the remote ----------

    /** A key pressed on the remote while this screen shows; false if it is not for it. */
    fun onKey(event: KeyEvent): Boolean {
        if (menu.isOpen) return menu.onKey(event)
        val g = grid ?: return false
        if (event.keyCode == KeyEvent.KEYCODE_MENU) {
            if (event.action == KeyEvent.ACTION_DOWN && event.repeatCount == 0 && zone == Zone.CARDS)
                selected()?.let { if (!it.isAdd) openMenu(it) }
            return true
        }
        val dir = when (event.keyCode) {
            KeyEvent.KEYCODE_DPAD_UP -> 0
            KeyEvent.KEYCODE_DPAD_DOWN -> 1
            KeyEvent.KEYCODE_DPAD_LEFT -> 2
            KeyEvent.KEYCODE_DPAD_RIGHT -> 3
            KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_NUMPAD_ENTER -> 4
            KeyEvent.KEYCODE_SEARCH -> 5
            else -> return false
        }
        if (dir == 4 && event.action == KeyEvent.ACTION_UP) {
            // Let go before the hold: a press.
            val s = held ?: return true
            held = null
            main.removeCallbacks(holdTimer)
            when {
                !s.ready -> Toast.makeText(activity, "Still being prepared: ${s.prepText}. Hold OK for more", Toast.LENGTH_SHORT).show()
                else -> actions.play(s)
            }
            return true
        }
        if (event.action != KeyEvent.ACTION_DOWN) return true
        if (dir == 5) { actions.find(); return true }
        if (dir == 4) {
            if (event.repeatCount > 0) {
                // The remote repeats a held key: held, whichever comes first.
                held?.let { main.removeCallbacks(holdTimer); held = null; openMenu(it) }
                return true
            }
            when (zone) {
                Zone.FILTER -> actions.filter()
                Zone.SEARCH -> actions.find()
                Zone.CARDS -> {
                    val s = selected() ?: return true
                    if (s.isAdd) actions.add()
                    else {
                        // A song: played when OK is let go, its quick menu if OK is held.
                        held = s
                        main.removeCallbacks(holdTimer)
                        main.postDelayed(holdTimer, HOLD_MS)
                    }
                }
            }
            return true
        }
        if (held != null) return true // another key while OK is down
        // Held down, a key repeats faster than the lines can slide: one line at a time.
        val now = SystemClock.uptimeMillis()
        if (event.repeatCount > 0 && now - lastMove < REPEAT_MS) return true
        when (zone) {
            Zone.FILTER, Zone.SEARCH -> when (dir) {
                1 -> select(at to col, false)
                2 -> if (zone == Zone.SEARCH) toButton(Zone.FILTER)
                3 -> if (zone == Zone.FILTER) toButton(Zone.SEARCH)
            }
            Zone.CARDS -> when (dir) {
                0, 1 -> {
                    val to = g.vertical(at, col, down = dir == 1)
                    when {
                        to == null -> return true
                        to.first < 0 -> toButton(Zone.SEARCH)
                        else -> { select(to, true); lastMove = now }
                    }
                }
                2 -> if (col > 0) { select(at to col - 1, true); lastMove = now }
                3 -> if (col < g.lines[at].count - 1) { select(at to col + 1, true); lastMove = now }
            }
        }
        return true
    }

    private fun openMenu(s: Song) = menu.open(s, playlists)

    /** Back: far down in the lists, up to the first song; else false (the app closes). */
    fun back(): Boolean {
        if (menu.isOpen) { menu.back(); return true }
        if (zone != Zone.CARDS) { select(at to col, true); return true }
        if (at == 0) return false
        select(firstSong(), true)
        return true
    }

    /**
     * A song's picture, or its colours (style.css, .tvc-art: a soft light top right over a
     * diagonal of two hues), with round corners, drawn in one go: no extra views or clipping.
     */
    private class ArtDrawable(private val radius: Float, private var focusY: Float) : Drawable() {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG)
        private val rect = RectF()
        private var hue = -1
        private var plainColors: IntArray? = null
        private var base: Shader? = null
        private var light: Shader? = null
        private var bitmap: Bitmap? = null
        private var picture: Shader? = null
        private var pictureAlpha = 255
        private var fade: ValueAnimator? = null

        fun hue(h: Int) {
            if (h == hue && plainColors == null) return
            hue = h
            plainColors = null
            shade()
        }

        fun plain(from: Int, to: Int) {
            plainColors = intArrayOf(from, to)
            picture(null, .5f, false)
            shade()
        }

        fun picture(b: Bitmap?, y: Float, fadeIn: Boolean) {
            fade?.cancel()
            if (b === bitmap && y == focusY) return
            bitmap = b
            focusY = y
            picture = b?.let { BitmapShader(it, Shader.TileMode.CLAMP, Shader.TileMode.CLAMP) }
            place()
            pictureAlpha = 255
            if (b != null && fadeIn) {
                fade = ValueAnimator.ofInt(0, 255).apply {
                    duration = 200
                    addUpdateListener { pictureAlpha = it.animatedValue as Int; invalidateSelf() }
                    start()
                }
            }
            invalidateSelf()
        }

        override fun onBoundsChange(bounds: Rect) {
            rect.set(bounds)
            shade()
            place()
        }

        private fun shade() {
            val b = bounds
            if (b.isEmpty) return
            val w = b.width().toFloat()
            val h = b.height().toFloat()
            val plain = plainColors
            if (plain != null) {
                base = LinearGradient(0f, 0f, w, h, plain[0], plain[1], Shader.TileMode.CLAMP)
                light = null
            } else {
                val h2 = (hue + 50) % 360
                base = LinearGradient(0f, 0f, w, h, hsl(hue, .6f, .32f, 1f), hsl(h2, .65f, .14f, 1f), Shader.TileMode.CLAMP)
                light = RadialGradient(w * .8f, h * .1f, w * .72f, hsl(h2, .7f, .45f, .9f), Color.TRANSPARENT, Shader.TileMode.CLAMP)
            }
            invalidateSelf()
        }

        /** The picture covers the box (centre-crop), a portrait shows its upper part. */
        private fun place() {
            val b = bitmap ?: return
            val s = picture ?: return
            if (bounds.isEmpty) return
            val scale = maxOf(bounds.width() / b.width.toFloat(), bounds.height() / b.height.toFloat())
            val dx = (bounds.width() - b.width * scale) / 2f
            val dy = (bounds.height() - b.height * scale) * focusY
            s.setLocalMatrix(Matrix().apply { setScale(scale, scale); postTranslate(dx, dy) })
        }

        override fun draw(canvas: Canvas) {
            paint.alpha = 255
            val pic = picture
            if (pic == null || pictureAlpha < 255) {
                paint.shader = base
                canvas.drawRoundRect(rect, radius, radius, paint)
                light?.let { paint.shader = it; canvas.drawRoundRect(rect, radius, radius, paint) }
            }
            if (pic != null) {
                paint.shader = pic
                paint.alpha = pictureAlpha
                canvas.drawRoundRect(rect, radius, radius, paint)
            }
            paint.shader = null
        }

        override fun setAlpha(alpha: Int) {}
        override fun setColorFilter(colorFilter: ColorFilter?) {}
        @Deprecated("Deprecated in Java")
        override fun getOpacity() = PixelFormat.TRANSLUCENT

        companion object {
            fun hsl(h: Int, s: Float, l: Float, a: Float): Int {
                val c = (1 - kotlin.math.abs(2 * l - 1)) * s
                val x = c * (1 - kotlin.math.abs((h / 60f) % 2 - 1))
                val m = l - c / 2
                val (r, g, b) = when (h / 60) {
                    0 -> Triple(c, x, 0f)
                    1 -> Triple(x, c, 0f)
                    2 -> Triple(0f, c, x)
                    3 -> Triple(0f, x, c)
                    4 -> Triple(x, 0f, c)
                    else -> Triple(c, 0f, x)
                }
                return Color.argb((a * 255).roundToInt(), ((r + m) * 255).roundToInt(),
                    ((g + m) * 255).roundToInt(), ((b + m) * 255).roundToInt())
            }
        }
    }
}
