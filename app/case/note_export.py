import json
import os
import re
import subprocess
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from flask import current_app, request, send_file
from flask_login import current_user

from . import note_image_core
from ..db_class.db import File
from ..utils.note_raster import DEFAULT_FILE_UPLOAD_LIMIT, IMAGE_ERRORS, image_data_bytes, raster_png


PANDOC_MARKDOWN_FORMAT = (
    "markdown-raw_tex-raw_html-raw_attribute-tex_math_dollars"
    "-tex_math_single_backslash-tex_math_double_backslash-latex_macros-yaml_metadata_block"
)
MAX_EXPORT_IMAGES = 32
MAX_EXPORT_IMAGE_BYTES = 32 * 1024 * 1024
MAX_EXPORT_SOURCE_BYTES = 8 * 1024 * 1024
MAX_DIAGRAM_BYTES = 4 * 1024 * 1024
MAX_DIAGRAMS = 12
EXPORT_TIMEOUT = 60


def export_payload():
    if not request.is_json:
        return {}
    limit = 16 * 1024 * 1024
    configured = request.max_content_length
    request.max_content_length = limit if configured is None else min(limit, configured)
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _browser_diagrams():
    if not current_app.config.get('ENABLE_MERMAID_EXPORT', True):
        return {}
    images = export_payload().get('mermaid_diagrams')
    if not isinstance(images, dict) or len(images) > MAX_DIAGRAMS:
        return {}
    return {
        source: data for source, data in images.items()
        if len(source) <= 32_768 and isinstance(data, str) and data.startswith('data:image/png;base64,')
    }


class ExportImages:
    def __init__(self, directory):
        self.directory = directory
        self.limit = min(current_app.config.get('FILE_UPLOAD_MAX_SIZE', DEFAULT_FILE_UPLOAD_LIMIT),
                         MAX_EXPORT_IMAGE_BYTES)
        self.used_bytes = 0
        self.paths = {}
        self.diagrams = _browser_diagrams()
        self.route = re.compile(re.escape(request.script_root) + rf'/case/note_images/({note_image_core.IMAGE_UUID})')

    def _read_image(self, source, limit):
        match = self.route.fullmatch(source)
        if match:
            file = File.query.filter_by(uuid=match[1], is_note_image=True).first()
            if file and note_image_core.can_view_note_image(file, current_user):
                with (Path(note_image_core.FILE_FOLDER) / match[1]).open('rb') as stream:
                    return raster_png(stream, limit=self.limit, output_limit=limit)
            return None
        embedded = image_data_bytes(source, self.limit)
        if embedded is not None:
            return raster_png(BytesIO(embedded), limit=self.limit, output_limit=limit)
        return None

    def path_for(self, source):
        if source in self.paths:
            return self.paths[source]
        if len(self.paths) >= MAX_EXPORT_IMAGES or self.used_bytes >= MAX_EXPORT_IMAGE_BYTES:
            return None
        # Count failed conversions too to bound repeated validation work.
        self.paths[source] = None
        try:
            data = self._read_image(source, MAX_EXPORT_IMAGE_BYTES - self.used_bytes)
        except IMAGE_ERRORS:
            return None
        if not data:
            return None
        filename = f'image-{len(self.paths)}.png'
        (self.directory / filename).write_bytes(data)
        self.used_bytes += len(data)
        self.paths[source] = filename
        return filename

    def diagram_path(self, source):
        data = self.diagrams.get(source.strip())
        if not data or len(data) > MAX_DIAGRAM_BYTES:
            return None
        # A browser snapshot goes through the same bounded decode and PNG rewrite.
        return self.path_for(data)


def _safe_blocks(node, images):
    if isinstance(node, list):
        return [_safe_blocks(item, images) for item in node]
    if not isinstance(node, dict):
        return node

    kind = node.get('t')
    if kind == 'Image':
        _, caption, (source, _) = node['c']
        caption = _safe_blocks(caption, images)
        path = images.path_for(source)
        if path:
            return {'t': 'Image', 'c': [['', [], []], caption, [path, '']]}
        return {'t': 'Span', 'c': [['', [], []], caption or [{'t': 'Str', 'c': '[Image unavailable]'}]]}
    if kind == 'RawInline' or kind == 'Math':
        return {'t': 'Str', 'c': node['c'][1] if kind == 'Math' else ''}
    if kind == 'RawBlock':
        return {'t': 'Plain', 'c': []}
    if kind == 'Link':
        _, label, (target, title) = node['c']
        label = _safe_blocks(label, images)
        try:
            scheme = urlsplit(target).scheme.lower()
        except ValueError:
            scheme = 'invalid'
        if scheme in ('http', 'https', 'mailto') or target.startswith('#'):
            return {'t': 'Link', 'c': [['', [], []], label, [target, title]]}
        return {'t': 'Span', 'c': [['', [], []], label]}
    if kind == 'CodeBlock':
        (_, classes, _), source = node['c']
        path = images.diagram_path(source) if 'mermaid' in classes else None
        if path:
            caption = [{'t': 'Str', 'c': 'Mermaid diagram'}]
            return {'t': 'Para', 'c': [{'t': 'Image', 'c': [['', [], []], caption, [path, '']]}]}
        return {'t': 'CodeBlock', 'c': [['', [], []], source]}
    if kind in ('Code', 'Div', 'Figure', 'Header', 'Span', 'Table'):
        values = _safe_blocks(node['c'], images)
        position = 1 if kind == 'Header' else 0
        values[position] = ['', [], []]
        return {'t': kind, 'c': values}
    return {key: _safe_blocks(value, images) for key, value in node.items()}


def export_document(note, file_type, filename):
    source = (note or '').encode('utf-8')
    if len(source) > MAX_EXPORT_SOURCE_BYTES:
        return {'message': 'Note exceeds the export size limit', 'toast_class': 'warning-subtle'}
    try:
        with TemporaryDirectory(prefix='flowintel-note-export-') as workspace:
            # Use paths relative to this private directory for both asset lookup and XeLaTeX.
            env = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG', 'LC_ALL', 'XDG_DATA_HOME')
                   if key in os.environ}
            env.update(openin_any='p', openout_any='p')
            parsed = subprocess.run(
                ['pandoc', '--sandbox', '-f', PANDOC_MARKDOWN_FORMAT, '-t', 'json'],
                input=source, cwd=workspace, env=env, capture_output=True, check=True, timeout=EXPORT_TIMEOUT,
            )
            document = json.loads(parsed.stdout)
            document['meta'] = {}
            document['blocks'] = _safe_blocks(document['blocks'], ExportImages(Path(workspace)))
            output = f'note.{file_type}'
            command = ['pandoc', '-f', 'json', '--resource-path=.', '-o', output]
            if file_type == 'pdf':
                command.extend([
                    '--pdf-engine=xelatex', '--pdf-engine-opt=-no-shell-escape',
                    '-V', 'colorlinks=true', '-V', 'linkcolor=blue', '-V', 'urlcolor=red', '-V', 'tocolor=gray',
                    '--number-sections', '--toc', '--template', 'eisvogel',
                ])
            subprocess.run(command, input=json.dumps(document).encode(), cwd=workspace, env=env,
                           capture_output=True, check=True, timeout=EXPORT_TIMEOUT)
            result = (Path(workspace) / output).read_bytes()
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as error:
        current_app.logger.warning('Note export failed (%s)', type(error).__name__)
        return {'message': 'Error during export process', 'toast_class': 'danger-subtle'}
    return send_file(BytesIO(result), as_attachment=True, download_name=filename)
