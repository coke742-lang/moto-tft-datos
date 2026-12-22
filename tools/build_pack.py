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

# Correcciones a mano cuando OSM está mal (comprobadas en la carretera por Jorge).
# Se aplican a las vías de esa clase y ese límite que caen ENTERAS dentro de la caja y van en ese rumbo
# (rumbo del primer al último punto, en grados: así se corrige solo un sentido de una autovía).
# Mejor aún: corregirlo también en openstreetmap.org, y cuando OSM esté bien, quitar la línea.
CORRECTIONS = [
    # 2026-12-14 · A-7 Vilaseca → La Canonja (sentido Tarragona): OSM pone 100, las señales 120
    dict(highway="motorway", lat=(41.118, 41.130), lon=(1.1620, 1.1925), bearing=(45, 135), old=100, new=120),
]

def bearing(a, b):
    p1, p2 = math.radians(a[1]), math.radians(b[1]); dl = math.radians(b[0] - a[0])
    y = math.sin(dl) * math.cos(p2); x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360

def corrected(highway, lim, coords):
    for c in CORRECTIONS:
        if c["highway"] != highway or c["old"] != lim: continue
        if not all(c["lat"][0] <= la <= c["lat"][1] and c["lon"][0] <= lo <= c["lon"][1] for lo, la in coords): continue
        if c["bearing"][0] <= bearing(coords[0], coords[-1]) <= c["bearing"][1]: return c["new"]
    return lim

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

def tag_limit(p):
    """Límite de la vía. Si no hay maxspeed, otras etiquetas de OSM que también lo dicen (nada inventado)."""
    v = parse_limit(p.get("maxspeed"))
    if v: return v, "maxspeed"
    fb = [parse_limit(p.get(k)) for k in ("maxspeed:forward", "maxspeed:backward")]
    fb = [x for x in fb if x]
    if fb: return min(fb), "por sentido"          # distinto en cada sentido: el más bajo, por prudencia
    for k in ("maxspeed:type", "source:maxspeed", "zone:maxspeed", "zone:traffic"):
        t = (p.get(k) or "").strip().lower()
        # «rural/urban» sueltos no: el límite real depende de carriles y señales
        if t in ("es:zone30", "es:30", "es:zone:30"): return 30, "zona"
        if t in ("es:living_street", "es:20", "es:zone:20"): return 20, "zona"
    return 0, ""

def fill_gaps(rows, max_m=600, max_lim=60):
    """Hueco corto entre dos tramos de la MISMA carretera (ref o nombre) con el mismo límite: se rellena."""
    ends = defaultdict(list)
    def group(p): return (p.get("ref") or p.get("name") or "", p.get("highway"))
    for i, (p, c, lim) in enumerate(rows):
        if group(p)[0]:
            for e in (tuple(c[0]), tuple(c[-1])): ends[(group(p), e)].append(i)
    def length(c):
        return sum(math.hypot((b[0]-a[0]) * 111320 * math.cos(math.radians(a[1])), (b[1]-a[1]) * 110540) for a, b in zip(c, c[1:]))
    new = {}
    for i, (p, c, lim) in enumerate(rows):
        g = group(p)
        if lim or not g[0]: continue
        found, total = [], length(c)
        for e in (tuple(c[0]), tuple(c[-1])):
            cur, at, got = i, e, 0
            while total <= max_m:
                nxt = [j for j in ends[(g, at)] if j != cur]
                if not nxt: break
                lims = {rows[j][2] for j in nxt}
                if lims != {0}:
                    got = lims.pop() if len(lims) == 1 else 0
                    break
                if len(nxt) != 1: break
                cur = nxt[0]; cc = rows[cur][1]; total += length(cc)
                at = tuple(cc[-1]) if tuple(cc[0]) == at else tuple(cc[0])
            found.append(got)
        if total <= max_m and found[0] and found[0] == found[1] and found[0] <= max_lim: new[i] = found[0]
    return new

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
    rows, how, km = [], defaultdict(int), defaultdict(lambda: [0.0, 0.0])
    with open(src, encoding="utf-8") as f:
        for line in f:
            line = line.strip().lstrip("\x1e")
            if not line: continue
            ft = json.loads(line)
            g = ft.get("geometry") or {}
            if g.get("type") != "LineString": continue
            props = ft.get("properties") or {}
            if not CLASS.get(props.get("highway"), 0): continue
            v, why = tag_limit(props)
            how[why or "sin límite"] += 1
            keep = {k: props[k] for k in ("highway", "ref", "name") if k in props}
            rows.append((keep, g["coordinates"], corrected(props.get("highway"), v, g["coordinates"])))
    gaps = fill_gaps(rows)
    how["hueco rellenado"] = len(gaps)
    print("  origen del límite:", dict(how))
    for i, (props, coords, lim) in enumerate(rows):
            lim = lim or gaps.get(i, 0)
            cls = CLASS[props["highway"]]
            ways += 1
            for pc in pieces(coords):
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
