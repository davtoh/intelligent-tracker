"""Session 8 Milestone 7 tests: resilient single-pass FS wipe & symlink safety (RA-S8-05)."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dashboard.services.admin_wipe_service import wipe_custom_data


class TestAdminWipeFilesystemSafety(unittest.TestCase):
    """Verify OSError mkdir guard, empty debug_session removal, no rmtree, and symlink safety."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self._env_patch = patch.dict(
            os.environ,
            {
                "TRACKER_DB_PATH": str(self.tmp_path / "data" / "tracker.db"),
                "TRACKER_CROPS_DIR": str(self.tmp_path / "data" / "crops"),
                "TRACKER_REPORTS_DIR": str(self.tmp_path / "data" / "reports"),
                "TRACKER_VIDEOS_DIR": str(self.tmp_path / "data" / "videos"),
                "TRACKER_DEBUG_DIR": str(self.tmp_path / "data" / "debug_session"),
            },
            clear=False,
        )
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)

    def test_wipe_empty_debug_session_in_removed_and_no_rmtree(self) -> None:
        debug_dir = self.tmp_path / "data" / "debug_session"
        (debug_dir / "nested_empty").mkdir(parents=True)
        with patch("shutil.rmtree", side_effect=AssertionError("rmtree must not be called in bottom-up wipe")):
            res = wipe_custom_data(["debug_session"], "WIPE", base_dir=self.tmp_path)
        self.assertEqual(res["status"], "ok")
        self.assertIn("debug_session", res["removed"])
        self.assertFalse(debug_dir.exists())

    def test_wipe_guards_target_mkdir_oserror(self) -> None:
        reports_dir = self.tmp_path / "data" / "reports"
        reports_dir.mkdir(parents=True)
        (reports_dir / "item.json").write_text("{}", encoding="utf-8")
        with patch.object(Path, "mkdir", side_effect=PermissionError(13, "denied")):
            res = wipe_custom_data(["reports"], "WIPE", base_dir=self.tmp_path)
        self.assertEqual(res["status"], "partial")
        self.assertEqual(res["results"][0]["status"], "partial")
        self.assertEqual(res["results"][0]["removed_count"], 1)
        self.assertEqual(len(res["errors"]), 1)
        self.assertEqual(res["errors"], ["reports: denied"])
        self.assertNotIn(str(self.tmp_path), res["errors"][0])

    def test_wipe_directory_symlink_unlinked_without_touching_target(self) -> None:
        reports_dir = self.tmp_path / "data" / "reports"
        reports_dir.mkdir(parents=True)
        external_dir = self.tmp_path / "external_keep"
        external_dir.mkdir()
        keep_file = external_dir / "keep.txt"
        keep_file.write_text("safe", encoding="utf-8")
        link_path = reports_dir / "linked_sub"
        broken_link = reports_dir / "broken_sub"
        try:
            os.symlink(external_dir, link_path, target_is_directory=True)
            os.symlink(self.tmp_path / "does_not_exist", broken_link, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"directory symlink unavailable: {exc}")
        res = wipe_custom_data(["reports"], "WIPE", base_dir=self.tmp_path)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["results"][0]["removed_count"], 2)
        self.assertFalse(link_path.is_symlink())
        self.assertFalse(broken_link.is_symlink())
        self.assertTrue(keep_file.is_file())

    def test_wipe_symlink_root_never_traverses_target(self) -> None:
        data_dir = self.tmp_path / "data"
        data_dir.mkdir(parents=True)
        external_dir = self.tmp_path / "external_debug"
        external_dir.mkdir()
        keep_file = external_dir / "keep.log"
        keep_file.write_text("keep", encoding="utf-8")
        debug_link = data_dir / "debug_session"
        try:
            os.symlink(external_dir, debug_link, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"directory symlink unavailable: {exc}")
        res = wipe_custom_data(["debug_session"], "WIPE", base_dir=self.tmp_path)
        self.assertEqual(res["status"], "ok")
        self.assertIn("debug_session", res["removed"])
        self.assertFalse(debug_link.is_symlink())
        self.assertTrue(keep_file.is_file())

    def test_wipe_symlink_root_recreate_mkdir_oserror(self) -> None:
        data_dir = self.tmp_path / "data"
        data_dir.mkdir(parents=True)
        external_dir = self.tmp_path / "external_reports"
        external_dir.mkdir()
        reports_link = data_dir / "reports"
        try:
            os.symlink(external_dir, reports_link, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"directory symlink unavailable: {exc}")
        with patch.object(Path, "mkdir", side_effect=PermissionError(13, "denied")):
            res = wipe_custom_data(["reports"], "WIPE", base_dir=self.tmp_path)
        self.assertEqual(res["status"], "partial")
        self.assertEqual(res["results"][0]["removed_count"], 1)
        self.assertEqual(len(res["errors"]), 1)
        self.assertEqual(res["errors"], ["reports: denied"])
        self.assertNotIn(str(self.tmp_path), res["errors"][0])
        self.assertFalse(reports_link.is_symlink())
        self.assertTrue(external_dir.is_dir())
        self.assertEqual(res["errors"], ["reports: denied"])

    def test_wipe_errors_omit_host_paths_and_use_relative_label(self) -> None:
        sub_dir = self.tmp_path / "data" / "reports" / "sub"
        sub_dir.mkdir(parents=True)
        locked = sub_dir / "locked.json"
        locked.write_text("{}", encoding="utf-8")
        orig_unlink = Path.unlink

        def _fail_locked(self: Path, missing_ok: bool = False) -> None:
            if self == locked:
                raise PermissionError(13, "locked by test", str(self))
            orig_unlink(self, missing_ok=missing_ok)

        with patch.object(Path, "unlink", _fail_locked):
            res = wipe_custom_data(["reports"], "WIPE", base_dir=self.tmp_path)
        self.assertEqual(res["errors"], ["sub/locked.json: locked by test"])
        self.assertEqual(res["results"][0]["errors"], ["sub/locked.json: locked by test"])
        self.assertNotIn(str(self.tmp_path), res["errors"][0])

    def test_wipe_error_fallback_strips_host_path_when_strerror_empty(self) -> None:
        reports_dir = self.tmp_path / "data" / "reports"
        reports_dir.mkdir(parents=True)
        locked = reports_dir / "bare.json"
        locked.write_text("{}", encoding="utf-8")
        orig_unlink = Path.unlink

        def _fail_bare(self: Path, missing_ok: bool = False) -> None:
            if self == locked:
                raise OSError(f"cannot remove {self}")
            orig_unlink(self, missing_ok=missing_ok)

        with patch.object(Path, "unlink", _fail_bare):
            res = wipe_custom_data(["reports"], "WIPE", base_dir=self.tmp_path)
        self.assertEqual(res["errors"], ["bare.json: cannot remove bare.json"])
        self.assertNotIn(str(self.tmp_path), res["errors"][0])


if __name__ == "__main__":
    unittest.main()
