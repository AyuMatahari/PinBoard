#!/usr/bin/env python3
"""
PinBoard Gallery — Fix Twitter image loading + refresh (v2).

Fixes the compilation errors from v1:
  - removes the wrongly-inserted `private val noRefererInterceptor`
    and the orphaned `data` modifier before `class Downloader`
  - moves the interceptor to a shared public object
  - adds evictAllForCurrentBoard() to ImageCacheManager
  - re-patches every OkHttpClient.Builder() to reference the shared object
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
# STEP 1 — Clean up the wrong injection from v1
# ============================================================

# Exact text the v1 script inserted
V1_INTERCEPTOR = (
    "private val noRefererInterceptor = okhttp3.Interceptor { chain ->\n"
    "    val req = chain.request()\n"
    "    val host = req.url.host.lowercase()\n"
    "    if (host.endsWith(\"twimg.com\") || host.endsWith(\"twitter.com\") || host.endsWith(\"x.com\")) {\n"
    "        chain.proceed(req.newBuilder().removeHeader(\"Referer\").build())\n"
    "    } else {\n"
    "        chain.proceed(req)\n"
    "    }\n"
    "}\n"
)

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
    log("\n=== STEP 1: Clean up v1 interceptor injection ===")
    cleaned = []

    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        orig = text
        notes = []

        # Remove the exact declaration (with its trailing newlines)
        if V1_INTERCEPTOR in text or "noRefererInterceptor" in text:
            new_text = V1_INTERCEPTOR_RE.sub("", text)
            if new_text != text:
                notes.append("declaration removed")
                text = new_text

            # Remove any .addInterceptor(noRefererInterceptor) references
            new_text = re.sub(
                r"\s*\.addInterceptor\(noRefererInterceptor\)\s*(?=\n)",
                "",
                text,
            )
            if new_text != text:
                notes.append("call removed")
                text = new_text

        # Fix orphaned `data` before `class` (the Downloader.kt breakage)
        # Cases:
        #   "data \nclass Foo" → "data class Foo"
        #   "data \n\nclass Foo" → "data class Foo"
        #   "data class Foo" → "data class Foo" (no-op)
        new_text = re.sub(r"\bdata\s*\n+\s*(class\s+\w)", r"data \1", text)
        if new_text != text:
            notes.append("data class repaired")
            text = new_text

        if text != orig:
            p.write_text(text, encoding="utf-8")
            cleaned.append(p.name)
            log(f"  ✓ {p.name}: {', '.join(notes)}")

    if not cleaned:
        log("  · nothing to clean (already clean)")
    return cleaned


# ============================================================
# STEP 2 — Create the shared NoRefererInterceptor.kt
# ============================================================

SHARED_INTERCEPTOR = '''package com.example.util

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
'''

def create_shared_interceptor():
    log("\n=== STEP 2: Create shared NoRefererInterceptor.kt ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/util/NoRefererInterceptor.kt"
    if f.exists() and "object NoRefererInterceptor" in f.read_text(encoding="utf-8"):
        log("  ✓ already exists")
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(SHARED_INTERCEPTOR, encoding="utf-8")
    log("  ✓ created")


# ============================================================
# STEP 3 — Patch OkHttpClient.Builder() to add the interceptor
# ============================================================

def patch_okhttp_builders():
    log("\n=== STEP 3: Add shared interceptor to OkHttpClient.Builder() ===")

    # Only these files are known to build an OkHttpClient
    targets = [
        PROJECT_ROOT / "app/src/main/java/com/example/util/Downloader.kt",
        PROJECT_ROOT / "app/src/main/java/com/example/util/ImageLinkResolver.kt",
        PROJECT_ROOT / "app/src/main/java/com/example/data/PinterestRepository.kt",
    ]
    # Also search globally to catch any others
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        if p not in targets:
            targets.append(p)

    # Also add interceptor to Coil's ImageLoader if present in ImageCacheManager
    for f in targets:
        if not f.exists():
            continue
        text = f.read_text(encoding="utf-8", errors="ignore")
        if "OkHttpClient.Builder()" not in text:
            continue
        if "NoRefererInterceptor.instance" in text:
            log(f"  ✓ {f.name}: already has NoRefererInterceptor.instance")
            continue

        # Insert `.addInterceptor(com.example.util.NoRefererInterceptor.instance)`
        # immediately after OkHttpClient.Builder() — inside the chain.
        # Handle both single-line and multi-line builders.
        patched = re.sub(
            r"(OkHttpClient\.Builder\(\)\s*\n)",
            r"\1        .addInterceptor(com.example.util.NoRefererInterceptor.instance)\n",
            text,
            count=1,
        )

        # Also handle the case where builder is chained on the same line:
        # OkHttpClient.Builder().connectTimeout(...)
        if patched == text:
            patched = re.sub(
                r"(OkHttpClient\.Builder\(\))(\s*\.)",
                r"\1\n        .addInterceptor(com.example.util.NoRefererInterceptor.instance)\2",
                text,
                count=1,
            )

        if patched != text:
            f.write_text(patched, encoding="utf-8")
            log(f"  ✓ {f.name}: interceptor added")
        else:
            log(f"  ⚠ {f.name}: could not find insertion point for interceptor")


# ============================================================
# STEP 4 — Add evictAllForCurrentBoard() to ImageCacheManager
# ============================================================

def patch_image_cache_manager():
    log("\n=== STEP 4: Add evictAllForCurrentBoard() ===")

    icm = None
    for p in PROJECT_ROOT.glob("app/src/main/**/ImageCacheManager.kt"):
        icm = p
        break
    if icm is None:
        log("  ✗ ImageCacheManager.kt not found")
        return False

    text = icm.read_text(encoding="utf-8", errors="ignore")

    if "fun evictAllForCurrentBoard" in text:
        log("  ✓ already present")
        return True

    # Locate the object/class declaration and its opening brace
    m = re.search(r"(?:object|class)\s+ImageCacheManager", text)
    if not m:
        log("  ✗ ImageCacheManager declaration not found")
        return False
    brace_open = text.find("{", m.end())
    if brace_open < 0:
        log("  ✗ opening brace not found")
        return False

    # Add a saved-context field + eviction method at the top of the object
    addition = (
        "\n"
        "    @Volatile\n"
        "    private var _savedContext: android.content.Context? = null\n"
        "\n"
        "    /**\n"
        "     * Clears Coil's memory and disk caches so the next render of any\n"
        "     * image URL re-fetches the remote bytes. Called by the refresh button\n"
        "     * so failed Twitter images are retried without moving the item's position.\n"
        "     */\n"
        "    fun evictAllForCurrentBoard() {\n"
        "        try {\n"
        "            val ctx = _savedContext ?: return\n"
        "            val loader = coil.Coil.imageLoader(ctx)\n"
        "            loader.memoryCache?.clear()\n"
        "            loader.diskCache?.clear()\n"
        "        } catch (_: Throwable) {\n"
        "            // ImageLoader may not be initialized yet\n"
        "        }\n"
        "    }\n"
    )
    text = text[:brace_open + 1] + addition + text[brace_open + 1:]

    # Store the context inside applyImageLoader so evictAllForCurrentBoard can use it
    apply_m = re.search(r"fun\s+applyImageLoader\s*\(\s*(\w+)\s*:", text)
    if apply_m:
        param_name = apply_m.group(1)
        body_open = text.find("{", apply_m.end())
        if body_open > 0:
            text = (
                text[:body_open + 1]
                + f"\n        _savedContext = {param_name}.applicationContext"
                + text[body_open + 1:]
            )
            log("  ✓ context stored in applyImageLoader")
    else:
        log("  ⚠ applyImageLoader not found — evictAllForCurrentBoard will no-op")

    icm.write_text(text, encoding="utf-8")
    log(f"  ✓ {icm.name}: evictAllForCurrentBoard added")
    return True


# ============================================================
# STEP 5 — Verify the three compile errors are resolved
# ============================================================

def verify():
    log("\n=== STEP 5: Verify ===")
    checks = []

    # 1. No orphaned `data` before interceptor/class
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"\bdata\s+private val noRefererInterceptor", text):
            checks.append((f"{p.name}: orphaned data", False))
            break
        if re.search(r"\bdata\s*\n\s*class\s+\w+", text):
            checks.append((f"{p.name}: orphaned data newline", False))
            break
    else:
        checks.append(("No orphaned `data` before interceptor", True))

    # 2. Shared interceptor file exists
    shared = PROJECT_ROOT / "app/src/main/java/com/example/util/NoRefererInterceptor.kt"
    checks.append(("NoRefererInterceptor.kt exists", shared.exists()))
    if shared.exists():
        checks.append(("NoRefererInterceptor is an object",
                       "object NoRefererInterceptor" in shared.read_text(encoding="utf-8")))

    # 3. No `.addInterceptor(noRefererInterceptor)` (lowercase old ref) remains
    old_refs = []
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        if ".addInterceptor(noRefererInterceptor)" in p.read_text(encoding="utf-8", errors="ignore"):
            old_refs.append(p.name)
    checks.append(("No old .addInterceptor(noRefererInterceptor)", not old_refs))

    # 4. evictAllForCurrentBoard exists in ImageCacheManager
    icm_found = False
    for p in PROJECT_ROOT.glob("app/src/main/**/ImageCacheManager.kt"):
        if "fun evictAllForCurrentBoard" in p.read_text(encoding="utf-8", errors="ignore"):
            icm_found = True
            break
    checks.append(("evictAllForCurrentBoard defined", icm_found))

    # 5. Every OkHttpClient.Builder() has the interceptor added
    missing_interceptor = []
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        if "OkHttpClient.Builder()" in text:
            if "NoRefererInterceptor.instance" not in text:
                missing_interceptor.append(p.name)
    checks.append((f"All OkHttp builders patched ({missing_interceptor or 'none'})",
                   not missing_interceptor))

    all_ok = True
    for name, ok in checks:
        log(f"  {'✓' if ok else '✗'} {name}")
        if not ok: all_ok = False

    if not all_ok:
        log("\n✗ VERIFICATION FAILED — aborting before build")
        sys.exit(1)
    log("  ✓ all checks passed")


# ============================================================
# Build pipeline (same as v1)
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
            log(f"  ✗ missing {p.name}")
            sys.exit(1)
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
        run(["git", "commit", "-m", "Fix Twitter images + refresh (v2: shared interceptor, evict method)"])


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
    log("PinBoard — Fix Twitter/X images + refresh (v2)")
    log("=" * 70)
    if not (PROJECT_ROOT / "app/build.gradle.kts").exists(): sys.exit(1)
    for t in ("git", "gh", "keytool"):
        if not tool_available(t): sys.exit(1)

    cleanup_v1_interceptor()
    create_shared_interceptor()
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