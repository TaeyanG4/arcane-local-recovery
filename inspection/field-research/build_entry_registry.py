"""Build the version-one field entry registry from preserved headers and a static probe.

This tool reads original assets only. It never runs the game or opens a save DB.
Run from the project root. --check compares the committed registry without writing.
Version: 1.7.0; independent outdoor/dungeon/regional navigation evidence profiles.
"""

import argparse
from collections import deque
from contextlib import redirect_stdout
import hashlib
from io import StringIO
import json
from pathlib import Path
import re
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'tools')]
from arcane.field_catalog import EDGE_WIDTH, read_field  # noqa: E402
from probe_entry_candidates import (CANDIDATES, TileMetadata, SpriteFrames,
                                    sprite_names, read_tiles)  # noqa: E402
from probe_objects import Reader, probe, read_event  # noqa: E402
from resource_catalog import SOURCE  # noqa: E402

FIELD_DIR = ROOT / 'runtime/field'
PROBE = Path(__file__).with_name('entry-probe-batch06.json')
OUTPUT = ROOT / 'arcane/data/field-entries-v1.json'
REPORT = 'docs/sol-field-research.md:228-254'
PROBE_SOURCE = 'inspection/field-research/probe_entry_candidates.py'


def navigation_geometry(map_id, metadata, frames, *, avoid_portals=True):
    """All-frame static geometry; unknown/malformed geometry rejects the build."""
    tiles = read_tiles(map_id)
    terrain = bytearray(metadata.blocked(tile) for tile in tiles)
    rectangles = []
    with redirect_stdout(StringIO()):
        objects = probe(map_id)
    for _, _, _, kind, _, item in objects:
        if kind == 'CBlkRegion' or (avoid_portals and kind == 'CEvnt' and item['h']):
            # Movement events/portals are avoided by local policy. Ordinary
            # event volumes (e.g. flag256 covering a whole hunting ground)
            # are not physical walls. Their other effects remain unimplemented.
            rectangles.append(tuple(item['rectangle']))
        elif kind in ('CObj','CAnim','CSign'):
            variants = frames.read_native(item['kind'],item['subtype'],
                None if kind=='CAnim' else item['variant'])
            for (l,t,r,b),height,flag34,flag35 in variants:
                if flag34 == 1 and flag35 == 0 and item['z']+height//2 > 0 and r>l and b>t:
                    rectangles.append((item['x']+l,item['y']+t,item['x']+r,item['y']+b))
    return terrain, sorted(set(rectangles))


def navigation_cells(terrain, rectangles, *, cell_size=32, footprint_half=32):
    if len(terrain) != 255*255 or cell_size not in (8,16,32) or not 1 <= footprint_half <= 64:
        raise ValueError('unsupported navigation dimensions or footprint')
    if (cell_size,footprint_half) != (32,32):
        # Candidate profiles retain clearance for EVERY point in a cell, not
        # just its center. Rasterizing a dilated obstacle is conservative at
        # boundaries; native RECT checks must validate each accepted profile.
        width=8160//cell_size
        clear=bytearray(b'\1')*(width*width)
        blockers=[(i%255*32,i//255*32,(i%255+1)*32,(i//255+1)*32)
                  for i,value in enumerate(terrain) if value]+list(rectangles)
        for l,t,r,b in blockers:
            x0=max(0,(l-footprint_half)//cell_size)
            x1=min(width,(r+footprint_half)//cell_size+1)
            if x0>=x1:continue
            blank=bytes(x1-x0)
            for y in range(max(0,(t-footprint_half)//cell_size),
                           min(width,(b+footprint_half)//cell_size+1)):
                clear[y*width+x0:y*width+x1]=blank
        border=(footprint_half+cell_size-1)//cell_size
        for y in range(width):
            if y<border or y>=width-border:
                clear[y*width:(y+1)*width]=bytes(width)
            else:
                clear[y*width:y*width+border]=bytes(border)
                clear[(y+1)*width-border:(y+1)*width]=bytes(border)
        return clear
    # Every point in an allowed 32px cell has a conservative 32px square
    # footprint. Neighboring terrain cells and expanded object rectangles must
    # all be clear; checking only cell centers would permit corner clipping.
    clear = bytearray(65025)
    for y in range(1,254):
        for x in range(1,254):
            i=y*255+x
            clear[i]=int(not any(terrain[i+dy*255+dx] for dy in (-1,0,1) for dx in (-1,0,1)))
    for l,t,r,b in rectangles:
        for y in range(max(0,(t-32)//32),min(254,(b+32)//32)+1):
            for x in range(max(0,(l-32)//32),min(254,(r+32)//32)+1):
                clear[y*255+x]=0
    return clear


def build_navigation():
    return _build_navigation(('K07','L12'),32,32,'monster_ground_static_v1')


def build_dungeon_navigation():
    return _build_navigation(('OLD',),8,8,'dungeon_ground_static_v1')


def build_frontier_navigation():
    return _build_navigation(('K08','L11'),32,32,'frontier_ground_static_v1')


def build_regional_navigation():
    return _build_navigation(('I08','I09'),32,32,'regional_ground_static_v1')


def _build_navigation(maps, cell_size, footprint_half, policy):
    source = {r['map_id']:r for r in build()['entries']}
    metadata=TileMetadata();frames=SpriteFrames(sprite_names())
    fields={}
    for map_id in maps:
        terrain,rectangles=navigation_geometry(map_id,metadata,frames)
        clear=navigation_cells(terrain,rectangles,cell_size=cell_size,footprint_half=footprint_half)
        packed=bytearray((len(clear)+7)//8)
        for i,allowed in enumerate(clear):
            if allowed:packed[i//8]|=1<<(i%8)
        fields[map_id]=dict(field_sha256=source[map_id]['field_sha256'],
            walkable_hex=packed.hex(),clear_cells=sum(clear),rectangles=len(rectangles))
    root=ROOT/'runtime'
    manifest={str(p.relative_to(root)).replace('\\','/'):hashlib.sha256(raw).hexdigest()
              for p,raw in {**metadata.files,**frames.files}.items()}
    manifest['tile/arc.tle']=hashlib.sha256(metadata.index).hexdigest()
    manifest['Arcane.res']=hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    return dict(schema_version=1,policy=policy,cell_size=cell_size,
        width=8160//cell_size,height=8160//cell_size,footprint_half=footprint_half,
        assets=dict(sorted(manifest.items())),fields=fields)


def build_portals():
    """Allowlist unconditional CEvnt records; never infer missing links."""
    source = build()
    records = []
    for row in source['entries']:
        path = FIELD_DIR / (row['map_id'] + '.fld')
        raw = path.read_bytes()
        with redirect_stdout(StringIO()):
            objects = probe(row['map_id'])
        for _, _, _, kind, offset, item in objects:
            if kind != 'CEvnt' or item['h'] != 1:
                continue
            if (any(item[key] for key in ('a', 'b', 'c', 'd', 'e', 'f', 'g')) or
                    any(item[key] for key in ('name', 'script', 'label', 'target')) or
                    item['extra_type'] is not None):
                raise ValueError('conditional portal needs separate analysis')
            target = item['message'].decode('ascii')
            if target != 'this field' and not re.fullmatch(r'[a-z0-9]{1,16}\.fld', target):
                raise ValueError('unrecognized portal destination')
            # MFC first class tag is ffff/schema/name; later tags are WORDs.
            tag = struct.unpack_from('<H', raw, offset)[0]
            body = offset + (6 + struct.unpack_from('<H', raw, offset + 4)[0]
                             if tag == 0xffff else 2)
            reader = Reader(raw, body)
            if read_event(reader) != item:
                raise ValueError('event body boundary mismatch')
            records.append(dict(map_id=row['map_id'], event_id=item['event_id'],
                rectangle=item['rectangle'], destination=(row['map_id'] if target == 'this field'
                                                          else target[:-4].upper()),
                point=item['vector'], body_offset=body, body_size=reader.pos-body,
                body_sha256=hashlib.sha256(raw[body:reader.pos]).hexdigest()))
    return dict(schema_version=1, policy='unconditional_cevnt_position_v1',
                field_list_sha256=source['field_list_sha256'], portals=records)


def edge_clearance(field, metadata, frames):
    """Conservative 32px grid, not a claim of native dynamic pathfinding.

    Terrain is the original bit0 raster source. Reserve 24px from decoded
    static collision rectangles and 96px from opaque sprite centers. Require
    all nine neighboring terrain cells and a component of at least 128 cells.
    """
    if field.extent != (8160, 8160):
        raise ValueError('unsupported edge grid dimensions')
    tiles = read_tiles(field.id)
    terrain = bytearray(metadata.blocked(tile) for tile in tiles)
    blocked = bytearray(terrain)
    with redirect_stdout(StringIO()):
        objects = probe(field.id)
    opaque = 0
    for _, _, _, kind, _, item in objects:
        rect = None
        margin = 24
        if kind in ('CBlkRegion', 'CEvnt'):
            # Avoid spawning inside an unimplemented scripted trigger too.
            rect = item['rectangle']
        elif kind in ('CObj', 'CAnim', 'CSign'):
            try:
                relative, height, flag34, flag35 = frames.read(
                    item['kind'], item['subtype'], item['variant'])
                if flag34 == 1 and flag35 == 0 and item['z'] + height // 2 > 0:
                    l, t, r, b = relative
                    if r > l and b > t:
                        rect = (item['x']+l, item['y']+t, item['x']+r, item['y']+b)
            except (ValueError, OSError):
                opaque += 1
                rect = (item['x'], item['y'], item['x'], item['y'])
                margin = 96
        if rect is not None:
            l, t, r, b = rect
            for ty in range(max(0, (t-margin)//32), min(254, (b+margin)//32)+1):
                for tx in range(max(0, (l-margin)//32), min(254, (r+margin)//32)+1):
                    blocked[ty*255+tx] = 1
    clear = bytearray(65025)
    for y in range(1, 254):
        for x in range(1, 254):
            i = y*255+x
            if not blocked[i] and not any(terrain[i+dy*255+dx]
                                          for dy in (-1,0,1) for dx in (-1,0,1)):
                clear[i] = 1
    seen = bytearray(65025)
    for start in range(65025):
        if not clear[start] or seen[start]:
            continue
        todo = deque([start]); seen[start] = 1; component = []
        while todo:
            i = todo.popleft(); component.append(i)
            for j in (i-255,i+255,i-1,i+1):
                if 0 <= j < 65025 and clear[j] and not seen[j]:
                    seen[j] = 1; todo.append(j)
        if len(component) < 128:
            for i in component: clear[i] = 0
    return clear, opaque


def build_edges():
    source = build()
    metadata = TileMetadata(); frames = SpriteFrames(sprite_names())
    fields = {}
    for row in source['entries']:
        if row['category'] != 'outdoor':
            continue
        field = read_field(FIELD_DIR / (row['map_id']+'.fld'))
        clear, opaque = edge_clearance(field, metadata, frames)
        sides = []
        for side in range(4):
            points = []
            for along in range(240, 7921, 32):
                for depth in range(240, 1009, 32):
                    point = ((along,depth),(along,8160-depth),
                             (depth,along),(8160-depth,along))[side]
                    x,y = point
                    if clear[(y//32)*255+x//32]:
                        points.append(list(point)); break
            sides.append(points)
        fields[field.id] = dict(field_sha256=row['field_sha256'], sides=sides,
                               opaque_sprites=opaque)
    return dict(schema_version=1, policy='opposite_edge_static_v1',
                field_list_sha256=source['field_list_sha256'],
                margin=240, max_depth=1008, max_lateral_shift=512,
                native_dynamic_path_verified=False, fields=fields)


def selected_header_start(field):
    for index, (x, y, z) in enumerate(field.starts):
        if (field.contains(x, y, z) and EDGE_WIDTH <= x < field.width - EDGE_WIDTH
                and EDGE_WIDTH <= y < field.height - EDGE_WIDTH):
            return index, (x, y, z)
    return None


def build():
    probes = json.loads(PROBE.read_text(encoding='utf-8-sig'))
    by_id = {row['map']: row for row in probes}
    if len(by_id) != len(probes) or set(by_id) != set(CANDIDATES) or len(by_id) != 15:
        raise ValueError('15 provisional probe rows must match the selected candidates')
    entries = []
    for path in sorted(FIELD_DIR.glob('*.fld'), key=lambda p: p.stem.upper()):
        field = read_field(path)
        is_local = field.id in CANDIDATES
        if is_local:
            probe = by_id[field.id]
            coords = tuple(CANDIDATES[field.id])
            if tuple(probe['candidate']) != coords or probe['tile_blocked']:
                raise ValueError(f'{field.id}: candidate/probe mismatch')
            evidence = {key: probe[key] for key in (
                'verification_stage', 'tile_id', 'tile_metadata',
                'terrain_clearance_px', 'active_rect_clearance_px',
                'all_decoded_rect_clearance_px', 'block_region_clearance_px',
                'unknown_nearest_center_px', 'tile_component_size',
                'tile_component_sides', 'event_ids_at_candidate', 'unknown_sprites')}
            evidence['static_probe'] = PROBE_SOURCE
            source = 'local_static_reconstruction'
            source_ref = f'{REPORT} ({field.id}); {PROBE_SOURCE}:CANDIDATES[{field.id}]'
        else:
            chosen = selected_header_start(field)
            if chosen is None:
                raise ValueError(f'{field.id}: missing authored or provisional entry')
            index, coords = chosen
            evidence = {'verification_stage': 'header_bounds_only',
                        'header_start_index': index}
            source = 'header_start'
            source_ref = f'runtime/field/{path.name}:header.start[{index}]'
        x, y, z = coords
        if not (field.contains(x, y, z) and EDGE_WIDTH <= x < field.width - EDGE_WIDTH
                and EDGE_WIDTH <= y < field.height - EDGE_WIDTH):
            raise ValueError(f'{field.id}: selected point is outside the interior')
        entries.append({
            'map_id': field.id,
            'category': 'outdoor' if field.id[0] in 'HIJKLMN' and field.id[1:].isdigit() else 'special',
            'x': x, 'y': y, 'z': z, 'source': source, 'source_ref': source_ref,
            'field_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'entry_version': 1, 'provisional': is_local,
            'collision_checked': False, 'reachability_checked': False,
            'evidence': evidence,
        })
    if (len(entries) != 44 or sum(e['category'] == 'outdoor' for e in entries) != 31
            or sum(e['provisional'] for e in entries) != 15):
        raise ValueError('field/category/entry counts differ from the reviewed design')
    listing = ''.join(f"{e['map_id']}:{e['field_sha256']}\n" for e in entries)
    digest = hashlib.sha256(listing.encode('ascii')).hexdigest()
    if digest != 'da8c13bd9984a8053f051e2fe655645f523abfeff8d127796f3719cb789f3e1a':
        raise ValueError('original field source set differs from the independent design')
    return {'schema_version': 1, 'field_list_sha256': digest, 'entries': entries}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true', help='compare the existing registry')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--edges', action='store_true', help='build opposite-edge static candidates')
    mode.add_argument('--portals', action='store_true', help='extract unconditional CEvnt portals')
    mode.add_argument('--navigation', action='store_true', help='build K07/L12 ground navigation cells')
    mode.add_argument('--dungeon-navigation', action='store_true', help='build independently validated OLD fine navigation cells')
    mode.add_argument('--frontier-navigation',action='store_true',help='build K08/L11 candidate ground navigation; native validation is separate')
    mode.add_argument('--regional-navigation', action='store_true', help='build I08/I09 candidate ground navigation cells; native validation is separate')
    parser.add_argument('--output', type=Path, default=OUTPUT)
    args = parser.parse_args()
    rendered = json.dumps(build_frontier_navigation() if args.frontier_navigation else build_regional_navigation() if args.regional_navigation else build_dungeon_navigation() if args.dungeon_navigation else build_navigation() if args.navigation else build_portals() if args.portals else build_edges() if args.edges else build(), ensure_ascii=False,
                          indent=None if args.edges or args.navigation or args.dungeon_navigation or args.regional_navigation or args.frontier_navigation else 2) + '\n'
    if args.check:
        if args.output.read_text(encoding='utf-8') != rendered:
            raise SystemExit('registry differs from the original source/probe evidence')
        print(f'registry verified: {args.output}')
    else:
        if args.output.exists():
            raise SystemExit('output already exists; use --check or select a new --output')
        args.output.write_text(rendered, encoding='utf-8')
        print(f'wrote {args.output}')


if __name__ == '__main__':
    main()
