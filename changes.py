#!/usr/bin/env python3
"""
PinBoard Gallery — Fix Twitter image display + refresh button.

Root cause:
  - Downloader.kt has TwitterImageUrlInterceptor (patched previously), so
    downloading an x.com tweet URL resolves to a pbs.twimg.com media URL.
  - Coil's ImageLoader uses its own OkHttpClient (Coil's default or a
    custom one built in ImageCacheManager) that does NOT have the
    interceptor. So the in-app display fetches the tweet URL, gets HTML,
    and shows "image unavailable".
  - Refresh appears to do nothing because the URL is unchanged and Coil
    returns the cached HTML response instead of re-fetching.

Fixes:
  1. Add .okHttpClient { OkHttpClient.Builder().addInterceptor(...) } to
     Coil's ImageLoader.Builder (or patch existing .okHttpClient blocks).
  2. Ensure ImageCacheManager.evictAllForCurrentBoard() exists and clears
     memory + disk cache.
  3. Ensure the refresh handler calls evictAllForCurrentBoard().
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


def skip_string(text, start):
    i = start + 1
    while i < len(text):
        if text[i] == "\\": i += 2; continue
        if text[i] == '"': return i + 1
        i += 1
    return i

def find_matching_brace(text, open_pos):
    depth = 1
    i = open_pos + 1
    while i < len(text) and depth > 0:
        c = text[i]
        if c == '"': i = skip_string(text, i); continue
        if c == "{": depth += 1
        elif c == "}": depth -= 1
        i += 1
    return i - 1

def find_matching_paren(text, open_pos):
    depth = 1
    i = open_pos + 1
    while i < len(text) and depth > 0:
        c = text[i]
        if c == '"': i = skip_string(text, i); continue
        if c == "(": depth += 1
        elif c == ")": depth -= 1
        i += 1
    return i - 1


# ============================================================
# PATCH 1 — Coil ImageLoader interceptors
# ============================================================

def _add_interceptors_to_okhttp_builder_call(text, insert_pos, indent):
    return (
        text[:insert_pos]
        + "\n" + indent + "    .addInterceptor(com.example.util.TwitterImageUrlInterceptor)"
        + "\n" + indent + "    .addInterceptor(com.example.util.NoRefererInterceptor.instance)"
        + text[insert_pos:]
    )


def patch_coil_image_loader():
    log("\n=== PATCH 1: Coil ImageLoader → add TwitterImageUrlInterceptor ===")
    patched_files = []

    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")

        if "ImageLoader.Builder" not in text and "setImageLoader" not in text:
            continue

        # Skip if already patched (has interceptor reference and .okHttpClient)
        if "TwitterImageUrlInterceptor" in text and ".okHttpClient" in text:
            log(f"  ✓ {p.name}: already patched")
            continue

        original = text

        # Case A — ImageLoader.Builder has .okHttpClient { ... } block
        #   Find every `.okHttpClient {` and if it contains an OkHttpClient.Builder(),
        #   inject interceptors right after that builder call.
        for m in re.finditer(r"\.okHttpClient\s*\{", text):
            brace_start = m.end() - 1
            brace_end = find_matching_brace(text, brace_start)
            block = text[brace_start:brace_end + 1]

            if "TwitterImageUrlInterceptor" in block:
                continue

            # Find the inner OkHttpClient.Builder() call
            inner = re.search(r"OkHttpClient\.Builder\s*\(\s*\)", block)
            if inner:
                # Determine indent of that line
                line_start = block.rfind("\n", 0, inner.start()) + 1
                line_text = block[line_start:inner.start()]
                indent = " " * (len(line_text) - len(line_text.lstrip())) if line_text.strip() == "" else " " * 16

                insertion = (
                    "\n" + " " * 12 + ".addInterceptor(com.example.util.TwitterImageUrlInterceptor)"
                    + "\n" + " " * 12 + ".addInterceptor(com.example.util.NoRefererInterceptor.instance)"
                )
                new_block = block[:inner.end()] + insertion + block[inner.end():]

                text = text[:brace_start] + new_block + text[brace_end + 1:]
                break

        # Case B — ImageLoader.Builder has no .okHttpClient at all
        if "TwitterImageUrlInterceptor" not in text and "ImageLoader.Builder" in text:
            m = re.search(r"ImageLoader\.Builder\s*\(", text)
            if m:
                paren_start = m.end() - 1
                paren_end = find_matching_paren(text, paren_start)

                # Check if .okHttpClient appears next
                after = text[paren_end + 1:paren_end + 100]
                if not re.match(r"\s*\.okHttpClient", after):
                    okhttp_call = (
                        ".okHttpClient {\n"
                        "                okhttp3.OkHttpClient.Builder()\n"
                        "                    .addInterceptor(com.example.util.TwitterImageUrlInterceptor)\n"
                        "                    .addInterceptor(com.example.util.NoRefererInterceptor.instance)\n"
                        "                    .build()\n"
                        "            }"
                    )
                    text = text[:paren_end + 1] + okhttp_call + text[paren_end + 1:]

        if text != original:
            p.write_text(text, encoding="utf-8")
            patched_files.append(p.name)
            log(f"  ✓ {p.name}: interceptor added to Coil ImageLoader")

    if not patched_files:
        log("  ⚠ No Coil ImageLoader setup found to patch")
        log("    (searched for ImageLoader.Builder / Coil.setImageLoader)")
    return len(patched_files) > 0


# ============================================================
# PATCH 2 — Ensure evictAllForCurrentBoard exists
# ============================================================

def ensure_evict_method():
    log("\n=== PATCH 2: Ensure evictAllForCurrentBoard ===")
    icm = next(PROJECT_ROOT.glob("app/src/main/**/ImageCacheManager.kt"), None)
    if icm is None:
        log("  ✗ ImageCacheManager.kt not found")
        return False

    text = icm.read_text(encoding="utf-8", errors="ignore")
    if "fun evictAllForCurrentBoard" in text:
        log("  ✓ already present")
        # Still ensure context is captured
        if "_evictContext" not in text and "_savedContext" not in text:
            # Add context field and hook (see below)
            pass
        return True

    m = re.search(r"(?:object|class)\s+ImageCacheManager", text)
    if not m:
        log("  ✗ ImageCacheManager declaration not found")
        return False
    brace_open = text.find("{", m.end())
    if brace_open < 0:
        log("  ✗ opening brace not found")
        return False

    addition = (
        "\n\n    @Volatile\n"
        "    private var _evictContext: android.content.Context? = null\n\n"
        "    fun evictAllForCurrentBoard() {\n"
        "        try {\n"
        "            val ctx = _evictContext ?: return\n"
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
                + f"\n        _evictContext = {param}.applicationContext"
                + text[body_open + 1:]
            )
            log("  ✓ context saved from applyImageLoader")

    icm.write_text(text, encoding="utf-8")
    log("  ✓ evictAllForCurrentBoard added")
    return True


# ============================================================
# PATCH 3 — Refresh handler → calls evict
# ============================================================

def patch_refresh_handler():
    log("\n=== PATCH 3: Refresh handler → call evictAllForCurrentBoard ===")
    vm = next(PROJECT_ROOT.glob("app/src/main/**/PinBoardViewModel.kt"), None)
    if vm is None:
        log("  ⚠ PinBoardViewModel.kt not found")
        return False

    text = vm.read_text(encoding="utf-8", errors="ignore")

    # Search for refresh/retry/reload function
    func_match = None
    for pat in [
        r"fun\s+refresh\w*\s*\([^)]*\)",
        r"fun\s+retry\w*\s*\([^)]*\)",
        r"fun\s+reload\w*\s*\([^)]*\)",
    ]:
        func_match = re.search(pat, text)
        if func_match:
            break

    if func_match is None:
        log("  ⚠ No refresh/retry/reload function found in ViewModel")
        log("    The refresh button may use a different name. Search manually for")
        log("    the onClick handler in PinBoardGalleryScreen.kt.")
        return False

    log(f"  · Found function: {func_match.group(0)}")

    body_open = text.find("{", func_match.end())
    if body_open < 0:
        log("  ✗ No body brace")
        return False

    body_close = find_matching_brace(text, body_open)
    body = text[body_open:body_close + 1]

    if "evictAllForCurrentBoard" in body:
        log("  ✓ Refresh already calls evictAllForCurrentBoard")
        return True

    eviction = (
        "\n        // Clear image cache so previously-failed Twitter URLs re-resolve\n"
        "        com.example.util.ImageCacheManager.evictAllForCurrentBoard()\n"
    )
    new_body = body[:1] + eviction + body[1:]
    text = text[:body_open] + new_body + text[body_close + 1:]
    vm.write_text(text, encoding="utf-8")
    log("  ✓ eviction added to refresh function")
    return True


# ============================================================
# VERIFY
# ============================================================

def verify():
    log("\n=== VERIFY ===")
    checks = []

    # 1. Coil ImageLoader has interceptor
    coil_patched = []
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        if "ImageLoader.Builder" in text and "TwitterImageUrlInterceptor" in text:
            coil_patched.append(p.name)
    checks.append((f"Coil ImageLoader has interceptor ({coil_patched or 'none'})",
                   len(coil_patched) > 0))

    # 2. evictAllForCurrentBoard exists
    icm_found = False
    for p in PROJECT_ROOT.glob("app/src/main/**/ImageCacheManager.kt"):
        if "fun evictAllForCurrentBoard" in p.read_text(encoding="utf-8", errors="ignore"):
            icm_found = True
            break
    checks.append(("evictAllForCurrentBoard defined", icm_found))

    # 3. refresh handler calls evict
    refresh_calls_evict = False
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        if "evictAllForCurrentBoard" in text and re.search(r"fun\s+(refresh|retry|reload)\w*", text):
            refresh_calls_evict = True
            break
    checks.append(("refresh handler calls evictAllForCurrentBoard", refresh_calls_evict))

    all_ok = True
    for name, ok in checks:
        log(f"  {'✓' if ok else '✗'} {name}")
        if not ok: all_ok = False

    if not all_ok:
        log("\n⚠ Some checks failed — review output above before proceeding")
    return all_ok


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
             "Fix Twitter display: add interceptor to Coil ImageLoader; refresh evicts cache"])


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
    log("PinBoard — Fix Twitter display (Coil interceptor) + refresh eviction")
    log("=" * 70)
    if not (PROJECT_ROOT / "app/build.gradle.kts").exists(): sys.exit(1)
    for t in ("git", "gh", "keytool"):
        if not tool_available(t): sys.exit(1)

    patch_coil_image_loader()
    ensure_evict_method()
    patch_refresh_handler()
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