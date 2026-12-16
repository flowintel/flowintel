from flask import request, jsonify, url_for
from flask_login import login_required, current_user

from .case import case_blueprint, check_user_private_case
from .CaseCore import CaseModel
from .timeline_import import import_candidates
from . import common_core as CommonModel
from ..connectors import connectors_core as ConnectorModel
from ..db_class.db import Case_Misp_Object, File, Misp_Object_Instance_Uuid, Task, Task_Misp_Object, Task_Misp_Attribute, Case_Timeline_Event, User, Case_Misp_Sync_Conflict, Case_Misp_Sync_Schedule, db, DATETIME_FORMAT_FULL
from ..decorators import editor_required, misp_editor_required
from ..utils.logger import flowintel_log
from ..utils.utils import get_object_templates, get_object_relationships


def _build_connector_admin_details(case_connector, connect_instance):
    connector = CommonModel.get_connector(connect_instance.connector_id) if connect_instance else None
    user_instance = CommonModel.get_user_instance_by_instance(connect_instance.id) if connect_instance else None
    owner_user = User.query.get(user_instance.user_id) if user_instance else None
    owner_org_id = connect_instance.shared_org_id if connect_instance and connect_instance.shared_org_id else (owner_user.org_id if owner_user else None)
    owner_org = CommonModel.get_org(owner_org_id) if owner_org_id else None

    owner_user_name = None
    if owner_user:
        owner_user_name = " ".join(part for part in [owner_user.first_name, owner_user.last_name] if part) or owner_user.email

    return {
        "case_connector_id": case_connector.id,
        "instance_id": connect_instance.id if connect_instance else None,
        "connector_id": connect_instance.connector_id if connect_instance else None,
        "connector_name": connector.name if connector else None,
        "sharing_scope": connect_instance.effective_sharing_scope if connect_instance else None,
        "shared_org_id": connect_instance.shared_org_id if connect_instance else None,
        "description": connect_instance.description if connect_instance else None,
        "owner_user_name": owner_user_name,
        "owner_org_name": owner_org.name if owner_org else None,
        "owner_org_id": owner_org.id if owner_org else None,
    }


###############
# MISP Object #
###############

def _case_misp_source_files(cid, user):
    if not (user.is_admin() or CommonModel.get_present_in_case(cid, user)):
        return {}

    scope = db.and_(File.case_id == cid, File.task_id.is_(None))
    if not user.read_only():
        scope = db.or_(scope, File.task_id.in_(db.select(Task.id).where(Task.case_id == cid)))
    files = (File.query.join(Case_Misp_Object, File.uuid == Case_Misp_Object.source_file_uuid)
             .filter(Case_Misp_Object.case_id == cid, File.is_listed, scope))
    return {
        file.uuid: {
            "id": file.id,
            "name": file.name,
            "task_id": file.task_id,
            "download_url": (url_for("case.task.download_file", tid=file.task_id, fid=file.id) if file.task_id
                             else url_for("case.download_case_file", cid=cid, fid=file.id)),
        }
        for file in files
    }


@case_blueprint.route("/<int:cid>/get_case_misp_object", methods=['GET'])
@login_required
def get_case_misp_object(cid):
    """Get case list of misp object"""
    case = CommonModel.get_case(cid)
    if case:
        if not check_user_private_case(case):
            flowintel_log("audit", 403, "Get MISP objects of a case: Private case: Permission denied", User=current_user.email, CaseId=cid)
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        
        misp_object = CaseModel.get_misp_object_by_case(cid)
        source_files = _case_misp_source_files(cid, current_user)
        loc_object = list()
        for object in misp_object:
            loc_attr_list = list()
            for attribute in object.attributes:
                res = CaseModel.check_correlation_attr(cid, attribute, current_user)
                loc_attr = attribute.to_json()
                loc_attr["correlation_list"] = res
                loc_attr_list.append(loc_attr)

            # Collect synced instance info for badge display
            loc_object.append({
                "object_name": object.name,
                "attributes": loc_attr_list,
                "object_id": object.id,
                "object_instance_uuid": object.uuid,
                "object_uuid": object.template_uuid,
                "source_file": source_files.get(object.source_file_uuid),
                "object_creation_date": object.creation_date.strftime(DATETIME_FORMAT_FULL),
                "object_last_modif": object.last_modif.strftime(DATETIME_FORMAT_FULL),
                "synced_instances": CaseModel.serialize_object_synced_instances(cid, object.id, current_user),
                # Mark whether this object already has a timeline event
                "is_imported": True if Case_Timeline_Event.query.filter_by(case_id=int(cid), misp_object_id=object.id).first() else False
                ,
                # Tasks assigned to this object
                "tasks": [
                    {"id": t.task_id, "title": (Task.query.get(t.task_id).title if Task.query.get(t.task_id) else None)}
                    for t in Task_Misp_Object.query.filter_by(misp_object_id=object.id).all()
                ],
                "references": [
                    ref.to_json()
                    for ref in CaseModel.get_misp_object_references_from_object(cid, object.id)
                ],
                "referenced_by": [
                    ref.to_json()
                    for ref in CaseModel.get_misp_object_references_to_object(cid, object.id)
                ]
            })
        return {"misp-object": loc_object}
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/get_correlation_attr/<int:aid>", methods=['GET'])
@login_required
def get_correlation_attr(cid, aid):
    case = CommonModel.get_case(cid)
    if not case:
        return {"correlation_list": []}, 200
    if not check_user_private_case(case):
        return {"correlation_list": []}, 200
    attribute = CaseModel.get_misp_attribute(aid)
    res = CaseModel.check_correlation_attr(cid, attribute, current_user)
    return {"correlation_list": res}, 200


@case_blueprint.route("/get_misp_object", methods=['GET'])
@login_required
def get_misp_object():
    """Get list of misp object"""
    return {"misp-object": get_object_templates()}, 200


@case_blueprint.route("/get_misp_object_relationships", methods=['GET'])
@login_required
def get_misp_object_relationships():
    """Get list of MISP object relationship types"""
    return {"relationships": get_object_relationships()}, 200


@case_blueprint.route("/get_misp_attribute_types", methods=['GET'])
@login_required
def get_misp_attribute_types():
    """Return list of MISP attribute types (for frontend dropdowns)"""
    # Return the cached canonical types. Use ?force=1 to rebuild cache.
    force = request.args.get('force', '').lower() in ('1', 'true', 'yes')
    try:
        types = CaseModel.get_misp_attribute_types(force=force)
        return jsonify({"types": types}), 200
    except Exception as e:
        flowintel_log('error', 500, 'Failed to build attribute types from templates', error=str(e))
        return jsonify({"types": []}), 200


@case_blueprint.route("/<cid>/create_misp_object", methods=['POST'])
@login_required
@editor_required
def create_misp_object(cid):
    """Create misp object"""
    if CommonModel.get_case(cid):
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if "object-template" in request.json:
                if "attributes" in request.json:
                    try:
                        CaseModel.create_misp_object(cid, request.json, current_user)
                    except PermissionError as error:
                        return {"message": str(error), "toast_class": "warning-subtle"}, 403
                    sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
                    flowintel_log("audit", 200, "MISP object created", User=current_user.email, CaseId=cid, ObjectTemplate=request.json["object-template"])
                    return CaseModel.with_misp_automation_message({"message": "Object created", "toast_class": "success-subtle"}, sync_result), 200
                return {"message": "Need to pass 'attributes'", "toast_class": "warning-subtle"}, 400
            return {"message": "Need to pass 'object-template'", "toast_class": "warning-subtle"}, 400
        flowintel_log("audit", 403, "Create MISP object: Action not allowed", User=current_user.email, CaseId=cid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/misp_object/<int:oid>/references", methods=['POST'])
@login_required
@editor_required
def create_misp_object_reference(cid, oid):
    """Create a relationship from one MISP object to another MISP entity in this case."""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Create MISP object relationship: Action not allowed", User=current_user.email, CaseId=cid, ObjectId=oid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    data = request.get_json(silent=True) or {}
    referenced_type = data.get("referenced_type") or data.get("target_type") or "object"
    referenced_id = data.get("referenced_attribute_id") if referenced_type in ("attribute", "misp_attribute") else data.get("referenced_object_id")
    if referenced_id is None:
        referenced_id = data.get("referenced_id")
    result, status = CaseModel.create_misp_object_reference(
        cid,
        oid,
        referenced_id,
        data.get("relationship_type"),
        current_user,
        comment=data.get("comment", ""),
        referenced_type=referenced_type,
    )
    if status in (200, 201):
        sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
        result = CaseModel.with_misp_automation_message(result, sync_result)
        flowintel_log("audit", status, "MISP object relationship created", User=current_user.email, CaseId=cid, ObjectId=oid)
    return result, status


@case_blueprint.route("/<int:cid>/misp_object_reference/<int:reference_id>", methods=['DELETE'])
@login_required
@editor_required
def delete_misp_object_reference(cid, reference_id):
    """Delete a relationship between case MISP entities."""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Delete MISP object relationship: Action not allowed", User=current_user.email, CaseId=cid, ReferenceId=reference_id)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    result, status = CaseModel.delete_misp_object_reference(cid, reference_id, current_user)
    if status == 200:
        sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
        result = CaseModel.with_misp_automation_message(result, sync_result)
        flowintel_log("audit", 200, "MISP object relationship deleted", User=current_user.email, CaseId=cid, ReferenceId=reference_id)
    return result, status


@case_blueprint.route("/<cid>/delete_object/<oid>", methods=['POST'])
@login_required
@editor_required
def delete_object(cid, oid):
    """Delete an object from case"""
    if CommonModel.get_case(cid):
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            try:
                deleted = CaseModel.delete_object(cid, oid, current_user)
            except PermissionError as error:
                return {"message": str(error), "toast_class": "warning-subtle"}, 403
            if deleted:
                sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
                flowintel_log("audit", 200, "MISP object deleted", User=current_user.email, CaseId=cid, ObjectId=oid)
                return CaseModel.with_misp_automation_message({"message": "Object deleted", "toast_class": "success-subtle"}, sync_result), 200
            return {"message": "Object not found in this case", "toast_class": "warning-subtle"}, 404
        flowintel_log("audit", 403, "Delete MISP object: Action not allowed", User=current_user.email, CaseId=cid, ObjectId=oid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<cid>/add_attributes/<oid>", methods=['POST'])
@login_required
@editor_required
def add_attributes(cid, oid):
    """Add attributes to an existing object"""
    if CommonModel.get_case(cid):
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if "object-template" in request.json:
                if "attributes" in request.json:
                    if CaseModel.add_attributes_object(cid, oid, request.json, current_user):
                        sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
                        flowintel_log("audit", 200, "Attributes added to MISP object", User=current_user.email, CaseId=cid, ObjectId=oid)
                        return CaseModel.with_misp_automation_message({"message": "Attribute added", "toast_class": "success-subtle"}, sync_result), 200
                    return {"message": "Object not found in this case", "toast_class": "warning-subtle"}, 404
                return {"message": "Need to pass 'attributes'", "toast_class": "warning-subtle"}, 400
            return {"message": "Need to pass 'object-template'", "toast_class": "warning-subtle"}, 400
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<cid>/misp_object/<oid>/edit_attr/<aid>", methods=['POST'])
@login_required
@editor_required
def edit_attr(cid, oid, aid):
    """Edit misp object"""
    if CommonModel.get_case(cid):
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if "value" in request.json:
                if "type" in request.json:
                    flowintel_log("audit", 200, "Edit attribute of MISP object", User=current_user.email, CaseId=cid, ObjectId=oid, AttributeId=aid)
                    result, status = CaseModel.edit_attr(cid, oid, aid, request.json, current_user)
                    if status == 200:
                        sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
                        result = CaseModel.with_misp_automation_message(result, sync_result)
                    return result, status
                return {"message": "Need to pass 'value'", "toast_class": "warning-subtle"}, 400
            return {"message": "Need to pass 'type'", "toast_class": "warning-subtle"}, 400
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<cid>/misp_object/<oid>/delete_attribute/<aid>", methods=['POST'])
@login_required
@editor_required
def delete_attribute(cid, oid, aid):
    """Delete an object from case"""
    if CommonModel.get_case(cid):
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            flowintel_log("audit", 200, "Delete attribute of MISP object", User=current_user.email, CaseId=cid, ObjectId=oid, AttributeId=aid)
            result, status = CaseModel.delete_attribute(cid, oid, aid, current_user)
            if status == 200:
                sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
                result = CaseModel.with_misp_automation_message(result, sync_result)
            return result, status
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<cid>/nb_objects", methods=['GET'])
@login_required
def nb_objects(cid):
    """Return nb of misp objects"""
    case = CommonModel.get_case(cid)
    if case:
        if not check_user_private_case(case):
            flowintel_log("audit", 403, "Get number of MISP objects of a case: Private case: Permission denied", User=current_user.email, CaseId=cid)
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        return {"nb_objects": len(CaseModel.get_misp_object_by_case(cid))}, 200
    return {"message": "Case not found"}, 404


@case_blueprint.route("/<int:cid>/misp_object/<int:oid>/set_tasks", methods=['POST'])
@login_required
@editor_required
def set_misp_object_tasks(cid, oid):
    """Assign tasks to a MISP object (replace current assignments)."""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Set MISP object tasks: Action not allowed", User=current_user.email, CaseId=cid, ObjectId=oid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    misp_object = CaseModel.get_misp_object(oid)
    if not misp_object or int(misp_object.case_id) != int(cid):
        return {"message": "Object not found in this case", "toast_class": "warning-subtle"}, 404

    task_ids = request.json.get('task_ids', []) if request.is_json else []
    if not isinstance(task_ids, list):
        return {"message": "task_ids must be a list", "toast_class": "warning-subtle"}, 400

    # Normalize and validate tasks
    valid_new_ids = set()
    for tid in task_ids:
        try:
            tid_int = int(tid)
        except Exception:
            continue
        t = Task.query.get(tid_int)
        if t and int(t.case_id) == int(cid):
            valid_new_ids.add(tid_int)

    # Current assignments
    existing_links = Task_Misp_Object.query.filter_by(misp_object_id=oid).all()
    existing_ids = set([l.task_id for l in existing_links])

    to_add = valid_new_ids - existing_ids
    to_remove = existing_ids - valid_new_ids

    try:
        CaseModel.check_task_link_permissions(to_add | to_remove, current_user)
    except PermissionError as error:
        return {"message": str(error), "toast_class": "warning-subtle"}, 403

    try:
        for tid in to_add:
            link = Task_Misp_Object(task_id=tid, misp_object_id=oid)
            db.session.add(link)
        if to_remove:
            Task_Misp_Object.query.filter(Task_Misp_Object.misp_object_id == oid, Task_Misp_Object.task_id.in_(list(to_remove))).delete(synchronize_session=False)
        db.session.commit()

        CommonModel.save_history(case.uuid, current_user, f"Updated tasks for MISP object {misp_object.id}")
        CommonModel.update_last_modif(cid)
        return {"message": "Tasks updated", "toast_class": "success-subtle"}, 200
    except Exception:
        db.session.rollback()
        return {"message": "Error updating tasks", "toast_class": "danger-subtle"}, 500


##############################
# Standalone MISP Attributes #
##############################

@case_blueprint.route("/<int:cid>/get_case_misp_attributes", methods=['GET'])
@login_required
def get_case_misp_attributes(cid):
    case = CommonModel.get_case(cid)
    if not case or not check_user_private_case(case):
        return {"message": "No case found", "toast_class": "warning-subtle"}, 404
    attrs = CaseModel.get_standalone_attributes_by_case(cid)
    result = []
    for attr in attrs:
        loc = attr.to_json()
        loc["correlation_list"] = CaseModel.check_correlation_attr(cid, attr, current_user)
        loc["is_imported"] = True if Case_Timeline_Event.query.filter_by(case_id=int(cid), misp_object_id=-int(attr.id)).first() else False
        loc["synced_instances"] = CaseModel.serialize_attribute_synced_instances(cid, attr.id, current_user)
        loc["tasks"] = [
            {"id": t.task_id, "title": (Task.query.get(t.task_id).title if Task.query.get(t.task_id) else None)}
            for t in Task_Misp_Attribute.query.filter_by(misp_attribute_id=attr.id).all()
        ]
        result.append(loc)
    return jsonify({"attributes": result})


@case_blueprint.route("/<int:cid>/misp_attribute/<int:aid>/set_tasks", methods=['POST'])
@login_required
@editor_required
def set_misp_attribute_tasks(cid, aid):
    """Assign tasks to a standalone MISP attribute (replace current assignments)."""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Set MISP attribute tasks: Action not allowed", User=current_user.email, CaseId=cid, AttributeId=aid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    task_ids = request.json.get('task_ids', []) if request.is_json else []
    return CaseModel.set_standalone_attribute_tasks(cid, aid, task_ids, current_user)


@case_blueprint.route("/<int:cid>/create_misp_attribute", methods=['POST'])
@login_required
@editor_required
@misp_editor_required
def create_misp_attribute(cid):
    case = CommonModel.get_case(cid)
    if not case or not check_user_private_case(case):
        return {"message": "No case found", "toast_class": "warning-subtle"}, 404
    if not (CommonModel.get_present_in_case(case.id, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Create MISP attribute: Org not assigned to case", User=current_user.email, CaseId=case.id)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    data = request.get_json()
    if not data:
        return {"message": "No data provided", "toast_class": "warning-subtle"}, 400
    if not data.get("value"):
        return {"message": "Value is required", "toast_class": "warning-subtle"}, 400
    if not data.get("type"):
        return {"message": "Type is required", "toast_class": "warning-subtle"}, 400
    try:
        attr = CaseModel.create_standalone_attribute(cid, data, current_user)
    except PermissionError as error:
        return {"message": str(error), "toast_class": "warning-subtle"}, 403
    sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
    return CaseModel.with_misp_automation_message({"message": "Attribute created", "toast_class": "success-subtle", "attribute": attr.to_json()}, sync_result), 201


@case_blueprint.route("/<int:cid>/misp_attribute/<int:aid>/edit_misp_attribute", methods=['POST'])
@login_required
@editor_required
@misp_editor_required
def edit_misp_attribute(cid, aid):
    case = CommonModel.get_case(cid)
    if not case or not check_user_private_case(case):
        return {"message": "No case found", "toast_class": "warning-subtle"}, 404
    if not (CommonModel.get_present_in_case(case.id, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Edit MISP attribute: Org not assigned to case", User=current_user.email, CaseId=case.id)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    data = request.get_json()
    if not data:
        return {"message": "No data provided", "toast_class": "warning-subtle"}, 400
    result, status = CaseModel.edit_standalone_attr(cid, aid, data, current_user)
    if status == 200:
        sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
        result = CaseModel.with_misp_automation_message(result, sync_result)
    return result, status


@case_blueprint.route("/<int:cid>/misp_attribute/<int:aid>/delete_misp_attribute", methods=['POST'])
@login_required
@editor_required
@misp_editor_required
def delete_misp_attribute(cid, aid):
    case = CommonModel.get_case(cid)
    if not case or not check_user_private_case(case):
        return {"message": "No case found", "toast_class": "warning-subtle"}, 404
    if not (CommonModel.get_present_in_case(case.id, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Delete MISP attribute: Org not assigned to case", User=current_user.email, CaseId=case.id)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    result, status = CaseModel.delete_standalone_attr(cid, aid, current_user)
    if status == 200:
        sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
        result = CaseModel.with_misp_automation_message(result, sync_result)
    return result, status


############
# Timeline #
############

@case_blueprint.route("/<int:cid>/get_timeline_events", methods=['GET'])
@login_required
def get_timeline_events(cid):
    """Get all timeline events for a case"""
    case = CommonModel.get_case(cid)
    if case:
        if not check_user_private_case(case):
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        events = CaseModel.get_timeline_events(cid)
        return {"events": [e.to_json() for e in events]}, 200
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/create_timeline_event", methods=['POST'])
@login_required
@editor_required
def create_timeline_event(cid):
    """Create a new timeline event"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if "date_text" in request.json and "description" in request.json:
                date_text = (request.json["date_text"] or "").strip()
                description = (request.json["description"] or "").strip()
                if not date_text:
                    return {"message": "Date/time is required", "toast_class": "warning-subtle"}, 400
                if not description:
                    return {"message": "Event is required", "toast_class": "warning-subtle"}, 400
                if CaseModel.parse_date(date_text) is None:
                    return {"message": "Invalid date format. Use e.g. 2024-03-15 14:30, 15/03/2024, 01/12/26 14h30 or Mar 15, 2024.", "toast_class": "danger-subtle"}, 400
                misp_object_id = request.json.get("misp_object_id")
                event = CaseModel.create_timeline_event(
                    cid, date_text, description,
                    misp_object_id, current_user,
                    additional_note=request.json.get("additional_note")
                )
                return {"message": "Event created", "toast_class": "success-subtle", "event": event.to_json()}, 200
            return {"message": "Need 'date_text' and 'description'", "toast_class": "warning-subtle"}, 400
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/edit_timeline_event/<int:eid>", methods=['POST'])
@login_required
@editor_required
def edit_timeline_event(cid, eid):
    """Edit a timeline event"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if "date_text" in request.json and "description" in request.json:
                date_text = (request.json["date_text"] or "").strip()
                description = (request.json["description"] or "").strip()
                if not date_text:
                    return {"message": "Date/time is required", "toast_class": "warning-subtle"}, 400
                if not description:
                    return {"message": "Event is required", "toast_class": "warning-subtle"}, 400
                if CaseModel.parse_date(date_text) is None:
                    return {"message": "Invalid date format. Use e.g. 2024-03-15 14:30, 15/03/2024, 01/12/26 14h30 or Mar 15, 2024.", "toast_class": "danger-subtle"}, 400
                if "additional_note" in request.json:
                    event = CaseModel.edit_timeline_event(
                        case.id, eid, date_text, description, current_user,
                        additional_note=request.json.get("additional_note")
                    )
                else:
                    event = CaseModel.edit_timeline_event(
                        case.id, eid, date_text, description, current_user
                    )
                if event:
                    return {"message": "Event updated", "toast_class": "success-subtle", "event": event.to_json()}, 200
                return {"message": "Event not found", "toast_class": "warning-subtle"}, 404
            return {"message": "Need 'date_text' and 'description'", "toast_class": "warning-subtle"}, 400
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/delete_timeline_event/<int:eid>", methods=['POST'])
@login_required
@editor_required
def delete_timeline_event(cid, eid):
    """Delete a timeline event"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if CaseModel.delete_timeline_event(cid, eid, current_user):
                return {"message": "Event deleted", "toast_class": "success-subtle"}, 200
            return {"message": "Event not found", "toast_class": "warning-subtle"}, 404
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/import_misp_to_timeline", methods=['POST'])
@login_required
@editor_required
def import_misp_to_timeline(cid):
    """Import MISP objects and standalone attributes into the timeline"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            data = request.get_json(silent=True) or {}
            object_ids = data.get('object_ids', None)
            attribute_ids = data.get('attribute_ids', None)
            if object_ids is not None and not isinstance(object_ids, list):
                return {"message": "'object_ids' must be a list", "toast_class": "warning-subtle"}, 400
            if attribute_ids is not None and not isinstance(attribute_ids, list):
                return {"message": "'attribute_ids' must be a list", "toast_class": "warning-subtle"}, 400

            imported = CaseModel.import_misp_objects_to_timeline(cid, current_user, object_ids, attribute_ids)
            total = imported.get("objects", 0) + imported.get("attributes", 0)
            return {
                "message": (
                    f"{total} MISP item(s) imported to timeline "
                    f"({imported.get('objects', 0)} object(s), {imported.get('attributes', 0)} standalone attribute(s))"
                ),
                "toast_class": "success-subtle"
            }, 200
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.get("/<int:cid>/timeline_import_candidates")
@login_required
def timeline_import_candidates(cid):
    case = CommonModel.get_case(cid)
    if not case or not check_user_private_case(case):
        return {"message": "Case not found"}, 404
    source = request.args.get("source", "objects")
    page = request.args.get("page", type=int) if "page" in request.args else 1
    if source not in ("objects", "attributes", "files") or page is None or not 1 <= page <= 2**31:
        return {"message": "Invalid source or page"}, 400
    return import_candidates(case, source, request.args.get("q", "").strip(), page,
                             ids_only=request.args.get("ids_only") == "1")


@case_blueprint.route("/<int:cid>/get_timeline_import_files", methods=['GET'])
@login_required
def get_timeline_import_files(cid):
    """Get case/task files available for timeline import."""
    case = CommonModel.get_case(cid)
    if case:
        if not check_user_private_case(case):
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        return {"files": CaseModel.get_timeline_import_files(cid)}, 200
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/import_files_to_timeline", methods=['POST'])
@login_required
@editor_required
def import_files_to_timeline(cid):
    """Import selected case/task files into the timeline."""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            data = request.get_json(silent=True) or {}
            file_ids = data.get('file_ids', None)
            if file_ids is not None and not isinstance(file_ids, list):
                return {"message": "'file_ids' must be a list", "toast_class": "warning-subtle"}, 400

            imported_files = CaseModel.import_files_to_timeline(cid, current_user, file_ids)
            return {
                "message": f"{imported_files} file(s) imported to timeline",
                "toast_class": "success-subtle"
            }, 200
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


#####################
# Timeline  - Graph #
#####################

GRAPH_MAX_EVENTS = 3000


@case_blueprint.route("/<int:cid>/get_timeline_graph", methods=['GET'])
@login_required
def get_timeline_graph(cid):
    """Get all timeline events and links for graph view"""
    case = CommonModel.get_case(cid)
    if case:
        if not check_user_private_case(case):
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        events = CaseModel.get_timeline_events(cid)
        total = len(events)
        # the graph draws at most GRAPH_MAX_EVENTS events (performance): the most recent ones
        if total > GRAPH_MAX_EVENTS:
            events = sorted(events, key=lambda e: (e.date_parsed is not None, e.date_parsed or e.creation_date, e.id), reverse=True)[:GRAPH_MAX_EVENTS]
        kept = {e.id for e in events}
        links = [l.to_json() for l in CaseModel.get_timeline_event_links(cid)] + CaseModel.get_timeline_relationship_links(cid)
        links = [l for l in links if l.get("source_event_id") in kept and l.get("target_event_id") in kept]
        return {
            "events": [e.to_json() for e in events],
            "links": links,
            "total": total,
            "max": GRAPH_MAX_EVENTS,
        }, 200
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/create_timeline_event_link", methods=['POST'])
@login_required
@editor_required
def create_timeline_event_link(cid):
    """Create a link between two timeline events"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if "source_event_id" in request.json and "target_event_id" in request.json:
                link = CaseModel.create_timeline_event_link(
                    cid,
                    request.json["source_event_id"],
                    request.json["target_event_id"],
                    request.json.get("label", ""),
                    current_user
                )
                return {"message": "Link created", "toast_class": "success-subtle", "link": link.to_json()}, 200
            return {"message": "Need 'source_event_id' and 'target_event_id'", "toast_class": "warning-subtle"}, 400
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/edit_timeline_event_link/<int:lid>", methods=['POST'])
@login_required
@editor_required
def edit_timeline_event_link(cid, lid):
    """Edit a timeline event link label"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            link = CaseModel.edit_timeline_event_link(case.id, lid, request.json.get("label", ""), current_user)
            if link:
                return {"message": "Link updated", "toast_class": "success-subtle", "link": link.to_json()}, 200
            return {"message": "Link not found", "toast_class": "warning-subtle"}, 404
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/delete_timeline_event_link/<int:lid>", methods=['POST'])
@login_required
@editor_required
def delete_timeline_event_link(cid, lid):
    """Delete a timeline event link"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if CaseModel.delete_timeline_event_link(cid, lid, current_user):
                return {"message": "Link deleted", "toast_class": "success-subtle"}, 200
            return {"message": "Link not found", "toast_class": "warning-subtle"}, 404
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


#############
# Connector #
#############

@case_blueprint.route("/<cid>/get_case_connectors", methods=['GET', 'POST'])
@login_required
@misp_editor_required
def get_case_connectors(cid):
    """Get all connectors for a case"""
    case = CommonModel.get_case(cid)
    if case:
        if not check_user_private_case(case):
            flowintel_log("audit", 403, "Get connectors of a case: Private case: Permission denied", User=current_user.email, CaseId=cid)
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        
        instance_list = list()
        for case_connector in CommonModel.get_case_connectors(cid, current_user):
            connect_instance = CommonModel.get_instance(case_connector.instance_id)
            connector = connect_instance.connector if connect_instance else None
            is_misp_connector = bool(connector and (connector.name or "").lower() == "misp")
            can_interact_connector = CommonModel.can_interact_with_case_connector(connect_instance, current_user)
            can_use_connector = can_interact_connector and bool(
                CommonModel.get_case_connector_api_key(connect_instance, current_user, cid)
            )
            instance_list.append({
                "case_task_instance_id": case_connector.id,
                "details": CommonModel.get_instance_with_icon(case_connector.instance_id),
                "identifier": case_connector.identifier,
                "is_updating_case": case_connector.is_updating_case,
                "is_misp_connector": is_misp_connector,
                "can_interact_connector": can_interact_connector,
                "can_use_connector": can_use_connector,
                "last_sync": case_connector.last_sync.strftime(DATETIME_FORMAT_FULL) if case_connector.last_sync else None,
                "admin_details": _build_connector_admin_details(case_connector, connect_instance)
            })
        return {"case_connectors": instance_list}, 200
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@case_blueprint.route("/<cid>/add_connector", methods=['POST'])
@login_required
@misp_editor_required
def add_connector(cid):
    """Add MISP Connector"""
    if CommonModel.get_case(cid):
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if "connectors" in request.json and CaseModel.add_connector(cid, request.json, current_user):
                flowintel_log("audit", 200, "Connector added to case", User=current_user.email, CaseId=cid)
                return {"message": "Connector added successfully", "toast_class": "success-subtle"}, 200
            return {"message": "Need to pass 'connectors'", "toast_class": "warning-subtle"}, 400
        flowintel_log("audit", 403, "Add connector to case: Action not allowed", User=current_user.email, CaseId=cid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<cid>/connectors/<ciid>/remove_connector", methods=['POST'])
@login_required
@misp_editor_required
def remove_connector(cid, ciid):
    """Remove a connector from case"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(case.id, current_user) or current_user.is_admin():
            if CaseModel.remove_connector(case.id, ciid, current_user):
                flowintel_log("audit", 200, "Connector removed from case", User=current_user.email, CaseId=cid, ConnectorInstanceId=ciid)
                return {"message": "Connector removed", 'toast_class': "success-subtle"}, 200
            return {"message": "Something went wrong", 'toast_class': "danger-subtle"}, 400
        flowintel_log("audit", 403, "Remove connector from case: Action not allowed", User=current_user.email, CaseId=cid, ConnectorInstanceId=ciid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<cid>/connectors/<ciid>/edit_connector", methods=['POST'])
@login_required
@misp_editor_required
def edit_connector(cid, ciid):
    """Edit Connector"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(case.id, current_user) or current_user.is_admin():
            case_instance = CommonModel.get_case_connectors_by_id(ciid)
            loc_instance = CommonModel.get_instance(case_instance.instance_id) if case_instance else None
            if not case_instance or case_instance.case_id != case.id or not CommonModel.can_interact_with_case_connector(loc_instance, current_user):
                return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
            if "identifier" in request.json:
                if CaseModel.edit_connector(case.id, ciid, request.json, current_user):
                    flowintel_log("audit", 200, "Connector edited", User=current_user.email, CaseId=cid, ConnectorInstanceId=ciid)
                    return {"message": "Connector edited successfully", "toast_class": "success-subtle"}, 200
                return {"message": "Error editing connector", "toast_class": "danger-subtle"}, 400
            return {"message": "Need to pass 'connectors'", "toast_class": "warning-subtle"}, 400
        flowintel_log("audit", 403, "Edit connector: Action not allowed", User=current_user.email, CaseId=cid, ConnectorInstanceId=ciid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@case_blueprint.route("/<int:cid>/connectors/<int:ciid>/misp_objects_preview", methods=['GET'])
@login_required
@misp_editor_required
def misp_objects_preview(cid, ciid):
    """Fetch the list of MISP objects from the remote event for a connector (preview before sync)."""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", "toast_class": "danger-subtle"}, 404
    if not check_user_private_case(case):
        return {"message": "Permission denied", "toast_class": "danger-subtle"}, 403

    case_instance = CommonModel.get_case_connectors_by_id(ciid)
    if not case_instance or case_instance.case_id != int(cid):
        return {"message": "Connector not found", "toast_class": "danger-subtle"}, 404

    loc_instance = CommonModel.get_instance(case_instance.instance_id)
    if not loc_instance or not loc_instance.connector or (loc_instance.connector.name or "").lower() != "misp":
        return {"message": "Connector instance not found", "toast_class": "danger-subtle"}, 404
    if not CommonModel.can_use_case_connector(loc_instance, current_user, cid):
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    api_key = CommonModel.get_case_connector_api_key(loc_instance, current_user, cid)
    if not api_key:
        return {"message": "No API key configured for this connector", "toast_class": "warning-subtle"}, 400

    if request.args.get("sharing_groups") == "1":
        if loc_instance.read_only or not (current_user.is_admin() or CommonModel.get_present_in_case(cid, current_user)):
            return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
        try:
            return {"sharing_groups": ConnectorModel.misp_get_sharing_groups(loc_instance, api_key)}, 200
        except Exception:
            return {"message": "Could not load sharing groups from MISP", "toast_class": "danger-subtle"}, 502

    if not case_instance.identifier:
        return {"message": "No identifier set for this connector", "toast_class": "warning-subtle"}, 400

    if request.args.get("metadata") == "1":
        event, error = ConnectorModel.misp_get_event_metadata(loc_instance, api_key, case_instance.identifier)
        if error:
            return {"message": error["message"], "toast_class": error["toast_class"]}, error["status"]
        return {"event": event}, 200

    objects, error = ConnectorModel.misp_get_event_objects(loc_instance, api_key, case_instance.identifier)
    if error:
        return {"message": error["message"], "toast_class": error["toast_class"]}, error["status"]
    return {"objects": objects.get("objects", []), "standalone_attributes": objects.get("standalone_attributes", [])}, 200


@case_blueprint.route("/<int:cid>/connectors/<int:ciid>/sync_logs", methods=['GET'])
@login_required
@misp_editor_required
def get_sync_logs(cid, ciid):
    """Get sync history for a connector instance."""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", "toast_class": "danger-subtle"}, 404
    if not check_user_private_case(case):
        return {"message": "Permission denied", "toast_class": "danger-subtle"}, 403

    case_instance = CommonModel.get_case_connectors_by_id(ciid)
    if not case_instance or case_instance.case_id != int(cid):
        return {"message": "Connector not found", "toast_class": "danger-subtle"}, 404

    return {"sync_logs": ConnectorModel.get_connector_sync_logs(cid, ciid)}, 200


def _get_case_connector_for_automation(cid, ciid, require_write=False):
    case = CommonModel.get_case(cid)
    if not case:
        return None, None, ({"message": "Case not found", "toast_class": "danger-subtle"}, 404)
    if not check_user_private_case(case):
        return None, None, ({"message": "Permission denied", "toast_class": "danger-subtle"}, 403)

    case_instance = CommonModel.get_case_connectors_by_id(ciid)
    if not case_instance or case_instance.case_id != int(cid):
        return None, None, ({"message": "Connector not found", "toast_class": "danger-subtle"}, 404)

    loc_instance = CommonModel.get_instance(case_instance.instance_id)
    connector = CommonModel.get_connector(loc_instance.connector_id) if loc_instance else None
    if not loc_instance or not connector or connector.name != "MISP":
        return None, None, ({"message": "Connector is not a MISP connector", "toast_class": "warning-subtle"}, 400)

    if require_write:
        if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
            return None, None, ({"message": "Action not allowed", "toast_class": "warning-subtle"}, 403)
        if not CommonModel.can_use_case_connector(loc_instance, current_user, cid):
            return None, None, ({"message": "Action not allowed", "toast_class": "warning-subtle"}, 403)

    return case, case_instance, None


@case_blueprint.route("/<int:cid>/connectors/<int:ciid>/sync_automation", methods=['GET'])
@case_blueprint.route("/<int:cid>/connectors/<int:ciid>/sync_automation/refresh", methods=['POST'])
@login_required
@misp_editor_required
def get_sync_automation(cid, ciid):
    """Return sync automation status and refresh pending conflicts on POST."""
    case, case_instance, error = _get_case_connector_for_automation(cid, ciid)
    if error:
        return error

    if (
        request.method == 'POST'
        and ConnectorModel.has_enabled_misp_sync_automation(case.id, case_instance.id)
        and CommonModel.can_use_case_connector(CommonModel.get_instance(case_instance.instance_id), current_user, cid)
    ):
        try:
            CaseModel.ensure_misp_send_conflict(case_instance.id, case, current_user)
        except Exception:
            pass

    return {
        "schedules": ConnectorModel.get_misp_sync_schedules(case.id, case_instance.id),
        "conflicts": ConnectorModel.get_pending_misp_sync_conflicts(case.id, case_instance.id),
        "history": ConnectorModel.get_recent_misp_sync_conflict_history(case.id, case_instance.id),
        "options": {
            "intervals": sorted(ConnectorModel.MISP_SYNC_INTERVALS),
            "conflict_strategies": sorted(ConnectorModel.MISP_SYNC_CONFLICT_STRATEGIES),
            "resolutions": sorted(ConnectorModel.MISP_SYNC_RESOLUTIONS)
        }
    }, 200


@case_blueprint.route("/<int:cid>/connectors/<int:ciid>/sync_automation", methods=['POST'])
@login_required
@editor_required
@misp_editor_required
def save_sync_automation(cid, ciid):
    """Create or update automation settings for one sync direction."""
    case, case_instance, error = _get_case_connector_for_automation(cid, ciid, require_write=True)
    if error:
        return error

    schedule, error = ConnectorModel.upsert_misp_sync_schedule(case.id, case_instance.id, request.get_json(silent=True) or {}, current_user)
    if error:
        return {"message": error, "toast_class": "warning-subtle"}, 400

    flowintel_log("audit", 200, "MISP sync automation updated", User=current_user.email, CaseId=cid, ConnectorInstanceId=ciid, Direction=schedule.direction)
    return {"message": "Automation updated", "toast_class": "success-subtle", "schedule": ConnectorModel.sanitize_misp_sync_schedule(schedule.to_json())}, 200


@case_blueprint.route("/<int:cid>/connectors/<int:ciid>/sync_conflicts/<int:conflict_id>/resolve", methods=['POST'])
@login_required
@editor_required
@misp_editor_required
def resolve_sync_conflict(cid, ciid, conflict_id):
    """Resolve a pending MISP sync conflict after user validation."""
    case, case_instance, error = _get_case_connector_for_automation(cid, ciid, require_write=True)
    if error:
        return error

    conflict = Case_Misp_Sync_Conflict.query.get(conflict_id)
    if not conflict or conflict.case_id != case.id or conflict.case_connector_instance_id != case_instance.id:
        return {"message": "Conflict not found", "toast_class": "warning-subtle"}, 404

    data = request.get_json(silent=True) or {}
    requested_resolution = data.get("resolution")
    resolution_payload = data.get("resolution_payload") or {}
    resolved, error = ConnectorModel.resolve_misp_sync_conflict(
        conflict_id,
        requested_resolution,
        resolution_payload,
        current_user
    )
    if error:
        return {"message": error, "toast_class": "warning-subtle"}, 400

    followup = ConnectorModel.get_misp_conflict_followup_action(conflict, requested_resolution, resolution_payload)
    if followup:
        result = CaseModel.call_module_case(
            followup["module_name"],
            case_instance.id,
            case,
            current_user,
            payload=followup["payload"]
        )
        if result:
            conflict.status = "pending"
            conflict.resolution = None
            conflict.resolution_payload = None
            conflict.resolved_by_id = None
            conflict.resolved_at = None
            db.session.commit()
            return {
                "message": result.get("message", "Unable to apply the selected resolution"),
                "toast_class": result.get("toast_class", "warning-subtle")
            }, 400
        if followup.get("direction") == "receive" and conflict.direction == "send":
            refreshed_case = CommonModel.get_case(cid)
            remote_timestamp = ConnectorModel.as_utc_datetime((conflict.remote_snapshot or {}).get("timestamp"))
            if remote_timestamp:
                send_schedule = Case_Misp_Sync_Schedule.query.filter_by(
                    case_id=int(cid),
                    case_connector_instance_id=int(case_instance.id),
                    direction="send"
                ).first()
                if send_schedule:
                    send_schedule.last_run_at = remote_timestamp
                    send_schedule.last_seen_case_modif = refreshed_case.last_modif if refreshed_case else None
                    send_schedule.next_run_at = ConnectorModel.calculate_misp_sync_next_run(send_schedule.interval, remote_timestamp) if send_schedule.enabled else None
                db.session.commit()

    flowintel_log("audit", 200, "MISP sync conflict resolved", User=current_user.email, CaseId=cid, ConnectorInstanceId=ciid, ConflictId=conflict_id, Resolution=resolved.resolution)
    message = "Conflict resolved"
    if followup:
        message = "Conflict resolved and synchronized"
    return {"message": message, "toast_class": "success-subtle", "conflict": resolved.to_json()}, 200


@case_blueprint.route("/<int:cid>/connectors/<int:ciid>/import_event_report", methods=['POST'])
@login_required
@misp_editor_required
def import_event_report(cid, ciid):
    """Fetch MISP event reports and import them as a case note."""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", "toast_class": "danger-subtle"}, 404
    if not check_user_private_case(case):
        return {"message": "Permission denied", "toast_class": "danger-subtle"}, 403
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    case_instance = CommonModel.get_case_connectors_by_id(ciid)
    if not case_instance or case_instance.case_id != int(cid):
        return {"message": "Connector not found", "toast_class": "danger-subtle"}, 404
    if not case_instance.identifier:
        return {"message": "No identifier set for this connector", "toast_class": "warning-subtle"}, 400

    loc_instance = CommonModel.get_instance(case_instance.instance_id)
    if not loc_instance:
        return {"message": "Connector instance not found", "toast_class": "danger-subtle"}, 404
    if not CommonModel.can_use_case_connector(loc_instance, current_user, cid):
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    api_key = CommonModel.get_case_connector_api_key(loc_instance, current_user, cid)
    if not api_key:
        return {"message": "No API key configured for this connector", "toast_class": "warning-subtle"}, 400

    note_content, error = ConnectorModel.misp_get_event_reports(loc_instance, api_key, case_instance.identifier)
    if error:
        return {"message": error["message"], "toast_class": error["toast_class"]}, error["status"]

    existing = case.notes or ""
    separator = "\n\n---\n\n" if existing.strip() else ""
    CaseModel.modify_note_core(cid, current_user, existing + separator + note_content)
    flowintel_log("audit", 200, "MISP event report imported as case note", User=current_user.email, CaseId=cid)
    return {"message": "Report(s) imported as case note", "toast_class": "success-subtle"}, 200


@case_blueprint.route("/<int:cid>/misp_object/<int:oid>/link_remote", methods=['POST'])
@login_required
@misp_editor_required
def link_remote_misp_object(cid, oid):
    """Manually link a local MISP object to a remote object UUID on a specific connector instance."""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", "toast_class": "danger-subtle"}, 404
    if not check_user_private_case(case):
        return {"message": "Permission denied", "toast_class": "danger-subtle"}, 403
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    data = request.get_json(silent=True) or {}
    instance_id = data.get("instance_id")
    remote_uuid = data.get("remote_uuid", "").strip()
    if not instance_id or not remote_uuid:
        return {"message": "Need 'instance_id' and 'remote_uuid'", "toast_class": "warning-subtle"}, 400

    loc_object = CaseModel.get_misp_object(oid)
    if not loc_object or loc_object.case_id != int(cid):
        return {"message": "Object not found", "toast_class": "danger-subtle"}, 404
    loc_instance = CommonModel.get_instance(instance_id)
    if not CommonModel.can_use_case_connector(loc_instance, current_user, cid):
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    # Enforce one link per object — remove all existing links before creating the new one
    Misp_Object_Instance_Uuid.query.filter_by(misp_object_id=oid, case_id=int(cid)).delete()
    link = Misp_Object_Instance_Uuid(
        instance_id=int(instance_id),
        misp_object_id=oid,
        object_instance_uuid=remote_uuid,
        case_id=int(cid)
    )
    db.session.add(link)
    db.session.commit()
    CommonModel.update_last_modif(cid)
    flowintel_log("audit", 200, f"Linked local object {oid} to remote UUID {remote_uuid}", User=current_user.email, CaseId=cid)
    return {"message": "Object linked to remote MISP object", "toast_class": "success-subtle"}, 200


@case_blueprint.route("/<int:cid>/misp_object/<int:oid>/unlink_remote/<int:instance_id>", methods=['DELETE'])
@login_required
@misp_editor_required
def unlink_remote_misp_object(cid, oid, instance_id):
    """Remove the link between a local MISP object and a remote object on a connector instance."""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", "toast_class": "danger-subtle"}, 404
    if not check_user_private_case(case):
        return {"message": "Permission denied", "toast_class": "danger-subtle"}, 403
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    loc_instance = CommonModel.get_instance(instance_id)
    if not CommonModel.can_interact_with_case_connector(loc_instance, current_user):
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    link = Misp_Object_Instance_Uuid.query.filter_by(
        misp_object_id=oid, instance_id=int(instance_id), case_id=int(cid)
    ).first()
    if not link:
        return {"message": "Link not found", "toast_class": "warning-subtle"}, 404

    db.session.delete(link)
    db.session.commit()
    CommonModel.update_last_modif(cid)
    flowintel_log("audit", 200, f"Unlinked local object {oid} from instance {instance_id}", User=current_user.email, CaseId=cid)
    return {"message": "Link removed", "toast_class": "success-subtle"}, 200


@case_blueprint.route("/<cid>/connectors/<ciid>/search_in_misp", methods=['POST'])
@login_required
@misp_editor_required
def search_in_misp_case(cid, ciid):
    """Search attributes in MISP using a receive_from MISP connector attached to a case."""
    if not CommonModel.get_case(cid):
        return {"message": "Case not found", "toast_class": "danger-subtle"}, 404
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Search in MISP: Action not allowed", User=current_user.email, CaseId=cid, ConnectorInstanceId=ciid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    case_connector = CommonModel.get_case_connectors_by_id(ciid)
    if not case_connector or str(case_connector.case_id) != str(cid):
        return {"message": "Connector not attached to this case", "toast_class": "warning-subtle"}, 404

    instance = CommonModel.get_instance(case_connector.instance_id)
    misp_connector = CommonModel.get_connector_by_name("MISP")
    if not instance or not misp_connector or instance.connector_id != misp_connector.id:
        return {"message": "Connector is not a MISP connector", "toast_class": "warning-subtle"}, 400
    if not CommonModel.can_use_case_connector(instance, current_user, int(cid)):
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    query = ((request.json or {}).get("query") or "").strip()
    if not query:
        return {"message": "Search query is required", "toast_class": "warning-subtle"}, 400

    api_key = CommonModel.get_case_connector_api_key(instance, current_user, int(cid))
    if not api_key:
        return {"message": "No API key configured for this connector", "toast_class": "warning-subtle"}, 400

    res = ConnectorModel.search_misp_attributes(instance, current_user, query, api_key=api_key)
    if not res.get("success"):
        flowintel_log("audit", 400, f"Search in MISP failed: {res.get('message')}", User=current_user.email, CaseId=cid, ConnectorInstanceId=ciid)
        return {"message": res.get("message", "MISP search failed"), "toast_class": "danger-subtle"}, 400

    flowintel_log("audit", 200, "Searched attributes in MISP", User=current_user.email, CaseId=cid, ConnectorInstanceId=ciid, Query=query)
    return {"results": res["results"]}, 200


@case_blueprint.route("/<cid>/append_note_case", methods=['POST'])
@login_required
@editor_required
def append_note_case(cid):
    """Append text to the case note (used by Search-in-MISP results)."""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", "toast_class": "danger-subtle"}, 404
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Append note: Org not assigned to case", User=current_user.email, CaseId=cid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    notes = (request.json or {}).get("notes")
    if not notes:
        return {"message": "Key 'notes' missing", "toast_class": "warning-subtle"}, 400
    if CaseModel.append_note_core(cid, current_user, notes):
        flowintel_log("audit", 200, "Note appended", User=current_user.email, CaseId=cid)
        return {"notes": case.notes, "message": "Note appended", "toast_class": "success-subtle"}, 200
    return {"message": "Error appending note", "toast_class": "danger-subtle"}, 400
