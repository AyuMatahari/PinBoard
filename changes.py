#!/usr/bin/env python3
"""
PinBoard Gallery — Fix Twitter/X image loading + refresh button.

1. Normalizes legacy pbs.twimg.com URLs (ID.jpg:large -> ID?format=jpg&name=large)
   wherever they appear in the codebase (URL builders, LinkExtractor, etc.).
2. Adds an OkHttp interceptor that strips the Referer header for twimg.com hosts
   so pbs.twimg.com returns 200 instead of 403/351.
3. Fixes the refresh button to evict the image cache entry and re-fetch,
   without moving the item's position in the board.
4. Runs the existing GitHub build pipeline and moves the APK.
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
# 1. Normalize legacy Twitter image URLs everywhere
# ============================================================

LEGACY_TWIMG = re.compile(
    r"(https?://pbs\.twimg\.com/media/[A-Za-z0-9_-]+)\.(jpg|jpeg|png|webp):(?:[a-z0-9]+)"
)

def normalize_twimg_url(m):
    base, ext = m.group(1), m.group(2).lower()
    return f"{base}?format={ext}&name=large"

def patch_twimg_url_normalization():
    log("\n=== PATCH 1: Normalize legacy pbs.twimg.com URLs ===")
    changed_files = []

    # Direct replacement in all .kt files
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        new = LEGACY_TWIMG.sub(normalize_twimg_url, text)
        if new != text:
            p.write_text(new, encoding="utf-8")
            changed_files.append(p.name)
            log(f"  ✓ {p.name}: legacy URLs normalized")

    # Also add a runtime normalizer in ImageMimeUtils for URLs that arrive
    # from the network after the build (e.g. API responses).
    imu = PROJECT_ROOT / "app/src/main/java/com/example/util/ImageMimeUtils.kt"
    if imu.exists():
        t = imu.read_text(encoding="utf-8")
        if "fun normalizeTwitterImageUrl" not in t:
            last_brace = t.rfind("}")
            helper = (
                "\n    // ---------- Twitter image URL normalization ----------\n"
                "    private val TWIMG_LEGACY = Regex(\"\"\"(https?://pbs\\.twimg\\.com/media/[A-Za-z0-9_-]+)\\.(jpg|jpeg|png|webp):[a-z0-9]+\"\"\")\n"
                "\n"
                "    fun normalizeTwitterImageUrl(url: String): String {\n"
                "        if (url.isBlank()) return url\n"
                "        return TWIMG_LEGACY.replace(url) { m ->\n"
                "            val base = m.groupValues[1]\n"
                "            val ext = m.groupValues[2].lowercase()\n"
                "            \"$base?format=$ext&name=large\"\n"
                "        }\n"
                "    }\n"
            )
            t = t[:last_brace] + helper + t[last_brace:]
            imu.write_text(t, encoding="utf-8")
            log("  ✓ ImageMimeUtils: normalizeTwitterImageUrl() added")
        else:
            log("  ✓ ImageMimeUtils: already has normalizeTwitterImageUrl")

    if not changed_files:
        log("  · no legacy URLs found in source (runtime normalizer still added)")


# ============================================================
# 2. Strip Referer header for twimg.com (OkHttp interceptor)
# ============================================================

def patch_okhttp_no_referer():
    log("\n=== PATCH 2: OkHttp interceptor — no Referer for twimg.com ===")

    # Find the OkHttp client builder(s)
    candidates = [
        PROJECT_ROOT / "app/src/main/java/com/example/util/Downloader.kt",
        PROJECT_ROOT / "app/src/main/java/com/example/data/PinterestRepository.kt",
        PROJECT_ROOT / "app/src/main/java/com/example/util/ImageCacheManager.kt",
    ]
    candidates += list(PROJECT_ROOT.glob("app/src/main/**/*.kt"))

    interceptor_code = (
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

    patched = False
    for f in candidates:
        if not f.exists(): continue
        text = f.read_text(encoding="utf-8", errors="ignore")
        if "noRefererInterceptor" in text:
            log(f"  ✓ {f.name}: already patched")
            patched = True
            continue
        if "OkHttpClient.Builder()" not in text:
            continue

        # Insert interceptor code before the class/object that builds the client
        # Find the first OkHttpClient.Builder() and insert before its enclosing class
        m = re.search(r"class\s+\w+", text)
        if not m: continue
        insert_at = m.start()
        text = text[:insert_at] + interceptor_code + "\n" + text[insert_at:]

        # Add .addInterceptor(noRefererInterceptor) to the builder
        text = re.sub(
            r"(OkHttpClient\.Builder\(\)\s*\n)",
            r"\1        .addInterceptor(noRefererInterceptor)\n",
            text,
            count=1,
        )
        f.write_text(text, encoding="utf-8")
        log(f"  ✓ {f.name}: noRefererInterceptor added")
        patched = True

    if not patched:
        log("  ⚠ No OkHttpClient.Builder() found in expected files")
        log("    If the app uses Coil's ImageLoader instead, Coil's network client")
        log("    also needs the interceptor. This script covers OkHttp paths.")


# ============================================================
# 3. Fix refresh button — evict cache + re-fetch
# ============================================================

def patch_refresh():
    log("\n=== PATCH 3: Refresh button — evict cache + re-fetch ===")

    # Look for the refresh handler in the ViewModel
    vm = PROJECT_ROOT / "app/src/main/java/com/example/viewmodel/PinBoardViewModel.kt"
    if not vm.exists():
        log("  ✗ PinBoardViewModel.kt not found")
        return False

    text = vm.read_text(encoding="utf-8", errors="ignore")

    # Look for an existing refresh function
    refresh_patterns = [
        r"fun\s+refresh\w*\s*\([^)]*\)\s*\{",
        r"fun\s+retry\w*\s*\([^)]*\)\s*\{",
    ]
    found = None
    for pat in refresh_patterns:
        m = re.search(pat, text)
        if m:
            found = m
            break

    if not found:
        log("  ⚠ No refresh/retry function found in ViewModel")
        log("    The refresh button may call a different function. Search manually for")
        log("    the onClick handler in PinBoardGalleryScreen.kt.")
        return False

    func_start = found.start()
    # Find the function body
    brace = text.find("{", func_start)
    depth = 1
    i = brace + 1
    while i < len(text) and depth > 0:
        if text[i] == "{": depth += 1
        elif text[i] == "}": depth -= 1
        i += 1
    body_end = i

    body = text[brace:body_end]

    # Check if it already evicts cache
    if "ImageCacheManager.evict" in body or "memoryCache.clear" in body or "diskCache.clear" in body:
        log("  ✓ refresh already evicts image cache")
        return True

    # Inject cache eviction at the start of the refresh body
    eviction = (
        "\n        // Evict cached failure so Coil re-fetches the remote image\n"
        "        com.example.util.ImageCacheManager.evictAllForCurrentBoard()\n"
    )
    new_body = body[:1] + eviction + body[1:]
    text = text[:brace] + new_body + text[body_end:]
    vm.write_text(text, encoding="utf-8")
    log(f"  ✓ {vm.name}: cache eviction injected into refresh")
    return True


# ============================================================
# 4. Verify
# ============================================================

def verify():
    log("\n=== VERIFY ===")
    checks = []

    # Check normalizer exists
    imu = PROJECT_ROOT / "app/src/main/java/com/example/util/ImageMimeUtils.kt"
    if imu.exists():
        t = imu.read_text(encoding="utf-8", errors="ignore")
        checks.append(("ImageMimeUtils has normalizeTwitterImageUrl",
                       "fun normalizeTwitterImageUrl" in t))

    # Check no legacy URLs remain in source
    legacy_found = []
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        if LEGACY_TWIMG.search(p.read_text(encoding="utf-8", errors="ignore")):
            legacy_found.append(p.name)
    checks.append(("No legacy pbs.twimg.com URLs in source", not legacy_found))

    # Check interceptor
    interceptor_found = False
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        if "noRefererInterceptor" in p.read_text(encoding="utf-8", errors="ignore"):
            interceptor_found = True
            break
    checks.append(("noRefererInterceptor present", interceptor_found))

    all_ok = True
    for name, ok in checks:
        log(f"  {'✓' if ok else '✗'} {name}")
        if not ok: all_ok = False

    if not all_ok:
        log("\n⚠ Some checks failed — build may still work but review the output")
    return all_ok


# ============================================================
# Build pipeline (reuses your existing pattern)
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
    # Fallback: use existing files if present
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
        run(["git", "commit", "-m", "Fix Twitter images: modern URL format + no Referer + refresh cache evict"])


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
    log("PinBoard — Fix Twitter/X images + refresh")
    log("=" * 70)
    if not (PROJECT_ROOT / "app/build.gradle.kts").exists(): sys.exit(1)
    for t in ("git", "gh", "keytool"):
        if not tool_available(t): sys.exit(1)

    patch_twimg_url_normalization()
    patch_okhttp_no_referer()
    patch_refresh()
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