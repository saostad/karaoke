package com.karaoke.tv

import java.net.URI
import org.json.JSONArray
import org.json.JSONObject

/**
 * Pure address normalization and persistence helpers shared between discovery (mDNS, UDP,
 * /api/connect) and manual address entry, supporting both home Wi-Fi and Tailscale addresses.
 */
object ServerAddresses {
    const val DEFAULT_PORT = 8765
    const val MAX_SAVED = 8

    /**
     * Turn a user-typed server address into one or more candidate base URLs (with trailing slash).
     * Accepts "100.70.141.50", "100.70.141.50:8765", "saeids-mac-studio", "http://...",
     * or "https://..." (for Tailscale Serve / reverse proxies).
     */
    fun normalizeManual(raw: String, defaultPort: Int = DEFAULT_PORT): List<String> {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) return emptyList()

        val lower = trimmed.lowercase()
        val scheme: String
        val rest: String
        when {
            lower.startsWith("https://") -> {
                scheme = "https"
                rest = trimmed.substring("https://".length)
            }
            lower.startsWith("http://") -> {
                scheme = "http"
                rest = trimmed.substring("http://".length)
            }
            "://" in trimmed -> return emptyList()
            else -> {
                scheme = "http"
                rest = trimmed
            }
        }

        val authority = rest.substringBefore('/').substringBefore('?').substringBefore('#').trim()
        if (authority.isEmpty() || authority.any { it.isWhitespace() }) return emptyList()

        val uri = try {
            URI("$scheme://$authority")
        } catch (_: Exception) {
            return emptyList()
        }
        val host = uri.host?.lowercase()?.takeIf { it.isNotBlank() } ?: return emptyList()
        val port = uri.port
        if (port == 0) return emptyList()

        if (port > 0) {
            return listOf(formatBase(scheme, host, port))
        }
        if (scheme == "https") {
            return listOf(formatBase("https", host, -1))
        }
        val candidates = mutableListOf(formatBase("http", host, defaultPort))
        val standard = formatBase("http", host, -1)
        if (standard !in candidates) candidates.add(standard)
        return candidates
    }

    /** Canonical "<scheme>://<host>[:port]/" form, or null if not a usable HTTP(S) address. */
    fun canonicalBase(url: String): String? {
        val trimmed = url.trim()
        if (trimmed.isEmpty()) return null
        val uri = try {
            URI(trimmed)
        } catch (_: Exception) {
            return null
        }
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "http" && scheme != "https") return null
        val host = uri.host?.lowercase()?.takeIf { it.isNotBlank() } ?: return null
        if (isLoopbackHost(host)) return null
        return formatBase(scheme, host, uri.port)
    }

    /** Parse the "urls" list returned by the server's GET /api/connect endpoint. */
    fun parseConnectUrls(jsonBody: String): List<String> = try {
        val arr = JSONObject(jsonBody).optJSONArray("urls")
        if (arr == null) emptyList()
        else buildList {
            for (i in 0 until arr.length()) {
                canonicalBase(arr.optString(i, ""))?.let { add(it) }
            }
        }.distinct()
    } catch (_: Exception) {
        emptyList()
    }

    /**
     * Merge the currently working server address, any peer addresses learned from /api/connect
     * (such as both home Wi-Fi and Tailscale IPs), and previously remembered addresses.
     */
    fun mergeKnown(
        existing: List<String>,
        active: String,
        discovered: List<String> = emptyList(),
        max: Int = MAX_SAVED,
    ): List<String> {
        val out = LinkedHashSet<String>()
        canonicalBase(active)?.let { out.add(it) }
        for (u in discovered) canonicalBase(u)?.let { out.add(it) }
        for (u in existing) canonicalBase(u)?.let { out.add(it) }
        return out.take(max)
    }

    fun encodeList(urls: List<String>): String {
        val arr = JSONArray()
        for (u in urls) canonicalBase(u)?.let { arr.put(it) }
        return arr.toString()
    }

    fun decodeList(raw: String?, legacyManual: String? = null): List<String> {
        val out = LinkedHashSet<String>()
        if (!raw.isNullOrBlank()) {
            try {
                val arr = JSONArray(raw)
                for (i in 0 until arr.length()) {
                    canonicalBase(arr.optString(i, ""))?.let { out.add(it) }
                }
            } catch (_: Exception) {
                // Ignore corrupt preference data; discovery still runs.
            }
        }
        if (!legacyManual.isNullOrBlank()) {
            for (u in normalizeManual(legacyManual)) {
                canonicalBase(u)?.let { out.add(it) }
            }
        }
        return out.take(MAX_SAVED)
    }

    /** Compact label for displaying or pre-filling a saved server address. */
    fun displayAddress(baseUrl: String): String {
        val c = canonicalBase(baseUrl) ?: return baseUrl.trim().trimEnd('/')
        return if (c.startsWith("http://")) c.removePrefix("http://").trimEnd('/')
        else c.trimEnd('/')
    }

    /** True for Tailscale CGNAT IPs (100.64.0.0/10) and MagicDNS (*.ts.net) hostnames. */
    fun isTailscale(baseUrl: String): Boolean {
        val host = try {
            URI(baseUrl).host?.lowercase()
        } catch (_: Exception) {
            null
        } ?: return false
        if (host.endsWith(".ts.net")) return true
        val parts = host.split('.')
        if (parts.size != 4) return false
        val octets = parts.map { it.toIntOrNull() ?: return false }
        return octets[0] == 100 && octets[1] in 64..127 && octets[2] in 0..255 && octets[3] in 0..255
    }

    /** Friendly chip label distinguishing home Wi-Fi and Tailscale addresses. */
    fun labelFor(baseUrl: String): String {
        val prefix = if (isTailscale(baseUrl)) "Tailscale" else "Wi-Fi"
        return "$prefix · ${displayAddress(baseUrl)}"
    }

    private fun formatBase(scheme: String, host: String, port: Int): String {
        val defaultForScheme = if (scheme == "https") 443 else 80
        val portPart = if (port > 0 && port != defaultForScheme) ":$port" else ""
        return "$scheme://$host$portPart/"
    }

    private fun isLoopbackHost(host: String): Boolean =
        host == "localhost" || host == "0.0.0.0" || host.startsWith("127.") || host == "[::1]"
}
