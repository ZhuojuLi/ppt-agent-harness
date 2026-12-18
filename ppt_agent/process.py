"""Bounded subprocess execution with process-group cancellation."""
from __future__ import annotations

import os
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def clean_env() -> dict[str, Any]:
    keep = {"PATH", "HOME", "LANG", "LC_ALL", "TZ", "VIRTUAL_ENV", "LD_LIBRARY_PATH", "FONTCONFIG_PATH"}
    return {k: v for k, v in os.environ.items() if k in keep}


def run_process(command, cwd: Path, timeout: float, *, shell=False, limit=24000, environment=None) -> Any:
    # A temporary file bounds resident memory even if a child produces huge output.
    with tempfile.TemporaryFile() as output:
        env = clean_env()
        env.update(environment or {})
        process = subprocess.Popen(command, cwd=cwd, shell=shell,
                                   executable="/bin/bash" if shell else None,
                                   env=env, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        timed_out = False
        try:
            process.wait(timeout=max(0.01, timeout))
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            timed_out = True
            if isinstance(exc, KeyboardInterrupt):
                raise
        size = output.tell()
        output.seek(0)
        text = output.read(limit).decode("utf-8", errors="replace")
        return {"ok": process.returncode == 0 and not timed_out,
                "returncode": process.returncode, "timed_out": timed_out,
                "output": text, "truncated": size > limit}
