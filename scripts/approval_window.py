"""Open the existing interactive WSL approval prompt from the dashboard."""

import base64
import os
import re
import shutil
import subprocess
from pathlib import Path


def launch_approval(root, job_id, request_id):
    distro = os.environ.get("WSL_DISTRO_NAME", "")
    powershell = shutil.which("powershell.exe") or Path("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
    if not Path(powershell).is_file() or not re.fullmatch(r"[A-Za-z0-9._-]+", distro):
        raise ValueError("Windows Terminal is unavailable from this server. Use the displayed WSL command.")
    if not re.fullmatch(r"job_[0-9]+", job_id) or not re.fullmatch(r"[0-9a-f]{16}", request_id):
        raise ValueError("Select the exact pending approval request.")
    if not re.fullmatch(r"/[A-Za-z0-9._ /-]+", str(root)):
        raise ValueError("This checkout path requires the displayed WSL command.")

    arguments = subprocess.list2cmdline([
        "-w", "-1", "new-tab", "--title", "Applier approval", "wsl.exe",
        "-d", distro, "--cd", str(root), "--exec",
        "./.venv/bin/python", "claim_job.py", "approve", job_id, request_id,
    ])
    # Windows resolves the Terminal execution alias. The process receives no approval phrase or input.
    command = f"Start-Process -FilePath 'wt.exe' -ArgumentList '{arguments}' -ErrorAction Stop"
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    try:
        subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Could not open Windows Terminal. Use the displayed WSL command.") from exc
