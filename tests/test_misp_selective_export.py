import json
from unittest.mock import Mock

import pytest
from flask import Flask
from pymisp import MISPAttribute, MISPEvent

from app.db_class.db import Case, Case_Connector_Instance, Connector, Connector_Instance, db
from app.modules.send_to import misp_event, misp_event_partial, misp_event_task, misp_object_event
from app.utils.utils import get_modules_list


@pytest.fixture
def export_case():
    return {
        "id": 20,
        "uuid": "f83bf527-8d15-4f66-95bf-a255183fe50c",
        "title": "local-case-title",
        "description": "local-case-description",
        "notes": "local-case-notes",
        "tags": [],
        "clusters": [],
        "files": [],
        "objects": [],
        "standalone_attributes": [],
        "tasks": [
            {
                "uuid": "16f59cab-cab0-429b-b45f-f65e7e24488f",
                "title": "selected-task-title",
                "description": "selected-task-description",
                "notes": [{
                    "uuid": "d17be68f-c6dc-4839-86b4-aca4db01139a",
                    "note": "selected-task-note",
                    "task_uuid": "16f59cab-cab0-429b-b45f-f65e7e24488f",
                }],
                "urls_tools": [{
                    "uuid": "e94a154b-452f-4ce7-bdad-381c58dbca7f",
                    "name": "selected-task-resource",
                    "task_uuid": "16f59cab-cab0-429b-b45f-f65e7e24488f",
                }],
            },
            {"uuid": "9d5276c2-be23-4782-a4d1-1bfa51b532b0", "title": "unselected-task-title"},
        ],
    }


@pytest.fixture
def instance():
    return {"id": 1, "url": "https://misp.example.invalid", "api_key": "test-key", "identifier": ""}


@pytest.fixture
def remote(monkeypatch):
    client = Mock()

    def accept_event(event, **kwargs):
        event.id = "10"
        return event

    client.add_event.side_effect = accept_event
    for module in (misp_event, misp_event_task, misp_object_event):
        monkeypatch.setattr(module, "PyMISP", Mock(return_value=client))
    with Flask(__name__).app_context():
        yield client


@pytest.mark.parametrize("payload", [
    None,
    {"selected_case_fields": [], "selected_tasks": []},
    {"selected_case_fields": "notes"},
    {"selected_tasks": [{"uuid": "unknown-task"}]},
    {"selected_tasks": [{"uuid": "16f59cab-cab0-429b-b45f-f65e7e24488f", "include_notes": "false"}]},
])
def test_invalid_or_empty_partial_export_stops_before_misp(remote, instance, export_case, payload):
    result = misp_event_partial.handler(instance, export_case, None, payload=payload)

    assert "message" in result
    assert remote.mock_calls == []


@pytest.mark.parametrize("module", [misp_event_partial, misp_event_task, misp_event])
def test_selective_export_honors_case_fields_and_tasks(remote, instance, export_case, module):
    payload = {
        "selected_case_fields": ["description"],
        "selected_tasks": [{"uuid": export_case["tasks"][0]["uuid"]}],
        "event_info": "Approved event name",
        "distribution": 1,
    }

    assert "identifier" in module.handler(instance, export_case, None, payload=payload)
    event = remote.add_event.call_args.args[0]
    outgoing = event.to_json()
    assert event.info == "Approved event name"
    assert int(event.distribution) == 1
    assert "local-case-description" in outgoing and "selected-task-title" in outgoing
    assert all(value not in outgoing for value in (
        "local-case-title", "local-case-notes", "unselected-task-title", "selected-task-note", "selected-task-resource",
    ))
    remote.add_event_report.assert_not_called()


def test_explicit_case_notes_use_a_heading_without_the_deselected_title(remote, instance, export_case):
    result = misp_event_partial.handler(instance, export_case, None, payload={"selected_case_fields": ["notes"]})

    assert "identifier" in result
    event = remote.add_event.call_args.args[0]
    assert event.info == "Flowintel export"
    assert int(event.distribution) == 0
    assert "local-case-notes" in event.to_json()
    assert "local-case-title" not in event.to_json()
    report = remote.add_event_report.call_args.args[1]
    assert "local-case-notes" in report["content"]
    assert "local-case-title" not in report["content"]


def test_linked_partial_export_updates_selected_fields_without_echoing_remote_notes(remote, instance, export_case):
    stored = MISPEvent(info="previous-title", distribution=2)
    stored.id = "22"
    instance["identifier"] = stored.uuid
    case_object = misp_event.create_case(export_case | {"notes": "previous-notes", "title": "previous-case-title"})
    stored.add_object(case_object)
    stored.add_event_report("Unrelated report", "previous-report-content")
    remote.get_event.return_value = stored
    remote.update_event.return_value = stored

    result = misp_event_partial.handler(instance, export_case, None, payload={"selected_case_fields": ["title"]})

    assert result == {"identifier": stored.uuid}
    sent = json.loads(remote.update_event.call_args.args[0].to_json())
    assert "info" not in sent and "distribution" not in sent and "EventReport" not in sent
    assert sent["Object"][0]["uuid"] == case_object.uuid
    assert [(a["object_relation"], a["value"]) for a in sent["Object"][0]["Attribute"]] == [("title", "local-case-title")]
    assert "previous-notes" in stored.to_json()
    remote.update_event_report.assert_not_called()


@pytest.mark.parametrize("module", [misp_event_partial, misp_object_event])
def test_extended_event_uses_explicit_sharing_group(remote, instance, export_case, module):
    base = MISPEvent(info="base", distribution=1)
    instance["identifier"] = base.uuid
    remote.get_event.return_value = base
    remote.update_event.side_effect = remote.add_event.side_effect
    payload = {
        "create_extended_event": True, "event_info": "Shared extension",
        "distribution": 4, "sharing_group_id": 12,
    }
    if module is misp_event_partial:
        payload["selected_case_fields"] = ["description"]

    assert "identifier" in module.handler(instance, export_case, None, payload=payload)
    event = remote.add_event.call_args.args[0]
    assert event.info == "Shared extension" and event.extends_uuid == base.uuid
    assert int(event.distribution) == 4 and int(event.sharing_group_id) == 12


@pytest.mark.parametrize("options", [
    {"distribution": True}, {"distribution": 5}, {"distribution": 4}, {"distribution": 0, "sharing_group_id": 12},
    {"create_extended_event": "false"},
])
def test_invalid_distribution_is_rejected_before_misp(remote, instance, export_case, options):
    result = misp_event_partial.handler(
        instance, export_case, None, payload={"selected_case_fields": ["description"], **options},
    )
    assert "message" in result
    assert remote.mock_calls == []


def test_standalone_only_export_omits_objects_and_uses_chosen_distribution(remote, instance, export_case):
    export_case["objects"] = [{"id": 2, "name": "unselected-object"}]
    export_case["standalone_attributes"] = [{"id": 3, "type": "text", "value": "selected-value"}]
    attribute = MISPAttribute()
    attribute.from_dict(type="text", value="selected-value")
    remote.add_attribute.return_value = attribute
    payload = {"selected_standalone_attrs": [3], "event_info": "Identifiers", "distribution": 3}

    assert "identifier" in misp_object_event.handler(instance, export_case, None, payload=payload)
    outgoing = remote.add_event.call_args.args[0]
    assert outgoing.info == "Identifiers" and int(outgoing.distribution) == 3
    remote.add_object.assert_not_called()
    assert remote.add_attribute.call_args.args[1].value == "selected-value"


def test_linked_event_distribution_is_not_changed_by_a_send(remote, instance, export_case):
    instance["identifier"] = "42"
    result = misp_event_partial.handler(
        instance, export_case, None, payload={"selected_case_fields": ["notes"], "distribution": 3},
    )
    assert "message" in result
    assert remote.mock_calls == []


def test_explicit_full_export_still_includes_case_title_and_notes(remote, instance, export_case):
    export_case["tasks"] = []

    assert "identifier" in misp_event.handler(instance, export_case, None)
    event = remote.add_event.call_args.args[0]
    assert event.info == "Case: local-case-title"
    assert "local-case-notes" in remote.add_event_report.call_args.args[1]["content"]


def test_selective_export_api_passes_options_and_leaves_note_variables_literal(client, app, remote, monkeypatch):
    headers = {"X-API-KEY": "admin_api_key"}
    response = client.post("/api/case/create", headers=headers, json={"title": "case-title-to-omit"})
    assert response.status_code == 201
    case_id = response.json["case_id"]
    with app.app_context():
        db.session.get(Case, case_id).notes = "Context: @this.case.title"
        connector = Connector(name="MISP")
        db.session.add(connector)
        db.session.flush()
        instance = Connector_Instance(
            name="Global MISP", url="https://misp.example.invalid", connector_id=connector.id,
            sharing_scope="global", global_api_key="test-key",
        )
        db.session.add(instance)
        db.session.flush()
        link = Case_Connector_Instance(case_id=case_id, instance_id=instance.id)
        db.session.add(link)
        db.session.commit()
        link_id = link.id

    modules, _ = get_modules_list()
    monkeypatch.setattr(modules["misp_event"], "PyMISP", Mock(return_value=remote))
    response = client.post(f"/api/case/{case_id}/call_module_case", headers=headers, json={
        "module": "misp_event_partial", "instance_id": link_id,
        "selected_case_fields": ["notes"], "event_info": "Reviewed event", "distribution": 1,
    })

    assert response.status_code == 200
    event = remote.add_event.call_args.args[0]
    assert event.info == "Reviewed event" and int(event.distribution) == 1
    outgoing = event.to_json()
    assert "Context: @this.case.title" in outgoing
    assert "case-title-to-omit" not in outgoing
