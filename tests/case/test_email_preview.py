import fcntl
import subprocess
import sys
from email.message import EmailMessage
from uuid import uuid4

import pytest
from flask.sessions import SecureCookieSessionInterface

from app.case import email_preview, email_preview_runner, files_core
from app.db_class.db import File, User, db


PLAIN_EMAIL = b'From: sender@example.test\r\nSubject: Example\r\n\r\nEmail body.'
pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Secure email previews require Linux')


@pytest.fixture
def preview_file(app, client, tmp_path, monkeypatch):
    app.session_interface = SecureCookieSessionInterface()
    monkeypatch.setattr(files_core, 'FILE_FOLDER', tmp_path)
    headers = {'X-API-KEY': 'editor_api_key'}
    case = client.post('/api/case/create', headers=headers, json={'title': 'Email evidence'}).json['case_id']
    task = client.post(f'/api/case/{case}/create_task', headers=headers, json={'title': 'Triage'}).json['task_id']
    other_case = client.post('/api/case/create', headers=headers, json={'title': 'Other case'}).json['case_id']

    def login(role):
        with app.app_context():
            user_id = User.query.filter_by(api_key=f'{role}_api_key').one().get_id()
        with client.session_transaction() as session:
            session['_user_id'] = user_id
            session['_fresh'] = True

    def save(source=PLAIN_EMAIL, *, name='evidence.EML', mime='application/octet-stream', task_file=False, **fields):
        owner = {'task_id': task} if task_file else {'case_id': case}
        uuid = str(uuid4())
        path = tmp_path / uuid
        path.write_bytes(source)
        with app.app_context():
            file = File(uuid=uuid, name=name, file_type=mime, **owner, **fields)
            db.session.add(file)
            db.session.commit()
            return f'/case/{case}/files/file/{file.id}/email_preview', path

    login('editor')
    return save, login, case, task, other_case


def test_email_preview_decodes_plain_text_and_skips_attachments(client, preview_file):
    save, *_ = preview_file
    message = EmailMessage()
    message['Subject'] = 'Courrier reçu'
    message['From'] = 'Analyst <analyst@example.test>'
    message.set_content('<strong>Texte reçu</strong> https://example.test/', charset='iso-8859-1', cte='quoted-printable')
    message.add_alternative('<p>HTML alternative</p>', subtype='html')
    message.add_attachment('Attachment data', filename='notes.txt')
    original = message.as_bytes()
    url, path = save(original)

    response = client.get(url)
    assert response.status_code == 200
    assert response.mimetype == 'application/json'
    assert response.headers['Cache-Control'] == 'private, no-store'
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    assert response.json == {
        'headers': [
            {'name': 'Subject', 'value': 'Courrier reçu'},
            {'name': 'From', 'value': 'Analyst <analyst@example.test>'},
        ],
        'body': '<strong>Texte reçu</strong> https://example.test/\n',
        'truncated': False,
    }
    assert path.read_bytes() == original


def test_html_email_is_reduced_to_text(client, preview_file):
    save, *_ = preview_file
    message = EmailMessage()
    message['Subject'] = '<span>Subject</span>'
    message.set_content('')
    message.add_alternative(
        '<head><title>Invisible title</title></head><body><p>First &amp; second</p>'
        '<script type="text/plain">Script text</script><style>CSS text</style>'
        '<template>Template text</template><img src="https://example.test/image">'
        '<a href="https://example.test/link">Link label</a><br>&lt;span&gt;</body>',
        subtype='html',
    )
    message.add_attachment('Inline attachment text', disposition='inline', filename='details.txt')
    url, _ = save(message.as_bytes(), name='evidence.bin', mime='Message/RFC822; name=evidence.eml')

    response = client.get(url)
    assert response.status_code == 200
    assert response.json['headers'] == [{'name': 'Subject', 'value': '<span>Subject</span>'}]
    assert response.json['body'] == 'First & second\nLink label\n<span>'


def test_email_preview_checks_case_and_task_permissions(app, client, preview_file):
    save, login, case, task, other_case = preview_file
    case_url, _ = save()
    task_url, _ = save(task_file=True)
    assert client.get(task_url).status_code == 404
    assert client.get(f'{case_url}?task_id={task}').status_code == 404
    assert client.get(task_url.replace(f'/case/{case}/', f'/case/{other_case}/') + f'?task_id={task}').status_code == 404
    assert client.get(task_url + f'?task_id={task}').status_code == 200

    outsider = app.test_client()
    assert outsider.get(case_url).status_code in (302, 401)
    login('read')
    assert client.get(case_url).status_code == 403
    with app.app_context():
        reader = User.query.filter_by(api_key='read_api_key').one()
        reader.org_id = User.query.filter_by(api_key='editor_api_key').one().org_id
        db.session.commit()
    assert client.get(case_url).status_code == 200
    assert client.get(task_url + f'?task_id={task}').status_code == 403


def test_email_preview_checks_file_type_visibility_and_storage(client, preview_file):
    save, *_ = preview_file
    unrelated_url, _ = save(name='evidence.txt')
    hidden_url, _ = save(is_note_image=True)
    malformed_url, _ = save(b'No email headers here')
    missing_url, path = save()
    path.unlink()

    assert client.get(unrelated_url).status_code == 415
    assert client.get(hidden_url).status_code == 404
    assert client.get(malformed_url).status_code == 422
    assert client.get(missing_url).status_code == 404
    for data in (b'<!doctype html><p>Sample</p>', b'\x89PNG\r\n\x1a\n'):
        renamed_url, _ = save(data, mime='message/rfc822')
        assert client.get(renamed_url).status_code == 422


def test_email_preview_limits_input_and_decoded_output(client, preview_file):
    save, *_ = preview_file
    large_url, path = save()
    with path.open('ab') as stream:
        stream.truncate(email_preview_runner.MAX_FILE_BYTES + 1)
    assert client.get(large_url).status_code == 413

    long_body_url, _ = save(PLAIN_EMAIL + b'X' * email_preview.MAX_BODY_CHARS)
    response = client.get(long_body_url)
    assert response.status_code == 200
    assert response.json['truncated']
    assert len(response.json['body']) == email_preview.MAX_BODY_CHARS

    large_header_url, _ = save(b'Subject: ' + b'X' * email_preview.MAX_HEADER_BYTES_PER_PART + b'\r\n\r\n')
    assert client.get(large_header_url).status_code == 422

    message = EmailMessage()
    message['Subject'] = 'Multipart evidence'
    for _ in range(email_preview.MAX_PARTS):
        message.add_attachment('A note', filename='note.txt')
    many_parts_url, _ = save(message.as_bytes())
    assert client.get(many_parts_url).status_code == 422


def test_email_preview_refuses_concurrent_work(client, preview_file):
    save, *_ = preview_file
    url, source = save()
    with (source.parent / '.email-preview.lock').open('wb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert client.get(url).status_code == 429

        # A separate web process shares the same slot.
        result = subprocess.run([sys.executable, '-c', '''
import sys
from app.case.email_preview_runner import PreviewError, preview_file

try:
    preview_file(sys.argv[1])
except PreviewError as error:
    print(error.status)
''', str(source)], capture_output=True, check=True, timeout=5)
        assert result.stdout.strip() == b'429'

    assert client.get(url).status_code == 200


def test_email_preview_times_out_and_releases_slot(client, preview_file, tmp_path, monkeypatch):
    save, *_ = preview_file
    url, _ = save()
    slow_worker = tmp_path / 'slow_worker.py'
    slow_worker.write_text('import time\ntime.sleep(30)\n')

    with monkeypatch.context() as patch:
        patch.setattr(email_preview_runner, 'WORKER', slow_worker)
        patch.setattr(email_preview_runner, 'PREVIEW_TIMEOUT', 0.2)
        response = client.get(url)
        assert response.status_code == 422
        assert response.json['message'] == 'This email took too long to preview'

    assert client.get(url).status_code == 200


def test_email_preview_worker_blocks_files_and_sockets(tmp_path):
    dummy_file = tmp_path / 'private.txt'
    dummy_file.write_text('Test data')
    output = tmp_path / 'sandbox-output'
    command = [sys.executable, '-I', '-B', '-c', '''
import errno
import os
import runpy
import socket
import sys

worker = runpy.run_path(sys.argv[1])
worker['_restrict_process'](os.getppid(), 1024)
for operation in (lambda: open(sys.argv[2], 'rb'), socket.socket):
    try:
        operation()
    except PermissionError as error:
        assert error.errno == errno.EPERM
    else:
        raise AssertionError('The sandbox allowed an unexpected operation')
assert os.write(1, b'0' * 2048) == 1024
''', str(email_preview_runner.WORKER), str(dummy_file)]
    with output.open('wb') as stream:
        result = subprocess.run(command, stdout=stream, stderr=subprocess.PIPE, timeout=5)
    assert result.returncode == 0, result.stderr.decode()
    assert output.stat().st_size == 1024


def test_email_preview_does_not_parse_when_the_sandbox_fails(tmp_path):
    source = tmp_path / 'input.eml'
    source.write_bytes(PLAIN_EMAIL)
    command = [sys.executable, '-I', '-B', '-c', '''
import os
import runpy
import sys

run = runpy.run_path(sys.argv[1])['main']

def fail_sandbox(*args):
    raise OSError('Sandbox unavailable')

def unexpected_parse(*args):
    raise AssertionError('Parsing started without a sandbox')

run.__globals__.update(_restrict_process=fail_sandbox, parse_preview=unexpected_parse)
sys.exit(run(os.getppid(), 1024, 1024))
''', str(email_preview_runner.WORKER)]
    with source.open('rb') as stream:
        result = subprocess.run(command, stdin=stream, stdout=subprocess.PIPE, timeout=5)
    assert result.returncode == 4
    assert result.stdout == b''
