import base64
import binascii
from io import BytesIO
import re

from PIL import Image, ImageOps


NOTE_IMAGE_FORMATS = {
    'PNG': ('image/png', '.png'),
    'JPEG': ('image/jpeg', '.jpg'),
    'GIF': ('image/gif', '.gif'),
    'WEBP': ('image/webp', '.webp'),
}
NOTE_IMAGE_MAX_PIXELS = 25_000_000
DEFAULT_FILE_UPLOAD_LIMIT = 5 * 1024 * 1024
DATA_IMAGE = re.compile(r'data:image/(?:png|jpeg|gif|webp);base64,', re.I)
IMAGE_ERRORS = (ValueError, KeyError, OSError, SyntaxError, Image.DecompressionBombError,
                Image.DecompressionBombWarning)


def image_data_bytes(source, limit):
    match = DATA_IMAGE.match(source)
    if not match or len(source) - match.end() > 4 * ((limit + 2) // 3):
        return None
    try:
        decoded = base64.b64decode(source[match.end():], validate=True)
    except binascii.Error:
        return None
    return decoded if len(decoded) <= limit else None


def raster_png(stream, *, limit, max_pixels=NOTE_IMAGE_MAX_PIXELS, output_limit=None):
    """Decode bounded raster input and write only the first frame's pixels."""
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Image exceeds the upload size limit.')
    with Image.open(BytesIO(data), formats=tuple(NOTE_IMAGE_FORMATS)) as image:
        if image.width * image.height > max_pixels:
            raise ValueError('Image exceeds the pixel limit.')
        oriented = ImageOps.exif_transpose(image)
        mode = 'RGBA' if 'A' in oriented.getbands() or 'transparency' in oriented.info else 'RGB'
        clean = Image.new(mode, oriented.size)
        clean.paste(oriented.convert(mode))
        with BytesIO() as output:
            clean.save(output, format='PNG')
            if output.tell() > (limit if output_limit is None else output_limit):
                raise ValueError('Converted PNG exceeds the image size limit.')
            return output.getvalue()
