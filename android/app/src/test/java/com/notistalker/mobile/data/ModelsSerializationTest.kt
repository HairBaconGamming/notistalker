package com.notistalker.mobile.data

import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ModelsSerializationTest {
    private val json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
    }

    @Test
    fun decodesBootstrapWithUnreadAndDeviceDates() {
        val raw = """
            {
              "accountName": "Minh Anh",
              "summary": {"conversations": 12, "messages": 420, "recalled": 5, "unread": 8},
              "capture": {"state": "online", "message": "Đang lắng nghe"},
              "limits": {"imageLimit": 26214400, "fileLimit": 104857600, "videoLimit": 262144000},
              "device": {"id": "dev_1", "name": "Pixel 9", "createdAt": 1700000000000, "lastSeenAt": 1700000100000},
              "publicUrl": "https://test.trycloudflare.com/r/abc/",
              "serverTime": 1700000200000
            }
        """.trimIndent()

        val parsed = json.decodeFromString(Bootstrap.serializer(), raw)
        assertEquals("Minh Anh", parsed.accountName)
        assertEquals(8, parsed.summary.unread)
        assertEquals(5, parsed.summary.recalled)
        assertEquals(1700000000000L, parsed.device.createdAt)
    }

    @Test
    fun decodesConversationAndMessageWithAvatarsReactionsAndReadState() {
        val convRaw = """
            {
              "threadId": "grp_1",
              "name": "Nhóm Dự Án",
              "kind": "group",
              "avatarHash": "",
              "memberCount": 6,
              "memberAvatarHashes": ["aaa", "bbb", "ccc"],
              "lastMessage": "Nam: Đã gửi file",
              "lastTimestamp": 1700000000000,
              "messageCount": 90,
              "recalledCount": 2,
              "unreadCount": 4
            }
        """.trimIndent()

        val conv = json.decodeFromString(ConversationDto.serializer(), convRaw)
        assertEquals(6, conv.memberCount)
        assertEquals(3, conv.memberAvatarHashes.size)
        assertEquals(4, conv.unreadCount)

        val msgRaw = """
            {
              "id": "msg_1",
              "sender": "Nam",
              "senderAvatarHash": "deadbeef",
              "senderIsAdmin": true,
              "text": "Chào mọi người",
              "kind": "text",
              "timestamp": 1700000000000,
              "receivedTimestamp": 1700000000100,
              "isRecalled": false,
              "isRead": false,
              "reactions": [{"icon": "❤️", "count": 3}],
              "media": []
            }
        """.trimIndent()

        val msg = json.decodeFromString(MessageDto.serializer(), msgRaw)
        assertEquals("deadbeef", msg.senderAvatarHash)
        assertTrue(msg.senderIsAdmin)
        assertFalse(msg.isRead)
        assertEquals(1, msg.reactions.size)
        assertEquals("❤️", msg.reactions[0].icon)
        assertEquals(3, msg.reactions[0].count)
    }
}
