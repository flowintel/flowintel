"""Routes of the file manager (static/js/components/file_manager.js), for the files of a case
(no task_id) or of a task (task_id in the query string / JSON body). Logic in files_core.py.

Listing follows case visibility. ZIP downloads follow the individual file download permissions.
Writing: an editor who is a member of the case or an admin; a restricted task (Requested /
Rejected…) can only be changed by Admin, Case Admin or Queue Admin, as everywhere else.
"""
import json

from flask import jsonify, request
from flask_login import login_required, current_user
from sqlalchemy.exc import IntegrityError

from .case import case_blueprint
from .CaseCore import CaseModel
from .TaskCore import TaskModel
from . import common_core as CommonModel
from . import files_core as FilesCore
from ..decorators import editor_required
from ..extensions import db
from ..utils.logger import flowintel_log


def _err(e):
    return {"message": e.message, "toast_class": "danger-subtle" if e.status >= 500 else "warning-subtle"}, e.status


def _task_id():
    if request.is_json:
        data = request.get_json(silent=True)
        tid = data.get("task_id") if isinstance(data, dict) else None
        if tid not in (None, ""):
            return tid
    return request.args.get("task_id") or request.form.get("task_id")


def _scope_for(cid, write):
    """The scope (case or task) if the user may read it (write=False) or change it (write=True)."""
    scope = FilesCore.get_scope(cid, _task_id())
    if not (CommonModel.get_present_in_case(cid, current_user) or current_user.is_admin()):
        raise FilesCore.FilesError("Permission denied", 403)
    if write and scope.task and TaskModel.is_task_restricted(scope.task) and not TaskModel.can_edit_requested_task(current_user):
        raise FilesCore.FilesError("Task in Requested or Rejected status can only be modified by Admin, Case Admin or Queue Admin", 403)
    return scope


def _body():
    return request.get_json(silent=True) or {}


@case_blueprint.route("/<cid>/files/tree", methods=['GET'])
@login_required
def files_tree(cid):
    try:
        scope = FilesCore.get_scope(cid, _task_id())
        if not CommonModel.can_view_case(scope.case, current_user):
            raise FilesCore.FilesError("Permission denied", 403)
        can_download_case = current_user.is_admin() or CommonModel.get_present_in_case(scope.case.id, current_user)
        can_download_tasks = can_download_case and not current_user.read_only()
        can_import = can_download_tasks and (
            not scope.task or not TaskModel.is_task_restricted(scope.task) or TaskModel.can_edit_requested_task(current_user)
        )
        return {
            **FilesCore.tree(scope, include_note_usage=can_import, can_download_case=can_download_case,
                             can_download_tasks=can_download_tasks),
            "can_download_case": can_download_case,
            "can_download_tasks": can_download_tasks,
        }, 200
    except FilesCore.FilesError as e:
        return _err(e)


@case_blueprint.route("/<cid>/files/folder", methods=['POST'])
@login_required
@editor_required
def files_create_folder(cid):
    try:
        scope = _scope_for(cid, write=True)
        data = _body()
        folder = FilesCore.create_folder(scope, data.get("name"), data.get("parent_id"), current_user)
        flowintel_log("audit", 200, "Folder created", User=current_user.email, CaseId=cid, TaskId=scope.task.id if scope.task else None, FolderId=folder.id, FolderName=folder.name)
        return {"message": "Folder created", "folder": folder.to_json(), "toast_class": "success-subtle"}, 200
    except FilesCore.FilesError as e:
        return _err(e)


@case_blueprint.route("/<cid>/files/folder/<fid>/rename", methods=['POST'])
@login_required
@editor_required
def files_rename_folder(cid, fid):
    try:
        scope = _scope_for(cid, write=True)
        folder = FilesCore.rename_folder(scope, fid, _body().get("name"), current_user)
        flowintel_log("audit", 200, "Folder renamed", User=current_user.email, CaseId=cid, FolderId=folder.id, FolderName=folder.name)
        return {"message": "Folder renamed", "folder": folder.to_json(), "toast_class": "success-subtle"}, 200
    except FilesCore.FilesError as e:
        return _err(e)


@case_blueprint.route("/<cid>/files/folder/<fid>/content", methods=['GET'])
@login_required
def files_folder_content(cid, fid):
    """Counts shown in the delete confirmation."""
    try:
        scope = _scope_for(cid, write=False)
        return FilesCore.folder_content_count(scope, fid), 200
    except FilesCore.FilesError as e:
        return _err(e)


@case_blueprint.route("/<cid>/files/folder/<fid>/delete", methods=['POST'])
@login_required
@editor_required
def files_delete_folder(cid, fid):
    try:
        scope = _scope_for(cid, write=True)
        mode = _body().get("mode")
        res = FilesCore.delete_folder(scope, fid, mode, current_user)
        flowintel_log("audit", 200, "Folder deleted", User=current_user.email, CaseId=cid, TaskId=scope.task.id if scope.task else None, FolderId=fid, Mode=mode, DeletedFiles=res["deleted_files"])
        return {"message": "Folder deleted", **res, "toast_class": "success-subtle"}, 200
    except FilesCore.FilesError as e:
        return _err(e)


@case_blueprint.route("/<cid>/files/file/<fid>/rename", methods=['POST'])
@login_required
@editor_required
def files_rename_file(cid, fid):
    try:
        scope = _scope_for(cid, write=True)
        file = FilesCore.rename_file(scope, fid, _body().get("name"), current_user)
        flowintel_log("audit", 200, "File renamed", User=current_user.email, CaseId=cid, FileId=file.id, FileName=file.name)
        return {"message": "File renamed", "file": file.to_json(), "toast_class": "success-subtle"}, 200
    except FilesCore.FilesError as e:
        return _err(e)


@case_blueprint.route("/<int:cid>/files/file/<int:fid>/misp_object", methods=['POST'])
@login_required
@editor_required
def files_misp_object(cid, fid):
    try:
        data = request.get_json(silent=True) if request.is_json else {}
        if not isinstance(data, dict):
            raise FilesCore.FilesError("Expected a JSON object")
        scope = _scope_for(cid, write=True)
        file = FilesCore.get_file_for_misp(scope, fid)
        result, created, changed = FilesCore.convert_file_to_misp(scope, file, current_user)
        status = 201 if created else 200
        if changed:
            flowintel_log("audit", status, result["message"], User=current_user.email, CaseId=cid,
                          TaskId=scope.task.id if scope.task else None, FileId=fid, ObjectId=result["object_id"])
            sync_result = CaseModel.trigger_misp_send_on_change(cid, current_user)
            result = CaseModel.with_misp_automation_message(result, sync_result)
        return result, status
    except FilesCore.FilesError as e:
        db.session.rollback()
        return _err(e)
    except IntegrityError:
        db.session.rollback()
        return _err(FilesCore.FilesError("The file changed. Refresh and try again.", 409))


@case_blueprint.route("/<int:cid>/files/file/<int:fid>/email_preview", methods=['GET'])
@login_required
def files_email_preview(cid, fid):
    try:
        scope = _scope_for(cid, write=False)
        if scope.task and current_user.read_only():
            raise FilesCore.FilesError("Permission denied", 403)
        preview = FilesCore.preview_email(scope, fid)
    except FilesCore.FilesError as e:
        return _err(e)

    flowintel_log("audit", 200, "Email file previewed", User=current_user.email, CaseId=cid,
                  TaskId=scope.task.id if scope.task else None, FileId=fid)
    response = jsonify(preview)
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['Content-Security-Policy'] = "sandbox; default-src 'none'"
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@case_blueprint.route("/<cid>/files/move", methods=['POST'])
@login_required
@editor_required
def files_move(cid):
    try:
        scope = _scope_for(cid, write=True)
        data = _body()
        moved = FilesCore.move(scope, data.get("file_ids") or [], data.get("folder_ids") or [], data.get("target_id"), current_user)
        flowintel_log("audit", 200, "Files moved", User=current_user.email, CaseId=cid, TaskId=scope.task.id if scope.task else None, Moved=moved, Target=data.get("target_id"))
        return {"message": f"{moved} item(s) moved", "moved": moved, "toast_class": "success-subtle"}, 200
    except FilesCore.FilesError as e:
        return _err(e)


@case_blueprint.route("/<cid>/files/folders/ensure", methods=['POST'])
@login_required
@editor_required
def files_ensure_folders(cid):
    """JSON: parent_id, dirs ['a', 'a/b'] → {dirs: {'a': id, 'a/b': id}} (created or reused)."""
    try:
        scope = _scope_for(cid, write=True)
        data = _body()
        dirs = [d for d in (data.get("dirs") or []) if isinstance(d, str)][:FilesCore.FOLDERS_MAX]
        out = FilesCore.ensure_paths(scope, data.get("parent_id"), dirs, current_user)
        flowintel_log("audit", 200, "Folder structure created", User=current_user.email, CaseId=cid, TaskId=scope.task.id if scope.task else None, Folders=len(out))
        return {"dirs": out}, 200
    except FilesCore.FilesError as e:
        return _err(e)


@case_blueprint.route("/<cid>/files/upload", methods=['POST'])
@login_required
@editor_required
def files_upload(cid):
    """multipart: files0..n, folder_id, task_id, paths (JSON list of relative paths, for a dropped folder)."""
    from ..utils.utils import validate_file_size
    try:
        scope = _scope_for(cid, write=True)
        files_list = request.files
        if not files_list:
            return {"message": "No files provided", "toast_class": "warning-subtle"}, 400
        for key in files_list:
            f = files_list[key]
            if f.filename:
                ok, error_msg, size_mb = validate_file_size(f)
                if not ok:
                    flowintel_log("audit", 400, "Upload: file too large", User=current_user.email, CaseId=cid, FileName=f.filename, FileSizeMB=size_mb)
                    return {"message": error_msg, "toast_class": "danger-subtle"}, 400
        try:
            paths = json.loads(request.form.get("paths") or "[]")
        except ValueError:
            paths = []
        if scope.task:
            created = TaskModel.add_file_core(scope.task, files_list, current_user)
        else:
            created = CaseModel.add_file_core(scope.case, files_list, current_user)
        if not created:
            return {"message": "Error uploading files", "toast_class": "danger-subtle"}, 400
        FilesCore.place_uploaded(scope, created, request.form.get("folder_id"), paths, current_user)
        flowintel_log("audit", 200, "Files uploaded", User=current_user.email, CaseId=cid, TaskId=scope.task.id if scope.task else None,
                      FilesCount=len(created), TotalSize=sum(f.file_size or 0 for f in created), FolderId=request.form.get("folder_id"))
        return {"message": f"{len(created)} file(s) uploaded", "files": [f.to_json() for f in created], "toast_class": "success-subtle"}, 200
    except FilesCore.FilesError as e:
        return _err(e)


@case_blueprint.route("/<cid>/files/zip", methods=['POST'])
@login_required
def files_zip(cid):
    """JSON: file_ids, folder_ids (both empty = everything), include_tasks (case scope), name."""
    try:
        scope = _scope_for(cid, write=False)
        can_download_tasks = not current_user.read_only()
        if scope.task and not can_download_tasks:
            raise FilesCore.FilesError("Permission denied", 403)
        data = _body()
        response, count, total = FilesCore.build_zip(scope, data.get("file_ids") or [], data.get("folder_ids") or [],
                                                     can_download_tasks and bool(data.get("include_tasks", True)), data.get("name"))
        flowintel_log("audit", 200, "Files downloaded as zip", User=current_user.email, CaseId=cid, TaskId=scope.task.id if scope.task else None, FilesCount=count, TotalSize=total)
        return response
    except FilesCore.FilesError as e:
        return _err(e)
