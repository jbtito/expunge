"""Integration tests. Only disposable, generated images are used."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image, PngImagePlugin
import expunge as app

EMPTY = dict.fromkeys(app.FIELDS, "")
EXAMPLE = dict(EMPTY, Artist="Example Studio", Title="Coast", Country="Australia",
               Source="Test lab", Copyright="Example", GPSLatitude="-27.4",
               GPSLongitude="153.1", DateTimeOriginal="2011:11:11 11:11:11",
               CreateDate="2011:11:11 11:11:11", Make="Example", Model="A",
               ImageDescription="Synthetic image")

def pixels(path):
    with Image.open(path) as im:
        return im.convert("RGBA").tobytes()

class Images(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.jpg = self.base / "Test image.jpg"
        self.png = self.base / "Test image.png"
        im = Image.effect_noise((120,80),20).convert("RGB")
        im.save(self.jpg, progressive=True)
        info = PngImagePlugin.PngInfo()
        info.add_text("Hidden", "PRIVATE comment")
        im.convert("RGBA").save(self.png, pnginfo=info)

    def plant(self,p):
        thumb=self.base/"thumb.jpg"
        Image.new("RGB",(8,8)).save(thumb)
        jpeg=["-IPTC:By-line=PRIVATE credit","-Comment=PRIVATE comment",
              "-ThumbnailImage<="+str(thumb)] if p==self.jpg else []
        app.run(p,"-overwrite_original","-Artist=PRIVATE owner","-EXIF:SerialNumber=PRIVATE serial",
                "-EXIF:GPSLatitude=48.8584","-EXIF:GPSLongitude=2.2945",
                "-EXIF:GPSLatitudeRef=N","-EXIF:GPSLongitudeRef=E",
                "-XMP-exif:GPSLatitude=-22","-XMP-exif:GPSLongitude=145",
                "-XMP-iptcExt:ArtworkCreator=PRIVATE artist","-XMP-dc:Title=PRIVATE title",
                "-XMP-photoshop:City=PRIVATE place","-EXIF:UserComment=PRIVATE note",*jpeg)
        self.assertIn(b"PRIVATE",p.read_bytes())
        self.assertTrue(app.conflict(app.coordinates(p)))

    def export(self,p,values):
        self.plant(p)
        before=app.digest(p)
        q=app.private_copy(p,before,values)
        self.assertEqual(app.digest(p),before)
        self.assertEqual(q.stat().st_mode & 0o777,0o600)
        self.assertNotIn(b"PRIVATE",q.read_bytes())
        self.assertEqual(app.read(q),values)
        self.assertEqual(pixels(p),pixels(q))
        with Image.open(q) as im:
            self.assertNotIn("Hidden",im.info)
            self.assertNotIn("comment",im.info)
            if not any(values.values()):
                self.assertFalse(im.getexif())
                for key in ("xmp","XML:com.adobe.xmp","photoshop","exif"):
                    self.assertNotIn(key,im.info)
            else:self.assertEqual(im.getexif()[315],values["Artist"])

    def test_jpeg_wipe(self):self.export(self.jpg,EMPTY)
    def test_png_wipe(self):self.export(self.png,EMPTY)
    def test_jpeg_replace(self):self.export(self.jpg,EXAMPLE)
    def test_png_replace(self):self.export(self.png,EXAMPLE)

    def test_gps_conflict_then_clear(self):
        self.plant(self.jpg)
        old=app.read(self.jpg)
        before=app.digest(self.jpg)
        new=dict(old,GPSLatitude="-27.1",GPSLongitude="-120.5")
        backup=app.save(self.jpg,before,old,new)
        self.assertEqual(app.digest(backup),before)
        self.assertEqual(backup.stat().st_mode & 0o777,0o600)
        self.assertFalse(app.conflict(app.coordinates(self.jpg)))
        app.save(self.jpg,app.digest(self.jpg),new,dict(new,GPSLatitude="",GPSLongitude=""))
        self.assertEqual(app.coordinates(self.jpg),({},{}))

    def test_readonly_file(self):
        self.jpg.chmod(0o444)
        with self.assertRaises(PermissionError):
            app.save(self.jpg,app.digest(self.jpg),EMPTY,EXAMPLE)

    @unittest.skipIf(os.geteuid()==0,"root bypasses directory write restrictions")
    def test_readonly_folder(self):
        self.base.chmod(0o555)
        try:
            with self.assertRaises(PermissionError):
                app.private_copy(self.jpg,app.digest(self.jpg),EMPTY)
        finally:self.base.chmod(0o700)

    def test_corrupt_png(self):
        raw=bytearray(self.png.read_bytes())
        raw[raw.index(b"IDAT")+5]^=1
        with self.assertRaises(ValueError):app.png_pixels(bytes(raw))

    def test_animated_png(self):
        with Image.open(self.png) as im:
            im.save(self.base/"anim.png",save_all=True,append_images=[Image.new("RGBA",im.size)])
        with self.assertRaises(ValueError):app.png_pixels((self.base/"anim.png").read_bytes())

    def test_bad_jpeg(self):
        self.jpg.write_bytes(b'\xff\xd8\xff\xe0broken')
        with self.assertRaises(ValueError):app.private_copy(self.jpg,app.digest(self.jpg),EMPTY)
        self.assertFalse(list(self.base.glob("export-*")))

    def test_unsupported(self):
        Image.new("RGB",(4,4)).save(self.jpg,format="GIF")
        with self.assertRaises(ValueError):app.read(self.jpg)

    def test_bad_input(self):
        for k,v in [("GPSLatitude","-91"),("GPSLongitude","nan"),("GPSLongitude","181"),
                    ("GPSLatitude",""),("GPSLongitude","east"),("CreateDate","2025:02:29 10:00:00")]:
            with self.subTest(k=k,v=v),self.assertRaises(ValueError):
                app.changes(EMPTY,dict(EXAMPLE,**{k:v}))

    def test_stale_file(self):
        with self.assertRaises(ValueError):app.private_copy(self.png,"bad",EMPTY)
        with self.assertRaises(ValueError):app.save(self.png,"bad",EMPTY,EXAMPLE)

    def test_link(self):
        link=self.base/"link.jpg"
        link.symlink_to(self.jpg)
        with self.assertRaises(ValueError):app.private_copy(link,app.digest(link),EMPTY)

    def test_collision(self):
        dest=self.base/"export-same.jpeg"
        dest.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            app.private_copy(self.jpg,app.digest(self.jpg),EMPTY,"same")
        self.assertEqual(dest.read_bytes(),b"keep")

    def test_failed_verification(self):
        with patch.object(app,"audit_copy",side_effect=ValueError("unexpected metadata")):
            with self.assertRaises(ValueError):app.private_copy(self.jpg,app.digest(self.jpg),EMPTY)
        self.assertFalse(list(self.base.glob("export-*")))

    def test_formats(self):
        for p,modes in [(self.jpg,("Baseline","Progressive")),(self.png,("Fast","Best"))]:
            original=pixels(p)
            for order,mode in zip(("II","MM"),modes):
                app.save(p,app.digest(p),EMPTY,EMPTY,order,mode)
                self.assertEqual(app.file_details(p)[0],app.ORDERS[order])
                self.assertEqual(pixels(p),original)

    @unittest.skipUnless(os.environ.get("DISPLAY"),"run with xvfb-run for GUI")
    def test_gui(self):
        root=app.tk.Tk()
        self.addCleanup(root.destroy)
        ui=app.Editor(root)
        root.update()
        ui.load(self.jpg)
        self.assertTrue(all(ui.typed()))
        self.assertEqual(len(ui.entries),12)
        with patch.object(app,"popup",side_effect=AssertionError):
            ui.privacy(False)
            root.grab_current().winfo_children()[-1].invoke()
            root.update()
            self.assertTrue(ui.path.name.startswith("export-"))
            self.assertTrue(root.grab_current().winfo_viewable())
            root.grab_current().winfo_children()[-1].invoke()
            ui.last_button.invoke()
            self.assertTrue(root.grab_current().winfo_viewable())
