"""Version 1.0.0: original map overlay from the pinned CEvnt portal registry.

Numbers identify directed transfers: [n] is the trigger, >n the exact landing.
Dotted lines are teleport links, never inferred walking routes. No save/network
state is changed. GDI draws only into the original map's off-screen CDC.
"""
import hashlib
import json
import re

from arcane.field_portals import REGISTRY, REGISTRY_SHA256

SITE = 0x4A4A9F
ORIGINAL = bytes.fromhex('e8 85 86 04 00')  # CString destructor at map render tail
WHITE, GOLD, CYAN = 0xE8E8E8, 0x70DCFF, 0xFFE880


def sites():
    return [(SITE, ORIGINAL, 'map_overlay'),
            (0x4a3435, bytes.fromhex('8b 80 68 05 00 00'), 'map_ctor_kind'),
            (0x4a3a83, bytes.fromhex('8b 85 68 05 00 00'), 'map_render_kind')]


def project(value, scale=300):
    return value * scale // 8160


def commands():
    raw = REGISTRY.read_bytes()
    if hashlib.sha256(raw).hexdigest() != REGISTRY_SHA256:
        raise ValueError('Map overlay portal registry fingerprint mismatch')
    rows = json.loads(raw)['portals']
    groups = {}
    for row in rows:
        groups.setdefault(row['map_id'], []).append(row)
    result = {}
    for key, portals in sorted(groups.items()):
        out = [(1, -240, -25, f'{key} 이동 안내', GOLD),
               (1, -240, 0, '[번호] 출발 / >번호 도착', WHITE),
               (1, -240, 20, '점선: 포탈 이동 연결', CYAN),
               (1, -240, 38, '점선은 걷는 길이 아닙니다.', WHITE),
               (1, 310, -25, '연결 목적지', GOLD)]
        marks = []
        for number, row in enumerate(sorted(portals, key=lambda r:r['event_id']), 1):
            left, top, right, bottom = row['rectangle']
            x, y = project((left + right)//2), project((top + bottom)//2)
            destination = row['destination']
            if destination == key:
                dx, dy = (project(v) for v in row['point'][:2])
                out.append((2, x, y, dx, dy))
                marks.append((3, dx, dy, 0, 0))
                marks.append((1, min(dx+4, 278), min(dy+4, 282), f'>{number}', CYAN))
                label = f'[{number}] -> >{number} (내부 이동)'
            else:
                label = f'[{number}] -> {destination}'
                if re.fullmatch('[A-P][0-9]{2}', destination):
                    label += ' (야외 출구)'
                else:
                    label += ' (던전 입구)'
            marks.append((3, x, y, 0, 0))
            marks.append((1, max(0, x-16), max(0, y-14), f'[{number}]', GOLD))
            out.append((1, 310, (number-1)*22, label, WHITE))
        out.extend(marks)  # labels remain above the connection strokes
        result[key.lower()] = out
    entrances = [r for r in rows if re.fullmatch('[A-P][0-9]{2}', r['map_id'])
                 and not re.fullmatch('[A-P][0-9]{2}', r['destination'])]
    world = [(1,-230,-28,'던전 입구',GOLD),
             (1,-230,-5,'번호가 있는 지역으로 이동한 뒤',WHITE),
             (1,-230,13,'지역 지도를 열어 입구를 찾으세요.',WHITE),
             (1,330,-28,'입구가 있는 지역',GOLD)]
    for n, row in enumerate(sorted(entrances, key=lambda r:r['map_id']), 1):
        key = row['map_id']
        x = (ord(key[0])-65)*20 + project(sum(row['rectangle'][::2])//2,20)
        y = (int(key[1:])-1)*20 + project(sum(row['rectangle'][1::2])//2,20)
        world.append((1,x,y,f'[{n}]',GOLD))
        world.append((1,330,(n-1)*22,f'[{n}] {key} -> {row["destination"]}',WHITE))
    result[''] = world
    return result


def emit_map_overlay(a):
    def api(address):
        a.emit('ff 15'); a.word(address)

    # ND2 stores type 0x12, while original map compares only literal 2/4.
    # Permit its local terrain in this map UI; preserve actual field flags.
    for site, original, label in sites()[1:]:
        a.label(label); a.data.extend(original)
        a.emit('83 f8 12'); a.branch('0f 85', label+'_done')
        a.emit('b8 02 00 00 00')
        a.label(label+'_done'); a.branch('e9', site+len(original))

    a.label('map_overlay')
    a.branch('e8', 0x4ED129)  # preserve displaced CString release
    a.emit('9c 60 8d 6c 24 24')  # EBP = original render frame
    a.emit('8b 85 f0 00 00 00 85 c0'); a.branch('0f 84', 'map_done')
    a.emit('8b 78 08 85 ff'); a.branch('0f 84', 'map_done')  # CDC.hDC
    a.emit('8b 45 40 83 b8 a8 00 00 00 00')
    a.branch('0f 84', 'map_world')
    a.emit('a1 e4 cc 58 00 85 c0'); a.branch('0f 84', 'map_done')
    a.emit('8b 90 dc 04 00 00 85 d2'); a.branch('0f 84', 'map_done')
    # Exact ASCII ID (case insensitive), optionally followed by .fld.
    for key in commands():
        if not key:
            continue
        for n, char in enumerate(key):
            a.emit(f'8a 42 {n:02x} 0c 20 3c {ord(char):02x}')
            a.branch('0f 85', 'map_next_'+key)
        a.emit(f'80 7a {len(key):02x} 00'); a.branch('0f 84', 'map_found_'+key)
        for n, char in enumerate('.fld', len(key)):
            a.emit(f'8a 42 {n:02x} 0c 20 3c {ord(char):02x}')
            a.branch('0f 85', 'map_next_'+key)
        a.emit(f'80 7a {len(key)+4:02x} 00'); a.branch('0f 85', 'map_next_'+key)
        a.label('map_found_'+key)
        a.emit('be'); a.address('map_rows_'+key)
        a.branch('e9', 'map_draw')
        a.label('map_next_'+key)
    a.branch('e9', 'map_done')
    a.label('map_world'); a.emit('be'); a.address('map_rows_')
    a.label('map_draw')
    a.emit('57'); api(0x50E094)  # SaveDC, leave nothing changed on exit
    a.emit('85 c0'); a.branch('0f 84', 'map_done')
    a.emit('50 6a 00 6a 00')  # saved DC index, pen handle, font handle
    a.emit('68'); a.address('map_font')
    for value in (0,4,0,0,129,0,0,0,400,0,0,0,0xFFFFFFF3):
        a.emit('68'); a.word(value)
    api(0x50E05C)
    a.emit('89 04 24 85 c0'); a.branch('0f 84', 'map_cleanup')
    a.emit('50 57'); api(0x50E068)
    a.emit('68 80 b0 b0 00 6a 01 6a 02'); api(0x50E0E4)  # dotted pen
    a.emit('89 44 24 04 85 c0'); a.branch('0f 84', 'map_cleanup')
    a.emit('50 57'); api(0x50E068)
    a.emit('6a 00'); api(0x50E06C)  # stock white brush for exact endpoint dots
    a.emit('85 c0'); a.branch('0f 84', 'map_cleanup')
    a.emit('50 57'); api(0x50E068)
    a.emit('6a 00 57'); api(0x50E07C)  # opaque black label background
    a.emit('6a 02 57'); api(0x50E078)
    a.label('map_row')
    a.emit('8b 06 85 c0'); a.branch('0f 84', 'map_cleanup')
    a.emit('83 f8 02'); a.branch('0f 84', 'map_line')
    a.emit('83 f8 03'); a.branch('0f 84', 'map_point')
    a.emit('ff 76 14 57'); api(0x50E070)
    a.emit('ff 76 10 ff 76 0c 8b 46 08 03 45 30 50 8b 46 04 03 45 28 50 57')
    api(0x50E0B0)
    a.branch('e9', 'map_next_row')
    a.label('map_line')
    a.emit('6a 00 8b 46 08 03 45 30 50 8b 46 04 03 45 28 50 57')
    api(0x50E0D0)
    a.emit('8b 46 10 03 45 30 50 8b 46 0c 03 45 28 50 57')
    api(0x50E0D4)
    a.branch('e9', 'map_next_row')
    a.label('map_point')
    a.emit('8b 46 04 03 45 28 8b 56 08 03 55 30')
    a.emit('83 c2 03 52 83 c0 03 50 83 ea 05 52 83 e8 05 50 57')
    api(0x50E088)
    a.label('map_next_row'); a.emit('83 c6 18'); a.branch('e9', 'map_row')
    a.label('map_cleanup')
    a.emit('ff 74 24 08 57'); api(0x50E098)
    a.emit('58 85 c0'); a.branch('0f 84', 'map_delete_pen')
    a.emit('50'); api(0x50E038)
    a.label('map_delete_pen')
    a.emit('58 85 c0'); a.branch('0f 84', 'map_pop_dc')
    a.emit('50'); api(0x50E038)
    a.label('map_pop_dc'); a.emit('83 c4 04')
    a.label('map_done'); a.emit('61 9d'); a.branch('e9', SITE+5)
    strings = {}
    for key, rows in commands().items():
        a.label('map_rows_'+key)
        for i, row in enumerate(rows):
            kind, x, y, arg, tail = row
            for value in (kind, x, y): a.word(value & 0xFFFFFFFF)
            if kind == 1:
                raw = arg.encode('cp949')
                label = strings.setdefault(raw, f'map_text_{key}_{i}')
                a.address(label); a.word(len(raw)); a.word(tail)
            else:
                a.word(arg); a.word(tail); a.word(0)
        a.data.extend(bytes(24))
    strings['굴림'.encode('cp949')] = 'map_font'
    for raw, label in strings.items():
        a.label(label); a.data.extend(raw+b'\0')
