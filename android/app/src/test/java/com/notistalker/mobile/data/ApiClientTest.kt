package com.notistalker.mobile.data

import org.junit.Assert.assertEquals
import org.junit.Test

class ApiClientTest {
    @Test
    fun pairingPayloadIsSentAsPost() {
        // OkHttp throws "method GET must not have a request body" for this combination.
        assertEquals("POST", httpMethod("GET", "{\"token\":\"value\"}"))
    }

    @Test
    fun requestsWithoutBodyStayGet() {
        assertEquals("GET", httpMethod("GET", null))
    }

    @Test
    fun explicitMethodsArePreserved() {
        assertEquals("POST", httpMethod("POST", "{}"))
        assertEquals("POST", httpMethod("post", null))
        assertEquals("GET", httpMethod("get", null))
    }
}
