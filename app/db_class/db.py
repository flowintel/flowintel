import datetime
import hashlib
import hmac
import json
import uuid

from flask import current_app
from werkzeug.security import check_password_hash, generate_password_hash
from flask_login import  UserMixin, AnonymousUserMixin

# TEXT in postgres ~1GB max
# TEXT in mariadb ~64kB max
# To enhance portability, we use the LONGTEXT variant on mariaDB whenever a TEXT is declared in Postgres
# when the text might be longer than 64kB
from sqlalchemy import case as sql_case
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.ext.hybrid import hybrid_property

from app.extensions import db, login_manager
from app.utils.themes import THEMES

DATETIME_FORMAT_FULL = '%Y-%m-%d %H:%M'
CASCADE_DELETE_ORPHAN = "all, delete-orphan"
FK_TASK_ID = 'task.id'
FK_CASE_ID = 'case.id'
FK_TASK_TEMPLATE_ID = 'task__template.id'


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    first_name = db.Column(db.String(64), index=True)
    last_name = db.Column(db.String(64), index=True)
    nickname = db.Column(db.String(64), index=True)
    email = db.Column(db.String(64), unique=True, index=True)
    matrix_id = db.Column(db.String(64), unique=True, index=True)
    role_id = db.Column(db.Integer, index=True)
    password_hash = db.Column(db.String(165))
    api_key = db.Column(db.String(60), index=True)
    org_id = db.Column(db.Integer, db.ForeignKey('org.id', ondelete="CASCADE"))
    creation_date = db.Column(db.DateTime, index=True, default=datetime.datetime.now(tz=datetime.timezone.utc))
    auth_provider = db.Column(db.String(32), default='local', nullable=False, server_default='local')
    last_login = db.Column(db.DateTime, index=True)
    # Trusted relay marker, assigned only by bootstrap or explicit operator registration.
    is_bot = db.Column(db.Boolean, default=False, nullable=False, server_default=db.false())

    def session_token(self):
        """Bind browser authentication to this account and its current credentials."""
        key = current_app.config['SECRET_KEY']
        if isinstance(key, str):
            key = key.encode()
        identity = f"session:{self.id}:{self.auth_provider}:{self.creation_date}:{self.password_hash or ''}"
        return hmac.new(key, identity.encode(), hashlib.sha256).hexdigest()

    def get_id(self):
        return f"{self.id}:{self.session_token()}"

    def is_admin(self):
        r = Role.query.get(self.role_id)
        if r and r.admin:
            return True
        return False

    def read_only(self):
        r = Role.query.get(self.role_id)
        if r and r.read_only:
            return True
        return False

    def is_org_admin(self):
        r = Role.query.get(self.role_id)
        if r and r.org_admin:
            return True
        return False

    def is_pure_org_admin(self):
        return self.is_org_admin() and not self.is_admin()

    def is_case_admin(self):
        r = Role.query.get(self.role_id)
        if r and r.case_admin:
            return True
        return False

    def is_queue_admin(self):
        r = Role.query.get(self.role_id)
        if r and r.queue_admin:
            return True
        return False

    def is_queuer(self):
        r = Role.query.get(self.role_id)
        if r and r.queuer:
            return True
        return False

    def is_audit_viewer(self):
        r = Role.query.get(self.role_id)
        if r and r.audit_viewer:
            return True
        return False

    def is_template_editor(self):
        r = Role.query.get(self.role_id)
        if r and r.template_editor:
            return True
        return False

    def is_misp_editor(self):
        r = Role.query.get(self.role_id)
        if r and r.misp_editor:
            return True
        return False

    def is_importer(self):
        r = Role.query.get(self.role_id)
        if r and r.importer:
            return True
        return False

    @property
    def password(self):
        raise AttributeError('`password` is not a readable attribute')
    
    @password.setter
    def password(self, password):
        self.password_hash = generate_password_hash(password)

    def verify_password(self, password):
        return check_password_hash(self.password_hash, password)

    def to_json(self):
        return {
            "id": self.id, 
            "first_name": self.first_name, 
            "last_name": self.last_name, 
            "nickname": self.nickname,
            "email": self.email, 
            "org_id": self.org_id, 
            "role_id": self.role_id,
            "matrix_id": self.matrix_id,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL),
            "auth_provider": self.auth_provider
        }

class AnonymousUser(AnonymousUserMixin):
    def is_admin(self):
        return False

    def read_only(self):
        return True

    def is_org_admin(self):
        return False

    def is_case_admin(self):
        return False

    def is_queue_admin(self):
        return False

    def is_queuer(self):
        return False

    def is_audit_viewer(self):
        return False

    def is_template_editor(self):
        return False

    def is_misp_editor(self):
        return False

    def is_importer(self):
        return False


class Calendar_Event(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), nullable=False, index=True)
    org_id = db.Column(db.Integer, db.ForeignKey('org.id', ondelete="CASCADE"), index=True)
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, nullable=False, default='')
    start = db.Column(db.DateTime, nullable=False, index=True)
    end = db.Column(db.DateTime)
    all_day = db.Column(db.Boolean, nullable=False, default=True)

    def to_json(self):
        def format_date(value):
            if value is None:
                return None
            return value.date().isoformat() if self.all_day else value.isoformat() + 'Z'

        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "start": format_date(self.start),
            "end": format_date(self.end),
            "all_day": self.all_day,
            "visibility": "organisation" if self.org_id is not None else "private",
        }


class Case(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True)
    title = db.Column(db.String(255))
    description = db.Column(db.Text)
    creation_date = db.Column(db.DateTime, index=True)
    deadline = db.Column(db.DateTime, index=True)
    last_modif = db.Column(db.DateTime, index=True)
    finish_date = db.Column(db.DateTime, index=True)
    tasks = db.relationship('Task', backref='case', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    files = db.relationship('File', backref='case', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN, foreign_keys='File.case_id')
    status_id = db.Column(db.Integer, index=True)
    completed = db.Column(db.Boolean, default=False)
    owner_org_id = db.Column(db.Integer, index=True)
    notif_deadline_id = db.Column(db.Integer, index=True)
    recurring_date = db.Column(db.DateTime, index=True)
    recurring_type = db.Column(db.String(30), index=True)
    nb_tasks = db.Column(db.Integer, index=True)
    notes = db.Column(db.Text, nullable=True)
    hedgedoc_url = db.Column(db.String(255), nullable=True)
    time_required = db.Column(db.String(64))
    is_private = db.Column(db.Boolean, default=False, index=True)
    privileged_case = db.Column(db.Boolean, default=False, index=True)
    ticket_id = db.Column(db.String(128))
    is_updated_from_misp = db.Column(db.Boolean, default=False)
    computer_assistate_report = db.Column(db.Text().with_variant(LONGTEXT(), "mysql", "mariadb"))
    computer_assistate_model = db.Column(db.String(64), nullable=True)
    computer_assistate_prompt = db.Column(db.Text, nullable=True)

    def get_report_prompt(self):
        # Older automatic prompts embed full case data, including protected history.
        if self.computer_assistate_prompt and self.computer_assistate_prompt.startswith("Give me a report using: {"):
            return "auto-generated from case data"
        return self.computer_assistate_prompt

    def to_json(self, user=None):
        """Serialize case data with viewer-scoped connector metadata and case links."""
        json_dict = {
            "id": self.id,
            "uuid": self.uuid,
            "title": self.title,
            "description": self.description,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL),
            "last_modif": self.last_modif.strftime(DATETIME_FORMAT_FULL),
            "status_id": self.status_id,
            "completed": self.completed,
            "owner_org_id": self.owner_org_id,
            "notif_deadline_id": self.notif_deadline_id,
            "recurring_type": self.recurring_type,
            "nb_tasks": self.nb_tasks,
            "notes": self.notes,
            "hedgedoc_url": self.hedgedoc_url,
            "time_required": self.time_required,
            "is_private": self.is_private,
            "privileged_case": self.privileged_case,
            "ticket_id": self.ticket_id,
            "is_updated_from_misp": self.is_updated_from_misp,
            "computer_assistate_report": self.computer_assistate_report,
            "computer_assistate_model": self.computer_assistate_model,
            "computer_assistate_prompt": self.get_report_prompt()
        }
        if self.deadline:
            json_dict["deadline"] = self.deadline.strftime(DATETIME_FORMAT_FULL)
        else:
            json_dict["deadline"] = self.deadline

        if self.finish_date:
            json_dict["finish_date"] = self.finish_date.strftime(DATETIME_FORMAT_FULL)
        else:
            json_dict["finish_date"] = self.finish_date

        if self.recurring_date:
            json_dict["recurring_date"] = self.recurring_date.strftime('%Y-%m-%d')
        else:
            json_dict["recurring_date"] = self.recurring_date

        json_dict["tags"] = [tag.to_json() for tag in Tags.query.join(Case_Tags, Case_Tags.tag_id==Tags.id).filter_by(case_id=self.id).all()]
        json_dict["clusters"] = [cluster.to_json() for cluster in Cluster.query.join(Case_Galaxy_Tags, Case_Galaxy_Tags.case_id==self.id)\
                                                    .where(Cluster.id==Case_Galaxy_Tags.cluster_id).all()]
        json_dict["connectors"] = []
        if user is not None and user.is_authenticated:
            from app.case.common_core import can_access_all_case_connectors
            from app.connectors.connectors_core import is_instance_visible_to_user

            can_view_all = can_access_all_case_connectors(self.id, user)
            connectors = Connector_Instance.query.join(
                Case_Connector_Instance, Case_Connector_Instance.instance_id == Connector_Instance.id
            ).where(Case_Connector_Instance.case_id == self.id).all()
            json_dict["connectors"] = [
                connector.to_json() for connector in connectors
                if can_view_all or is_instance_visible_to_user(connector, user)
            ]
        
        json_dict["custom_tags"] = [custom_tag.to_json() for custom_tag in Custom_Tags.query.join(Case_Custom_Tags, Case_Custom_Tags.custom_tag_id==Custom_Tags.id)\
                                                    .where(Case_Custom_Tags.case_id==self.id).all()]
        
        linked_cases = Case.query.join(Case_Link_Case, Case_Link_Case.case_id_2 == Case.id)\
            .where(Case_Link_Case.case_id_1 == self.id).all()
        if user is not None and user.is_authenticated:
            from app.case.common_core import check_user_in_private_cases
            linked_cases = check_user_in_private_cases(linked_cases, user)
        else:
            # Callers without an acting user must not expose private linked cases.
            linked_cases = [case for case in linked_cases if not case.is_private]
        json_dict["link_to"] = [
            {"id": case.id, "title": case.title, "description": case.description}
            for case in linked_cases
        ]

        return json_dict
    
    def download(self):
        json_dict = {
            "uuid": self.uuid,
            "title": self.title,
            "description": self.description,
            "recurring_type": self.recurring_type,
            "notes": self.notes,
            "hedgedoc_url": self.hedgedoc_url,
            "time_required": self.time_required,
            "is_private": self.is_private,
            "ticket_id": self.ticket_id,
            "is_updated_from_misp": self.is_updated_from_misp,
            "computer_assistate_report": self.computer_assistate_report,
            "computer_assistate_model": self.computer_assistate_model,
            "computer_assistate_prompt": self.get_report_prompt()
        }
        if self.deadline:
            json_dict["deadline"] = self.deadline.strftime(DATETIME_FORMAT_FULL)
        else:
            json_dict["deadline"] = self.deadline

        if self.recurring_date:
            json_dict["recurring_date"] = self.recurring_date.strftime('%Y-%m-%d')
        else:
            json_dict["recurring_date"] = self.recurring_date

        json_dict["tags"] = [tag.download() for tag in Tags.query.join(Case_Tags, Case_Tags.tag_id==Tags.id).filter_by(case_id=self.id).all()]
        json_dict["clusters"] = [cluster.download() for cluster in Cluster.query.join(Case_Galaxy_Tags, Case_Galaxy_Tags.case_id==self.id)\
                                                    .where(Cluster.id==Case_Galaxy_Tags.cluster_id).all()]
        json_dict["custom_tags"] = [custom_tag.download() for custom_tag in Custom_Tags.query.join(Case_Custom_Tags, Case_Custom_Tags.custom_tag_id==Custom_Tags.id)\
                                                    .where(Case_Custom_Tags.case_id==self.id).all()]

        return json_dict


class Task(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True)
    title = db.Column(db.String(255))
    description = db.Column(db.Text, nullable=True)
    urls_tools = db.relationship('Task_Url_Tool', backref='task', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    external_references = db.relationship('Task_External_Reference', backref='task', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    notes = db.relationship('Note', backref='task', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    misp_object_links = db.relationship('Task_Misp_Object', backref='task', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    misp_attribute_links = db.relationship('Task_Misp_Attribute', backref='task', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    creation_date = db.Column(db.DateTime, index=True)
    deadline = db.Column(db.DateTime, index=True)
    last_modif = db.Column(db.DateTime, index=True)
    finish_date = db.Column(db.DateTime, index=True)
    case_id = db.Column(db.Integer, db.ForeignKey('case.id', ondelete="CASCADE"))
    status_id = db.Column(db.Integer, index=True)
    completed = db.Column(db.Boolean, default=False)
    notif_deadline_id = db.Column(db.Integer, index=True)
    case_order_id = db.Column(db.Integer, index=True)
    files = db.relationship('File', backref='task', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN, foreign_keys='File.task_id')
    nb_notes = db.Column(db.Integer, index=True)
    subtasks = db.relationship('Subtask', backref='Task', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    time_required = db.Column(db.String(64))

    def to_json(self):
        json_dict = {
            "id": self.id,
            "uuid": self.uuid,
            "title": self.title,
            "description": self.description,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL),
            "last_modif": self.last_modif.strftime(DATETIME_FORMAT_FULL),
            "case_id": self.case_id,
            "status_id": self.status_id,
            "completed": self.completed,
            "notif_deadline_id": self.notif_deadline_id,
            "case_order_id": self.case_order_id,
            "nb_notes": self.nb_notes,
            "time_required": self.time_required
        }
        json_dict["notes"] = [note.to_json() for note in self.notes]
        json_dict["urls_tools"] = [url_tool.to_json() for url_tool in self.urls_tools]
        json_dict["external_references"] = [ext_ref.to_json() for ext_ref in self.external_references]
        if self.deadline:
            json_dict["deadline"] = self.deadline.strftime(DATETIME_FORMAT_FULL)
        else:
            json_dict["deadline"] = self.deadline

        if self.finish_date:
            json_dict["finish_date"] = self.finish_date.strftime(DATETIME_FORMAT_FULL)
        else:
            json_dict["finish_date"] = self.finish_date

        json_dict["tags"] = [tag.to_json() for tag in Tags.query.join(Task_Tags, Task_Tags.tag_id==Tags.id).filter_by(task_id=self.id).all()]
        json_dict["clusters"] = [cluster.to_json() for cluster in Cluster.query.join(Task_Galaxy_Tags, Task_Galaxy_Tags.task_id==self.id)\
                                                    .where(Cluster.id==Task_Galaxy_Tags.cluster_id).all()]
        json_dict["galaxies"] = [galax.to_json() for galax in Galaxy.query.join(Task_Galaxy, Task_Galaxy.task_id==self.id)\
                                                    .where(Galaxy.id==Task_Galaxy.galaxy_id).all()]
        json_dict["custom_tags"] = [custom_tag.to_json() for custom_tag in Custom_Tags.query.join(Task_Custom_Tags, Task_Custom_Tags.custom_tag_id==Custom_Tags.id)\
                                                    .where(Task_Custom_Tags.task_id==self.id).all()]
        json_dict["misp_object_links"] = [link.to_json() for link in self.misp_object_links]
        json_dict["misp_attribute_links"] = [link.to_json() for link in self.misp_attribute_links]

        return json_dict
    
    def download(self):
        json_dict = {
            "uuid": self.uuid, 
            "title": self.title, 
            "description": self.description,
            "time_required": self.time_required
        }
        json_dict["notes"] = [note.download() for note in self.notes]
        if self.deadline:
            json_dict["deadline"] = self.deadline.strftime(DATETIME_FORMAT_FULL)
        else:
            json_dict["deadline"] = self.deadline

        status = Status.query.get(self.status_id) if self.status_id else None
        json_dict["status"] = status.name if status else ""
        json_dict["tags"] = [tag.download() for tag in Tags.query.join(Task_Tags, Task_Tags.tag_id==Tags.id).filter_by(task_id=self.id).all()]
        json_dict["clusters"] = [cluster.download() for cluster in Cluster.query.join(Task_Galaxy_Tags, Task_Galaxy_Tags.task_id==self.id)\
                                                    .where(Cluster.id==Task_Galaxy_Tags.cluster_id).all()]
        
        json_dict["subtasks"] = [subtask.download() for subtask in self.subtasks]
        json_dict["urls_tools"] = [url_tool.download() for url_tool in self.urls_tools]
        json_dict["external_references"] = [ext_ref.download() for ext_ref in self.external_references]
        json_dict["custom_tags"] = [custom_tag.download() for custom_tag in Custom_Tags.query.join(Task_Custom_Tags, Task_Custom_Tags.custom_tag_id==Custom_Tags.id)\
                                                    .where(Task_Custom_Tags.task_id==self.id).all()]
        json_dict["misp_object_links"] = [link.download() for link in self.misp_object_links]
        json_dict["misp_attribute_links"] = [link.download() for link in self.misp_attribute_links]

        return json_dict
    
class Subtask(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    task_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_ID, ondelete="CASCADE"))
    completed = db.Column(db.Boolean, default=False)
    description = db.Column(db.Text, nullable=True)
    task_order_id = db.Column(db.Integer, index=True)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "task_id": self.task_id,
            "completed": self.completed,
            "description": self.description,
            "task_order_id": self.task_order_id
        }
        return json_dict
    
    def download(self):
        json_dict = {
            "task_id": self.task_id,
            "description": self.description
        }
        return json_dict


class Note(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True)
    note = db.Column(db.Text, nullable=True)
    task_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_ID, ondelete="CASCADE"))
    task_order_id = db.Column(db.Integer, index=True)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "uuid": self.uuid,
            "note": self.note,
            "task_id": self.task_id,
            "task_uuid": Task.query.get(self.task_id).uuid,
            "task_order_id": self.task_order_id
        }
        return json_dict

    def download(self):
        json_dict = {
            "uuid": self.uuid,
            "note": self.note,
            "task_uuid": Task.query.get(self.task_id).uuid
        }
        return json_dict
    
class Task_Url_Tool(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    task_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_ID, ondelete="CASCADE"))
    name = db.Column(db.String(64), index=True)
    uuid = db.Column(db.String(36), index=True, default=lambda: str(uuid.uuid4()))

    def to_json(self):
        json_dict = {
            "id": self.id,
            "name": self.name,
            "task_id": self.task_id,
            "task_uuid": Task.query.get(self.task_id).uuid,
            "uuid": self.uuid
        }
        return json_dict

    def download(self):
        json_dict = {
            "name": self.name,
            "task_uuid": Task.query.get(self.task_id).uuid,
            "uuid": self.uuid
        }
        return json_dict


class Rulezet_Rule(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True, default=lambda: str(uuid.uuid4()))
    case_id = db.Column(db.Integer, index=True)
    instance_id = db.Column(db.Integer, index=True)
    remote_id = db.Column(db.String(36), index=True)
    title = db.Column(db.String(255), nullable=True)
    description = db.Column(db.Text, nullable=True)
    format = db.Column(db.String(32), nullable=True)
    content = db.Column(db.Text, nullable=True)
    # content as taken from Rulezet (last add / resync): tells local edits from Rulezet changes
    base_content = db.Column(db.Text, nullable=True)
    version = db.Column(db.String(64), nullable=True)
    date_added = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))

    def to_json(self):
        return {
            "id": self.id,
            "uuid": self.uuid,
            "case_id": self.case_id,
            "edited_locally": self.base_content is not None and (self.content or "").strip() != (self.base_content or "").strip(),
            "instance_id": self.instance_id,
            "remote_id": self.remote_id,
            "title": self.title,
            "description": self.description,
            "format": self.format,
            "content": self.content,
            "version": self.version,
            "date_added": self.date_added.strftime(DATETIME_FORMAT_FULL) if self.date_added else None
        }

class Task_External_Reference(db.Model):
    # If we really an index, we do it on smaller set of characters because mysql is limited to 3072Bytes
    # __table_args__ = (
    #     # Index 1: Prefix index for MySQL/MariaDB + text_pattern_ops for PostgreSQL
    #     db.Index(
    #         'ix_task__external__reference_url',
    #         'url',
    #         mysql_length=1024,  # MySQL/MariaDB: prefix B-tree index (first 1024 chars)
    #         postgresql_ops={'url': 'text_pattern_ops'},  # PostgreSQL: optimize for LIKE 'prefix%'
    #     ),
    #     # Index 2: Hash index for PostgreSQL exact-match queries
    #     db.Index(
    #         'ix_task__external__reference_url_hash',
    #         'url',
    #         postgresql_using='hash',  # PostgreSQL only: hash index for exact matches
    #     ),
    # )
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    task_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_ID, ondelete="CASCADE"))
    url = db.Column(db.String(8192))
    uuid = db.Column(db.String(36), index=True, default=lambda: str(uuid.uuid4()))

    def to_json(self):
        json_dict = {
            "id": self.id,
            "url": self.url,
            "task_id": self.task_id,
            "task_uuid": self.task.uuid,
            "uuid": self.uuid
        }
        return json_dict

    def download(self):
        json_dict = {
            "url": self.url,
            "task_uuid": self.task.uuid,
            "uuid": self.uuid
        }
        return json_dict

class Org(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(64), index=True)
    description = db.Column(db.Text, nullable=True)
    uuid = db.Column(db.String(36), index=True)
    users = db.relationship('User', backref='Org', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    default_org = db.Column(db.Boolean, default=True)

    def owns_cases(self):
        return Case.query.filter_by(owner_org_id=self.id).count() > 0

    def has_users(self):
        return self.users.count() > 0

    def to_json(self):
        owns_cases = self.owns_cases()
        has_users = self.has_users()
        return {
            "id": self.id, 
            "name": self.name, 
            "description": self.description,
            "uuid": self.uuid,
            "default_org": self.default_org,
            "owns_cases": owns_cases,
            "has_users": has_users
        }


class Role(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(64), index=True, unique=True)
    description = db.Column(db.Text, nullable=True)
    admin = db.Column(db.Boolean, default=False)
    read_only = db.Column(db.Boolean, default=False)
    org_admin = db.Column(db.Boolean, default=False)
    case_admin = db.Column(db.Boolean, default=False)
    queue_admin = db.Column(db.Boolean, default=False)
    queuer = db.Column(db.Boolean, default=False)
    audit_viewer = db.Column(db.Boolean, default=False)
    template_editor = db.Column(db.Boolean, nullable=False, default=False)
    misp_editor = db.Column(db.Boolean, nullable=False, default=False)
    importer = db.Column(db.Boolean, nullable=False, default=False)

    def to_json(self):
        return {
            "id": self.id, 
            "name": self.name,
            "description": self.description,
            "admin": self.admin,
            "read_only": self.read_only,
            "org_admin": self.org_admin,
            "case_admin": self.case_admin,
            "queue_admin": self.queue_admin,
            "queuer": self.queuer,
            "audit_viewer": self.audit_viewer,
            "template_editor": self.template_editor,
            "misp_editor": self.misp_editor,
            "importer": self.importer
        }

class File_Folder(db.Model):
    """A folder of the file manager, for the files of a case (case_id) or of a task (task_id).
    parent_id empty = at the root. Deleting a folder is done by files_core (move up or delete all)."""
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True, unique=True, default=lambda: str(uuid.uuid4()))
    name = db.Column(db.String(255), nullable=False)
    parent_id = db.Column(db.Integer, db.ForeignKey('file__folder.id', ondelete="CASCADE"), nullable=True, index=True)
    case_id = db.Column(db.Integer, db.ForeignKey(FK_CASE_ID, ondelete="CASCADE"), nullable=True, index=True)
    task_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_ID, ondelete="CASCADE"), nullable=True, index=True)
    creation_date = db.Column(db.DateTime, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    created_by = db.Column(db.Integer, nullable=True)

    def to_json(self):
        return {
            "id": self.id,
            "uuid": self.uuid,
            "name": self.name,
            "parent_id": self.parent_id,
            "case_id": self.case_id,
            "task_id": self.task_id,
            "creation_date": self.creation_date.strftime('%Y-%m-%d %H:%M:%S') if self.creation_date else None,
        }


class File(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(255), index=True)
    folder_id = db.Column(db.Integer, db.ForeignKey('file__folder.id', ondelete="SET NULL"), nullable=True, index=True)
    task_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_ID, ondelete="CASCADE"), nullable=True)
    case_id = db.Column(db.Integer, db.ForeignKey(FK_CASE_ID, ondelete="CASCADE"), nullable=True)
    uuid = db.Column(db.String(36), index=True, unique=True)
    upload_date = db.Column(db.DateTime, nullable=True)
    file_size = db.Column(db.Integer, nullable=True)
    file_type = db.Column(db.String(100), nullable=True)
    is_note_image = db.Column(db.Boolean, nullable=False, server_default=db.false())
    note_draft_token_digest = db.Column(db.String(64), nullable=True)
    note_draft_expires_at = db.Column(db.DateTime, nullable=True, index=True)
    note_image_previous_owner = db.Column(db.JSON(none_as_null=True), nullable=True)
    note_image_listed = db.Column(db.Boolean, nullable=False, server_default=db.false())
    note_image_source = db.Column(db.String(68), nullable=True)

    @hybrid_property
    def is_listed(self):
        return not self.is_note_image or self.note_image_listed

    @is_listed.expression
    def is_listed(cls):
        return db.or_(cls.is_note_image.is_(False), cls.note_image_listed.is_(True))

    def to_json(self):
        return {
            "id": self.id, 
            "name": self.name,
            "task_id": self.task_id,
            "case_id": self.case_id,
            "uuid": self.uuid,
            "upload_date": self.upload_date.strftime('%Y-%m-%d %H:%M:%S') if self.upload_date else "Unknown",
            "file_size": self.file_size if self.file_size is not None else "Unknown",
            "file_type": self.file_type if self.file_type else "Unknown",
            "folder_id": self.folder_id
        }

class Status(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(30), index=True, unique=True)
    bootstrap_style = db.Column(db.String(30), index=True)
    order = db.Column(db.Integer, index=True, default=0)

    def to_json(self):
        return {
            "id": self.id, 
            "name": self.name,
            "bootstrap_style": self.bootstrap_style,
            "order": self.order
        }

class Task_User(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    task_id = db.Column(db.Integer)
    user_id = db.Column(db.Integer)


class Login_Event(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, index=True)
    login_date = db.Column(db.DateTime, index=True)


class UserSettings(db.Model):
    """Per-user preferences (one row per user, created on first change).

    Each preference is a column with a default; CHOICES lists the accepted values
    (used to validate updates, see account/settings_core.py).
    """
    CHOICES = {
        "theme": tuple(THEMES),
        "font": ("rubik", "system", "readable"),
        "case_view": ("table", "cards"),
        "tag_view": ("compact", "context"),
        "sticky_header": ("scroll", "fixed"),
    }

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete="CASCADE"), unique=True, index=True, nullable=False)
    theme = db.Column(db.String(16), nullable=False, default="auto", server_default="auto")
    font = db.Column(db.String(16), nullable=False, default="rubik", server_default="rubik")
    # how the case index (/case/) shows the cases when no ?view= is given
    case_view = db.Column(db.String(16), nullable=False, default="cards", server_default="cards")
    # how the tags of a case are shown in the case view: "compact" chips or MISP-like "context"
    tag_view = db.Column(db.String(16), nullable=False, default="compact", server_default="compact")
    # top bar: "scroll" goes away with the page, "fixed" stays at the top while scrolling
    sticky_header = db.Column(db.String(16), nullable=False, default="scroll", server_default="scroll")

    def to_json(self):
        return {
            "user_id": self.user_id,
            "theme": self.theme,
            "font": self.font,
            "case_view": self.case_view,
            "tag_view": self.tag_view,
            "sticky_header": self.sticky_header,
        }


class Case_Org(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer)
    org_id = db.Column(db.Integer)
    db.UniqueConstraint('case_id', 'org_id', name="case_org")


class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    message = db.Column(db.Text, index=False)
    is_read = db.Column(db.Boolean, default=False)
    user_id = db.Column(db.Integer, index=True)
    case_id = db.Column(db.Integer, index=True)
    creation_date = db.Column(db.DateTime, index=True)
    for_deadline = db.Column(db.DateTime, index=True)
    read_date = db.Column(db.DateTime, index=True)
    html_icon = db.Column(db.String(60), index=True)
    category = db.Column(db.String(40), index=True, default="general")
    notification_type = db.Column(db.String(40), index=True, default="info")
    target_url = db.Column(db.String(8192), nullable=True)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "message": self.message,
            "is_read": self.is_read,
            "user_id": self.user_id,
            "case_id": self.case_id,
            "html_icon": self.html_icon,
            "category": self.category or "general",
            "notification_type": self.notification_type or "info",
            "target_url": self.target_url,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL)
        }
        if self.read_date:
            json_dict["read_date"] = self.read_date.strftime(DATETIME_FORMAT_FULL)
        else:
            json_dict["read_date"] = self.read_date

        if self.for_deadline:
            json_dict["for_deadline"] = self.for_deadline.strftime(DATETIME_FORMAT_FULL)
        else:
            json_dict["for_deadline"] = self.for_deadline
        
        return json_dict
    
    
class Alert(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, index=True)
    message = db.Column(db.Text, index=False)
    status = db.Column(db.String(30), default="pending")
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    is_read = db.Column(db.Boolean, default=False)
    webhook_url = db.Column(db.String(8192), nullable=True)
    webhook_status = db.Column(db.Integer, nullable=True)

    def to_json(self):
        return {
            "id": self.id,
            "case_id": self.case_id,
            "message": self.message,
            "status": self.status,
            "creation_date": self.creation_date.isoformat() if self.creation_date else None,
            "is_read": self.is_read,
            "webhook_url": self.webhook_url,
            "webhook_status": self.webhook_status,
            "alert_type": "case_notification",
            "title": self.message,
            "severity": "info",
            "review_status": "case_created" if self.case_id else "pending",
        }


class ExternalAlert(db.Model):
    __tablename__ = "external_alert"
    __table_args__ = (
        db.UniqueConstraint('connector_instance_id', 'deduplication_key', name='uq_external_alert_connector_dedup_key'),
    )

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True, default=lambda: str(uuid.uuid4()))
    case_id = db.Column(db.Integer, index=True)
    message = db.Column(db.Text, index=True)
    status = db.Column(db.String(30), index=True, default="new")
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    is_read = db.Column(db.Boolean, index=True, default=False)
    title = db.Column(db.String(255), index=True)
    description = db.Column(db.Text, nullable=True)
    severity = db.Column(db.String(20), index=True, default="info")
    confidence = db.Column(db.Float, nullable=True)
    category = db.Column(db.String(80), index=True)
    tlp = db.Column(db.String(20), index=True)
    source = db.Column(db.String(120), index=True)
    source_ref = db.Column(db.String(255), index=True)
    source_url = db.Column(db.String(8192), nullable=True)
    connector_instance_id = db.Column(db.Integer, index=True)
    owner_user_id = db.Column(db.Integer, index=True)
    owner_org_id = db.Column(db.Integer, index=True)
    review_status = db.Column(db.String(30), index=True, default="new")
    review_comment = db.Column(db.Text, nullable=True)
    reviewed_by_id = db.Column(db.Integer, index=True)
    reviewed_at = db.Column(db.DateTime, index=True)
    event_time = db.Column(db.DateTime, index=True)
    last_seen = db.Column(db.DateTime, index=True)
    occurrence_count = db.Column(db.Integer, default=1)
    deduplication_key = db.Column(db.String(255), index=True)
    raw_payload = db.Column(db.JSON, nullable=True)
    observables = db.Column(db.JSON, nullable=True)
    assets = db.Column(db.JSON, nullable=True)
    external_references = db.Column(db.JSON, nullable=True)
    mitre_attack = db.Column(db.JSON, nullable=True)
    recommended_actions = db.Column(db.JSON, nullable=True)
    tags = db.Column(db.JSON, nullable=True)

    def to_json(self):
        return {
            "id": self.id,
            "uuid": self.uuid,
            "case_id": self.case_id,
            "message": self.message,
            "status": self.status,
            "creation_date": self.creation_date.isoformat() if self.creation_date else None,
            "is_read": self.is_read,
            "webhook_url": None,
            "webhook_status": None,
            "alert_type": "external",
            "title": self.title or self.message,
            "description": self.description,
            "severity": self.severity or "info",
            "confidence": self.confidence,
            "category": self.category,
            "tlp": self.tlp,
            "source": self.source,
            "source_ref": self.source_ref,
            "source_url": self.source_url,
            "connector_instance_id": self.connector_instance_id,
            "owner_user_id": self.owner_user_id,
            "owner_org_id": self.owner_org_id,
            "review_status": self.review_status or ("case_created" if self.case_id else "new"),
            "review_comment": self.review_comment,
            "reviewed_by_id": self.reviewed_by_id,
            "reviewed_at": self.reviewed_at.isoformat() if self.reviewed_at else None,
            "event_time": self.event_time.isoformat() if self.event_time else None,
            "last_seen": self.last_seen.isoformat() if self.last_seen else None,
            "occurrence_count": self.occurrence_count or 1,
            "deduplication_key": self.deduplication_key,
            "raw_payload": self.raw_payload or {},
            "observables": self.observables or [],
            "assets": self.assets or [],
            "external_references": self.external_references or [],
            "mitre_attack": self.mitre_attack or [],
            "recommended_actions": self.recommended_actions or [],
            "tags": self.tags or [],
        }


class ExternalAlertAction(db.Model):
    __tablename__ = "external_alert_action"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    alert_id = db.Column(db.Integer, index=True, nullable=False)
    action = db.Column(db.String(40), index=True, nullable=False)
    user_id = db.Column(db.Integer, index=True)
    comment = db.Column(db.Text, nullable=True)
    details = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))

    def to_json(self):
        return {
            "id": self.id,
            "alert_id": self.alert_id,
            "action": self.action,
            "user_id": self.user_id,
            "comment": self.comment,
            "details": self.details or {},
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Recurring_Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, index=True)
    case_id = db.Column(db.Integer, index=True)
    db.UniqueConstraint('case_id', 'user_id', name="recurring_notif")

    def to_json(self):
        json_dict = {
            "id": self.id,
            "user_id": self.user_id,
            "case_id": self.case_id
        }
        
        return json_dict


class Case_Template(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True)
    title = db.Column(db.String(255), index=True)
    description = db.Column(db.Text, nullable=True)
    last_modif = db.Column(db.DateTime, index=True)
    time_required = db.Column(db.String(64))
    notes = db.Column(db.Text, nullable=True)
    version = db.Column(db.Integer, default=1)
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))

    def to_json(self, current_user=None):
        json_dict =  {
            "id": self.id,
            "uuid": self.uuid,
            "title": self.title,
            "description": self.description,
            "last_modif": self.last_modif.strftime(DATETIME_FORMAT_FULL),
            "time_required": self.time_required,
            "notes": self.notes,
            "version": self.version or 1,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL) if self.creation_date else None,
        }

        json_dict["tags"] = [tag.to_json() for tag in Tags.query.join(Case_Template_Tags, Case_Template_Tags.tag_id==Tags.id).filter_by(case_id=self.id).all()]
        json_dict["clusters"] = [cluster.to_json() for cluster in Cluster.query.join(Case_Template_Galaxy_Tags, Case_Template_Galaxy_Tags.template_id==self.id)\
                                                    .where(Cluster.id==Case_Template_Galaxy_Tags.cluster_id).all()]
        json_dict["custom_tags"] = [custom_tag.to_json() for custom_tag in Custom_Tags.query.join(Case_Template_Custom_Tags, Case_Template_Custom_Tags.custom_tag_id==Custom_Tags.id)\
                                                    .where(Case_Template_Custom_Tags.case_template_id==self.id).all()]
        from ..templating.common_template_core import get_case_template_connector_instances
        json_dict["connector_instances"] = [link.to_json() for link in get_case_template_connector_instances(self.id, current_user)]

        return json_dict
    
    def download(self):
        json_dict = {
            "uuid": self.uuid,
            "title": self.title,
            "description": self.description,
            "time_required": self.time_required,
            "notes": self.notes,
            "version": self.version or 1,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL) if self.creation_date else None,
        }
        json_dict["tags"] = [tag.download() for tag in Tags.query.join(Case_Template_Tags, Case_Template_Tags.tag_id==Tags.id).filter_by(case_id=self.id).all()]
        json_dict["clusters"] = [cluster.download() for cluster in Cluster.query.join(Case_Template_Galaxy_Tags, Case_Template_Galaxy_Tags.template_id==self.id)\
                                                    .where(Cluster.id==Case_Template_Galaxy_Tags.cluster_id).all()]
        json_dict["custom_tags"] = [custom_tag.download() for custom_tag in Custom_Tags.query.join(Case_Template_Custom_Tags, Case_Template_Custom_Tags.custom_tag_id==Custom_Tags.id)\
                                                    .where(Case_Template_Custom_Tags.case_template_id==self.id).all()]


        return json_dict
    

class Task_Template(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True)
    title = db.Column(db.String(255), index=True)
    description = db.Column(db.Text, nullable=True)
    urls_tools = db.relationship('Task_Template_Url_Tool', backref='task', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    notes = db.relationship('Note_Template', backref='task_template', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    nb_notes = db.Column(db.Integer, index=True)
    last_modif = db.Column(db.DateTime, index=True)
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    subtasks = db.relationship('Subtask_Template', backref='task_template', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    time_required = db.Column(db.String(64))
    version = db.Column(db.Integer, default=1)

    def to_json(self):
        json_dict =  {
            "id": self.id,
            "uuid": self.uuid,
            "title": self.title,
            "description": self.description,
            "nb_notes": self.nb_notes,
            "last_modif": self.last_modif.strftime(DATETIME_FORMAT_FULL),
            "time_required": self.time_required,
            "version": self.version or 1,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL) if self.creation_date else None,
        }
        json_dict["notes"] = [note.to_json() for note in self.notes]
        json_dict["urls_tools"] = [url_tool.to_json() for url_tool in self.urls_tools]
        json_dict["tags"] = [tag.to_json() for tag in Tags.query.join(Task_Template_Tags, Task_Template_Tags.tag_id==Tags.id).filter_by(task_id=self.id).all()]
        json_dict["clusters"] = [cluster.to_json() for cluster in Cluster.query.join(Task_Template_Galaxy_Tags, Task_Template_Galaxy_Tags.template_id==self.id)\
                                                    .where(Cluster.id==Task_Template_Galaxy_Tags.cluster_id).all()]
        json_dict["galaxies"] = [galax.to_json() for galax in Galaxy.query.join(Task_Template_Galaxy, Task_Template_Galaxy.template_id==self.id)\
                                                    .where(Galaxy.id==Task_Template_Galaxy.galaxy_id).all()]
        json_dict["custom_tags"] = [custom_tag.to_json() for custom_tag in Custom_Tags.query.join(Task_Template_Custom_Tags, Task_Template_Custom_Tags.custom_tag_id==Custom_Tags.id)\
                                                    .where(Task_Template_Custom_Tags.task_template_id==self.id).all()]

        return json_dict
    
    def download(self):
        json_dict =  {
            "uuid": self.uuid,
            "title": self.title,
            "description": self.description,
            "time_required": self.time_required,
            "version": self.version or 1,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL) if self.creation_date else None
        }
        json_dict["notes"] = [note.download() for note in self.notes]
        json_dict["subtasks"] = [subtask.download() for subtask in self.subtasks]
        json_dict["urls_tools"] = [url_tool.download() for url_tool in self.urls_tools]
        json_dict["tags"] = [tag.download() for tag in Tags.query.join(Task_Template_Tags, Task_Template_Tags.tag_id==Tags.id).filter_by(task_id=self.id).all()]
        json_dict["clusters"] = [cluster.download() for cluster in Cluster.query.join(Task_Template_Galaxy_Tags, Task_Template_Galaxy_Tags.template_id==self.id)\
                                                    .where(Cluster.id==Task_Template_Galaxy_Tags.cluster_id).all()]
        json_dict["custom_tags"] = [custom_tag.download() for custom_tag in Custom_Tags.query.join(Task_Template_Custom_Tags, Task_Template_Custom_Tags.custom_tag_id==Custom_Tags.id)\
                                                    .where(Task_Template_Custom_Tags.task_template_id==self.id).all()]

        return json_dict
    
class Subtask_Template(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    template_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_TEMPLATE_ID, ondelete="CASCADE"))
    completed = db.Column(db.Boolean, default=False)
    description = db.Column(db.Text, nullable=True)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "template_id": self.template_id,
            "completed": self.completed,
            "description": self.description
        }
        return json_dict
    
    def download(self):
        json_dict = {
            "description": self.description
        }
        return json_dict
    
class Note_Template(db.Model):
    """
    Note_Template is a template for notes that can be associated with Task_Template. 
    It allows to predefine notes that will be automatically added when creating a Task from a Task_Template.
    """
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True)
    note = db.Column(db.Text, nullable=True)
    template_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_TEMPLATE_ID, ondelete="CASCADE"))
    template_order_id = db.Column(db.Integer, index=True)
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))

    def to_json(self):
        json_dict = {
            "id": self.id,
            "uuid": self.uuid,
            "note": self.note,
            "template_id": self.template_id,
            "template_uuid": Task_Template.query.get(self.template_id).uuid,
            "template_order_id": self.template_order_id,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL) if self.creation_date else None
        }
        return json_dict
    
    def download(self):
        json_dict = {
            "note": self.note,
            "template_uuid": Task_Template.query.get(self.template_id).uuid,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL) if self.creation_date else None,
        }
        return json_dict
    
class Task_Template_Url_Tool(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    task_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_TEMPLATE_ID, ondelete="CASCADE"))
    name = db.Column(db.String(64), index=True)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "name": self.name,
            "task_id": self.task_id,
        }
        return json_dict

    def download(self):
        json_dict = {
            "name": self.name
        }
        return json_dict


class ChatConversation(db.Model):
    __tablename__ = 'chat_conversation'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True, unique=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    case_id = db.Column(db.Integer, nullable=True)
    generation_deadline = db.Column(db.Integer, nullable=True)
    title = db.Column(db.String(200), nullable=False, default='New Conversation')
    created_at = db.Column(db.DateTime, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    messages = db.relationship('ChatMessage', backref='conversation', cascade=CASCADE_DELETE_ORPHAN,
                               order_by='ChatMessage.id', lazy=True)

    def to_json(self, message_count=None):
        return {
            "id": self.id,
            "uuid": self.uuid,
            "title": self.title,
            "created_at": self.created_at.strftime(DATETIME_FORMAT_FULL) if self.created_at else None,
            "updated_at": self.updated_at.strftime(DATETIME_FORMAT_FULL) if self.updated_at else None,
            "message_count": len(self.messages) if message_count is None else message_count,
            "case_id": self.case_id,
        }


class ChatMessage(db.Model):
    __tablename__ = 'chat_message'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey('chat_conversation.id', ondelete='CASCADE'),
                                nullable=False, index=True)
    role = db.Column(db.String(10), nullable=False)  # 'user' or 'assistant'
    content = db.Column(db.Text, nullable=False)
    model_name = db.Column(db.String(100), nullable=True)
    client_message_id = db.Column(db.String(32), unique=True, index=True, nullable=True)
    reply_to_id = db.Column(db.Integer, unique=True, index=True, nullable=True)
    sources = db.Column(db.JSON(none_as_null=True), nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))

    def to_json(self):
        return {
            "id": self.id,
            "role": self.role,
            "content": self.content,
            "model_name": self.model_name,
            "client_message_id": self.client_message_id,
            "reply_to_id": self.reply_to_id,
            "sources": self.sources or [],
            "created_at": self.created_at.strftime(DATETIME_FORMAT_FULL) if self.created_at else None,
        }
    

class Case_Task_Template(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, db.ForeignKey('case__template.id', ondelete="CASCADE"), index=True)
    task_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_TEMPLATE_ID, ondelete="CASCADE"), index=True)
    case_order_id = db.Column(db.Integer, index=True)


class Taxonomy(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True)
    name = db.Column(db.String(64))
    description = db.Column(db.Text)
    exclude = db.Column(db.Boolean, default=False)
    tags = db.relationship('Tags', backref='taxonomy', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)
    version = db.Column(db.String(15))

    def to_json(self):
        return {
            "id": self.id,
            "uuid": self.uuid,
            "name": self.name,
            "description": self.description,
            "exclude": self.exclude,
            "version": self.version
        }

class Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True)
    name = db.Column(db.Text)
    color = db.Column(db.String(16))
    exclude = db.Column(db.Boolean, default=False)
    description = db.Column(db.Text)
    taxonomy_id = db.Column(db.Integer, db.ForeignKey('taxonomy.id', ondelete="CASCADE"))

    def to_json(self):
        return {
            "id": self.id,
            "uuid": self.uuid,
            "name": self.name,
            "color": self.color,
            "exclude": self.exclude,
            "description": self.description,
            "taxonomy_id": self.taxonomy_id
        }
    
    def download(self):
        return self.name

class Case_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    tag_id = db.Column(db.Integer, index=True)
    case_id = db.Column(db.Integer, index=True)

class Task_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    tag_id = db.Column(db.Integer, index=True)
    task_id = db.Column(db.Integer, index=True)

class Case_Template_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    tag_id = db.Column(db.Integer, index=True)
    case_id = db.Column(db.Integer, index=True)

class Task_Template_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    tag_id = db.Column(db.Integer, index=True)
    task_id = db.Column(db.Integer, index=True)


class Galaxy(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(64))
    uuid = db.Column(db.String(36), index=True)
    version = db.Column(db.Integer, index=True)
    description = db.Column(db.Text)
    icon = db.Column(db.String(64))
    type = db.Column(db.String(64))
    exclude = db.Column(db.Boolean, default=False)
    clusters = db.relationship('Cluster', backref='galaxy', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "name": self.name,
            "uuid": self.uuid,
            "version": self.version,
            "description": self.description,
            "icon": self.icon,
            "exclude": self.exclude,
            "type": self.type
        }
        return json_dict

class Cluster(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(255))
    uuid = db.Column(db.String(36), index=True)
    version = db.Column(db.Integer, index=True)
    description = db.Column(db.Text)
    meta = db.Column(db.Text().with_variant(LONGTEXT(), "mysql", "mariadb"))
    exclude = db.Column(db.Boolean, default=False)
    tag = db.Column(db.String(255))
    galaxy_id = db.Column(db.Integer, db.ForeignKey('galaxy.id', ondelete="CASCADE"))

    def to_json(self):
        json_dict = {
            "id": self.id,
            "name": self.name,
            "uuid": self.uuid,
            "version": self.version,
            "description": self.description,
            "meta": self.meta,
            "exclude": self.exclude,
            "galaxy_id": self.galaxy_id,
            "tag": self.tag
        }
        galaxy = Galaxy.query.get(self.galaxy_id)
        json_dict["icon"] = galaxy.icon
        json_dict["galaxy"] = galaxy.name
        return json_dict
    
    def download(self):
        json_dict = {
            "name": self.name,
            "uuid": self.uuid,
            "version": self.version,
            "description": self.description,
            "meta": self.meta,
            "tag": self.tag
        }
        return json_dict
    

class Case_Galaxy_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    cluster_id = db.Column(db.Integer, index=True)
    case_id = db.Column(db.Integer, index=True)

class Task_Galaxy_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    cluster_id = db.Column(db.Integer, index=True)
    task_id = db.Column(db.Integer, index=True)

class Task_Galaxy(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    galaxy_id = db.Column(db.Integer, index=True)
    task_id = db.Column(db.Integer, index=True)

class Case_Template_Galaxy_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    cluster_id = db.Column(db.Integer, index=True)
    template_id = db.Column(db.Integer, index=True)

class Task_Template_Galaxy(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    galaxy_id = db.Column(db.Integer, index=True)
    template_id = db.Column(db.Integer, index=True)

class Task_Template_Galaxy_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    cluster_id = db.Column(db.Integer, index=True)
    template_id = db.Column(db.Integer, index=True)


class Connector(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(64), index=True)
    description = db.Column(db.Text)
    uuid = db.Column(db.String(36), index=True)
    icon_id = db.Column(db.Integer, index=True)
    instances = db.relationship('Connector_Instance', backref='connector', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "uuid": self.uuid,
            "icon_id": self.icon_id
        }
        return json_dict
    
class Connector_Instance(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(64), index=True)
    url = db.Column(db.String(64), index=True)
    description = db.Column(db.Text)
    uuid = db.Column(db.String(36), index=True)
    connector_id = db.Column(db.Integer, db.ForeignKey('connector.id', ondelete="CASCADE"))
    global_api_key = db.Column(db.String(100), index=True)
    shared_org_id = db.Column(db.Integer, index=True, nullable=True)
    sharing_scope = db.Column(db.String(20), index=True, nullable=False, default="personal", server_default="personal")
    read_only = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())

    @hybrid_property
    def effective_sharing_scope(self):
        if self.sharing_scope in {"personal", "org", "global"}:
            return self.sharing_scope
        if self.shared_org_id is not None:
            return "org"
        return "global" if self.global_api_key else "personal"

    @effective_sharing_scope.expression
    def effective_sharing_scope(cls):
        return sql_case(
            (cls.sharing_scope.in_(("personal", "org", "global")), cls.sharing_scope),
            (cls.shared_org_id.is_not(None), "org"),
            (cls.global_api_key != "", "global"),
            else_="personal",
        )

    def to_json(self):
        json_dict = {
            "id": self.id,
            "name": self.name,
            "url": self.url,
            "description": self.description,
            "uuid": self.uuid,
            "connector_id": self.connector_id,
            "global_api_key": True if self.global_api_key else False,
            "shared_org_id": self.shared_org_id,
            "sharing_scope": self.effective_sharing_scope,
            "read_only": self.read_only
        }
        return json_dict

class Connector_Icon(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(64), index=True, unique=True)
    description = db.Column(db.Text)
    uuid = db.Column(db.String(36), index=True)
    file_icon_id = db.Column(db.Integer, index=True)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "uuid": self.uuid,
            "file_icon_id": self.file_icon_id
        }
        return json_dict

class Icon_File(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(64), index=True, unique=True)
    uuid = db.Column(db.String(36), index=True)

    def to_json(self):
        return {
            "id": self.id, 
            "name": self.name,
            "uuid": self.uuid
        }


class Case_Connector_Instance(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, index=True)
    instance_id = db.Column(db.Integer, index=True)
    identifier = db.Column(db.String(64))
    is_updating_case = db.Column(db.Boolean, default=False)
    last_sync = db.Column(db.DateTime, nullable=True)


class Connector_Sync_Log(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, index=True)
    case_connector_instance_id = db.Column(db.Integer, index=True)
    direction = db.Column(db.String(10))   # 'send' or 'receive'
    timestamp = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    status = db.Column(db.String(10))      # 'success', 'error', 'partial'
    message = db.Column(db.Text, nullable=True)
    objects_synced = db.Column(db.Integer, default=0)
    objects_failed = db.Column(db.Integer, default=0)
    details = db.Column(db.JSON, nullable=True)

    def to_json(self):
        return {
            "id": self.id,
            "case_id": self.case_id,
            "case_connector_instance_id": self.case_connector_instance_id,
            "direction": self.direction,
            "timestamp": self.timestamp.strftime(DATETIME_FORMAT_FULL) if self.timestamp else None,
            "status": self.status,
            "message": self.message,
            "objects_synced": self.objects_synced,
            "objects_failed": self.objects_failed,
            "details": self.details
        }


class Case_Misp_Sync_Schedule(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, index=True)
    case_connector_instance_id = db.Column(db.Integer, index=True)
    direction = db.Column(db.String(10), index=True)  # 'send' or 'receive'
    enabled = db.Column(db.Boolean, default=False, nullable=False)
    interval = db.Column(db.String(20), default="manual", nullable=False)
    on_change = db.Column(db.Boolean, default=False, nullable=False)
    module_name = db.Column(db.String(128), nullable=True)
    payload = db.Column(db.JSON, nullable=True)
    conflict_strategy = db.Column(db.String(30), default="ask", nullable=False)
    last_run_at = db.Column(db.DateTime, nullable=True)
    next_run_at = db.Column(db.DateTime, index=True, nullable=True)
    last_seen_case_modif = db.Column(db.DateTime, nullable=True)
    created_by_id = db.Column(db.Integer, index=True, nullable=True)
    updated_by_id = db.Column(db.Integer, index=True, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))

    __table_args__ = (
        db.UniqueConstraint('case_connector_instance_id', 'direction', name='uq_case_misp_sync_schedule_connector_direction'),
    )

    def to_json(self):
        return {
            "id": self.id,
            "case_id": self.case_id,
            "case_connector_instance_id": self.case_connector_instance_id,
            "direction": self.direction,
            "enabled": self.enabled,
            "interval": self.interval,
            "on_change": self.on_change,
            "module_name": self.module_name,
            "payload": self.payload or {},
            "conflict_strategy": self.conflict_strategy,
            "last_run_at": self.last_run_at.strftime(DATETIME_FORMAT_FULL) if self.last_run_at else None,
            "next_run_at": self.next_run_at.strftime(DATETIME_FORMAT_FULL) if self.next_run_at else None,
            "last_seen_case_modif": self.last_seen_case_modif.strftime(DATETIME_FORMAT_FULL) if self.last_seen_case_modif else None,
            "created_by_id": self.created_by_id,
            "updated_by_id": self.updated_by_id,
            "created_at": self.created_at.strftime(DATETIME_FORMAT_FULL) if self.created_at else None,
            "updated_at": self.updated_at.strftime(DATETIME_FORMAT_FULL) if self.updated_at else None
        }


class Case_Misp_Sync_Conflict(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, index=True)
    case_connector_instance_id = db.Column(db.Integer, index=True)
    direction = db.Column(db.String(10), index=True)
    item_type = db.Column(db.String(30), index=True)  # object, attribute, case, task, report
    local_ref = db.Column(db.Text, nullable=True)
    remote_ref = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), default="pending", index=True, nullable=False)
    base_snapshot = db.Column(db.JSON, nullable=True)
    local_snapshot = db.Column(db.JSON, nullable=True)
    remote_snapshot = db.Column(db.JSON, nullable=True)
    resolution = db.Column(db.String(30), nullable=True)
    resolution_payload = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    resolved_at = db.Column(db.DateTime, nullable=True)
    resolved_by_id = db.Column(db.Integer, index=True, nullable=True)

    def to_json(self):
        return {
            "id": self.id,
            "case_id": self.case_id,
            "case_connector_instance_id": self.case_connector_instance_id,
            "direction": self.direction,
            "item_type": self.item_type,
            "local_ref": self.local_ref,
            "remote_ref": self.remote_ref,
            "status": self.status,
            "base_snapshot": self.base_snapshot or {},
            "local_snapshot": self.local_snapshot or {},
            "remote_snapshot": self.remote_snapshot or {},
            "resolution": self.resolution,
            "resolution_payload": self.resolution_payload or {},
            "created_at": self.created_at.strftime(DATETIME_FORMAT_FULL) if self.created_at else None,
            "resolved_at": self.resolved_at.strftime(DATETIME_FORMAT_FULL) if self.resolved_at else None,
            "resolved_by_id": self.resolved_by_id
        }


class Case_Template_Connector_Instance(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_template_id = db.Column(db.Integer, index=True)
    connector_instance_id = db.Column(db.Integer, index=True)
    identifier = db.Column(db.String(64))

    def to_json(self):
        instance = Connector_Instance.query.get(self.connector_instance_id)
        return {
            "id": self.id, 
            "case_template_id": self.case_template_id,
            "instance": instance.to_json() if instance else None,
            "identifier": self.identifier
        }



class Task_Misp_Object(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    task_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_ID, ondelete="CASCADE"), index=True)
    misp_object_id = db.Column(db.Integer, db.ForeignKey('case__misp__object.id', ondelete="CASCADE"), index=True)

    def to_json(self):
        obj = Case_Misp_Object.query.get(self.misp_object_id)
        attributes_preview = []
        if obj:
            for attribute in obj.attributes.limit(3).all():
                attributes_preview.append(f"{attribute.object_relation}:{attribute.value}")
        task = Task.query.get(self.task_id)
        json_dict = {
            "id": self.id,
            "task_id": self.task_id,
            "task_uuid": task.uuid if task else None,
            "misp_object_id": self.misp_object_id,
            "misp_object_name": obj.name if obj else None,
            "misp_object_template_uuid": obj.template_uuid if obj else None,
            "attributes_preview": attributes_preview,
        }
        return json_dict

    def download(self):
        obj = Case_Misp_Object.query.get(self.misp_object_id)
        task = Task.query.get(self.task_id)
        json_dict = {
            "task_id": self.task_id,
            "task_uuid": task.uuid if task else None,
            "misp_object_name": obj.name if obj else None,
            "misp_object_template_uuid": obj.template_uuid if obj else None,
        }
        return json_dict


class Task_Misp_Attribute(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    task_id = db.Column(db.Integer, db.ForeignKey(FK_TASK_ID, ondelete="CASCADE"), index=True)
    misp_attribute_id = db.Column(db.Integer, db.ForeignKey('misp__attribute.id', ondelete="CASCADE"), index=True)

    def to_json(self):
        attr = Misp_Attribute.query.get(self.misp_attribute_id)
        task = Task.query.get(self.task_id)
        json_dict = {
            "id": self.id,
            "task_id": self.task_id,
            "task_uuid": task.uuid if task else None,
            "misp_attribute_uuid": attr.uuid if attr else None,
            "misp_attribute_id": self.misp_attribute_id,
            "misp_attribute_value": attr.value if attr else None,
            "misp_attribute_type": attr.type if attr else None,
            "misp_attribute_object_relation": attr.object_relation if attr else None,
        }
        return json_dict

    def download(self):
        attr = Misp_Attribute.query.get(self.misp_attribute_id)
        task = Task.query.get(self.task_id)
        json_dict = {
            "task_id": self.task_id,
            "task_uuid": task.uuid if task else None,
            "misp_attribute_uuid": attr.uuid if attr else None
        }
        return json_dict


class User_Connector_Instance(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    user_id = db.Column(db.Integer, index=True)
    instance_id = db.Column(db.Integer, index=True)
    api_key = db.Column(db.String(100), index=True)


class Misp_Module(db.Model):
    """
    List of available modules to use in MISP modules, 
    with their input and description to be able to use them in the different connectors
    """
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(64), index=True, unique=True)
    description = db.Column(db.Text)
    input_attr = db.Column(db.Text)
    version = db.Column(db.String(15))

    def to_json(self):
        json_dict = {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "input_attr": self.input_attr,
            "version": self.version
        }
        return json_dict
    

class Misp_Module_Result(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True, unique=True)
    modules_list = db.Column(db.Text)
    query_enter = db.Column(db.Text)
    input_query = db.Column(db.Text)
    result=db.Column(db.Text)
    nb_errors = db.Column(db.Integer, index=True)
    query_date = db.Column(db.DateTime, index=True)
    user_id = db.Column(db.Integer, index=True)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "uuid": self.uuid,
            "modules": json.loads(self.modules_list),
            "query_enter": json.loads(self.query_enter),
            "input_query": self.input_query,
            "result": json.loads(self.result),
            "nb_errors": self.nb_errors,
            "query_date": self.query_date.strftime(DATETIME_FORMAT_FULL),
            "user_id": self.user_id
        }
        return json_dict
    
    def history_json(self):
        json_dict = {
            "uuid": self.uuid,
            "modules": json.loads(self.modules_list),
            "query": json.loads(self.query_enter),
            "input": self.input_query,
            "query_date": self.query_date.strftime(DATETIME_FORMAT_FULL)
        }
        return json_dict
    

class Configurable_Fields(db.Model):
    """List of elements configurable for modules (api_key,url,...)"""
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(64), index=True, unique=True)

class Misp_Module_Config(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    module_id = db.Column(db.Integer, index=True)
    config_id = db.Column(db.Integer, index=True)
    user_id = db.Column(db.Integer, index=True)
    value = db.Column(db.String(255), index=True)



    
class Custom_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(64), index=True, unique=True)
    color = db.Column(db.String(20), index=True)
    icon = db.Column(db.String(64), index=True, nullable=True)
    is_active = db.Column(db.Boolean, default=True)
    uuid = db.Column(db.String(36), index=True, default=lambda: str(uuid.uuid4()))

    def to_json(self):
        json_dict = {
            "id": self.id,
            "name": self.name,
            "color": self.color,
            "icon": self.icon,
            "is_active": self.is_active,
            "uuid": self.uuid
        }
        return json_dict

    def download(self):
        json_dict = {
            "name": self.name,
            "color": self.color,
            "icon": self.icon,
            "uuid": self.uuid
        }
        return json_dict
        
class Case_Custom_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, index=True)
    custom_tag_id = db.Column(db.Integer, index=True)

class Task_Custom_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    task_id = db.Column(db.Integer, index=True)
    custom_tag_id = db.Column(db.Integer, index=True)

class Case_Template_Custom_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_template_id = db.Column(db.Integer, index=True)
    custom_tag_id = db.Column(db.Integer, index=True)

class Task_Template_Custom_Tags(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    task_template_id = db.Column(db.Integer, index=True)
    custom_tag_id = db.Column(db.Integer, index=True)

class Case_Link_Case(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id_1 = db.Column(db.Integer, index=True)
    case_id_2 = db.Column(db.Integer, index=True)


class Case_Misp_Object(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, index=True)
    uuid = db.Column(db.String(36), index=True, default=lambda: str(uuid.uuid4()))
    source_file_uuid = db.Column(db.String(36), index=True, unique=True)
    template_uuid = db.Column(db.String(36), index=True)
    name = db.Column(db.String(64))
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    last_modif = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    attributes = db.relationship('Misp_Attribute', backref='Case_Misp_Object', lazy='dynamic', cascade=CASCADE_DELETE_ORPHAN)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "case_id": self.case_id,
            "uuid": self.uuid,
            "template_uuid": self.template_uuid,
            "name": self.name,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL),
            "last_modif": self.last_modif.strftime(DATETIME_FORMAT_FULL),
            "references": [
                ref.to_json()
                for ref in Case_Misp_Object_Reference.query.filter_by(source_object_id=self.id, source_attribute_id=None).all()
            ],
            "referenced_by": [
                ref.to_json()
                for ref in Case_Misp_Object_Reference.query.filter_by(referenced_object_id=self.id, referenced_attribute_id=None).all()
            ],
        }
        return json_dict
    
    def download(self):
        json_dict = {
            "uuid": self.uuid,
            "template_uuid": self.template_uuid,
            "name": self.name
        }
        json_dict["attributes"] = [attr.download() for attr in self.attributes]
        json_dict["references"] = [
            ref.download()
            for ref in Case_Misp_Object_Reference.query.filter_by(source_object_id=self.id, source_attribute_id=None).all()
        ]
        return json_dict


class Case_Misp_Object_Reference(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, db.ForeignKey(FK_CASE_ID, ondelete="CASCADE"), index=True)
    source_object_id = db.Column(db.Integer, db.ForeignKey('case__misp__object.id', ondelete="CASCADE"), index=True)
    source_attribute_id = db.Column(db.Integer, db.ForeignKey('misp__attribute.id', ondelete="CASCADE"), index=True)
    referenced_object_id = db.Column(db.Integer, db.ForeignKey('case__misp__object.id', ondelete="CASCADE"), index=True)
    referenced_attribute_id = db.Column(db.Integer, db.ForeignKey('misp__attribute.id', ondelete="CASCADE"), index=True)
    relationship_type = db.Column(db.String(128), index=True)
    comment = db.Column(db.Text, nullable=True)
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    last_modif = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))

    __table_args__ = (
        db.UniqueConstraint(
            'source_object_id',
            'source_attribute_id',
            'referenced_object_id',
            'referenced_attribute_id',
            'relationship_type',
            name='uq_case_misp_object_reference'
        ),
    )

    @staticmethod
    def _attribute_label(attribute):
        if not attribute:
            return None
        parts = []
        if attribute.object_relation:
            parts.append(attribute.object_relation)
        if attribute.type and attribute.type != attribute.object_relation:
            parts.append(attribute.type)
        parts.append(attribute.value)
        return " / ".join(str(part) for part in parts if part)

    @staticmethod
    def _attribute_case_id(attribute):
        if not attribute:
            return None
        if attribute.case_id:
            return attribute.case_id
        if attribute.case_misp_object_id:
            source_object = Case_Misp_Object.query.get(attribute.case_misp_object_id)
            return source_object.case_id if source_object else None
        return None

    def to_json(self):
        source = Case_Misp_Object.query.get(self.source_object_id) if self.source_object_id else None
        source_attr = Misp_Attribute.query.get(self.source_attribute_id) if self.source_attribute_id else None
        referenced = Case_Misp_Object.query.get(self.referenced_object_id) if self.referenced_object_id else None
        referenced_attr = Misp_Attribute.query.get(self.referenced_attribute_id) if self.referenced_attribute_id else None
        source_type = "attribute" if self.source_attribute_id else "object"
        referenced_type = "attribute" if self.referenced_attribute_id else "object"
        return {
            "id": self.id,
            "case_id": self.case_id,
            "source_type": source_type,
            "source_object_id": self.source_object_id,
            "source_object_uuid": source.uuid if source else None,
            "source_object_name": source.name if source else None,
            "source_object_template_uuid": source.template_uuid if source else None,
            "source_attribute_id": self.source_attribute_id,
            "source_attribute_uuid": source_attr.uuid if source_attr else None,
            "source_attribute_value": source_attr.value if source_attr else None,
            "source_attribute_type": source_attr.type if source_attr else None,
            "source_attribute_object_relation": source_attr.object_relation if source_attr else None,
            "source_attribute_label": self._attribute_label(source_attr),
            "referenced_type": referenced_type,
            "referenced_object_id": self.referenced_object_id,
            "referenced_object_uuid": referenced.uuid if referenced else None,
            "referenced_object_name": referenced.name if referenced else None,
            "referenced_object_template_uuid": referenced.template_uuid if referenced else None,
            "referenced_attribute_id": self.referenced_attribute_id,
            "referenced_attribute_uuid": referenced_attr.uuid if referenced_attr else None,
            "referenced_attribute_value": referenced_attr.value if referenced_attr else None,
            "referenced_attribute_type": referenced_attr.type if referenced_attr else None,
            "referenced_attribute_object_relation": referenced_attr.object_relation if referenced_attr else None,
            "referenced_attribute_label": self._attribute_label(referenced_attr),
            "relationship_type": self.relationship_type,
            "comment": self.comment or "",
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL) if self.creation_date else None,
            "last_modif": self.last_modif.strftime(DATETIME_FORMAT_FULL) if self.last_modif else None,
        }

    def download(self):
        source = Case_Misp_Object.query.get(self.source_object_id) if self.source_object_id else None
        source_attr = Misp_Attribute.query.get(self.source_attribute_id) if self.source_attribute_id else None
        referenced = Case_Misp_Object.query.get(self.referenced_object_id) if self.referenced_object_id else None
        referenced_attr = Misp_Attribute.query.get(self.referenced_attribute_id) if self.referenced_attribute_id else None
        return {
            "source_type": "attribute" if self.source_attribute_id else "object",
            "source_object_uuid": source.uuid if source else None,
            "source_object_name": source.name if source else None,
            "source_object_template_uuid": source.template_uuid if source else None,
            "source_attribute_uuid": source_attr.uuid if source_attr else None,
            "source_attribute_value": source_attr.value if source_attr else None,
            "source_attribute_type": source_attr.type if source_attr else None,
            "source_attribute_object_relation": source_attr.object_relation if source_attr else None,
            "referenced_type": "attribute" if self.referenced_attribute_id else "object",
            "referenced_object_uuid": referenced.uuid if referenced else None,
            "referenced_object_name": referenced.name if referenced else None,
            "referenced_object_template_uuid": referenced.template_uuid if referenced else None,
            "referenced_attribute_uuid": referenced_attr.uuid if referenced_attr else None,
            "referenced_attribute_value": referenced_attr.value if referenced_attr else None,
            "referenced_attribute_type": referenced_attr.type if referenced_attr else None,
            "referenced_attribute_object_relation": referenced_attr.object_relation if referenced_attr else None,
            "relationship_type": self.relationship_type,
            "comment": self.comment or "",
        }


class Misp_Attribute(db.Model):
    __table_args__ = (
        db.Index("ix_misp__attribute_value", "value", mysql_length=191, mariadb_length=191),
    )

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_misp_object_id = db.Column(db.Integer, db.ForeignKey('case__misp__object.id', ondelete="CASCADE"))
    case_id = db.Column(db.Integer, index=True)  # set for standalone attributes (case_misp_object_id is NULL)
    uuid = db.Column(db.String(36), index=True, default=lambda: str(uuid.uuid4()))
    value = db.Column(db.Text())
    type = db.Column(db.String(64), index=True)
    object_relation = db.Column(db.String(64), index=True)
    first_seen = db.Column(db.DateTime, index=True)
    last_seen = db.Column(db.DateTime, index=True)
    comment = db.Column(db.Text, nullable=True)
    ids_flag = db.Column(db.Boolean)
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    last_modif = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    disable_correlation = db.Column(db.Boolean, default=True)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "case_misp_object_id": self.case_misp_object_id,
            "case_id": self.case_id,
            "uuid": self.uuid,
            "value": self.value,
            "type": self.type,
            "object_relation": self.object_relation,
            "first_seen": self.first_seen, # Added to the dict here in case of empty
            "last_seen": self.last_seen,   # Added to the dict here in case of empty
            "comment": self.comment,
            "ids_flag": self.ids_flag,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL),
            "last_modif": self.last_modif.strftime(DATETIME_FORMAT_FULL),
            "disable_correlation": self.disable_correlation,
            # Flag: attribute is standalone (not attached to a MISP object)
            "standalone": True if (self.case_misp_object_id is None and self.case_id is not None) else False,
        }

        if self.first_seen:
            json_dict["first_seen"] = self.first_seen.strftime(DATETIME_FORMAT_FULL)
        if self.last_seen:
            json_dict["last_seen"] = self.last_seen.strftime(DATETIME_FORMAT_FULL)

        return json_dict
    
    def download(self):
        json_dict = {
            "uuid": self.uuid,
            "value": self.value,
            "type": self.type,
            "object_relation": self.object_relation,
            "first_seen": self.first_seen, # Added to the dict here in case of empty
            "last_seen": self.last_seen,   # Added to the dict here in case of empty
            "comment": self.comment,
            "ids_flag": self.ids_flag,
            "disable_correlation": self.disable_correlation
        }

        if self.first_seen:
            json_dict["first_seen"] = self.first_seen.strftime('%Y-%m-%dT%H:%M')
        if self.last_seen:
            json_dict["last_seen"] = self.last_seen.strftime('%Y-%m-%dT%H:%M')
        # Include standalone flag in exported/downloaded representation as well
        json_dict["standalone"] = True if (self.case_misp_object_id is None and self.case_id is not None) else False
        return json_dict

class Misp_Object_Instance_Uuid(db.Model):
    # UUID of an object on a misp instance
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    instance_id = db.Column(db.Integer, index=True)
    misp_object_id = db.Column(db.Integer, index=True)
    object_instance_uuid = db.Column(db.String(36), index=True)
    case_id = db.Column(db.Integer, index=True)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "misp_object_id": self.misp_object_id,
            "instance_id": self.instance_id,
            "object_instance_uuid": self.object_instance_uuid,
            "case_id": self.case_id
        }

        return json_dict
    
class Misp_Attribute_Instance_Uuid(db.Model):
    # UUID of an attribute on a misp instance
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    instance_id = db.Column(db.Integer, index=True)
    misp_attribute_id = db.Column(db.Integer, index=True)
    attribute_instance_uuid = db.Column(db.String(36), index=True)
    case_id = db.Column(db.Integer, index=True)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "misp_attribute_id": self.misp_attribute_id,
            "instance_id": self.instance_id,
            "attribute_instance_uuid": self.attribute_instance_uuid,
            "case_id": self.case_id
        }

        return json_dict
    

class Note_Template_Model(db.Model):
    """
    Note_Template_Model is a template for notes.
    """
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True, default=lambda: str(uuid.uuid4()))
    author = db.Column(db.Integer, index=True)
    title = db.Column(db.String(255))
    description = db.Column(db.Text)
    content = db.Column(db.Text)
    params = db.Column(db.JSON)
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    last_modif = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc), onupdate=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    version = db.Column(db.Integer, index=True) # Keep an history of all version so case with old version can keep there notes
    # Will change the version only if params have changes
    # Stay in same version if content change without adding or modifying params

    def to_json(self):
        json_dict = {
            "id": self.id,
            "uuid": self.uuid,
            "author": self.author,
            "title": self.title,
            "description": self.description,
            "content": self.content,
            "version": self.version or 1,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL),
            "last_modif": self.last_modif.strftime(DATETIME_FORMAT_FULL),
            "params": self.params
        }

        return json_dict


class Template_Repository(db.Model):
    __tablename__ = 'template__repository'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    uuid = db.Column(db.String(36), index=True, unique=True, default=lambda: str(uuid.uuid4()))
    name = db.Column(db.String(256), index=True, nullable=False)
    description = db.Column(db.Text)
    url = db.Column(db.String(512), nullable=True)
    local_path = db.Column(db.String(512))
    version = db.Column(db.Integer)
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))
    entries = db.relationship("Template_Repository_Entry", backref="repository", lazy="dynamic", cascade=CASCADE_DELETE_ORPHAN)

    def to_json(self):
        return {
            "id": self.id,
            "uuid": self.uuid,
            "name": self.name,
            "description": self.description,
            "url": self.url,
            "local_path": self.local_path,
            "version": self.version,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL) if self.creation_date else None,
        }


class Template_Repository_Entry(db.Model):
    __tablename__ = 'template__repository_entry'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    repository_id = db.Column(db.Integer, db.ForeignKey('template__repository.id', ondelete='CASCADE'), index=True)
    uuid = db.Column(db.String(36), index=True)
    title = db.Column(db.String(256))
    type = db.Column(db.String(8), index=True)   # 'case' | 'task'
    version = db.Column(db.Integer)
    description = db.Column(db.Text)
    download_url = db.Column(db.String(512))
    remote_sha = db.Column(db.String(64))
    parent_case_uuid = db.Column(db.String(36), nullable=True, index=True)
    parent_case_title = db.Column(db.String(256), nullable=True)
    last_synced = db.Column(db.DateTime, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))

    def to_json(self):
        return {
            "id": self.id,
            "repository_id": self.repository_id,
            "uuid": self.uuid,
            "title": self.title,
            "type": self.type,
            "version": self.version,
            "description": self.description,
            "download_url": self.download_url,
            "remote_sha": self.remote_sha,
            "parent_case_uuid": self.parent_case_uuid,
            "parent_case_title": self.parent_case_title,
            "last_synced": self.last_synced.strftime(DATETIME_FORMAT_FULL) if self.last_synced else None,
        }


class Case_Note_Template_Model(db.Model):
    """
    Case_Note_Template_Model is a note created from a Note_Template_Model for a specific case.
    """
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, index=True)
    note_template_id = db.Column(db.Integer, index=True)
    values = db.Column(db.JSON)
    content = db.Column(db.Text)

    def to_json(self):
        json_dict = {
            "id": self.id,
            "case_id": self.case_id,
            "note_template_id": self.note_template_id,
            "values": self.values,
            "content": self.content
        }

        return json_dict


class Case_Timeline_Event(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, index=True)
    date_text = db.Column(db.String(64), nullable=False)
    date_parsed = db.Column(db.DateTime, nullable=True)
    description = db.Column(db.Text, nullable=False)
    additional_note = db.Column(db.Text, nullable=True)
    misp_object_id = db.Column(db.Integer, nullable=True)
    file_id = db.Column(db.Integer, db.ForeignKey('file.id', ondelete="CASCADE"), nullable=True, index=True)
    creation_date = db.Column(db.DateTime, index=True, default=lambda: datetime.datetime.now(tz=datetime.timezone.utc))

    def to_json(self):
        file = File.query.get(self.file_id) if self.file_id else None
        json_dict = {
            "id": self.id,
            "case_id": self.case_id,
            "date_text": self.date_text,
            "date_parsed": self.date_parsed.strftime(DATETIME_FORMAT_FULL) if self.date_parsed else None,
            "description": self.description,
            "additional_note": self.additional_note,
            "misp_object_id": self.misp_object_id,
            "file_id": self.file_id,
            "file": file.to_json() if file else None,
            "creation_date": self.creation_date.strftime(DATETIME_FORMAT_FULL)
        }
        return json_dict


class Case_Timeline_Event_Link(db.Model):
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    case_id = db.Column(db.Integer, index=True)
    source_event_id = db.Column(db.Integer, db.ForeignKey('case__timeline__event.id', ondelete="CASCADE"))
    target_event_id = db.Column(db.Integer, db.ForeignKey('case__timeline__event.id', ondelete="CASCADE"))
    label = db.Column(db.String(128), nullable=True)

    def to_json(self):
        return {
            "id": self.id,
            "case_id": self.case_id,
            "source_event_id": self.source_event_id,
            "target_event_id": self.target_event_id,
            "label": self.label
        }


login_manager.anonymous_user = AnonymousUser

def session_user_id(value):
    """Extract an ID for session housekeeping only; this does not authenticate it."""
    if not isinstance(value, (str, int)):
        return None
    identifier = str(value).partition(':')[0]
    if not identifier.isascii() or not identifier.isdecimal() or len(identifier) > 19:
        return None
    number = int(identifier)
    return number if 0 < number <= 2**63 - 1 else None


@login_manager.user_loader
def load_user(user_id):
    # Reject legacy bare IDs even in server-side sessions: Flask-Login can copy
    # an old remember cookie into the session before calling this loader.
    if not isinstance(user_id, str) or not user_id.isascii():
        return None
    identifier, separator, token = user_id.partition(':')
    uid = session_user_id(identifier)
    if uid is None or not separator or len(token) != 64:
        return None
    user = db.session.get(User, uid)
    if user is not None and hmac.compare_digest(user_id, user.get_id()):
        return user
    return None
