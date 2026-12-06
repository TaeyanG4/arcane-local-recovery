"""Recheck 15 provisional field entries from original resources, without game or saves.

Version: 1.1.0. Run from the project root with Python 3.12+:
    python inspection/field-research/probe_entry_candidates.py

The fixed coordinates are local reconstruction candidates. This static probe does
not establish a player footprint, collision success, portal, or reachable path.
"""

from collections import deque
from contextlib import redirect_stdout
from io import StringIO
import json
import math
from pathlib import Path
import struct
import sys

from probe_objects import Reader, probe


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from resource_catalog import SOURCE, read_archive, tokenize  # noqa: E402


CANDIDATES = {
    "K09": (4016, 4112, 0), "K11": (4080, 4080, 0),
    "L08": (3920, 3824, 0), "L09": (4048, 4112, 0),
    "L10": (4016, 4080, 0), "L11": (4080, 3856, 0),
    "L13": (4016, 4080, 0), "M08": (4080, 4080, 0),
    "M10": (4144, 4048, 0), "M11": (4080, 4080, 0),
    "M12": (4144, 3632, 0), "M13": (4080, 4080, 0),
    "N07": (4080, 4080, 0),
    "CD1": (3536, 4048, 0), "ND2": (3952, 4272, 0),
}
ACTIVE_LAYERS = {"K10": (1, 0, 1), "L10": (1, 0, 1, 0, 0), "MJ": (1, 1, 0)}
WIDTH = HEIGHT = 255
TILE_PIXELS = 32
EDGE_TILES = 3  # 96px source edge strip


def sprite_names():
    rows = tokenize(read_archive(SOURCE.read_bytes())["sprite.inc"]["raw"])
    names = {}
    section = None
    for row in rows:
        tokens = [part["value"] for part in row]
        if len(tokens) >= 3 and tokens[1] in ("OI_BKGR", "OI_ANIM"):
            section = 0 if tokens[1] == "OI_BKGR" else 1
        elif len(tokens) >= 3 and tokens[1].startswith("OI_"):
            section = None
        elif section is not None and len(tokens) >= 3 and tokens[1].isdigit():
            key = (section, int(tokens[1]))
            previous = names.setdefault(key, tokens[0])
            if previous != tokens[0]:
                raise ValueError(f"conflicting sprite name: {key}")
    return names


def read_tiles(map_id):
    data = (ROOT / "runtime" / "field" / f"{map_id}.fld").read_bytes()
    class_at = data.find(b"CWordArray")
    if class_at < 14:
        raise ValueError(f"{map_id}: missing tile class")
    layer_count = struct.unpack_from("<I", data, class_at - 14)[0]
    active = ACTIVE_LAYERS.get(map_id, (1,))
    if layer_count != len(active):
        raise ValueError(f"{map_id}: unexpected layer count {layer_count}")
    reader = Reader(data, class_at - 6)
    layers = []
    for index in range(layer_count):
        if index and reader.dword() == 0:
            layers.append(None)
            continue
        if reader.object_class()[0] != "CWordArray" or reader.word() != WIDTH * HEIGHT:
            raise ValueError(f"{map_id}: unexpected tile array")
        layers.append(struct.unpack("<65025H", reader.read(WIDTH * HEIGHT * 2)))
    final = list(layers[0])
    for enabled, layer in zip(active[1:], layers[1:]):
        if enabled and layer is not None:
            for index, tile in enumerate(layer):
                if tile:
                    final[index] = tile
    return final


class TileMetadata:
    def __init__(self):
        self.index = (ROOT / "runtime" / "tile" / "arc.tle").read_bytes()
        self.first, self.second = struct.unpack_from("<II", self.index)
        self.files = {}
        self.cache = {}

    def get(self, tile):
        if tile not in self.cache:
            if tile < self.first:
                index = tile
            elif 32500 <= tile < 32500 + self.second:
                index = self.first + tile - 32500
            else:
                raise ValueError(f"tile ID outside original arc.tle: {tile}")
            offset = struct.unpack_from("<I", self.index, 8 + index * 4)[0]
            path = ROOT / "runtime" / "tile" / f"arc{tile // 500:02d}.tmg"
            data = self.files.get(path)
            if data is None:
                data = path.read_bytes()
                self.files[path] = data
            self.cache[tile] = struct.unpack_from("<I", data, offset)[0]
        return self.cache[tile]

    def blocked(self, tile):
        # Main.exe 0x4c6c3b forces 0/1 bit 0 on even if disk metadata differs.
        return tile in (0, 1) or bool(self.get(tile) & 1)


class SpriteFrames:
    def __init__(self, names):
        self.names = names
        self.files = {}
        self.cache = {}

    def _file(self, kind, subtype):
        name = self.names.get((kind, subtype))
        if name is None:
            raise ValueError("missing sprite.inc name")
        prefix = "bkgr_" if kind == 0 else "anim_" if kind == 1 else None
        if prefix is None:
            raise ValueError(f"unsupported sprite kind {kind}")
        path = ROOT / "runtime" / "sprite" / f"{prefix}{name}.spr"
        if not path.is_file():
            raise ValueError(f"missing sprite file {path.name}")
        data = self.files.get(path)
        if data is None:
            data = path.read_bytes()
            self.files[path] = data
        return path, data

    @staticmethod
    def _frame(path, data, variant, count, offsets):
        if not 0 <= variant < count:
            raise ValueError(f"frame {variant} outside {path.name} count {count}")
        record = struct.unpack_from("<I", data, offsets + 4 * variant)[0] + 1
        if record + 60 > len(data):
            raise ValueError(f"frame offset outside {path.name}")
        rect = struct.unpack_from("<4i", data, record + 16)
        text_length = data[record + 35]
        if text_length == 255:
            raise ValueError(f"extended CString in {path.name}")
        metadata_at = record + 60 + text_length
        if metadata_at + 6 > len(data):
            raise ValueError(f"frame metadata outside {path.name}")
        height = struct.unpack_from("<H", data, metadata_at)[0]
        return (rect, height, data[metadata_at + 4], data[metadata_at + 5])

    def read_native(self, kind, subtype, variant=None):
        """Original486b90 direction-table layout, checked with native sprites.

        All frames of an animated obstacle are needed for conservative geometry;
        a stored animation variant must not be assumed to be a frame index.
        The older read() remains for byte-for-byte frozen edge evidence.
        """
        path, data = self._file(kind, subtype)
        palettes = struct.unpack_from('<I', data)[0]
        header = 4 + 0x404 * palettes
        if not 0 <= palettes <= 256 or header+6 > len(data):
            raise ValueError('invalid sprite palette/header')
        directions = data[header+5]
        at = header+6+directions*3
        if not 1 <= directions <= 32 or at+2 > len(data):
            raise ValueError('invalid sprite direction table')
        count = struct.unpack_from('<H',data,at)[0]
        offsets = at+2
        if count == 0 or offsets+count*4 > len(data):
            raise ValueError('invalid sprite frame table')
        indices = range(count) if variant is None else (variant,)
        return [self._frame(path,data,i,count,offsets) for i in indices]

    def read(self, kind, subtype, variant):
        # Frozen historical candidate/edge interpretation. New navigation uses
        # read_native instead; do not rewrite accepted registry hashes here.
        key = (kind, subtype, variant)
        if key in self.cache:
            return self.cache[key]
        path, data = self._file(kind, subtype)
        palette_count = struct.unpack_from("<I", data)[0]
        header = 4 + 0x404 * palette_count
        frame_count = struct.unpack_from("<H", data, header + 6)[0]
        result = self._frame(path,data,variant,frame_count,header+11)
        self.cache[key] = result
        return result


def rect_distance(x, y, rect):
    left, top, right, bottom = rect
    return math.hypot(max(left - x, 0, x - right), max(top - y, 0, y - bottom))


def nearest_rect(x, y, rects):
    return min((rect_distance(x, y, rect) for rect in rects), default=None)


def tile_component(blocked, x, y):
    start = (y // TILE_PIXELS) * WIDTH + x // TILE_PIXELS
    if blocked[start]:
        return 0, ""
    queue = deque([start])
    seen = bytearray(WIDTH * HEIGHT)
    seen[start] = 1
    sides = set()
    count = 0
    while queue:
        pos = queue.popleft()
        tx, ty = pos % WIDTH, pos // WIDTH
        count += 1
        if ty < EDGE_TILES:
            sides.add("N")
        if ty >= HEIGHT - EDGE_TILES:
            sides.add("S")
        if tx < EDGE_TILES:
            sides.add("W")
        if tx >= WIDTH - EDGE_TILES:
            sides.add("E")
        for neighbor in (pos - WIDTH if ty else -1,
                         pos + WIDTH if ty < HEIGHT - 1 else -1,
                         pos - 1 if tx else -1,
                         pos + 1 if tx < WIDTH - 1 else -1):
            if neighbor >= 0 and not blocked[neighbor] and not seen[neighbor]:
                seen[neighbor] = 1
                queue.append(neighbor)
    return count, "".join(side for side in "NSWE" if side in sides)


def rounded(value):
    return None if value is None else round(value, 1)


def inspect(map_id, coords, tiles_meta, frames):
    x, y, z = coords
    tiles = read_tiles(map_id)
    tile = tiles[(y // TILE_PIXELS) * WIDTH + x // TILE_PIXELS]
    blocked = [tiles_meta.blocked(value) for value in tiles]
    blocked_count = sum(blocked)
    terrain_clearance = min(
        (rect_distance(x, y, (index % WIDTH * TILE_PIXELS,
                              index // WIDTH * TILE_PIXELS,
                              (index % WIDTH + 1) * TILE_PIXELS,
                              (index // WIDTH + 1) * TILE_PIXELS))
         for index, value in enumerate(blocked) if value),
        default=None,
    )
    with redirect_stdout(StringIO()):
        objects = probe(map_id)
    all_rects, active_rects, regions, events, unknown = [], [], [], [], []
    for _, _, _, kind, offset, item in objects:
        if kind == "CBlkRegion":
            regions.append(item["rectangle"])
        elif kind == "CEvnt":
            if rect_distance(x, y, item["rectangle"]) == 0:
                events.append(item["event_id"])
        elif kind in ("CObj", "CAnim", "CSign"):
            try:
                relative, height, flag34, flag35 = frames.read(
                    item["kind"], item["subtype"], item["variant"]
                )
            except (ValueError, struct.error) as exc:
                unknown.append({"class": kind, "offset": hex(offset),
                                "kind": item["kind"], "subtype": item["subtype"],
                                "variant": item["variant"], "x": item["x"],
                                "y": item["y"], "reason": str(exc)})
                continue
            left, top, right, bottom = relative
            if right <= left or bottom <= top:
                continue
            rect = (item["x"] + left, item["y"] + top,
                    item["x"] + right, item["y"] + bottom)
            all_rects.append(rect)
            if flag34 == 1 and flag35 == 0 and item["z"] + height // 2 > 0:
                active_rects.append(rect)
    unknown_distance = min((math.hypot(x - item["x"], y - item["y"])
                            for item in unknown), default=None)
    component_size, component_sides = tile_component(blocked, x, y)
    return {
        "map": map_id, "candidate": list(coords),
        "source": "local_static_reconstruction",
        "verification_stage": "static_point_clearance_and_tile_component",
        "collision_checked": False, "reachability_checked": False,
        "tile_id": hex(tile), "tile_metadata": hex(tiles_meta.get(tile)),
        "tile_blocked": blocked[(y // TILE_PIXELS) * WIDTH + x // TILE_PIXELS],
        "blocked_tile_count": blocked_count,
        "terrain_clearance_px": rounded(terrain_clearance),
        "active_rect_clearance_px": rounded(nearest_rect(x, y, active_rects)),
        "all_decoded_rect_clearance_px": rounded(nearest_rect(x, y, all_rects)),
        "block_region_clearance_px": rounded(nearest_rect(x, y, regions)),
        "unknown_nearest_center_px": rounded(unknown_distance),
        "tile_component_size": component_size,
        "tile_component_sides": component_sides,
        "event_ids_at_candidate": events,
        "decoded_rect_count": len(all_rects),
        "active_rect_count": len(active_rects),
        "block_region_count": len(regions),
        "unknown_sprites": unknown,
    }


def main():
    names = sprite_names()
    tiles_meta = TileMetadata()
    frames = SpriteFrames(names)
    result = [inspect(map_id, coords, tiles_meta, frames)
              for map_id, coords in CANDIDATES.items()]
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
