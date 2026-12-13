package com.notistalker.mobile.ui.screens

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.DoneAll
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.MarkChatRead
import androidx.compose.material.icons.filled.MarkChatUnread
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.SearchOff
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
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
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.notistalker.mobile.data.ConversationDto
import com.notistalker.mobile.ui.ConversationFilter
import com.notistalker.mobile.ui.MainViewModel
import com.notistalker.mobile.ui.UiState
import com.notistalker.mobile.ui.components.ConversationRow
import com.notistalker.mobile.ui.components.ConversationSkeletonList
import com.notistalker.mobile.ui.components.ErrorBanner
import com.notistalker.mobile.ui.components.formatNumber
import com.notistalker.mobile.ui.theme.LocalNotistalkerColors

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatsScreen(
    state: UiState,
    viewModel: MainViewModel,
    modifier: Modifier = Modifier,
) {
    val extended = LocalNotistalkerColors.current
    val haptic = LocalHapticFeedback.current
    val listState = rememberLazyListState()
    var actionTarget by remember { mutableStateOf<ConversationDto?>(null) }

    val shouldLoadMore by remember(state.conversations.size, state.conversationHasMore, state.loadingConversations) {
        derivedStateOf {
            if (!state.conversationHasMore || state.loadingConversations || state.conversations.isEmpty()) {
                false
            } else {
                val lastVisible = listState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0
                lastVisible >= (listState.layoutInfo.totalItemsCount - 4).coerceAtLeast(1)
            }
        }
    }

    LaunchedEffect(shouldLoadMore) {
        if (shouldLoadMore) {
            viewModel.loadConversations(reset = false)
        }
    }

    val unreadTotal = state.bootstrap?.summary?.unread ?: 0
    val recalledTotal = state.bootstrap?.summary?.recalled ?: 0

    PullToRefreshBox(
        isRefreshing = state.isRefreshing,
        onRefresh = { viewModel.loadConversations(reset = true, refreshing = true) },
        modifier = modifier.fillMaxSize(),
    ) {
        Column(modifier = Modifier.fillMaxSize()) {
            // Header + Search + Filter cố định trên nền Surface sạch
            Surface(
                color = MaterialTheme.colorScheme.surface,
            ) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .statusBarsPadding()
                        .padding(horizontal = 16.dp)
                        .padding(top = 12.dp, bottom = 10.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Column {
                            Text("Kho tin nhắn", style = MaterialTheme.typography.headlineMedium)
                            val countSuffix = if (state.conversationHasMore) "+" else ""
                            Text(
                                "${formatNumber(state.conversations.size)}$countSuffix hội thoại",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        if (unreadTotal > 0) {
                            Surface(
                                onClick = {
                                    haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                    viewModel.markAllRead()
                                },
                                enabled = !state.markingRead,
                                shape = CircleShape,
                                color = extended.unreadSurface,
                            ) {
                                Row(
                                    modifier = Modifier.padding(horizontal = 11.dp, vertical = 7.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                                ) {
                                    Icon(
                                        Icons.Filled.DoneAll,
                                        contentDescription = null,
                                        tint = extended.unreadAccent,
                                        modifier = Modifier.size(16.dp),
                                    )
                                    Text(
                                        "Đọc hết",
                                        style = MaterialTheme.typography.labelMedium,
                                        color = extended.unreadAccent,
                                    )
                                }
                            }
                        }
                    }

                    OutlinedTextField(
                        value = state.search,
                        onValueChange = viewModel::updateSearch,
                        modifier = Modifier.fillMaxWidth(),
                        placeholder = { Text("Tìm tên hội thoại hoặc nội dung...") },
                        leadingIcon = { Icon(Icons.Filled.Search, contentDescription = null) },
                        trailingIcon = {
                            AnimatedVisibility(visible = state.search.isNotEmpty()) {
                                IconButton(onClick = { viewModel.updateSearch("") }) {
                                    Icon(Icons.Filled.Close, contentDescription = "Xóa tìm kiếm")
                                }
                            }
                        },
                        singleLine = true,
                        shape = CircleShape,
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedContainerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f),
                            unfocusedContainerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f),
                            focusedBorderColor = MaterialTheme.colorScheme.primary,
                            unfocusedBorderColor = extended.cardBorder,
                        ),
                    )

                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .horizontalScroll(rememberScrollState()),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        FilterChip(
                            selected = state.filter == ConversationFilter.ALL,
                            onClick = {
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                viewModel.setFilter(ConversationFilter.ALL)
                            },
                            label = { Text("Tất cả") },
                            shape = CircleShape,
                        )
                        FilterChip(
                            selected = state.filter == ConversationFilter.UNREAD,
                            onClick = {
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                viewModel.setFilter(ConversationFilter.UNREAD)
                            },
                            leadingIcon = {
                                Icon(Icons.Filled.MarkChatUnread, contentDescription = null, modifier = Modifier.size(16.dp))
                            },
                            label = {
                                Text(
                                    if (unreadTotal > 0) "Chưa đọc (${formatNumber(unreadTotal)})" else "Chưa đọc",
                                )
                            },
                            shape = CircleShape,
                            colors = FilterChipDefaults.filterChipColors(
                                selectedContainerColor = extended.unreadSurface,
                                selectedLabelColor = extended.unreadAccent,
                                selectedLeadingIconColor = extended.unreadAccent,
                            ),
                        )
                        FilterChip(
                            selected = state.filter == ConversationFilter.RECALLED,
                            onClick = {
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                viewModel.setFilter(ConversationFilter.RECALLED)
                            },
                            leadingIcon = {
                                Icon(Icons.Filled.History, contentDescription = null, modifier = Modifier.size(16.dp))
                            },
                            label = {
                                Text(
                                    if (recalledTotal > 0) "Thu hồi (${formatNumber(recalledTotal)})" else "Đã thu hồi",
                                )
                            },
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

            if (state.error.isNotBlank()) {
                ErrorBanner(
                    message = state.error,
                    onRetry = {
                        viewModel.clearError()
                        viewModel.loadConversations(reset = true)
                    },
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                )
            }

            if (state.loadingConversations && state.conversations.isEmpty()) {
                ConversationSkeletonList()
            } else if (state.conversations.isEmpty()) {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .padding(32.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Column(
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Surface(
                            shape = CircleShape,
                            color = MaterialTheme.colorScheme.surfaceVariant,
                            modifier = Modifier.size(60.dp),
                        ) {
                            Box(contentAlignment = Alignment.Center) {
                                Icon(
                                    Icons.Filled.SearchOff,
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.size(28.dp),
                                )
                            }
                        }
                        Text("Không có hội thoại phù hợp", style = MaterialTheme.typography.titleMedium)
                        Text(
                            if (state.search.isNotBlank() || state.filter != ConversationFilter.ALL) {
                                "Thử xóa bộ lọc hoặc tìm bằng từ khóa khác."
                            } else {
                                "Tin nhắn mới từ Zalo trên máy Windows sẽ tự xuất hiện tại đây."
                            },
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            textAlign = TextAlign.Center,
                        )
                        if (state.search.isNotBlank() || state.filter != ConversationFilter.ALL) {
                            TextButton(
                                onClick = {
                                    viewModel.updateSearch("")
                                    viewModel.setFilter(ConversationFilter.ALL)
                                },
                            ) {
                                Text("Xóa bộ lọc")
                            }
                        }
                    }
                }
            } else {
                // Danh sách liền mạch hiện đại — không còn lỗi viền kép giữa các dòng
                LazyColumn(
                    state = listState,
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(vertical = 8.dp),
                ) {
                    itemsIndexed(
                        items = state.conversations,
                        key = { _, item -> item.threadId },
                    ) { index, conversation ->
                        val isLast = index == state.conversations.lastIndex
                        Surface(
                            color = MaterialTheme.colorScheme.surface,
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column {
                                ConversationRow(
                                    conversation = conversation,
                                    api = viewModel.api,
                                    onClick = { viewModel.openThread(conversation) },
                                    onLongClick = {
                                        haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                                        actionTarget = conversation
                                    },
                                )
                                if (!isLast) {
                                    HorizontalDivider(
                                        modifier = Modifier.padding(start = 76.dp, end = 16.dp),
                                        thickness = 0.7.dp,
                                        color = extended.cardBorder,
                                    )
                                }
                            }
                        }
                    }

                    if (state.loadingConversations) {
                        item(key = "loading_more") {
                            Box(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(18.dp),
                                contentAlignment = Alignment.Center,
                            ) {
                                CircularProgressIndicator(modifier = Modifier.size(24.dp), strokeWidth = 2.5.dp)
                            }
                        }
                    } else {
                        item(key = "footer_hint") {
                            Text(
                                "Nhấn giữ một hội thoại để đánh dấu đã đọc hoặc chưa đọc.",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                textAlign = TextAlign.Center,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(horizontal = 16.dp, vertical = 18.dp),
                            )
                        }
                    }
                }
            }
        }
    }

    actionTarget?.let { target ->
        ModalBottomSheet(
            onDismissRequest = { actionTarget = null },
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(bottom = 24.dp),
            ) {
                Text(
                    target.name,
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.padding(horizontal = 20.dp, vertical = 8.dp),
                )
                HorizontalDivider(color = extended.cardBorder)
                val markAsRead = target.unreadCount > 0
                ListItem(
                    headlineContent = {
                        Text(if (markAsRead) "Đánh dấu đã đọc" else "Đánh dấu chưa đọc")
                    },
                    leadingContent = {
                        Icon(
                            if (markAsRead) Icons.Filled.MarkChatRead else Icons.Filled.MarkChatUnread,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.primary,
                        )
                    },
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 6.dp),
                    supportingContent = {
                        Text(
                            if (markAsRead) {
                                "Xóa huy hiệu ${target.unreadCount} tin chưa đọc"
                            } else {
                                "Đưa hội thoại vào danh sách chưa đọc"
                            },
                        )
                    },
                    trailingContent = null,
                )
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 20.dp, vertical = 6.dp),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    TextButton(
                        onClick = { actionTarget = null },
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("Đóng")
                    }
                    Surface(
                        onClick = {
                            actionTarget = null
                            viewModel.setThreadRead(target.threadId, isRead = markAsRead)
                        },
                        shape = RoundedCornerShape(12.dp),
                        color = MaterialTheme.colorScheme.primary,
                        modifier = Modifier.weight(1.4f),
                    ) {
                        Box(
                            modifier = Modifier.padding(vertical = 12.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                if (markAsRead) "Đánh dấu đã đọc" else "Đánh dấu chưa đọc",
                                style = MaterialTheme.typography.labelLarge,
                                color = MaterialTheme.colorScheme.onPrimary,
                            )
                        }
                    }
                }
            }
        }
    }
}
