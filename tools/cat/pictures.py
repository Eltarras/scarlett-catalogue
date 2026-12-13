"""Screenshots: checked by their real content with Pillow, stored re-encoded as WebP without metadata."""
import io
import warnings

from PIL import Image, ImageOps

from .common import MiB, SHOT_MAX_STORED, SHOT_STORED_WIDTH, THUMB_WIDTH

SHOT_MAX_SENT = 4 * MiB
MAX_SIDE = 4096
MIN_WIDTH = 640
FORMATS = ("PNG", "JPEG", "WEBP")
QUALITIES = (82, 70, 55)

# A picture with more pixels than the largest allowed one is refused before it is decoded.
Image.MAX_IMAGE_PIXELS = MAX_SIDE * MAX_SIDE


class PictureRefused(Exception):
    """The picture can't be used; the message completes "Screenshot N …"."""


def _open(data):
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            return Image.open(io.BytesIO(data))
        except (Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise PictureRefused(f"is larger than {MAX_SIDE}x{MAX_SIDE} pixels.") from None
        except Exception:
            raise PictureRefused("isn't a PNG, JPEG or WebP picture.") from None


def _flatten(image):
    """The first frame as RGB, transparency laid on black, metadata gone."""
    image.seek(0)
    image = ImageOps.exif_transpose(image) if image.format == "JPEG" else image
    if image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (0, 0, 0))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        image = flat
    else:
        image = image.convert("RGB")
    clean_image = Image.new("RGB", image.size)
    clean_image.paste(image)
    return clean_image


def _webp(image, width):
    if image.width > width:
        height = max(1, round(image.height * width / image.width))
        image = image.resize((width, height), Image.Resampling.LANCZOS)
    for quality in QUALITIES:
        out = io.BytesIO()
        image.save(out, format="WEBP", quality=quality, method=6, exif=b"", icc_profile=None)
        data = out.getvalue()
        if len(data) <= SHOT_MAX_STORED:
            return data
    raise PictureRefused("is too detailed to store in 1 MiB as WebP. Send a smaller or simpler picture.")


def convert(data, thumb=False):
    """
    Checks a screenshot as sent and gives (WebP bytes at most 1920 wide, WebP thumbnail 640 wide or None).
    Raises PictureRefused.
    """
    if len(data) > SHOT_MAX_SENT:
        raise PictureRefused(f"is larger than {SHOT_MAX_SENT // MiB} MB. Send a smaller picture.")
    image = _open(data)
    try:
        if image.format not in FORMATS:
            raise PictureRefused("isn't a PNG, JPEG or WebP picture.")
        width, height = image.size
        if width > MAX_SIDE or height > MAX_SIDE:
            raise PictureRefused(f"is larger than {MAX_SIDE}x{MAX_SIDE} pixels.")
        try:
            image.verify()
        except Exception:
            raise PictureRefused("is damaged or isn't a picture.") from None
    finally:
        image.close()
    if width < MIN_WIDTH:
        raise PictureRefused(f"is {width} pixels wide; a screenshot must be at least {MIN_WIDTH} wide.")
    image = _open(data)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image.load()
            flat = _flatten(image)
    except PictureRefused:
        raise
    except Exception:
        raise PictureRefused("is damaged or isn't a picture.") from None
    finally:
        image.close()
    shot = _webp(flat, SHOT_STORED_WIDTH)
    small = _webp(flat, THUMB_WIDTH) if thumb else None
    return shot, small


def webp_info(data):
    """(width, height) of stored WebP bytes, or raises ValueError when they aren't a WebP picture."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("not WebP")
    image = _open(data)
    try:
        if image.format != "WEBP":
            raise ValueError("not WebP")
        image.verify()
        return image.size
    except PictureRefused:
        raise ValueError("not WebP") from None
    finally:
        image.close()
