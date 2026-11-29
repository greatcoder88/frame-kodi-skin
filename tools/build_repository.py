#!/usr/bin/env python3
"""Assemble the Frame repository from the packaged skin and helper."""
import argparse
import hashlib
import html
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from build_frame import HELPER_ID, HELPER_VERSION, SKIN_ID, SKIN_VERSION

REPO_ID = "repository.frame"
REPO_VERSION = "1.0.0"


def xml_bytes(root):
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def write_index(folder, title, links):
    folder.mkdir(parents=True, exist_ok=True)
    entries = ["../", *links]
    anchors = "\n".join(f'<a href="{html.escape(link)}">{html.escape(link)}</a>' for link in entries)
    (folder / "index.html").write_text(
        f"<!doctype html><html><head><title>Index of /</title></head>"
        f"<body><h1>Index of {html.escape(title)}</h1><hr><pre>{anchors}</pre><hr></body></html>",
        encoding="utf-8",
    )


def assemble(packages, output, base):
    output.mkdir(parents=True, exist_ok=True)
    (output / ".nojekyll").touch()
    addons = ET.Element("addons")
    for addon_id, version in ((SKIN_ID, SKIN_VERSION), (HELPER_ID, HELPER_VERSION)):
        filename = f"{addon_id}-{version}.zip"
        source = packages / filename
        with ZipFile(source) as archive:
            bad_file = archive.testzip()
            if bad_file:
                raise ValueError(f"{filename} is corrupt at {bad_file}")
            addon = ET.fromstring(archive.read(f"{addon_id}/addon.xml"))
        if (addon.get("id"), addon.get("version")) != (addon_id, version):
            raise ValueError(f"Package name and manifest disagree for {filename}")
        addons.append(addon)
        package_folder = output / "zips" / addon_id
        write_index(package_folder, addon_id, [filename])
        shutil.copyfile(source, package_folder / filename)

    skin, helper = list(addons)
    dependency = skin.find(f"./requires/import[@addon='{HELPER_ID}']")
    if dependency is None or dependency.get("version") != helper.get("version"):
        raise ValueError("Frame's helper requirement does not match the feed")

    feed = xml_bytes(addons)
    (output / "addons.xml").write_bytes(feed)
    (output / "addons.xml.md5").write_text(hashlib.md5(feed).hexdigest(), encoding="ascii")

    repo = ET.Element("addon", id=REPO_ID, version=REPO_VERSION,
                      name="Frame Repository", attrib={"provider-name": "Sumit Trehan"})
    directory = ET.SubElement(ET.SubElement(repo, "extension", point="xbmc.addon.repository"), "dir")
    ET.SubElement(directory, "info").text = f"{base}/addons.xml"
    ET.SubElement(directory, "checksum").text = f"{base}/addons.xml.md5"
    ET.SubElement(directory, "datadir", zip="true").text = f"{base}/zips/"
    metadata = ET.SubElement(repo, "extension", point="xbmc.addon.metadata")
    ET.SubElement(metadata, "summary", lang="en_GB").text = "Install and update the Frame Kodi skin"
    ET.SubElement(metadata, "description", lang="en_GB").text = "The update feed for Frame and its Nimbus helper."
    ET.SubElement(metadata, "platform").text = "all"
    installer = f"{REPO_ID}-{REPO_VERSION}.zip"
    with ZipFile(output / installer, "w", ZIP_DEFLATED) as archive:
        archive.writestr(f"{REPO_ID}/addon.xml", xml_bytes(repo))
    write_index(output, "Frame Repository", [installer, "zips/"])
    write_index(output / "zips", "Frame packages", [f"{SKIN_ID}/", f"{HELPER_ID}/"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packages", type=Path, default=Path("dist/frame"))
    parser.add_argument("--output", type=Path, default=Path("repository-site"))
    parser.add_argument("--base", required=True, help="Public HTTPS base URL of the feed")
    args = parser.parse_args()
    assemble(args.packages, args.output, args.base.rstrip("/"))
