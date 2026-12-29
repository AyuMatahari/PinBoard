package com.example.util

import okhttp3.Interceptor

/**
 * Strips the Referer header for Twitter/X image hosts.
 *
 * pbs.twimg.com returns 403 when a cross-origin Referer is present and 200
 * when it is absent — this is the documented reason images stop loading in
 * third-party clients. Using a shared object avoids declaring the same
 * private interceptor in multiple files (which caused a visibility error).
 */
object NoRefererInterceptor {

    val instance: Interceptor = Interceptor { chain ->
        val request = chain.request()
        val host = request.url.host.lowercase()
        if (host.endsWith("twimg.com")
            || host.endsWith("twitter.com")
            || host.endsWith("x.com")
        ) {
            chain.proceed(request.newBuilder().removeHeader("Referer").build())
        } else {
            chain.proceed(request)
        }
    }
}
