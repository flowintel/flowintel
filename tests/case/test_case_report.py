from io import BytesIO
from unittest.mock import Mock

import pytest
from flask.sessions import SecureCookieSessionInterface

from app.db_class.db import File, User


EDITOR = "editor_api_key"
ADMIN = "admin_api_key"


def create_case(client, key, title, private=False):
    response = client.post(
        "/api/case/create",
        headers={"X-API-KEY": key},
        json={"title": title, "is_private": private},
    )
    assert response.status_code == 201
    return response.json["case_id"]


def login(client, app, key):
    app.session_interface = SecureCookieSessionInterface()
    with app.app_context():
        login_id = User.query.filter_by(api_key=key).one().get_id()
    with client.session_transaction() as session:
        session["_user_id"] = login_id
        session["_fresh"] = True


@pytest.mark.parametrize("key, expected", [
    (None, 302),
    ("read_api_key", 403),
    (EDITOR, 200),
    (ADMIN, 200),
])
def test_report_requires_a_signed_in_editor(client, app, key, expected):
    cid = create_case(client, ADMIN, "Community report")
    if key:
        login(client, app, key)

    builder = client.get(f"/case/{cid}/report")
    response = client.post(f"/case/{cid}/report/generate", json={"include_title": True})

    assert builder.status_code == response.status_code == expected
    if expected == 200:
        assert b'id="report-raw"' in builder.data
        assert (b'id="opt-audit"' in builder.data) == (key == ADMIN)
        assert (b'id="opt-timeline"' in builder.data) == (key == ADMIN)
        assert "Community report" in response.json["report"]


@pytest.mark.parametrize("section, heading", [
    ("include_audit", "### Audit logs"),
    ("include_timeline", "### Timeline"),
])
def test_reports_preserve_admin_access_to_audit_sections(client, app, section, heading):
    cid = create_case(client, EDITOR, "Report with audit data")
    url = f"/case/{cid}/report/generate"

    for key in (EDITOR, "audit_viewer_api_key"):
        login(client, app, key)
        assert client.post(url, json={section: True}).status_code == 403

    login(client, app, ADMIN)
    response = client.post(url, json={section: True})
    assert response.status_code == 200
    assert heading in response.json["report"]


def test_reports_respect_private_case_visibility(client, app):
    public = create_case(client, EDITOR, "Report source")
    private = create_case(client, ADMIN, "Hidden case title", private=True)
    own_private = create_case(client, EDITOR, "Accessible private case", private=True)
    response = client.post(
        f"/api/case/{public}/add_link",
        headers={"X-API-KEY": ADMIN},
        json={"case_id": [private, own_private]},
    )
    assert response.status_code == 200
    login(client, app, EDITOR)

    assert client.get(f"/case/{private}/report").status_code == 403
    assert client.post(f"/case/{private}/report/generate", json={"include_title": True}).status_code == 403
    assert client.get(f"/case/{own_private}/report").status_code == 200

    response = client.post(f"/case/{public}/report/generate", json={"include_metadata": True})
    assert response.status_code == 200
    assert "Accessible private case" in response.json["report"]
    assert "Hidden case title" not in response.json["report"]


def test_attaching_report_requires_case_upload_access(client, app, monkeypatch, tmp_path):
    own_case = create_case(client, EDITOR, "Owned case")
    other_case = create_case(client, ADMIN, "Other case")
    login(client, app, EDITOR)
    assert b'id="btn-attach-pdf"' not in client.get(f"/case/{other_case}/report").data

    def attach(cid, content):
        return client.post(
            f"/case/{cid}/report/attach_pdf",
            data={"file": (BytesIO(content), "report.pdf")},
        )

    monkeypatch.setattr("app.case.CaseCore.FILE_FOLDER", str(tmp_path))
    monkeypatch.setitem(app.config, "FILE_UPLOAD_MAX_SIZE", 9)

    assert attach(other_case, b"%PDF-1.7").status_code == 403
    assert attach(own_case, b"%PDF-1.7 too long").status_code == 400
    assert attach(own_case, b"%PDF-1.7").status_code == 200
    with app.app_context():
        attached = File.query.filter_by(name="report.pdf").one()
        assert attached.case_id == own_case
        assert (tmp_path / attached.uuid).read_bytes() == b"%PDF-1.7"


def test_signing_an_edited_report_preserves_the_exact_markdown(client, app, monkeypatch):
    cid = create_case(client, ADMIN, "Case report signing")
    login(client, app, EDITOR)
    endpoint = f"/case/{cid}/report"
    signer = Mock(return_value={
        "signature": "detached signature",
        "signed_by": "test-key",
        "signed_at": "2026-12-03 15:00 UTC",
    })
    monkeypatch.setattr("app.case.case_notes.sign_text", signer)
    monkeypatch.setitem(app.config, "GPG_KEY_ID", "")

    markdown = "# Edited report\r\n\r\nCafé \U0001F9EA  \r\n"
    assert b'id="btn-sign-draft"' not in client.get(endpoint).data
    assert client.post(f"{endpoint}/sign", json={"markdown": markdown}).status_code == 409
    signer.assert_not_called()

    monkeypatch.setitem(app.config, "GPG_KEY_ID", "test-key")
    assert b'id="btn-sign-draft"' in client.get(endpoint).data
    response = client.post(f"{endpoint}/sign", json={"markdown": markdown})

    assert response.status_code == 200
    assert response.json == signer.return_value
    signer.assert_called_once_with(markdown)


def test_signing_requires_report_access_and_a_nonempty_draft(client, app, monkeypatch):
    public = create_case(client, ADMIN, "Public case")
    private = create_case(client, ADMIN, "Private case", private=True)
    monkeypatch.setitem(app.config, "GPG_KEY_ID", "test-key")
    signer = Mock()
    monkeypatch.setattr("app.case.case_notes.sign_text", signer)

    endpoint = f"/case/{public}/report/sign"
    assert client.post(endpoint, json={"markdown": "# Report"}).status_code == 302
    login(client, app, "read_api_key")
    assert client.post(endpoint, json={"markdown": "# Report"}).status_code == 403
    login(client, app, EDITOR)
    assert client.post(f"/case/{private}/report/sign", json={"markdown": "# Report"}).status_code == 403
    for data in ({}, {"markdown": 42}, {"markdown": " \n\t"}, ["# Report"]):
        assert client.post(endpoint, json=data).status_code == 400
    signer.assert_not_called()
