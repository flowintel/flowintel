"""files_core.py — the file manager of a case or a task: folders, moves, renames, uploads into a folder,
zip downloads. Shared by the case Files tab and the task Files tab (routes in case.py / task.py).

A "scope" is the place the files belong to: a case (scope.task is None) or a task of that case.
Case scope also shows, read only, a virtual "Tasks" folder with one sub-folder per task (its files),
so the whole evidence of a case can be browsed and zipped from one place.
"""
import os
import re
import zipfile
import datetime
import hashlib
import mimetypes
import tempfile
from dataclasses import dataclass

from flask import current_app, send_file
from werkzeug.utils import secure_filename

from ..extensions import db
from ..db_class.db import Case_Misp_Object, File, File_Folder, Task, Task_Misp_Object, Case_Timeline_Event
from ..utils.utils import get_object, isUUID
from .CaseCore import CaseModel
from . import common_core as CommonModel, email_preview_runner, note_image_core

FILE_FOLDER = os.path.join(os.path.join(os.getcwd(), "uploads"), "files")
NAME_MAX = 255
FOLDERS_MAX = 2000                # per scope
DEPTH_MAX = 32


class FilesError(Exception):
    """An error the user should see (message) with its HTTP status."""
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass
class Scope:
    case: object
    task: object = None

    @property
    def key(self):
        return {"task_id": self.task.id} if self.task else {"case_id": self.case.id, "task_id": None}

    def folders(self):
        if self.task:
            return File_Folder.query.filter_by(task_id=self.task.id).all()
        return File_Folder.query.filter_by(case_id=self.case.id, task_id=None).all()

    def file_query(self):
        return File.query.filter_by(**self.key)

    def files(self):
        return self.file_query().filter(File.is_listed).all()

    def owns_folder(self, folder):
        if not folder:
            return False
        if self.task:
            return folder.task_id == self.task.id
        return folder.case_id == self.case.id and folder.task_id is None

    def owns_file(self, file):
        if not file or not file.is_listed:
            return False
        if self.task:
            return file.task_id == self.task.id
        return file.case_id == self.case.id and file.task_id is None


def get_scope(cid, tid=None):
    case = CommonModel.get_case(cid)
    if not case:
        raise FilesError("Case not found", 404)
    if tid not in (None, "", "null"):
        task = CommonModel.get_task(tid)
        if not task or task.case_id != case.id:
            raise FilesError("Task not found", 404)
        return Scope(case, task)
    return Scope(case)


# ---------- names ----------

def clean_name(name):
    """A folder / file name: trimmed, no path separators, no control characters, not '.' or '..'."""
    if not isinstance(name, str):
        raise FilesError("A name is required")
    name = re.sub(r'[\x00-\x1f\x7f]', '', name).strip()
    name = name.replace('/', '-').replace('\\', '-')
    if not name or name in ('.', '..'):
        raise FilesError("A name is required")
    if len(name) > NAME_MAX:
        raise FilesError(f"A name is {NAME_MAX} characters at most")
    return name


def _sibling_folder_names(scope, parent_id, exclude_id=None):
    return {f.name.lower() for f in scope.folders() if f.parent_id == parent_id and f.id != exclude_id}


def _unique(name, taken):
    """name, or 'name (2)', 'name (3)'… if already taken (case-insensitive)."""
    if name.lower() not in taken:
        return name
    base, ext = os.path.splitext(name)
    i = 2
    while f"{base} ({i}){ext}".lower() in taken:
        i += 1
    return f"{base} ({i}){ext}"


# ---------- tree ----------

def tree(scope, *, include_note_usage, can_download_case, can_download_tasks):
    """Folders and files of the scope; for a case, plus the files of its tasks (read only)."""
    notes = note_image_core.target_note_texts(scope.case, scope.task) if include_note_usage else []
    out = {
        "folders": [f.to_json() for f in scope.folders()],
        "files": note_image_core.listed_files_json(scope.file_query(), notes),
        "tasks": [],
    }
    if not scope.task:
        tasks = Task.query.filter_by(case_id=scope.case.id).order_by(Task.case_order_id).all()
        for i, t in enumerate(tasks, start=1):
            task_scope = Scope(scope.case, t)
            out["tasks"].append({
                "id": t.id, "number": i, "title": t.title, "completed": bool(t.completed),
                "folders": [f.to_json() for f in task_scope.folders()],
                "files": [f.to_json() for f in task_scope.files()],
            })

    can_download_scope = can_download_tasks if scope.task else can_download_case
    downloadable_files = list(out["files"]) if can_download_scope else []
    if can_download_tasks:
        downloadable_files.extend(file for task in out["tasks"] for file in task["files"])
    if downloadable_files:
        object_ids = dict(db.session.query(Case_Misp_Object.source_file_uuid, Case_Misp_Object.id)
                          .filter_by(case_id=scope.case.id)
                          .filter(Case_Misp_Object.source_file_uuid.is_not(None)).all())
        for file in downloadable_files:
            object_id = object_ids.get(file["uuid"])
            if object_id is not None:
                file["misp_object_id"] = object_id
    return out


def _children(scope, folder_id):
    folders = [f for f in scope.folders() if f.parent_id == folder_id]
    files = [f for f in scope.files() if f.folder_id == folder_id]
    return folders, files


def _descendant_ids(scope, folder_id):
    by_parent = {}
    for f in scope.folders():
        by_parent.setdefault(f.parent_id, []).append(f.id)
    out, stack = set(), [folder_id]
    while stack:
        cur = stack.pop()
        for child in by_parent.get(cur, []):
            if child not in out:
                out.add(child)
                stack.append(child)
    return out


def _depth(scope, folder_id):
    by_id = {f.id: f for f in scope.folders()}
    d, cur = 0, by_id.get(folder_id)
    while cur is not None and d <= DEPTH_MAX + 1:
        d += 1
        cur = by_id.get(cur.parent_id)
    return d


def _get_folder(scope, folder_id, allow_root=True):
    if folder_id in (None, "", "null", 0, "0"):
        if allow_root:
            return None
        raise FilesError("Folder not found", 404)
    folder = db.session.get(File_Folder, int(folder_id))
    if not scope.owns_folder(folder):
        raise FilesError("Folder not found", 404)
    return folder


def _history(scope, user, text):
    if scope.task:
        CommonModel.save_history(scope.case.uuid, user, f"{text} (task '{scope.task.title}')")
        scope.task.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
    else:
        CommonModel.save_history(scope.case.uuid, user, text)
    CommonModel.update_last_modif(scope.case.id)


# ---------- folders ----------

def create_folder(scope, name, parent_id, user):
    name = clean_name(name)
    parent = _get_folder(scope, parent_id)
    if len(scope.folders()) >= FOLDERS_MAX:
        raise FilesError(f"{FOLDERS_MAX} folders at most")
    if parent and _depth(scope, parent.id) >= DEPTH_MAX:
        raise FilesError(f"Folders are {DEPTH_MAX} levels deep at most")
    if name.lower() in _sibling_folder_names(scope, parent.id if parent else None):
        raise FilesError(f"A folder '{name}' already exists here", 409)
    folder = File_Folder(name=name, parent_id=parent.id if parent else None, created_by=user.id, **scope.key)
    if not scope.task:
        folder.case_id = scope.case.id
    db.session.add(folder)
    db.session.commit()
    _history(scope, user, f"Folder '{name}' created")
    return folder


def rename_folder(scope, folder_id, name, user):
    folder = _get_folder(scope, folder_id, allow_root=False)
    name = clean_name(name)
    if name.lower() in _sibling_folder_names(scope, folder.parent_id, exclude_id=folder.id):
        raise FilesError(f"A folder '{name}' already exists here", 409)
    old = folder.name
    folder.name = name
    db.session.commit()
    _history(scope, user, f"Folder '{old}' renamed to '{name}'")
    return folder


def rename_file(scope, file_id, name, user):
    file = db.session.get(File, int(file_id))
    if not scope.owns_file(file):
        raise FilesError("File not found", 404)
    name = clean_name(name)
    old = file.name
    file.name = name
    db.session.commit()
    _history(scope, user, f"File '{old}' renamed to '{name}'")
    return file


def preview_email(scope, file_id):
    file = scope.file_query().filter(File.id == file_id, File.is_listed).one_or_none()
    if not file or not isUUID(file.uuid):
        raise FilesError("File not found", 404)
    media_type = (file.file_type or '').partition(';')[0].strip().lower()
    if not ((file.name or '').lower().endswith('.eml') or media_type in ('message/rfc822', 'eml')):
        raise FilesError("Email preview is available for EML files", 415)

    try:
        return email_preview_runner.preview_file(os.path.join(FILE_FOLDER, file.uuid))
    except email_preview_runner.PreviewError as e:
        raise FilesError(str(e), e.status) from None


def get_file_for_misp(scope, file_id):
    query = scope.file_query().filter(File.id == file_id, File.is_listed)
    if db.session.get_bind().dialect.name == "sqlite":
        # SQLite has no row locks. Serialize conversions before looking for a linked object.
        query.update({File.uuid: File.uuid}, synchronize_session=False)
    else:
        query = query.with_for_update()
    file = query.one_or_none()
    if not file or not file.uuid:
        raise FilesError("File not found", 404)
    return file


def _file_misp_payload(file):
    try:
        template = get_object("file")
    except FileNotFoundError as e:
        raise FilesError("The MISP file template is unavailable", 503) from e
    if not template:
        raise FilesError("The MISP file template is unavailable", 503)
    hashes = {
        "sha256": hashlib.sha256(),
        "sha1": hashlib.sha1(usedforsecurity=False),
        "md5": hashlib.md5(usedforsecurity=False),
    }
    size = 0
    try:
        with open(os.path.join(FILE_FOLDER, file.uuid), "rb") as stream:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                for digest in hashes.values():
                    digest.update(chunk)
    except FileNotFoundError as e:
        raise FilesError("The uploaded file is missing from storage", 404) from e
    except OSError as e:
        raise FilesError("The uploaded file could not be read", 500) from e

    filename = file.name or file.uuid
    values = {"filename": filename, "size-in-bytes": str(size)}
    mime_type = (file.file_type or "").split(";", 1)[0].strip()
    if "/" not in mime_type:
        mime_type = mimetypes.guess_type(filename)[0]
    if mime_type:
        values["mimetype"] = mime_type
    values.update({relation: digest.hexdigest() for relation, digest in hashes.items()})
    attributes = []
    for relation, value in values.items():
        definition = template["attributes"][relation]
        attributes.append({
            "object_relation": relation,
            "type": definition["misp-attribute"],
            "value": value,
            "disable_correlation": definition.get("disable_correlation", False),
        })
    return {"object-template": template, "attributes": attributes}


def convert_file_to_misp(scope, file, user):
    obj = Case_Misp_Object.query.filter_by(case_id=scope.case.id, source_file_uuid=file.uuid).one_or_none()
    created = obj is None
    if created:
        obj = CaseModel.stage_misp_object(scope.case.id, _file_misp_payload(file), source_file_uuid=file.uuid)
        db.session.flush()

    task_link = None
    task_link_created = False
    if scope.task:
        task_link = Task_Misp_Object.query.filter_by(task_id=scope.task.id, misp_object_id=obj.id).first()
        if not task_link:
            task_link = Task_Misp_Object(task_id=scope.task.id, misp_object_id=obj.id)
            db.session.add(task_link)
            scope.task.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
            task_link_created = True

    message = "MISP object created and linked to the file" if created else "File already linked to a MISP object"
    if task_link_created and not created:
        message = "MISP file object linked to the task"
    changed = created or task_link_created
    if changed:
        scope.case.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
    db.session.commit()
    if changed:
        CommonModel.save_history(scope.case.uuid, user, f"{message} for '{file.name}'")
    return {
        "message": message,
        "toast_class": "success-subtle" if changed else "info-subtle",
        "object_id": obj.id,
        "changed": changed,
        "task_link": task_link.to_json() if task_link else None,
    }, created, changed


def folder_content_count(scope, folder_id):
    """How many folders / files a delete would touch (shown in the confirmation)."""
    folder = _get_folder(scope, folder_id, allow_root=False)
    ids = _descendant_ids(scope, folder.id) | {folder.id}
    files = [f for f in scope.files() if f.folder_id in ids]
    return {"folders": len(ids) - 1, "files": len(files), "size": sum(f.file_size or 0 for f in files)}


def delete_folder(scope, folder_id, mode, user):
    """mode 'move': the content goes to the parent folder; mode 'all': folders and files are deleted."""
    folder = _get_folder(scope, folder_id, allow_root=False)
    if mode not in ("move", "all"):
        raise FilesError("mode must be 'move' or 'all'")
    name = folder.name
    if mode == "move":
        parent_id = folder.parent_id
        sub_folders, files = _children(scope, folder.id)
        taken = _sibling_folder_names(scope, parent_id, exclude_id=folder.id)
        for f in sub_folders:
            f.name = _unique(f.name, taken)
            taken.add(f.name.lower())
            f.parent_id = parent_id
        for f in files:
            f.folder_id = parent_id
        db.session.flush()
        db.session.delete(folder)
        db.session.commit()
        _history(scope, user, f"Folder '{name}' deleted, its content moved up")
        return {"deleted_files": 0}
    ids = _descendant_ids(scope, folder.id) | {folder.id}
    files = [f for f in scope.files() if f.folder_id in ids]
    # everything read before deleting (a query would autoflush the deletes and the database cascade)
    by_id = {f.id: f for f in scope.folders() if f.id in ids}
    depth = {i: _depth(scope, i) for i in ids}
    with db.session.no_autoflush:
        for f in files:
            _delete_file_row(f)
        # deepest first, one flush each: works with or without ON DELETE CASCADE (SQLite may not enforce it)
        for fid in sorted(ids, key=lambda i: -depth[i]):
            obj = by_id.get(fid)
            if obj is not None and obj in db.session:
                db.session.delete(obj)
                db.session.flush()
    db.session.commit()
    _history(scope, user, f"Folder '{name}' deleted with {len(files)} file(s)")
    return {"deleted_files": len(files)}


def _delete_file_row(file):
    try:
        os.remove(os.path.join(FILE_FOLDER, file.uuid))
    except OSError:
        pass
    Case_Timeline_Event.query.filter_by(file_id=file.id).delete(synchronize_session=False)
    db.session.delete(file)


# ---------- move ----------

def move(scope, file_ids, folder_ids, target_id, user):
    target = _get_folder(scope, target_id)
    target_key = target.id if target else None
    moved = 0
    taken = _sibling_folder_names(scope, target_key)
    for fid in folder_ids or []:
        folder = _get_folder(scope, fid, allow_root=False)
        if folder.parent_id == target_key:
            continue
        if target and (folder.id == target.id or target.id in _descendant_ids(scope, folder.id)):
            raise FilesError(f"'{folder.name}' cannot go inside itself")
        if folder.name.lower() in taken:
            raise FilesError(f"A folder '{folder.name}' already exists there", 409)
        folder.parent_id = target_key
        taken.add(folder.name.lower())
        moved += 1
    for fid in file_ids or []:
        file = db.session.get(File, int(fid))
        if not scope.owns_file(file):
            raise FilesError("File not found", 404)
        if file.folder_id != target_key:
            file.folder_id = target_key
            moved += 1
    db.session.commit()
    if moved:
        _history(scope, user, f"{moved} item(s) moved to '{target.name if target else 'root'}'")
    return moved


# ---------- folder structure for a dropped folder ----------

def ensure_paths(scope, parent_id, dirs, user):
    """Create (or reuse) every folder of `dirs` ('a', 'a/b', …) under parent_id, in ONE transaction, and return
    {dir: folder id}. The page calls it before uploading the files of a dropped folder, so parallel uploads
    never race to create the same folder."""
    base = _get_folder(scope, parent_id)
    existing = {}
    for f in scope.folders():
        existing[(f.parent_id, f.name.lower())] = f.id
    out = {}
    count = len(scope.folders())
    for d in sorted(set(dirs or []), key=lambda x: x.count('/')):
        parts = [p for p in str(d).replace('\\', '/').split('/') if p and p not in ('.', '..')][:DEPTH_MAX]
        parent = base.id if base else None
        for part in parts:
            part = clean_name(part)
            key = (parent, part.lower())
            if key not in existing:
                if count >= FOLDERS_MAX:
                    raise FilesError(f"{FOLDERS_MAX} folders at most")
                folder = File_Folder(name=part, parent_id=parent, created_by=user.id, **scope.key)
                if not scope.task:
                    folder.case_id = scope.case.id
                db.session.add(folder)
                db.session.flush()
                existing[key] = folder.id
                count += 1
            parent = existing[key]
        out[d] = parent
    db.session.commit()
    if dirs:
        _history(scope, user, f"Folder structure added ({len(out)} folder(s))")
    return out


# ---------- upload into a folder ----------

def place_uploaded(scope, created_files, folder_id, paths, user):
    """After add_file_core: put the new files in a folder; `paths` (same order, 'a/b/file.txt') recreates
    the sub-folders of a dropped folder under it."""
    base = _get_folder(scope, folder_id)
    cache = {}

    def folder_for(parts):
        parent = base.id if base else None
        for part in parts:
            part = clean_name(part)
            key = (parent, part.lower())
            if key not in cache:
                existing = next((f for f in scope.folders() if f.parent_id == parent and f.name.lower() == part.lower()), None)
                if not existing:
                    existing = File_Folder(name=part, parent_id=parent, created_by=user.id, **scope.key)
                    if not scope.task:
                        existing.case_id = scope.case.id
                    db.session.add(existing)
                    db.session.flush()
                cache[key] = existing.id
            parent = cache[key]
        return parent

    for i, file in enumerate(created_files):
        rel = paths[i] if paths and i < len(paths) and paths[i] else ''
        parts = [p for p in rel.replace('\\', '/').split('/')[:-1] if p and p not in ('.', '..')][:DEPTH_MAX]
        file.folder_id = folder_for(parts) if parts else (base.id if base else None)
    db.session.commit()


# ---------- zip ----------

def _zip_entries(scope, file_ids, folder_ids, include_tasks):
    """[(path in the zip, File)] for the selection; whole scope when nothing is selected."""
    folders = {f.id: f for f in scope.folders()}

    def path_of(folder_id):
        parts, cur, guard = [], folders.get(folder_id), 0
        while cur is not None and guard <= DEPTH_MAX + 1:
            parts.append(secure_filename(cur.name) or 'folder')
            cur = folders.get(cur.parent_id)
            guard += 1
        return '/'.join(reversed(parts))

    entries = []
    everything = not file_ids and not folder_ids
    if everything:
        for f in scope.files():
            entries.append((path_of(f.folder_id), f))
    else:
        for fid in folder_ids or []:
            folder = _get_folder(scope, fid, allow_root=False)
            ids = _descendant_ids(scope, folder.id) | {folder.id}
            for f in scope.files():
                if f.folder_id in ids:
                    # relative to the parent of the selected folder
                    base = path_of(folder.parent_id)
                    full = path_of(f.folder_id)
                    entries.append((full[len(base) + 1:] if base else full, f))
        for fid in file_ids or []:
            f = db.session.get(File, int(fid))
            if not scope.owns_file(f):
                raise FilesError("File not found", 404)
            entries.append(('', f))
    if everything and include_tasks and not scope.task:
        tasks = Task.query.filter_by(case_id=scope.case.id).order_by(Task.case_order_id).all()
        for i, t in enumerate(tasks, start=1):
            sub = Scope(scope.case, t)
            sub_folders = {f.id: f for f in sub.folders()}

            def sub_path(folder_id, sub_folders=sub_folders):
                parts, cur, guard = [], sub_folders.get(folder_id), 0
                while cur is not None and guard <= DEPTH_MAX + 1:
                    parts.append(secure_filename(cur.name) or 'folder')
                    cur = sub_folders.get(cur.parent_id)
                    guard += 1
                return '/'.join(reversed(parts))
            task_dir = f"Tasks/{i:02d}_{secure_filename(t.title)[:60] or 'task'}"
            for f in sub.files():
                p = sub_path(f.folder_id)
                entries.append((task_dir + ('/' + p if p else ''), f))
    return entries


def build_zip(scope, file_ids, folder_ids, include_tasks=True, name=None):
    entries = _zip_entries(scope, file_ids, folder_ids, include_tasks)
    if not entries:
        raise FilesError("Nothing to download", 404)
    limit = int(current_app.config.get('FILE_ZIP_MAX_SIZE', 500 * 1024 * 1024))
    total = sum(f.file_size or 0 for _, f in entries)
    if total > limit:
        raise FilesError(f"The selection is {total // (1024 * 1024)} MB, the zip limit is {limit // (1024 * 1024)} MB: select fewer files", 413)
    # spooled to disk above 32 MB, so a big zip does not sit in memory
    tmp = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)
    used = set()
    with zipfile.ZipFile(tmp, 'w', compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for folder_path, f in entries:
            src = os.path.join(FILE_FOLDER, f.uuid)
            if not os.path.isfile(src):
                continue
            fname = secure_filename(f.name) or f'file_{f.id}'
            arc = (folder_path + '/' if folder_path else '') + fname
            if arc.lower() in used:
                base, ext = os.path.splitext(arc)
                i = 2
                while f"{base} ({i}){ext}".lower() in used:
                    i += 1
                arc = f"{base} ({i}){ext}"
            used.add(arc.lower())
            zf.write(src, arc)
    tmp.seek(0)
    label = scope.task.title if scope.task else scope.case.title
    download = secure_filename(name or f"{label}_files") or 'files'
    return send_file(tmp, mimetype='application/zip', as_attachment=True, download_name=download + '.zip'), len(entries), total
