"""One-off, read-only MFC field-object boundary probe; not a runtime parser."""

from collections import Counter
from pathlib import Path
import struct
import sys


FIELD_DIR = Path(__file__).resolve().parents[2] / "runtime" / "field"


class ProbeError(ValueError):
    pass


class Reader:
    def __init__(self, data, pos=0):
        self.data = data
        self.pos = pos
        self.classes = {}
        self.next_index = 1

    def read(self, n):
        end = self.pos + n
        if n < 0 or end > len(self.data):
            raise ProbeError(f"truncated at {self.pos:#x}")
        value = self.data[self.pos:end]
        self.pos = end
        return value

    def byte(self):
        return self.read(1)[0]

    def word(self):
        return struct.unpack("<H", self.read(2))[0]

    def dword(self):
        return struct.unpack("<I", self.read(4))[0]

    def string(self):
        length = self.byte()
        if length == 0xff:
            length = self.word()
            if length == 0xffff:
                length = self.dword()
            elif length == 0xfffe:
                raise ProbeError("UTF-16 CString requires separate decoder")
        if length > 65536:
            raise ProbeError(f"oversized CString at {self.pos:#x}")
        return self.read(length)

    def object_class(self):
        tag_start = self.pos
        tag = self.word()
        if tag == 0:
            return None
        if tag == 0xffff:
            schema = self.word()
            name = self.read(self.word()).decode("ascii")
            self.classes[self.next_index] = name
            class_index = self.next_index
            self.next_index += 1
        elif tag & 0x8000:
            class_index = tag & 0x7fff
            name = self.classes.get(class_index)
            if name is None:
                raise ProbeError(f"unknown class tag {tag:#x} at {tag_start:#x}")
            schema = None
        else:
            raise ProbeError(f"object reference {tag:#x} at {tag_start:#x}")
        object_index = self.next_index
        self.next_index += 1
        return name, class_index, object_index, schema


def read_obj(r):
    kind, subtype, variant = r.word(), r.word(), r.byte()
    x, y, z = r.word(), r.word(), r.word()
    a, b = r.byte(), r.byte()
    return dict(kind=kind, subtype=subtype, variant=variant, x=x, y=y, z=z, a=a, b=b)


def read_anim(r):
    kind, subtype, variant = r.word(), r.word(), r.byte()
    x, y, z = r.word(), r.word(), r.word()
    a, b = r.byte(), r.byte()
    wire_id = r.dword()
    names = [r.string() for _ in range(3)]
    c, d = r.byte(), r.byte()
    has_extra = r.byte()
    e, f, g = r.byte(), r.word(), r.byte()
    if has_extra:
        raise ProbeError(f"CAnim optional payload at {r.pos:#x}, flag={has_extra}")
    return dict(kind=kind, subtype=subtype, variant=variant, x=x, y=y, z=z,
                a=a, b=b, wire_id=wire_id, names=names, c=c, d=d, e=e, f=f, g=g)


def read_sign(r):
    item = read_anim(r)
    item["sign_value"] = r.dword()
    item["sign_text"] = r.string()
    return item


def read_event(r):
    event_id = r.dword()
    rectangle = struct.unpack("<4i", r.read(16))
    a, b = r.dword(), r.dword()
    name, script = r.string(), r.string()
    c, d, e, f = r.dword(), r.dword(), r.dword(), r.dword()
    label = r.string()
    g = r.dword()
    target = r.string()
    h = r.dword()
    message = r.string()
    vector = struct.unpack("<3i", r.read(12))
    has_extra = r.byte()
    if has_extra:
        extra_type, extra_id, extra_text = r.byte(), r.dword(), r.string()
    else:
        extra_type, extra_id, extra_text = None, None, None
    return dict(event_id=event_id, rectangle=rectangle, a=a, b=b,
                name=name, script=script, c=c, d=d, e=e, f=f,
                label=label, g=g, target=target, h=h, message=message, vector=vector,
                extra_type=extra_type, extra_id=extra_id, extra_text=extra_text)


def read_block_region(r):
    rectangle = struct.unpack("<4i", r.read(16))
    values = struct.unpack("<4I", r.read(16))
    return dict(rectangle=rectangle, values=values)


def probe(field_id):
    if not field_id.isalnum() or len(field_id) > 16:
        raise ProbeError("invalid field ID")
    data = (FIELD_DIR / (field_id.upper() + ".fld")).read_bytes()
    name_at = data.find(b"CWordArray")
    if name_at < 14:
        raise ProbeError("missing initial tile class")
    count = struct.unpack_from("<I", data, name_at - 14)[0]
    r = Reader(data, name_at - 6)
    for layer in range(count):
        if layer:
            present = r.dword()
            if not present:
                continue
        object_type = r.object_class()
        if object_type is None or object_type[0] != "CWordArray":
            raise ProbeError(f"unexpected layer object at {r.pos:#x}: {object_type}")
        n = r.word()
        if n != 65025:
            raise ProbeError(f"unexpected tile count {n} at {r.pos:#x}")
        r.read(n * 2)
    print(field_id.upper(), "tile_end", hex(r.pos), "outer_count", end=" ")
    outer_count = r.word()
    print(outer_count)
    objects = []
    for group in range(3):
        if group:
            outer_count = r.word()
            print("group", group, "outer_count", outer_count)
        for outer in range(outer_count):
            start = r.pos
            object_type = r.object_class()
            if object_type is None or object_type[0] not in ("CObjArray", "CObArray"):
                raise ProbeError(f"unexpected object array at {start:#x}: {object_type}")
            object_count = r.word()
            print("array", group, outer, "offset", hex(start), "objects", object_count)
            for index in range(object_count):
                start = r.pos
                object_type = r.object_class()
                if object_type is None:
                    objects.append((group, outer, index, "null", start, None))
                    continue
                name = object_type[0]
                if name == "CObj":
                    item = read_obj(r)
                elif name == "CAnim":
                    item = read_anim(r)
                elif name == "CSign":
                    item = read_sign(r)
                elif name == "CEvnt":
                    item = read_event(r)
                elif name == "CBlkRegion":
                    item = read_block_region(r)
                else:
                    print("unhandled", group, outer, index, name, hex(start), "class", object_type)
                    print("parsed", len(objects), "position", hex(r.pos))
                    return objects
                objects.append((group, outer, index, name, start, item))
    print("parsed", len(objects), "end", hex(r.pos), "types", dict(Counter(x[3] for x in objects)))
    return objects


if __name__ == "__main__":
    probe(sys.argv[1] if len(sys.argv) > 1 else "K07")
