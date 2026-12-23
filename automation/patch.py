#!/usr/bin/env python3
"""Remove Ever Dialer's automatic donation and Telegram subscription screens.

Only MainActivity.kt is changed. Build settings, signing, versions, updater URLs,
manual donation links and the reusable dialog components remain upstream code.
Recognized promotional sections are from v16.0.0, v17.0.0 and upstream main on 2026-12-14.
If upstream changes their logic, fail before writing anything for manual review.
"""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import tempfile
import textwrap


MAIN_ACTIVITY = Path(
    "app/src/main/java/com/coolappstore/everdialer/by/svhp/MainActivity.kt"
)

# Hashes cover complete section bodies, ignoring indentation, empty lines and
# whole-line comments. They deliberately do not allow unknown new behavior to
# be discarded just because the surrounding section title still matches.
KNOWN_SECTIONS = {
    "launch": {
        "73bc5e4b9b1ba9e36f36e21d0e7f6c87a48e01d22c0ec217b3bef9e11916df4b",
        "77e418ea25a544578572b95911b5b7c5bf0297db107493643f853780123b5c7b",
        "0a6166ffad39fe2f12841d35144eef4484172661b84ca49bb4c84f9bb8b0dcc4",
    },
    "schedule": {
        "f65c1149005057cb36cb4eedf3b74ed39a68a5cd15ddb33d5467d5a23900b956",
        "f216d3439bbc46a3ce67f737bf41d7fba57e2b415a0bcbddabdca105a7a6b01a",
        "f546e8069489b81fcc5be90be4958cdebf2d044318ba807eb921a9253a289132",
    },
    "render": {
        "5cc479aca4bbfb29353f395e29c1857a6fc6b24c5c7a0bc1c7940727c0fd69e6",
        "7af60654b9463fabca1cfb309bc43e36a121b5a39d0ddf84c3fc099e13fe643a",
    },
}


class PatchError(RuntimeError):
    """The upstream source needs review before this patch can be applied."""


def at_indent(code: str, indent: str) -> str:
    return textwrap.indent(textwrap.dedent(code).strip(), indent) + "\n\n"


def marker(text: str, title: str) -> re.Match[str]:
    matches = list(re.finditer(
        r"^[ \t]*//[^\n]*" + re.escape(title) + r"[^\n]*\n", text, re.MULTILINE
    ))
    if len(matches) != 1:
        raise PatchError(f"Expected one section {title!r}, found {len(matches)}")
    return matches[0]


def checked_section(text: str, start: int, end: int, name: str) -> None:
    if end <= start:
        raise PatchError(f"Unexpected section order: {name}")
    normalized = "\n".join(
        line.strip() for line in text[start:end].splitlines()
        if line.strip() and not line.lstrip().startswith("//")
    )
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    if digest not in KNOWN_SECTIONS[name]:
        raise PatchError(
            f"Upstream {name!r} section changed ({digest}); review it before publishing"
        )


def patch_text(text: str) -> str:
    launch = marker(text, "First Launch / Android 14 Welcome Dialog")
    launch_end = marker(text, "Full-Screen Intent Permission Dialog")
    schedule = marker(text, "Donate & App Update popups")
    schedule_end = marker(text, "Biometric blur + lock")
    render = marker(text, "Donate Popup Dialog")
    following_box = re.search(
        r"^[ \t]*Box\(modifier = Modifier\.fillMaxSize\(\)\) \{", text[render.end():],
        re.MULTILINE,
    )
    if following_box is None:
        raise PatchError("Main navigation container after donation dialog was not found")
    render_end = render.end() + following_box.start()
    checked_section(text, launch.start(), launch_end.start(), "launch")
    checked_section(text, schedule.start(), schedule_end.start(), "schedule")
    checked_section(text, render.start(), render_end, "render")

    indent = re.match(r"[ \t]*", launch.group()).group()
    launch_replacement = at_indent("""
        // First launch: keep dialer setup and full-screen incoming-call permission.
        // Modified 2026-12-14 in dvino/Ever-Dialer: remove automatic donation
        // and Telegram subscription screens.
        var showWelcomeDialog by remember { mutableStateOf(false) }
        var showFullScreenIntentDialog by remember { mutableStateOf(false) }

        LaunchedEffect(showPlayPermissionsPage) {
            if (showPlayPermissionsPage) return@LaunchedEffect
            if (needsWelcomeDialog) {
                kotlinx.coroutines.delay(400)
                showWelcomeDialog = true
            } else {
                if (isFirstLaunch) {
                    prefs.setBoolean(PreferenceManager.KEY_FIRST_LAUNCH_DONE, true)
                }
                if (needsFullScreenIntentPermission()) {
                    kotlinx.coroutines.delay(800)
                    showFullScreenIntentDialog = true
                }
            }
        }

        if (showWelcomeDialog) {
            Android14WelcomeDialog(
                onAppInfo = {
                    val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).apply {
                        data = Uri.fromParts("package", packageName, null)
                    }
                    startActivity(intent)
                },
                onContinue = {
                    prefs.setBoolean(PreferenceManager.KEY_FIRST_LAUNCH_DONE, true)
                    showWelcomeDialog = false
                    requestDefaultDialer()
                    if (needsFullScreenIntentPermission()) {
                        showFullScreenIntentDialog = true
                    }
                }
            )
        }

        // On subsequent launches, requestDefaultDialer is called in onCreate
    """, indent)
    schedule_replacement = at_indent("""
        // Keep launch/version bookkeeping without automatic promotional dialogs.
        LaunchedEffect(Unit) {
            val openCount = prefs.getInt(PreferenceManager.KEY_APP_OPEN_COUNT, 0) + 1
            prefs.setInt(PreferenceManager.KEY_APP_OPEN_COUNT, openCount)
            prefs.setString(PreferenceManager.KEY_LAST_APP_VERSION, APP_VERSION)
        }
    """, indent)

    # v17 adds standalone Contacts/SMS modes. Retain the original early
    # returns in both reviewed sections, rather than running dialer onboarding
    # or version bookkeeping when opening an independent Contacts/SMS task.
    standalone_guard = "if (currentStandaloneMode != StandaloneAppMode.NONE) return@LaunchedEffect"
    for start, end, effect, replacement_name in (
        (launch.start(), launch_end.start(), "LaunchedEffect(showPlayPermissionsPage) {", "launch"),
        (schedule.start(), schedule_end.start(), "LaunchedEffect(Unit) {", "schedule"),
    ):
        if any(line.strip() == standalone_guard for line in text[start:end].splitlines()):
            insertion = effect + "\n" + indent + "    " + standalone_guard
            if replacement_name == "launch":
                launch_replacement = launch_replacement.replace(effect, insertion, 1)
            else:
                schedule_replacement = schedule_replacement.replace(effect, insertion, 1)

    replacements = [
        (launch.start(), launch_end.start(), launch_replacement),
        (schedule.start(), schedule_end.start(), schedule_replacement),
        (render.start(), render_end, ""),
    ]
    for start, end, replacement in sorted(replacements, reverse=True):
        text = text[:start] + replacement + text[end:]

    for pattern, label in (
        (r"^import com\.coolappstore\.everdialer\.by\.svhp\.view\.components\.TelegramJoinDialog\n", "Telegram import"),
        (r"^[ \t]*forceShowTelegramAfterPlaySkip = true\n", "Play permission skip promotion"),
    ):
        text, count = re.subn(pattern, "", text, flags=re.MULTILINE)
        if count != 1:
            raise PatchError(f"Expected one {label}, found {count}")

    # A moved/new call site must not silently survive the known-section patch.
    forbidden = re.search(
        r"\b(?:showTelegram\w*|showDonateDialog|showChannelAfterDonate|"
        r"forceShowTelegramAfterPlaySkip|donateWaitSeconds|"
        r"Telegram\w*Dialog|DonateDialog)\b", text
    )
    if forbidden:
        raise PatchError(f"Unhandled promotional code remains: {forbidden.group()}")
    return text


def apply(source: Path) -> Path:
    root = source.resolve(strict=True)
    path = root / MAIN_ACTIVITY
    if path.is_symlink() or not path.resolve(strict=True).is_relative_to(root):
        raise PatchError("MainActivity must be a regular file inside the source checkout")
    original = path.read_text(encoding="utf-8")
    patched = patch_text(original)
    # Validate everything before the only write. Preserve the source file mode.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".MainActivity.", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(patched)
            handle.flush()
            os.fchmod(handle.fileno(), path.stat().st_mode)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="Fresh upstream checkout")
    args = parser.parse_args()
    try:
        path = apply(args.source)
    except (PatchError, OSError, UnicodeError) as error:
        parser.exit(1, f"Patch refused: {error}\n")
    print(f"Patched only {path}: removed automatic donation and Telegram subscription screens")


if __name__ == "__main__":
    main()
