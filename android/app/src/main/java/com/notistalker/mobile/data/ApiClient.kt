package com.notistalker.mobile.data

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.DeserializationStrategy
import kotlinx.serialization.json.Json
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import java.io.IOException
import java.io.OutputStream
import java.net.UnknownHostException
import java.util.concurrent.TimeUnit

/**
 * OkHttp refuses to send a body with GET/HEAD ("method GET must not have a request
 * body"), so any call that carries a JSON payload is sent as POST instead.
 */
internal fun httpMethod(method: String, body: String?): String {
    val verb = method.uppercase()
    return if (body != null && (verb == "GET" || verb == "HEAD")) "POST" else verb
}

class ApiException(
    val status: Int,
    val code: String,
    message: String,
) : IOException(message)

class SessionExpiredException(message: String = "Phiên đã hết hạn. Hãy quét mã QR mới.") : IOException(message)

class ApiClient(
    private val store: SecureStore,
    private val cookieJar: PersistentCookieJar,
    private val json: Json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
    },
) {
    val okHttpClient: OkHttpClient = OkHttpClient.Builder()
        .cookieJar(cookieJar)
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(45, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .build()

    private val refreshMutex = Mutex()
    private val jsonMediaType = "application/json; charset=utf-8".toMediaType()

    suspend fun pair(link: PairingLink): PairResponse = withContext(Dispatchers.IO) {
        cookieJar.clear()
        val body = json.encodeToString(
            PairRequest.serializer(),
            PairRequest(
                token = link.token,
                deviceName = "${android.os.Build.MANUFACTURER} ${android.os.Build.MODEL}".take(80),
                deviceId = store.deviceId,
            ),
        )
        val response = callPairing(link.baseUrl, "api/pair", body, "POST")
        response.use {
            val result = decode(PairResponse.serializer(), it)
            store.baseUrl = link.baseUrl
            result
        }
    }

    suspend fun bootstrap(): Bootstrap = request("api/bootstrap", Bootstrap.serializer())

    suspend fun conversations(
        query: String,
        recalledOnly: Boolean,
        unreadOnly: Boolean = false,
        limit: Int = 50,
        before: String? = null,
    ): ConversationsResponse {
        val builder = StringBuilder("api/conversations?limit=$limit")
        if (query.isNotBlank()) builder.append("&q=").append(query.urlEncode())
        if (recalledOnly) builder.append("&recalled=1")
        if (unreadOnly) builder.append("&unread=1")
        if (!before.isNullOrBlank()) builder.append("&before=").append(before.urlEncode())
        return request(builder.toString(), ConversationsResponse.serializer())
    }

    suspend fun messages(
        threadId: String,
        limit: Int = 50,
        before: String? = null,
        recalledOnly: Boolean = false,
        query: String = "",
    ): MessagesResponse {
        val builder = StringBuilder("api/conversations/${threadId.urlEncode()}/messages?limit=$limit")
        if (!before.isNullOrBlank()) builder.append("&before=").append(before.urlEncode())
        if (recalledOnly) builder.append("&recalled=1")
        if (query.isNotBlank()) builder.append("&q=").append(query.urlEncode())
        return request(builder.toString(), MessagesResponse.serializer())
    }

    suspend fun setConnection(connect: Boolean): SimpleResponse = request(
        "api/connection",
        SimpleResponse.serializer(),
        "POST",
        json.encodeToString(ConnectionRequest.serializer(), ConnectionRequest(if (connect) "connect" else "disconnect")),
    )

    suspend fun saveLimits(imageMiB: Int, fileMiB: Int, videoMiB: Int): SettingsResponse = request(
        "api/settings",
        SettingsResponse.serializer(),
        "POST",
        json.encodeToString(SettingsRequest.serializer(), SettingsRequest(imageMiB, fileMiB, videoMiB)),
    )

    suspend fun markAllRead(): ReadStateResponse = request(
        "api/read-all",
        ReadStateResponse.serializer(),
        "POST",
        "{}",
    )

    suspend fun setThreadRead(threadId: String, isRead: Boolean): ReadStateResponse = request(
        "api/conversations/${threadId.urlEncode()}/read",
        ReadStateResponse.serializer(),
        "POST",
        json.encodeToString(ReadStateRequest.serializer(), ReadStateRequest(isRead)),
    )

    suspend fun setMessageRead(messageId: String, isRead: Boolean): ReadStateResponse = request(
        "api/messages/${messageId.urlEncode()}/read",
        ReadStateResponse.serializer(),
        "POST",
        json.encodeToString(ReadStateRequest.serializer(), ReadStateRequest(isRead)),
    )

    suspend fun requestMediaDownload(mediaId: String): MediaDownloadRequestResponse = request(
        "api/media/${mediaId.urlEncode()}/request-download",
        MediaDownloadRequestResponse.serializer(),
        "POST",
        "{}",
    )

    suspend fun revoke(): SimpleResponse = request(
        "api/session/revoke",
        SimpleResponse.serializer(),
        "POST",
        "{}",
    )

    suspend fun downloadMedia(mediaId: String, output: OutputStream): Unit = withContext(Dispatchers.IO) {
        val base = store.baseUrl ?: throw SessionExpiredException()
        var response = guardedCall(base, "api/media/$mediaId")
        if (response.code == 401) {
            response.close()
            refreshMutex.withLock { refreshInternal() }
            response = guardedCall(base, "api/media/$mediaId")
        }
        response.use {
            if (it.code == 401) throw SessionExpiredException()
            if (!it.isSuccessful) throw parseError(it)
            val body = it.body ?: throw IOException("Tệp rỗng.")
            body.byteStream().use { input -> input.copyTo(output) }
        }
    }

    fun mediaUrl(mediaId: String): String {
        val base = store.baseUrl ?: throw SessionExpiredException()
        return "${base.trimEnd('/')}/api/media/$mediaId"
    }

    fun avatarUrl(sha256: String): String? {
        if (sha256.isBlank()) return null
        val base = store.baseUrl ?: return null
        return "${base.trimEnd('/')}/api/avatar/${sha256.urlEncode()}"
    }

    fun clearSession() {
        cookieJar.clear()
        store.clearSession()
    }

    private suspend fun <T> request(
        path: String,
        serializer: DeserializationStrategy<T>,
        method: String = "GET",
        body: String? = null,
    ): T = withContext(Dispatchers.IO) {
        val base = store.baseUrl ?: throw SessionExpiredException()
        var response = guardedCall(base, path, body, method)
        if (response.code == 401) {
            response.close()
            refreshMutex.withLock { refreshInternal() }
            response = guardedCall(base, path, body, method)
        }
        response.use {
            if (it.code == 401) throw SessionExpiredException()
            if (!it.isSuccessful) throw parseError(it)
            decode(serializer, it)
        }
    }

    /**
     * Cloudflare Quick Tunnel tạo tên miền mới cùng lúc khi in ra URL, nên điện thoại quét mã
     * ngay sau đó có thể nhận "Unable to resolve host ...: No address associated with hostname"
     * dù đường truyền vẫn tốt. Thử lại trong vài giây để DNS kịp cập nhật thay vì báo lỗi ngay.
     */
    private suspend fun callPairing(baseUrl: String, path: String, body: String, method: String): Response {
        val host = runCatching { baseUrl.toHttpUrl().host }.getOrElse { "" }
        var attempt = 0
        while (true) {
            try {
                return call(baseUrl, path, body, method)
            } catch (error: UnknownHostException) {
                attempt++
                if (attempt >= DNS_RETRY_ATTEMPTS) throw dnsFailure(baseUrl, host, error)
                currentCoroutineContext().ensureActive()
                delay(DNS_RETRY_DELAY_MS * attempt)
            }
        }
    }

    private fun dnsFailure(baseUrl: String, host: String, error: UnknownHostException): IOException {
        val target = host.ifBlank { baseUrl }
        return IOException(
            "Không tìm thấy địa chỉ máy Windows ($target). Hãy kiểm tra kết nối mạng của điện thoại, " +
                "tắt VPN hoặc DNS riêng nếu đang bật, rồi bấm \"Tạo mã mới\" trên máy Windows và quét lại.",
            error,
        )
    }

    private fun call(baseUrl: String, path: String, body: String? = null, method: String = "GET"): Response {
        val base = baseUrl.toHttpUrl()
        val url = base.resolve(path) ?: throw IOException("Địa chỉ API không hợp lệ.")
        val builder = Request.Builder()
            .url(url)
            .header("Accept", "application/json")
            .header("X-Notistalker-Client", "mobile-v1")
            .header("User-Agent", "Notistalker-Android/1.0")
        val verb = httpMethod(method, body)
        if (body != null) {
            builder.method(verb, body.toRequestBody(jsonMediaType))
        } else if (verb != "GET") {
            builder.method(verb, "".toRequestBody(jsonMediaType))
        }
        return okHttpClient.newCall(builder.build()).execute()
    }

    private fun guardedCall(baseUrl: String, path: String, body: String? = null, method: String = "GET"): Response =
        try {
            call(baseUrl, path, body, method)
        } catch (error: UnknownHostException) {
            throw dnsFailure(baseUrl, runCatching { baseUrl.toHttpUrl().host }.getOrElse { "" }, error)
        }

    private fun refreshInternal() {
        val base = store.baseUrl ?: throw SessionExpiredException()
        val response = guardedCall(base, "api/session/refresh", "{}", "POST")
        response.use {
            if (!it.isSuccessful) {
                if (it.code == 401) throw SessionExpiredException()
                throw parseError(it)
            }
        }
    }

    private fun <T> decode(serializer: DeserializationStrategy<T>, response: Response): T {
        val text = response.body?.string() ?: throw IOException("Máy chủ trả về dữ liệu rỗng.")
        return try {
            json.decodeFromString(serializer, text)
        } catch (error: Exception) {
            throw IOException("Phản hồi từ máy Windows không hợp lệ.", error)
        }
    }

    private fun parseError(response: Response): ApiException {
        val text = runCatching { response.body?.string() }.getOrNull().orEmpty()
        val parsed = runCatching { json.decodeFromString(ErrorResponse.serializer(), text) }.getOrNull()
        return ApiException(
            response.code,
            parsed?.code?.takeIf { it.isNotBlank() } ?: "server_error",
            parsed?.message?.takeIf { it.isNotBlank() } ?: "Không thể kết nối máy Windows (HTTP ${response.code}).",
        )
    }

    private fun String.urlEncode(): String = java.net.URLEncoder.encode(this, "UTF-8")

    private companion object {
        const val DNS_RETRY_ATTEMPTS = 6
        const val DNS_RETRY_DELAY_MS = 1_500L
    }
}
