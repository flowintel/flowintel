"""Standalone worker that extracts inert text from an untrusted email."""

import codecs
import ctypes
import encodings
import errno
import json
import os
import pkgutil
import resource
import signal
import sys
from email import policy
from email.errors import HeaderParseError, MessageError
from email.header import decode_header
from email.message import EmailMessage
from email.parser import BytesParser

from lxml import etree, html


MAX_BODY_CHARS = 64 * 1024
MAX_HTML_CHARS = 128 * 1024
MAX_PARTS = 100
MAX_HEADER_BYTES_PER_PART = 32 * 1024
MAX_HEADER_CHARS = 2048

DISPLAY_HEADERS = {name.lower(): name for name in ('Subject', 'From', 'To', 'Cc', 'Reply-To', 'Date', 'Message-ID')}
EMAIL_HEADERS = DISPLAY_HEADERS.keys() | {'mime-version', 'content-type', 'sender', 'received'}
HTML_BLOCKS = {'blockquote', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'p', 'pre', 'tr'}

# The worker inherits only the input and result descriptors and discarded stderr.
# No syscall in this list can open another file, connect to a socket, or start a process.
ALLOWED_SYSCALLS = (
    'read', 'write', 'close', 'exit', 'exit_group',
    'brk', 'mmap', 'mprotect', 'munmap', 'mremap', 'madvise',
    'futex', 'clock_gettime', 'rt_sigaction', 'rt_sigprocmask', 'rt_sigreturn',
)
SCMP_ACT_ALLOW = 0x7fff0000
SCMP_ACT_ERRNO = 0x00050000
PR_SET_PDEATHSIG = 1
MAX_ADDRESS_SPACE = 256 * 1024 * 1024
MAX_CPU_SECONDS = 2


class PreviewLimitError(ValueError):
    pass


class _PreviewMessage(EmailMessage):
    def __init__(self):
        super().__init__(policy=policy.compat32)
        self._header_size = 0

    def set_raw(self, name, value):
        # Limit MIME header processing before the parser looks up content parameters.
        self._header_size += len(name) + len(value) + 2
        if self._header_size > MAX_HEADER_BYTES_PER_PART:
            raise PreviewLimitError
        super().set_raw(name, value)

    def is_attachment(self):
        # Also exclude named text files sent without an attachment disposition.
        return super().is_attachment() or self.get_filename() is not None


def _decode(data, charset):
    try:
        return data.decode(charset or 'utf-8', errors='replace')
    except (LookupError, UnicodeError, ValueError):
        return data.decode('utf-8', errors='replace')


def _header_text(raw):
    raw = _decode(raw.encode('utf-8', 'surrogateescape'), 'utf-8')
    unfolded = ' '.join(line.strip() for line in raw.splitlines())
    try:
        parts = decode_header(unfolded)
        value = ''.join(part if isinstance(part, str) else _decode(part, charset) for part, charset in parts)
    except HeaderParseError:
        value = unfolded
    return value if len(value) <= MAX_HEADER_CHARS else value[:MAX_HEADER_CHARS] + '…'


def _html_text(content):
    parser = html.HTMLParser(encoding='utf-8', no_network=True, remove_comments=True)
    document = html.document_fromstring(content.encode('utf-8'), parser=parser)
    etree.strip_elements(document, 'head', 'script', 'style', 'template', 'noscript', with_tail=False)
    text = []
    for event, element in etree.iterwalk(document, events=('start', 'end')):
        if event == 'start':
            if element.tag == 'br':
                text.append('\n')
            text.append(element.text or '')
        else:
            if element.tag in HTML_BLOCKS:
                text.append('\n')
            text.append(element.tail or '')
    return ''.join(text).strip()


def parse_preview(source):
    parts = 0

    def new_part():
        nonlocal parts
        parts += 1
        if parts > MAX_PARTS:
            raise PreviewLimitError
        return _PreviewMessage()

    message = BytesParser(new_part, policy=policy.compat32).parsebytes(source)
    if not any(name.lower() in EMAIL_HEADERS for name in message.keys()):
        raise ValueError('Missing email headers')

    headers = [
        {'name': DISPLAY_HEADERS[name.lower()], 'value': _header_text(value)}
        for name, value in message.raw_items() if name.lower() in DISPLAY_HEADERS
    ]
    for subtype in ('plain', 'html'):
        part = message.get_body(preferencelist=(subtype,))
        if part is None:
            continue
        body = _decode(part.get_payload(decode=True) or b'', part.get_content_charset())
        if not body.strip():
            continue
        truncated = False
        if subtype == 'html':
            truncated = len(body) > MAX_HTML_CHARS
            try:
                body = _html_text(body[:MAX_HTML_CHARS])
            except etree.ParserError:
                body = ''
        return {'headers': headers, 'body': body[:MAX_BODY_CHARS], 'truncated': truncated or len(body) > MAX_BODY_CHARS}
    return {'headers': headers, 'body': '', 'truncated': False}


def _limit_resource(kind, ceiling):
    finite_limits = [value for value in resource.getrlimit(kind) if value != resource.RLIM_INFINITY]
    limit = min([ceiling, *finite_limits])
    resource.setrlimit(kind, (limit, limit))


def _restrict_process(parent_pid, max_output):
    libc = ctypes.CDLL(None)
    prctl = libc.prctl
    prctl.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong)
    if prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent_pid:
        raise OSError('Could not bind the worker to its parent')

    _limit_resource(resource.RLIMIT_CORE, 0)
    _limit_resource(resource.RLIMIT_AS, MAX_ADDRESS_SPACE)
    _limit_resource(resource.RLIMIT_CPU, MAX_CPU_SECONDS)
    _limit_resource(resource.RLIMIT_FSIZE, max_output)

    # Load available text codecs before file access is disabled. Charset labels
    # from the email are resolved only after the filter has been installed.
    for module in pkgutil.iter_modules(encodings.__path__):
        try:
            codecs.lookup(module.name)
        except LookupError:
            continue

    seccomp = ctypes.CDLL('libseccomp.so.2')
    seccomp.seccomp_init.argtypes = (ctypes.c_uint32,)
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = (ctypes.c_char_p,)
    seccomp.seccomp_rule_add.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint)
    seccomp.seccomp_load.argtypes = (ctypes.c_void_p,)
    seccomp.seccomp_release.argtypes = (ctypes.c_void_p,)
    seccomp.seccomp_release.restype = None

    rules = seccomp.seccomp_init(SCMP_ACT_ERRNO | errno.EPERM)
    if not rules:
        raise OSError('Could not initialize the worker sandbox')
    try:
        for name in ALLOWED_SYSCALLS:
            syscall = seccomp.seccomp_syscall_resolve_name(name.encode('ascii'))
            if syscall < 0 or seccomp.seccomp_rule_add(rules, SCMP_ACT_ALLOW, syscall, 0) != 0:
                raise OSError('Could not configure the worker sandbox')
        if seccomp.seccomp_load(rules) != 0:
            raise OSError('Could not load the worker sandbox')
    finally:
        seccomp.seccomp_release(rules)


def main(parent_pid, max_input, max_output):
    try:
        _restrict_process(parent_pid, max_output)
    except (OSError, ValueError):
        return 4

    try:
        source = sys.stdin.buffer.read(max_input + 1)
        if len(source) > max_input:
            return 5
        preview = parse_preview(source)
        sys.stdout.buffer.write(json.dumps(preview).encode('ascii'))
        sys.stdout.buffer.flush()
    except PreviewLimitError:
        return 3
    except (MessageError, ValueError, RecursionError, MemoryError, OSError):
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(*map(int, sys.argv[1:])))
