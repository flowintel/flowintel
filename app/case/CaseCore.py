import os
import subprocess
import tempfile
from io import BytesIO
from typing import List
import uuid
import datetime
import json
import re
from functools import lru_cache
import sys
from urllib.parse import urlsplit

from flask_login import current_user
from flask import send_file, current_app
import pymisp
import requests
from werkzeug.exceptions import BadRequest

from sqlalchemy import desc, and_, func, or_
from sqlalchemy.exc import SQLAlchemyError
from dateutil import relativedelta

from app.extensions import db
from app.db_class.db import *

from app.utils import misp_object_helper
from ..utils.logger import flowintel_log
from ..utils.note_variables import resolve_variables
from ..utils.utils import get_modules_list, get_object_templates, get_object_relationship_names
from ..custom_tags import custom_tags_core as CustomModel
from ..notification import notification_core as NotifModel
from ..templating.TemplateCase import TemplateModel as CaseTemplateModel
from ..connectors import connectors_core as ConnectorModel

from .CommonAbstract import CommonAbstract
from .FilteringAbstract import FilteringAbstract
from . import common_core as CommonModel
from . import note_image_core
from . TaskCore import TaskModel

import conf.config_module as ConfigModule

DATETIME_FORMAT = '%Y-%m-%dT%H:%M'
UPLOAD_FOLDER = os.path.join(os.getcwd(), "uploads")
FILE_FOLDER = os.path.join(UPLOAD_FOLDER, "files")
TIMELINE_ADDITIONAL_NOTE_UNSET = object()


def _hedgedoc_origin(url):
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
        raise BadRequest("Invalid HedgeDoc URL.")
    port = url.port
    if port is None:
        port = 443 if url.scheme == "https" else 80
    return url.scheme, url.hostname, port


@lru_cache(maxsize=1)
def _build_misp_attribute_types():
    """Construct and cache the canonical list of attribute types from templates."""
    templates = get_object_templates()
    types_set = set()
    for tpl in templates:
        for attr in tpl.get('attributes', []):
            ma = attr.get('misp_attribute')
            if not ma:
                continue
            if isinstance(ma, (list, tuple)):
                for value in ma:
                    types_set.add(value)
            else:
                types_set.add(ma)
    return tuple(sorted(types_set))

class CaseCore(CommonAbstract, FilteringAbstract):
    def __init__(self):
        super().__init__()
        self.TasksAI = {}

    @staticmethod
    def normalize_hedgedoc_url(hedgedoc_url):
        """Build the note URL from the configured HedgeDoc installation and a note ID."""
        if hedgedoc_url is None:
            return None
        if not isinstance(hedgedoc_url, str):
            raise BadRequest("Expected a HedgeDoc note URL.")
        if not hedgedoc_url.strip():
            return ""

        base_url = current_app.config.get("HEDGEDOC_BASE_URL")
        if not base_url:
            raise BadRequest("HedgeDoc is not configured.")
        try:
            base = urlsplit(base_url)
            note = urlsplit(hedgedoc_url.strip())
            same_origin = _hedgedoc_origin(base) == _hedgedoc_origin(note)
        except ValueError:
            raise BadRequest("Invalid HedgeDoc URL.") from None

        directory, _, note_id = note.path.rpartition("/")
        base_path = base.path.rstrip("/")
        if (
            not same_origin or directory != base_path
            or base.query or base.fragment or note.query not in ("", "both", "edit") or note.fragment
        ):
            raise BadRequest("Use a note URL from the configured HedgeDoc installation.")
        if note_id in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._~-]+", note_id):
            raise BadRequest("Invalid HedgeDoc note ID.")
        return base._replace(path=f"{base_path}/{note_id}").geturl()

    def get_class(self) -> Case:
        return Case
    
    def get_tags(self) -> Case_Tags:
        return Case_Tags

    def get_tag_class_id(self) -> int:
        return Case_Tags.case_id

    def get_galaxies(self) -> Case_Galaxy_Tags:
        return Case_Galaxy_Tags

    def get_galaxies_class_id(self) -> int:
        return Case_Galaxy_Tags.case_id

    def get_custom_tags(self) -> Case_Custom_Tags:
        return Case_Custom_Tags

    def get_custom_tags_class_id(self) -> int:
        return Case_Custom_Tags.case_id

    def get_misp_attribute_types(self, force: bool = False) -> list:
        """Return canonical MISP attribute types built from templates."""
        if force:
            try:
                _build_misp_attribute_types.cache_clear()
            except Exception:
                pass
        return list(_build_misp_attribute_types())

    def serialize_object_synced_instances(self, case_id, misp_object_id, user):
        from ..connectors import connectors_core as ConnectorModel

        synced_instances = []
        synced_rows = Misp_Object_Instance_Uuid.query.filter_by(
            misp_object_id=misp_object_id,
            case_id=int(case_id)
        ).all()
        can_view_all = CommonModel.can_access_all_case_connectors(int(case_id), user)
        for sync in synced_rows:
            inst = CommonModel.get_instance(sync.instance_id)
            if not inst or (not can_view_all and not ConnectorModel.is_instance_visible_to_user(inst, user)):
                continue
            synced_instances.append({
                "instance_id": sync.instance_id,
                "instance_name": inst.name if inst else str(sync.instance_id),
                "instance_url": inst.url if inst else None,
                "object_uuid": sync.object_instance_uuid
            })
        return synced_instances

    def serialize_attribute_synced_instances(self, case_id, misp_attribute_id, user):
        from ..connectors import connectors_core as ConnectorModel

        synced_instances = []
        synced_rows = Misp_Attribute_Instance_Uuid.query.filter_by(
            misp_attribute_id=misp_attribute_id,
            case_id=int(case_id)
        ).all()
        can_view_all = CommonModel.can_access_all_case_connectors(int(case_id), user)
        for sync in synced_rows:
            inst = CommonModel.get_instance(sync.instance_id)
            if not inst or (not can_view_all and not ConnectorModel.is_instance_visible_to_user(inst, user)):
                continue
            synced_instances.append({
                "instance_id": sync.instance_id,
                "instance_name": inst.name if inst else str(sync.instance_id),
                "instance_url": inst.url if inst else None,
                "uuid": sync.attribute_instance_uuid
            })
        return synced_instances


    def create_case(self, form_dict, user):
        privileged_case = form_dict.get("privileged_case", False)
        if current_app.config.get('ENFORCE_PRIVILEGED_CASE', False):
            if not privileged_case:
                flowintel_log("warning", 200, f"ENFORCE_PRIVILEGED_CASE enabled - forcing privileged case", User=user.email)
            privileged_case = True
        
        if "template_select" in form_dict and not 0 in form_dict["template_select"]:
            for template in form_dict["template_select"]:
                if Case_Template.query.get(template):
                    case = CaseTemplateModel.create_case_from_template(
                        template, form_dict["title_template"], user,
                        privileged_case=privileged_case,
                        is_private=form_dict.get("is_private", False),
                    )
        else:
            deadline = CommonModel.deadline_check(form_dict["deadline_date"], form_dict["deadline_time"])
            hedgedoc_url = self.normalize_hedgedoc_url(form_dict.get("hedgedoc_url"))
            
            case = Case(
                title=form_dict["title"].strip(),
                description=form_dict["description"],
                uuid=str(uuid.uuid4()),
                creation_date=datetime.datetime.now(tz=datetime.timezone.utc),
                last_modif=datetime.datetime.now(tz=datetime.timezone.utc),
                deadline=deadline,
                status_id=1,
                owner_org_id=user.org_id,
                time_required=form_dict["time_required"],
                is_private=form_dict["is_private"],
                privileged_case=privileged_case,
                hedgedoc_url=hedgedoc_url,
                ticket_id=form_dict["ticket_id"]
            )
            db.session.add(case)
            db.session.commit()

            for tags in form_dict.get("tags", []):
                tag = CommonModel.get_tag(tags)
                
                self.add_tag(tag, case.id)
            seen_cluster_ids = set()
            for cluster_name in form_dict.get("clusters", []):
                cluster = CommonModel.get_cluster_by_name(cluster_name)
                if cluster and cluster.id not in seen_cluster_ids:
                    seen_cluster_ids.add(cluster.id)
                    self.add_cluster(cluster, case.id)
            

            for custom_tag_name in form_dict.get("custom_tags", []):
                custom_tag = CustomModel.get_custom_tag_by_name(custom_tag_name)
                if custom_tag:
                    self.add_custom_tag(custom_tag, case.id)

            if "tasks_templates" in form_dict and not 0 in form_dict["tasks_templates"]:
                for tid in form_dict["tasks_templates"]:
                    CommonModel.create_task_from_template(tid, case.id)

            # Add the current user's org to the case
            case_org = Case_Org(
                case_id=case.id, 
                org_id=user.org_id
            )
            db.session.add(case_org)
            db.session.commit()

        CommonModel.save_history(case.uuid, user, "Case Created")

        # Trigger webhook and create alert for new cases
        webhook_status = None
        try:
            if getattr(ConfigModule, "WEBHOOK_ENABLED", False):
                from app.utils.utils import get_modules_list
                modules, _ = get_modules_list()
                if "webhook" in modules:
                    case_json = case.to_json(user)
                    case_json["status"] = CommonModel.get_status(case.status_id).name
                    case_json["org_name"] = user.Org.name if user.Org else ""
                    dummy_task = {"id": 0, "title": "", "case_id": case.id}
                    webhook_status = modules["webhook"].handler(dummy_task, case_json, user, user)
        except Exception:
            current_app.logger.exception("Webhook delivery failed for case %s", case.id)

        if getattr(ConfigModule, "CASE_CREATE_ALERT_ENABLED", True):
            try:
                from app.db_class.db import Alert
                if not getattr(ConfigModule, "WEBHOOK_ENABLED", False) or not getattr(ConfigModule, "WEBHOOK_URL", ""):
                    status = "disabled"
                elif webhook_status is None:
                    status = "error"
                elif 200 <= webhook_status < 300:
                    status = "sent"
                else:
                    status = "failed"
                alert = Alert(
                    case_id=case.id,
                    message=f"New case created: {case.title}",
                    status=status,
                    webhook_url=getattr(ConfigModule, "WEBHOOK_URL", ""),
                    webhook_status=webhook_status,
                )
                db.session.add(alert)
                db.session.commit()
            except Exception:
                db.session.rollback()
                current_app.logger.exception("Failed to create Alert for case %s", case.id)

        return case

    
    def create_case_with_event(self, form_dict, user):
        case = self.create_case(form_dict, user)
        event_loc = form_dict["event"]

        event = pymisp.MISPEvent()
        event.from_dict(**event_loc["Event"])
        
        for misp_tags in event.tags:
            tag = Tags.query.filter_by(name=misp_tags.name).first()
            if tag and not Case_Tags.query.filter_by(tag_id=tag.id, case_id=case.id).first():
                CaseModel.add_tag(tag, case.id)

        for misp_galaxy in event.galaxies:
            for misp_cluster in misp_galaxy.clusters:
                cluster = Cluster.query.filter_by(tag=misp_cluster.tag_name).first()
                if cluster and not Case_Galaxy_Tags.query.filter_by(cluster_id=cluster.id, case_id=case.id).first():
                    CaseModel.add_cluster(cluster, case.id)

        object_uuid_list = {}
        for obje in event.objects:
            def append_dict(base, new):
                for key, value in new.items():
                    if key in base:
                        # merge attributes
                        base[key]['attributes'].extend(value.get('attributes', []))
                    else:
                        # add new entry
                        base[key] = value
                return base
            loc = misp_object_helper.create_misp_object(case.id, obje)
            object_uuid_list = append_dict(object_uuid_list, loc)

        # Import event-level (standalone) attributes
        standalone_attr_uuid_list = []
        for event_attr in getattr(event, 'attributes', []):
            event_attr_object_id = getattr(event_attr, "object_id", None)
            if event_attr_object_id and int(event_attr_object_id) != 0:
                # attribute belongs to an object, skip (already handled above)
                continue
            event_attr_first_seen = getattr(event_attr, "first_seen", None)
            event_attr_last_seen = getattr(event_attr, "last_seen", None)
            sa_attr = Misp_Attribute(
                case_misp_object_id=None,
                case_id=case.id,
                value=str(event_attr.value),
                type=event_attr.type,
                object_relation="",
                first_seen=event_attr_first_seen if isinstance(event_attr_first_seen, datetime.datetime) else None,
                last_seen=event_attr_last_seen if isinstance(event_attr_last_seen, datetime.datetime) else None,
                comment=getattr(event_attr, "comment", "") or "",
                ids_flag=getattr(event_attr, "to_ids", False) or False,
                disable_correlation=getattr(event_attr, 'disable_correlation', False) or False,
                creation_date=datetime.datetime.now(tz=datetime.timezone.utc),
                last_modif=datetime.datetime.now(tz=datetime.timezone.utc)
            )
            db.session.add(sa_attr)
            db.session.commit()
            standalone_attr_uuid_list.append({"attribute_id": sa_attr.id, "uuid": event_attr.uuid})

        loc_instance_id = None
        if "origin_url" in form_dict and form_dict["origin_url"]:
            r = Connector_Instance.query.filter_by(url=form_dict["origin_url"]).all()
            for instance in r:
                u = User_Connector_Instance.query.filter_by(instance_id=instance.id, user_id=user.id)
                if u:
                    loc_instance_id=instance.id
                    cci = Case_Connector_Instance(case_id=case.id, instance_id=instance.id, identifier=event.uuid, is_updating_case=True)
                    case.is_updated_from_misp = True
                    db.session.add(cci)
                    db.session.commit()
                    break
            if loc_instance_id:
                CaseModel.result_misp_object_module(object_uuid_list, instance_id=loc_instance_id, case_id=case.id)
                CaseModel.result_standalone_attr_module(standalone_attr_uuid_list, instance_id=loc_instance_id, case_id=case.id)

        CaseModel.import_misp_object_references_from_event(
            case.id,
            loc_instance_id,
            event.objects,
            current_user=user,
            object_uuid_list=object_uuid_list,
            standalone_attr_uuid_list=standalone_attr_uuid_list,
        )

        return case


    def delete_case(self, case_id, current_user):
        """Delete a case by is id"""
        case = CommonModel.get_case(case_id)
        if not case:
            return False

        published_images = note_image_core.case_note_image_ids(case)
        # Delete all tasks in the case (best-effort)
        for task in list(case.tasks):
            try:
                TaskModel.delete_task(task.id, current_user, case_deleted=True)
            except Exception as e:
                db.session.rollback()
                flowintel_log("warn", 500, f"Error deleting task {getattr(task, 'id', None)} during case delete: {str(e)}", CaseId=case.id)

        # Remove history file (best-effort)
        history_path = os.path.join(CommonModel.HISTORY_DIR, str(case.uuid))
        if os.path.isfile(history_path):
            try:
                os.remove(history_path)
            except Exception as e:
                flowintel_log("warn", 500, f"Failed to remove history file for case {case.id}: {str(e)}", CaseId=case.id)

        NotifModel.create_notification_all_orgs(f"Case: '{case.id}-{case.title}' was deleted", case_id, html_icon="fa-solid fa-trash", current_user=current_user)

        # Explicitly remove related DB records that are not (always) covered by cascade
        Notification.query.filter_by(case_id=case.id).delete()
        Case_Tags.query.filter_by(case_id=case.id).delete()
        Case_Galaxy_Tags.query.filter_by(case_id=case.id).delete()
        Case_Connector_Instance.query.filter_by(case_id=case.id).delete()
        Connector_Sync_Log.query.filter_by(case_id=case.id).delete()
        Case_Misp_Sync_Schedule.query.filter_by(case_id=case.id).delete()
        Case_Misp_Sync_Conflict.query.filter_by(case_id=case.id).delete()
        Case_Custom_Tags.query.filter_by(case_id=case.id).delete()
        Case_Link_Case.query.filter_by(case_id_1=case.id).delete()
        Case_Link_Case.query.filter_by(case_id_2=case.id).delete()
        Case_Misp_Object_Reference.query.filter_by(case_id=case.id).delete()

        # Delete MISP objects and associated data (best-effort)
        for obj in self.get_misp_object_by_case(case_id):
            try:
                self.delete_misp_object(obj.id)
            except Exception as e:
                flowintel_log("warn", 500, f"Error deleting MISP object {getattr(obj, 'id', None)}: {str(e)}", CaseId=case.id)
        Case_Misp_Object.query.filter_by(case_id=case.id).delete()

        # Standalone attributes
        for attr in self.get_standalone_attributes_by_case(case_id):
            try:
                Misp_Attribute_Instance_Uuid.query.filter_by(misp_attribute_id=attr.id).delete()
                Task_Misp_Attribute.query.filter_by(misp_attribute_id=attr.id).delete()
            except Exception as e:
                flowintel_log("warn", 500, f"Error deleting standalone attribute instances for attr {getattr(attr, 'id', None)}: {str(e)}", CaseId=case.id)
        Misp_Attribute.query.filter_by(case_id=case.id).delete()

        Recurring_Notification.query.filter_by(case_id=case.id).delete()
        template_notes = Case_Note_Template_Model.query.filter_by(case_id=case.id)
        note_images = set()
        for (markdown,) in template_notes.with_entities(Case_Note_Template_Model.content).with_for_update():
            note_images.update(note_image_core.note_image_ids(markdown, include_file_links=True))
        template_notes.delete()
        Rulezet_Rule.query.filter_by(case_id=case.id).delete()
        Alert.query.filter_by(case_id=case.id).delete()
        Case_Timeline_Event_Link.query.filter_by(case_id=case.id).delete()
        Case_Timeline_Event.query.filter_by(case_id=case.id).delete()

        # Files: remove from disk and delete DB rows (best-effort)
        for file in case.files.filter_by(is_note_image=False).all():
            file_path = os.path.join(FILE_FOLDER, file.uuid)
            try:
                if os.path.isfile(file_path):
                    os.remove(file_path)
            except Exception as e:
                flowintel_log("warn", 500, f"Failed to remove file '{getattr(file, 'uuid', None)}' from disk: {str(e)}", CaseId=case.id, FileName=getattr(file, 'name', None))
            try:
                db.session.delete(file)
            except Exception:
                db.session.rollback()

        # Commit intermediate deletions
        db.session.commit()

        # Delete the case record
        try:
            owner = note_image_core.lock_note_image_owner(case)
            if owner is None:
                db.session.rollback()
                return False
            image_files, notes = owner
            organizations = Case_Org.query.filter_by(case_id=case.id)
            org_ids = [org_id for (org_id,) in organizations.with_entities(Case_Org.org_id).with_for_update()]
            for markdown in (case.notes, *notes):
                published_images.update(note_image_core.note_image_ids(markdown))
                note_images.update(note_image_core.note_image_ids(markdown, include_file_links=True))
            note_images.update(note_image_core.retain_owner_note_images(
                image_files, case, org_ids=org_ids, published_ids=published_images, deleting_case=True,
            ))
            organizations.delete()
            db.session.delete(case)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            flowintel_log("error", 500, f"Error deleting case {case.id}: {str(e)}")
            return False

        note_image_core.delete_unreferenced_note_images(note_images, current_user)
        CommonModel.save_history(case.uuid, current_user, f"Case '{case.title}' deleted")
        return True
    
    def delete_misp_object(self, oid):
        misp_object = self.get_misp_object(oid)
        if not misp_object:
            return False
        try:
            for attr in misp_object.attributes:
                Misp_Attribute_Instance_Uuid.query.filter_by(misp_attribute_id=attr.id).delete()
                Case_Misp_Object_Reference.query.filter(
                    or_(
                        Case_Misp_Object_Reference.source_attribute_id == attr.id,
                        Case_Misp_Object_Reference.referenced_attribute_id == attr.id
                    )
                ).delete(synchronize_session=False)
                Misp_Attribute.query.filter_by(id=attr.id).delete()
            Case_Misp_Object_Reference.query.filter(
                or_(
                    Case_Misp_Object_Reference.source_object_id == misp_object.id,
                    Case_Misp_Object_Reference.referenced_object_id == misp_object.id
                )
            ).delete(synchronize_session=False)
            Misp_Object_Instance_Uuid.query.filter_by(misp_object_id=misp_object.id).delete()
            Task_Misp_Object.query.filter_by(misp_object_id=misp_object.id).delete()
            db.session.commit()
            return True
        except Exception as e:
            db.session.rollback()
            flowintel_log("warn", 500, f"Error deleting MISP object {oid}: {str(e)}")
            return False

    def get_assigned_tags(self, class_id) -> List:
        """Return a list of tags present in a case"""
        return [tag.name for tag in Tags.query.join(Case_Tags, Case_Tags.tag_id==Tags.id).filter_by(case_id=class_id).all()]

    def get_assigned_clusters_uuid(self, class_id) -> list:
        """Return a list of clusters uuid present in a case"""
        return [cluster.uuid for cluster in \
                Cluster.query.join(Case_Galaxy_Tags, Case_Galaxy_Tags.cluster_id==Cluster.id)\
                    .filter_by(case_id=class_id).all()]

    def get_assigned_custom_tags_name(self, class_id) -> list:
        return [c_t.name for c_t in \
            Custom_Tags.query.join(Case_Custom_Tags, Case_Custom_Tags.custom_tag_id==Custom_Tags.id)\
                .where(Case_Custom_Tags.case_id==class_id).all()]

    def add_tag(self, tag, class_id) -> None:
        case_tag = Case_Tags(
            tag_id=tag.id,
            case_id=class_id
        )
        db.session.add(case_tag)
        db.session.commit()

    def delete_tag(self, tag, class_id) -> None:
        case_tag = CommonModel.get_case_tags_both(class_id, tag.id)
        Case_Tags.query.filter_by(id=case_tag.id).delete()
        db.session.commit()

    def add_cluster(self, cluster, class_id) -> None:
        case_galaxy_tag = Case_Galaxy_Tags(
            cluster_id=cluster.id,
            case_id=class_id
        )
        db.session.add(case_galaxy_tag)
        db.session.commit()

    def delete_cluster(self, cluster, class_id) -> None:
        case_cluster = CommonModel.get_case_clusters_both(class_id, cluster.id)
        Case_Galaxy_Tags.query.filter_by(id=case_cluster.id).delete()
        db.session.commit()

    def add_custom_tag(self, custom_tag, class_id) -> None:
        c_t = Case_Custom_Tags(
            case_id=class_id,
            custom_tag_id=custom_tag.id
        )
        db.session.add(c_t)
        db.session.commit()

    def delete_custom_tag(self, custom_tag, class_id) -> None:
        case_custom_tag = CommonModel.get_case_custom_tags_both(class_id, custom_tag_id=custom_tag.id)
        Case_Custom_Tags.query.filter_by(id=case_custom_tag.id).delete()
        db.session.commit()        

    def edit(self, form_dict, cid, current_user):
        """Edit a case to the DB"""
        case = CommonModel.get_case(cid)
        deadline = CommonModel.deadline_check(form_dict["deadline_date"], form_dict["deadline_time"])

        case.title = form_dict["title"]
        case.description = form_dict["description"]
        case.deadline = deadline
        case.time_required = form_dict["time_required"]
        case.is_private = form_dict["is_private"]
        case.privileged_case = form_dict["privileged_case"]
        case.ticket_id = form_dict["ticket_id"]
        
        CommonModel.update_last_modif(case.id)
        db.session.commit()

        CommonModel.save_history(case.uuid, current_user, f"Case edited")

    def edit_tags(self, form_dict, cid, current_user):
        case = CommonModel.get_case(cid)
        self._edit(form_dict, cid)

        CommonModel.update_last_modif(case.id)
        db.session.commit()

        CommonModel.save_history(case.uuid, current_user, f"Case edited")

    ALLOWED_SORT_COLUMNS = {
        "id": Case.id,
        "last_modif": Case.last_modif,
        "creation_date": Case.creation_date,
        "deadline": Case.deadline,
        "finish_date": Case.finish_date,
        "status_id": Case.status_id,
    }

    def build_case_query(self, completed, tags=None, taxonomies=None, galaxies=None, clusters=None, custom_tags=None, filter=None):
        """Build a case query depending on parameters"""
        query, conditions = self._build_sort_query(completed, tags, taxonomies, galaxies, clusters, custom_tags)

        if filter:
            if filter == "my_org":
                query = query.join(Case_Org, Case_Org.case_id==Case.id).filter(Case_Org.org_id==current_user.org_id)
            elif filter == "title":
                query = query.order_by(desc(func.lower(Case.title)))
            elif filter in self.ALLOWED_SORT_COLUMNS:
                query = query.order_by(desc(self.ALLOWED_SORT_COLUMNS[filter]))
            else:
                query = query.order_by(desc(Case.last_modif))
        
        return query.filter(and_(*conditions)).all()
    
    PAGE_SIZES = (10, 25, 50, 100)

    # time left before the deadline: key -> (min, max) delta from now, None = open-ended
    DUE_WINDOWS = {
        "overdue": (None, datetime.timedelta(0)),
        "24h":     (datetime.timedelta(0), datetime.timedelta(hours=24)),
        "7d":      (datetime.timedelta(0), datetime.timedelta(days=7)),
        "30d":     (datetime.timedelta(0), datetime.timedelta(days=30)),
    }

    def filter_by_due(self, cases: list, due: str = None) -> list:
        """Keep the cases whose deadline falls in the `due` window ("overdue", "24h", "7d",
        "30d"), or that have none ("none"). Unknown or empty `due`: no filtering."""
        if due == "none":
            return [c for c in cases if not c.deadline]
        if due not in self.DUE_WINDOWS:
            return cases
        now = datetime.datetime.now()
        low, high = self.DUE_WINDOWS[due]
        kept = []
        for c in cases:
            if not c.deadline:
                continue
            left = c.deadline - now
            if (low is None or left >= low) and left < high:
                kept.append(c)
        return kept

    def paginate_cases(self, case_list: list, page: int, page_size: int = 25):
        if page_size not in self.PAGE_SIZES:
            page_size = 25
        start = (page - 1) * page_size
        end = start + page_size
        paginated_cases = case_list[start:end]
        nb_pages = (len(case_list) + page_size - 1) // page_size

        return paginated_cases, nb_pages

    def sort_cases(self, page, completed, taxonomies=[], galaxies=[], tags=[], clusters=[], custom_tags=[], or_and_taxo="true", or_and_galaxies="true", filter=None, user: User = None, title_filter: str = None, order: str = "desc", per_page: int = 25, with_total: bool = False, due: str = None):
        """Cases the user can see (public + private ones their org is in, all for an admin), filtered,
        sorted and paginated. with_total=True also returns the number of matching cases."""
        if tags or taxonomies or galaxies or clusters or custom_tags:
            cases = self.build_case_query(completed, tags, taxonomies, galaxies, clusters, custom_tags, filter)
            cases = self._sort(cases, taxonomies, galaxies, tags, clusters, or_and_taxo, or_and_galaxies)
        else:
            if filter == "my_org":
                cases = Case.query.join(Case_Org, Case_Org.case_id==Case.id)\
                    .filter(and_(Case.completed==completed, Case_Org.org_id==user.org_id))\
                    .order_by(desc(Case.last_modif)).all()
            elif filter == "title":
                cases = Case.query.filter_by(completed=completed).order_by(desc(func.lower(Case.title))).all()
            elif filter in self.ALLOWED_SORT_COLUMNS:
                cases = Case.query.filter_by(completed=completed).order_by(desc(self.ALLOWED_SORT_COLUMNS[filter])).all()
            else:
                cases = Case.query.filter_by(completed=completed).order_by(desc(Case.last_modif)).all()

        list_case_user_in = list()
        for case in cases:
            if case.is_private:
                if user.is_admin() or CommonModel.get_present_in_case(case.id, user):
                    list_case_user_in.append(case)
            else:
                list_case_user_in.append(case)

        if filter and filter != "my_org":
            loc = list()
            for case in list_case_user_in:
                if getattr(case, filter):
                    loc.append(case)
            list_case_user_in = loc

        # Optional time left before the deadline
        list_case_user_in = self.filter_by_due(list_case_user_in, due)

        # Apply optional title filter (case-insensitive substring)
        if title_filter:
            tf = title_filter.lower()
            list_case_user_in = [c for c in list_case_user_in if c.title and tf in c.title.lower()]

        # Every query above sorts descending; ascending is the same list reversed, applied
        # before pagination so the order holds across pages.
        if order == "asc":
            list_case_user_in.reverse()

        total = len(list_case_user_in)
        list_case_user_in, nb_pages = self.paginate_cases(list_case_user_in, page, per_page)
        if with_total:
            return list_case_user_in, nb_pages, total
        return list_case_user_in, nb_pages



    def complete_case(self, cid, current_user):
        """Complete case by is id"""
        case = CommonModel.get_case(cid)
        if case is not None:
            case.completed = not case.completed
            if case.completed:
                case.finish_date = datetime.datetime.now(tz=datetime.timezone.utc)
                case.status_id = Status.query.filter_by(name="Finished").first().id
                for task in case.tasks:
                    if not task.completed:
                        TaskModel.complete_task(task.id, current_user)
                NotifModel.create_notification_all_orgs(f"Case: '{case.id}-{case.title}' is now completed", cid, html_icon="fa-solid fa-square-check", current_user=current_user)
            else:
                case.finish_date = None
                case.status_id = Status.query.filter_by(name="Created").first().id
                NotifModel.create_notification_all_orgs(f"Case: '{case.id}-{case.title}' is now revived", cid, html_icon="fa-solid fa-heart-circle-plus", current_user=current_user)

            CommonModel.update_last_modif(cid)
            db.session.commit()
            if case.completed:
                CommonModel.save_history(case.uuid, current_user, "Case completed")
            else:
                CommonModel.save_history(case.uuid, current_user, "Case revived")
            return True
        return False

    def add_orgs_case(self, form_dict, cid, current_user):
        """Add orgs to case in th DB"""
        case = CommonModel.get_case(cid)
        for org_id in form_dict["org_id"]:
            org = CommonModel.get_org(org_id)
            if org:
                case_org = Case_Org(
                    case_id=cid, 
                    org_id=org_id
                )
                db.session.add(case_org)

                if case.recurring_type:
                    for user in org.users:
                        r_n = Recurring_Notification(case_id=case.id, user_id=user.id)
                        db.session.add(r_n)
                        db.session.commit()

                NotifModel.create_notification_org(f"{CommonModel.get_org(org_id).name} add to case: '{case.id}-{case.title}'", cid, org_id, html_icon="fa-solid fa-sitemap", current_user=current_user)
                CommonModel.save_history(case.uuid, current_user, f"Org {org_id} added")
            else:
                return False

        CommonModel.update_last_modif(cid)
        db.session.commit()
        return True


    def change_owner_core(self, org_id, cid, current_user):
        case = CommonModel.get_case(cid)
        if CommonModel.get_org(org_id):
            case.owner_org_id = org_id
            db.session.commit()
            NotifModel.create_notification_org(f"{CommonModel.get_org(org_id).name} is now owner of case: '{case.id}-{case.title}'", cid, org_id, html_icon="fa-solid fa-hand-holding-hand", current_user=current_user)
        else: 
            return False

        CommonModel.update_last_modif(cid)
        db.session.commit()
        CommonModel.save_history(case.uuid, current_user, f"Org {org_id} is now owner of this case")
        return True


    def remove_org_case(self, case_id, org_id, current_user):
        """Remove an org from a case"""
        case_org = Case_Org.query.filter_by(case_id=case_id, org_id=org_id).first()
        if case_org:
            db.session.delete(case_org)

            case = CommonModel.get_case(case_id)

            org = CommonModel.get_org(org_id)
            for user in org.users:
                for task in case.tasks:
                    t_u = Task_User.query.filter_by(user_id=user.id, task_id=task.id).first()
                    if t_u:
                        db.session.delete(t_u)

                Recurring_Notification.query.filter_by(user_id=user.id, case_id=case.id).delete()

            NotifModel.create_notification_org(f"{CommonModel.get_org(org_id).name} removed from case: '{case.id}-{case.title}'", case_id, org_id, html_icon="fa-solid fa-door-open", current_user=current_user)

            CommonModel.update_last_modif(case_id)
            db.session.commit()
            case = CommonModel.get_case(case_id)
            CommonModel.save_history(case.uuid, current_user, f"Org {org_id} removed")
            return True
        return False
    

    def change_status_core(self, status, case, current_user):
        """Change the status of a case"""
        status_obj = CommonModel.get_status(status)
        if not status_obj:
            return False
        case.status_id = status
        CommonModel.update_last_modif(case.id)
        db.session.commit()
        CommonModel.save_history(case.uuid, current_user, "Case Status changed")
        return True

    def regroup_case_info_core(self, case, user, misp_icon):
        """Regroup all information if a case"""

        case_loc = case.to_json(user)
        case_loc["present_in_case"] = CommonModel.get_present_in_case(case.id, user)
        case_loc["current_user_permission"] = CommonModel.get_role(user).to_json()
        case_loc["open_tasks"], case_loc["closed_tasks"] = self.open_closed(case)
        
        owner_org = CommonModel.get_org(case.owner_org_id)
        case_loc["owner_org_name"] = owner_org.name if owner_org else "Unknown"            
        orgs_in_case = CommonModel.get_orgs_in_case(case.id)
        case_loc["orgs_in_case"] = [{"id": org.id, "name": org.name} for org in orgs_in_case]

        case_loc["has_misp_event"] = CommonModel.case_has_misp_event(case.id)
        case_loc["misp_icon"] = misp_icon
        # Include files metadata and object count for the case index
        try:
            case_loc["files"] = [f.to_json() for f in case.files.filter(File.is_listed)]
        except Exception:
            case_loc["files"] = []
        # number of MISP objects in the case
        try:
            case_loc["nb_objects"] = len(self.get_misp_object_by_case(case.id))
        except Exception:
            case_loc["nb_objects"] = 0
        # number of standalone MISP attributes in the case
        try:
            case_loc["nb_standalone_attrs"] = len(self.get_standalone_attributes_by_case(case.id))
        except Exception:
            case_loc["nb_standalone_attrs"] = 0

        return case_loc

    def regroup_case_info(self, cases, user, nb_pages=None):
        """Regroup all information if a case"""
        loc = dict()
        loc["cases"] = list()
        misp_icon = CommonModel.get_misp_connector_icon() or ""

        for case in cases:
            case_loc = self.regroup_case_info_core(case, user, misp_icon)
            loc["cases"].append(case_loc)

        if nb_pages:
            loc["nb_pages"] = nb_pages
        else:
            try:
                loc["nb_pages"] = cases.pages
            except AttributeError:
                pass

        return loc

    def open_closed(self, case):
        cp_open = 0
        cp_closed = 0
        for task in case.tasks:
            if task.completed:
                cp_closed += 1
            else:
                cp_open += 1
        return cp_open, cp_closed
    

    def fork_case_core(self, cid, case_title_fork, user):
        """Fork a case into an other with nearly all informations"""
        try:
            case_title_stored = CommonModel.get_case_by_title(case_title_fork, user)
            if case_title_stored:
                return {"message": "Error, title already exist"}
            case = CommonModel.get_case(cid)

            case_json = case.to_json(user)
            case_json["title"] = case_title_fork

            if case.deadline:
                case_json["deadline_date"] = datetime.datetime.strptime(case_json["deadline"].split(" ")[0], "%Y-%m-%d").date()
                case_json["deadline_time"] = datetime.datetime.strptime(case_json["deadline"].split(" ")[1], "%H:%M").time()
            else:
                case_json["deadline_date"] = None
                case_json["deadline_time"] = None


            loc_custom_tags = list()
            for tag in case_json["custom_tags"]:
                loc_custom_tags.append(tag["name"])
            case_json["custom_tags"] = loc_custom_tags

            loc_tags = list()
            for tag in case_json["tags"]:
                loc_tags.append(tag["name"])
            case_json["tags"] = loc_tags

            loc_clusters = list()
            for cluster in case_json["clusters"]:
                loc_clusters.append(cluster["name"])
            case_json["clusters"] = loc_clusters

            new_case = self.create_case(case_json, user)
            note_image_core.lock_note_image_references(case.notes)
            new_case.notes = case.notes
            self.add_new_link({"case_id": [new_case.id]}, case.id, user)

            for connector in case_json["connectors"]:
                c = Case_Connector_Instance(
                    case_id=new_case.id,
                    instance_id=connector["id"],
                    identifier=""
                )
                db.session.add(c)
                db.session.commit()

            # Keep mapping of original -> new IDs so we can recreate links
            object_id_map = {}
            attr_id_map = {}

            loc_misp_objects_list = self.get_misp_object_by_case(case.id)
            for misp_object in loc_misp_objects_list:
                misp_object_json = misp_object.to_json()
                misp_object_json["object-template"] = {"uuid": misp_object.template_uuid, "name": misp_object.name}
                old_attrs = list(misp_object.attributes)
                misp_object_json["attributes"] = [attr.to_json() for attr in old_attrs]

                new_obj = self.create_misp_object(new_case.id, misp_object_json, user)
                if new_obj:
                    object_id_map[misp_object.id] = new_obj.id
                    new_attrs = list(new_obj.attributes)
                    for old_attr, new_attr in zip(old_attrs, new_attrs):
                        attr_id_map[old_attr.id] = new_attr.id

            loc_standalone_attributes_list = self.get_standalone_attributes_by_case(case.id)
            for attr in loc_standalone_attributes_list:
                attr_json = attr.to_json()
                new_attr = self.create_standalone_attribute(new_case.id, attr_json, user)
                if new_attr:
                    try:
                        attr_id_map[attr.id] = new_attr.id
                    except Exception:
                        pass

            for ref in Case_Misp_Object_Reference.query.filter_by(case_id=case.id).all():
                source_object_id = object_id_map.get(ref.source_object_id) if ref.source_object_id else None
                source_attribute_id = attr_id_map.get(ref.source_attribute_id) if ref.source_attribute_id else None
                referenced_object_id = object_id_map.get(ref.referenced_object_id) if ref.referenced_object_id else None
                referenced_attribute_id = attr_id_map.get(ref.referenced_attribute_id) if ref.referenced_attribute_id else None
                if (ref.source_object_id and not source_object_id) or (ref.source_attribute_id and not source_attribute_id):
                    continue
                if (ref.referenced_object_id and not referenced_object_id) or (ref.referenced_attribute_id and not referenced_attribute_id):
                    continue
                db.session.add(Case_Misp_Object_Reference(
                    case_id=new_case.id,
                    source_object_id=source_object_id,
                    source_attribute_id=source_attribute_id,
                    referenced_object_id=referenced_object_id,
                    referenced_attribute_id=referenced_attribute_id,
                    relationship_type=ref.relationship_type,
                    comment=ref.comment,
                    creation_date=datetime.datetime.now(tz=datetime.timezone.utc),
                    last_modif=datetime.datetime.now(tz=datetime.timezone.utc)
                ))
            db.session.commit()

            for task in case.tasks:
                task_json = task.to_json()
                if task.deadline:
                    task_json["deadline_date"] = datetime.datetime.strptime(task_json["deadline"].split(" ")[0], "%Y-%m-%d").date()
                    task_json["deadline_time"] = datetime.datetime.strptime(task_json["deadline"].split(" ")[1], "%H:%M").time()
                else:
                    task_json["deadline_date"] = None
                    task_json["deadline_time"] = None

                loc_custom_tags = list()
                for custom_tag in task_json["custom_tags"]:
                    loc_custom_tags.append(custom_tag["name"])
                task_json["custom_tags"] = loc_custom_tags

                loc_tags = list()
                for tag in task_json["tags"]:
                    loc_tags.append(tag["name"])
                task_json["tags"] = loc_tags

                loc_clusters = list()
                for cluster in task_json["clusters"]:
                    loc_clusters.append(cluster["name"])
                task_json["clusters"] = loc_clusters

                loc_galaxies = list()
                for galaxy in task_json["galaxies"]:
                    loc_galaxies.append(galaxy["name"])
                task_json["galaxies"] = loc_galaxies

                new_task = TaskModel.create_task(task_json, new_case.id, user)

                for note in task_json["notes"]:
                    TaskModel.modif_note_core(new_task.id, user, note["note"], '-1')

                # Recreate MISP object/attribute links using mapped IDs
                for misp_object in task_json.get("misp_object_links", []):
                    orig_obj_id = misp_object.get("misp_object_id")
                    new_obj_id = object_id_map.get(orig_obj_id)
                    if new_obj_id:
                        TaskModel.link_misp_object(new_task.id, new_obj_id, user)

                for misp_attr in task_json.get("misp_attribute_links", []):
                    orig_attr_id = misp_attr.get("misp_attribute_id")
                    new_attr_id = attr_id_map.get(orig_attr_id)
                    if new_attr_id:
                        TaskModel.link_misp_attribute(new_task.id, new_attr_id, user)


            CommonModel.save_history(case.uuid, user, f"Case forked, {new_case.id} - {new_case.title}")
            return new_case
        except Exception as e:
            print(e)
            db.session.rollback()
            return {"message": "error when creating the fork"}
    
    def merge_case_core(self, current_case: Case, merging_case: Case, current_user: User) -> bool:
        """Merge Current case into merging case"""
        models = [
            Case_Tags,
            Case_Galaxy_Tags,
            Case_Custom_Tags,
            Case_Connector_Instance,
            Case_Org,
        ]

        for model in models:
            items = model.query.filter_by(case_id=current_case.id).all()
            for item in items:
                # Build a uniqueness check depending on model constraints
                filters = {col.name: getattr(item, col.name)
                        for col in model.__table__.columns
                        if col.name != "id" and col.name != "case_id"}

                exists = model.query.filter_by(case_id=merging_case.id, **filters).first()

                if not exists:
                    item.case_id = merging_case.id
                else:
                    # optional: delete the duplicate from current_case
                    db.session.delete(item)

        # -- Handle MISP objects and attributes specially --
        # Move Case_Misp_Object entries and ensure instance UUIDs follow.
        for obj in Case_Misp_Object.query.filter_by(case_id=current_case.id).all():
            obj.case_id = merging_case.id
            # update any object instance UUID rows to point to the new case
            for inst in Misp_Object_Instance_Uuid.query.filter_by(misp_object_id=obj.id, case_id=current_case.id).all():
                inst.case_id = merging_case.id

        for ref in Case_Misp_Object_Reference.query.filter_by(case_id=current_case.id).all():
            ref.case_id = merging_case.id

        db.session.commit()

        # Move standalone MISP attributes (case_misp_object_id is NULL)
        for s_attr in Misp_Attribute.query.filter_by(case_id=current_case.id, case_misp_object_id=None).all():
            # move standalone attribute to merging case
            s_attr.case_id = merging_case.id
            # update attribute instance uuid rows case_id
            for ainst in Misp_Attribute_Instance_Uuid.query.filter_by(misp_attribute_id=s_attr.id, case_id=current_case.id).all():
                ainst.case_id = merging_case.id

        db.session.commit()

        # Reorder tasks
        max_order = db.session.query(db.func.max(Task.case_order_id))\
                          .filter(Task.case_id == merging_case.id)\
                          .scalar() or 0

        for i, task in enumerate(current_case.tasks.order_by(Task.case_order_id).all(), start=1):
            task.case_id = merging_case.id
            task.case_order_id = max_order + i  # append after existing tasks

        # Add files, with their folders (file manager); a folder with the same name at the root gets " (merged)"
        from ..db_class.db import File_Folder
        root_names = {f.name.lower() for f in File_Folder.query.filter_by(case_id=merging_case.id, task_id=None, parent_id=None).all()}
        for folder in File_Folder.query.filter_by(case_id=current_case.id, task_id=None).all():
            if folder.parent_id is None and folder.name.lower() in root_names:
                folder.name = folder.name + " (merged)"
            folder.case_id = merging_case.id
        for file in current_case.files:
            file.case_id = merging_case.id


        # Add links
        links = Case_Link_Case.query.filter(
            (Case_Link_Case.case_id_1 == current_case.id) |
            (Case_Link_Case.case_id_2 == current_case.id)
        ).all()

        for link in links:
            # Normalize link (case_id_1 < case_id_2 if that's your convention)
            other_case_id = link.case_id_2 if link.case_id_1 == current_case.id else link.case_id_1

            # Skip if linking to self
            if other_case_id == merging_case.id:
                db.session.delete(link)
                continue

            # Check if this link already exists with target_case
            exists = Case_Link_Case.query.filter(
                ((Case_Link_Case.case_id_1 == merging_case.id) & (Case_Link_Case.case_id_2 == other_case_id)) |
                ((Case_Link_Case.case_id_2 == merging_case.id) & (Case_Link_Case.case_id_1 == other_case_id))
            ).first()

            if exists:
                db.session.delete(link)
            else:
                if link.case_id_1 == current_case.id:
                    link.case_id_1 = merging_case.id
                else:
                    link.case_id_2 = merging_case.id


        # Append description and notes
        if current_case.description:
            merging_case.description += "\n\n" + current_case.description
        if current_case.notes:
            merging_case.notes += "\n\n" + current_case.notes

        merging_case.nb_tasks = (merging_case.nb_tasks or 0) + (current_case.nb_tasks or 0)

        db.session.commit()

        CommonModel.save_history(merging_case.uuid, current_user, f"Merge {current_case.id} - {current_case.title}")
        CommonModel.append_history_file(current_case, merging_case)

        return True
    
    def create_template_from_case(self, cid, case_title_template, current_user):
        """Create a case template from a case"""
        if Case_Template.query.filter_by(title=case_title_template).first():
            return {"message": "Error, title already exist"}
        
        case = CommonModel.get_case(cid)
        new_template = Case_Template(
            uuid=str(uuid.uuid4()),
            title=case_title_template,
            description=case.description,
            notes=case.notes,
            last_modif=datetime.datetime.now(tz=datetime.timezone.utc)
        )
        db.session.add(new_template)
        db.session.commit()

        ## Tags
        for c_t in Case_Tags.query.filter_by(case_id=case.id).all():
            case_tag = Case_Template_Tags(
                case_id=new_template.id,
                tag_id=c_t.tag_id
            )
            db.session.add(case_tag)
            db.session.commit()

        ## Clusters
        for c_t in Case_Galaxy_Tags.query.filter_by(case_id=case.id).all():
            case_cluster = Case_Template_Galaxy_Tags(
                template_id=new_template.id,
                cluster_id=c_t.cluster_id
            )
            db.session.add(case_cluster)
            db.session.commit()

        ## Custom Tags
        for c_t in CommonModel.get_case_custom_tags(case.id):
            case_template_custom_tags = Case_Template_Custom_Tags(
                case_template_id=new_template.id,
                custom_tag_id=c_t.custom_tag_id
            )
            db.session.add(case_template_custom_tags)
            db.session.commit()

        ## Tasks of the case will become task template
        for task in case.tasks:
            task_exist = Task_Template.query.filter_by(title=task.title).first()
            if not task_exist:
                task_notes = task.notes.order_by(Note.task_order_id.asc()).all()
                task_template = Task_Template(
                    uuid=str(uuid.uuid4()),
                    title=task.title,
                    description=task.description,
                    nb_notes=len(task_notes),
                    last_modif=datetime.datetime.now(tz=datetime.timezone.utc)
                )
                db.session.add(task_template)
                db.session.commit()

                for note in task_notes:
                    note_template = Note_Template(
                        uuid=str(uuid.uuid4()),
                        note=note.note,
                        template_id=task_template.id,
                        template_order_id=note.task_order_id
                    )
                    db.session.add(note_template)
                    db.session.commit()

                for t_url_tool in task.urls_tools:
                    url_tool = Task_Template_Url_Tool(
                        task_id=task_template.id,
                        name=t_url_tool.name
                    )
                    db.session.add(url_tool)
                    db.session.commit()

                ## Tags
                for t_t in Task_Tags.query.filter_by(task_id=task.id).all():
                    task_tag = Task_Template_Tags(
                        task_id=task_template.id,
                        tag_id=t_t.tag_id
                    )
                    db.session.add(task_tag)
                    db.session.commit()

                ## Galaxies
                for t_t in Task_Galaxy.query.filter_by(task_id=task.id).all():
                    task_cluster = Task_Template_Galaxy(
                        template_id=task_template.id,
                        galaxy_id=t_t.galaxy_id
                    )
                    db.session.add(task_cluster)
                    db.session.commit()

                ## Clusters
                for t_t in Task_Galaxy_Tags.query.filter_by(task_id=task.id).all():
                    task_cluster = Task_Template_Galaxy_Tags(
                        template_id=task_template.id,
                        cluster_id=t_t.cluster_id
                    )
                    db.session.add(task_cluster)
                    db.session.commit()

                ## Task Custom tags
                for c_t in CommonModel.get_task_custom_tags(task.id):
                    task_template_custom_tags = Task_Template_Custom_Tags(
                        task_template_id=task_template.id,
                        custom_tag_id=c_t.custom_tag_id
                    )
                    db.session.add(task_template_custom_tags)
                    db.session.commit()

                ## Task subtasks
                for sub in task.subtasks:
                    subtask = Subtask_Template(
                        template_id=task_template.id,
                        description=sub.description
                    )
                    db.session.add(subtask)
                    db.session.commit()

                case_task_template = Case_Task_Template(
                        case_id=new_template.id,
                        task_id=task_template.id,
                        case_order_id=task.case_order_id
                    )
                db.session.add(case_task_template)
                db.session.commit()
            else:
                case_task_template = Case_Task_Template(
                        case_id=new_template.id,
                        task_id=task_exist.id,
                        case_order_id=task.case_order_id
                    )
                db.session.add(case_task_template)
                db.session.commit()

        CommonModel.save_history(case.uuid, current_user, f"Template created, {new_template.id} - {new_template.title}")

        return new_template
    
    def prepare_recurring_form(self, cid, orgs_in_case):
        # List orgs and users in and verify if all users of an org are currently notify
        orgs_to_return = list()
        for org in orgs_in_case:
            loc = org.to_json()
            loc["users"] = list()
            cp_checked_user = 0
            cp_users = 0
            for user in org.users:
                cp_users += 1
                loc_user = user.to_json()
                if CommonModel.get_recu_notif_user(cid, user.id):
                    loc_user["checked"] = True
                    cp_checked_user += 1
                else:
                    loc_user["checked"] = False
                loc["users"].append(loc_user)
            # if all users in an org are notify, then check the org checkbox
            if cp_checked_user == cp_users:
                loc["checked"] = True
            else:
                loc["checked"] = False
            orgs_to_return.append(loc)
        return  orgs_to_return


    def change_recurring(self, form_dict, cid, current_user):
        """Change the type of recurring and the date for a case"""
        case = CommonModel.get_case(cid)
        recurring_status = Status.query.filter_by(name="Recurring").first()
        created_status = Status.query.filter_by(name="Created").first()

        if "once" in form_dict and form_dict["once"]:
            case.recurring_type = "once"
            case.recurring_date = form_dict["once"]
            case.status_id = recurring_status.id
        elif "daily" in form_dict and form_dict["daily"]:
            case.recurring_type = "daily"
            case.recurring_date = datetime.datetime.today() + datetime.timedelta(days=1)
            case.status_id = recurring_status.id
        elif "weekly" in form_dict and form_dict["weekly"]:
            case.recurring_type = "weekly"
            if form_dict["weekly"]<datetime.datetime.today().date():
                case.recurring_date = datetime.datetime.today() + datetime.timedelta(
                    days=(form_dict["weekly"].weekday() - datetime.datetime.today().weekday() + 7)
                    )
            else:
                case.recurring_date = form_dict["weekly"]
            case.status_id = recurring_status.id
        elif "monthly" in form_dict and form_dict["monthly"]:
            case.recurring_type = "monthly"
            if form_dict["monthly"]<datetime.datetime.today().date():
                case.recurring_date = form_dict["monthly"] + relativedelta.relativedelta(months=1)
            else:
                case.recurring_date = form_dict["monthly"]
            case.status_id = recurring_status.id
        elif "remove" in form_dict and form_dict["remove"]:
            case.recurring_type = None
            case.recurring_date = None
            case.status_id = created_status.id

            for notif in Recurring_Notification.query.filter_by(case_id=cid).all():
                db.session.delete(notif)
                db.session.commit()
        else:
            return False

        db.session.commit()
        CommonModel.update_last_modif(cid)
        CommonModel.save_history(case.uuid, current_user, "Recurring changed")
        return True

    def notify_user(self, task, user_id):
        """Notify an user on task"""
        case = CommonModel.get_case(task.case_id)
        message = f"Notify for task '{task.id}-{task.title}' of case '{case.id}-{case.title}'"
        NotifModel.create_notification_user(message, task.case_id, user_id=user_id, html_icon="fa-solid fa-bell")
        return True


    def notify_user_recurring(self, form_dict, case_id, orgs):
        """Notify users for a recurring case"""
        for org in orgs:
            if f"check_{org.id}" in form_dict:
                for user in org.users:
                    if not Recurring_Notification.query.filter_by(case_id=case_id, user_id=user.id).first():
                        rec_notif = Recurring_Notification(case_id=case_id, user_id=user.id)
                        db.session.add(rec_notif)
                        db.session.commit()
            else:
                for user in org.users:
                    if f"check_{org.id}_user_{user.id}" in form_dict:
                        if not Recurring_Notification.query.filter_by(case_id=case_id, user_id=user.id).first():
                            rec_notif = Recurring_Notification(case_id=case_id, user_id=user.id)
                            db.session.add(rec_notif)
                            db.session.commit()
                    else:
                        notif = Recurring_Notification.query.filter_by(case_id=case_id, user_id=user.id).first()
                        if notif:
                            db.session.delete(notif)
                            db.session.commit()


    def get_all_notes(self, case):
        """Get all tasks' notes, returning both the text and the task id for variable resolution"""
        loc_notes = []
        for task in case.tasks:
            loc = ""
            task_notes = [note.to_json() for note in task.notes]
            if task_notes:
                loc += f"# {task.title}\n\n"
                loc_len = len(loc)
                for note in task_notes:
                    if note["note"]:
                        loc += f"---\n\n{note['note']}\n\n"
                    else:
                        continue
                if not len(loc) == loc_len:
                    loc_notes.append({"text": loc, "task_id": task.id})
        return loc_notes


    def modify_note_core(self, cid, current_user, notes, *, autosave=False, draft_image_digests=None, deleted_file_ids=None):
        """Modify notes of a case"""
        case = CommonModel.get_case(cid)
        if case:
            image_ids = note_image_core.lock_note_image_references(notes)
            if not note_image_core.lock_note_row(case):
                db.session.rollback()
                return False
            removed_images = note_image_core.note_image_ids(case.notes, include_file_links=not notes) - image_ids
            if autosave and removed_images:
                db.session.rollback()
                return False
            case_id, case_uuid = case.id, case.uuid
            case.notes = notes
            case.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
            db.session.commit()
            deleted = note_image_core.delete_unreferenced_note_images(
                removed_images, current_user,
                draft_digests=draft_image_digests if not autosave else None,
                draft_owner=(case_id, None),
            )
            if deleted_file_ids is not None:
                deleted_file_ids.extend(deleted)
            CommonModel.save_history(case_uuid, current_user, "Case's Notes modified")
            return True
        return False
    
    def append_note_core(self, cid, current_user, notes, *, draft_image_digests=None):
        """Modify notes of a case"""
        case = CommonModel.get_case(cid)
        if case:
            note_image_core.lock_note_image_references(notes)
            if not note_image_core.lock_note_row(case):
                db.session.rollback()
                return False
            if case.notes:
                case.notes += notes
            else:
                case.notes = notes
            CommonModel.update_last_modif(cid)
            db.session.commit()
            if draft_image_digests:
                note_image_core.delete_unreferenced_note_images(
                    set(), current_user, draft_digests=draft_image_digests, draft_owner=(case.id, None),
                )
            CommonModel.save_history(case.uuid, current_user, f"Case's Notes modified")
            return True
        return False
    

    def generate_computer_assistate_report(self, case: Case, current_user: User, model: str = None, prompt: str = None):
        """Generate a report from all informations find in the case"""

        # Build task_list from Task objects so we can resolve variables
        task_list = []
        for task in case.tasks:
            td = task.download()
            # Resolve variables inside each note of the task (use case id + task id)
            notes = td.get('notes') or []
            for note in notes:
                if note and isinstance(note, dict) and note.get('note'):
                    try:
                        note['note'] = resolve_variables(note.get('note', ''), case.id, task.id, mark=False)
                    except Exception:
                        # fallback: leave original note
                        pass
            td['notes'] = notes
            task_list.append(td)

        misp_object_list = [obj.download() for obj in CaseModel.get_misp_object_by_case(case.id)]
        loc_case = case.download()
        del loc_case["computer_assistate_report"]
        loc_case.pop("computer_assistate_prompt", None)
        # Resolve variables in the case notes as well
        try:
            loc_case['notes'] = resolve_variables(loc_case.get('notes', ''), case.id, None, mark=False)
        except Exception:
            pass

        return_dict = loc_case
        return_dict["tasks"] = task_list
        return_dict["misp-objects"] = misp_object_list
        # Generated reports are shared with all case viewers, who may not have
        # permission to read history. Keep that protected source out of the prompt.

        model_to_use = model if model else ConfigModule.OLLAMA_MODEL
        if not ConfigModule.OLLAMA_URL or not model_to_use:
            return {"message": "Ollama configuration is missing", "toast_class": "warning-subtle"}, 400

        if prompt:
            message = f"{prompt} {json.dumps(return_dict)}"
        else:
            asking_input = "Give me a report using:"
            message = f"{asking_input} {json.dumps(return_dict)}"

        url = f"{ConfigModule.OLLAMA_URL}/api/generate"
        headers = {"Content-Type": "application/json"}
        if ConfigModule.OLLAMA_KEY:
            headers["Authorization"] = f"Bearer {ConfigModule.OLLAMA_KEY}"

        payload = {
            "model": model_to_use,
            "prompt": message,
            "stream": False,
        }

        cmd = [
            sys.executable,
            "-c",
            "import json,requests,sys;" \
            "request=json.load(sys.stdin);" \
            "resp=requests.post(request['url'],json=request['payload'],headers=request['headers'],timeout=600);" \
            "resp.raise_for_status();" \
            "print(resp.text)",
        ]

        # An anonymous private file keeps credentials and case data out of argv.
        # The child inherits stdin; both descriptors close without a named file
        # to clean up, including when spawning fails.
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as request_file:
            json.dump({"url": url, "payload": payload, "headers": headers}, request_file)
            request_file.seek(0)
            process = subprocess.Popen(
                cmd,
                stdin=request_file,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

        # Store process and metadata so we can annotate the final report when done
        input_prompt_desc = prompt if prompt else "auto-generated from case data"
        self.TasksAI[case.uuid] = {"proc": process, "case_id": case.id, "model": model_to_use, "prompt_desc": input_prompt_desc}

        # Persist model and prompt to the case record so they are available later
        try:
            case.computer_assistate_model = model_to_use
            case.computer_assistate_prompt = input_prompt_desc
            db.session.add(case)
            db.session.commit()
        except Exception:
            # If DB update fails, continue but log
            flowintel_log("error", 500, f"Unable to persist AI model/prompt for case {case.id}")

        CommonModel.update_last_modif(case.id)
        hist_prompt = (prompt[:500] + '...') if prompt and len(prompt) > 500 else (prompt or "(auto-generated)")
        CommonModel.save_history(case.uuid, current_user, f"AI report generation started (model={model_to_use}, prompt={hist_prompt})")
        return {"message": "AI report generation started", "toast_class": "success-subtle"}, 200
    
    def _finalize_task_if_done(self, case_uuid):
        task_entry = self.TasksAI.get(case_uuid)
        if not task_entry:
            return False

        proc = task_entry["proc"]
        if proc.poll() is None:
            return True

        stdout, stderr = proc.communicate()
        stderr_text = stderr.strip() if stderr else ""
        stdout_text = stdout.strip() if stdout else ""

        with current_app.app_context():
            case = Case.query.get(task_entry["case_id"])
            if case:
                if proc.returncode != 0 or stderr_text:
                    error_msg = stderr_text if stderr_text else "Unknown error"
                    print(f"Ollama subprocess error for case {case_uuid}: {error_msg}")

                    # Persist a human-readable error into the existing report field
                    try:
                        model_used = task_entry.get('model')
                        prompt_desc = task_entry.get('prompt_desc')
                        # truncate stderr for storage/display to avoid huge blobs
                        stderr_display = (stderr_text[:1000] + '...') if stderr_text and len(stderr_text) > 1000 else stderr_text
                        header_lines = []
                        if model_used:
                            header_lines.append(f"**Model:** {model_used}")
                        if prompt_desc:
                            pd = (prompt_desc[:1000] + '...') if len(prompt_desc) > 1000 else prompt_desc
                            header_lines.append(f"**Prompt:** {pd}")
                        header = ("\n\n".join(header_lines) + "\n\n---\n\n") if header_lines else ""
                        case.computer_assistate_report = header + f"Error generating AI report (returncode={proc.returncode})\n{stderr_display}"
                        db.session.add(case)
                        db.session.commit()
                    except Exception:
                        flowintel_log("error", 500, f"Unable to persist AI error for case {case.id}")
                else:
                    content = stdout_text
                    if not content:
                        case.computer_assistate_report = ""
                    else:
                        try:
                            parsed = json.loads(content)
                            body = parsed.get("response", content)
                        except json.JSONDecodeError:
                            body = content

                        # Prepend model/prompt header if available
                        model_used = task_entry.get('model')
                        prompt_desc = task_entry.get('prompt_desc')
                        header = ""
                        if model_used or prompt_desc:
                            pd = (prompt_desc[:1000] + '...') if prompt_desc and len(prompt_desc) > 1000 else (prompt_desc or "")
                            header_lines = []
                            if model_used:
                                header_lines.append(f"**Model:** {model_used}")
                            if pd:
                                header_lines.append(f"**Prompt:** {pd}")
                            if header_lines:
                                header = "\n\n".join(header_lines) + "\n\n---\n\n"

                        case.computer_assistate_report = header + (body or "")
                        # Save updated report on success (already assigned above)
                        try:
                            db.session.add(case)
                            db.session.commit()
                        except Exception:
                            pass
                db.session.commit()

        del self.TasksAI[case_uuid]
        return False

    def check_exist_task(self, case_uuid):
        return self._finalize_task_if_done(case_uuid)

    def get_status_computer_assistate_report(self, case_uuid):
        return self._finalize_task_if_done(case_uuid)

    def download_history(self, case, current_user):
        """Download a history"""
        history = CommonModel.get_visible_history(case, current_user)
        if history is not False:
            content = "\n".join(history) + ("\n" if history else "")
            return send_file(BytesIO(content.encode("utf-8")), as_attachment=True,
                             download_name=f"{case.title}_history.txt", mimetype="text/plain")
        else:
            return {"message": "History file not found", "toast_class": "danger-subtle"}, 404
        
    def download_history_md(self, case, current_user):
        """Download a history"""
        loc_file = CommonModel.get_visible_history(case, current_user)
        if loc_file is not False:
            loc_rep = CommonModel._format_logs_as_markdown(case, loc_file, title="History")
            return loc_rep, 200, {'Content-Disposition': f'attachment; filename={case.title}_history.md'}
        else:
            return {"message": "History file not found", "toast_class": "danger-subtle"}, 404
        
    def add_new_link(self, form_dict, cid, current_user):
        """Add a new link to case in the DB"""
        case = CommonModel.get_case(cid)
        for loop_case_id in form_dict["case_id"]:
            if str(loop_case_id) == str(cid):
                return False
            case_link = CommonModel.get_case(loop_case_id)
            if case_link:
                case_link_case = Case_Link_Case(
                    case_id_1=cid, 
                    case_id_2=case_link.id
                )
                db.session.add(case_link_case)
                db.session.commit()

                case_link_case = Case_Link_Case(
                    case_id_1=case_link.id, 
                    case_id_2=cid
                )
                db.session.add(case_link_case)
                db.session.commit()

                CommonModel.save_history(case.uuid, current_user, f"Case linked to case '{case_link.id}- {case_link.title}' added")
                CommonModel.save_history(case_link.uuid, current_user, f"Case linked to case '{case.id}- {case.title}', from the other case")
            else:
                return False

        CommonModel.update_last_modif(cid)
        db.session.commit()
        return True

    def remove_case_link(self, case_id, case_link_id, current_user):
        """Remove an org from a case"""
        case_link_case = Case_Link_Case.query.filter_by(case_id_1=case_id, case_id_2=case_link_id).first()
        if case_link_case:
            case_link_case_2 = Case_Link_Case.query.filter_by(case_id_1=case_link_id, case_id_2=case_id).first()
            db.session.delete(case_link_case)
            db.session.delete(case_link_case_2)

            case_2 = CommonModel.get_case(case_link_id)

            CommonModel.update_last_modif(case_id)
            db.session.commit()
            case = CommonModel.get_case(case_id)
            CommonModel.save_history(case.uuid, current_user, f"Case link '{case_2.id}- {case_2.title}' removed")
            CommonModel.save_history(case_2.uuid, current_user, f"Case link '{case.id}- {case.title}' removed, from the other case")
            return True
        return False

    def change_hedgedoc_url(self, form_dict, cid, current_user):
        case = CommonModel.get_case(cid)
        loc_hedgedoc_url = self.normalize_hedgedoc_url(form_dict["hedgedoc_url"])

        case.hedgedoc_url = loc_hedgedoc_url
        CommonModel.update_last_modif(cid)
        db.session.commit()
        CommonModel.save_history(case.uuid, current_user, f"Hedgedoc url changed")
        return True

    def get_hedgedoc_notes(self, cid):
        case = CommonModel.get_case(cid)
        try:
            # Recheck stored URLs after upgrades and configuration changes.
            note_url = self.normalize_hedgedoc_url(case.hedgedoc_url)
        except BadRequest as error:
            return {"message": error.description, "toast_class": "warning-subtle"}, 400
        if not note_url:
            return {"notes": ""}, 200
        try:
            md = requests.get(f"{note_url}/download", timeout=(3, 10), allow_redirects=False)
        except requests.exceptions.RequestException:
            return {"message": "Error with the url", 'toast_class': "warning-subtle"}, 400
        if md.status_code == 200:
            return {"notes": md.text}, 200
        return {"message": "Notes not found", 'toast_class': "danger-subtle"}, 404


    ##########
    # MODULE #
    ##########

    def get_modules(self):
        """Return all modules"""
        _, res = get_modules_list()
        return res

    def get_case_modules(self):
        """Return modules for case only"""
        loc_list = {}
        _, res = get_modules_list()
        for module in res:
            if res[module]["config"]["case_task"] == 'case':
                loc_list[module] = res[module]
        return loc_list

    def get_instance_module_core(self, module, type_module, case_id, user_id):
        """Return a list of connectors instances for a module"""
        _, res = get_modules_list()
        if "connector" in res[module]["config"]:
            connector = CommonModel.get_connector_by_name(res[module]["config"]["connector"])
            current_user = User.query.get(user_id)
            instance_list = list()
            for instance in connector.instances:
                if instance.read_only and res[module].get("type") != "receive_from":
                    continue
                if current_user and ConnectorModel.is_instance_visible_to_user(instance, current_user, admin_catalog_access=False):
                    loc_instance = instance.to_json()
                    identifier = CommonModel.get_case_connector_id(instance.id, case_id)
                    loc_instance["identifier"] = identifier.identifier if identifier else ""
                    instance_list.append(loc_instance)
            return instance_list
        return []


    ##############
    # Connectors #
    ##############

    def add_connector(self, cid, request_json, current_user) -> bool:
        new_case_connectors = []
        seen_instance_ids = set()

        for connector in request_json["connectors"]:
            instance = None
            if "id" in connector:
                instance = CommonModel.get_instance(connector["id"])
            elif "name" in connector:
                instance = CommonModel.get_instance_by_name(connector["name"])
            if not instance or not ConnectorModel.is_instance_visible_to_user(
                instance, current_user, admin_catalog_access=False
            ):
                return False
            if (
                instance.id in seen_instance_ids
                or CommonModel.get_case_connectors_both(cid, instance.id)
            ):
                continue

            loc_identfier = connector["identifier"] if "identifier" in connector else ""
            new_case_connectors.append(Case_Connector_Instance(
                case_id=cid,
                instance_id=instance.id,
                identifier=loc_identfier
            ))
            seen_instance_ids.add(instance.id)

        if not new_case_connectors:
            return True

        db.session.add_all(new_case_connectors)
        db.session.commit()
        case = CommonModel.get_case(cid)
        CommonModel.save_history(case.uuid, current_user, "New Connector added")
        CommonModel.update_last_modif(cid)
        return True

    def remove_connector(self, cid, case_instance_id, current_user=None):
        case_instance = Case_Connector_Instance.query.get(case_instance_id)
        if not case_instance or case_instance.case_id != int(cid):
            return False
        case_id = case_instance.case_id
        try:
            db.session.delete(case_instance)
            db.session.commit()
            CommonModel.update_last_modif(case_id)
            if current_user:
                case = CommonModel.get_case(case_id)
                CommonModel.save_history(case.uuid, current_user, "Connector removed")
        except SQLAlchemyError:
            db.session.rollback()
            return False
        except Exception:
            db.session.rollback()
            return False
        return True

    def edit_connector(self, cid, case_instance_id, request_json, current_user=None):
        c = Case_Connector_Instance.query.get(case_instance_id)
        if c and c.case_id == int(cid):
            c.identifier = request_json["identifier"]
            db.session.commit()
            CommonModel.update_last_modif(c.case_id)
            if current_user:
                case = CommonModel.get_case(c.case_id)
                CommonModel.save_history(case.uuid, current_user, "Connector edited")
            return True
        return False

    def _misp_send_remote_change_guard(self, loc_case, case, case_instance, loc_instance, api_key, direction, payload=None):
        """Stop a send when the target MISP event changed since the last sync baseline."""
        if direction != "send" or not case_instance.identifier:
            return None
        if isinstance(payload, dict) and payload.get("force_conflict_resolution"):
            return None

        from ..connectors import connectors_core as ConnectorModel

        schedule = Case_Misp_Sync_Schedule.query.filter_by(
            case_id=int(loc_case.id),
            case_connector_instance_id=int(case_instance.id),
            direction="send"
        ).first()
        last_run_at = schedule.last_run_at if schedule and schedule.last_run_at else case_instance.last_sync
        last_run_at = ConnectorModel.as_utc_datetime(last_run_at)
        if not last_run_at:
            return None

        remote_event, error = ConnectorModel._misp_get_event_pythonified(loc_instance, api_key, case_instance.identifier)
        if error or not remote_event:
            return None
        remote_timestamp = ConnectorModel._misp_read_event_value(remote_event, "timestamp")
        remote_metadata = {
            "id": ConnectorModel._misp_read_event_value(remote_event, "id"),
            "uuid": ConnectorModel._misp_read_event_value(remote_event, "uuid"),
            "info": ConnectorModel._misp_read_event_value(remote_event, "info"),
            "timestamp": str(remote_timestamp) if remote_timestamp is not None else None,
            "timestamp_at": ConnectorModel.format_misp_sync_datetime(ConnectorModel.as_utc_datetime(remote_timestamp)),
            "published": bool(ConnectorModel._misp_read_event_value(remote_event, "published")),
        }

        remote_modified_at = ConnectorModel.as_utc_datetime(remote_timestamp or remote_metadata.get("timestamp_at"))
        if not remote_modified_at:
            return None

        # MISP stores event timestamps at second precision; leave a tiny cushion for the run that wrote the baseline.
        if remote_modified_at <= last_run_at + datetime.timedelta(seconds=2):
            return None

        remote_ref = remote_metadata.get("uuid") or remote_metadata.get("id")
        if ConnectorModel.get_resolved_misp_event_conflict(
            loc_case.id,
            case_instance.id,
            "send",
            remote_ref,
            remote_timestamp
        ):
            return None

        local_last_modif = ConnectorModel.as_utc_datetime(loc_case.last_modif)
        base_snapshot = {
            "last_run_at": ConnectorModel.format_misp_sync_datetime(last_run_at),
            "last_seen_case_modif": ConnectorModel.format_misp_sync_datetime(schedule.last_seen_case_modif) if schedule else None,
            "case_connector_last_sync": ConnectorModel.format_misp_sync_datetime(case_instance.last_sync)
        }
        local_snapshot = {
            "case_id": loc_case.id,
            "case_uuid": case.get("uuid"),
            "case_title": case.get("title"),
            "case_last_modif": ConnectorModel.format_misp_sync_datetime(local_last_modif),
            "changed_since_last_run": bool(local_last_modif and local_last_modif > last_run_at),
            "object_count": len(case.get("objects") or []),
            "standalone_attribute_count": len(case.get("standalone_attributes") or []),
            "objects": case.get("objects") or [],
            "standalone_attributes": case.get("standalone_attributes") or []
        }
        conflict_details = ConnectorModel.build_misp_event_conflict_details(local_snapshot, remote_event)
        local_snapshot["details"] = conflict_details["local"]
        remote_metadata["details"] = conflict_details["remote"]
        if not local_snapshot["details"]:
            ConnectorModel.clear_pending_misp_event_sync_conflict(
                loc_case.id,
                case_instance.id,
                "send",
                case.get("uuid"),
                remote_ref
            )
            return None
        conflict, created = ConnectorModel.upsert_misp_event_sync_conflict(
            loc_case.id,
            case_instance.id,
            "send",
            case.get("uuid"),
            remote_metadata,
            base_snapshot,
            local_snapshot
        )
        return {
            "message": "The MISP event was modified after the last successful sync. Review the pending sync conflict before sending Flowintel changes.",
            "toast_class": "warning-subtle",
            "conflict_id": conflict.id,
            "conflict_created": created
        }

    def _build_case_connector_module_context(self, case_instance_id, loc_case, user):
        """Prepare the common case and connector payload used by case connector modules."""
        # Scheduled and on-change runs must still have their owner's current
        # write permission and case membership before accessing the connector.
        if user.read_only() or not (
            user.is_admin() or (user.is_misp_editor() and CommonModel.get_present_in_case(loc_case.id, user))
        ):
            return None, None, None, {"message": "Action not allowed", "toast_class": "warning-subtle"}

        case_instance = CommonModel.get_case_connectors_by_id(case_instance_id)
        if not case_instance or case_instance.case_id != loc_case.id:
            return None, None, None, {"message": "Connector instance not found"}

        org = CommonModel.get_org(loc_case.owner_org_id)

        tasks = []
        for task in loc_case.tasks:
            loc_task = task.to_json()
            loc_task["status"] = CommonModel.get_status(task.status_id).name
            tasks.append(loc_task)

        case = loc_case.to_json(user)
        case["org_name"] = org.name
        case["org_uuid"] = org.uuid
        case["tasks"] = tasks
        case["status"] = CommonModel.get_status(case["status_id"]).name

        for cluster in case["clusters"]:
            cluster["galaxy"] = Galaxy.query.get(cluster["galaxy_id"]).to_json()

        loc_instance = CommonModel.get_instance(case_instance.instance_id)
        if not loc_instance:
            return None, None, None, {"message": "Connector instance not found"}
        if not CommonModel.can_interact_with_case_connector(loc_instance, user):
            return None, None, None, {"message": "Action not allowed", "toast_class": "warning-subtle"}

        instance = loc_instance.to_json()
        instance["api_key"] = CommonModel.get_case_connector_api_key(loc_instance, user, loc_case.id)
        if not instance["api_key"]:
            return None, None, None, {"message": "No API key configured for this connector"}
        instance["identifier"] = case_instance.identifier

        return case, case_instance, loc_instance, instance

    def _build_case_sync_context(self, case_instance_id, loc_case, user):
        """Prepare the case and connector payload used by MISP sync checks and module runs."""
        case, case_instance, loc_instance, instance = self._build_case_connector_module_context(case_instance_id, loc_case, user)
        if not case:
            return case, case_instance, loc_instance, instance

        case["objects"] = self.get_misp_object_instance(case["id"], instance["id"])
        case["standalone_attributes"] = self.get_standalone_attr_instance(case["id"], instance["id"])

        return case, case_instance, loc_instance, instance

    def ensure_misp_send_conflict(self, case_instance_id, loc_case, user):
        """Create or refresh a pending send-side MISP collision without running a sync."""
        case, case_instance, loc_instance, instance = self._build_case_sync_context(case_instance_id, loc_case, user)
        if not case or loc_instance.read_only:
            return None
        return self._misp_send_remote_change_guard(
            loc_case,
            case,
            case_instance,
            loc_instance,
            instance["api_key"],
            "send"
        )


    def call_module_case(self, module, case_instance_id, loc_case, user, payload=None):
        """Run a module"""
        if payload is not None and not isinstance(payload, dict):
            return {"message": "Invalid MISP sync request"}
        case, case_instance, loc_instance, instance = self._build_case_sync_context(case_instance_id, loc_case, user)
        if not case:
            return instance

        modules, module_configs = get_modules_list()
        if module not in modules:
            return {"message": "Module not found"}
        direction = "receive" if module_configs.get(module, {}).get("type") == "receive_from" else "send"
        if loc_instance.read_only and direction == "send":
            return {"message": ConnectorModel.READ_ONLY_CONNECTOR_MESSAGE, "toast_class": "warning-subtle"}
        automation_log_message = self.misp_sync_automation_log_message(payload)

        remote_change_result = self._misp_send_remote_change_guard(
            loc_case,
            case,
            case_instance,
            loc_instance,
            instance["api_key"],
            direction,
            payload
        )
        if remote_change_result:
            return remote_change_result

        # Include file metadata for MISP export
        case["files"] = [f.to_json() for f in loc_case.files.filter(File.is_listed)]
        for loc_task in case["tasks"]:
            task_obj = CommonModel.get_task(loc_task["id"])
            if task_obj:
                loc_task["files"] = [f.to_json() for f in task_obj.files.filter(File.is_listed)]
                loc_task["subtasks"] = [s.to_json() for s in task_obj.subtasks]
            else:
                loc_task["files"] = []
                loc_task["subtasks"] = []

        # Selective exports keep note variables literal because a reference can
        # pull in deselected fields or content from other tasks and cases.
        selective_case_export = module == "misp_event_partial" or (
            module in {"misp_event", "misp_event_task"}
            and payload
            and {"selected_case_fields", "selected_tasks"} & payload.keys()
        )
        if not selective_case_export:
            try:
                case["notes"] = resolve_variables(case.get("notes", ""), case.get("id"), None, mark=False)
            except Exception:
                pass

            for loc_task in case.get("tasks", []):
                try:
                    # resolve notes list if present (list of dicts from Note.download())
                    notes = loc_task.get("notes") or []
                    for n in notes:
                        if n and isinstance(n, dict) and n.get("note"):
                            try:
                                n["note"] = resolve_variables(n.get("note", ""), case.get("id"), loc_task.get("id"), mark=False)
                            except Exception:
                                pass
                    loc_task["notes"] = notes
                except Exception:
                    continue

        #######
        # RUN #
        #######
        try:
            result = modules[module].handler(instance, case, user, case_model=self, db_session=db, payload=payload)
        except TypeError:
            if module in {"misp_event", "misp_event_partial", "misp_event_task", "misp_object_event"}:
                # Never retry a MISP export with its selection and distribution removed.
                current_app.logger.exception("MISP export module %s failed", module)
                return {"message": "MISP export failed"}
            result = modules[module].handler(instance, case, user, case_model=self, db_session=db)

        # Module returns None for success, or a dict.
        # Dict with "message" key means error.
        # Dict with "identifier" key means update the connector identifier.
        if isinstance(result, dict):
            if "message" in result:
                # Write error log
                try:
                    log_message = result["message"]
                    if automation_log_message:
                        log_message = f"{automation_log_message}: {log_message}"
                    sync_log = Connector_Sync_Log(
                        case_id=case["id"],
                        case_connector_instance_id=case_instance_id,
                        direction=direction,
                        timestamp=datetime.datetime.now(tz=datetime.timezone.utc),
                        status="error",
                        message=log_message,
                        objects_synced=0,
                        objects_failed=0,
                        details=None
                    )
                    db.session.add(sync_log)
                    db.session.commit()
                except Exception:
                    pass
                return result
            if "identifier" in result and case_instance.identifier != result["identifier"]:
                case_instance.identifier = result["identifier"]
                db.session.commit()

        # Write success/partial sync log
        sync_finished_at = datetime.datetime.now(tz=datetime.timezone.utc)
        try:
            synced = result.get("synced_count", 0) if isinstance(result, dict) else 0
            failed = result.get("failed_count", 0) if isinstance(result, dict) else 0
            details = result.get("details", None) if isinstance(result, dict) else None
            if failed == 0:
                status = "success"
            elif synced > 0:
                status = "partial"
            else:
                status = "error"
            sync_log = Connector_Sync_Log(
                case_id=case["id"],
                case_connector_instance_id=case_instance_id,
                direction=direction,
                timestamp=sync_finished_at,
                status=status,
                message=automation_log_message,
                objects_synced=synced,
                objects_failed=failed,
                details=details
            )
            db.session.add(sync_log)
        except Exception:
            pass

        # Record last sync time on successful module execution
        case_instance.last_sync = sync_finished_at
        try:
            ConnectorModel.mark_misp_sync_schedule_run(case["id"], case_instance_id, direction, loc_case.last_modif, sync_finished_at)
        except Exception:
            pass
        db.session.commit()

        CommonModel.save_history(case["uuid"], user, f"Case Module {module} used on instance: {instance['name']}")

    def call_connector_module_case(self, module, case_instance_id, loc_case, user, payload=None):
        """Run a non-MISP case connector module."""
        case, case_instance, loc_instance, instance = self._build_case_connector_module_context(case_instance_id, loc_case, user)
        if not case:
            return instance

        modules, module_configs = get_modules_list()
        if module not in modules:
            return {"message": "Module not found"}
        if loc_instance.read_only and module_configs.get(module, {}).get("type") != "receive_from":
            return {"message": ConnectorModel.READ_ONLY_CONNECTOR_MESSAGE, "toast_class": "warning-subtle"}

        module_cfg = modules[module].introspection() if hasattr(modules[module], 'introspection') else {}
        if module_cfg.get("case_task") != "case":
            return {"message": "Module is not available for cases"}
        if module_cfg.get("connector") == "misp":
            return {"message": "Use the MISP sync route for MISP modules"}

        connector = CommonModel.get_connector(loc_instance.connector_id)
        expected_connector = module_cfg.get("connector")
        if expected_connector and connector and connector.name.lower() != expected_connector.lower():
            return {"message": "Module is not compatible with this connector"}

        try:
            result = modules[module].handler(instance, case, user, case_model=self, db_session=db, payload=payload)
        except TypeError:
            result = modules[module].handler(instance, case, user, case_model=self, db_session=db)

        if isinstance(result, dict):
            if "message" in result:
                return result
            if "identifier" in result and case_instance.identifier != result["identifier"]:
                case_instance.identifier = result["identifier"]
                db.session.commit()

        case_instance.last_sync = datetime.datetime.now(tz=datetime.timezone.utc)
        db.session.commit()
        CommonModel.save_history(case["uuid"], user, f"Case connector module {module} used on instance: {instance['name']}")

    def trigger_misp_send_on_change(self, cid, fallback_user=None):
        """Run enabled MISP send schedules that are configured for case changes."""
        case = CommonModel.get_case(cid)
        if not case:
            return {"ran": 0, "failed": 0, "connectors": [], "failed_connectors": []}

        schedules = Case_Misp_Sync_Schedule.query.filter_by(
            case_id=int(cid),
            direction="send",
            enabled=True,
            on_change=True
        ).all()
        ran = 0
        failed = 0
        connectors = []
        failed_connectors = []
        for schedule in schedules:
            case_connector = CommonModel.get_case_connectors_by_id(schedule.case_connector_instance_id)
            connector_instance = CommonModel.get_instance(case_connector.instance_id) if case_connector else None
            connector_name = connector_instance.name if connector_instance else f"#{schedule.case_connector_instance_id}"
            user = User.query.get(schedule.created_by_id) if schedule.created_by_id else fallback_user
            if not user:
                failed += 1
                failed_connectors.append(connector_name)
                flowintel_log("warning", 400, "MISP on-change sync skipped: no schedule owner", CaseId=cid, ScheduleId=schedule.id)
                continue

            payload = dict(schedule.payload or {})
            module_name = schedule.module_name or "misp_object_event"
            payload["module"] = module_name
            payload["case_task_instance_id"] = schedule.case_connector_instance_id
            payload["automation_trigger"] = "case_change"

            try:
                res = self.call_module_case(module_name, schedule.case_connector_instance_id, case, user, payload=payload)
                if res:
                    failed += 1
                    failed_connectors.append(connector_name)
                    flowintel_log(
                        "warning",
                        400,
                        f"MISP on-change sync failed: {res.get('message', 'unknown error')}",
                        User=user.email,
                        CaseId=cid,
                        ConnectorInstanceId=schedule.case_connector_instance_id,
                        ScheduleId=schedule.id
                    )
                else:
                    ran += 1
                    connectors.append(connector_name)
            except Exception as e:
                failed += 1
                failed_connectors.append(connector_name)
                flowintel_log(
                    "error",
                    500,
                    f"MISP on-change sync raised an exception: {e}",
                    User=getattr(user, "email", None),
                    CaseId=cid,
                    ConnectorInstanceId=schedule.case_connector_instance_id,
                    ScheduleId=schedule.id
                )
        return {
            "ran": ran,
            "failed": failed,
            "connectors": connectors,
            "failed_connectors": failed_connectors
        }

    def misp_sync_automation_log_message(self, payload):
        if not isinstance(payload, dict):
            return None
        trigger = payload.get("automation_trigger")
        if trigger == "case_change":
            return "Auto sync: case change"
        if trigger == "scheduled":
            return "Auto sync: scheduled"
        if trigger:
            return f"Auto sync: {str(trigger).replace('_', ' ')}"
        return None

    def with_misp_automation_message(self, response, sync_result):
        response = dict(response or {})
        sync_result = sync_result or {}
        connector_names = list(dict.fromkeys(sync_result.get("connectors") or []))
        failed_connector_names = list(dict.fromkeys(sync_result.get("failed_connectors") or []))
        details = []
        if connector_names:
            details.append("MISP automation synchronized via " + ", ".join(connector_names))
        if failed_connector_names:
            details.append("MISP automation failed via " + ", ".join(failed_connector_names))
        if details:
            response["message"] = f"{response.get('message', 'Updated')}. " + ". ".join(details)
            response["not_hide"] = True
            if failed_connector_names and not connector_names:
                response["toast_class"] = "warning-subtle"
        return response

    ###############
    # MISP Object #
    ###############
 
    def check_task_link_permissions(self, task_ids, current_user):
        """Authorize every task whose MISP links will change before any writes."""
        for task in Task.query.filter(Task.id.in_(task_ids)).all():
            if TaskModel.is_task_restricted(task) and (
                current_user is None or not TaskModel.can_edit_requested_task(current_user)
            ):
                raise PermissionError("Task in restricted status can only be modified by Admin, Case Admin or Queue Admin")

    def get_misp_link_task_ids(self, cid, task_ids, current_user):
        """Resolve same-case creation links and authorize them before creating an entity."""
        valid_task_ids = set()
        if isinstance(task_ids, list):
            for tid in task_ids:
                try:
                    tid_int = int(tid)
                except (TypeError, ValueError, OverflowError):
                    continue
                task = Task.query.get(tid_int)
                if task and int(task.case_id) == int(cid):
                    valid_task_ids.add(tid_int)
        self.check_task_link_permissions(valid_task_ids, current_user)
        return valid_task_ids

    def create_misp_object(self, cid, request_json, current_user):
        """Create a new misp object"""
        valid_task_ids = self.get_misp_link_task_ids(cid, request_json.get('task_ids', []), current_user)
        case_misp_object = Case_Misp_Object(
            case_id=cid,
            template_uuid=request_json["object-template"]["uuid"],
            name=request_json["object-template"]["name"],
            creation_date = datetime.datetime.now(tz=datetime.timezone.utc),
            last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
        )
        db.session.add(case_misp_object)
        db.session.commit()

        self.add_attributes_object(cid, case_misp_object.id, request_json)

        # If task ids were provided on creation, link them to the new object
        try:
            if valid_task_ids:
                for tid in valid_task_ids:
                    link = Task_Misp_Object(task_id=tid, misp_object_id=case_misp_object.id)
                    db.session.add(link)
                if valid_task_ids:
                    db.session.commit()
        except Exception as e:
            db.session.rollback()
            flowintel_log('warning', 500, f"Error linking tasks to MISP object: {e}", User=current_user.email, CaseId=cid)

        case = CommonModel.get_case(cid)
        CommonModel.save_history(case.uuid, current_user, f"New MISP-Object created")
        CommonModel.update_last_modif(cid)
        return case_misp_object

    def get_misp_object_by_case(self, cid):
        return Case_Misp_Object.query.filter_by(case_id=cid).all()

    def get_misp_object(self, oid):
        """Get a misp object by id"""
        return Case_Misp_Object.query.get(oid)

    def get_misp_object_references_from_object(self, cid, oid):
        return Case_Misp_Object_Reference.query.filter_by(
            case_id=int(cid),
            source_object_id=int(oid),
            source_attribute_id=None,
        ).all()

    def get_misp_object_references_to_object(self, cid, oid):
        return Case_Misp_Object_Reference.query.filter_by(
            case_id=int(cid),
            referenced_object_id=int(oid),
            referenced_attribute_id=None,
        ).all()

    def get_misp_references_from_attribute(self, cid, aid):
        return Case_Misp_Object_Reference.query.filter_by(
            case_id=int(cid),
            source_object_id=None,
            source_attribute_id=int(aid),
        ).all()

    def get_misp_references_to_attribute(self, cid, aid):
        return Case_Misp_Object_Reference.query.filter_by(
            case_id=int(cid),
            referenced_object_id=None,
            referenced_attribute_id=int(aid),
        ).all()

    def _normalize_misp_reference_entity(self, entity_type, entity_id):
        entity_type = str(entity_type or "").strip().lower()
        if entity_type in ("object", "misp_object"):
            entity_type = "object"
        elif entity_type in ("attribute", "misp_attribute"):
            entity_type = "attribute"
        else:
            return None, None, {"message": "Reference endpoint type must be object or attribute", "toast_class": "warning-subtle"}, 400
        try:
            return entity_type, int(entity_id), None, None
        except Exception:
            return None, None, {"message": "Reference endpoint id must be an integer", "toast_class": "warning-subtle"}, 400

    def _get_misp_reference_entity(self, cid, entity_type, entity_id, label):
        if entity_type == "object":
            entity = self.get_misp_object(entity_id)
            if not entity or int(entity.case_id) != int(cid):
                return None, {"message": f"{label} object not found in this case", "toast_class": "warning-subtle"}, 404
            return entity, None, None

        entity = self.get_misp_attribute(entity_id)
        if not entity:
            return None, {"message": f"{label} attribute not found in this case", "toast_class": "warning-subtle"}, 404
        if entity.case_id:
            entity_case_id = entity.case_id
        elif entity.case_misp_object_id:
            parent = self.get_misp_object(entity.case_misp_object_id)
            entity_case_id = parent.case_id if parent else None
        else:
            entity_case_id = None
        if int(entity_case_id or 0) != int(cid):
            return None, {"message": f"{label} attribute not found in this case", "toast_class": "warning-subtle"}, 404
        return entity, None, None

    def _touch_misp_reference_entity(self, entity_type, entity):
        if entity_type == "object":
            entity.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
        elif entity_type == "attribute":
            entity.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
            if entity.case_misp_object_id:
                parent = self.get_misp_object(entity.case_misp_object_id)
                if parent:
                    parent.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)

    def create_misp_entity_reference(
        self,
        cid,
        source_type,
        source_id,
        referenced_type,
        referenced_id,
        relationship_type,
        current_user=None,
        comment="",
        validate_relationship=True,
        record_history=True,
    ):
        """Create or update a relationship between Flowintel MISP objects/attributes."""
        try:
            cid = int(cid)
        except Exception:
            return {"message": "Case id must be an integer", "toast_class": "warning-subtle"}, 400

        source_type, source_id, error, status = self._normalize_misp_reference_entity(source_type, source_id)
        if error:
            return error, status
        referenced_type, referenced_id, error, status = self._normalize_misp_reference_entity(referenced_type, referenced_id)
        if error:
            return error, status

        relationship_type = str(relationship_type or "").strip()
        comment = str(comment or "").strip()
        if not relationship_type:
            return {"message": "Relationship type is required", "toast_class": "warning-subtle"}, 400
        if source_type == referenced_type and source_id == referenced_id:
            return {"message": "An entity cannot reference itself", "toast_class": "warning-subtle"}, 400
        if validate_relationship and relationship_type not in get_object_relationship_names():
            return {"message": "Unknown MISP object relationship type", "toast_class": "warning-subtle"}, 400

        source_entity, error, status = self._get_misp_reference_entity(cid, source_type, source_id, "Source")
        if error:
            return error, status
        referenced_entity, error, status = self._get_misp_reference_entity(cid, referenced_type, referenced_id, "Referenced")
        if error:
            return error, status

        source_object_id = source_id if source_type == "object" else None
        source_attribute_id = source_id if source_type == "attribute" else None
        referenced_object_id = referenced_id if referenced_type == "object" else None
        referenced_attribute_id = referenced_id if referenced_type == "attribute" else None

        existing = Case_Misp_Object_Reference.query.filter_by(
            case_id=cid,
            source_object_id=source_object_id,
            source_attribute_id=source_attribute_id,
            referenced_object_id=referenced_object_id,
            referenced_attribute_id=referenced_attribute_id,
            relationship_type=relationship_type
        ).first()
        if existing:
            if existing.comment != comment:
                existing.comment = comment
                existing.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
                self._touch_misp_reference_entity(source_type, source_entity)
                db.session.commit()
                CommonModel.update_last_modif(cid)
            return {
                "message": "MISP relationship already exists",
                "toast_class": "info-subtle",
                "reference": existing.to_json()
            }, 200

        reference = Case_Misp_Object_Reference(
            case_id=cid,
            source_object_id=source_object_id,
            source_attribute_id=source_attribute_id,
            referenced_object_id=referenced_object_id,
            referenced_attribute_id=referenced_attribute_id,
            relationship_type=relationship_type,
            comment=comment,
            creation_date=datetime.datetime.now(tz=datetime.timezone.utc),
            last_modif=datetime.datetime.now(tz=datetime.timezone.utc)
        )
        db.session.add(reference)
        self._touch_misp_reference_entity(source_type, source_entity)
        db.session.commit()
        CommonModel.update_last_modif(cid)
        if current_user and record_history:
            case = CommonModel.get_case(cid)
            CommonModel.save_history(case.uuid, current_user, "MISP relationship created")
        return {
            "message": "MISP relationship created",
            "toast_class": "success-subtle",
            "reference": reference.to_json()
        }, 201

    def create_misp_object_reference(
        self,
        cid,
        source_object_id,
        referenced_object_id,
        relationship_type,
        current_user=None,
        comment="",
        validate_relationship=True,
        record_history=True,
        referenced_type="object",
    ):
        """Create/update a relationship sourced from a case MISP object."""
        return self.create_misp_entity_reference(
            cid,
            "object",
            source_object_id,
            referenced_type,
            referenced_object_id,
            relationship_type,
            current_user=current_user,
            comment=comment,
            validate_relationship=validate_relationship,
            record_history=record_history,
        )

    def delete_misp_object_reference(self, cid, reference_id, current_user=None):
        try:
            cid = int(cid)
            reference_id = int(reference_id)
        except Exception:
            return {"message": "Reference id must be an integer", "toast_class": "warning-subtle"}, 400

        reference = Case_Misp_Object_Reference.query.filter_by(
            id=reference_id,
            case_id=cid
        ).first()
        if not reference:
            return {"message": "MISP relationship not found", "toast_class": "warning-subtle"}, 404

        source_object_id = reference.source_object_id
        source_attribute_id = reference.source_attribute_id
        db.session.delete(reference)
        db.session.commit()

        source_object = self.get_misp_object(source_object_id) if source_object_id else None
        source_attribute = self.get_misp_attribute(source_attribute_id) if source_attribute_id else None
        if source_object:
            self._touch_misp_reference_entity("object", source_object)
        if source_attribute:
            self._touch_misp_reference_entity("attribute", source_attribute)
        if source_object or source_attribute:
            db.session.commit()

        CommonModel.update_last_modif(cid)
        if current_user:
            case = CommonModel.get_case(cid)
            CommonModel.save_history(case.uuid, current_user, "MISP relationship deleted")
        return {"message": "MISP relationship deleted", "toast_class": "success-subtle"}, 200

    def import_misp_object_references_from_event(
        self,
        cid,
        instance_id,
        event_objects,
        current_user=None,
        object_uuid_list=None,
        standalone_attr_uuid_list=None,
    ):
        """Store MISP ObjectReference rows for imported/synced event objects."""
        remote_to_local_id = {}
        remote_attr_to_local_id = {}

        for local_object_id, sync_info in (object_uuid_list or {}).items():
            remote_object_uuid = sync_info.get("uuid")
            if remote_object_uuid:
                remote_to_local_id[remote_object_uuid] = int(local_object_id)
            for attribute in sync_info.get("attributes", []) or []:
                remote_attribute_uuid = attribute.get("uuid")
                local_attribute_id = attribute.get("attribute_id")
                if remote_attribute_uuid and local_attribute_id:
                    remote_attr_to_local_id[remote_attribute_uuid] = int(local_attribute_id)

        for attribute in standalone_attr_uuid_list or []:
            remote_attribute_uuid = attribute.get("uuid")
            local_attribute_id = attribute.get("attribute_id")
            if remote_attribute_uuid and local_attribute_id:
                remote_attr_to_local_id[remote_attribute_uuid] = int(local_attribute_id)

        if instance_id:
            remote_to_local_id.update({
                row.object_instance_uuid: row.misp_object_id
                for row in Misp_Object_Instance_Uuid.query.filter_by(
                    case_id=int(cid),
                    instance_id=int(instance_id)
                ).all()
                if row.object_instance_uuid
            })
            remote_attr_to_local_id.update({
                row.attribute_instance_uuid: row.misp_attribute_id
                for row in Misp_Attribute_Instance_Uuid.query.filter_by(
                    case_id=int(cid),
                    instance_id=int(instance_id)
                ).all()
                if row.attribute_instance_uuid
            })
        created = 0
        updated = 0
        for event_object in event_objects or []:
            source_id = remote_to_local_id.get(getattr(event_object, "uuid", None))
            if not source_id:
                continue
            for object_reference in getattr(event_object, "ObjectReference", []) or []:
                referenced_uuid = getattr(object_reference, "referenced_uuid", None)
                relationship_type = getattr(object_reference, "relationship_type", None)
                if not referenced_uuid or not relationship_type:
                    continue
                referenced_id = remote_to_local_id.get(referenced_uuid)
                referenced_type = "object"
                if not referenced_id:
                    referenced_id = remote_attr_to_local_id.get(referenced_uuid)
                    referenced_type = "attribute"
                if not referenced_id:
                    continue
                result, status = self.create_misp_object_reference(
                    cid,
                    source_id,
                    referenced_id,
                    relationship_type,
                    current_user=current_user,
                    comment=getattr(object_reference, "comment", "") or "",
                    validate_relationship=False,
                    record_history=False,
                    referenced_type=referenced_type,
                )
                if status == 201:
                    created += 1
                elif status == 200 and result.get("reference"):
                    updated += 1

        if created or updated:
            CommonModel.update_last_modif(cid)
        return {"created": created, "updated": updated}

    def get_misp_attribute(self, aid):
        """Get a misp attribute by id"""
        return Misp_Attribute.query.get(aid)
    
    def get_misp_attribute_by_value(self, value: str) -> list:
        """Get a list of misp attribute by value"""
        return Misp_Attribute.query.filter_by(value=value).all()


    def delete_object(self, cid, oid, current_user):
        """Delete a misp object"""
        misp_object = self.get_misp_object(oid)
        if int(cid) == misp_object.case_id:
            self.check_task_link_permissions(
                [link.task_id for link in Task_Misp_Object.query.filter_by(misp_object_id=oid).all()], current_user
            )
            # Remove any timeline events (and their links) that reference this object
            event_list = Case_Timeline_Event.query.filter_by(case_id=cid, misp_object_id=oid).all()
            if event_list:
                event_ids = [e.id for e in event_list]
                # Delete links pointing to these events
                Case_Timeline_Event_Link.query.filter(
                    or_(Case_Timeline_Event_Link.source_event_id.in_(event_ids), Case_Timeline_Event_Link.target_event_id.in_(event_ids))
                ).delete(synchronize_session=False)
                # Delete the events themselves
                Case_Timeline_Event.query.filter(Case_Timeline_Event.id.in_(event_ids)).delete(synchronize_session=False)
                db.session.commit()
            # Delete attributes of the object
            for attribute in misp_object.attributes:
                misp_attrs = Misp_Attribute_Instance_Uuid.query.filter_by(misp_attribute_id=attribute.id, case_id=cid).all()
                for m_a in misp_attrs:
                    db.session.delete(m_a)
                Case_Misp_Object_Reference.query.filter(
                    or_(
                        Case_Misp_Object_Reference.source_attribute_id == attribute.id,
                        Case_Misp_Object_Reference.referenced_attribute_id == attribute.id
                    )
                ).delete(synchronize_session=False)
                db.session.delete(attribute)
            
            # Delete Misp_Object_Instance_Uuid
            misp_objs = Misp_Object_Instance_Uuid.query.filter_by(misp_object_id=oid, case_id=cid).all()
            for m_o in misp_objs:
                db.session.delete(m_o)

            Case_Misp_Object_Reference.query.filter(
                or_(
                    Case_Misp_Object_Reference.source_object_id == oid,
                    Case_Misp_Object_Reference.referenced_object_id == oid
                )
            ).delete(synchronize_session=False)

            task_object = Task_Misp_Object.query.filter_by(misp_object_id=oid).all()
            for t_o in task_object:
                db.session.delete(t_o)
            

            db.session.delete(misp_object)
            db.session.commit()

            case = CommonModel.get_case(int(cid))
            CommonModel.save_history(case.uuid, current_user, f"MISP-Object deleted")
            CommonModel.update_last_modif(cid)
            return True
        return False

    def add_attributes_object(self, cid, oid, request_json, current_user=None):
        misp_object = self.get_misp_object(oid)
        if int(cid) == misp_object.case_id:
            for attribute in request_json["attributes"]:
                first_seen = None
                last_seen = None
                ids_flag = False
                disable_correlation = False
                if "first_seen" in attribute and attribute["first_seen"]:
                    val = attribute["first_seen"]
                    if isinstance(val, datetime.datetime):
                        first_seen = val
                    else:
                        first_seen = self.parse_date(val)
                if "last_seen" in attribute and attribute["last_seen"]:
                    val = attribute["last_seen"]
                    if isinstance(val, datetime.datetime):
                        last_seen = val
                    else:
                        last_seen = self.parse_date(val)

                if "ids_flag" in attribute and attribute["ids_flag"] and (attribute["ids_flag"] == 'true' or attribute["ids_flag"] is True):
                    ids_flag = True

                if "disable_correlation" in attribute and attribute["disable_correlation"] and (attribute["disable_correlation"] == 'true' or attribute["disable_correlation"] is True):
                    disable_correlation = True

                attr = Misp_Attribute(
                    case_misp_object_id=misp_object.id,
                    value=attribute["value"],
                    type=attribute["type"],
                    object_relation=attribute["object_relation"],
                    first_seen=first_seen,
                    last_seen=last_seen,
                    comment=attribute.get("comment", ""),
                    ids_flag=ids_flag,
                    disable_correlation=disable_correlation,
                    creation_date = datetime.datetime.now(tz=datetime.timezone.utc),
                    last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
                )
                db.session.add(attr)
                db.session.commit()
            
            misp_object.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
            db.session.commit()
            CommonModel.update_last_modif(cid)
            if current_user:
                case = CommonModel.get_case(cid)
                CommonModel.save_history(case.uuid, current_user, f"Attributes added to MISP object {oid}")
            return True
        return False

    def edit_attr(self, case_id, object_id, attr_id, request_json, current_user=None):
        misp_object = self.get_misp_object(object_id)
        if int(case_id) == misp_object.case_id:
            attribute = self.get_misp_attribute(attr_id)
            if attribute.case_misp_object_id == int(object_id):
                first_seen = None
                last_seen = None
                ids_flag = False
                disable_correlation = False
                if request_json["first_seen"]:
                    val = request_json["first_seen"]
                    if isinstance(val, datetime.datetime):
                        first_seen = val
                    else:
                        first_seen = self.parse_date(val)
                if request_json["last_seen"]:
                    val = request_json["last_seen"]
                    if isinstance(val, datetime.datetime):
                        last_seen = val
                    else:
                        last_seen = self.parse_date(val)

                if request_json["ids_flag"] and (request_json["ids_flag"] == 'true' or request_json["ids_flag"] == True):
                    ids_flag = True

                if request_json["disable_correlation"] and (request_json["disable_correlation"] == 'true' or request_json["disable_correlation"] == True):
                    disable_correlation = True

                attribute.value = request_json["value"]
                attribute.type = request_json["type"]
                attribute.object_relation = request_json["object_relation"]
                attribute.first_seen=first_seen
                attribute.last_seen=last_seen
                attribute.comment=request_json["comment"]
                attribute.ids_flag=ids_flag
                attribute.disable_correlation=disable_correlation
                attribute.last_modif=datetime.datetime.now(tz=datetime.timezone.utc)
                db.session.commit()

                misp_object.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
                db.session.commit()
                CommonModel.update_last_modif(case_id)
                if current_user:
                    case = CommonModel.get_case(case_id)
                    CommonModel.save_history(case.uuid, current_user, f"MISP object attribute {attr_id} edited")
                return {"message": "Attribute updated", "toast_class": "success-subtle"}, 200
            return {"message": "Attribute not found in this object", "toast_class": "warning-subtle"}, 404
        return {"message": "Object not found in this case", "toast_class": "warning-subtle"}, 404


    def delete_attribute(self, case_id, object_id, attr_id, current_user=None):
        misp_object = self.get_misp_object(object_id)
        if int(case_id) == misp_object.case_id:
            attribute = self.get_misp_attribute(attr_id)
            if attribute.case_misp_object_id == int(object_id):
                Case_Misp_Object_Reference.query.filter(
                    or_(
                        Case_Misp_Object_Reference.source_attribute_id == attribute.id,
                        Case_Misp_Object_Reference.referenced_attribute_id == attribute.id
                    )
                ).delete(synchronize_session=False)
                db.session.delete(attribute)
                db.session.commit()
                misp_object.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
                db.session.commit()
                CommonModel.update_last_modif(case_id)
                if current_user:
                    case = CommonModel.get_case(case_id)
                    CommonModel.save_history(case.uuid, current_user, f"MISP object attribute {attr_id} deleted")
                return {"message": "Attribute deleted", "toast_class": "success-subtle"}, 200
            return {"message": "Attribute not found in this object", "toast_class": "warning-subtle"}, 404
        return {"message": "Object not found in this case", "toast_class": "warning-subtle"}, 404
    

    def _get_misp_attribute_case_id(self, attribute):
        """Resolve object ownership before consulting the standalone case column."""
        if attribute is None:
            return None
        if attribute.case_misp_object_id is not None:
            parent = self.get_misp_object(attribute.case_misp_object_id)
            return parent.case_id if parent else None
        return attribute.case_id

    def check_correlation_attr(self, case_id, attribute: Misp_Attribute, user=None) -> list:
        """Return visible matching case IDs for an attribute in the visible source case."""
        if user is None or not user.is_authenticated:
            return []
        case = CommonModel.get_case(case_id)
        if not CommonModel.can_view_case(case, user):
            return []
        if self._get_misp_attribute_case_id(attribute) != case.id or attribute.disable_correlation:
            return []

        case_ids = []
        for match in Misp_Attribute.query.filter_by(value=attribute.value).all():
            cid = self._get_misp_attribute_case_id(match)
            if cid and cid != case.id and cid not in case_ids:
                case_ids.append(cid)
        cases = Case.query.filter(Case.id.in_(case_ids)).all()
        visible_ids = {match.id for match in CommonModel.check_user_in_private_cases(cases, user)}
        return [cid for cid in case_ids if cid in visible_ids]

    ################################
    # Standalone MISP Attributes   #
    ################################

    def create_standalone_attribute(self, cid, data, current_user):
        """Create a standalone MISP attribute (not inside any object)"""
        valid_task_ids = self.get_misp_link_task_ids(cid, data.get('task_ids', []), current_user)
        first_seen = None
        last_seen = None
        ids_flag = False
        disable_correlation = False

        if data.get("first_seen"):
            val = data["first_seen"]
            if isinstance(val, datetime.datetime):
                first_seen = val
            else:
                first_seen = self.parse_date(val)
        if data.get("last_seen"):
            val = data["last_seen"]
            if isinstance(val, datetime.datetime):
                last_seen = val
            else:
                last_seen = self.parse_date(val)
        if data.get("ids_flag") and (data["ids_flag"] == 'true' or data["ids_flag"] is True):
            ids_flag = True
        if data.get("disable_correlation") and (data["disable_correlation"] == 'true' or data["disable_correlation"] is True):
            disable_correlation = True

        attr = Misp_Attribute(
            case_misp_object_id=None,
            case_id=cid,
            value=data["value"],
            type=data["type"],
            object_relation="",
            first_seen=first_seen,
            last_seen=last_seen,
            comment=data.get("comment", ""),
            ids_flag=ids_flag,
            disable_correlation=disable_correlation,
            creation_date=datetime.datetime.now(tz=datetime.timezone.utc),
            last_modif=datetime.datetime.now(tz=datetime.timezone.utc)
        )
        db.session.add(attr)
        db.session.commit()

        # If task ids were provided on creation, link them to the new standalone attribute
        try:
            if valid_task_ids:
                for tid in valid_task_ids:
                    link = Task_Misp_Attribute(task_id=tid, misp_attribute_id=attr.id)
                    db.session.add(link)
                if valid_task_ids:
                    db.session.commit()
        except Exception as e:
            db.session.rollback()
            flowintel_log('warning', 500, f"Error linking tasks to standalone MISP attribute: {e}", User=current_user.email, CaseId=cid)

        case = CommonModel.get_case(cid)
        CommonModel.save_history(case.uuid, current_user, "Standalone MISP attribute created")
        CommonModel.update_last_modif(cid)
        return attr

    def get_standalone_attributes_by_case(self, cid):
        """Get all standalone MISP attributes for a case"""
        return Misp_Attribute.query.filter_by(case_id=cid, case_misp_object_id=None).all()

    def edit_standalone_attr(self, cid, aid, data, current_user=None):
        """Edit a standalone MISP attribute"""
        attr = Misp_Attribute.query.filter_by(id=aid, case_id=cid, case_misp_object_id=None).first()
        if not attr:
            return {"message": "Attribute not found", "toast_class": "warning-subtle"}, 404

        first_seen = None
        last_seen = None
        ids_flag = False
        disable_correlation = False

        if data.get("first_seen"):
            val = data["first_seen"]
            if isinstance(val, datetime.datetime):
                first_seen = val
            else:
                first_seen = self.parse_date(val)
        if data.get("last_seen"):
            val = data["last_seen"]
            if isinstance(val, datetime.datetime):
                last_seen = val
            else:
                last_seen = self.parse_date(val)
        if data.get("ids_flag") and (data["ids_flag"] == 'true' or data["ids_flag"] is True):
            ids_flag = True
        if data.get("disable_correlation") and (data["disable_correlation"] == 'true' or data["disable_correlation"] is True):
            disable_correlation = True

        attr.value = data["value"]
        attr.type = data["type"]
        attr.first_seen = first_seen
        attr.last_seen = last_seen
        attr.comment = data.get("comment", "")
        attr.ids_flag = ids_flag
        attr.disable_correlation = disable_correlation
        attr.last_modif = datetime.datetime.now(tz=datetime.timezone.utc)
        db.session.commit()
        CommonModel.update_last_modif(cid)
        if current_user:
            case = CommonModel.get_case(cid)
            CommonModel.save_history(case.uuid, current_user, f"Standalone MISP attribute {aid} edited")
        return {"message": "Attribute updated", "toast_class": "success-subtle"}, 200

    def delete_standalone_attr(self, cid, aid, current_user=None):
        """Delete a standalone MISP attribute"""
        attr = Misp_Attribute.query.filter_by(id=aid, case_id=cid, case_misp_object_id=None).first()
        if not attr:
            return {"message": "Attribute not found", "toast_class": "warning-subtle"}, 404

        try:
            self.check_task_link_permissions(
                [link.task_id for link in Task_Misp_Attribute.query.filter_by(misp_attribute_id=attr.id).all()], current_user
            )
        except PermissionError as error:
            return {"message": str(error), "toast_class": "warning-subtle"}, 403
        
        misp_attrs = Misp_Attribute_Instance_Uuid.query.filter_by(misp_attribute_id=attr.id, case_id=cid).all()
        for m_a in misp_attrs:
            db.session.delete(m_a)

        task_misp_attrs = Task_Misp_Attribute.query.filter_by(misp_attribute_id=attr.id).all()
        for t_a in task_misp_attrs:
            db.session.delete(t_a)

        Case_Misp_Object_Reference.query.filter(
            or_(
                Case_Misp_Object_Reference.source_attribute_id == attr.id,
                Case_Misp_Object_Reference.referenced_attribute_id == attr.id
            )
        ).delete(synchronize_session=False)

        db.session.delete(attr)
        db.session.commit()
        CommonModel.update_last_modif(cid)
        if current_user:
            case = CommonModel.get_case(cid)
            CommonModel.save_history(case.uuid, current_user, f"Standalone MISP attribute {aid} deleted")
        return {"message": "Attribute deleted", "toast_class": "success-subtle"}, 200

    def set_standalone_attribute_tasks(self, cid, aid, task_ids, current_user):
        """Assign tasks to a standalone MISP attribute (replace current assignments)."""
        misp_attr = Misp_Attribute.query.filter_by(id=aid, case_id=cid, case_misp_object_id=None).first()
        if not misp_attr:
            return {"message": "Standalone attribute not found in this case", "toast_class": "warning-subtle"}, 404

        if not isinstance(task_ids, list):
            return {"message": "task_ids must be a list", "toast_class": "warning-subtle"}, 400

        valid_new_ids = set()
        for tid in task_ids:
            try:
                tid_int = int(tid)
            except Exception:
                continue
            task = Task.query.get(tid_int)
            if task and int(task.case_id) == int(cid):
                valid_new_ids.add(tid_int)

        existing_links = Task_Misp_Attribute.query.filter_by(misp_attribute_id=aid).all()
        existing_ids = {link.task_id for link in existing_links}

        to_add = valid_new_ids - existing_ids
        to_remove = existing_ids - valid_new_ids

        try:
            self.check_task_link_permissions(to_add | to_remove, current_user)
        except PermissionError as error:
            return {"message": str(error), "toast_class": "warning-subtle"}, 403

        try:
            for tid in to_add:
                db.session.add(Task_Misp_Attribute(task_id=tid, misp_attribute_id=aid))
            if to_remove:
                Task_Misp_Attribute.query.filter(
                    Task_Misp_Attribute.misp_attribute_id == aid,
                    Task_Misp_Attribute.task_id.in_(list(to_remove))
                ).delete(synchronize_session=False)
            db.session.commit()

            case = CommonModel.get_case(cid)
            CommonModel.save_history(case.uuid, current_user, f"Updated tasks for standalone MISP attribute {misp_attr.id}")
            CommonModel.update_last_modif(cid)
            return {"message": "Tasks updated", "toast_class": "success-subtle"}, 200
        except Exception:
            db.session.rollback()
            return {"message": "Error updating tasks", "toast_class": "danger-subtle"}, 500

    def get_standalone_attr_instance(self, case_id, instance_id):
        """Get standalone attrs with their remote UUIDs for a specific MISP instance"""
        attrs = Misp_Attribute.query.filter_by(case_id=case_id, case_misp_object_id=None).all()
        result = []
        for attr in attrs:
            loc_attr = attr.to_json()
            loc_attr["uuid"] = ""
            loc_attr_uuid = self.get_misp_attribute_instance_uuid(attr.id, instance_id, case_id)
            if loc_attr_uuid:
                loc_attr["uuid"] = loc_attr_uuid.attribute_instance_uuid
            result.append(loc_attr)
        return result

    def result_standalone_attr_module(self, attr_uuid_list, instance_id, case_id):
        """Save UUID of standalone attributes for a MISP instance"""
        for attr in attr_uuid_list:
            loc_attr_uuid = self.get_exact_misp_attribute_instance_uuid(attr["attribute_id"], instance_id, case_id)
            if loc_attr_uuid:
                loc_attr_uuid.attribute_instance_uuid = attr["uuid"]
                db.session.commit()
            else:
                a = Misp_Attribute_Instance_Uuid(
                    instance_id=instance_id,
                    misp_attribute_id=attr["attribute_id"],
                    attribute_instance_uuid=attr["uuid"],
                    case_id=case_id
                )
                db.session.add(a)
                db.session.commit()

    def get_case_misp_object_by_case_id(self, case_id):
        return Case_Misp_Object.query.filter_by(case_id=case_id).all()

    def get_misp_object_instance_uuid(self, object_id, instance_id, case_id):
        loc_instance = CommonModel.get_instance(instance_id)
        mobjects = Misp_Object_Instance_Uuid.query.filter_by(misp_object_id=object_id, case_id=case_id).all()
        for obj in mobjects:
            if obj.instance_id == instance_id:
                return obj
            else:
                loc_instance_obj = CommonModel.get_instance(obj.instance_id)
                if loc_instance and loc_instance_obj and loc_instance.url == loc_instance_obj.url:
                    return obj
        return None

    def get_exact_misp_object_instance_uuid(self, object_id, instance_id, case_id):
        return Misp_Object_Instance_Uuid.query.filter_by(
            misp_object_id=object_id,
            instance_id=instance_id,
            case_id=case_id
        ).first()

    def get_misp_attribute_instance_uuid(self, attr_id, instance_id, case_id):
        loc_instance = CommonModel.get_instance(instance_id)
        mattributes = Misp_Attribute_Instance_Uuid.query.filter_by(misp_attribute_id=attr_id, case_id=case_id).all()
        for attr in mattributes:
            if attr.instance_id == instance_id:
                return attr
            else:
                loc_instance_obj = CommonModel.get_instance(attr.instance_id)
                if loc_instance and loc_instance_obj and loc_instance.url == loc_instance_obj.url:
                    return attr
        return None

    def get_exact_misp_attribute_instance_uuid(self, attr_id, instance_id, case_id):
        return Misp_Attribute_Instance_Uuid.query.filter_by(
            misp_attribute_id=attr_id,
            instance_id=instance_id,
            case_id=case_id
        ).first()
    
    def get_misp_object_instance_by_instance_uuid(self, object_uuid, instance_id, case_id):
        loc_instance = CommonModel.get_instance(instance_id)
        mobjects = Misp_Object_Instance_Uuid.query.filter_by(object_instance_uuid=object_uuid, case_id=case_id).all()
        for obj in mobjects:
            if obj.instance_id == instance_id:
                return obj
            else:
                loc_instance_obj = CommonModel.get_instance(obj.instance_id)
                if loc_instance and loc_instance_obj and loc_instance.url == loc_instance_obj.url:
                    return obj
        return None
    
    def get_misp_attribute_instance_by_instance_uuid(self, attribute_uuid, instance_id, case_id):
        loc_instance = CommonModel.get_instance(instance_id)
        mattributes = Misp_Attribute_Instance_Uuid.query.filter_by(attribute_instance_uuid=attribute_uuid, case_id=case_id).all()
        for attr in mattributes:
            if attr.instance_id == instance_id:
                return attr
            else:
                loc_instance_obj = CommonModel.get_instance(attr.instance_id)
                if loc_instance and loc_instance_obj and loc_instance.url == loc_instance_obj.url:
                    return attr
        return None


    def get_misp_object_instance(self, case_id, instance_id):
        """Get uuid of objects and attributes on a instance of MISP"""
        all_object = self.get_case_misp_object_by_case_id(case_id)
        object_list = list()
        for object in all_object:
            loc_object = object.to_json()
            # Get the uuid for the object for this specific instance
            loc_object["uuid"] = ""
            loc_object_uuid = self.get_misp_object_instance_uuid(object.id, instance_id, case_id)
            if loc_object_uuid:
                loc_object["uuid"] = loc_object_uuid.object_instance_uuid

            loc_object["attributes"] = list()
            for attribute in object.attributes:
                loc_attr = attribute.to_json()
                # Get the uuid for the attribute for this specific instance
                loc_attr["uuid"] = ""
                loc_attr_uuid = self.get_misp_attribute_instance_uuid(attribute.id, instance_id, case_id)
                if loc_attr_uuid:
                    loc_attr["uuid"] = loc_attr_uuid.attribute_instance_uuid

                loc_object["attributes"].append(loc_attr)
            loc_object["references"] = []
            for reference in self.get_misp_object_references_from_object(case_id, object.id):
                loc_reference = reference.to_json()
                loc_reference["source_object_remote_uuid"] = loc_object["uuid"]
                loc_reference["referenced_object_remote_uuid"] = ""
                loc_reference["referenced_attribute_remote_uuid"] = ""
                if reference.referenced_object_id:
                    referenced_object_uuid = self.get_misp_object_instance_uuid(
                        reference.referenced_object_id,
                        instance_id,
                        case_id
                    )
                    if referenced_object_uuid:
                        loc_reference["referenced_object_remote_uuid"] = referenced_object_uuid.object_instance_uuid
                elif reference.referenced_attribute_id:
                    referenced_attribute_uuid = self.get_misp_attribute_instance_uuid(
                        reference.referenced_attribute_id,
                        instance_id,
                        case_id
                    )
                    if referenced_attribute_uuid:
                        loc_reference["referenced_attribute_remote_uuid"] = referenced_attribute_uuid.attribute_instance_uuid
                loc_object["references"].append(loc_reference)
            object_list.append(loc_object)
        return object_list


    def result_misp_object_module(self, object_uuid_list, instance_id, case_id):
        """Save uuid of objects and attributes for a instance of MISP"""
        for object_id in object_uuid_list:
            loc_object_uuid = self.get_exact_misp_object_instance_uuid(object_id, instance_id, case_id)
            if loc_object_uuid:
                loc_object_uuid.object_instance_uuid = object_uuid_list[object_id]["uuid"]
                db.session.commit()
            else:
                o = Misp_Object_Instance_Uuid(
                    instance_id=instance_id,
                    misp_object_id=object_id,
                    object_instance_uuid=object_uuid_list[object_id]["uuid"],
                    case_id=case_id
                )
                db.session.add(o)
                db.session.commit()

            for attr in object_uuid_list[object_id]["attributes"]:
                loc_attr_uuid = self.get_exact_misp_attribute_instance_uuid(attr["attribute_id"], instance_id, case_id)
                if loc_attr_uuid:
                    loc_attr_uuid.attribute_instance_uuid = attr["uuid"]
                    db.session.commit()
                else:
                    a = Misp_Attribute_Instance_Uuid(
                        instance_id=instance_id,
                        misp_attribute_id=attr["attribute_id"],
                        attribute_instance_uuid=attr["uuid"],
                        case_id=case_id
                    )
                    db.session.add(a)
                    db.session.commit()



    #################
    # Note Template #
    #################
    def get_note_template_model(self, template_id: int):
        """Return a note template model"""
        return Note_Template_Model.query.get(template_id)

    def get_case_note_template(self, case_id: int):
        """Return a case note template"""
        return Case_Note_Template_Model.query.filter_by(case_id=case_id).first()
    
    def create_note_template(self, case_id: int, request_json, current_user: User):
        c = self.get_case_note_template(case_id)
        if not c:
            note_template = self.get_note_template_model(request_json["template_id"])
            if not note_template:
                return False
            case = CommonModel.get_case(case_id)
            values = request_json["values"]
            if not values:
                values = {}
                for par in note_template.params.get('list', []):
                    values[par] = ""

            note_image_core.lock_note_image_references(note_template.content)
            c = Case_Note_Template_Model(
                case_id=case_id,
                note_template_id=note_template.id,
                content = note_template.content,
                values={"list": values}
            )
            db.session.add(c)
            db.session.commit()
            CommonModel.save_history(case.uuid, current_user, f"Note Template created")
            CommonModel.update_last_modif(case.id)
            return c
        return False
    
    def modif_note_template(self, case_id: int, request_json, current_user: User):
        """Modify a note template of a case"""
        case = CommonModel.get_case(case_id)
        c = self.get_case_note_template(case_id)
        if c:
            c.values = request_json["values"]
            db.session.commit()
            CommonModel.save_history(case.uuid, current_user, f"Note Template modified")
            CommonModel.update_last_modif(case.id)
            return True
        return False
    
    def modif_content_note_template(self, case_id: int, request_json, current_user: User):
        """Modify content of note template of a case"""
        case = CommonModel.get_case(case_id)
        c = self.get_case_note_template(case_id)
        if c:
            note_image_core.lock_note_image_references(request_json["content"])
            c.content = request_json["content"]
            db.session.commit()
            CommonModel.save_history(case.uuid, current_user, f"Content Note Template modified")
            CommonModel.update_last_modif(case.id)
            return True
        return False
    
    def remove_note_template(self, case_id, current_user=None):
        """Remove a note template from a case"""
        c = self.get_case_note_template(case_id)
        if c:
            db.session.delete(c)
            db.session.commit()
            CommonModel.update_last_modif(case_id)
            if current_user:
                case = CommonModel.get_case(case_id)
                CommonModel.save_history(case.uuid, current_user, "Note Template removed")
            return True
        return False

    def add_file_core(self, case, files_list, current_user):
        """Upload a new file to a case"""
        from ..utils.utils import create_specific_dir
        from werkzeug.utils import secure_filename
        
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
                    flowintel_log("error", 500, f"Error uploading file to case: {str(e)}", User=current_user.email, CaseId=case.id, FileName=filename)
                    return None

                if files_list[file].content_type:
                    file_type = files_list[file].content_type
                elif '.' in filename:
                    file_type = filename.rsplit('.', 1)[-1]
                else:
                    file_type = 'unknown'

                f = File(
                    name=filename,
                    case_id=case.id,
                    uuid=uuid_loc,
                    upload_date=datetime.datetime.now(tz=datetime.timezone.utc),
                    file_size=file_size,
                    file_type=file_type
                )
                db.session.add(f)
                created_files.append(f)
        
        if created_files:
            db.session.commit()
            CommonModel.save_history(case.uuid, current_user, f"File added for case '{case.title}'")
            CommonModel.update_last_modif(case.id)
        return created_files

    def download_file(self, file):
        """Download a file"""
        return send_file(os.path.join(FILE_FOLDER, file.uuid), as_attachment=True, download_name=file.name)

    def delete_file(self, file, case, current_user):
        """Delete a file"""
        try:
            os.remove(os.path.join(FILE_FOLDER, file.uuid))
        except OSError:
            return False

        Case_Timeline_Event.query.filter_by(file_id=file.id).delete(synchronize_session=False)
        db.session.delete(file)
        db.session.commit()
        
        CommonModel.save_history(case.uuid, current_user, f"File '{file.name}' deleted from case '{case.title}'")
        CommonModel.update_last_modif(case.id)
        return True


    ############
    # Timeline #
    ############

    def get_timeline_events(self, cid):
        """Get all timeline events for a case"""
        return Case_Timeline_Event.query.filter_by(case_id=cid).order_by(Case_Timeline_Event.date_parsed.asc().nullslast()).all()

    def get_timeline_event(self, event_id):
        """Get a timeline event by id"""
        return Case_Timeline_Event.query.get(event_id)

    def create_timeline_event(self, cid, date_text, description, misp_object_id, current_user, file_id=None, additional_note=None):
        """Create a new timeline event"""
        date_parsed = self.parse_date(date_text)
        event = Case_Timeline_Event(
            case_id=cid,
            date_text=self.format_timeline_event_date(date_parsed),
            date_parsed=date_parsed,
            description=description,
            additional_note=additional_note or None,
            misp_object_id=misp_object_id if misp_object_id else None,
            file_id=file_id if file_id else None,
            creation_date=datetime.datetime.now(tz=datetime.timezone.utc)
        )
        db.session.add(event)
        db.session.commit()

        case = CommonModel.get_case(cid)
        CommonModel.save_history(case.uuid, current_user, f"Timeline event added")
        CommonModel.update_last_modif(cid)
        return event

    def create_file_timeline_event(self, case, file, current_user, task=None):
        """Create a timeline event for a newly imported case/task file."""
        if not case or not file:
            return None

        existing_event = Case_Timeline_Event.query.filter_by(case_id=case.id, file_id=file.id).first()
        if existing_event:
            return existing_event

        date_value = file.upload_date or datetime.datetime.now(tz=datetime.timezone.utc)
        date_text = date_value.strftime('%Y-%m-%d %H:%M')
        size = f"{file.file_size} bytes" if file.file_size is not None else "unknown size"
        file_type = file.file_type or "unknown type"
        location = f"task '{task.title}'" if task else f"case '{case.title}'"
        description = f"[File] {file.name}"
        additional_note = f"Imported in {location}\nSize: {size}\nType: {file_type}"
        return self.create_timeline_event(case.id, date_text, description, None, current_user, file_id=file.id, additional_note=additional_note)

    def get_timeline_import_files(self, cid):
        """Return case and task files with their timeline import status."""
        case = CommonModel.get_case(cid)
        if not case:
            return []

        files = []
        for file in case.files.filter(File.is_listed):
            item = file.to_json()
            item["location"] = "case"
            item["location_label"] = case.title
            item["is_imported"] = bool(Case_Timeline_Event.query.filter_by(case_id=case.id, file_id=file.id).first())
            files.append(item)

        for task in case.tasks:
            for file in task.files.filter(File.is_listed):
                item = file.to_json()
                item["location"] = "task"
                item["location_label"] = task.title
                item["is_imported"] = bool(Case_Timeline_Event.query.filter_by(case_id=case.id, file_id=file.id).first())
                files.append(item)

        return files

    def import_files_to_timeline(self, cid, current_user, file_ids=None):
        """Import selected case/task files as timeline events."""
        case = CommonModel.get_case(cid)
        if not case:
            return 0

        if file_ids is not None:
            try:
                selected_ids = {int(i) for i in file_ids}
            except Exception:
                selected_ids = set()
        else:
            selected_ids = None

        imported_files = 0
        for file in case.files:
            if selected_ids is not None and file.id not in selected_ids:
                continue
            if Case_Timeline_Event.query.filter_by(case_id=case.id, file_id=file.id).first():
                continue
            self.create_file_timeline_event(case, file, current_user)
            imported_files += 1

        for task in case.tasks:
            for file in task.files:
                if selected_ids is not None and file.id not in selected_ids:
                    continue
                if Case_Timeline_Event.query.filter_by(case_id=case.id, file_id=file.id).first():
                    continue
                self.create_file_timeline_event(case, file, current_user, task=task)
                imported_files += 1

        return imported_files

    def edit_timeline_event(self, cid, event_id, date_text, description, current_user, additional_note=TIMELINE_ADDITIONAL_NOTE_UNSET):
        """Edit a timeline event"""
        event = self.get_timeline_event(event_id)
        if not event or event.case_id != int(cid):
            return None
        date_parsed = self.parse_date(date_text)
        event.date_text = self.format_timeline_event_date(date_parsed)
        event.date_parsed = date_parsed
        event.description = description
        if additional_note is not TIMELINE_ADDITIONAL_NOTE_UNSET:
            event.additional_note = additional_note or None
        db.session.commit()

        case = CommonModel.get_case(event.case_id)
        CommonModel.save_history(case.uuid, current_user, f"Timeline event edited")
        CommonModel.update_last_modif(event.case_id)
        return event

    def delete_timeline_event(self, cid, event_id, current_user):
        """Delete a timeline event"""
        event = self.get_timeline_event(event_id)
        if not event or event.case_id != int(cid):
            return False
        db.session.delete(event)
        db.session.commit()

        case = CommonModel.get_case(cid)
        CommonModel.save_history(case.uuid, current_user, f"Timeline event deleted")
        CommonModel.update_last_modif(cid)
        return True

    def parse_date(self, date_text):
        """Try to parse a date string in various formats.

        Returns a `datetime.datetime` on success or `None` when the input is
        empty or does not match any supported format. Callers that need to
        reject invalid input should treat `None` as a validation error.
        """
        if not date_text or not date_text.strip():
            return None
        formats = [
            '%Y-%m-%d %H:%M:%S',
            '%Y-%m-%d %H:%M',
            '%Y-%m-%d %Hh%M',
            '%Y-%m-%d %Hh',
            '%Y-%m-%dT%H:%M:%S',
            '%Y-%m-%dT%H:%M',
            '%Y-%m-%d',
            '%d/%m/%Y %H:%M:%S',
            '%d/%m/%Y %H:%M',
            '%d/%m/%Y %Hh%M',
            '%d/%m/%Y %Hh',
            '%d/%m/%Y',
            '%d/%m/%y %H:%M:%S',
            '%d/%m/%y %H:%M',
            '%d/%m/%y %Hh%M',
            '%d/%m/%y %Hh',
            '%d/%m/%y',
            '%m/%d/%Y %H:%M:%S',
            '%m/%d/%Y %H:%M',
            '%m/%d/%Y %Hh%M',
            '%m/%d/%Y %Hh',
            '%m/%d/%Y',
            '%m/%d/%y %H:%M:%S',
            '%m/%d/%y %H:%M',
            '%m/%d/%y %Hh%M',
            '%m/%d/%y %Hh',
            '%m/%d/%y',
            '%d-%m-%Y %H:%M:%S',
            '%d-%m-%Y %H:%M',
            '%d-%m-%Y %Hh%M',
            '%d-%m-%Y %Hh',
            '%d-%m-%Y',
            '%d-%m-%y %H:%M:%S',
            '%d-%m-%y %H:%M',
            '%d-%m-%y %Hh%M',
            '%d-%m-%y %Hh',
            '%d-%m-%y',
            '%b %d, %Y %H:%M:%S',
            '%b %d, %Y %H:%M',
            '%b %d, %Y',
            '%B %d, %Y %H:%M:%S',
            '%B %d, %Y %H:%M',
            '%B %d, %Y',
            '%Y/%m/%d %H:%M:%S',
            '%Y/%m/%d %H:%M',
            '%Y/%m/%d %Hh%M',
            '%Y/%m/%d %Hh',
            '%Y/%m/%d',
        ]
        for fmt in formats:
            try:
                return datetime.datetime.strptime(date_text.strip(), fmt)
            except ValueError:
                continue
        return None

    def format_timeline_event_date(self, date_value):
        """Return the canonical timeline event display value."""
        return date_value.strftime('%Y-%m-%d %H:%M')

    def import_misp_objects_to_timeline(self, cid, current_user, object_ids=None, attribute_ids=None):
        """Import MISP objects and standalone attributes as timeline events.

        If `object_ids` is provided (list of ints), only those objects will be
        considered for import.

        If `attribute_ids` is provided (list of ints), only those standalone
        attributes will be considered for import.
        """
        misp_objects = self.get_misp_object_by_case(cid)
        # Filter to selected objects if provided
        if object_ids is not None:
            try:
                object_ids = [int(i) for i in object_ids]
            except Exception:
                object_ids = []
            misp_objects = [obj for obj in misp_objects if obj.id in object_ids]

        imported_objects = 0
        for obj in misp_objects:
            # Skip if this object has already been imported to the timeline
            existing_event = Case_Timeline_Event.query.filter_by(case_id=cid, misp_object_id=obj.id).first()
            if existing_event:
                continue
            earliest_date = None
            for attr in obj.attributes:
                if attr.first_seen and (earliest_date is None or attr.first_seen < earliest_date):
                    earliest_date = attr.first_seen

            if earliest_date is None:
                earliest_date = obj.creation_date

            if earliest_date:
                date_text = earliest_date.strftime('%Y-%m-%d %H:%M')
                # Build description from object attributes
                attr_lines = []
                for attr in obj.attributes:
                    attr_lines.append(f"{attr.object_relation}: {attr.value}")
                description = f"[MISP] {obj.name}"
                additional_note = "\n".join(attr_lines) if attr_lines else None

                self.create_timeline_event(cid, date_text, description, obj.id, current_user, additional_note=additional_note)
                imported_objects += 1

        imported_attrs = 0
        if attribute_ids is not None:
            standalone_attrs = self.get_standalone_attributes_by_case(cid)
            try:
                attribute_ids = [int(i) for i in attribute_ids]
            except Exception:
                attribute_ids = []
            standalone_attrs = [attr for attr in standalone_attrs if attr.id in attribute_ids]

            for attr in standalone_attrs:
                # Reuse the existing misp_object_id field: positive IDs are objects,
                # negative IDs represent standalone attributes.
                timeline_attr_id = -int(attr.id)
                existing_event = Case_Timeline_Event.query.filter_by(case_id=cid, misp_object_id=timeline_attr_id).first()
                if existing_event:
                    continue

                date_value = attr.first_seen or attr.last_seen or attr.creation_date
                if not date_value:
                    continue

                date_text = date_value.strftime('%Y-%m-%d %H:%M')

                attr_type = attr.type or 'attribute'
                relation = f" ({attr.object_relation})" if attr.object_relation else ""
                attr_value = attr.value or ""
                description = f"[MISP] {attr_type}{relation}: {attr_value}"
                additional_note = attr.comment or None

                self.create_timeline_event(cid, date_text, description, timeline_attr_id, current_user, additional_note=additional_note)
                imported_attrs += 1

        return {
            "objects": imported_objects,
            "attributes": imported_attrs
        }


    #####################
    # Timeline  - Graph #
    #####################

    def get_timeline_event_links(self, cid):
        """Get all links between timeline events for a case"""
        return Case_Timeline_Event_Link.query.filter_by(case_id=cid).all()

    def _timeline_key_for_misp_reference_endpoint(self, reference, side):
        object_id = getattr(reference, f"{side}_object_id")
        if object_id:
            return int(object_id)

        attribute_id = getattr(reference, f"{side}_attribute_id")
        if not attribute_id:
            return None

        attribute = self.get_misp_attribute(attribute_id)
        if not attribute:
            return None
        if attribute.case_misp_object_id:
            return int(attribute.case_misp_object_id)
        return -int(attribute.id)

    def get_timeline_relationship_links(self, cid):
        """Return graph-only links inferred from MISP entity relationships."""
        timeline_events = Case_Timeline_Event.query.filter(
            Case_Timeline_Event.case_id == int(cid),
            Case_Timeline_Event.misp_object_id.isnot(None)
        ).all()
        event_by_timeline_key = {
            int(event.misp_object_id): event.id
            for event in timeline_events
            if event.misp_object_id is not None
        }

        manual_pairs = {
            (link.source_event_id, link.target_event_id)
            for link in self.get_timeline_event_links(cid)
        }

        links = []
        seen_pairs = set()
        for reference in Case_Misp_Object_Reference.query.filter_by(case_id=int(cid)).all():
            source_key = self._timeline_key_for_misp_reference_endpoint(reference, "source")
            target_key = self._timeline_key_for_misp_reference_endpoint(reference, "referenced")
            source_event_id = event_by_timeline_key.get(source_key)
            target_event_id = event_by_timeline_key.get(target_key)
            if not source_event_id or not target_event_id or source_event_id == target_event_id:
                continue

            pair = (source_event_id, target_event_id)
            if pair in manual_pairs or pair in seen_pairs:
                continue
            seen_pairs.add(pair)

            links.append({
                "id": f"misp-reference-{reference.id}",
                "case_id": int(cid),
                "source_event_id": source_event_id,
                "target_event_id": target_event_id,
                "label": reference.relationship_type,
                "automatic": True,
                "link_type": "misp_relationship",
                "misp_reference_id": reference.id,
                "reference": reference.to_json(),
            })
        return links

    def create_timeline_event_link(self, cid, source_event_id, target_event_id, label, current_user):
        """Create a link between two timeline events"""
        link = Case_Timeline_Event_Link(
            case_id=cid,
            source_event_id=source_event_id,
            target_event_id=target_event_id,
            label=label or None
        )
        db.session.add(link)
        db.session.commit()

        case = CommonModel.get_case(cid)
        CommonModel.save_history(case.uuid, current_user, f"Timeline event link added")
        CommonModel.update_last_modif(cid)
        return link

    def delete_timeline_event_link(self, cid, link_id, current_user):
        """Delete a link between timeline events"""
        link = Case_Timeline_Event_Link.query.get(link_id)
        if not link or link.case_id != int(cid):
            return False
        db.session.delete(link)
        db.session.commit()

        case = CommonModel.get_case(cid)
        CommonModel.save_history(case.uuid, current_user, f"Timeline event link deleted")
        CommonModel.update_last_modif(cid)
        return True

    def edit_timeline_event_link(self, cid, link_id, label, current_user):
        """Edit a link label"""
        link = Case_Timeline_Event_Link.query.get(link_id)
        if not link or link.case_id != int(cid):
            return None
        link.label = label or None
        db.session.commit()
        case = CommonModel.get_case(link.case_id)
        CommonModel.save_history(case.uuid, current_user, "Timeline event link edited")
        CommonModel.update_last_modif(link.case_id)
        return link

CaseModel = CaseCore()
