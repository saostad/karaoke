package com.karaoke.tv

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ServerAddressesTest {
    @Test fun normalizeManualAcceptsBareIpHostnameAndSchemes() {
        assertEquals(
            listOf("http://100.70.141.50:8765/", "http://100.70.141.50/"),
            ServerAddresses.normalizeManual("100.70.141.50"),
        )
        assertEquals(
            listOf("http://100.70.141.50:8765/"),
            ServerAddresses.normalizeManual("100.70.141.50:8765"),
        )
        assertEquals(
            listOf("http://192.168.88.16:8765/"),
            ServerAddresses.normalizeManual("  http://192.168.88.16:8765/#/songs  "),
        )
        assertEquals(
            listOf("https://saeids-mac-studio.tail3eeae9.ts.net/"),
            ServerAddresses.normalizeManual("https://Saeids-Mac-Studio.tail3eeae9.ts.net/"),
        )
        assertEquals(
            listOf("http://saeids-mac-studio:8765/", "http://saeids-mac-studio/"),
            ServerAddresses.normalizeManual("saeids-mac-studio"),
        )
        assertEquals(emptyList<String>(), ServerAddresses.normalizeManual(""))
        assertEquals(emptyList<String>(), ServerAddresses.normalizeManual("ftp://192.168.1.5"))
        assertEquals(emptyList<String>(), ServerAddresses.normalizeManual("not a host"))
    }

    @Test fun canonicalBaseFiltersLoopbackAndNormalizes() {
        assertEquals("http://192.168.88.16:8765/", ServerAddresses.canonicalBase("HTTP://192.168.88.16:8765/songs"))
        assertEquals("https://karaoke.ts.net/", ServerAddresses.canonicalBase("https://karaoke.ts.net:443/"))
        assertEquals("http://karaoke.local/", ServerAddresses.canonicalBase("http://karaoke.local:80"))
        assertNull(ServerAddresses.canonicalBase("http://127.0.0.1:8765/"))
        assertNull(ServerAddresses.canonicalBase("http://localhost:8765/"))
        assertNull(ServerAddresses.canonicalBase("http://0.0.0.0:8765/"))
    }

    @Test fun parseConnectUrlsExtractsWifiAndTailscale() {
        val body = """
            {"urls": ["http://192.168.88.16:8765/", "http://100.70.141.50:8765/", "http://127.0.0.1:8765/"]}
        """.trimIndent()
        assertEquals(
            listOf("http://192.168.88.16:8765/", "http://100.70.141.50:8765/"),
            ServerAddresses.parseConnectUrls(body),
        )
        assertEquals(emptyList<String>(), ServerAddresses.parseConnectUrls("not json"))
    }

    @Test fun mergeKnownKeepsActiveDiscoveredAndExistingDeduplicated() {
        val merged = ServerAddresses.mergeKnown(
            existing = listOf("http://192.168.0.187:8765/", "http://100.70.141.50:8765/"),
            active = "http://192.168.88.16:8765/",
            discovered = listOf("http://192.168.88.16:8765/", "http://100.70.141.50:8765/"),
        )
        assertEquals(
            listOf(
                "http://192.168.88.16:8765/",
                "http://100.70.141.50:8765/",
                "http://192.168.0.187:8765/",
            ),
            merged,
        )
    }

    @Test fun encodeAndDecodeRoundTripWithLegacyManualMigration() {
        val encoded = ServerAddresses.encodeList(listOf("http://192.168.88.16:8765/"))
        assertEquals(
            listOf("http://192.168.88.16:8765/", "http://100.70.141.50:8765/"),
            ServerAddresses.decodeList(encoded, legacyManual = "100.70.141.50:8765"),
        )
    }

    @Test fun tailscaleDetectionAndLabels() {
        assertTrue(ServerAddresses.isTailscale("http://100.70.141.50:8765/"))
        assertTrue(ServerAddresses.isTailscale("http://100.127.255.254:8765/"))
        assertTrue(ServerAddresses.isTailscale("https://saeids-mac-studio.tail3eeae9.ts.net/"))
        assertFalse(ServerAddresses.isTailscale("http://192.168.88.16:8765/"))
        assertFalse(ServerAddresses.isTailscale("http://100.63.1.1:8765/"))
        assertFalse(ServerAddresses.isTailscale("http://100.128.0.1:8765/"))

        assertEquals("Tailscale · 100.70.141.50:8765", ServerAddresses.labelFor("http://100.70.141.50:8765/"))
        assertEquals("Wi-Fi · 192.168.88.16:8765", ServerAddresses.labelFor("http://192.168.88.16:8765/"))
    }
}
