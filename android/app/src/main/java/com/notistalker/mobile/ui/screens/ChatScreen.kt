package com.notistalker.mobile.ui.screens

import android.content.Intent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.ArrowDownward
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.DoneAll
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.MarkChatRead
import androidx.compose.material.icons.filled.MarkChatUnread
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.FloatingActionButton
import androidx.compose.material3.FloatingActionButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.notistalker.mobile.data.MediaDto
import com.notistalker.mobile.data.MessageDto
import com.notistalker.mobile.ui.MainViewModel
import com.notistalker.mobile.ui.UiState
import com.notistalker.mobile.ui.components.Avatar
import com.notistalker.mobile.ui.components.ErrorBanner
import com.notistalker.mobile.ui.components.ImageLightboxDialog
import com.notistalker.mobile.ui.components.MediaContent
import com.notistalker.mobile.ui.components.MediaPlayerDialog
import com.notistalker.mobile.ui.components.ShimmerBox
import com.notistalker.mobile.ui.components.formatDateHeader
import com.notistalker.mobile.ui.components.formatDateTime
import com.notistalker.mobile.ui.components.formatTimeOnly
import com.notistalker.mobile.ui.components.isSameDay
import com.notistalker.mobile.ui.components.localDateKey
import com.notistalker.mobile.ui.theme.LocalNotistalkerColors
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private sealed interface ChatItem {
    val key: String

    data class LoadMoreState(
        val loading: Boolean,
        val hasMore: Boolean,
    ) : ChatItem {
        override val key: String = "top_load_state"
    }

    data class DateDivider(
        val label: String,
        override val key: String,
    ) : ChatItem

    data class Bubble(
        val message: MessageDto,
        val isFirstInGroup: Boolean,
        val isLastInGroup: Boolean,
        val showSenderName: Boolean,
    ) : ChatItem {
        override val key: String = message.id
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatScreen(
    state: UiState,
    viewModel: MainViewModel,
    modifier: Modifier = Modifier,
) {
    val conversation = state.activeThread ?: return
    val extended = LocalNotistalkerColors.current
    val haptic = LocalHapticFeedback.current
    val clipboard = LocalClipboardManager.current
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val listState = key(conversation.threadId) { rememberLazyListState() }

    var savingMediaId by remember { mutableStateOf("") }
    var previewImage by remember { mutableStateOf<MediaDto?>(null) }
    var playingMedia by remember { mutableStateOf<MediaDto?>(null) }
    var highlightedMessageId by remember { mutableStateOf("") }
    var recalledCursor by remember(conversation.threadId) { mutableIntStateOf(0) }
    var showSearchBar by remember(conversation.threadId) { mutableStateOf(false) }
    var selectedMessage by remember { mutableStateOf<MessageDto?>(null) }

    // Xây danh sách chuẩn từ cũ -> mới rồi đảo chiều cho LazyColumn(reverseLayout = true)
    // DateDivider dùng key theo ngày (localDateKey) nên luôn ổn định khi tải thêm tin nhắn cũ
    val reversedItems = remember(state.messages, state.loadingMessages, state.messageHasMore, conversation.kind) {
        val chronological = ArrayList<ChatItem>(state.messages.size + 12)
        chronological.add(
            ChatItem.LoadMoreState(
                loading = state.loadingMessages && state.messages.isNotEmpty(),
                hasMore = state.messageHasMore,
            ),
        )
        val msgs = state.messages
        for (i in msgs.indices) {
            val current = msgs[i]
            val prev = msgs.getOrNull(i - 1)
            val next = msgs.getOrNull(i + 1)

            val newDay = prev == null || !isSameDay(prev.timestamp, current.timestamp)
            if (newDay && current.timestamp > 0) {
                chronological.add(
                    ChatItem.DateDivider(
                        label = formatDateHeader(current.timestamp),
                        key = "date_${localDateKey(current.timestamp)}",
                    ),
                )
            }

            val sameAsPrev = prev != null &&
                !newDay &&
                prev.isSelf == current.isSelf &&
                prev.sender == current.sender &&
                (current.timestamp - prev.timestamp) in 0L..180_000L

            val sameAsNext = next != null &&
                isSameDay(current.timestamp, next.timestamp) &&
                next.isSelf == current.isSelf &&
                next.sender == current.sender &&
                (next.timestamp - current.timestamp) in 0L..180_000L

            chronological.add(
                ChatItem.Bubble(
                    message = current,
                    isFirstInGroup = !sameAsPrev,
                    isLastInGroup = !sameAsNext,
                    showSenderName = !current.isSelf && !sameAsPrev && conversation.kind == "group",
                ),
            )
        }
        chronological.asReversed()
    }

    val recalledIndices = remember(reversedItems) {
        reversedItems.mapIndexedNotNull { index, item ->
            if (item is ChatItem.Bubble && item.message.isRecalled) index to item.message.id else null
        }
    }

    val shouldLoadOlder by remember(reversedItems.size, state.messageHasMore, state.loadingMessages) {
        derivedStateOf {
            if (!state.messageHasMore || state.loadingMessages || state.messages.isEmpty()) {
                false
            } else {
                val lastVisible = listState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0
                lastVisible >= (reversedItems.size - 6).coerceAtLeast(1)
            }
        }
    }

    LaunchedEffect(shouldLoadOlder) {
        if (shouldLoadOlder) {
            viewModel.loadMessages(prepend = true)
        }
    }

    LaunchedEffect(highlightedMessageId) {
        if (highlightedMessageId.isNotBlank()) {
            delay(1600)
            highlightedMessageId = ""
        }
    }

    val showScrollToBottom by remember {
        derivedStateOf { listState.firstVisibleItemIndex > 4 }
    }

    fun saveMediaToDevice(media: MediaDto) {
        if (savingMediaId.isNotBlank()) return
        savingMediaId = media.id
        scope.launch {
            try {
                val saved = viewModel.saveMedia(media)
                haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                viewModel.showMessage("Đã lưu ${saved.fileName} vào thiết bị.")
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                viewModel.showError(error.message ?: "Không thể lưu tệp.")
            } finally {
                savingMediaId = ""
            }
        }
    }

    fun shareMediaFromDevice(media: MediaDto) {
        if (savingMediaId.isNotBlank()) return
        savingMediaId = media.id
        scope.launch {
            try {
                val cached = viewModel.cacheMediaForShare(media)
                val send = Intent(Intent.ACTION_SEND).apply {
                    type = cached.mimeType
                    putExtra(Intent.EXTRA_STREAM, cached.uri)
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                context.startActivity(Intent.createChooser(send, "Chia sẻ ${cached.fileName}"))
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                viewModel.showError(error.message ?: "Không thể chia sẻ tệp.")
            } finally {
                savingMediaId = ""
            }
        }
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .navigationBarsPadding()
            .imePadding(),
    ) {
        Surface(color = MaterialTheme.colorScheme.surface) {
            Column {
                TopAppBar(
                    colors = TopAppBarDefaults.topAppBarColors(
                        containerColor = MaterialTheme.colorScheme.surface,
                    ),
                    navigationIcon = {
                        IconButton(onClick = viewModel::backFromChat) {
                            Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Quay lại")
                        }
                    },
                    title = {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Avatar(
                                name = conversation.name,
                                size = 36.dp,
                                isGroup = conversation.kind == "group",
                                avatarHash = conversation.avatarHash,
                                memberAvatarHashes = conversation.memberAvatarHashes,
                                memberCount = conversation.memberCount,
                                api = viewModel.api,
                            )
                            Spacer(Modifier.width(10.dp))
                            Column(modifier = Modifier.weight(1f, fill = false)) {
                                Text(
                                    conversation.name,
                                    style = MaterialTheme.typography.titleMedium,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    buildString {
                                        if (conversation.kind == "group") {
                                            append(if (conversation.memberCount > 0) "${conversation.memberCount} thành viên" else "Nhóm")
                                        } else {
                                            append("Cá nhân")
                                        }
                                        if (conversation.messageCount > 0) {
                                            append(" • ${conversation.messageCount} tin")
                                        }
                                    },
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                        }
                    },
                    actions = {
                        if (recalledIndices.isNotEmpty()) {
                            Surface(
                                onClick = {
                                    haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                    val target = recalledIndices[recalledCursor % recalledIndices.size]
                                    recalledCursor = (recalledCursor + 1) % recalledIndices.size
                                    highlightedMessageId = target.second
                                    scope.launch {
                                        listState.animateScrollToItem(target.first)
                                    }
                                },
                                shape = CircleShape,
                                color = extended.recalledSurface,
                                border = BorderStroke(1.dp, extended.recalledBorder),
                                modifier = Modifier.padding(end = 2.dp),
                            ) {
                                Row(
                                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 5.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(3.dp),
                                ) {
                                    Icon(
                                        Icons.Filled.History,
                                        contentDescription = "Nhảy đến tin đã thu hồi",
                                        tint = extended.recalledAccent,
                                        modifier = Modifier.size(14.dp),
                                    )
                                    Text(
                                        "${recalledIndices.size}",
                                        style = MaterialTheme.typography.labelMedium,
                                        color = extended.recalledAccent,
                                    )
                                }
                            }
                        }
                        IconButton(
                            onClick = {
                                showSearchBar = !showSearchBar
                                if (!showSearchBar && state.threadSearch.isNotBlank()) {
                                    viewModel.updateThreadSearch("")
                                }
                            },
                        ) {
                            Icon(
                                if (showSearchBar) Icons.Filled.Close else Icons.Filled.Search,
                                contentDescription = "Tìm trong hội thoại",
                            )
                        }
                        IconButton(onClick = { viewModel.loadMessages(prepend = false) }) {
                            Icon(Icons.Filled.Refresh, contentDescription = "Làm mới")
                        }
                    },
                )

                // Thanh tìm kiếm & lọc tin thu hồi ngay trong hội thoại
                AnimatedVisibility(visible = showSearchBar || state.threadRecalledOnly) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 14.dp)
                            .padding(bottom = 10.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        if (showSearchBar) {
                            OutlinedTextField(
                                value = state.threadSearch,
                                onValueChange = viewModel::updateThreadSearch,
                                modifier = Modifier.fillMaxWidth(),
                                placeholder = { Text("Tìm nội dung trong đoạn chat này...") },
                                leadingIcon = { Icon(Icons.Filled.Search, contentDescription = null) },
                                trailingIcon = {
                                    if (state.threadSearch.isNotEmpty()) {
                                        IconButton(onClick = { viewModel.updateThreadSearch("") }) {
                                            Icon(Icons.Filled.Close, contentDescription = "Xóa")
                                        }
                                    }
                                },
                                singleLine = true,
                                shape = CircleShape,
                                colors = OutlinedTextFieldDefaults.colors(
                                    focusedContainerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f),
                                    unfocusedContainerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f),
                                    unfocusedBorderColor = extended.cardBorder,
                                ),
                            )
                        }
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            FilterChip(
                                selected = state.threadRecalledOnly,
                                onClick = {
                                    haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                    viewModel.toggleThreadRecalledOnly()
                                },
                                leadingIcon = {
                                    Icon(Icons.Filled.History, contentDescription = null, modifier = Modifier.size(16.dp))
                                },
                                label = { Text("Chỉ xem tin đã thu hồi") },
                                shape = CircleShape,
                                colors = FilterChipDefaults.filterChipColors(
                                    selectedContainerColor = extended.recalledSurface,
                                    selectedLabelColor = extended.recalledAccent,
                                    selectedLeadingIconColor = extended.recalledAccent,
                                ),
                            )
                        }
                    }
                }
                HorizontalDivider(thickness = 0.8.dp, color = extended.cardBorder)
            }
        }

        if (state.error.isNotBlank()) {
            ErrorBanner(
                message = state.error,
                onRetry = {
                    viewModel.clearError()
                    viewModel.loadMessages(prepend = false)
                },
                modifier = Modifier.padding(horizontal = 14.dp, vertical = 8.dp),
            )
        }

        Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
            if (state.loadingMessages && state.messages.isEmpty()) {
                ChatSkeleton()
            } else if (state.messages.isEmpty()) {
                Box(
                    modifier = Modifier.fillMaxSize().padding(32.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        when {
                            state.threadRecalledOnly || state.threadSearch.isNotBlank() ->
                                "Không tìm thấy tin nhắn nào khớp bộ lọc."
                            else ->
                                "Chưa có tin nhắn nào được lưu trong hội thoại này."
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            } else {
                LazyColumn(
                    state = listState,
                    reverseLayout = true,
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 14.dp),
                ) {
                    items(items = reversedItems, key = { it.key }) { item ->
                        when (item) {
                            is ChatItem.LoadMoreState -> {
                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 12.dp),
                                    contentAlignment = Alignment.Center,
                                ) {
                                    if (item.loading) {
                                        CircularProgressIndicator(modifier = Modifier.size(22.dp), strokeWidth = 2.dp)
                                    } else if (!item.hasMore) {
                                        Text(
                                            "Đã hiển thị toàn bộ tin nhắn đã lưu",
                                            style = MaterialTheme.typography.labelSmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                    }
                                }
                            }

                            is ChatItem.DateDivider -> {
                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 12.dp),
                                    contentAlignment = Alignment.Center,
                                ) {
                                    Surface(
                                        shape = CircleShape,
                                        color = MaterialTheme.colorScheme.surfaceVariant,
                                    ) {
                                        Text(
                                            item.label,
                                            style = MaterialTheme.typography.labelSmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
                                        )
                                    }
                                }
                            }

                            is ChatItem.Bubble -> {
                                MessageBubbleRow(
                                    item = item,
                                    viewModel = viewModel,
                                    savingMediaId = savingMediaId,
                                    requestingMediaIds = state.requestingMediaIds,
                                    highlighted = highlightedMessageId == item.message.id,
                                    onLongPress = {
                                        haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                                        selectedMessage = item.message
                                    },
                                    onPreviewImage = { previewImage = it },
                                    onPlayMedia = { playingMedia = it },
                                    onSaveMedia = ::saveMediaToDevice,
                                    onRequestMediaDownload = viewModel::requestMediaDownload,
                                )
                            }
                        }
                    }
                }
            }

            androidx.compose.animation.AnimatedVisibility(
                visible = showScrollToBottom,
                enter = fadeIn(tween(180)) + scaleIn(initialScale = 0.8f),
                exit = fadeOut(tween(150)) + scaleOut(targetScale = 0.8f),
                modifier = Modifier
                    .align(Alignment.BottomEnd)
                    .padding(16.dp),
            ) {
                FloatingActionButton(
                    onClick = {
                        scope.launch { listState.animateScrollToItem(0) }
                    },
                    shape = CircleShape,
                    containerColor = MaterialTheme.colorScheme.surface,
                    contentColor = MaterialTheme.colorScheme.primary,
                    elevation = FloatingActionButtonDefaults.elevation(defaultElevation = 3.dp),
                    modifier = Modifier.size(44.dp),
                ) {
                    Icon(Icons.Filled.ArrowDownward, contentDescription = "Xuống tin mới nhất", modifier = Modifier.size(20.dp))
                }
            }
        }
    }

    selectedMessage?.let { msg ->
        ModalBottomSheet(
            onDismissRequest = { selectedMessage = null },
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(bottom = 24.dp),
            ) {
                Column(modifier = Modifier.padding(horizontal = 20.dp, vertical = 8.dp)) {
                    Text(msg.sender, style = MaterialTheme.typography.titleMedium)
                    Text(
                        buildString {
                            append("Gửi lúc: ${formatDateTime(msg.timestamp)}")
                            if (msg.isRecalled && msg.recalledAt > 0) {
                                append("\nThu hồi lúc: ${formatDateTime(msg.recalledAt)}")
                            }
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(top = 4.dp),
                    )
                }
                HorizontalDivider(color = extended.cardBorder)
                if (msg.text.isNotBlank()) {
                    ListItem(
                        headlineContent = { Text("Sao chép nội dung") },
                        leadingContent = {
                            Icon(Icons.Filled.ContentCopy, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                        },
                        modifier = Modifier.clickable {
                            clipboard.setText(AnnotatedString(msg.text))
                            selectedMessage = null
                            viewModel.showMessage("Đã sao chép nội dung tin nhắn")
                        },
                    )
                }
                ListItem(
                    headlineContent = {
                        Text(if (msg.isRead) "Đánh dấu tin nhắn chưa đọc" else "Đánh dấu tin nhắn đã đọc")
                    },
                    leadingContent = {
                        Icon(
                            if (msg.isRead) Icons.Filled.MarkChatUnread else Icons.Filled.MarkChatRead,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.primary,
                        )
                    },
                    modifier = Modifier.clickable {
                        val nextRead = !msg.isRead
                        selectedMessage = null
                        viewModel.setMessageRead(msg.id, nextRead)
                    },
                )
            }
        }
    }

    previewImage?.let { media ->
        ImageLightboxDialog(
            media = media,
            api = viewModel.api,
            isSaving = savingMediaId == media.id,
            onSave = { saveMediaToDevice(media) },
            onShare = { shareMediaFromDevice(media) },
            onDismiss = { previewImage = null },
        )
    }

    playingMedia?.let { media ->
        MediaPlayerDialog(
            media = media,
            api = viewModel.api,
            isSaving = savingMediaId == media.id,
            onSave = { saveMediaToDevice(media) },
            onDismiss = { playingMedia = null },
        )
    }
}

@OptIn(ExperimentalFoundationApi::class, ExperimentalLayoutApi::class)
@Composable
private fun MessageBubbleRow(
    item: ChatItem.Bubble,
    viewModel: MainViewModel,
    savingMediaId: String,
    requestingMediaIds: Set<String>,
    highlighted: Boolean,
    onLongPress: () -> Unit,
    onPreviewImage: (MediaDto) -> Unit,
    onPlayMedia: (MediaDto) -> Unit,
    onSaveMedia: (MediaDto) -> Unit,
    onRequestMediaDownload: (String) -> Unit,
) {
    val extended = LocalNotistalkerColors.current
    val msg = item.message
    val isUnread = !msg.isRead && !msg.isSelf

    val bubbleShape = if (msg.isSelf) {
        RoundedCornerShape(
            topStart = 18.dp,
            bottomStart = 18.dp,
            topEnd = if (item.isFirstInGroup) 18.dp else 6.dp,
            bottomEnd = if (item.isLastInGroup) 4.dp else 6.dp,
        )
    } else {
        RoundedCornerShape(
            topEnd = 18.dp,
            bottomEnd = 18.dp,
            topStart = if (item.isFirstInGroup) 18.dp else 6.dp,
            bottomStart = if (item.isLastInGroup) 4.dp else 6.dp,
        )
    }

    val containerColor = when {
        msg.isRecalled -> extended.recalledSurface
        msg.isSelf -> extended.bubbleSelf
        else -> extended.bubbleOther
    }
    val textColor = when {
        msg.isSelf && !msg.isRecalled -> extended.onBubbleSelf
        else -> extended.onBubbleOther
    }

    val borderColor by animateColorAsState(
        targetValue = when {
            highlighted -> extended.recalledAccent
            msg.isRecalled -> extended.recalledBorder
            isUnread -> extended.unreadAccent.copy(alpha = 0.6f)
            !msg.isSelf -> extended.cardBorder
            else -> containerColor
        },
        animationSpec = tween(250),
        label = "bubble_border",
    )

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(
                top = if (item.isFirstInGroup) 8.dp else 2.dp,
                bottom = if (item.isLastInGroup) 2.dp else 0.dp,
            ),
        horizontalArrangement = if (msg.isSelf) Arrangement.End else Arrangement.Start,
        verticalAlignment = Alignment.Bottom,
    ) {
        if (!msg.isSelf) {
            if (item.isLastInGroup) {
                Avatar(
                    name = msg.sender,
                    size = 32.dp,
                    avatarHash = msg.senderAvatarHash,
                    isAdmin = msg.senderIsAdmin,
                    api = viewModel.api,
                )
            } else {
                Spacer(Modifier.width(32.dp))
            }
            Spacer(Modifier.width(8.dp))
        }

        Column(
            modifier = Modifier.widthIn(max = 296.dp),
            horizontalAlignment = if (msg.isSelf) Alignment.End else Alignment.Start,
        ) {
            if (item.showSenderName) {
                Text(
                    msg.sender,
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(start = 6.dp, bottom = 3.dp),
                )
            }

            Surface(
                shape = bubbleShape,
                color = containerColor,
                border = BorderStroke(if (highlighted) 2.dp else 1.dp, borderColor),
                modifier = Modifier
                    .clip(bubbleShape)
                    .combinedClickable(
                        onClick = {},
                        onLongClick = onLongPress,
                    ),
            ) {
                Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 9.dp)) {
                    if (isUnread || msg.isRecalled) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            modifier = Modifier.padding(bottom = 5.dp),
                        ) {
                            if (isUnread) {
                                Surface(
                                    shape = CircleShape,
                                    color = extended.unreadAccent,
                                ) {
                                    Text(
                                        "Chưa đọc",
                                        style = MaterialTheme.typography.labelSmall,
                                        color = Color.White,
                                        modifier = Modifier.padding(horizontal = 7.dp, vertical = 1.5.dp),
                                    )
                                }
                            }
                            if (msg.isRecalled) {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                                ) {
                                    Icon(
                                        Icons.Filled.History,
                                        contentDescription = null,
                                        tint = extended.recalledAccent,
                                        modifier = Modifier.size(13.dp),
                                    )
                                    Text(
                                        if (msg.recalledAt > 0) {
                                            "Đã thu hồi • ${formatTimeOnly(msg.recalledAt)}"
                                        } else {
                                            "Tin nhắn đã thu hồi"
                                        },
                                        style = MaterialTheme.typography.labelSmall,
                                        color = extended.recalledAccent,
                                    )
                                }
                            }
                        }
                    }

                    msg.quote?.let { quote ->
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(bottom = 6.dp)
                                .clip(RoundedCornerShape(8.dp))
                                .background(MaterialTheme.colorScheme.surface.copy(alpha = 0.65f))
                                .padding(8.dp),
                        ) {
                            Box(
                                modifier = Modifier
                                    .width(3.dp)
                                    .height(30.dp)
                                    .clip(CircleShape)
                                    .background(if (msg.isRecalled) extended.recalledAccent else MaterialTheme.colorScheme.primary),
                            )
                            Spacer(Modifier.width(8.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                if (quote.senderName.isNotBlank()) {
                                    Text(
                                        quote.senderName,
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.primary,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                                Text(
                                    quote.text.ifBlank { "[Đính kèm]" },
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                        }
                    }

                    if (msg.text.isNotBlank() || msg.media.isEmpty()) {
                        Text(
                            text = msg.text.ifBlank { if (msg.isRecalled) "Tin nhắn đã bị thu hồi" else "Tin nhắn" },
                            style = MaterialTheme.typography.bodyMedium,
                            color = textColor,
                        )
                    }

                    msg.media.forEachIndexed { index, media ->
                        MediaContent(
                            media = media,
                            api = viewModel.api,
                            savingMediaId = savingMediaId,
                            isRequestingDownload = media.id in requestingMediaIds,
                            onPreviewImage = onPreviewImage,
                            onPlayMedia = onPlayMedia,
                            onSave = onSaveMedia,
                            onRequestDownload = onRequestMediaDownload,
                            modifier = Modifier.padding(
                                top = if (msg.text.isNotBlank() || index > 0) 8.dp else 0.dp,
                            ),
                        )
                    }

                    val validReactions = msg.reactions.filter { it.icon.isNotBlank() && it.count > 0 }
                    if (validReactions.isNotEmpty()) {
                        FlowRow(
                            modifier = Modifier.padding(top = 6.dp),
                            horizontalArrangement = Arrangement.spacedBy(5.dp),
                            verticalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            validReactions.take(6).forEach { rx ->
                                Surface(
                                    shape = CircleShape,
                                    color = MaterialTheme.colorScheme.surface.copy(alpha = 0.85f),
                                    border = BorderStroke(0.8.dp, extended.cardBorder),
                                ) {
                                    Text(
                                        "${rx.icon} ${rx.count}",
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurface,
                                        modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp),
                                    )
                                }
                            }
                        }
                    }
                }
            }

            if (item.isLastInGroup || msg.isRecalled) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                    modifier = Modifier.padding(horizontal = 6.dp, vertical = 3.dp),
                ) {
                    Text(
                        formatTimeOnly(msg.timestamp),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    if (msg.isSelf) {
                        Icon(
                            Icons.Filled.DoneAll,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.size(13.dp),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun ChatSkeleton() {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.Bottom,
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row { ShimmerBox(Modifier.width(210.dp).height(46.dp), RoundedCornerShape(16.dp)) }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                ShimmerBox(Modifier.width(170.dp).height(40.dp), RoundedCornerShape(16.dp))
            }
            Row { ShimmerBox(Modifier.width(240.dp).height(64.dp), RoundedCornerShape(16.dp)) }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                ShimmerBox(Modifier.width(200.dp).height(44.dp), RoundedCornerShape(16.dp))
            }
        }
    }
}
