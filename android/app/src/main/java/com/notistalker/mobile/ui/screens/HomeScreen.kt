package com.notistalker.mobile.ui.screens

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.asPaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CloudOff
import androidx.compose.material.icons.filled.DoneAll
import androidx.compose.material.icons.filled.MarkChatUnread
import androidx.compose.material.icons.filled.Power
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.notistalker.mobile.ui.ConversationFilter
import com.notistalker.mobile.ui.MainViewModel
import com.notistalker.mobile.ui.Screen
import com.notistalker.mobile.ui.UiState
import com.notistalker.mobile.ui.components.Avatar
import com.notistalker.mobile.ui.components.BentoMetricCard
import com.notistalker.mobile.ui.components.CollectorVisualStatus
import com.notistalker.mobile.ui.components.ConversationRow
import com.notistalker.mobile.ui.components.ErrorBanner
import com.notistalker.mobile.ui.components.HomeSkeleton
import com.notistalker.mobile.ui.components.StatusPill
import com.notistalker.mobile.ui.components.formatNumber
import com.notistalker.mobile.ui.components.metricIcons
import com.notistalker.mobile.ui.components.resolveCollectorStatus
import com.notistalker.mobile.ui.theme.LocalNotistalkerColors

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HomeScreen(
    state: UiState,
    viewModel: MainViewModel,
    modifier: Modifier = Modifier,
) {
    val extended = LocalNotistalkerColors.current
    val haptic = LocalHapticFeedback.current
    val bootstrap = state.bootstrap
    val topInset = WindowInsets.statusBars.asPaddingValues().calculateTopPadding()

    if (bootstrap == null) {
        if (state.loadingHome) {
            HomeSkeleton(modifier.statusBarsPadding())
        } else {
            Box(
                modifier = modifier
                    .fillMaxSize()
                    .statusBarsPadding()
                    .padding(24.dp),
                contentAlignment = Alignment.Center,
            ) {
                Column(
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Surface(
                        shape = CircleShape,
                        color = MaterialTheme.colorScheme.errorContainer,
                        modifier = Modifier.size(68.dp),
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(
                                Icons.Filled.CloudOff,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onErrorContainer,
                                modifier = Modifier.size(32.dp),
                            )
                        }
                    }
                    Text(
                        "Không kết nối được máy Windows",
                        style = MaterialTheme.typography.titleLarge,
                        textAlign = TextAlign.Center,
                    )
                    Text(
                        state.error.ifBlank { "Kiểm tra lại ứng dụng Notistalker hoặc đường truyền Cloudflare trên máy tính." },
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = TextAlign.Center,
                    )
                    Spacer(Modifier.height(4.dp))
                    Button(
                        onClick = { viewModel.refreshAll(showSkeleton = true) },
                        shape = RoundedCornerShape(14.dp),
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(48.dp),
                    ) {
                        Icon(Icons.Filled.Refresh, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(8.dp))
                        Text("Thử kết nối lại")
                    }
                    OutlinedButton(
                        onClick = viewModel::useDifferentLink,
                        shape = RoundedCornerShape(14.dp),
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(48.dp),
                    ) {
                        Icon(Icons.Filled.QrCodeScanner, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(8.dp))
                        Text("Quét mã QR / liên kết mới")
                    }
                }
            }
        }
        return
    }

    val status = resolveCollectorStatus(bootstrap.capture.state)
    val isOnline = status == CollectorVisualStatus.ONLINE
    val isBusy = status == CollectorVisualStatus.BUSY
    val unreadCount = bootstrap.summary.unread
    val recalledCount = bootstrap.summary.recalled

    PullToRefreshBox(
        isRefreshing = state.isRefreshing,
        onRefresh = { viewModel.refreshAll(showSkeleton = false) },
        modifier = modifier.fillMaxSize(),
    ) {
        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(
                start = 16.dp,
                end = 16.dp,
                top = topInset + 14.dp,
                bottom = 20.dp,
            ),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            // Header
            item {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            bootstrap.accountName.ifBlank { "Notistalker" },
                            style = MaterialTheme.typography.headlineMedium,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            "Thiết bị: ${bootstrap.device.name}",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    Spacer(Modifier.width(12.dp))
                    Avatar(
                        name = bootstrap.accountName.ifBlank { "NS" },
                        size = 44.dp,
                    )
                }
            }

            if (state.error.isNotBlank()) {
                item {
                    ErrorBanner(
                        message = state.error,
                        onRetry = {
                            viewModel.clearError()
                            viewModel.refreshAll()
                        },
                    )
                }
            }

            // Hero Card điều khiển bộ thu
            item {
                val heroBg = when (status) {
                    CollectorVisualStatus.ONLINE -> extended.successContainer.copy(alpha = if (extended.isDark) 0.55f else 0.72f)
                    CollectorVisualStatus.BUSY -> extended.warningContainer.copy(alpha = if (extended.isDark) 0.5f else 0.7f)
                    CollectorVisualStatus.NEEDS_QR -> extended.recalledSurface
                    CollectorVisualStatus.OFFLINE -> MaterialTheme.colorScheme.surface
                }
                val heroBorder = when (status) {
                    CollectorVisualStatus.ONLINE -> extended.success.copy(alpha = 0.35f)
                    CollectorVisualStatus.BUSY -> extended.warning.copy(alpha = 0.35f)
                    CollectorVisualStatus.NEEDS_QR -> extended.recalledBorder
                    CollectorVisualStatus.OFFLINE -> extended.cardBorder
                }

                Surface(
                    shape = RoundedCornerShape(24.dp),
                    color = heroBg,
                    border = BorderStroke(1.dp, heroBorder),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(modifier = Modifier.padding(18.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            StatusPill(status)
                            Surface(
                                shape = CircleShape,
                                color = MaterialTheme.colorScheme.surface.copy(alpha = 0.65f),
                            ) {
                                Text(
                                    "Máy Windows",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp),
                                )
                            }
                        }

                        Spacer(Modifier.height(14.dp))

                        AnimatedContent(targetState = status, label = "hero_text") { visual ->
                            Column {
                                Text(
                                    when (visual) {
                                        CollectorVisualStatus.ONLINE -> "Đang lưu trữ & chống thu hồi"
                                        CollectorVisualStatus.BUSY -> "Đang thiết lập kết nối Zalo..."
                                        CollectorVisualStatus.NEEDS_QR -> "Phiên Zalo trên Windows cần đăng nhập"
                                        CollectorVisualStatus.OFFLINE -> "Bộ thu Zalo đang tạm dừng"
                                    },
                                    style = MaterialTheme.typography.titleLarge,
                                )
                                Spacer(Modifier.height(4.dp))
                                Text(
                                    bootstrap.capture.message.ifBlank {
                                        if (visual == CollectorVisualStatus.ONLINE) {
                                            "Mọi tin nhắn, tệp và sự kiện thu hồi đang được sao lưu tự động."
                                        } else {
                                            "Bạn vẫn xem được toàn bộ lịch sử tin nhắn đã lưu."
                                        }
                                    },
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }

                        Spacer(Modifier.height(16.dp))

                        if (isOnline) {
                            OutlinedButton(
                                onClick = {
                                    haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                                    viewModel.setConnection(false)
                                },
                                enabled = !state.commandPending,
                                shape = RoundedCornerShape(14.dp),
                                border = BorderStroke(1.dp, extended.success.copy(alpha = 0.4f)),
                                colors = ButtonDefaults.outlinedButtonColors(
                                    containerColor = MaterialTheme.colorScheme.surface.copy(alpha = 0.72f),
                                    contentColor = extended.onSuccessContainer,
                                ),
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .height(46.dp),
                            ) {
                                if (state.commandPending) {
                                    CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
                                } else {
                                    Icon(Icons.Filled.Power, contentDescription = null, modifier = Modifier.size(18.dp))
                                }
                                Spacer(Modifier.width(8.dp))
                                Text("Tạm dừng bộ thu")
                            }
                        } else {
                            Button(
                                onClick = {
                                    haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                                    viewModel.setConnection(true)
                                },
                                enabled = !isBusy && !state.commandPending,
                                shape = RoundedCornerShape(14.dp),
                                colors = ButtonDefaults.buttonColors(
                                    containerColor = if (status == CollectorVisualStatus.NEEDS_QR) {
                                        extended.recalledAccent
                                    } else {
                                        MaterialTheme.colorScheme.primary
                                    },
                                ),
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .height(46.dp),
                            ) {
                                if (state.commandPending || isBusy) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.size(18.dp),
                                        strokeWidth = 2.dp,
                                        color = Color.White,
                                    )
                                } else {
                                    Icon(Icons.Filled.Power, contentDescription = null, modifier = Modifier.size(18.dp))
                                }
                                Spacer(Modifier.width(8.dp))
                                Text(
                                    when {
                                        isBusy -> "Đang kết nối..."
                                        status == CollectorVisualStatus.NEEDS_QR -> "Thử kết nối lại Zalo"
                                        else -> "Kích hoạt bộ thu Zalo"
                                    },
                                )
                            }
                        }
                    }
                }
            }

            // 2x2 Bento Grid — thoáng, không bao giờ cắt chữ trên màn hình nhỏ
            item {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        BentoMetricCard(
                            value = formatNumber(recalledCount),
                            label = "Tin đã thu hồi",
                            icon = metricIcons[2],
                            accentColor = extended.recalledAccent,
                            containerColor = if (recalledCount > 0) extended.recalledSurface else MaterialTheme.colorScheme.surface,
                            badgeText = if (recalledCount > 0) "Chống thu hồi" else null,
                            modifier = Modifier.weight(1f),
                            onClick = { viewModel.openChatsWithFilter(ConversationFilter.RECALLED) },
                        )
                        BentoMetricCard(
                            value = formatNumber(unreadCount),
                            label = "Chưa đọc",
                            icon = metricIcons[3],
                            accentColor = extended.unreadAccent,
                            containerColor = if (unreadCount > 0) extended.unreadSurface else MaterialTheme.colorScheme.surface,
                            badgeText = if (unreadCount > 0) "Mới" else null,
                            modifier = Modifier.weight(1f),
                            onClick = { viewModel.openChatsWithFilter(ConversationFilter.UNREAD) },
                        )
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        BentoMetricCard(
                            value = formatNumber(bootstrap.summary.messages),
                            label = "Tin nhắn đã lưu",
                            icon = metricIcons[0],
                            accentColor = MaterialTheme.colorScheme.primary,
                            containerColor = MaterialTheme.colorScheme.surface,
                            modifier = Modifier.weight(1f),
                            onClick = { viewModel.openChatsWithFilter(ConversationFilter.ALL) },
                        )
                        BentoMetricCard(
                            value = formatNumber(bootstrap.summary.conversations),
                            label = "Hội thoại",
                            icon = metricIcons[1],
                            accentColor = extended.success,
                            containerColor = MaterialTheme.colorScheme.surface,
                            modifier = Modifier.weight(1f),
                            onClick = { viewModel.openChatsWithFilter(ConversationFilter.ALL) },
                        )
                    }
                }
            }

            // Quick Action: Mark all read khi có tin chưa đọc
            item {
                AnimatedVisibility(visible = unreadCount > 0) {
                    Surface(
                        shape = RoundedCornerShape(16.dp),
                        color = extended.unreadSurface,
                        border = BorderStroke(1.dp, extended.unreadAccent.copy(alpha = 0.25f)),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(10.dp),
                        ) {
                            Icon(
                                Icons.Filled.MarkChatUnread,
                                contentDescription = null,
                                tint = extended.unreadAccent,
                                modifier = Modifier.size(20.dp),
                            )
                            Text(
                                "Có ${formatNumber(unreadCount)} tin nhắn chưa đọc",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurface,
                                modifier = Modifier.weight(1f),
                            )
                            TextButton(
                                onClick = {
                                    haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                    viewModel.markAllRead()
                                },
                                enabled = !state.markingRead,
                            ) {
                                Icon(Icons.Filled.DoneAll, contentDescription = null, modifier = Modifier.size(16.dp))
                                Spacer(Modifier.width(4.dp))
                                Text("Đọc hết")
                            }
                        }
                    }
                }
            }

            // Hoạt động gần đây
            item {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text("Hoạt động gần đây", style = MaterialTheme.typography.titleMedium)
                    TextButton(onClick = { viewModel.navigate(Screen.CHATS) }) {
                        Text("Xem tất cả")
                    }
                }
            }

            item {
                val recent = state.conversations.take(5)
                Surface(
                    shape = RoundedCornerShape(22.dp),
                    color = MaterialTheme.colorScheme.surface,
                    border = BorderStroke(1.dp, extended.cardBorder),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    if (recent.isEmpty()) {
                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(28.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                "Chưa có hội thoại nào được ghi nhận.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    } else {
                        Column {
                            recent.forEachIndexed { index, conversation ->
                                ConversationRow(
                                    conversation = conversation,
                                    api = viewModel.api,
                                    onClick = { viewModel.openThread(conversation) },
                                )
                                if (index < recent.lastIndex) {
                                    HorizontalDivider(
                                        modifier = Modifier.padding(start = 76.dp, end = 16.dp),
                                        thickness = 0.7.dp,
                                        color = extended.cardBorder,
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
