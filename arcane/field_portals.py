"""Unconditional original CEvnt links, with local position-trigger policy.

Only pinned record bodies are read. This is not a general field/script parser.
The original CEvnt reader is 0x46c6f0; destination flag/string/XYZ are at
object +18/+28/+34, with the source rectangle at +50.
"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import struct

from arcane.arcane_protocol import ArchiveReader, ProtocolError
from arcane.field_catalog import TravelError

REGISTRY = Path(__file__).with_name('data') / 'field-portals-v1.json'
REGISTRY_SHA256 = '36c457e647bdf5b9b4cac1994123fcb9985f628761acf5d39889e39ac580b274'


@dataclass(frozen=True)
class Portal:
    map_id: str
    event_id: int
    rectangle: tuple
    destination: str
    point: tuple

    def contains(self, x, y, z=0):
        # Ground-only activation is a local safeguard; flight is not restored.
        left, top, right, bottom = self.rectangle
        return z == 0 and left <= x < right and top <= y < bottom


def read_body(raw):
    """Decode only the no-condition/no-script/no-extra portal record variant."""
    r = ArchiveReader(raw)
    event_id, = struct.unpack('<I', r.read(4))
    rect = struct.unpack('<4i', r.read(16))
    flags = list(struct.unpack('<2I', r.read(8)))
    strings = [r.cstring(), r.cstring()]
    flags.extend(struct.unpack('<4I', r.read(16)))
    strings.append(r.cstring())
    flags.append(struct.unpack('<I', r.read(4))[0])
    strings.append(r.cstring())
    enabled, = struct.unpack('<I', r.read(4))
    target = r.cstring().decode('ascii')
    point = struct.unpack('<3i', r.read(12))
    if r.read(1) != b'\0' or r.position != len(raw) or enabled != 1 or any(flags) or any(strings):
        raise TravelError('조건부 지도 이벤트는 아직 지원하지 않습니다.')
    return event_id, rect, target, point


def load_portals(catalog):
    try:
        raw = REGISTRY.read_bytes()
        if hashlib.sha256(raw).hexdigest() != REGISTRY_SHA256:
            raise ValueError('portal registry fingerprint mismatch')
        data = json.loads(raw)
        listing = ''.join(f"{key}:{row['field_sha256']}\n" for key, row in sorted(catalog.entries.items()))
        if (data['schema_version'] != 1 or data['policy'] != 'unconditional_cevnt_position_v1' or
                data['field_list_sha256'] != hashlib.sha256(listing.encode('ascii')).hexdigest()):
            raise ValueError('portal source set mismatch')
        result = {key: [] for key in catalog.fields}
        sources = {}
        seen = set()
        for row in data['portals']:
            source = catalog.get(row['map_id'])
            destination = catalog.get(row['destination'])
            if source.id not in sources:
                sources[source.id] = source.path.read_bytes()
            offset, size = row['body_offset'], row['body_size']
            if type(offset) is not int or type(size) is not int or offset < 0 or not 1 <= size <= 4096:
                raise ValueError('invalid portal body range')
            body = sources[source.id][offset:offset+size]
            if len(body) != size or hashlib.sha256(body).hexdigest() != row['body_sha256']:
                raise ValueError('portal body mismatch')
            event_id, rect, target, point = read_body(body)
            expected_target = 'this field' if source.id == destination.id else destination.id.lower()+'.fld'
            if (event_id != row['event_id'] or rect != tuple(row['rectangle']) or
                    target != expected_target or point != tuple(row['point']) or
                    not source.contains(rect[0], rect[1]) or
                    not (rect[0] < rect[2] <= source.width and rect[1] < rect[3] <= source.height) or
                    not destination.contains(*point) or (source.id, event_id) in seen):
                raise ValueError('invalid portal link')
            seen.add((source.id, event_id))
            result[source.id].append(Portal(source.id, event_id, rect, destination.id, point))
        return {key: tuple(rows) for key, rows in result.items()}
    except (OSError, ValueError, KeyError, TypeError, struct.error, ProtocolError) as exc:
        raise TravelError('원본 포탈 자료를 확인할 수 없습니다. 지도 파일과 registry를 확인하세요.') from exc
