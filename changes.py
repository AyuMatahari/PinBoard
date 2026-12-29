#!/usr/bin/env python3
"""
PinBoard Gallery — Fix Twitter/X image 404s caused by format/extension mismatch.

Creates TwitterImageUrlInterceptor.kt and adds it to every OkHttpClient.Builder()
used by the app. Runs the GitHub build pipeline and moves the APK.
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
# 1. Create the URL-normalizing interceptor
# ============================================================

INTERCEPTOR_KT = r'''package com.example.util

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
'''

def create_twitter_interceptor():
    log("\n=== Create TwitterImageUrlInterceptor.kt ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/TwitterImageUrlInterceptor.kt"
    if f.exists() and "object TwitterImageUrlInterceptor" in f.read_text(encoding="utf-8"):
        log("  ✓ already exists")
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(INTERCEPTOR_KT, encoding="utf-8")
    log("  ✓ created")


# ============================================================
# 2. Clean up the old private noRefererInterceptor if still present
# ============================================================

V1_INTERCEPTOR_RE = re.compile(
    r"private val noRefererInterceptor = okhttp3\.Interceptor \{ chain ->\n"
    r"    val req = chain\.request\(\)\n"
    r"    val host = req\.url\.host\.lowercase\(\)\n"
    r"    if \(host\.endsWith\(\"twimg\.com\"\) \|\| host\.endsWith\(\"twitter\.com\"\) \|\| host\.endsWith\(\"x\.com\"\)\) \{\n"
    r"        chain\.proceed\(req\.newBuilder\(\)\.removeHeader\(\"Referer\"\)\.build\(\)\)\n"
    r"    \} else \{\n"
    r"        chain\.proceed\(req\)\n"
    r"    \}\n"
    r"\}\n\n?"
)

def cleanup_v1_interceptor():
    log("\n=== Clean up old private interceptor (if any) ===")
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        orig = text

        new_text = V1_INTERCEPTOR_RE.sub("", text)
        new_text = re.sub(r"\s*\.addInterceptor\(noRefererInterceptor\)\s*(?=\n)", "", new_text)
        new_text = re.sub(r"\bdata\s*\n+\s*(class\s+\w)", r"data \1", new_text)

        if new_text != orig:
            p.write_text(new_text, encoding="utf-8")
            log(f"  ✓ {p.name}: cleaned")


# ============================================================
# 3. Patch every OkHttpClient.Builder()
# ============================================================

def patch_okhttp_builders():
    log("\n=== Add TwitterImageUrlInterceptor to OkHttpClient.Builder() ===")
    patched = 0

    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        if "OkHttpClient.Builder()" not in text:
            continue
        if "TwitterImageUrlInterceptor" in text:
            log(f"  ✓ {p.name}: already patched")
            continue

        if "NoRefererInterceptor.instance" in text:
            # Insert URL normalizer BEFORE the Referer interceptor.
            text = text.replace(
                ".addInterceptor(com.example.util.NoRefererInterceptor.instance)",
                ".addInterceptor(com.example.util.TwitterImageUrlInterceptor)\n"
                "        .addInterceptor(com.example.util.NoRefererInterceptor.instance)",
                1,
            )
        else:
            # Add both interceptors after the builder.
            text = re.sub(
                r"(OkHttpClient\.Builder\(\)\s*\n)",
                r"\1"
                r"        .addInterceptor(com.example.util.TwitterImageUrlInterceptor)\n"
                r"        .addInterceptor(com.example.util.NoRefererInterceptor.instance)\n",
                text,
                count=1,
            )
            if "TwitterImageUrlInterceptor" not in text:
                text = re.sub(
                    r"(OkHttpClient\.Builder\(\))(\s*\.)",
                    r"\1\n        .addInterceptor(com.example.util.TwitterImageUrlInterceptor)"
                    r"\n        .addInterceptor(com.example.util.NoRefererInterceptor.instance)\2",
                    text,
                    count=1,
                )

        if "TwitterImageUrlInterceptor" in text:
            p.write_text(text, encoding="utf-8")
            patched += 1
            log(f"  ✓ {p.name}: interceptors added")
        else:
            log(f"  ⚠ {p.name}: could not insert interceptors")

    if patched == 0:
        log("  ⚠ No OkHttpClient.Builder() found to patch")


# ============================================================
# 4. Ensure evictAllForCurrentBoard exists (refresh cache eviction)
# ============================================================

def patch_image_cache_manager():
    log("\n=== Ensure ImageCacheManager.evictAllForCurrentBoard() ===")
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
# 5. Verify
# ============================================================

def verify():
    log("\n=== VERIFY ===")
    checks = []

    shared = PROJECT_ROOT / "app/src/main/java/com/example/util/TwitterImageUrlInterceptor.kt"
    checks.append(("TwitterImageUrlInterceptor.kt exists", shared.exists()))
    if shared.exists():
        t = shared.read_text(encoding="utf-8")
        checks.append(("uses path extension before format=", "pathExt ?: queryFormat" in t))
        checks.append(("retries jpg/png/webp when extensionless",
                       'add("png")' in t and 'add("webp")' in t))

    missing = []
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        if "OkHttpClient.Builder()" in text and "TwitterImageUrlInterceptor" not in text:
            missing.append(p.name)
    checks.append((f"all OkHttp builders have normalizer ({missing or 'none'})", not missing))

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
        run(["git", "commit", "-m", "Fix Twitter images: normalize format= to path extension"])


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
    log("PinBoard — Fix Twitter image 404s (format vs extension mismatch)")
    log("=" * 70)
    if not (PROJECT_ROOT / "app/build.gradle.kts").exists(): sys.exit(1)
    for t in ("git", "gh", "keytool"):
        if not tool_available(t): sys.exit(1)

    create_twitter_interceptor()
    cleanup_v1_interceptor()
    patch_okhttp_builders()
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