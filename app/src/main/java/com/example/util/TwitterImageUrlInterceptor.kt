package com.example.util

import okhttp3.HttpUrl
import okhttp3.Interceptor
import okhttp3.Response

/**
 * 1. x.com / twitter.com status URLs are resolved to direct pbs.twimg.com
 *    media URLs before the request goes out (otherwise the CDN returns the
 *    X web-app HTML page, which is not an image).
 * 2. pbs.twimg.com/media URLs are normalized so format= matches the real
 *    path extension (X stores newer uploads as PNG/WebP; hardcoding jpg
 *    returns 404).
 */
object TwitterImageUrlInterceptor : Interceptor {

    private val mediaPathRegex =
        Regex("""^/media/([A-Za-z0-9_-]+)(?:\.([A-Za-z0-9]+))?$""")
    private val legacySuffixRegex = Regex(""":[A-Za-z0-9]+$""")
    private val tweetHosts = setOf(
        "x.com", "www.x.com", "mobile.x.com",
        "twitter.com", "www.twitter.com", "mobile.twitter.com", "t.co"
    )

    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val url = request.url

        // --- 1. Resolve tweet page URLs to direct media URLs ---
        if (url.host in tweetHosts) {
            val preferOrig = request.header("X-PinBoard-Quality") == "orig"
            val candidates = TwitterUrlResolver.resolveToMediaUrls(url.toString(), preferOrig = preferOrig)
            for (mediaUrl in candidates) {
                val newReq = request.newBuilder().url(mediaUrl).build()
                val resp = chain.proceed(newReq)
                val ct = resp.header("Content-Type") ?: ""
                if (resp.isSuccessful && !ct.startsWith("text/html")) {
                    return resp
                }
                resp.close()
            }
            // Resolution failed: fall through with the original request.
        }

        // --- 2. pbs.twimg.com format normalization ---
        if (!url.host.endsWith("twimg.com")) return chain.proceed(request)
        if (!url.encodedPath.startsWith("/media/")) return chain.proceed(request)

        val cleanedPath = url.encodedPath.replace(legacySuffixRegex, "")
        val match = mediaPathRegex.matchEntire(cleanedPath)
            ?: return chain.proceed(request)

        val mediaId = match.groupValues[1]
        val pathExt = match.groupValues
            .getOrNull(2)
            ?.lowercase()
            ?.takeIf { it.isNotEmpty() }
            ?.let { if (it == "jpeg") "jpg" else it }

        val queryFormat = url.queryParameter("format")
            ?.lowercase()
            ?.takeIf { it.isNotEmpty() }
            ?.let { if (it == "jpeg") "jpg" else it }

        val requestedName =
            url.queryParameter("name")?.takeIf { it.isNotEmpty() } ?: "large"

        val primaryFormat = pathExt ?: queryFormat ?: "jpg"
        val candidates = mutableListOf(primaryFormat)
        if (pathExt == null) {
            candidates.add("jpg")
            candidates.add("png")
            candidates.add("webp")
        }

        var lastResponse: Response? = null
        for (fmt in candidates.distinct()) {
            val newUrl: HttpUrl = url.newBuilder()
                .encodedPath("/media/$mediaId")
                .query(null)
                .addQueryParameter("format", fmt)
                .addQueryParameter("name", requestedName)
                .build()

            val newRequest = request.newBuilder().url(newUrl).build()
            val response = chain.proceed(newRequest)

            if (response.isSuccessful || response.code != 404) {
                lastResponse?.close()
                return response
            }
            lastResponse?.close()
            lastResponse = response
        }
        return lastResponse ?: chain.proceed(request)
    }
}
