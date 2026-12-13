package com.karaoke.tv.car

import android.app.Activity
import android.app.AlertDialog
import android.app.SearchManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.util.Log
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.media3.common.MediaItem
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import com.karaoke.tv.R

/**
 * Songs for the car: the web player (the website Karaoke on the computer publishes to) whose
 * songs Android Auto shows (CarService: they stream, and are kept on the phone as they play),
 * each ticked if it is downloaded on this phone for use without the internet. Ticking one
 * downloads it, unticking removes it; each time this screen opens, the downloaded songs are
 * brought up to date. The songs kept from playing can be cleared here.
 */
class CarSongsActivity : Activity() {
    companion object {
        const val SITE = "site"
        private const val LOG = "KaraokeCar"
        private val work get() = carWork // one download at a time, also after the screen closes

        fun open(context: Context, site: String?) =
            context.startActivity(Intent(context, CarSongsActivity::class.java).putExtra(SITE, site))
    }

    private val main = Handler(Looper.getMainLooper())
    private lateinit var store: Store
    private lateinit var sync: Sync
    private lateinit var siteText: TextView
    private lateinit var status: TextView
    private lateinit var cacheText: TextView
    private lateinit var clearBtn: Button
    private lateinit var list: LinearLayout
    private lateinit var allBtn: Button
    private var site = ""
    private var catalog: List<Listed>? = null
    private val waiting = mutableSetOf<String>() // ticked, not downloaded yet

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (intent.action == MediaStore.INTENT_ACTION_MEDIA_PLAY_FROM_SEARCH) { playFromSearch(); return }
        store = carStore(this)
        sync = Sync(store, HttpWeb(resources.getInteger(R.integer.car_connect_timeout_ms),
            resources.getInteger(R.integer.car_read_timeout_ms), "Karaoke-Android"), CarCache.copier(this))
        site = (intent.getStringExtra(SITE)?.takeIf { it.isNotBlank() } ?: store.site).trimEnd('/')
        buildUi()
        if (site.isEmpty()) askForSite() else load()
    }

    /** "Play <song> on Karaoke": the car's player plays the songs on the phone from that one on. */
    private fun playFromSearch() {
        val query = intent.getStringExtra(SearchManager.QUERY).orEmpty()
        // The app's context, not this screen's: the connection outlives the screen, which closes now.
        val app = applicationContext
        val future = MediaController.Builder(app, SessionToken(app, ComponentName(app, CarService::class.java))).buildAsync()
        future.addListener({
            try {
                val controller = future.get()
                controller.setMediaItem(MediaItem.Builder().setRequestMetadata(
                    MediaItem.RequestMetadata.Builder().setSearchQuery(query).build()).build())
                controller.prepare()
                controller.play()
                main.postDelayed({ controller.release() }, 2000) // the player goes on without it
            } catch (e: Exception) {
                Log.e(LOG, "a song asked for by voice could not be played", e)
                Toast.makeText(this, "Karaoke couldn't play that. Open Songs for the car to see the songs on this phone.", Toast.LENGTH_LONG).show()
            }
            finish()
        }, { main.post(it) })
    }

    private fun alive() = !isFinishing && !isDestroyed
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()
    private fun text(size: Float, color: Int = R.color.text, bold: Boolean = false) = TextView(this).apply {
        textSize = size
        setTextColor(getColor(color))
        if (bold) typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        setLineSpacing(0f, 1.2f)
    }
    private fun button(label: String, onClick: () -> Unit) = Button(this).apply {
        text = label
        isAllCaps = false
        setTextColor(getColor(R.color.text))
        background = GradientDrawable().apply { setColor(getColor(R.color.glass)); cornerRadius = dp(22).toFloat(); setStroke(dp(1), getColor(R.color.glass_line)) }
        setPadding(dp(18), dp(8), dp(18), dp(8))
        setOnClickListener { onClick() }
    }

    private fun buildUi() {
        siteText = text(15f, R.color.muted)
        status = text(15f, R.color.gold)
        list = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        allBtn = button("Download all") { downloadAll() }
        cacheText = text(14f, R.color.muted)
        clearBtn = button("Clear cache") { clearCache() }
        val page = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(24), dp(20), dp(32))
            addView(text(26f, bold = true).apply { text = getString(R.string.car_songs) })
            addView(text(15f, R.color.muted).apply {
                text = "In the car, open Karaoke in Android Auto: every song on your web player is there, " +
                    "new ones as soon as they're published, with the lyrics on the car's screen. A song " +
                    "you play is kept on this phone, so it's never downloaded twice.\n\n" +
                    "Tick songs to download them now, for drives without internet."
            }, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(8) })
            addView(LinearLayout(this@CarSongsActivity).apply {
                gravity = Gravity.CENTER_VERTICAL
                addView(siteText, LinearLayout.LayoutParams(0, -2, 1f))
                addView(button("Change") { askForSite() })
            }, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(16) })
            addView(LinearLayout(this@CarSongsActivity).apply {
                gravity = Gravity.CENTER_VERTICAL
                addView(cacheText, LinearLayout.LayoutParams(0, -2, 1f))
                addView(clearBtn)
            }, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(12) })
            addView(status, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(12) })
            addView(LinearLayout(this@CarSongsActivity).apply {
                addView(allBtn)
                addView(button("Check again") { load() }, LinearLayout.LayoutParams(-2, -2).apply { marginStart = dp(10) })
            }, LinearLayout.LayoutParams(-2, -2).apply { topMargin = dp(12) })
            addView(list, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(12) })
            addView(text(13f, R.color.faint).apply {
                text = "Karaoke shows up in Android Auto once its Unknown sources setting is on (it's not from the " +
                    "Play Store): on the phone, open Android Auto's settings, tap Version ten times, then ⋮ → " +
                    "Developer settings → Unknown sources."
            }, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(24) })
        }
        setContentView(ScrollView(this).apply {
            setBackgroundColor(getColor(R.color.bg))
            fitsSystemWindows = true
            addView(page)
        })
        showSite()
    }

    private fun showSite() {
        siteText.text = if (site.isEmpty()) "No web player address yet" else "From ${site.removePrefix("https://").removePrefix("http://")}"
    }

    private fun say(message: String, error: Boolean = false) {
        status.text = message
        status.setTextColor(getColor(if (error) R.color.gold else R.color.muted))
        status.visibility = if (message.isEmpty()) View.GONE else View.VISIBLE
    }

    private fun fail(e: Throwable, what: String) {
        Log.e(LOG, what, e)
        val message = (e as? CarError)?.message ?: "$what. Try again."
        if (alive()) { say(message, error = true); Toast.makeText(this, message, Toast.LENGTH_LONG).show() }
    }

    private fun askForSite() {
        val field = EditText(this).apply { setText(site.ifEmpty { "https://" }); setSingleLine() }
        AlertDialog.Builder(this)
            .setTitle("Web player address")
            .setMessage("The address of your Karaoke web player, as in Settings → Web player on the computer.")
            .setView(field)
            .setPositiveButton("Use it") { _, _ ->
                val given = field.text.toString().trim().trimEnd('/')
                if (!Regex("^https?://[^/\\s]+$").matches(given)) { say("That is not a web address, like https://karaoke.example.com", error = true); return@setPositiveButton }
                site = given
                showSite()
                load()
            }
            .setNegativeButton("Cancel", null).show()
    }

    /** The website's songs, then bring the kept ones up to date. */
    private fun load() {
        if (site.isEmpty()) { askForSite(); return }
        say("Looking at the songs on the website…")
        val from = site
        work.execute {
            val got = try { sync.catalog(from) } catch (e: Exception) {
                main.post {
                    fail(e, "the song list of the web player can't be loaded")
                    catalog = store.listed(from).ifEmpty { null }
                    render()
                    say(status.text.toString() + " Showing the songs last seen.", error = true)
                }
                return@execute
            }
            main.post { if (alive()) { catalog = got; render() } }
            val kept = store.songs().map { it.id }.toSet()
            var changed = 0
            for (song in got.filter { it.id in kept }) {
                main.post { if (alive()) say("Checking “${song.title}” for changes…") }
                try { if (sync.keep(from, song)) changed++ } catch (e: Exception) {
                    main.post { fail(e, "a song for the car was not brought up to date") }
                    return@execute
                }
            }
            main.post { if (alive()) { say(summary() + if (changed > 0) " Updated $changed." else ""); render() } }
        }
    }

    private fun summary(): String {
        val kept = store.songs()
        val songs = catalog?.size?.let { "$it song${if (it == 1) "" else "s"} in the car. " } ?: ""
        return songs + if (kept.isEmpty()) "None downloaded yet."
        else "${kept.size} downloaded (${store.bytes() / 1_000_000} MB)."
    }

    private fun showCache() {
        work.execute {
            val bytes = CarCache.bytes(this)
            main.post {
                if (!alive()) return@post
                cacheText.text = "Kept from playing: ${bytes / 1_000_000} MB"
                clearBtn.isEnabled = bytes > 0
            }
        }
    }

    private fun clearCache() {
        AlertDialog.Builder(this)
            .setTitle("Clear cache?")
            .setMessage("The songs kept from playing in the car are removed from this phone; they stream " +
                "from the web player again when played. Downloaded songs stay.")
            .setPositiveButton("Clear") { _, _ ->
                say("Clearing the cache…")
                work.execute {
                    try { CarCache.clear(this) } catch (e: Exception) { main.post { fail(e, "the cache could not be cleared") } }
                    main.post { if (alive()) { say("Cache cleared. " + summary()); render() } }
                }
            }
            .setNegativeButton("Cancel", null).show()
    }

    private fun render() {
        list.removeAllViews()
        val kept = store.songs().associateBy { it.id }
        val songs = catalog ?: emptyList()
        val ids = songs.map { it.id }.toSet()
        for (s in songs) {
            val played = kept[s.id] == null && store.find(s.id)?.let { CarCache.offline(this, it) } == true
            row(s.id, s.title, s.artist, s.duration, kept[s.id] != null, if (played) "played before, kept" else null)
        }
        for (k in kept.values.filter { it.id !in ids }) {
            row(k.id, k.title, k.artist, k.duration, true, if (catalog != null) "No longer on the website" else null)
        }
        allBtn.isEnabled = catalog != null
        showCache()
    }

    private fun row(id: String, title: String, artist: String, duration: Double, isKept: Boolean, note: String?) {
        val d = duration.toInt()
        val state = when { id in waiting -> "waiting to download"; isKept -> "downloaded"; else -> null }
        list.addView(CheckBox(this).apply {
            text = listOfNotNull(title, listOfNotNull(artist.ifEmpty { null }, "${d / 60}:${"%02d".format(d % 60)}", state, note).joinToString(" · ")).joinToString("\n")
            setTextColor(getColor(R.color.text))
            textSize = 16f
            buttonTintList = android.content.res.ColorStateList.valueOf(getColor(R.color.gold))
            isChecked = isKept || id in waiting
            setPadding(dp(8), dp(10), 0, dp(10))
            setOnCheckedChangeListener { box, on ->
                if (on) download(listOf(id))
                else AlertDialog.Builder(this@CarSongsActivity)
                    .setMessage("Remove “$title” from this phone?")
                    .setPositiveButton("Remove") { _, _ -> remove(id) }
                    .setNegativeButton("Keep") { _, _ -> box.isChecked = true }
                    .setOnCancelListener { box.isChecked = true }
                    .show()
            }
        })
    }

    private fun remove(id: String) = work.execute {
        try { store.remove(id) } catch (e: Exception) { main.post { fail(e, "the song could not be removed from the phone") } }
        main.post { if (alive()) { say(summary()); render() } }
    }

    private fun downloadAll() {
        val kept = store.songs().map { it.id }.toSet()
        download(catalog?.map { it.id }?.filter { it !in kept && it !in waiting } ?: emptyList())
    }

    private fun download(ids: List<String>) {
        val songs = catalog?.associateBy { it.id } ?: return
        val from = site
        waiting += ids
        render()
        for (id in ids) {
            val song = songs[id] ?: continue
            work.execute {
                main.post { if (alive()) say("Downloading “${song.title}”… (${waiting.size} to go)") }
                try { sync.keep(from, song) } catch (e: Exception) {
                    main.post { fail(e, "a song for the car was not downloaded") }
                }
                main.post { waiting -= id; if (alive()) { render(); if (waiting.isEmpty()) say(summary()) } }
            }
        }
    }
}
