#!/usr/bin/env python3
"""Exercise the patch against real upstream source, never modifying that source.

Usage: python3 automation/test_patch.py --source /path/to/upstream [another-checkout]
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest

import patch


def snapshot(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*") if path.is_file()
    }


def cases_for(source: Path) -> type[unittest.TestCase]:
    original = (source / patch.MAIN_ACTIVITY).read_text(encoding="utf-8")

    class PatchIntegration(unittest.TestCase):
        def test_only_main_activity_changes(self) -> None:
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "source"
                shutil.copytree(source, root, ignore=shutil.ignore_patterns(".git", ".gradle", "build"))
                before = snapshot(root)
                patch.apply(root)
                after = snapshot(root)
                self.assertEqual(set(before), set(after))
                self.assertEqual(
                    [name for name in before if before[name] != after[name]],
                    [str(patch.MAIN_ACTIVITY)],
                )

        def test_promotions_removed_and_call_permissions_preserved(self) -> None:
            result = patch.patch_text(original)
            for name in (
                "DonateDialog(", "TelegramJoinDialog(", "TelegramChannelDialog(",
                "showDonateDialog", "showTelegramDialog", "showTelegramChannelDialog",
                "forceShowTelegramAfterPlaySkip", "donateWaitSeconds",
            ):
                self.assertNotIn(name, result)
            for preserved in (
                "requestDefaultDialer()", "requestRequiredPermissions()",
                "prefs.setBoolean(PreferenceManager.KEY_FIRST_LAUNCH_DONE, true)",
                "Android14WelcomeDialog(", "FullScreenIntentDialog(",
                "CallService.currentCallSession.collectAsState()",
            ):
                self.assertEqual(result.count(preserved), original.count(preserved), preserved)
            # The full-screen-call permission UI and its Android-settings fallback
            # are untouched; only the earlier promotional detours were removed.
            start = "                // ── Full-Screen Intent Permission Dialog"
            end = "                var autoUpdateVersion"
            self.assertEqual(
                original[original.index(start):original.index(end)],
                result[result.index(start):result.index(end)],
            )
            self.assertEqual(original.split("package ", 1)[0], result.split("package ", 1)[0])

        def test_standalone_mode_preserves_original_guards(self) -> None:
            result = patch.patch_text(original)
            guard = "if (currentStandaloneMode != StandaloneAppMode.NONE) return@LaunchedEffect"
            self.assertEqual(result.count(guard), original.count(guard))
            # Both launch effects must still return before setup/bookkeeping.
            for effect, following in (
                ("LaunchedEffect(showPlayPermissionsPage) {", "if (showPlayPermissionsPage)"),
                ("LaunchedEffect(Unit) {", "val openCount ="),
            ):
                candidate = effect + "\n                    " + guard + "\n                    " + following
                if guard in original:
                    self.assertIn(candidate, result)

        def test_new_upstream_behavior_fails_before_any_write(self) -> None:
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                path = root / patch.MAIN_ACTIVITY
                path.parent.mkdir(parents=True)
                changed = original.replace(
                    "val openCount = prefs.getInt(PreferenceManager.KEY_APP_OPEN_COUNT, 0) + 1",
                    "requestRequiredPermissions()\n"
                    "                    val openCount = prefs.getInt(PreferenceManager.KEY_APP_OPEN_COUNT, 0) + 1",
                    1,
                )
                self.assertNotEqual(changed, original)
                path.write_text(changed, encoding="utf-8")
                with self.assertRaises(patch.PatchError):
                    patch.apply(root)
                self.assertEqual(path.read_text(encoding="utf-8"), changed)
                self.assertEqual(list(path.parent.iterdir()), [path])

        def test_moved_promotion_is_rejected(self) -> None:
            changed = original + "\nprivate fun unexpectedPrompt() { DonateDialog() }\n"
            with self.assertRaisesRegex(patch.PatchError, "Unhandled promotional code"):
                patch.patch_text(changed)

        def test_cosmetic_comments_do_not_require_new_fingerprints(self) -> None:
            changed = original.replace(
                "// Fresh install (unless upgrading from a pre-tracking install where first launch already finished)",
                "// Updated upstream explanation of fresh install behavior",
                1,
            )
            self.assertNotEqual(changed, original)
            self.assertEqual(patch.patch_text(changed), patch.patch_text(original))

    PatchIntegration.__name__ = f"Patch_{source.name.replace('.', '_')}"
    PatchIntegration.__qualname__ = PatchIntegration.__name__
    return PatchIntegration


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, nargs="+", type=Path)
    args = parser.parse_args()
    suite = unittest.TestSuite()
    for source in args.source:
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(cases_for(source)))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
