import os
from urllib.parse import urlparse
from typing import List
import uuid
import datetime
from collections import defaultdict

from flask import current_app
from flask import send_file
from werkzeug.utils import secure_filename

from sqlalchemy import and_, case as sql_case, func

from app.extensions import db
from app.db_class.db import (
    Cluster, Custom_Tags, File, Note, Org, Role, Status, Subtask, Tags, Task,
    Task_Custom_Tags, Task_Galaxy, Task_Galaxy_Tags,
    Task_Tags, Task_Url_Tool, Task_External_Reference, Task_Misp_Object, Task_Misp_Attribute, Task_User, User, Galaxy,
    Case_Timeline_Event, Case_Misp_Object, Misp_Attribute
)

from app.utils.utils import get_modules_list
from ..utils.utils import create_specific_dir, isUUID
from ..notification import notification_core as NotifModel
from ..custom_tags import custom_tags_core as CustomModel


from . import common_core as CommonModel
from . import note_image_core
from .CommonAbstract import CommonAbstract
from .FilteringAbstract import FilteringAbstract


UPLOAD_FOLDER = os.path.join(os.getcwd(), "uploads")
FILE_FOLDER = os.path.join(UPLOAD_FOLDER, "files")

BULK_TASK_MAX_BYTES = 256 * 1024
BULK_TASK_MAX_REQUEST_BYTES = BULK_TASK_MAX_BYTES + (64 * 1024)
BULK_TASK_MAX_COUNT = 200
BULK_TASK_MAX_DESCRIPTION_LENGTH = 20_000
BULK_TASK_ALLOWED_EXTENSIONS = {".csv", ".txt"}
BULK_TASK_ALLOWED_MIMETYPES = {
    "application/csv",
    "application/octet-stream",
    "application/vnd.ms-excel",
    "text/comma-separated-values",
    "text/csv",
    "text/plain",
}
BIDI_CONTROL_CHARACTERS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


class BulkTaskImportError(ValueError):
    """Raised when a bulk task import cannot be safely parsed."""


class TaskCore(CommonAbstract, FilteringAbstract):
    @staticmethod
    def parse_bulk_tasks(raw_text):
        """Parse newline-delimited ``title;description`` task input.

        Only the first semicolon is a separator, so descriptions may contain
        additional semicolons. Empty lines are ignored.
        """
        if not isinstance(raw_text, str):
            raise BulkTaskImportError("The import must contain UTF-8 text.")

        try:
            byte_length = len(raw_text.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise BulkTaskImportError(
                "The import contains invalid Unicode text."
            ) from exc

        if byte_length > BULK_TASK_MAX_BYTES:
            raise BulkTaskImportError("The import is larger than 256 KiB.")

        for character in raw_text:
            codepoint = ord(character)
            if (
                (codepoint < 32 and character not in "\r\n")
                or 127 <= codepoint <= 159
                or character in BIDI_CONTROL_CHARACTERS
            ):
                raise BulkTaskImportError(
                    "The import contains unsupported control characters."
                )

        tasks = []
        for line_number, line in enumerate(raw_text.splitlines(), start=1):
            if not line.strip():
                continue

            title, separator, description = line.partition(";")
            title = title.strip()
            description = description.strip() if separator else ""

            if not title:
                raise BulkTaskImportError(f"Line {line_number} has no task title.")
            if len(title) > 255:
                raise BulkTaskImportError(
                    f"Line {line_number} has a title longer than 255 characters."
                )
            if len(description) > BULK_TASK_MAX_DESCRIPTION_LENGTH:
                raise BulkTaskImportError(
                    f"Line {line_number} has a description longer than "
                    f"{BULK_TASK_MAX_DESCRIPTION_LENGTH:,} characters."
                )

            tasks.append({"title": title, "description": description})
            if len(tasks) > BULK_TASK_MAX_COUNT:
                raise BulkTaskImportError(
                    f"An import can create at most {BULK_TASK_MAX_COUNT} tasks."
                )

        if not tasks:
            raise BulkTaskImportError("Add at least one non-empty task line.")

        return tasks

    @staticmethod
    def read_bulk_task_file(upload):
        """Read a bounded text upload without persisting it to disk."""
        filename = secure_filename(upload.filename or "")
        extension = os.path.splitext(filename)[1].lower()
        if extension not in BULK_TASK_ALLOWED_EXTENSIONS:
            raise BulkTaskImportError("Only .txt and .csv files are accepted.")

        mimetype = (upload.mimetype or "").lower().split(";", 1)[0]
        if mimetype not in BULK_TASK_ALLOWED_MIMETYPES:
            raise BulkTaskImportError(
                "The uploaded file must be a plain-text or CSV file."
            )

        raw_bytes = upload.stream.read(BULK_TASK_MAX_BYTES + 1)
        if len(raw_bytes) > BULK_TASK_MAX_BYTES:
            raise BulkTaskImportError("The uploaded file is larger than 256 KiB.")

        try:
            return raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise BulkTaskImportError(
                "The uploaded file must use UTF-8 encoding."
            ) from exc

    def get_class(self) -> Task:
        return Task
    
    def get_tags(self) -> Task_Tags:
        return Task_Tags

    def get_tag_class_id(self) -> int:
        return Task_Tags.task_id

    def get_galaxies(self) -> Task_Galaxy_Tags:
        return Task_Galaxy_Tags

    def get_galaxies_class_id(self) -> int:
        return Task_Galaxy_Tags.task_id

    def get_custom_tags(self) -> Task_Custom_Tags:
        return Task_Custom_Tags

    def get_custom_tags_class_id(self) -> int:
        return Task_Custom_Tags.task_id
    
    
    def get_assigned_tags(self, class_id) -> List:
        """Return a list of tags present in a task"""
        return [tag.name for tag in Tags.query.join(Task_Tags, Task_Tags.tag_id==Tags.id).filter_by(task_id=class_id).all()]

    def get_assigned_clusters_uuid(self, class_id) -> List:
        """Return a list of clusters uuid present in a task"""
        return [cluster.uuid for cluster in \
            Cluster.query.join(Task_Galaxy_Tags, Task_Galaxy_Tags.cluster_id==Cluster.id)\
                .filter_by(task_id=class_id).all()]

    def get_assigned_custom_tags_name(self, class_id) -> List:
        return [c_t.name for c_t in \
            Custom_Tags.query.join(Task_Custom_Tags, Task_Custom_Tags.custom_tag_id==Custom_Tags.id)\
                .where(Task_Custom_Tags.task_id==class_id).all()]

    def add_tag(self, tag, class_id) -> None:
        task_tag = Task_Tags(
            tag_id=tag.id,
            task_id=class_id
        )
        db.session.add(task_tag)
        db.session.commit()

    def delete_tag(self, tag, class_id) -> None:
        task_tag = CommonModel.get_task_tags_both(class_id, tag.id)
        Task_Tags.query.filter_by(id=task_tag.id).delete()
        db.session.commit()

    def add_galaxy(self, galaxy, class_id) -> None:
        task_galaxy = Task_Galaxy(
            galaxy_id=galaxy.id,
            task_id=class_id
        )
        db.session.add(task_galaxy)
        db.session.commit()

    def add_cluster(self, cluster, class_id) -> None:
        task_galaxy_tag = Task_Galaxy_Tags(
            cluster_id=cluster.id,
            task_id=class_id
        )
        db.session.add(task_galaxy_tag)
        db.session.commit()

    def delete_cluster(self, cluster, class_id) -> None:
        task_cluster = CommonModel.get_task_clusters_both(class_id, cluster.id)
        Task_Galaxy_Tags.query.filter_by(id=task_cluster.id).delete()
        db.session.commit()

    def add_custom_tag(self, custom_tag, class_id) -> None:
        c_t = Task_Custom_Tags(
            task_id=class_id,
            custom_tag_id=custom_tag.id
        )
        db.session.add(c_t)
        db.session.commit()

    def delete_custom_tag(self, custom_tag, class_id) -> None:
        task_custom_tag = CommonModel.get_task_custom_tags_both(class_id, custom_tag_id=custom_tag.id)
        Task_Custom_Tags.query.filter_by(id=task_custom_tag.id).delete()
        db.session.commit()
    


    def update_task_time_modification(self, task, current_user, message):
        CommonModel.update_last_modif(task.case_id)
        CommonModel.update_last_modif_task(task.id)
        db.session.commit()
        case = CommonModel.get_case(task.case_id)
        CommonModel.save_history(case.uuid, current_user, message)

    def reorder_tasks(self, case, task_to_delete_id):
        # Filter out the task to delete
        remaining_tasks = [t for t in case.tasks if t.id != task_to_delete_id]

        # Sort remaining tasks by case_order_id
        remaining_tasks = sorted(remaining_tasks, key=lambda t: t.case_order_id)

        # Reassign order IDs sequentially starting from 1
        for i, task in enumerate(remaining_tasks, start=1):
            task.case_order_id = i
            
        # Commit changes to DB
        db.session.commit()

    def delete_task(self, tid, current_user, case_deleted=False, *, deleted_file_ids=None):
        """Delete a task by is id"""
        task = CommonModel.get_task(tid)
        if task is None:
            return False

        # ensure we have the case object before we delete anything
        case = CommonModel.get_case(task.case_id)
        if not case:
            return False

        # Delete files from disk and DB (best-effort, don't abort on file system errors)
        for file in task.files.filter_by(is_note_image=False).all():
            filepath = os.path.join(FILE_FOLDER, file.uuid)
            try:
                os.remove(filepath)
            except Exception as e:
                try:
                    from ..utils.logger import flowintel_log
                    flowintel_log("warn", 500, f"Error removing file {filepath}: {str(e)}", User=getattr(current_user, 'email', None), TaskId=task.id, FileName=file.name)
                except Exception:
                    pass
            try:
                db.session.delete(file)
            except Exception:
                db.session.rollback()
        db.session.commit()

        # Notify users and reorder tasks if case is not being deleted
        if not case_deleted:
            task_users = Task_User.query.filter_by(task_id=task.id).all()
            for task_user in task_users:
                user = User.query.get(task_user.user_id)
                NotifModel.create_notification_user(f"Task '{task.id}-{task.title}' of case '{case.id}-{case.title}' was deleted", task.case_id, user_id=user.id, html_icon="fa-solid fa-trash")

            # Move all tasks down if possible
            self.reorder_tasks(case, task.id)

        # Remove all DB records that are not covered by SQL-level cascade
        Task_Tags.query.filter_by(task_id=task.id).delete()
        Task_Galaxy_Tags.query.filter_by(task_id=task.id).delete()
        # remove galaxy-level markers
        Task_Galaxy.query.filter_by(task_id=task.id).delete()
        Task_User.query.filter_by(task_id=task.id).delete()
        Task_Custom_Tags.query.filter_by(task_id=task.id).delete()

        # URL/tools and external refs (have FK/cascade but explicit removal keeps behavior deterministic)
        Task_Url_Tool.query.filter_by(task_id=task.id).delete()
        Task_External_Reference.query.filter_by(task_id=task.id).delete()

        # MISP links
        Task_Misp_Object.query.filter_by(task_id=task.id).delete()
        Task_Misp_Attribute.query.filter_by(task_id=task.id).delete()

        owner = note_image_core.lock_note_image_owner(case, task)
        if owner is None:
            db.session.rollback()
            return False
        image_files, notes = owner
        note_images = set()
        published_images = set()
        for markdown in notes:
            published_images.update(note_image_core.note_image_ids(markdown))
            note_images.update(note_image_core.note_image_ids(markdown, include_file_links=True))
        note_images.update(note_image_core.retain_owner_note_images(image_files, case, published_ids=published_images))

        # Notes and subtasks
        Note.query.filter_by(task_id=task.id).delete()
        Subtask.query.filter_by(task_id=task.id).delete()

        # Finally remove the task itself
        db.session.delete(task)
        case.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
        db.session.commit()
        deleted_images = note_image_core.delete_unreferenced_note_images(note_images, current_user)
        if deleted_file_ids is not None:
            deleted_file_ids.extend(deleted_images)

        CommonModel.save_history(case.uuid, current_user, f"Task '{task.title}' deleted")
        return True

    def get_nb_open_tasks(self, case):
        loc_open = 0
        for task in case.tasks:
            if not task.completed:
                loc_open += 1
        return loc_open

    def normalize_open_task_order(self, case):
        """Keep open task order dense and deterministic."""
        tasks = Task.query.filter_by(case_id=case.id, completed=False)\
            .order_by(Task.case_order_id.asc(), Task.id.asc()).all()

        changed = False
        for i, task in enumerate(tasks, start=1):
            if task.case_order_id != i:
                task.case_order_id = i
                changed = True

        if changed:
            db.session.commit()

        return tasks

    def complete_task(self, tid, current_user):
        """Complete task by is id"""
        task = CommonModel.get_task(tid)
        if task is not None:
            if not task.completed and not self.can_complete_task(task, current_user):
                return False
            if task.completed and not self.can_reopen_task(task, current_user):
                return False
            task.completed = not task.completed

            case = CommonModel.get_case(task.case_id)
            task_users = Task_User.query.where(Task_User.task_id==task.id).all()
            if task.completed:
                task.status_id = Status.query.filter_by(name="Finished").first().id
                task.finish_date = datetime.datetime.now(tz=datetime.timezone.utc)
                task.case_order_id = -1
                self.reorder_tasks(case, task.id)
                # Save history with appropriate message depending on completed state
                self.update_task_time_modification(task, current_user, f"Task '{task.id}-{task.title}' of case '{case.id}-{case.title}' completed")
            else:
                task.status_id = Status.query.filter_by(name="Created").first().id
                task.finish_date = None
                task.case_order_id = self.get_nb_open_tasks(case)
                # If the task is being reopened in a completed case, revive the case
                if case and case.completed:
                    try:
                        case.completed = False
                        case.finish_date = None
                        case.status_id = Status.query.filter_by(name="Created").first().id
                        db.session.commit()

                        NotifModel.create_notification_all_orgs(f"Case: '{case.id}-{case.title}' is now revived", case.id, html_icon="fa-solid fa-heart-circle-plus", current_user=current_user)
                        CommonModel.update_last_modif(case.id)
                        CommonModel.save_history(case.uuid, current_user, "Case revived")
                    except Exception:
                        db.session.rollback()
                        current_app.logger.exception("Failed to revive case %s while reopening task %s", case.id, task.id)
                        return False
                # Save history with appropriate message depending on completed state
                self.update_task_time_modification(task, current_user, f"Task '{task.id}-{task.title}' of case '{case.id}-{case.title}' revived")
            for task_user in task_users:
                if task.completed:
                    message = f"Task '{task.id}-{task.title}' of case '{case.id}-{case.title}' completed"
                    NotifModel.create_notification_user(message, task.case_id, user_id=task_user.user_id, html_icon="fa-solid fa-check")
                else:
                    message = f"Task '{task.id}-{task.title}' of case '{case.id}-{case.title}' revived"
                    NotifModel.create_notification_user(message, task.case_id, user_id=task_user.user_id, html_icon="fa-solid fa-heart-circle-bolt")
                
            return True
        return False


    def create_task(self, form_dict, cid, current_user):
        """Add a task to the DB"""
        template_select = form_dict.get("template_select")
        template_id = None
        if template_select:
            template_id = next((tid for tid in template_select if tid != 0), None) if isinstance(template_select, list) else template_select

        if template_id:
            task = CommonModel.create_task_from_template(template_id, cid, current_user)
        else:
            deadline = CommonModel.deadline_check(form_dict["deadline_date"], form_dict["deadline_time"])

            case = CommonModel.get_case(cid)
            # Preserve case completion state so creating a task doesn't revive/alter a closed case
            orig_case_completed = case.completed

            case.nb_tasks = case.nb_tasks or 0

            status_id = 1
            if case.privileged_case:
                status_id = current_app.config['TASK_REQUESTED']

            task = Task(
                uuid=str(uuid.uuid4()),
                title=form_dict["title"],
                description=form_dict["description"],
                creation_date=datetime.datetime.now(tz=datetime.timezone.utc),
                last_modif=datetime.datetime.now(tz=datetime.timezone.utc),
                deadline=deadline,
                case_id=cid,
                status_id=status_id,
                case_order_id=self.get_nb_open_tasks(case)+1,
                # Privileged tasks must go through approval and final review.
                completed=False if case.privileged_case else form_dict.get("completed", False),
                nb_notes=0,
                time_required=form_dict["time_required"]
            )
            db.session.add(task)
            db.session.commit()

            case.nb_tasks += 1
            db.session.commit()

            for tags in form_dict.get("tags", []):
                tag = CommonModel.get_tag(tags)
                
                self.add_tag(tag, task.id)


            # keep track of clusters explicitly selected by the user
            selected_clusters = []
            for clusters in form_dict.get("clusters", []):
                cluster = CommonModel.get_cluster_by_name(clusters)
                self.add_cluster(cluster, task.id)
                selected_clusters.append(cluster)

            # Attach galaxies: for each galaxy selected, if no cluster from this galaxy
            # was explicitly selected, attach all clusters of that galaxy to the task
            for galaxy_name in form_dict.get("galaxies", []):
                # find galaxy by name
                galaxy = Galaxy.query.filter_by(name=galaxy_name).first()
                if not galaxy:
                    continue
                # check whether any selected cluster belongs to this galaxy
                has_selected_cluster = False
                for sc in selected_clusters:
                    if sc and sc.galaxy_id == galaxy.id:
                        has_selected_cluster = True
                        break
                if has_selected_cluster:
                    continue
                # no clusters chosen for this galaxy: attach galaxy to task
                self.add_galaxy(galaxy, task.id)

            for custom_tag_name in form_dict.get("custom_tags", []):
                custom_tag = CustomModel.get_custom_tag_by_name(custom_tag_name)
                if custom_tag:
                    self.add_custom_tag(custom_tag, task.id)

            # Auto-assign queuer to task if they created it in a privileged case with Requested status
            if status_id == current_app.config['TASK_REQUESTED']:
                task_user = Task_User(
                    task_id=task.id,
                    user_id=current_user.id
                )
                db.session.add(task_user)
                db.session.commit()
                
                # Notify users who can approve the task (Admin, Case Admin, Queue Admin in owner org)
                NotifModel.create_notification_for_approvers(
                    message=f"New task '{task.id}-{task.title}' requested by {current_user.first_name} {current_user.last_name} in case '{case.id}-{case.title}'. You can approve or reject this task.",
                    case_id=cid,
                    org_id=case.owner_org_id,
                    html_icon="fa-solid fa-circle-exclamation"
                )

                # Optionally assign approvers so the task appears in their assignments
                if current_app.config.get('PRIVILEGED_CASE_ADD_ADMIN_ON_TASK_REQUEST'):
                    self.assign_approvers_to_task(task, case)

        CommonModel.update_last_modif(cid)

        # Task creation may revive the parent only with case revival permission.
        try:
            case = CommonModel.get_case(cid)
            if orig_case_completed and self.can_reopen_case(case, current_user):
                case.completed = False
                case.finish_date = None
                case.status_id = Status.query.filter_by(name="Created").first().id
                db.session.commit()

                NotifModel.create_notification_all_orgs(f"Case: '{case.id}-{case.title}' is now revived", cid, html_icon="fa-solid fa-heart-circle-plus", current_user=current_user)
                CommonModel.update_last_modif(cid)
                CommonModel.save_history(case.uuid, current_user, "Case revived")
        except Exception:
            db.session.rollback()

        case = CommonModel.get_case(cid)
        CommonModel.save_history(case.uuid, current_user, f"Task '{task.title}' Created")

        return task


    def edit_task_core(self, form_dict, tid, current_user):
        """Edit a task to the DB"""
        task = CommonModel.get_task(tid)
        deadline = CommonModel.deadline_check(form_dict["deadline_date"], form_dict["deadline_time"])

        task.title = form_dict["title"]
        task.description=form_dict["description"]
        task.deadline=deadline
        task.time_required = form_dict["time_required"]

        ## Tags
        self._edit(form_dict, tid)

        # Handle galaxy-level markers: use Task_Galaxy table to store galaxy markers
        # Build set of galaxy ids requested
        requested_galaxies = form_dict.get("galaxies", [])

        # Convert selected clusters to cluster objects
        selected_clusters = []
        for c_name in form_dict.get("clusters", []):
            if isUUID(c_name):
                c = Cluster.query.filter_by(uuid=c_name).first()
            else:
                c = CommonModel.get_cluster_by_name(c_name)
            if c:
                selected_clusters.append(c)

        # Existing markers for this task
        existing_markers = Task_Galaxy.query.filter_by(task_id=tid).all()
        existing_galaxy_ids = {m.galaxy_id for m in existing_markers}

        # Ensure markers for requested galaxies
        requested_galaxy_ids = set()
        for g_name in requested_galaxies:
            if isUUID(g_name):
                galaxy = Galaxy.query.filter_by(uuid=g_name).first()
            else:
                galaxy = Galaxy.query.filter_by(name=g_name).first()
            if not galaxy:
                continue
            requested_galaxy_ids.add(galaxy.id)
            # Check if any selected cluster belongs to this galaxy
            has_selected_cluster = any(sc.galaxy_id == galaxy.id for sc in selected_clusters)
            if has_selected_cluster:
                # remove existing marker if any
                if galaxy.id in existing_galaxy_ids:
                    Task_Galaxy.query.filter_by(task_id=tid, galaxy_id=galaxy.id).delete()
            else:
                # ensure marker exists
                if galaxy.id not in existing_galaxy_ids:
                    marker = Task_Galaxy(galaxy_id=galaxy.id, task_id=tid)
                    db.session.add(marker)

        # Remove markers that are no longer requested
        for m in existing_markers:
            if m.galaxy_id not in requested_galaxy_ids:
                Task_Galaxy.query.filter_by(id=m.id).delete()

        db.session.commit()

        self.update_task_time_modification(task, current_user, f"Task '{task.title}' edited")
    
    def can_edit_requested_task(self, current_user):
        """Check if user can edit a task in a restricted status"""
        return current_user.is_admin() or current_user.is_case_admin() or current_user.is_queue_admin()

    def can_complete_task(self, task, current_user):
        """Require an approver to finish any task in a privileged case."""
        case = CommonModel.get_case(task.case_id)
        return case is not None and (
            not case.privileged_case or self.can_edit_requested_task(current_user)
        )

    def can_reopen_case(self, case, current_user):
        """Apply case revival permissions to implicit task-driven revival."""
        return case is not None and (
            not case.completed or not case.privileged_case
            or current_user.is_admin() or current_user.is_case_admin()
        )

    def can_reopen_task(self, task, current_user):
        """Reopening a task must also authorize any parent case revival."""
        return self.can_reopen_case(CommonModel.get_case(task.case_id), current_user)
    
    def allowed_status_ids(self, task, case, statuses, *, approver, can_reopen_case):
        """Return the available workflow destinations using the case's permissions."""
        if case.privileged_case:
            cfg = current_app.config
            if task.status_id in (cfg['TASK_REQUESTED'], cfg['TASK_REJECTED'], cfg['TASK_REQUEST_REVIEW']) and not approver:
                return []
            if task.status_id == cfg['TASK_REQUESTED']:
                statuses = [s for s in statuses if s.id in (cfg['TASK_APPROVED'], cfg['TASK_REJECTED'])]
            elif task.status_id == cfg['TASK_REQUEST_REVIEW']:
                statuses = [s for s in statuses if s.id != cfg['TASK_REQUESTED']]
            elif not approver:
                statuses = [s for s in statuses if s.name in ("Created", "Ongoing") or s.id == cfg['TASK_REQUEST_REVIEW']]

        if task.completed and not can_reopen_case:
            statuses = [s for s in statuses if s.name == "Finished"]
        if case.privileged_case and not approver:
            statuses = [s for s in statuses if s.name != "Finished"]
        return [s.id for s in statuses if s.id != task.status_id]

    def can_set_status(self, task, status_id, current_user):
        """Whether the user may move the task to this status (see allowed_status_ids)."""
        try:
            status_id = int(status_id)
        except (TypeError, ValueError):
            return False
        case = CommonModel.get_case(task.case_id)
        if not case:
            return False
        return status_id in self.allowed_status_ids(
            task, case, CommonModel.get_all_status(),
            approver=self.can_edit_requested_task(current_user),
            can_reopen_case=self.can_reopen_case(case, current_user),
        )

    def is_task_restricted(self, task):
        """Check if task is in a restricted status (Requested, Rejected or Request Review) in a privileged case"""
        case = CommonModel.get_case(task.case_id)
        if not case:
            return False
        return case.privileged_case and task.status_id in (
            current_app.config['TASK_REQUESTED'],
            current_app.config['TASK_REJECTED'],
            current_app.config['TASK_REQUEST_REVIEW']
        )


    def add_file_core(self, task, files_list, current_user):
        """Upload a new file"""
        create_specific_dir(UPLOAD_FOLDER)
        create_specific_dir(FILE_FOLDER)
        created_files = []
        for file in files_list:
            if files_list[file].filename:
                uuid_loc = str(uuid.uuid4())
                filename = secure_filename(files_list[file].filename)
                try:
                    files_list[file].seek(0)
                    file_data = files_list[file].read()
                    file_size = len(file_data)
                    with open(os.path.join(FILE_FOLDER, uuid_loc), "wb") as write_file:
                        write_file.write(file_data)
                except Exception as e:
                    from ..utils.logger import flowintel_log
                    flowintel_log("error", 500, f"Error uploading file to task: {str(e)}", User=current_user.email, TaskId=task.id, FileName=filename)
                    return None

                if files_list[file].content_type:
                    file_type = files_list[file].content_type
                elif '.' in filename:
                    file_type = filename.rsplit('.', 1)[-1]
                else:
                    file_type = 'unknown'

                f = File(
                    name=filename,
                    task_id=task.id,
                    uuid=uuid_loc,
                    upload_date=datetime.datetime.now(tz=datetime.timezone.utc),
                    file_size=file_size,
                    file_type=file_type
                )
                db.session.add(f)
                created_files.append(f)
        
        if created_files:
            db.session.commit()
            self.update_task_time_modification(task, current_user, f"File added for task '{task.title}'")
        return created_files

    def modif_note_core(self, tid, current_user, notes, note_id, *, draft_image_digests=None, deleted_file_ids=None):
        """Modify a note of a task to the DB"""
        task = CommonModel.get_task(tid)
        if not task:
            return {"message": "Task not found"}
        removed_images = set()
        if note_id == '-1':
            note_image_core.lock_note_image_references(notes)
            note = Note(
                uuid=str(uuid.uuid4()),
                note=notes,
                task_id=task.id,
                task_order_id=task.nb_notes+1
            )
            task.nb_notes += 1
            db.session.add(note)
        else:
            note = CommonModel.get_task_note(note_id)
            if note:
                if note.task_id == task.id:
                    image_ids = note_image_core.lock_note_image_references(notes)
                    if not note_image_core.lock_note_row(note):
                        db.session.rollback()
                        return {"message": "Note not found"}
                    removed_images = note_image_core.note_image_ids(note.note) - image_ids
                    note.note = notes
                else:
                    return {"message": f"This note is not in task {tid}"}
            else:
                return {"message": f"Note not found"}

        now = datetime.datetime.now(tz=datetime.timezone.utc)
        task_id, case_uuid, task_title = task.id, task.case.uuid, task.title
        task.case.last_modif = now
        task.last_modif = now
        db.session.commit()
        deleted = note_image_core.delete_unreferenced_note_images(
            removed_images, current_user, draft_digests=draft_image_digests, draft_owner=(None, task_id),
        )
        if deleted_file_ids is not None:
            deleted_file_ids.extend(deleted)
        CommonModel.save_history(case_uuid, current_user, f"Notes for '{task_title}' modified")
        return note

    def create_note(self, tid, current_user):
        """Create a new empty note in the task"""
        task = CommonModel.get_task(tid)
        if task:
            note = Note(
                uuid=str(uuid.uuid4()),
                note="",
                task_id=tid,
                task_order_id=task.nb_notes+1
            )
            task.nb_notes += 1
            db.session.add(note)
            db.session.commit()

            self.update_task_time_modification(task, current_user, f"Notes for '{task.title}' created")
            return note
        return False

    def delete_note(self, tid, note_id, current_user, *, deleted_file_ids=None):
        """Delete a task note and clean up its unused images."""
        task = CommonModel.get_task(tid)
        note = CommonModel.get_task_note(note_id)
        if not task or not note or note.task_id != task.id:
            return False
        if not note_image_core.lock_note_row(note):
            db.session.rollback()
            return False

        image_ids = note_image_core.note_image_ids(note.note, include_file_links=True)
        db.session.delete(note)
        db.session.commit()
        deleted = note_image_core.delete_unreferenced_note_images(image_ids, current_user)
        if deleted_file_ids is not None:
            deleted_file_ids.extend(deleted)

        self.update_task_time_modification(task, current_user, f"Notes for '{task.title}' deleted")
        return True

    def assign_task(self, tid, user, current_user, flag_current_user):
        """Assign current user to a task"""
        task = CommonModel.get_task(tid)
        case = CommonModel.get_case(task.case_id)
        if task:
            if type(user) == str or type(user) == int:
                user = User.query.get(user)

            task_user = Task_User(task_id=task.id, user_id=user.id)
            if not flag_current_user:
                NotifModel.create_notification_user(f"You have been assigned to: '{task.id}-{task.title}' of case '{case.id}-{case.title}'", task.case_id, user_id=user.id, html_icon="fa-solid fa-hand")
    
            if not Task_User.query.filter_by(task_id=task.id, user_id=user.id).first():
                db.session.add(task_user)
                self.update_task_time_modification(task, current_user, f"Task '{task.id}-{task.title}' assigned to {user.first_name} {user.last_name}")
                return True
            return False
        return False

    def get_users_assign_task(self, task_id, user):
        """Return users assigned to a task"""
        task_users = Task_User.query.filter_by(task_id=task_id).all()
        users = list()
        flag = False
        for task_user in task_users:
            u = User.query.get(task_user.user_id)
            # if current user is assigned to the task
            if u.id == user.id:
                flag = True
            users.append(u.to_json())
        return users, flag


    def remove_assign_task(self, tid, user, current_user, flag_current_user):
        """Remove current user to the assignement to a task"""
        task = CommonModel.get_task(tid)
        if task:
            if self.is_task_restricted(task) and not self.can_edit_requested_task(current_user):
                return False
            case = CommonModel.get_case(task.case_id)
            if type(user) == int or type(user) == str:
                user = User.query.get(user)
            task_users = Task_User.query.filter_by(task_id=task.id, user_id=user.id).all()
            if not flag_current_user:
                NotifModel.create_notification_user(f"Your assignment have been removed: '{task.id}-{task.title}' of case '{case.id}-{case.title}'", task.case_id, user_id=user.id, html_icon="fa-solid fa-handshake-slash")
            
            for task_user in task_users:
                db.session.delete(task_user)

            self.update_task_time_modification(task, current_user, f"Assignment '{task.title}' removed to {user.first_name} {user.last_name}")
            return True
        return False


    def assign_approvers_to_task(self, task, case):
        """Assign Admin, Case Admin and Queue Admin users from the owner org to the task."""
        org = Org.query.get(case.owner_org_id)
        if not org:
            return

        approver_roles = Role.query.filter(
            (Role.admin == True) | (Role.case_admin == True) | (Role.queue_admin == True)
        ).all()
        if not approver_roles:
            return

        approver_role_ids = {role.id for role in approver_roles}
        for user in org.users:
            if user.role_id in approver_role_ids:
                if not Task_User.query.filter_by(task_id=task.id, user_id=user.id).first():
                    db.session.add(Task_User(task_id=task.id, user_id=user.id))
                    NotifModel.create_notification_user(
                        f"You have been assigned to: '{task.id}-{task.title}' of case '{case.id}-{case.title}'",
                        task.case_id, user_id=user.id, html_icon="fa-solid fa-hand"
                    )


    def change_task_status(self, status, task, current_user):
        """Return the status of a task"""
        old_status_id = task.status_id

        new_status = CommonModel.get_status(status)
        new_status_name = new_status.name if new_status else str(status)

        should_be_completed = new_status is not None and new_status.name == "Finished"
        if should_be_completed and not self.can_complete_task(task, current_user):
            return False
        if task.completed != should_be_completed:
            if not self.complete_task(task.id, current_user):
                return False

        task.status_id = status
        self.update_task_time_modification(task, current_user, f"Status changed to '{new_status_name}' for task '{task.id}-{task.title}'")

        case = CommonModel.get_case(task.case_id)
        if case and case.privileged_case:
            if status == current_app.config['TASK_APPROVED'] and old_status_id == current_app.config['TASK_REQUESTED']:
                assignee_msg = f"Your task '{task.id}-{task.title}' in case '{case.id}-{case.title}' has been approved by an administrator"
                approver_msg = f"[Approver] Task '{task.id}-{task.title}' in case '{case.id}-{case.title}' was approved by an administrator"
                
                NotifModel.create_notification_for_approvers(
                    message=approver_msg,
                    case_id=task.case_id,
                    org_id=case.owner_org_id,
                    html_icon="fa-solid fa-circle-check",
                    exclude_user_id=current_user.id
                )
                
                task_users = Task_User.query.filter_by(task_id=task.id).all()
                for task_user in task_users:
                    NotifModel.create_notification_user(
                        message=assignee_msg,
                        case_id=task.case_id,
                        user_id=task_user.user_id,
                        html_icon="fa-solid fa-circle-check"
                    )
            
            elif status == current_app.config['TASK_REJECTED'] and old_status_id == current_app.config['TASK_REQUESTED']:
                assignee_msg = f"Your task '{task.id}-{task.title}' in case '{case.id}-{case.title}' has been rejected by an administrator"
                approver_msg = f"[Approver] Task '{task.id}-{task.title}' in case '{case.id}-{case.title}' was rejected by an administrator"
                
                NotifModel.create_notification_for_approvers(
                    message=approver_msg,
                    case_id=task.case_id,
                    org_id=case.owner_org_id,
                    html_icon="fa-solid fa-circle-xmark",
                    exclude_user_id=current_user.id
                )
                
                task_users = Task_User.query.filter_by(task_id=task.id).all()
                for task_user in task_users:
                    NotifModel.create_notification_user(
                        message=assignee_msg,
                        case_id=task.case_id,
                        user_id=task_user.user_id,
                        html_icon="fa-solid fa-circle-xmark"
                    )
            
            elif status == current_app.config['TASK_REQUEST_REVIEW']:
                review_msg = f"Task '{task.id}-{task.title}' in case '{case.id}-{case.title}' has been submitted for review"
                
                NotifModel.create_notification_for_approvers(
                    message=review_msg,
                    case_id=task.case_id,
                    org_id=case.owner_org_id,
                    html_icon="fa-solid fa-magnifying-glass"
                )

                if current_app.config.get('PRIVILEGED_CASE_ADD_ADMIN_ON_TASK_REQUEST'):
                    self.assign_approvers_to_task(task, case)
            
            elif status == current_app.config['TASK_REQUESTED']:
                requested_msg = f"Task '{task.id}-{task.title}' in case '{case.id}-{case.title}' has been set to Requested"
                
                NotifModel.create_notification_for_approvers(
                    message=requested_msg,
                    case_id=task.case_id,
                    org_id=case.owner_org_id,
                    html_icon="fa-solid fa-circle-exclamation"
                )

                if current_app.config.get('PRIVILEGED_CASE_ADD_ADMIN_ON_TASK_REQUEST'):
                    self.assign_approvers_to_task(task, case)
            
            elif old_status_id == current_app.config['TASK_REQUEST_REVIEW']:
                status_change_msg = f"Task '{task.id}-{task.title}' in case '{case.id}-{case.title}' has been set to '{new_status_name}' after review"
                
                task_users = Task_User.query.filter_by(task_id=task.id).all()
                for task_user in task_users:
                    NotifModel.create_notification_user(
                        message=status_change_msg,
                        case_id=task.case_id,
                        user_id=task_user.user_id,
                        html_icon="fa-solid fa-circle-info"
                    )
        
        return True


    def download_file(self, file):
        """Download a file"""
        return send_file(os.path.join(FILE_FOLDER, file.uuid), as_attachment=True, download_name=file.name)


    def delete_file(self, file, task, current_user):
        """Delete a file"""
        if file.task_id != task.id:
            return False
        if self.is_task_restricted(task) and not self.can_edit_requested_task(current_user):
            return False
        try:
            os.remove(os.path.join(FILE_FOLDER, file.uuid))
        except OSError:
            return False

        Case_Timeline_Event.query.filter_by(file_id=file.id).delete(synchronize_session=False)
        db.session.delete(file)
        db.session.commit()

        self.update_task_time_modification(task, current_user, f"File deleted for task '{task.title}'")
        return True


    def get_task_info(self, tasks_list, user):
        """Regroup all info on a task"""
        tasks = list()
        for task in tasks_list:
            case = CommonModel.get_case(task.case_id)
            users, is_current_user_assigned = self.get_users_assign_task(task.id, user)
            file_list = list()
            for file in task.files.filter(File.is_listed):
                file_list.append(file.to_json())
            final_task = task.to_json()
            final_task["users"] = users
            final_task["is_current_user_assigned"] = is_current_user_assigned
            final_task["files"] = file_list
            final_task["case_title"] = case.title
            
            # Set can_edit flag - for Requested/Rejected tasks, only Admin/CaseAdmin/QueueAdmin can edit
            if self.is_task_restricted(task):
                final_task["can_edit"] = self.can_edit_requested_task(user)
            else:
                final_task["can_edit"] = not user.read_only()

            final_task["subtasks"] = []
            cp_open=0
            subtasks = Subtask.query.filter_by(task_id=task.id).order_by(Subtask.task_order_id).all()
            for subtask in subtasks:
                final_task["subtasks"].append(subtask.to_json())
                if not subtask.completed:
                    cp_open += 1
            final_task["nb_open_subtasks"] = cp_open

            tasks.append(final_task)
        return tasks


    def get_task_board(self, case, user):
        """Tasks of a case for the task board (one column per status), light: only what a card shows.
        Each task carries the statuses the user may drop it on (allowed_status_ids), computed here
        with the same rules as the status change routes, so the board only offers allowed moves."""
        can_edit_case = not user.read_only() and (CommonModel.get_present_in_case(case.id, user) or user.is_admin())
        tasks = Task.query.filter_by(case_id=case.id).order_by(Task.case_order_id.asc(), Task.id.asc()).all()
        if not tasks:
            return {"tasks": [], "can_edit": can_edit_case}

        statuses = CommonModel.get_all_status() if can_edit_case else []
        approver = can_edit_case and self.can_edit_requested_task(user)
        can_reopen_case = can_edit_case and self.can_reopen_case(case, user)

        assignees = defaultdict(list)
        for task_id, assignee in (db.session.query(Task_User.task_id, User)
                                  .join(User, User.id == Task_User.user_id)
                                  .join(Task, Task.id == Task_User.task_id)
                                  .filter(Task.case_id == case.id).order_by(Task_User.id)):
            assignees[task_id].append(assignee.to_json())

        tags = defaultdict(list)
        for task_id, tag in (db.session.query(Task_Tags.task_id, Tags)
                             .join(Tags, Tags.id == Task_Tags.tag_id)
                             .join(Task, Task.id == Task_Tags.task_id)
                             .filter(Task.case_id == case.id)):
            tags[task_id].append(tag.to_json())

        custom_tags = defaultdict(list)
        for task_id, tag in (db.session.query(Task_Custom_Tags.task_id, Custom_Tags)
                             .join(Custom_Tags, Custom_Tags.id == Task_Custom_Tags.custom_tag_id)
                             .join(Task, Task.id == Task_Custom_Tags.task_id)
                             .filter(Task.case_id == case.id)):
            custom_tags[task_id].append(tag.to_json())

        file_counts = dict(db.session.query(File.task_id, func.count(File.id))
                           .join(Task, Task.id == File.task_id)
                           .filter(Task.case_id == case.id).group_by(File.task_id).all())
        subtask_counts = {
            task_id: (total, total - done)
            for task_id, total, done in (
                db.session.query(Subtask.task_id, func.count(Subtask.id),
                                 func.count(sql_case((Subtask.completed.is_(True), 1))))
                .join(Task, Task.id == Subtask.task_id)
                .filter(Task.case_id == case.id).group_by(Subtask.task_id)
            )
        }

        out = []
        for task in tasks:
            users = assignees.get(task.id, [])
            nb_subtasks, nb_open_subtasks = subtask_counts.get(task.id, (0, 0))
            out.append({
                "id": task.id,
                "title": task.title,
                "status_id": task.status_id,
                "completed": task.completed,
                "case_order_id": task.case_order_id,
                "deadline": task.deadline.strftime('%Y-%m-%d %H:%M') if task.deadline else None,
                "nb_notes": task.nb_notes or 0,
                "nb_files": file_counts.get(task.id, 0),
                "nb_subtasks": nb_subtasks,
                "nb_open_subtasks": nb_open_subtasks,
                "users": users,
                "is_current_user_assigned": any(assignee["id"] == user.id for assignee in users),
                "tags": tags.get(task.id, []),
                "custom_tags": custom_tags.get(task.id, []),
                "allowed_status_ids": self.allowed_status_ids(
                    task, case, statuses, approver=approver, can_reopen_case=can_reopen_case,
                ) if can_edit_case else [],
            })
        return {"tasks": out, "can_edit": can_edit_case}


    def build_task_query(self, case_id, completed, tags=None, taxonomies=None, galaxies=None, clusters=None, custom_tags=None):
        """Build a task query depending on parameters"""
        query, conditions = self._build_sort_query(completed, tags, taxonomies, galaxies, clusters, custom_tags)
        
        return query.where(Task.case_id==case_id).filter(and_(*conditions)).order_by(Task.case_order_id).all()

    def sort_tasks(self, case, user, taxonomies=[], galaxies=[], tags=[], clusters=[], custom_tags=[], or_and_taxo="true", or_and_galaxies="true", completed=False, filter=False, title_search=None, page=1, per_page=10):
        """Sort all tasks by completed and depending of taxonomies and galaxies"""

        if not completed:
            self.normalize_open_task_order(case)

        if tags or taxonomies or galaxies or clusters or custom_tags:
            tasks = self.build_task_query(case.id, completed, tags, taxonomies, galaxies, clusters, custom_tags)
            tasks = self._sort(tasks, taxonomies, galaxies, tags, clusters, or_and_taxo, or_and_galaxies)
        else:
            tasks = Task.query.filter_by(case_id=case.id, completed=completed).order_by(Task.case_order_id).all()

        if filter:
            loc_list = list()
            if filter == "assigned_tasks":
                for task in tasks:
                    if Task_User.query.filter_by(task_id=task.id).first():
                        loc_list.append(task)
                tasks = loc_list

            elif filter == "my_assignment":
                for task in tasks:
                    if Task_User.query.filter_by(task_id=task.id, user_id=user.id).first():
                        task.is_current_user_assigned = True
                        loc_list.append(task)
                tasks = loc_list

            elif filter == "deadline":
                # for deadline filter, only task with a deadline defined is required
                loc = list()
                for task in tasks:
                    if getattr(task, filter):
                        loc.append(task)
                tasks = loc
            else:
                # status, last_modif, title
                tasks.sort(key=lambda x: getattr(x, filter))

            # apply title search filter if provided
            if title_search:
                ql = title_search.lower()
                tasks = [t for t in tasks if ql in getattr(t, 'title','').lower()]

            total = len(tasks)
            if per_page > 0:
                start = (page - 1) * per_page
                tasks = tasks[start:start + per_page]
            return {"tasks": self.get_task_info(tasks, user), "total": total}

        # apply title search when no 'filter' parameter used
        if title_search:
            ql = title_search.lower()
            tasks = [t for t in tasks if ql in getattr(t, 'title','').lower()]

        total = len(tasks)
        if per_page > 0:
            start = (page - 1) * per_page
            tasks = tasks[start:start + per_page]
        return {"tasks": self.get_task_info(tasks, user), "total": total}

    def change_order(self, case, task, request_json, current_user=None):
        """Change the order of tasks"""
        if task.completed or task.case_id != case.id:
            return False

        can_edit_restricted = current_user is not None and self.can_edit_requested_task(current_user)
        if self.is_task_restricted(task) and not can_edit_restricted:
            raise PermissionError("Task in restricted status can only be modified by Admin, Case Admin or Queue Admin")

        try:
            new_index = int(request_json["new-index"])
        except (KeyError, TypeError, ValueError):
            return False

        # Build the final order without normalizing or committing any rows first.
        tasks = Task.query.filter_by(case_id=case.id, completed=False)\
            .order_by(Task.case_order_id.asc(), Task.id.asc()).all()
        if task not in tasks or new_index < 0 or new_index >= len(tasks):
            return False

        tasks.remove(task)
        tasks.insert(new_index, task)

        # Moving an unrestricted task can also move a restricted sibling.
        for i, loc_task in enumerate(tasks, start=1):
            if loc_task.case_order_id != i and self.is_task_restricted(loc_task) and not can_edit_restricted:
                raise PermissionError("Task in restricted status can only be modified by Admin, Case Admin or Queue Admin")

        for i, loc_task in enumerate(tasks, start=1):
            loc_task.case_order_id = i

        db.session.commit()
        if current_user:
            self.update_task_time_modification(task, current_user, f"Task '{task.id}-{task.title}' reordered")
        else:
            CommonModel.update_last_modif(case.id)
        return True

    def call_module_task_no_instance(self, module, task, case, current_user, user_id):
        if self.is_task_restricted(task) and not self.can_edit_requested_task(current_user):
            return {"message": "Task in restricted status can only be modified by Admin, Case Admin or Queue Admin"}
        user = User.query.get(user_id)
        modules, _ = get_modules_list()
        res = modules[module].handler(task, case, current_user, user)
        if isinstance(res, dict):
            return res
        

    ##############
    # Urls/Tools #
    ##############

    def get_url_tool(self, utid):
        return Task_Url_Tool.query.get(utid)

    def delete_url_tool(self, tid, utid, current_user):
        url_tool = self.get_url_tool(utid)
        if url_tool and url_tool.task_id == int(tid):
            db.session.delete(url_tool)
            db.session.commit()

            task = CommonModel.get_task(tid)
            self.update_task_time_modification(task, current_user, f"Url/Tool '{url_tool.name}' deleted for '{task.title}'")
            return True
        return False

    def create_url_tool(self, tid, url_tool_name, current_user):
        url_tool = Task_Url_Tool(
            name=url_tool_name,
            task_id=tid,
            uuid=str(uuid.uuid4())
        )
        db.session.add(url_tool)
        db.session.commit()

        task = CommonModel.get_task(tid)
        self.update_task_time_modification(task, current_user, f"Url/Tool '{url_tool.name}' created for '{task.title}'")
        return url_tool

    def edit_url_tool(self, tid, utid, url_tool_name, current_user):
        url_tool = self.get_url_tool(utid)
        if url_tool and url_tool.task_id == int(tid):
            url_tool.name = url_tool_name
            db.session.commit()

            task = CommonModel.get_task(tid)
            self.update_task_time_modification(task, current_user, f"Url/Tool '{url_tool.name}' edited for '{task.title}'")
            return True
        return False
    
    def get_external_reference(self, erid):
        return Task_External_Reference.query.get(erid)

    def delete_external_reference(self, external_ref, current_user):
        task = CommonModel.get_task(external_ref.task_id)
        url = external_ref.url
        
        db.session.delete(external_ref)
        db.session.commit()
        
        self.update_task_time_modification(task, current_user, f"External reference '{url}' deleted for '{task.title}'")
        return True

    @staticmethod
    def check_external_url(url):
        """Return (clean_url, None) for an http(s) URL with a host, else (None, error message)."""
        if not isinstance(url, str) or not url.strip():
            return None, "The URL cannot be empty"
        url = url.strip()
        if any(c.isspace() for c in url):
            return None, "A URL cannot contain spaces"
        try:
            parsed = urlparse(url)
        except ValueError:
            return None, "The URL is not valid"
        if parsed.scheme.lower() not in ("http", "https"):
            return None, "Only http:// and https:// URLs are allowed"
        try:
            host = parsed.hostname
        except ValueError:
            host = None
        if not host or not ("." in host or host == "localhost" or ":" in host):
            return None, "The URL is missing a valid host"
        return url, None

    def create_external_reference(self, tid, url, current_user):
        external_ref = Task_External_Reference(
            url=url,
            task_id=tid
        )
        db.session.add(external_ref)
        db.session.commit()

        task = CommonModel.get_task(tid)
        self.update_task_time_modification(task, current_user, f"External reference '{external_ref.url}' created for '{task.title}'")
        return external_ref

    def edit_external_reference(self, tid, erid, url, current_user):
        external_ref = self.get_external_reference(erid)
        if external_ref and external_ref.task_id == int(tid):
            external_ref.url = url
            db.session.commit()

            task = CommonModel.get_task(tid)
            self.update_task_time_modification(task, current_user, f"External reference '{external_ref.url}' edited for '{task.title}'")
            return True
        return False

    ######################
    # MISP Object links  #
    ######################

    def get_misp_object_links(self, task_id):
        """Return all Task_Misp_Object link rows for a task.

        Same shape as Task_Misp_Object.to_json() so the payload matches the
        `misp_object_links` already embedded in Task.to_json() and consumed by
        the task's MISP-objects tab (misp_object_name, misp_object_template_uuid,
        misp_object_id, attributes_preview).
        """
        links = Task_Misp_Object.query.filter_by(task_id=task_id).all()
        return [link.to_json() for link in links]

    def link_misp_object(self, task_id, misp_object_id, current_user):
        """Link a MISP object to a task. Returns the link or None on error."""
        task = CommonModel.get_task(task_id)
        if not task:
            return None
        obj = Case_Misp_Object.query.get(misp_object_id)
        if not obj or obj.case_id != task.case_id:
            return None
        existing = Task_Misp_Object.query.filter_by(task_id=task_id, misp_object_id=misp_object_id).first()
        if existing:
            return existing
        link = Task_Misp_Object(task_id=task_id, misp_object_id=misp_object_id)
        db.session.add(link)
        db.session.commit()
        self.update_task_time_modification(task, current_user, f"MISP object '{obj.name}' linked to task '{task.title}'")
        return link

    def unlink_misp_object(self, task_id, misp_object_id, current_user):
        """Remove the link between a MISP object and a task."""
        link = Task_Misp_Object.query.filter_by(task_id=task_id, misp_object_id=misp_object_id).first()
        if not link:
            return False
        task = CommonModel.get_task(task_id)
        obj = Case_Misp_Object.query.get(misp_object_id)
        obj_name = obj.name if obj else str(misp_object_id)
        db.session.delete(link)
        db.session.commit()
        if task:
            self.update_task_time_modification(task, current_user, f"MISP object '{obj_name}' unlinked from task '{task.title}'")
        return True

    def get_misp_attribute_links(self, task_id):
        """Return all standalone Misp_Attribute records linked to a task."""
        links = Task_Misp_Attribute.query.filter_by(task_id=task_id).all()
        result = []
        for link in links:
            attr = Misp_Attribute.query.get(link.misp_attribute_id)
            if attr and attr.case_misp_object_id is None:
                d = attr.to_json()
                d["link_id"] = link.id
                result.append(d)
        return result

    def link_misp_attribute(self, task_id, misp_attribute_id, current_user):
        """Link a standalone MISP attribute to a task. Returns the link or None on error."""
        task = CommonModel.get_task(task_id)
        if not task:
            return None
        attr = Misp_Attribute.query.get(misp_attribute_id)
        if not attr:
            return None
        if attr.case_misp_object_id is not None:
            return None
        if int(attr.case_id or -1) != int(task.case_id):
            return None
        existing = Task_Misp_Attribute.query.filter_by(task_id=task_id, misp_attribute_id=misp_attribute_id).first()
        if existing:
            return existing
        link = Task_Misp_Attribute(task_id=task_id, misp_attribute_id=misp_attribute_id)
        db.session.add(link)
        db.session.commit()
        self.update_task_time_modification(task, current_user, f"Standalone MISP attribute '{attr.type}: {attr.value}' linked to task '{task.title}'")
        return link

    def unlink_misp_attribute(self, task_id, misp_attribute_id, current_user):
        """Remove the link between a standalone MISP attribute and a task."""
        link = Task_Misp_Attribute.query.filter_by(task_id=task_id, misp_attribute_id=misp_attribute_id).first()
        if not link:
            return False
        task = CommonModel.get_task(task_id)
        attr = Misp_Attribute.query.get(misp_attribute_id)
        attr_label = f"{attr.type}: {attr.value}" if attr else str(misp_attribute_id)
        db.session.delete(link)
        db.session.commit()
        if task:
            self.update_task_time_modification(task, current_user, f"Standalone MISP attribute '{attr_label}' unlinked from task '{task.title}'")
        return True

    ############
    # Subtasks #
    ############

    def get_subtask(self, sid):
        return Subtask.query.get(sid)

    def complete_subtask(self, tid, sid, current_user):
        subtask = self.get_subtask(sid)
        if subtask and subtask.task_id == int(tid):
            subtask.completed = not subtask.completed
            db.session.commit()

            task = CommonModel.get_task(tid)
            self.update_task_time_modification(task, current_user, f"Subtask '{subtask.description}' completed for '{task.title}'")
            return True
        return False

    def delete_subtask(self, tid, sid, current_user):
        subtask = self.get_subtask(sid)
        if subtask and subtask.task_id == int(tid):
            db.session.delete(subtask)
            db.session.commit()

            task = CommonModel.get_task(tid)
            self.update_task_time_modification(task, current_user, f"Subtask '{subtask.description}' deleted for '{task.title}'")
            return True
        return False

    def create_subtask(self, tid, subtask_description, current_user):
        task = CommonModel.get_task(tid)
        cp = 0

        for _ in task.subtasks:
            cp += 1

        subtask = Subtask(
            description=subtask_description,
            task_id=tid,
            task_order_id=cp
        )
        db.session.add(subtask)
        db.session.commit()

        task = CommonModel.get_task(tid)
        self.update_task_time_modification(task, current_user, f"Subtask '{subtask.description}' created for '{task.title}'")
        return subtask

    def edit_subtask(self, tid, sid, subtask_description, current_user):
        subtask = self.get_subtask(sid)
        if subtask and subtask.task_id == int(tid):
            subtask.description = subtask_description
            db.session.commit()

            task = CommonModel.get_task(tid)
            self.update_task_time_modification(task, current_user, f"Subtask '{subtask.description}' edited for '{task.title}'")
            return True
        return False
    
    def move_subtask_to(self, task, subtask, new_index, current_user=None):
        """Put a subtask at a position (0-based) in the order of its task; the others shift. Renumbers 0..n-1."""
        ordered = sorted(task.subtasks, key=lambda s: (s.task_order_id if s.task_order_id is not None else 0, s.id))
        ordered.remove(subtask)
        new_index = max(0, min(int(new_index), len(ordered)))
        ordered.insert(new_index, subtask)
        for i, s in enumerate(ordered):
            s.task_order_id = i
        db.session.commit()
        if current_user:
            self.update_task_time_modification(task, current_user, f"Subtask '{subtask.description}' moved to position {new_index + 1} for '{task.title}'")
        else:
            CommonModel.update_last_modif(task.case_id)
        return [{"id": s.id, "task_order_id": s.task_order_id} for s in ordered]

    def change_order_subtask(self, task, subtask, up_down, current_user=None):
        """Change the order of tasks"""
        for subtask_in_task in task.subtasks:
            # A task move up, case_order_id decrease by one
            if up_down == "true":
                if subtask_in_task.task_order_id == subtask.task_order_id - 1:
                    subtask_in_task.task_order_id += 1
                    subtask.task_order_id -= 1
                    break
            else:
                if subtask_in_task.task_order_id == subtask.task_order_id + 1:
                    subtask_in_task.task_order_id -= 1
                    subtask.task_order_id += 1
                    break
        db.session.commit()
        if current_user:
            self.update_task_time_modification(task, current_user, f"Subtask '{subtask.description}' reordered for '{task.title}'")
        else:
            CommonModel.update_last_modif(task.case_id)


    
TaskModel = TaskCore()
