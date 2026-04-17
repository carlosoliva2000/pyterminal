import sys
import re
import os
import queue
import threading
import time


PROMPT_MARKER = "###PROMPT###"
# Halves used to build the marker inside shell init commands without the
# command text itself containing PROMPT_MARKER (which would trigger a false
# early return in _read_until_prompt).
_MARKER_H1 = PROMPT_MARKER[:8]   # "###PROMP"
_MARKER_H2 = PROMPT_MARKER[8:]   # "T###"

ANSI_ESCAPE = re.compile(
    r'\x1b\[[0-9;?]*[mABCDEFGHJKSTfhilnprsu]'   # CSI sequences (added ? for \x1b[?25l/h)
    r'|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)'         # OSC sequences (window title, etc.)
)

# Patterns for interactive sessions (SSH handshake)
_PATTERN_HOST_KEY    = r"yes/no\)?"
_PATTERN_PASSWORD    = r"[Pp]assword.*:"
_PATTERN_LOCAL       = PROMPT_MARKER
_PATTERN_REMOTE      = r"[$#]\s"  # Generic prompt for remote bash/sh
_PATTERN_WRONG_PASS  = r"Permission denied"
_PATTERN_CONN_REFUSE = r"Connection refused|Name or service not known|No route to host"



class SSHError(Exception):
    pass


class _BaseTerminal:
    """Common interface. Public methods are identical across platforms."""

    def run(self, command: str, *, password: str | None = None, timeout: int | None = None) -> tuple[str, int]:
        raise NotImplementedError

    def cwd(self) -> str:
        # Always use `pwd` when inside an SSH session (even on Windows the remote is Linux).
        cmd = "pwd" if (sys.platform != "win32" or self.in_ssh) else "cd"
        out, _ = self.run(cmd)
        return out.splitlines()[-1].strip() if out else "?"

    @property
    def in_ssh(self) -> bool:
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

    def _clean(self, text: str) -> str:
        return ANSI_ESCAPE.sub("", text).strip()
    
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class _LinuxTerminal(_BaseTerminal):

    def __init__(self):
        import pexpect
        self.shell = pexpect.spawnu("/bin/bash", echo=False, timeout=30)
        self._ssh_depth = 0  # How many nested SSH sessions we're in
        self._remote_prompt = None  # Prompt pattern for remote sessions (set after SSH handshake)
        self._init_shell()

    def _init_shell(self):
        for cmd in [
            f'export PS1="{PROMPT_MARKER} "',
            "export PS2=''",
            "unset HISTFILE",
            "bind 'set enable-bracketed-paste off' 2>/dev/null",
        ]:
            self.shell.sendline(cmd)
            self.shell.expect(PROMPT_MARKER)

    def run(self, command: str, *, password: str | None = None, timeout: int | None = 30) -> tuple[str, int]:
        """
        Executes a command. If it's an SSH command, it handles the handshake automatically.
        Returns (output, exit_code).
        """
        
        cmd = command.strip()

        if self._is_ssh_command(cmd):
            return self._run_ssh(cmd, password=password, timeout=timeout)

        if self._ssh_depth > 0:
            return self._run_remote(cmd, timeout=timeout)

        return self._run_local(cmd, timeout=timeout)

    def _run_local(self, command: str, timeout: int = 30) -> tuple[str, int]:
        self.shell.sendline(command)
        self.shell.expect(PROMPT_MARKER, timeout=timeout)
        output = self._clean(self.shell.before)

        self.shell.sendline("echo $?")
        self.shell.expect(PROMPT_MARKER)
        try:
            exit_code = int(self._clean(self.shell.before).splitlines()[-1])
        except (ValueError, IndexError):
            exit_code = -1

        # Detect if we're exiting an SSH session
        if command.strip() == "exit" and self._ssh_depth > 0:
            self._ssh_depth -= 1
            self._remote_prompt = None if self._ssh_depth == 0 else self._remote_prompt

        return output, exit_code

    def _run_ssh(self, command: str, password: str = None,
                 timeout: int = 30) -> tuple[str, int]:
        self.shell.sendline(command)
        
        patterns = [
            _PATTERN_HOST_KEY,     # 0 - First time connecting, ask to confirm fingerprint
            _PATTERN_PASSWORD,     # 1 - Password prompt
            _PATTERN_REMOTE,       # 2 - Connected directly (SSH key auth without password)
            _PATTERN_WRONG_PASS,   # 3 - Wrong credentials
            _PATTERN_CONN_REFUSE,  # 4 - Connection refused or other network error
        ]
        
        i = self.shell.expect(patterns, timeout=timeout)

        # Confirm host key if prompted (only on first connection to a new host)
        if i == 0:
            self.shell.sendline("yes")
            i = self.shell.expect(
                [_PATTERN_PASSWORD, _PATTERN_REMOTE, _PATTERN_WRONG_PASS],
                timeout=timeout
            )
            # Reassign index to handle next cases
            i = {0: 1, 1: 2, 2: 3}.get(i, i)

        # Send password
        if i == 1:
            if not password:
                # Request the password interactively if not provided (useful for testing)
                password = input("Contraseña requerida para SSH: ")
                
                if not password:
                    raise SSHError(
                        "Server requested a password but none was provided."
                    )
            self.shell.sendline(password)
            j = self.shell.expect(
                [_PATTERN_REMOTE, _PATTERN_PASSWORD, _PATTERN_WRONG_PASS],
                timeout=timeout
            )
            if j in (1, 2):
                raise SSHError("SSH authentication failed: incorrect password or permission denied.")
            # j == 0 means we successfully logged in

        # Connection error
        elif i == 4:
            raise SSHError(f"SSH connection failed: {self.shell.after}")

        # If we get here, we are in
        # Install our custom PROMPT_MARKER on the remote side
        # to ensure expect works reliably for subsequent commands.
        self.shell.sendline(f'export PS1="{PROMPT_MARKER} " 2>/dev/null || '
                            f'setenv PROMPT "{PROMPT_MARKER} "')
        self.shell.expect([PROMPT_MARKER, _PATTERN_REMOTE], timeout=10)

        self._ssh_depth += 1
        return "SSH session established", 0

    def _run_remote(self, command: str, timeout: int = 30) -> tuple[str, int]:
        if command.strip() == "exit":
            self.shell.sendline("exit")
            
            # Wait for the prompt to return to local shell, which indicates SSH session has closed
            self.shell.expect(PROMPT_MARKER, timeout=timeout)
            self._ssh_depth -= 1
            return "SSH session closed", 0

        self.shell.sendline(command)
        self.shell.expect(PROMPT_MARKER, timeout=timeout)
        output = self._clean(self.shell.before)

        self.shell.sendline("echo $?")
        self.shell.expect(PROMPT_MARKER)
        try:
            exit_code = int(self._clean(self.shell.before).splitlines()[-1])
        except (ValueError, IndexError):
            exit_code = -1

        return output, exit_code

    # Helpers

    @staticmethod
    def _is_ssh_command(cmd: str) -> bool:
        first_word = cmd.split()[0] if cmd.split() else ""
        return first_word == "ssh"

    @property
    def in_ssh(self) -> bool:
        return self._ssh_depth > 0

    def close(self):
        try:
            self.shell.sendline("exit")
            self.shell.close()
        except Exception:
            pass


class _WindowsTerminal(_BaseTerminal):
    """cmd.exe implementation. Uses explicit `echo PROMPT_MARKER` as sentinel
    because cmd.exe in VT mode never emits the prompt text into the PTY stream."""

    _SHELL_EXE = None  # None → use COMSPEC. Subclasses override this.

    def __init__(self):
        from winpty import PtyProcess
        shell = self._SHELL_EXE or os.environ.get("COMSPEC", "cmd.exe")
        self.shell = PtyProcess.spawn(shell)
        self._ssh_depth = 0
        self._queue: queue.Queue = queue.Queue()
        self._reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._reader_thread.start()
        self._init_shell()

    def _reader_loop(self):
        """Background thread: feeds PTY output into _queue so read() never blocks the main thread."""
        while True:
            try:
                chunk = self.shell.read(1024)
                if chunk:
                    self._queue.put(chunk)
            except EOFError:
                break
            except Exception:
                break

    def _wait_for_default_prompt(self, timeout: float = 15.0):
        """Drain startup output until the default shell prompt (line ending with '>') appears."""
        import time
        start = time.time()
        buf = ""
        while time.time() - start < timeout:
            try:
                chunk = self._queue.get(timeout=0.5)
                buf += chunk
                if re.search(r'>\s*$', ANSI_ESCAPE.sub("", buf)):
                    return
            except queue.Empty:
                pass

    def _drain_queue(self, settle_ms: int = 300) -> None:
        """Discard data already in the queue plus any in-flight bytes.

        Used before sending a password so that stale PTY noise (e.g. an
        automatic blank-password attempt that was rejected) cannot be mistaken
        for the response to our real password.
        """
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        time.sleep(settle_ms / 1000)
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def _read_until_pattern(self, patterns: list, timeout: float = 30.0) -> tuple[int, str]:
        """Read queue until one of the regex patterns matches the cleaned buffer.
        Returns (matched_index, cleaned_buffer)."""
        start = time.time()
        buf = ""
        while time.time() - start < timeout:
            remaining = timeout - (time.time() - start)
            try:
                chunk = self._queue.get(timeout=min(remaining, 0.5))
                buf += chunk
                cleaned = ANSI_ESCAPE.sub("", buf)
                for i, pat in enumerate(patterns):
                    if re.search(pat, cleaned):
                        return i, cleaned
            except queue.Empty:
                continue
        raise TimeoutError(
            f"SSH: no expected pattern matched within {timeout}s.\n"
            f"Buffer: {ANSI_ESCAPE.sub('', buf)!r}"
        )

    @staticmethod
    def _is_ssh_command(cmd: str) -> bool:
        first_word = cmd.split()[0] if cmd.split() else ""
        return first_word == "ssh"

    def _run_ssh(self, command: str, password: str | None = None, timeout: int = 30) -> tuple[str, int]:
        self.shell.write(f"{command}\r\n")

        patterns = [
            _PATTERN_HOST_KEY,     # 0 – host-key fingerprint confirmation
            _PATTERN_PASSWORD,     # 1 – password prompt
            _PATTERN_REMOTE,       # 2 – logged in (key auth or after password)
            _PATTERN_WRONG_PASS,   # 3 – bad credentials
            _PATTERN_CONN_REFUSE,  # 4 – network / host error
        ]

        i, _ = self._read_until_pattern(patterns, timeout=timeout)

        if i == 0:  # host-key prompt
            self.shell.write("yes\r\n")
            i, _ = self._read_until_pattern(
                [_PATTERN_PASSWORD, _PATTERN_REMOTE, _PATTERN_WRONG_PASS],
                timeout=timeout,
            )
            i = {0: 1, 1: 2, 2: 3}[i]  # remap to original indices

        if i == 1:  # password prompt
            if not password:
                password = input("Contraseña requerida para SSH: ")
                if not password:
                    raise SSHError("Server requested a password but none was provided.")
            # Drain any stale PTY noise (e.g. blank-password auto-attempt + "Permission
            # denied, please try again." + retry prompt) so that the next
            # _read_until_pattern call only sees the response to our real password.
            self._drain_queue(settle_ms=300)
            self.shell.write(f"{password}\r\n")
            j, _ = self._read_until_pattern(
                [_PATTERN_REMOTE, _PATTERN_PASSWORD, _PATTERN_WRONG_PASS],
                timeout=timeout,
            )
            if j in (1, 2):
                raise SSHError("SSH authentication failed: incorrect password or permission denied.")
        elif i == 3:
            raise SSHError("SSH authentication failed: permission denied.")
        elif i == 4:
            raise SSHError("SSH connection failed: connection refused or host unreachable.")

        # Install PROMPT_MARKER on the remote side.
        # Build the marker via a shell variable so the command text never contains
        # the full PROMPT_MARKER string, that would trigger a false early return in
        # _read_until_prompt when the PTY echoes the command back.
        self.shell.write(f'export _p={_MARKER_H1}; export PS1="${{_p}}{_MARKER_H2} "\r\n')
        self._read_until_prompt(timeout=10)
        # The remote bash often emits the prompt twice (double-prompt artifact).
        # Drain any trailing PROMPT_MARKER so _run_remote starts with a clean queue.
        self._drain_queue(settle_ms=200)

        self._ssh_depth += 1
        return "SSH session established", 0

    def _wait_for_local_shell_return(self, timeout: float = 30.0) -> None:
        """Wait for the local shell prompt after an SSH session closes.

        CMD's prompt is the system default (ends with '>'), not PROMPT_MARKER,
        so we use _wait_for_default_prompt here. PowerShell overrides this to
        use _read_until_prompt because its prompt function always emits PROMPT_MARKER.
        """
        self._wait_for_default_prompt(timeout=timeout)

    def _run_remote(self, command: str, timeout: int = 30) -> tuple[str, int]:
        if command.strip() == "exit":
            self.shell.write("exit\r\n")
            self._wait_for_local_shell_return(timeout=timeout)
            self._ssh_depth -= 1
            return "SSH session closed", 0

        self.shell.write(f"{command}\r\n")
        output = self._read_until_prompt(timeout=timeout)
        # The remote bash often emits the prompt twice (double-prompt artifact).
        # Drain the second occurrence so it doesn't corrupt the next read.
        self._drain_queue(settle_ms=40)

        # Strip PTY echo of the command from the first output line
        lines = output.splitlines()
        if lines and command.strip().lower() in lines[0].lower():
            lines = lines[1:]
        output = "\n".join(lines).strip()

        # Get exit code from the remote Linux shell
        self.shell.write("echo $?\r\n")
        code_raw = self._read_until_prompt(timeout=10)
        # Drain the double-prompt so the next _run_remote starts with a clean queue
        self._drain_queue(settle_ms=40)

        # Scan lines in reverse for the first numeric value (skip command echo)
        exit_code = -1
        for line in reversed(code_raw.splitlines()):
            stripped = line.strip()
            if stripped.lstrip("-").isdigit():
                exit_code = int(stripped)
                break

        return output, exit_code

    def _read_until_prompt(self, timeout: float = 30.0) -> str:
        """Read queue until PROMPT_MARKER appears in the ANSI-cleaned output.
        Checking the cleaned string prevents OSC title sequences (which cmd.exe
        sets to the running command name, sometimes including PROMPT_MARKER) from
        triggering a false early return."""
        import time
        start = time.time()
        buf = ""
        while True:
            elapsed = time.time() - start
            if elapsed >= timeout:
                break
            try:
                chunk = self._queue.get(timeout=min(timeout - elapsed, 0.5))
                buf += chunk
                cleaned = ANSI_ESCAPE.sub("", buf)
                if PROMPT_MARKER in cleaned:
                    parts = cleaned.split(PROMPT_MARKER)
                    return "".join(parts[:-1]).strip()
            except queue.Empty:
                continue
        raise TimeoutError(f"Prompt not detected within {timeout} seconds")

    def _init_shell(self):
        self._wait_for_default_prompt()
        # Store marker halves as cmd variables. This way every sentinel command
        # uses %__h1%%__h2% instead of the literal PROMPT_MARKER, so the PTY
        # echo of the command never contains PROMPT_MARKER, preventing false
        # early returns in _read_until_prompt.
        self.shell.write(
            f"@echo off\r\n"
            f"set __h1={_MARKER_H1}\r\n"
            f"set __h2={_MARKER_H2}\r\n"
            f"echo %__h1%%__h2%\r\n"
        )
        self._read_until_prompt(timeout=15)

    def _send_and_wait(self, command: str, startup: bool = False) -> str:
        _sentinel = "echo %__h1%%__h2%"
        self.shell.write(f"{command}\r\n{_sentinel}\r\n")
        raw = self._read_until_prompt(timeout=20 if startup else 30)
        # Strip the PTY echo of the sentinel line from the result
        if _sentinel in raw:
            raw = raw[:raw.rfind(_sentinel)].strip()
        return raw

    def run(self, command: str, *, password: str | None = None, timeout: int | None = 30) -> tuple[str, int]:
        cmd = command.strip()
        if self._is_ssh_command(cmd):
            return self._run_ssh(cmd, password=password, timeout=timeout or 30)
        if self._ssh_depth > 0:
            return self._run_remote(cmd, timeout=timeout or 30)

        # Sentinel appends %ERRORLEVEL% to the marker so the exit code appears
        # right after PROMPT_MARKER in the actual output.
        # Using variables avoids PROMPT_MARKER appearing in the typed command text
        # (which the PTY would echo), preventing false early returns.
        _sentinel = "echo %__h1%%__h2%%ERRORLEVEL%"
        self.shell.write(f"{command}\r\n{_sentinel}\r\n")
        output, exit_code = self._read_and_parse_code(timeout=timeout or 30)

        # Strip the PTY echo of the sentinel line from the output
        if _sentinel in output:
            output = output[:output.rfind(_sentinel)].strip()
        # Strip the PTY echo of the original command from the first output line
        lines = output.splitlines()
        if lines and command.strip().lower() in lines[0].lower():
            lines = lines[1:]
        return "\n".join(lines).strip(), exit_code

    def _read_and_parse_code(self, timeout: float = 30.0) -> tuple[str, int]:
        """Like _read_until_prompt but also extracts the exit code appended after the marker.

        The sentinel is `echo %__h1%%__h2%%ERRORLEVEL%`. Because the PTY echoes the
        typed command, PROMPT_MARKER may appear twice in the buffer: once in the PTY
        echo (followed by `%ERRORLEVEL%`, a non-digit) and once in the actual output
        (followed by the numeric exit code). We skip occurrences where the code is
        not a digit, so we always land on the real output."""
        import time
        start = time.time()
        buf = ""
        while True:
            elapsed = time.time() - start
            if elapsed >= timeout:
                break
            try:
                chunk = self._queue.get(timeout=min(timeout - elapsed, 0.5))
                buf += chunk
                cleaned = ANSI_ESCAPE.sub("", buf)
                if PROMPT_MARKER in cleaned:
                    parts = cleaned.split(PROMPT_MARKER)
                    # Iterate over each occurrence; skip the PTY-echo one
                    # (where `after` starts with `%ERRORLEVEL%`, not a digit).
                    for i in range(1, len(parts)):
                        after = parts[i]
                        nl = after.find('\n') if '\n' in after else after.find('\r')
                        if nl == -1:
                            continue  # newline not yet in buffer, keep reading
                        code_str = after[:nl].strip()
                        if code_str.lstrip("-").isdigit():
                            return "".join(parts[:i]).strip(), int(code_str)
            except queue.Empty:
                continue
        raise TimeoutError(f"Prompt not detected within {timeout} seconds")

    @property
    def in_ssh(self) -> bool:
        return self._ssh_depth > 0

    def close(self):
        try:
            self.shell.write("exit\r\n")
            self.shell.close()
        except Exception:
            pass


class _WindowsPowerShellTerminal(_WindowsTerminal):
    """PowerShell variant. Uses PS's own prompt (set to PROMPT_MARKER) as sentinel
    instead of explicit echo, since PSReadLine does not interfere after removal."""

    _SHELL_EXE = "powershell.exe"

    def _init_shell(self):
        self._wait_for_default_prompt()
        # Build PROMPT_MARKER via concatenation so the command text never contains
        # the marker, preventing a false early return on the command echo.
        self._send_and_wait(
            f'$__m = "{_MARKER_H1}" + "{_MARKER_H2}"; function prompt {{ "$__m " }}',
            startup=True,
        )
        # Remove PSReadLine to eliminate character-by-character echo artifacts.
        # Done AFTER setting the prompt so _read_until_prompt can sync above.
        self._send_and_wait(
            "Remove-Module -Name PSReadLine -Force -ErrorAction SilentlyContinue",
            startup=True,
        )

    def _send_and_wait(self, command: str, startup: bool = False) -> str:
        # PowerShell emits PROMPT_MARKER as its prompt after every command,
        # so no explicit echo sentinel is needed.
        self.shell.write(command + "\r\n")
        return self._read_until_prompt(timeout=20 if startup else 30)

    def _wait_for_local_shell_return(self, timeout: float = 30.0) -> None:
        """PowerShell's prompt function always emits PROMPT_MARKER, so a plain
        _read_until_prompt is sufficient after SSH exit."""
        self._read_until_prompt(timeout=timeout)

    def run(self, command: str, *, password: str | None = None, timeout: int | None = 30) -> tuple[str, int]:
        cmd = command.strip()
        if self._is_ssh_command(cmd):
            return self._run_ssh(cmd, password=password, timeout=timeout or 30)
        if self._ssh_depth > 0:
            return self._run_remote(cmd, timeout=timeout or 30)

        output = self._send_and_wait(command)
        code_out = self._send_and_wait("echo $LASTEXITCODE")

        try:
            val = code_out.splitlines()[-1].strip()
            exit_code = int(val) if val.lstrip("-").isdigit() else 0
        except (ValueError, IndexError):
            exit_code = 0

        # Strip PTY echo of the command from the first output line
        lines = output.splitlines()
        if lines and command.strip().lower() in lines[0].lower():
            lines = lines[1:]
        return "\n".join(lines).strip(), exit_code
    
    def cwd(self) -> str:
        out, _ = self.run("pwd")
        return out.splitlines()[-1].strip() if out else "?"


def Terminal(prefer_powershell: bool = False) -> _BaseTerminal:
    """
    Factory that returns the correct implementation based on the OS.
    Identical usage on Linux, macOS, and Windows:
    
        with Terminal() as term:
            out, code = term.run("mkdir test")
            out, code = term.run("cd test")
    """
    if sys.platform == "win32":
        return _WindowsPowerShellTerminal() if prefer_powershell else _WindowsTerminal()
    else:
        return _LinuxTerminal()
    

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Interactive terminal wrapper")
    parser.add_argument("--powershell", action="store_true", help="Use PowerShell instead of cmd.exe (Windows only)")
    args = parser.parse_args()

    with Terminal(prefer_powershell=args.powershell) as term:
        print("Interactive terminal. Type commands to execute. Type 'exit' or press Ctrl+C to quit.")
        print("Supports nested SSH sessions. For example: ssh user@host")
        print("Note: For SSH commands, you can provide the password interactively if needed.\n")
        print(f"Initial directory: {term.cwd()}\n")

        while True:
            try:
                cmd = input(f"{term.cwd()}$ ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nExiting terminal.")
                break

            if not cmd:
                continue
            if cmd.lower() == "exit":
                if term.in_ssh:
                    out, code = term.run("exit")
                    print(out)
                else:
                    break
                continue

            try:
                out, code = term.run(cmd)
                if out:
                    print(out)
                print(f"[exit code: {code}]\n")
            except SSHError as e:
                print(f"[SSH error: {e}]\n")
            except TimeoutError:
                print("[Timeout: command took too long]\n")


if __name__ == "__main__":
    main()
