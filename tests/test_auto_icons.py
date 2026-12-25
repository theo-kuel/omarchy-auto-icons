import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from PIL import Image

from auto_icons import PREFIX, Reconciler, appimage_executable, appimage_icon, parse, unpack_override

DESKTOP = """[Desktop Entry]
Name=Example
Type=Application
Exec=true
Icon={icon}

[Desktop Action Secondary]
Name=Secondary
Exec=true
Icon=original-action
"""
VECTOR = b'<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48"><path fill="#f08720" d="M2 2h44v44H2z"/><circle cx="24" cy="24" r="11" fill="#242337"/></svg>'


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        root = Path(self.scratch.name)
        self.home, self.data, self.system, self.flatpak = (root/x for x in ("home", "data", "usr", "flatpak"))
        self.stock, self.state = root/"omarchy", root/"state"
        self.config = self.home/".config"
        binary = self.stock/"bin/omarchy-theme-set-icons"
        binary.parent.mkdir(parents=True)
        self.calls = root/"render-calls"
        binary.write_text('#!/bin/sh\nprintf "render\\n" >> "$0/../../unused"\n'.replace(
            '"$0/../../unused"', '"'+str(self.calls)+'"'))
        binary.chmod(0o755)

    def runner(self):
        runner = Reconciler(self.home,self.data,self.config,self.state,self.stock,
                            [self.system,self.flatpak],{"Hyprland"})
        runner.roots = [self.data, self.system, self.flatpak]
        return runner

    def launcher(self, where, name, icon, **extra):
        path = where/"applications"/name
        path.parent.mkdir(parents=True, exist_ok=True)
        body = DESKTOP.format(icon=icon).replace("\n[Desktop Action", "\n"+
                    "".join(f"{k}={v}\n" for k,v in extra.items())+"\n[Desktop Action")
        path.write_text(body)
        return path

    def icon(self, where, name, payload=VECTOR):
        file = where/"icons/hicolor/scalable/apps"/name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(payload)
        return file

    def generated(self, name):
        return self.data/"applications"/name

    def alias(self, path):
        return parse(path.read_text())["Icon"]

    def test_colored_layers_use_system_accent(self):
        from artwork import ROLES, template
        from PIL import ImageDraw
        artwork = Image.new("RGBA", (100, 100), "#ff7f00")
        draw = ImageDraw.Draw(artwork)
        draw.rectangle((5, 5, 45, 45), fill="#db2635")
        draw.rectangle((55, 5, 95, 45), fill="#9635d8")
        draw.rectangle((25, 55, 75, 95), fill="#ffffff")
        result = template(artwork, "Accent palette").decode()
        for role in ("red", "orange", "mark"):
            self.assertIn("icon_main", ROLES[role])
            self.assertIn(ROLES[role], result)
        for hue in ("icon_red", "icon_orange", "icon_mark"):
            self.assertNotIn(hue, result)

    def test_local_edit_during_generation_wins(self):
        path = self.launcher(self.data, "local.desktop", "missing")
        modified = path.read_text().replace("Name=Example", "Name=Concurrent edit")
        self.edit_during_generation(path, modified)
        self.assertEqual(path.read_text(), modified)

    def test_new_user_override_during_generation_wins(self):
        self.launcher(self.system, "package.desktop", "missing")
        target = self.generated("package.desktop")
        modified = DESKTOP.format(icon="user-icon")
        self.edit_during_generation(target, modified)
        self.assertEqual(target.read_text(), modified)

    def edit_during_generation(self, path, modified):
        from artwork import template

        def edit_then_trace(image, title):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(modified)
            return template(image, title)

        with patch("auto_icons.template", side_effect=edit_then_trace):
            self.runner().run()

    def test_cleanup_rechecks_launcher_snapshot(self):
        package = self.launcher(self.system, "package.desktop", "missing")
        self.runner().run()
        override = self.generated(package.name)
        modified = override.read_text().replace("Name=Example", "Name=Concurrent edit")
        runner = self.runner()

        def edit_then_restore(path, owned, snapshot):
            path.write_text(modified)
            return restore(path, owned, snapshot)

        restore = runner.restore
        package.unlink()
        with patch.object(runner, "restore", side_effect=edit_then_restore):
            runner.run()
        self.assertEqual(override.read_text(), modified)
        self.assertTrue(((runner.icon_sets/"papercraft") / f"{self.alias(override)}.svg.tpl").exists())

    def test_package_updates_and_removal(self):
        self.icon(self.system,"paint.svg")
        package = self.launcher(self.system,"paint.desktop","paint")
        self.assertEqual(self.runner().run(), {"written":1})
        installed = self.generated(package.name)
        alias = self.alias(installed)
        self.assertTrue(alias.startswith(PREFIX))
        self.assertEqual(parse(package.read_text())["Icon"],"paint")
        self.assertEqual(parse(installed.read_text())._parser["Desktop Action Secondary"]["Icon"],"original-action")
        self.assertEqual(self.runner().run(), {})
        self.assertEqual(self.calls.read_text().count("render"),1)
        self.launcher(self.system,"paint.desktop","paint",Comment="New package")
        self.runner().run()
        self.assertEqual(parse(installed.read_text())["Comment"],"New package")
        package.unlink()
        self.runner().run()
        self.assertFalse(installed.exists())
        self.assertFalse(((self.runner().icon_sets/"papercraft")/f"{alias}.svg.tpl").exists())
        self.assertFalse((self.runner().fallback/f"{alias}.png").exists())

    def test_stock_and_manual_templates_win(self):
        self.launcher(self.system,"preinstalled.desktop","preinstalled")
        self.launcher(self.data,"custom.desktop","custom")
        for directory,name in [(self.stock/"icons/papercraft","preinstalled"),
                               ((self.runner().icon_sets/"papercraft"),"custom")]:
            directory.mkdir(parents=True,exist_ok=True)
            (directory/f"{name}.svg.tpl").write_text("manual")
        self.assertEqual(self.runner().run(), {})
        self.assertFalse(self.generated("preinstalled.desktop").exists())
        self.assertEqual(self.alias(self.generated("custom.desktop")),"custom")
        self.runner().run(True)
        self.assertEqual(((self.runner().icon_sets/"papercraft")/"custom.svg.tpl").read_text(),"manual")

    def test_local_icons_restore_and_respect_user_edit(self):
        source = self.icon(self.data,"web.svg")
        path = self.launcher(self.data,"web.desktop",source)
        original = path.read_bytes().replace(b"\n",b"\r\n")
        path.write_bytes(original)
        self.runner().run()
        self.assertNotEqual(self.alias(path),str(source))
        self.runner().run(True)
        self.assertEqual(path.read_bytes(),original)
        self.runner().run()
        path.write_text(path.read_text().replace("Name=Example","Name=Edited"))
        self.runner().run()
        self.assertEqual(parse(path.read_text())["Name"],"Edited")
        self.runner().run(True)
        self.assertEqual(self.alias(path),str(source))
        self.assertEqual(parse(path.read_text())["Name"],"Edited")

    def test_flatpak_same_icon_name_and_source_update(self):
        source = self.icon(self.flatpak,"org.example.Paint.svg")
        a = self.launcher(self.flatpak,"org.example.Paint.desktop","org.example.Paint")
        b = self.launcher(self.system,"other.desktop","org.example.Paint")
        self.assertEqual(self.runner().run(),{"written":2})
        aliases = [self.alias(self.generated(p.name)) for p in [a,b]]
        self.assertNotEqual(*aliases)
        source.write_bytes(VECTOR.replace(b"#f08720",b"#7c4aff"))
        self.assertEqual(self.runner().run(),{"written":2})
        for alias in aliases:
            root = ET.parse((self.runner().icon_sets/"papercraft")/f"{alias}.svg.tpl").getroot()
            self.assertGreater(len(list(root.iter())),4)

    def test_native_and_flatpak_own_different_same_named_artwork(self):
        self.icon(self.system,"shared.svg",VECTOR)
        self.icon(self.flatpak,"shared.svg",VECTOR.replace(b"#f08720",b"#7c4aff"))
        self.launcher(self.system,"native.desktop","shared")
        self.launcher(self.flatpak,"sandboxed.desktop","shared")
        self.runner().run()
        native = self.alias(self.generated("native.desktop"))
        sandboxed = self.alias(self.generated("sandboxed.desktop"))
        with (
            Image.open(self.runner().fallback/f"{native}.png") as native_art,
            Image.open(self.runner().fallback/f"{sandboxed}.png") as sandboxed_art,
        ):
            self.assertNotEqual(native_art.getpixel((25,25)),sandboxed_art.getpixel((25,25)))

    def test_missing_and_hidden_and_unreadable(self):
        self.launcher(self.system,"hidden.desktop","no-art",NoDisplay="true")
        self.launcher(self.system,"kde.desktop","no-art",OnlyShowIn="KDE;")
        self.launcher(self.system,"visible.desktop","no-art")
        self.icon(self.system,"broken.svg",b"not an image")
        self.launcher(self.system,"broken.desktop","broken")
        self.assertEqual(self.runner().run(),{"placeholders":2,"written":2})
        self.assertFalse(self.generated("hidden.desktop").exists())
        self.assertFalse(self.generated("kde.desktop").exists())

    def test_new_stock_template_replaces_managed_override(self):
        self.launcher(self.system,"sample.desktop","sample")
        self.runner().run()
        built_in = self.stock/"icons/papercraft/sample.svg.tpl"
        built_in.parent.mkdir(parents=True,exist_ok=True)
        built_in.write_text("stock")
        self.runner().run()
        self.assertFalse(self.generated("sample.desktop").exists())
        self.assertEqual(list((self.runner().icon_sets/"papercraft").glob("*.tpl")),[])

    def test_arcade_variant_and_cleanup(self):
        self.icon(self.system, "paint.svg")
        desktop = self.launcher(self.system, "paint.desktop", "paint")
        runner = self.runner()
        runner.run()
        alias = self.alias(self.generated(desktop.name))
        pixel = runner.icon_sets/"arcade"/f"{alias}.svg.tpl"
        smooth = runner.icon_sets/"papercraft"/pixel.name
        self.assertTrue(smooth.is_file())
        self.assertEqual(ET.parse(pixel).getroot().get("shape-rendering"), "crispEdges")
        self.assertTrue("{{ icon_main }}" in pixel.read_text() or "mix icon_main" in pixel.read_text())
        self.assertEqual(self.runner().run(), {})
        self.runner().run(True)
        self.assertFalse(pixel.exists())
        self.assertFalse(smooth.exists())

    def test_switching_to_arcade_restores_existing_template(self):
        self.launcher(self.system, "sample.desktop", "sample")
        runner = self.runner()
        manual = runner.icon_sets/"arcade"/"sample.svg.tpl"
        manual.parent.mkdir(parents=True)
        manual.write_text("manual")
        runner.run()
        override = self.generated("sample.desktop")
        self.assertTrue(override.is_file())
        runner.current.mkdir(parents=True)
        (runner.current/"icons.name").write_text("arcade\n")
        self.runner().run()
        self.assertFalse(override.exists())
        self.assertEqual(manual.read_text(), "manual")

    def test_appimage_discovers_local_path(self):
        path = self.home/"App Images/Paint.AppImage"
        path.parent.mkdir(parents=True)
        path.touch()
        desktop = parse(DESKTOP.format(icon="paint").replace("Exec=true",f'Exec=env FOO=1 "{path}" %U',1))
        self.assertEqual(appimage_executable(desktop),path)

    @unittest.skipUnless(shutil.which("mksquashfs") and shutil.which("unsquashfs"),
                         "squashfs-tools required for embedded AppImage fixture")
    def test_embedded_type_two_appimage(self):
        contents = self.home/"squashfs"
        contents.mkdir(parents=True)
        Image.new("RGBA",(32,32),"orange").save(contents/".DirIcon",format="PNG")
        archive = self.home/"archive.squashfs"
        subprocess.run(["mksquashfs",contents,archive,"-noappend","-processors","1","-quiet"],
                       check=True, stdout=subprocess.DEVNULL)
        image = self.home/"Paint.AppImage"
        image.write_bytes(b"\x7fELF"+b"\x00"*4+b"AI\x02"+b"\x00"*53+archive.read_bytes())
        artwork = appimage_icon(image,"paint")
        self.assertIsNotNone(artwork)
        self.assertEqual(artwork.getpixel((5,5)),(255,165,0,255))


if __name__ == "__main__":
    unittest.main()
