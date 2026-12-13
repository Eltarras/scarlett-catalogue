import io
import unittest

from helpers import picture
from PIL import Image

from cat.pictures import PictureRefused, convert, webp_info


class PictureTest(unittest.TestCase):
    def test_png_becomes_webp_at_most_1920(self):
        shot, thumb = convert(picture(2560, 1600), thumb=True)
        self.assertEqual(shot[:4], b"RIFF")
        self.assertEqual(shot[8:12], b"WEBP")
        self.assertEqual(webp_info(shot), (1920, 1200))
        self.assertEqual(webp_info(thumb), (640, 400))
        image = Image.open(io.BytesIO(shot))
        self.assertEqual(image.mode, "RGB")
        self.assertNotIn("exif", image.info)
        self.assertNotIn("icc_profile", image.info)

    def test_small_kept_at_its_size(self):
        shot, thumb = convert(picture(800, 600, fmt="JPEG"))
        self.assertEqual(webp_info(shot), (800, 600))
        self.assertIsNone(thumb)

    def test_transparency_flattened(self):
        shot, _ = convert(picture(1280, 800, alpha=True))
        self.assertEqual(Image.open(io.BytesIO(shot)).mode, "RGB")

    def test_text_posing_as_png_refused(self):
        with self.assertRaises(PictureRefused):
            convert(b"\x89PNG\r\n\x1a\nthis is not a picture at all")
        with self.assertRaises(PictureRefused):
            convert(b"hello, I am a .png")

    def test_tiny_refused(self):
        with self.assertRaises(PictureRefused):
            convert(picture(320, 200))

    def test_other_format_refused(self):
        out = io.BytesIO()
        Image.new("RGB", (800, 600)).save(out, format="GIF")
        with self.assertRaises(PictureRefused):
            convert(out.getvalue())

    def test_too_large_dimensions_refused(self):
        out = io.BytesIO()
        Image.new("L", (5000, 700)).save(out, format="PNG")
        with self.assertRaises(PictureRefused):
            convert(out.getvalue())

    def test_bomb_refused(self):
        out = io.BytesIO()
        Image.new("1", (20000, 20000)).save(out, format="PNG")  # small file, 400 million pixels
        with self.assertRaises(PictureRefused):
            convert(out.getvalue())

    def test_too_many_bytes_refused(self):
        with self.assertRaises(PictureRefused):
            convert(b"\x00" * (4 * 1024 * 1024 + 1))


if __name__ == "__main__":
    unittest.main()
