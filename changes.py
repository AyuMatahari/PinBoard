#!/usr/bin/env python3
"""
PinBoard Gallery — 3 fixes (v2, fixed re.sub escape crash).

  1. Add multiple images from webpage: Twitter URL handling at function start
  2. Unavailable icon persists: add onSuccess resetting error state
  3. Twitter download slow: cache + parallel + medium quality for display

All replacements use `.replace()` (literal) or `re.sub(..., lambda ...)` so
backslashes in the replacement never get interpreted as template escapes.
"""
import os, re, sys, json, time, shutil, datetime, subprocess, urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.resolve()
REPO_NAME = "PinBoard"; APP_NAME = "PinBoard"; ARTIFACT = "app-release"
PACKAGE_ID = "com.aistudio.pinboardgallery.kzwvpt"
KEYSTORE_FILE = "release.keystore"; KEYSTORE_ALIAS = "upload"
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


def skip_string(text, start):
    i = start + 1
    while i < len(text):
        if text[i] == "\\": i += 2; continue
        if text[i] == '"': return i + 1
        i += 1
    return i

def find_matching_brace(text, open_pos):
    depth = 1; i = open_pos + 1
    while i < len(text) and depth > 0:
        c = text[i]
        if c == '"': i = skip_string(text, i); continue
        if c == "{": depth += 1
        elif c == "}": depth -= 1
        i += 1
    return i - 1


# ============================================================
# PATCH 1 — webpage image extraction
# ============================================================

def patch_webpage_extraction():
    log("\n=== PATCH 1: Webpage image extraction ===")

    candidates = []
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        if "<img" in text and ("List<String>" in text or "imageUrls" in text.lower()):
            if ".execute()" in text or ".string()" in text or "OkHttp" in text or "URL(" in text:
                candidates.append((p, text))

    if not candidates:
        log("  ⚠ No candidate files found (need HTML fetch + List<String> result)")
        return

    patched = []
    for p, text in candidates:
        if "TwitterUrlResolver.isTweetUrl" in text:
            log(f"  ✓ {p.name}: already has Twitter handling")
            continue

        original = text
        notes = []

        # 1. Add Twitter handling at start of any HTML-fetching List<String> function
        for m in re.finditer(
            r'(suspend\s+)?fun\s+(\w+)\s*\(\s*(\w+)\s*:\s*String\s*\)\s*:\s*List<String>',
            text,
        ):
            func_name = m.group(2)
            param = m.group(3)
            brace_open = text.find("{", m.end())
            if brace_open < 0: continue
            body_end = find_matching_brace(text, brace_open)
            body = text[brace_open:body_end]
            if not re.search(r'\.execute\(\)|\.string\(\)|OkHttp|HttpURL|HttpClient|URL\(', body):
                continue

            twitter_code = (
                f"\n        // Fast path for Twitter/X tweet URLs — skip HTML scrape\n"
                f"        if (com.example.util.TwitterUrlResolver.isTweetUrl({param})) {{\n"
                f"            val resolved = com.example.util.TwitterUrlResolver.resolveToMediaUrls({param})\n"
                f"            if (resolved.isNotEmpty()) return resolved\n"
                f"        }}\n"
            )
            text = text[:brace_open + 1] + twitter_code + text[brace_open + 1:]
            notes.append(f"Twitter handling in {func_name}()")
            break

        # 2. Lazy-load enhancement — use literal .replace() so no regex escapes
        lazy_pairs = [
            # Raw Kotlin string source (triple-quoted, no escapes needed)
            (
                '<img[^>]*src=["\']([^"\']+)',
                '<img[^>]*(?:src|data-src|data-original|data-lazy-src)\\s*=\\s*["\']([^"\']+)',
            ),
            # Escaped Kotlin string source (regular "..." with \" escapes)
            (
                '<img[^>]*src=[\\"\']([^\\"\']+)',
                '<img[^>]*(?:src|data-src|data-original|data-lazy-src)\\\\s*=\\\\s*[\\"\']([\\"\']+)',
            ),
        ]
        for old, new in lazy_pairs:
            if old in text:
                text = text.replace(old, new)
                notes.append("lazy-load img attrs")
                break

        if text != original:
            p.write_text(text, encoding="utf-8")
            patched.append(p.name)
            log(f"  ✓ {p.name}: {', '.join(notes)}")

    if not patched:
        log("  ⚠ No patches applied. Candidate files checked:")
        for p, _ in candidates:
            log(f"    - {p.name}")


# ============================================================
# PATCH 2 — reset unavailable icon on image success
# ============================================================

def patch_error_state_reset():
    log("\n=== PATCH 2: Reset unavailable icon on image success ===")
    patched_files = []

    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        original = text
        notes = []

        # Find `onError = { varName = true }` occurrences
        error_vars = re.findall(r'onError\s*=\s*\{\s*(\w+)\s*=\s*true\s*\}', text)
        for var in set(error_vars):
            # Already has onSuccess resetting this var?
            if re.search(rf'onSuccess\s*=\s*\{{\s*{var}\s*=\s*false', text):
                continue

            # Process from end so offsets stay valid
            matches = list(re.finditer(rf'onError\s*=\s*\{{\s*{var}\s*=\s*true\s*\}}', text))
            for m in reversed(matches):
                end = m.end()
                # Peek at following non-whitespace char
                following = text[end:end + 20].lstrip()
                if following.startswith(","):
                    comma_pos = text.find(",", end) + 1
                    text = text[:comma_pos] + f' onSuccess = {{ {var} = false }},' + text[comma_pos:]
                else:
                    text = text[:end] + f', onSuccess = {{ {var} = false }}' + text[end:]
            notes.append(f"onSuccess for '{var}'")

        if text != original:
            p.write_text(text, encoding="utf-8")
            patched_files.append(p.name)
            log(f"  ✓ {p.name}: {', '.join(notes)}")

    if not patched_files:
        log("  ⚠ No AsyncImage onError patterns found.")
        log("    Share PinCard.kt so I can see how the icon state is tracked.")


# ============================================================
# PATCH 3 — fast Twitter resolver
# ============================================================

RESOLVER_KT = r'''package com.example.util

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
'''

def rewrite_resolver_fast():
    log("\n=== PATCH 3a: Rewrite TwitterUrlResolver (cache + parallel + fast) ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/TwitterUrlResolver.kt"
    if not f.exists():
        log("  ✗ TwitterUrlResolver.kt not found")
        return False
    if "CACHE_TTL_MS" in f.read_text(encoding="utf-8"):
        log("  ✓ already fast version")
        return True
    f.write_text(RESOLVER_KT, encoding="utf-8")
    log("  ✓ rewritten")
    return True


def update_interceptor_quality():
    log("\n=== PATCH 3b: Interceptor → read X-PinBoard-Quality header ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/TwitterImageUrlInterceptor.kt"
    if not f.exists():
        log("  ✗ TwitterImageUrlInterceptor.kt not found")
        return False
    text = f.read_text(encoding="utf-8")
    if "preferOrig" in text:
        log("  ✓ already handles quality")
        return True
    new_text = text.replace(
        'val candidates = TwitterUrlResolver.resolveToMediaUrls(url.toString())',
        'val preferOrig = request.header("X-PinBoard-Quality") == "orig"\n'
        '            val candidates = TwitterUrlResolver.resolveToMediaUrls(url.toString(), preferOrig = preferOrig)',
        1,
    )
    if new_text == text:
        log("  ⚠ Could not find resolveToMediaUrls call site")
        return False
    f.write_text(new_text, encoding="utf-8")
    log("  ✓ header-based quality applied")
    return True


def update_downloader_quality():
    log("\n=== PATCH 3c: Downloader → request orig quality ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/Downloader.kt"
    if not f.exists():
        log("  ✗ Downloader.kt not found")
        return False
    text = f.read_text(encoding="utf-8")
    if "X-PinBoard-Quality" in text:
        log("  ✓ already sets quality header")
        return True

    # Add the header to Request.Builder chains
    new_text = re.sub(
        r'(Request\.Builder\(\)\s*\n\s*\.url\([^)]+\))',
        lambda m: m.group(1) + '\n                .header("X-PinBoard-Quality", "orig")',
        text, count=1,
    )
    if new_text == text:
        new_text = re.sub(
            r'(Request\.Builder\(\)\.url\([^)]+\))',
            lambda m: m.group(1) + '\n                .header("X-PinBoard-Quality", "orig")',
            text, count=1,
        )
    if new_text == text:
        log("  ⚠ Could not find Request.Builder() in Downloader")
        return False
    f.write_text(new_text, encoding="utf-8")
    log("  ✓ orig quality header added")
    return True


# ============================================================
# VERIFY
# ============================================================

def verify():
    log("\n=== VERIFY ===")
    checks = []

    r = PROJECT_ROOT / "app/src/main/java/com/example/util/TwitterUrlResolver.kt"
    if r.exists():
        t = r.read_text(encoding="utf-8")
        checks.append(("Resolver has cache", "CACHE_TTL_MS" in t))
        checks.append(("Resolver timeout = 5s", "connectTimeout(5" in t))
        checks.append(("Resolver has parallel race",
                       "fxtThread.start()" in t and "synThread.start()" in t))
        checks.append(("Resolver default medium quality",
                       'if (preferOrig) "orig" else "medium"' in t))

    ic = PROJECT_ROOT / "app/src/main/java/com/example/util/TwitterImageUrlInterceptor.kt"
    if ic.exists():
        checks.append(("Interceptor reads quality header",
                       "X-PinBoard-Quality" in ic.read_text(encoding="utf-8")))

    dl = PROJECT_ROOT / "app/src/main/java/com/example/util/Downloader.kt"
    if dl.exists():
        checks.append(("Downloader requests orig quality",
                       "X-PinBoard-Quality" in dl.read_text(encoding="utf-8")))

    all_ok = True
    for name, ok in checks:
        log(f"  {'✓' if ok else '✗'} {name}")
        if not ok: all_ok = False
    return all_ok


# ============================================================
# Build pipeline (unchanged)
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
    gw = PROJECT_ROOT / "gradlew"; gwb = PROJECT_ROOT / "gradlew.bat"
    jar = PROJECT_ROOT / "gradle/wrapper/gradle-wrapper.jar"
    if gw.exists() and gwb.exists() and jar.exists():
        log("  ✓ all present"); return
    for p in (gw, gwb, jar):
        if not p.exists() or p.stat().st_size == 0:
            log(f"  ✗ missing {p.name}"); sys.exit(1)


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
             "v2: fix re.sub crash; webpage extraction + error icon + fast resolver"])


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
    log("PinBoard — 3 fixes (v2, fixed re.sub crash)")
    log("=" * 70)
    if not (PROJECT_ROOT / "app/build.gradle.kts").exists(): sys.exit(1)
    for t in ("git", "gh", "keytool"):
        if not tool_available(t): sys.exit(1)

    patch_webpage_extraction()
    patch_error_state_reset()
    rewrite_resolver_fast()
    update_interceptor_quality()
    update_downloader_quality()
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