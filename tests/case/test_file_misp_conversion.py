import hashlib
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier
from uuid import uuid4

import pytest
from flask.sessions import SecureCookieSessionInterface

from app.case import files_core
from app.db_class.db import Case, Case_Org, Case_Misp_Object, Case_Misp_Object_Reference, File, Task, Task_Misp_Object, User, db


CONTENTS = b'\x00\xffFlowintel evidence\n'


def login(client, app, role='editor'):
    app.session_interface = SecureCookieSessionInterface()
    with app.app_context():
        user_id = User.query.filter_by(api_key=f'{role}_api_key').one().get_id()
    with client.session_transaction() as session:
        session['_user_id'] = user_id
        session['_fresh'] = True


@pytest.fixture
def evidence(client, app, tmp_path, monkeypatch):
    monkeypatch.setattr(files_core, 'FILE_FOLDER', tmp_path)
    monkeypatch.setattr(import_module('app.case.CaseCore'), 'FILE_FOLDER', tmp_path)
    monkeypatch.setattr(import_module('app.case.TaskCore'), 'FILE_FOLDER', tmp_path)
    headers = {'X-API-KEY': 'editor_api_key'}
    case = client.post('/api/case/create', headers=headers, json={'title': 'Evidence case'}).json['case_id']
    task = client.post(f'/api/case/{case}/create_task', headers=headers, json={'title': 'Evidence task'}).json['task_id']
    with app.app_context():
        case_upload = File(uuid=str(uuid4()), case_id=case, name='capture.bin', file_type='application/octet-stream')
        task_upload = File(uuid=str(uuid4()), task_id=task, name='evidence.txt')
        hidden_upload = File(uuid=str(uuid4()), task_id=task, name='draft.png', is_note_image=True)
        target = Case_Misp_Object(case_id=case, name='process')
        db.session.add_all([case_upload, task_upload, hidden_upload, target])
        db.session.commit()
        for upload in (case_upload, task_upload, hidden_upload):
            (tmp_path / upload.uuid).write_bytes(CONTENTS)
        result = {
            'case': case, 'task': task, 'target': target.id,
            'case_file': case_upload.id, 'task_file': task_upload.id,
            'case_url': f'/case/{case}/files/file/{case_upload.id}/misp_object',
            'task_url': f'/case/{case}/files/file/{task_upload.id}/misp_object',
            'hidden_url': f'/case/{case}/files/file/{hidden_upload.id}/misp_object',
            'objects_url': f'/case/{case}/get_case_misp_object',
            'files_url': f'/case/{case}/files/tree',
            'case_file_uuid': case_upload.uuid,
            'path': tmp_path / case_upload.uuid,
        }
    login(client, app)
    return result


def get_object(client, evidence, object_id):
    objects = client.get(evidence['objects_url']).json['misp-object']
    return next(obj for obj in objects if obj['object_id'] == object_id)


def test_convert_binary_and_link_source_file_once(client, app, evidence):
    url = evidence['case_url']
    response = client.post(url, json={})
    assert response.status_code == 201, response.json
    object_id = response.json['object_id']
    assert response.json['task_link'] is None
    with app.app_context():
        obj = db.session.get(Case_Misp_Object, object_id)
        assert obj.name == 'file'
        assert obj.source_file_uuid == evidence['case_file_uuid']
        attrs = {attribute.object_relation: attribute for attribute in obj.attributes}
        assert {relation: attribute.value for relation, attribute in attrs.items()} == {
            'filename': 'capture.bin', 'size-in-bytes': str(len(CONTENTS)), 'mimetype': 'application/octet-stream',
            'sha256': hashlib.sha256(CONTENTS).hexdigest(),
            'sha1': hashlib.sha1(CONTENTS, usedforsecurity=False).hexdigest(),
            'md5': hashlib.md5(CONTENTS, usedforsecurity=False).hexdigest(),
        }
        assert attrs['filename'].disable_correlation
        assert not attrs['sha256'].disable_correlation
        assert not any(attr.ids_flag for attr in attrs.values())
        assert Case_Misp_Object_Reference.query.count() == 0
        assert 'source_file_uuid' not in obj.download()
        assert 'source_file_uuid' not in obj.to_json()
    assert evidence['path'].read_bytes() == CONTENTS

    retry = client.post(url, json={})
    assert retry.status_code == 200
    assert retry.json['object_id'] == object_id
    assert not retry.json['changed']
    assert get_object(client, evidence, evidence['target'])['source_file'] is None
    source = get_object(client, evidence, object_id)['source_file']
    assert source['id'] == evidence['case_file']
    assert source['name'] == 'capture.bin'
    assert client.get(source['download_url']).data == CONTENTS
    assert client.get(evidence['files_url']).json['files'][0]['misp_object_id'] == object_id


def test_link_follows_rename_and_disappears_when_file_is_deleted(client, evidence):
    object_id = client.post(evidence['case_url']).json['object_id']
    endpoint = evidence['case_url'].removesuffix('/misp_object')
    assert client.post(f'{endpoint}/rename', json={'name': 'renamed.bin'}).status_code == 200
    source = get_object(client, evidence, object_id)['source_file']
    assert source['name'] == 'renamed.bin'
    assert source['id'] == evidence['case_file']
    assert client.post(f"/case/{evidence['case']}/delete_case_file/{source['id']}").status_code == 200
    assert get_object(client, evidence, object_id)['source_file'] is None
    assert client.get(evidence['files_url']).json['files'] == []


def test_task_file_link_uses_existing_download_permissions(client, app, evidence):
    url = evidence['task_url']
    payload = {'task_id': evidence['task']}
    response = client.post(url, json=payload)
    assert response.status_code == 201, response.json
    object_id = response.json['object_id']
    assert response.json['task_link']['task_id'] == evidence['task']
    assert response.json['task_link']['misp_object_id'] == object_id
    with app.app_context():
        obj = db.session.get(Case_Misp_Object, object_id)
        assert obj.attributes.filter_by(object_relation='mimetype').one().value == 'text/plain'
        reader = User.query.filter_by(api_key='read_api_key').one()
        if not Case_Org.query.filter_by(case_id=evidence['case'], org_id=reader.org_id).first():
            db.session.add(Case_Org(case_id=evidence['case'], org_id=reader.org_id))
            db.session.commit()

    source = get_object(client, evidence, object_id)['source_file']
    assert source['id'] == evidence['task_file']
    assert source['task_id'] == evidence['task']
    assert client.get(source['download_url']).data == CONTENTS
    assert client.get(evidence['files_url'], query_string=payload).json['files'][0]['misp_object_id'] == object_id
    assert client.get(evidence['files_url']).json['tasks'][0]['files'][0]['misp_object_id'] == object_id

    login(client, app, 'read')
    assert get_object(client, evidence, object_id)['source_file'] is None
    assert client.get(source['download_url']).status_code == 403
    assert 'misp_object_id' not in client.get(evidence['files_url']).json['tasks'][0]['files'][0]


def test_concurrent_file_conversion_reuses_object_and_local_link(client, app, evidence):
    other_client = app.test_client()
    login(other_client, app)
    start = Barrier(2, timeout=5)
    def convert(request_client):
        start.wait()
        return request_client.post(evidence['case_url'])

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(convert, [client, other_client]))
    assert sorted(response.status_code for response in responses) == [200, 201]
    assert responses[0].json['object_id'] == responses[1].json['object_id']
    with app.app_context():
        assert Case_Misp_Object.query.filter_by(source_file_uuid=evidence['case_file_uuid']).count() == 1


def test_file_scope_and_permissions(client, app, evidence):
    url = evidence['task_url']
    payload = {'task_id': evidence['task']}
    assert client.post(evidence['case_url'], json=[]).status_code == 400
    assert client.post(url, json={}).status_code == 404
    assert client.post(evidence['hidden_url'], json=payload).status_code == 404
    login(client, app, 'read')
    assert client.post(evidence['case_url'], json={}).status_code == 403
    login(client, app)
    with app.app_context():
        db.session.get(Case, evidence['case']).privileged_case = True
        db.session.get(Task, evidence['task']).status_id = app.config['TASK_REQUESTED']
        db.session.commit()
    assert client.post(url, json=payload).status_code == 403
    evidence['path'].unlink()
    assert client.post(evidence['case_url'], json={}).status_code == 404
    with app.app_context():
        assert Case_Misp_Object.query.filter(Case_Misp_Object.source_file_uuid.is_not(None)).count() == 0
        assert Task_Misp_Object.query.count() == 0
