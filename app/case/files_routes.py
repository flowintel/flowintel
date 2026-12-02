"""Routes of the file manager (static/js/components/file_manager.js), for the files of a case
(no task_id) or of a task (task_id in the query string / JSON body). Logic in files_core.py.

Reading (tree, zip): a member of the case or an admin, as the existing download routes.
Writing: an editor who is a member of the case or an admin; a restricted task (Requested /
Rejected…) can only be changed by Admin, Case Admin or Queue Admin, as everywhere else.
"""
import json

from flask import request
from flask_login import login_required, current_user

from .case import case_blueprint
from .CaseCore import CaseModel
from .TaskCore import TaskModel
from . import common_core as CommonModel
from . import files_core as FilesCore
from ..decorators import editor_required
from ..utils.logger import flowintel_log


def _err(e):
    return {"message": e.message, "toast_class": "danger-subtle" if e.status >= 500 else "warning-subtle"}, e.status


def _task_id():
    if request.is_json:
        tid = (request.get_json(silent=True) or {}).get("task_id")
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
        scope = _scope_for(cid, write=False)
        return FilesCore.tree(scope), 200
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
        data = _body()
        response, count, total = FilesCore.build_zip(scope, data.get("file_ids") or [], data.get("folder_ids") or [],
                                                     bool(data.get("include_tasks", True)), data.get("name"))
        flowintel_log("audit", 200, "Files downloaded as zip", User=current_user.email, CaseId=cid, TaskId=scope.task.id if scope.task else None, FilesCount=count, TotalSize=total)
        return response
    except FilesCore.FilesError as e:
        return _err(e)
