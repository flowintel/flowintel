import ast
import ipaddress
import os
import socket
import uuid
import requests
from datetime import datetime
from functools import wraps
from urllib.parse import urlparse

from flask import Blueprint, render_template, redirect, jsonify, request, flash
from flask_login import login_required, current_user

from app.extensions import db
from app.db_class.db import Case, User, Note

from ..decorators import editor_required, misp_editor_required
from ..utils.utils import form_to_dict, validate_file_size, query_post_query
from ..utils.formHelper import prepare_tags
from ..utils.logger import flowintel_log
from ..utils.file_converter import convert_file_to_note_content

from .form import BulkTaskForm, TaskEditForm, TaskForm
from .CaseCore import CaseModel
from . import common_core as CommonModel
from .TaskCore import (
    BULK_TASK_MAX_BYTES,
    BULK_TASK_MAX_COUNT,
    BULK_TASK_MAX_REQUEST_BYTES,
    BulkTaskImportError,
    FILE_FOLDER,
    TaskModel,
)


task_blueprint = Blueprint(
    'task',
    __name__,
    template_folder='templates',
    static_folder='static'
)


def check_user_private_case(case: Case, present_in_case: bool = None) -> bool:
    if not present_in_case:
        present_in_case = CommonModel.get_present_in_case(case.id, current_user)
    if case.is_private and not present_in_case and not current_user.is_admin():
        return False
    return True


def task_case_bound_required(view_func):
    @wraps(view_func)
    def decorated_view(*args, **kwargs):
        cid = kwargs.get("cid")
        tid = kwargs.get("tid")

        case = CommonModel.get_case(cid)
        if not case:
            return {"message": "Case not found", "toast_class": "danger-subtle"}, 404

        task = CommonModel.get_task(tid)
        if not task or task.case_id != case.id:
            task_case_id = task.case_id if task else None
            flowintel_log(
                "audit",
                403,
                "Task route denied: task does not belong to requested case",
                User=current_user.email,
                CaseId=cid,
                TaskId=tid,
                TaskCaseId=task_case_id,
            )
            return {"message": "Task not found", "toast_class": "danger-subtle"}, 404

        return view_func(*args, **kwargs)

    return decorated_view


@task_blueprint.route("/<cid>/create_task", methods=['GET', 'POST'])
@login_required
@editor_required
def create_task(cid):
    """View of a case"""
    case = CommonModel.get_case(cid)
    if case:
        present_in_case = CommonModel.get_present_in_case(cid, current_user)
        if present_in_case or current_user.is_admin():
            form = TaskForm()
            form.template_select.choices = [(template.id, template.title) for template in CommonModel.get_task_templates()]
            form.template_select.choices.insert(0, (0," "))
            # From an empty column of the task board: ?status=<id>&from=board
            target_status = CommonModel.get_status(request.args.get("status", type=int)) if request.args.get("status") else None
            from_board = request.args.get("from") == "board"

            if form.validate_on_submit():
                res = prepare_tags(request)
                if isinstance(res, dict):
                    form_dict = form_to_dict(form)
                    form_dict.update(res)
                    form_dict["description"] = request.form.get("description")
                    task = TaskModel.create_task(form_dict, cid, current_user)
                    if task:
                        flowintel_log("audit", 200, "Task created", User=current_user.email, CaseId=cid, TaskId=task.id, TaskTitle=task.title)
                        flash("Task created", "success")
                        if target_status and target_status.id != task.status_id:
                            _set_new_task_status(cid, task, target_status)
                    else:
                        flash("Error Task Created", "error")
                    return redirect(f"/case/{cid}?task_view=board" if from_board else f"/case/{cid}")
                return render_template("case/create_task.html", form=form, case_id=cid, case=case, target_status=target_status)
            return render_template("case/create_task.html", form=form, case_id=cid, case=case, target_status=target_status)
        return redirect(f"/case/{cid}")
    return render_template("404.html")


def _set_new_task_status(cid, task, status):
    """Put a task just created in the status of the board column it was added from,
    only if the user may move it there (same rules as a status change)."""
    if not TaskModel.can_set_status(task, status.id, current_user) or (
            status.name == "Finished" and not TaskModel.can_complete_task(task, current_user)):
        flash(f"The task stays in its first status: you cannot put it in '{status.name}'", "warning")
        return
    if TaskModel.change_task_status(status.id, task, current_user):
        db.session.commit()
        flowintel_log("audit", 200, f"Status changed to '{status.name}' for task '{task.id}-{task.title}'", User=current_user.email, CaseId=cid, TaskId=task.id)


@task_blueprint.route("/<cid>/bulk_create_tasks", methods=["GET", "POST"])
@login_required
@editor_required
def bulk_create_tasks(cid):
    """Create multiple tasks from pasted text or an uploaded text file."""
    case = CommonModel.get_case(cid)
    if not case:
        return render_template("404.html"), 404

    present_in_case = CommonModel.get_present_in_case(cid, current_user)
    if not (present_in_case or current_user.is_admin()):
        flowintel_log("audit", 403, "Bulk task creation denied: Access denied",
            User=current_user.email,
            CaseId=cid,
        )
        return redirect(f"/case/{cid}")

    # Reject oversized multipart bodies before Flask/Werkzeug parses their fields.
    # The allowance above the content limit covers normal multipart metadata.
    if (
        request.method == "POST"
        and request.content_length is not None
        and request.content_length > BULK_TASK_MAX_REQUEST_BYTES
    ):
        flowintel_log("audit", 413, "Bulk task creation denied: Request too large",
            User=current_user.email,
            CaseId=cid,
            ContentLength=request.content_length,
        )
        return "Bulk task import is too large", 413

    form = BulkTaskForm()
    import_error = None
    if form.validate_on_submit():
        pasted_text = form.tasks_text.data or ""
        upload = form.tasks_file.data
        has_pasted_text = bool(pasted_text.strip())
        has_upload = bool(upload and upload.filename)

        if has_pasted_text == has_upload:
            import_error = "Choose exactly one source: pasted text or a file."
        else:
            try:
                raw_text = (
                    TaskModel.read_bulk_task_file(upload)
                    if has_upload
                    else pasted_text
                )
                tasks = TaskModel.parse_bulk_tasks(raw_text)
            except BulkTaskImportError as exc:
                import_error = str(exc)
            else:
                created_tasks = []
                for task_data in tasks:
                    task = TaskModel.create_task(
                        {
                            "title": task_data["title"],
                            "description": task_data["description"],
                            "deadline_date": None,
                            "deadline_time": None,
                            "time_required": "",
                            "tags": [],
                            "clusters": [],
                            "galaxies": [],
                            "custom_tags": [],
                        },
                        cid,
                        current_user,
                    )
                    created_tasks.append(task)
                    flowintel_log("audit", 200, "Task created by bulk import",
                        User=current_user.email,
                        CaseId=cid,
                        TaskId=task.id,
                        TaskTitle=task.title,
                    )

                flowintel_log("audit", 200, "Bulk task import completed",
                    User=current_user.email,
                    CaseId=cid,
                    TaskCount=len(created_tasks),
                )
                flash(f"{len(created_tasks)} tasks created", "success")
                return redirect(f"/case/{cid}")

    return render_template(
        "case/bulk_create_tasks.html",
        form=form,
        case=case,
        case_id=cid,
        import_error=import_error,
        max_file_kib=BULK_TASK_MAX_BYTES // 1024,
        max_task_count=BULK_TASK_MAX_COUNT,
    )


@task_blueprint.route("/<cid>/edit_task/<tid>", methods=['GET','POST'])
@login_required
@editor_required
@task_case_bound_required
def edit_task(cid, tid):
    """Edit the task"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            form = TaskEditForm()
            task_modif = CommonModel.get_task(tid)

            if TaskModel.is_task_restricted(task_modif) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Task edit denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                flash("Task in restricted status can only be edited by Admin, Case Admin or Queue Admin", "error")
                return redirect(f"/case/{cid}")

            if form.validate_on_submit():
                res = prepare_tags(request)
                if isinstance(res, dict):
                    form_dict = form_to_dict(form)
                    form_dict.update(res)
                    form_dict["description"] = request.form.get("description")
                    TaskModel.edit_task_core(form_dict, tid, current_user)
                    flowintel_log("audit", 200, "Task edited", User=current_user.email, CaseId=cid, TaskId=tid)
                    flash("Task edited", "success")
                    return redirect(f"/case/{cid}")
                return render_template("case/edit_task.html", form=form, description=task_modif.description, case_id=cid, task_id=tid, case_title=case.title, task_title=task_modif.title)
            else:
                form.title.data = task_modif.title
                form.time_required.data = task_modif.time_required
                form.deadline_date.data = task_modif.deadline
                form.deadline_time.data = task_modif.deadline
            
            return render_template("case/edit_task.html", form=form, description=task_modif.description, case_id=cid, task_id=tid, case_title=case.title, task_title=task_modif.title)
        else:
            flowintel_log("audit", 403, "Task edited: Access denied", User=current_user.email, CaseId=cid, TaskId=tid)
            flash("Access denied", "error")
        return redirect(f"/case/{cid}")
    return render_template("404.html")


@task_blueprint.route("/complete_task/<tid>", methods=['GET'])
@login_required
@editor_required
def complete_task(tid):
    """Complete the task"""
    task = CommonModel.get_task(str(tid))
    if task:
        if CommonModel.get_present_in_case(task.case_id, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Complete task denied: Task in restricted status", User=current_user.email, CaseId=task.case_id, TaskId=tid)
                return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if not task.completed and not TaskModel.can_complete_task(task, current_user):
                flowintel_log("audit", 403, "Complete task denied: Final review requires an approver", User=current_user.email, CaseId=task.case_id, TaskId=tid)
                return {"message": "Only Admin, Case Admin or Queue Admin can complete privileged tasks", "toast_class": "warning-subtle"}, 403
            if task.completed and not TaskModel.can_reopen_task(task, current_user):
                flowintel_log("audit", 403, "Reopen task denied: Privileged case revival requires Admin or Case Admin", User=current_user.email, CaseId=task.case_id, TaskId=tid)
                return {"message": "Only Admin or Case Admin can revive a privileged case by reopening a task", "toast_class": "warning-subtle"}, 403
            
            if TaskModel.complete_task(tid, current_user):
                action = "completed" if task.completed else "revived"
                flowintel_log("audit", 200, f"Task {action}", User=current_user.email, CaseId=task.case_id, TaskId=tid)
                return {"message": f"Task {action}", "toast_class": "success-subtle"}, 200
            return {"message": "Error task completed", "toast_class": "danger-subtle"}, 400
        flowintel_log("audit", 403, "Task completed: Action not allowed", User=current_user.email, CaseId=task.case_id, TaskId=tid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
    

@task_blueprint.route("/<cid>/delete_task/<tid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def delete_task(cid, tid):
    """Delete the task"""
    if CommonModel.get_case(cid):
        task = CommonModel.get_task(tid)
        if task:
            if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
                if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                    flowintel_log("audit", 403, "Delete task denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                    return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                
                if TaskModel.delete_task(tid, current_user):
                    flowintel_log("audit", 200, "Task deleted", User=current_user.email, CaseId=cid, TaskId=tid)
                    return {"message": "Task deleted", "toast_class": "success-subtle"}, 200
                return {"message": "Error task deleted", "toast_class": "danger-subtle"}, 400
            flowintel_log("audit", 403, "Delete task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
            return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
        return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/modif_note/<tid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def modif_note(cid, tid):
    """Modify note of the task"""
    if CommonModel.get_case(cid):
        task = CommonModel.get_task(tid)
        if task:
            if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
                if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                    flowintel_log("audit", 403, "Modify task note denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                    return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                
                notes = request.json["notes"]
                if "note_id" in request.args:
                    res_note = TaskModel.modif_note_core(tid, current_user, notes, request.args.get("note_id"))
                    if res_note and not type(res_note) == dict:
                        flowintel_log("audit", 200, "Task note modified", User=current_user.email, CaseId=cid, TaskId=tid, NoteId=res_note.id)
                        return {"note": res_note.to_json(), "message": "Note added", "toast_class": "success-subtle"}, 200
                    return {"message": "Error add/modify note", "toast_class": "danger-subtle"}, 400
                return {"message": "Need to pass a note id", "toast_class": "warning-subtle"}, 400
            flowintel_log("audit", 403, "Modify task note: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
            return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
        return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/create_note/<tid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def create_note(cid, tid):
    """Create note"""
    if CommonModel.get_case(cid):
        if CommonModel.get_task(tid):
            task = CommonModel.get_task(tid)
            if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
                if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                    flowintel_log("audit", 403, "Create task note denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                    return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                
                res_note = TaskModel.create_note(tid, current_user)
                if res_note:
                    flowintel_log("audit", 200, "Task note created", User=current_user.email, CaseId=cid, TaskId=tid, NoteId=res_note.id)
                    return {"note": res_note.to_json(), "message": "Note created", "toast_class": "success-subtle"}, 200
                return {"message": "Error create note", "toast_class": "danger-subtle"}, 400
            flowintel_log("audit", 403, "Create task note: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
            return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
        return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/delete_note/<tid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def delete_note(cid, tid):
    """Create note"""
    if CommonModel.get_case(cid):
        if CommonModel.get_task(tid):
            task = CommonModel.get_task(tid)
            if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
                if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                    flowintel_log("audit", 403, "Delete task note denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                    return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                
                if "note_id" in request.args:
                    if TaskModel.delete_note(tid, request.args.get("note_id"), current_user):
                        flowintel_log("audit", 200, "Task note deleted", User=current_user.email, CaseId=cid, TaskId=tid, NoteId=request.args.get("note_id"))
                        return {"message": "Note deleted", "toast_class": "success-subtle"}, 200
                    return {"message": "Error delete note", "toast_class": "danger-subtle"}, 400
                return {"message": "Need to pass a note id", "toast_class": "warning-subtle"}, 400
            flowintel_log("audit", 403, "Delete task note: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
            return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
        return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/get_note/<tid>", methods=['GET'])
@login_required
@task_case_bound_required
def get_note(cid, tid):
    """Get note of a task in text format"""
    case = CommonModel.get_case(cid)
    if case:
        if not check_user_private_case(case):
            flowintel_log("audit", 403, "Get note of a task: Private case: Permission denied", User=current_user.email, CaseId=cid, TaskId=tid)
            return {"message": "permission denied", 'toast_class': "danger-subtle"}, 403
        
        task = CommonModel.get_task(tid)
        if task:
            if "note_id" in request.args:
                task_note = CommonModel.get_task_note(request.args.get("note_id"))
                if not task_note or task_note.task_id != task.id:
                    return {"message": "Note not found", "toast_class": "danger-subtle"}, 404
                return {"note": task_note.note}, 200
            return {"message": "Need to pass a note id", "toast_class": "warning-subtle"}, 400
        return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/take_task/<tid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def take_task(cid, tid):
    """Assign current user to the task"""
    if CommonModel.get_case(cid):
        task = CommonModel.get_task(tid)
        if task:
            if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
                if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                    flowintel_log("audit", 403, "Take task denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                    return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                
                if TaskModel.assign_task(tid, user=current_user, current_user=current_user, flag_current_user=True):
                    flowintel_log("audit", 200, "User assigned to task", User=current_user.email, CaseId=cid, TaskId=tid, AssignedUser=current_user.email)
                    return {"message": "User Assigned", "toast_class": "success-subtle"}, 200
                return {"message": "Error assignment", "toast_class": "danger-subtle"}, 400
            return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
        return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404
    

@task_blueprint.route("/<cid>/assign_users/<tid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def assign_user(cid, tid):
    """Assign a list of users to the task"""
    if CommonModel.get_case(cid):
        if "users_id" in request.json:
            users_list = request.json["users_id"]

            task = CommonModel.get_task(tid)
            if task:
                if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
                    if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                        flowintel_log("audit", 403, "Assign users to task denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                        return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                    
                    assigned_users_info = []
                    for user_id in users_list:
                        TaskModel.assign_task(tid, user=user_id, current_user=current_user, flag_current_user=False)
                        user = User.query.get(user_id)
                        if user:
                            assigned_users_info.append(f"{user_id}:{user.email}")
                        else:
                            assigned_users_info.append(str(user_id))
                    
                    flowintel_log("audit", 200, "Users assigned to task", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, AssignedUsers=str(assigned_users_info))
                    return {"message": "Users Assigned", "toast_class": "success-subtle"}, 200
                return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
            return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
        return {"message": "'users_id' is missing", "toast_class": "danger-subtle"}, 400
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/remove_assignment/<tid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def remove_assign_task(cid, tid):
    """Remove current user assignment to the task"""
    if CommonModel.get_case(cid):
        task = CommonModel.get_task(tid)
        if task:
            if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
                if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                    flowintel_log("audit", 403, "Remove assignment denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                    return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                if TaskModel.remove_assign_task(tid, user=current_user, current_user=current_user, flag_current_user=True):
                    flowintel_log("audit", 200, "User removed from task assignment", User=current_user.email, CaseId=cid, TaskId=tid, RemovedUser=current_user.email)
                    return {"message": "User Removed from assignment", "toast_class": "success-subtle"}, 200
                return {"message": "Error removed assignment", "toast_class": "danger-subtle"}, 400
            return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
        return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/remove_assigned_user/<tid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def remove_assigned_user(cid, tid):
    """Assign current user to the task"""
    if CommonModel.get_case(cid):
        if "user_id" in request.json:
            user_id = request.json["user_id"]
            task = CommonModel.get_task(tid)
            if task:
                if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
                    if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                        flowintel_log("audit", 403, "Remove assigned user denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                        return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                    
                    if TaskModel.remove_assign_task(tid, user=user_id, current_user=current_user, flag_current_user=False):
                        removed_user = User.query.get(user_id)
                        removed_user_email = removed_user.email if removed_user else str(user_id)
                        flowintel_log("audit", 200, "User removed from task assignment", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, RemovedUserId=user_id, RemovedUser=removed_user_email)
                        return {"message": "User Removed from assignment", "toast_class": "success-subtle"}, 200
                    return {"message": "Error removed assignment", "toast_class": "danger-subtle"}, 400
                return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
            return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
        return {"message": "'user_id' is missing", "toast_class": "danger-subtle"}, 400
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/change_task_status/<tid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def change_task_status(cid, tid):
    """Change the status of the task"""
    if CommonModel.get_case(cid):
        if "status" in request.json:
            status = request.json["status"]
            task = CommonModel.get_task(tid)
            if task:
                if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
                    if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                        flowintel_log("audit", 403, "Change task status denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title)
                        return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                    
                    try:
                        status_obj = CommonModel.get_status(status)
                        if status_obj and status_obj.id != task.status_id and not TaskModel.can_set_status(task, status_obj.id, current_user):
                            flowintel_log("audit", 403, f"Change task status denied: '{status_obj.name}' not allowed from the current status", User=current_user.email, CaseId=cid, TaskId=tid)
                            return {"message": f"You cannot move this task to '{status_obj.name}'", "toast_class": "warning-subtle"}, 403
                        if status_obj and status_obj.name == "Finished" and not TaskModel.can_complete_task(task, current_user):
                            flowintel_log("audit", 403, "Change task status denied: Final review requires an approver", User=current_user.email, CaseId=cid, TaskId=tid)
                            return {"message": "Only Admin, Case Admin or Queue Admin can complete privileged tasks", "toast_class": "warning-subtle"}, 403
                        if task.completed and status_obj and status_obj.name != "Finished" and not TaskModel.can_reopen_task(task, current_user):
                            flowintel_log("audit", 403, "Change task status denied: Privileged case revival requires Admin or Case Admin", User=current_user.email, CaseId=cid, TaskId=tid)
                            return {"message": "Only Admin or Case Admin can revive a privileged case by reopening a task", "toast_class": "warning-subtle"}, 403
                        if TaskModel.change_task_status(status, task, current_user):
                            db.session.commit()
                            status_name = status_obj.name if status_obj else str(status)
                            flowintel_log("audit", 200, f"Status changed to '{status_name}' for task '{tid}-{task.title}'", User=current_user.email, CaseId=cid, TaskId=tid)
                            return {"message": "Status changed", "toast_class": "success-subtle"}, 200
                        return {"message": "Error changed status", "toast_class": "danger-subtle"}, 400
                    except Exception as e:
                        db.session.rollback()
                        flowintel_log("audit", 500, f"Error changing task status: {str(e)}", User=current_user.email, CaseId=cid, TaskId=tid)
                        return {"message": "Error changing status", "toast_class": "danger-subtle"}, 500
                flowintel_log("audit", 403, "Change task status: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
                return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
            return {"message": "Task not found", "toast_class": "danger-subtle"}, 404
        return {"message": "'status' is missing", "toast_class": "danger-subtle"}, 400
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/task/<tid>/download_file/<fid>", methods=['GET'])
@login_required
@editor_required
def download_file(tid, fid):
    """Download the file"""
    task = CommonModel.get_task(tid)
    file = CommonModel.get_file(fid)
    if file and file in task.files:
        if CommonModel.get_present_in_case(task.case_id, current_user) or current_user.is_admin():
            flowintel_log("audit", 200, "Task file downloaded", User=current_user.email, CaseId=task.case_id, TaskId=tid, FileId=fid)
            return TaskModel.download_file(file)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "File not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/task/<tid>/delete_file/<fid>", methods=['GET'])
@login_required
@editor_required
def delete_file(tid, fid):
    """Delete the file"""
    task = CommonModel.get_task(tid)
    file = CommonModel.get_file(fid)
    if file and file in task.files:
        if CommonModel.get_present_in_case(task.case_id, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Delete task file denied: Task in restricted status", User=current_user.email, CaseId=task.case_id, TaskId=tid, FileId=fid)
                return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            file_name = file.name
            file_size = file.file_size if file.file_size else 0
            file_type = file.file_type if file.file_type else "unknown"
            
            if TaskModel.delete_file(file, task, current_user):
                flowintel_log("audit", 200, "Task file deleted", User=current_user.email, CaseId=task.case_id, TaskId=tid, FileId=fid, FileName=file_name, FileSize=f"{file_size} bytes", FileType=file_type)
                return {"message": "File deleted", "toast_class": "success-subtle"}, 200
            return {"message": "Error deleting file", "toast_class": "warning-subtle"}, 400
        flowintel_log("audit", 403, "Delete task file: Action not allowed", User=current_user.email, CaseId=task.case_id, TaskId=tid, FileId=fid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "File not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/task/<tid>/convert_file_to_note/<fid>", methods=['POST'])
@login_required
@editor_required
def convert_file_to_note(tid, fid):
    """Convert a file to a task note"""
    task = CommonModel.get_task(tid)
    file = CommonModel.get_file(fid)
    
    if not task or not file or file not in task.files:
        return {"message": "File not found", "toast_class": "danger-subtle"}, 404
    
    if not (CommonModel.get_present_in_case(task.case_id, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Convert file to note: Action not allowed", User=current_user.email, CaseId=task.case_id, TaskId=tid, FileId=fid)
        return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403

    if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
        flowintel_log("audit", 403, "Convert task file to note denied: Task in restricted status", User=current_user.email, CaseId=task.case_id, TaskId=tid, FileId=fid)
        return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
    
    file_name = file.name
    file_extension = os.path.splitext(file_name)[1].lower().lstrip('.')
    
    if file_extension not in ['txt', 'csv', 'json']:
        return {"message": "Only TXT, CSV, and JSON files can be converted", "toast_class": "warning-subtle"}, 400
    
    file_path = os.path.join(FILE_FOLDER, file.uuid)    
    success, content = convert_file_to_note_content(file_path, file_extension, file_name)
    
    if not success:
        flowintel_log("audit", 400, "File conversion failed", User=current_user.email, CaseId=task.case_id, TaskId=tid, FileId=fid, FileName=file_name, Error=content)
        return {"message": f"Conversion failed: {content}", "toast_class": "danger-subtle"}, 400
    
    note = Note(
        uuid=str(uuid.uuid4()),
        note=content,
        task_id=task.id,
        task_order_id=task.nb_notes + 1
    )
    task.nb_notes += 1
    db.session.add(note)
    db.session.commit()
    
    TaskModel.update_task_time_modification(task, current_user, f"Note created from file '{file_name}'")
    
    flowintel_log("audit", 200, "File converted to note", User=current_user.email, CaseId=task.case_id, TaskId=tid, FileId=fid, FileName=file_name, NoteId=note.id)
    return {"message": f"File '{file_name}' converted to note successfully", "toast_class": "success-subtle", "note": note.to_json()}, 200


@task_blueprint.route("/<cid>/add_files/<tid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def add_files(cid, tid):
    """Add files to a task"""
    if CommonModel.get_case(cid):
        task = CommonModel.get_task(tid)
        if task:
            if CommonModel.get_present_in_case(task.case_id, current_user) or current_user.is_admin():
                if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                    flowintel_log("audit", 403, "Add files to task denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                    return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                
                if len(request.files) > 0:
                    # Validate file sizes before processing
                    for file_key in request.files:
                        file = request.files[file_key]
                        is_valid, error_msg, file_size = validate_file_size(file)
                        if not is_valid:
                            flowintel_log("audit", 400, f"File upload rejected: {error_msg}", User=current_user.email, CaseId=cid, TaskId=tid, FileName=file.filename, FileSize=f"{file_size}MB")
                            return {"message": error_msg, "toast_class": "danger-subtle"}, 400
                    
                    created_files = TaskModel.add_file_core(task=task, files_list=request.files, current_user=current_user)
                    if created_files:
                        file_details = [f"{f.name} ({f.file_size} bytes, {f.file_type})" for f in created_files]
                        flowintel_log("audit", 200, "Files added to task", User=current_user.email, CaseId=cid, TaskId=tid, FilesCount=len(created_files), Files="; ".join(file_details))
                        return {"message":"Files added", "toast_class": "success-subtle"}, 200
                    return {"message":"Something goes wrong adding files", "toast_class": "danger-subtle"}, 400
                return {"message":"No Files given", "toast_class": "warning-subtle"}, 400
            flowintel_log("audit", 403, "Add files to task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
            return {"message": "Action not allowed", "toast_class": "warning-subtle"}, 403
        return {"message":"Task not found", "toast_class": "danger-subtle"}, 404
    return {"message":"Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/get_files/<tid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def get_files(cid, tid):
    """Get files of a task"""
    case = CommonModel.get_case(cid)
    if case:
        if not check_user_private_case(case):
            flowintel_log("audit", 403, "Get files of a task: Private case: Permission denied", User=current_user.email, CaseId=cid, TaskId=tid)            
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        
        task = CommonModel.get_task(tid)
        if task:
            file_list = [file.to_json() for file in task.files]
            flowintel_log("audit", 200, "Get files of a task", User=current_user.email, CaseId=cid, TaskId=tid)
            return {"files": file_list}, 200
        return {"message":"Task not found", "toast_class": "danger-subtle"}, 404
    return {"message":"Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task_board", methods=['GET'])
@login_required
def task_board(cid):
    """Tasks of a case for the task board, with the statuses each task can be moved to by the user"""
    case = CommonModel.get_case(cid)
    if not case:
        return {"message": "Case not found", "toast_class": "danger-subtle"}, 404
    if not check_user_private_case(case):
        flowintel_log("audit", 403, "Task board: Private case: Permission denied", User=current_user.email, CaseId=cid)
        return {"message": "Permission denied", "toast_class": "danger-subtle"}, 403
    return TaskModel.get_task_board(case, current_user), 200


@task_blueprint.route("/<cid>/sort_tasks", methods=['GET'])
@login_required
def sort_tasks(cid):
    """Sort Tasks"""
    case = CommonModel.get_case(cid)

    if not check_user_private_case(case):
        flowintel_log("audit", 403, "Sort tasks: Private case: Permission denied", User=current_user.email, CaseId=cid)
        return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
    
    filter_by = request.args.get('filter')
    status = request.args.get('status')
    tags = request.args.get('tags')
    taxonomies = request.args.get('taxonomies')
    or_and_taxo = request.args.get("or_and_taxo")

    galaxies = request.args.get('galaxies')
    clusters = request.args.get('clusters')
    or_and_galaxies = request.args.get("or_and_galaxies")

    custom_tags = request.args.get('custom_tags')
    q = request.args.get('q', None, type=str)
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 10, type=int)

    if status == 'true':
        status = True
    elif status == 'false' or not status:
        status = False

    if tags:
        tags = ast.literal_eval(tags)
    if taxonomies:
        taxonomies = ast.literal_eval(taxonomies)

    if galaxies:
        galaxies = ast.literal_eval(galaxies)
    if clusters:
        clusters = ast.literal_eval(clusters)

    if custom_tags:
        custom_tags = ast.literal_eval(custom_tags)

    return TaskModel.sort_tasks(case, 
                                current_user, 
                                taxonomies, 
                                galaxies, 
                                tags, 
                                clusters,
                                custom_tags,
                                or_and_taxo, or_and_galaxies, 
                                completed=status,
                                filter=filter_by,
                                title_search=q,
                                page=page,
                                per_page=per_page)


@task_blueprint.route("/<cid>/task/<tid>/notify_user", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def notify_user(cid, tid):
    """Notify a user about a task"""
    if CommonModel.get_case(cid):
        if "user_id" in request.json:
            user = request.json["user_id"]
            task = CommonModel.get_task(tid)
            if task:
                if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
                    if CaseModel.notify_user(task, user):
                        flowintel_log("audit", 200, "User notified about task", User=current_user.email, CaseId=cid, TaskId=tid, NotifiedUserId=user)
                        return {"message":"User notified", "toast_class": "success-subtle"}, 200
                    return {"message":"Something goes wrong", "toast_class": "danger-subtle"}, 400
                flowintel_log("audit", 403, "Notify user about task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
                return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
            return {"message":"Task not found", "toast_class": "danger-subtle"}, 404
        return {"message": "'user_id' is missing", "toast_class": "danger-subtle"}, 404
    return {"message": "Case not found", "toast_class": "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/export_notes", methods=['GET'])
@login_required
@task_case_bound_required
def export_notes(cid, tid):
    """Export note of a task"""
    case = CommonModel.get_case(cid)
    if case:
        if not check_user_private_case(case):
            flowintel_log("audit", 403, "Export note of a task: Private case: Permission denied", User=current_user.email, CaseId=cid, TaskId=tid)
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        
        if CommonModel.get_task(tid):
            if "type" in request.args:
                if "note_id" in request.args:
                    type_req = request.args.get("type")
                    note_id = request.args.get("note_id")
                    task_note = CommonModel.get_task_note(note_id)
                    if not task_note or task_note.task_id != int(tid):
                        return {"message": "Note not found", 'toast_class': "danger-subtle"}, 404
                    res = CommonModel.export_notes(case_task=False, case_task_id=tid, type_req=type_req, note_id=note_id)
                    CommonModel.delete_temp_folder()
                    if isinstance(res, dict):
                        flowintel_log("error", 400, "Export notes of a task failed", User=current_user.email, CaseId=cid, TaskId=tid, ExportType=type_req, NoteId=note_id, ErrorMessage=res.get("message"))
                        return res, 400
                    flowintel_log("audit", 200, "Export notes of a task", User=current_user.email, CaseId=cid, TaskId=tid, ExportType=type_req, NoteId=note_id)
                    return res
                return {"message": "'note_id' is missing", 'toast_class': "warning-subtle"}, 400
            return {"message": "'type' is missing", 'toast_class': "warning-subtle"}, 400
        return {"message": "Task not found", 'toast_class': "danger-subtle"}, 404
    return {"message": "Case not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/get_taxonomies_task/<tid>", methods=['GET'])
@login_required
def get_taxonomies_task(tid):
    """Get all taxonomies for a task"""
    task = CommonModel.get_task(tid)
    if task:
        if not check_user_private_case(CommonModel.get_case(task.case_id)):
            flowintel_log("audit", 403, "Get taxonomies of a task: Private case: Permission denied", User=current_user.email, CaseId=task.case_id, TaskId=tid)
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        
        tags = CommonModel.get_task_tags_json(tid)
        taxonomies = []
        if tags:
            for tag in tags:
                if not tag["name"].split(":")[0] in taxonomies:
                    taxonomies.append(tag["name"].split(":")[0])
        return {"tags": tags, "taxonomies": taxonomies}
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404

@task_blueprint.route("/get_galaxies_task/<tid>", methods=['GET'])
@login_required
def get_galaxies_task(tid):
    """Get all galaxies for a task"""
    task = CommonModel.get_task(tid)
    if task:
        if not check_user_private_case(CommonModel.get_case(task.case_id)):
            flowintel_log("audit", 403, "Get galaxies of a task: Private case: Permission denied", User=current_user.email, CaseId=task.case_id, TaskId=tid)
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        
        clusters = CommonModel.get_task_clusters(tid)
        galaxies = []
        seen_galaxy_ids = set()
        if clusters:
            for i, cluster in enumerate(clusters):
                loc_g = CommonModel.get_galaxy(cluster.galaxy_id)
                if loc_g.id not in seen_galaxy_ids:
                    seen_galaxy_ids.add(loc_g.id)
                    galaxies.append(loc_g.to_json())
                clusters[i] = cluster.to_json()
        
        # Galaxy without cluster
        loc_galax = CommonModel.get_task_galaxies(tid)
        for loc_g in loc_galax:
            if loc_g.id not in seen_galaxy_ids:
                seen_galaxy_ids.add(loc_g.id)
                galaxies.append(loc_g.to_json())

        return {"clusters": clusters, "galaxies": galaxies}
    return {"message": "task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/change_order/<tid>", methods=["GET",'POST'])
@login_required
@editor_required
@task_case_bound_required
def change_order(cid, tid):
    """Change the order of tasks"""
    case = CommonModel.get_case(cid)
    if case:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            task = CommonModel.get_task(tid)
            if task:
                if task.case_id == case.id:
                    try:
                        changed = TaskModel.change_order(case, task, request.json, current_user)
                    except PermissionError as error:
                        flowintel_log("audit", 403, "Change task order denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                        return {"message": str(error), "toast_class": "warning-subtle"}, 403
                    if changed:
                        flowintel_log("audit", 200, "Task order changed", User=current_user.email, CaseId=cid, TaskId=tid)
                        return {"message": "Order changed", 'toast_class': "success-subtle"}, 200
                    return {"message": "New index is not one of an other task", 'toast_class': "danger-subtle"}, 400
                return {"message": "Task not in this case", 'toast_class': "danger-subtle"}, 400
            return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404
        flowintel_log("audit", 403, "Change task order: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/get_task_modules", methods=['GET'])
@login_required
def get_task_modules():
    """Get all modules"""
    return {"modules": CommonModel.get_modules_by_case_task('task')}, 200

@task_blueprint.route("/<cid>/task/<tid>/call_module_task_no_instance", methods=['GET', 'POST'])
@login_required
@misp_editor_required
@task_case_bound_required
def call_module_task_no_instance(cid, tid):
    """Run a module"""
    case = CommonModel.get_case(cid)
    if not check_user_private_case(case):
        flowintel_log("audit", 403, "Call module on task: Private case: Permission denied", User=current_user.email, CaseId=cid, TaskId=tid)
        return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403

    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Call module on task: Org not assigned to case", User=current_user.email, CaseId=cid, TaskId=tid)
        return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403

    task = CommonModel.get_task(tid)
    if task:
        if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
            flowintel_log("audit", 403, "Call module denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
            return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
        module = request.args.get("module")
        user_id = request.args.get("user_id")
        res = TaskModel.call_module_task_no_instance(module, task, case, current_user, user_id)
        if res:
            res["toast_class"] = "danger-subtle"
            return jsonify(res), 400
        flowintel_log("audit", 200, "Call module on task without instance", User=current_user.email, CaseId=cid, TaskId=tid, Module=module)
        return {"message": "Module used", 'toast_class': "success-subtle"}, 200
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/get_custom_tags_task/<tid>", methods=['GET'])
@login_required
def get_custom_tags_task(tid):
    """Get all custom tags for a task"""
    task = CommonModel.get_task(tid)
    if task:
        if not check_user_private_case(CommonModel.get_case(task.case_id)):
            flowintel_log("audit", 403, "Get custom tags of a task: Private case: Permission denied", User=current_user.email, CaseId=task.case_id, TaskId=tid)
            return {"message": "Permission denied", 'toast_class': "danger-subtle"}, 403
        return {"custom_tags": CommonModel.get_task_custom_tags_json(tid)}, 200
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


##############
# Urls/Tools #
##############

@task_blueprint.route("/<cid>/task/<tid>/create_url_tool", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def create_url_tool(cid,tid):
    """Create a new Url/Tool"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Create URL/Tool denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if "name" in request.json:
                url_tool = TaskModel.create_url_tool(tid, request.json["name"], current_user)
                if url_tool:
                    flowintel_log("audit", 200, "URL/Tool created for task", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, UrlToolId=url_tool.id, UrlToolName=url_tool.name)
                    return {"message": f"Url/Tool created", "id": url_tool.id, 'toast_class': "success-subtle", "icon": "fas fa-plus"}, 200 
                return {"message": "Error creating Url/Tool", 'toast_class': "danger-subtle"}, 400
            return {"message": "Need to pass 'name", 'toast_class': "warning-subtle"}, 400
        flowintel_log("audit", 403, "Create URL/Tool for task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/edit_url_tool/<utid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def edit_url_tool(cid, tid, utid):
    """Edit a Url/Tool"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Edit URL/Tool denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid, UrlToolId=utid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if "name" in request.json:
                if TaskModel.edit_url_tool(tid, utid, request.json["name"], current_user):
                    flowintel_log("audit", 200, "URL/Tool edited for task", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, UrlToolId=utid, UrlToolName=request.json["name"])
                    return {"message": "Url/Tool edited", 'toast_class': "success-subtle"}, 200 
                return {"message": "Url/Tool not found", 'toast_class': "danger-subtle"}, 404
            return {"message": "Need to pass 'name", 'toast_class': "warning-subtle"}, 400
        flowintel_log("audit", 403, "Edit URL/Tool for task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid, UrlToolId=utid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/delete_url_tool/<utid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def delete_url_tool(cid, tid, utid):
    """Delete a Url/Tool"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Delete URL/Tool denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid, UrlToolId=utid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            url_tool = TaskModel.get_url_tool(utid)
            if url_tool and TaskModel.delete_url_tool(tid, utid, current_user):
                flowintel_log("audit", 200, "URL/Tool deleted from task", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, UrlToolId=utid, UrlToolName=url_tool.name)
                return {"message": "Url/Tool deleted", 'toast_class': "success-subtle", "icon": "fas fa-trash"}, 200 
            return {"message": "Url/Tool not found", 'toast_class': "danger-subtle"}, 404
        flowintel_log("audit", 403, "Delete URL/Tool from task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid, UrlToolId=utid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


######################
# External reference #
######################
@task_blueprint.route("/<cid>/task/<tid>/create_external_reference", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def create_external_reference(cid, tid):
    """Create a new External Reference"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Create external reference denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if "url" in request.json:
                url, url_error = TaskModel.check_external_url(request.json["url"])
                if url_error:
                    return {"message": url_error, 'toast_class': "warning-subtle"}, 400
                external_ref = TaskModel.create_external_reference(tid, url, current_user)
                if external_ref:
                    flowintel_log("audit", 200, "External reference created for task", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=external_ref.id, URL=external_ref.url)
                    return {"message": "External reference created", "id": external_ref.id, 'toast_class': "success-subtle", "icon": "fas fa-plus"}, 200 
                return {"message": "Error creating external reference", 'toast_class': "danger-subtle"}, 400
            return {"message": "Need to pass 'url'", 'toast_class': "warning-subtle"}, 400
        flowintel_log("audit", 403, "Create external reference for task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/edit_external_reference/<erid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def edit_external_reference(cid, tid, erid):
    """Edit an External Reference"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Edit external reference denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if "url" in request.json:
                url, url_error = TaskModel.check_external_url(request.json["url"])
                if url_error:
                    return {"message": url_error, 'toast_class': "warning-subtle"}, 400
                if TaskModel.edit_external_reference(tid, erid, url, current_user):
                    flowintel_log("audit", 200, "External reference edited for task", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid, URL=url)
                    return {"message": "External reference edited", 'toast_class': "success-subtle"}, 200 
                return {"message": "External reference not found", 'toast_class': "danger-subtle"}, 404
            return {"message": "Need to pass 'url'", 'toast_class': "warning-subtle"}, 400
        flowintel_log("audit", 403, "Edit external reference for task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/delete_external_reference/<erid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def delete_external_reference(cid, tid, erid):
    """Delete an External Reference"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Delete external reference denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            external_ref = TaskModel.get_external_reference(erid)
            if not external_ref or external_ref.task_id != int(tid):
                return {"message": "External reference not found", 'toast_class': "danger-subtle"}, 404
            
            external_ref_url = external_ref.url
            TaskModel.delete_external_reference(external_ref, current_user)
            flowintel_log("audit", 200, "External reference deleted from task", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid, URL=external_ref_url)
            return {"message": "External reference deleted", 'toast_class': "success-subtle", "icon": "fas fa-trash"}, 200
        flowintel_log("audit", 403, "Delete external reference from task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


def _probe_external_url(url):
    """Probe a URL to detect common connection failures before invoking misp-modules."""
    try:
        parsed_url = urlparse(url)
    except ValueError:
        return "The URL is not valid"

    if parsed_url.scheme not in ["http", "https"]:
        return "Only http:// and https:// URLs are allowed"

    if not parsed_url.hostname:
        return "The URL is missing a hostname"

    try:
        addrinfo = socket.getaddrinfo(parsed_url.hostname, None)
    except socket.gaierror:
        return "The host likely doesn't exist (DNS resolution failed)"

    for result in addrinfo:
        ip = result[4][0]
        parsed_ip = ipaddress.ip_address(ip)
        if (
            parsed_ip.is_private
            or parsed_ip.is_loopback
            or parsed_ip.is_link_local
            or parsed_ip.is_multicast
            or parsed_ip.is_reserved
            or parsed_ip.is_unspecified
        ):
            return "The URL resolves to a restricted network address"

    try:
        requests.head(url, timeout=10, allow_redirects=True)
    except requests.exceptions.ConnectionError as e:
        message = str(e).lower()
        if "name or service not known" in message or "nodename nor servname" in message or "failed to resolve" in message or "name resolution" in message:
            return "The host likely doesn't exist (DNS resolution failed)"
        if "remotedisconnected" in message or "connection aborted" in message or "connection reset" in message or "connection refused" in message:
            return "The host refused our connection"
        return "Could not connect to the host"
    except requests.exceptions.Timeout:
        return "The host did not respond in time"
    except requests.exceptions.InvalidURL:
        return "The URL is not valid"
    except requests.exceptions.MissingSchema:
        return "The URL is missing a scheme (e.g. https://)"
    except requests.exceptions.RequestException:
        return None
    return None


@task_blueprint.route("/<cid>/task/<tid>/convert_external_reference_to_note/<erid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def convert_external_reference_to_note(cid, tid, erid):
    """Convert an external reference URL to a task note"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Convert external reference to note denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            external_ref = TaskModel.get_external_reference(erid)
            if not external_ref or external_ref.task_id != int(tid):
                return {"message": "External reference not found", 'toast_class': "danger-subtle"}, 404

            probe_error = _probe_external_url(external_ref.url)
            if probe_error:
                flowintel_log("audit", 400, "External reference conversion failed", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid, URL=external_ref.url, Error=probe_error)
                return {"message": f"Conversion failed: {probe_error}", "toast_class": "danger-subtle"}, 400

            module_data = {
                "module": "html_to_markdown",
                "url": external_ref.url
            }
            result = query_post_query(module_data)
            
            if "error" in result:
                error_msg = result["error"]
                flowintel_log("audit", 400, "External reference conversion failed", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid, URL=external_ref.url, Error=error_msg)
                return {"message": f"Conversion failed: {error_msg}", "toast_class": "danger-subtle"}, 400
            
            if "message" in result and result.get("toast_class") == "danger-subtle":
                error_msg = result["message"]
                flowintel_log("audit", 400, "External reference conversion failed", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid, URL=external_ref.url, Error=error_msg)
                return {"message": f"Conversion failed: {error_msg}", "toast_class": "danger-subtle"}, 400
            
            if "results" not in result or not result["results"]:
                flowintel_log("audit", 400, "External reference conversion failed", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid, URL=external_ref.url, Error="No results returned")
                return {"message": "Conversion failed: No results returned from module", "toast_class": "danger-subtle"}, 400
            
            content = result["results"][0].get("values", [""])[0] if result["results"] else ""
            
            if not content:
                flowintel_log("audit", 400, "External reference conversion failed", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid, URL=external_ref.url, Error="Empty content")
                return {"message": "Conversion failed: Empty content returned", "toast_class": "danger-subtle"}, 400
            
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            header = f"""## Imported from {external_ref.url}

*Converted on {timestamp}*

---

"""
            final_content = header + content
            
            # Create the note
            note = Note(
                uuid=str(uuid.uuid4()),
                note=final_content,
                task_id=task.id,
                task_order_id=task.nb_notes + 1
            )
            task.nb_notes += 1
            db.session.add(note)
            db.session.commit()
            
            TaskModel.update_task_time_modification(task, current_user, f"Note created from external reference '{external_ref.url}'")
            
            flowintel_log("audit", 200, "External reference converted to note", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid, URL=external_ref.url, NoteId=note.id)
            return {"message": "External reference converted to note successfully", "toast_class": "success-subtle", "note": note.to_json()}, 200
        flowintel_log("audit", 403, "Convert external reference to note: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid, ExternalRefId=erid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


######################
# MISP Object links  #
######################

@task_blueprint.route("/<cid>/task/<tid>/get_misp_object_links", methods=['GET'])
@login_required
@task_case_bound_required
def get_misp_object_links(cid, tid):
    """Get all MISP objects linked to a task"""
    task = CommonModel.get_task(tid)
    if task:
        case = CommonModel.get_case(cid)
        if not case:
            return {"message": "Case Not found", 'toast_class': "danger-subtle"}, 404
        if case.is_private and not CommonModel.get_present_in_case(cid, current_user) and not current_user.is_admin():
            return {"message": "Action not Allowed", "toast_class": "warning-subtle"}, 403
        links = TaskModel.get_misp_object_links(tid)
        return {"misp_object_links": links}, 200
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/link_misp_object", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def link_misp_object(cid, tid):
    """Link a MISP object (from the current case) to a task"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Link MISP object denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if "misp_object_id" not in request.json:
                return {"message": "Need to pass 'misp_object_id'", 'toast_class': "warning-subtle"}, 400
            link = TaskModel.link_misp_object(tid, request.json["misp_object_id"], current_user)
            if link:
                flowintel_log("audit", 200, "MISP object linked to task", User=current_user.email, CaseId=cid, TaskId=tid, MispObjectId=request.json["misp_object_id"])
                return {"message": "MISP object linked", "link": link.to_json(), 'toast_class': "success-subtle"}, 200
            return {"message": "MISP object not found or does not belong to this case", 'toast_class': "danger-subtle"}, 404
        flowintel_log("audit", 403, "Link MISP object to task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
        return {"message": "Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/unlink_misp_object/<oid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def unlink_misp_object(cid, tid, oid):
    """Remove the link between a MISP object and a task"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Unlink MISP object denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if TaskModel.unlink_misp_object(tid, oid, current_user):
                flowintel_log("audit", 200, "MISP object unlinked from task", User=current_user.email, CaseId=cid, TaskId=tid, MispObjectId=oid)
                return {"message": "MISP object unlinked", 'toast_class': "success-subtle"}, 200
            return {"message": "Link not found", 'toast_class': "danger-subtle"}, 404
        flowintel_log("audit", 403, "Unlink MISP object from task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
        return {"message": "Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/get_misp_attribute_links", methods=['GET'])
@login_required
@task_case_bound_required
def get_misp_attribute_links(cid, tid):
    """Get all standalone MISP attributes linked to a task"""
    task = CommonModel.get_task(tid)
    if task:
        case = CommonModel.get_case(cid)
        if not case:
            return {"message": "Case Not found", 'toast_class': "danger-subtle"}, 404
        if case.is_private and not CommonModel.get_present_in_case(cid, current_user) and not current_user.is_admin():
            return {"message": "Action not Allowed", "toast_class": "warning-subtle"}, 403
        links = TaskModel.get_misp_attribute_links(tid)
        return {"misp_attribute_links": links}, 200
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/link_misp_attribute", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def link_misp_attribute(cid, tid):
    """Link a standalone MISP attribute (from the current case) to a task"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Link MISP attribute denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if "misp_attribute_id" not in request.json:
                return {"message": "Need to pass 'misp_attribute_id'", 'toast_class': "warning-subtle"}, 400
            link = TaskModel.link_misp_attribute(tid, request.json["misp_attribute_id"], current_user)
            if link:
                flowintel_log("audit", 200, "Standalone MISP attribute linked to task", User=current_user.email, CaseId=cid, TaskId=tid, MispAttributeId=request.json["misp_attribute_id"])
                return {"message": "Standalone MISP attribute linked", "link": link.to_json(), 'toast_class': "success-subtle"}, 200
            return {"message": "Standalone MISP attribute not found or does not belong to this case", 'toast_class': "danger-subtle"}, 404
        flowintel_log("audit", 403, "Link MISP attribute to task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
        return {"message": "Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/unlink_misp_attribute/<aid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def unlink_misp_attribute(cid, tid, aid):
    """Remove the link between a standalone MISP attribute and a task"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Unlink MISP attribute denied: Task in restricted status", User=current_user.email, CaseId=cid, TaskId=tid)
                return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if TaskModel.unlink_misp_attribute(tid, aid, current_user):
                flowintel_log("audit", 200, "Standalone MISP attribute unlinked from task", User=current_user.email, CaseId=cid, TaskId=tid, MispAttributeId=aid)
                return {"message": "Standalone MISP attribute unlinked", 'toast_class': "success-subtle"}, 200
            return {"message": "Link not found", 'toast_class': "danger-subtle"}, 404
        flowintel_log("audit", 403, "Unlink MISP attribute from task: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
        return {"message": "Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


###########
# Subtask #
###########

@task_blueprint.route("/<cid>/task/<tid>/create_subtask", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def create_subtask(cid,tid):
    """Create a new subtask"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Create subtask denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if "description" in request.json:
                subtask = TaskModel.create_subtask(tid, request.json["description"], current_user)
                if subtask:
                    flowintel_log("audit", 200, "Subtask created", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, SubtaskId=subtask.id, SubtaskDescription=subtask.description)
                    return {"message": f"Subtask created", "id": subtask.id, 'toast_class': "success-subtle", "icon": "fas fa-plus"}, 200 
                return {"message": "Error creating subtask", 'toast_class': "danger-subtle"}, 400
            return {"message": "Need to pass 'description", 'toast_class': "warning-subtle"}, 400
        flowintel_log("audit", 403, "Create subtask: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/edit_subtask/<sid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def edit_subtask(cid, tid, sid):
    """Edit a subtask"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Edit subtask denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid, SubtaskId=sid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            if "description" in request.json:
                if TaskModel.edit_subtask(tid, sid, request.json["description"], current_user):
                    flowintel_log("audit", 200, "Subtask edited", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, SubtaskId=sid, SubtaskDescription=request.json["description"])
                    return {"message": "Subtask edited", 'toast_class': "success-subtle"}, 200 
                return {"message": "Subtask not found", 'toast_class': "danger-subtle"}, 404
            return {"message": "Need to pass 'description", 'toast_class': "warning-subtle"}, 400
        flowintel_log("audit", 403, "Edit subtask: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid, SubtaskId=sid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/complete_subtask/<sid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def complete_subtask(cid, tid, sid):
    """Complete a subtask"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Complete subtask denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid, SubtaskId=sid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            subtask = TaskModel.get_subtask(sid)
            if subtask and TaskModel.complete_subtask(tid, sid, current_user):
                # Refresh to get updated state after toggle
                db.session.refresh(subtask)
                action = "Subtask completed" if subtask.completed else "Subtask uncompleted"
                flowintel_log("audit", 200, action, User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, SubtaskId=sid, SubtaskDescription=subtask.description)
                return {"message": action, 'toast_class': "success-subtle"}, 200 
            return {"message": "Subtask not found", 'toast_class': "danger-subtle"}, 404
        flowintel_log("audit", 403, "Complete subtask: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid, SubtaskId=sid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/delete_subtask/<sid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def delete_subtask(cid, tid, sid):
    """Delete a subtask"""
    task = CommonModel.get_task(tid)
    if task:
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                flowintel_log("audit", 403, "Delete subtask denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid, SubtaskId=sid)
                return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
            subtask = TaskModel.get_subtask(sid)
            if subtask and TaskModel.delete_subtask(tid, sid, current_user):
                flowintel_log("audit", 200, "Subtask deleted", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, SubtaskId=sid, SubtaskDescription=subtask.description)
                return {"message": "Subtask deleted", 'toast_class': "success-subtle", "icon": "fas fa-trash"}, 200 
            return {"message": "Subtask not found", 'toast_class': "danger-subtle"}, 404
        flowintel_log("audit", 403, "Delete subtask: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid, SubtaskId=sid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404


@task_blueprint.route("/<cid>/task/<tid>/move_subtask/<sid>", methods=['POST'])
@login_required
@editor_required
@task_case_bound_required
def move_subtask(cid, tid, sid):
    """Move a subtask to a position (drag and drop): json {"index": 0-based position}"""
    if not CommonModel.get_case(cid):
        return {"message": "Case Not found", 'toast_class': "danger-subtle"}, 404
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        flowintel_log("audit", 403, "Move subtask: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid, SubtaskId=sid)
        return {"message": "Action not Allowed", "toast_class": "warning-subtle"}, 403
    task = CommonModel.get_task(tid)
    if not task:
        return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404
    if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
        flowintel_log("audit", 403, "Move subtask denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid, SubtaskId=sid)
        return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
    subtask = TaskModel.get_subtask(sid)
    if not subtask or subtask.task_id != task.id:
        return {"message": "Subtask Not found", 'toast_class': "danger-subtle"}, 404
    data = request.get_json(silent=True) or {}
    try:
        index = int(data.get("index"))
    except (TypeError, ValueError):
        return {"message": "Need to pass 'index' (integer)", 'toast_class': "warning-subtle"}, 400
    if index < 0:
        return {"message": "'index' must be 0 or more", 'toast_class': "warning-subtle"}, 400
    order = TaskModel.move_subtask_to(task, subtask, index, current_user)
    flowintel_log("audit", 200, "Subtask moved", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, SubtaskId=sid, Index=index)
    return {"message": "Order changed", "order": order, 'toast_class': "success-subtle"}, 200


@task_blueprint.route("/<cid>/task/<tid>/change_order_subtask/<sid>", methods=['GET'])
@login_required
@editor_required
@task_case_bound_required
def change_order_subtask(cid, tid, sid):
    """Change the order of tasks"""
    if CommonModel.get_case(cid):
        if CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin():
            task = CommonModel.get_task(tid)
            if task:
                if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
                    flowintel_log("audit", 403, "Change subtask order denied: Task in Requested or Rejected status", User=current_user.email, CaseId=cid, TaskId=tid, SubtaskId=sid)
                    return {"message": "Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", "toast_class": "warning-subtle"}, 403
                subtask = TaskModel.get_subtask(sid)
                if subtask:
                    if subtask.task_id != task.id:
                        return {"message": "Subtask Not found", 'toast_class': "danger-subtle"}, 404
                    up_down = None
                    if "up_down" in request.args:
                        up_down = request.args.get("up_down")
                        TaskModel.change_order_subtask(task, subtask, up_down, current_user)
                        flowintel_log("audit", 200, "Subtask order changed", User=current_user.email, CaseId=cid, TaskId=tid, TaskTitle=task.title, SubtaskId=sid, Direction=up_down)
                        return {"message": "Order changed", 'toast_class': "success-subtle"}, 200
                    return {"message": "Need to pass up_down", 'toast_class': "danger-subtle"}, 400
                return {"message": "Subtask Not found", 'toast_class': "danger-subtle"}, 404
            return {"message": "Task Not found", 'toast_class': "danger-subtle"}, 404
        flowintel_log("audit", 403, "Change subtask order: Action not allowed", User=current_user.email, CaseId=cid, TaskId=tid, SubtaskId=sid)
        return {"message":"Action not Allowed", "toast_class": "warning-subtle"}, 403
    return {"message": "Case Not found", 'toast_class': "danger-subtle"}, 404
