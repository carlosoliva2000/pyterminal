# pyterminal
A cross-platform Python terminal wrapper library that provides a unified interface for running shell commands on Linux, macOS, and Windows, with built-in SSH session support.

## Setup

```bash
python -m venv .venv

# Linux/macOS
source .venv/bin/activate

# Windows
.venv\Scripts\activate

pip install -r requirements.txt
```

## Usage as a library

```python
from terminal import Terminal
term = Terminal()
term.run("mkdir test_dir")
term.run("cd test_dir && touch test_file.txt")
out, code = term.run("ls -l")
print(out)  # Output of the command
print(code)  # Exit code of the command
```

## Usage as a CLI tool

```bash
$ python terminal.py
# ... and then you can enter commands interactively
```

On Windows, use `--powershell` to switch to PowerShell instead of cmd.exe:

```bash
$ python terminal.py --powershell
```

## Running the tests

The tests are integration tests for the Linux (bash) and Windows backends (cmd.exe and PowerShell). Run them from the project root:

```bash
python tests/test_linux_backend.py
python tests/test_windows_backends.py
python tests/test_ssh_windows.py  # Requires configuration of SSH_HOST, SSH_USER, SSH_PASSWORD, and SSH_SUBDIR at the top of the file.
```
