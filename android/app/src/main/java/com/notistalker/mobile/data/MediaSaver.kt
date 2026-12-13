package com.notistalker.mobile.data

import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import androidx.annotation.RequiresApi
import androidx.core.content.FileProvider
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File

data class SavedMediaResult(
    val uri: Uri,
    val fileName: String,
    val mimeType: String,
)

object MediaSaver {
    suspend fun save(context: Context, media: MediaDto, api: ApiClient): SavedMediaResult = withContext(Dispatchers.IO) {
        val fileName = safeFileName(media.originalName.ifBlank { defaultFileName(media) })
        val mime = media.mime.ifBlank { fallbackMime(media.kind) }
        val uri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            saveToDownloads(context, media, fileName, mime, api)
        } else {
            saveToAppFiles(context, media, fileName, api)
        }
        SavedMediaResult(uri = uri, fileName = fileName, mimeType = mime)
    }

    suspend fun cacheForShare(context: Context, media: MediaDto, api: ApiClient): SavedMediaResult = withContext(Dispatchers.IO) {
        val fileName = safeFileName(media.originalName.ifBlank { defaultFileName(media) })
        val mime = media.mime.ifBlank { fallbackMime(media.kind) }
        val directory = File(context.cacheDir, "shared").apply { mkdirs() }
        val file = File(directory, "${media.id.take(8)}_$fileName")
        if (!file.exists() || file.length() == 0L) {
            try {
                file.outputStream().use { output -> api.downloadMedia(media.id, output) }
            } catch (error: Exception) {
                file.delete()
                throw error
            }
        }
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)
        SavedMediaResult(uri = uri, fileName = fileName, mimeType = mime)
    }

    @RequiresApi(Build.VERSION_CODES.Q)
    private suspend fun saveToDownloads(
        context: Context,
        media: MediaDto,
        fileName: String,
        mime: String,
        api: ApiClient,
    ): Uri {
        val resolver = context.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, fileName)
            put(MediaStore.Downloads.MIME_TYPE, mime)
            put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/Notistalker")
            put(MediaStore.Downloads.IS_PENDING, 1)
        }
        val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
            ?: throw IllegalStateException("Không thể tạo tệp trong thư mục Tải xuống.")
        try {
            resolver.openOutputStream(uri)?.use { output ->
                api.downloadMedia(media.id, output)
            } ?: throw IllegalStateException("Không thể ghi tệp.")
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            return uri
        } catch (error: Exception) {
            resolver.delete(uri, null, null)
            throw error
        }
    }

    private suspend fun saveToAppFiles(
        context: Context,
        media: MediaDto,
        fileName: String,
        api: ApiClient,
    ): Uri {
        val directory = File(context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), "Notistalker")
        directory.mkdirs()
        val file = File(directory, fileName)
        try {
            file.outputStream().use { output -> api.downloadMedia(media.id, output) }
            return FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)
        } catch (error: Exception) {
            file.delete()
            throw error
        }
    }

    private fun defaultFileName(media: MediaDto): String {
        val ext = when {
            media.kind == "image" || media.mime.startsWith("image/") -> "jpg"
            media.kind == "video" || media.mime.startsWith("video/") -> "mp4"
            media.kind == "audio" || media.mime.startsWith("audio/") -> "m4a"
            else -> "bin"
        }
        return "notistalker-${media.id.take(8)}.$ext"
    }

    private fun fallbackMime(kind: String): String = when (kind) {
        "image", "sticker" -> "image/*"
        "video" -> "video/*"
        "audio" -> "audio/*"
        else -> "application/octet-stream"
    }

    private fun safeFileName(value: String): String {
        val cleaned = value.replace(Regex("[\\\\/:*?\"<>|\\x00-\\x1F]"), "_").trim().take(120)
        return cleaned.ifBlank { "tep-dinh-kem" }
    }
}
