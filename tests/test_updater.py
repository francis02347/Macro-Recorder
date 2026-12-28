from __future__ import annotations

import unittest

from core.updater import _version_key


class TestUpdaterVersions(unittest.TestCase):
    def test_versions_ignore_trailing_zero_components(self) -> None:
        self.assertEqual(_version_key("v1.2"), _version_key("1.2.0"))

    def test_versions_compare_numerically(self) -> None:
        self.assertGreater(_version_key("1.10.0"), _version_key("1.9.9"))
        self.assertGreater(_version_key("1.2.1"), _version_key("1.2"))

    def test_rejects_non_numeric_release_tags(self) -> None:
        with self.assertRaises(ValueError):
            _version_key("release-candidate")


if __name__ == "__main__":
    unittest.main()
