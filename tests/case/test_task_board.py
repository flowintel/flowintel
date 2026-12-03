# Task board of a case (GET /case/<cid>/task_board) and the status rules it relies on
# (TaskCore.allowed_status_ids), also checked by the status change routes.
import uuid
from datetime import datetime, timezone

import pytest
from flask.sessions import SecureCookieSessionInterface

from app.db_class.db import Case, Case_Org, Status, Task, User, db


def login(client, app, key):
    app.session_interface = SecureCookieSessionInterface()
    with app.app_context():
        login_id = User.query.filter_by(api_key=key + "_api_key").one().get_id()
    with client.session_transaction() as session:
        session["_user_id"] = login_id
        session["_fresh"] = True


def make_case(client, app, privileged=False, orgs_of=(), status="Created", is_private=False):
    """A case created by the editor, with one task in `status`; orgs of the given users added."""
    response = client.post("/api/case/create", headers={"X-API-KEY": "editor_api_key"},
                           json={"title": f"Board case {uuid.uuid4()}"})
    assert response.status_code == 201
    cid = response.json["case_id"]
    with app.app_context():
        case = db.session.get(Case, cid)
        case.privileged_case = privileged
        case.is_private = is_private
        for key in orgs_of:
            user = User.query.filter_by(api_key=key + "_api_key").one()
            if not Case_Org.query.filter_by(case_id=cid, org_id=user.org_id).first():
                db.session.add(Case_Org(case_id=cid, org_id=user.org_id))
        statuses = {s.name: s.id for s in Status.query.all()}
        now = datetime.now(timezone.utc)
        task = Task(case_id=cid, title="Board task", uuid=str(uuid.uuid4()), status_id=statuses[status],
                    completed=False, case_order_id=1, creation_date=now, last_modif=now)
        db.session.add(task)
        case.nb_tasks = 1
        db.session.commit()
        return cid, task.id, statuses


def board(client, cid):
    response = client.get(f"/case/{cid}/task_board")
    return response


def test_board_lists_tasks_with_allowed_statuses(client, app):
    cid, tid, statuses = make_case(client, app)
    login(client, app, "editor")
    response = board(client, cid)
    assert response.status_code == 200
    assert response.json["can_edit"] is True
    task = response.json["tasks"][0]
    assert task["id"] == tid
    # normal case: every other status
    assert set(task["allowed_status_ids"]) == set(statuses.values()) - {statuses["Created"]}


def test_board_read_only_user_cannot_move(client, app):
    cid, _, _ = make_case(client, app, orgs_of=("read",))
    login(client, app, "read")
    response = board(client, cid)
    assert response.status_code == 200
    assert response.json["can_edit"] is False
    assert response.json["tasks"][0]["allowed_status_ids"] == []


def test_board_private_case_denied_to_outsider(client, app):
    cid, _, _ = make_case(client, app, is_private=True)
    login(client, app, "queuer")
    assert board(client, cid).status_code == 403


def test_board_unknown_case(client, app):
    login(client, app, "editor")
    assert board(client, 99999).status_code == 404


def test_board_queuer_limited_statuses(client, app):
    cid, _, statuses = make_case(client, app, privileged=True, orgs_of=("queuer",), status="Approved")
    login(client, app, "queuer")
    allowed = set(board(client, cid).json["tasks"][0]["allowed_status_ids"])
    assert allowed == {statuses["Created"], statuses["Ongoing"], statuses["Request Review"]}


def test_board_requested_task_approver_only_approve_or_reject(client, app):
    cid, _, statuses = make_case(client, app, privileged=True, orgs_of=("queuer", "queue_admin"), status="Requested")
    login(client, app, "queue_admin")
    allowed = set(board(client, cid).json["tasks"][0]["allowed_status_ids"])
    assert allowed == {statuses["Approved"], statuses["Rejected"]}
    login(client, app, "queuer")
    assert board(client, cid).json["tasks"][0]["allowed_status_ids"] == []


@pytest.mark.parametrize("mode", ["browser", "api"])
def test_queuer_cannot_skip_the_workflow(client, app, mode):
    """A queuer cannot move an approved task to Approved/Rejected/Requested by himself (drag and drop or API)."""
    cid, tid, statuses = make_case(client, app, privileged=True, orgs_of=("queuer",), status="Ongoing")
    for target in ("Rejected", "Requested", "Approved"):
        if mode == "browser":
            login(client, app, "queuer")
            response = client.post(f"/case/{cid}/change_task_status/{tid}", json={"status": statuses[target]})
        else:
            response = client.post(f"/api/task/{tid}/change_status", headers={"X-API-KEY": "queuer_api_key"},
                                   json={"status_id": statuses[target]})
        assert response.status_code == 403, target
    with app.app_context():
        assert db.session.get(Task, tid).status_id == statuses["Ongoing"]


def test_queuer_can_submit_for_review(client, app):
    cid, tid, statuses = make_case(client, app, privileged=True, orgs_of=("queuer",), status="Ongoing")
    login(client, app, "queuer")
    response = client.post(f"/case/{cid}/change_task_status/{tid}", json={"status": statuses["Request Review"]})
    assert response.status_code == 200
    with app.app_context():
        assert db.session.get(Task, tid).status_id == statuses["Request Review"]


def test_add_task_from_board_column(client, app):
    """'Add a task' of an empty column: the new task goes in that status, back to the board."""
    cid, _, statuses = make_case(client, app)
    login(client, app, "editor")
    response = client.post(f"/case/{cid}/create_task?status={statuses['Ongoing']}&from=board",
                           data={"title": "From the board", "template_select": []})
    assert response.status_code == 302
    assert response.headers["Location"].endswith(f"/case/{cid}?task_view=board")
    with app.app_context():
        task = Task.query.filter_by(case_id=cid, title="From the board").one()
        assert task.status_id == statuses["Ongoing"]


def test_add_task_from_board_column_respects_rights(client, app):
    """A queuer cannot create a task straight into Approved from the board."""
    cid, _, statuses = make_case(client, app, privileged=True, orgs_of=("queuer",))
    login(client, app, "queuer")
    client.post(f"/case/{cid}/create_task?status={statuses['Approved']}&from=board",
                data={"title": "Skip approval", "template_select": []})
    with app.app_context():
        task = Task.query.filter_by(case_id=cid, title="Skip approval").one()
        assert task.status_id == statuses["Requested"]
