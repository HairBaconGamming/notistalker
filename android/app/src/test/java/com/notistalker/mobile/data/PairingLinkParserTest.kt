package com.notistalker.mobile.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class PairingLinkParserTest {
    private val host = "https://example-random.trycloudflare.com"
    private val linkId = "5S2EIiDZuEaWE5jWKjmIkAYqHUe5Iv2V"
    private val token = "UJ-Mv8in04AQnY7LtsogO6QWj-08taIixrADjFCb-yM"

    @Test
    fun parsesNormalQrLink() {
        val parsed = PairingLinkParser.parse("$host/r/$linkId/#pair=$token")
        assertEquals("$host/r/$linkId/", parsed.baseUrl)
        assertEquals(token, parsed.token)
    }

    @Test
    fun parsesLinkWithoutTrailingSlash() {
        val parsed = PairingLinkParser.parse("$host/r/$linkId#pair=$token")
        assertEquals("$host/r/$linkId/", parsed.baseUrl)
        assertEquals(token, parsed.token)
    }

    @Test
    fun parsesEncodedFragmentPath() {
        val parsed = PairingLinkParser.parse("$host/r/$linkId/%23pair=$token")
        assertEquals("$host/r/$linkId/", parsed.baseUrl)
        assertEquals(token, parsed.token)
    }

    @Test
    fun parsesManualQueryLink() {
        val parsed = PairingLinkParser.parse("$host/r/$linkId/?pair=$token")
        assertEquals(token, parsed.token)
    }

    @Test
    fun rejectsUnsafeHostsAndMissingTokens() {
        assertThrows(IllegalArgumentException::class.java) {
            PairingLinkParser.parse("https://evil.example/r/$linkId/#pair=$token")
        }
        assertThrows(IllegalArgumentException::class.java) {
            PairingLinkParser.parse("$host/r/$linkId/")
        }
    }
}
