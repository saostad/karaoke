package com.karaoke.tv

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.LayerDrawable
import android.graphics.drawable.StateListDrawable
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.TextUtils
import android.util.Log
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.webkit.JavascriptInterface
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.window.OnBackInvokedDispatcher
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.NetworkInterface
import java.net.SocketException
import java.net.SocketTimeoutException
import java.net.URL
import kotlin.concurrent.thread
import org.json.JSONException
import org.json.JSONObject

/**
 * Karaoke for Android TV / Google TV.
 *
 * Finds the Karaoke server on the network by itself, then shows its TV screen (/?tv=1) full
 * screen. Nothing about the server is configured or built in: it is found two ways at once,
 * until one answers (mDNS / DNS-SD, and a UDP broadcast the server answers with its port; see
 * karaoke/discovery.py), and the TV goes back to looking when the server goes away. The web
 * page does the library, player and lyrics; this app adds finding the server, the remote's
 * Back and media keys, and a status screen while the server can't be reached.
 */
class MainActivity : Activity() {
    private companion object { const val LOG = "KaraokeTV" }

    /** The status screen: looking (spinner), still looking (+ Enter the address), the form. */
    private enum class Mode { BUSY, HELP, ADDRESS }
    private val main = Handler(Looper.getMainLooper())
    private lateinit var web: WebView
    private lateinit var panel: FrameLayout
    private lateinit var content: LinearLayout
    private lateinit var heading: TextView
    private lateinit var message: TextView
    private lateinit var spinner: ProgressBar
    private lateinit var address: EditText
    private lateinit var buttons: LinearLayout
    private lateinit var connectBtn: Button
    private lateinit var addressBtn: Button
    private var mode = Mode.BUSY
    private var nsd: NsdManager? = null
    private var discovery: NsdManager.DiscoveryListener? = null
    private var connected = false
    private var pageFailed = false // the karaoke page failed to load; keep the panel up
    private var attempt = 0 // ignores late answers from an earlier search

    private val prefs by lazy { getSharedPreferences("karaoke", Context.MODE_PRIVATE) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        buildUi()
        prefs.edit().remove("server").apply() // older versions stored the last server found
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            // Android 13+: Back arrives as a callback, not as a key event.
            onBackInvokedDispatcher.registerOnBackInvokedCallback(
                OnBackInvokedDispatcher.PRIORITY_DEFAULT) { handleBack() }
        }
        search()
    }

    /** Remote's Back: the page closes its control bar / returns to the list first. */
    private fun handleBack() {
        if (!connected) {
            if (mode == Mode.ADDRESS) showHelp() else finish()
            return
        }
        web.evaluateJavascript("window.karaokeBack ? window.karaokeBack() : false") { handled ->
            if (handled != "true") {
                if (web.canGoBack()) web.goBack() else finish()
            }
        }
    }

    override fun onDestroy() {
        stopDiscovery()
        web.destroy()
        super.onDestroy()
    }

    // ---------- UI ----------
    // A full-screen "connecting" panel over the WebView, in the same look as the TV web
    // screens. It stays up until the karaoke page has loaded, then fades away.
    @SuppressLint("SetJavaScriptEnabled")
    private fun buildUi() {
        web = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false // songs start from the remote
            setBackgroundColor(color(R.color.bg))
            addJavascriptInterface(PageBridge(), "KaraokeTV")
            webViewClient = object : WebViewClient() {
                override fun onReceivedError(v: WebView, req: WebResourceRequest, err: WebResourceError) {
                    if (!req.isForMainFrame) return
                    pageFailed = true
                    Log.e(LOG, "page failed: ${err.errorCode} ${err.description} url=${req.url}")
                    search(lost = true)
                }

                override fun onPageFinished(v: WebView, url: String) {
                    if (connected && !pageFailed && panel.visibility == View.VISIBLE) revealPage()
                }
            }
            visibility = View.INVISIBLE
        }

        val logo = ImageView(this).apply {
            setImageResource(R.drawable.ic_mic)
            background = GradientDrawable(GradientDrawable.Orientation.TL_BR,
                intArrayOf(color(R.color.gold_light), color(R.color.gold_deep))).apply {
                shape = GradientDrawable.OVAL
            }
            setPadding(dp(24), dp(24), dp(24), dp(24))
            elevation = dp(14).toFloat()
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                outlineSpotShadowColor = color(R.color.gold_deep)
                outlineAmbientShadowColor = color(R.color.gold_deep)
            }
        }
        val eyebrow = TextView(this).apply {
            text = getString(R.string.app_name)
            isAllCaps = true
            textSize = 14f
            letterSpacing = 0.24f
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
            setTextColor(color(R.color.gold))
        }
        heading = TextView(this).apply {
            textSize = 34f
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
            setTextColor(color(R.color.text))
            gravity = Gravity.CENTER
        }
        message = TextView(this).apply {
            textSize = 18f
            setTextColor(color(R.color.muted))
            setLineSpacing(0f, 1.3f)
            gravity = Gravity.CENTER
        }
        spinner = ProgressBar(this).apply {
            isIndeterminate = true
            indeterminateTintList = ColorStateList.valueOf(color(R.color.gold))
        }
        address = EditText(this).apply {
            textSize = 20f
            setTextColor(color(R.color.text))
            setHintTextColor(color(R.color.faint))
            hint = "Server address, as shown on the computer"
            setSingleLine()
            ellipsize = TextUtils.TruncateAt.END
            gravity = Gravity.CENTER
            imeOptions = EditorInfo.IME_ACTION_GO
            setOnEditorActionListener { _, _, _ -> connectManually(); true }
            setPadding(dp(24), dp(14), dp(24), dp(14))
            background = StateListDrawable().apply {
                addState(intArrayOf(android.R.attr.state_focused),
                    rounded(color(R.color.glass), dp(14), color(R.color.gold), dp(2)))
                addState(intArrayOf(), rounded(color(R.color.glass), dp(14), color(R.color.glass_line), dp(1)))
            }
        }
        connectBtn = pill("Connect") { connectManually() }
        addressBtn = pill("Enter the address") { showAddressForm() }
        buttons = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            clipChildren = false // a focused button grows a little past the row
            addView(connectBtn)
            addView(addressBtn)
        }
        content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            clipChildren = false
            addView(logo, LinearLayout.LayoutParams(dp(104), dp(104)))
            addView(eyebrow, wrap().apply { topMargin = dp(28) })
            addView(heading, wrap().apply { topMargin = dp(8) })
            addView(message, LinearLayout.LayoutParams(dp(620), -2).apply { topMargin = dp(12) })
            addView(spinner, LinearLayout.LayoutParams(dp(40), dp(40)).apply { topMargin = dp(32) })
            addView(address, LinearLayout.LayoutParams(dp(520), -2).apply { topMargin = dp(32) })
            addView(buttons, wrap().apply { topMargin = dp(20) })
        }
        panel = FrameLayout(this).apply {
            background = backdrop()
            clipChildren = false
            addView(content, FrameLayout.LayoutParams(-2, -2, Gravity.CENTER))
        }
        setContentView(FrameLayout(this).apply {
            setBackgroundColor(color(R.color.bg))
            addView(web, FrameLayout.LayoutParams(-1, -1))
            addView(panel, FrameLayout.LayoutParams(-1, -1))
        })
        content.alpha = 0f
        content.translationY = dp(18).toFloat()
        content.animate().alpha(1f).translationY(0f).setDuration(600).setStartDelay(100).start()
    }

    /** Deep violet-to-black backdrop with soft violet and gold glows (as on the TV web screens). */
    private fun backdrop(): Drawable {
        val base = GradientDrawable(GradientDrawable.Orientation.TL_BR,
            intArrayOf(color(R.color.bg_top), color(R.color.bg_mid), color(R.color.bg)))
        fun glow(c: Int, radius: Int, x: Float, y: Float) = GradientDrawable().apply {
            gradientType = GradientDrawable.RADIAL_GRADIENT
            colors = intArrayOf(c, Color.TRANSPARENT)
            gradientRadius = dp(radius).toFloat()
            setGradientCenter(x, y)
        }
        return LayerDrawable(arrayOf(base,
            glow(color(R.color.glow_violet), 560, 0.9f, 0f),
            glow(color(R.color.glow_gold), 380, 0.5f, 0.36f)))
    }

    /** Rounded TV button: glassy at rest, white with dark text and slightly larger when focused. */
    private fun pill(label: String, onClick: () -> Unit) = Button(this).apply {
        text = label
        isAllCaps = false
        textSize = 18f
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        stateListAnimator = null
        minWidth = dp(168)
        minimumWidth = dp(168)
        minHeight = 0
        minimumHeight = 0
        setPadding(dp(30), dp(13), dp(30), dp(13))
        background = StateListDrawable().apply {
            addState(intArrayOf(android.R.attr.state_focused), rounded(color(R.color.text), dp(28)))
            addState(intArrayOf(), rounded(color(R.color.glass), dp(28), color(R.color.glass_line), dp(1)))
        }
        setTextColor(ColorStateList(
            arrayOf(intArrayOf(android.R.attr.state_focused), intArrayOf()),
            intArrayOf(color(R.color.on_light), color(R.color.text))))
        setOnFocusChangeListener { v, focused ->
            val s = if (focused) 1.07f else 1f
            v.animate().scaleX(s).scaleY(s).setDuration(160).start()
        }
        setOnClickListener { onClick() }
    }

    private fun rounded(fill: Int, radius: Int, stroke: Int = Color.TRANSPARENT, strokeWidth: Int = 0) =
        GradientDrawable().apply {
            setColor(fill)
            cornerRadius = radius.toFloat()
            if (strokeWidth > 0) setStroke(strokeWidth, stroke)
        }

    private fun wrap() = LinearLayout.LayoutParams(-2, -2)
    private fun color(id: Int) = getColor(id)
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    /** Update the panel. The search goes on in every mode until the server is found. */
    private fun setStatus(title: String, text: String, newMode: Mode) {
        mode = newMode
        heading.text = title
        message.text = text
        spinner.visibility = if (newMode == Mode.ADDRESS) View.GONE else View.VISIBLE
        address.visibility = if (newMode == Mode.ADDRESS) View.VISIBLE else View.GONE
        connectBtn.visibility = if (newMode == Mode.ADDRESS) View.VISIBLE else View.GONE
        addressBtn.visibility = if (newMode == Mode.HELP) View.VISIBLE else View.GONE
        buttons.visibility = if (newMode == Mode.BUSY) View.GONE else View.VISIBLE
        when (newMode) {
            Mode.HELP -> addressBtn.requestFocus()
            Mode.ADDRESS -> address.requestFocus()
            Mode.BUSY -> {}
        }
    }

    private fun showPanel(title: String, text: String, newMode: Mode = Mode.BUSY) {
        connected = false
        panel.animate().cancel()
        panel.alpha = 1f
        panel.visibility = View.VISIBLE
        web.visibility = View.INVISIBLE
        setStatus(title, text, newMode)
    }

    /** Still looking after a while: say what to check, and offer typing the address. */
    private fun showHelp() {
        setStatus("Still looking for the Karaoke server",
            "Start Karaoke on your computer: its icon is in the menu bar (Mac), next to the " +
                "clock (Windows) or in the tray (Linux). The computer and this TV need to be " +
                "on the same network. This TV keeps looking and connects by itself.", Mode.HELP)
    }

    /** A last resort for networks that block both ways of finding the server. */
    private fun showAddressForm() {
        if (address.text.isNullOrBlank()) address.setText(prefs.getString("manual", ""))
        setStatus("Enter the server's address",
            "On the computer, open Karaoke's menu → Connect a phone or TV, and type the " +
                "address shown there. This TV keeps looking meanwhile.", Mode.ADDRESS)
    }

    /** The karaoke page has loaded under the panel: fade the panel away. */
    private fun revealPage() {
        web.requestFocus()
        panel.animate().alpha(0f).setDuration(resources.getInteger(R.integer.reveal_fade_ms).toLong())
            .withEndAction { panel.visibility = View.GONE } // not run if cancelled by showPanel
            .start()
    }

    /** What the TV page tells this app (window.KaraokeTV in karaoke/static/app.js). */
    private inner class PageBridge {
        /** The server stopped answering: it may come back, possibly at another address. */
        @JavascriptInterface
        fun serverLost() {
            main.post {
                if (connected) {
                    Log.w(LOG, "the page lost the server; looking for it again")
                    search(lost = true)
                }
            }
        }
    }

    // ---------- finding the server ----------
    private fun search(lost: Boolean = false) {
        val myAttempt = ++attempt
        stopDiscovery()
        if (lost) {
            showPanel("Lost the Karaoke server",
                "Looking for it again. This TV reconnects by itself when the server is back.")
        } else {
            showPanel("Looking for the Karaoke server",
                "Make sure Karaoke is running on your computer, on the same network as this TV.")
        }
        // an address typed by hand on a network where the server can't be found
        prefs.getString("manual", null)?.let { check("http://$it/", myAttempt, it) }
        startDiscovery(myAttempt)
        startBroadcastSearch(myAttempt)
        main.postDelayed({
            if (!connected && myAttempt == attempt && mode == Mode.BUSY) {
                Log.w(LOG, "server not found yet; showing what to check, still looking")
                showHelp()
            }
        }, resources.getInteger(R.integer.help_after_ms).toLong())
    }

    /** mDNS / DNS-SD: the server announces _karaoke._tcp with its address and port. */
    private fun startDiscovery(myAttempt: Int) {
        stopDiscovery()
        val manager = getSystemService(Context.NSD_SERVICE) as NsdManager
        nsd = manager
        val listener = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(type: String) {}
            override fun onDiscoveryStopped(type: String) {}
            override fun onServiceLost(info: NsdServiceInfo) {}
            override fun onStartDiscoveryFailed(type: String, code: Int) {
                Log.e(LOG, "mDNS search failed to start: $code (the broadcast search goes on)")
            }
            override fun onStopDiscoveryFailed(type: String, code: Int) {
                Log.e(LOG, "mDNS search failed to stop: $code")
            }
            override fun onServiceFound(info: NsdServiceInfo) {
                @Suppress("DEPRECATION") // resolveService is the API available on Android 9 TVs
                manager.resolveService(info, object : NsdManager.ResolveListener {
                    override fun onResolveFailed(i: NsdServiceInfo, code: Int) {
                        Log.e(LOG, "could not resolve ${i.serviceName}: $code")
                    }
                    override fun onServiceResolved(i: NsdServiceInfo) {
                        @Suppress("DEPRECATION")
                        val host = i.host?.hostAddress ?: return
                        main.post { check("http://$host:${i.port}/", myAttempt, i.serviceName) }
                    }
                })
            }
        }
        discovery = listener
        try {
            manager.discoverServices(getString(R.string.service_type), NsdManager.PROTOCOL_DNS_SD, listener)
        } catch (e: Exception) {
            Log.e(LOG, "mDNS search error (the broadcast search goes on)", e)
            discovery = null
        }
    }

    private fun stopDiscovery() {
        val l = discovery ?: return
        discovery = null
        try { nsd?.stopServiceDiscovery(l) } catch (e: Exception) { Log.w(LOG, "stop discovery: ${e.message}") }
    }

    /**
     * UDP broadcast: asks "is a Karaoke server here?" every few seconds; the server answers
     * with its name and port, and the answer comes from its address. Works where mDNS doesn't.
     */
    private fun startBroadcastSearch(myAttempt: Int) {
        val port = resources.getInteger(R.integer.discovery_port)
        val every = resources.getInteger(R.integer.broadcast_interval_ms)
        val probe = getString(R.string.discovery_probe).toByteArray()
        thread(name = "broadcast-search", isDaemon = true) {
            try {
                DatagramSocket().use { sock ->
                    sock.broadcast = true
                    val buf = ByteArray(2048)
                    while (myAttempt == attempt && !connected) {
                        for (target in broadcastAddresses()) {
                            try {
                                sock.send(DatagramPacket(probe, probe.size, target, port))
                            } catch (e: IOException) {
                                Log.w(LOG, "broadcast to $target failed: ${e.message}")
                            }
                        }
                        val until = SystemClock.elapsedRealtime() + every
                        while (myAttempt == attempt && !connected) {
                            val left = until - SystemClock.elapsedRealtime()
                            if (left <= 0) break
                            sock.soTimeout = left.toInt()
                            val packet = DatagramPacket(buf, buf.size)
                            try { sock.receive(packet) } catch (e: SocketTimeoutException) { break }
                            val found = parseAnswer(packet) ?: continue
                            main.post { check(found.first, myAttempt, found.second) }
                        }
                    }
                }
            } catch (e: Exception) {
                Log.e(LOG, "broadcast search stopped (the mDNS search goes on)", e)
            }
        }
    }

    /** The network's broadcast addresses (a "255.255.255.255" broadcast alone is dropped by some TVs). */
    private fun broadcastAddresses(): List<InetAddress> {
        val out = mutableListOf(InetAddress.getByName("255.255.255.255"))
        try {
            for (nif in NetworkInterface.getNetworkInterfaces()) {
                if (!nif.isUp || nif.isLoopback) continue
                nif.interfaceAddresses.mapNotNullTo(out) { it.broadcast }
            }
        } catch (e: SocketException) {
            Log.w(LOG, "could not list the network interfaces: ${e.message}")
        }
        return out.distinct()
    }

    /** A server's answer: (its web address, its name), or null for anything else. */
    private fun parseAnswer(packet: DatagramPacket): Pair<String, String>? = try {
        val json = JSONObject(String(packet.data, 0, packet.length, Charsets.UTF_8))
        val port = json.optInt("port", 0)
        if (json.optString("app") != "karaoke" || port <= 0) null
        else {
            val path = json.optString("path", "/").ifEmpty { "/" }
            Pair("http://${packet.address.hostAddress}:$port$path", json.optString("name", "Karaoke"))
        }
    } catch (e: JSONException) {
        Log.w(LOG, "not a Karaoke server's answer from ${packet.address}: ${e.message}")
        null
    }

    /** Check that a Karaoke server answers at base, then open its TV screen. */
    private fun check(base: String, myAttempt: Int, name: String,
                      onFail: ((String) -> Unit)? = null, onOk: (() -> Unit)? = null) {
        val timeout = resources.getInteger(R.integer.connect_timeout_ms)
        thread(name = "check-server") {
            val error = try {
                val c = URL(base + "api/songs").openConnection() as HttpURLConnection
                c.connectTimeout = timeout
                c.readTimeout = timeout
                val code = c.responseCode
                c.disconnect()
                if (code == 200) null else "the server answered with error $code"
            } catch (e: Exception) {
                Log.w(LOG, "no Karaoke server at $base: ${e.message}")
                e.message ?: e.javaClass.simpleName
            }
            main.post {
                if (myAttempt != attempt || connected) return@post
                if (error == null) { onOk?.invoke(); open(base, name) } else onFail?.invoke(error)
            }
        }
    }

    private fun open(base: String, name: String) {
        connected = true
        stopDiscovery()
        Log.i(LOG, "opening $base ($name)")
        pageFailed = false
        setStatus("Opening Karaoke", "Connected to $name", Mode.BUSY)
        web.visibility = View.VISIBLE // loads and draws under the panel; revealPage() fades it in
        web.loadUrl(base + "?tv=1#/")
        web.requestFocus()
    }

    private fun connectManually() {
        val a = address.text.toString().trim().removePrefix("http://").trimEnd('/')
        if (a.isEmpty() || !a.contains(':')) {
            message.text = "Type the whole address, with the port after the colon, exactly as " +
                "the computer shows it under Connect a phone or TV."
            address.requestFocus()
            return
        }
        val myAttempt = attempt // the search goes on meanwhile
        setStatus("Connecting…", a, Mode.BUSY)
        check("http://$a/", myAttempt, a, onFail = { err ->
            Log.w(LOG, "nothing answered at the typed address $a: $err")
            setStatus("Can't reach the server",
                "Nothing answered at $a ($err). Check the address and that Karaoke is running " +
                    "on the computer. This TV keeps looking meanwhile.", Mode.ADDRESS)
        }, onOk = { prefs.edit().putString("manual", a).apply() })
    }

    // ---------- remote control keys ----------
    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU &&
            event.keyCode == KeyEvent.KEYCODE_BACK) { // Android 12 and older (e.g. Android 9 TVs)
            if (event.action == KeyEvent.ACTION_UP) handleBack()
            return true
        }
        if (!connected) return super.dispatchKeyEvent(event)
        val key = when (event.keyCode) {
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_HEADSETHOOK -> "MediaPlayPause"
            KeyEvent.KEYCODE_MEDIA_PLAY -> "MediaPlay"
            KeyEvent.KEYCODE_MEDIA_PAUSE -> "MediaPause"
            KeyEvent.KEYCODE_MEDIA_FAST_FORWARD -> "MediaFastForward"
            KeyEvent.KEYCODE_MEDIA_REWIND -> "MediaRewind"
            else -> null
        }
        if (key != null) {
            // WebView does not always pass media keys to the page; send them explicitly.
            if (event.action == KeyEvent.ACTION_DOWN) {
                web.evaluateJavascript(
                    "document.dispatchEvent(new KeyboardEvent('keydown',{key:'$key',bubbles:true}))", null)
            }
            return true
        }
        return super.dispatchKeyEvent(event)
    }
}
