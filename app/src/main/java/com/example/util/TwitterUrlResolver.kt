package com.example.util

import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * Resolves x.com / twitter.com status URLs (and t.co redirects) to direct
 * pbs.twimg.com / video.twimg.com media URLs, without a browser or auth.
 *
 * The X web page now requires JavaScript, so fetching a tweet URL directly
 * returns HTML ("JavaScript is not available"). The public JSON APIs below
 * return the real media URLs instead:
 *
 *   1. api.fxtwitter.com     (FixTweet — no auth, no key)
 *   2. api.vxtwitter.com     (backup)
 *   3. cdn.syndication.twimg.com (X's own public embed endpoint)
 */
object TwitterUrlResolver {

    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(10, TimeUnit.SECONDS)
        .followRedirects(true)
        .followSslRedirects(true)
        .build()

    private val tweetHosts = setOf(
        "x.com", "www.x.com", "mobile.x.com",
        "twitter.com", "www.twitter.com", "mobile.twitter.com"
    )
    private val statusRegex = Regex("""/status(?:es)?/(\d+)""")
    private val hostRegex = Regex("""^https?://([^/]+)""")

    fun isTweetUrl(url: String): Boolean {
        if (url.isBlank()) return false
        val u = url.trim()
        val host = hostOf(u) ?: return false
        if (host == "t.co") return true
        return host in tweetHosts && statusRegex.containsMatchIn(u)
    }

    fun extractTweetId(url: String): String? {
        var u = url.trim()
        if (hostOf(u) == "t.co") {
            val resolved = resolveRedirect(u)
            if (resolved != null) u = resolved
        }
        return statusRegex.find(u)?.groupValues?.getOrNull(1)
    }

    /**
     * Returns direct media URLs (photos first, then videos by default).
     * @param preferVideo put video URLs first (for pins flagged isVideo)
     */
    fun resolveToMediaUrls(url: String, preferVideo: Boolean = false): List<String> {
        val id = extractTweetId(url) ?: return emptyList()
        val out = mutableListOf<String>()

        // 1. FxTwitter
        try {
            val json = getJson("https://api.fxtwitter.com/i/status/$id")
            if (json != null) {
                val media = json.optJSONObject("tweet")?.optJSONObject("media")
                if (media != null) {
                    val photos = media.optJSONArray("photos")
                    val videos = media.optJSONArray("videos")
                    if (preferVideo) { collect(videos, out); collect(photos, out) }
                    else { collect(photos, out); collect(videos, out) }
                }
            }
        } catch (_: Throwable) {}

        if (out.isNotEmpty()) return out.distinct()

        // 2. vxTwitter
        try {
            val json = getJson("https://api.vxtwitter.com/i/status/$id")
            if (json != null) {
                val arr = json.optJSONArray("mediaURLs")
                if (arr != null) {
                    for (i in 0 until arr.length()) {
                        val s = arr.optString(i, "")
                        if (s.startsWith("http")) out.add(s)
                    }
                }
            }
        } catch (_: Throwable) {}

        if (out.isNotEmpty()) return out.distinct()

        // 3. X syndication (official embed endpoint)
        try {
            val json = getJson("https://cdn.syndication.twimg.com/tweet-result?id=$id&token=a")
            if (json != null) {
                val details = json.optJSONArray("mediaDetails")
                if (details != null) {
                    for (i in 0 until details.length()) {
                        val s = details.optJSONObject(i)?.optString("media_url_https", "") ?: ""
                        if (s.startsWith("http")) out.add(s)
                    }
                }
                val ents = json.optJSONObject("entities")?.optJSONArray("media")
                if (ents != null) {
                    for (i in 0 until ents.length()) {
                        val s = ents.optJSONObject(i)?.optString("media_url_https", "") ?: ""
                        if (s.startsWith("http")) out.add(s)
                    }
                }
            }
        } catch (_: Throwable) {}

        return out.distinct()
    }

    private fun collect(arr: JSONArray?, out: MutableList<String>) {
        if (arr == null) return
        for (i in 0 until arr.length()) {
            val u = arr.optJSONObject(i)?.optString("url", "") ?: ""
            if (u.startsWith("http")) out.add(u)
        }
    }

    private fun getJson(url: String): JSONObject? {
        val req = Request.Builder()
            .url(url)
            .header("Accept", "application/json")
            .header("User-Agent",
                "Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 " +
                    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36")
            .build()
        http.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) return null
            val body = resp.body?.string() ?: return null
            val trimmed = body.trimStart()
            // Guard: never treat an HTML error page as JSON
            if (trimmed.isEmpty() || trimmed.startsWith("<")) return null
            return JSONObject(body)
        }
    }

    private fun resolveRedirect(url: String): String? {
        try {
            val req = Request.Builder().url(url).head().build()
            http.newCall(req).execute().use { resp ->
                return resp.request.url.toString()
            }
        } catch (_: Throwable) {
            return null
        }
    }

    private fun hostOf(url: String): String? {
        return try {
            java.net.URI(url).host?.lowercase()
        } catch (_: Throwable) {
            hostRegex.find(url)?.groupValues?.getOrNull(1)?.lowercase()
        }
    }
}
