import os
import sys
import tempfile
import unittest
from unittest import mock

import platform_compat


class Replace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "new.tmp")
        self.dst = os.path.join(self.tmp.name, "state.json")
        with open(self.src, "w", encoding="utf-8") as f:
            f.write("new")

    def test_replaces(self):
        platform_compat.replace(self.src, self.dst)
        with open(self.dst, encoding="utf-8") as f:
            self.assertEqual(f.read(), "new")

    def test_retries_while_another_program_holds_the_file(self):
        # On Windows, antivirus or a search indexer briefly opening the target
        # makes os.replace fail with PermissionError.
        real = os.replace
        calls = []

        def flaky(src, dst):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("in use")
            real(src, dst)

        with mock.patch("platform_compat.os.replace", side_effect=flaky), mock.patch("platform_compat.time.sleep"):
            platform_compat.replace(self.src, self.dst)
        self.assertEqual(len(calls), 3)
        self.assertTrue(os.path.exists(self.dst))

    def test_gives_up_eventually(self):
        with mock.patch("platform_compat.os.replace", side_effect=PermissionError("in use")), mock.patch("platform_compat.time.sleep"):
            with self.assertRaises(PermissionError):
                platform_compat.replace(self.src, self.dst)


class EngineCommand(unittest.TestCase):
    def test_a_python_script_runs_with_this_python(self):
        self.assertEqual(platform_compat.engine_command("fake.py", "a.conf"), [sys.executable, "fake.py", "-F", "-c", "a.conf"])

    def test_a_binary_runs_directly(self):
        self.assertEqual(platform_compat.engine_command("rtl_airband", "a.conf"), ["rtl_airband", "-F", "-c", "a.conf"])


class FindEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bundled = os.path.join(self.tmp.name, "engine")

    def test_path_or_name_on_path_is_used_as_is(self):
        with mock.patch("platform_compat.shutil.which", return_value="/usr/local/bin/rtl_airband"):
            self.assertEqual(platform_compat.find_engine("rtl_airband", self.bundled), "rtl_airband")
        self.assertEqual(platform_compat.find_engine("/opt/x/rtl_airband", self.bundled), "/opt/x/rtl_airband")

    def test_falls_back_to_the_copy_shipped_with_the_app(self):
        os.makedirs(self.bundled)
        exe = os.path.join(self.bundled, "rtl_airband.exe" if os.name == "nt" else "rtl_airband")
        open(exe, "w", encoding="utf-8").close()
        with mock.patch("platform_compat.shutil.which", return_value=None):
            self.assertEqual(platform_compat.find_engine("rtl_airband", self.bundled), exe)

    def test_nothing_found_leaves_the_name_for_a_clear_error(self):
        with mock.patch("platform_compat.shutil.which", return_value=None):
            self.assertEqual(platform_compat.find_engine("rtl_airband", self.bundled), "rtl_airband")


class NoWindow(unittest.TestCase):
    def test_hides_console_windows_only_on_windows(self):
        kwargs = platform_compat.no_window()
        if os.name == "nt":
            self.assertTrue(kwargs["creationflags"])
        else:
            self.assertEqual(kwargs, {})


if __name__ == "__main__":
    unittest.main()
