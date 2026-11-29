"""Build utilities for the pinned Nimbus sources used by Frame."""

import io
import shutil
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def fetch_archive(repository: str, commit: str) -> bytes:
    """Download a pinned GitHub source archive with a clear, bounded request."""
    url = f"https://codeload.github.com/{repository}/zip/{commit}"
    request = urllib.request.Request(
        url, headers={"User-Agent": "Frame-Kodi-Builder/1.0"}
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        data = response.read()
    if not data.startswith(b"PK"):
        raise RuntimeError(f"GitHub did not return a ZIP archive for {repository}@{commit}")
    return data


def extract_archive(data: bytes, destination: Path) -> None:
    """Extract one GitHub ZIP root safely, without trusting archive paths."""
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    with ZipFile(io.BytesIO(data)) as archive:
        names = [name for name in archive.namelist() if name and not name.endswith("/")]
        roots = {PurePosixPath(name).parts[0] for name in names}
        if len(roots) != 1:
            raise RuntimeError(f"Expected one source root in archive, found {sorted(roots)}")
        root = next(iter(roots))
        for info in archive.infolist():
            parts = PurePosixPath(info.filename).parts
            if not parts or parts[0] != root or len(parts) == 1 or info.is_dir():
                continue
            relative = PurePosixPath(*parts[1:])
            if any(part in {"", ".", ".."} for part in relative.parts):
                raise RuntimeError(f"Unsafe archive path: {info.filename}")
            target = destination.joinpath(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(info))


def patch_nimbus_timer_start_conditions(skin_root: Path) -> None:
    """Remove include-only parameters from Kodi's global timer conditions.

    Timers.xml is parsed outside include scope, so $PARAM[list_id] cannot be
    resolved there. Nimbus already starts these timers explicitly from their
    owning controls; preserve those Skin.TimerStart() hooks and timer actions.
    """
    xml_root = skin_root / "xml"
    timers_path = xml_root / "Timers.xml"
    if not timers_path.is_file():
        raise RuntimeError("Nimbus source is missing xml/Timers.xml")

    text = timers_path.read_text(encoding="utf-8")
    invalid_start = '<start reset="true">Control.HasFocus($PARAM[list_id])</start>'
    count = text.count(invalid_start)
    if count not in (0, 4):
        raise RuntimeError(
            f"Timers.xml: expected four unbound list_id start conditions, found {count}"
        )
    if count:
        text = text.replace(invalid_start, "")
    if "$PARAM[list_id]" in text:
        raise RuntimeError("Timers.xml still contains an unbound list_id parameter")
    ET.fromstring(text)
    if count:
        timers_path.write_text(text, encoding="utf-8", newline="")

    required_triggers = {
        "Includes.xml": (
            "wall_scroll_timer",
            "posterflow_scroll_timer",
            "autoplay_trailer_timer",
        ),
        "Includes_MediaMenu.xml": ("autolock_view_timer",),
    }
    for filename, timer_names in required_triggers.items():
        path = xml_root / filename
        if not path.is_file():
            raise RuntimeError(f"Nimbus source is missing timer trigger file: {filename}")
        source = path.read_text(encoding="utf-8")
        missing = [
            name for name in timer_names
            if f"Skin.TimerStart({name})" not in source
        ]
        if missing:
            raise RuntimeError(
                f"{filename}: explicit timer starts are missing for {', '.join(missing)}"
            )


def write_deterministic_zip(source_root: Path, output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output_path, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(p for p in source_root.rglob("*") if p.is_file()):
            relative = path.relative_to(source_root.parent).as_posix()
            info = ZipInfo(relative, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes())
