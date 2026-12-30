#!/usr/bin/env python3
"""文字街道瀏覽更新 pipeline。

下載 Geofabrik 香港 OSM extract -> 生成街道網絡/沿街項目 -> 查詢 CSDI 等政府數據
-> 生成街道頁面+搜尋索引 -> 同上一版對比變更報告 -> 發佈到本地 output/site。
用法見 README.md。依賴: osmium (pip install osmium)，其餘標準庫。
"""
import argparse, collections, hashlib, html, io, json, math, os, re, shutil, sys
import urllib.parse, urllib.request, zipfile
import xml.etree.ElementTree as ET
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache'); OUT = os.path.join(HERE, 'output')
SITE = os.path.join(OUT, 'site'); TODAY = date.today().isoformat()
GEOFABRIK = 'https://download.geofabrik.de/asia/china/hong-kong-latest.osm.pbf'
# 預設範圍: 深水埗一帶 (xmin, ymin, xmax, ymax)；擴展時改 --bbox 或 config
DEFAULT_BBOX = (114.150, 22.318, 114.180, 22.348)
DEFAULT_STREETS = ['南昌街', '鴨寮街', '長沙灣道', '界限街']
SLUGS = {'南昌街': 'nam-cheong-street', '鴨寮街': 'ap-liu-street',
         '長沙灣道': 'cheung-sha-wan-road', '界限街': 'boundary-street'}
SOURCES = [
    ('OpenStreetMap (Geofabrik 香港 extract)', 'ODbL，須標明來源，衍生數據庫同樣開放'),
    ('地政總署 CSDI 建築物 / 三維行人道路網', 'CSDI 條款，免費，標明政府及 CSDI Portal 為來源'),
    ('數字政策辦公室 ALS 地址', '政府開放數據條款，標明來源'),
    ('食物環境衞生署 食肆牌照 (CSDI)', 'CSDI 條款，免費，標明來源'),
    ('運輸署 公共交通路線及收費資料', '政府開放數據條款，標明來源'),
    ('地政總署 iGeoCom 社區地理數據庫 (如已放入 cache)', '政府開放數據，免費，每季更新，標明來源'),
]

def slug(name): return SLUGS.get(name, 'street-' + hashlib.md5(name.encode()).hexdigest()[:8])
def xy(lat, lon): return (lon * 102970.0, lat * 111320.0)
def dist_m(a, b):
    x1, y1 = xy(*a); x2, y2 = xy(*b); return math.hypot(x2 - x1, y2 - y1)
def get(url, timeout=180):
    req = urllib.request.Request(url, headers={'User-Agent': 'street-browser-pipeline'})
    with urllib.request.urlopen(req, timeout=timeout) as r: return r.read()
def cached(name, url, skip=False):
    p = os.path.join(CACHE, name)
    if skip and os.path.exists(p): return open(p, 'rb').read()
    data = get(url); open(p, 'wb').write(data); return data

# ---------- 1. 下載 OSM extract ----------
def download_osm(skip=False):
    os.makedirs(CACHE, exist_ok=True)
    p = os.path.join(CACHE, 'hong-kong-latest.osm.pbf')
    if skip and os.path.exists(p):
        print(f'[osm] 用快取 {p} ({os.path.getsize(p)} bytes)'); return p
    print('[osm] 下載 Geofabrik 香港 extract ...')
    data = get(GEOFABRIK, 600); open(p, 'wb').write(data)
    print(f'[osm] {len(data)} bytes'); return p

# ---------- 2. 解析街道網絡 + OSM POI ----------
def parse_osm(pbf, bbox):
    import osmium
    xmin, ymin, xmax, ymax = bbox
    def inb(lat, lon): return xmin <= lon <= xmax and ymin <= lat <= ymax
    highways, pois = [], []
    class H(osmium.SimpleHandler):
        def node(self, n):
            if not inb(n.location.lat, n.location.lon): return
            t = dict(n.tags); t['name'] = t.get('name:zh') or t.get('name','')
            if t.get('name') and any(k in t for k in
                    ('amenity', 'shop', 'tourism', 'leisure', 'railway', 'public_transport', 'office', 'healthcare')):
                pois.append({'name': t['name'], 'kind': next((t[k] for k in
                    ('amenity', 'shop', 'tourism', 'leisure', 'railway', 'public_transport', 'office', 'healthcare') if k in t), 'poi'),
                    'lat': n.location.lat, 'lon': n.location.lon, 'source': 'OpenStreetMap',
                    'housenumber': t.get('addr:housenumber', ''), 'addr_street': t.get('addr:street', ''),
                    'note': '', 'retrieved': TODAY})
        def way(self, w):
            t = dict(w.tags); t['name'] = t.get('name:zh') or t.get('name','')
            try: pts = [(nd.location.lat, nd.location.lon) for nd in w.nodes]
            except Exception: return
            if not pts or not any(inb(*p) for p in pts): return
            if 'highway' in t and t.get('name'):
                highways.append({'name': t['name'], 'pts': pts,
                                 'node_ids': [nd.ref for nd in w.nodes], 'highway': t['highway']})
            elif t.get('name') and any(k in t for k in ('amenity', 'shop', 'tourism', 'leisure', 'building')):
                lat = sum(p[0] for p in pts) / len(pts); lon = sum(p[1] for p in pts) / len(pts)
                pois.append({'name': t['name'], 'kind': t.get('amenity') or t.get('shop') or
                    t.get('tourism') or t.get('leisure') or 'building', 'lat': lat, 'lon': lon,
                    'source': 'OpenStreetMap', 'housenumber': t.get('addr:housenumber', ''),
                    'addr_street': t.get('addr:street', ''), 'note': '', 'retrieved': TODAY})
    H().apply_file(pbf, locations=True)
    print(f'[osm] 範圍內有名道路段 {len(highways)}，POI {len(pois)}')
    return highways, pois

def chain_path(ways):
    """街道段圖的最長路徑（直徑近似）作主線，處理雙線行車平行路段。"""
    import heapq
    adj = {}
    def key(p): return (round(p[0], 5), round(p[1], 5))
    for w in ways:
        pts = w['pts']
        for a, b in zip(pts, pts[1:]):
            ka, kb = key(a), key(b); d = dist_m(a, b)
            adj.setdefault(ka, []).append((kb, d)); adj.setdefault(kb, []).append((ka, d))
    def dijkstra(src):
        dist = {src: 0.0}; prev = {}; pq = [(0.0, src)]
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist.get(u, 1e18): continue
            for v, wgt in adj.get(u, []):
                nd = d + wgt
                if nd < dist.get(v, 1e18):
                    dist[v] = nd; prev[v] = u; heapq.heappush(pq, (nd, v))
        far = max(dist, key=dist.get)
        return far, dist, prev
    # 只取最大連通分量
    seen, comps = set(), []
    for n in adj:
        if n in seen: continue
        stack, comp = [n], []
        while stack:
            u = stack.pop()
            if u in seen: continue
            seen.add(u); comp.append(u); stack += [v for v, _ in adj[u]]
        comps.append(comp)
    main = max(comps, key=len)
    a, _, _ = dijkstra(main[0]); b, dist, prev = dijkstra(a)
    path, cur = [b], b
    while cur != a:
        cur = prev[cur]; path.append(cur)
    path.reverse()
    # 由南向北/由西向東定向，方便閱讀次序一致
    if abs(path[-1][0] - path[0][0]) >= abs(path[-1][1] - path[0][1]):
        if path[0][0] > path[-1][0]: path.reverse()
    elif path[0][1] > path[-1][1]: path.reverse()
    leftover = len(ways) - sum(1 for w in ways if key(w['pts'][0]) in set(main))
    return [tuple(p) for p in path], leftover

class Projector:
    def __init__(self, path):
        self.segs, total = [], 0.0
        for a, b in zip(path, path[1:]):
            ln = dist_m(a, b); self.segs.append((xy(*a), xy(*b), total, ln)); total += ln
        self.total = total
    def project(self, lat, lon):
        p = xy(lat, lon); best = None
        for a, b, start, ln in self.segs:
            if ln == 0: continue
            t = max(0.0, min(1.0, ((p[0]-a[0])*(b[0]-a[0]) + (p[1]-a[1])*(b[1]-a[1])) / (ln*ln)))
            q = (a[0] + t*(b[0]-a[0]), a[1] + t*(b[1]-a[1]))
            d = math.hypot(p[0]-q[0], p[1]-q[1])
            if best is None or d < best[0]:
                cross = (b[0]-a[0])*(p[1]-a[1]) - (b[1]-a[1])*(p[0]-a[0])
                best = (d, start + t*ln, '左邊' if cross > 0 else '右邊')
        return round(best[0]), round(best[1]), best[2]

def intersections(street, ways, highways, proj):
    node_ids = set()
    for w in ways: node_ids.update(w['node_ids'])
    found = {}
    for h in highways:
        if h['name'] == street: continue
        shared = [p for p, nid in zip(h['pts'], h['node_ids']) if nid in node_ids]
        cands = shared or [p for p in (h['pts'][0], h['pts'][-1])
                           if proj.project(*p)[0] <= 15]  # 匯入路無共用節點時幾何補
        for p in cands:
            d, along, _ = proj.project(*p)
            if d <= 25 and (h['name'] not in found or
                            abs(along - found[h['name']]['along_m']) > 30):
                key = (h['name'], round(along / 30))
                found[key] = {'name': h['name'], 'along_m': along, 'lat': p[0], 'lon': p[1],
                              'geometric': not shared}
    return sorted(found.values(), key=lambda x: x['along_m'])

# ---------- 3. 政府數據 ----------
def arcgis(ds, bbox, where='1=1'):
    feats, offset = [], 0
    while True:
        p = {'where': where, 'outFields': '*', 'f': 'geojson', 'outSR': 4326,
             'resultRecordCount': 2000, 'resultOffset': offset,
             'geometry': ','.join(map(str, bbox)), 'geometryType': 'esriGeometryEnvelope',
             'inSR': 4326, 'spatialRel': 'esriSpatialRelIntersects'}
        u = f'https://portal.csdi.gov.hk/server/rest/services/common/{ds}/MapServer/0/query?' + urllib.parse.urlencode(p)
        d = json.loads(get(u, 120)); feats += d.get('features', [])
        if len(d.get('features', [])) < 2000: return feats
        offset += 2000
def centroid(geom):
    pts = []
    def walk(c):
        if isinstance(c[0], (int, float)): pts.append(c)
        else:
            for x in c: walk(x)
    walk(geom['coordinates'])
    return sum(p[1] for p in pts)/len(pts), sum(p[0] for p in pts)/len(pts)

def gov_items(street, bbox, proj, skip_download=False):
    items, counts = [], {}
    def mk(name, kind, lat, lon, source, note='', hn='', addr='', maxd=130):
        d, along, side = proj.project(lat, lon)
        if d > maxd or not (-30 <= along <= proj.total + 30): return None
        return {'name': name, 'kind': kind, 'housenumber': hn, 'addr_street': addr,
                'dist_from_street_m': d, 'along_m': along, 'side': side, 'lat': lat, 'lon': lon,
                'source': source, 'note': note, 'retrieved': TODAY}
    # CSDI 建築物
    gov_b = []
    for f in arcgis('landsd_rcd_1637211194312_35158', bbox):
        pr = f['properties']
        name = (pr.get('BuildingNameTC') or '').strip() or (pr.get('BuildingNameEN') or '').strip()
        if not name or not f.get('geometry'): continue
        lat, lon = centroid(f['geometry']); note = []
        if pr.get('Storeys'): note.append(f"{pr['Storeys']}層")
        if pr.get('TopHeight') and pr.get('BaseHeight') is not None:
            note.append(f"高約{round(pr['TopHeight']-pr['BaseHeight'])}米")
        it = mk(name, '建築物', lat, lon, '地政總署 CSDI 建築物數據集', '，'.join(note))
        if it: gov_b.append(it)
    gov_b.sort(key=lambda i: (i['name'], i['along_m'], i['dist_from_street_m']))
    dedup = []
    for it in gov_b:
        if dedup and dedup[-1]['name'] == it['name'] and abs(it['along_m'] - dedup[-1]['along_m']) < 40:
            if it['dist_from_street_m'] < dedup[-1]['dist_from_street_m']: dedup[-1] = it
            continue
        dedup.append(it)
    items += dedup; counts['csdi_building'] = len(dedup)
    # ALS 地址 (深水埗區檔; 擴展其他區要加對應檔案)
    try:
        z = zipfile.ZipFile(io.BytesIO(cached('ALS-GeoJSON.zip',
                            'https://www.als.gov.hk/data/ALS-GeoJSON.zip', skip_download)))
        als = json.loads(z.read('als_addresses_(sham_shui_po_district).geojson'))
        n = 0
        for f in als['features']:
            pa = f['properties']['Address']['PremisesAddress']
            chi = pa.get('ChiPremisesAddress', {}); st = chi.get('ChiStreet') or {}
            if st.get('StreetName') != street: continue
            no = st.get('BuildingNoFrom', '')
            if st.get('BuildingNoTo') and st['BuildingNoTo'] != no: no += '-' + st['BuildingNoTo']
            lon, lat = f['geometry']['coordinates']
            it = mk((chi.get('BuildingName') or '').strip() or f'{street}{no}號',
                    '地址', lat, lon, '數字政策辦公室 地址查詢服務 ALS',
                    f'官方門牌：{street}{no}號', no, street)
            if it: items.append(it); n += 1
        counts['als_address'] = n
    except Exception as e: counts['als_address_error'] = str(e)
    # 食環署食肆牌照
    n = 0
    for f in arcgis('fehd_rcd_1630036390312_58893', bbox, f"ADDRESS_TC LIKE '%{street}%'"):
        pr = f['properties']
        if not f.get('geometry'): continue
        lon, lat = f['geometry']['coordinates']
        it = mk((pr.get('NSEARCH03_TC') or '').strip() or (pr.get('ADDRESS_TC') or ''),
                '食肆', lat, lon, '食物環境衞生署 食肆牌照（CSDI）',
                f"{pr.get('ADDRESS_TC','')}", maxd=160)
        if it: items.append(it); n += 1
    counts['fehd_restaurant'] = n
    # 三維行人道路網
    FT = {8:'扶手電梯',10:'升降機',11:'斜路',12:'樓梯',13:'樓梯升降台',16:'扶手電梯（港鐵）',
          18:'升降機（港鐵）',19:'斜路（港鐵）',20:'樓梯（港鐵）',2:'行人天橋',4:'行人隧道',
          30:'燈號過路處',31:'斑馬線',32:'過路處（小心）',33:'過路處'}
    n = 0
    for f in arcgis('landsd_rcd_1637222018065_52265', bbox, f"StreetNameTC = '{street}'"):
        pr = f['properties']
        if pr.get('FeatureType') not in FT or not f.get('geometry'): continue
        lat, lon = centroid(f['geometry']); note = []
        if pr.get('WheelchairAccess') == 1: note.append('輪椅可達')
        if pr.get('WheelchairBarrier') == 1: note.append('有輪椅障礙')
        it = mk((pr.get('AliasNameTC') or '').strip() or FT[pr['FeatureType']],
                f"行人設施：{FT[pr['FeatureType']]}", lat, lon,
                '地政總署 三維行人道路網', '，'.join(note), maxd=80)
        if it: items.append(it); n += 1
    counts['pedestrian_facilities'] = n
    # iGeoCom: 免費 GeoJSON 手動下載放入 cache/igeocom.geojson 後自動接入 (唔使 token)
    ig = os.path.join(CACHE, 'igeocom.geojson')
    if os.path.exists(ig):
        n = 0
        for f in json.load(open(ig)).get('features', []):
            pr = f.get('properties', {}); g = f.get('geometry') or {}
            if g.get('type') != 'Point': continue
            name = pr.get('NAME_TC') or pr.get('NameTC') or pr.get('name') or ''
            if not name: continue
            lon, lat = g['coordinates'][:2]
            it = mk(name, '社區設施', lat, lon,
                    '地政總署 iGeoCom 社區地理數據庫', str(pr.get('ADDRESS_TC') or ''))
            if it: items.append(it); n += 1
        counts['igeocom'] = n
    else:
        counts['igeocom'] = '未接入：cache/igeocom.geojson 不存在（免費下載，唔使 token，見 README）'
    return items, counts

def bus_items(proj, bbox, skip_download=False):
    def rows(name, url):
        root = ET.fromstring(cached(name, url, skip_download))
        return [{c.tag: (c.text or '').strip() for c in r} for r in root]
    base = 'https://static.data.gov.hk/td/routes-fares-xml/'
    stops = rows('STOP_BUS.xml', base + 'STOP_BUS.xml')
    rstops = rows('RSTOP_BUS.xml', base + 'RSTOP_BUS.xml')
    routes = rows('ROUTE_BUS.xml', base + 'ROUTE_BUS.xml')
    route_no = {r.get('ROUTE_ID'): r.get('ROUTE_NAME_TC', '') for r in routes if r.get('ROUTE_ID')}
    stop_routes, stop_names = collections.defaultdict(set), collections.defaultdict(collections.Counter)
    for r in rstops:
        if r.get('STOP_ID') and r.get('STOP_NAMEC'): stop_names[r['STOP_ID']][r['STOP_NAMEC']] += 1
        if r.get('STOP_ID') and route_no.get(r.get('ROUTE_ID')):
            stop_routes[r['STOP_ID']].add(route_no[r['ROUTE_ID']])
    def hk80(x, y): return 22.32685 + (y - 820869) / 111320.0, 114.16086 + (x - 834618) / 102970.0
    out = []
    for s in stops:
        try: lat, lon = hk80(float(s['X']), float(s['Y']))
        except Exception: continue
        if not (bbox[1] <= lat <= bbox[3] and bbox[0] <= lon <= bbox[2]): continue
        d, along, side = proj.project(lat, lon)
        if d > 80 or not (-30 <= along <= proj.total + 30): continue
        rs = sorted(stop_routes.get(s['STOP_ID'], []), key=lambda v: (len(v), v))
        nm = stop_names[s['STOP_ID']].most_common(1)
        out.append({'name': f"{nm[0][0]}巴士站" if nm else '巴士站', 'kind': '巴士站',
                    'housenumber': '', 'addr_street': '', 'dist_from_street_m': d, 'along_m': along,
                    'side': side, 'lat': lat, 'lon': lon, 'source': '運輸署 公共交通路線及收費資料',
                    'note': '路線：' + '、'.join(rs) if rs else '路線資料未配對', 'retrieved': TODAY})
    return out

# ---------- 4. 生成頁面 + 搜尋索引 ----------
def footer():
    rows = ''.join(f'<li>{html.escape(s)}（擷取日期 {TODAY}；{html.escape(l)}）</li>' for s, l in SOURCES)
    return f'<footer><h2>資料來源</h2><ul>{rows}</ul><p>距離與左右側為座標投影估算；無記錄不代表不存在。</p></footer>'

def street_page(data, all_streets):
    e = html.escape; name = data['street']
    display = data.get('display_name', name)
    bounds = [0] + [i['along_m'] for i in data['intersections']] + [round(data['length_m'])]
    parts = [f'<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8">'
             f'<title>{e(display)} 文字街道瀏覽</title></head><body>',
             f'<nav><a href="index.html">街道搜尋</a></nav><h1>{e(display)}</h1>',
             f"<p>全長約 {round(data['length_m'])} 米，沿街項目 {len(data['items'])} 個，"
             f"路口 {len(data['intersections'])} 個。由起點沿街逐段瀏覽，左右邊分列。</p>"]
    items = sorted(data['items'], key=lambda i: i['along_m'])
    for si in range(len(bounds) - 1):
        lo, hi = bounds[si], bounds[si + 1]
        inter = data['intersections'][si - 1] if 0 < si <= len(data['intersections']) else None
        title = f'第 {si + 1} 段（{lo}–{hi} 米）'
        link = ''
        if inter:
            tslug = inter.get('target_slug') or slug(inter['name'])
            tname = inter.get('target_display', inter['name'])
            anchor = inter.get('target_anchor', 'x-' + slug(name))
            link = (f'<a href="{tslug}.html#{anchor}">{e(tname)}</a>'
                    if inter['name'] in all_streets or inter.get('target_slug')
                    else f'{e(tname)}（頁面未建立）')
            title += f'，起點路口連接到 {link}'
        parts.append(f'<section id="seg-{si + 1}"><h2>{title}</h2>')
        if inter:
            parts.append(f'<p id="{inter.get("anchor", "x-" + slug(inter["name"]))}">路口：{e(display)} × {link}</p>')
        seg_items = [i for i in items if lo <= i['along_m'] < hi] if si < len(bounds) - 2 else \
                    [i for i in items if lo <= i['along_m'] <= hi]
        for side in ('左邊', '右邊'):
            seg = [i for i in seg_items if i['side'] == side]
            parts.append(f'<h3>{side}（{len(seg)} 項）</h3>')
            if not seg: parts.append('<p>無記錄。</p>'); continue
            parts.append('<ul>' + ''.join(
                f"<li>{i['along_m']} 米：{e(i['name'])}（{e(str(i['kind']))}"
                + (f"，{e(i['note'])}" if i.get('note') else '')
                + "）</li>"
                for i in seg) + '</ul>')
        parts.append('</section>')
    parts.append(footer() + '<script src="immersive.js" defer></script></body></html>')
    return '\n'.join(parts)

# ---------- 5. 變更對比 ----------
def item_key(street, i): return (street, i['name'], str(i['kind']), i['source'])
def diff_report(new, old):
    lines = [f'# 變更報告 {TODAY}', '']
    total_add = total_del = 0
    for street in sorted(set(new) | set(old)):
        nk = {item_key(street, i) for i in new.get(street, {}).get('items', [])}
        ok = {item_key(street, i) for i in old.get(street, {}).get('items', [])}
        ni = {i['name'] for i in new.get(street, {}).get('intersections', [])}
        oi = {i['name'] for i in old.get(street, {}).get('intersections', [])}
        add, dele = sorted(nk - ok), sorted(ok - nk)
        total_add += len(add); total_del += len(dele)
        lines += [f'## {street}', f'- 項目：新增 {len(add)}，消失 {len(dele)}',
                  f'- 路口新增：{sorted(ni - oi) or "無"}；消失：{sorted(oi - ni) or "無"}']
        lines += [f'  - 新增 {a[1]}（{a[2]}；{a[3]}）' for a in add[:50]]
        lines += [f'  - 消失 {a[1]}（{a[2]}；{a[3]}）' for a in dele[:50]]
        if len(add) > 50 or len(dele) > 50: lines.append('  - （只列首 50 項，完整清單見 change-report.json）')
    lines.insert(2, f'總計：新增 {total_add} 項，消失 {total_del} 項。')
    return '\n'.join(lines), total_add, total_del

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--streets', default=','.join(DEFAULT_STREETS))
    ap.add_argument('--bbox', default=','.join(map(str, DEFAULT_BBOX)))
    ap.add_argument('--skip-download', action='store_true', help='OSM/政府大檔用快取')
    ap.add_argument('--skip-gov', action='store_true')
    ap.add_argument('--baseline', help='上一版 data.json（單街道）或 snapshot.json 路徑')
    a = ap.parse_args()
    streets = [s.strip() for s in a.streets.split(',') if s.strip()]
    bbox = tuple(map(float, a.bbox.split(',')))
    os.makedirs(SITE, exist_ok=True); os.makedirs(os.path.join(OUT, 'data'), exist_ok=True)
    shutil.copy(os.path.join(HERE, 'immersive.js'), os.path.join(SITE, 'immersive.js'))
    pbf = download_osm(a.skip_download)
    highways, pois = parse_osm(pbf, bbox)
    result = {}
    for street in streets:
        ways = [h for h in highways if h['name'] == street]
        if not ways: print(f'[warn] OSM 找不到 {street}'); continue
        path, leftover = chain_path(ways); proj = Projector(path)
        items = []
        for p in pois:
            d, along, side = proj.project(p['lat'], p['lon'])
            if d <= 130 and -30 <= along <= proj.total + 30:
                items.append({**p, 'dist_from_street_m': d, 'along_m': along, 'side': side})
        counts = {'osm_poi': len(items), 'osm_leftover_segments': leftover}
        if not a.skip_gov:
            gov, gc = gov_items(street, bbox, proj, a.skip_download)
            # OSM 同名建築與政府版去重
            gov_names = {re.sub(r'\s+', '', i['name']) for i in gov if '建築物' in i['kind']}
            items = [i for i in items if not (i['kind'] == 'building' and
                     re.sub(r'\s+', '', i['name']) in gov_names)]
            bus = bus_items(proj, bbox, a.skip_download); gc['td_bus_stop'] = len(bus)
            items += gov + bus; counts.update(gc)
        items.sort(key=lambda i: (i['along_m'], i['side'], i['dist_from_street_m']))
        result[street] = {'street': street, 'length_m': round(proj.total),
                          'intersections': intersections(street, ways, highways, proj),
                          'items': items, 'counts': counts, 'retrieved': TODAY}
        print(f"[{street}] 長 {round(proj.total)}m 路口 {len(result[street]['intersections'])} "
              f"項目 {len(items)} {counts}")
    # 頁面 + 搜尋索引
    index = []
    for street, data in result.items():
        open(os.path.join(SITE, slug(street) + '.html'), 'w').write(street_page(data, set(result)))
        json.dump(data, open(os.path.join(OUT, 'data', slug(street) + '.json'), 'w'),
                  ensure_ascii=False, indent=1)
        index.append({'type': 'street', 'name': street, 'url': slug(street) + '.html'})
        index += [{'type': 'item', 'name': i['name'], 'street': street, 'kind': str(i['kind']),
                   'url': slug(street) + '.html'} for i in data['items']]
        index += [{'type': 'intersection', 'name': i['name'], 'street': street,
                   'url': slug(street) + '.html#x-' + slug(i['name'])}
                  for i in data['intersections']]
    json.dump(index, open(os.path.join(SITE, 'search-index.json'), 'w'), ensure_ascii=False)
    links = ''.join(f'<li><a href="{slug(s)}.html">{html.escape(s)}</a></li>' for s in result)
    open(os.path.join(SITE, 'index.html'), 'w').write(
        f'<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><title>文字街道瀏覽</title></head>'
        f'<body><h1>文字街道瀏覽</h1><label>搜尋街道、建築、店舖 <input id="q" type="search"></label>'
        f'<ul id="r"></ul><h2>街道</h2><ul>{links}</ul>{footer()}'
        '<script>let idx=[];fetch("search-index.json").then(r=>r.json()).then(d=>idx=d);'
        'document.getElementById("q").addEventListener("input",e=>{let q=e.target.value.trim();'
        'document.getElementById("r").innerHTML=q?idx.filter(x=>x.name.includes(q)).slice(0,50)'
        '.map(x=>`<li><a href="${x.url}">${x.name}</a> ${x.street||""} ${x.kind||""}</li>`).join(""):""});'
        '</script><script src="immersive.js" defer></script></body></html>')
    # 變更對比: --baseline 或 output/snapshot.json
    old = {}
    base = a.baseline or os.path.join(OUT, 'snapshot.json')
    if os.path.exists(base):
        raw = json.load(open(base))
        old = raw if 'items' not in raw else {raw['street']: raw}
    report, add, dele = diff_report(result, old)
    open(os.path.join(OUT, f'change-report-{TODAY}.md'), 'w').write(report)
    json.dump({'date': TODAY, 'added': add, 'removed': dele},
              open(os.path.join(OUT, 'change-report.json'), 'w'), ensure_ascii=False)
    json.dump(result, open(os.path.join(OUT, 'snapshot.json'), 'w'), ensure_ascii=False)
    print(f'[done] 發佈到 {SITE}（本地，未公開）；變更 新增 {add} 消失 {dele}；'
          f'報告 output/change-report-{TODAY}.md')

if __name__ == '__main__': main()
