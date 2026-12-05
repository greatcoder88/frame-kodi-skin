#!/usr/bin/env python3
"""Package the Nimbus-based Frame skin and helper under separate Kodi add-on IDs."""

import argparse
from shutil import copyfile
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

from nimbus_source import (
    extract_archive, fetch_archive, patch_nimbus_timer_start_conditions, write_deterministic_zip,
)
from frame_theme import apply_theme
from frame_textures import pack_frame_textures


ROOT = Path(__file__).resolve().parents[1]
THEME_SOURCE = ROOT / "tools/frame-theme/Includes_FrameTheme.xml"
SKIN_ID = "skin.frame"
SKIN_VERSION = "0.1.151"
HELPER_VERSION = "0.0.74"
HELPER_ID = "script.frame.nimbus"
ADDONS = (
    ("ivarbrandt/skin.nimbus", "8b5071b8cd0db3a8e813eb00e9a821d3efad2454", SKIN_ID, "Frame"),
    ("ivarbrandt/script.nimbus.helper", "e42d2ffffbccaa58386ef2e4a054049e5fcb7664", HELPER_ID, "Frame Nimbus Helper"),
)


def patch_menu_recovery(path):
    """Rebuild generated Nimbus menus from profile data after add-on replacement."""
    source = path.read_text(encoding="utf-8")
    start = source.index("    if not property_version:")
    end = source.index("\n\ndef set_installed_version", start)
    source = source[:start] + '''    from modules.cpath_maker import default_xmls, remake_all_cpaths
    from xbmcvfs import exists

    missing = any(
        not exists(f"special://skin/xml/{name}.xml")
        for name, _, _ in default_xmls.values()
    )
    if missing or (property_version and property_version != installed_version):
        remake_all_cpaths(silent=True)
    if property_version != installed_version:
        set_installed_version(skin_id, installed_version)
''' + source[end:]
    compile(source, str(path), "exec")
    path.write_text(source, encoding="utf-8")


def patch_ratings_monitor(path):
    """Bind Nimbus' asynchronously fetched scores to the selected item."""
    source = path.read_text(encoding="utf-8")
    replacements = (
        ("from threading import Thread, Lock", "from collections import OrderedDict\nfrom threading import Thread, Lock\nfrom time import monotonic"),
        ('        self._rating_lock = Lock()', '        self._rating_lock = Lock()\n'
         '        self._frame_display_lock = Lock()\n'
         '        self._frame_displayed = None\n'
         '        self._frame_recent = OrderedDict()\n'
         '        self._frame_selection = None\n'
         '        self._frame_selected_at = 0.0'),
        ('        meta = self._get_current_item_meta()\n        if not meta:',
         '        selection = self._selected_rating_item()\n'
         '        if selection != self._frame_selection:\n'
         '            self._frame_selection = selection\n'
         '            self._frame_selected_at = monotonic()\n'
         '        if self._restore_recent_ratings(selection):\n'
         '            return\n'
         '        if self._frame_displayed is not None and self._frame_displayed == (selection, {}):\n'
         '            return\n'
         '        meta = self._get_current_item_meta()\n'
         '        if selection != self._selected_rating_item():\n'
         '            return\n'
         '        if not meta:\n'
         '            self._update_window_properties({}, selection)'),
        ('        if not media_id:\n            return',
         '        if not media_id:\n'
         '            self._update_window_properties({}, selection)\n'
         '            return'),
        ('        if media_id != self.last_set_id or media_id != self.pending_id:\n'
         '            self._process_ratings(media_id, meta)',
         '        if not self._frame_displayed or self._frame_displayed[0] != selection:\n'
         '            meta["frame_selection"] = selection\n'
         '            self._process_ratings(media_id, meta)'),
        ('        # Fallback to title lookup\n        title =',
         '        # Resolve missing IDs only after focus settles.\n'
         '        if monotonic() - self._frame_selected_at < 0.35:\n'
         '            return {"waiting": True}\n'
         '        title ='),
        ('        media_id = meta.get("id")',
         '        if meta.get("waiting"):\n            return\n\n        media_id = meta.get("id")'),
        ('        if self.current_ratings_thread and self.current_ratings_thread.is_alive():\n'
         '            if self.pending_id != media_id:\n'
         '                self.pending_id = None',
         '        if monotonic() - self._frame_selected_at < 0.35:\n            return\n'
         '        if self.current_ratings_thread and self.current_ratings_thread.is_alive():\n            return'),
        ('        if self.pending_id != media_id:\n'
         '            self.pending_id = media_id\n'
         '            self.current_ratings_thread = Thread(\n'
         '                target=self._fetch_ratings_thread, args=(media_id, meta)\n'
         '            )\n'
         '            self.current_ratings_thread.daemon = True\n'
         '            self.current_ratings_thread.start()',
         '        self.pending_id = media_id\n'
         '        self.current_ratings_thread = Thread(\n'
         '            target=self._fetch_ratings_thread, args=(media_id, meta), daemon=True\n'
         '        )\n'
         '        self.current_ratings_thread.start()'),
        ('self._set_ratings_from_cache(media_id, cached_ratings)',
         'self._set_ratings_from_cache(media_id, cached_ratings, meta["frame_selection"])'),
        ('self._update_window_properties(cached_data)',
         'self._update_window_properties(cached_data, meta["frame_selection"], media_id)'),
        ('            if media_id != self.pending_id:\n                return\n\n            if result:',
         '            if result:'),
        ('                self._cache_ratings(media_id, result)\n                self._update_window_properties(result)',
         '                self._cache_ratings(media_id, result)\n'
         '                if media_id != self.pending_id:\n'
         '                    return\n'
         '                self._update_window_properties(result)'),
        ('        except Exception as e:\n            xbmc.log(f"Error fetching ratings:',
         '            elif media_id == self.pending_id:\n'
         '                self._update_window_properties({}, meta["frame_selection"])\n'
         '        except Exception as e:\n'
         '            if media_id == self.pending_id:\n'
         '                self._update_window_properties({}, meta["frame_selection"])\n'
         '            xbmc.log(f"Error fetching ratings:'),
        ('self._update_window_properties(result)\n                self.last_set_id',
         'self._update_window_properties(result, meta["frame_selection"], media_id)\n                self.last_set_id'),
        ('    def _update_window_properties(self, result: Dict[str, Any]) -> None:\n'
         '        """Update window properties with new ratings data."""\n'
         '        for key, value in result.items():\n'
         '            if isinstance(value, (str, int, float)):\n'
         '                self.home_window.setProperty(f"nimbus.{key}", str(value))',
         '    def _selected_rating_item(self):\n'
         '        return tuple(self.get_infolabel(label) for label in (\n'
         '            "ListItem.FilenameAndPath", "ListItem.Label", "ListItem.Year",\n'
         '        ))\n\n'
         '    def _restore_recent_ratings(self, selection):\n'
         '        with self._frame_display_lock:\n'
         '            entry = self._frame_recent.get(selection)\n'
         '            if entry is None or entry[0] <= monotonic():\n'
         '                return False\n'
         '            self._frame_recent.move_to_end(selection)\n'
         '            _, result, media_id = entry\n'
         '        if self._frame_displayed is None or self._frame_displayed[0] != selection:\n'
         '            self._update_window_properties(result, selection, media_id)\n'
         '        if media_id:\n'
         '            self.last_set_id = media_id\n'
         '            self._handle_trailer_update(media_id)\n'
         '        return True\n\n'
         '    def _update_window_properties(self, result, selection, media_id=None):\n'
         '        with self._frame_display_lock:\n'
         '            if selection != self._selected_rating_item() or not selection[0]:\n'
         '                return\n'
         '            if self._frame_displayed == (selection, result):\n'
         '                return\n'
         '            self.clear_property("nimbus.frameRatingPath")\n'
         '            for key, value in {**EMPTY_RATINGS, **result}.items():\n'
         '                if isinstance(value, (str, int, float)):\n'
         '                    self.set_property(f"nimbus.{key}", str(value))\n'
         '            path, label, year = selection\n'
         '            self.set_property("nimbus.frameRatingLabel", label)\n'
         '            self.set_property("nimbus.frameRatingYear", year)\n'
         '            self.set_property("nimbus.frameRatingPath", path)\n'
         '            self._frame_displayed = (selection, result)\n'
         '            if result:\n'
         '                key = result.get("imdbid") or media_id or result.get("tmdbid")\n'
         '                self._frame_recent[selection] = (monotonic() + 900, result, key)\n'
         '                self._frame_recent.move_to_end(selection)\n'
         '                if len(self._frame_recent) > 128:\n'
         '                    self._frame_recent.popitem(last=False)'),
        ('        self.last_set_id = None\n        self.pending_id = None\n\n    def _get_current_item_meta',
         '        self.clear_property("nimbus.frameRatingPath")\n'
         '        self._frame_displayed = None\n'
         '        self.last_set_id = None\n        self.pending_id = None\n\n    def _get_current_item_meta'),
        ('def _set_ratings_from_cache(self, media_id: str, cached_ratings: str)',
         'def _set_ratings_from_cache(self, media_id: str, cached_ratings: str, selection)'),
        ('            self._update_window_properties(result)\n            self.last_set_id',
         '            self._update_window_properties(result, selection, media_id)\n            self.last_set_id'),
    )
    for upstream, replacement in replacements:
        if source.count(upstream) != 1:
            raise RuntimeError("Unexpected Nimbus ratings monitor source")
        source = source.replace(upstream, replacement, 1)
    compile(source, str(path), "exec")
    path.write_text(source, encoding="utf-8")


def patch_search_provider(path):
    """Keep Search usable even when its saved provider or history is unavailable."""
    source = path.read_text(encoding="utf-8")
    start = source.index("    def toggle_search_provider(self):")
    end = source.index("\n# class SPaths:", start)
    source = source[:start] + '''    @staticmethod
    def available_providers():
        ids = (("3", "pov"), ("2", "umbrella"), ("1", "fenlight"), ("0", "fen"), ("4", "seren"))
        return [key for key, addon in ids
                if xbmc.getCondVisibility(f"System.AddonIsEnabled(plugin.video.{addon})")]

    def select_available_provider(self, advance=False):
        available = self.available_providers()
        if not available:
            return
        current = xbmc.getInfoLabel("Skin.String(current_search_provider)")
        if current not in available:
            next_provider = available[0]
        elif advance:
            next_provider = available[(available.index(current) + 1) % len(available)]
        else:
            return
        xbmc.executebuiltin(f"Skin.SetString(current_search_provider,{next_provider})")

    def toggle_search_provider(self):
        for key in ("input", "input.encoded", "input.trakt.encoded"):
            self.home_window.clearProperty(f"nimbus.search.{key}")
        self.select_available_provider(advance=True)


''' + source[end:]
    source = source.replace(
        '        """Open search window and focus appropriate control based on history state"""',
        '        """Open search and select an installed provider when needed."""\n'
        '        self.select_available_provider()',
        1,
    )
    start = source.index('        encoded_search_term = quote(search_term)')
    end = source.index('        xbmc.sleep(200)', start)
    source = source[:start] + '''        self.select_available_provider()
        search_term = search_term.strip()
        encoded_search_term = quote(search_term, safe="")
        self.home_window.setProperty("nimbus.search.input", search_term)
        self.home_window.setProperty("nimbus.search.input.encoded", encoded_search_term)
        self.home_window.setProperty("nimbus.search.input.trakt.encoded", encoded_search_term)
        try:
            existing_spath_id = self.check_spath_exists(search_term)
            if existing_spath_id:
                self.remove_spath_from_database(existing_spath_id)
            self.add_spath_to_database(search_term)
            self.update_search_history_properties(search_term, self.check_spath_exists(search_term))
        except Exception as error:
            xbmc.log(f"Frame search history could not be saved: {error}", xbmc.LOGWARNING)
''' + source[end:]
    compile(source, str(path), "exec")
    path.write_text(source, encoding="utf-8")


def apply_package_overrides(root, addon_id):
    """Apply the reviewed Frame sources to the pinned Nimbus build."""
    overrides = THEME_SOURCE.parent / "overrides" / addon_id
    for source in sorted(overrides.rglob("*")):
        if not source.is_file():
            continue
        target = root / source.relative_to(overrides)
        if source.suffix == ".xml":
            ET.parse(source)
        elif source.suffix == ".py":
            compile(source.read_bytes(), str(source), "exec")
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(source, target)


def prepare_skin_distribution(root):
    """Remove upstream build-only files and prepare the installable Frame skin."""
    for filename in ("Makefile", "xml/DialogVideoInfo-old.xml"):
        (root / filename).unlink(missing_ok=True)

    packaged_fonts = {font.text.strip().casefold()
                      for font in ET.parse(root / "xml/Font.xml").iter("filename") if font.text}
    for filename in ("Inter-Light.ttf", "Inter-ExtraLight.ttf", "NotoSans-Regular.ttf", "SF-Pro.ttf"):
        if filename.casefold() not in packaged_fonts:
            (root / "fonts" / filename).unlink(missing_ok=True)
    copyfile(ROOT / "README.md", root / "README.md")
    # Helper 0.0.73 opens this filename from the View changelog action.
    copyfile(root / "changelog.txt", root / "nimbuschangelog.txt")

    # Keep FlixPanel's separator and color while sharing the genre lookup.
    flix = root / "xml/Variables_FlixPanel.xml"
    source = flix.read_bytes()
    start = source.index(b'<variable name="_Genre">')
    end = source.index(b'</variable>', start) + len(b'</variable>')
    replacement = '<variable name="_Genre"><value>$VAR[GenreVar, • [COLOR unfocused_text],[/COLOR]]</value></variable>'
    updated = source[:start] + replacement.encode("utf-8") + source[end:]
    ET.fromstring(updated)
    flix.write_bytes(updated)


def package_addon(archive, root, output, addon_id, name, texture_packer=None):
    extract_archive(archive, root)
    manifest_path = root / "addon.xml"
    upstream_name = ET.parse(manifest_path).getroot().attrib["name"].encode()
    for path in root.rglob("*"):
        if path.suffix not in {".xml", ".py"} or not path.is_file():
            continue
        original = path.read_bytes()
        contents = original.replace(b"script.nimbus.helper", HELPER_ID.encode())
        contents = contents.replace(b"skin.nimbus", SKIN_ID.encode())
        if addon_id == SKIN_ID and path.name in {"Includes_Home.xml", "SkinSettings.xml"}:
            # Kodi registers the custom welcome window relative to Home (10000).
            contents = contents.replace(b"ActivateWindow(1112)", b"ActivateWindow(11112)")
        if path.suffix == ".xml" and addon_id == SKIN_ID:
            contents = contents.replace(b"ActivateWindow(1107)", b"ActivateWindow(11107)")
            contents = contents.replace(b"Window.IsActive(1121)", b"Window.IsActive(11121)")
            contents = contents.replace(b"Window.IsVisible(1121)", b"Window.IsVisible(11121)")
        if addon_id == HELPER_ID and path.name == "search_utils.py":
            contents = contents.replace(b"ActivateWindow(1121)", b"ActivateWindow(11121)")
        if path == manifest_path:
            contents = contents.replace(b'name="' + upstream_name + b'"',
                                        b'name="' + name.encode() + b'"', 1)
        if path.suffix == ".xml":
            ET.fromstring(contents)
        else:
            compile(contents, str(path), "exec")
        if contents != original:
            path.write_bytes(contents)

    manifest = ET.parse(manifest_path).getroot()
    if manifest.get("id") != addon_id or manifest.get("name") != name:
        raise RuntimeError(f"Unexpected manifest identity for {addon_id}")
    if addon_id == SKIN_ID and manifest.find(f"./requires/import[@addon='{HELPER_ID}']") is None:
        raise RuntimeError(f"{SKIN_ID} must depend on {HELPER_ID}")
    if addon_id == SKIN_ID:
        manifest.attrib["version"] = SKIN_VERSION
        manifest.set("provider-name", "Sumit Trehan · based on Nimbus by Ivar Brandt")
        metadata = manifest.find("./extension[@point='xbmc.addon.metadata']")
        for summary in metadata.findall("summary"):
            summary.text = "Frame — Frosted-glass TV interface (based on Nimbus)"
        for description in metadata.findall("description"):
            description.text = "A clean, snappy frosted-glass 10-foot TV interface."
        manifest.find(f"./requires/import[@addon='{HELPER_ID}']").set("version", HELPER_VERSION)
        ET.ElementTree(manifest).write(manifest_path, encoding="utf-8", xml_declaration=True)
        patch_nimbus_timer_start_conditions(root)
        apply_theme(root, THEME_SOURCE)
    else:
        manifest.set("version", HELPER_VERSION)
        patch_menu_recovery(root / "resources/lib/modules/version_monitor.py")
        patch_search_provider(root / "resources/lib/modules/search_utils.py")
        patch_ratings_monitor(root / "resources/lib/modules/monitors/ratings.py")
        extension = ET.SubElement(manifest, "extension", {
            "point": "xbmc.python.pluginsource", "library": "resources/lib/playback_tracks.py",
        })
        ET.SubElement(extension, "provides").text = "executable"
        source = THEME_SOURCE.with_name("playback_tracks.py").read_bytes()
        target = root / "resources/lib/playback_tracks.py"
        compile(source, str(target), "exec")
        target.write_bytes(source)
        ET.ElementTree(manifest).write(manifest_path, encoding="utf-8", xml_declaration=True)

    apply_package_overrides(root, addon_id)
    if addon_id == SKIN_ID:
        prepare_skin_distribution(root)
        pack_frame_textures(root / "media", texture_packer)

    destination = output / f"{addon_id}-{manifest.attrib['version']}.zip"
    write_deterministic_zip(root, destination)
    with ZipFile(destination) as package:
        corrupt_member = package.testzip()
        if corrupt_member is not None:
            raise RuntimeError(f"Invalid ZIP member in {destination.name}: {corrupt_member}")
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "frame")
    parser.add_argument("--texture-packer", help="Path to a TexturePacker that emits XBTF v2")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="frame-build-") as workspace:
        for repository, commit, addon_id, name in ADDONS:
            source = fetch_archive(repository, commit)
            path = package_addon(source, Path(workspace) / addon_id, args.output, addon_id, name, args.texture_packer)
            print(f"Built and verified {path}", flush=True)


if __name__ == "__main__":
    main()
