#!/usr/bin/env python3
"""
Genera un paquete de límites de velocidad (formato MTL1) a partir de un GeoJSONSeq de vías OSM
(salida de: osmium tags-filter w/highway w/maxspeed | osmium export -f geojsonseq).

Formato MTL2 (little endian):
  b"MTL2"  float32 tile_deg  int32 n_tiles
  n_tiles × (int32 tx, int32 ty, int64 offset, int32 length)
  datos de cada tile comprimidos con zlib: repetido
    uint8 limit (0 = sin dato), uint8 clase, uint16 npts, int32 lat0, int32 lon0, (int16 dlat, int16 dlon) × (npts-1)
  (coordenadas en 1e-5 grados; un tramo se corta si un salto no cabe en int16)
Datos: © OpenStreetMap contributors, ODbL 1.0.
"""
import json, math, struct, sys, zlib
from collections import defaultdict

TILE = 0.05
# clase de vía: sirve para no confundir una calle del barrio con la autovía de al lado
CLASS = {"motorway": 1, "trunk": 2, "primary": 3, "secondary": 4, "tertiary": 5, "unclassified": 6,
         "residential": 7, "living_street": 8, "motorway_link": 10, "trunk_link": 10, "primary_link": 11,
         "secondary_link": 11, "tertiary_link": 11}

def parse_limit(s):
    if not s: return 0
    s = s.strip().lower()
    table = {"es:urban": 50, "es:rural": 90, "es:trunk": 100, "es:motorway": 120,
             "es:living_street": 20, "es:zone30": 30}
    if s in table: return table[s]
    if "mph" in s: return 0
    try:
        v = int(s.replace(";", " ").split()[0])
        return v if 5 <= v <= 150 else 0
    except Exception:
        return 0

def pieces(coords):
    """Puntos en 1e-5 grados; si un salto no cabe en int16 se meten puntos intermedios."""
    q = [(round(lat * 1e5), round(lon * 1e5)) for lon, lat in coords]
    out = [q[0]]
    for p in q[1:]:
        a = out[-1]
        steps = max(1, math.ceil(max(abs(p[0] - a[0]), abs(p[1] - a[1])) / 30000))
        for k in range(1, steps + 1):
            out.append((a[0] + (p[0] - a[0]) * k // steps, a[1] + (p[1] - a[1]) * k // steps))
    for i in range(0, len(out) - 1, 60000):
        chunk = out[i:i + 60001]
        if len(chunk) > 1: yield chunk

def main(src, dst):
    tiles = defaultdict(bytearray)
    ways = 0
    with open(src, encoding="utf-8") as f:
        for line in f:
            line = line.strip().lstrip("\x1e")
            if not line: continue
            ft = json.loads(line)
            g = ft.get("geometry") or {}
            if g.get("type") != "LineString": continue
            props = ft.get("properties") or {}
            cls = CLASS.get(props.get("highway"), 0)
            if not cls: continue
            lim = parse_limit(props.get("maxspeed"))
            ways += 1
            for pc in pieces(g["coordinates"]):
                lats = [p[0] for p in pc]; lons = [p[1] for p in pc]
                rec = bytearray(struct.pack("<BBHii", lim, cls, len(pc), pc[0][0], pc[0][1]))
                for a, b in zip(pc, pc[1:]):
                    rec += struct.pack("<hh", b[0] - a[0], b[1] - a[1])
                t0x = math.floor(min(lons) / 1e5 / TILE); t1x = math.floor(max(lons) / 1e5 / TILE)
                t0y = math.floor(min(lats) / 1e5 / TILE); t1y = math.floor(max(lats) / 1e5 / TILE)
                for tx in range(t0x, t1x + 1):
                    for ty in range(t0y, t1y + 1):
                        tiles[(tx, ty)] += rec
    keys = sorted(tiles)
    blobs = [zlib.compress(bytes(tiles[k]), 9) for k in keys]
    head = 4 + 4 + 4 + len(keys) * 20
    with open(dst, "wb") as o:
        o.write(b"MTL2" + struct.pack("<fi", TILE, len(keys)))
        off = head
        for k, b in zip(keys, blobs):
            o.write(struct.pack("<iiqi", k[0], k[1], off, len(b)))
            off += len(b)
        for b in blobs: o.write(b)
    print(f"{dst}: {ways} vías, {len(keys)} cuadrículas, {off/1e6:.1f} MB")

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
