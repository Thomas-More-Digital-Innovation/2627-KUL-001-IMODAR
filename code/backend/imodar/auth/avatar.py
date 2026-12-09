"""Profile photos: uploads are decoded and re-encoded, so no uploaded bytes are ever served back."""

from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 2 * 1024 * 1024
MAX_PIXELS = 40_000_000
SIZE = 256
FORMATS = {"JPEG", "PNG"}
MEDIA_TYPE = "image/webp"


class InvalidImage(Exception):
    """Carries a message that is safe to show the user."""


def normalise(data: bytes) -> bytes:
    """Return a square WebP thumbnail without metadata, or raise InvalidImage."""
    if len(data) > MAX_BYTES:
        raise InvalidImage("The photo must be 2 MB or smaller.")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format not in FORMATS:
                raise InvalidImage("The photo must be a JPG or PNG.")
            # Checked before decoding, so a small file cannot expand into a huge image.
            if image.width * image.height > MAX_PIXELS:
                raise InvalidImage("The photo has too many pixels.")
            image = ImageOps.exif_transpose(image)
            thumbnail = ImageOps.fit(image.convert("RGBA"), (SIZE, SIZE))
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise InvalidImage("The photo must be a JPG or PNG.") from None
    output = BytesIO()
    thumbnail.save(output, "WEBP", quality=85)
    return output.getvalue()
