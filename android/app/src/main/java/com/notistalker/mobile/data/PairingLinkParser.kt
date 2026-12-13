package com.notistalker.mobile.data

import java.net.URI
import java.net.URLDecoder

data class PairingLink(
    val baseUrl: String,
    val token: String,
)

object PairingLinkParser {
    private val tokenPattern = Regex("[A-Za-z0-9_-]{20,128}")
    private val linkIdPattern = Regex("[A-Za-z0-9_-]{24,80}")
    private val pathTokenPattern = Regex("/#?pair=([A-Za-z0-9_-]{20,128})/?$")

    fun parse(raw: String): PairingLink {
        val value = raw.trim()
        val uri = try {
            URI(value)
        } catch (_: Exception) {
            throw IllegalArgumentException("Liên kết không hợp lệ.")
        }
        if (uri.scheme != "https" || uri.host == null || uri.userInfo != null || uri.port !in listOf(-1, 443)) {
            throw IllegalArgumentException("Chỉ chấp nhận liên kết HTTPS của Cloudflare.")
        }
        val host = uri.host.lowercase()
        if (!host.endsWith(".trycloudflare.com")) {
            throw IllegalArgumentException("Liên kết không phải Cloudflare Quick Tunnel.")
        }
        val decodedPath = uri.path.orEmpty()
        val segments = decodedPath.trim('/').split('/')
        if (segments.size < 2 || segments[0] != "r" || !linkIdPattern.matches(segments[1])) {
            throw IllegalArgumentException("Thiếu mã liên kết Notistalker.")
        }
        val token = parameters(uri.rawFragment)["pair"]
            ?: parameters(uri.rawQuery)["pair"]
            ?: pathTokenPattern.find(decodedPath)?.groupValues?.get(1)
        if (token == null || !tokenPattern.matches(token)) {
            throw IllegalArgumentException("Liên kết không chứa mã ghép dùng một lần.")
        }
        return PairingLink("https://$host/r/${segments[1]}/", token)
    }

    private fun parameters(value: String?): Map<String, String> {
        if (value.isNullOrBlank()) return emptyMap()
        return value.split('&').mapNotNull { part ->
            val pieces = part.split('=', limit = 2)
            if (pieces.size != 2) return@mapNotNull null
            val key = URLDecoder.decode(pieces[0], "UTF-8")
            val decoded = URLDecoder.decode(pieces[1], "UTF-8")
            key to decoded
        }.toMap()
    }
}
