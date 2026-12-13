package com.notistalker.mobile.ui

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import com.notistalker.mobile.data.ApiClient
import com.notistalker.mobile.data.Bootstrap
import com.notistalker.mobile.data.ConversationDto
import com.notistalker.mobile.data.DownloadLimits
import com.notistalker.mobile.data.MediaDto
import com.notistalker.mobile.data.MediaSaver
import com.notistalker.mobile.data.MessageDto
import com.notistalker.mobile.data.PairingLinkParser
import com.notistalker.mobile.data.PersistentCookieJar
import com.notistalker.mobile.data.SavedMediaResult
import com.notistalker.mobile.data.SecureStore
import com.notistalker.mobile.data.SessionExpiredException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

enum class Screen { PAIR, HOME, CHATS, CHAT, SETTINGS }
enum class ConversationFilter { ALL, UNREAD, RECALLED }
enum class ThemeMode(val storageKey: String) {
    SYSTEM("system"),
    LIGHT("light"),
    DARK("dark"),
    ;

    companion object {
        fun fromKey(key: String): ThemeMode = entries.firstOrNull { it.storageKey == key } ?: SYSTEM
    }
}

data class LimitDraft(
    val imageMiB: Int = 25,
    val fileMiB: Int = 100,
    val videoMiB: Int = 250,
)

data class UiState(
    val screen: Screen = Screen.PAIR,
    val lastTab: Screen = Screen.HOME,
    val backTab: Screen = Screen.HOME,
    val bootstrap: Bootstrap? = null,
    val conversations: List<ConversationDto> = emptyList(),
    val activeThread: ConversationDto? = null,
    val messages: List<MessageDto> = emptyList(),
    val conversationCursor: String = "",
    val conversationHasMore: Boolean = false,
    val messageCursor: String = "",
    val messageHasMore: Boolean = false,
    val search: String = "",
    val filter: ConversationFilter = ConversationFilter.ALL,
    val threadSearch: String = "",
    val threadRecalledOnly: Boolean = false,
    val loadingHome: Boolean = false,
    val isRefreshing: Boolean = false,
    val loadingConversations: Boolean = false,
    val loadingMessages: Boolean = false,
    val pairing: Boolean = false,
    val commandPending: Boolean = false,
    val savingLimits: Boolean = false,
    val markingRead: Boolean = false,
    val revoking: Boolean = false,
    val requestingMediaIds: Set<String> = emptySet(),
    val limits: LimitDraft = LimitDraft(),
    val limitsDirty: Boolean = false,
    val themeMode: ThemeMode = ThemeMode.SYSTEM,
    val screenShield: Boolean = true,
    val error: String = "",
    val message: String = "",
)

class MainViewModel(application: Application) : AndroidViewModel(application) {
    private val store = SecureStore(application)
    private val cookieJar = PersistentCookieJar(store.preferencesForCookies)
    val api = ApiClient(store, cookieJar)

    private val _state = MutableStateFlow(
        UiState(
            screen = if (store.baseUrl == null) Screen.PAIR else Screen.HOME,
            themeMode = ThemeMode.fromKey(store.themeMode),
            screenShield = store.screenShield,
        ),
    )
    val state: StateFlow<UiState> = _state.asStateFlow()

    private var pollingJob: Job? = null
    private var searchJob: Job? = null
    private var threadSearchJob: Job? = null
    private var refreshJob: Job? = null
    private var conversationsJob: Job? = null
    private var messagesJob: Job? = null
    private var refreshRequestId = 0L
    private var conversationRequestId = 0L
    private var messageRequestId = 0L

    init {
        if (store.baseUrl != null) {
            refreshAll(showSkeleton = true)
            startPolling()
        }
    }

    fun pair(rawLink: String) {
        if (_state.value.pairing) return
        val link = try {
            PairingLinkParser.parse(rawLink)
        } catch (error: Exception) {
            _state.update { it.copy(error = error.message ?: "Liên kết không hợp lệ.") }
            return
        }
        viewModelScope.launch {
            _state.update { it.copy(pairing = true, error = "") }
            try {
                api.pair(link)
                _state.update {
                    it.copy(
                        screen = Screen.HOME,
                        lastTab = Screen.HOME,
                        message = "Đã ghép nối thiết bị thành công.",
                    )
                }
                refreshAll(showSkeleton = true)
                startPolling()
            } catch (error: Exception) {
                fail(error)
            } finally {
                _state.update { it.copy(pairing = false) }
            }
        }
    }

    fun refreshAll(showSkeleton: Boolean = false) {
        val requestId = ++refreshRequestId
        conversationRequestId++
        refreshJob?.cancel()
        conversationsJob?.cancel()
        refreshJob = viewModelScope.launch {
            val isPull = !showSkeleton && _state.value.bootstrap != null
            _state.update {
                it.copy(
                    loadingHome = showSkeleton || it.bootstrap == null,
                    loadingConversations = false,
                    isRefreshing = isPull,
                    error = "",
                )
            }
            try {
                val bootstrap = api.bootstrap()
                val conversations = api.conversations(query = "", recalledOnly = false, unreadOnly = false)
                _state.update {
                    if (refreshRequestId != requestId) {
                        it
                    } else {
                        it.copy(
                            bootstrap = bootstrap,
                            conversations = conversations.items,
                            conversationCursor = conversations.nextCursor,
                            conversationHasMore = conversations.hasMore,
                            limits = if (it.limitsDirty) it.limits else bootstrap.limits.toLimitDraft(),
                        )
                    }
                }
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                if (refreshRequestId == requestId) fail(error)
            } finally {
                if (refreshRequestId == requestId) {
                    _state.update { it.copy(loadingHome = false, isRefreshing = false) }
                }
            }
        }
    }

    fun navigate(screen: Screen) {
        if (screen !in setOf(Screen.HOME, Screen.CHATS, Screen.SETTINGS) || _state.value.screen == screen) return
        _state.update {
            val origin = if (it.screen in setOf(Screen.HOME, Screen.CHATS, Screen.SETTINGS)) it.screen else it.lastTab
            it.copy(screen = screen, lastTab = screen, backTab = origin, error = "")
        }
        when (screen) {
            Screen.HOME -> refreshAll()
            Screen.CHATS -> loadConversations(reset = true)
            else -> Unit
        }
    }

    fun openThread(thread: ConversationDto) {
        messagesJob?.cancel()
        threadSearchJob?.cancel()
        val previousScreen = _state.value.screen
        val returnTab = if (previousScreen in setOf(Screen.HOME, Screen.CHATS)) previousScreen else _state.value.lastTab
        _state.update {
            it.copy(
                screen = Screen.CHAT,
                lastTab = returnTab,
                activeThread = thread,
                messages = emptyList(),
                messageCursor = "",
                messageHasMore = true,
                threadSearch = "",
                threadRecalledOnly = false,
                loadingMessages = false,
                error = "",
            )
        }
        loadMessages(prepend = false)
        if (thread.unreadCount > 0) {
            setThreadRead(thread.threadId, isRead = true, silent = true)
        }
    }

    fun openChatsWithFilter(filter: ConversationFilter) {
        val previousScreen = _state.value.screen
        val backTab = if (previousScreen == Screen.CHATS) {
            _state.value.backTab
        } else {
            if (previousScreen in setOf(Screen.HOME, Screen.CHATS, Screen.SETTINGS)) previousScreen else _state.value.lastTab
        }
        _state.update {
            it.copy(
                screen = Screen.CHATS,
                lastTab = Screen.CHATS,
                backTab = backTab,
                filter = filter,
                error = "",
            )
        }
        loadConversations(reset = true)
    }

    fun backFromChat() {
        messagesJob?.cancel()
        threadSearchJob?.cancel()
        _state.update {
            it.copy(
                screen = it.lastTab,
                loadingMessages = false,
                threadSearch = "",
                threadRecalledOnly = false,
                error = "",
            )
        }
    }

    fun backFromTab() {
        val current = _state.value
        val target = if (current.backTab != current.screen && current.backTab in setOf(Screen.HOME, Screen.CHATS, Screen.SETTINGS)) {
            current.backTab
        } else {
            Screen.HOME
        }
        _state.update {
            it.copy(screen = target, lastTab = target, backTab = Screen.HOME, error = "")
        }
        when (target) {
            Screen.HOME -> refreshAll()
            Screen.CHATS -> loadConversations(reset = true)
            else -> Unit
        }
    }

    fun updateSearch(value: String) {
        _state.update { it.copy(search = value) }
        searchJob?.cancel()
        searchJob = viewModelScope.launch {
            delay(280)
            loadConversations(reset = true)
        }
    }

    fun setFilter(filter: ConversationFilter) {
        if (_state.value.filter == filter) return
        _state.update { it.copy(filter = filter) }
        loadConversations(reset = true)
    }

    fun updateThreadSearch(value: String) {
        _state.update { it.copy(threadSearch = value) }
        threadSearchJob?.cancel()
        threadSearchJob = viewModelScope.launch {
            delay(280)
            reloadThreadMessages()
        }
    }

    fun toggleThreadRecalledOnly() {
        _state.update { it.copy(threadRecalledOnly = !it.threadRecalledOnly) }
        reloadThreadMessages()
    }

    private fun reloadThreadMessages() {
        messagesJob?.cancel()
        _state.update {
            it.copy(
                messages = emptyList(),
                messageCursor = "",
                messageHasMore = true,
                loadingMessages = false,
                error = "",
            )
        }
        loadMessages(prepend = false)
    }

    fun loadConversations(reset: Boolean, refreshing: Boolean = false) {
        if (!reset && _state.value.loadingConversations) return
        val snapshot = _state.value
        val requestId = ++conversationRequestId
        if (reset) conversationsJob?.cancel()
        conversationsJob = viewModelScope.launch {
            _state.update {
                it.copy(
                    loadingConversations = true,
                    isRefreshing = refreshing,
                    error = if (reset) "" else it.error,
                )
            }
            try {
                val response = api.conversations(
                    query = snapshot.search,
                    recalledOnly = snapshot.filter == ConversationFilter.RECALLED,
                    unreadOnly = snapshot.filter == ConversationFilter.UNREAD,
                    before = if (reset) null else snapshot.conversationCursor,
                )
                _state.update { state ->
                    val stale = conversationRequestId != requestId ||
                        state.search != snapshot.search ||
                        state.filter != snapshot.filter ||
                        (!reset && state.conversationCursor != snapshot.conversationCursor)
                    if (stale) {
                        state
                    } else {
                        state.copy(
                            conversations = if (reset) response.items else (state.conversations + response.items).distinctBy { item -> item.threadId },
                            conversationCursor = response.nextCursor,
                            conversationHasMore = response.hasMore,
                        )
                    }
                }
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                if (conversationRequestId == requestId) fail(error)
            } finally {
                if (conversationRequestId == requestId) {
                    _state.update { it.copy(loadingConversations = false, isRefreshing = false) }
                }
            }
        }
    }

    fun loadMessages(prepend: Boolean) {
        val snapshot = _state.value
        val thread = snapshot.activeThread ?: return
        if (snapshot.loadingMessages) return
        if (prepend && (!snapshot.messageHasMore || snapshot.messageCursor.isBlank())) return

        val requestId = ++messageRequestId
        messagesJob = viewModelScope.launch {
            _state.update { it.copy(loadingMessages = true, error = if (!prepend) "" else it.error) }
            try {
                val response = api.messages(
                    threadId = thread.threadId,
                    before = if (prepend) snapshot.messageCursor else null,
                    recalledOnly = snapshot.threadRecalledOnly,
                    query = snapshot.threadSearch,
                )
                _state.update { state ->
                    if (messageRequestId != requestId ||
                        state.activeThread?.threadId != thread.threadId ||
                        state.threadSearch != snapshot.threadSearch ||
                        state.threadRecalledOnly != snapshot.threadRecalledOnly
                    ) {
                        return@update state
                    }
                    val merged = if (prepend) {
                        mergeMessages(response.items, state.messages)
                    } else {
                        mergeMessages(state.messages, response.items)
                    }
                    state.copy(
                        messages = merged,
                        messageCursor = if (prepend || state.messageCursor.isBlank()) response.nextCursor else state.messageCursor,
                        messageHasMore = if (prepend || state.messages.isEmpty()) response.hasMore else state.messageHasMore,
                    )
                }
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                if (messageRequestId == requestId) fail(error)
            } finally {
                if (messageRequestId == requestId) {
                    _state.update { it.copy(loadingMessages = false) }
                }
            }
        }
    }

    fun markAllRead() {
        if (_state.value.markingRead) return
        viewModelScope.launch {
            _state.update { it.copy(markingRead = true, error = "") }
            try {
                api.markAllRead()
                _state.update { state ->
                    val updatedConversations = if (state.filter == ConversationFilter.UNREAD) {
                        emptyList()
                    } else {
                        state.conversations.map { it.copy(unreadCount = 0) }
                    }
                    state.copy(
                        bootstrap = state.bootstrap?.let { b ->
                            b.copy(summary = b.summary.copy(unread = 0))
                        },
                        conversations = updatedConversations,
                        activeThread = state.activeThread?.copy(unreadCount = 0),
                        messages = state.messages.map { it.copy(isRead = true) },
                        message = "Đã đánh dấu tất cả là đã đọc.",
                    )
                }
            } catch (error: Exception) {
                fail(error)
            } finally {
                _state.update { it.copy(markingRead = false) }
            }
        }
    }

    fun setThreadRead(threadId: String, isRead: Boolean, silent: Boolean = false) {
        viewModelScope.launch {
            try {
                api.setThreadRead(threadId, isRead)
                val bootstrap = runCatching { api.bootstrap() }.getOrNull()
                _state.update { state ->
                    val updatedList = state.conversations.map { conv ->
                        if (conv.threadId == threadId) {
                            conv.copy(unreadCount = if (isRead) 0 else conv.unreadCount.coerceAtLeast(1))
                        } else {
                            conv
                        }
                    }.let { list ->
                        if (isRead && state.filter == ConversationFilter.UNREAD) {
                            list.filterNot { it.threadId == threadId }
                        } else {
                            list
                        }
                    }
                    state.copy(
                        bootstrap = bootstrap ?: state.bootstrap,
                        conversations = updatedList,
                        activeThread = if (state.activeThread?.threadId == threadId) {
                            state.activeThread.copy(unreadCount = if (isRead) 0 else state.activeThread.unreadCount.coerceAtLeast(1))
                        } else {
                            state.activeThread
                        },
                        messages = if (state.activeThread?.threadId == threadId && isRead) {
                            state.messages.map { it.copy(isRead = true) }
                        } else {
                            state.messages
                        },
                        message = if (silent) {
                            state.message
                        } else if (isRead) {
                            "Đã đánh dấu hội thoại đã đọc."
                        } else {
                            "Đã đánh dấu chưa đọc."
                        },
                    )
                }
            } catch (error: Exception) {
                if (!silent) fail(error)
            }
        }
    }

    fun setMessageRead(messageId: String, isRead: Boolean) {
        viewModelScope.launch {
            try {
                api.setMessageRead(messageId, isRead)
                val bootstrap = runCatching { api.bootstrap() }.getOrNull()
                _state.update { state ->
                    state.copy(
                        bootstrap = bootstrap ?: state.bootstrap,
                        messages = state.messages.map { m ->
                            if (m.id == messageId) m.copy(isRead = isRead) else m
                        },
                        message = if (isRead) "Đã đánh dấu tin nhắn đã đọc." else "Đã đánh dấu tin nhắn chưa đọc.",
                    )
                }
            } catch (error: Exception) {
                fail(error)
            }
        }
    }

    fun requestMediaDownload(mediaId: String) {
        if (mediaId in _state.value.requestingMediaIds) return
        viewModelScope.launch {
            _state.update { it.copy(requestingMediaIds = it.requestingMediaIds + mediaId, error = "") }
            try {
                api.requestMediaDownload(mediaId)
                _state.update { state ->
                    state.copy(
                        messages = state.messages.map { msg ->
                            if (msg.media.any { it.id == mediaId }) {
                                msg.copy(
                                    media = msg.media.map { m ->
                                        if (m.id == mediaId && !m.available) m.copy(state = "downloading") else m
                                    },
                                )
                            } else {
                                msg
                            }
                        },
                        message = "Đã yêu cầu máy Windows tải tệp.",
                    )
                }
                val threadId = _state.value.activeThread?.threadId
                if (threadId != null) {
                    repeat(5) {
                        delay(2000)
                        val snap = _state.value
                        if (snap.screen != Screen.CHAT || snap.activeThread?.threadId != threadId) return@launch
                        val latest = api.messages(
                            threadId = threadId,
                            limit = 50,
                            before = null,
                            recalledOnly = snap.threadRecalledOnly,
                            query = snap.threadSearch,
                        )
                        _state.update { cur ->
                            if (cur.screen == Screen.CHAT && cur.activeThread?.threadId == threadId) {
                                cur.copy(messages = mergeMessages(cur.messages, latest.items))
                            } else {
                                cur
                            }
                        }
                        val becameAvailable = latest.items
                            .flatMap { it.media }
                            .firstOrNull { it.id == mediaId }
                            ?.available == true
                        if (becameAvailable) return@launch
                    }
                }
            } catch (error: Exception) {
                fail(error)
            } finally {
                _state.update { it.copy(requestingMediaIds = it.requestingMediaIds - mediaId) }
            }
        }
    }

    fun setConnection(connect: Boolean) {
        if (_state.value.commandPending) return
        viewModelScope.launch {
            _state.update { it.copy(commandPending = true, error = "") }
            try {
                api.setConnection(connect)
                _state.update {
                    it.copy(
                        message = if (connect) "Đã gửi lệnh bật bộ thu Zalo." else "Đã tạm dừng bộ thu Zalo.",
                    )
                }
                delay(700)
                val bootstrap = api.bootstrap()
                _state.update { it.copy(bootstrap = bootstrap) }
            } catch (error: Exception) {
                fail(error)
            } finally {
                _state.update { it.copy(commandPending = false) }
            }
        }
    }

    fun updateLimits(imageMiB: Int, fileMiB: Int, videoMiB: Int) {
        val draft = LimitDraft(imageMiB, fileMiB, videoMiB)
        val serverDraft = _state.value.bootstrap?.limits?.toLimitDraft()
        _state.update {
            it.copy(
                limits = draft,
                limitsDirty = serverDraft == null || draft != serverDraft,
            )
        }
    }

    fun discardLimitChanges() {
        val serverDraft = _state.value.bootstrap?.limits?.toLimitDraft() ?: return
        _state.update { it.copy(limits = serverDraft, limitsDirty = false) }
    }

    fun saveLimits() {
        if (_state.value.savingLimits) return
        val draft = _state.value.limits
        viewModelScope.launch {
            _state.update { it.copy(savingLimits = true, error = "") }
            try {
                val response = api.saveLimits(draft.imageMiB, draft.fileMiB, draft.videoMiB)
                _state.update {
                    it.copy(
                        bootstrap = it.bootstrap?.copy(limits = response.limits),
                        limits = response.limits.toLimitDraft(),
                        limitsDirty = false,
                        message = "Đã lưu giới hạn tự động tải.",
                    )
                }
            } catch (error: Exception) {
                fail(error)
            } finally {
                _state.update { it.copy(savingLimits = false) }
            }
        }
    }

    fun setThemeMode(mode: ThemeMode) {
        store.themeMode = mode.storageKey
        _state.update { it.copy(themeMode = mode) }
    }

    fun setScreenShield(enabled: Boolean) {
        store.screenShield = enabled
        _state.update {
            it.copy(
                screenShield = enabled,
                message = if (enabled) "Đã bật chống chụp màn hình." else "Đã tắt chống chụp màn hình.",
            )
        }
    }

    fun revokeDevice() {
        if (_state.value.revoking) return
        viewModelScope.launch {
            _state.update { it.copy(revoking = true, error = "") }
            try {
                api.revoke()
                api.clearSession()
                resetToPair("Đã thu hồi thiết bị. Quét mã QR mới để kết nối lại.")
            } catch (error: Exception) {
                fail(error)
            } finally {
                _state.update { it.copy(revoking = false) }
            }
        }
    }

    fun useDifferentLink() {
        api.clearSession()
        resetToPair("Quét hoặc dán liên kết Cloudflare mới từ máy Windows.")
    }

    suspend fun saveMedia(media: MediaDto): SavedMediaResult = MediaSaver.save(getApplication(), media, api)

    suspend fun cacheMediaForShare(media: MediaDto): SavedMediaResult = MediaSaver.cacheForShare(getApplication(), media, api)

    fun showMessage(msg: String) {
        _state.update { it.copy(message = msg) }
    }

    fun clearMessage() {
        _state.update { it.copy(message = "") }
    }

    fun clearError() {
        _state.update { it.copy(error = "") }
    }

    fun showError(message: String) {
        _state.update { it.copy(error = message) }
    }

    private fun resetToPair(message: String) {
        refreshRequestId++
        conversationRequestId++
        messageRequestId++
        pollingJob?.cancel()
        searchJob?.cancel()
        threadSearchJob?.cancel()
        refreshJob?.cancel()
        conversationsJob?.cancel()
        messagesJob?.cancel()
        _state.update {
            UiState(
                screen = Screen.PAIR,
                themeMode = it.themeMode,
                screenShield = it.screenShield,
                message = message,
            )
        }
    }

    private fun fail(error: Exception) {
        if (error is SessionExpiredException) {
            api.clearSession()
            resetToPair("Phiên đã hết hạn hoặc bị thu hồi. Hãy quét mã QR mới.")
            return
        }
        _state.update { it.copy(error = error.message ?: "Không thể kết nối máy Windows.") }
    }

    private fun startPolling() {
        if (pollingJob?.isActive == true) return
        pollingJob = viewModelScope.launch {
            while (isActive) {
                delay(15_000)
                val snapshot = _state.value
                if (store.baseUrl == null || snapshot.screen == Screen.PAIR) continue
                try {
                    val bootstrap = api.bootstrap()
                    _state.update {
                        it.copy(
                            bootstrap = bootstrap,
                            limits = if (it.limitsDirty) it.limits else bootstrap.limits.toLimitDraft(),
                        )
                    }
                    val canRefreshConversations = snapshot.screen == Screen.HOME ||
                        (snapshot.screen == Screen.CHATS && snapshot.search.isBlank())
                    if (canRefreshConversations &&
                        snapshot.conversations.size <= 50 &&
                        !snapshot.loadingConversations
                    ) {
                        val recalledOnly = snapshot.screen == Screen.CHATS && snapshot.filter == ConversationFilter.RECALLED
                        val unreadOnly = snapshot.screen == Screen.CHATS && snapshot.filter == ConversationFilter.UNREAD
                        val conversations = api.conversations("", recalledOnly, unreadOnly)
                        _state.update {
                            val sameContext = it.screen == snapshot.screen &&
                                (it.screen == Screen.HOME || (it.search.isBlank() && it.filter == snapshot.filter))
                            if (sameContext && !it.loadingConversations && it.conversations.size <= 50) {
                                it.copy(
                                    conversations = conversations.items,
                                    conversationCursor = conversations.nextCursor,
                                    conversationHasMore = conversations.hasMore,
                                )
                            } else {
                                it
                            }
                        }
                    } else if (snapshot.screen == Screen.CHAT &&
                        snapshot.activeThread != null &&
                        !snapshot.loadingMessages
                    ) {
                        val threadId = snapshot.activeThread.threadId
                        val latest = api.messages(
                            threadId = threadId,
                            limit = 50,
                            before = null,
                            recalledOnly = snapshot.threadRecalledOnly,
                            query = snapshot.threadSearch,
                        )
                        _state.update { state ->
                            if (state.screen == Screen.CHAT &&
                                state.activeThread?.threadId == threadId &&
                                state.threadSearch == snapshot.threadSearch &&
                                state.threadRecalledOnly == snapshot.threadRecalledOnly
                            ) {
                                state.copy(messages = mergeMessages(state.messages, latest.items))
                            } else {
                                state
                            }
                        }
                    }
                } catch (error: Exception) {
                    if (error is SessionExpiredException) {
                        api.clearSession()
                        resetToPair("Phiên đã hết hạn. Hãy quét mã QR mới.")
                        break
                    }
                }
            }
        }
    }

    private fun mergeMessages(older: List<MessageDto>, newer: List<MessageDto>): List<MessageDto> {
        if (older.isEmpty()) return newer
        if (newer.isEmpty()) return older
        val byId = LinkedHashMap<String, MessageDto>(older.size + newer.size)
        older.forEach { byId[it.id] = it }
        newer.forEach { byId[it.id] = it }
        return byId.values.sortedWith(compareBy<MessageDto> { it.timestamp }.thenBy { it.receivedTimestamp })
    }

    class Factory(private val application: Application) : ViewModelProvider.Factory {
        override fun <T : androidx.lifecycle.ViewModel> create(modelClass: Class<T>): T {
            if (modelClass.isAssignableFrom(MainViewModel::class.java)) {
                @Suppress("UNCHECKED_CAST")
                return MainViewModel(application) as T
            }
            throw IllegalArgumentException("Unknown ViewModel class")
        }
    }
}

private fun DownloadLimits.toLimitDraft() = LimitDraft(
    imageMiB = (imageLimit / (1024 * 1024)).toInt().coerceAtLeast(1),
    fileMiB = (fileLimit / (1024 * 1024)).toInt().coerceAtLeast(1),
    videoMiB = (videoLimit / (1024 * 1024)).toInt().coerceAtLeast(1),
)
