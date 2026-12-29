package io.local.glassesbridge

import java.io.File
import org.json.JSONArray
import org.json.JSONObject

/** Whole-utterance voice commands used when no server is involved. */
enum class Command { PHOTO, NEXT_ITEM, UNDO, DONE }

fun commandFor(utterance: String): Command? =
    when (utterance.lowercase().replace(Regex("[^a-z ]"), "").trim()) {
        "photo", "take a photo", "take photo", "picture", "take a picture", "snap" -> Command.PHOTO
        "next item", "next one", "new item" -> Command.NEXT_ITEM
        "undo", "delete that photo", "scratch that" -> Command.UNDO
        "done", "im done", "send it", "share it", "finish" -> Command.DONE
        else -> null
    }

data class Entry(val atMs: Long, val item: Int, val photo: String? = null, val words: String? = null)

/**
 * Photos and speech in the order they happened, so any AI can tell which words
 * go with which picture. Written to disk on every change.
 */
class CaptureLog(val dir: File, private val startMs: Long) {
    private val entries = mutableListOf<Entry>()
    var item = 1
        private set

    init { dir.mkdirs() }

    val photos: List<File> get() = entries.mapNotNull { e -> e.photo?.let { File(dir, it) } }
    val isEmpty get() = entries.isEmpty()

    fun addPhoto(jpeg: ByteArray, nowMs: Long): File {
        val n = entries.count { it.item == item && it.photo != null } + 1
        var name = "item%02d_photo%02d.jpg".format(item, n)
        while (File(dir, name).exists()) name = "x$name"
        val file = File(dir, name).apply { writeBytes(jpeg) }
        entries += Entry(nowMs - startMs, item, photo = name)
        save()
        return file
    }

    fun addWords(words: String, nowMs: Long) {
        entries += Entry(nowMs - startMs, item, words = words.trim())
        save()
    }

    fun nextItem() {
        if (entries.any { it.item == item }) item++
    }

    /** Drops the last photo of this session, if any. */
    fun undoPhoto(): Boolean {
        val i = entries.indexOfLast { it.photo != null }
        if (i < 0) return false
        File(dir, entries.removeAt(i).photo!!).delete()
        save()
        return true
    }

    fun transcript(): String = buildString {
        var current = 0
        for (e in entries) {
            if (e.item != current) {
                current = e.item
                appendLine("== Item $current ==")
            }
            val t = "[%d:%02d]".format(e.atMs / 60000, e.atMs / 1000 % 60)
            appendLine(if (e.photo != null) "$t photo ${e.photo}" else "$t said: ${e.words}")
        }
    }

    fun shareText(task: String): String = "$task\n\n${transcript()}"

    private fun save() {
        File(dir, "transcript.txt").writeText(transcript())
        val arr = JSONArray()
        entries.forEach {
            arr.put(JSONObject().put("at_ms", it.atMs).put("item", it.item).putOpt("photo", it.photo).putOpt("words", it.words))
        }
        File(dir, "session.json").writeText(JSONObject().put("started_ms", startMs).put("entries", arr).toString(1))
    }
}
