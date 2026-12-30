#!/usr/bin/env python3
"""港鐵/輕鐵站線路出口 + 街道走向，俾街景 Space 用。

來源：cache/hong-kong-latest.osm.pbf（Geofabrik 香港 extract，ODbL）。
- 線路：route=subway（港鐵）/ route=light_rail（輕鐵）關係，按 ref 分組取最長變體站序
- 車站：stop_area 關係 + railway=station 節點；出口 railway=subway_entrance，
  先用 stop_area 成員歸站，餘下歸最近港鐵站（唔推算出口面向方向）
- 出口投影最近街道主線（all_hk entities + SegGrid），俾街道 slug/段/沿線米數/左右邊
- 街道走向：主線起點->終點方位，八方向「由X至Y」，中段明顯轉向加註
輸出 output/rail.json、output/street-direction.json
"""
import collections, json, math, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pipeline as P
import all_hk as A

HERE = P.HERE; OUT = P.OUT
DIRS = ['北', '東北', '東', '東南', '南', '西南', '西', '西北']
OPP = {'北': '南', '東北': '西南', '東': '西', '東南': '西北',
       '南': '北', '西南': '東北', '西': '東', '西北': '東南'}

def bearing(a, b):
    x1, y1 = P.xy(*a); x2, y2 = P.xy(*b)
    return (math.degrees(math.atan2(x2 - x1, y2 - y1)) + 360) % 360

def dir8(deg): return DIRS[int((deg + 22.5) // 45) % 8]

def zh_name(t):
    n = (t.get('name:zh') or t.get('name:zh-Hant') or t.get('name') or '').strip()
    n = re.sub(r'\s+[A-Za-z][A-Za-z\' .&-]*$', '', n).strip()
    return n

def station_name(t):
    n = zh_name(t)
    return re.sub(r'站$', '', n)

def parse_rail(pbf):
    import osmium
    entrances = {}   # node id -> dict
    station_nodes = {}  # node id -> dict
    stop_nodes = {}  # any node that might be a route stop: id -> (lat,lon,tags)
    rels = []
    class H(osmium.SimpleHandler):
        def node(self, n):
            t = dict(n.tags)
            if t.get('railway') == 'subway_entrance':
                entrances[n.id] = {'osm_id': n.id, 'lat': n.location.lat,
                                   'lon': n.location.lon, 'tags': t}
            if t.get('railway') == 'station' or t.get('public_transport') == 'stop_position' \
               or t.get('railway') in ('halt', 'tram_stop'):
                stop_nodes[n.id] = (n.location.lat, n.location.lon, t)
                if t.get('railway') == 'station':
                    station_nodes[n.id] = {'osm_id': n.id, 'lat': n.location.lat,
                                           'lon': n.location.lon, 'tags': t}
        def way(self, w):
            t = dict(w.tags)
            if t.get('railway') == 'subway_entrance' or t.get('public_transport') == 'platform':
                try: pts = [(nd.location.lat, nd.location.lon) for nd in w.nodes]
                except Exception: return
                if not pts: return
                lat = sum(p[0] for p in pts) / len(pts); lon = sum(p[1] for p in pts) / len(pts)
                if t.get('railway') == 'subway_entrance':
                    entrances[('w', w.id)] = {'osm_id': w.id, 'lat': lat, 'lon': lon, 'tags': t}
                else:
                    stop_nodes[('w', w.id)] = (lat, lon, t)
        def relation(self, r):
            t = dict(r.tags)
            if t.get('route') in ('subway', 'light_rail') or \
               (t.get('type') == 'public_transport' and t.get('public_transport') == 'stop_area'):
                rels.append({'id': r.id, 'tags': t,
                             'members': [(m.type, m.ref, m.role) for m in r.members]})
    H().apply_file(pbf, locations=True)
    return entrances, station_nodes, stop_nodes, rels

def main():
    pbf = os.path.join(P.CACHE, 'hong-kong-latest.osm.pbf')
    highways, _pois = A.parse_osm_all(pbf)
    entities = A.build_entities(highways)
    als = A.load_als(skip=True)
    A.assign_districts(entities, als)
    grid = A.SegGrid(entities)
    A.build_intersections(entities, grid)

    entrances, station_nodes, stop_nodes, rels = parse_rail(pbf)

    # stop_area: 名稱/網絡/成員
    stop_areas = []
    member_to_area = {}
    for r in rels:
        t = r['tags']
        if t.get('public_transport') != 'stop_area': continue
        name = station_name(t)
        if not name: continue
        area = {'name': name, 'ref': t.get('ref', ''), 'tags': t, 'members': r['members'],
                'latlon': None}
        pts = []
        for typ, ref, role in r['members']:
            key = ref if typ == 'n' else ('w', ref)
            if key in stop_nodes: pts.append(stop_nodes[key][:2])
            if ref in station_nodes: pts.append((station_nodes[ref]['lat'], station_nodes[ref]['lon']))
            member_to_area.setdefault(key, []).append(area)
        if pts:
            area['latlon'] = (sum(p[0] for p in pts) / len(pts),
                              sum(p[1] for p in pts) / len(pts))
        stop_areas.append(area)

    def is_mtr_area(a):
        t = a['tags']
        return t.get('subway') == 'yes' or 'MTR' in (t.get('network') or '') or \
               '港鐵' in (t.get('network') or '') or '港鐵' in (t.get('operator') or '')
    def is_lr_area(a):
        t = a['tags']
        return '輕鐵' in (t.get('network') or '') or 'Light Rail' in (t.get('network') or '')

    # 線路站序
    def line_stations(route_type):
        by_ref = collections.defaultdict(list)
        for r in rels:
            t = r['tags']
            if t.get('route') != route_type: continue
            ref = t.get('ref') or zh_name(t)
            names = []
            for typ, refid, role in r['members']:
                if role not in ('stop', 'stop_entry_only', 'stop_exit_only',
                                'platform', 'platform_entry_only', 'platform_exit_only'):
                    continue
                key = refid if typ == 'n' else ('w', refid)
                nm = ''
                if refid in station_nodes:
                    nm = station_name(station_nodes[refid]['tags'])
                elif key in stop_nodes:
                    nm = station_name(stop_nodes[key][2])
                if not nm and key in member_to_area:
                    nm = member_to_area[key][0]['name']
                if nm and not nm.isdigit() and (not names or names[-1] != nm):
                    names.append(nm)
            # 去連續重複後嘅站數作變體長度
            by_ref[ref].append((len(names), zh_name(t), names))
        lines = []
        for ref, variants in by_ref.items():
            if ref.startswith('APM') or '旅客捷運' in ref:
                continue  # 機場旅客捷運唔係輕鐵
            variants.sort(key=lambda v: -v[0])
            _n, lname, names = variants[0]
            # 合併分支變體（如東鐵羅湖/落馬洲）：缺站按前站位置插入
            for _n2, _l2, other in variants[1:]:
                for i, nm in enumerate(other):
                    if nm not in names:
                        pos = 0
                        for prev in reversed(other[:i]):
                            if prev in names:
                                pos = names.index(prev) + 1; break
                        names.insert(pos, nm)
            lname = re.sub(r'（.*?）|\(.*?\)', '', lname).strip()
            lname = re.sub(r'^(港鐵|輕鐵)', '', lname).strip() or ref
            lines.append({'ref': ref, 'name': lname, 'stations': names})
        lines.sort(key=lambda x: x['ref'])
        return lines

    mtr_lines = line_stations('subway')
    lr_lines = line_stations('light_rail')
    mtr_station_names = {s for l in mtr_lines for s in l['stations']}
    lr_station_names = {s for l in lr_lines for s in l['stations']}

    # 車站座標：station 節點優先，stop_area 次之
    station_coord = {}
    for sn in station_nodes.values():
        nm = station_name(sn['tags'])
        if nm: station_coord.setdefault(nm, (sn['lat'], sn['lon']))
    for a in stop_areas:
        if a['latlon']: station_coord.setdefault(a['name'], a['latlon'])

    # 出口歸站
    exits_by_station = collections.defaultdict(list)
    assigned = set()
    for a in stop_areas:
        if a['name'] not in mtr_station_names and not is_mtr_area(a):
            continue
        for typ, ref, role in a['members']:
            key = ref if typ == 'n' else ('w', ref)
            if key in entrances and key not in assigned:
                exits_by_station[a['name']].append(entrances[key]); assigned.add(key)
    # 餘下歸最近港鐵站（<=1000 米）
    cand = [(nm, station_coord[nm]) for nm in mtr_station_names if nm in station_coord]
    unassigned = []
    for key, e in entrances.items():
        if key in assigned: continue
        best = min(cand, key=lambda c: P.dist_m((e['lat'], e['lon']), c[1]), default=None)
        if best and P.dist_m((e['lat'], e['lon']), best[1]) <= 1000:
            exits_by_station[best[0]].append(e); assigned.add(key)
        else:
            unassigned.append(e)

    def seg_of(entity, along):
        bounds = sorted({i['along_m'] for i in entity['intersections']
                         if 0 < i['along_m'] < entity['length_m']})
        seg = sum(1 for b in bounds if along >= b) + 1
        lo = bounds[seg - 2] if seg >= 2 else 0
        hi = bounds[seg - 1] if seg - 1 < len(bounds) else entity['length_m']
        return seg, lo, hi

    def project(lat, lon, maxd=500):
        r = grid.nearest(lat, lon, maxd)
        if not r: return None
        d, ei, along, side = r
        e = entities[ei]
        seg, lo, hi = seg_of(e, along)
        return {'street': e['name'], 'street_display': e['display_name'],
                'street_slug': e['slug'], 'district': e['district'],
                'segment': seg, 'segment_from_m': lo, 'segment_to_m': hi,
                'along_m': along, 'side': side, 'dist_from_street_m': round(d)}

    def exit_obj(e):
        t = e['tags']
        return {'ref': t.get('ref') or t.get('loc_ref') or '',
                'name': zh_name(t),
                'wheelchair': t.get('wheelchair', ''),
                'lat': round(e['lat'], 6), 'lon': round(e['lon'], 6),
                'street': project(e['lat'], e['lon'])}

    def build_system(lines, with_exits):
        stations = {}
        for l in lines:
            for nm in l['stations']:
                st = stations.setdefault(nm, {'name': nm, 'lines': [], 'exits': []})
                if l['ref'] not in st['lines']: st['lines'].append(l['ref'])
        for nm, st in stations.items():
            if nm in station_coord:
                st['lat'] = round(station_coord[nm][0], 6)
                st['lon'] = round(station_coord[nm][1], 6)
                st['street'] = project(*station_coord[nm])
            if with_exits:
                seen, exits = set(), []
                for e in exits_by_station.get(nm, []):
                    k = ((e['tags'].get('ref') or ''), round(e['lat'], 5), round(e['lon'], 5))
                    if k in seen: continue
                    seen.add(k); exits.append(exit_obj(e))
                exits.sort(key=lambda x: (x['ref'] or 'ZZ', x['name']))
                st['exits'] = exits
        return {'lines': lines,
                'stations': [stations[nm] for nm in sorted(stations)]}

    rail = {'source': 'OpenStreetMap (Geofabrik 香港 extract)',
            'retrieved': P.TODAY,
            'mtr': build_system(mtr_lines, True),
            'light_rail': build_system(lr_lines, False),
            'unassigned_entrances': [exit_obj(e) for e in unassigned]}
    json.dump(rail, open(os.path.join(OUT, 'rail.json'), 'w'),
              ensure_ascii=False, separators=(',', ':'))

    # 街道走向
    directions = []
    for e in entities:
        path = e['path']
        if len(path) < 2: continue
        deg = bearing(path[0], path[-1])
        to_dir = dir8(deg)
        mid = path[len(path) // 2]
        bend = False
        if P.dist_m(path[0], mid) > 30 and P.dist_m(mid, path[-1]) > 30:
            d1, d2 = bearing(path[0], mid), bearing(mid, path[-1])
            diff = abs((d2 - d1 + 180) % 360 - 180)
            bend = diff > 45
        directions.append({
            'slug': e['slug'], 'name': e['name'], 'display_name': e['display_name'],
            'district': e['district'], 'length_m': e['length_m'],
            'bearing_deg': round(deg), 'from_dir': OPP[to_dir], 'to_dir': to_dir,
            'direction_text': f"由{OPP[to_dir]}至{to_dir}" + ('，中段轉向' if bend else ''),
            'bend': bend,
            'start': [round(path[0][0], 6), round(path[0][1], 6)],
            'end': [round(path[-1][0], 6), round(path[-1][1], 6)]})
    json.dump({'source': 'OpenStreetMap (Geofabrik 香港 extract)', 'retrieved': P.TODAY,
               'streets': directions},
              open(os.path.join(OUT, 'street-direction.json'), 'w'),
              ensure_ascii=False, separators=(',', ':'))

    mtr_exits = sum(len(s['exits']) for s in rail['mtr']['stations'])
    mtr_no_exit = [s['name'] for s in rail['mtr']['stations'] if not s['exits']]
    exit_no_street = sum(1 for s in rail['mtr']['stations'] for x in s['exits'] if not x['street'])
    print(json.dumps({
        'mtr_lines': [(l['ref'], l['name'], len(l['stations'])) for l in mtr_lines],
        'lr_lines': [(l['ref'], len(l['stations'])) for l in lr_lines],
        'mtr_stations': len(rail['mtr']['stations']),
        'lr_stations': len(rail['light_rail']['stations']),
        'entrances_total': len(entrances), 'mtr_exits_assigned': mtr_exits,
        'unassigned': len(unassigned), 'exit_no_street_within_500m': exit_no_street,
        'mtr_stations_no_exit': mtr_no_exit,
        'streets_direction': len(directions),
        'bend_streets': sum(1 for d in directions if d['bend']),
        'rail_bytes': os.path.getsize(os.path.join(OUT, 'rail.json')),
        'direction_bytes': os.path.getsize(os.path.join(OUT, 'street-direction.json')),
    }, ensure_ascii=False, indent=1))

if __name__ == '__main__':
    main()
