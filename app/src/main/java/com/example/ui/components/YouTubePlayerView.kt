package com.example.ui.components

// v1-youtube
import android.annotation.SuppressLint
import android.graphics.Color
import android.view.ViewGroup
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.viewinterop.AndroidView


@SuppressLint("SetJavaScriptEnabled")
@Composable
fun YouTubePlayerView(
    videoId: String,
    modifier: Modifier = Modifier
) {
    if (videoId.isBlank()) return

    val embedUrl = remember(videoId) {
        "https://www.youtube.com/embed/$videoId?autoplay=1&playsinline=1&rel=0&modestbranding=1"
    }

    val webViewRef = remember { androidx.compose.runtime.mutableStateOf<WebView?>(null) }

    DisposableEffect(videoId) {
        onDispose {
            try {
                webViewRef.value?.loadUrl("about:blank")
                webViewRef.value?.destroy()
            } catch (_: Throwable) {}
            webViewRef.value = null
        }
    }

    AndroidView(
        modifier = modifier,
        factory = { ctx ->
            WebView(ctx).apply {
                layoutParams = ViewGroup.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.MATCH_PARENT
                )
                setBackgroundColor(Color.BLACK)
                settings.apply {
                    javaScriptEnabled = true
                    domStorageEnabled = true
                    mediaPlaybackRequiresUserGesture = false
                    userAgentString = "Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
                }
                webViewClient = WebViewClient()
                loadUrl(embedUrl)
                webViewRef.value = this
            }
        },
        update = { wv ->
            if (wv.url != embedUrl) {
                wv.loadUrl(embedUrl)
            }
        }
    )
}
