package com.example.util

import okhttp3.HttpUrl
import okhttp3.Interceptor
import okhttp3.Response

/**
 * Normalizes pbs.twimg.com media URLs so the CDN's format= query parameter
 * matches the real media extension.
 *
 * pbs.twimg.com returns 404 when the path extension and format= disagree
 * (e.g. /media/<id>.png?format=jpg). Newer X uploads are often PNG or WebP,
 * so hardcoding format=jpg breaks them while older JPEGs keep working.
 *
 * The path extension, when present, wins over any format= query parameter.
 * If there is no extension information at all, the interceptor retries with
 * jpg, then png, then webp, and returns the first response that is not a 404.
 */
object TwitterImageUrlInterceptor : Interceptor {

    private val mediaPathRegex =
        Regex("""^/media/([A-Za-z0-9_-]+)(?:\.([A-Za-z0-9]+))?$""")
    private val legacySuffixRegex = Regex(""":[A-Za-z0-9]+$""")

    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val url = request.url

        if (!url.host.endsWith("twimg.com")) return chain.proceed(request)
        if (!url.encodedPath.startsWith("/media/")) return chain.proceed(request)

        // Drop legacy ":large" / ":orig" suffix before matching the path.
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

        // The path extension is the real stored format. If it exists, it wins.
        val primaryFormat = pathExt ?: queryFormat ?: "jpg"

        val candidates = mutableListOf<String>()
        candidates.add(primaryFormat)
        if (pathExt == null) {
            // No extension in the path: the format= may be wrong, so allow
            // the other formats X commonly stores.
            candidates.add("jpg")
            candidates.add("png")
            candidates.add("webp")
        }
        val uniqueCandidates = candidates.distinct()

        var lastResponse: Response? = null

        for (fmt in uniqueCandidates) {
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

        // All candidates returned 404: return the last response (still open).
        return lastResponse ?: chain.proceed(request)
    }
}
