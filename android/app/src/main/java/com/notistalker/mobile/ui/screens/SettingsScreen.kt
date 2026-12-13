package com.notistalker.mobile.ui.screens

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AudioFile
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.Link
import androidx.compose.material.icons.filled.Palette
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material.icons.filled.RemoveCircleOutline
import androidx.compose.material.icons.filled.Security
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material.icons.filled.VisibilityOff
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.notistalker.mobile.ui.MainViewModel
import com.notistalker.mobile.ui.ThemeMode
import com.notistalker.mobile.ui.UiState
import com.notistalker.mobile.ui.components.SegmentedSelector
import com.notistalker.mobile.ui.components.formatDateTime
import com.notistalker.mobile.ui.theme.LocalNotistalkerColors
import kotlin.math.abs
import kotlin.math.roundToInt

private val imageStops = listOf(1, 2, 5, 10, 15, 25, 50, 100, 200, 500, 1024)
private val fileStops = listOf(5, 10, 25, 50, 100, 250, 500, 1024, 2048, 4096)
private val videoStops = listOf(10, 25, 50, 100, 250, 500, 1024, 2048, 4096, 8192)

@Composable
fun SettingsScreen(
    state: UiState,
    viewModel: MainViewModel,
    modifier: Modifier = Modifier,
) {
    val extended = LocalNotistalkerColors.current
    val haptic = LocalHapticFeedback.current
    val clipboard = LocalClipboardManager.current
    var showRevokeDialog by remember { mutableStateOf(false) }
    var revealTunnel by remember { mutableStateOf(false) }

    Column(
        modifier = modifier
            .fillMaxSize()
            .statusBarsPadding()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(20.dp),
    ) {
        Column {
            Text("Cài đặt", style = MaterialTheme.typography.headlineMedium)
            Text(
                "Giới hạn tải phương tiện, giao diện và thiết bị ghép nối",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }

        // Thẻ thông tin kết nối hiện tại
        state.bootstrap?.let { bootstrap ->
            Surface(
                shape = RoundedCornerShape(22.dp),
                color = MaterialTheme.colorScheme.surface,
                border = BorderStroke(1.dp, extended.cardBorder),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Surface(
                            shape = RoundedCornerShape(14.dp),
                            color = MaterialTheme.colorScheme.primaryContainer,
                            modifier = Modifier.size(44.dp),
                        ) {
                            Box(contentAlignment = Alignment.Center) {
                                Icon(
                                    Icons.Filled.Link,
                                    contentDescription = null,
                                    tint = MaterialTheme.colorScheme.onPrimaryContainer,
                                )
                            }
                        }
                        Spacer(Modifier.width(12.dp))
                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                bootstrap.accountName.ifBlank { bootstrap.device.name },
                                style = MaterialTheme.typography.titleSmall,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                "Thiết bị: ${bootstrap.device.name}",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            if (bootstrap.device.createdAt > 0) {
                                Text(
                                    "Ghép lúc: ${formatDateTime(bootstrap.device.createdAt)}",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                        IconButton(onClick = { revealTunnel = !revealTunnel }) {
                            Icon(
                                if (revealTunnel) Icons.Filled.VisibilityOff else Icons.Filled.Visibility,
                                contentDescription = "Hiện hoặc ẩn địa chỉ tunnel",
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    Surface(
                        shape = RoundedCornerShape(12.dp),
                        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.65f),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 9.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                if (revealTunnel) bootstrap.publicUrl else "Tunnel: ••••••••••••••••••••••",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.primary,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f),
                            )
                            if (revealTunnel && bootstrap.publicUrl.isNotBlank()) {
                                IconButton(
                                    onClick = {
                                        clipboard.setText(AnnotatedString(bootstrap.publicUrl))
                                        viewModel.showMessage("Đã sao chép địa chỉ tunnel.")
                                    },
                                    modifier = Modifier.size(28.dp),
                                ) {
                                    Icon(
                                        Icons.Filled.ContentCopy,
                                        contentDescription = "Sao chép tunnel",
                                        tint = MaterialTheme.colorScheme.primary,
                                        modifier = Modifier.size(16.dp),
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }

        // Phần giới hạn tải tự động với Segmented Presets + Discrete Sliders
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("Tự động tải phương tiện", style = MaterialTheme.typography.titleMedium)

            val activePreset = when {
                state.limits.imageMiB == 10 && state.limits.fileMiB == 25 && state.limits.videoMiB == 50 -> "saving"
                state.limits.imageMiB == 25 && state.limits.fileMiB == 100 && state.limits.videoMiB == 250 -> "default"
                state.limits.imageMiB == 50 && state.limits.fileMiB == 500 && state.limits.videoMiB == 1024 -> "extended"
                else -> "custom"
            }

            SegmentedSelector(
                options = listOf(
                    "saving" to "Tiết kiệm",
                    "default" to "Mặc định",
                    "extended" to "Mở rộng",
                ),
                selected = activePreset,
                onSelect = { preset ->
                    haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                    when (preset) {
                        "saving" -> viewModel.updateLimits(10, 25, 50)
                        "default" -> viewModel.updateLimits(25, 100, 250)
                        "extended" -> viewModel.updateLimits(50, 500, 1024)
                    }
                },
            )

            Surface(
                shape = RoundedCornerShape(20.dp),
                color = MaterialTheme.colorScheme.surface,
                border = BorderStroke(1.dp, extended.cardBorder),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(modifier = Modifier.padding(16.dp)) {
                    DiscreteLimitSlider(
                        label = "Ảnh & Sticker",
                        icon = Icons.Filled.Image,
                        currentMiB = state.limits.imageMiB,
                        stops = imageStops,
                        onSelect = { viewModel.updateLimits(it, state.limits.fileMiB, state.limits.videoMiB) },
                    )
                    HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp), color = extended.cardBorder)
                    DiscreteLimitSlider(
                        label = "Tài liệu & Tệp",
                        icon = Icons.Filled.Description,
                        currentMiB = state.limits.fileMiB,
                        stops = fileStops,
                        onSelect = { viewModel.updateLimits(state.limits.imageMiB, it, state.limits.videoMiB) },
                    )
                    HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp), color = extended.cardBorder)
                    DiscreteLimitSlider(
                        label = "Audio & Video",
                        icon = Icons.Filled.AudioFile,
                        currentMiB = state.limits.videoMiB,
                        stops = videoStops,
                        onSelect = { viewModel.updateLimits(state.limits.imageMiB, state.limits.fileMiB, it) },
                    )
                }
            }

            AnimatedVisibility(visible = state.limitsDirty) {
                Surface(
                    shape = RoundedCornerShape(16.dp),
                    color = MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.55f),
                    border = BorderStroke(1.dp, MaterialTheme.colorScheme.primary.copy(alpha = 0.3f)),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        modifier = Modifier.padding(12.dp),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        OutlinedButton(
                            onClick = viewModel::discardLimitChanges,
                            enabled = !state.savingLimits,
                            shape = RoundedCornerShape(12.dp),
                            modifier = Modifier.weight(1f).height(46.dp),
                        ) {
                            Text("Hoàn tác")
                        }
                        Button(
                            onClick = {
                                haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                                viewModel.saveLimits()
                            },
                            enabled = !state.savingLimits,
                            shape = RoundedCornerShape(12.dp),
                            modifier = Modifier.weight(1.5f).height(46.dp),
                        ) {
                            if (state.savingLimits) {
                                CircularProgressIndicator(
                                    modifier = Modifier.size(18.dp),
                                    strokeWidth = 2.dp,
                                    color = MaterialTheme.colorScheme.onPrimary,
                                )
                                Spacer(Modifier.width(8.dp))
                            }
                            Text("Lưu giới hạn")
                        }
                    }
                }
            }
        }

        // Phần Bảo mật & Giao diện
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("Hiển thị & Bảo mật", style = MaterialTheme.typography.titleMedium)

            Surface(
                shape = RoundedCornerShape(20.dp),
                color = MaterialTheme.colorScheme.surface,
                border = BorderStroke(1.dp, extended.cardBorder),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Icon(Icons.Filled.Palette, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                        Spacer(Modifier.width(12.dp))
                        Column(modifier = Modifier.weight(1f)) {
                            Text("Giao diện ứng dụng", style = MaterialTheme.typography.titleSmall)
                            Text(
                                "Tự động theo hệ thống hoặc chọn cố định",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                    SegmentedSelector(
                        options = listOf(
                            ThemeMode.SYSTEM to "Hệ thống",
                            ThemeMode.LIGHT to "Sáng",
                            ThemeMode.DARK to "Tối",
                        ),
                        selected = state.themeMode,
                        onSelect = { mode ->
                            haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                            viewModel.setThemeMode(mode)
                        },
                    )

                    HorizontalDivider(color = extended.cardBorder)

                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable {
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                viewModel.setScreenShield(!state.screenShield)
                            },
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(Icons.Filled.Security, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                        Spacer(Modifier.width(12.dp))
                        Column(modifier = Modifier.weight(1f)) {
                            Text("Chống chụp màn hình", style = MaterialTheme.typography.titleSmall)
                            Text(
                                "Chặn chụp ảnh màn hình và ẩn xem trước đa nhiệm",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Spacer(Modifier.width(8.dp))
                        Switch(
                            checked = state.screenShield,
                            onCheckedChange = {
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                viewModel.setScreenShield(it)
                            },
                        )
                    }
                }
            }
        }

        // Quản lý phiên
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("Quản lý phiên ghép nối", style = MaterialTheme.typography.titleMedium)

            OutlinedButton(
                onClick = viewModel::useDifferentLink,
                shape = RoundedCornerShape(14.dp),
                contentPadding = PaddingValues(vertical = 13.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Icon(Icons.Filled.QrCodeScanner, contentDescription = null, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(8.dp))
                Text("Đổi liên kết Cloudflare khác")
            }

            OutlinedButton(
                onClick = { showRevokeDialog = true },
                enabled = !state.revoking,
                shape = RoundedCornerShape(14.dp),
                border = BorderStroke(1.dp, extended.recalledBorder),
                contentPadding = PaddingValues(vertical = 13.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                if (state.revoking) {
                    CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp, color = MaterialTheme.colorScheme.error)
                } else {
                    Icon(
                        Icons.Filled.RemoveCircleOutline,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.error,
                        modifier = Modifier.size(18.dp),
                    )
                }
                Spacer(Modifier.width(8.dp))
                Text("Thu hồi quyền thiết bị này", color = MaterialTheme.colorScheme.error)
            }
        }

        Text(
            "Dữ liệu gốc chỉ lưu trên máy tính Windows của bạn. Điện thoại truy cập qua kênh HTTPS bảo mật của Cloudflare.",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(bottom = 12.dp),
        )
    }

    if (showRevokeDialog) {
        AlertDialog(
            onDismissRequest = { showRevokeDialog = false },
            title = { Text("Thu hồi thiết bị này?") },
            text = {
                Text("Phiên đăng nhập trên điện thoại sẽ bị xóa ngay lập tức. Toàn bộ dữ liệu đã lưu trên máy Windows vẫn được giữ nguyên.")
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        showRevokeDialog = false
                        viewModel.revokeDevice()
                    },
                ) {
                    Text("Thu hồi", color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = {
                TextButton(onClick = { showRevokeDialog = false }) { Text("Hủy") }
            },
        )
    }
}

@Composable
private fun DiscreteLimitSlider(
    label: String,
    icon: ImageVector,
    currentMiB: Int,
    stops: List<Int>,
    onSelect: (Int) -> Unit,
) {
    val haptic = LocalHapticFeedback.current
    val closestIndex = remember(currentMiB, stops) {
        stops.indices.minByOrNull { abs(stops[it] - currentMiB) } ?: 0
    }

    Column(modifier = Modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(icon, contentDescription = null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(8.dp))
                Text(label, style = MaterialTheme.typography.titleSmall)
            }
            Surface(
                shape = RoundedCornerShape(8.dp),
                color = MaterialTheme.colorScheme.primaryContainer,
            ) {
                Text(
                    formatLimitLabel(currentMiB),
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onPrimaryContainer,
                    modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                )
            }
        }

        Slider(
            value = closestIndex.toFloat(),
            onValueChange = { raw ->
                val idx = raw.roundToInt().coerceIn(0, stops.lastIndex)
                val target = stops[idx]
                if (target != currentMiB) {
                    haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                    onSelect(target)
                }
            },
            valueRange = 0f..stops.lastIndex.toFloat(),
            steps = (stops.size - 2).coerceAtLeast(0),
            modifier = Modifier.fillMaxWidth(),
        )

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(formatLimitLabel(stops.first()), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(formatLimitLabel(stops.last()), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

private fun formatLimitLabel(miB: Int): String {
    return if (miB >= 1024 && miB % 1024 == 0) {
        "${miB / 1024} GiB"
    } else if (miB >= 1024) {
        String.format(java.util.Locale("vi", "VN"), "%.1f GiB", miB / 1024.0)
    } else {
        "$miB MiB"
    }
}
