"""
Non-destructive integration tests for the Linux backend:
  - TestLinux → _LinuxTerminal (/bin/bash via pexpect)

Run from the project root with:
    python tests/test_linux_backend.py
"""
import sys
import os
import unittest

if sys.platform == "win32":
    print("These tests only run on Linux/macOS.")
    sys.exit(0)

# Allow importing terminal.py from the project root
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from terminal import Terminal, SSHError


class TestLinux(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.term = Terminal()

    @classmethod
    def tearDownClass(cls):
        cls.term.close()

    # --- Basic interface ---

    def test_cwd_non_empty(self):
        cwd = self.term.cwd()
        self.assertTrue(len(cwd) > 0, "cwd() should return a non-empty path")

    def test_cwd_is_absolute(self):
        cwd = self.term.cwd()
        self.assertTrue(cwd.startswith("/"), f"cwd() should be an absolute path, got: {cwd!r}")

    def test_echo_hello(self):
        out, code = self.term.run("echo hello")
        self.assertIn("hello", out)
        self.assertEqual(code, 0)

    def test_exit_code_success(self):
        _, code = self.term.run("true")
        self.assertEqual(code, 0)

    def test_exit_code_failure(self):
        _, code = self.term.run("false")
        self.assertNotEqual(code, 0)

    def test_exit_code_explicit(self):
        # Run in a subshell — sending bare "exit N" to the shared shell would kill it.
        _, code = self.term.run("bash -c 'exit 42'")
        self.assertEqual(code, 42)

    # --- Directory navigation ---

    def test_cd_changes_cwd(self):
        original = self.term.cwd()
        self.term.run("cd /tmp")
        new_cwd = self.term.cwd()
        self.assertNotEqual(original, new_cwd)
        self.assertEqual(new_cwd, "/tmp")
        # Restore
        self.term.run(f'cd "{original}"')

    def test_cd_restores_cwd(self):
        original = self.term.cwd()
        self.term.run("cd /tmp")
        self.term.run(f'cd "{original}"')
        restored = self.term.cwd()
        self.assertEqual(original, restored)

    # --- Output isolation ---

    def test_sequential_commands_output(self):
        """Output from sequential commands must not bleed into each other."""
        out1, _ = self.term.run("echo first")
        out2, _ = self.term.run("echo second")
        self.assertIn("first", out1)
        self.assertIn("second", out2)
        self.assertNotIn("second", out1)
        self.assertNotIn("first", out2)

    # --- Shell features ---

    def test_multiword_echo(self):
        out, code = self.term.run("echo hello world")
        self.assertIn("hello world", out)
        self.assertEqual(code, 0)

    def test_env_variable(self):
        out, code = self.term.run("export _TEST_VAR=pyterminal && echo $_TEST_VAR")
        self.assertIn("pyterminal", out)
        self.assertEqual(code, 0)

    def test_pipe(self):
        out, code = self.term.run("echo -e 'a\\nb\\nc' | grep b")
        self.assertIn("b", out)
        self.assertEqual(code, 0)

    def test_ls_tmp(self):
        out, code = self.term.run("ls /tmp")
        # /tmp may be empty, but the command should succeed
        self.assertEqual(code, 0)

    def test_multiline_output(self):
        out, code = self.term.run("printf 'line1\\nline2\\nline3\\n'")
        lines = [l for l in out.splitlines() if l.strip()]
        self.assertGreaterEqual(len(lines), 3)
        self.assertEqual(code, 0)

    def test_stderr_does_not_crash(self):
        """Commands that write to stderr should still return a valid exit code."""
        _, code = self.term.run("ls /nonexistent_path_xyz 2>/dev/null")
        self.assertNotEqual(code, 0)

    def test_context_manager(self):
        with Terminal() as t:
            out, code = t.run("echo ctx")
        self.assertIn("ctx", out)
        self.assertEqual(code, 0)

    # --- in_ssh property ---

    def test_in_ssh_false_initially(self):
        self.assertFalse(self.term.in_ssh)

    def test_ssh_to_bad_host_raises(self):
        """Connecting to a non-existent host must raise SSHError.

        Uses its own Terminal so a failed SSH handshake cannot corrupt the
        shared instance.  The .invalid TLD is guaranteed by RFC 2606 to never
        resolve, so SSH exits immediately with 'Name or service not known'.
        """
        with Terminal() as t:
            with self.assertRaises(SSHError):
                t.run(
                    "ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no"
                    " -o BatchMode=yes user@no-such-host.invalid"
                )

    def test_in_ssh_unchanged_after_failed_connect(self):
        """A failed SSH attempt must not change _ssh_depth."""
        with Terminal() as t:
            try:
                t.run(
                    "ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no"
                    " -o BatchMode=yes user@no-such-host.invalid"
                )
            except SSHError:
                pass
            self.assertFalse(t.in_ssh)


if __name__ == "__main__":
    unittest.main(verbosity=2)
