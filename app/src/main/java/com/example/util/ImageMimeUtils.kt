package com.example.util

/**
 * MIME / extension resolution with magic-byte fallback.
 *
 * Priority (highest → lowest):
 *   1. Magic-byte sniff       (ground truth — actual image bytes)
 *   2. HTTP Content-Type      (server's claim)
 *   3. pin.mimeType           (cached, if not default)
 *   4. URL extension
 *   5. "image/jpeg"           (final fallback)
 */
object ImageMimeUtils {

    fun resolveMime(
        pinMime: String,
        imageUrl: String,
        contentTypeHeader: String? = null,
        sampleBytes: ByteArray? = null,
        sampleLength: Int = 0
    ): String {
        // 1. Magic bytes
        if (sampleBytes != null && sampleLength > 0) {
            sniffMimeFromBytes(sampleBytes, sampleLength)?.let { return it }
        }
        // 2. Content-Type header
        if (!contentTypeHeader.isNullOrBlank()) {
            val ct = contentTypeHeader.substringBefore(";").trim().lowercase()
            if (ct.startsWith("image/")) return ct
        }
        // 3. pin.mimeType
        val pm = pinMime.lowercase().substringBefore(";").trim()
        if (pm.startsWith("image/") && pm != "image/jpeg") return pm
        // 4. URL
        mimeFromUrl(imageUrl)?.let { return it }
        // 5. jpg fallback
        return "image/jpeg"
    }

    fun sniffMimeFromBytes(bytes: ByteArray, length: Int): String? {
        if (length < 2) return null
        fun b(i: Int): Int = bytes[i].toInt() and 0xFF

        // JPEG: FF D8 FF
        if (length >= 3 && b(0) == 0xFF && b(1) == 0xD8 && b(2) == 0xFF) return "image/jpeg"

        // PNG: 89 50 4E 47 0D 0A 1A 0A
        if (length >= 8 && b(0) == 0x89 && b(1) == 0x50 && b(2) == 0x4E && b(3) == 0x47
            && b(4) == 0x0D && b(5) == 0x0A && b(6) == 0x1A && b(7) == 0x0A) return "image/png"

        // GIF: 'GIF8' (GIF87a / GIF89a)
        if (length >= 4 && b(0) == 0x47 && b(1) == 0x49 && b(2) == 0x46 && b(3) == 0x38) return "image/gif"

        // WebP: 'RIFF' ..... 'WEBP'
        if (length >= 12 && b(0) == 0x52 && b(1) == 0x49 && b(2) == 0x46 && b(3) == 0x46
            && b(8) == 0x57 && b(9) == 0x45 && b(10) == 0x42 && b(11) == 0x50) return "image/webp"

        // BMP: 'BM'
        if (b(0) == 0x42 && b(1) == 0x4D) return "image/bmp"

        // AVIF / HEIC: ....'ftyp'brand
        if (length >= 12 && b(4) == 0x66 && b(5) == 0x74 && b(6) == 0x79 && b(7) == 0x70) {
            val brand = String(bytes, 8, 4, Charsets.US_ASCII)
            when (brand) {
                "avif", "avis" -> return "image/avif"
                "heic", "heix", "heif", "mif1", "msf1" -> return "image/heic"
            }
        }

        // SVG (loose — starts with '<svg' or '<?xml')
        if (length >= 4) {
            val head = String(bytes, 0, minOf(length, 64), Charsets.US_ASCII).trimStart()
            if (head.startsWith("<svg", ignoreCase = true)) return "image/svg+xml"
        }

        // ---- Video containers ----
        // MP4 / MOV / M4V / 3GP: bytes 4..7 == "ftyp", brand at 8..11
        if (length >= 12 && b(4) == 0x66 && b(5) == 0x74 && b(6) == 0x79 && b(7) == 0x70) {
            val brand = String(bytes, 8, 4, Charsets.US_ASCII)
            when {
                brand.startsWith("qt") -> return "video/quicktime"
                brand.startsWith("3gp") || brand.startsWith("3gg") -> return "video/3gpp"
                brand.startsWith("avif") || brand.startsWith("avis") -> return "image/avif"
                brand.startsWith("heic") || brand.startsWith("heix") || brand.startsWith("mif1") -> return "image/heic"
                brand.startsWith("M4A") -> return "audio/mp4"
                else -> return "video/mp4"
            }
        }
        // WebM / Matroska: 1A 45 DF A3 (EBML)
        if (length >= 4 && b(0) == 0x1A && b(1) == 0x45 && b(2) == 0xDF && b(3) == 0xA3) {
            return "video/webm"
        }
        // AVI: "RIFF" .... "AVI "
        if (length >= 12 && b(0) == 0x52 && b(1) == 0x49 && b(2) == 0x46 && b(3) == 0x46
            && b(8) == 0x41 && b(9) == 0x56 && b(10) == 0x49 && b(11) == 0x20) {
            return "video/x-msvideo"
        }
        // FLV: "FLV"
        if (length >= 3 && b(0) == 0x46 && b(1) == 0x4C && b(2) == 0x56) {
            return "video/x-flv"
        }

        return null
    }

    fun mimeFromUrl(url: String): String? {
        if (url.isBlank()) return null
        val lower = url.lowercase().substringBefore('?').substringBefore('#')
        return when {
            lower.endsWith(".gif") -> "image/gif"
            lower.endsWith(".png") -> "image/png"
            lower.endsWith(".webp") -> "image/webp"
            lower.endsWith(".avif") -> "image/avif"
            lower.endsWith(".svg") -> "image/svg+xml"
            lower.endsWith(".bmp") -> "image/bmp"
            lower.endsWith(".heic") -> "image/heic"
            lower.endsWith(".jpeg") || lower.endsWith(".jpg") -> "image/jpeg"
            else -> null
        }
    }

    fun extensionFor(mime: String): String = when (mime.lowercase().substringBefore(";").trim()) {
        "image/gif" -> "gif"
        "image/png" -> "png"
        "image/webp" -> "webp"
        "image/avif" -> "avif"
        "image/svg+xml" -> "svg"
        "image/bmp" -> "bmp"
        "image/heic" -> "heic"
        else -> "jpg"
    }

    fun isAnimated(mime: String, url: String): Boolean {
        if (mime.lowercase().contains("gif")) return true
        val lower = url.lowercase().substringBefore('?').substringBefore('#')
        return lower.endsWith(".gif")
    }

    // ---------- Video support ----------

    fun isVideoMime(mime: String): Boolean =
        mime.lowercase().substringBefore(";").trim().startsWith("video/")

    fun isVideoUrl(url: String): Boolean = videoMimeFromUrl(url) != null

    fun videoMimeFromUrl(url: String): String? {
        if (url.isBlank()) return null
        val lower = url.lowercase().substringBefore('?').substringBefore('#')
        return when {
            lower.endsWith(".mp4") -> "video/mp4"
            lower.endsWith(".m4v") -> "video/mp4"
            lower.endsWith(".webm") -> "video/webm"
            lower.endsWith(".mov") -> "video/quicktime"
            lower.endsWith(".mkv") -> "video/x-matroska"
            lower.endsWith(".avi") -> "video/x-msvideo"
            lower.endsWith(".ogv") -> "video/ogg"
            lower.endsWith(".3gp") -> "video/3gpp"
            lower.endsWith(".flv") -> "video/x-flv"
            lower.endsWith(".wmv") -> "video/x-ms-wmv"
            lower.endsWith(".mpg") || lower.endsWith(".mpeg") -> "video/mpeg"
            lower.endsWith(".ts") -> "video/mp2t"
            lower.contains(".m3u8") -> "application/vnd.apple.mpegurl"
            else -> null
        }
    }

    // ---------- YouTube detection ----------

    fun isYouTubeUrl(url: String): Boolean = extractYouTubeVideoId(url) != null

    fun extractYouTubeVideoId(url: String): String? {
        if (url.isBlank()) return null
        val u = url.trim()
        // youtu.be/VIDEO_ID
        Regex("""youtu\\.be/([A-Za-z0-9_-]{11})""").find(u)?.groupValues?.getOrNull(1)?.let { return it }
        // youtube.com/watch?...v=VIDEO_ID
        Regex("""youtube\\.com/watch\\?(?:[^&]*&)*v=([A-Za-z0-9_-]{11})""").find(u)?.groupValues?.getOrNull(1)?.let { return it }
        // youtube.com/shorts/VIDEO_ID
        Regex("""youtube\\.com/shorts/([A-Za-z0-9_-]{11})""").find(u)?.groupValues?.getOrNull(1)?.let { return it }
        // youtube.com/embed/VIDEO_ID
        Regex("""youtube\\.com/embed/([A-Za-z0-9_-]{11})""").find(u)?.groupValues?.getOrNull(1)?.let { return it }
        // youtube.com/v/VIDEO_ID (legacy)
        Regex("""youtube\\.com/v/([A-Za-z0-9_-]{11})""").find(u)?.groupValues?.getOrNull(1)?.let { return it }
        return null
    }


    // ---------- Twitter image URL normalization ----------
    private val TWIMG_LEGACY = Regex("""(https?://pbs\.twimg\.com/media/[A-Za-z0-9_-]+)\.(jpg|jpeg|png|webp):[a-z0-9]+""")

    fun normalizeTwitterImageUrl(url: String): String {
        if (url.isBlank()) return url
        return TWIMG_LEGACY.replace(url) { m ->
            val base = m.groupValues[1]
            val ext = m.groupValues[2].lowercase()
            "$base?format=$ext&name=large"
        }
    }
}
