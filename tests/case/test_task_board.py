# Task board of a case (GET /case/<cid>/task_board) and the status rules it relies on
# (TaskCore.allowed_status_ids), also checked by the status change routes.
import uuid
from datetime import datetime, timezone

import pytest
from flask.sessions import SecureCookieSessionInterface
from sqlalchemy import event

from app.db_class.db import (
    Case, Case_Org, Custom_Tags, File, Status, Subtask, Tags, Task, Task_Custom_Tags,
    Task_Tags, Task_User, User, db,
)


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


@pytest.mark.parametrize(("key", "privileged", "may_reopen"), [
    ("queue_admin", True, False),
    ("caseadmin", True, True),
    ("editor", False, True),
])
def test_board_destinations_respect_parent_case_reopening(client, app, key, privileged, may_reopen):
    cid, tid, statuses = make_case(client, app, privileged=privileged, orgs_of=(key,), status="Finished")
    with app.app_context():
        db.session.get(Case, cid).completed = True
        db.session.get(Task, tid).completed = True
        db.session.commit()

    login(client, app, key)
    task = board(client, cid).json["tasks"][0]
    assert set(task["allowed_status_ids"]) == (set(statuses.values()) - {statuses["Finished"]} if may_reopen else set())
    response = client.post(f"/case/{cid}/change_task_status/{tid}", json={"status": statuses["Ongoing"]})
    assert response.status_code == (200 if may_reopen else 403)


def test_board_loads_related_data_without_queries_per_task(client, app):
    cid, tid, statuses = make_case(client, app)
    with app.app_context():
        editor = User.query.filter_by(api_key="editor_api_key").one()
        tag = Tags(name="test:board")
        custom_tag = Custom_Tags(name="Board custom tag")
        db.session.add_all([tag, custom_tag])
        db.session.flush()
        db.session.add_all([
            Task_User(task_id=tid, user_id=editor.id),
            Task_Tags(task_id=tid, tag_id=tag.id),
            Task_Custom_Tags(task_id=tid, custom_tag_id=custom_tag.id),
            File(task_id=tid, name="evidence.txt", uuid=str(uuid.uuid4())),
            Subtask(task_id=tid, description="Open"),
            Subtask(task_id=tid, description="Complete", completed=True),
        ])
        db.session.commit()
        editor_id = editor.id
        engine = db.engine

    def load_with_query_count():
        selects = []

        def count_select(conn, cursor, statement, params, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                selects.append(statement)

        event.listen(engine, "before_cursor_execute", count_select)
        try:
            response = board(client, cid)
        finally:
            event.remove(engine, "before_cursor_execute", count_select)
        assert response.status_code == 200
        return response.json["tasks"], len(selects)

    login(client, app, "editor")
    one_task, small_count = load_with_query_count()
    with app.app_context():
        db.session.add_all([
            Task(case_id=cid, title=f"Board task {i}", uuid=str(uuid.uuid4()),
                 case_order_id=i, status_id=statuses["Created"])
            for i in range(2, 101)
        ])
        db.session.commit()

    tasks, large_count = load_with_query_count()
    assert len(tasks) == 100
    assert large_count == small_count
    assert tasks[0] == one_task[0]
    assert [user["id"] for user in tasks[0]["users"]] == [editor_id]
    assert tasks[0]["is_current_user_assigned"]
    assert [tag["name"] for tag in tasks[0]["tags"]] == ["test:board"]
    assert [tag["name"] for tag in tasks[0]["custom_tags"]] == ["Board custom tag"]
    assert (tasks[0]["nb_files"], tasks[0]["nb_subtasks"], tasks[0]["nb_open_subtasks"]) == (1, 2, 1)
    assert tasks[1]["users"] == tasks[1]["tags"] == tasks[1]["custom_tags"] == []
    assert (tasks[1]["nb_files"], tasks[1]["nb_subtasks"], tasks[1]["nb_open_subtasks"]) == (0, 0, 0)


def test_board_detail_is_independent_of_list_filters_and_scoped_to_case(client, app):
    cid, tid, _ = make_case(client, app, is_private=True)
    other_cid, other_tid, _ = make_case(client, app)
    login(client, app, "editor")
    assert client.get(f"/case/{cid}/sort_tasks?q=does-not-match").json["tasks"] == []
    response = client.get(f"/case/{cid}/task_board/{tid}")
    assert response.status_code == 200
    assert response.json["id"] == tid
    assert response.json["title"] == "Board task"
    assert response.json["subtasks"] == []
    assert client.get(f"/case/{cid}/task_board/{other_tid}").status_code == 404
    assert client.get(f"/case/{other_cid}/task_board/{tid}").status_code == 404

    login(client, app, "queuer")
    assert client.get(f"/case/{cid}/task_board/{tid}").status_code == 403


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
