"""Validate explicitly selected local Nginx binaries before fixture allocation."""

import os
from pathlib import Path
import socket
import subprocess  # nosec B404
import time


def fixture_binary(selected):
    """Require an absolute executable file; never resolve an opt-in binary through PATH."""
    try:
        candidate = Path(selected) if selected else Path()
        if not candidate.is_absolute():
            raise ValueError
        binary = candidate.resolve(strict=True)
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError
    except (OSError, ValueError):
        raise RuntimeError("Select an absolute executable Nginx binary path") from None
    return str(binary)


def start_server(owner, directory, config, log, port):
    """Start one validated fixture server and register its process before readiness checks."""
    check = subprocess.run(  # nosec B603
        [owner.binary, "-e", "stderr", "-t", "-p", str(directory), "-c", str(config)],
        check=False,
        capture_output=True,
        text=True,
        shell=False,
        timeout=15,
    )
    if check.returncode:
        raise RuntimeError(check.stderr)
    # The owner retains this child until class teardown; a local with would stop it early.
    # pylint: disable-next=consider-using-with
    process = subprocess.Popen(  # nosec B603
        [
            owner.binary,
            "-e",
            "stderr",
            "-p",
            str(directory),
            "-c",
            str(config),
            "-g",
            "daemon off;",
        ],
        shell=False,
        stdout=log,
        stderr=log,
    )
    owner.processes.append(process)
    for _ in range(100):
        if process.poll() is not None:
            log.seek(0)
            raise RuntimeError(log.read())
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("NGINX fixture startup timeout")


def cleanup_servers(owner):
    """Reap owned fixture processes with a bounded kill fallback, then close their logs."""
    for process in owner.processes:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    owner.processes.clear()
    for log in owner.logs:
        log.close()
    owner.logs.clear()
