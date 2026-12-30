"""
Cooked Unreal 4 textures (`unreal4.py` packages): the pixels of one level of a
`Texture2D`.

After the texture's tagged properties Unreal 4.2x writes two strip flags, the
cooked flag, then per platform the pixel format's name, a 64-bit skip offset
and the platform data: width, height, packed slice count, the format as a
string, the first mip to serialize and the mip table. Each mip is its cooked
flag, its bulk data and its width, height and depth. Bulk data is a flag
word, the element count and size on disk (64-bit with `BULKDATA_Size64Bit`),
and a 64-bit offset; where the flags say so the bytes follow inline, else
they are in the package's `.ubulk` at that offset, or at the end of the
package (`.uexp`, counted from the start of the `.uasset`).

The platform data is found by its shape - width, height, slices, then the
format string - so the property layout does not matter. Checked on a racing
game's track textures: 2048 x 2048 DXT1, twelve levels, the large ones in the
`.ubulk` back to back, the small tail inline.
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass

import numpy as np

from .unreal4 import Package4
from .unrealtexture import FORMATS, TextureError, _dds

BULK_SIZE64 = 0x2000
BULK_INLINE = 0x40
BULK_SEPARATE = 0x100
BULK_UNUSED = 0x20
BULK_OPTIONAL = 0x800
BULK_NO_FIXUP = 0x10000


@dataclass
class Mip4:
    width: int
    height: int
    flags: int
    size: int
    offset: int
    inline: bytes | None  # the bytes when stored inline in the export


def _platform4(data: bytes):
    """(format, [Mip4]) of a texture export's first cooked platform, or None."""
    for name in FORMATS:
        text = name.encode("ascii") + b"\0"
        tag = struct.pack("<i", len(text)) + text
        at = data.find(tag)
        while at >= 12:
            width, height, _packed = struct.unpack_from("<iii", data, at - 12)
            if 0 < width <= 16384 and 0 < height <= 16384:
                try:
                    return name, _mips(data, at + len(tag))
                except (struct.error, TextureError):
                    pass
            at = data.find(tag, at + 1)
    return None


def _mips(data: bytes, cursor: int) -> list[Mip4]:
    _first, count = struct.unpack_from("<ii", data, cursor)
    cursor += 8
    if not 0 < count <= 16:
        raise TextureError(f"{count} mip levels")
    out = []
    for _ in range(count):
        cooked, flags = struct.unpack_from("<II", data, cursor)
        cursor += 8
        if cooked > 1:
            raise TextureError("mip cooked flag is not a flag")
        if flags & BULK_SIZE64:
            _count, size, offset = struct.unpack_from("<qqq", data, cursor)
            cursor += 24
        else:
            _count, size, offset = struct.unpack_from("<iiq", data, cursor)
            cursor += 16
        if size < 0 or size > 1 << 30:
            raise TextureError("mip size out of range")
        inline = None
        if flags & BULK_INLINE and not flags & BULK_UNUSED:
            inline = data[cursor : cursor + size]
            cursor += size
        w, h, _d = struct.unpack_from("<iii", data, cursor)
        cursor += 12
        if not (0 < w <= 16384 and 0 < h <= 16384):
            raise TextureError("mip size is not a picture size")
        out.append(Mip4(w, h, flags, size, offset, inline))
    return out


def texture_levels(package: Package4) -> tuple[str, list[Mip4]]:
    export = next((e for e in package.exports if package.class_name(e) in ("Texture2D", "LightMapTexture2D")), None)
    if export is None:
        raise TextureError(f"{package.path}: not a 2D texture")
    found = _platform4(package.export_data(export))
    if found is None:
        raise TextureError(f"{package.path}: no cooked pixels in a known format")
    return found


def _payload(package: Package4, mip: Mip4) -> bytes | None:
    if mip.flags & BULK_UNUSED or mip.size == 0:
        return None
    if mip.inline is not None:
        return mip.inline
    if mip.flags & BULK_OPTIONAL:
        return None
    if mip.flags & BULK_SEPARATE:
        if package.ubulk is None:
            return None
        return package.ubulk[mip.offset : mip.offset + mip.size]
    # At the end of the package: counted from the start of the .uasset.
    blob = package.uexp if package.uexp is not None else package.uasset
    off = mip.offset - (package.summary.header_size if package.uexp is not None else 0)
    if not mip.flags & BULK_NO_FIXUP:
        off += getattr(package.summary, "bulk_start", 0) or 0
    return blob[off : off + mip.size] if off >= 0 else None


def read_texture4(package: Package4, *, largest: int = 2048) -> np.ndarray:
    """A texture as (height, width, 4) uint8 sRGB-as-stored, its level no larger than `largest`."""
    from PIL import Image

    name, mips = texture_levels(package)
    candidates = [m for m in mips if max(m.width, m.height) <= largest] or [mips[-1]]
    for mip in candidates:
        payload = _payload(package, mip)
        if payload is None:
            continue
        dxgi, per = FORMATS[name]
        if per < 0:
            need = mip.width * mip.height * -per
            if len(payload) < need:
                continue
            mode = {-4: "RGBA", -1: "L"}[per]
            image = Image.frombytes(mode, (mip.width, mip.height), payload[:need])
            if name == "PF_B8G8R8A8":
                b, g, r, a = image.split()
                image = Image.merge("RGBA", (r, g, b, a))
        else:
            need = max(1, -(-mip.width // 4)) * max(1, -(-mip.height // 4)) * per
            if len(payload) < need:
                continue
            with Image.open(io.BytesIO(_dds(mip.width, mip.height, dxgi, payload[:need]))) as im:
                image = im.convert("RGBA")
        return np.asarray(image.convert("RGBA"), dtype=np.uint8).copy()
    raise TextureError(f"{package.path}: no level of the picture is stored")
