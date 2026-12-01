package com.yupan.stocknews.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ServerConnectionTest {
    @Test
    fun normalizesBasePathsWithoutAcceptingCredentialsOrQueries() {
        assertEquals(
            "https://stock.example.test/base/",
            normalizedServerBase("  https://stock.example.test/base//  ").toString(),
        )
        assertNull(normalizedServerBase("https://person:secret@stock.example.test"))
        assertNull(normalizedServerBase("https://stock.example.test?token=secret"))
        assertNull(normalizedServerBase("https://stock.example.test#section"))
        assertNull(normalizedServerBase("file://stock.example.test"))
    }

    @Test
    fun lanPermissionAppliesToPrivateAddressesAndSkipsTailscaleAndPublicUrls() {
        assertTrue(isLanServer("http://10.0.2.2:8000"))
        assertTrue(isLanServer("http://eve.local:8000"))
        assertTrue(isLanServer("http://[fd00::2]:8000"))
        assertFalse(isLanServer("http://100.100.20.30:8000"))
        assertFalse(isLanServer("http://eve.tail-test.ts.net:8000"))
        assertFalse(isLanServer("https://stock.example.test"))
    }

    @Test
    fun cachesValidServerAddressesWithoutLoopbackOrVirtualAdapters() {
        val info = ServerInfo(
            publicUrl = "https://stock.example.test/",
            lanUrls = listOf(
                "http://127.0.0.1:8000", "http://localhost:8000", "http://[::1]:8000",
                "http://172.22.10.1:8000", "http://172.1.2.3:8000", "http://0.0.0.0:8000",
                "http://10.23.4.5:8000", "http://10.23.4.5:8000/", "not an address",
                "http://192.168.1.7:8000", "https://172.example.test/",
            ),
        )
        assertEquals(
            listOf("https://stock.example.test", "http://10.23.4.5:8000", "http://192.168.1.7:8000", "https://172.example.test"),
            info.candidateAddresses(),
        )
    }
}
