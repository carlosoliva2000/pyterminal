import sys
import re
import os


PROMPT_MARKER = "###PROMPT###"
ANSI_ESCAPE = re.compile(r'\x1b\[[0-9;]*[mABCDEFGHJKSTfhilnprsu]')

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
        out, _ = self.run("pwd" if sys.platform != "win32" else "cd")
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
    """Implemented with pywinpty for Windows."""

    def __init__(self):
        from winpty import PtyProcess
        shell = os.environ.get("COMSPEC", "cmd.exe")
        self.shell = PtyProcess.spawn(shell)
        self._buffer = ""
        self._ssh_depth = 0
        self._init_shell()

    def _init_shell(self):
        # Prompt setup
        self._send_and_wait(f"PROMPT {PROMPT_MARKER} $S", startup=True)
        # Disable command echoes
        self._send_and_wait("@echo off", startup=True)

    def _read_until_prompt(self, timeout: float = 30.0) -> str:
        import time
        start = time.time()
        buf = ""
        while time.time() - start < timeout:
            try:
                chunk = self.shell.read(1024)
                if chunk:
                    buf += chunk
                    if PROMPT_MARKER in buf:
                        # Return everything before the last prompt
                        parts = buf.split(PROMPT_MARKER)
                        return ANSI_ESCAPE.sub("", "".join(parts[:-1])).strip()
            except EOFError:
                break
            time.sleep(0.02)
        raise TimeoutError(f"Prompt not detected within {timeout} seconds")

    def _send_and_wait(self, command: str, startup=False) -> str:
        self.shell.write(command + "\r\n")
        return self._read_until_prompt(timeout=20 if startup else 30)

    def run(self, command: str, *, password: str | None = None, timeout: int | None = 30) -> tuple[str, int]:
        output = self._send_and_wait(command)

        # Capture the exit code using %ERRORLEVEL% in cmd.exe
        code_out = self._send_and_wait("echo %ERRORLEVEL%")
        try:
            exit_code = int(code_out.splitlines()[-1].strip())
        except (ValueError, IndexError):
            exit_code = -1

        # Clean the echo of the command itself (cmd.exe repeats it even with @echo off)
        lines = output.splitlines()
        if lines and command.strip().lower() in lines[0].lower():
            lines = lines[1:]
        output = "\n".join(lines).strip()

        return output, exit_code
    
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
    """Variant that uses PowerShell instead of cmd.exe."""

    def __init__(self):
        from winpty import PtyProcess
        ps = "powershell.exe"
        self.shell = PtyProcess.spawn(ps)
        self._buffer = ""
        self._ssh_depth = 0
        self._init_shell()

    def _init_shell(self):
        # Prompt setup for PowerShell
        set_prompt = f'function prompt {{ "{PROMPT_MARKER} " }}'
        self._send_and_wait(set_prompt, startup=True)
        self._send_and_wait("Set-PSReadLineOption -HistorySaveStyle SaveNothing 2>$null", startup=True)

    def run(self, command: str, *, password: str | None = None, timeout: int | None = 30) -> tuple[str, int]:
        output = self._send_and_wait(command)

        # Capture exit code using $LASTEXITCODE in PowerShell
        code_out = self._send_and_wait("echo $LASTEXITCODE")
        try:
            val = code_out.splitlines()[-1].strip()
            exit_code = int(val) if val.lstrip("-").isdigit() else 0
        except (ValueError, IndexError):
            exit_code = 0

        return output, exit_code
    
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
