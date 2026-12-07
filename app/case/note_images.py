import datetime
from io import BytesIO
from pathlib import Path
import re
from uuid import UUID, uuid4

from flask import abort, current_app, request, send_file, url_for
from flask_login import current_user, login_required
from PIL import Image
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from . import common_core as CommonModel
from . import note_image_core
from .case import case_blueprint
from .TaskCore import TaskModel
from ..db_class.db import Case, File
from ..decorators import editor_required
from ..extensions import db
from ..utils.logger import flowintel_log
from ..utils.note_raster import (
    DEFAULT_FILE_UPLOAD_LIMIT, IMAGE_ERRORS, NOTE_IMAGE_FORMATS, NOTE_IMAGE_MAX_PIXELS, raster_png,
)
from ..utils.utils import validate_file_size


NOTE_IMAGE_MIME_TYPES = {mime for mime, _ in NOTE_IMAGE_FORMATS.values()}
MULTIPART_OVERHEAD = 64 * 1024


@case_blueprint.before_app_request
def _limit_note_image_request():
    if request.endpoint not in ('case.upload_note_image', 'case.attach_note_image'):
        return

    file_limit = current_app.config.get('FILE_UPLOAD_MAX_SIZE', DEFAULT_FILE_UPLOAD_LIMIT)
    body_limit = file_limit + MULTIPART_OVERHEAD
    if request.max_content_length is not None:
        body_limit = min(body_limit, request.max_content_length)
    request.max_content_length = body_limit
    # Allow one image, an optional form CSRF token, and a source fingerprint for copies.
    form_limit = request.max_form_parts
    parts = 3 if request.endpoint == 'case.attach_note_image' else 2
    request.max_form_parts = parts if form_limit is None else min(form_limit, parts)
    if request.content_length is not None and request.content_length > body_limit:
        return {'message': 'Image upload exceeds the request size limit'}, 413


def _store_note_image(case, task, upload, mime_type, extension, *, inline=True, source=None):
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    name = secure_filename(Path(upload.filename).stem) or 'image'
    image_uuid = str(uuid4())
    draft_token, draft_token_digest = (note_image_core.create_draft_image_token(image_uuid, current_user.id)
                                       if inline else (None, None))
    image = File(
        name=name[:64 - len(extension)] + extension,
        task_id=task.id if task else None,
        case_id=None if task else case.id,
        uuid=image_uuid,
        upload_date=now,
        file_type=mime_type,
        is_note_image=inline,
        note_draft_token_digest=draft_token_digest,
        note_draft_expires_at=note_image_core.draft_image_expiration() if inline else None,
        note_image_source=source,
    )
    path = Path(note_image_core.FILE_FOLDER) / image.uuid
    written = False
    try:
        # A deletion must either see this upload or finish before we write its bytes.
        if not note_image_core.lock_note_row(case) or (
            task and (not note_image_core.lock_note_row(task) or task.case_id != case.id)
        ):
            db.session.rollback()
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as output:
            written = True
            upload.save(output)
            image.file_size = output.tell()
        case.last_modif = now
        if task:
            task.last_modif = now
        db.session.add(image)
        db.session.commit()
    except (OSError, SQLAlchemyError):
        current_app.logger.exception('Could not store note image')
        db.session.rollback()
        if written:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                current_app.logger.exception('Could not remove incomplete note image')
        return None

    try:
        label = f"task '{task.title}'" if task else f"case '{case.title}'"
        CommonModel.save_history(case.uuid, current_user, f'Note image added for {label}')
    except OSError:
        current_app.logger.exception('Could not write note image upload to case history')
    return image, draft_token


def _note_image_write_target(cid, tid):
    case = db.session.get(Case, cid)
    if not case:
        return None, None, ({'message': 'Case not found'}, 404)
    if not (current_user.is_admin() or CommonModel.get_present_in_case(cid, current_user)):
        return None, None, ({'message': 'Permission denied'}, 403)

    task = None
    if tid is not None:
        task = CommonModel.get_task(tid)
        if not task or task.case_id != cid:
            return None, None, ({'message': 'Task not found'}, 404)
        if TaskModel.is_task_restricted(task) and not TaskModel.can_edit_requested_task(current_user):
            return None, None, ({'message': 'Task in restricted status can only be modified by Admin, Case Admin or Queue Admin'}, 403)
    return case, task, None


@case_blueprint.route('/<int:cid>/note_images', methods=['POST'])
@case_blueprint.route('/<int:cid>/task/<int:tid>/note_images', methods=['POST'])
@login_required
@editor_required
def upload_note_image(cid, tid=None):
    case, task, error = _note_image_write_target(cid, tid)
    if error:
        return error

    upload = request.files.get('image')
    if not upload:
        return {'message': 'Choose an image to upload'}, 400
    valid, message, _ = validate_file_size(upload)
    if not valid:
        return {'message': message}, 400

    try:
        with Image.open(upload.stream, formats=tuple(NOTE_IMAGE_FORMATS)) as image:
            mime_type, extension = NOTE_IMAGE_FORMATS[image.format]
            if image.width * image.height > NOTE_IMAGE_MAX_PIXELS:
                return {'message': 'Image exceeds the 25 megapixel limit'}, 400
            image.verify()
    except (KeyError, OSError, SyntaxError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        return {'message': 'Choose a valid PNG, JPEG, GIF, or WebP image'}, 400

    upload.seek(0)
    stored = _store_note_image(case, task, upload, mime_type, extension)
    if not stored:
        return {'message': 'Could not store the image'}, 500
    image_file, draft_token = stored
    flowintel_log('audit', 201, 'Note image uploaded', User=current_user.email, CaseId=cid, TaskId=tid, FileId=image_file.id)
    return {
        'url': url_for('.view_note_image', image_uuid=image_file.uuid),
        'file': image_file.to_json(),
        'draft_token': draft_token,
    }, 201


@case_blueprint.route('/<int:cid>/note_images/from_file/<int:fid>', methods=['POST'])
@case_blueprint.route('/<int:cid>/task/<int:tid>/note_images/from_file/<int:fid>', methods=['POST'])
@login_required
@editor_required
def import_file_into_note(cid, fid, tid=None):
    from .CaseCore import CaseModel

    case, task, error = _note_image_write_target(cid, tid)
    if error:
        return error
    file = db.session.get(File, fid)
    owner = (None, tid) if task else (cid, None)
    if not file or not file.is_listed or not isinstance(file.uuid, str) or (file.case_id, file.task_id) != owner:
        return {'message': 'File not found'}, 404
    if note_image_core.files_in_notes([file], note_image_core.target_note_texts(case, task)):
        return {'message': 'This image is already in a note', 'toast_class': 'warning-subtle'}, 409

    max_bytes = current_app.config.get('FILE_UPLOAD_MAX_SIZE', DEFAULT_FILE_UPLOAD_LIMIT)
    try:
        # File names and MIME metadata cannot establish that an attachment is an image.
        storage_id = str(UUID(file.uuid))
        with (Path(note_image_core.FILE_FOLDER) / storage_id).open('rb') as source:
            data = raster_png(source, limit=max_bytes, max_pixels=NOTE_IMAGE_MAX_PIXELS)
    except IMAGE_ERRORS:
        return {'message': 'Choose a valid PNG, JPEG, GIF, or WebP within the image limits.'}, 400

    stored = _store_note_image(case, task, FileStorage(BytesIO(data), filename=file.name), 'image/png', '.png',
                               source='file:' + file.uuid)
    if not stored:
        return {'message': 'Could not store the image'}, 500
    image, token = stored
    image_id = image.uuid
    url = url_for('.view_note_image', image_uuid=image_id)
    markdown = f'![Image]({url})'
    digests = note_image_core.draft_image_digests([token], current_user.id)
    if task:
        note = TaskModel.modif_note_core(tid, current_user, markdown, '-1', draft_image_digests=digests)
        if note and not isinstance(note, dict):
            return {'message': 'Image added to a task note', 'toast_class': 'success-subtle',
                    'note': note.to_json(), 'file': image.to_json()}
    elif CaseModel.append_note_core(cid, current_user, '\n\n' + markdown, draft_image_digests=digests):
        return {'message': 'Image added to the case note', 'toast_class': 'success-subtle',
                'notes': case.notes, 'file': image.to_json()}
    note_image_core.delete_unreferenced_note_images(set(), current_user, draft_digests=digests, draft_owner=owner)
    return {'message': 'Could not save the image in the note'}, 409


@case_blueprint.route('/<int:cid>/note_images/attachment', methods=['POST'])
@case_blueprint.route('/<int:cid>/task/<int:tid>/note_images/attachment', methods=['POST'])
@login_required
@editor_required
def attach_note_image(cid, tid=None):
    case, task, error = _note_image_write_target(cid, tid)
    if error:
        return error
    upload = request.files.get('image')
    if not upload:
        return {'message': 'Choose an image to attach'}, 400
    try:
        data = raster_png(upload.stream, limit=current_app.config.get('FILE_UPLOAD_MAX_SIZE', DEFAULT_FILE_UPLOAD_LIMIT),
                          max_pixels=NOTE_IMAGE_MAX_PIXELS)
    except IMAGE_ERRORS:
        return {'message': 'Choose a valid PNG, JPEG, GIF, or WebP within the image limits.'}, 400
    fingerprint = request.form.get('source_fingerprint', '')
    source_key = 'url:' + fingerprint if re.fullmatch(r'[0-9a-f]{64}', fingerprint) else None
    stored = _store_note_image(case, task, FileStorage(BytesIO(data), filename=upload.filename), 'image/png', '.png',
                               inline=False, source=source_key)
    if not stored:
        return {'message': 'Could not create the file'}, 500
    return {'message': 'Image copied to Files', 'toast_class': 'success-subtle', 'file': stored[0].to_json()}, 201


@case_blueprint.route('/<int:cid>/note_images/unlisted', methods=['GET'])
@case_blueprint.route('/<int:cid>/task/<int:tid>/note_images/unlisted', methods=['GET'])
@login_required
@editor_required
def unlisted_note_images(cid, tid=None):
    case, task, error = _note_image_write_target(cid, tid)
    if error:
        return error
    return {'image_ids': list(note_image_core.listable_note_images(case, task))}


@case_blueprint.route('/<int:cid>/note_images/list/<uuid:image_uuid>', methods=['POST'])
@case_blueprint.route('/<int:cid>/task/<int:tid>/note_images/list/<uuid:image_uuid>', methods=['POST'])
@login_required
@editor_required
def list_note_image(cid, image_uuid, tid=None):
    case, task, error = _note_image_write_target(cid, tid)
    if error:
        return error
    image_id = str(image_uuid)
    files = note_image_core.lock_note_images({image_id})
    owner = (None, tid) if task else (cid, None)
    if not files or (files[0].case_id, files[0].task_id) != owner:
        return {'message': 'Image not found'}, 404
    image = files[0]
    if not image.note_image_listed:
        if image_id not in note_image_core.listable_note_images(case, task):
            return {'message': 'Save the note before adding its image to Files'}, 409
        image.note_image_listed = True
        db.session.commit()
        flowintel_log('audit', 200, 'Note image added to Files', User=current_user.email,
                      CaseId=cid, TaskId=tid, FileId=image.id)
    return {'message': 'Image added to Files', 'toast_class': 'success-subtle',
            'file': dict(image.to_json(), in_note=True)}


@case_blueprint.route('/<int:cid>/note_images/<any(discard,renew):action>', methods=['POST'])
@case_blueprint.route('/<int:cid>/task/<int:tid>/note_images/<any(discard,renew):action>', methods=['POST'])
@login_required
@editor_required
def update_note_image_drafts(cid, action, tid=None):
    _, _, error = _note_image_write_target(cid, tid)
    if error:
        return error

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get('draft_image_tokens'), list):
        return {'message': 'Provide the draft image tokens to discard'}, 400
    digests = note_image_core.draft_image_digests(payload['draft_image_tokens'], current_user.id)
    owner = (cid, None) if tid is None else (None, tid)
    if action == 'renew':
        note_image_core.renew_note_image_drafts(digests, owner)
        return '', 204
    deleted = note_image_core.delete_unreferenced_note_images(set(), current_user, draft_digests=digests, draft_owner=owner)
    return {'deleted_file_ids': deleted}


@case_blueprint.route('/note_images/<uuid:image_uuid>', methods=['GET'])
@login_required
def view_note_image(image_uuid):
    image = File.query.filter_by(uuid=str(image_uuid), is_note_image=True).first_or_404()
    if image.file_type not in NOTE_IMAGE_MIME_TYPES:
        abort(404)
    case = note_image_core.image_case(image)
    previous = image.note_image_previous_owner or {}
    if not case and not previous.get('case_id'):
        abort(404)
    if not note_image_core.can_view_note_image(image, current_user):
        abort(403)

    try:
        response = send_file(Path(note_image_core.FILE_FOLDER) / image.uuid, mimetype=image.file_type, download_name=image.name)
    except FileNotFoundError:
        abort(404)
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['Content-Security-Policy'] = "sandbox; default-src 'none'"
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response
