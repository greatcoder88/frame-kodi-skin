"""Pack Frame PNGs without decoding the pinned Nimbus texture bundle."""

from pathlib import Path
from shutil import copytree, which
from struct import Struct
import subprocess
from tempfile import TemporaryDirectory


# XBTF v2 header, file entry and frame entry as read by Kodi's XBTFReader.
HEADER = Struct("<5sI")
ENTRY = Struct("<256sII")
FRAME = Struct("<IIIQQIQ")
OFFSET = Struct("<Q")


def read_bundle(bundle):
    magic, count = HEADER.unpack_from(bundle)
    if magic != b"XBTF2":
        raise ValueError(f"Expected an XBTF v2 texture bundle, got {magic!r}")

    cursor = HEADER.size
    names = set()
    frames = []
    for _ in range(count):
        raw_name, _, frame_count = ENTRY.unpack_from(bundle, cursor)
        name = raw_name.split(b"\0", 1)[0].decode("utf-8")
        if not name or name in names:
            raise ValueError(f"Invalid XBTF entry: {name!r}")
        names.add(name)
        cursor += ENTRY.size
        for _ in range(frame_count):
            _, _, _, packed_size, _, _, offset = FRAME.unpack_from(bundle, cursor)
            frames.append((cursor + FRAME.size - OFFSET.size, offset, packed_size))
            cursor += FRAME.size

    for _, offset, size in frames:
        if offset < cursor or not size or offset + size > len(bundle):
            raise ValueError("XBTF frame points outside the texture payload")
    return cursor, names, frames


def merge_bundles(base, overlay, expected):
    base_end, base_names, base_frames = read_bundle(base)
    overlay_end, overlay_names, overlay_frames = read_bundle(overlay)
    if overlay_names != expected or base_names & overlay_names:
        raise ValueError("The packed Frame textures are missing or collide with the base XBT")

    overlay_header_size = overlay_end - HEADER.size
    headers = bytearray(base[:base_end] + overlay[HEADER.size:overlay_end])
    HEADER.pack_into(headers, 0, b"XBTF2", len(base_names) + len(overlay_names))
    for position, offset, _ in base_frames:
        OFFSET.pack_into(headers, position, offset + overlay_header_size)
    for position, offset, _ in overlay_frames:
        OFFSET.pack_into(headers, position + base_end - HEADER.size, offset + len(base) - HEADER.size)
    merged = bytes(headers) + base[base_end:] + overlay[overlay_end:]
    read_bundle(merged)
    return merged


def pack_frame_textures(media: Path, packer: str | None = None):
    packer = packer or which("kodi-TexturePacker") or which("TexturePacker")
    if not packer:
        raise RuntimeError("Install Kodi TexturePacker or pass --texture-packer with its path")

    frame = media / "frame"
    pngs = sorted(frame.rglob("*.png"))
    expected = {path.relative_to(media).as_posix().lower() for path in pngs}
    if not expected or len(expected) != len(pngs):
        raise ValueError("Expected unique Frame PNGs to pack")

    bundle = media / "Textures.xbt"
    with TemporaryDirectory(prefix="frame-texture-pack-") as workspace:
        work = Path(workspace)
        source = work / "media"
        copytree(frame, source / "frame")
        overlay = work / "Frame.xbt"
        result = subprocess.run(
            [packer, "-dupecheck", "-input", str(source), "-output", str(overlay)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        if not overlay.is_file():
            raise RuntimeError(f"TexturePacker produced no bundle:\n{result.stdout}")
        merged = merge_bundles(bundle.read_bytes(), overlay.read_bytes(), expected)

    bundle.write_bytes(merged)
    for path in pngs:
        path.unlink()
    print(f"Packed {len(expected)} Frame PNGs into Textures.xbt", flush=True)
