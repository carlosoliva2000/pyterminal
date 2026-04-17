"""
Integration tests for SSH support on Windows (CMD and PowerShell backends).

Tests: connect, pwd, ls, cd, pwd again, ls again, hostname, uname, whoami, exit,
and a local command after the session closes.

BEFORE RUNNING: fill in the four constants below with your actual SSH target.
The test is skipped automatically if the placeholder values are still set.

Run from the project root:
    python tests/test_ssh_windows.py
"""
import sys
import os
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from terminal import Terminal, SSHError

if sys.platform != "win32":
    print("This test only runs on Windows.")
    sys.exit(0)

# ---------------------------------------------------------------------------
# Configure these before running
# ---------------------------------------------------------------------------
SSH_HOST = "YOUR_SSH_HOST"       # e.g. "192.168.1.42"
SSH_USER = "YOUR_SSH_USER"       # e.g. "usuario"
SSH_PASSWORD = "YOUR_SSH_PASSWORD"  # e.g. "mypassword"
SSH_SUBDIR = "YOUR_SUBDIR"       # an existing subdirectory in the remote home, e.g. "Downloads"
# ---------------------------------------------------------------------------

_CONFIGURED = not any(v.startswith("YOUR_") for v in (SSH_HOST, SSH_USER, SSH_PASSWORD, SSH_SUBDIR))


def _skip_if_not_configured(test_func):
    if not _CONFIGURED:
        return unittest.skip(
            "SSH credentials not configured. Edit SSH_HOST / SSH_USER / "
            "SSH_PASSWORD / SSH_SUBDIR at the top of this file."
        )(test_func)
    return test_func


class _SSHSuite:
    """Shared test logic, mixed into CMD and PowerShell subclasses."""

    prefer_ps: bool  # set by subclasses

    def setUp(self):
        self.term = Terminal(prefer_powershell=self.prefer_ps)

    def tearDown(self):
        self.term.close()

    @_skip_if_not_configured
    def test_ssh_workflow(self):
        term = self.term

        # 1. Connect
        out, code = term.run(f"ssh {SSH_USER}@{SSH_HOST}", password=SSH_PASSWORD, timeout=30)
        self.assertEqual(out, "SSH session established")
        self.assertEqual(code, 0)
        self.assertTrue(term.in_ssh)

        # 2. pwd
        out, code = term.run("pwd")
        self.assertIn("/home", out, f"Unexpected pwd output: {out!r}")
        self.assertEqual(code, 0)

        # 3. ls (home directory)
        out, code = term.run("ls")
        self.assertEqual(code, 0)
        self.assertTrue(out.strip(), "ls returned empty output")

        # 4. cd into subdirectory
        out, code = term.run(f"cd {SSH_SUBDIR}")
        self.assertEqual(code, 0)

        # 5. pwd after cd
        out, code = term.run("pwd")
        self.assertIn(SSH_SUBDIR, out, f"Expected {SSH_SUBDIR!r} in pwd, got {out!r}")
        self.assertEqual(code, 0)

        # 6. ls in subdirectory
        out, code = term.run("ls")
        self.assertEqual(code, 0)
        self.assertTrue(out.strip(), "ls in subdir returned empty output")

        # 7. hostname
        out, code = term.run("hostname")
        self.assertEqual(code, 0)
        self.assertTrue(out.strip(), "hostname returned empty output")

        # 8. uname
        out, code = term.run("uname")
        self.assertIn("Linux", out)
        self.assertEqual(code, 0)

        # 9. whoami
        out, code = term.run("whoami")
        self.assertIn(SSH_USER, out)
        self.assertEqual(code, 0)

        # 10. exit SSH session
        out, code = term.run("exit")
        self.assertEqual(out, "SSH session closed")
        self.assertFalse(term.in_ssh)

        # 11. local command still works after exit
        out, code = term.run("echo local_ok")
        self.assertIn("local_ok", out)
        self.assertEqual(code, 0)


class TestCMDSSH(_SSHSuite, unittest.TestCase):
    prefer_ps = False


class TestPowerShellSSH(_SSHSuite, unittest.TestCase):
    prefer_ps = True


if __name__ == "__main__":
    unittest.main(verbosity=2)
