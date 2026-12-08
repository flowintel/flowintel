from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import shutil
import subprocess
from threading import Barrier
from uuid import uuid4
from zipfile import ZipFile

import pytest
from flask import session
from flask.sessions import SecureCookieSessionInterface
from flask_wtf.csrf import generate_csrf
from PIL import Image

from app.case import files_core, note_image_core, note_images
from app.db_class.db import Case, Case_Timeline_Event, File, Note, Status, Task, User, db


def login(client, app, key):
    app.session_interface = SecureCookieSessionInterface()
    with app.app_context():
        user_id = User.query.filter_by(api_key=key + '_api_key').one().get_id()
    with client.session_transaction() as session:
        session['_user_id'] = user_id
        session['_fresh'] = True


@pytest.fixture
def note_targets(client, app, tmp_path, monkeypatch):
    monkeypatch.setattr(note_image_core, 'FILE_FOLDER', tmp_path)
    headers = {'X-API-KEY': 'editor_api_key'}
    case = client.post('/api/case/create', headers=headers, json={'title': 'Image notes'})
    assert case.status_code == 201
    cid = case.json['case_id']
    task = client.post(f'/api/case/{cid}/create_task', headers=headers, json={'title': 'Image task'})
    assert task.status_code == 201
    login(client, app, 'editor')
    return cid, task.json['task_id']


def image_bytes(image_format='PNG'):
    buffer = BytesIO()
    Image.new('RGB', (4, 3), 'blue').save(buffer, format=image_format)
    return buffer.getvalue()


def upload(client, url, data, filename='Screenshot.png', headers=None):
    return client.post(url, data={'image': (BytesIO(data), filename, 'image/png')}, headers=headers)


def set_case_privacy(client, case_id, private):
    # Use the request session so the shared test fixture sees the updated case on its next request.
    response = client.post(f'/api/case/{case_id}/edit', headers={'X-API-KEY': 'editor_api_key'},
                           json={'is_private': private})
    assert response.status_code == 200, response.json


def test_case_file_manager_tree_and_zip_exclude_unlisted_task_images(client, note_targets, tmp_path, monkeypatch):
    cid, tid = note_targets
    monkeypatch.setattr(files_core, 'FILE_FOLDER', tmp_path)
    files_url = f'/case/{cid}/files'
    images_url = f'/case/{cid}/task/{tid}/note_images'
    image = upload(client, images_url, image_bytes()).json
    file_id = image['file']['id']
    folder = client.post(f'{files_url}/folder', json={'task_id': tid, 'name': 'Evidence'}).json['folder']
    move = {'task_id': tid, 'file_ids': [file_id], 'target_id': folder['id']}
    assert client.post(f'{files_url}/move', json=move).status_code == 404
    assert client.get(f'{files_url}/tree').json['tasks'][0]['files'] == []
    assert client.post(f'{files_url}/zip', json={}).status_code == 404

    saved = client.post(f'/case/{cid}/modif_note/{tid}?note_id=-1', json={
        'notes': f"![Screenshot]({image['url']})",
        'draft_image_tokens': [image['draft_token']],
    })
    assert saved.status_code == 200
    assert client.post(f"{images_url}/list/{image['file']['uuid']}").status_code == 200
    assert client.post(f'{files_url}/move', json=move).status_code == 200
    listed = client.get(f'{files_url}/tree').json['tasks'][0]['files']
    assert [(file['id'], file['folder_id']) for file in listed] == [(file_id, folder['id'])]
    response = client.post(f'{files_url}/zip', json={})
    assert response.status_code == 200
    with ZipFile(BytesIO(response.data)) as archive:
        assert archive.namelist() == ['Tasks/01_Image_task/Evidence/Screenshot.png']


@pytest.mark.parametrize('target', ['case', 'task'])
def test_import_raster_attachment_into_note(client, app, note_targets, tmp_path, target):
    cid, tid = note_targets
    upload_url = f'/case/{cid}/note_images' if target == 'case' else f'/case/{cid}/task/{tid}/note_images'
    owner = {'case_id': cid} if target == 'case' else {'task_id': tid}
    original = image_bytes('JPEG')
    with app.app_context():
        file = File(uuid=str(uuid4()), name='evidence.jpg', file_type='image/jpeg', **owner)
        fake = File(uuid=str(uuid4()), name='renamed.png', file_type='image/png', **owner)
        db.session.add_all([file, fake])
        db.session.commit()
        original_id, fake_id = file.id, fake.id
        original_path = tmp_path / file.uuid
        original_path.write_bytes(original)
        (tmp_path / fake.uuid).write_text('ordinary text')

    assert client.post(f'{upload_url}/from_file/{fake_id}').status_code == 400
    other_scope = f'/case/{cid}/task/{tid}/note_images' if target == 'case' else f'/case/{cid}/note_images'
    assert client.post(f'{other_scope}/from_file/{original_id}').status_code == 404
    assert client.get(f'{upload_url}/from_file/{original_id}').status_code == 405
    response = client.post(f'{upload_url}/from_file/{original_id}')
    assert response.status_code == 200
    image = response.json['file']
    url = f"/case/note_images/{image['uuid']}"
    markdown = response.json['notes'] if target == 'case' else response.json['note']['note']
    assert f'![Image]({url})' in markdown
    assert image['id'] != original_id
    assert original_path.read_bytes() == original
    files_url = f'/case/{cid}/files/tree' if target == 'case' else f'/case/{cid}/files/tree?task_id={tid}'
    files = client.get(files_url).json['files']
    assert {file['id']: file['in_note'] for file in files} == {original_id: True, fake_id: False}
    assert client.get(f'{upload_url}/unlisted').json['image_ids'] == []
    assert client.post(f'{upload_url}/from_file/{original_id}').status_code == 409
    served = client.get(url)
    assert served.status_code == 200
    assert Image.open(BytesIO(served.data)).format == 'PNG'
    with app.app_context():
        assert db.session.get(File, image['id']).note_draft_token_digest is None
        assert not db.session.get(File, original_id).is_note_image
        # Earlier imports stored the same PNG without tracking the source File.
        db.session.get(File, image['id']).note_image_source = None
        db.session.commit()
    files = client.get(files_url).json['files']
    assert {file['id']: file['in_note'] for file in files} == {original_id: True, fake_id: False}
    assert client.get(f'{upload_url}/unlisted').json['image_ids'] == []
    assert client.post(f'{upload_url}/from_file/{original_id}').status_code == 409
    if target == 'case':
        assert client.post(f'/case/{cid}/modif_note_case', json={'notes': ''}).status_code == 200
    else:
        note_id = response.json['note']['id']
        assert client.post(f'/case/{cid}/delete_note/{tid}?note_id={note_id}').status_code == 200
    assert {file['id']: file['in_note'] for file in client.get(files_url).json['files']}[original_id] is False


@pytest.mark.parametrize('target', ['case', 'task'])
def test_note_image_only_appears_in_files_after_explicitly_listing_it(client, app, note_targets, monkeypatch, target):
    cid, tid = note_targets
    base = f'/case/{cid}'
    if target == 'case':
        images_url = f'{base}/note_images'
        files_url = f'{base}/files/tree'
        api_files_url = f'/api/case/{cid}/files'
        save_url = f'{base}/modif_note_case'
        other_url = f'{base}/task/{tid}/note_images'
    else:
        images_url = f'{base}/task/{tid}/note_images'
        files_url = f'{base}/files/tree?task_id={tid}'
        api_files_url = f'/api/task/{tid}/files'
        save_url = f'{base}/modif_note/{tid}?note_id=-1'
        other_url = f'{base}/note_images'

    image = upload(client, images_url, image_bytes()).json
    file_id, image_id = image['file']['id'], image['file']['uuid']
    action = f'{images_url}/list/{image_id}'
    assert client.get(files_url).json['files'] == []
    assert client.post(action).status_code == 409
    saved = client.post(save_url, json={
        'notes': f"![Screenshot]({image['url']})",
        'draft_image_tokens': [image['draft_token']],
    })
    assert saved.status_code == 200
    assert client.get(image['url']).status_code == 200
    assert client.get(files_url).json['files'] == []
    headers = {'X-API-KEY': 'editor_api_key'}
    assert client.get(api_files_url, headers=headers).json['files'] == []
    assert client.get(f'{images_url}/unlisted').json['image_ids'] == [image_id]
    assert client.post(f'{other_url}/list/{image_id}').status_code == 404
    assert client.get(action).status_code == 405
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', True)
    assert client.post(action).status_code == 400
    with app.test_request_context():
        token = generate_csrf()
        token_key = app.config['WTF_CSRF_FIELD_NAME']
        session_token = session[token_key]
    with client.session_transaction() as browser_session:
        browser_session[token_key] = session_token
    assert client.post(action, headers={'X-CSRFToken': token}).status_code == 200
    files = client.get(files_url).json['files']
    assert [(file['id'], file['in_note']) for file in files] == [(file_id, True)]
    assert [file['id'] for file in client.get(api_files_url, headers=headers).json['files']] == [file_id]
    assert client.get(f'{images_url}/unlisted').json['image_ids'] == []
    assert client.post(f'{images_url}/from_file/{file_id}', headers={'X-CSRFToken': token}).status_code == 409


@pytest.mark.parametrize('target', ['case', 'task'])
def test_creating_file_from_note_image_requires_csrf_and_creates_regular_file(
    client, app, note_targets, tmp_path, monkeypatch, target,
):
    cid, tid = note_targets
    base = f'/case/{cid}/note_images' if target == 'case' else f'/case/{cid}/task/{tid}/note_images'
    route = f'{base}/attachment'
    source_url = 'data:image/png;base64,' + b64encode(image_bytes()).decode('ascii')
    save_url = f'/case/{cid}/modif_note_case' if target == 'case' else f'/case/{cid}/modif_note/{tid}?note_id=-1'
    assert client.post(save_url, json={'notes': f'![Evidence]({source_url})'}).status_code == 200
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', True)
    assert client.get(route).status_code == 405
    assert upload(client, route, image_bytes()).status_code == 400
    assert client.post(f'{base}/from_file/1').status_code == 400
    with app.test_request_context():
        token = generate_csrf()
        token_key = app.config['WTF_CSRF_FIELD_NAME']
        session_token = session[token_key]
    with client.session_transaction() as browser_session:
        browser_session[token_key] = session_token
    headers = {'X-CSRFToken': token}
    assert upload(client, route, b'not an image', headers=headers).status_code == 400
    response = client.post(route, data={
        'image': (BytesIO(image_bytes('WEBP')), 'copy.webp'),
        'source_fingerprint': sha256(source_url.encode()).hexdigest(),
    }, headers=headers)
    assert response.status_code == 201
    file_id = response.json['file']['id']
    with app.app_context():
        file = db.session.get(File, file_id)
        assert not file.is_note_image
        assert (file.case_id, file.task_id) == ((cid, None) if target == 'case' else (None, tid))
        assert file.file_type == 'image/png'
        assert Image.open(tmp_path / file.uuid).format == 'PNG'
    files_url = f'/case/{cid}/files/tree' if target == 'case' else f'/case/{cid}/files/tree?task_id={tid}'
    files = client.get(files_url).json['files']
    assert [(file['id'], file['in_note']) for file in files] == [(file_id, True)]


@pytest.mark.parametrize(('target', 'file_type'), [
    ('case', 'docx'), ('case', 'pdf'), ('task', 'docx'), ('task', 'pdf'),
])
def test_note_export_embeds_local_and_data_images(client, note_targets, tmp_path, target, file_type):
    tools = ('pandoc', 'xelatex', 'pdfimages') if file_type == 'pdf' else ('pandoc',)
    if not all(shutil.which(executable) for executable in tools):
        pytest.skip('Document export tools are unavailable')
    cid, tid = note_targets
    base = f'/case/{cid}'
    image = upload(client, f'{base}/note_images', image_bytes()).json
    embedded = b64encode(image_bytes('JPEG')).decode()
    markdown = (
        f"![Screenshot]({image['url']})\n\n"
        f"![Embedded](data:image/jpeg;base64,{embedded})\n\n"
        "![External](https://images.example.invalid/photo.png)\n\n"
        "![Unavailable](/unknown/no-image.png)\n\n"
        "```mermaid\nflowchart LR\n    A --> B\n```\n"
    )
    if target == 'case':
        assert client.post(f'{base}/modif_note_case', json={'notes': markdown}).status_code == 200
        export_url = f'{base}/export_notes?type={file_type}'
    else:
        note = client.post(f'{base}/modif_note/{tid}?note_id=-1', json={'notes': markdown})
        assert note.status_code == 200
        export_url = f"{base}/task/{tid}/export_notes?type={file_type}&note_id={note.json['note']['id']}"
    response = client.post(export_url)
    assert response.status_code == 200, response.json
    if file_type == 'docx':
        with ZipFile(BytesIO(response.data)) as document:
            images = [name for name in document.namelist() if '/media/' in name]
            assert len(images) == 2
            for name in images:
                assert Image.open(BytesIO(document.read(name))).format == 'PNG'
            assert b'flowchart LR' in document.read('word/document.xml')
            assert b'images.example.invalid' not in document.read('word/_rels/document.xml.rels')
    else:
        output = tmp_path / 'export.pdf'
        output.write_bytes(response.data)
        images = subprocess.run(['pdfimages', '-list', str(output)], capture_output=True, text=True, check=True)
        assert len([line for line in images.stdout.splitlines()[2:] if line.strip()]) == 2


def test_case_report_includes_markdown_images_from_case_and_task_notes(client, note_targets):
    cid, tid = note_targets
    base = f'/case/{cid}'
    case_image = upload(client, f'{base}/note_images', image_bytes(), filename='case-image.png').json
    task_image = upload(client, f'{base}/task/{tid}/note_images', image_bytes(), filename='task-image.png').json
    case_markdown = f"**Case evidence**\n\n![Case screenshot]({case_image['url']})"
    task_markdown = f"![Task screenshot]({task_image['url']})\n\n```text\nEvidence log\n```"
    assert client.post(f'{base}/modif_note_case', json={'notes': case_markdown}).status_code == 200
    assert client.post(f'{base}/modif_note/{tid}?note_id=-1', json={'notes': task_markdown}).status_code == 200

    url = f'{base}/report/generate'
    response = client.post(url, json={'include_notes': True})
    assert response.status_code == 200
    report = response.json['report']
    assert f'#### Case note\n\n{case_markdown}' in report
    assert f'---\n\n{task_markdown}' in report
    assert 'case-image.png' not in report and 'task-image.png' not in report

    response = client.post(url, json={'include_title': True, 'include_notes': False})
    assert response.status_code == 200
    assert all(image['url'] not in response.json['report'] for image in (case_image, task_image))


def test_export_does_not_embed_a_note_image_the_viewer_cannot_access(client, app, note_targets):
    if not shutil.which('pandoc'):
        pytest.skip('Pandoc is unavailable')
    cid, _ = note_targets
    image = upload(client, f'/case/{cid}/note_images', image_bytes()).json
    headers = {'X-API-KEY': 'editor_api_key'}
    public = client.post('/api/case/create', headers=headers, json={'title': 'Public export'})
    assert public.status_code == 201
    public_id = public.json['case_id']
    set_case_privacy(client, cid, True)
    assert client.post(f'/case/{public_id}/modif_note_case', json={
        'notes': f"![Private evidence]({image['url']})",
    }).status_code == 200
    reader = app.test_client()
    login(reader, app, 'read')
    assert reader.get(image['url']).status_code == 403
    export = reader.post(f'/case/{public_id}/export_notes?type=docx')
    assert export.status_code == 200
    with ZipFile(BytesIO(export.data)) as document:
        assert all('/media/' not in name for name in document.namelist())
        assert b'Private evidence' in document.read('word/document.xml')


@pytest.mark.parametrize('file_type', ['docx', 'pdf'])
def test_export_embeds_only_enabled_valid_snapshots_matching_mermaid_blocks(
    client, app, note_targets, tmp_path, file_type, monkeypatch,
):
    executables = ('pandoc', 'xelatex', 'pdfimages') if file_type == 'pdf' else ('pandoc',)
    if not all(shutil.which(executable) for executable in executables):
        pytest.skip('Document export tools are unavailable')
    cid, tid = note_targets
    base = f'/case/{cid}'
    diagram = 'flowchart LR\n    A --> B'
    other_diagram = 'flowchart LR\n    B --> C'
    note = client.post(f'{base}/modif_note/{tid}?note_id=-1', json={
        'notes': f'```mermaid\n{diagram}\n```\n\n```mermaid\n{other_diagram}\n```',
    })
    assert note.status_code == 200
    url = f"{base}/task/{tid}/export_notes?type={file_type}&note_id={note.json['note']['id']}"
    png = 'data:image/png;base64,' + b64encode(image_bytes()).decode('ascii')
    non_image = 'data:image/png;base64,' + b64encode(b'plain text').decode('ascii')
    snapshots = {'mermaid_diagrams': {diagram: png, other_diagram: non_image, 'unmatched chart': png}}

    def embedded_count(response):
        assert response.status_code == 200, response.json
        if file_type == 'docx':
            with ZipFile(BytesIO(response.data)) as document:
                return sum('/media/' in name for name in document.namelist())
        output = tmp_path / 'mermaid.pdf'
        output.write_bytes(response.data)
        images = subprocess.run(['pdfimages', '-list', str(output)], capture_output=True, text=True, check=True)
        return len(images.stdout.splitlines()[2:])

    monkeypatch.setitem(app.config, 'ENABLE_MERMAID_EXPORT', True)
    assert embedded_count(client.post(url, json=snapshots)) == 1
    monkeypatch.setitem(app.config, 'ENABLE_MERMAID_EXPORT', False)
    assert embedded_count(client.post(url, json=snapshots)) == 0


@pytest.mark.parametrize(('target', 'image_format', 'mime', 'extension'), [
    ('case', 'PNG', 'image/png', '.png'),
    ('task', 'JPEG', 'image/jpeg', '.jpg'),
    ('case', 'GIF', 'image/gif', '.gif'),
    ('task', 'WEBP', 'image/webp', '.webp'),
])
def test_image_is_served_inline_after_note_save(client, app, note_targets, target, image_format, mime, extension):
    cid, tid = note_targets
    base = f'/case/{cid}'
    upload_url = f'{base}/note_images' if target == 'case' else f'{base}/task/{tid}/note_images'
    data = image_bytes(image_format)
    response = upload(client, upload_url, data)
    assert response.status_code == 201
    url, file = response.json['url'], response.json['file']
    assert file['name'] == 'Screenshot' + extension
    assert file['file_type'] == mime
    assert file['case_id'] == (cid if target == 'case' else None)
    assert file['task_id'] == (tid if target == 'task' else None)

    markdown = f"![{file['name']}]({url})"
    save_url = f'{base}/modif_note_case' if target == 'case' else f'{base}/modif_note/{tid}?note_id=-1'
    saved = client.post(save_url, json={'notes': markdown})
    assert saved.status_code == 200
    if target == 'case':
        with app.app_context():
            assert db.session.get(Case, cid).notes == markdown
    else:
        assert saved.json['note']['note'] == markdown

    image = client.get(url)
    assert image.status_code == 200
    assert image.data == data
    assert image.mimetype == mime
    assert image.headers['Content-Disposition'].startswith('inline;')
    assert image.headers['X-Content-Type-Options'] == 'nosniff'
    assert image.cache_control.private and image.cache_control.no_store


@pytest.mark.parametrize('target', ['case', 'task'])
def test_image_access_follows_public_and_private_note_visibility(client, app, note_targets, target):
    cid, tid = note_targets
    upload_url = f'/case/{cid}/note_images' if target == 'case' else f'/case/{cid}/task/{tid}/note_images'
    response = upload(client, upload_url, image_bytes())
    assert response.status_code == 201
    url = response.json['url']

    assert client.application.test_client().get(url).status_code in (302, 401)
    reader_client = app.test_client()
    login(reader_client, app, 'read')
    assert client.get(url, buffered=True).status_code == 200
    assert reader_client.get(url).status_code == 403
    assert upload(reader_client, upload_url, image_bytes()).status_code == 403

    markdown = f'![Screenshot]({url})'
    if target == 'case':
        save_url = f'/case/{cid}/modif_note_case'
    else:
        save_url = f'/case/{cid}/modif_note/{tid}?note_id=-1'
    saved = client.post(save_url, json={'notes': markdown})
    assert saved.status_code == 200
    assert reader_client.get(url, buffered=True).status_code == 200
    if target == 'task':
        save_url = f"/case/{cid}/modif_note/{tid}?note_id={saved.json['note']['id']}"
    set_case_privacy(client, cid, True)
    assert reader_client.get(url, buffered=True).status_code == 403
    with app.app_context():
        reader_org_id = User.query.filter_by(api_key='read_api_key').one().org_id
    membership = client.post(f'/api/case/{cid}/add_org', headers={'X-API-KEY': 'editor_api_key'},
                             json={'oid': reader_org_id})
    assert membership.status_code == 200, membership.json
    assert reader_client.get(url, buffered=True).status_code == 200
    assert client.post(save_url, json={'notes': 'Image removed'}).status_code == 200
    assert reader_client.get(url).status_code == 404


@pytest.mark.parametrize('target', ['case', 'task'])
def test_saving_without_image_deletes_file_and_keeps_timeline_event(client, app, note_targets, tmp_path, target):
    cid, tid = note_targets
    base = f'/case/{cid}'
    upload_url = f'{base}/note_images' if target == 'case' else f'{base}/task/{tid}/note_images'
    save_url = f'{base}/modif_note_case' if target == 'case' else f'{base}/modif_note/{tid}?note_id=-1'
    uploaded = upload(client, upload_url, image_bytes()).json
    file_id = uploaded['file']['id']
    path = tmp_path / uploaded['file']['uuid']
    markdown = f"![Screenshot]({uploaded['url']})"
    saved = client.post(save_url, json={'notes': markdown})
    assert saved.status_code == 200
    if target == 'task':
        save_url = f"{base}/modif_note/{tid}?note_id={saved.json['note']['id']}"

    ordinary_uuid = str(uuid4())
    (tmp_path / ordinary_uuid).write_bytes(image_bytes())
    with app.app_context():
        db.session.add(File(case_id=cid, uuid=ordinary_uuid, name='regular.png', file_type='image/png'))
        event = Case_Timeline_Event(case_id=cid, file_id=file_id, date_text='2026-12-03', description='Evidence')
        db.session.add(event)
        db.session.commit()
        event_id = event.id

    removed = client.post(save_url, json={'notes': 'Removed the screenshot.'})
    assert removed.status_code == 200
    assert removed.json['deleted_file_ids'] == [file_id]
    assert not path.exists()
    assert (tmp_path / ordinary_uuid).is_file()
    with app.app_context():
        assert db.session.get(File, file_id) is None
        assert File.query.filter_by(uuid=ordinary_uuid).one()
        assert db.session.get(Case_Timeline_Event, event_id).file_id is None


def test_image_survives_until_its_last_note_reference_is_removed(client, app, note_targets, tmp_path):
    cid, tid = note_targets
    upload_result = upload(client, f'/case/{cid}/note_images', image_bytes()).json
    url, file = upload_result['url'], upload_result['file']
    case_save = f'/case/{cid}/modif_note_case'
    assert client.post(case_save, json={'notes': f'![Screenshot]({url})'}).status_code == 200

    # A reference-style image can use an escaped URL and still point to the same file.
    encoded_url = url.replace('/note_images/', '/note%5Fimages/')
    task_note = client.post(f'/case/{cid}/modif_note/{tid}?note_id=-1',
                            json={'notes': f'![Screenshot][upload]\n\n[upload]: <{encoded_url}>'})
    assert task_note.status_code == 200
    removed_first = client.post(case_save, json={'notes': 'The screenshot is in the task note.'})
    assert removed_first.json['deleted_file_ids'] == []
    assert (tmp_path / file['uuid']).is_file()
    assert client.get(url).status_code == 200
    reader = app.test_client()
    login(reader, app, 'read')
    assert reader.get(url).status_code == 200

    note_id = task_note.json['note']['id']
    removed_last = client.post(f'/case/{cid}/modif_note/{tid}?note_id={note_id}', json={'notes': ''})
    assert removed_last.json['deleted_file_ids'] == [file['id']]
    assert client.get(url).status_code == 404
    assert not (tmp_path / file['uuid']).exists()


def test_another_case_note_linking_to_the_attachment_keeps_it(client, app, note_targets, tmp_path):
    cid, _ = note_targets
    result = upload(client, f'/case/{cid}/note_images', image_bytes()).json
    file = result['file']
    other_case = client.post('/api/case/create', headers={'X-API-KEY': 'editor_api_key'},
                             json={'title': 'Case reusing uploaded evidence'})
    assert other_case.status_code == 201
    other_id = other_case.json['case_id']
    original_save = f'/case/{cid}/modif_note_case'
    other_save = f'/case/{other_id}/modif_note_case'
    assert client.post(original_save, json={'notes': f"![Screenshot]({result['url']})"}).status_code == 200
    link = f"[Evidence](/case/{cid}/download_case_file/{file['id']})"
    assert client.post(other_save, json={'notes': link}).status_code == 200

    assert client.post(original_save, json={'notes': ''}).json['deleted_file_ids'] == []
    assert (tmp_path / file['uuid']).is_file()
    assert client.get(result['url']).status_code == 200

    deleted = client.post(other_save, json={'notes': ''})
    assert deleted.status_code == 200
    assert deleted.json['deleted_file_ids'] == [file['id']]
    assert not (tmp_path / file['uuid']).exists()


@pytest.mark.parametrize('first_note', ['case', 'task'])
def test_deleting_notes_cleans_up_images_after_their_last_saved_reference(client, app, note_targets, tmp_path, first_note):
    cid, tid = note_targets
    base = f'/case/{cid}'
    image = upload(client, f'{base}/task/{tid}/note_images', image_bytes()).json
    file = image['file']
    path = tmp_path / file['uuid']

    saved_task_note = client.post(f'{base}/modif_note/{tid}?note_id=-1', json={
        'notes': f"![Task screenshot]({image['url']})",
        'draft_image_tokens': [image['draft_token']],
    })
    assert saved_task_note.status_code == 200
    note_id = saved_task_note.json['note']['id']
    save_case_note = f'{base}/modif_note_case'
    assert client.post(save_case_note, json={
        'notes': f"[Screenshot](/case/task/{tid}/download_file/{file['id']})",
    }).status_code == 200

    def delete_case_note():
        return client.post(save_case_note, json={'notes': ''})

    def delete_task_note():
        return client.post(f'{base}/delete_note/{tid}?note_id={note_id}')

    first, last = delete_case_note, delete_task_note
    if first_note == 'task':
        first, last = last, first

    response = first()
    assert response.status_code == 200
    assert response.json['deleted_file_ids'] == []
    assert path.is_file()
    with app.app_context():
        assert db.session.get(File, file['id']) is not None

    response = last()
    assert response.status_code == 200
    assert response.json['deleted_file_ids'] == [file['id']]
    assert not path.exists()
    assert client.get(image['url']).status_code == 404
    with app.app_context():
        assert db.session.get(File, file['id']) is None
        assert db.session.get(Note, note_id) is None
        assert db.session.get(Case, cid).notes == ''


def test_api_task_note_deletion_cleans_up_uploaded_images_and_keeps_regular_attachments(
    client, app, note_targets, tmp_path,
):
    cid, tid = note_targets
    base = f'/case/{cid}'
    image = upload(client, f'{base}/task/{tid}/note_images', image_bytes()).json
    ordinary_uuid = str(uuid4())
    (tmp_path / ordinary_uuid).write_bytes(image_bytes())
    with app.app_context():
        ordinary = File(task_id=tid, uuid=ordinary_uuid, name='regular.png', file_type='image/png')
        db.session.add(ordinary)
        db.session.commit()
        ordinary_id = ordinary.id

    saved = client.post(f'{base}/modif_note/{tid}?note_id=-1', json={
        'notes': f"![Screenshot]({image['url']})\n\n[Regular attachment](/case/task/{tid}/download_file/{ordinary_id})",
        'draft_image_tokens': [image['draft_token']],
    })
    assert saved.status_code == 200
    note_id = saved.json['note']['id']
    response = client.get(f'/api/task/{tid}/delete_note?note_id={note_id}', headers={'X-API-KEY': 'editor_api_key'})
    assert response.status_code == 200
    assert response.json == {'message': 'Note deleted'}
    assert not (tmp_path / image['file']['uuid']).exists()
    assert (tmp_path / ordinary_uuid).is_file()
    with app.app_context():
        assert db.session.get(File, image['file']['id']) is None
        assert db.session.get(File, ordinary_id) is not None


@pytest.mark.concurrent_db
def test_concurrent_deletion_of_the_same_task_note_cleans_up_once(client, app, note_targets, tmp_path, monkeypatch):
    cid, tid = note_targets
    base = f'/case/{cid}'
    image = upload(client, f'{base}/task/{tid}/note_images', image_bytes()).json
    saved = client.post(f'{base}/modif_note/{tid}?note_id=-1', json={
        'notes': f"![Screenshot]({image['url']})",
        'draft_image_tokens': [image['draft_token']],
    })
    assert saved.status_code == 200
    url = f"{base}/delete_note/{tid}?note_id={saved.json['note']['id']}"
    other_client = app.test_client()
    login(other_client, app, 'editor')

    ready = Barrier(2)
    lock_note_row = note_image_core.lock_note_row

    def lock_after_both_requests_load_the_note(note):
        ready.wait(timeout=10)
        return lock_note_row(note)

    monkeypatch.setattr(note_image_core, 'lock_note_row', lock_after_both_requests_load_the_note)
    with ThreadPoolExecutor(max_workers=2) as pool:
        deletions = [pool.submit(browser.post, url) for browser in (client, other_client)]
        responses = sorted((deletion.result(timeout=30) for deletion in deletions),
                           key=lambda response: response.status_code)

    assert [response.status_code for response in responses] == [200, 400]
    assert responses[0].json['deleted_file_ids'] == [image['file']['id']]
    assert not (tmp_path / image['file']['uuid']).exists()


def test_deleting_task_removes_unused_images_and_keeps_shared_files_in_case(client, app, note_targets, tmp_path):
    cid, tid = note_targets
    base = f'/case/{cid}'
    task_upload = f'{base}/task/{tid}/note_images'
    shared, exclusive, draft = [upload(client, task_upload, image_bytes()).json for _ in range(3)]
    case_upload = upload(client, f'{base}/note_images', image_bytes()).json
    alias = f"/case/task/{tid}/download_file/{shared['file']['id']}"
    assert client.post(f'{base}/modif_note_case', json={'notes': f"[Evidence]({alias})"}).status_code == 200
    assert client.post(f'{base}/modif_note/{tid}?note_id=-1', json={
        'notes': '\n'.join(f"![Evidence]({image['url']})" for image in (shared, exclusive, case_upload)),
        'draft_image_tokens': [image['draft_token'] for image in (shared, exclusive)],
    }).status_code == 200
    assert client.post(f"{task_upload}/list/{shared['file']['uuid']}").status_code == 200

    deleted = client.post(f'{base}/delete_task/{tid}')
    assert deleted.status_code == 200
    assert set(deleted.json['deleted_file_ids']) == {image['file']['id'] for image in (exclusive, draft, case_upload)}
    assert client.get(shared['url']).status_code == 200
    assert client.get(alias, follow_redirects=True).data == image_bytes()
    files = client.get(f'{base}/get_case_info').json['files']
    assert [file['id'] for file in files] == [shared['file']['id']]
    with app.app_context():
        assert db.session.get(Task, tid) is None
        assert db.session.get(File, shared['file']['id']).case_id == cid
        for image in (exclusive, draft, case_upload):
            assert db.session.get(File, image['file']['id']) is None
            assert not (tmp_path / image['file']['uuid']).exists()

    assert client.post(f'{base}/modif_note_case', json={'notes': ''}).json['deleted_file_ids'] == [shared['file']['id']]
    assert not (tmp_path / shared['file']['uuid']).exists()


@pytest.mark.parametrize('private', [False, True])
def test_deleting_case_preserves_shared_links_and_original_visibility(client, app, note_targets, tmp_path, private):
    cid, tid = note_targets
    base = f'/case/{cid}'
    headers = {'X-API-KEY': 'editor_api_key'}
    survivor = client.post('/api/case/create', headers=headers, json={'title': 'Shared evidence'})
    assert survivor.status_code == 201
    survivor_id = survivor.json['case_id']
    case_image = upload(client, f'{base}/note_images', image_bytes()).json
    task_upload = f'{base}/task/{tid}/note_images'
    task_image, exclusive = [upload(client, task_upload, image_bytes()).json for _ in range(2)]
    task_alias = f"/case/task/{tid}/download_file/{task_image['file']['id']}"
    case_alias = f"{base}/download_case_file/{case_image['file']['id']}"
    assert client.post(f'{base}/modif_note_case', json={
        'notes': f"![Case evidence]({case_image['url']})",
        'draft_image_tokens': [case_image['draft_token']],
    }).status_code == 200
    assert client.post(f'{base}/modif_note/{tid}?note_id=-1', json={
        'notes': f"![Task evidence]({task_image['url']})\n![Exclusive]({exclusive['url']})",
        'draft_image_tokens': [task_image['draft_token'], exclusive['draft_token']],
    }).status_code == 200
    assert client.post(f'/case/{survivor_id}/modif_note_case', json={
        'notes': f"[Case file]({case_alias})\n![Task evidence]({task_image['url']})\n[Task file]({task_alias})",
    }).status_code == 200
    set_case_privacy(client, cid, private)
    reader = app.test_client()
    login(reader, app, 'read')
    expected_status = 403 if private else 200
    assert reader.get(case_image['url']).status_code == expected_status
    assert reader.get(task_image['url']).status_code == expected_status
    assert reader.get(case_alias).status_code == 403

    assert client.get(f'/api/case/{cid}/delete', headers=headers).status_code == 200
    with app.app_context():
        assert db.session.get(Case, cid) is None
        assert db.session.get(Task, tid) is None
        assert db.session.get(File, exclusive['file']['id']) is None
    assert not (tmp_path / exclusive['file']['uuid']).exists()
    assert reader.get(case_alias).status_code == 403
    for image, alias in ((case_image, case_alias), (task_image, task_alias)):
        assert reader.get(image['url']).status_code == expected_status
        assert client.get(alias, follow_redirects=True).data == image_bytes()
        assert client.get(image['url']).data == image_bytes()

    assert client.post(f'/case/{survivor_id}/delete').status_code == 200
    for image in (case_image, task_image):
        assert client.get(image['url']).status_code == 404
        assert not (tmp_path / image['file']['uuid']).exists()


@pytest.mark.legacy_db
def test_maintenance_finishes_interrupted_cleanup_after_owner_deletion(client, app, note_targets, tmp_path, monkeypatch):
    cid, _ = note_targets
    image = upload(client, f'/case/{cid}/note_images', image_bytes()).json
    assert client.post(f'/case/{cid}/modif_note_case', json={
        'notes': f"![Evidence]({image['url']})",
        'draft_image_tokens': [image['draft_token']],
    }).status_code == 200
    path = tmp_path / image['file']['uuid']

    with monkeypatch.context() as interrupted:
        interrupted.setattr(note_image_core, 'delete_unreferenced_note_images', lambda *args: [])
        assert client.post(f'/case/{cid}/delete').status_code == 200
    assert path.is_file()
    with app.app_context():
        assert note_image_core.reap_expired_note_image_drafts() == 1
        assert db.session.get(File, image['file']['id']) is None
    assert not path.exists()


@pytest.mark.concurrent_db
def test_concurrent_saves_remove_shared_image_once(client, app, note_targets, tmp_path):
    cid, tid = note_targets
    result = upload(client, f'/case/{cid}/note_images', image_bytes()).json
    markdown = f"![Screenshot]({result['url']})"
    case_save = f'/case/{cid}/modif_note_case'
    assert client.post(case_save, json={'notes': markdown}).status_code == 200
    task_note = client.post(f'/case/{cid}/modif_note/{tid}?note_id=-1', json={'notes': markdown})
    task_save = f"/case/{cid}/modif_note/{tid}?note_id={task_note.json['note']['id']}"
    other_client = app.test_client()
    login(other_client, app, 'editor')
    start = Barrier(2)

    def remove(browser, path):
        start.wait(timeout=10)
        return browser.post(path, json={'notes': ''})

    with ThreadPoolExecutor(max_workers=2) as pool:
        case_result = pool.submit(remove, client, case_save)
        task_result = pool.submit(remove, other_client, task_save)
        responses = [case_result.result(timeout=30), task_result.result(timeout=30)]

    assert [response.status_code for response in responses] == [200, 200]
    assert [fid for response in responses for fid in response.json['deleted_file_ids']] == [result['file']['id']]
    assert not (tmp_path / result['file']['uuid']).exists()


@pytest.mark.legacy_db
def test_case_autosave_waits_for_explicit_save_when_removing_images(client, app, note_targets, tmp_path):
    cid, _ = note_targets
    uploaded = upload(client, f'/case/{cid}/note_images', image_bytes()).json
    url = f'/case/{cid}/modif_note_case'
    markdown = f"![Screenshot]({uploaded['url']})"
    assert client.post(url, json={'notes': markdown}).status_code == 200
    updated = markdown + '\n\nText changed during autosave.'
    assert client.post(url, json={'notes': updated, 'autosave': True}).status_code == 200

    assert client.post(url, json={'notes': '', 'autosave': True}).status_code == 409
    with app.app_context():
        assert db.session.get(Case, cid).notes == updated
    assert (tmp_path / uploaded['file']['uuid']).is_file()

    explicit_save = client.post(url, json={'notes': ''})
    assert explicit_save.json['deleted_file_ids'] == [uploaded['file']['id']]
    assert not (tmp_path / uploaded['file']['uuid']).exists()


@pytest.mark.parametrize('target', ['case', 'task'])
def test_saving_a_note_deletes_an_upload_removed_before_first_save(client, app, note_targets, tmp_path, target):
    cid, tid = note_targets
    case_url = f'/case/{cid}'
    upload_url = f'{case_url}/note_images' if target == 'case' else f'{case_url}/task/{tid}/note_images'
    save_url = f'{case_url}/modif_note_case' if target == 'case' else f'{case_url}/modif_note/{tid}?note_id=-1'
    image = upload(client, upload_url, image_bytes()).json
    file = image['file']
    path = tmp_path / file['uuid']
    assert path.is_file()

    saved = client.post(save_url, json={'notes': '', 'draft_image_tokens': [image['draft_token']]})

    assert saved.status_code == 200
    assert saved.json['deleted_file_ids'] == [file['id']]
    assert not path.exists()
    assert client.get(image['url']).status_code == 404
    with app.app_context():
        assert db.session.get(File, file['id']) is None


def test_first_save_preserves_uploads_used_in_this_or_another_note(client, app, note_targets, tmp_path):
    cid, tid = note_targets
    upload_url = f'/case/{cid}/note_images'
    kept, shared, removed = [upload(client, upload_url, image_bytes()).json for _ in range(3)]
    task_note = client.post(f'/case/{cid}/modif_note/{tid}?note_id=-1',
                            json={'notes': f"![Task evidence]({shared['url']})"})
    assert task_note.status_code == 200

    case_note = client.post(f'/case/{cid}/modif_note_case', json={
        'notes': f"![Case evidence]({kept['url']})",
        'draft_image_tokens': [image['draft_token'] for image in (kept, shared, removed)],
    })

    assert case_note.status_code == 200
    assert case_note.json['deleted_file_ids'] == [removed['file']['id']]
    for image in (kept, shared):
        assert (tmp_path / image['file']['uuid']).is_file()
        assert client.get(image['url']).status_code == 200
    assert not (tmp_path / removed['file']['uuid']).exists()
    with app.app_context():
        assert db.session.get(File, kept['file']['id']).note_draft_token_digest is None
        assert db.session.get(File, shared['file']['id']).note_draft_token_digest is None


def test_draft_cleanup_requires_the_upload_token_uploader_and_scope(client, app, note_targets, tmp_path):
    cid, tid = note_targets
    image = upload(client, f'/case/{cid}/note_images', image_bytes()).json
    case_save = f'/case/{cid}/modif_note_case'
    task_save = f'/case/{cid}/modif_note/{tid}?note_id=-1'
    forged_token = f"{image['file']['uuid']}.{'a' * 43}"
    payload = {'notes': '', 'draft_image_tokens': [image['draft_token']]}

    assert client.post(case_save, json={'notes': '', 'draft_image_tokens': [forged_token]}).json['deleted_file_ids'] == []
    assert client.post(task_save, json=payload).json['deleted_file_ids'] == []
    login(client, app, 'admin')
    assert client.post(case_save, json=payload).json['deleted_file_ids'] == []
    assert (tmp_path / image['file']['uuid']).is_file()

    login(client, app, 'editor')
    assert client.post(case_save, json=payload).json['deleted_file_ids'] == [image['file']['id']]
    assert client.post(case_save, json=payload).json['deleted_file_ids'] == []


def test_case_autosave_does_not_remove_unused_draft_uploads(client, note_targets, tmp_path):
    cid, _ = note_targets
    image = upload(client, f'/case/{cid}/note_images', image_bytes()).json
    save_url = f'/case/{cid}/modif_note_case'
    payload = {'notes': 'Draft text', 'draft_image_tokens': [image['draft_token']]}

    autosaved = client.post(save_url, json={**payload, 'autosave': True})
    assert autosaved.status_code == 200
    assert autosaved.json['deleted_file_ids'] == []
    assert (tmp_path / image['file']['uuid']).is_file()

    assert client.post(save_url, json=payload).json['deleted_file_ids'] == [image['file']['id']]


@pytest.mark.parametrize('target', ['case', 'task'])
def test_discard_deletes_draft_upload_without_saving_a_note(client, app, note_targets, tmp_path, target):
    cid, tid = note_targets
    base = f'/case/{cid}' if target == 'case' else f'/case/{cid}/task/{tid}'
    image = upload(client, f'{base}/note_images', image_bytes()).json
    file = image['file']
    path = tmp_path / file['uuid']
    assert path.is_file()
    payload = {'draft_image_tokens': [image['draft_token']]}

    discarded = client.post(f'{base}/note_images/discard', json=payload)

    assert discarded.status_code == 200
    assert discarded.json['deleted_file_ids'] == [file['id']]
    assert not path.exists()
    assert client.get(image['url']).status_code == 404
    with app.app_context():
        assert db.session.get(File, file['id']) is None
        assert not db.session.get(Case, cid).notes
        assert db.session.get(Task, tid).notes.count() == 0
    assert client.post(f'{base}/note_images/discard', json=payload).json['deleted_file_ids'] == []


def test_discard_preserves_draft_upload_referenced_in_a_saved_note(client, app, note_targets, tmp_path):
    cid, tid = note_targets
    base = f'/case/{cid}'
    image = upload(client, f'{base}/note_images', image_bytes()).json
    file = image['file']
    saved = client.post(f'{base}/modif_note/{tid}?note_id=-1', json={'notes': f"![Evidence]({image['url']})"})
    assert saved.status_code == 200

    response = client.post(f'{base}/note_images/discard', json={'draft_image_tokens': [image['draft_token']]})

    assert response.status_code == 200
    assert response.json['deleted_file_ids'] == []
    assert (tmp_path / file['uuid']).is_file()
    assert client.get(image['url']).status_code == 200
    with app.app_context():
        assert db.session.get(File, file['id']).note_draft_token_digest is None


def test_discard_requires_csrf_the_upload_owner_and_scope(client, app, note_targets, tmp_path, monkeypatch):
    cid, tid = note_targets
    base = f'/case/{cid}'
    image = upload(client, f'{base}/note_images', image_bytes()).json
    payload = {'draft_image_tokens': [image['draft_token']]}
    discard_url = f'{base}/note_images/discard'
    assert client.post(f'{base}/task/{tid}/note_images/discard', json=payload).json['deleted_file_ids'] == []
    login(client, app, 'admin')
    assert client.post(discard_url, json=payload).json['deleted_file_ids'] == []
    login(client, app, 'editor')

    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', True)
    assert client.get(discard_url).status_code == 405
    assert client.head(discard_url).status_code == 405
    assert client.post(discard_url, json=payload).status_code == 400
    assert (tmp_path / image['file']['uuid']).is_file()

    with app.test_request_context():
        token = generate_csrf()
        token_key = app.config['WTF_CSRF_FIELD_NAME']
        session_token = session[token_key]
    with client.session_transaction() as browser_session:
        browser_session[token_key] = session_token
    removed = client.post(discard_url, json=payload, headers={'X-CSRFToken': token})
    assert removed.status_code == 200
    assert removed.json['deleted_file_ids'] == [image['file']['id']]


@pytest.mark.legacy_db
def test_reap_expired_drafts_keeps_saved_references_and_active_uploads(client, app, note_targets, tmp_path, monkeypatch):
    cid, tid = note_targets
    case_upload = f'/case/{cid}/note_images'
    abandoned, shared, active = [upload(client, case_upload, image_bytes()).json for _ in range(3)]
    saved = client.post(f'/case/{cid}/modif_note/{tid}?note_id=-1',
                        json={'notes': f"[Saved evidence](/case/{cid}/download_case_file/{shared['file']['id']})"})
    assert saved.status_code == 200
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    expired = now - timedelta(minutes=1)
    monkeypatch.setattr(note_image_core, 'CLEANUP_BATCH_SIZE', 1)
    with app.app_context():
        assert db.session.get(File, active['file']['id']).note_draft_expires_at > now
        for image in (abandoned, shared):
            db.session.get(File, image['file']['id']).note_draft_expires_at = expired
        db.session.commit()

        assert note_image_core.reap_expired_note_image_drafts() == 1
        assert db.session.get(File, abandoned['file']['id']) is None
        assert db.session.get(File, active['file']['id']).note_draft_token_digest is not None
        referenced = db.session.get(File, shared['file']['id'])
        assert referenced.note_draft_token_digest is None
        assert referenced.note_draft_expires_at is None
        assert note_image_core.reap_expired_note_image_drafts() == 0

    assert not (tmp_path / abandoned['file']['uuid']).exists()
    assert (tmp_path / shared['file']['uuid']).is_file()
    assert (tmp_path / active['file']['uuid']).is_file()


@pytest.mark.legacy_db
@pytest.mark.parametrize('target', ['case', 'task'])
def test_lease_renewal_requires_upload_owner_and_scope(client, app, note_targets, tmp_path, target):
    cid, tid = note_targets
    case_url = f'/case/{cid}/note_images'
    task_url = f'/case/{cid}/task/{tid}/note_images'
    base, other = (case_url, task_url) if target == 'case' else (task_url, case_url)
    image = upload(client, base, image_bytes()).json
    file_id = image['file']['id']
    payload = {'draft_image_tokens': [image['draft_token']]}
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    expired = now - timedelta(minutes=1)
    with app.app_context():
        db.session.get(File, file_id).note_draft_expires_at = expired
        db.session.commit()

    assert client.post(f'{other}/renew', json=payload).status_code == 204
    login(client, app, 'admin')
    assert client.post(f'{base}/renew', json=payload).status_code == 204
    with app.app_context():
        assert db.session.get(File, file_id).note_draft_expires_at == expired

    login(client, app, 'editor')
    assert client.get(f'{base}/renew').status_code == 405
    assert client.post(f'{base}/renew', json=payload).status_code == 204
    with app.app_context():
        assert db.session.get(File, file_id).note_draft_expires_at >= now + timedelta(hours=24)
        assert note_image_core.reap_expired_note_image_drafts() == 0
    assert (tmp_path / image['file']['uuid']).is_file()


@pytest.mark.legacy_db
def test_reaper_rechecks_expiry_after_selecting_a_candidate(client, app, note_targets, tmp_path, monkeypatch):
    cid, _ = note_targets
    image = upload(client, f'/case/{cid}/note_images', image_bytes()).json
    file_id = image['file']['id']
    lock_note_images = note_image_core.lock_note_images

    def renew_before_lock(image_ids):
        db.session.get(File, file_id).note_draft_expires_at = note_image_core.draft_image_expiration()
        db.session.commit()
        return lock_note_images(image_ids)

    with app.app_context():
        db.session.get(File, file_id).note_draft_expires_at = datetime(2000, 1, 1)
        db.session.commit()
        monkeypatch.setattr(note_image_core, 'lock_note_images', renew_before_lock)
        assert note_image_core.reap_expired_note_image_drafts() == 0
        assert db.session.get(File, file_id) is not None
    assert (tmp_path / image['file']['uuid']).is_file()


@pytest.mark.legacy_db
def test_reaper_recovers_both_sides_of_an_interrupted_delete(client, app, note_targets, tmp_path):
    cid, _ = note_targets
    image = upload(client, f'/case/{cid}/note_images', image_bytes()).json
    file = image['file']
    preserved = tmp_path / file['uuid']
    staged = tmp_path / f".{file['uuid']}.deleting"
    preserved.rename(staged)
    orphan = tmp_path / f'.{uuid4()}.deleting'
    orphan.write_bytes(image_bytes())
    unrelated = tmp_path / '.unrelated.deleting'
    unrelated.write_bytes(b'other data')

    with app.app_context():
        assert note_image_core.reap_expired_note_image_drafts() == 0
    assert preserved.read_bytes() == image_bytes()
    assert not staged.exists()
    assert not orphan.exists()
    assert unrelated.is_file()


def test_request_limit_applies_before_csrf_reads_form(client, app, note_targets, monkeypatch):
    cid, _ = note_targets
    url = f'/case/{cid}/note_images'
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', True)
    monkeypatch.setitem(app.config, 'FILE_UPLOAD_MAX_SIZE', 1024)
    large_image = BytesIO()
    Image.new('RGB', (160, 160), 'blue').save(large_image, 'PNG', compress_level=0)
    assert upload(client, url, large_image.getvalue()).status_code == 413
    assert upload(client, url, image_bytes()).status_code == 400

    with app.test_request_context():
        token = generate_csrf()
        token_key = app.config['WTF_CSRF_FIELD_NAME']
        session_token = session[token_key]
    with client.session_transaction() as stored_session:
        stored_session[token_key] = session_token
    assert upload(client, url, image_bytes(), headers={'X-CSRFToken': token}).status_code == 201


def test_image_pixel_limit(client, app, note_targets, tmp_path, monkeypatch):
    cid, _ = note_targets
    monkeypatch.setattr(note_images, 'NOTE_IMAGE_MAX_PIXELS', 8)
    response = upload(client, f'/case/{cid}/note_images', image_bytes())
    assert response.status_code == 400
    assert not list(tmp_path.iterdir())


def test_rejected_images_do_not_create_files(client, app, note_targets, tmp_path, monkeypatch):
    cid, tid = note_targets
    assert upload(client, f'/case/{cid}/note_images', b'<svg xmlns="http://www.w3.org/2000/svg"/>').status_code == 400
    monkeypatch.setitem(app.config, 'FILE_UPLOAD_MAX_SIZE', 32)
    assert upload(client, f'/case/{cid}/task/{tid}/note_images', image_bytes()).status_code == 400
    with app.app_context():
        assert File.query.count() == 0
    assert not list(tmp_path.iterdir())


def test_inline_route_does_not_expose_regular_attachments(client, app, note_targets, tmp_path):
    cid, _ = note_targets
    file_uuid = str(uuid4())
    with app.app_context():
        db.session.add(File(case_id=cid, uuid=file_uuid, name='regular.png', file_type='image/png'))
        db.session.commit()
    (tmp_path / file_uuid).write_bytes(image_bytes())
    assert client.get(f'/case/note_images/{file_uuid}').status_code == 404


def test_restricted_task_upload_is_denied(client, app, note_targets):
    cid, tid = note_targets
    with app.app_context():
        db.session.get(Case, cid).privileged_case = True
        db.session.get(Task, tid).status_id = Status.query.filter_by(name='Requested').one().id
        db.session.commit()
    assert upload(client, f'/case/{cid}/task/{tid}/note_images', image_bytes()).status_code == 403
