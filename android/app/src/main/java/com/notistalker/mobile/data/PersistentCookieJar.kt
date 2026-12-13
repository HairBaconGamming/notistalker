package com.notistalker.mobile.data

import android.content.SharedPreferences
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import java.util.concurrent.ConcurrentHashMap

class PersistentCookieJar(
    private val preferences: SharedPreferences,
) : CookieJar {
    private val cookies = ConcurrentHashMap<String, Cookie>()

    init {
        load()
    }

    @Synchronized
    private fun load() {
        preferences.all.keys.filter { it.startsWith(COOKIE_PREFIX) }.forEach { key ->
            val value = preferences.getString(key, null) ?: return@forEach
            val parts = value.split('\n')
            if (parts.size != 7) return@forEach
            val expiresAt = parts[4].toLongOrNull() ?: return@forEach
            if (expiresAt <= System.currentTimeMillis()) return@forEach
            val builder = Cookie.Builder()
                .name(parts[0])
                .value(parts[1])
                .path(parts[3])
                .expiresAt(expiresAt)
            if (parts[5].toBooleanStrictOrNull() == true) builder.secure()
            if (parts[6].toBooleanStrictOrNull() == true) {
                builder.hostOnlyDomain(parts[2])
            } else {
                builder.domain(parts[2])
            }
            cookies[key] = builder.build()
        }
    }

    @Synchronized
    override fun loadForRequest(url: HttpUrl): List<Cookie> {
        prune()
        return cookies.values
            .filter { it.matches(url) }
            .sortedWith(compareByDescending<Cookie> { it.path.length }.thenBy { it.name })
    }

    @Synchronized
    override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) {
        cookies.forEach { cookie ->
            val key = key(cookie)
            if (cookie.expiresAt <= System.currentTimeMillis()) {
                this.cookies.remove(key)
            } else {
                this.cookies[key] = cookie
            }
        }
        persist()
    }

    @Synchronized
    fun clear() {
        cookies.clear()
        persist()
    }

    private fun prune() {
        cookies.entries.removeIf { it.value.expiresAt <= System.currentTimeMillis() }
    }

    private fun persist() {
        preferences.edit().apply {
            preferences.all.keys.filter { it.startsWith(COOKIE_PREFIX) }.forEach { remove(it) }
            this@PersistentCookieJar.cookies.forEach { (key, cookie) ->
                putString(
                    key,
                    listOf(
                        cookie.name,
                        cookie.value,
                        cookie.domain,
                        cookie.path,
                        cookie.expiresAt.toString(),
                        cookie.secure.toString(),
                        cookie.hostOnly.toString(),
                    ).joinToString("\n"),
                )
            }
        }.apply()
    }

    private fun key(cookie: Cookie): String = "$COOKIE_PREFIX${cookie.name}|${cookie.domain}|${cookie.path}"

    private companion object {
        const val COOKIE_PREFIX = "cookie_"
    }
}
