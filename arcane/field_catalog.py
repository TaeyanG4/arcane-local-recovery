"""Read original field headers and validate versioned local entry choices."""
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import re
import struct

from arcane.arcane_protocol import ArchiveReader, ProtocolError

FIELD_DIR = Path(__file__).resolve().parents[1] / 'runtime/field'
ENTRY_REGISTRY = Path(__file__).resolve().parent / 'data/field-entries-v1.json'
EDGE_REGISTRY = Path(__file__).resolve().parent / 'data/field-edge-entries-v1.json'
EDGE_REGISTRY_SHA256 = '94c41609beb8836bdd28557c28dee47215420e527b1424c3d2bc1fb6011121af'
DIRECTIONS = ('north', 'south', 'west', 'east')
DIRECTION_NAMES = ('북', '남', '서', '동')
ALIASES = dict(zip(('n', 's', 'w', 'e'), DIRECTIONS))
ALIASES.update(dict(zip(('북', '남', '서', '동'), DIRECTIONS)))
ALIASES.update(dict(zip(('북쪽', '남쪽', '서쪽', '동쪽'), DIRECTIONS)))
# The visual border (0x45ecd0) is 96 units, but the original exit cursor
# rectangles at 0x4bd145..0x4bd23d extend 200 units into the playable field.
EDGE_WIDTH = 200


class TravelError(ValueError):
    pass


@dataclass(frozen=True)
class Field:
    id: str
    path: Path
    name: str
    width: int
    height: int
    neighbors: tuple
    starts: tuple
    entry: tuple | None = None

    @property
    def extent(self):
        return self.width, self.height

    def contains(self, x, y, z=0):
        return 0 <= x < self.width and 0 <= y < self.height and 0 <= z <= 8192

    def entry_point(self):
        if self.entry is None:
            raise TravelError(f'{self.id} {self.name}: 진입 좌표가 registry에 없습니다.')
        return self.entry

    def edge(self, x, y):
        # Header +380/+384/+388/+38c = low y/high y/low x/high x,
        # independently confirmed by original cursor rectangles at 0x4bd145.
        edges = [i for i, hit in enumerate((y < EDGE_WIDTH, y >= self.height-EDGE_WIDTH,
                                           x < EDGE_WIDTH, x >= self.width-EDGE_WIDTH)) if hit]
        return edges[0] if len(edges) == 1 else None  # Ambiguous corners do not travel.


def read_field(path):
    with path.open('rb') as stream:
        r = ArchiveReader(stream.read(4096))
    r.read(4)
    if r.cstring() != b'ARCANE':
        raise ProtocolError(f'invalid field signature: {path.name}')
    r.read(8)  # Editor camera location, not a spawn point.
    width, height = struct.unpack('<ii', r.read(8))
    if not (EDGE_WIDTH*2 < width <= 65535 and EDGE_WIDTH*2 < height <= 65535):
        raise ProtocolError(f'invalid field size: {path.name}')
    r.read(4)
    name = r.cstring().decode('cp949')
    r.read(28)
    neighbors = []
    for _ in DIRECTIONS:
        value = r.cstring().decode('cp949')
        if value and not re.fullmatch(r'[A-Za-z0-9]{1,16}\.fld', value, re.IGNORECASE):
            raise ProtocolError(f'invalid field neighbor: {path.name}')
        neighbors.append(value[:-4].upper() if value else None)
    starts = tuple(struct.unpack('<iii', r.read(12)) for _ in range(8))
    return Field(path.stem.upper(), path, name, width, height, tuple(neighbors), starts)


class FieldCatalog:
    def __init__(self, directory=FIELD_DIR, registry_path=ENTRY_REGISTRY):
        fields = {}
        for path in sorted(Path(directory).glob('*.fld')):
            if not re.fullmatch(r'[A-Za-z0-9]{1,16}', path.stem):
                raise ProtocolError(f'invalid field filename: {path.name}')
            field = read_field(path)
            if field.id in fields:
                raise ProtocolError('duplicate field ID')
            fields[field.id] = field
        if not fields:
            raise TravelError('runtime/field에 지도 파일이 없습니다.')
        self.entries = self._read_entries(registry_path)
        if set(self.entries) != set(fields):
            raise TravelError('지도 파일과 진입점 registry의 ID 목록이 다릅니다.')
        self.fields = {}
        self._edge_entries = None
        self._portals = None
        for map_id, field in fields.items():
            record = self.entries[map_id]
            coords = (record['x'], record['y'], record['z'])
            if (not field.contains(*coords) or
                    not (EDGE_WIDTH <= coords[0] < field.width - EDGE_WIDTH and
                         EDGE_WIDTH <= coords[1] < field.height - EDGE_WIDTH)):
                raise TravelError(f'{map_id}: 진입 좌표가 지도 내부 범위를 벗어났습니다.')
            if record['source'] == 'header_start':
                index = record['evidence'].get('header_start_index')
                if type(index) is not int or not 0 <= index < len(field.starts) or field.starts[index] != coords:
                    raise TravelError(f'{map_id}: 원본 헤더 시작점 근거가 일치하지 않습니다.')
            if self._field_hash(field.path) != record['field_sha256']:
                raise TravelError(f'{map_id}: 지도 파일 해시가 진입점 근거와 다릅니다.')
            self.fields[map_id] = replace(field, entry=coords)

    @staticmethod
    def _field_hash(path):
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()

    @staticmethod
    def _read_entries(registry_path):
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError(f'duplicate registry key: {key}')
                result[key] = value
            return result
        try:
            data = json.loads(Path(registry_path).read_text(encoding='utf-8'),
                              object_pairs_hook=unique_object)
        except (OSError, ValueError) as exc:
            raise TravelError('지도 진입점 registry를 읽을 수 없습니다.') from exc
        if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('entries'), list):
            raise TravelError('지도 진입점 registry 형식이 올바르지 않습니다.')
        records = {}
        for row in data['entries']:
            if not isinstance(row, dict):
                raise TravelError('지도 진입점 항목이 올바르지 않습니다.')
            required = {'map_id','category','x','y','z','source','source_ref','field_sha256',
                        'entry_version','provisional','collision_checked','reachability_checked','evidence'}
            if set(row) != required:
                raise TravelError('지도 진입점 항목의 필수 근거가 빠졌습니다.')
            map_id = row['map_id']
            if (not isinstance(map_id, str) or not re.fullmatch(r'[A-Z0-9]{1,16}', map_id)
                    or map_id in records or row['category'] not in ('outdoor','special')
                    or any(type(row[key]) is not int for key in ('x','y','z','entry_version'))
                    or row['entry_version'] < 1
                    or row['source'] not in ('header_start','birth_place','local_static_reconstruction')
                    or not isinstance(row['source_ref'], str) or not row['source_ref'].strip()
                    or not isinstance(row['field_sha256'], str)
                    or not re.fullmatch(r'[0-9a-f]{64}', row['field_sha256'])
                    or any(type(row[key]) is not bool for key in
                           ('provisional','collision_checked','reachability_checked'))
                    or row['provisional'] != (row['source'] == 'local_static_reconstruction')
                    or not isinstance(row['evidence'], dict) or not row['evidence'].get('verification_stage')):
                raise TravelError(f'{map_id}: 지도 진입점 근거가 올바르지 않습니다.')
            records[map_id] = row
        listing = ''.join(f"{map_id}:{records[map_id]['field_sha256']}\n" for map_id in sorted(records))
        digest = hashlib.sha256(listing.encode('ascii')).hexdigest()
        if data.get('field_list_sha256') != digest:
            raise TravelError('지도 원본 목록 해시가 registry와 다릅니다.')
        return records

    def get(self, map_id):
        if not isinstance(map_id, str) or not re.fullmatch(r'[A-Za-z0-9]{1,16}', map_id):
            raise TravelError('허용된 지도 ID만 사용할 수 있습니다.')
        field = self.fields.get(map_id.upper())
        if field is None or not field.path.is_file():
            raise TravelError('해당 지도 파일이 없습니다. !exits 로 연결된 지도를 확인하세요.')
        if self._field_hash(field.path) != self.entries[field.id]['field_sha256']:
            raise TravelError('지도 파일이 확인된 원본과 달라졌습니다. 이동을 취소했습니다.')
        return field

    def list_maps(self, category):
        if category not in ('outdoor','special'):
            raise TravelError('!maps 야외 또는 !maps 특수로 확인하세요.')
        return [self.fields[map_id] for map_id in sorted(self.fields)
                if self.entries[map_id]['category'] == category]

    def portals(self, map_id):
        if self._portals is None:
            from arcane.field_portals import load_portals
            self._portals = load_portals(self)
        return self._portals[map_id.upper()]

    def crossing_point(self, source_id, destination_id, direction, x, y):
        """Opposite edge, retaining the transverse position where terrain allows.

        This is a documented local policy. Candidates avoid original terrain
        and decoded static obstacles; live dynamic collision remains client-side.
        Never silently fall back to a town/birth point or a faraway edge opening.
        """
        source = self.get(source_id)
        destination = self.get(destination_id)
        if (type(direction) is not int or direction not in range(4) or
                source.neighbors[direction] != destination.id or
                source.id == destination.id or not source.contains(x, y)):
            raise TravelError('경계 이동의 지도·방향·위치가 일치하지 않습니다.')
        if self._edge_entries is None:
            try:
                raw = EDGE_REGISTRY.read_bytes()
                if hashlib.sha256(raw).hexdigest() != EDGE_REGISTRY_SHA256:
                    raise ValueError('edge registry fingerprint mismatch')
                data = json.loads(raw)
                self._edge_entries = data['fields']
            except (OSError, ValueError, KeyError) as exc:
                raise TravelError('경계 진입점 자료를 확인할 수 없어 이동을 취소했습니다.') from exc
        record = self._edge_entries.get(destination.id)
        if record is None or record['field_sha256'] != self.entries[destination.id]['field_sha256']:
            raise TravelError('이 지도의 경계 진입점은 아직 복원되지 않았습니다.')
        side = direction ^ 1
        along = x if direction < 2 else y
        source_length = source.width if direction < 2 else source.height
        target_length = destination.width if direction < 2 else destination.height
        along = round(along * (target_length-1) / (source_length-1))
        along = max(240, min(target_length-240, along))
        ideal = ((along,240),(along,destination.height-240),
                 (240,along),(destination.width-240,along))[side]
        candidates = [p for p in record['sides'][side]
                      if abs(p[0 if direction < 2 else 1]-along) <= 512]
        if not candidates:
            raise TravelError('맞은편 경계의 가까운 곳에 진입 통로가 없습니다. 경계를 따라 조금 이동한 뒤 다시 시도하세요.')
        px, py = min(candidates, key=lambda p: ((p[0]-ideal[0])**2 + (p[1]-ideal[1])**2,
                                               abs(p[0 if direction < 2 else 1]-along), p))
        return px, py, 0

    def resolve(self, source, request):
        source = self.get(source)
        key = ALIASES.get(request.lower(), request.lower())
        if key in DIRECTIONS:
            direction = DIRECTIONS.index(key)
            target = source.neighbors[direction]
        else:
            target = request.upper()
            if target == source.id:
                raise TravelError('이미 이 지도에 있습니다.')
            try:
                direction = source.neighbors.index(target)
            except ValueError as exc:
                raise TravelError('직접 연결된 지도로만 이동할 수 있습니다. !exits 를 확인하세요.') from exc
        if not target:
            raise TravelError('이 방향에는 연결된 지도가 없습니다.')
        if target == source.id:
            raise TravelError('이미 이 지도에 있습니다.')
        destination = self.get(target)
        destination.entry_point()
        return destination, direction

    def exits(self, map_id):
        field = self.get(map_id)
        result = []
        for direction, target in enumerate(field.neighbors):
            if not target:
                continue
            if target == field.id:
                result.append(f'{DIRECTION_NAMES[direction]}: {target} (자기 지도 연결, 이동 없음)')
                continue
            try:
                destination = self.get(target)
                destination.entry_point()
                label = f'{destination.id} {destination.name}'
            except TravelError:
                label = f'{target} (파일/진입 좌표 미복원)'
            result.append(f'{DIRECTION_NAMES[direction]}: {label}')
        return result
