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
import android.text.TextUtils
import android.util.Log
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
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
import java.net.HttpURLConnection
import java.net.URL
import kotlin.concurrent.thread

/**
 * Karaoke for Android TV / Google TV.
 *
 * Finds the laptop running the karaoke app on the Wi-Fi (mDNS service announced by the
 * server), then shows its TV screen (/?tv=1) full screen. The web page does the library,
 * player and lyrics; this app adds discovery, the remote's Back and media keys, and a
 * visible error/address screen when the laptop cannot be reached.
 */
class MainActivity : Activity() {
    private companion object { const val LOG = "KaraokeTV" }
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
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            // Android 13+: Back arrives as a callback, not as a key event.
            onBackInvokedDispatcher.registerOnBackInvokedCallback(
                OnBackInvokedDispatcher.PRIORITY_DEFAULT) { handleBack() }
        }
        search()
    }

    /** Remote's Back: the page closes its control bar / returns to the list first. */
    private fun handleBack() {
        if (!connected) { finish(); return }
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
            webViewClient = object : WebViewClient() {
                override fun onReceivedError(v: WebView, req: WebResourceRequest, err: WebResourceError) {
                    if (!req.isForMainFrame) return
                    pageFailed = true
                    Log.e(LOG, "page failed: ${err.errorCode} ${err.description} url=${req.url}")
                    showPanel("Lost the connection",
                        "The laptop stopped answering (${err.description}). " +
                            "Check that it is on and the Karaoke app is running.")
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
            hint = "Laptop address, e.g. 192.168.0.169:8765"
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
        buttons = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            clipChildren = false // a focused button grows a little past the row
            addView(connectBtn)
            addView(pill("Search again") { search() },
                LinearLayout.LayoutParams(-2, -2).apply { marginStart = dp(16) })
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

    /** Update the panel's text; busy shows the spinner, askAddress the address form. */
    private fun setStatus(title: String, text: String, busy: Boolean, askAddress: Boolean) {
        heading.text = title
        message.text = text
        spinner.visibility = if (busy) View.VISIBLE else View.GONE
        val vis = if (askAddress) View.VISIBLE else View.GONE
        address.visibility = vis
        buttons.visibility = vis
    }

    private fun showPanel(title: String, text: String, askAddress: Boolean = true, busy: Boolean = !askAddress) {
        connected = false
        panel.animate().cancel()
        panel.alpha = 1f
        panel.visibility = View.VISIBLE
        web.visibility = View.INVISIBLE
        setStatus(title, text, busy, askAddress)
        if (askAddress) {
            if (address.text.isNullOrBlank()) address.setText(prefs.getString("server", "")?.removePrefix("http://")?.trimEnd('/'))
            connectBtn.requestFocus()
        }
    }

    /** The karaoke page has loaded under the panel: fade the panel away. */
    private fun revealPage() {
        web.requestFocus()
        panel.animate().alpha(0f).setDuration(resources.getInteger(R.integer.reveal_fade_ms).toLong())
            .withEndAction { panel.visibility = View.GONE } // not run if cancelled by showPanel
            .start()
    }

    // ---------- finding the laptop ----------
    private fun search() {
        val myAttempt = ++attempt
        showPanel("Looking for your laptop",
            "Make sure it is on the same Wi-Fi as this TV and the Karaoke app is running.", askAddress = false)
        prefs.getString("server", null)?.let { saved -> check(saved, myAttempt, remember = false) }
        startDiscovery(myAttempt)
        main.postDelayed({
            if (!connected && myAttempt == attempt) {
                stopDiscovery()
                Log.w(LOG, "laptop not found on the network (fallback: ask for address)")
                showPanel("Can't find your laptop",
                    "Enter its address below. On the laptop, open Songs → 📱 Use your phone to see it.")
            }
        }, resources.getInteger(R.integer.discovery_timeout_ms).toLong())
    }

    private fun startDiscovery(myAttempt: Int) {
        stopDiscovery()
        val manager = getSystemService(Context.NSD_SERVICE) as NsdManager
        nsd = manager
        val listener = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(type: String) {}
            override fun onDiscoveryStopped(type: String) {}
            override fun onServiceLost(info: NsdServiceInfo) {}
            override fun onStartDiscoveryFailed(type: String, code: Int) {
                Log.e(LOG, "discovery failed to start: $code")
            }
            override fun onStopDiscoveryFailed(type: String, code: Int) {
                Log.e(LOG, "discovery failed to stop: $code")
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
                        check("http://$host:${i.port}/", myAttempt, remember = true)
                    }
                })
            }
        }
        discovery = listener
        try {
            manager.discoverServices(getString(R.string.service_type), NsdManager.PROTOCOL_DNS_SD, listener)
        } catch (e: Exception) {
            Log.e(LOG, "discovery error", e)
            discovery = null
        }
    }

    private fun stopDiscovery() {
        val l = discovery ?: return
        discovery = null
        try { nsd?.stopServiceDiscovery(l) } catch (e: Exception) { Log.w(LOG, "stop discovery: ${e.message}") }
    }

    /** Check that a karaoke server answers at base, then open its TV screen. */
    private fun check(base: String, myAttempt: Int, remember: Boolean, onFail: ((String) -> Unit)? = null) {
        val timeout = resources.getInteger(R.integer.connect_timeout_ms)
        thread(name = "check-server") {
            val error = try {
                val c = URL(base + "api/songs").openConnection() as HttpURLConnection
                c.connectTimeout = timeout
                c.readTimeout = timeout
                val code = c.responseCode
                c.disconnect()
                if (code == 200) null else "the laptop answered with error $code"
            } catch (e: Exception) {
                Log.w(LOG, "no karaoke server at $base: ${e.message}")
                e.message ?: e.javaClass.simpleName
            }
            main.post {
                if (myAttempt != attempt || connected) return@post
                if (error == null) open(base, remember) else onFail?.invoke(error)
            }
        }
    }

    private fun open(base: String, remember: Boolean) {
        connected = true
        stopDiscovery()
        if (remember) prefs.edit().putString("server", base).apply()
        Log.i(LOG, "opening $base")
        pageFailed = false
        setStatus("Opening Karaoke", "Connected to ${base.removePrefix("http://").trimEnd('/')}",
            busy = true, askAddress = false)
        web.visibility = View.VISIBLE // loads and draws under the panel; revealPage() fades it in
        web.loadUrl(base + "?tv=1#/")
        web.requestFocus()
    }

    private fun connectManually() {
        var a = address.text.toString().trim().removePrefix("http://").trimEnd('/')
        if (a.isEmpty()) {
            message.text = "Enter the laptop's address first, for example 192.168.0.169:8765."
            address.requestFocus()
            return
        }
        if (!a.contains(':')) a += ":8765"
        val base = "http://$a/"
        val myAttempt = ++attempt
        setStatus("Connecting…", a, busy = true, askAddress = false)
        check(base, myAttempt, remember = true) { err ->
            showPanel("Can't reach the laptop",
                "Nothing answered at $a ($err). Check the address and that the laptop is on.")
        }
    }

    // ---------- remote control keys ----------
    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (!connected) return super.dispatchKeyEvent(event)
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU &&
            event.keyCode == KeyEvent.KEYCODE_BACK) { // Android 12 and older (e.g. Android 9 TVs)
            if (event.action == KeyEvent.ACTION_UP) handleBack()
            return true
        }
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
