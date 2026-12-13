package com.notistalker.mobile.data

import kotlinx.serialization.Serializable

@Serializable
data class ErrorResponse(
    val ok: Boolean = false,
    val code: String = "",
    val message: String = "",
)

@Serializable
data class DeviceDto(
    val id: String,
    val name: String,
    val createdAt: Long = 0,
    val lastSeenAt: Long = 0,
)

@Serializable
data class ArchiveSummary(
    val conversations: Int = 0,
    val messages: Int = 0,
    val recalled: Int = 0,
    val unread: Int = 0,
)

@Serializable
data class CaptureState(
    val state: String = "stopped",
    val message: String = "Chưa kết nối",
)

@Serializable
data class DownloadLimits(
    val imageLimit: Long,
    val fileLimit: Long,
    val videoLimit: Long,
)

@Serializable
data class Bootstrap(
    val accountName: String,
    val summary: ArchiveSummary,
    val capture: CaptureState,
    val limits: DownloadLimits,
    val device: DeviceDto,
    val publicUrl: String,
    val serverTime: Long,
)

@Serializable
data class ConversationDto(
    val threadId: String,
    val name: String,
    val kind: String,
    val avatarHash: String = "",
    val memberCount: Int = 0,
    val memberAvatarHashes: List<String> = emptyList(),
    val lastMessage: String,
    val lastTimestamp: Long,
    val messageCount: Int,
    val recalledCount: Int,
    val unreadCount: Int = 0,
)

@Serializable
data class ConversationsResponse(
    val items: List<ConversationDto>,
    val nextCursor: String = "",
    val hasMore: Boolean = false,
)

@Serializable
data class QuoteDto(
    val text: String = "",
    val senderName: String = "",
)

@Serializable
data class ReactionDto(
    val icon: String = "",
    val count: Int = 0,
)

@Serializable
data class MediaDto(
    val id: String,
    val messageId: String,
    val kind: String,
    val originalName: String,
    val mime: String,
    val size: Long,
    val state: String,
    val available: Boolean,
)

@Serializable
data class MessageDto(
    val id: String,
    val sender: String,
    val senderAvatarHash: String = "",
    val senderIsAdmin: Boolean = false,
    val text: String,
    val kind: String,
    val timestamp: Long,
    val receivedTimestamp: Long,
    val isRecalled: Boolean,
    val recalledAt: Long = 0,
    val isRead: Boolean = true,
    val readAt: Long = 0,
    val quote: QuoteDto? = null,
    val reactions: List<ReactionDto> = emptyList(),
    val media: List<MediaDto> = emptyList(),
    val isSelf: Boolean = false,
)

@Serializable
data class MessagesResponse(
    val items: List<MessageDto>,
    val nextCursor: String = "",
    val hasMore: Boolean = false,
)

@Serializable
data class PairRequest(
    val token: String,
    val deviceName: String,
    val deviceId: String,
)

@Serializable
data class PairResponse(
    val device: DeviceDto,
    val expiresIn: Long,
    val serverTime: Long,
)

@Serializable
data class ConnectionRequest(val action: String)

@Serializable
data class SettingsRequest(
    val imageLimit: Int,
    val fileLimit: Int,
    val videoLimit: Int,
)

@Serializable
data class SettingsResponse(val limits: DownloadLimits)

@Serializable
data class SimpleResponse(val ok: Boolean)

@Serializable
data class ReadStateRequest(val isRead: Boolean)

@Serializable
data class ReadStateResponse(
    val ok: Boolean = true,
    val changed: Int = 0,
    val serverTime: Long = 0,
)

@Serializable
data class MediaDownloadRequestResponse(
    val ok: Boolean = true,
    val mediaId: String = "",
    val state: String = "",
)
