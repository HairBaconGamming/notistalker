package com.notistalker.mobile.data

import android.content.Context
import android.content.SharedPreferences
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import java.util.UUID

class SecureStore(context: Context) {
    private val preferences = EncryptedSharedPreferences.create(
        context,
        "notistalker_secure_v1",
        MasterKey.Builder(context)
            .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
            .build(),
        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
    )

    val preferencesForCookies: SharedPreferences
        get() = preferences

    var baseUrl: String?
        get() = preferences.getString("base_url", null)
        set(value) {
            preferences.edit().apply {
                if (value.isNullOrBlank()) remove("base_url") else putString("base_url", value)
            }.apply()
        }

    val deviceId: String
        get() = preferences.getString("device_id", null) ?: run {
            val generated = "devinstall_" + UUID.randomUUID().toString().replace("-", "")
            preferences.edit().putString("device_id", generated).apply()
            generated
        }

    var themeMode: String
        get() {
            val stored = preferences.getString("theme_mode", null)
            if (stored != null) return stored
            return if (preferences.contains("dark_theme")) {
                if (preferences.getBoolean("dark_theme", false)) "dark" else "light"
            } else {
                "system"
            }
        }
        set(value) {
            preferences.edit().putString("theme_mode", value).apply()
        }

    var screenShield: Boolean
        get() = preferences.getBoolean("screen_shield", true)
        set(value) {
            preferences.edit().putBoolean("screen_shield", value).apply()
        }

    fun clearSession() {
        baseUrl = null
        preferences.edit().apply {
            preferences.all.keys.filter { it.startsWith("cookie_") }.forEach { remove(it) }
        }.apply()
    }
}
