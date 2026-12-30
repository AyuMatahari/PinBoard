package com.example.util

import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

/**
 * Resolves x.com / twitter.com status URLs to direct pbs.twimg.com /
 * video.twimg.com media URLs.
 *
 * v2 — performance:
 *   - 1-hour in-memory cache per tweet ID
 *   - 5s timeouts (was 10s)
 *   - FxTwitter + syndication run in parallel (first non-empty wins)
 *   - name=medium for display (default), name=orig for downloads
 */
object TwitterUrlResolver {

    private const val CACHE_TTL_MS = 60 * 60 * 1000L

    private val http = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(5, TimeUnit.SECONDS)
        .followRedirects(true)
        .followSslRedirects(true)
        .build()

    private data class CachedMedia(val urls: List<String>, val timestamp: Long)
    private val cache = ConcurrentHashMap<String, CachedMedia>()

    private val tweetHosts = setOf(
        "x.com", "www.x.com", "mobile.x.com",
        "twitter.com", "www.twitter.com", "mobile.twitter.com",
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

    fun resolveToMediaUrls(
        url: String,
        preferVideo: Boolean = false,
        preferOrig: Boolean = false,
    ): List<String> {
        val id = extractTweetId(url) ?: return emptyList()

        val cached = cache[id]
        if (cached != null && System.currentTimeMillis() - cached.timestamp < CACHE_TTL_MS) {
            return cached.urls
        }

        // Parallel: FxTwitter + syndication race
        var fxtResult: List<String> = emptyList()
        var synResult: List<String> = emptyList()

        val fxtThread = Thread {
            fxtResult = try { resolveFxTwitter(id) } catch (_: Throwable) { emptyList() }
        }
        val synThread = Thread {
            synResult = try { resolveSyndication(id) } catch (_: Throwable) { emptyList() }
        }
        fxtThread.start(); synThread.start()
        fxtThread.join(5500); synThread.join(500)

        val urls = fxtResult.ifEmpty { synResult }
            .map { rewriteQuality(it, preferOrig) }
            .filter { it.isNotBlank() }

        if (urls.isNotEmpty()) {
            cache[id] = CachedMedia(urls, System.currentTimeMillis())
            return urls
        }

        // Slow fallback: vxTwitter
        try {
            val vx = resolveVxTwitter(id).map { rewriteQuality(it, preferOrig) }
            if (vx.isNotEmpty()) {
                cache[id] = CachedMedia(vx, System.currentTimeMillis())
                return vx
            }
        } catch (_: Throwable) {}

        return emptyList()
    }

    private fun rewriteQuality(url: String, preferOrig: Boolean): String {
        if (!url.startsWith("http")) return url
        val nameParam = if (preferOrig) "orig" else "medium"
        return try {
            val parsed = okhttp3.HttpUrl.Companion.run { url.toHttpUrlOrNull() } ?: return url
            if (parsed.host.endsWith("twimg.com")) {
                parsed.newBuilder()
                    .setQueryParameter("name", nameParam)
                    .build().toString()
            } else url
        } catch (_: Throwable) { url }
    }

    private fun resolveFxTwitter(id: String): List<String> {
        val json = getJson("https://api.fxtwitter.com/i/status/$id") ?: return emptyList()
        val media = json.optJSONObject("tweet")?.optJSONObject("media") ?: return emptyList()
        val out = mutableListOf<String>()
        collect(media.optJSONArray("photos"), out)
        collect(media.optJSONArray("videos"), out)
        return out
    }

    private fun resolveVxTwitter(id: String): List<String> {
        val json = getJson("https://api.vxtwitter.com/i/status/$id") ?: return emptyList()
        val arr = json.optJSONArray("mediaURLs") ?: return emptyList()
        val out = mutableListOf<String>()
        for (i in 0 until arr.length()) {
            val s = arr.optString(i, "")
            if (s.startsWith("http")) out.add(s)
        }
        return out
    }

    private fun resolveSyndication(id: String): List<String> {
        val json = getJson("https://cdn.syndication.twimg.com/tweet-result?id=$id&token=a")
            ?: return emptyList()
        val out = mutableListOf<String>()
        json.optJSONArray("mediaDetails")?.let { arr ->
            for (i in 0 until arr.length()) {
                val s = arr.optJSONObject(i)?.optString("media_url_https", "") ?: ""
                if (s.startsWith("http")) out.add(s)
            }
        }
        json.optJSONObject("entities")?.optJSONArray("media")?.let { arr ->
            for (i in 0 until arr.length()) {
                val s = arr.optJSONObject(i)?.optString("media_url_https", "") ?: ""
                if (s.startsWith("http")) out.add(s)
            }
        }
        return out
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
        } catch (_: Throwable) { return null }
    }

    private fun hostOf(url: String): String? = try {
        java.net.URI(url).host?.lowercase()
    } catch (_: Throwable) {
        hostRegex.find(url)?.groupValues?.getOrNull(1)?.lowercase()
    }
}
