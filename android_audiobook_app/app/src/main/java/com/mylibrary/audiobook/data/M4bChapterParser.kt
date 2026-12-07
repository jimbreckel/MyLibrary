package com.mylibrary.audiobook.data

import android.content.Context
import android.net.Uri
import java.io.File
import java.io.FileInputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.channels.FileChannel

data class ParsedM4bChapter(
    val title: String,
    val startMs: Long,
    val endMs: Long,
)

/**
 * Fast, zero-dependency ISO-BMFF (.m4b / .m4a / .mp4) internal chapter parser.
 * Skips `mdat` payload in O(1) via FileChannel positioning so even 1+ GB audiobooks
 * parse in ~10ms. Works identically on local `File` paths and Android SAF `content://` URIs.
 *
 * Supports both industry-standard audiobook chapter formats:
 *   1. Apple / Audible QuickTime chapter track (`tref/chap` -> text `trak` + `stts`/`stsc`/`stsz`/`stco`/`co64`)
 *   2. Nero chapter list (`moov -> udta -> chpl`)
 */
object M4bChapterParser {

    fun parseChapters(
        context: Context,
        uriString: String,
        totalDurationMs: Long = 0L,
    ): List<ParsedM4bChapter> {
        val uri = runCatching { Uri.parse(uriString) }.getOrNull() ?: return emptyList()
        return try {
            if (uri.scheme == "file" && !uri.path.isNullOrBlank()) {
                FileInputStream(File(uri.path!!)).use { fis ->
                    parseFromChannel(fis.channel, totalDurationMs)
                }
            } else {
                context.contentResolver.openFileDescriptor(uri, "r")?.use { pfd ->
                    FileInputStream(pfd.fileDescriptor).use { fis ->
                        parseFromChannel(fis.channel, totalDurationMs)
                    }
                } ?: emptyList()
            }
        } catch (_: Exception) {
            emptyList()
        }
    }

    private data class Box(
        val type: String,
        val start: Long,
        val dataStart: Long,
        val end: Long,
    )

    private class TrackInfo {
        var trackId: Int = -1
        var chapRefTrackIds: List<Int> = emptyList()
        var handlerType: String = ""
        var timescale: Long = 1000L
        var stts: List<Pair<Int, Long>> = emptyList() // (sampleCount, sampleDelta)
        var stsc: List<Triple<Int, Int, Int>> = emptyList() // (firstChunk, samplesPerChunk, sdi)
        var stszDefault: Int = 0
        var stszSizes: IntArray = IntArray(0)
        var chunkOffsets: LongArray = LongArray(0)
    }

    private fun parseFromChannel(ch: FileChannel, fallbackTotalMs: Long): List<ParsedM4bChapter> {
        val fileSize = ch.size()
        if (fileSize < 16) return emptyList()

        val moov = findChildBox(ch, 0L, fileSize, "moov") ?: return emptyList()

        // 1. Determine movie duration from mvhd if needed
        var movieDurMs = fallbackTotalMs
        findChildBox(ch, moov.dataStart, moov.end, "mvhd")?.let { mvhd ->
            val d = parseMvhdDurationMs(ch, mvhd)
            if (d > 0L) movieDurMs = d
        }

        // 2. Collect all tracks inside moov (for QuickTime/Audible `chap` track)
        val tracks = mutableListOf<TrackInfo>()
        var pos = moov.dataStart
        while (pos + 8 <= moov.end) {
            val box = readBoxHeader(ch, pos, moov.end) ?: break
            if (box.type == "trak") {
                parseTrack(ch, box)?.let { tracks.add(it) }
            }
            pos = box.end
        }

        // Prefer QuickTime / Audible `chap` track if referenced by an audio track
        val chapIds = tracks.flatMap { it.chapRefTrackIds }.toSet()
        val chapTrack = tracks.firstOrNull { it.trackId in chapIds && it.stts.isNotEmpty() && it.chunkOffsets.isNotEmpty() }
            ?: tracks.firstOrNull { (it.handlerType == "text" || it.handlerType == "sbtl") && it.stts.isNotEmpty() && it.chunkOffsets.isNotEmpty() }

        if (chapTrack != null) {
            val qtChapters = extractQuickTimeChapters(ch, chapTrack, movieDurMs)
            if (qtChapters.size >= 2) return qtChapters
        }

        // 3. Fallback: Nero `moov -> udta -> chpl`
        findChildBox(ch, moov.dataStart, moov.end, "udta")?.let { udta ->
            findChildBox(ch, udta.dataStart, udta.end, "chpl")?.let { chpl ->
                val neroChapters = parseNeroChpl(ch, chpl, movieDurMs)
                if (neroChapters.size >= 2) return neroChapters
            }
        }

        return emptyList()
    }

    private fun readBoxHeader(ch: FileChannel, offset: Long, limit: Long): Box? {
        if (offset + 8 > limit) return null
        val hdr = readBytes(ch, offset, 8) ?: return null
        val bb = ByteBuffer.wrap(hdr).order(ByteOrder.BIG_ENDIAN)
        val size32 = bb.int.toLong() and 0xFFFFFFFFL
        val type = String(hdr, 4, 4, Charsets.ISO_8859_1)
        val (size, dataStart) = when (size32) {
            0L -> (limit - offset) to (offset + 8)
            1L -> {
                if (offset + 16 > limit) return null
                val ext = readBytes(ch, offset + 8, 8) ?: return null
                val size64 = ByteBuffer.wrap(ext).order(ByteOrder.BIG_ENDIAN).long
                if (size64 < 16) return null
                size64 to (offset + 16)
            }
            else -> {
                if (size32 < 8) return null
                size32 to (offset + 8)
            }
        }
        val end = (offset + size).coerceAtMost(limit)
        if (end <= offset) return null
        return Box(type, offset, dataStart, end)
    }

    private fun findChildBox(ch: FileChannel, start: Long, end: Long, targetType: String): Box? {
        var pos = start
        while (pos + 8 <= end) {
            val box = readBoxHeader(ch, pos, end) ?: break
            if (box.type == targetType) return box
            pos = box.end
        }
        return null
    }

    private fun parseMvhdDurationMs(ch: FileChannel, mvhd: Box): Long {
        val len = (mvhd.end - mvhd.dataStart).coerceAtMost(40L).toInt()
        if (len < 20) return 0L
        val data = readBytes(ch, mvhd.dataStart, len) ?: return 0L
        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
        val version = bb.get().toInt() and 0xFF
        bb.position(4)
        return if (version == 1 && len >= 32) {
            bb.position(20)
            val timescale = bb.int.toLong() and 0xFFFFFFFFL
            val duration = bb.long
            if (timescale > 0) (duration * 1000L) / timescale else 0L
        } else {
            bb.position(12)
            val timescale = bb.int.toLong() and 0xFFFFFFFFL
            val duration = bb.int.toLong() and 0xFFFFFFFFL
            if (timescale > 0) (duration * 1000L) / timescale else 0L
        }
    }

    private fun parseTrack(ch: FileChannel, trak: Box): TrackInfo? {
        val info = TrackInfo()
        var pos = trak.dataStart
        while (pos + 8 <= trak.end) {
            val box = readBoxHeader(ch, pos, trak.end) ?: break
            when (box.type) {
                "tkhd" -> {
                    val data = readBytes(ch, box.dataStart, (box.end - box.dataStart).coerceAtMost(36L).toInt())
                    if (data != null && data.size >= 16) {
                        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
                        val ver = bb.get().toInt() and 0xFF
                        val idOff = if (ver == 1) 20 else 12
                        if (data.size >= idOff + 4) {
                            info.trackId = bb.getInt(idOff)
                        }
                    }
                }
                "tref" -> {
                    findChildBox(ch, box.dataStart, box.end, "chap")?.let { chap ->
                        val len = (chap.end - chap.dataStart).coerceAtMost(256L).toInt()
                        val data = readBytes(ch, chap.dataStart, len)
                        if (data != null && len >= 4) {
                            val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
                            val ids = mutableListOf<Int>()
                            while (bb.remaining() >= 4) ids.add(bb.int)
                            info.chapRefTrackIds = ids
                        }
                    }
                }
                "mdia" -> parseMdia(ch, box, info)
            }
            pos = box.end
        }
        return info
    }

    private fun parseMdia(ch: FileChannel, mdia: Box, info: TrackInfo) {
        var pos = mdia.dataStart
        while (pos + 8 <= mdia.end) {
            val box = readBoxHeader(ch, pos, mdia.end) ?: break
            when (box.type) {
                "mdhd" -> {
                    val data = readBytes(ch, box.dataStart, (box.end - box.dataStart).coerceAtMost(32L).toInt())
                    if (data != null && data.size >= 16) {
                        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
                        val ver = bb.get().toInt() and 0xFF
                        val tsOff = if (ver == 1) 20 else 12
                        if (data.size >= tsOff + 4) {
                            val ts = bb.getInt(tsOff).toLong() and 0xFFFFFFFFL
                            if (ts > 0) info.timescale = ts
                        }
                    }
                }
                "hdlr" -> {
                    val data = readBytes(ch, box.dataStart, (box.end - box.dataStart).coerceAtMost(24L).toInt())
                    if (data != null && data.size >= 12) {
                        info.handlerType = String(data, 8, 4, Charsets.ISO_8859_1)
                    }
                }
                "minf" -> {
                    findChildBox(ch, box.dataStart, box.end, "stbl")?.let { stbl ->
                        parseStbl(ch, stbl, info)
                    }
                }
            }
            pos = box.end
        }
    }

    private fun parseStbl(ch: FileChannel, stbl: Box, info: TrackInfo) {
        var pos = stbl.dataStart
        while (pos + 8 <= stbl.end) {
            val box = readBoxHeader(ch, pos, stbl.end) ?: break
            val payloadLen = (box.end - box.dataStart).coerceAtMost(2 * 1024 * 1024L).toInt()
            when (box.type) {
                "stts" -> {
                    val data = readBytes(ch, box.dataStart, payloadLen)
                    if (data != null && data.size >= 8) {
                        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
                        bb.position(4)
                        val count = bb.int.coerceAtMost((data.size - 8) / 8).coerceAtLeast(0)
                        val list = ArrayList<Pair<Int, Long>>(count)
                        for (i in 0 until count) {
                            val sc = bb.int
                            val sd = bb.int.toLong() and 0xFFFFFFFFL
                            list.add(sc to sd)
                        }
                        info.stts = list
                    }
                }
                "stsc" -> {
                    val data = readBytes(ch, box.dataStart, payloadLen)
                    if (data != null && data.size >= 8) {
                        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
                        bb.position(4)
                        val count = bb.int.coerceAtMost((data.size - 8) / 12).coerceAtLeast(0)
                        val list = ArrayList<Triple<Int, Int, Int>>(count)
                        for (i in 0 until count) {
                            list.add(Triple(bb.int, bb.int, bb.int))
                        }
                        info.stsc = list
                    }
                }
                "stsz" -> {
                    val data = readBytes(ch, box.dataStart, payloadLen)
                    if (data != null && data.size >= 12) {
                        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
                        bb.position(4)
                        info.stszDefault = bb.int
                        val sampleCount = bb.int.coerceAtLeast(0)
                        if (info.stszDefault == 0 && sampleCount > 0) {
                            val maxCnt = sampleCount.coerceAtMost((data.size - 12) / 4)
                            val arr = IntArray(maxCnt)
                            for (i in 0 until maxCnt) arr[i] = bb.int
                            info.stszSizes = arr
                        }
                    }
                }
                "stco" -> {
                    val data = readBytes(ch, box.dataStart, payloadLen)
                    if (data != null && data.size >= 8) {
                        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
                        bb.position(4)
                        val count = bb.int.coerceAtMost((data.size - 8) / 4).coerceAtLeast(0)
                        val arr = LongArray(count)
                        for (i in 0 until count) arr[i] = bb.int.toLong() and 0xFFFFFFFFL
                        info.chunkOffsets = arr
                    }
                }
                "co64" -> {
                    val data = readBytes(ch, box.dataStart, payloadLen)
                    if (data != null && data.size >= 8) {
                        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
                        bb.position(4)
                        val count = bb.int.coerceAtMost((data.size - 8) / 8).coerceAtLeast(0)
                        val arr = LongArray(count)
                        for (i in 0 until count) arr[i] = bb.long
                        info.chunkOffsets = arr
                    }
                }
            }
            pos = box.end
        }
    }

    private fun extractQuickTimeChapters(
        ch: FileChannel,
        track: TrackInfo,
        movieDurMs: Long,
    ): List<ParsedM4bChapter> {
        val sampleDurations = mutableListOf<Long>()
        for ((cnt, delta) in track.stts) {
            repeat(cnt.coerceAtMost(5000)) { sampleDurations.add(delta) }
        }
        val totalSamples = sampleDurations.size
        if (totalSamples < 2) return emptyList()

        // Expand sample offsets from stsc + stco/co64 + stsz
        val sampleOffsets = LongArray(totalSamples)
        val sampleSizes = IntArray(totalSamples) { i ->
            if (track.stszDefault > 0) track.stszDefault else track.stszSizes.getOrElse(i) { 0 }
        }

        val numChunks = track.chunkOffsets.size
        var sampleIdx = 0
        val stsc = track.stsc
        if (stsc.isEmpty()) {
            // Simple 1 sample per chunk fallback
            for (c in 0 until minOf(numChunks, totalSamples)) {
                sampleOffsets[c] = track.chunkOffsets[c]
            }
        } else {
            for (r in stsc.indices) {
                val firstChunk1 = stsc[r].first // 1-based
                val spc = stsc[r].second.coerceAtLeast(1)
                val nextFirstChunk1 = if (r + 1 < stsc.size) stsc[r + 1].first else (numChunks + 1)
                for (chunk1 in firstChunk1 until nextFirstChunk1) {
                    val chunk0 = chunk1 - 1
                    if (chunk0 !in 0 until numChunks || sampleIdx >= totalSamples) break
                    var curOff = track.chunkOffsets[chunk0]
                    for (k in 0 until spc) {
                        if (sampleIdx >= totalSamples) break
                        sampleOffsets[sampleIdx] = curOff
                        curOff += sampleSizes[sampleIdx].coerceAtLeast(0)
                        sampleIdx++
                    }
                }
            }
        }

        val ts = track.timescale.coerceAtLeast(1L)
        var cumTicks = 0L
        val out = mutableListOf<ParsedM4bChapter>()
        for (i in 0 until totalSamples) {
            val startMs = (cumTicks * 1000L) / ts
            cumTicks += sampleDurations[i]
            val endMs = (cumTicks * 1000L) / ts
            val sz = sampleSizes[i].coerceAtMost(4096)
            val title = if (sz >= 2 && sampleOffsets[i] > 0) {
                val raw = readBytes(ch, sampleOffsets[i], sz)
                decodeQuickTimeTextSample(raw)
            } else ""
            val cleanTitle = title.ifBlank { "Chapter ${i + 1}" }
            out.add(ParsedM4bChapter(cleanTitle, startMs, endMs.coerceAtLeast(startMs + 1000L)))
        }
        // Adjust final chapter endMs if movie duration is longer
        if (out.isNotEmpty() && movieDurMs > out.last().startMs) {
            val last = out.last()
            if (last.endMs < movieDurMs) {
                out[out.lastIndex] = last.copy(endMs = movieDurMs)
            }
        }
        return out
    }

    private fun decodeQuickTimeTextSample(raw: ByteArray?): String {
        if (raw == null || raw.size < 2) return ""
        val textLen = ((raw[0].toInt() and 0xFF) shl 8) or (raw[1].toInt() and 0xFF)
        if (textLen <= 0 || 2 + textLen > raw.size) return ""
        // Handle UTF-16 BOM if present, otherwise UTF-8
        return if (textLen >= 2 && (raw[2] == 0xFE.toByte() && raw[3] == 0xFF.toByte())) {
            String(raw, 4, textLen - 2, Charsets.UTF_16BE).trim()
        } else if (textLen >= 2 && (raw[2] == 0xFF.toByte() && raw[3] == 0xFE.toByte())) {
            String(raw, 4, textLen - 2, Charsets.UTF_16LE).trim()
        } else {
            String(raw, 2, textLen, Charsets.UTF_8).trim()
        }
    }

    private fun parseNeroChpl(ch: FileChannel, chpl: Box, movieDurMs: Long): List<ParsedM4bChapter> {
        val len = (chpl.end - chpl.dataStart).coerceAtMost(512 * 1024L).toInt()
        if (len < 10) return emptyList()
        val data = readBytes(ch, chpl.dataStart, len) ?: return emptyList()
        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
        val version = bb.get().toInt() and 0xFF
        bb.position(4) // skip flags(3)
        val count = if (version == 1) {
            if (bb.remaining() < 5) return emptyList()
            bb.int // reserved 4 bytes
            bb.get().toInt() and 0xFF
        } else {
            if (bb.remaining() < 1) return emptyList()
            bb.get().toInt() and 0xFF
        }
        val rawList = mutableListOf<Pair<Long, String>>()
        for (i in 0 until count) {
            if (bb.remaining() < 9) break
            val ts100ns = bb.long
            val nameLen = bb.get().toInt() and 0xFF
            if (bb.remaining() < nameLen) break
            val nameBytes = ByteArray(nameLen)
            bb.get(nameBytes)
            val title = String(nameBytes, Charsets.UTF_8).trim().ifBlank { "Chapter ${i + 1}" }
            rawList.add((ts100ns / 10_000L).coerceAtLeast(0L) to title)
        }
        if (rawList.size < 2) return emptyList()
        rawList.sortBy { it.first }
        return rawList.mapIndexed { idx, (startMs, title) ->
            val nextStart = if (idx + 1 < rawList.size) rawList[idx + 1].first else maxOf(movieDurMs, startMs + 60_000L)
            ParsedM4bChapter(title, startMs, nextStart.coerceAtLeast(startMs + 1000L))
        }
    }

    private fun readBytes(ch: FileChannel, offset: Long, length: Int): ByteArray? {
        if (length <= 0 || offset < 0) return null
        val buf = ByteBuffer.allocate(length)
        var total = 0
        ch.position(offset)
        while (total < length) {
            val n = ch.read(buf)
            if (n <= 0) break
            total += n
        }
        return if (total > 0) buf.array().copyOf(total) else null
    }
}
