#!/usr/bin/env python3
"""Regression checks for the permanent fork update channel."""
import unittest
from unittest.mock import patch
import releases


class VersionPolicyTest(unittest.TestCase):
    def test_existing_historical_tags_are_unchanged(self):
        for version in ("v16.0.0", "v17.0.0"):
            self.assertEqual(releases.tag_name(version), "no-popups-" + version)
            self.assertFalse(releases.adaptive(version))

    def test_current_fix_has_unique_tag_and_new_android_version(self):
        self.assertEqual(releases.tag_name("v18.0.0"), "no-popups-v18.0.0.1-adaptive")
        self.assertEqual(releases.release_version(
            {"upstream_tag": "v18.0.0", "previous_version_code": 21}, "18.0.0", 21),
            ("18.0.0.1", 22))

    def test_next_upstream_release_advances_version_without_losing_layout_patch(self):
        self.assertEqual(releases.tag_name("v19.0.0"), "no-popups-v19.0.0")
        self.assertTrue(releases.adaptive("v19.0.0"))
        self.assertEqual(releases.release_version(
            {"upstream_tag": "v19.0.0", "previous_version_code": 22}, "19.0.0", 22),
            ("19.0.0", 23))
        self.assertEqual(releases.release_version(
            {"upstream_tag": "v19.0.0", "previous_version_code": 25}, "19.0.0", 22),
            ("19.0.0", 26))

    def test_patch_allowlist_excludes_signing_permissions_and_data(self):
        self.assertEqual(releases.changed_files({"upstream_tag": "v17.0.0"}), [releases.MAIN_ACTIVITY])
        self.assertIn(releases.GRADLE_FILE, releases.changed_files({"upstream_tag": "v18.0.0"}))
        for path in releases.changed_files({"upstream_tag": "v18.0.0"}):
            self.assertFalse(path.endswith((".jks", "AndroidManifest.xml", ".aidl")))
            self.assertNotIn("/modal/", path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
