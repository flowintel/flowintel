import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from hmac import compare_digest
from html import unescape
from itertools import islice
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import unquote

from flask import abort, current_app, redirect, url_for
from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.utils import secure_filename

from ..db_class.db import Case, Case_Note_Template_Model, Case_Timeline_Event, File, Note, Task
from ..extensions import db
from ..utils.logger import flowintel_log
from ..utils.note_raster import DEFAULT_FILE_UPLOAD_LIMIT, IMAGE_ERRORS, raster_png
from . import common_core as CommonModel


FILE_FOLDER = Path(CommonModel.UPLOAD_FOLDER) / 'files'
IMAGE_UUID = r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'
IMAGE_LINK = re.compile(
    rf'/note_images/({IMAGE_UUID})(?![0-9a-f-])',
    re.IGNORECASE,
)
ATTACHMENT_LINK = re.compile(r'/case/(?:[^/]+/download_case_file|task/[^/]+/download_file)/([0-9]+)(?![0-9])')
IMAGE_SOURCE_URL = re.compile(r'''(?:https?://|data:image/|(?<=["'(])(?:/|\.{1,2}/))[^\s<>"']+''', re.IGNORECASE)
LEGACY_IMPORTED_IMAGE = re.compile(rf'!\[Image\]\(/case/note_images/({IMAGE_UUID})\)', re.IGNORECASE)
DRAFT_IMAGE_TOKEN = re.compile(rf'({IMAGE_UUID})\.([A-Za-z0-9_-]{{43}})')
RETIRED_IMAGE_NAME = re.compile(rf'\.({IMAGE_UUID})\.deleting')
DRAFT_IMAGE_LIFETIME = timedelta(days=1)
CLEANUP_BATCH_SIZE = 100


def _utc_now():
    # The expiry column stores UTC timestamps without timezone information.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def draft_image_expiration():
    return _utc_now() + DRAFT_IMAGE_LIFETIME


def _note_url_text(markdown):
    if not isinstance(markdown, str) or not markdown:
        return ''
    return unquote(unescape(markdown)).replace(r'\/', '/').replace(r'\-', '-').replace(r'\_', '_')


def note_image_ids(markdown, *, include_file_links=False):
    text = _note_url_text(markdown)
    image_ids = {match.lower() for match in IMAGE_LINK.findall(text)}
    if include_file_links:
        image_ids.update(_linked_note_image_ids(text))
    return image_ids


def _attachment_link_ids(text):
    ids = set()
    for match in ATTACHMENT_LINK.findall(text):
        digits = match.lstrip('0')
        if digits and len(digits) <= 19:
            file_id = int(digits)
            if file_id < 2 ** 63:
                ids.add(file_id)
    return ids


def _linked_note_image_ids(text):
    attachment_ids = _attachment_link_ids(text)
    if not attachment_ids:
        return set()
    return set(db.session.scalars(select(File.uuid).where(
        File.id.in_(attachment_ids), File.is_note_image.is_(True),
    )))


def target_note_texts(case, task=None):
    if task:
        return db.session.scalars(select(Note.note).where(Note.task_id == task.id)).all()
    return [case.notes]


def note_image_sources(notes, *, include_urls=False):
    """Find visible files already used by the target's saved notes."""
    images = set()
    attachments = set()
    sources = set()
    for markdown in notes:
        text = _note_url_text(markdown)
        images.update(match.lower() for match in IMAGE_LINK.findall(text))
        attachments.update(_attachment_link_ids(text))
        if include_urls:
            for url in IMAGE_SOURCE_URL.findall(text):
                for candidate in {url, url.rstrip(')')}:
                    sources.add('url:' + sha256(candidate.encode()).hexdigest())
    if images:
        imported_sources = db.session.scalars(select(File.note_image_source).where(
            File.uuid.in_(images), File.is_note_image.is_(True), File.note_image_source.is_not(None),
        ))
        sources.update(imported_sources)
    return images, attachments, sources


def files_in_notes(files, notes):
    if not files:
        return set()
    images, attachments, sources = note_image_sources(
        notes, include_urls=any((file.note_image_source or '').startswith('url:') for file in files),
    )
    used = {
        file.id for file in files
        if file.uuid in images or file.id in attachments
        or ('file:' + (file.uuid or '')) in sources or file.note_image_source in sources
    }
    return used | set(_legacy_imported_images([file for file in files if file.id not in used], notes))


@lru_cache(maxsize=256)
def _legacy_source_digest(path, _file_version, limit):
    with path.open('rb') as stream:
        return sha256(raster_png(stream, limit=limit)).digest()


def _legacy_imported_images(files, notes):
    """Match earlier PNG imports whose File rows predate source tracking."""
    if not files:
        return {}
    image_ids = {match.lower() for note in notes
                 for match in LEGACY_IMPORTED_IMAGE.findall(_note_url_text(note))}
    if not image_ids:
        return {}
    originals = {}
    for file in files:
        if not file.is_note_image and file.name and re.fullmatch(IMAGE_UUID, file.uuid or ''):
            name = (secure_filename(Path(file.name).stem) or 'image')[:60] + '.png'
            originals.setdefault(name, []).append(file)
    if not originals:
        return {}
    imports = db.session.scalars(select(File).where(
        File.uuid.in_(image_ids), File.name.in_(originals), File.is_note_image.is_(True),
        File.note_image_source.is_(None),
    ))
    limit = current_app.config.get('FILE_UPLOAD_MAX_SIZE', DEFAULT_FILE_UPLOAD_LIMIT)
    matches = {}
    converted = {}
    for image in imports:
        try:
            with (Path(FILE_FOLDER) / image.uuid).open('rb') as stream:
                data = stream.read(limit + 1)
            if len(data) > limit:
                continue
        except OSError:
            continue
        digest = sha256(data).digest()
        for original in originals[image.name]:
            if original.id not in converted:
                try:
                    path = Path(FILE_FOLDER) / original.uuid
                    stat = path.stat()
                    converted[original.id] = _legacy_source_digest(path, (stat.st_mtime_ns, stat.st_size), limit)
                except IMAGE_ERRORS:
                    converted[original.id] = None
            if converted[original.id] == digest:
                matches.setdefault(original.id, set()).add(image.uuid)
    return matches


def listed_files_json(files, notes):
    files = files.filter(File.is_listed).all()
    in_note = files_in_notes(files, notes)
    return [dict(file.to_json(), in_note=file.id in in_note) for file in files]


def listable_note_images(case, task=None):
    notes = target_note_texts(case, task)
    image_ids = {image_id for note in notes for image_id in note_image_ids(note, include_file_links=True)}
    if not image_ids:
        return {}
    files = task.files if task else case.files
    hidden = files.filter(File.uuid.in_(image_ids), File.is_note_image.is_(True),
                          File.note_image_listed.is_(False)).all()
    originals = {image.note_image_source.removeprefix('file:') for image in hidden
                 if (image.note_image_source or '').startswith('file:')}
    listed_originals = set(db.session.scalars(select(File.uuid).where(
        File.uuid.in_(originals), File.is_listed,
    ))) if originals else set()
    legacy_copies = set()
    if any(not image.note_image_source for image in hidden):
        for copies in _legacy_imported_images(files.filter(File.is_listed).all(), notes).values():
            legacy_copies.update(copies)
    return {image.uuid: image for image in hidden
            if image.uuid not in legacy_copies
            and (image.note_image_source or '').removeprefix('file:') not in listed_originals}


def _draft_token_digest(secret, user_id):
    return sha256(f'{user_id}:{secret}'.encode()).hexdigest()


def create_draft_image_token(image_uuid, user_id):
    secret = token_urlsafe(32)
    return f'{image_uuid}.{secret}', _draft_token_digest(secret, user_id)


def draft_image_digests(tokens, user_id):
    if not isinstance(tokens, list):
        return {}

    digests = {}
    for token in tokens:
        match = DRAFT_IMAGE_TOKEN.fullmatch(token) if isinstance(token, str) else None
        if match:
            image_uuid, secret = match.groups()
            digests[image_uuid] = _draft_token_digest(secret, user_id)
    return digests


def _matches_draft(file, digests, owner):
    return ((file.case_id, file.task_id) == owner and file.note_draft_token_digest
            and compare_digest(file.note_draft_token_digest, digests.get(file.uuid, '')))


def renew_note_image_drafts(draft_digests, owner):
    if not draft_digests:
        return

    expires_at = draft_image_expiration()
    for file in lock_note_images(draft_digests):
        if _matches_draft(file, draft_digests, owner):
            file.note_draft_expires_at = expires_at
    db.session.commit()


def lock_note_row(row):
    """Lock and refresh the note, returning None if it was deleted."""
    model = type(row)
    match = (model.id == row.id, model.uuid == row.uuid)
    if db.session.get_bind().dialect.name == 'sqlite':
        # SQLite has no row locks. A write acquires its transaction-wide writer lock.
        db.session.execute(update(model).where(*match).values(id=model.id))
    return db.session.scalar(
        select(model).where(*match).with_for_update().execution_options(populate_existing=True)
    )


def lock_note_images(image_ids):
    """Serialize newly saved references with cleanup of the same files."""
    if not image_ids:
        return []
    return _lock_note_image_rows(File.uuid.in_(image_ids))


def _lock_note_image_rows(scope):
    match = (File.is_note_image.is_(True), scope)
    if db.session.get_bind().dialect.name == 'sqlite':
        db.session.execute(update(File).where(*match).values(is_note_image=File.is_note_image)
                           .execution_options(synchronize_session=False))
    return db.session.scalars(
        select(File).where(*match).order_by(File.uuid).with_for_update().execution_options(populate_existing=True)
    ).all()


def lock_note_image_owner(case, task=None):
    """Lock files, notes and their owners in the note writer's order."""
    task_ids = select(Task.id).where(Task.case_id == case.id)
    if task:
        file_scope = File.task_id == task.id
        note_scope = Note.task_id == task.id
    else:
        file_scope = or_(File.case_id == case.id, File.task_id.in_(task_ids))
        note_scope = Note.task_id.in_(task_ids)
    _lock_note_image_rows(file_scope)
    db.session.scalars(select(Note.id).where(note_scope).with_for_update()).all()
    if not lock_note_row(case) or (task and (not lock_note_row(task) or task.case_id != case.id)):
        return None
    # Include uploads that committed before the parent locks were taken.
    files = _lock_note_image_rows(file_scope)
    notes = db.session.scalars(select(Note.note).where(note_scope).with_for_update()).all()
    return files, notes


def retain_owner_note_images(files, case, *, org_ids=(), published_ids=(), deleting_case=False):
    """Keep candidates reachable until the saved-note scan can run after deletion."""
    for file in files:
        previous = dict(file.note_image_previous_owner or {})
        if file.task:
            previous.update(task_id=file.task.id, task_uuid=file.task.uuid)
        previous['published'] = file.uuid in published_ids or previous.get('published', False)
        if deleting_case:
            previous.update(case_id=case.id, org_ids=list(org_ids), public=not case.is_private and previous['published'])
        file.note_image_previous_owner = previous
        file.task_id = None
        file.case_id = None if deleting_case else case.id
        file.note_draft_token_digest = None
        file.note_draft_expires_at = None
    db.session.flush()
    return {file.uuid for file in files}


def lock_note_image_references(markdown):
    """Lock inline links and Files downloads before committing a note that uses them."""
    image_ids = note_image_ids(markdown)
    with db.session.no_autoflush:
        lock_note_images(image_ids | _linked_note_image_ids(_note_url_text(markdown)))
    return image_ids


def _possible_image_notes(column):
    # Include escaped URL forms as well as ordinary Markdown and HTML links.
    return select(column).where(or_(
        column.contains('note_images', autoescape=True), column.contains('download_', autoescape=True),
        column.contains('%', autoescape=True), column.contains('&'), column.contains('\\', autoescape=True),
    ))


def image_referenced_in_case(case, image_uuid):
    if image_uuid in note_image_ids(case.notes):
        return True
    task_notes = _possible_image_notes(Note.note).join(Task).where(Task.case_id == case.id)
    return any(image_uuid in note_image_ids(text) for text in db.session.scalars(task_notes))


def case_note_image_ids(case):
    image_ids = note_image_ids(case.notes)
    task_notes = _possible_image_notes(Note.note).join(Task).where(Task.case_id == case.id)
    for text in db.session.scalars(task_notes):
        image_ids.update(note_image_ids(text))
    return image_ids


def image_case(file):
    return file.task.case if file.task else file.case


def can_access_image_owner(file, user):
    case = image_case(file)
    if case:
        return user.is_admin() or CommonModel.get_present_in_case(case.id, user)
    previous = file.note_image_previous_owner or {}
    return bool(previous.get('case_id')) and (user.is_admin() or user.org_id in previous['org_ids'])


def can_view_note_image(file, user):
    case = image_case(file)
    previous = file.note_image_previous_owner or {}
    if not case and not previous.get('case_id'):
        return False
    if can_access_image_owner(file, user):
        return True
    if case:
        if case.is_private:
            return False
        if image_referenced_in_case(case, file.uuid):
            return True
        retained = previous.get('published')
    else:
        retained = previous.get('public')
    return bool(retained and image_has_saved_reference(file))


def retained_image_download(file, owner_kind, owner_id, user):
    if not file or not file.is_note_image or not file.note_image_previous_owner:
        return None
    previous = file.note_image_previous_owner
    expected_id = previous.get(f'{owner_kind}_id')
    expected_uuid = previous.get('task_uuid') if owner_kind == 'task' else None
    matches_id = expected_id is not None and str(expected_id) == owner_id.lstrip('0')
    matches_uuid = expected_uuid is not None and expected_uuid == owner_id
    if not (matches_id or matches_uuid):
        return None
    if not can_access_image_owner(file, user):
        abort(403)
    return redirect(url_for('case.view_note_image', image_uuid=file.uuid))


def _referenced_images(files):
    image_ids = {file.uuid for file in files}
    attachment_ids = {file.id: file.uuid for file in files}
    referenced = set()
    for column in (Case.notes, Note.note, Case_Note_Template_Model.content):
        query = _possible_image_notes(column)
        for text in db.session.scalars(query):
            text = _note_url_text(text)
            referenced.update({match.lower() for match in IMAGE_LINK.findall(text)} & image_ids)
            referenced.update(attachment_ids[file_id] for file_id in _attachment_link_ids(text) if file_id in attachment_ids)
            if referenced == image_ids:
                return referenced
    return referenced


def image_has_saved_reference(file):
    return bool(_referenced_images([file]))


def delete_unreferenced_note_images(image_ids, user, *, draft_digests=None, draft_owner=None):
    """Delete unused saved or draft attachments after checking committed notes."""
    if not image_ids and not draft_digests:
        return []

    from .TaskCore import TaskModel

    try:
        draft_digests = draft_digests or {}
        candidates = lock_note_images(image_ids.union(draft_digests))
        confirmed_drafts = {file.uuid for file in candidates if _matches_draft(file, draft_digests, draft_owner)}
        files = []
        for file in candidates:
            if user.read_only() or (file.uuid not in image_ids and file.uuid not in confirmed_drafts):
                continue
            task = file.task
            case = image_case(file)
            if not (can_access_image_owner(file, user) or (not case and file.note_image_previous_owner)):
                continue
            if task and TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(user):
                continue
            files.append(file)
        return _delete_locked_note_images(files, confirmed_drafts, user.email)
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Could not check permissions for note image cleanup')
        return []


def _delete_locked_note_images(files, finished_drafts, actor):
    staged = []
    deleted = []
    try:
        referenced = _referenced_images(files) if files else set()
        for file in files:
            if file.uuid in referenced:
                if file.uuid in finished_drafts:
                    file.note_draft_token_digest = None
                    file.note_draft_expires_at = None
                continue

            path = Path(FILE_FOLDER) / file.uuid
            retired = path.with_name(f'.{file.uuid}.deleting')
            try:
                path.replace(retired)
                staged.append((path, retired))
            except FileNotFoundError:
                if retired.exists():
                    staged.append((path, retired))
            except OSError:
                current_app.logger.exception('Could not remove unused note image %s', file.uuid)
                continue

            # Preserve the event itself if the analyst linked the file into a timeline.
            db.session.execute(update(Case_Timeline_Event).where(
                Case_Timeline_Event.file_id == file.id
            ).values(file_id=None))
            previous = file.note_image_previous_owner or {}
            case_id = file.task.case_id if file.task else (file.case_id or previous.get('case_id'))
            deleted.append((file.id, case_id, file.task_id))
            db.session.delete(file)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        for path, retired in staged:
            try:
                retired.replace(path)
            except OSError:
                current_app.logger.exception('Could not restore note image %s', path.name)
        current_app.logger.exception('Could not clean up note images')
        return []

    for _, retired in staged:
        try:
            retired.unlink(missing_ok=True)
        except OSError:
            current_app.logger.exception('Could not delete retired note image %s', retired.name)
    for file_id, case_id, task_id in deleted:
        flowintel_log('audit', 200, 'Unused note image deleted', User=actor,
                      CaseId=case_id, TaskId=task_id, FileId=file_id)
    return [file_id for file_id, _, _ in deleted]


def _recover_retired_note_images():
    """Complete interrupted deletes, or restore the bytes if the DB row survived."""
    retired_paths = ((match[1], path) for path in Path(FILE_FOLDER).glob('.*.deleting')
                     if (match := RETIRED_IMAGE_NAME.fullmatch(path.name)))
    while batch := dict(islice(retired_paths, CLEANUP_BATCH_SIZE)):
        existing = {file.uuid for file in lock_note_images(batch)}
        for image_uuid, retired in batch.items():
            try:
                path = retired.with_name(image_uuid)
                if image_uuid in existing and not path.exists():
                    retired.replace(path)
                else:
                    retired.unlink(missing_ok=True)
            except FileNotFoundError:
                # Another cleanup finished removing or restoring this file.
                continue
            except OSError:
                current_app.logger.exception('Could not recover staged note image %s', image_uuid)
        db.session.commit()


def reap_expired_note_image_drafts():
    """Reap expired drafts and unused images retained after owner deletion."""
    _recover_retired_note_images()
    cutoff = _utc_now()
    last_id = 0
    deleted = 0
    while True:
        batch = db.session.execute(select(File.id, File.uuid).where(
            File.id > last_id, File.is_note_image.is_(True),
            or_(File.note_image_previous_owner.is_not(None),
                File.note_draft_expires_at <= cutoff),
        ).order_by(File.id).limit(CLEANUP_BATCH_SIZE)).all()
        # Start a fresh transaction before locking so the saved-note scan sees recent writes.
        db.session.rollback()
        if not batch:
            return deleted
        last_id = batch[-1].id
        files = [file for file in lock_note_images([row.uuid for row in batch])
                 if file.note_image_previous_owner
                 or (file.note_draft_token_digest and file.note_draft_expires_at
                     and file.note_draft_expires_at <= cutoff)]
        deleted += len(_delete_locked_note_images(files, {file.uuid for file in files}, 'note-image maintenance'))
