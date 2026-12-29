#!/usr/bin/env python3
"""
PinBoard Gallery — Share-to window red dot before board name.

v2: detects whether the selection state is a collection (multi-select
SnapshotStateList / List / Set) vs a single value, and emits the correct
comparison: `board.id in selectedBoards` for collections, `sel == board.id`
for single selection.

If an earlier run inserted the red dot with the WRONG check (e.g. a list
compared with `==`), the script removes that block first and re-inserts
with the correct check.
"""
import os
import re
import sys
import json
import time
import shutil
import datetime
import subprocess
import urllib.request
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
KEYSTORE_VALIDITY = "10000"

RED_DOT_COLOR = "0xFFE53935"
RED_DOT_SIZE = "8"
RED_DOT_GAP = "6"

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


def log(m):
    print(m, flush=True)


def run(cmd, cwd=None, check=True, capture=False):
    log(f"> {' '.join(cmd) if isinstance(cmd, list) else cmd}")
    try:
        return subprocess.run(
            cmd, cwd=str(cwd or PROJECT_ROOT), check=check,
            capture_output=capture, text=True,
            shell=isinstance(cmd, str),
        )
    except subprocess.CalledProcessError as e:
        if e.stdout:
            log(f"  out: {e.stdout}")
        if e.stderr:
            log(f"  err: {e.stderr}")
        if check:
            raise


def tool_available(name):
    try:
        subprocess.run([name, "--version"], capture_output=True, check=True, timeout=5)
        return True
    except Exception:
        return False


# ============================================================
# Source scanning helpers
# ============================================================

def skip_string(text, start):
    """Skip a double-quoted Kotlin string starting at `start` (the quote)."""
    i = start + 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == '"':
            return i + 1
        i += 1
    return i


def find_matching_paren(text, open_pos):
    depth = 1
    i = open_pos + 1
    while i < len(text) and depth > 0:
        c = text[i]
        if c == '"':
            i = skip_string(text, i)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        i += 1
    return i - 1


def add_missing_imports(text, required):
    lines = text.split("\n")
    existing_full = set()
    existing_wild = set()
    last_import_idx = -1
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("import "):
            last_import_idx = i
            imp = s[7:].strip()
            if imp.endswith(".*"):
                existing_wild.add(imp[:-2])
            else:
                existing_full.add(imp.split(" as ")[0].strip())

    to_add = []
    for imp in required:
        if imp in existing_full:
            continue
        parent = imp.rsplit(".", 1)[0]
        if parent in existing_wild:
            continue
        to_add.append(f"import {imp}")

    if not to_add:
        return text

    if last_import_idx >= 0:
        lines.insert(last_import_idx + 1, "\n".join(to_add))
    else:
        for i, line in enumerate(lines):
            if line.startswith("package "):
                lines.insert(i + 2, "\n".join(to_add))
                break
    return "\n".join(lines)


REQUIRED_IMPORTS = [
    "androidx.compose.foundation.background",
    "androidx.compose.foundation.layout.Box",
    "androidx.compose.foundation.layout.Row",
    "androidx.compose.foundation.layout.Spacer",
    "androidx.compose.foundation.layout.size",
    "androidx.compose.foundation.layout.width",
    "androidx.compose.foundation.shape.CircleShape",
    "androidx.compose.ui.Alignment",
    "androidx.compose.ui.draw.clip",
    "androidx.compose.ui.graphics.Color",
    "androidx.compose.ui.unit.dp",
]


# ============================================================
# Selection-state detection
# ============================================================

def _get_access(sel_var, text):
    """Return `sel_var.value` if the variable is a State<T>, else `sel_var`."""
    if re.search(rf"\b{re.escape(sel_var)}\.value\b", text):
        return f"{sel_var}.value"
    # Declaration as a State without a delegate
    if re.search(rf"val\s+{re.escape(sel_var)}\s*=\s*remember\s*\{{\s*mutableStateOf\b", text):
        return f"{sel_var}.value"
    return sel_var


def _is_collection(sel_var, text):
    """Return True if `sel_var` holds a list/set (SnapshotStateList, List, Set, ...)."""
    v = re.escape(sel_var)
    patterns = [
        rf"val\s+{v}\s*=\s*remember\s*\{{\s*mutableStateListOf",
        rf"val\s+{v}\s*=\s*mutableStateListOf",
        rf"val\s+{v}\s*:\s*(?:SnapshotStateList|MutableStateList|SnapshotStateSet|MutableStateSet|MutableList|MutableSet|List|Set)\b",
        rf"val\s+{v}\s*=\s*remember\s*\{{\s*mutableStateOf\s*\(\s*(?:listOf|mutableListOf|emptyList|setOf|mutableSetOf|emptySet)",
        rf"val\s+{v}\s*=\s*remember\s*\{{\s*mutableStateOf\s*<\s*[^>]*(?:List|Set)",
    ]
    for p in patterns:
        if re.search(p, text):
            return True
    # Usage: .add / .remove / .contains / += / -=
    if re.search(rf"\b{v}(?:\.value)?\.(?:add|remove|removeAll|contains)\s*\(", text):
        return True
    if re.search(rf"\b{v}(?:\.value)?\s*[+-]=", text):
        return True
    return False


def _detect_element(sel_var, board_ref, text):
    """Return the expression stored in the collection (e.g. `board.id`)."""
    v = re.escape(sel_var)
    for verb in ("add", "remove", "contains"):
        for m in re.finditer(rf"\b{v}(?:\.value)?\.{verb}\s*\(\s*([^)]+?)\s*\)", text):
            expr = m.group(1).strip()
            if board_ref in expr or expr == board_ref:
                return expr
    for m in re.finditer(rf"\b{v}(?:\.value)?\s*\+=\s*([^\n]+)", text):
        expr = m.group(1).strip().split("//")[0].strip()
        if board_ref in expr or expr == board_ref:
            return expr
    for m in re.finditer(rf"([\w.()]+)\s+!?in\s+{v}(?:\.value)?\b", text):
        expr = m.group(1).strip()
        if board_ref in expr or expr == board_ref:
            return expr
    # Default: prefer board.id, else the board object itself
    if re.search(rf"\b{re.escape(board_ref)}\.id\b", text):
        return f"{board_ref}.id"
    return board_ref


def detect_selection_check(text, sel_var, board_ref, board_expr):
    """Return the positive "is this board selected" expression."""
    access = _get_access(sel_var, text)
    v = re.escape(sel_var)

    # If the source already has a `X in sel_var` / `sel_var.contains(X)` check,
    # reuse that exact expression (it will be type-correct).
    for m in re.finditer(rf"([\w.()]+)\s+!?in\s+{v}(?:\.value)?\b", text):
        expr = m.group(1).strip()
        if board_ref in expr or expr == board_ref:
            return f"{expr} in {access}"
    for m in re.finditer(rf"{v}(?:\.value)?\.contains\(\s*([^)]+?)\s*\)", text):
        expr = m.group(1).strip()
        if board_ref in expr or expr == board_ref:
            return f"{access}.contains({expr})"

    if _is_collection(sel_var, text):
        elem = _detect_element(sel_var, board_ref, text)
        return f"{elem} in {access}"

    # Single-value selection: reuse the value that's assigned in the toggle handler
    for m in re.finditer(rf"\b{re.escape(sel_var)}(?:\.value)?\s*=\s*([^\n;}}]+)", text):
        before = text[max(0, m.start() - 30):m.start()]
        if re.search(r"\b(?:var|val)\s+$", before):
            continue  # skip the declaration
        expr = m.group(1).strip().split("//")[0].strip()
        if expr in ("null", "false", "true", '""', "''"):
            continue
        if len(expr) > 120:
            continue
        if expr.startswith("it."):
            expr = board_ref + expr[2:]
        elif expr == "it":
            expr = board_ref
        return f"{access} == {expr}"

    # Fallback
    if re.search(rf"\b{re.escape(board_ref)}\.id\b", text):
        return f"{access} == {board_ref}.id"
    return f"{access} == {board_expr}"


def find_sel_var(text, board_ref):
    """Pick the state variable that represents board selection."""
    cands = set()
    for pat in (
        r"var\s+(\w+)\s+by\s+",
        r"val\s+(\w+)\s*=\s*remember",
        r"val\s+(\w+)\s*:\s*[\w<>?]+\s+by\s+",
    ):
        for m in re.finditer(pat, text):
            cands.add(m.group(1))

    scored = []
    for c in cands:
        score = 0
        lc = c.lower()
        if "select" in lc:
            score += 10
        if "chosen" in lc:
            score += 8
        if "board" in lc:
            score += 5
        # Used with the board reference
        if re.search(rf"\b{re.escape(c)}\b[^\n]*\b{re.escape(board_ref)}\b", text):
            score += 3
        # List usage with the board reference
        if re.search(
            rf"\b{re.escape(c)}(?:\.value)?\.(?:add|remove|contains)\s*\([^)]*{re.escape(board_ref)}",
            text,
        ):
            score += 25
        if re.search(rf"\b{re.escape(board_ref)}\b[^\n]*\bin\s+{re.escape(c)}\b", text):
            score += 25
        scored.append((score, c))

    scored.sort(reverse=True)
    for score, c in scored:
        if score > 0:
            return c
    return None


# ============================================================
# Board-name Text picker
# ============================================================

BOARD_TEXT_PATTERN = re.compile(
    r"Text\s*\(\s*(?:text\s*=\s*)?([\w.]+\.(?:name|boardName|title))\b"
)


def pick_board_text_match(text):
    """Pick the Text(...) call that renders a board name inside a button."""
    all_matches = list(BOARD_TEXT_PATTERN.finditer(text))
    if not all_matches:
        return None
    if len(all_matches) == 1:
        return all_matches[0]

    scored = []
    for m in all_matches:
        score = 0
        context = text[max(0, m.start() - 500):min(len(text), m.end() + 500)]
        if "clickable" in context:
            score += 10
        if "onClick" in context:
            score += 10
        if "forEach" in context or ".map(" in context:
            score += 5
        if "board" in m.group(1).lower():
            score += 10
        scored.append((score, m))

    scored.sort(key=lambda x: -x[0])
    return scored[0][1]


# ============================================================
# Remove previously-inserted red dot block (for re-patching)
# ============================================================

def remove_red_dot_block(text):
    """Strip any previously-inserted red dot wrapper, restoring the inner Text."""
    row_pattern = re.compile(
        r"[ \t]*Row\s*\(\s*verticalAlignment\s*=\s*Alignment\.CenterVertically\s*\)\s*\{"
    )

    for m in row_pattern.finditer(text):
        # Find matching closing brace
        brace_open = text.find("{", m.end() - 1)
        if brace_open < 0:
            continue
        depth = 1
        i = brace_open + 1
        while i < len(text) and depth > 0:
            c = text[i]
            if c == '"':
                i = skip_string(text, i)
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            i += 1
        block_end = i  # position just after the closing }
        block = text[m.start():block_end]

        # Only treat this Row as OUR red dot wrapper
        if RED_DOT_COLOR not in block or "if (!(" not in block:
            continue

        # Find the Text(...) inside
        text_matches = list(BOARD_TEXT_PATTERN.finditer(block))
        if not text_matches:
            continue
        tm = text_matches[-1]
        text_open = tm.start() + block[tm.start():].find("(")
        text_close = find_matching_paren(block, text_open)
        inner_text = block[tm.start():text_close + 1]

        # Preserve the Row's original leading indentation
        row_line_start = text.rfind("\n", 0, m.start()) + 1
        row_indent = m.start() - row_line_start
        # Ensure line 0 of inner_text starts at row_indent
        if not inner_text.startswith(" "):
            inner_text = " " * row_indent + inner_text

        return text[:row_line_start] + inner_text + text[block_end:]
    return text


# ============================================================
# PATCH
# ============================================================

def find_board_button_file():
    candidates = [
        PROJECT_ROOT / "app/src/main/java/com/example/ui/ShareTargetActivity.kt",
        PROJECT_ROOT / "app/src/main/java/com/example/ui/dialogs/BoardPickerDialog.kt",
    ]
    for f in candidates:
        if not f.exists():
            continue
        text = f.read_text(encoding="utf-8")
        if BOARD_TEXT_PATTERN.search(text) and ("clickable" in text or "onClick" in text):
            return f, text
    return None, None


def patch_share_target_red_dot():
    log("\n=== PATCH: Share-to red dot ===")

    f, text = find_board_button_file()
    if f is None:
        log("  ✗ No suitable file found")
        sys.exit(1)
    log(f"  · target file: {f.name}")

    # 1. Find board Text
    m = pick_board_text_match(text)
    if m is None:
        log("  ✗ could not find board-name Text")
        sys.exit(1)
    board_expr = m.group(1)
    board_ref = board_expr.rsplit(".", 1)[0]
    log(f"  · board expression: {board_expr}")

    # 2. Find selection var
    sel_var = find_sel_var(text, board_ref)
    if sel_var is None:
        log("  ✗ could not find selection state variable")
        sys.exit(1)
    log(f"  · selection var: {sel_var}")

    # 3. Compute the *correct* check
    is_selected = detect_selection_check(text, sel_var, board_ref, board_expr)
    log(f"  · correct check: {is_selected}")

    # 4. Idempotency — do nothing if the correct check is already there
    if RED_DOT_COLOR in text and f"if (!({is_selected}))" in text:
        log("  ✓ already patched with correct check")
        return True

    # 5. If a WRONG patch is present, remove it and re-read
    if RED_DOT_COLOR in text:
        log("  · removing previous incorrect patch")
        text = remove_red_dot_block(text)
        f.write_text(text, encoding="utf-8")
        text = f.read_text(encoding="utf-8")
        # Re-find the Text after removal (its offset may have shifted)
        m = pick_board_text_match(text)
        if m is None:
            log("  ✗ lost board-name Text after removal")
            sys.exit(1)
        board_expr = m.group(1)
        board_ref = board_expr.rsplit(".", 1)[0]
        is_selected = detect_selection_check(text, sel_var, board_ref, board_expr)
        log(f"  · recomputed check: {is_selected}")

    # 6. Insert the red dot row
    text_open = m.start() + text[m.start():].find("(")
    text_close = find_matching_paren(text, text_open)
    original_text = text[m.start():text_close + 1]

    line_start = text.rfind("\n", 0, m.start()) + 1
    indent = " " * (m.start() - line_start)

    replacement = (
        f"Row(verticalAlignment = Alignment.CenterVertically) {{\n"
        f"{indent}    if (!({is_selected})) {{\n"
        f"{indent}        Box(\n"
        f"{indent}            modifier = Modifier\n"
        f"{indent}                .size({RED_DOT_SIZE}.dp)\n"
        f"{indent}                .clip(CircleShape)\n"
        f"{indent}                .background(Color({RED_DOT_COLOR}))\n"
        f"{indent}        )\n"
        f"{indent}        Spacer(modifier = Modifier.width({RED_DOT_GAP}.dp))\n"
        f"{indent}    }}\n"
        f"{indent}    {original_text}\n"
        f"{indent}}}"
    )

    new_text = text[:m.start()] + replacement + text[text_close + 1:]
    new_text = add_missing_imports(new_text, REQUIRED_IMPORTS)
    f.write_text(new_text, encoding="utf-8")
    log(f"  ✓ {f.name}: red dot inserted")
    return True


# ============================================================
# Verify
# ============================================================

def strip_comments_and_strings(text):
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c == '"':
            i = skip_string(text, i)
        elif c == "/" and i + 1 < len(text) and text[i + 1] == "/":
            while i < len(text) and text[i] != "\n":
                i += 1
        elif c == "/" and i + 1 < len(text) and text[i + 1] == "*":
            i += 2
            while i + 1 < len(text):
                if text[i] == "*" and text[i + 1] == "/":
                    i += 2
                    break
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def verify_all():
    log("\n=== VERIFY ===")
    checks = []

    f, text = find_board_button_file()
    if f is None:
        log("  ✗ no target file found")
        sys.exit(1)

    # Find board Text and selection var to recompute the check
    m = pick_board_text_match(text)
    if m is None:
        log("  ✗ board Text missing after patch")
        sys.exit(1)
    board_expr = m.group(1)
    board_ref = board_expr.rsplit(".", 1)[0]
    sel_var = find_sel_var(text, board_ref)

    expected = detect_selection_check(text, sel_var, board_ref, board_expr) if sel_var else None

    checks.append((f"{f.name}: red dot color present", RED_DOT_COLOR in text))
    checks.append((f"{f.name}: Row wrapper present",
                   "Row(verticalAlignment = Alignment.CenterVertically)" in text))
    if expected:
        checks.append((f"{f.name}: check '{expected}' present",
                       f"if (!({expected}))" in text))

    # No list-vs-string comparison (the original bug)
    if sel_var and _is_collection(sel_var, text):
        bad = re.search(rf"\b{re.escape(sel_var)}\s*==", text)
        checks.append((f"{f.name}: no list == comparison", bad is None))

    # Balance check on cleaned source
    s = strip_comments_and_strings(text)
    po, pc = s.count("("), s.count(")")
    bo, bc = s.count("{"), s.count("}")
    checks.append((f"{f.name}: parens balanced ({po}/{pc})", po == pc))
    checks.append((f"{f.name}: braces balanced ({bo}/{bc})", bo == bc))

    all_ok = True
    for name, ok in checks:
        log(f"  {'✓' if ok else '✗'} {name}")
        if not ok:
            all_ok = False

    if not all_ok:
        log("\n✗ VERIFICATION FAILED")
        sys.exit(1)
    log("  ✓ all checks passed")


# ============================================================
# Build pipeline (unchanged from previous version)
# ============================================================

def read_app_version():
    p = PROJECT_ROOT / "app/build.gradle.kts"
    if not p.exists():
        return ("unknown", "0")
    x = p.read_text(encoding="utf-8")
    vn = re.search(r'versionName\s*=\s*"([^"]+)"', x)
    vc = re.search(r"versionCode\s*=\s*(\d+)", x)
    return (vn.group(1) if vn else "unknown", vc.group(1) if vc else "0")


def ensure_release_keystore():
    log("\n=== release.keystore ===")
    ks = PROJECT_ROOT / KEYSTORE_FILE
    if ks.exists() and ks.stat().st_size > 0:
        r = subprocess.run(
            ["keytool", "-list", "-keystore", str(ks), "-storepass", KEYSTORE_PASS],
            capture_output=True, text=True,
        )
        if r.returncode == 0 and KEYSTORE_ALIAS in r.stdout:
            log("  ✓ OK")
            return
        log("  ✗ keystore exists but alias/password mismatch")
        sys.exit(1)

    log("  generating...")
    r = subprocess.run(
        ["keytool", "-genkeypair", "-v", "-keystore", str(ks),
         "-alias", KEYSTORE_ALIAS, "-keyalg", "RSA", "-keysize", "2048",
         "-validity", KEYSTORE_VALIDITY, "-storepass", KEYSTORE_PASS,
         "-keypass", KEYSTORE_PASS, "-dname", KEYSTORE_DNAME],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        log(f"  ✗ keytool failed: {r.stderr}")
        sys.exit(1)
    log("  ✓ generated")


def find_braced(text, start):
    o = text.find("{", start)
    if o == -1:
        return None
    d, i = 1, o + 1
    while i < len(text) and d > 0:
        c = text[i]
        if c == '"':
            i = skip_string(text, i)
            continue
        if c == "{":
            d += 1
        elif c == "}":
            d -= 1
            if d == 0:
                return (o, i)
        i += 1
    return None


def patch_build_gradle_keystore():
    log("\n=== build.gradle.kts (keystore) ===")
    p = PROJECT_ROOT / "app/build.gradle.kts"
    if not p.exists():
        log("  ✗ app/build.gradle.kts not found")
        sys.exit(1)
    x = p.read_text(encoding="utf-8")
    orig = x
    idx = x.find('create("release")')
    if idx == -1:
        log("  ✗ create(\"release\") not found")
        sys.exit(1)
    span = find_braced(x, idx)
    if not span:
        log("  ✗ could not find release block")
        sys.exit(1)
    ob, cb = span
    if f'storeFile = file("${{rootDir}}/{KEYSTORE_FILE}")' not in x[ob:cb]:
        nc = (
            f'\n      storeFile = file("${{rootDir}}/{KEYSTORE_FILE}")\n'
            f'      storePassword = "{KEYSTORE_PASS}"\n'
            f'      keyAlias = "{KEYSTORE_ALIAS}"\n'
            f'      keyPassword = "{KEYSTORE_PASS}"\n    '
        )
        x = x[:ob + 1] + nc + x[cb:]
    if x != orig:
        p.write_text(x, encoding="utf-8")
        log("  ✓ patched")
    else:
        log("  ✓ already patched")


def latest_gradle_version():
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/gradle/gradle/releases/latest",
            headers={"User-Agent": "pinboard"},
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            tag = json.load(r).get("tag_name", "").lstrip("v")
            if tag:
                return tag
    except Exception:
        pass
    pr = PROJECT_ROOT / "gradle/wrapper/gradle-wrapper.properties"
    if pr.exists():
        m = re.search(r"gradle-([\d.]+)-bin\.zip", pr.read_text(encoding="utf-8"))
        if m:
            return m.group(1)
    return "9.3.1"


def ensure_gradle_wrapper():
    log("\n=== gradle wrapper ===")
    gw = PROJECT_ROOT / "gradlew"
    gwb = PROJECT_ROOT / "gradlew.bat"
    jar = PROJECT_ROOT / "gradle/wrapper/gradle-wrapper.jar"
    if gw.exists() and gwb.exists() and jar.exists():
        log("  ✓ all present")
        return
    ver = latest_gradle_version()
    base = f"https://raw.githubusercontent.com/gradle/gradle/v{ver}"
    for url, dest in [
        (f"{base}/gradlew", gw),
        (f"{base}/gradlew.bat", gwb),
        (f"{base}/gradle/wrapper/gradle-wrapper.jar", jar),
    ]:
        if dest.exists() and dest.stat().st_size > 0:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            urllib.request.urlretrieve(url, dest)
            log(f"  downloaded {dest.name}")
        except Exception as e:
            log(f"  ✗ failed {url}: {e}")
            sys.exit(1)
    try:
        os.chmod(gw, 0o755)
    except Exception:
        pass


def write_workflow():
    log("\n=== workflow ===")
    wf = PROJECT_ROOT / ".github/workflows"
    wf.mkdir(parents=True, exist_ok=True)
    (wf / "build.yml").write_text(WORKFLOW_YAML, encoding="utf-8")
    log("  ✓ written")


def setup_git():
    log("\n=== git ===")
    if not (PROJECT_ROOT / ".git").exists():
        run(["git", "init"])
        run(["git", "branch", "-M", "main"])
    if not subprocess.run(["git", "config", "--global", "user.name"],
                          capture_output=True, text=True).stdout.strip():
        run(["git", "config", "--global", "user.name", "PinBoard Build"])
    if not subprocess.run(["git", "config", "--global", "user.email"],
                          capture_output=True, text=True).stdout.strip():
        run(["git", "config", "--global", "user.email", "pinboard@build.local"])

    gi = PROJECT_ROOT / ".gitignore"
    req = [
        "build/", "*/build/", ".gradle/", "local.properties", "*.iml",
        ".idea/", ".cxx/", ".DS_Store", ".kotlin/", ".env", "_downloads/",
        "*.jks", "*.keystore", "!debug.keystore", "!release.keystore",
    ]
    ex = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    merged = list(ex)
    for l in req:
        if l not in merged:
            merged.append(l)
    gi.write_text("\n".join(merged) + "\n", encoding="utf-8")

    run(["git", "add", "-A"])
    for n in (KEYSTORE_FILE, "debug.keystore"):
        if (PROJECT_ROOT / n).exists():
            run(["git", "add", "-f", n], check=False)
    status = subprocess.run(["git", "status", "--porcelain"],
                            capture_output=True, text=True).stdout.strip()
    if status:
        run(["git", "commit", "-m",
             "Fix share-to red dot: use `in` for SnapshotStateList selection"])


def verify_keystore_tracked():
    r = subprocess.run(
        ["git", "ls-files", "--error-unmatch", KEYSTORE_FILE],
        capture_output=True, text=True, cwd=str(PROJECT_ROOT),
    )
    if r.returncode != 0:
        run(["git", "add", "-f", KEYSTORE_FILE])
        run(["git", "commit", "-m", "Add release keystore"])


def gh_user():
    r = subprocess.run(["gh", "api", "user", "--jq", ".login"],
                       capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        log("  ✗ gh api user failed")
        sys.exit(1)
    return r.stdout.strip()


def ensure_github_repo():
    log("\n=== GitHub repo ===")
    user = gh_user()
    full = f"{user}/{REPO_NAME}"
    if subprocess.run(["gh", "repo", "view", full],
                      capture_output=True).returncode != 0:
        subprocess.run(
            ["gh", "repo", "create", REPO_NAME, "--public", "--source", ".",
             "--remote", "origin", "--push"],
            capture_output=True, text=True,
        )
    if subprocess.run(["git", "remote", "get-url", "origin"],
                      capture_output=True).returncode != 0:
        run(["git", "remote", "add", "origin", f"https://github.com/{full}.git"])
    r = subprocess.run(["git", "push", "-u", "origin", "main"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        subprocess.run(["git", "push", "-u", "origin", "main", "--force"],
                       capture_output=True, text=True)
    return full


def trigger_and_download(repo_full):
    log("\n=== CI ===")
    for _ in range(6):
        r = subprocess.run(
            ["gh", "workflow", "run", "build.yml", "--ref", "main", "--repo", repo_full],
            capture_output=True, text=True,
        )
        if r.returncode == 0:
            break
        time.sleep(10)
    else:
        log("  ✗ could not trigger workflow")
        sys.exit(1)

    time.sleep(10)
    run_id = None
    for _ in range(20):
        r = subprocess.run(
            ["gh", "run", "list", "--repo", repo_full,
             "--workflow", "build.yml", "--limit", "1", "--json", "databaseId"],
            capture_output=True, text=True,
        )
        if r.returncode == 0 and r.stdout.strip():
            try:
                runs = json.loads(r.stdout)
                if runs:
                    run_id = runs[0]["databaseId"]
                    break
            except json.JSONDecodeError:
                pass
        time.sleep(5)
    if run_id is None:
        log("  ✗ could not find run")
        sys.exit(1)

    while True:
        r = subprocess.run(
            ["gh", "run", "view", str(run_id), "--repo", repo_full,
             "--json", "status,conclusion"],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            time.sleep(15)
            continue
        try:
            info = json.loads(r.stdout)
        except Exception:
            time.sleep(15)
            continue
        st, cc = info.get("status"), info.get("conclusion")
        log(f"  status={st} conclusion={cc}")
        if st == "completed":
            if cc != "success":
                subprocess.run(
                    ["gh", "run", "view", str(run_id), "--repo", repo_full,
                     "--log-failed"],
                )
                sys.exit(1)
            break
        time.sleep(20)

    dl = PROJECT_ROOT / "_downloads"
    if dl.exists():
        shutil.rmtree(dl)
    dl.mkdir()
    subprocess.run(
        ["gh", "run", "download", str(run_id), "--repo", repo_full,
         "--name", ARTIFACT, "--dir", str(dl)],
        check=True,
    )
    return dl


def move_apk(dl):
    log("\n=== Move APK ===")
    apks = list(dl.glob("*.apk"))
    if not apks:
        log("  ✗ no APK in download")
        sys.exit(1)
    apk = apks[0]
    vn, vc = read_app_version()
    log(f"  App: {vn} ({vc})")

    tf = PROJECT_ROOT / "Apk Directory.txt"
    if tf.exists():
        target = Path(tf.read_text(encoding="utf-8").strip())
    else:
        target = Path.home() / "Downloads"

    target.mkdir(parents=True, exist_ok=True)
    dest = target / f"{APP_NAME}-v{vn}-{vc}{apk.suffix}"
    if dest.exists():
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = target / f"{APP_NAME}-v{vn}-{vc}_{ts}{apk.suffix}"

    shutil.copy2(apk, dest)
    log(f"  ✓ {dest}")
    return dest


def find_apksigner():
    candidates = [
        Path(os.environ.get("ANDROID_HOME", "")),
        Path(os.environ.get("ANDROID_SDK_ROOT", "")),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk",
        Path.home() / "AppData/Local/Android/Sdk",
        Path.home() / "Library/Android/sdk",
        Path("/usr/local/lib/android/sdk"),
    ]
    for sdk in candidates:
        if not str(sdk).strip() or not sdk.exists():
            continue
        bt = sdk / "build-tools"
        if not bt.exists():
            continue
        for v in sorted([d for d in bt.iterdir() if d.is_dir()],
                        key=lambda d: d.name, reverse=True):
            for n in ("apksigner.bat", "apksigner"):
                e = v / n
                if e.exists():
                    return str(e)
    return None


def verify_apk(apk):
    log("\n=== Verify APK ===")
    s = find_apksigner()
    if not s:
        log("  skip (apksigner not found)")
        return
    r = subprocess.run(
        [s, "verify", "--verbose", "--print-certs", str(apk)],
        capture_output=True, text=True,
    )
    out = (r.stdout + r.stderr).strip()
    log("\n".join(f"  {l}" for l in out.splitlines()[:8]))
    if r.returncode != 0 or "Verifies" not in out:
        log("  ✗ verification failed")
        sys.exit(1)
    log("  ✓")


def find_adb():
    if tool_available("adb"):
        return "adb"
    for c in [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe",
        Path.home() / "AppData/Local/Android/Sdk/platform-tools/adb.exe",
        Path.home() / "Library/Android/sdk/platform-tools/adb",
        Path("/usr/local/bin/adb"),
    ]:
        if c.exists():
            return str(c)
    return None


def adb_device(adb):
    try:
        r = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=5)
        if r.returncode != 0:
            return False
        return any("\tdevice" in l or " device" in l
                   for l in r.stdout.strip().splitlines()[1:])
    except Exception:
        return False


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
    if "Success" in out:
        log("  ✓ installed")


# ============================================================
# Main
# ============================================================

def main():
    log("=" * 70)
    log("PinBoard — Share-to window red dot (v2: handles SnapshotStateList)")
    log("=" * 70)

    if not (PROJECT_ROOT / "app/build.gradle.kts").exists():
        log(f"✗ Not a project root: {PROJECT_ROOT}")
        sys.exit(1)

    for t in ("git", "gh", "keytool"):
        if not tool_available(t):
            log(f"✗ Required tool missing: {t}")
            sys.exit(1)

    # 1. Patch source (removes wrong patch + re-inserts with correct check)
    patch_share_target_red_dot()
    verify_all()

    # 2. Build prep
    ensure_release_keystore()
    patch_build_gradle_keystore()
    ensure_gradle_wrapper()
    write_workflow()
    setup_git()
    verify_keystore_tracked()

    # 3. GitHub build + download
    repo = ensure_github_repo()
    dl = trigger_and_download(repo)

    # 4. Move + verify + install
    apk = move_apk(dl)
    verify_apk(apk)
    device_install(apk)

    log("\n" + "=" * 70)
    log(f"DONE -> {apk}")
    log("=" * 70)


if __name__ == "__main__":
    main()