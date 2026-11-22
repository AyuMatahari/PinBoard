#!/usr/bin/env python3
"""
PinBoard Gallery — YouTube playback + small play icon + two-stage back
"""
import os, re, sys, json, time, shutil, datetime, subprocess, urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.resolve()
REPO_NAME = "PinBoard"; APP_NAME = "PinBoard"; ARTIFACT = "app-release"
PACKAGE_ID = "com.aistudio.pinboardgallery.kzwvpt"
KEYSTORE_FILE = "release.keystore"; KEYSTORE_ALIAS = "upload"
KEYSTORE_PASS = "PinBoardRelease2025"
KEYSTORE_DNAME = "CN=PinBoard Gallery, OU=PinBoard, O=PinBoard, L=Unknown, ST=Unknown, C=US"
KEYSTORE_VALIDITY = "10000"

WORKFLOW_YAML = """\
name: Build APK
on:
  workflow_dispatch:
jobs:
  build:
    runs-on: ubuntu-latest
    env:
      JAVA_TOOL_OPTIONS: "-Djava.awt.headless=true"
      GRADLE_OPTS: "-Djava.awt.headless=true"
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-java@v4
        with: { distribution: temurin, java-version: '17' }
      - uses: android-actions/setup-android@v3
        with: { packages: '' }
      - run: yes | sdkmanager --licenses >/dev/null 2>&1 || true
      - run: sdkmanager --install "platforms;android-36" "build-tools;36.0.0" >/dev/null 2>&1 || true
      - name: Verify keystore
        run: |
          [ -f release.keystore ] || exit 1
          keytool -list -keystore release.keystore -storepass PinBoardRelease2025 2>/dev/null | grep -q upload
      - uses: gradle/actions/setup-gradle@v3
        with: { gradle-version: wrapper }
      - run: chmod +x ./gradlew
      - run: ./gradlew :app:assembleRelease --stacktrace --no-daemon
      - name: Verify APK
        run: |
          APK=$(find app/build/outputs/apk/release -name "*.apk" | head -1)
          [ -n "$APK" ] || exit 1
          BT=$(ls -d $ANDROID_HOME/build-tools/* | sort -V | tail -1)
          "$BT/apksigner" verify --verbose --print-certs "$APK"
      - uses: actions/upload-artifact@v4
        with: { name: app-release, path: app/build/outputs/apk/release/*.apk, if-no-files-found: error }
"""


def log(m): print(m, flush=True)


def run(cmd, cwd=None, check=True, capture=False):
    log(f"> {' '.join(cmd) if isinstance(cmd, list) else cmd}")
    try:
        return subprocess.run(cmd, cwd=str(cwd or PROJECT_ROOT), check=check,
                              capture_output=capture, text=True, shell=isinstance(cmd, str))
    except subprocess.CalledProcessError as e:
        if e.stdout: log(f"  out: {e.stdout}")
        if e.stderr: log(f"  err: {e.stderr}")
        if check: raise


def tool_available(name):
    try:
        subprocess.run([name, "--version"], capture_output=True, check=True, timeout=5)
        return True
    except Exception: return False


# ============================================================
# PATCH 1 — ImageMimeUtils: YouTube detection helpers
# ============================================================
def patch_image_mime_utils_youtube():
    log("\n=== PATCH: ImageMimeUtils (YouTube) ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/ImageMimeUtils.kt"
    if not f.exists(): log("  ✗ not found"); sys.exit(1)
    t = f.read_text(encoding="utf-8")

    if "fun isYouTubeUrl" in t:
        log("  ✓ already patched"); return

    # Append before final closing brace of the object
    last_brace = t.rfind("}")
    if last_brace < 0:
        log("  ✗ no closing brace"); sys.exit(1)

    helpers = (
        "\n"
        "    // ---------- YouTube detection ----------\n"
        "\n"
        "    fun isYouTubeUrl(url: String): Boolean = extractYouTubeVideoId(url) != null\n"
        "\n"
        "    fun extractYouTubeVideoId(url: String): String? {\n"
        "        if (url.isBlank()) return null\n"
        "        val u = url.trim()\n"
        "        // youtu.be/VIDEO_ID\n"
        "        Regex(\"\"\"youtu\\\\.be/([A-Za-z0-9_-]{11})\"\"\").find(u)?.groupValues?.getOrNull(1)?.let { return it }\n"
        "        // youtube.com/watch?...v=VIDEO_ID\n"
        "        Regex(\"\"\"youtube\\\\.com/watch\\\\?(?:[^&]*&)*v=([A-Za-z0-9_-]{11})\"\"\").find(u)?.groupValues?.getOrNull(1)?.let { return it }\n"
        "        // youtube.com/shorts/VIDEO_ID\n"
        "        Regex(\"\"\"youtube\\\\.com/shorts/([A-Za-z0-9_-]{11})\"\"\").find(u)?.groupValues?.getOrNull(1)?.let { return it }\n"
        "        // youtube.com/embed/VIDEO_ID\n"
        "        Regex(\"\"\"youtube\\\\.com/embed/([A-Za-z0-9_-]{11})\"\"\").find(u)?.groupValues?.getOrNull(1)?.let { return it }\n"
        "        // youtube.com/v/VIDEO_ID (legacy)\n"
        "        Regex(\"\"\"youtube\\\\.com/v/([A-Za-z0-9_-]{11})\"\"\").find(u)?.groupValues?.getOrNull(1)?.let { return it }\n"
        "        return null\n"
        "    }\n"
        "\n"
    )
    t = t[:last_brace] + helpers + t[last_brace:]
    f.write_text(t, encoding="utf-8")
    log("  ✓ isYouTubeUrl + extractYouTubeVideoId added")


# ============================================================
# NEW FILE — YouTubePlayerView.kt
# ============================================================
NEW_YOUTUBE_PLAYER = r'''package com.example.ui.components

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
'''


def write_youtube_player():
    log("\n=== PATCH: new YouTubePlayerView.kt ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/ui/components/YouTubePlayerView.kt"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(NEW_YOUTUBE_PLAYER, encoding="utf-8")
    log("  ✓ created")


# ============================================================
# PATCH 2 — FullscreenGalleryViewer: 3 fixes
# ============================================================
def patch_fullscreen_viewer():
    log("\n=== PATCH: FullscreenGalleryViewer (3 fixes) ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/ui/components/FullscreenGalleryViewer.kt"
    if not f.exists(): log("  ✗ not found"); sys.exit(1)
    t = f.read_text(encoding="utf-8")
    changed = False

    # Ensure required imports
    if "import androidx.compose.foundation.border" not in t:
        for anchor in [
            "import androidx.compose.foundation.background\n",
            "import androidx.compose.foundation.clickable\n",
        ]:
            if anchor in t:
                t = t.replace(anchor, anchor + "import androidx.compose.foundation.border\n", 1)
                changed = True
                break

    if "import androidx.compose.material.icons.filled.PlayArrow" not in t:
        for anchor in [
            "import androidx.compose.material.icons.filled.Download\n",
            "import androidx.compose.material.icons.filled.Close\n",
            "import androidx.compose.material.icons.filled.ContentCopy\n",
        ]:
            if anchor in t:
                t = t.replace(anchor, anchor + "import androidx.compose.material.icons.filled.PlayArrow\n", 1)
                changed = True
                break

    # ---------------- Fix 3: Back handler (two-stage) ----------------
    old_bh = (
        "    BackHandler {\n"
        "        com.example.util.VideoPlayerManager.release()\n"
        "        onClose()\n"
        "    }\n"
    )
    new_bh = (
        "    BackHandler {\n"
        "        if (playingVideoPinId != null) {\n"
        "            com.example.util.VideoPlayerManager.release()\n"
        "            playingVideoPinId = null\n"
        "        } else {\n"
        "            onClose()\n"
        "        }\n"
        "    }\n"
    )
    if old_bh in t:
        t = t.replace(old_bh, new_bh, 1)
        changed = True
        log("  ✓ Fix 3: two-stage back")
    elif "if (playingVideoPinId != null)" in t:
        log("  ✓ Fix 3: already patched")

    # ---------------- Fix 2a: small play icon at TopStart ----------------
    old_icon = (
        "                // Centered play button — no autoplay\n"
        "                if (pin.isVideo) {\n"
        "                    androidx.compose.foundation.layout.Box(\n"
        "                        modifier = Modifier\n"
        "                            .align(Alignment.Center)\n"
        "                            .size(96.dp),\n"
        "                        contentAlignment = Alignment.Center\n"
        "                    ) {\n"
        "                        Surface(\n"
        "                            shape = CircleShape,\n"
        "                            color = Color.Black.copy(alpha = 0.6f),\n"
        "                            modifier = Modifier\n"
        "                                .fillMaxSize()\n"
        "                                .clickable {\n"
        "                                    playingVideoPinId = pin.id\n"
        "                                    com.example.util.VideoPlayerManager.play(context, pin)\n"
        "                                }\n"
        "                                .testTag(\"fullscreen_play_video_${pin.id}\")\n"
        "                        ) {\n"
        "                            androidx.compose.foundation.layout.Box(contentAlignment = Alignment.Center) {\n"
        "                                Icon(\n"
        "                                    imageVector = Icons.Default.PlayArrow,\n"
        "                                    contentDescription = \"Play video\",\n"
        "                                    tint = Color.White,\n"
        "                                    modifier = Modifier.size(56.dp)\n"
        "                                )\n"
        "                            }\n"
        "                        }\n"
        "                    }\n"
        "                }\n"
    )
    new_icon = (
        "                // Small play button — top-left, same size as masonry\n"
        "                if (pin.isVideo) {\n"
        "                    androidx.compose.foundation.layout.Box(\n"
        "                        modifier = Modifier\n"
        "                            .align(Alignment.TopStart)\n"
        "                            .padding(6.dp)\n"
        "                            .size(28.dp)\n"
        "                            .clip(CircleShape)\n"
        "                            .background(Color.Black.copy(alpha = 0.55f))\n"
        "                            .border(1.5.dp, Color.White, CircleShape)\n"
        "                            .clickable {\n"
        "                                playingVideoPinId = pin.id\n"
        "                                val videoUrlForCheck = pin.videoUrl ?: pin.imageUrl\n"
        "                                if (!com.example.util.ImageMimeUtils.isYouTubeUrl(videoUrlForCheck)) {\n"
        "                                    com.example.util.VideoPlayerManager.play(context, pin)\n"
        "                                }\n"
        "                            }\n"
        "                            .testTag(\"fullscreen_play_video_${pin.id}\"),\n"
        "                        contentAlignment = Alignment.Center\n"
        "                    ) {\n"
        "                        Icon(\n"
        "                            imageVector = Icons.Default.PlayArrow,\n"
        "                            contentDescription = \"Play video\",\n"
        "                            tint = Color.White,\n"
        "                            modifier = Modifier.size(15.dp)\n"
        "                        )\n"
        "                    }\n"
        "                }\n"
    )
    if old_icon in t:
        t = t.replace(old_icon, new_icon, 1)
        changed = True
        log("  ✓ Fix 2a: small play icon (28dp TopStart)")
    elif ".align(Alignment.TopStart)" in t and "fullscreen_play_video_" in t:
        log("  ✓ Fix 2a: already small")

    # ---------------- Fix 2b: double-tap plays video ----------------
    old_dt = (
        "                            onDoubleTap = { tapOffset ->\n"
        "                                if (scale > 1.05f) {\n"
        "                                    scale = 1f\n"
        "                                    offsetX = 0f\n"
        "                                    offsetY = 0f\n"
        "                                    isCurrentPageZoomed = false\n"
        "                                } else {\n"
        "                                    scale = 2.5f\n"
        "                                    isCurrentPageZoomed = true\n"
        "                                    val centerX = size.width / 2f\n"
        "                                    val centerY = size.height / 2f\n"
        "                                    val maxOffsetX = (size.width * 1.5f) / 2f\n"
        "                                    val maxOffsetY = (size.height * 1.5f) / 2f\n"
        "                                    offsetX = ((centerX - tapOffset.x) * 1.5f).coerceIn(-maxOffsetX, maxOffsetX)\n"
        "                                    offsetY = ((centerY - tapOffset.y) * 1.5f).coerceIn(-maxOffsetY, maxOffsetY)\n"
        "                                }\n"
        "                            },\n"
    )
    new_dt = (
        "                            onDoubleTap = { tapOffset ->\n"
        "                                if (pin.isVideo) {\n"
        "                                    // Double-tap plays the video instead of zooming\n"
        "                                    playingVideoPinId = pin.id\n"
        "                                    val videoUrlForCheck = pin.videoUrl ?: pin.imageUrl\n"
        "                                    if (!com.example.util.ImageMimeUtils.isYouTubeUrl(videoUrlForCheck)) {\n"
        "                                        com.example.util.VideoPlayerManager.play(context, pin)\n"
        "                                    }\n"
        "                                } else if (scale > 1.05f) {\n"
        "                                    scale = 1f\n"
        "                                    offsetX = 0f\n"
        "                                    offsetY = 0f\n"
        "                                    isCurrentPageZoomed = false\n"
        "                                } else {\n"
        "                                    scale = 2.5f\n"
        "                                    isCurrentPageZoomed = true\n"
        "                                    val centerX = size.width / 2f\n"
        "                                    val centerY = size.height / 2f\n"
        "                                    val maxOffsetX = (size.width * 1.5f) / 2f\n"
        "                                    val maxOffsetY = (size.height * 1.5f) / 2f\n"
        "                                    offsetX = ((centerX - tapOffset.x) * 1.5f).coerceIn(-maxOffsetX, maxOffsetX)\n"
        "                                    offsetY = ((centerY - tapOffset.y) * 1.5f).coerceIn(-maxOffsetY, maxOffsetY)\n"
        "                                }\n"
        "                            },\n"
    )
    if old_dt in t:
        t = t.replace(old_dt, new_dt, 1)
        changed = True
        log("  ✓ Fix 2b: double-tap plays video")
    elif "Double-tap plays the video instead of zooming" in t:
        log("  ✓ Fix 2b: already patched")

    # ---------------- Fix 1: overlay YouTube dispatch ----------------
    old_overlay = (
        "                FullscreenVideoPlayer(modifier = Modifier.fillMaxSize())\n"
    )
    new_overlay = (
        "                val isYouTubeVideo = com.example.util.ImageMimeUtils.isYouTubeUrl(\n"
        "                    playingPin.videoUrl ?: playingPin.imageUrl\n"
        "                )\n"
        "                if (isYouTubeVideo) {\n"
        "                    val ytId = com.example.util.ImageMimeUtils.extractYouTubeVideoId(\n"
        "                        playingPin.videoUrl ?: playingPin.imageUrl\n"
        "                    ) ?: \"\"\n"
        "                    YouTubePlayerView(\n"
        "                        videoId = ytId,\n"
        "                        modifier = Modifier.fillMaxSize()\n"
        "                    )\n"
        "                } else {\n"
        "                    FullscreenVideoPlayer(modifier = Modifier.fillMaxSize())\n"
        "                }\n"
    )
    if old_overlay in t and "YouTubePlayerView(" not in t:
        t = t.replace(old_overlay, new_overlay, 1)
        changed = True
        log("  ✓ Fix 1: YouTube dispatch in overlay")
    elif "YouTubePlayerView(" in t:
        log("  ✓ Fix 1: already patched")

    if changed:
        f.write_text(t, encoding="utf-8")


# ============================================================
# PATCH 3 — Downloader: skip YouTube
# ============================================================
def patch_downloader_youtube():
    log("\n=== PATCH: Downloader (skip YouTube) ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/Downloader.kt"
    if not f.exists(): log("  ✗ not found"); sys.exit(1)
    t = f.read_text(encoding="utf-8")

    if "isYouTubeUrl(videoUrl)" in t:
        log("  ✓ already patched"); return

    old = (
        "            val videoUrl = pin.videoUrl ?: pin.imageUrl\n"
        "            if (videoUrl.isBlank()) return false\n"
        "            val mime = pin.videoMimeType.ifBlank {\n"
    )
    new = (
        "            val videoUrl = pin.videoUrl ?: pin.imageUrl\n"
        "            if (videoUrl.isBlank()) return false\n"
        "            // YouTube videos cannot be downloaded directly (requires proprietary streaming)\n"
        "            if (ImageMimeUtils.isYouTubeUrl(videoUrl)) {\n"
        "                android.util.Log.w(\"Downloader\", \"YouTube videos cannot be downloaded directly\")\n"
        "                return false\n"
        "            }\n"
        "            val mime = pin.videoMimeType.ifBlank {\n"
    )
    if old in t:
        t = t.replace(old, new, 1)
        f.write_text(t, encoding="utf-8")
        log("  ✓ YouTube skipped in Downloader")
    else:
        log("  ⚠ anchor missing")


# ============================================================
# Verify
# ============================================================
def verify_all():
    log("\n=== VERIFY ===")
    checks = []

    imu = PROJECT_ROOT / "app/src/main/java/com/example/util/ImageMimeUtils.kt"
    ytp = PROJECT_ROOT / "app/src/main/java/com/example/ui/components/YouTubePlayerView.kt"
    fsv = PROJECT_ROOT / "app/src/main/java/com/example/ui/components/FullscreenGalleryViewer.kt"
    dl = PROJECT_ROOT / "app/src/main/java/com/example/util/Downloader.kt"

    for p in (imu, ytp, fsv, dl):
        if not p.exists(): log(f"  ✗ missing: {p}"); sys.exit(1)

    imu_t = imu.read_text(encoding="utf-8")
    ytp_t = ytp.read_text(encoding="utf-8")
    fsv_t = fsv.read_text(encoding="utf-8")
    dl_t = dl.read_text(encoding="utf-8")

    checks.append(("ImageMimeUtils isYouTubeUrl", "fun isYouTubeUrl" in imu_t))
    checks.append(("ImageMimeUtils extractYouTubeVideoId", "fun extractYouTubeVideoId" in imu_t))
    checks.append(("ImageMimeUtils youtu.be pattern", "youtu\\\\.be" in imu_t or "youtu.be" in imu_t))
    checks.append(("ImageMimeUtils watch?v= pattern", "watch" in imu_t and "v=(" in imu_t))
    checks.append(("ImageMimeUtils shorts pattern", "shorts" in imu_t))
    checks.append(("ImageMimeUtils embed pattern", "embed" in imu_t))

    checks.append(("YouTubePlayerView file exists", ytp.exists()))
    checks.append(("YouTubePlayerView iframe URL", "youtube.com/embed/" in ytp_t))
    checks.append(("YouTubePlayerView autoplay", "autoplay=1" in ytp_t))
    checks.append(("YouTubePlayerView WebView", "WebView(" in ytp_t))
    checks.append(("YouTubePlayerView destroys on dispose", "onDispose" in ytp_t))

    checks.append(("Fullscreen small icon (TopStart)", ".align(Alignment.TopStart)" in fsv_t and "fullscreen_play_video_" in fsv_t))
    checks.append(("Fullscreen icon size 28dp", ".size(28.dp)" in fsv_t))
    checks.append(("Fullscreen no big 96dp play", ".size(96.dp)" not in fsv_t or "Centered play button" not in fsv_t))
    checks.append(("Fullscreen double-tap plays video", "Double-tap plays the video instead of zooming" in fsv_t))
    checks.append(("Fullscreen YouTube dispatch", "YouTubePlayerView(" in fsv_t))
    checks.append(("Fullscreen two-stage back", "if (playingVideoPinId != null)" in fsv_t))
    checks.append(("Fullscreen back releases video", "com.example.util.VideoPlayerManager.release()\n            playingVideoPinId = null" in fsv_t))

    checks.append(("Downloader skips YouTube", "isYouTubeUrl(videoUrl)" in dl_t))

    def strip(text):
        out, i = [], 0
        while i < len(text):
            c = text[i]
            if c == '"':
                i += 1
                while i < len(text):
                    if text[i] == "\\": i += 2; continue
                    if text[i] == '"': i += 1; break
                    i += 1
            elif c == "'":
                i += 1
                while i < len(text):
                    if text[i] == "\\": i += 2; continue
                    if text[i] == "'": i += 1; break
                    i += 1
            elif c == "/" and i + 1 < len(text) and text[i + 1] == "/":
                while i < len(text) and text[i] != "\n": i += 1
            elif c == "/" and i + 1 < len(text) and text[i + 1] == "*":
                i += 2
                while i + 1 < len(text):
                    if text[i] == "*" and text[i + 1] == "/":
                        i += 2; break
                    i += 1
            else:
                out.append(c); i += 1
        return "".join(out)

    for label, path in [("Fullscreen", fsv), ("YouTube", ytp), ("Manager", imu), ("Downloader", dl)]:
        s = strip(path.read_text(encoding="utf-8"))
        po, pc = s.count("("), s.count(")")
        bo, bc = s.count("{"), s.count("}")
        checks.append((f"{label} paren balance ({po}/{pc})", po == pc))
        checks.append((f"{label} brace balance ({bo}/{bc})", bo == bc))

    all_ok = True
    for name, ok in checks:
        log(f"  {'✓' if ok else '✗'} {name}")
        if not ok: all_ok = False

    if not all_ok:
        log("\n✗ VERIFICATION FAILED"); sys.exit(1)


# ============================================================
# Standard pipeline
# ============================================================
def read_app_version():
    p = PROJECT_ROOT / "app/build.gradle.kts"
    if not p.exists(): return ("unknown", "0")
    x = p.read_text(encoding="utf-8")
    vn = re.search(r'versionName\s*=\s*"([^"]+)"', x)
    vc = re.search(r"versionCode\s*=\s*(\d+)", x)
    return (vn.group(1) if vn else "unknown", vc.group(1) if vc else "0")


def ensure_release_keystore():
    log("\n=== release.keystore ===")
    ks = PROJECT_ROOT / KEYSTORE_FILE
    if ks.exists() and ks.stat().st_size > 0:
        r = subprocess.run(["keytool", "-list", "-keystore", str(ks), "-storepass", KEYSTORE_PASS],
                           capture_output=True, text=True)
        if r.returncode == 0 and KEYSTORE_ALIAS in r.stdout:
            log("  ✓ OK"); return
        sys.exit(1)
    r = subprocess.run(["keytool", "-genkeypair", "-v", "-keystore", str(ks),
                        "-alias", KEYSTORE_ALIAS, "-keyalg", "RSA", "-keysize", "2048",
                        "-validity", KEYSTORE_VALIDITY, "-storepass", KEYSTORE_PASS,
                        "-keypass", KEYSTORE_PASS, "-dname", KEYSTORE_DNAME],
                       capture_output=True, text=True)
    if r.returncode != 0: sys.exit(1)


def find_braced(text, start):
    o = text.find("{", start)
    if o == -1: return None
    d, i = 1, o + 1
    while i < len(text) and d > 0:
        c = text[i]
        if c == '"':
            i += 1
            while i < len(text):
                if text[i] == "\\": i += 2; continue
                if text[i] == '"': break
                i += 1
        elif c == "{": d += 1
        elif c == "}":
            d -= 1
            if d == 0: return (o, i)
        i += 1
    return None


def patch_build_gradle_keystore():
    log("\n=== build.gradle.kts (keystore) ===")
    p = PROJECT_ROOT / "app/build.gradle.kts"
    if not p.exists(): sys.exit(1)
    x = p.read_text(encoding="utf-8"); orig = x
    idx = x.find('create("release")')
    if idx == -1: sys.exit(1)
    span = find_braced(x, idx)
    if not span: sys.exit(1)
    ob, cb = span
    if f'storeFile = file("${{rootDir}}/{KEYSTORE_FILE}")' not in x[ob:cb]:
        nc = (f'\n      storeFile = file("${{rootDir}}/{KEYSTORE_FILE}")\n'
              f'      storePassword = "{KEYSTORE_PASS}"\n'
              f'      keyAlias = "{KEYSTORE_ALIAS}"\n'
              f'      keyPassword = "{KEYSTORE_PASS}"\n    ')
        x = x[:ob + 1] + nc + x[cb:]
    if x != orig: p.write_text(x, encoding="utf-8")


def latest_gradle_version():
    try:
        req = urllib.request.Request("https://api.github.com/repos/gradle/gradle/releases/latest",
                                     headers={"User-Agent": "pinboard"})
        with urllib.request.urlopen(req, timeout=30) as r:
            tag = json.load(r).get("tag_name", "").lstrip("v")
            if tag: return tag
    except Exception: pass
    pr = PROJECT_ROOT / "gradle/wrapper/gradle-wrapper.properties"
    if pr.exists():
        m = re.search(r"gradle-([\d.]+)-bin\.zip", pr.read_text(encoding="utf-8"))
        if m: return m.group(1)
    return "9.3.1"


def ensure_gradle_wrapper():
    log("\n=== gradle wrapper ===")
    gw = PROJECT_ROOT / "gradlew"; gwb = PROJECT_ROOT / "gradlew.bat"
    jar = PROJECT_ROOT / "gradle/wrapper/gradle-wrapper.jar"
    if gw.exists() and gwb.exists() and jar.exists(): log("  ✓"); return
    ver = latest_gradle_version(); base = f"https://raw.githubusercontent.com/gradle/gradle/v{ver}"
    for url, dest in [(f"{base}/gradlew", gw), (f"{base}/gradlew.bat", gwb),
                      (f"{base}/gradle/wrapper/gradle-wrapper.jar", jar)]:
        if dest.exists() and dest.stat().st_size > 0: continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        try: urllib.request.urlretrieve(url, dest)
        except Exception as e: log(e); sys.exit(1)
    try: os.chmod(gw, 0o755)
    except: pass


def write_workflow():
    log("\n=== workflow ===")
    wf = PROJECT_ROOT / ".github/workflows"; wf.mkdir(parents=True, exist_ok=True)
    (wf / "build.yml").write_text(WORKFLOW_YAML, encoding="utf-8")


def setup_git():
    log("\n=== git ===")
    if not (PROJECT_ROOT / ".git").exists():
        run(["git", "init"]); run(["git", "branch", "-M", "main"])
    if not subprocess.run(["git", "config", "--global", "user.name"], capture_output=True, text=True).stdout.strip():
        run(["git", "config", "--global", "user.name", "PinBoard Build"])
    if not subprocess.run(["git", "config", "--global", "user.email"], capture_output=True, text=True).stdout.strip():
        run(["git", "config", "--global", "user.email", "pinboard@build.local"])
    gi = PROJECT_ROOT / ".gitignore"
    req = ["build/", "*/build/", ".gradle/", "local.properties", "*.iml", ".idea/", ".cxx/",
           ".DS_Store", ".kotlin/", ".env", "_downloads/", "*.jks", "*.keystore",
           "!debug.keystore", "!release.keystore"]
    ex = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    merged = list(ex)
    for l in req:
        if l not in merged: merged.append(l)
    gi.write_text("\n".join(merged) + "\n", encoding="utf-8")
    run(["git", "add", "-A"])
    for n in (KEYSTORE_FILE, "debug.keystore"):
        if (PROJECT_ROOT / n).exists(): run(["git", "add", "-f", n], check=False)
    if subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True).stdout.strip():
        run(["git", "commit", "-m",
             "YouTube via WebView iframe; small play icon; double-tap plays; two-stage back"])


def verify_keystore_tracked():
    r = subprocess.run(["git", "ls-files", "--error-unmatch", KEYSTORE_FILE],
                       capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    if r.returncode != 0:
        run(["git", "add", "-f", KEYSTORE_FILE])
        run(["git", "commit", "-m", "Add keystore"])


def gh_user():
    r = subprocess.run(["gh", "api", "user", "--jq", ".login"], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip(): sys.exit(1)
    return r.stdout.strip()


def ensure_github_repo():
    log("\n=== GitHub repo ===")
    user = gh_user(); full = f"{user}/{REPO_NAME}"
    if subprocess.run(["gh", "repo", "view", full], capture_output=True).returncode != 0:
        subprocess.run(["gh", "repo", "create", REPO_NAME, "--public", "--source", ".",
                        "--remote", "origin", "--push"], capture_output=True, text=True)
    if subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True).returncode != 0:
        run(["git", "remote", "add", "origin", f"https://github.com/{full}.git"])
    r = subprocess.run(["git", "push", "-u", "origin", "main"], capture_output=True, text=True)
    if r.returncode != 0:
        subprocess.run(["git", "push", "-u", "origin", "main", "--force"], capture_output=True, text=True)
    return full


def trigger_and_download(repo_full):
    log("\n=== CI ===")
    for _ in range(6):
        r = subprocess.run(["gh", "workflow", "run", "build.yml", "--ref", "main", "--repo", repo_full],
                           capture_output=True, text=True)
        if r.returncode == 0: break
        time.sleep(10)
    else: sys.exit(1)
    time.sleep(10)
    run_id = None
    for _ in range(20):
        r = subprocess.run(["gh", "run", "list", "--repo", repo_full, "--workflow", "build.yml",
                            "--limit", "1", "--json", "databaseId"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            try:
                runs = json.loads(r.stdout)
                if runs: run_id = runs[0]["databaseId"]; break
            except json.JSONDecodeError: pass
        time.sleep(5)
    if run_id is None: sys.exit(1)
    while True:
        r = subprocess.run(["gh", "run", "view", str(run_id), "--repo", repo_full,
                            "--json", "status,conclusion"], capture_output=True, text=True)
        if r.returncode != 0: time.sleep(15); continue
        try: info = json.loads(r.stdout)
        except: time.sleep(15); continue
        st, cc = info.get("status"), info.get("conclusion")
        log(f"  status={st} conclusion={cc}")
        if st == "completed":
            if cc != "success":
                subprocess.run(["gh", "run", "view", str(run_id), "--repo", repo_full, "--log-failed"])
                sys.exit(1)
            break
        time.sleep(20)
    dl = PROJECT_ROOT / "_downloads"
    if dl.exists(): shutil.rmtree(dl)
    dl.mkdir()
    subprocess.run(["gh", "run", "download", str(run_id), "--repo", repo_full,
                    "--name", ARTIFACT, "--dir", str(dl)], check=True)
    return dl


def move_apk(dl):
    log("\n=== Move APK ===")
    apks = list(dl.glob("*.apk"))
    if not apks: sys.exit(1)
    apk = apks[0]; vn, vc = read_app_version()
    log(f"  App: {vn} ({vc})")
    tf = PROJECT_ROOT / "Apk Directory.txt"
    target = Path(tf.read_text(encoding="utf-8").strip()) if tf.exists() else Path.home() / "Downloads"
    target.mkdir(parents=True, exist_ok=True)
    dest = target / f"{APP_NAME}-v{vn}-{vc}{apk.suffix}"
    if dest.exists():
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = target / f"{APP_NAME}-v{vn}-{vc}_{ts}{apk.suffix}"
    shutil.copy2(apk, dest)
    log(f"  ✓ {dest}")
    return dest


def find_apksigner():
    for sdk in [Path(os.environ.get("ANDROID_HOME", "")), Path(os.environ.get("ANDROID_SDK_ROOT", "")),
                Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk",
                Path.home() / "AppData/Local/Android/Sdk",
                Path.home() / "Library/Android/sdk", Path("/usr/local/lib/android/sdk")]:
        if not str(sdk).strip() or not sdk.exists(): continue
        bt = sdk / "build-tools"
        if not bt.exists(): continue
        for v in sorted([d for d in bt.iterdir() if d.is_dir()], key=lambda d: d.name, reverse=True):
            for n in ("apksigner.bat", "apksigner"):
                e = v / n
                if e.exists(): return str(e)
    return None


def verify_apk(apk):
    log("\n=== Verify APK ===")
    s = find_apksigner()
    if not s: log("  skip"); return
    r = subprocess.run([s, "verify", "--verbose", "--print-certs", str(apk)], capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    log("\n".join(f"  {l}" for l in out.splitlines()[:8]))
    if r.returncode != 0 or "Verifies" not in out: log("  ✗"); sys.exit(1)
    log("  ✓")


def find_adb():
    if tool_available("adb"): return "adb"
    for c in [Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe",
              Path.home() / "AppData/Local/Android/Sdk/platform-tools/adb.exe",
              Path.home() / "Library/Android/sdk/platform-tools/adb", Path("/usr/local/bin/adb")]:
        if c.exists(): return str(c)
    return None


def adb_device(adb):
    try:
        r = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=5)
        if r.returncode != 0: return False
        return any("\tdevice" in l or " device" in l for l in r.stdout.strip().splitlines()[1:])
    except: return False


def device_install(apk):
    log("\n=== Device install ===")
    adb = find_adb()
    if not adb or not adb_device(adb):
        log(f"  no device: adb uninstall {PACKAGE_ID}; adb install \"{apk}\"")
        return
    subprocess.run([adb, "uninstall", PACKAGE_ID], capture_output=True, timeout=60)
    r = subprocess.run([adb, "install", str(apk)], capture_output=True, text=True, timeout=300)
    out = (r.stdout + r.stderr).strip()
    log(f"  {out}")
    if "Success" in out: log("  ✓ Installed")


def main():
    log("=" * 70)
    log("PinBoard — YouTube playback + small icon + two-stage back")
    log("=" * 70)
    if not (PROJECT_ROOT / "app/build.gradle.kts").exists(): sys.exit(1)
    for t in ("git", "gh", "keytool"):
        if not tool_available(t): sys.exit(1)

    patch_image_mime_utils_youtube()
    write_youtube_player()
    patch_fullscreen_viewer()
    patch_downloader_youtube()
    verify_all()

    ensure_release_keystore()
    patch_build_gradle_keystore()
    ensure_gradle_wrapper()
    write_workflow()
    setup_git()
    verify_keystore_tracked()
    repo = ensure_github_repo()
    dl = trigger_and_download(repo)
    apk = move_apk(dl)
    verify_apk(apk)
    device_install(apk)
    log("\n" + "=" * 70)
    log(f"DONE -> {apk}")
    log("=" * 70)


if __name__ == "__main__":
    main()