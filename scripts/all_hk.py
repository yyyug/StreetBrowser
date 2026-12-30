#!/usr/bin/env python3
"""全港文字街道瀏覽生成。

OSM 香港 extract 全港有名街道 -> 街道實體（同名不連通分開，地區消歧）
-> 政府數據全港批量接入（CSDI 建築物/三維行人道路網、ALS 全港地址、
食環署牌照、運輸署巴士站、iGeoCom 如 cache 有檔）
-> 每條街道靜態頁面 + 分片搜尋索引 + 搜尋頁 -> output/site/
逐項格式：段內距離、名稱、類型、有用補充；來源日期只在頁底。
"""
import argparse, collections, hashlib, heapq, html, io, json, math, os, re, sys, time, unicodedata
import urllib.parse, urllib.request, zipfile
import xml.etree.ElementTree as ET
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pipeline as P

HERE = P.HERE; CACHE = P.CACHE; OUT = P.OUT; SITE = P.SITE; TODAY = P.TODAY
HK_BBOX = (113.82, 22.13, 114.45, 22.57)
FT = {8:'扶手電梯',10:'升降機',11:'斜路',12:'樓梯',13:'樓梯升降台',16:'扶手電梯（港鐵）',
      18:'升降機（港鐵）',19:'斜路（港鐵）',20:'樓梯（港鐵）',2:'行人天橋',4:'行人隧道',
      30:'燈號過路處',31:'斑馬線',32:'過路處（小心）',33:'過路處'}
stats = collections.Counter()

def log(*a): print(time.strftime('%H:%M:%S'), *a, flush=True)

# ---------- OSM 全港解析 ----------
def parse_osm_all(pbf):
    import osmium
    highways, pois = [], []
    class H(osmium.SimpleHandler):
        def node(self, n):
            t = dict(n.tags); name = t.get('name:zh') or t.get('name','')
            if name and any(k in t for k in ('amenity','shop','tourism','leisure','railway',
                                             'public_transport','office','healthcare')):
                pois.append({'name': name, 'kind': next((t[k] for k in
                    ('amenity','shop','tourism','leisure','railway','public_transport','office','healthcare') if k in t),'poi'),
                    'lat': n.location.lat, 'lon': n.location.lon, 'source':'OpenStreetMap',
                    'housenumber': t.get('addr:housenumber',''), 'addr_street': t.get('addr:street',''),
                    'note':'', 'retrieved': TODAY})
        def way(self, w):
            t = dict(w.tags); name = t.get('name:zh') or t.get('name','')
            try: pts = [(nd.location.lat, nd.location.lon) for nd in w.nodes]
            except Exception: return
            if not pts: return
            if 'highway' in t and name and t['highway'] not in ('construction','proposed'):
                highways.append({'name': name, 'pts': pts,
                                 'node_ids': [nd.ref for nd in w.nodes], 'highway': t['highway'],
                                 'layer': t.get('layer',''), 'bridge': t.get('bridge',''),
                                 'tunnel': t.get('tunnel','')})
            elif name and any(k in t for k in ('amenity','shop','tourism','leisure','building')):
                pois.append({'name': name, 'kind': t.get('amenity') or t.get('shop') or
                    t.get('tourism') or t.get('leisure') or 'building',
                    'lat': sum(p[0] for p in pts)/len(pts), 'lon': sum(p[1] for p in pts)/len(pts),
                    'source':'OpenStreetMap', 'housenumber': t.get('addr:housenumber',''),
                    'addr_street': t.get('addr:street',''), 'note':'', 'retrieved': TODAY})
    H().apply_file(pbf, locations=True)
    log(f'[osm] 全港有名道路段 {len(highways)}，POI {len(pois)}')
    return highways, pois

# ---------- 主線中心線 ----------
# 行人/單車類 way 只作連通與路口資料，不作主線（純行人街道除外，見 fallback）
NON_CORE_HIGHWAY = {'footway', 'cycleway', 'pedestrian', 'steps', 'path',
                    'corridor', 'platform', 'elevator', 'trailhead', 'bus_stop'}

def _core_ways(ways):
    core = [w for w in ways if w.get('highway') not in NON_CORE_HIGHWAY]
    def wlen(ws): return sum(P.dist_m(a, b) for w in ws for a, b in zip(w['pts'], w['pts'][1:]))
    # 純行人街道或行車段太短碎：用全部，免主線斷裂
    if not core or wlen(core) < 30 or wlen(core) < 0.5 * wlen(ways):
        stats['centerline_fallback_all_ways'] += 1
        return ways
    return core

def _spine(ways):
    """主線骨幹：候選端點（支路端點 + 幾何極端節點）兩兩最短路徑中，
    揀覆蓋最多同街 core 段（40 米內）嘅一條；覆蓋相若揀較短。
    舊圖直徑法喺雙線路會沿一邊去街尾再折返另一邊（九龍城道左右翻轉），
    折返路徑覆蓋唔會更高但長一倍，所以會輸俾單邊行車線路徑，
    之後 _center_shift 再橫移去雙線中間。"""
    adj = {}
    def key(p): return (round(p[0], 5), round(p[1], 5))
    for w in ways:
        for a, b in zip(w['pts'], w['pts'][1:]):
            ka, kb = key(a), key(b); d = P.dist_m(a, b)
            if d == 0: continue
            adj.setdefault(ka, []).append((kb, d)); adj.setdefault(kb, []).append((ka, d))
    if not adj: return [], len(ways)
    # 端點吸附：匯入路/行車線之間常有 <=30 米斷口，無共用節點
    ends = list({key(w['pts'][0]) for w in ways} | {key(w['pts'][-1]) for w in ways})
    cell = 30.0; egrid = collections.defaultdict(list)
    for n in ends:
        x, y = P.xy(*n); egrid[(int(x//cell), int(y//cell))].append(n)
    for n in ends:
        x, y = P.xy(*n)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for m in egrid.get((int(x//cell)+dx, int(y//cell)+dy), []):
                    if m > n and P.dist_m(n, m) <= 30:
                        d = max(P.dist_m(n, m), 1.0)
                        adj[n].append((m, d)); adj[m].append((n, d))
    seen, comps = set(), []
    for n in adj:
        if n in seen: continue
        stack, comp = [n], []
        while stack:
            u = stack.pop()
            if u in seen: continue
            seen.add(u); comp.append(u); stack += [v for v, _ in adj[u]]
        comps.append(comp)
    main = max(comps, key=len); main_set = set(main)
    tips = [n for n in main if len(adj[n]) == 1]
    cand = []
    # 幾何極端節點優先（環形雙線路端點可能同喺一端，要靠極端點做街尾）
    for fn in (lambda n: n[0], lambda n: -n[0], lambda n: n[1], lambda n: -n[1],
               lambda n: n[0]+n[1], lambda n: -(n[0]+n[1]),
               lambda n: n[0]-n[1], lambda n: -(n[0]-n[1])):
        cand.append(max(main, key=fn))
    cand += tips
    cand = list(dict.fromkeys(cand))[:24]
    if len(cand) < 2: return P.chain_path(ways)
    # 覆蓋取樣：core 段每約 20 米一點
    samples = []
    for w in ways:
        for a, b in zip(w['pts'], w['pts'][1:]):
            d = P.dist_m(a, b); n = max(1, int(d // 20))
            for i in range(n):
                samples.append(P.xy(a[0]+(b[0]-a[0])*i/n, a[1]+(b[1]-a[1])*i/n))
    if len(samples) > 2000:
        samples = samples[::len(samples)//2000 + 1]
    def coverage(path):
        if not samples: return 0.0
        cell = 40.0; grid = collections.defaultdict(list)
        pts = [path[0]]
        for a, b in zip(path, path[1:]):
            d = P.dist_m(a, b); n = max(1, int(d // 20))
            for i in range(1, n+1):
                pts.append((a[0]+(b[0]-a[0])*i/n, a[1]+(b[1]-a[1])*i/n))
        for p in pts:
            x, y = P.xy(*p); grid[(int(x//cell), int(y//cell))].append((x, y))
        hit = 0
        for x, y in samples:
            ok = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    if any(math.hypot(x-x2, y-y2) <= 40
                           for x2, y2 in grid.get((int(x//cell)+dx, int(y//cell)+dy), [])):
                        ok = True; break
                if ok: break
            hit += ok
        return hit / len(samples)
    best = None  # (coverage, -length, path)
    for src in cand:
        dist = {src: 0.0}; prev = {}; pq = [(0.0, src)]
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist.get(u, 1e18): continue
            for v, wgt in adj[u]:
                nd = d + wgt
                if nd < dist.get(v, 1e18):
                    dist[v] = nd; prev[v] = u; heapq.heappush(pq, (nd, v))
        for dst in cand:
            if dst == src or dst not in dist: continue
            path, cur = [dst], dst
            while cur != src:
                cur = prev[cur]; path.append(cur)
            path.reverse()
            cov = coverage(path); length = dist[dst]
            if best is None or cov > best[0] + 0.005 or \
               (cov >= best[0] - 0.005 and length < best[1]):
                if best is None or cov > best[0] - 0.005:
                    best = (max(cov, best[0]) if best else cov, length, path)
    if best is None: return P.chain_path(ways)
    path = best[2]
    if abs(path[-1][0] - path[0][0]) >= abs(path[-1][1] - path[0][1]):
        if path[0][0] > path[-1][0]: path.reverse()
    elif path[0][1] > path[-1][1]: path.reverse()
    leftover = len(ways) - sum(1 for w in ways if key(w['pts'][0]) in main_set)
    return [tuple(p) for p in path], leftover

def _center_shift(path, ways):
    """雙線行車：骨幹貼一邊行車線時，橫移去平行行車線之間。
    每 20 米取樣，搵 40 米內、方向大致平行嘅同街 core 段，
    以段長加權平均橫向偏移（自身段偏移 0、對面行車線約 +15~25 米），
    平均即中線；平滑後封頂 ±15 米。單線路無平行段，偏移約 0。"""
    if len(path) < 2: return path
    # 插值加密至約 20 米一點
    pts = [path[0]]
    for a, b in zip(path, path[1:]):
        d = P.dist_m(a, b); n = max(1, int(d // 20))
        for i in range(1, n + 1):
            pts.append((a[0] + (b[0]-a[0]) * i / n, a[1] + (b[1]-a[1]) * i / n))
    segs = []
    for w in ways:
        for a, b in zip(w['pts'], w['pts'][1:]):
            ln = P.dist_m(a, b)
            if ln >= 3: segs.append((P.xy(*a), P.xy(*b), ln))
    cell = 50.0; grid = collections.defaultdict(list)
    for si, (a, b, ln) in enumerate(segs):
        for cx in range(int((min(a[0], b[0])-45)//cell), int((max(a[0], b[0])+45)//cell)+1):
            for cy in range(int((min(a[1], b[1])-45)//cell), int((max(a[1], b[1])+45)//cell)+1):
                grid[(cx, cy)].append(si)
    shifts = []
    for i, p in enumerate(pts):
        q0 = pts[max(0, i-1)]; q1 = pts[min(len(pts)-1, i+1)]
        dx, dy = P.xy(*q1)[0]-P.xy(*q0)[0], P.xy(*q1)[1]-P.xy(*q0)[1]
        norm = math.hypot(dx, dy) or 1.0; ux, uy = dx/norm, dy/norm
        px, py = P.xy(*p); num = den = 0.0; used = set()
        for si in grid.get((int(px//cell), int(py//cell)), []):
            if si in used: continue
            used.add(si); a, b, ln = segs[si]
            vx, vy = (b[0]-a[0])/ln, (b[1]-a[1])/ln
            if abs(vx*ux + vy*uy) < 0.85: continue  # 不平行（支路/路口）
            mx, my = (a[0]+b[0])/2 - px, (a[1]+b[1])/2 - py
            along = mx*ux + my*uy; lateral = -mx*uy + my*ux
            if abs(along) > 45 or abs(lateral) > 40: continue
            wgt = ln * max(0.0, 1 - abs(along)/60)
            num += lateral * wgt; den += wgt
        shifts.append(max(-15.0, min(15.0, num/den)) if den else 0.0)
    # 平滑（約 ±40 米窗），避免中線左右跳
    smooth = []
    for i in range(len(shifts)):
        lo, hi = max(0, i-2), min(len(shifts), i+3)
        smooth.append(sum(shifts[lo:hi]) / (hi-lo))
    out = []
    for i, p in enumerate(pts):
        q0 = pts[max(0, i-1)]; q1 = pts[min(len(pts)-1, i+1)]
        dx, dy = P.xy(*q1)[0]-P.xy(*q0)[0], P.xy(*q1)[1]-P.xy(*q0)[1]
        norm = math.hypot(dx, dy) or 1.0; ux, uy = dx/norm, dy/norm
        s = smooth[i]
        out.append((p[0] + (-uy*s)/111320.0, p[1] + (ux*s)/102970.0))
    if any(abs(s) > 3 for s in smooth): stats['centerline_shifted'] += 1
    return out

def centerline(ways):
    core = _core_ways(ways)
    path, leftover = _spine(core)
    if len(path) >= 2:
        path = _center_shift(path, core)
    return path, leftover

# ---------- 街道實體：同名連通分量 ----------
def build_entities(highways):
    by_name = collections.defaultdict(list)
    for w in highways: by_name[w['name']].append(w)
    entities = []
    for name, ways in by_name.items():
        parent = list(range(len(ways)))
        def find(x):
            while parent[x] != x: parent[x] = parent[parent[x]]; x = parent[x]
            return x
        node2way = {}
        for i, w in enumerate(ways):
            for nid in w['node_ids']:
                if nid in node2way:
                    a, b = find(i), find(node2way[nid])
                    if a != b: parent[a] = b
                else: node2way[nid] = i
        # 端點相距 <=25 米合併（匯入路無共用節點）
        ends = []
        for i, w in enumerate(ways):
            ends.append((P.xy(*w['pts'][0]), i)); ends.append((P.xy(*w['pts'][-1]), i))
        cell = 50.0; grid = collections.defaultdict(list)
        for (x, y), i in ends: grid[(int(x//cell), int(y//cell))].append(((x, y), i))
        for (x, y), i in ends:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for (x2, y2), j in grid.get((int(x//cell)+dx, int(y//cell)+dy), []):
                        if j > i and math.hypot(x-x2, y-y2) <= 25:
                            a, b = find(i), find(j)
                            if a != b: parent[a] = b
        comps = collections.defaultdict(list)
        for i, w in enumerate(ways): comps[find(i)].append(w)
        for comp in comps.values():
            path, leftover = centerline(comp)
            proj = P.Projector(path)
            if proj.total < 15:  # 中心線太短碎，退回舊主線免實體消失
                path, leftover = P.chain_path(comp); proj = P.Projector(path)
            if proj.total < 15:  # 太短碎段不建頁，計數報告
                stats['tiny_components_skipped'] += 1; continue
            entities.append({'name': name, 'ways': comp, 'path': path, 'proj': proj,
                             'length_m': round(proj.total), 'leftover': leftover,
                             'items': [], 'intersections': [],
                             'centroid': (sum(p[0] for p in path)/len(path),
                                          sum(p[1] for p in path)/len(path))})
    log(f'[entities] 街道實體 {len(entities)}（有名街道 {len(by_name)}，'
        f'同名多實體 {sum(1 for n in by_name if sum(1 for e in entities if e["name"]==n)>1)} 個街名）')
    return entities

# ---------- ALS 全港地址 ----------
def load_als(skip=False):
    z = zipfile.ZipFile(io.BytesIO(P.cached('ALS-GeoJSON.zip',
                        'https://www.als.gov.hk/data/ALS-GeoJSON.zip', skip)))
    items = []
    for info in z.infolist():
        if '3d' in info.filename or not info.filename.endswith('.geojson'): continue
        data = json.loads(z.read(info.filename))
        for f in data.get('features', []):
            pa = f['properties']['Address']['PremisesAddress']
            chi = pa.get('ChiPremisesAddress', {}); st = chi.get('ChiStreet') or {}
            street = (st.get('StreetName') or '').strip()
            if not street: continue
            geom = f.get('geometry') or {}
            if geom.get('type') != 'Point' or not geom.get('coordinates'): continue
            no = st.get('BuildingNoFrom','') or ''
            if st.get('BuildingNoTo') and st['BuildingNoTo'] != no: no += '-' + st['BuildingNoTo']
            lon, lat = f['geometry']['coordinates'][:2]
            bname = (chi.get('BuildingName') or '').strip()
            items.append({'name': bname or f'{street}{no}號', 'kind': '地址',
                          'lat': lat, 'lon': lon, 'source': '數字政策辦公室 ALS 地址',
                          'housenumber': no, 'addr_street': street,
                          'note': f'{street}{no}號' if bname else '',
                          'district': (chi.get('ChiDistrict') or '').strip(),
                          'retrieved': TODAY})
        log(f'[als] {info.filename} 累計 {len(items)}')
    return items

def assign_districts(entities, als_items):
    by_street = collections.defaultdict(list)
    for it in als_items: by_street[it['addr_street']].append(it)
    # ALS 全點格網（無同名地址時取最近地址地區）
    cell = 1000.0; grid = collections.defaultdict(list)
    for it in als_items:
        x, y = P.xy(it['lat'], it['lon']); grid[(int(x//cell), int(y//cell))].append(it)
    for e in entities:
        cands = by_street.get(e['name'], [])
        district = ''
        if cands:
            near = min(cands, key=lambda it: P.dist_m(e['centroid'], (it['lat'], it['lon'])))
            if P.dist_m(e['centroid'], (near['lat'], near['lon'])) <= 3000:
                district = near['district']
        if not district:
            x, y = P.xy(*e['centroid']); best, bd = None, 1e18
            for r in range(0, 6):
                for dx in range(-r, r+1):
                    for dy in range(-r, r+1):
                        for it in grid.get((int(x//cell)+dx, int(y//cell)+dy), []):
                            d = P.dist_m(e['centroid'], (it['lat'], it['lon']))
                            if d < bd: bd, best = d, it
                if best and bd <= (r+1)*cell: break
            district = best['district'] if best else '地區未定'
            stats['district_by_nearest_als'] += 1
        e['district'] = district
    # 同名消歧 + slug
    name_count = collections.Counter(e['name'] for e in entities)
    used = set()
    for e in entities:
        e['display_name'] = f"{e['name']}（{e['district']}）" if name_count[e['name']] > 1 else e['name']
        base = P.SLUGS.get(e['name']) if name_count[e['name']] == 1 else None
        if not base:
            base = 's-' + hashlib.md5(f"{e['name']}|{e['district']}|"
                     f"{round(e['centroid'][0],3)},{round(e['centroid'][1],3)}".encode()).hexdigest()[:10]
        slug = base; k = 2
        while slug in used: slug = f'{base}-{k}'; k += 1
        used.add(slug); e['slug'] = slug
    log(f'[district] 地區分佈 {collections.Counter(e["district"] for e in entities)}')

# ---------- 空間索引：街道段格網 ----------
class SegGrid:
    def __init__(self, entities, expand=170):
        self.cell = 250.0; self.grid = collections.defaultdict(list); self.entities = entities
        for ei, e in enumerate(entities):
            for a, b, start, ln in e['proj'].segs:
                if ln == 0: continue
                x0, x1 = min(a[0], b[0])-expand, max(a[0], b[0])+expand
                y0, y1 = min(a[1], b[1])-expand, max(a[1], b[1])+expand
                for cx in range(int(x0//self.cell), int(x1//self.cell)+1):
                    for cy in range(int(y0//self.cell), int(y1//self.cell)+1):
                        self.grid[(cx, cy)].append((ei, a, b, start, ln))
    def nearest(self, lat, lon, maxd):
        p = P.xy(lat, lon); best = None
        for ei, a, b, start, ln in self.grid.get((int(p[0]//self.cell), int(p[1]//self.cell)), []):
            t = max(0.0, min(1.0, ((p[0]-a[0])*(b[0]-a[0]) + (p[1]-a[1])*(b[1]-a[1])) / (ln*ln)))
            q = (a[0] + t*(b[0]-a[0]), a[1] + t*(b[1]-a[1]))
            d = math.hypot(p[0]-q[0], p[1]-q[1])
            if d <= maxd and (best is None or d < best[0]):
                cross = (b[0]-a[0])*(p[1]-a[1]) - (b[1]-a[1])*(p[0]-a[0])
                best = (d, ei, round(start + t*ln), '左邊' if cross > 0 else '右邊')
        return best  # (dist, entity_idx, along, side)

def place(entities, grid, item, maxd):
    r = grid.nearest(item['lat'], item['lon'], maxd)
    if not r: stats[f'unplaced_{item["kind"]}'] += 1; return False
    d, ei, along, side = r
    item = {**item, 'dist_from_street_m': round(d), 'along_m': along, 'side': side}
    entities[ei]['items'].append(item); return True

# ---------- 路口 ----------
def build_intersections(entities, grid):
    node_map = collections.defaultdict(list)  # nid -> [(ei, layer, bridge/tunnel, pt)]
    for ei, e in enumerate(entities):
        for w in e['ways']:
            bt = 'bridge' if w.get('bridge') not in ('', 'no') else \
                 'tunnel' if w.get('tunnel') not in ('', 'no') else ''
            for nid, pt in zip(w['node_ids'], w['pts']):
                node_map[nid].append((ei, w.get('layer',''), bt, pt))
    seen = set()
    def add(ei, ej, pt, geometric=False):
        if ei == ej: return
        for a, b in ((ei, ej), (ej, ei)):
            ea, eb = entities[a], entities[b]
            _, along, _ = ea['proj'].project(*pt)
            key = (a, b, round(along/60))
            if key in seen: continue
            seen.add(key)
            ea['intersections'].append({'name': eb['name'], 'along_m': along,
                'lat': pt[0], 'lon': pt[1], 'geometric': geometric,
                'target_slug': eb['slug'], 'target_display': eb['display_name'],
                'anchor': f"x-{eb['slug']}-{round(along)}",
                'target_anchor': f"x-{ea['slug']}-PENDING"})
    for nid, lst in node_map.items():
        eis = {x[0] for x in lst}
        if len(eis) < 2: continue
        for i in range(len(lst)):
            for j in range(i+1, len(lst)):
                ei, li, bi, pt = lst[i]; ej, lj, bj, _ = lst[j]
                if ei == ej: continue
                # 立交排除：layer 不同，或一邊橋/隧道另一邊不是
                if li != lj or bi != bj:
                    stats['grade_separated_skipped'] += 1; continue
                add(ei, ej, pt)
    # 幾何匯入路：端點距其他街道主線 <=15 米且無共用節點
    for ei, e in enumerate(entities):
        node_ids = {nid for w in e['ways'] for nid in w['node_ids']}
        for w in e['ways']:
            bt = 'bridge' if w.get('bridge') not in ('','no') else \
                 'tunnel' if w.get('tunnel') not in ('','no') else ''
            for pt in (w['pts'][0], w['pts'][-1]):
                r = grid.nearest(pt[0], pt[1], 15)
                if r and r[1] != ei and not bt:
                    add(ei, r[1], pt, geometric=True)
    # 修正 target_anchor：指向對方頁面對應路口錨點
    for ei, e in enumerate(entities):
        e['intersections'].sort(key=lambda x: x['along_m'])
        # 同一目標相距 <60 米去重
        dedup = []
        for x in e['intersections']:
            if dedup and dedup[-1]['target_slug'] == x['target_slug'] and \
               x['along_m'] - dedup[-1]['along_m'] < 60: continue
            dedup.append(x)
        e['intersections'] = dedup
    by_slug = {e['slug']: e for e in entities}
    for e in entities:
        for x in e['intersections']:
            other = by_slug[x['target_slug']]
            cand = [y for y in other['intersections'] if y['target_slug'] == e['slug']]
            if cand:
                near = min(cand, key=lambda y: P.dist_m((x['lat'], x['lon']), (y['lat'], y['lon'])))
                x['target_anchor'] = near['anchor']
            else:
                x['target_anchor'] = 'seg-1'
    log(f'[intersections] 路口總數 {sum(len(e["intersections"]) for e in entities)}，'
        f'立交跳過 {stats["grade_separated_skipped"]}')

# ---------- 政府數據批量 ----------
def arcgis_all(ds, where, fields, cache_name, skip=False):
    p = os.path.join(CACHE, cache_name)
    if skip and os.path.exists(p):
        feats = json.load(open(p)); log(f'[gov] {ds} 用快取 {len(feats)}'); return feats
    feats, offset = [], 0
    while True:
        q = {'where': where, 'outFields': fields, 'f': 'geojson', 'outSR': 4326,
             'resultRecordCount': 2000, 'resultOffset': offset,
             'geometryPrecision': 5, 'maxAllowableOffset': 0.0001}
        u = f'https://portal.csdi.gov.hk/server/rest/services/common/{ds}/MapServer/0/query?' + \
            urllib.parse.urlencode(q)
        d = json.loads(P.get(u, 300)); batch = d.get('features', [])
        feats += batch; log(f'[gov] {ds} {len(feats)}')
        if len(batch) < 2000: break
        offset += 2000
    json.dump(feats, open(p, 'w'))
    return feats

def gov_bulk(entities, grid, skip=False):
    # CSDI 建築物
    n = 0; raw = []
    for f in arcgis_all('landsd_rcd_1637211194312_35158', "BuildingNameTC <> ''",
                        'BuildingNameTC,BuildingNameEN,Storeys,TopHeight,BaseHeight',
                        'csdi_buildings.json', skip):
        pr = f['properties']
        name = (pr.get('BuildingNameTC') or '').strip() or (pr.get('BuildingNameEN') or '').strip()
        if not name or not f.get('geometry'): continue
        lat, lon = P.centroid(f['geometry']); note = []
        if pr.get('Storeys'): note.append(f"{pr['Storeys']}層")
        if pr.get('TopHeight') and pr.get('BaseHeight') is not None:
            note.append(f"高約{round(pr['TopHeight']-pr['BaseHeight'])}米")
        raw.append({'name': name, 'kind': '建築物', 'lat': lat, 'lon': lon,
                    'source': '地政總署 CSDI 建築物數據集', 'note': '，'.join(note),
                    'housenumber': '', 'addr_street': '', 'retrieved': TODAY})
    for it in raw:
        if place(entities, grid, it, 130): n += 1
    stats['csdi_building_placed'] = n; log(f'[gov] 建築物接入 {n}/{len(raw)}')
    # 食環署食肆（不顯示牌照類型/到期日）
    n = 0; raw = []
    for f in arcgis_all('fehd_rcd_1630036390312_58893', '1=1',
                        'NSEARCH03_TC,ADDRESS_TC', 'fehd.json', skip):
        pr = f['properties']
        if not f.get('geometry'): continue
        lon, lat = f['geometry']['coordinates'][:2]
        raw.append({'name': (pr.get('NSEARCH03_TC') or '').strip() or (pr.get('ADDRESS_TC') or ''),
                    'kind': '食肆', 'lat': lat, 'lon': lon,
                    'source': '食物環境衞生署 食肆牌照（CSDI）',
                    'note': (pr.get('ADDRESS_TC') or '').strip(),
                    'housenumber': '', 'addr_street': '', 'retrieved': TODAY})
    for it in raw:
        if place(entities, grid, it, 160): n += 1
    stats['fehd_placed'] = n; log(f'[gov] 食肆接入 {n}/{len(raw)}')
    # 三維行人道路網
    n = 0; raw = []
    where = 'FeatureType IN (%s)' % ','.join(map(str, FT))
    for f in arcgis_all('landsd_rcd_1637222018065_52265', where,
                        'FeatureType,AliasNameTC,WheelchairAccess,WheelchairBarrier,StreetNameTC',
                        'pedestrian.json', skip):
        pr = f['properties']
        if pr.get('FeatureType') not in FT or not f.get('geometry'): continue
        lat, lon = P.centroid(f['geometry']); note = []
        if pr.get('WheelchairAccess') == 1: note.append('輪椅可達')
        if pr.get('WheelchairBarrier') == 1: note.append('有輪椅障礙')
        raw.append({'name': (pr.get('AliasNameTC') or '').strip() or FT[pr['FeatureType']],
                    'kind': f"行人設施：{FT[pr['FeatureType']]}", 'lat': lat, 'lon': lon,
                    'source': '地政總署 三維行人道路網', 'note': '，'.join(note),
                    'housenumber': '', 'addr_street': pr.get('StreetNameTC') or '',
                    'retrieved': TODAY})
    for it in raw:
        if place(entities, grid, it, 80): n += 1
    stats['pedestrian_placed'] = n; log(f'[gov] 行人設施接入 {n}/{len(raw)}')
    # iGeoCom（如 cache 有檔）
    ig = os.path.join(CACHE, 'igeocom.geojson')
    if os.path.exists(ig):
        n = 0
        for f in json.load(open(ig)).get('features', []):
            pr = f.get('properties', {}); g = f.get('geometry') or {}
            if g.get('type') != 'Point': continue
            name = pr.get('NAME_TC') or pr.get('NameTC') or pr.get('name') or ''
            if not name: continue
            lon, lat = g['coordinates'][:2]
            if place(entities, grid, {'name': name, 'kind': '社區設施', 'lat': lat, 'lon': lon,
                    'source': '地政總署 iGeoCom 社區地理數據庫',
                    'note': str(pr.get('ADDRESS_TC') or ''), 'housenumber': '',
                    'addr_street': '', 'retrieved': TODAY}, 130): n += 1
        stats['igeocom_placed'] = n; log(f'[gov] iGeoCom 接入 {n}')
    else:
        stats['igeocom'] = '未接入：直接下載連接無回應、CSDI 服務要求 token（見 README）'
        log('[gov] iGeoCom 未接入（下載失敗）')

def bus_bulk(entities, grid, skip=False):
    def rows(name, url):
        root = ET.fromstring(P.cached(name, url, skip))
        return [{c.tag: (c.text or '').strip() for c in r} for r in root]
    base = 'https://static.data.gov.hk/td/routes-fares-xml/'
    stops = rows('STOP_BUS.xml', base + 'STOP_BUS.xml')
    rstops = rows('RSTOP_BUS.xml', base + 'RSTOP_BUS.xml')
    routes = rows('ROUTE_BUS.xml', base + 'ROUTE_BUS.xml')
    route_no = {r.get('ROUTE_ID'): r.get('ROUTE_NAME_TC','') for r in routes if r.get('ROUTE_ID')}
    stop_routes = collections.defaultdict(set)
    stop_names = collections.defaultdict(collections.Counter)
    for r in rstops:
        if r.get('STOP_ID') and r.get('STOP_NAMEC'): stop_names[r['STOP_ID']][r['STOP_NAMEC']] += 1
        if r.get('STOP_ID') and route_no.get(r.get('ROUTE_ID')):
            stop_routes[r['STOP_ID']].add(route_no[r['ROUTE_ID']])
    def hk80(x, y): return 22.32685 + (y-820869)/111320.0, 114.16086 + (x-834618)/102970.0
    n = 0
    for s in stops:
        try: lat, lon = hk80(float(s['X']), float(s['Y']))
        except Exception: continue
        rs = sorted(stop_routes.get(s['STOP_ID'], []), key=lambda v: (len(v), v))
        nm = stop_names[s['STOP_ID']].most_common(1)
        nm = [(re.sub(r'<[^>]+>', '/', nm[0][0]), nm[0][1])] if nm else nm
        if place(entities, grid, {'name': f"{nm[0][0]}巴士站" if nm else '巴士站',
                'kind': '巴士站', 'lat': lat, 'lon': lon,
                'source': '運輸署 公共交通路線及收費資料',
                'note': '路線：' + '、'.join(rs) if rs else '',
                'housenumber': '', 'addr_street': '', 'retrieved': TODAY}, 80): n += 1
    stats['bus_placed'] = n; log(f'[gov] 巴士站接入 {n}/{len(stops)}')

# ---------- 跨來源建築去重 ----------
BUILDING_KINDS = {'地址', 'building', '建築物'}

def norm_building_name(name):
    s = unicodedata.normalize('NFKC', name or '').strip().lower()
    if re.search(r'[一-鿿]', s):
        s = re.sub(r'[a-z0-9][a-z0-9 .\'&/-]*$', '', s)  # 去英文後綴
    s = re.sub(r'[\s·・,，。:：;；()（）\[\]【】\-_/\'"]+', '', s)
    s = re.sub(r'(building|buildings|大廈|大厦)$', '', s)
    return s

def merge_buildings(items):
    """ALS 地址 / OSM building / CSDI 建築物：同名（正規化）且沿線或座標
    距離 <40 米合併成一項，類型統一「建築物」，保留門牌（ALS）與
    樓層/高度（CSDI）。未合併的 OSM building 亦改顯示「建築物」。"""
    groups = collections.defaultdict(list); rest = []
    for it in items:
        if it['kind'] in BUILDING_KINDS and norm_building_name(it['name']):
            groups[norm_building_name(it['name'])].append(it)
        else:
            rest.append(it)
    out = list(rest)
    for key, grp in groups.items():
        grp.sort(key=lambda i: i['along_m'])
        clusters = []
        for it in grp:
            placed = False
            for cl in clusters:
                if any(abs(it['along_m'] - o['along_m']) < 40 or
                       P.dist_m((it['lat'], it['lon']), (o['lat'], o['lon'])) < 40
                       for o in cl):
                    cl.append(it); placed = True; break
            if not placed: clusters.append([it])
        for cl in clusters:
            kinds = {i['kind'] for i in cl}
            if len(cl) == 1 or len(kinds) == 1:
                for it in cl:
                    if it['kind'] == 'building': it = {**it, 'kind': '建築物'}
                    out.append(it)
                continue
            stats['building_cross_source_merged_groups'] += 1
            stats['building_cross_source_merged_items'] += len(cl) - 1
            base = min(cl, key=lambda i: i.get('dist_from_street_m', 999))
            als = next((i for i in cl if i['kind'] == '地址'), None)
            csdi = next((i for i in cl if i['kind'] == '建築物'), None)
            name = (csdi or als or base)['name']
            notes = []
            for src in [i for i in cl if i['kind'] == '地址'] + ([csdi] if csdi else []):
                if src.get('note') and src['note'] not in notes:
                    notes.append(src['note'])
            housenos = []
            for i in cl:
                if i.get('housenumber') and i['housenumber'] not in housenos:
                    housenos.append(i['housenumber'])
            merged = {**base, 'name': name, 'kind': '建築物',
                      'housenumber': '、'.join(housenos) or base.get('housenumber', ''),
                      'addr_street': (als or {}).get('addr_street', '') or base.get('addr_street', ''),
                      'note': '，'.join(notes),
                      'source': '、'.join(sorted({i['source'] for i in cl}))}
            out.append(merged)
    return out

def side_stats(entities):
    left = right = one = ge20 = ge20_one = ge20_minor = 0; kow = None
    dup_groups = 0
    for e in entities:
        L = sum(1 for i in e['items'] if i['side'] == '左邊')
        R = sum(1 for i in e['items'] if i['side'] == '右邊')
        left += L; right += R
        if L + R and (L == 0 or R == 0): one += 1
        if L + R >= 20:
            ge20 += 1
            if L == 0 or R == 0: ge20_one += 1
            if min(L, R) / (L + R) < 0.1: ge20_minor += 1
        if e['name'] == '九龍城道': kow = {'left': L, 'right': R, 'length_m': e['length_m']}
        names = collections.defaultdict(set)
        for i in e['items']:
            if i['kind'] in BUILDING_KINDS:
                names[norm_building_name(i['name'])].add(i['kind'])
        dup_groups += sum(1 for ks in names.values() if len(ks) > 1)
    return {'left': left, 'right': right, 'one_sided_streets': one,
            'ge20_streets': ge20, 'ge20_one_sided': ge20_one,
            'ge20_minor_under_10pct': ge20_minor, 'kowloon_city_road': kow,
            'cross_source_dup_name_groups': dup_groups,
            'kinds': dict(collections.Counter(str(i['kind'])
                          for e in entities for i in e['items']).most_common(12))}

# ---------- 生成頁面 + 分片搜尋索引 ----------
def seg_index(e, along):
    bounds = [i['along_m'] for i in e['intersections']]
    return sum(1 for b in bounds if along >= b) + 1

def generate(entities):
    os.makedirs(SITE, exist_ok=True)
    # 清舊頁面（保留 index 重寫）
    for fn in os.listdir(SITE):
        if fn.endswith('.html') or fn.endswith('.json'):
            os.remove(os.path.join(SITE, fn))
    import shutil as _sh; _sh.copy(os.path.join(HERE, 'immersive.js'), os.path.join(SITE, 'immersive.js'))
    shards = collections.defaultdict(list)  # district -> entries
    total_items = 0
    for e in entities:
        e['items'] = merge_buildings(e['items'])
        # 去重：同名同類相距 <40 米（建築物多座/重複記錄）
        e['items'].sort(key=lambda i: (i['name'], i['kind'], i['along_m']))
        dedup = []
        for it in e['items']:
            if dedup and dedup[-1]['name'] == it['name'] and dedup[-1]['kind'] == it['kind'] and \
               abs(it['along_m'] - dedup[-1]['along_m']) < 40:
                stats['dedup_removed'] += 1; continue
            dedup.append(it)
        e['items'] = sorted(dedup, key=lambda i: (i['along_m'], i['side']))
        total_items += len(e['items'])
        data = {'street': e['name'], 'display_name': e['display_name'],
                'length_m': e['length_m'], 'intersections': e['intersections'],
                'items': e['items'], 'retrieved': TODAY}
        open(os.path.join(SITE, e['slug'] + '.html'), 'w').write(
            P.street_page(data, {x['name'] for x in entities}))
        shards[e['district']].append({'t': '街道', 'n': e['display_name'],
                                      'u': e['slug'] + '.html', 's': e['display_name']})
        for it in e['items']:
            label = it['name']
            if it.get('housenumber') and it['kind'] in BUILDING_KINDS:
                label = f"{e['name']}{it['housenumber']}號" + \
                        (f" {it['name']}" if it['name'] != f"{e['name']}{it['housenumber']}號" else '')
            shards[e['district']].append({'t': str(it['kind']), 'n': label,
                'u': f"{e['slug']}.html#seg-{seg_index(e, it['along_m'])}",
                's': e['display_name']})
    manifest = []
    for district, entries in sorted(shards.items()):
        fn = 'search-' + hashlib.md5(district.encode()).hexdigest()[:8] + '.json'
        json.dump(entries, open(os.path.join(SITE, fn), 'w'), ensure_ascii=False,
                  separators=(',', ':'))
        manifest.append({'district': district, 'file': fn, 'count': len(entries),
                         'bytes': os.path.getsize(os.path.join(SITE, fn))})
    json.dump(manifest, open(os.path.join(SITE, 'search-manifest.json'), 'w'),
              ensure_ascii=False, indent=1)
    # 搜尋頁（無障礙：label、aria-live、鍵盤可達結果連結）
    by_district = collections.defaultdict(list)
    for e in entities: by_district[e['district']].append(e)
    district_html = ''
    for district in sorted(by_district):
        links = ''.join(f'<li><a href="{e["slug"]}.html">{html.escape(e["display_name"])}</a></li>'
                        for e in sorted(by_district[district], key=lambda x: x['display_name']))
        district_html += f'<h3>{html.escape(district)}（{len(by_district[district])} 條）</h3><ul>{links}</ul>'
    streets_embedded = json.dumps(
        [[e['display_name'], e['slug'] + '.html'] for e in entities],
        ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    open(os.path.join(SITE, 'index.html'), 'w').write(
        '<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8">'
        '<title>文字街道瀏覽（全香港）</title></head><body>'
        '<h1>文字街道瀏覽（全香港）</h1>'
        f'<p>街道 {len(entities)} 條，沿街項目 {total_items} 個。'
        '搜尋街道名、地址門牌、建築名或店名，結果連結到街道頁對應段。</p>'
        '<label for="q">搜尋</label> <input id="q" type="search" autocomplete="off">'
        '<p id="status" aria-live="polite"></p><ul id="r"></ul>'
        f'<h2>按地區瀏覽街道</h2>{district_html}{P.footer()}'
        '<script>const STREETS=' + streets_embedded + ';'
        'let idx=null,loading=null;'
        'async function load(){if(idx)return idx;if(loading)return loading;'
        'document.getElementById("status").textContent="載入搜尋索引中…";'
        'loading=(async()=>{try{'
        'let man=await (await fetch("search-manifest.json")).json();let all=[];'
        'for(let m of man){let d=await (await fetch(m.file)).json();all=all.concat(d);}'
        'idx=all;document.getElementById("status").textContent="索引已載入，共 "+idx.length+" 項。";'
        '}catch(err){idx=STREETS.map(x=>({t:"街道",n:x[0],u:x[1],s:x[0]}));'
        'document.getElementById("status").textContent="完整索引載入失敗，已用內嵌街道索引，共 "+idx.length+" 條街道。";}'
        'return idx;})();return loading;}'
        'document.getElementById("q").addEventListener("focus",load);'
        'document.getElementById("q").addEventListener("input",async e=>{await load();'
        'let q=e.target.value.trim();let r=document.getElementById("r");'
        'if(!q){r.innerHTML="";return;}'
        'let hits=idx.filter(x=>x.n.includes(q)||x.s.includes(q)).sort((a,b)=>(a.t==="街道"?0:1)-(b.t==="街道"?0:1)).slice(0,100);'
        'document.getElementById("status").textContent="找到 "+hits.length+" 項（最多顯示 100 項）。";'
        'r.innerHTML=hits.map(x=>`<li><a href="${x.u}">${x.n}</a>（${x.t}，${x.s}）</li>`).join("");});'
        '</script><script>' + open(os.path.join(HERE, 'immersive.js')).read().replace('</script', '<\\/script') + '</script></body></html>')
    return total_items, manifest

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--skip-download', action='store_true')
    ap.add_argument('--skip-gov', action='store_true')
    a = ap.parse_args()
    t0 = time.time()
    pbf = P.download_osm(a.skip_download)
    highways, pois = parse_osm_all(pbf)
    entities = build_entities(highways)
    als_items = load_als(a.skip_download)
    assign_districts(entities, als_items)
    grid = SegGrid(entities)
    build_intersections(entities, grid)
    # ALS 按街名配實體（最近同名實體），投影定沿線位置
    by_name = collections.defaultdict(list)
    for ei, e in enumerate(entities): by_name[e['name']].append(ei)
    n = unmatched = 0
    for it in als_items:
        cands = by_name.get(it['addr_street'], [])
        if not cands: unmatched += 1; continue
        best = None
        for ei in cands:
            d, along, side = entities[ei]['proj'].project(it['lat'], it['lon'])
            if best is None or d < best[0]: best = (d, ei, along, side)
        d, ei, along, side = best
        if d > 200: unmatched += 1; continue
        entities[ei]['items'].append({**it, 'dist_from_street_m': d,
                                      'along_m': along, 'side': side}); n += 1
    stats['als_placed'] = n; stats['als_unmatched'] = unmatched
    log(f'[als] 接入 {n}，未配對 {unmatched}（街名不在 OSM 或距主線 >200 米）')
    # OSM POI
    n = 0
    for p in pois:
        if place(entities, grid, p, 130): n += 1
    stats['osm_poi_placed'] = n; log(f'[osm] POI 接入 {n}/{len(pois)}')
    if not a.skip_gov:
        gov_bulk(entities, grid, a.skip_download)
        bus_bulk(entities, grid, a.skip_download)
    total_items, manifest = generate(entities)
    report = {'date': TODAY, 'streets': len(entities), 'pages': len(entities) + 1,
              'items': total_items,
              'intersections': sum(len(e['intersections']) for e in entities),
              'districts': dict(collections.Counter(e['district'] for e in entities)),
              'search_shards': manifest,
              'search_index_bytes': sum(m['bytes'] for m in manifest),
              'site_bytes': sum(os.path.getsize(os.path.join(SITE, f))
                                for f in os.listdir(SITE)),
              'side_stats': side_stats(entities),
              'stats': dict(stats), 'elapsed_sec': round(time.time() - t0)}
    json.dump(report, open(os.path.join(OUT, 'all-hk-report.json'), 'w'),
              ensure_ascii=False, indent=1)
    log('[done]', json.dumps(report, ensure_ascii=False)[:2000])

if __name__ == '__main__': main()
