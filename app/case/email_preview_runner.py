"""Run email previews under a wall-clock deadline with one slot per upload store."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path


MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_RESULT_BYTES = 1024 * 1024
PREVIEW_TIMEOUT = 5
WORKER = Path(__file__).with_name('email_preview.py').resolve()


class PreviewError(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def _read_result(output):
    output.seek(0)
    data = output.read(MAX_RESULT_BYTES + 1)
    if len(data) > MAX_RESULT_BYTES:
        raise ValueError('Preview result is too large')
    preview = json.loads(data)
    if (
        not isinstance(preview, dict)
        or preview.keys() != {'headers', 'body', 'truncated'}
        or not isinstance(preview.get('headers'), list)
        or not isinstance(preview.get('body'), str)
        or not isinstance(preview.get('truncated'), bool)
    ):
        raise ValueError('Invalid preview result')
    for header in preview['headers']:
        if (not isinstance(header, dict) or header.keys() != {'name', 'value'}
                or not isinstance(header['name'], str) or not isinstance(header['value'], str)):
            raise ValueError('Invalid preview header')
    return preview


def _run_worker(source):
    # The result lives in an anonymous memory-backed file. The child applies a
    # file-size limit, and Flask applies its own limit when reading the result.
    with os.fdopen(os.memfd_create('flowintel-email-preview'), 'r+b') as output:
        command = [sys.executable, '-I', '-B', str(WORKER), str(os.getpid()),
                   str(MAX_FILE_BYTES), str(MAX_RESULT_BYTES)]
        result = subprocess.run(command, stdin=source, stdout=output, stderr=subprocess.DEVNULL,
                                cwd='/', env={}, close_fds=True, timeout=PREVIEW_TIMEOUT)
        if result.returncode == 0:
            return _read_result(output)
        if result.returncode == 3:
            raise PreviewError('This email is too complex to preview', 422)
        if result.returncode == 4:
            raise PreviewError('Secure email preview is unavailable', 503)
        if result.returncode == 5:
            raise PreviewError('This email exceeds the 5 MiB preview limit', 413)
        raise PreviewError('Could not read this email', 422)


def preview_file(path):
    if sys.platform != 'linux':
        raise PreviewError('Secure email preview requires Linux', 503)
    import fcntl

    try:
        source = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb')
    except OSError:
        raise PreviewError('File is unavailable', 404) from None

    try:
        with source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise PreviewError('File is unavailable', 404)
            if info.st_size > MAX_FILE_BYTES:
                raise PreviewError('This email exceeds the 5 MiB preview limit', 413)

            directory = Path(path).parent
            lock_fd = os.open(directory / '.email-preview.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(lock_fd, 'r+b') as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise PreviewError('An email preview is already running. Try again shortly.', 429) from None
                return _run_worker(source)
    except subprocess.TimeoutExpired:
        raise PreviewError('This email took too long to preview', 422) from None
    except (ValueError, RecursionError):
        raise PreviewError('Could not read this email', 422) from None
    except OSError:
        raise PreviewError('Secure email preview is unavailable', 503) from None
