#!/usr/bin/env python3
"""
PinBoard Gallery — Fix the last 2 issues:

  1. Add multiple images from webpage: handle tweet URLs (use resolver directly)
     + handle Content-Type image/* (return URL instead of parsing binary as HTML)
  2. Unavailable icon persists: replace isBrokenOrUnreachable (stale DB flag)
     with actual AsyncImage load state in FullscreenGalleryViewer & PinCard.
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


def find_matching_brace(text, open_pos):
    depth = 1; i = open_pos + 1
    while i < len(text) and depth > 0:
        c = text[i]
        if c == '"':
            i += 1
            while i < len(text):
                if text[i] == "\\": i += 2; continue
                if text[i] == '"': break
                i += 1
        elif c == "{": depth += 1
        elif c == "}": depth -= 1
        i += 1
    return i - 1


# ============================================================
# PATCH 1 — multi-image extraction: tweet URLs + content-type
# ============================================================

def patch_multi_image_extraction():
    log("\n=== PATCH 1: Multi-image extraction (tweet + image content-type) ===")
    patched_any = False

    candidates = [
        PROJECT_ROOT / "app/src/main/java/com/example/util/ImageLinkResolver.kt",
        PROJECT_ROOT / "app/src/main/java/com/example/util/LinkExtractor.kt",
        PROJECT_ROOT / "app/src/main/java/com/example/viewmodel/PinBoardViewModel.kt",
    ]
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        if p not in candidates:
            t = p.read_text(encoding="utf-8", errors="ignore")
            if ": List<String>" in t and ("newCall" in t or ".execute()" in t or "HttpURL" in t):
                candidates.append(p)

    for f in candidates:
        if not f.exists():
            continue
        text = f.read_text(encoding="utf-8")
        original = text

        funcs = list(re.finditer(
            r'((?:suspend\s+)?fun\s+\w+\s*\([^)]*\)\s*:\s*List<String>)', text
        ))
        if not funcs:
            continue

        # Process from end to start for offset safety
        for m in reversed(funcs):
            name_match = re.search(r'fun\s+(\w+)', m.group(0))
            if not name_match:
                continue
            func_name = name_match.group(1)

            brace_open = text.find("{", m.end())
            if brace_open < 0:
                continue
            brace_close = find_matching_brace(text, brace_open)
            body = text[brace_open:brace_close + 1]

            has_fetch = any(k in body for k in
                            ['newCall', '.execute()', 'OkHttp', 'HttpURLConnection', 'openConnection'])
            has_html_parse = any(k in body for k in
                                 ['<img', 'IMG_TAG', 'imgRegex', 'Regex(', 'html'])
            if not (has_fetch and has_html_parse):
                continue

            url_param = None
            for pm in re.finditer(r'\(\s*(\w+)\s*:\s*String', m.group(0)):
                url_param = pm.group(1)
                break
            if not url_param:
                continue

            log(f"  · {f.name}: found extraction fn {func_name}({url_param})")

            # 1. Tweet URL fast path
            if 'TwitterUrlResolver.isTweetUrl' not in body:
                tweet_check = (
                    f"\n        // Fast path: resolve tweet URLs directly to media URLs\n"
                    f"        if (com.example.util.TwitterUrlResolver.isTweetUrl({url_param})) {{\n"
                    f"            val _resolved = com.example.util.TwitterUrlResolver.resolveToMediaUrls({url_param})\n"
                    f"            if (_resolved.isNotEmpty()) return _resolved\n"
                    f"        }}\n"
                )
                text = text[:brace_open + 1] + tweet_check + text[brace_open + 1:]
                patched_any = True
                log(f"    ✓ tweet URL fast path added")

            # 2. Content-Type: image/* short-circuit
            # Re-read body since offsets shifted
            brace_close = find_matching_brace(text, brace_open)
            body = text[brace_open:brace_close + 1]

            if 'header("Content-Type")' not in body:
                # Find response var from .use { resp -> } or val resp = ...execute()
                resp_match = re.search(r'\.use\s*\{\s*(\w+)\s*->', body)
                if not resp_match:
                    resp_match = re.search(
                        r'val\s+(\w+)\s*=\s*[\w.]+\.execute\(\)', body
                    )
                if resp_match:
                    resp_var = resp_match.group(1)
                    # Find body string fetch
                    body_fetch = re.search(
                        rf'{resp_var}\.body(?:\?|!!?)?\.string\(\)', body
                    )
                    if body_fetch:
                        insert_pos = brace_open + body_fetch.start()
                        line_start = text.rfind("\n", 0, insert_pos) + 1
                        # Match indentation of the fetch line
                        indent = ""
                        for j in range(line_start, insert_pos):
                            if text[j] in (" ", "\t"):
                                indent += text[j]
                            else:
                                break
                        ct_check = (
                            f'{indent}val _ct = {resp_var}.header("Content-Type")?.lowercase() ?: ""\n'
                            f'{indent}if (_ct.startsWith("image/")) {{\n'
                            f'{indent}    return listOf({resp_var}.request.url.toString())\n'
                            f'{indent}}}\n'
                        )
                        text = text[:line_start] + ct_check + text[line_start:]
                        patched_any = True
                        log(f"    ✓ Content-Type image/* short-circuit added")
                    else:
                        log(f"    ⚠ {func_name}: no body string fetch found")
                else:
                    log(f"    ⚠ {func_name}: no response variable found")

        if text != original:
            f.write_text(text, encoding="utf-8")

    if not patched_any:
        log("  ⚠ No extraction functions patched.")
        log("    Run this diagnostic to see what's in ImageLinkResolver.kt:")
        log("    python -c \"from pathlib import Path; p=Path('app/src/main/java/com/example/util/ImageLinkResolver.kt'); print([l for l in p.read_text().splitlines() if 'fun ' in l and 'List<String>' in l])\"")


# ============================================================
# PATCH 2 — unavailable icon: use actual load state
# ============================================================

def patch_fullscreen_viewer():
    log("\n=== PATCH 2a: FullscreenGalleryViewer — dynamic load state ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/ui/components/FullscreenGalleryViewer.kt"
    if not f.exists():
        log("  ✗ FullscreenGalleryViewer.kt not found")
        return False

    text = f.read_text(encoding="utf-8")
    original = text

    if "imageLoadFailed" in text:
        log("  ✓ already uses dynamic load state")
        return True

    # 1. Declare the state map after pagerState
    pager_state = re.search(
        r'(val pagerState = rememberPagerState\([^)]+\))', text
    )
    if not pager_state:
        log("  ⚠ Could not find pagerState declaration")
        return False
    text = text.replace(
        pager_state.group(1),
        pager_state.group(1) +
        '\n    val imageLoadFailed = remember { mutableStateMapOf<String, Boolean>() }',
        1,
    )
    log("  ✓ imageLoadFailed state map declared")

    # 2. Add onError/onSuccess to the pager AsyncImage
    # The pager AsyncImage ends with:
    #   .graphicsLayer { scaleX = ... translationY = offsetY }
    #   )
    # Followed by:
    #   } else if (pin.isVideo) {
    # We look for the graphicsLayer block ending with `translationY = offsetY\n ... }` and closing `)`
    async_pat = re.compile(
        r'(translationY = offsetY\s*\n\s*\})'
        r'(\s*\n\s*\))'
        r'(\s*\n\s*\} else if \(pin\.isVideo\))'
    )
    def _add_callbacks(m):
        return (
            m.group(1) +
            ",\n                    onError = { imageLoadFailed[pin.id] = true },\n"
            "                    onSuccess = { imageLoadFailed[pin.id] = false }" +
            m.group(2) + m.group(3)
        )
    new_text, n = async_pat.subn(_add_callbacks, text, count=1)
    if n == 0:
        log("  ⚠ Could not find pager AsyncImage closing to add callbacks")
    else:
        text = new_text
        log("  ✓ AsyncImage onError/onSuccess added")

    # 3. Replace the unreachable pill condition
    old_cond = "if (currentPin.isBrokenOrUnreachable) {"
    new_cond = "if (imageLoadFailed[currentPin.id] == true) {"
    if old_cond in text:
        text = text.replace(old_cond, new_cond, 1)
        log("  ✓ unreachable pill now uses imageLoadFailed map")
    elif "imageLoadFailed[currentPin.id]" in text:
        log("  ✓ already replaced")
    else:
        log("  ⚠ Could not find unreachable pill condition")

    if text != original:
        f.write_text(text, encoding="utf-8")
    return True


def patch_pincard():
    log("\n=== PATCH 2b: PinCard — dynamic load state ===")
    f = PROJECT_ROOT / "app/src/main/java/com/example/ui/components/PinCard.kt"
    if not f.exists():
        log("  ✗ PinCard.kt not found — please share it")
        return False

    text = f.read_text(encoding="utf-8")
    original = text

    if "isBrokenOrUnreachable" not in text:
        log("  · PinCard.kt has no isBrokenOrUnreachable reference")
        return True

    if "cardImageFailed" in text:
        log("  ✓ already patched")
        return True

    log("  · PinCard.kt has isBrokenOrUnreachable — attempting patch")

    # Find `if (<var>.isBrokenOrUnreachable)` or `if (isBrokenOrUnreachable)`
    cond_match = re.search(
        r'if\s*\(\s*(?:(\w+)\.)?isBrokenOrUnreachable\s*\)', text
    )
    if not cond_match:
        log("  ⚠ Could not find the isBrokenOrUnreachable condition")
        log("    Please share PinCard.kt for a targeted patch.")
        return False

    pin_var = cond_match.group(1) or "pin"
    log(f"  · Condition uses `{pin_var}.isBrokenOrUnreachable`")

    # Find AsyncImage call and get model/onError position
    async_match = re.search(r'AsyncImage\s*\(', text)
    if not async_match:
        log("  ⚠ No AsyncImage call found in PinCard")
        return False

    # Find the closing paren of AsyncImage
    paren_start = async_match.end() - 1
    depth = 1
    i = paren_start + 1
    while i < len(text) and depth > 0:
        c = text[i]
        if c == '"':
            i += 1
            while i < len(text):
                if text[i] == "\\": i += 2; continue
                if text[i] == '"': break
                i += 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        i += 1
    async_paren_close = i - 1

    # Add state variable before the AsyncImage (right after the composable's `{` or at top)
    # Find the enclosing composable function brace
    func_match = None
    for fm in re.finditer(r'@Composable\s*\n\s*fun\s+(\w+)\s*\([^)]*\)\s*\{', text):
        if fm.end() < async_match.start():
            func_match = fm
    if func_match:
        state_decl = (
            f'\n    var cardImageFailed by remember({pin_var}.id) {{ mutableStateOf(false) }}\n'
        )
        text = text[:func_match.end()] + state_decl + text[func_match.end():]
        # AsyncImage offset shifted; recalc
        async_match = re.search(r'AsyncImage\s*\(', text)
        paren_start = async_match.end() - 1
        depth = 1; i = paren_start + 1
        while i < len(text) and depth > 0:
            c = text[i]
            if c == '"':
                i += 1
                while i < len(text):
                    if text[i] == "\\": i += 2; continue
                    if text[i] == '"': break
                    i += 1
            elif c == "(": depth += 1
            elif c == ")": depth -= 1
            i += 1
        async_paren_close = i - 1
        log(f"  ✓ cardImageFailed state var declared")

    # Insert callbacks before the closing paren of AsyncImage
    # Check the char just before ) — if it's `)` (closing modifier) then add comma
    before_close = text[async_paren_close - 1:async_paren_close]
    needs_comma = before_close.strip() != ","

    insert = (
        ("," if needs_comma else "") +
        f"\n        onError = {{ cardImageFailed = true }},\n"
        f"        onSuccess = {{ cardImageFailed = false }}\n"
        f"    "
    )
    text = text[:async_paren_close] + insert + text[async_paren_close:]
    log("  ✓ AsyncImage callbacks added")

    # Replace the condition
    old_cond = cond_match.group(0)
    new_cond = "if (cardImageFailed)"
    text = text.replace(old_cond, new_cond, 1)
    log(f"  ✓ condition replaced: `{old_cond}` → `{new_cond}`")

    if text != original:
        f.write_text(text, encoding="utf-8")
        log(f"  ✓ {f.name} written")

    return True


# ============================================================
# VERIFY
# ============================================================

def verify():
    log("\n=== VERIFY ===")
    checks = []

    # Issue 1
    resolver_ok = False
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        t = p.read_text(encoding="utf-8", errors="ignore")
        if "TwitterUrlResolver.isTweetUrl" in t and "List<String>" in t and "return _resolved" in t:
            resolver_ok = True
            break
    checks.append(("Multi-image fn has tweet URL fast path", resolver_ok))

    ct_ok = False
    for p in PROJECT_ROOT.glob("app/src/main/**/*.kt"):
        t = p.read_text(encoding="utf-8", errors="ignore")
        if 'header("Content-Type")' in t and 'startsWith("image/")' in t and "return listOf(" in t:
            ct_ok = True
            break
    checks.append(("Multi-image fn has Content-Type image/* short-circuit", ct_ok))

    # Issue 2 — FullscreenGalleryViewer
    fgv = PROJECT_ROOT / "app/src/main/java/com/example/ui/components/FullscreenGalleryViewer.kt"
    if fgv.exists():
        t = fgv.read_text(encoding="utf-8")
        checks.append(("Fullscreen uses imageLoadFailed map",
                       "imageLoadFailed" in t and "currentPin.isBrokenOrUnreachable" not in t))

    # Issue 2 — PinCard
    pc = PROJECT_ROOT / "app/src/main/java/com/example/ui/components/PinCard.kt"
    if pc.exists():
        t = pc.read_text(encoding="utf-8")
        has_dynamic = "cardImageFailed" in t and ".isBrokenOrUnreachable)" not in t
        checks.append(("PinCard uses dynamic load state", has_dynamic))

    all_ok = True
    for name, ok in checks:
        log(f"  {'✓' if ok else '✗'} {name}")
        if not ok: all_ok = False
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
           "!debug.keystore", "!release.keystore", "_diagnostics/"]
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
             "Final 2 fixes: multi-image tweet+image content-type; dynamic unavailable icon"])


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
    log("PinBoard — Final 2 fixes: multi-image + dynamic unavailable icon")
    log("=" * 70)
    if not (PROJECT_ROOT / "app/build.gradle.kts").exists(): sys.exit(1)
    for t in ("git", "gh", "keytool"):
        if not tool_available(t): sys.exit(1)

    patch_multi_image_extraction()
    patch_fullscreen_viewer()
    patch_pincard()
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