package com.notistalker.mobile.ui.components

import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Chat
import androidx.compose.material.icons.filled.ErrorOutline
import androidx.compose.material.icons.filled.Forum
import androidx.compose.material.icons.filled.Group
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.Key
import androidx.compose.material.icons.filled.MarkChatUnread
import androidx.compose.material.icons.filled.NotificationsActive
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.SubcomposeAsyncImage
import coil.request.ImageRequest
import com.notistalker.mobile.R
import com.notistalker.mobile.data.ApiClient
import com.notistalker.mobile.data.ConversationDto
import com.notistalker.mobile.ui.theme.LocalNotistalkerColors
import java.text.NumberFormat
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlin.math.abs

enum class CollectorVisualStatus { ONLINE, BUSY, NEEDS_QR, OFFLINE }

fun resolveCollectorStatus(state: String): CollectorVisualStatus = when (state) {
    "online", "listening" -> CollectorVisualStatus.ONLINE
    "starting", "restoring", "connecting", "authenticating",
    "qr_pending", "qr_wait", "qr_scanned", "reconnecting", "stopping" -> CollectorVisualStatus.BUSY
    "needs_qr" -> CollectorVisualStatus.NEEDS_QR
    else -> CollectorVisualStatus.OFFLINE
}

fun Modifier.pressScaleClickable(
    enabled: Boolean = true,
    scaleOnPress: Float = 0.975f,
    onClick: () -> Unit,
): Modifier = composed {
    val interactionSource = remember { MutableInteractionSource() }
    val isPressed by interactionSource.collectIsPressedAsState()
    val scale by animateFloatAsState(
        targetValue = if (isPressed && enabled) scaleOnPress else 1f,
        animationSpec = spring(stiffness = Spring.StiffnessMediumLow, dampingRatio = Spring.DampingRatioNoBouncy),
        label = "press_scale",
    )
    this
        .graphicsLayer {
            scaleX = scale
            scaleY = scale
        }
        .clickable(
            interactionSource = interactionSource,
            indication = null,
            enabled = enabled,
            onClick = onClick,
        )
}

@Composable
fun BrandMark(modifier: Modifier = Modifier, size: Dp = 42.dp) {
    Image(
        painter = painterResource(id = R.drawable.notistalker_icon),
        contentDescription = "Notistalker",
        contentScale = ContentScale.Fit,
        modifier = modifier
            .size(size)
            .clip(RoundedCornerShape(size * 0.24f)),
    )
}

private data class AvatarPalette(val bgLight: Color, val fgLight: Color, val bgDark: Color, val fgDark: Color)

private val avatarPalettes = listOf(
    AvatarPalette(Color(0xFFE0ECFF), Color(0xFF0052CC), Color(0xFF172B4D), Color(0xFF85B8FF)),
    AvatarPalette(Color(0xFFDDF3E6), Color(0xFF0E6245), Color(0xFF133629), Color(0xFF6EE7B7)),
    AvatarPalette(Color(0xFFF3E8FF), Color(0xFF6B21A8), Color(0xFF341E4A), Color(0xFFD8B4FE)),
    AvatarPalette(Color(0xFFFFEDD5), Color(0xFF9A3412), Color(0xFF432316), Color(0xFFFDBA74)),
    AvatarPalette(Color(0xFFFCE7F3), Color(0xFF9D174D), Color(0xFF45192E), Color(0xFFF9A8D4)),
    AvatarPalette(Color(0xFFE0F2FE), Color(0xFF075985), Color(0xFF143447), Color(0xFF7DD3FC)),
)

@Composable
fun Avatar(
    name: String,
    modifier: Modifier = Modifier,
    size: Dp = 46.dp,
    isGroup: Boolean = false,
    avatarHash: String = "",
    memberAvatarHashes: List<String> = emptyList(),
    memberCount: Int = 0,
    isAdmin: Boolean = false,
    hasUnreadDot: Boolean = false,
    api: ApiClient? = null,
) {
    val extended = LocalNotistalkerColors.current
    val context = LocalContext.current
    val palette = avatarPalettes[abs(name.hashCode()) % avatarPalettes.size]
    val bg = if (extended.isDark) palette.bgDark else palette.bgLight
    val fg = if (extended.isDark) palette.fgDark else palette.fgLight
    val directUrl = remember(avatarHash, api) {
        if (avatarHash.isNotBlank() && api != null) api.avatarUrl(avatarHash) else null
    }
    val collageUrls = remember(memberAvatarHashes, api, directUrl) {
        if (directUrl == null && isGroup && api != null && memberAvatarHashes.size >= 2) {
            memberAvatarHashes.take(4).mapNotNull { api.avatarUrl(it) }
        } else {
            emptyList()
        }
    }

    Box(modifier = modifier.size(size)) {
        Box(
            modifier = Modifier
                .size(size)
                .clip(CircleShape)
                .background(bg),
            contentAlignment = Alignment.Center,
        ) {
            when {
                directUrl != null -> {
                    SubcomposeAsyncImage(
                        model = ImageRequest.Builder(context).data(directUrl).crossfade(true).build(),
                        contentDescription = name,
                        contentScale = ContentScale.Crop,
                        loading = { InitialsText(name, size, fg) },
                        error = { InitialsText(name, size, fg) },
                        modifier = Modifier.fillMaxSize(),
                    )
                }

                collageUrls.size >= 2 -> {
                    Column(
                        modifier = Modifier.fillMaxSize(),
                        verticalArrangement = Arrangement.spacedBy(1.dp),
                    ) {
                        Row(
                            modifier = Modifier.weight(1f).fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(1.dp),
                        ) {
                            CollageCell(collageUrls.getOrNull(0), Modifier.weight(1f).fillMaxSize())
                            CollageCell(collageUrls.getOrNull(1), Modifier.weight(1f).fillMaxSize())
                        }
                        if (collageUrls.size > 2) {
                            Row(
                                modifier = Modifier.weight(1f).fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(1.dp),
                            ) {
                                CollageCell(collageUrls.getOrNull(2), Modifier.weight(1f).fillMaxSize())
                                CollageCell(collageUrls.getOrNull(3) ?: collageUrls.getOrNull(0), Modifier.weight(1f).fillMaxSize())
                            }
                        }
                    }
                }

                else -> {
                    InitialsText(name, size, fg)
                }
            }
        }

        if (isGroup) {
            Surface(
                modifier = Modifier
                    .align(Alignment.BottomEnd)
                    .height(17.dp),
                shape = CircleShape,
                color = MaterialTheme.colorScheme.surface,
                border = BorderStroke(1.5.dp, MaterialTheme.colorScheme.surface),
            ) {
                Box(
                    modifier = Modifier
                        .clip(CircleShape)
                        .background(MaterialTheme.colorScheme.secondaryContainer)
                        .padding(horizontal = if (memberCount > 0) 4.dp else 3.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    if (memberCount > 0) {
                        Text(
                            text = if (memberCount > 99) "99+" else "$memberCount",
                            fontSize = 9.sp,
                            fontWeight = FontWeight.Bold,
                            color = MaterialTheme.colorScheme.onSecondaryContainer,
                        )
                    } else {
                        Icon(
                            Icons.Filled.Group,
                            contentDescription = "Nhóm",
                            tint = MaterialTheme.colorScheme.onSecondaryContainer,
                            modifier = Modifier.size(10.dp),
                        )
                    }
                }
            }
        } else if (isAdmin) {
            Surface(
                modifier = Modifier
                    .align(Alignment.BottomEnd)
                    .size(16.dp),
                shape = CircleShape,
                color = MaterialTheme.colorScheme.surface,
                border = BorderStroke(1.5.dp, MaterialTheme.colorScheme.surface),
            ) {
                Box(
                    modifier = Modifier
                        .clip(CircleShape)
                        .background(extended.warningContainer),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        Icons.Filled.Key,
                        contentDescription = "Quản trị viên",
                        tint = extended.warning,
                        modifier = Modifier.size(9.dp),
                    )
                }
            }
        }

        if (hasUnreadDot) {
            Box(
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .size(12.dp)
                    .clip(CircleShape)
                    .background(MaterialTheme.colorScheme.surface)
                    .padding(2.dp)
                    .clip(CircleShape)
                    .background(extended.unreadAccent),
            )
        }
    }
}

@Composable
private fun CollageCell(url: String?, modifier: Modifier = Modifier) {
    val context = LocalContext.current
    if (url != null) {
        SubcomposeAsyncImage(
            model = ImageRequest.Builder(context).data(url).crossfade(false).build(),
            contentDescription = null,
            contentScale = ContentScale.Crop,
            modifier = modifier,
        )
    } else {
        Box(modifier = modifier.background(MaterialTheme.colorScheme.surfaceVariant))
    }
}

@Composable
private fun InitialsText(name: String, size: Dp, color: Color) {
    Text(
        text = initials(name),
        style = if (size < 36.dp) MaterialTheme.typography.labelMedium else MaterialTheme.typography.titleSmall,
        color = color,
        fontWeight = FontWeight.Bold,
    )
}

@Composable
fun PulsingLiveDot(color: Color, modifier: Modifier = Modifier) {
    val transition = rememberInfiniteTransition(label = "live_pulse")
    val scale by transition.animateFloat(
        initialValue = 1f,
        targetValue = 2.15f,
        animationSpec = infiniteRepeatable(
            animation = tween(1400, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
        label = "pulse_scale",
    )
    val alpha by transition.animateFloat(
        initialValue = 0.55f,
        targetValue = 0f,
        animationSpec = infiniteRepeatable(
            animation = tween(1400, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
        label = "pulse_alpha",
    )

    Box(modifier = modifier.size(14.dp), contentAlignment = Alignment.Center) {
        Box(
            modifier = Modifier
                .size(8.dp)
                .scale(scale)
                .clip(CircleShape)
                .background(color.copy(alpha = alpha)),
        )
        Box(
            modifier = Modifier
                .size(8.dp)
                .clip(CircleShape)
                .background(color),
        )
    }
}

@Composable
fun StatusPill(status: CollectorVisualStatus, modifier: Modifier = Modifier) {
    val extended = LocalNotistalkerColors.current
    val (bg, fg, label) = when (status) {
        CollectorVisualStatus.ONLINE -> Triple(extended.successContainer, extended.onSuccessContainer, "Đang hoạt động")
        CollectorVisualStatus.BUSY -> Triple(extended.warningContainer, extended.onWarningContainer, "Đang kết nối...")
        CollectorVisualStatus.NEEDS_QR -> Triple(extended.recalledSurface, extended.recalledAccent, "Cần quét QR Zalo")
        CollectorVisualStatus.OFFLINE -> Triple(MaterialTheme.colorScheme.surfaceVariant, MaterialTheme.colorScheme.onSurfaceVariant, "Đã tạm dừng")
    }

    Surface(modifier = modifier, shape = CircleShape, color = bg) {
        Row(
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            if (status == CollectorVisualStatus.ONLINE) {
                PulsingLiveDot(fg)
            } else {
                Box(modifier = Modifier.size(7.dp).clip(CircleShape).background(fg))
            }
            Text(label, style = MaterialTheme.typography.labelMedium, color = fg)
        }
    }
}

@Composable
fun BentoMetricCard(
    value: String,
    label: String,
    icon: ImageVector,
    accentColor: Color,
    containerColor: Color,
    modifier: Modifier = Modifier,
    badgeText: String? = null,
    onClick: () -> Unit,
) {
    val extended = LocalNotistalkerColors.current
    Surface(
        modifier = modifier.pressScaleClickable(onClick = onClick),
        shape = RoundedCornerShape(20.dp),
        color = containerColor,
        border = BorderStroke(1.dp, extended.cardBorder),
    ) {
        Column(modifier = Modifier.padding(14.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = accentColor.copy(alpha = 0.14f),
                    modifier = Modifier.size(34.dp),
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        Icon(icon, contentDescription = null, tint = accentColor, modifier = Modifier.size(18.dp))
                    }
                }
                if (!badgeText.isNullOrBlank()) {
                    Surface(
                        shape = CircleShape,
                        color = accentColor.copy(alpha = 0.12f),
                    ) {
                        Text(
                            badgeText,
                            style = MaterialTheme.typography.labelSmall,
                            color = accentColor,
                            modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                        )
                    }
                }
            }
            Spacer(Modifier.height(12.dp))
            Text(
                value,
                style = MaterialTheme.typography.headlineSmall,
                color = MaterialTheme.colorScheme.onSurface,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                label,
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(top = 2.dp),
            )
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun ConversationRow(
    conversation: ConversationDto,
    api: ApiClient? = null,
    onClick: () -> Unit,
    onLongClick: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    val extended = LocalNotistalkerColors.current
    val hasRecalled = conversation.recalledCount > 0
    val hasUnread = conversation.unreadCount > 0
    val isRecalledPreview = conversation.lastMessage == "Tin nhắn đã thu hồi"

    Row(
        modifier = modifier
            .fillMaxWidth()
            .background(
                if (hasUnread) extended.unreadSurface.copy(alpha = 0.42f) else Color.Transparent,
            )
            .combinedClickable(
                onClick = onClick,
                onLongClick = onLongClick,
            )
            .padding(horizontal = 16.dp, vertical = 13.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Avatar(
            name = conversation.name,
            size = 48.dp,
            isGroup = conversation.kind == "group",
            avatarHash = conversation.avatarHash,
            memberAvatarHashes = conversation.memberAvatarHashes,
            memberCount = conversation.memberCount,
            hasUnreadDot = hasUnread,
            api = api,
        )
        Spacer(Modifier.width(12.dp))
        Column(modifier = Modifier.weight(1f)) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    conversation.name,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = if (hasUnread) FontWeight.Bold else FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Text(
                    formatTimestamp(conversation.lastTimestamp),
                    style = MaterialTheme.typography.labelSmall,
                    color = if (hasUnread) extended.unreadAccent else MaterialTheme.colorScheme.onSurfaceVariant,
                    fontWeight = if (hasUnread) FontWeight.SemiBold else FontWeight.Medium,
                )
            }
            Spacer(Modifier.height(4.dp))
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(
                    conversation.lastMessage.ifBlank { "Chưa có tin nhắn" },
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = if (hasUnread) FontWeight.Medium else FontWeight.Normal,
                    fontStyle = if (isRecalledPreview) FontStyle.Italic else FontStyle.Normal,
                    color = when {
                        isRecalledPreview -> extended.recalledAccent
                        hasUnread -> MaterialTheme.colorScheme.onSurface
                        else -> MaterialTheme.colorScheme.onSurfaceVariant
                    },
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                if (hasRecalled) {
                    Surface(
                        shape = CircleShape,
                        color = extended.recalledSurface,
                        border = BorderStroke(1.dp, extended.recalledBorder),
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(3.dp),
                        ) {
                            Icon(
                                Icons.Filled.History,
                                contentDescription = null,
                                tint = extended.recalledAccent,
                                modifier = Modifier.size(11.dp),
                            )
                            Text(
                                "${conversation.recalledCount}",
                                style = MaterialTheme.typography.labelSmall,
                                color = extended.recalledAccent,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                    }
                }
                if (hasUnread) {
                    Surface(
                        shape = CircleShape,
                        color = extended.unreadAccent,
                    ) {
                        Text(
                            if (conversation.unreadCount > 99) "99+" else "${conversation.unreadCount}",
                            style = MaterialTheme.typography.labelSmall,
                            color = Color.White,
                            fontWeight = FontWeight.Bold,
                            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                        )
                    }
                }
            }
        }
    }
}

@Composable
fun <T> SegmentedSelector(
    options: List<Pair<T, String>>,
    selected: T,
    onSelect: (T) -> Unit,
    modifier: Modifier = Modifier,
) {
    val extended = LocalNotistalkerColors.current
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(14.dp),
        color = MaterialTheme.colorScheme.surfaceVariant,
        border = BorderStroke(1.dp, extended.cardBorder),
    ) {
        Row(
            modifier = Modifier.padding(4.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            options.forEach { (value, label) ->
                val isSelected = value == selected
                val bg by animateColorAsState(
                    targetValue = if (isSelected) MaterialTheme.colorScheme.surface else Color.Transparent,
                    animationSpec = tween(180),
                    label = "seg_bg",
                )
                val fg by animateColorAsState(
                    targetValue = if (isSelected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                    animationSpec = tween(180),
                    label = "seg_fg",
                )
                Surface(
                    onClick = { onSelect(value) },
                    shape = RoundedCornerShape(10.dp),
                    color = bg,
                    shadowElevation = if (isSelected) 1.dp else 0.dp,
                    modifier = Modifier.weight(1f),
                ) {
                    Box(
                        modifier = Modifier.padding(vertical = 9.dp, horizontal = 6.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            label,
                            style = MaterialTheme.typography.labelMedium,
                            color = fg,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        }
    }
}

@Composable
fun ShimmerBox(
    modifier: Modifier = Modifier,
    shape: Shape = RoundedCornerShape(12.dp),
) {
    val extended = LocalNotistalkerColors.current
    val transition = rememberInfiniteTransition(label = "shimmer")
    val progress by transition.animateFloat(
        initialValue = -1f,
        targetValue = 2f,
        animationSpec = infiniteRepeatable(
            animation = tween(1150, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
        label = "shimmer_x",
    )
    val brush = Brush.linearGradient(
        colors = listOf(
            extended.shimmerBase,
            extended.shimmerHighlight,
            extended.shimmerBase,
        ),
        start = Offset(progress * 500f, 0f),
        end = Offset((progress + 1f) * 500f, 180f),
    )
    Box(
        modifier = modifier
            .clip(shape)
            .background(brush),
    )
}

@Composable
fun ConversationSkeletonList(modifier: Modifier = Modifier, count: Int = 6) {
    Column(modifier = modifier.fillMaxWidth()) {
        repeat(count) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                ShimmerBox(modifier = Modifier.size(48.dp), shape = CircleShape)
                Spacer(Modifier.width(12.dp))
                Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.fillMaxWidth()) {
                        ShimmerBox(modifier = Modifier.width(140.dp).height(14.dp))
                        ShimmerBox(modifier = Modifier.width(38.dp).height(12.dp))
                    }
                    ShimmerBox(modifier = Modifier.fillMaxWidth(0.75f).height(12.dp))
                }
            }
        }
    }
}

@Composable
fun HomeSkeleton(modifier: Modifier = Modifier) {
    Column(
        modifier = modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 16.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween, modifier = Modifier.fillMaxWidth()) {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                ShimmerBox(Modifier.width(90.dp).height(12.dp))
                ShimmerBox(Modifier.width(170.dp).height(26.dp))
            }
            ShimmerBox(Modifier.size(42.dp), CircleShape)
        }
        ShimmerBox(Modifier.fillMaxWidth().height(176.dp), RoundedCornerShape(24.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxWidth()) {
            ShimmerBox(Modifier.weight(1f).height(110.dp), RoundedCornerShape(20.dp))
            ShimmerBox(Modifier.weight(1f).height(110.dp), RoundedCornerShape(20.dp))
        }
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxWidth()) {
            ShimmerBox(Modifier.weight(1f).height(110.dp), RoundedCornerShape(20.dp))
            ShimmerBox(Modifier.weight(1f).height(110.dp), RoundedCornerShape(20.dp))
        }
        ShimmerBox(Modifier.width(140.dp).height(18.dp))
        ShimmerBox(Modifier.fillMaxWidth().height(210.dp), RoundedCornerShape(20.dp))
    }
}

@Composable
fun ErrorBanner(
    message: String,
    modifier: Modifier = Modifier,
    onRetry: (() -> Unit)? = null,
    onDismiss: (() -> Unit)? = null,
) {
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        color = MaterialTheme.colorScheme.errorContainer,
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Icon(
                Icons.Filled.ErrorOutline,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onErrorContainer,
                modifier = Modifier.size(20.dp),
            )
            Text(
                message,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onErrorContainer,
                modifier = Modifier.weight(1f),
            )
            if (onRetry != null) {
                TextButton(onClick = onRetry) {
                    Text("Thử lại", color = MaterialTheme.colorScheme.error)
                }
            } else if (onDismiss != null) {
                TextButton(onClick = onDismiss) {
                    Text("Đóng", color = MaterialTheme.colorScheme.onErrorContainer)
                }
            }
        }
    }
}

fun initials(name: String): String {
    val words = name.trim().split(Regex("\\s+")).filter { it.isNotBlank() }
    return when {
        words.isEmpty() -> "?"
        words.size == 1 -> words[0].take(2).uppercase()
        else -> "${words.first().first()}${words.last().first()}".uppercase()
    }
}

private val viZone: ZoneId = ZoneId.systemDefault()
private val timeFormatter: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm")
private val dayMonthFormatter: DateTimeFormatter = DateTimeFormatter.ofPattern("dd/MM")
private val fullDateFormatter: DateTimeFormatter = DateTimeFormatter.ofPattern("dd/MM/yyyy")
private val dateTimeFormatter: DateTimeFormatter = DateTimeFormatter.ofPattern("dd/MM/yyyy HH:mm")

fun formatTimestamp(value: Long): String {
    if (value <= 0) return ""
    val instant = Instant.ofEpochMilli(value)
    val date = instant.atZone(viZone).toLocalDate()
    val today = LocalDate.now(viZone)
    return when {
        date == today -> instant.atZone(viZone).format(timeFormatter)
        date == today.minusDays(1) -> "Hôm qua"
        else -> instant.atZone(viZone).format(dayMonthFormatter)
    }
}

fun formatTimeOnly(value: Long): String {
    if (value <= 0) return ""
    return Instant.ofEpochMilli(value).atZone(viZone).format(timeFormatter)
}

fun formatDateTime(value: Long): String {
    if (value <= 0) return "Chưa ghi nhận"
    return Instant.ofEpochMilli(value).atZone(viZone).format(dateTimeFormatter)
}

fun formatDateHeader(value: Long): String {
    if (value <= 0) return ""
    val date = Instant.ofEpochMilli(value).atZone(viZone).toLocalDate()
    val today = LocalDate.now(viZone)
    return when {
        date == today -> "Hôm nay"
        date == today.minusDays(1) -> "Hôm qua"
        else -> date.format(fullDateFormatter)
    }
}

fun localDateKey(value: Long): String {
    if (value <= 0) return "unknown"
    return Instant.ofEpochMilli(value).atZone(viZone).toLocalDate().toString()
}

fun isSameDay(a: Long, b: Long): Boolean {
    if (a <= 0 || b <= 0) return false
    val da = Instant.ofEpochMilli(a).atZone(viZone).toLocalDate()
    val db = Instant.ofEpochMilli(b).atZone(viZone).toLocalDate()
    return da == db
}

fun formatNumber(value: Int): String = NumberFormat.getIntegerInstance(Locale("vi", "VN")).format(value)

fun formatBytes(value: Long): String {
    if (value < 1024) return "$value B"
    var amount = value / 1024.0
    val units = listOf("KiB", "MiB", "GiB")
    var unitIndex = 0
    while (amount >= 1024 && unitIndex < units.lastIndex) {
        amount /= 1024
        unitIndex += 1
    }
    return String.format(Locale("vi", "VN"), "%.1f %s", amount, units[unitIndex])
}

val metricIcons = listOf(
    Icons.AutoMirrored.Filled.Chat,
    Icons.Filled.Forum,
    Icons.Filled.Refresh,
    Icons.Filled.MarkChatUnread,
)
