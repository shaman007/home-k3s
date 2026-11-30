"""Resolve explicitly selected local fixture binaries without environment PATH lookup."""

import os
from pathlib import Path
import time
import urllib.parse
import urllib.request


def fixture_binary(variable):
    """Require an absolute existing executable path supplied by the test operator."""
    value = os.environ[variable]
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("Fixture executable must be an absolute path")
    path = path.resolve(strict=True)
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("Fixture executable must be an executable file")
    return str(path)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep fixture readiness traffic on its owned loopback server."""

    def redirect_request(self, *_args, **_kwargs):
        """Reject redirects instead of following an unexpected fixture destination."""
        return None


def wait_for_ready(process, log, url, *, timeout):
    """Wait boundedly for an owned child process and its loopback HTTP endpoint."""
    target = urllib.parse.urlsplit(url)
    if target.scheme != "http" or target.hostname != "127.0.0.1" or not target.port:
        raise ValueError("Fixture readiness URL must use a loopback HTTP port")
    opener = urllib.request.build_opener(NoRedirect())
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log.seek(0)
            raise AssertionError(log.read())
        try:
            with opener.open(url, timeout=1):
                return
        except OSError:
            time.sleep(0.1)
    raise AssertionError("Fixture process did not become ready")
