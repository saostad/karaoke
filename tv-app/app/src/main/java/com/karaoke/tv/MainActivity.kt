package com.karaoke.tv

import android.Manifest
import android.annotation.SuppressLint
import android.annotation.TargetApi
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.LayerDrawable
import android.graphics.drawable.StateListDrawable
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.Uri
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.text.InputType
import android.text.TextUtils
import android.util.Log
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceResponse
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import android.window.OnBackInvokedDispatcher
import com.karaoke.tv.car.CarSongsActivity
import com.karaoke.tv.car.carStore
import com.karaoke.tv.car.HttpPlaySender
import java.io.File
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.InetAddress
import java.net.NetworkInterface
import java.net.SocketException
import java.net.SocketTimeoutException
import java.net.URL
import java.util.Collections
import java.util.concurrent.Executor
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread
import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject

/**
 * Karaoke for Android TV / Google TV, and for phones and tablets.
 *
 * Finds the Karaoke server on the network by itself, then shows its TV screen (/?tv=1) full
 * screen on a TV, or its song list and remote on a phone. A link shared from another app
 * (YouTube → Share → Karaoke) is sent to the server, which makes the karaoke. Nothing about the server is configured or built in: it is found two ways at once,
 * until one answers (mDNS / DNS-SD, and a UDP broadcast the server answers with its port; see
 * karaoke/discovery.py), and the app goes back to looking when the server goes away. The web
 * page does the library, player and lyrics; this app adds finding the server, the remote's
 * Back and media keys, and a status screen while the server can't be reached.
 */
class MainActivity : Activity() {
    private companion object {
        const val LOG = "KaraokeTV"
        val BLUETOOTH_OUTPUTS = setOf(
            AudioDeviceInfo.TYPE_BLUETOOTH_A2DP, AudioDeviceInfo.TYPE_BLUETOOTH_SCO,
            AudioDeviceInfo.TYPE_BLE_HEADSET, AudioDeviceInfo.TYPE_HEARING_AID,
        )
        val WIRED_OUTPUTS = setOf(
            AudioDeviceInfo.TYPE_WIRED_HEADPHONES, AudioDeviceInfo.TYPE_WIRED_HEADSET, AudioDeviceInfo.TYPE_USB_HEADSET,
        )
        const val SHARED = "shared"
        const val PREF_KNOWN = "known_servers"
        const val PREF_MANUAL = "manual"
        const val PICK_FILES = 1
        const val ASK_NETWORK = 2
        const val ASK_MIC = 3
        const val SAVE_RECORDING = 4
        const val ASK_NOTIFY = 5
        const val PREF_ASKED_NOTIFY = "asked_notify"
    }

    /** The status screen: looking (spinner), still looking (+ Enter the address), the form,
     *  or not allowed to use the network (Android 17+). */
    private enum class Mode { BUSY, HELP, ADDRESS, BLOCKED }
    private val main = Handler(Looper.getMainLooper())
    private lateinit var web: WebView
    /** The TV's home screen, drawn here rather than by the page (TvHome); null on a phone. */
    private var home: TvHome? = null
    private val homeShown get() = home?.view?.visibility == View.VISIBLE
    private lateinit var webContainer: FrameLayout
    private lateinit var panel: FrameLayout
    private lateinit var panelScroll: ScrollView
    private lateinit var content: LinearLayout
    private lateinit var heading: TextView
    private lateinit var message: TextView
    private lateinit var statusPill: LinearLayout
    private lateinit var statusLabel: TextView
    private lateinit var spinner: ProgressBar
    private lateinit var address: EditText
    private lateinit var savedBox: LinearLayout
    private lateinit var savedChips: LinearLayout
    private lateinit var buttons: LinearLayout
    private lateinit var connectBtn: Button
    private lateinit var addressBtn: Button
    private lateinit var allowBtn: Button
    private lateinit var carBtn: Button
    private lateinit var backBtn: Button
    private var mode = Mode.BUSY
    private var nsd: NsdManager? = null
    private var discovery: NsdManager.DiscoveryListener? = null
    private val serviceCallbacks = mutableListOf<Any>() // API 34+ NsdManager.ServiceInfoCallback
    private val pendingResolves = ArrayDeque<NsdServiceInfo>() // serialized API <34 resolves
    private var resolvingLegacy = false
    private var multicastLock: WifiManager.MulticastLock? = null
    private var cm: ConnectivityManager? = null
    private var netCallback: ConnectivityManager.NetworkCallback? = null
    private val lanNetworks = Collections.synchronizedSet(LinkedHashSet<Network>())
    private val vpnNetworks = Collections.synchronizedSet(LinkedHashSet<Network>())
    private var lastKnownProbeMs = 0L
    @Volatile private var connected = false // home server only
    private val phone by lazy { PhoneLibrary(applicationContext) }
    private var browsing = false // the bundled phone player is open while discovery continues
    private var refreshing = false
    private var refreshedAt = 0L
    private var inForeground = false
    private var libraryReady = false
    private var clearPageHistory = false
    private var pageFailed = false // the karaoke page failed to load; keep the panel up
    @Volatile private var attempt = 0 // ignores late answers from an earlier search
    private var askedAgain = false // the user pressed Allow on the status screen
    private var server = "" // the connected server's web address
    private var shared: String? = null // a shared link waiting until the server is found
    private var pickedFiles: ValueCallback<Array<Uri>>? = null // the page's open file chooser
    private var pendingMicRate = 48000
    private var pendingMicEcho = false
    private var pendingBluetooth = false
    private var pendingSaveFile: File? = null
    private val recordingSaver = RecordingSaver()
    private val micRecorder = MicRecorder(
        onStarted = { rate, latencyMs, mic ->
            main.post {
                if (!isDestroyed) web.evaluateJavascript(
                    "window.karaokeMicStarted && window.karaokeMicStarted($rate, $latencyMs, ${JSONObject.quote(mic)})", null)
            }
        },
        onChunk = { sampleIndex, b64 ->
            main.post {
                if (!isDestroyed) web.evaluateJavascript(
                    "window.karaokeMicChunk && window.karaokeMicChunk($sampleIndex, '$b64')", null)
            }
        },
        onStopped = { reason ->
            main.post {
                if (!isDestroyed) web.evaluateJavascript(
                    "window.karaokeMicStopped && window.karaokeMicStopped(${JSONObject.quote(reason)})", null)
            }
        },
        onError = { reason ->
            main.post {
                if (!isDestroyed) {
                    val msg = JSONObject.quote(reason)
                    web.evaluateJavascript(
                        "window.karaokeMicError && window.karaokeMicError($msg)", null)
                }
            }
        },
    )

    private val isTv by lazy { resources.getBoolean(R.bool.is_tv) }
    private val here by lazy { getString(R.string.this_device) }
    private val hereStart by lazy { getString(R.string.this_device_start) }

    private val prefs by lazy { getSharedPreferences("karaoke", Context.MODE_PRIVATE) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (isTv) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else if (Build.VERSION.SDK_INT in Build.VERSION_CODES.R..34) {
            // Draw the connecting screen's violet backdrop edge-to-edge behind the system bars.
            @Suppress("DEPRECATION")
            window.setDecorFitsSystemWindows(false)
        }
        buildUi()
        if (!isTv) PlaybackService.pageMedia = { act ->
            web.evaluateJavascript("window.karaokeMedia && window.karaokeMedia('$act')", null)
        }
        if (!isTv && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.insetsController?.setSystemBarsAppearance(
                0,
                WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                    WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS,
            )
        }
        // Opened again from the recent apps, Android repeats the old share: don't add it twice.
        val again = intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0
        shared = if (savedInstanceState != null) savedInstanceState.getString(SHARED)
            else if (again) null else sharedText(intent)
        prefs.edit().remove("server").apply() // very old versions stored a single non-canonical server
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            // Android 13+: Back arrives as a callback, not as a key event.
            onBackInvokedDispatcher.registerOnBackInvokedCallback(
                OnBackInvokedDispatcher.PRIORITY_DEFAULT) { handleBack() }
        }
        if (!isTv) showPhoneLibrary()
        watchNetworks()
        if (isTv) {
            if (mayUseNetwork()) search() else askForNetwork()
        } else if (shared != null) tell("The link will be sent when your home server connects.")
    }

    override fun onResume() {
        super.onResume()
        if (browsing && libraryReady) scheduleSync()
        if (connected && !isTv) checkHome()
        if (mode == Mode.BLOCKED && mayUseNetwork()) {
            mode = Mode.BUSY
            search() // allowed in the phone's settings
        } else if (!connected && !browsing && mayUseNetwork()) probeKnownServers(attempt, force = true)
    }

    /** Back in the app: the page may play again (it waits for OK or ▶; nothing starts by itself). */
    override fun onStart() {
        super.onStart()
        inForeground = true
        web.onResume()
        if (browsing && libraryReady && mayUseNetwork() && mode != Mode.BLOCKED) search()
        if (connected || browsing) tellPageAway(false) // not a page left under "Lost the Karaoke server"
    }

    /** Left the app (Home, another app, the screen went off): a song that plays goes on, as in a
     *  music player (PlaybackService); else the page pauses and nothing starts until back. */
    override fun onStop() {
        micRecorder.stop()
        tellPageAway(true)
        if (!PlaybackService.active) web.onPause()
        inForeground = false
        if (browsing) {
            main.removeCallbacks(syncPhone)
            ++attempt
            stopDiscovery()
        }
        super.onStop()
    }

    /** window.karaokeAway in karaoke/static/app.js: pause (unless a song plays on in the
     *  background), and start nothing until back. lost: the server is gone, so pause anyway. */
    private fun tellPageAway(away: Boolean, lost: Boolean = false) =
        web.evaluateJavascript("window.karaokeAway && window.karaokeAway($away, $lost)", null)

    // Android 17 and newer ask the user before an app may reach devices on the local network.
    private fun mayUseNetwork() = Build.VERSION.SDK_INT < 37 ||
        checkSelfPermission(Manifest.permission.ACCESS_LOCAL_NETWORK) == PackageManager.PERMISSION_GRANTED

    private fun askForNetwork() {
        if (Build.VERSION.SDK_INT < 37) return
        if (!browsing) showPanel("Allow Karaoke to find your computer",
            "Choose Allow, so $here can reach the Karaoke server on your network.")
        requestPermissions(arrayOf(Manifest.permission.ACCESS_LOCAL_NETWORK), ASK_NETWORK)
    }

    /** Android 13+: the song's notification (its ❚❚ ▶ ⏭) needs leave, asked once. Without it the
     *  song still plays on with the screen off. */
    private fun askToNotify() {
        if (Build.VERSION.SDK_INT < 33 || prefs.getBoolean(PREF_ASKED_NOTIFY, false) ||
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) return
        prefs.edit().putBoolean(PREF_ASKED_NOTIFY, true).apply()
        requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), ASK_NOTIFY)
    }

    override fun onRequestPermissionsResult(code: Int, permissions: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(code, permissions, results)
        if (code == ASK_MIC) {
            if (results.firstOrNull() == PackageManager.PERMISSION_GRANTED) {
                beginRecording(pendingMicRate, pendingMicEcho, pendingBluetooth)
            } else {
                Log.w(LOG, "microphone permission denied")
                if (!shouldShowRequestPermissionRationale(Manifest.permission.RECORD_AUDIO)) {
                    tell("Allow Microphone in Karaoke's app settings to record your singing.")
                }
                web.evaluateJavascript(
                    "window.karaokeMicError && window.karaokeMicError('denied')", null)
            }
            return
        }
        if (code != ASK_NETWORK) return
        if (mayUseNetwork()) { mode = Mode.BUSY; search(); return }
        Log.e(LOG, "not allowed to use the local network")
        if (browsing) mode = Mode.BLOCKED
        else showPanel("Karaoke can't reach your computer",
            "Karaoke needs the Nearby devices permission to reach the Karaoke server on your " +
                "network. Nothing else on $here is used.", Mode.BLOCKED)
        if (askedAgain && Build.VERSION.SDK_INT >= 37 &&
            !shouldShowRequestPermissionRationale(Manifest.permission.ACCESS_LOCAL_NETWORK)) {
            tell("Open Permissions, then allow Nearby devices.")
            startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
        }
        askedAgain = false
    }

    /** Ask again. After two refusals Android answers no by itself: only its settings help then. */
    private fun allowNetwork() {
        askedAgain = true
        askForNetwork()
    }

    /** Shared while the app was already open. */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        shared = sharedText(intent) ?: return
        if (connected) openPage() // otherwise as soon as the server is found
        else if (browsing) tell("The link will be sent when your home server connects.")
        else if (mode == Mode.BUSY) message.text = waitingText()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putString(SHARED, shared)
    }

    /** What another app shared: YouTube puts the link in the text, some apps in the subject. */
    private fun sharedText(intent: Intent): String? {
        if (intent.action != Intent.ACTION_SEND) return null
        return listOfNotNull(intent.getStringExtra(Intent.EXTRA_TEXT), intent.getStringExtra(Intent.EXTRA_SUBJECT))
            .joinToString(" ").trim().ifEmpty { "-" } // "-": the page says there was no link in it
    }

    /** Back: the page closes its control bar / returns to the list first. */
    private fun handleBack() {
        if (browsing && panel.visibility == View.VISIBLE) { hidePhonePanel(); return }
        if (!connected && !browsing) {
            if (mode == Mode.ADDRESS) showHelp() else finish()
            return
        }
        if (homeShown) {
            if (home?.back() != true) finish()
            return
        }
        web.evaluateJavascript("window.karaokeBack ? window.karaokeBack() : false") { handled ->
            if (handled != "true") {
                if (web.canGoBack()) web.goBack() else finish()
            }
        }
    }

    override fun onDestroy() {
        if (!isTv) {
            PlaybackService.pageMedia = null
            PlaybackService.stop() // the page and its song are gone
        }
        micRecorder.stop()
        recordingSaver.cleanup(cacheDir)
        pendingSaveFile?.delete()
        pendingSaveFile = null
        ++attempt
        main.removeCallbacks(syncPhone)
        unwatchNetworks()
        stopDiscovery()
        home?.stop()
        web.destroy()
        super.onDestroy()
    }

    /** Watch Wi-Fi, Ethernet, cellular and VPN (Tailscale) changes so we reconnect automatically. */
    private fun watchNetworks() {
        val mgr = getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
        cm = mgr
        val req = NetworkRequest.Builder()
            .removeCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
            .build()
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                val caps = try { mgr.getNetworkCapabilities(network) } catch (_: Exception) { null }
                if (caps != null) recordNetworkCaps(network, caps)
                onNetworkChanged()
            }

            override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
                val lan = network in lanNetworks
                val vpn = network in vpnNetworks
                recordNetworkCaps(network, caps)
                // Signal strength changes alone should not trigger another sync on mobile data.
                if (lan != (network in lanNetworks) || vpn != (network in vpnNetworks)) onNetworkChanged()
            }

            override fun onLost(network: Network) {
                lanNetworks.remove(network)
                vpnNetworks.remove(network)
                main.post {
                    if (isDestroyed) return@post
                    updateSearchPillText()
                    if (inForeground && connected && !isTv) checkHome()
                    if (inForeground && browsing && libraryReady) scheduleSync()
                }
            }
        }
        try {
            mgr.registerNetworkCallback(req, cb)
            netCallback = cb
        } catch (e: Exception) {
            Log.w(LOG, "could not watch network changes: ${e.message}")
        }
    }

    private fun recordNetworkCaps(network: Network, caps: NetworkCapabilities) {
        val isVpn = caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
        if (isVpn) {
            vpnNetworks.add(network)
            lanNetworks.remove(network)
        } else {
            vpnNetworks.remove(network)
            val isLan = caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
                caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
            if (isLan) lanNetworks.add(network) else lanNetworks.remove(network)
        }
    }

    private fun checkHome() {
        web.evaluateJavascript("window.karaokeCheckHome?.()", null)
    }

    private fun onNetworkChanged() {
        main.post {
            if (isDestroyed) return@post
            updateSearchPillText()
            if (browsing && (!inForeground || !libraryReady)) return@post
            if (browsing) scheduleSync()
            if (!connected && mayUseNetwork()) {
                probeKnownServers(attempt)
                if (discovery == null && lanNetworks.isNotEmpty()) startDiscovery(attempt)
            }
        }
    }

    private fun unwatchNetworks() {
        val cb = netCallback ?: return
        netCallback = null
        try { cm?.unregisterNetworkCallback(cb) } catch (_: Exception) {}
        lanNetworks.clear()
        vpnNetworks.clear()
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
            // Given the focus back (from the TV's home screen), the page keeps its own: not the
            // first button of the page, as WebView does by itself.
            if (isTv) settings.setNeedInitialFocus(false)
            setBackgroundColor(color(R.color.bg))
            addJavascriptInterface(PageBridge(), "KaraokeTV")
            if (isTv) addJavascriptInterface(HomeBridge(), "KaraokeHome")
            webChromeClient = object : WebChromeClient() { // also shows the page's "are you sure?" boxes
                override fun onShowFileChooser(v: WebView, callback: ValueCallback<Array<Uri>>,
                                               params: FileChooserParams): Boolean {
                    pickedFiles?.onReceiveValue(null)
                    pickedFiles = callback
                    val pick = Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE)
                        .setType("*/*").putExtra(Intent.EXTRA_MIME_TYPES, arrayOf("audio/*", "video/*"))
                        .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                    return try {
                        @Suppress("DEPRECATION") // the replacement needs the AndroidX libraries
                        startActivityForResult(pick, PICK_FILES)
                        true
                    } catch (e: ActivityNotFoundException) {
                        Log.e(LOG, "no app to pick files with", e)
                        tell("There is no app on $here to choose files with.")
                        pickedFiles = null
                        false
                    }
                }
            }
            setDownloadListener { url, _, _, _, _ -> // an exported lyrics file: the browser saves it
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                } catch (e: ActivityNotFoundException) {
                    Log.e(LOG, "no app to download with", e)
                    tell("There is no browser on $here to save the file with.")
                }
            }
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(v: WebView, req: WebResourceRequest): Boolean {
                    val uri = req.url
                    if (isTv || !req.isForMainFrame || !req.hasGesture() || uri.scheme != "https" ||
                        (uri.path != "/voice" && uri.host != "t.me")) return false
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, uri))
                    } catch (e: ActivityNotFoundException) {
                        Log.e(LOG, "No browser for listener messages", e)
                        tell("Install a browser to open the voice inbox.")
                    }
                    return true
                }

                override fun shouldInterceptRequest(v: WebView, req: WebResourceRequest): WebResourceResponse? =
                    if (isTv || req.url.host != "karaoke.invalid") null else phone.intercept(req.url)

                override fun onReceivedError(v: WebView, req: WebResourceRequest, err: WebResourceError) {
                    if (!req.isForMainFrame || browsing) return
                    pageFailed = true
                    Log.e(LOG, "page failed: ${err.errorCode} ${err.description} url=${req.url}")
                    search(lost = true)
                }

                // The system's browser engine stopped, usually because the TV ran out of memory.
                // Not handled, Android closes the whole app. Start over at the song list.
                @TargetApi(Build.VERSION_CODES.O)
                override fun onRenderProcessGone(v: WebView, detail: RenderProcessGoneDetail): Boolean {
                    Log.e(LOG, "page stopped: crashed=${detail.didCrash()} url=${v.url}")
                    tell("The song stopped because $here ran out of memory. Please start it again.")
                    (v.parent as? ViewGroup)?.removeView(v)
                    recreate()
                    return true
                }

                override fun onPageFinished(v: WebView, url: String) {
                    if (clearPageHistory && url == v.url) {
                        clearPageHistory = false
                        v.clearHistory() // Back must never return to a dead server or the startup shell
                    }
                    if (browsing && !libraryReady && url.startsWith(PhoneLibrary.ORIGIN + "/")) {
                        libraryReady = true
                        if (inForeground) {
                            scheduleSync()
                            if (mayUseNetwork()) search()
                            else if (mode != Mode.BLOCKED) askForNetwork()
                        }
                    }
                    if (connected && !pageFailed && panel.visibility == View.VISIBLE &&
                        !url.startsWith(PhoneLibrary.ORIGIN)) revealPage()
                }
            }
            visibility = View.INVISIBLE
        }

        val logoSize = dp(if (isTv) 104 else 88)
        val logo = ImageView(this).apply { setImageResource(R.drawable.logo) }
        val eyebrow = TextView(this).apply {
            text = getString(R.string.app_name)
            isAllCaps = true
            textSize = if (isTv) 14f else 12.5f
            letterSpacing = 0.26f
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
            setTextColor(color(R.color.gold))
        }
        heading = TextView(this).apply {
            textSize = if (isTv) 34f else 24f
            typeface = Typeface.create("sans-serif", Typeface.BOLD)
            setTextColor(color(R.color.text))
            setLineSpacing(0f, 1.15f)
            gravity = Gravity.CENTER
        }
        message = TextView(this).apply {
            textSize = if (isTv) 18f else 15f
            setTextColor(color(R.color.muted))
            setLineSpacing(0f, 1.38f)
            gravity = Gravity.CENTER
        }
        spinner = ProgressBar(this).apply {
            isIndeterminate = true
            indeterminateTintList = ColorStateList.valueOf(color(R.color.gold))
        }
        statusLabel = TextView(this).apply {
            textSize = if (isTv) 15f else 13.5f
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            setTextColor(color(R.color.text))
            maxLines = 1
            ellipsize = TextUtils.TruncateAt.END
        }
        statusPill = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = rounded(color(R.color.pill_bg), dp(22), color(R.color.pill_line), dp(1))
            setPadding(dp(16), dp(9), dp(18), dp(9))
            addView(spinner, LinearLayout.LayoutParams(dp(18), dp(18)))
            addView(statusLabel, wrap().apply { marginStart = dp(10) })
        }
        address = EditText(this).apply {
            textSize = if (isTv) 20f else 17f
            setTextColor(color(R.color.text))
            setHintTextColor(color(R.color.faint))
            hint = if (isTv) "192.168.1.10:8765 or Tailscale IP" else "192.168.1.10 or 100.x.y.z"
            inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_URI or
                InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            setSingleLine()
            ellipsize = TextUtils.TruncateAt.END
            gravity = Gravity.CENTER
            imeOptions = EditorInfo.IME_ACTION_GO
            setOnEditorActionListener { _, _, _ -> connectManually(); true }
            setPadding(dp(20), dp(15), dp(20), dp(15))
            background = StateListDrawable().apply {
                addState(intArrayOf(android.R.attr.state_focused),
                    rounded(color(R.color.glass), dp(16), color(R.color.gold), dp(2)))
                addState(intArrayOf(), rounded(color(R.color.glass), dp(16), color(R.color.glass_line), dp(1)))
            }
        }
        savedChips = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            clipChildren = false
        }
        val savedTitle = TextView(this).apply {
            text = "Saved servers"
            textSize = 12f
            isAllCaps = true
            letterSpacing = 0.14f
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            setTextColor(color(R.color.faint))
            gravity = Gravity.CENTER
        }
        savedBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            clipChildren = false
            addView(savedTitle, wrap().apply { bottomMargin = dp(8) })
            addView(savedChips, LinearLayout.LayoutParams(-1, -2))
            visibility = View.GONE
        }

        connectBtn = pill("Connect", primary = true) { connectManually() }
        addressBtn = pill("Enter server address", primary = true) { showAddressForm() }
        allowBtn = pill("Allow", primary = true) { allowNetwork() }
        // Away from home there is no server, but the songs kept for the car are on the phone.
        carBtn = pill(getString(R.string.car_songs), primary = false) { CarSongsActivity.open(this, null) }
        backBtn = pill("Back", primary = false) { if (browsing) hidePhonePanel() else showHelp() }

        fun btnParams(secondary: Boolean = false): LinearLayout.LayoutParams = if (isTv) {
            LinearLayout.LayoutParams(-2, -2).apply {
                if (secondary) marginStart = dp(16)
            }
        } else {
            LinearLayout.LayoutParams(-1, -2).apply {
                if (secondary) topMargin = dp(12)
            }
        }

        buttons = LinearLayout(this).apply {
            orientation = if (isTv) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            clipChildren = false // a focused button grows a little past the row
            clipToPadding = false
            addView(connectBtn, btnParams())
            addView(addressBtn, btnParams())
            addView(allowBtn, btnParams())
            addView(carBtn, btnParams(secondary = true))
            addView(backBtn, btnParams(secondary = true))
        }

        val colWidth = dp(fitting(if (isTv) 760 else 360))
        val formWidth = if (isTv) dp(fitting(520)) else -1
        content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            clipChildren = false
            clipToPadding = false
            addView(logo, LinearLayout.LayoutParams(logoSize, logoSize))
            addView(eyebrow, wrap().apply { topMargin = dp(if (isTv) 28 else 20) })
            addView(heading, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(8) })
            addView(message, LinearLayout.LayoutParams(if (isTv) dp(fitting(620)) else -1, -2).apply {
                topMargin = dp(10)
            })
            addView(statusPill, wrap().apply { topMargin = dp(24) })
            addView(address, LinearLayout.LayoutParams(formWidth, -2).apply { topMargin = dp(24) })
            addView(savedBox, LinearLayout.LayoutParams(formWidth, -2).apply { topMargin = dp(16) })
            addView(buttons, LinearLayout.LayoutParams(if (isTv) -2 else -1, -2).apply {
                topMargin = dp(24)
            })
        }

        val scrollInner = FrameLayout(this).apply {
            clipChildren = false
            clipToPadding = false
            addView(content, FrameLayout.LayoutParams(colWidth, -2, Gravity.CENTER))
        }
        panelScroll = ScrollView(this).apply {
            isFillViewport = true
            isVerticalScrollBarEnabled = false
            overScrollMode = View.OVER_SCROLL_NEVER
            clipToPadding = false
            clipChildren = false
            val pad = dp(if (isTv) 36 else 24)
            setPadding(pad, pad, pad, pad)
            addView(scrollInner, FrameLayout.LayoutParams(-1, -2))
        }
        panel = FrameLayout(this).apply {
            background = backdrop()
            clipChildren = false
            addView(panelScroll, FrameLayout.LayoutParams(-1, -1))
        }
        webContainer = FrameLayout(this).apply { // on the window's colour: nothing drawn twice
            addView(web, FrameLayout.LayoutParams(-1, -1))
        }
        if (isTv) home = TvHome(this, homeActions).apply { view.visibility = View.GONE }
        setContentView(FrameLayout(this).apply {
            addView(webContainer, FrameLayout.LayoutParams(-1, -1))
            home?.let { addView(it.view, FrameLayout.LayoutParams(-1, -1)) }
            addView(panel, FrameLayout.LayoutParams(-1, -1))
            if (!isTv && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                // Keep the violet panel full-bleed behind system bars; inset only the WebView
                // and the panel's scrollable content so there is no black strip at the top.
                setOnApplyWindowInsetsListener { _, insets ->
                    val i = insets.getInsets(WindowInsets.Type.systemBars() or
                        WindowInsets.Type.displayCutout() or WindowInsets.Type.ime())
                    webContainer.setPadding(i.left, i.top, i.right, i.bottom)
                    val pad = dp(24)
                    panelScroll.setPadding(i.left + pad, i.top + pad, i.right + pad, i.bottom + pad)
                    WindowInsets.CONSUMED
                }
            }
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

    /** Rounded pill button: gold primary on phones, crisp glassy secondary, TV focus highlight. */
    private fun pill(label: String, primary: Boolean, onClick: () -> Unit) = Button(this).apply {
        text = label
        isAllCaps = false
        textSize = if (isTv) 18f else 16f
        maxLines = 1
        ellipsize = TextUtils.TruncateAt.END
        typeface = Typeface.create("sans-serif-medium", if (primary && !isTv) Typeface.BOLD else Typeface.NORMAL)
        stateListAnimator = null
        val radius = dp(26)
        minWidth = dp(if (isTv) 180 else 0)
        minimumWidth = minWidth
        minHeight = dp(52)
        minimumHeight = minHeight
        setPadding(dp(24), dp(13), dp(24), dp(13))
        if (primary && !isTv) {
            background = StateListDrawable().apply {
                addState(intArrayOf(android.R.attr.state_pressed), rounded(color(R.color.gold_pressed), radius))
                addState(intArrayOf(android.R.attr.state_focused), rounded(color(R.color.text), radius))
                addState(intArrayOf(), rounded(color(R.color.gold), radius))
            }
            setTextColor(color(R.color.on_light))
        } else {
            background = StateListDrawable().apply {
                addState(intArrayOf(android.R.attr.state_focused), rounded(color(R.color.text), radius))
                addState(intArrayOf(android.R.attr.state_pressed),
                    rounded(color(R.color.glass_pressed), radius, color(R.color.glass_line), dp(1)))
                addState(intArrayOf(), rounded(color(R.color.glass), radius, color(R.color.glass_line), dp(1)))
            }
            setTextColor(ColorStateList(
                arrayOf(intArrayOf(android.R.attr.state_focused), intArrayOf()),
                intArrayOf(color(R.color.on_light), color(R.color.text))))
        }
        if (isTv) {
            setOnFocusChangeListener { v, focused ->
                val s = if (focused) 1.07f else 1f
                v.animate().scaleX(s).scaleY(s).setDuration(160).start()
            }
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
    /** A width in dp that fits the screen, upright too. */
    private fun fitting(width: Int) = minOf(width, resources.configuration.smallestScreenWidthDp - 48)
    private fun tell(text: String) = Toast.makeText(this, text, Toast.LENGTH_LONG).show()
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun updateSearchPillText(override: String? = null) {
        if (!::statusLabel.isInitialized) return
        if (override != null) {
            statusLabel.text = override
            return
        }
        val hasTailscale = vpnNetworks.isNotEmpty() || knownServers().any { ServerAddresses.isTailscale(it) }
        statusLabel.text = when {
            hasTailscale -> "Searching Wi-Fi & Tailscale…"
            else -> "Searching home Wi-Fi…"
        }
    }

    private fun rebuildSavedChips() {
        savedChips.removeAllViews()
        val saved = knownServers().take(3)
        savedBox.visibility = if (mode == Mode.ADDRESS && saved.isNotEmpty()) View.VISIBLE else View.GONE
        for ((index, url) in saved.withIndex()) {
            val chip = Button(this).apply {
                text = ServerAddresses.labelFor(url)
                isAllCaps = false
                textSize = 14f
                maxLines = 1
                ellipsize = TextUtils.TruncateAt.END
                typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
                stateListAnimator = null
                minHeight = dp(42)
                minimumHeight = dp(42)
                setPadding(dp(18), dp(8), dp(18), dp(8))
                setTextColor(color(R.color.text))
                background = StateListDrawable().apply {
                    addState(intArrayOf(android.R.attr.state_focused),
                        rounded(color(R.color.glass_pressed), dp(14), color(R.color.gold), dp(1)))
                    addState(intArrayOf(android.R.attr.state_pressed),
                        rounded(color(R.color.glass_pressed), dp(14), color(R.color.glass_line), dp(1)))
                    addState(intArrayOf(),
                        rounded(color(R.color.pill_bg), dp(14), color(R.color.pill_line), dp(1)))
                }
                setOnClickListener {
                    address.setText(ServerAddresses.displayAddress(url))
                    connectManually()
                }
            }
            savedChips.addView(chip, LinearLayout.LayoutParams(-1, -2).apply {
                if (index > 0) topMargin = dp(8)
            })
        }
    }

    /** Update the panel. The search goes on in every mode until the server is found. */
    private fun setStatus(title: String, text: String, newMode: Mode, pillText: String? = null) {
        mode = newMode
        heading.text = title
        message.text = text
        val showSpinner = newMode == Mode.BUSY || newMode == Mode.HELP
        statusPill.visibility = if (showSpinner) View.VISIBLE else View.GONE
        if (showSpinner) updateSearchPillText(pillText)
        allowBtn.visibility = if (newMode == Mode.BLOCKED) View.VISIBLE else View.GONE
        address.visibility = if (newMode == Mode.ADDRESS) View.VISIBLE else View.GONE
        connectBtn.visibility = if (newMode == Mode.ADDRESS) View.VISIBLE else View.GONE
        addressBtn.visibility = if (newMode == Mode.HELP) View.VISIBLE else View.GONE
        carBtn.visibility = if (newMode == Mode.HELP && !isTv) View.VISIBLE else View.GONE
        backBtn.visibility = if (newMode == Mode.ADDRESS && !isTv) View.VISIBLE else View.GONE
        buttons.visibility = if (newMode == Mode.BUSY) View.GONE else View.VISIBLE
        rebuildSavedChips()
        when (newMode) {
            Mode.HELP -> if (isTv) addressBtn.requestFocus()
            Mode.ADDRESS -> address.requestFocus()
            Mode.BLOCKED -> allowBtn.requestFocus()
            Mode.BUSY -> {}
        }
    }

    private fun showPanel(title: String, text: String, newMode: Mode = Mode.BUSY, pillText: String? = null) {
        connected = false
        panel.animate().cancel()
        panel.alpha = 1f
        panel.visibility = View.VISIBLE
        web.visibility = View.INVISIBLE
        setStatus(title, text, newMode, pillText)
    }

    /** Still looking after a while: say what to check, and offer typing the address. */
    private fun showHelp() {
        val hint = if (isTv) {
            "Start Karaoke on your computer (menu bar on Mac, next to the clock on Windows, or " +
                "in the tray on Linux). Make sure the computer and $here are on the same Wi-Fi."
        } else {
            "Make sure Karaoke is running on your computer. On home Wi-Fi it connects by itself; " +
                "over Tailscale, enter your computer's Tailscale address once and $here will " +
                "reconnect automatically on both networks."
        }
        setStatus("Still looking for Karaoke",
            hint + if (shared != null) " Your shared link will be sent once connected." else "",
            Mode.HELP)
    }

    /** Enter a Wi-Fi or Tailscale address directly (remembered alongside auto-discovered ones). */
    private fun showAddressForm() {
        if (address.text.isNullOrBlank()) {
            val prefill = prefs.getString(PREF_MANUAL, null)?.takeIf { it.isNotBlank() }
                ?: knownServers().firstOrNull()?.let { ServerAddresses.displayAddress(it) }
                ?: ""
            address.setText(prefill)
            address.setSelection(address.text.length)
        }
        setStatus("Enter server address",
            "On your computer, open Karaoke's menu → Connect a phone or TV, and enter its " +
                "Wi-Fi or Tailscale address. Port ${ServerAddresses.DEFAULT_PORT} is used if omitted.",
            Mode.ADDRESS)
    }

    private fun hidePhonePanel() {
        panel.animate().cancel()
        panel.visibility = View.GONE
        web.visibility = View.VISIBLE
        web.requestFocus()
        (getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager)
            .hideSoftInputFromWindow(address.windowToken, 0)
    }

    private fun showPhoneLibrary() {
        connected = false
        browsing = true
        libraryReady = false
        mode = Mode.BUSY
        hidePhonePanel()
        clearPageHistory = true
        web.loadUrl(PhoneLibrary.ORIGIN + "/#/")
    }

    private val syncPhone = Runnable { refreshLibrary() }

    private fun scheduleSync() {
        main.removeCallbacks(syncPhone)
        // Give the home server a head start. A fast LAN connection avoids a web request entirely.
        main.postDelayed(syncPhone, 500L)
    }

    private fun refreshLibrary() {
        if (!browsing || !inForeground || refreshing || isDestroyed) return
        val now = SystemClock.elapsedRealtime()
        if (refreshedAt != 0L && now - refreshedAt < 5000L) {
            main.postDelayed(syncPhone, 5000L - (now - refreshedAt))
            return
        }
        refreshing = true
        refreshedAt = now
        thread(name = "phone-catalog", isDaemon = true) {
            val (source, changed) = try { phone.refresh() } catch (e: Exception) {
                Log.w(LOG, "Keeping the saved library: ${e.message}")
                "Offline" to false
            }
            main.post {
                refreshing = false
                if (!isDestroyed && browsing) {
                    web.evaluateJavascript("window.karaokeLibraryUpdated?.('$source', $changed)", null)
                    main.removeCallbacks(syncPhone)
                    main.postDelayed(syncPhone, if (source == "Web") 120000L else 20000L)
                }
            }
        }
    }

    /** The karaoke page has loaded under the panel: fade the panel away. */
    private fun revealPage() {
        if (!homeShown) web.requestFocus()
        panel.animate().alpha(0f).setDuration(resources.getInteger(R.integer.reveal_fade_ms).toLong())
            .withEndAction { panel.visibility = View.GONE } // not run if cancelled by showPanel
            .start()
    }

    /** The TV's home screen asks the page (window.karaokeHome in karaoke/static/app.js). */
    private val homeActions = object : TvHome.Actions {
        override fun play(song: TvHome.Song) {
            val order = org.json.JSONArray(home?.playOrder(song).orEmpty())
            page("play(${JSONObject.quote(song.id)}, ${JSONObject.quote(song.playlist)}, $order)")
        }
        override fun radio() = page("radio()")
        override fun mix(kind: String) = page("mix(${JSONObject.quote(kind)})")
        override fun resumePlayer() = page("resumePlayer()")
        override fun share(song: TvHome.Song) = page("share(${JSONObject.quote(song.id)})")
        override fun find() = page("find()")
        override fun filter() = page("filter()")
        override fun add() = page("add()")
        override fun playlist(song: TvHome.Song, playlist: String, add: Boolean) =
            page("playlist(${JSONObject.quote(song.id)}, ${JSONObject.quote(playlist)}, $add)")
        override fun newPlaylist(song: TvHome.Song) = page("newPlaylist(${JSONObject.quote(song.id)})")
        override fun remove(song: TvHome.Song) = page("remove(${JSONObject.quote(song.id)})")
        private fun page(call: String) = web.evaluateJavascript("window.karaokeHome && window.karaokeHome.$call", null)
    }

    /** The home screen instead of the page (the page is still there, under it, unseen). */
    private fun showHome(focus: String) {
        val h = home ?: return
        h.server = server
        h.focus(focus)
        // Older servers already keep recent plays in this TV's WebView but omit them from home().
        if (h.needsRecent) {
            val origin = server
            web.evaluateJavascript("JSON.parse(localStorage.getItem('karaoke.recent') || '[]').slice(0,20)") { data ->
                if (server != origin || !homeShown || data == null) return@evaluateJavascript
                val ids = try { JSONArray(data) } catch (_: JSONException) { return@evaluateJavascript }
                h.setRecent(List(ids.length()) { ids.optString(it) })
            }
        }
        if (!homeShown) {
            h.view.visibility = View.VISIBLE
            h.start()
        }
        // Keep WebView foregrounded below opaque shelves while a song is playing.
        web.visibility = if (h.browsingPlayer) View.VISIBLE else View.INVISIBLE
        web.clearFocus()
    }

    /** The page instead of the home screen: a song, Search, Filter, Add a new song. */
    private fun showWeb() {
        val h = home ?: return
        if (!homeShown) return
        web.visibility = View.VISIBLE
        web.requestFocus()
        h.view.visibility = View.GONE
        h.stop()
    }

    /** The page's TV home screen hands its drawing to this app (karaoke/static/app.js,
     *  viewTvLibrary): what is on it, and when it shows. Only on a TV. */
    private inner class HomeBridge {
        @JavascriptInterface
        fun home(json: String) {
            main.post {
                val h = home ?: return@post
                h.server = server
                try { h.setData(json) } catch (e: JSONException) { Log.e(LOG, "the page sent a home screen this app can't read", e) }
            }
        }

        /** focus: a song's id, ":first", ":add", ":find", ":filter", or "" (where it was). */
        @JavascriptInterface
        fun showHome(focus: String) { main.post { if (connected) this@MainActivity.showHome(focus) } }

        @JavascriptInterface
        fun showWeb() { main.post { this@MainActivity.showWeb() } }

        @JavascriptInterface
        fun mini(title: String) { main.post { if (connected) home?.mini(title) } }

        /** What the quick menu's choice did (a song deleted, a new playlist). */
        @JavascriptInterface
        fun toast(text: String) { main.post { Toast.makeText(this@MainActivity, text, Toast.LENGTH_LONG).show() } }
    }

    /** What the page tells this app (window.KaraokeTV in karaoke/static/app.js). */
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

        @JavascriptInterface
        fun rememberSongs(json: String) {
            if (!isTv && connected && json.length < 4_000_000) {
                try { phone.remember(json) } catch (e: Exception) { Log.w(LOG, "Saving library: ${e.message}") }
            }
        }

        @JavascriptInterface
        fun phoneServer() {
            main.post {
                if (!browsing || isDestroyed) return@post
                if (!mayUseNetwork()) { allowNetwork(); return@post }
                panel.alpha = 1f
                panel.visibility = View.VISIBLE
                showAddressForm()
                probeKnownServers(attempt, force = true)
            }
        }

        /** The web player's address, for links to its songs ("": not known yet). */
        @JavascriptInterface
        fun webSite(): String = carStore(applicationContext).site

        /** Share a song: Android's own sheet (copy, WhatsApp, messages…), without Karaoke in it. */
        @JavascriptInterface
        fun share(title: String, text: String) {
            if (isTv || text.length > 4_000) return
            main.post {
                val send = Intent(Intent.ACTION_SEND).setType("text/plain")
                    .putExtra(Intent.EXTRA_TITLE, title).putExtra(Intent.EXTRA_SUBJECT, title)
                    .putExtra(Intent.EXTRA_TEXT, text)
                try {
                    startActivity(Intent.createChooser(send, null)
                        .putExtra(Intent.EXTRA_EXCLUDE_COMPONENTS, arrayOf(componentName)))
                } catch (e: ActivityNotFoundException) {
                    Log.e(LOG, "Sharing a song", e)
                    Toast.makeText(this@MainActivity, R.string.share_failed, Toast.LENGTH_LONG).show()
                }
            }
        }

        @JavascriptInterface
        fun webPlayed(id: String) {
            if (isTv || !Regex("[a-zA-Z0-9_]{1,64}").matches(id)) return
            thread(name = "phone-play", isDaemon = true) {
                try {
                    val site = carStore(applicationContext).site
                    if (site.isNotBlank()) HttpPlaySender(5000, 10000, "Karaoke-Android", "web")
                        .send(site, id, System.currentTimeMillis())
                } catch (e: Exception) { Log.w(LOG, "Couldn't count the play: ${e.message}") }
            }
        }

        /** Keep private playlist names and IDs on this phone, outside the public catalogue. */
        @JavascriptInterface
        fun carPlaylists(json: String) {
            if (!isTv && json.length <= 1_000_000) {
                getSharedPreferences("car", MODE_PRIVATE).edit().putString("playlists", json).apply()
            }
        }

        /** Songs for the car (Android Auto): the page's button, with the web player's address. */
        @JavascriptInterface
        fun carSongs(site: String) {
            main.post { CarSongsActivity.open(this@MainActivity, site) }
        }

        /** A song plays on this device: don't let its screen go dark. */
        @JavascriptInterface
        fun keepAwake(on: Boolean) {
            if (!isTv) main.post { web.keepScreenOn = on }
        }

        /** What the page plays (title ""): the song left, not for the next one. With the screen
         *  off or another app in front, PlaybackService keeps it playing and shows its buttons. */
        @JavascriptInterface
        fun playing(on: Boolean, title: String, artist: String, durationMs: Long, positionMs: Long) {
            if (isTv) return
            main.post {
                if (title.isEmpty()) { PlaybackService.stop(); return@post }
                if (on) askToNotify()
                PlaybackService.update(this@MainActivity,
                    PlaybackService.NowPlaying(on, title, artist, durationMs, positionMs))
            }
        }

        /** Native microphone recording on the phone (plain-HTTP WebView withholds getUserMedia). */
        @JavascriptInterface
        fun startRecording(sampleRate: Int, echoCancel: Boolean) {
            startRecordingWithMic(sampleRate, echoCancel, soundOutputNow() == "bluetooth")
        }

        @JavascriptInterface
        fun startRecordingWithMic(sampleRate: Int, echoCancel: Boolean, bluetooth: Boolean) {
            if (isTv) return
            main.post { beginRecording(sampleRate, echoCancel, bluetooth) }
        }

        /**
         * What the phone plays through: "bluetooth" or "wired" (headphones: the microphone
         * doesn't hear the music, so recording needs no choice), else "speaker".
         */
        @JavascriptInterface
        fun soundOutput(): String = soundOutputNow()

        @JavascriptInterface
        fun stopRecording() {
            micRecorder.stop()
        }

        @JavascriptInterface
        fun beginSaveRecording(filename: String): String = try {
            recordingSaver.begin(cacheDir, filename)
        } catch (e: Exception) {
            Log.e(LOG, "beginSaveRecording failed", e)
            ""
        }

        @JavascriptInterface
        fun writeRecordingChunk(id: String, base64: String): Boolean = try {
            recordingSaver.writeBase64(id, base64)
            true
        } catch (e: Exception) {
            Log.e(LOG, "writeRecordingChunk failed", e)
            recordingSaver.cancel(id)
            false
        }

        @JavascriptInterface
        fun finishSaveRecording(id: String): String = try {
            val (wav, wavName) = recordingSaver.finishToFile(id)
            val (tempFile, safeName) = recordingSaver.shrink(wav, wavName)
            if (recordingSaver.saveToDownloads(this@MainActivity, tempFile, safeName)) {
                "ok"
            } else {
                main.post { promptSaveRecording(tempFile, safeName) }
                "picking"
            }
        } catch (e: Exception) {
            Log.e(LOG, "finishSaveRecording failed", e)
            recordingSaver.cancel(id)
            "error:${e.message ?: "Could not save the recording"}"
        }

        @JavascriptInterface
        fun cancelSaveRecording(id: String) {
            recordingSaver.cancel(id)
        }
    }

    private fun soundOutputNow(): String {
        val audio = getSystemService(AudioManager::class.java) ?: return "speaker"
        // A paired car or headset can still be connected when the user has
        // switched music back to the handset. Follow the media route if known.
        val media = if (Build.VERSION.SDK_INT >= 33) {
            audio.getAudioDevicesForAttributes(AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
        } else emptyList()
        val types = media.ifEmpty { audio.getDevices(AudioManager.GET_DEVICES_OUTPUTS).toList() }.map { it.type }
        return when {
            types.any { it in BLUETOOTH_OUTPUTS } -> "bluetooth"
            types.any { it in WIRED_OUTPUTS } -> "wired"
            else -> "speaker"
        }
    }

    private fun beginRecording(sampleRate: Int, echoCancel: Boolean, bluetooth: Boolean) {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            micRecorder.start(getSystemService(AudioManager::class.java)!!, sampleRate, echoCancel, bluetooth)
        } else {
            pendingMicRate = sampleRate
            pendingMicEcho = echoCancel
            pendingBluetooth = bluetooth
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), ASK_MIC)
        }
    }

    private fun promptSaveRecording(tempFile: File, filename: String) {
        pendingSaveFile?.delete()
        pendingSaveFile = tempFile
        val intent = Intent(Intent.ACTION_CREATE_DOCUMENT)
            .addCategory(Intent.CATEGORY_OPENABLE)
            .setType(RecordingSaver.mimeType(filename))
            .putExtra(Intent.EXTRA_TITLE, filename)
        try {
            @Suppress("DEPRECATION")
            startActivityForResult(intent, SAVE_RECORDING)
        } catch (e: ActivityNotFoundException) {
            Log.e(LOG, "no app to save recording with", e)
            tempFile.delete()
            pendingSaveFile = null
            tell("There is no app on $here to save the recording.")
        }
    }

    // ---------- finding the server ----------
    private fun knownServers(): List<String> =
        ServerAddresses.decodeList(prefs.getString(PREF_KNOWN, null), prefs.getString(PREF_MANUAL, null))

    private fun saveKnownServers(urls: List<String>) {
        prefs.edit().putString(PREF_KNOWN, ServerAddresses.encodeList(urls)).apply()
    }

    private fun probeKnownServers(myAttempt: Int, force: Boolean = false) {
        val now = SystemClock.elapsedRealtime()
        if (!force && now - lastKnownProbeMs < 1500L) return
        lastKnownProbeMs = now
        for (base in knownServers()) {
            check(base, myAttempt, ServerAddresses.displayAddress(base))
        }
    }

    private fun search(lost: Boolean = false) {
        val myAttempt = ++attempt
        stopDiscovery()
        if (lost) {
            micRecorder.stop()
            tellPageAway(true, lost = true) // the page stays under the panel: it must not play on unseen
            if (!isTv) { showPhoneLibrary(); return }
            showPanel("Lost the Karaoke server",
                "Looking for it again. $hereStart reconnects by itself when the server is back.")
        } else if (!browsing) {
            showPanel("Looking for Karaoke", waitingText())
        }
        probeKnownServers(myAttempt, force = true)
        startDiscovery(myAttempt)
        startBroadcastSearch(myAttempt)
        if (browsing) return
        main.postDelayed({
            if (!browsing && !connected && myAttempt == attempt && mode == Mode.BUSY) {
                Log.w(LOG, "server not found yet; showing what to check, still looking")
                showHelp()
            }
        }, resources.getInteger(R.integer.help_after_ms).toLong())
    }

    private fun waitingText() =
        if (shared != null) "Your link is sent as soon as the server is found."
        else if (isTv) "Make sure Karaoke is running on your computer, on the same Wi-Fi as $here."
        else "Checking your home Wi-Fi and saved Tailscale servers…"

    /** mDNS / DNS-SD: the server announces _karaoke._tcp with all of its addresses and port. */
    private fun startDiscovery(myAttempt: Int) {
        stopDiscovery()
        acquireMulticastLock()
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
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                    watchServiceInfo(manager, info, myAttempt)
                } else {
                    main.post { enqueueLegacyResolve(manager, info, myAttempt) }
                }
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

    @TargetApi(Build.VERSION_CODES.UPSIDE_DOWN_CAKE)
    private fun watchServiceInfo(manager: NsdManager, info: NsdServiceInfo, myAttempt: Int) {
        val cb = object : NsdManager.ServiceInfoCallback {
            override fun onServiceInfoCallbackRegistrationFailed(errorCode: Int) {
                Log.w(LOG, "could not watch ${info.serviceName}: $errorCode")
            }
            override fun onServiceUpdated(serviceInfo: NsdServiceInfo) {
                val port = serviceInfo.port
                if (port <= 0) return
                // Check every IPv4 address announced (both Wi-Fi and Tailscale if present).
                val hosts = serviceInfo.hostAddresses
                    .filterIsInstance<Inet4Address>()
                    .mapNotNull { it.hostAddress }
                    .distinct()
                main.post {
                    if (myAttempt != attempt || connected) return@post
                    for (host in hosts) {
                        check("http://$host:$port/", myAttempt, serviceInfo.serviceName)
                    }
                }
            }
            override fun onServiceLost() {}
            override fun onServiceInfoCallbackUnregistered() {}
        }
        synchronized(serviceCallbacks) { serviceCallbacks.add(cb) }
        try {
            manager.registerServiceInfoCallback(info, Executor { main.post(it) }, cb)
        } catch (e: Exception) {
            Log.w(LOG, "registerServiceInfoCallback failed: ${e.message}")
            synchronized(serviceCallbacks) { serviceCallbacks.remove(cb) }
        }
    }

    /** Android 13 and older: resolveService is not re-entrant, so resolve one service at a time. */
    private fun enqueueLegacyResolve(manager: NsdManager, info: NsdServiceInfo, myAttempt: Int) {
        if (myAttempt != attempt || connected) return
        pendingResolves.addLast(info)
        if (!resolvingLegacy) drainLegacyResolves(manager, myAttempt)
    }

    private fun drainLegacyResolves(manager: NsdManager, myAttempt: Int) {
        if (myAttempt != attempt || connected || pendingResolves.isEmpty()) {
            resolvingLegacy = false
            return
        }
        resolvingLegacy = true
        val next = pendingResolves.removeFirst()
        @Suppress("DEPRECATION")
        manager.resolveService(next, object : NsdManager.ResolveListener {
            override fun onResolveFailed(i: NsdServiceInfo, code: Int) {
                Log.e(LOG, "could not resolve ${i.serviceName}: $code")
                main.post { drainLegacyResolves(manager, myAttempt) }
            }
            override fun onServiceResolved(i: NsdServiceInfo) {
                @Suppress("DEPRECATION")
                val host = i.host?.hostAddress
                main.post {
                    if (host != null && myAttempt == attempt && !connected) {
                        check("http://$host:${i.port}/", myAttempt, i.serviceName)
                    }
                    drainLegacyResolves(manager, myAttempt)
                }
            }
        })
    }

    private fun acquireMulticastLock() {
        try {
            val wifi = applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager ?: return
            val lock = multicastLock ?: wifi.createMulticastLock("karaoke-discovery").apply {
                setReferenceCounted(false)
                multicastLock = this
            }
            if (!lock.isHeld) lock.acquire()
        } catch (e: Exception) {
            Log.w(LOG, "could not acquire multicast lock: ${e.message}")
        }
    }

    private fun releaseMulticastLock() {
        try {
            multicastLock?.let { if (it.isHeld) it.release() }
        } catch (_: Exception) {}
    }

    private fun stopDiscovery() {
        releaseMulticastLock()
        pendingResolves.clear()
        resolvingLegacy = false
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            unregisterServiceCallbacks()
        }
        val l = discovery ?: return
        discovery = null
        try { nsd?.stopServiceDiscovery(l) } catch (e: Exception) { Log.w(LOG, "stop discovery: ${e.message}") }
    }

    @TargetApi(Build.VERSION_CODES.UPSIDE_DOWN_CAKE)
    private fun unregisterServiceCallbacks() {
        val cbs = synchronized(serviceCallbacks) {
            val copy = serviceCallbacks.toList()
            serviceCallbacks.clear()
            copy
        }
        for (cb in cbs) {
            val typed = cb as? NsdManager.ServiceInfoCallback ?: continue
            try { nsd?.unregisterServiceInfoCallback(typed) } catch (_: Exception) {}
        }
    }

    /**
     * UDP broadcast + periodic known-server probe:
     * - Broadcasts on both the default route and each active Wi-Fi/Ethernet network (binding the
     *   socket bypasses Tailscale VPN so home Wi-Fi discovery still works while Tailscale is on).
     * - Periodically re-checks remembered Wi-Fi and Tailscale addresses so turning on Wi-Fi or
     *   Tailscale after opening the app reconnects automatically.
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
                    var round = 0
                    while (myAttempt == attempt && !connected) {
                        round++
                        if (round > 1 && round % 2 == 0) {
                            main.post {
                                if (myAttempt == attempt && !connected) probeKnownServers(myAttempt)
                            }
                        }
                        for (target in broadcastAddresses()) {
                            try {
                                sock.send(DatagramPacket(probe, probe.size, target, port))
                            } catch (e: IOException) {
                                Log.w(LOG, "broadcast to $target failed: ${e.message}")
                            }
                        }
                        // When a VPN (e.g. Tailscale) is active, default-route broadcasts can be
                        // swallowed by tun0; also probe directly over any active Wi-Fi/Ethernet.
                        val boundNetworks = synchronized(lanNetworks) { lanNetworks.toList() }
                        for (net in boundNetworks) {
                            if (myAttempt != attempt || connected) break
                            probeLanNetwork(net, probe, port, myAttempt)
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

    /** Send a UDP discovery probe bound explicitly to a non-VPN Wi-Fi/Ethernet network. */
    private fun probeLanNetwork(network: Network, probe: ByteArray, port: Int, myAttempt: Int) {
        try {
            DatagramSocket().use { sock ->
                network.bindSocket(sock)
                sock.broadcast = true
                for (target in broadcastAddressesFor(network)) {
                    try {
                        sock.send(DatagramPacket(probe, probe.size, target, port))
                    } catch (e: IOException) {
                        Log.w(LOG, "LAN broadcast to $target failed: ${e.message}")
                    }
                }
                val buf = ByteArray(2048)
                val until = SystemClock.elapsedRealtime() + 450L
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
        } catch (e: Exception) {
            Log.w(LOG, "LAN-bound broadcast failed: ${e.message}")
        }
    }

    private fun broadcastAddressesFor(network: Network): List<InetAddress> {
        val out = mutableListOf(InetAddress.getByName("255.255.255.255"))
        try {
            val props = cm?.getLinkProperties(network)
            if (props != null) {
                for (link in props.linkAddresses) {
                    val addr = link.address as? Inet4Address ?: continue
                    val prefix = link.prefixLength
                    if (prefix !in 1..30) continue
                    val bytes = addr.address
                    val ip = ((bytes[0].toInt() and 0xFF) shl 24) or
                        ((bytes[1].toInt() and 0xFF) shl 16) or
                        ((bytes[2].toInt() and 0xFF) shl 8) or
                        (bytes[3].toInt() and 0xFF)
                    val mask = -1 shl (32 - prefix)
                    val bcast = ip or mask.inv()
                    out.add(InetAddress.getByAddress(byteArrayOf(
                        (bcast ushr 24).toByte(),
                        (bcast ushr 16).toByte(),
                        (bcast ushr 8).toByte(),
                        bcast.toByte(),
                    )))
                }
            }
        } catch (e: Exception) {
            Log.w(LOG, "could not compute broadcast for $network: ${e.message}")
        }
        return out.distinct()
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

    /** Check that a Karaoke server answers at base, then open its page. */
    private fun check(base: String, myAttempt: Int, name: String,
                      onFail: ((String) -> Unit)? = null, onOk: (() -> Unit)? = null) {
        val timeout = resources.getInteger(R.integer.connect_timeout_ms)
        thread(name = "check-server") {
            val error = try {
                // Repeated probes must not download the entire song library on mobile data.
                val c = URL(base + if (isTv) "api/songs" else "api/web").openConnection() as HttpURLConnection
                c.connectTimeout = timeout
                c.readTimeout = timeout
                try {
                    val code = c.responseCode
                    when {
                        code != 200 -> "the server answered with error $code"
                        isTv -> null
                        c.inputStream.bufferedReader().use { JSONObject(it.readText()) }.has("url") -> null
                        else -> "this is not a Karaoke server"
                    }
                } finally { c.disconnect() }
            } catch (e: Exception) {
                Log.w(LOG, "no Karaoke server at $base: ${e.message}")
                e.message ?: e.javaClass.simpleName
            }
            main.post {
                if (myAttempt != attempt || connected) return@post
                if (error != null) { onFail?.invoke(error); return@post }
                if (browsing && panel.visibility != View.VISIBLE) {
                    // Never replace an active song, a dialog or a search with the home page.
                    web.evaluateJavascript("window.karaokeCanConnect?.()") { ok ->
                        if (ok == "true" && myAttempt == attempt && browsing && inForeground) open(base, name)
                    }
                } else { onOk?.invoke(); open(base, name) }
            }
        }
    }

    private fun open(base: String, name: String) {
        connected = true
        if (browsing) {
            browsing = false
            main.removeCallbacks(syncPhone)
            clearPageHistory = true
        }
        stopDiscovery()
        Log.i(LOG, "opening $base ($name)")
        saveKnownServers(ServerAddresses.mergeKnown(knownServers(), base))
        learnServerAddresses(base)
        if (!isTv) learnWebPlayer(base)
        pageFailed = false
        setStatus("Opening Karaoke", "Connected to $name", Mode.BUSY, pillText = "Loading songs…")
        // Loads and draws under the panel; revealPage() fades it in. Under the home screen it stays
        // unseen (the page shows it again: KaraokeHome.showHome).
        if (!homeShown) web.visibility = View.VISIBLE
        server = base
        (getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager)
            .hideSoftInputFromWindow(address.windowToken, 0) // after typing the address
        openPage()
        // Only the #/ part may change, so the page is not reloaded: tell it it is back, or it
        // keeps ignoring ▶ since "Lost the Karaoke server" told it the app was away.
        tellPageAway(false)
        web.requestFocus()
    }

    /**
     * Ask the connected server for all of its network addresses (/api/connect) so connecting
     * once on home Wi-Fi also remembers its Tailscale address, and vice versa.
     */
    private fun learnServerAddresses(base: String) {
        val timeout = resources.getInteger(R.integer.connect_timeout_ms)
        thread(name = "learn-addresses", isDaemon = true) {
            try {
                val c = URL(base + "api/connect").openConnection() as HttpURLConnection
                c.connectTimeout = timeout
                c.readTimeout = timeout
                val body = try {
                    if (c.responseCode == 200) c.inputStream.bufferedReader().use { it.readText() }
                    else null
                } finally {
                    c.disconnect()
                }
                if (body != null) {
                    val discovered = ServerAddresses.parseConnectUrls(body)
                    if (discovered.isNotEmpty()) {
                        main.post {
                            if (isDestroyed) return@post
                            val merged = ServerAddresses.mergeKnown(knownServers(), base, discovered)
                            saveKnownServers(merged)
                            Log.i(LOG, "remembered server addresses: $merged")
                        }
                    }
                }
            } catch (e: Exception) {
                Log.w(LOG, "could not read server addresses from ${base}api/connect: ${e.message}")
            }
        }
    }

    /**
     * The web player the server publishes to: Android Auto lists and streams its songs, so the car
     * has them without opening Songs for the car first (and follows the server if it moves).
     */
    private fun learnWebPlayer(base: String) {
        val timeout = resources.getInteger(R.integer.connect_timeout_ms)
        thread(name = "learn-web-player", isDaemon = true) {
            try {
                val c = URL(base + "api/web").openConnection() as HttpURLConnection
                c.connectTimeout = timeout
                c.readTimeout = timeout
                val body = try {
                    if (c.responseCode == 200) c.inputStream.bufferedReader().use { it.readText() } else null
                } finally {
                    c.disconnect()
                }
                val url = body?.let { JSONObject(it).optString("url") }?.trim()?.trimEnd('/').orEmpty()
                if (!Regex("^https?://[^/\\s]+$").matches(url)) return@thread
                val store = carStore(this)
                if (store.site != url) {
                    store.setSite(url, null)
                    Log.i(LOG, "the car's songs now come from the web player $url")
                }
            } catch (e: Exception) {
                Log.w(LOG, "could not learn the web player's address from ${base}api/web: ${e.message}")
            }
        }
    }

    /** The server's page for this device; a shared link goes along and is added there. */
    private fun openPage() {
        val text = shared
        shared = null
        web.loadUrl(when {
            isTv && text == null -> "$server?tv=1#/"
            text == null -> "$server#/"
            else -> "${server}share?text=${Uri.encode(text)}"
        })
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == SAVE_RECORDING) {
            val file = pendingSaveFile
            pendingSaveFile = null
            val uri = if (resultCode == RESULT_OK) data?.data else null
            if (file != null && uri != null) {
                thread(name = "save-recording") {
                    try {
                        contentResolver.openOutputStream(uri)?.use { out ->
                            file.inputStream().use { it.copyTo(out) }
                        } ?: throw IOException("Could not open the chosen file")
                        main.post { tell("Your recording was saved.") }
                    } catch (e: Exception) {
                        Log.e(LOG, "could not write recording to $uri", e)
                        main.post { tell("Could not save the recording: ${e.message}") }
                    } finally {
                        file.delete()
                    }
                }
            } else {
                file?.delete()
            }
            return
        }
        if (requestCode != PICK_FILES) return
        val clip = data?.clipData
        val files = when {
            resultCode != RESULT_OK -> null
            clip != null -> Array(clip.itemCount) { clip.getItemAt(it).uri }
            else -> data?.data?.let { arrayOf(it) }
        }
        pickedFiles?.onReceiveValue(files) // null: nothing chosen
        pickedFiles = null
    }

    private fun connectManually() {
        val raw = address.text.toString().trim()
        val candidates = ServerAddresses.normalizeManual(raw)
        if (candidates.isEmpty()) {
            message.text = "Enter a Wi-Fi IP, Tailscale IP, or hostname — for example " +
                "192.168.1.10 or 100.70.141.50."
            address.requestFocus()
            return
        }
        val myAttempt = attempt // the search goes on meanwhile
        val shown = ServerAddresses.displayAddress(candidates.first())
        setStatus("Connecting…", shown, Mode.BUSY, pillText = "Trying $shown…")
        val remaining = AtomicInteger(candidates.size)
        var firstError: String? = null
        for (candidate in candidates) {
            val label = ServerAddresses.displayAddress(candidate)
            check(candidate, myAttempt, label, onFail = { err ->
                if (firstError == null) firstError = err
                if (remaining.decrementAndGet() == 0 && !connected && myAttempt == attempt) {
                    Log.w(LOG, "nothing answered at the typed address $shown: $firstError")
                    setStatus("Can't reach the server",
                        "Nothing answered at $shown ($firstError). Check that Karaoke is running " +
                            "on your computer and that Wi-Fi or Tailscale is connected.", Mode.ADDRESS)
                }
            }, onOk = {
                prefs.edit().putString(PREF_MANUAL, label).apply()
            })
        }
    }

    // ---------- remote control keys ----------
    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU &&
            event.keyCode == KeyEvent.KEYCODE_BACK) { // Android 12 and older (e.g. Android 9 TVs)
            if (event.action == KeyEvent.ACTION_UP) handleBack()
            return true
        }
        if (!connected) return super.dispatchKeyEvent(event)
        if (homeShown && home?.onKey(event) == true) return true
        val key = when (event.keyCode) {
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_HEADSETHOOK -> "MediaPlayPause"
            KeyEvent.KEYCODE_MEDIA_PLAY -> "MediaPlay"
            KeyEvent.KEYCODE_MEDIA_PAUSE -> "MediaPause"
            KeyEvent.KEYCODE_MEDIA_NEXT -> if (isTv) "MediaTrackNext" else null
            KeyEvent.KEYCODE_MEDIA_PREVIOUS -> if (isTv) "MediaTrackPrevious" else null
            KeyEvent.KEYCODE_MEDIA_FAST_FORWARD -> "MediaFastForward"
            KeyEvent.KEYCODE_MEDIA_REWIND -> "MediaRewind"
            else -> null
        }
        if (key != null) {
            // WebView does not always pass media keys to the page; send them explicitly.
            if (event.action == KeyEvent.ACTION_DOWN && (event.repeatCount == 0 || !key.startsWith("MediaTrack"))) {
                web.evaluateJavascript(
                    "document.dispatchEvent(new KeyboardEvent('keydown',{key:'$key',bubbles:true}))", null)
            }
            return true
        }
        return super.dispatchKeyEvent(event)
    }
}
