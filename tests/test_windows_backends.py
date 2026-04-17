"""
Non-destructive integration tests for the Windows backends:
  - TestCMD       → _WindowsTerminal (cmd.exe)
  - TestPowerShell → _WindowsPowerShellTerminal (powershell.exe)

Run from the project root with:
    .venv_win/Scripts/python tests/test_windows_backends.py
"""
import sys
import os
import unittest

if sys.platform != "win32":
    print("These tests only run on Windows.")
    sys.exit(0)

# Allow importing terminal.py from the project root
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from terminal import Terminal


class _CommonTests:
    """Tests shared by both CMD and PowerShell backends."""
    prefer_powershell: bool = False

    @classmethod
    def setUpClass(cls):
        cls.term = Terminal(prefer_powershell=cls.prefer_powershell)

    @classmethod
    def tearDownClass(cls):
        cls.term.close()

    def test_cwd_non_empty(self):
        cwd = self.term.cwd()
        self.assertTrue(len(cwd) > 0, "cwd() should return a non-empty path")

    def test_echo_hello(self):
        out, code = self.term.run("echo hello")
        self.assertIn("hello", out)
        self.assertEqual(code, 0)

    def test_cd_changes_cwd(self):
        original = self.term.cwd()
        self.term.run("cd C:\\")
        new_cwd = self.term.cwd()
        self.assertNotEqual(original.lower(), new_cwd.lower())
        # Restore original directory
        self.term.run(f'cd "{original}"')

    def test_sequential_commands_output(self):
        """Output from sequential commands must not bleed into each other."""
        out1, _ = self.term.run("echo first")
        out2, _ = self.term.run("echo second")
        self.assertIn("first", out1)
        self.assertIn("second", out2)
        self.assertNotIn("second", out1)
        self.assertNotIn("first", out2)


class TestCMD(_CommonTests, unittest.TestCase):
    prefer_powershell = False

    def test_exit_code_success(self):
        _, code = self.term.run("cmd /c exit 0")
        self.assertEqual(code, 0)

    def test_exit_code_failure(self):
        _, code = self.term.run("cmd /c exit 1")
        self.assertEqual(code, 1)

    def test_dir_listing(self):
        out, code = self.term.run("dir /b C:\\")
        self.assertGreater(len(out.strip()), 0, "dir /b C:\\ should produce output")
        self.assertEqual(code, 0)


class TestPowerShell(_CommonTests, unittest.TestCase):
    prefer_powershell = True

    def test_exit_code_success(self):
        _, code = self.term.run("cmd /c exit 0")
        self.assertEqual(code, 0)

    def test_exit_code_failure(self):
        _, code = self.term.run("cmd /c exit 1")
        self.assertEqual(code, 1)

    def test_dir_listing(self):
        out, code = self.term.run("Get-ChildItem C:\\ -Name")
        self.assertGreater(len(out.strip()), 0, "Get-ChildItem should produce output")
        self.assertEqual(code, 0)

    def test_variable_expansion(self):
        out, code = self.term.run("$x = 42; echo $x")
        self.assertIn("42", out)
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
