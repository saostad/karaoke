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
import android.graphics.SweepGradient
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

// Older pages provide only the formatted m:ss time.
private fun parseDuration(duration: String) = (duration.substringBefore(':').toIntOrNull() ?: 0) * 60.0 +
    (duration.substringAfter(':').toIntOrNull() ?: 0)

/** Native TV discovery screen. The page supplies the catalogue and handles playback and dialogs.
 * Only the shelves near focus and the visible cards on each shelf have Android views. */
class TvHome(private val activity: Activity, private val actions: Actions) {
    interface Actions {
        fun play(song: Song)
        fun radio()
        fun mix(kind: String)
        fun resumePlayer()
        fun share(song: Song)
        fun find()
        fun filter()
        fun add()
        // The quick menu's (OK held on a song):
        fun playlist(song: Song, playlist: String, add: Boolean)
        fun newPlaylist(song: Song)
        fun remove(song: Song)
    }

    class Song(
        override val id: String, val title: String, override val artist: String, val duration: String,
        val ready: Boolean, override val video: Boolean, val prepPct: Int, val prepText: String,
        val hue: Int, val thumb: String, val alt: String, val playlist: String,
        override val language: String = "",
        override val seconds: Double = parseDuration(duration),
    ) : Discovery.Track {
        override val cover get() = alt.isNotBlank()
        val isAdd get() = id == ADD
    }

    class Group(val key: String, val title: String, val count: String, val playlist: Boolean, val songs: List<Song>)

    /** A playlist, for the quick menu: its songs' ids. */
    class Playlist(val id: String, val name: String, val songs: Set<String>)

    private companion object {
        const val ADD = "add" // "Add a new song" (song ids are longer)
        const val BEFORE = 2 // lines kept above the selected one, and below:
        const val AFTER = 3
        const val SLIDE_MS = 300L
        const val BACKDROP_WAIT_MS = 260L // the backdrop changes once the selection rests
        const val BACKDROP_FADE_MS = 500L
        const val REPEAT_MS = 90L // a held key moves at most this often
        val HOLD_MS = ViewConfiguration.getLongPressTimeout().toLong() // OK held this long: the quick menu
    }

    private enum class Zone { CARDS, MINI, RADIO, DJ, SURPRISE, SHUFFLE, SINGERS, ARTISTS, LIBRARY, ADD_SONG, FILTER, SEARCH }

    private val main = Handler(Looper.getMainLooper())
    private val ease = PathInterpolator(.2f, .8f, .2f, 1f)
    // The web page's sizes: 1 rem is 1/96 of the screen's width (style.css, html.tv).
    private val width = activity.resources.displayMetrics.widthPixels.toFloat()
    private val rem = width / 96f
    private fun px(r: Float) = (r * rem).roundToInt()

    private val bg = activity.getColor(R.color.bg)
    private val ink = activity.getColor(R.color.text)
    private val muted = activity.getColor(R.color.muted)
    private val secondary = Color.rgb(222, 220, 230)
    private val pillColor = Color.argb(194, 20, 18, 30)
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
    // Songs without end, with a presenter between them (static/app.js playMix "radio").
    private val quick = listOf(Zone.MINI, Zone.RADIO, Zone.DJ, Zone.SURPRISE, Zone.SHUFFLE, Zone.SINGERS)
    private val quickRow = LinearLayout(activity)
    private val lists = FrameLayout(activity)
    private val miniText = label("", 1.13f, ink, true)
    private val miniBtn = pill(R.drawable.ic_tv_play, miniText).apply { visibility = View.GONE }
    private val djBtn = pill(R.drawable.ic_tv_dj, label("DJ Mix", 1.18f, ink, true))
    private val surpriseBtn = pill(R.drawable.ic_tv_sparkle, label("Surprise me", 1.18f, ink, true))
    private val shuffleBtn = pill(R.drawable.ic_tv_shuffle, label("Shuffle all", 1.18f, ink, true))
    private val singersBtn = pill(R.drawable.ic_tv_mic, label("Pick a singer", 1.18f, ink, true))
    private val radioText = label("", 1.18f, ink, true)
    private val radioBtn = pill(R.drawable.ic_tv_radio, radioText).apply { visibility = View.GONE }
    private val artistsBtn = pill(R.drawable.ic_car_artists, label("Artists", 1.25f, ink, true))
    private val libraryBtn = pill(R.drawable.ic_car_library, label("All songs", 1.25f, ink, true))
    private val dots = LinearLayout(activity)
    private val addBtn: LinearLayout
    private val filterBtn: LinearLayout
    private val filterText: TextView
    private val searchBtn: LinearLayout
    private val clock: TextView
    private val eyebrowIcon = ImageView(activity)
    private val eyebrow = TextView(activity)
    private val heroTitle = TextView(activity)
    private val meta = label("", 1.65f, secondary)
    private val duration = label("", 1.65f, secondary)
    private val cue = label("", 1.4f, bg, bold = true)
    private val more = label("Hold OK for options", 1.25f, secondary)
    private val hint = LinearLayout(activity)
    private val prep = LinearLayout(activity)
    private val prepBar = View(activity)
    private val prepText = TextView(activity)
    private val strip = FrameLayout(activity) // the lines, slid up and down as a whole
    private val ring = View(activity)

    private var source: List<Group> = emptyList()
    private var recent = emptyList<String>()
    var needsRecent = false
        private set
    private var day = -1
    private var filtered = false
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
    private val shownHeads = HashMap<Int, LinearLayout>()
    private val spareLines = ArrayList<LineView>()
    private var zone = Zone.CARDS
    private var lastQuick: Zone? = null
    private var at = 0
    private var col = 0
    private var pendingFocus: String? = null
    private var backId: String? = null
    private var lastMove = 0L
    private val backTimer = Runnable { showBackdrop() }
    private val clockTimer = object : Runnable {
        override fun run() {
            clock.text = DateFormat.getTimeFormat(activity).format(Date())
            if (source.isNotEmpty() && Discovery.today() != day) rebuild()
            main.postDelayed(this, 15_000)
        }
    }

    init {
        view.setBackgroundColor(bg)
        view.clipChildren = true
        // The selected song's picture, top right, fading into the page on its left and bottom.
        val back = FrameLayout(activity)
        backViews.forEachIndexed { i, v ->
            v.background = backArts[i]
            v.alpha = 0f
            back.addView(v, FrameLayout.LayoutParams(-1, -1))
        }
        back.addView(View(activity).apply { background = veil() }, FrameLayout.LayoutParams(-1, -1))
        view.addView(back, FrameLayout.LayoutParams(px(64f), px(36f), Gravity.END or Gravity.TOP))

        // Top: the name, Add song, Filter, Search and the time.
        val brand = LinearLayout(activity).apply {
            gravity = Gravity.CENTER_VERTICAL
            addView(ImageView(activity).apply { setImageResource(R.drawable.logo) }, LinearLayout.LayoutParams(px(3.2f), px(3.2f)))
            addView(label("Karaoke", 2f, ink, bold = true), LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(.9f) })
        }
        addBtn = pill(R.drawable.ic_tv_plus, label("Add song", 1.3f, ink, bold = true))
        filterText = label("Filter", 1.3f, ink, bold = true).apply { maxWidth = px(18f) }
        filterBtn = pill(R.drawable.ic_tv_filter, filterText)
        searchBtn = pill(R.drawable.ic_tv_search, label("Search", 1.3f, ink, bold = true))
        clock = label("", 1.5f, ink, bold = true).apply { setShadowLayer(.3f * rem, 0f, 1f, Color.BLACK) }
        val right = LinearLayout(activity).apply {
            gravity = Gravity.CENTER_VERTICAL
            clipChildren = false
            addView(artistsBtn, LinearLayout.LayoutParams(-2, px(3.2f)).apply { marginEnd = px(1f) })
            addView(libraryBtn, LinearLayout.LayoutParams(-2, px(3.2f)).apply { marginEnd = px(1f) })
            addView(addBtn, LinearLayout.LayoutParams(-2, px(3.2f)).apply { marginEnd = px(1f) })
            addView(filterBtn, LinearLayout.LayoutParams(-2, px(3.2f)))
            addView(searchBtn, LinearLayout.LayoutParams(-2, px(3.2f)).apply { marginStart = px(1f) })
            addView(clock, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(2f) })
        }
        view.addView(brand, FrameLayout.LayoutParams(-2, px(3.2f)).apply { leftMargin = px(4f); topMargin = px(1.75f) })
        view.addView(right, FrameLayout.LayoutParams(-2, px(3.2f), Gravity.END).apply { rightMargin = px(4f); topMargin = px(1.75f) })

        // The selected song: what it is, its name, its singer and length, what OK does.
        val hero = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            val top = LinearLayout(activity).apply {
                gravity = Gravity.CENTER_VERTICAL
                eyebrowIcon.imageTintList = ColorStateList.valueOf(gold)
                addView(eyebrowIcon, LinearLayout.LayoutParams(px(1.55f), px(1.55f)))
                eyebrow.apply {
                    setTextSize(TypedValue.COMPLEX_UNIT_PX, 1.1f * rem)
                    typeface = Typeface.create("sans-serif", Typeface.BOLD)
                    letterSpacing = .14f
                    isAllCaps = true
                    setTextColor(gold)
                }
                addView(eyebrow, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(.6f) })
            }
            addView(top, LinearLayout.LayoutParams(-1, px(1.6f)))
            heroTitle.apply {
                setTextSize(TypedValue.COMPLEX_UNIT_PX, 4f * rem)
                typeface = Typeface.create("sans-serif-black", Typeface.NORMAL)
                setTextColor(ink)
                includeFontPadding = false
                gravity = Gravity.CENTER_VERTICAL
                oneLine()
            }
            // Wrap the text so even a short RTL title sits with the artist and the OK cue.
            addView(heroTitle, LinearLayout.LayoutParams(-2, px(5.05f)).apply { topMargin = px(.1f) })
            val details = LinearLayout(activity).apply {
                gravity = Gravity.CENTER_VERTICAL
                addView(meta, LinearLayout.LayoutParams(-2, -2, 1f))
                addView(duration)
            }
            addView(details, LinearLayout.LayoutParams(-2, px(2.4f)))
            val line = LinearLayout(activity).apply {
                gravity = Gravity.CENTER_VERTICAL
                hint.apply {
                    gravity = Gravity.CENTER_VERTICAL
                    background = rounded(gold, 2f)
                    setPadding(px(1.1f), 0, px(1.6f), 0)
                    addView(label("OK", .95f, gold, bold = true).apply {
                        gravity = Gravity.CENTER
                        textAlignment = View.TEXT_ALIGNMENT_CENTER
                        background = rounded(bg, .5f)
                    }, LinearLayout.LayoutParams(px(2.6f), px(1.9f)))
                    addView(cue, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(.9f) })
                }
                addView(hint, LinearLayout.LayoutParams(-2, -1))
                addView(more, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(1.6f) })
                dots.gravity = Gravity.CENTER_VERTICAL
                addView(dots, LinearLayout.LayoutParams(-2, -1).apply { marginStart = px(2f) })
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
                addView(prep)
            }
            addView(line, LinearLayout.LayoutParams(-2, px(3.35f)).apply { topMargin = px(.75f) })
        }
        view.addView(hero, FrameLayout.LayoutParams(px(51f), -2).apply { leftMargin = px(4f); topMargin = px(6.55f) })

        // The lists of songs, under the title area, which stays.
        quickRow.clipChildren = false
        quickRow.visibility = View.GONE
        val height = activity.resources.getFraction(R.fraction.tv_quick_height, width.toInt(), 1).roundToInt()
        val iconSize = activity.resources.getFraction(R.fraction.tv_quick_icon, width.toInt(), 1).roundToInt()
        for (z in quick) {
            val item = button(z)
            item.getChildAt(0).layoutParams.apply { this.width = iconSize; this.height = iconSize }
            item.gravity = Gravity.CENTER
            quickRow.addView(item, LinearLayout.LayoutParams(0, -1, when (z) {
                Zone.MINI -> 1.35f
                Zone.RADIO, Zone.SINGERS -> 1.1f
                Zone.DJ -> .83f
                else -> 1f
            }).apply { marginStart = px(.45f); marginEnd = px(.45f) })
        }
        view.addView(quickRow, FrameLayout.LayoutParams(px(89f), height).apply {
            leftMargin = px(3.5f); topMargin = px(21f)
        })
        lists.clipChildren = true
        strip.clipChildren = false
        ring.background = GradientDrawable().apply {
            cornerRadius = 1.46f * rem
            setStroke(px(.28f), gold)
        }
        ring.outlineProvider = null // no shadow
        ring.translationZ = 1f // over the cards
        ring.visibility = View.INVISIBLE
        strip.addView(ring, FrameLayout.LayoutParams(0, 0))
        lists.addView(strip, FrameLayout.LayoutParams(-1, -1))
        view.addView(lists, FrameLayout.LayoutParams(-1, -1).apply { topMargin = px(20.35f) })
        view.addView(menu.view, FrameLayout.LayoutParams(-1, -1))
    }

    private fun visibleQuick() = quick.filter { button(it).visibility == View.VISIBLE }

    private fun layoutQuick() {
        val visible = visibleQuick().isNotEmpty()
        quickRow.visibility = if (visible) View.VISIBLE else View.GONE
        val params = lists.layoutParams as FrameLayout.LayoutParams
        val row = quickRow.layoutParams as FrameLayout.LayoutParams
        params.topMargin = if (visible) row.topMargin + row.height + px(.5f) else px(20.35f)
        lists.layoutParams = params
        if (zone in quick && zone !in visibleQuick()) toButton(visibleQuick().firstOrNull() ?: Zone.SEARCH)
    }

    val browsingPlayer get() = miniBtn.visibility == View.VISIBLE

    fun mini(title: String) {
        miniText.text = title
        miniBtn.visibility = if (title.isBlank()) View.GONE else View.VISIBLE
        layoutQuick()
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
        setPadding(px(1.15f), 0, px(1.15f), 0)
        background = rounded(pillColor, 2f).apply { setStroke(px(.08f), activity.getColor(R.color.glass_line)) }
        addView(ImageView(activity).apply {
            setImageResource(icon)
            imageTintList = ColorStateList.valueOf(ink)
        }, LinearLayout.LayoutParams(px(1.4f), px(1.4f)))
        addView(name, LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(.7f) })
    }

    private fun lit(btn: LinearLayout, on: Boolean) {
        (btn.background as GradientDrawable).setColor(if (on) ink else pillColor)
        val fg = if (on) bg else ink
        (btn.getChildAt(0) as ImageView).imageTintList = ColorStateList.valueOf(fg)
        (btn.getChildAt(1) as TextView).setTextColor(fg)
        val s = if (on) 1.06f else 1f
        btn.animate().scaleX(s).scaleY(s).setDuration(150).setInterpolator(ease).start()
    }

    /** The page's dark veil over the picture (style.css, .tvl-back::after). */
    private fun veil(): Drawable {
        fun a(alpha: Float) = Color.argb((alpha * 255).roundToInt(), Color.red(bg), Color.green(bg), Color.blue(bg))
        val across = GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, intArrayOf(a(1f), a(.86f), a(.5f), a(.16f), a(.04f), a(0f)))
        val up = GradientDrawable(GradientDrawable.Orientation.BOTTOM_TOP, intArrayOf(a(1f), a(.85f), a(.32f), a(0f), a(.15f), a(.8f)))
        return LayerDrawable(arrayOf(across, up))
    }

    // ---------- what the page sends ----------

    /** The lists, from the page (KaraokeHome.home): kept on the same song. */
    fun setData(json: String) {
        val o = JSONObject(json)
        val list = o.getJSONArray("groups")
        needsRecent = list.optJSONObject(0)?.has("key") == false
        val pls = o.optJSONArray("playlists")
        playlists = (0 until (pls?.length() ?: 0)).map { i ->
            val p = pls!!.getJSONObject(i)
            val ids = p.optJSONArray("songs")
            Playlist(p.getString("id"), p.optString("name"), (0 until (ids?.length() ?: 0)).map { ids!!.getString(it) }.toSet())
        }
        menu.update(playlists)
        anyReady = o.optBoolean("anyReady")
        // The station's name; none from a server without the radio, or with it off.
        radioText.text = o.optString("radio")
        radioBtn.visibility = if (anyReady && radioText.text.isNotEmpty()) View.VISIBLE else View.GONE
        val extended = o.optBoolean("quickPlay")
        menu.canShare = o.optBoolean("share")
        for (btn in listOf(djBtn, surpriseBtn, shuffleBtn, singersBtn)) {
            btn.visibility = if (extended && anyReady) View.VISIBLE else View.GONE
        }
        layoutQuick()
        addBtn.visibility = if (anyReady) View.VISIBLE else View.GONE
        if (!anyReady && zone == Zone.ADD_SONG) toButton(Zone.FILTER)
        source = (0 until list.length()).map { g ->
            val group = list.getJSONObject(g)
            val songs = group.getJSONArray("songs")
            val playlist = group.optBoolean("playlist")
            val key = group.optString("key").ifEmpty {
                when {
                    playlist -> "playlist-" + songs.optJSONObject(0)?.optString("playlist")
                    group.optString("title") == "Being prepared" -> "busy"
                    else -> HomeShelves.LIBRARY
                }
            }
            Group(key, group.optString("title"), group.optString("count"), playlist,
                (0 until songs.length()).mapNotNull { i ->
                    val s = songs.getJSONObject(i)
                    // The server still sends this tile for older TVs. Keep it for an empty library.
                    if (anyReady && s.getString("id") == ADD) return@mapNotNull null
                    val p = s.optJSONObject("prep")
                    Song(s.getString("id"), s.optString("title"), s.optString("artist"), s.optString("duration"),
                        s.optBoolean("ready"), s.optBoolean("video"), p?.optInt("pct") ?: 0, p?.optString("text").orEmpty(),
                        s.optInt("hue"), s.optString("thumb"), s.optString("alt"), s.optString("playlist"),
                        s.optString("language"), s.optDouble("seconds", parseDuration(s.optString("duration"))))
                })
        }
        val filter = o.optString("filter", "All songs")
        filtered = filter != "All songs"
        filterText.text = if (filtered) filter else "Filter"
        val across = o.optInt("perRow", 4).coerceIn(3, 6)
        if (across != perRow) {
            perRow = across
            spareLines.clear()
            shownLines.values.forEach { strip.removeView(it) }
            shownLines.clear()
        }
        rebuild()
    }

    fun setRecent(ids: List<String>) {
        if (!needsRecent || ids == recent) return
        recent = ids
        if (!filtered) rebuild()
    }

    fun playOrder(song: Song): List<String> = groups.getOrNull(at)?.songs.orEmpty()
        .filter { it.ready }.map { it.id }.takeIf { song.id in it }.orEmpty()

    private fun rebuild() {
        val old = groups
        val oldGrid = grid
        val was = songAt(at, col)?.id
        val shelf = currentShelf()
        day = Discovery.today()
        groups = HomeShelves.build(source, filtered, day, if (needsRecent) recent else emptyList())
        artistsBtn.visibility = if (groups.any { it.key.startsWith(HomeShelves.ARTIST) }) View.VISIBLE else View.GONE
        libraryBtn.visibility = if (groups.any { it.key == HomeShelves.LIBRARY } && !filtered && anyReady) View.VISIBLE else View.GONE
        if (zone != Zone.CARDS && button(zone).visibility != View.VISIBLE) toButton(Zone.FILTER)
        val g = HomeGrid(groups.map { it.songs.size }, perRow, groups.firstOrNull()?.key == HomeShelves.PICKS)
        grid = g
        // Remember each horizontal position by identity, even if a shelf was inserted ahead of it.
        if (oldGrid != null) {
            val ids = old.mapIndexed { i, group -> group.key to group.songs.getOrNull(oldGrid.cursor(i))?.id }.toMap()
            groups.forEachIndexed { i, group ->
                val id = ids[group.key]
                if (id != null) g.remember(i, group.songs.indexOfFirst { it.id == id })
            }
        }
        dots.removeAllViews()
        if (g.featured && g.sizes[0] > 1) repeat(g.sizes[0]) {
            dots.addView(View(activity), LinearLayout.LayoutParams(px(.6f), px(.6f)).apply { marginStart = px(.5f) })
        }
        // Leave a sliver of the next cover visible at the right edge.
        cardW = (width.toInt() - px(6f) - perRow * px(1.6f)) / perRow
        artH = minOf(cardW * 9 / 16, px(13f))
        lineH = artH + 8.25f * rem
        shownLines.values.forEach { recycle(it) }
        shownLines.clear()
        shownHeads.values.forEach { strip.removeView(it) }
        shownHeads.clear()
        ring.layoutParams = FrameLayout.LayoutParams(cardW + 2 * px(.46f), artH + 2 * px(.46f))
        strip.layoutParams = strip.layoutParams.apply { height = (groups.size * lineH + 4f * rem).toInt() }
        val focus = pendingFocus
        pendingFocus = null
        when {
            focus != null -> focus(focus)
            was == null || shelf == HomeShelves.PICKS && g.featured && col == 0 -> moveTo(firstSong(), false)
            else -> moveTo(find(was, shelf) ?: (at to col), false)
        }
    }

    private fun currentShelf() = groups.getOrNull(at)?.key

    private fun find(id: String, shelf: String? = currentShelf()): Pair<Int, Int>? {
        var first: Pair<Int, Int>? = null
        groups.forEachIndexed { i, group ->
            val c = group.songs.indexOfFirst { it.id == id }
            if (c >= 0) {
                if (group.key == shelf) return i to c
                if (first == null) first = i to c
            }
        }
        return first
    }

    private fun firstSong() = 0 to 0
    private fun songAt(line: Int, c: Int) = groups.getOrNull(line)?.songs?.getOrNull(c)
    private fun selected() = if (zone == Zone.CARDS) songAt(at, col) else null

    /** Shown again (KaraokeHome.showHome): on the song [what] (an id), on ":first", ":add",
     *  ":find" (Search) or ":filter"; "" stays where it was. */
    fun focus(what: String) {
        if (grid == null) { pendingFocus = what; return }
        when (what) {
            ":find" -> toButton(Zone.SEARCH)
            ":filter" -> toButton(Zone.FILTER)
            ":first" -> select(firstSong(), false)
            ":add" -> if (anyReady) toButton(Zone.ADD_SONG) else select(find(ADD) ?: firstSong(), false)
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
        val plus = ImageView(activity)
        val dur = label("", .95f, ink, bold = true)
        val busy = LinearLayout(activity)
        val busyText = label("", 1f, ink)
        val busyBar = View(activity)
        val name = label("", 1.35f, secondary, bold = true)
        val sub = label("", 1.15f, muted)
        var song: Song? = null

        init {
            orientation = VERTICAL
            artBox.background = art
            artBox.addView(plus, FrameLayout.LayoutParams(px(4.4f), px(4.4f), Gravity.CENTER))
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
            addView(name, LayoutParams(-1, -2).apply { topMargin = px(.9f) })
            addView(sub, LayoutParams(-1, -2).apply { topMargin = px(.25f) })
        }

        fun highlight(on: Boolean) {
            name.setTextColor(if (on) gold else secondary)
            art.dim(!on)
        }

        fun bind(s: Song?, sleeve: Boolean) {
            song = s
            visibility = if (s == null) View.INVISIBLE else View.VISIBLE
            if (s == null) return
            name.text = if (s.isAdd) "Add a new song" else s.title
            sub.text = if (s.isAdd) "With your phone" else s.artist
            highlight(false)
            plus.visibility = if (s.isAdd) View.VISIBLE else View.GONE
            if (s.isAdd) {
                art.plain(Color.argb(56, 167, 139, 250), Color.argb(26, 167, 139, 250))
                plus.setImageResource(R.drawable.ic_tv_plus)
                dur.visibility = View.GONE
                busy.visibility = View.GONE
                return
            }
            art.hue(s.hue, sleeve)
            dur.text = s.duration
            dur.visibility = if (s.ready && s.duration.isNotEmpty()) View.VISIBLE else View.GONE
            busy.visibility = if (s.ready) View.GONE else View.VISIBLE
            if (!s.ready) {
                busyText.text = s.prepText
                busyBar.layoutParams = (busyBar.layoutParams as FrameLayout.LayoutParams).apply {
                    width = (cardW - px(2f)) * s.prepPct / 100
                }
            }
            picture(s, cardW, art) { song === s }
        }
    }

    /** The song's picture, else its singer's, else a record in the song's colours. */
    private fun picture(s: Song, w: Int, art: ArtDrawable, still: () -> Boolean) {
        val thumb = server.trimEnd('/') + s.thumb
        val alt = if (s.alt.isEmpty()) "" else server.trimEnd('/') + s.alt
        fun show(b: Bitmap?, singer: Boolean, fade: Boolean) {
            art.picture(b, if (singer) .22f else .5f, fade)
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

    private val stride get() = cardW + px(1.6f)

    @SuppressLint("ViewConstructor")
    private inner class LineView : FrameLayout(activity) {
        // One spare card on either side lets the row slide while recycling just the departing card.
        val cards = Array(perRow + 2) { CardView() }
        var start = -1

        init {
            clipChildren = false
            cards.forEach { addView(it, LayoutParams(cardW, -2)) }
        }

        fun card(column: Int) = cards[column % cards.size]

        fun show(group: Group, from: Int, animate: Boolean) {
            if (start == from) return
            val slide = animate && start >= 0 && kotlin.math.abs(from - start) == 1
            for (c in from - 1..from + perRow) {
                val card = cards[(c + cards.size) % cards.size]
                val song = group.songs.getOrNull(c)
                val x = (px(4f) + (c - from) * stride).toFloat()
                card.animate().cancel()
                if (start < 0 || song !== card.song) {
                    val repeated = song != null && song.alt.isNotEmpty() &&
                        group.songs.getOrNull(c - 1)?.alt == song.alt
                    card.bind(song, !group.playlist && (group.key.startsWith(HomeShelves.ARTIST) || repeated))
                    card.translationX = if (slide) x + (from - start) * stride else x
                }
                if (slide) card.animate().translationX(x).setDuration(230).setInterpolator(ease).start()
                else card.translationX = x
            }
            start = from
        }
    }

    private fun recycle(line: LineView) {
        strip.removeView(line)
        line.start = -1
        line.cards.forEach { it.song = null }
        spareLines += line
    }

    private fun render(center: Int, animate: Boolean) {
        val g = grid ?: return
        val keep = g.window(center, BEFORE, AFTER)
        shownLines.keys.filter { it !in keep }.forEach {
            recycle(shownLines.remove(it)!!)
            strip.removeView(shownHeads.remove(it))
        }
        for (i in keep) {
            val group = groups[i]
            val top = (i - g.firstRow) * lineH
            val line = shownLines.getOrPut(i) {
                val head = header(group)
                head.translationY = top + .45f * rem
                strip.addView(head, FrameLayout.LayoutParams(-1, -2))
                shownHeads[i] = head
                val row = spareLines.removeLastOrNull() ?: LineView()
                row.translationY = top + 3.65f * rem
                strip.addView(row, FrameLayout.LayoutParams(-1, -2))
                row
            }
            line.show(group, g.start(i), animate)
            val head = shownHeads.getValue(i)
            val count = head.getChildAt(head.childCount - 1) as TextView
            val n = group.songs.size
            count.text = when {
                n > perRow -> "${g.cursor(i) + 1}  /  $n" + if (g.cursor(i) < n - 1) "    ›" else ""
                n == 1 && group.songs.first().isAdd -> group.count
                n == 1 -> "1 song"
                else -> "$n songs"
            }
        }
    }

    private fun header(group: Group) = LinearLayout(activity).apply {
        gravity = Gravity.CENTER_VERTICAL
        setPadding(px(4f), 0, px(4f), 0)
        val icon = when {
            group.playlist -> R.drawable.ic_tv_playlist
            group.key.startsWith(HomeShelves.ARTIST) -> R.drawable.ic_car_artists
            group.key == "videos" -> R.drawable.ic_tv_video
            group.key == "new" -> R.drawable.ic_car_recents
            else -> R.drawable.ic_music_note
        }
        addView(ImageView(activity).apply {
            setImageResource(icon)
            imageTintList = ColorStateList.valueOf(gold)
        }, LinearLayout.LayoutParams(px(1.65f), px(1.65f)).apply { marginEnd = px(.6f) })
        addView(label(group.title, 1.8f, ink, bold = true), LinearLayout.LayoutParams(0, -2, 1f))
        addView(label("", 1.15f, secondary, bold = true), LinearLayout.LayoutParams(-2, -2).apply { marginStart = px(2f) })
    }

    private fun cardAt(line: Int, c: Int) = shownLines[line]?.card(c)

    private fun button(z: Zone) = when (z) {
        Zone.MINI -> miniBtn
        Zone.DJ -> djBtn
        Zone.SURPRISE -> surpriseBtn
        Zone.SHUFFLE -> shuffleBtn
        Zone.SINGERS -> singersBtn
        Zone.RADIO -> radioBtn
        Zone.ARTISTS -> artistsBtn
        Zone.LIBRARY -> libraryBtn
        Zone.ADD_SONG -> addBtn
        Zone.FILTER -> filterBtn
        Zone.SEARCH -> searchBtn
        Zone.CARDS -> error("The cards have their own focus frame")
    }

    /** Select the card at [to] (line, column). */
    private fun select(to: Pair<Int, Int>, animate: Boolean) {
        if (zone != Zone.CARDS) { lit(button(zone), false); zone = Zone.CARDS }
        moveTo(to, animate)
    }

    /** The card at [to] (line, column) is the one: the lines slide, the frame glides to it
     *  (shown while the cards, not Filter or Search, are selected). */
    private fun moveTo(to: Pair<Int, Int>, animate: Boolean) {
        val g = grid ?: return
        if (groups.isEmpty()) return
        cardAt(at, col)?.highlight(false)
        at = to.first.coerceIn(groups.indices)
        g.remember(at, to.second)
        col = g.cursor(at)
        render(at, animate)
        val y = -maxOf(0, at - g.firstRow) * lineH
        val x = (px(4f) + (col - g.start(at)) * stride - px(.46f)).toFloat()
        val top = -y + 3.65f * rem - px(.46f)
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
        val on = song != null && zone == Zone.CARDS && at >= g.firstRow
        ring.visibility = if (on) View.VISIBLE else View.INVISIBLE
        if (on) cardAt(at, col)?.highlight(true)
        showHero(song)
    }

    private fun toButton(z: Zone) {
        if (zone == z) return
        if (zone == Zone.CARDS) {
            cardAt(at, col)?.highlight(false)
            ring.visibility = View.INVISIBLE
            hint.visibility = View.GONE
            more.visibility = View.GONE
            dots.visibility = View.GONE
        } else lit(button(zone), false)
        zone = z
        if (z in quick) lastQuick = z
        lit(button(z), true)
    }

    // ---------- the selected song ----------

    private fun showHero(song: Song?) {
        if (song == null) return
        val add = song.isAdd
        val daily = currentShelf() == HomeShelves.PICKS
        dots.visibility = if (daily && zone == Zone.CARDS) View.VISIBLE else View.GONE
        if (daily) for (i in 0 until dots.childCount) {
            dots.getChildAt(i).background = rounded(if (i == col) gold else muted, 1f)
        }
        eyebrowIcon.setImageResource(when {
            daily -> R.drawable.ic_tv_star
            add -> R.drawable.ic_tv_plus
            song.video -> R.drawable.ic_tv_video
            else -> R.drawable.ic_music_note
        })
        eyebrow.text = when {
            daily -> if (col == 0) "Pick of the day" else "Today’s mix"
            add -> "From your phone"
            !song.ready -> "Being prepared"
            song.video -> "Music video karaoke"
            else -> "Audio karaoke"
        }
        val title = if (add) "Add your first song" else song.title
        val measured = heroTitle.paint.measureText(title)
        val size = if (measured > 0) heroTitle.textSize * px(51f) / measured else 4f * rem
        heroTitle.setTextSize(TypedValue.COMPLEX_UNIT_PX, size.coerceIn(2.6f * rem, 4f * rem))
        heroTitle.text = title
        meta.text = if (add) "Scan a code with your phone and paste a YouTube link" else song.artist
        duration.text = if (song.artist.isEmpty() || song.duration.isEmpty()) song.duration else "   •   ${song.duration}"
        cue.text = if (add) "Show QR code" else "Sing now"
        hint.visibility = if (zone == Zone.CARDS && (add || song.ready)) View.VISIBLE else View.GONE
        more.visibility = if (zone == Zone.CARDS && song.ready) View.VISIBLE else View.GONE
        prep.visibility = if (add || song.ready) View.GONE else View.VISIBLE
        if (!add && !song.ready) {
            prepText.text = song.prepText
            prepBar.layoutParams = prepBar.layoutParams.apply { width = px(12f) * song.prepPct / 100 }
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
        backLayer = backLayer xor 1
        val next = backViews[backLayer]
        val art = backArts[backLayer]
        art.hue(if (song.isAdd) 260 else song.hue)
        if (song.isAdd) art.picture(null, .5f, false)
        else picture(song, px(64f), art) { backId == song.id }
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
                Zone.ARTISTS -> {
                    // Jump to the uninterrupted run of artists after the category rows.
                    val first = groups.indexOfLast { !it.key.startsWith(HomeShelves.ARTIST) } + 1
                    val artist = if (first in groups.indices) first else groups.indexOfFirst { it.key.startsWith(HomeShelves.ARTIST) }
                    select(artist to g.cursor(artist), false)
                }
                Zone.LIBRARY -> select(groups.indexOfFirst { it.key == HomeShelves.LIBRARY } to 0, false)
                Zone.MINI -> actions.resumePlayer()
                Zone.RADIO -> actions.radio()
                Zone.DJ -> actions.mix("dj")
                Zone.SURPRISE -> actions.mix("surprise")
                Zone.SHUFFLE -> actions.mix("shuffle")
                Zone.SINGERS -> actions.mix("singers")
                Zone.ADD_SONG -> actions.add()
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
        if (dir == 0 || dir == 1) {
            val buttons = visibleQuick()
            val row = when (zone) {
                Zone.CARDS -> at
                in quick -> HomeGrid.QUICK_PLAY
                else -> HomeGrid.TOOLBAR
            }
            val to = g.vertical(row, down = dir == 1, quickPlay = buttons.isNotEmpty()) ?: return true
            when (to.first) {
                HomeGrid.TOOLBAR -> toButton(Zone.SEARCH)
                HomeGrid.QUICK_PLAY -> toButton(lastQuick?.takeIf { it in buttons } ?: buttons.first())
                else -> select(to, true)
            }
            lastMove = now
        } else if (zone == Zone.CARDS) {
            val to = g.horizontal(at, right = dir == 3)
            if (to != null) { select(to, true); lastMove = now }
            else if (dir == 2 && at == 0 && anyReady) toButton(Zone.ADD_SONG)
        } else {
            val buttons = if (zone in quick) visibleQuick() else Zone.entries.filter {
                it != Zone.CARDS && it !in quick && button(it).visibility == View.VISIBLE
            }
            val next = buttons.indexOf(zone) + if (dir == 2) -1 else 1
            buttons.getOrNull(next)?.let { toButton(it) }
        }
        return true
    }

    private fun openMenu(s: Song) = menu.open(s, playlists)

    /** Back: far down in the lists, up to the first song; else false (the app closes). */
    fun back(): Boolean {
        if (menu.isOpen) { menu.back(); return true }
        if (zone != Zone.CARDS) { select(at to col, true); return true }
        if (at == 0 && col == 0) {
            if (miniBtn.visibility != View.VISIBLE) return false
            actions.resumePlayer()
            return true
        }
        select(firstSong(), false)
        return true
    }

    /**
     * A song's picture, or its colours (style.css, .tvc-art: a soft light top right over a
     * diagonal of two hues), with round corners, drawn in one go: no extra views or clipping.
     */
    private class ArtDrawable(private val radius: Float, private var focusY: Float) : Drawable() {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG)
        private val rect = RectF()
        private val cover = RectF()
        private var sleeve = false
        private var tint: Shader? = null
        private var hue = -1
        private var plainColors: IntArray? = null
        private var base: Shader? = null
        private var light: Shader? = null
        private var vinyl: Shader? = null
        private var label: Shader? = null
        private var cx = 0f
        private var cy = 0f
        private var disc = 0f
        private var bitmap: Bitmap? = null
        private var picture: Shader? = null
        private var pictureAlpha = 255
        private var fade: ValueAnimator? = null
        private var dimmed = false

        // Dim the art alone, keeping the duration legible without a compositing layer per card.
        fun dim(on: Boolean) {
            if (dimmed == on) return
            dimmed = on
            invalidateSelf()
        }

        fun hue(h: Int, showSleeve: Boolean = false) {
            if (h == hue && plainColors == null && sleeve == showSleeve) return
            hue = h
            sleeve = showSleeve
            plainColors = null
            shade()
            place()
        }

        fun plain(from: Int, to: Int) {
            sleeve = false
            plainColors = intArrayOf(from, to)
            picture(null, .5f, false)
            shade()
        }

        fun picture(b: Bitmap?, y: Float, fadeIn: Boolean) {
            if (b === bitmap && y == focusY) return
            fade?.cancel()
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
                vinyl = null
            } else {
                val h2 = (hue + 50) % 360
                base = LinearGradient(0f, 0f, w, h, hsl(hue, .6f, .32f, 1f), hsl(h2, .65f, .14f, 1f), Shader.TileMode.CLAMP)
                light = RadialGradient(w * .8f, h * .1f, w * .72f, hsl(h2, .7f, .45f, .9f), Color.TRANSPARENT, Shader.TileMode.CLAMP)
                // Offset the large record so the title can occupy the left side of the screen.
                val banner = radius == 0f
                cx = w * if (banner) .64f else if (sleeve) .65f else .5f
                cy = h * if (banner) .47f else .5f
                disc = h * if (sleeve) .395f else if (banner) .38f else .425f
                // Give tracks sharing a singer photo their own sleeve, with a record behind it.
                val left = cx - 2.10f * disc
                cover.set(left, cy - disc, left + 2 * disc, cy + disc)
                tint = if (sleeve) LinearGradient(0f, cover.top, 0f, cover.bottom,
                    Color.TRANSPARENT, hsl(hue, .85f, .36f, .65f), Shader.TileMode.CLAMP) else null
                val dark = Color.rgb(16, 14, 24)
                val shine = Color.rgb(72, 70, 87)
                vinyl = SweepGradient(cx, cy, intArrayOf(dark, dark, dark, shine, dark, dark, dark, shine, dark), null)
                label = RadialGradient(cx, cy, disc / 3, hsl(h2, .85f, .68f, 1f), hsl(hue, .85f, .58f, 1f), Shader.TileMode.CLAMP)
            }
            invalidateSelf()
        }

        private fun drawRecord(canvas: Canvas) {
            paint.shader = vinyl ?: return
            canvas.drawCircle(cx, cy, disc, paint)
            paint.shader = null
            paint.style = Paint.Style.STROKE
            paint.strokeWidth = disc * .007f
            paint.color = 0x14ffffff
            for (i in 9..24) canvas.drawCircle(cx, cy, disc * i / 24, paint)
            paint.style = Paint.Style.FILL
            paint.alpha = 255
            paint.shader = label
            canvas.drawCircle(cx, cy, disc / 3, paint)
            paint.shader = null
            paint.color = Color.rgb(16, 14, 24)
            canvas.drawCircle(cx, cy, disc * .045f, paint)
        }

        /** The picture covers the box (centre-crop), a portrait shows its upper part. */
        private fun place() {
            val b = bitmap ?: return
            val s = picture ?: return
            if (bounds.isEmpty) return
            val box = if (sleeve) cover else rect
            val scale = maxOf(box.width() / b.width, box.height() / b.height)
            val dx = box.left + (box.width() - b.width * scale) / 2f
            val dy = box.top + (box.height() - b.height * scale) * focusY
            s.setLocalMatrix(Matrix().apply { setScale(scale, scale); postTranslate(dx, dy) })
        }

        override fun draw(canvas: Canvas) {
            paint.alpha = 255
            val pic = picture
            if (sleeve || pic == null || pictureAlpha < 255) {
                paint.shader = base
                canvas.drawRoundRect(rect, radius, radius, paint)
                light?.let { paint.shader = it; canvas.drawRoundRect(rect, radius, radius, paint) }
                drawRecord(canvas)
            }
            if (pic != null) {
                paint.shader = pic
                paint.alpha = pictureAlpha
                if (sleeve) {
                    canvas.drawRoundRect(cover, radius * .35f, radius * .35f, paint)
                    paint.shader = tint
                    canvas.drawRoundRect(cover, radius * .35f, radius * .35f, paint)
                } else canvas.drawRoundRect(rect, radius, radius, paint)
            }
            paint.shader = null
            if (dimmed) {
                paint.color = 0x2e07060c
                canvas.drawRoundRect(rect, radius, radius, paint)
            }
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
