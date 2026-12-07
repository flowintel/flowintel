from . import misp_event


CASE_FIELDS = frozenset({
    "title", "description", "notes", "tags", "clusters", "files", "objects", "standalone_attributes",
})
COLLECTION_FIELDS = ("tags", "clusters", "files", "objects", "standalone_attributes")
TASK_OPTIONS = ("include_notes", "include_resources", "include_description")

module_config = {
    "connector": "misp",
    "case_task": "case",
    "description": "Send selected case fields and tasks to MISP.",
}


def handler(instance, case, user, case_model=None, db_session=None, payload=None):
    """Build the case export from an allowlist before delegating to the MISP writer."""
    payload = payload or {}
    fields = payload.get("selected_case_fields", [])
    tasks = payload.get("selected_tasks", [])
    if not isinstance(fields, list) or any(not isinstance(field, str) or field not in CASE_FIELDS for field in fields):
        return {"message": "Invalid case field selection"}
    if not isinstance(tasks, list):
        return {"message": "Invalid task selection"}
    if not fields and not tasks:
        return {"message": "Select at least one case field or task to send"}

    filtered = {field: case.get(field) for field in ("id", "uuid")}
    for field in ("title", "description", "notes"):
        if field in fields:
            filtered[field] = case.get(field)
    for field in COLLECTION_FIELDS:
        filtered[field] = case.get(field, []) if field in fields else []

    tasks_by_uuid = {task["uuid"]: task for task in case.get("tasks", [])}
    filtered["tasks"] = []
    selected_uuids = set()
    for selection in tasks:
        if not isinstance(selection, dict):
            return {"message": "Invalid task selection"}
        task_uuid = selection.get("uuid")
        if (
            not isinstance(task_uuid, str)
            or task_uuid not in tasks_by_uuid
            or task_uuid in selected_uuids
            or any(option in selection and type(selection[option]) is not bool for option in TASK_OPTIONS)
        ):
            return {"message": "Invalid task selection"}
        selected_uuids.add(task_uuid)
        task = tasks_by_uuid[task_uuid]
        filtered_task = {
            field: task.get(field)
            for field in ("id", "uuid", "title", "creation_date", "deadline", "finish_date", "status")
        }
        filtered_task["tags"] = task.get("tags", [])
        if selection.get("include_description", True):
            filtered_task["description"] = task.get("description")
        filtered_task["notes"] = task.get("notes", []) if selection.get("include_notes") else []
        for field in ("urls_tools", "external_references", "files", "subtasks"):
            filtered_task[field] = task.get(field, []) if selection.get("include_resources") else []
        filtered["tasks"].append(filtered_task)

    return misp_event.handler(
        instance, filtered, user, case_model=case_model, db_session=db_session, payload=payload, selective=True,
    )


def introspection():
    return module_config
