#!/usr/bin/env python3
"""
PinBoard Gallery — Resolve x.com/twitter.com tweet URLs to direct
pbs.twimg.com media URLs, without a browser.

Fixes the "downloaded image is actually an HTML page" problem:
  - adds TwitterUrlResolver.kt (FxTwitter -> vxTwitter -> syndication)
  - rewrites TwitterImageUrlInterceptor.kt to resolve x.com status URLs
    to direct media URLs before Coil fetches them
  - patches Downloader.kt to resolve tweet URLs before downloading
  - ensures ImageCacheManager.evictAllForCurrentBoard() exists (refresh)
"""
import os, re, sys, json, time, shutil, datetime, subprocess, urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.resolve()
REPO_NAME = "PinBoard"
APP_NAME = "PinBoard"
ARTIFACT = "app-release"
PACKAGE_ID = "com.aistudio.pinboardgallery.kzwvpt"
KEYSTORE_FILE = "release.keystore"
KEYSTORE_ALIAS = "upload"
KEYSTORE_PASS = "PinBoardRelease2025"
KEYSTORE_DNAME = "CN=PinBoard Gallery, OU=PinBoard, O=PinBoard, L=Unknown, ST=Unknown, C=US"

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
# 1. TwitterUrlResolver.kt
# ============================================================

RESOLVER_KT = r'''package com.example.util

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
'''

def write_resolver():
    log("\n=== 1. TwitterUrlResolver.kt ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/TwitterUrlResolver.kt"
    f.parent.mkdir(parents=True, exist_ok=True)
    existing = f.read_text(encoding="utf-8") if f.exists() else ""
    if "object TwitterUrlResolver" in existing and "api.fxtwitter.com" in existing:
        log("  ✓ already present")
        return
    f.write_text(RESOLVER_KT, encoding="utf-8")
    log("  ✓ written")


# ============================================================
# 2. Rewrite TwitterImageUrlInterceptor.kt
#    (x.com resolution + existing pbs.twimg.com format fix)
# ============================================================

INTERCEPTOR_KT = r'''package com.example.util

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
            val candidates = TwitterUrlResolver.resolveToMediaUrls(url.toString())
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
'''

def write_interceptor():
    log("\n=== 2. TwitterImageUrlInterceptor.kt (rewrite) ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/TwitterImageUrlInterceptor.kt"
    f.parent.mkdir(parents=True, exist_ok=True)
    existing = f.read_text(encoding="utf-8") if f.exists() else ""
    if "resolveToMediaUrls" in existing and "text/html" in existing:
        log("  ✓ already has tweet resolution")
        return
    f.write_text(INTERCEPTOR_KT, encoding="utf-8")
    log("  ✓ written (x.com resolution + pbs.twimg.com format fix)")


# ============================================================
# 3. Ensure NoRefererInterceptor.kt exists
# ============================================================

NOREFER_KT = r'''package com.example.util

import okhttp3.Interceptor

object NoRefererInterceptor {
    val instance: Interceptor = Interceptor { chain ->
        val request = chain.request()
        val host = request.url.host.lowercase()
        if (host.endsWith("twimg.com")
            || host.endsWith("twitter.com")
            || host.endsWith("x.com")
            || host.endsWith("fxtwitter.com")
            || host.endsWith("vxtwitter.com")
            || host.endsWith("t.co")
        ) {
            chain.proceed(request.newBuilder().removeHeader("Referer").build())
        } else {
            chain.proceed(request)
        }
    }
}
'''

def ensure_no_referer():
    log("\n=== 3. NoRefererInterceptor.kt ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/NoRefererInterceptor.kt"
    if f.exists() and "object NoRefererInterceptor" in f.read_text(encoding="utf-8"):
        log("  ✓ already present")
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(NOREFER_KT, encoding="utf-8")
    log("  ✓ written")


# ============================================================
# 4. Patch Downloader.kt to resolve tweet URLs before download
# ============================================================

def patch_downloader():
    log("\n=== 4. Downloader.kt — resolve tweet URLs before download ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/Downloader.kt"
    if not f.exists():
        log("  ✗ Downloader.kt not found")
        return False

    text = f.read_text(encoding="utf-8", errors="ignore")
    if "TwitterUrlResolver.isTweetUrl" in text:
        log("  ✓ already patched")
        return True

    # Anchor from the existing code (same one used by changes.py)
    old = (
        "            val videoUrl = pin.videoUrl ?: pin.imageUrl\n"
        "            if (videoUrl.isBlank()) return false\n"
    )
    new = (
        "            val rawUrl = pin.videoUrl ?: pin.imageUrl\n"
        "            if (rawUrl.isBlank()) return false\n"
        "            // Resolve x.com / twitter.com status URLs to direct media URLs\n"
        "            // so we download image bytes instead of the X HTML page.\n"
        "            val videoUrl = if (com.example.util.TwitterUrlResolver.isTweetUrl(rawUrl)) {\n"
        "                val resolved = com.example.util.TwitterUrlResolver.resolveToMediaUrls(\n"
        "                    rawUrl, preferVideo = pin.isVideo\n"
        "                )\n"
        "                if (resolved.isEmpty()) {\n"
        "                    android.util.Log.w(\"Downloader\", \"Could not resolve tweet media URL: $rawUrl\")\n"
        "                    return false\n"
        "                }\n"
        "                resolved.first()\n"
        "            } else rawUrl\n"
    )

    if old in text:
        text = text.replace(old, new, 1)
        f.write_text(text, encoding="utf-8")
        log("  ✓ tweet URL resolution added before download")
        return True

    # Fallback anchor: just `if (videoUrl.isBlank()) return false`
    alt = "if (videoUrl.isBlank()) return false"
    if alt in text and "val videoUrl = pin.videoUrl ?: pin.imageUrl" in text:
        log("  ⚠ using fallback anchor")
        # Insert resolution after the blank check by replacing the declaration line
        text = text.replace(
            "val videoUrl = pin.videoUrl ?: pin.imageUrl",
            "val rawVideoUrl = pin.videoUrl ?: pin.imageUrl\n"
            "            val videoUrl = if (com.example.util.TwitterUrlResolver.isTweetUrl(rawVideoUrl)) {\n"
            "                val resolved = com.example.util.TwitterUrlResolver.resolveToMediaUrls(rawVideoUrl, preferVideo = pin.isVideo)\n"
            "                if (resolved.isEmpty()) return false\n"
            "                resolved.first()\n"
            "            } else rawVideoUrl",
            1,
        )
        f.write_text(text, encoding="utf-8")
        log("  ✓ tweet URL resolution added (fallback)")
        return True

    log("  ⚠ Could not find download anchor in Downloader.kt")
    return False


# ============================================================
# 5. Ensure ImageCacheManager.evictAllForCurrentBoard()
# ============================================================

def patch_image_cache_manager():
    log("\n=== 5. ImageCacheManager.evictAllForCurrentBoard() ===")
    icm = next(PROJECT_ROOT.glob("app/src/main/**/ImageCacheManager.kt"), None)
    if icm is None:
        log("  ⚠ ImageCacheManager.kt not found")
        return False

    text = icm.read_text(encoding="utf-8", errors="ignore")
    if "fun evictAllForCurrentBoard" in text:
        log("  ✓ already present")
        return True

    m = re.search(r"(?:object|class)\s+ImageCacheManager", text)
    if not m:
        log("  ⚠ ImageCacheManager declaration not found")
        return False
    brace_open = text.find("{", m.end())
    if brace_open < 0:
        log("  ⚠ opening brace not found")
        return False

    addition = (
        "\n    @Volatile\n"
        "    private var _savedContext: android.content.Context? = null\n\n"
        "    fun evictAllForCurrentBoard() {\n"
        "        try {\n"
        "            val ctx = _savedContext ?: return\n"
        "            val loader = coil.Coil.imageLoader(ctx)\n"
        "            loader.memoryCache?.clear()\n"
        "            loader.diskCache?.clear()\n"
        "        } catch (_: Throwable) {\n"
        "        }\n"
        "    }\n"
    )
    text = text[:brace_open + 1] + addition + text[brace_open + 1:]

    apply_m = re.search(r"fun\s+applyImageLoader\s*\(\s*(\w+)\s*:", text)
    if apply_m:
        param = apply_m.group(1)
        body_open = text.find("{", apply_m.end())
        if body_open > 0:
            text = (
                text[:body_open + 1]
                + f"\n        _savedContext = {param}.applicationContext"
                + text[body_open + 1:]
            )
            log("  ✓ context stored in applyImageLoader")

    icm.write_text(text, encoding="utf-8")
    log(f"  ✓ {icm.name}: evictAllForCurrentBoard added")
    return True


# ============================================================
# 6. Verify
# ============================================================

def verify():
    log("\n=== VERIFY ===")
    checks = []

    resolver = PROJECT_ROOT / "app/src/main/java/com/example/util/TwitterUrlResolver.kt"
    checks.append(("TwitterUrlResolver.kt exists", resolver.exists()))
    if resolver.exists():
        t = resolver.read_text(encoding="utf-8")
        checks.append(("FxTwitter endpoint present", "api.fxtwitter.com" in t))
        checks.append(("vxTwitter backup present", "api.vxtwitter.com" in t))
        checks.append(("syndication backup present", "cdn.syndication.twimg.com" in t))
        checks.append(("rejects HTML bodies", 'trimmed.startsWith("<")' in t))

    interceptor = PROJECT_ROOT / "app/src/main/java/com/example/util/TwitterImageUrlInterceptor.kt"
    checks.append(("TwitterImageUrlInterceptor.kt exists", interceptor.exists()))
    if interceptor.exists():
        t = interceptor.read_text(encoding="utf-8")
        checks.append(("interceptor resolves tweet URLs", "resolveToMediaUrls" in t))
        checks.append(("interceptor rejects text/html", 'text/html' in t))

    dl = PROJECT_ROOT / "app/src/main/java/com/example/util/Downloader.kt"
    if dl.exists():
        t = dl.read_text(encoding="utf-8")
        checks.append(("Downloader resolves tweet URLs",
                       "TwitterUrlResolver.isTweetUrl" in t))

    icm_found = False
    for p in PROJECT_ROOT.glob("app/src/main/**/ImageCacheManager.kt"):
        if "fun evictAllForCurrentBoard" in p.read_text(encoding="utf-8", errors="ignore"):
            icm_found = True
            break
    checks.append(("evictAllForCurrentBoard defined", icm_found))

    all_ok = True
    for name, ok in checks:
        log(f"  {'✓' if ok else '✗'} {name}")
        if not ok: all_ok = False

    if not all_ok:
        log("\n✗ VERIFICATION FAILED")
        sys.exit(1)
    log("  ✓ all checks passed")


# ============================================================
# Build pipeline
# ============================================================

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
                        "-validity", "10000", "-storepass", KEYSTORE_PASS,
                        "-keypass", KEYSTORE_PASS, "-dname", KEYSTORE_DNAME],
                       capture_output=True, text=True)
    if r.returncode != 0: sys.exit(1)
    log("  ✓ generated")


def ensure_gradle_wrapper():
    log("\n=== gradle wrapper ===")
    gw = PROJECT_ROOT / "gradlew"
    gwb = PROJECT_ROOT / "gradlew.bat"
    jar = PROJECT_ROOT / "gradle/wrapper/gradle-wrapper.jar"
    if gw.exists() and gwb.exists() and jar.exists():
        log("  ✓ all present"); return
    for p in (gw, gwb, jar):
        if not p.exists() or p.stat().st_size == 0:
            log(f"  ✗ missing {p.name}"); sys.exit(1)
    log("  ✓ using existing wrapper files")


def write_workflow():
    log("\n=== workflow ===")
    wf = PROJECT_ROOT / ".github/workflows"
    wf.mkdir(parents=True, exist_ok=True)
    (wf / "build.yml").write_text(WORKFLOW_YAML, encoding="utf-8")
    log("  ✓ written")


def setup_git():
    log("\n=== git ===")
    if not (PROJECT_ROOT / ".git").exists():
        run(["git", "init"]); run(["git", "branch", "-M", "main"])
    if not subprocess.run(["git", "config", "--global", "user.name"], capture_output=True, text=True).stdout.strip():
        run(["git", "config", "--global", "user.name", "PinBoard Build"])
    if not subprocess.run(["git", "config", "--global", "user.email"], capture_output=True, text=True).stdout.strip():
        run(["git", "config", "--global", "user.email", "pinboard@build.local"])
    gi = PROJECT_ROOT / ".gitignore"
    req = ["build/", "*/build/", ".gradle/", "local.properties", "*.iml", ".idea/",
           ".cxx/", ".DS_Store", ".kotlin/", ".env", "_downloads/", "*.jks", "*.keystore",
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
             "Resolve x.com tweet URLs to direct media URLs (FxTwitter/vxTwitter/syndication)"])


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
    apk = apks[0]
    vn, vc = "unknown", "0"
    p = PROJECT_ROOT / "app/build.gradle.kts"
    if p.exists():
        x = p.read_text(encoding="utf-8")
        vn_m = re.search(r'versionName\s*=\s*"([^"]+)"', x)
        vc_m = re.search(r"versionCode\s*=\s*(\d+)", x)
        if vn_m: vn = vn_m.group(1)
        if vc_m: vc = vc_m.group(1)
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


def main():
    log("=" * 70)
    log("PinBoard — Resolve x.com tweet URLs to direct media URLs (no browser)")
    log("=" * 70)
    if not (PROJECT_ROOT / "app/build.gradle.kts").exists(): sys.exit(1)
    for t in ("git", "gh", "keytool"):
        if not tool_available(t): sys.exit(1)

    write_resolver()
    write_interceptor()
    ensure_no_referer()
    patch_downloader()
    patch_image_cache_manager()
    verify()

    ensure_release_keystore()
    ensure_gradle_wrapper()
    write_workflow()
    setup_git()
    repo = ensure_github_repo()
    dl = trigger_and_download(repo)
    apk = move_apk(dl)
    log("\n" + "=" * 70)
    log(f"DONE -> {apk}")
    log("=" * 70)

if __name__ == "__main__":
    main()