#!/usr/bin/env python3
"""Reconcile local launcher icons with Omarchy's Papercraft set."""

import argparse
import base64
import configparser
from collections import Counter
import fcntl
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tempfile

from PIL import Image, PngImagePlugin

from artwork import MARKER, MAX_SOURCE, arcade_template, decode, placeholder, template

PLUGIN = "kerry.auto-icons"
PREFIX = "kerry-auto-icon-"
VERSION = 4
ICON_SETS = ("papercraft", "arcade")
DESKTOP_MAX = 1024 * 1024
ICON_SUFFIXES = (".svg", ".png", ".webp", ".xpm", ".ico", ".jpg", ".jpeg")
COMMENT = f"# {PLUGIN} "
ICON_LINE = re.compile(r"^Icon=.*$", re.MULTILINE)
DESKTOP_HEADER = re.compile(r"^\[Desktop Entry\][ \t]*\n", re.MULTILINE)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read_snapshot(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("expected a regular file")
        data = stream.read(limit + 1)
        if identity(info) != identity(os.fstat(stream.fileno())):
            raise OSError("file changed while reading")
    if len(data) > limit:
        raise ValueError(f"file exceeds {limit} bytes")
    return data, identity(info), stat.S_IMODE(info.st_mode)


def read(path, limit):
    return read_snapshot(path, limit)[0]


def still_matches(path, snapshot):
    try:
        return (not path.is_symlink() and read_snapshot(path, DESKTOP_MAX) == snapshot
                and identity(path.lstat()) == snapshot[1])
    except (OSError, ValueError):
        return False


def atomic(path, data, mode=0o644, *, expected=None, exclusive=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".auto-icons-", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.close()
            temporary.chmod(mode)
            if exclusive:
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    return False
            else:
                if expected is not None and not still_matches(path, expected):
                    return False
                temporary.replace(path)
            return True
        finally:
            temporary.unlink(missing_ok=True)


def replace_icon(body, value):
    header = DESKTOP_HEADER.search(body)
    if not header:
        raise ValueError("missing Desktop Entry header")
    next_group = re.search(r"^\[", body[header.end():], re.MULTILINE)
    end = header.end() + next_group.start() if next_group else len(body)
    block = body[header.end():end]
    replacement = "Icon=" + value if value is not None else None
    if ICON_LINE.search(block):
        if replacement is None:
            block = re.sub(r"^Icon=.*$\n?", "", block, count=1, flags=re.MULTILINE)
        else:
            block = ICON_LINE.sub(lambda _: replacement, block, count=1)
    elif replacement is not None:
        block = replacement + "\n" + block
    return body[:header.end()] + block + body[end:]


def parse(body):
    config = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    config.optionxform = str
    config.read_string(body)
    return config["Desktop Entry"]


def packed_override(body, alias, origin, icon, newline="\n"):
    modified = replace_icon(body, alias)
    meta = dict(origin=origin, icon=icon, alias=alias, digest=digest(modified.encode()),
                newline=newline)
    encoded = base64.urlsafe_b64encode(json.dumps(meta).encode()).decode()
    return (COMMENT + encoded + "\n" + modified).encode()


def unpack_override(body):
    first, separator, rest = body.partition("\n")
    if not separator or not first.startswith(COMMENT) or len(first) > 16000:
        return None
    try:
        meta = json.loads(base64.urlsafe_b64decode(first[len(COMMENT):]))
        if meta["origin"] not in {"local", "system"}:
            return None
        if not re.fullmatch(PREFIX + r"[0-9a-f]{24}", meta["alias"]):
            return None
        if meta["icon"] is not None and (not isinstance(meta["icon"], str) or "\n" in meta["icon"]):
            return None
        if parse(rest).get("Icon") != meta["alias"]:
            return meta, rest, False, False
        return meta, rest, digest(rest.encode()) == meta["digest"], True
    except (ValueError, TypeError, KeyError, configparser.Error):
        return None


def safe_file(path):
    try:
        return path.is_file()
    except OSError:
        return False


def appimage_executable(entry):
    candidates = [entry.get("X-AppImage-Path", "")]
    try:
        candidates.extend(shlex.split(entry.get("Exec", "")))
    except ValueError:
        pass
    for value in candidates:
        path = Path(value).expanduser()
        if path.is_absolute() and path.name.lower().endswith(".appimage") and safe_file(path):
            return path
    return None


def appimage_icon(path, icon):
    """Read a Type 2 image without running it or extracting files to disk."""
    unpack = shutil.which("unsquashfs")
    if not unpack:
        return None
    header_limit = 32 * 1024 * 1024
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            return None
        data = file.read(header_limit + 96)
        if identity(info) != identity(os.fstat(file.fileno())):
            return None
    if data[:4] != b"\x7fELF" or data[8:11] != b"AI\x02":
        return None
    end = min(len(data), header_limit)
    offset = data.find(b"hsqs", 11, end)
    while offset >= 0:
        if offset + 96 <= len(data):
            block = struct.unpack_from("<I", data, offset + 12)[0]
            version = struct.unpack_from("<HH", data, offset + 28)
            used = struct.unpack_from("<Q", data, offset + 40)[0]
            if version == (4, 0) and block in {2**n for n in range(12,21)} and 96 <= used <= info.st_size-offset:
                break
        offset = data.find(b"hsqs", offset + 4, end)
    if offset < 0:
        return None
    leaf = Path(icon).name
    stems = {leaf, Path(leaf).stem} - {"", ".", ".."}
    command = [unpack, "-processors", "1", "-offset", str(offset)]
    names = [".DirIcon", *sorted(stems)]
    names += [stem+suffix for stem in sorted(stems) for suffix in ICON_SUFFIXES]
    for member in names:
        with tempfile.TemporaryFile() as stdout:
            try:
                result = subprocess.run(
                    ["/usr/bin/prlimit", f"--fsize={MAX_SOURCE}", "--",
                     *command, "-cat", str(path), member],
                    stdout=stdout, stderr=subprocess.DEVNULL, timeout=3,
                )
            except (subprocess.TimeoutExpired, OSError):
                break
            if result.returncode == 0:
                stdout.seek(0)
                data = stdout.read(MAX_SOURCE + 1)
                if data and len(data) <= MAX_SOURCE:
                    try:
                        return decode(data, Path(member).suffix)
                    except (ValueError, OSError, Image.DecompressionBombError, subprocess.SubprocessError):
                        continue
    return None


def render_artwork(image, title, sets):
    renderers = {"papercraft": template, "arcade": arcade_template}
    return {name: renderers[name](image, title) for name in sets}


class Reconciler:
    def __init__(self, home, data, config, state, stock, roots, desktops):
        self.home, self.data, self.config, self.state, self.stock = home, data, config, state, stock
        self.desktops = desktops
        self.applications = data / "applications"
        self.icon_sets = config / "omarchy/icons"
        self.fallback = data / "icons/hicolor/256x256/apps"
        self.current = home / ".local/state/omarchy/current"
        self.roots = list(dict.fromkeys([data, *roots, home/".local/share/flatpak/exports/share",
                                        Path("/var/lib/flatpak/exports/share"), home/".nix-profile/share"]))
        self.icon_index = None
        self.changed = False
        self.claimed = set()
        self.stats = Counter()
        hidden = stock / "default/omarchy/launcher.hides"
        self.hidden = set(hidden.read_text().splitlines()) if safe_file(hidden) else set()

    def entries(self):
        grouped = {}
        for base in self.roots:
            root = base / "applications"
            for path in sorted(root.rglob("*.desktop")):
                if safe_file(path):
                    relative = path.relative_to(root)
                    app_id = "-".join(relative.parts)
                    grouped.setdefault(app_id, []).append((path, base))
        return grouped

    def visible(self, app_id, entry):
        if app_id.removesuffix(".desktop") in self.hidden or entry.get("Type") != "Application":
            return False
        if any(entry.get(flag) == "true" for flag in ["Hidden", "NoDisplay"]):
            return False
        only = set(entry.get("OnlyShowIn", "").strip(";").split(";")) - {""}
        excluded = set(entry.get("NotShowIn", "").split(";"))
        executable = entry.get("TryExec")
        return ((not only or bool(only & self.desktops)) and not (excluded & self.desktops)
                and (not executable or shutil.which(executable) is not None))

    def existing_template(self, icon, icon_set):
        name = Path(icon).name.removesuffix(".svg")
        if not name or icon.startswith(PREFIX):
            return False
        for directory in (self.icon_sets/icon_set, self.stock/"icons"/icon_set):
            if any(safe_file(directory / (name + suffix)) for suffix in (".svg", ".svg.tpl")):
                return True
        return False

    def find_icons(self):
        index = {}
        bases = [self.home/".icons", *(root/"icons" for root in self.roots)]
        for rank, base in enumerate(bases):
            for icon in base.rglob("*"):
                if icon.suffix.lower() not in ICON_SUFFIXES or icon.stem.startswith(PREFIX):
                    continue
                if "apps" not in icon.parts and "devices" not in icon.parts:
                    continue
                size = max((int(m.group(1)) for part in icon.parts
                            if (m := re.match(r"^([0-9]{1,4})x", part))), default=0)
                tier = 0 if "hicolor" in icon.parts else 1
                index.setdefault(icon.stem, []).append(((rank, tier, icon.suffix != ".svg", -size, str(icon)), icon))
        for rank, root in enumerate(self.roots):
            for icon in (root/"pixmaps").glob("*"):
                if icon.suffix.lower() in ICON_SUFFIXES:
                    index.setdefault(icon.stem, []).append(((rank, 2, True, 0, str(icon)), icon))
        return {key: sorted(paths) for key, paths in index.items()}

    def icon_candidates(self, icon, desktop, owner):
        name = os.path.expanduser(icon)
        if os.path.isabs(name):
            path = Path(name)
            return [path] if safe_file(path) else []
        if not name:
            return []
        if "/" in name:
            path = desktop.parent/name
            return [path] if safe_file(path) else []
        if self.icon_index is None:
            self.icon_index = self.find_icons()
        stem = Path(name).stem if Path(name).suffix.lower() in ICON_SUFFIXES else name
        matches = self.icon_index.get(stem, ())
        if owner != self.data:
            # Prefer an icon shipped with this launcher, especially when a
            # Flatpak and a native package export the same icon name.
            matches = sorted(matches, key=lambda pair: (not pair[1].is_relative_to(owner), pair[0]))
        return [path for _, path in matches if safe_file(path)][:8]

    def restore(self, path, owned, snapshot):
        meta, body, unchanged, still_owned = owned
        if unchanged and meta["origin"] == "system":
            if not still_matches(path, snapshot):
                self.claimed.add(meta["alias"])
                return
            path.unlink(missing_ok=True)
        else:
            if still_owned:
                body = replace_icon(body, meta["icon"])
            newline = meta.get("newline", "\n")
            contents = body.replace("\n", "\r\n") if newline == "\r\n" else body
            if not atomic(path, contents.encode(), snapshot[2], expected=snapshot):
                self.claimed.add(meta["alias"])
                return
        self.changed = True
        self.stats["restored"] += 1

    def process(self, app_id, candidates, remove):
        desktop, owner = candidates[0]
        local = owner == self.data
        snapshot = read_snapshot(desktop, DESKTOP_MAX)
        raw = snapshot[0].decode("utf-8")
        data = raw.replace("\r\n", "\n")
        owned = unpack_override(data) if local and not desktop.is_symlink() else None
        override = desktop if local else self.applications/app_id
        alias = PREFIX + digest(app_id.encode())[:24]
        source_desktop = desktop
        if owned:
            meta, managed_body, unchanged, still_owned = owned
            if meta["alias"] != alias:
                return
            if not unchanged or not still_owned:
                # A user edit wins. Keep a working icon until they replace Icon=.
                if still_owned and not remove:
                    self.claimed.add(alias)
                else:
                    self.restore(override, owned, snapshot)
                return
            local = meta["origin"] == "local"
            if local:
                data = replace_icon(managed_body, meta["icon"])
            elif len(candidates) > 1:
                source_desktop, owner = candidates[1]
                data = read(source_desktop, DESKTOP_MAX).decode("utf-8").replace("\r\n", "\n")
            else:
                self.restore(override, owned, snapshot)
                return
        entry = parse(data)
        icon = entry.get("Icon", "")
        missing_sets = [name for name in ICON_SETS if not self.existing_template(icon, name)]
        # Preserve the real Icon name when the selected set already supplies it.
        covered = (self.active_set not in missing_sets if self.active_set in ICON_SETS
                   else len(missing_sets) != len(ICON_SETS))
        if remove or not self.visible(app_id, entry) or covered:
            if owned:
                self.restore(override, owned, snapshot)
            return
        if override.is_symlink() or (icon.startswith(PREFIX) and not owned):
            return
        if not owned and not local and override.exists():
            return
        # Keep current assets if an update is temporarily unreadable.
        if owned:
            self.claimed.add(alias)
        title = " ".join(entry.get("Name", app_id.removesuffix(".desktop")).split())[:120]
        candidates = self.icon_candidates(icon, source_desktop, owner)
        image_path = appimage_executable(entry) if not candidates else None
        stamps = []
        for path in [*candidates, *([image_path] if image_path else [])]:
            try:
                info = path.stat()
                stamps.append((str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
            except OSError:
                continue
        checksum = digest(json.dumps([VERSION, title, icon, stamps, shutil.which("unsquashfs")]).encode())
        sources = {name: self.icon_sets/name/f"{alias}.svg.tpl" for name in missing_sets}
        original = self.fallback/f"{alias}.png"
        original_owned = owned_png(original)
        if ((original.exists() and not original_owned)
                or any(path.exists() and not owned_svg(path) for path in sources.values())):
            return
        stamp = f"<!-- Source: {checksum} -->".encode()
        if not (original_owned and all(path.exists() and stamp in read(path, MAX_SOURCE)[:1024]
                                      for path in sources.values())):
            image = None
            for path in candidates:
                try:
                    image = decode(read(path, MAX_SOURCE), path.suffix)
                    if image.getchannel("A").getbbox():
                        break
                    image = None
                except (OSError, ValueError, Image.DecompressionBombError, subprocess.SubprocessError):
                    continue
            if image is None and image_path:
                image = appimage_icon(image_path, icon)
            if image is None:
                image = placeholder(title)
                self.stats["placeholders"] += 1
            try:
                artwork = render_artwork(image, title, sources)
            except ValueError:
                image = placeholder(title)
                artwork = render_artwork(image, title, sources)
            png = BytesIO()
            metadata = PngImagePlugin.PngInfo()
            metadata.add_text("Generator", PLUGIN)
            image.save(png, "PNG", pnginfo=metadata)
            atomic(original, png.getvalue())
            for name, svg in artwork.items():
                atomic(sources[name], svg.replace(MARKER.encode(), MARKER.encode()+b"\n  "+stamp, 1))
            self.changed = True
            self.stats["written"] += 1
        wrapped = packed_override(data, alias, "local" if local else "system", entry.get("Icon"),
                                  owned[0].get("newline", "\n") if owned else ("\r\n" if "\r\n" in raw else "\n"))
        if override != desktop:
            self.changed |= atomic(override, wrapped, exclusive=True)
        elif snapshot[0] != wrapped:
            self.changed |= atomic(override, wrapped, snapshot[2], expected=snapshot)
        self.claimed.add(alias)

    def run(self, remove=False):
        self.state.mkdir(parents=True, exist_ok=True)
        with (self.state/"sync.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return self.reconcile(remove)

    def reconcile(self, remove):
        try:
            self.active_set = (self.current/"icons.name").read_text().strip() or "papercraft"
        except FileNotFoundError:
            self.active_set = "papercraft"
        for app_id, candidates in self.entries().items():
            try:
                self.process(app_id, candidates, remove)
            except (OSError, ValueError, KeyError, configparser.Error, subprocess.SubprocessError) as error:
                # One invalid application must not prevent the others from syncing.
                self.claimed.add(PREFIX + digest(app_id.encode())[:24])
                self.stats["errors"] += 1
                print(f"{app_id[:140]}: {str(error)[:240]}", file=sys.stderr)
        for name in ICON_SETS:
            for path in (self.icon_sets/name).glob(f"{PREFIX}*.svg.tpl"):
                if path.name[:-8] not in self.claimed and owned_svg(path):
                    path.unlink()
                    self.changed = True
        for path in self.fallback.glob(f"{PREFIX}*.png"):
            if path.stem not in self.claimed and owned_png(path):
                path.unlink()
                self.changed = True
        dirty = self.state/"render-pending"
        if self.changed and not dirty.exists():
            atomic(dirty, b"pending\n")
        if dirty.exists():
            subprocess.run([self.stock/"bin/omarchy-theme-set-icons"], check=True, timeout=60)
            dirty.unlink(missing_ok=True)
        return dict(self.stats)


def owned_svg(path):
    if path.is_symlink():
        return False
    try:
        with path.open("rb") as file:
            return MARKER.encode() in file.read(1024)
    except OSError:
        return False


def owned_png(path):
    if path.is_symlink():
        return False
    try:
        with Image.open(path) as icon:
            return icon.info.get("Generator") == PLUGIN
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove-generated", action="store_true",
                        help="restore managed launchers and remove generated artwork")
    args = parser.parse_args()
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME") or home/".local/share")
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home/".config")
    state = Path(os.environ.get("XDG_STATE_HOME") or home/".local/state")/PLUGIN
    stock = Path(os.environ.get("OMARCHY_PATH") or "/usr/share/omarchy")
    os.environ["OMARCHY_PATH"] = str(stock)
    if not (stock/"bin/omarchy-theme-set-icons").is_file():
        parser.exit(1, "This Omarchy install does not provide the icon renderer.\n")
    if config != home/".config":
        parser.exit(1, "This Omarchy renderer reads icon sets from ~/.config/omarchy/icons.\n")
    if not args.remove_generated and not all(shutil.which(tool) for tool in ["potrace", "rsvg-convert"]):
        parser.exit(1, "Install potrace and librsvg before enabling Auto Icons.\n")
    roots = [Path(value) for value in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
             if value.startswith("/")]
    desktops = {name for key in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION")
                for name in os.environ.get(key, "").split(":") if name}
    try:
        result = Reconciler(home, data, config, state, stock, roots, desktops).run(args.remove_generated)
        print(json.dumps(result), flush=True)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Auto Icons: {error}\n")


if __name__ == "__main__":
    main()
