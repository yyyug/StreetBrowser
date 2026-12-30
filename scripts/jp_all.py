#!/usr/bin/env python3
"""日本全境 StreetBrowser 數據：Geofabrik 八地區 OSM 有名道路 + POI + 車站。
逐地區處理避免全日本 PBF 一次過入記憶體；街道按最近城市／町分組，
中文名以 OSM name:zh 為先，無則翻譯／音譯（同東京版方法）。
用法: jp_all.py <region> [...]  或  jp_all.py --merge
來源 OpenStreetMap (Geofabrik Japan subregion extracts), ODbL。"""
import collections, gzip, hashlib, heapq, json, math, os, re, sys, time
import osmium

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, 'cache', 'jp-regions')
OUT = os.path.join(HERE, 'output', 'jp-all')
REGIONS = {
 'hokkaido': ('北海道', 43.4), 'tohoku': ('東北', 38.3), 'kanto': ('關東', 35.9),
 'chubu': ('中部', 36.2), 'kansai': ('近畿', 34.7), 'chugoku': ('中國', 34.6),
 'shikoku': ('四國', 33.8), 'kyushu': ('九州', 32.8),
}
EXCLUDE_HW = {'footway','path','steps','cycleway','corridor','platform','elevator',
              'construction','proposed','track','service','bus_stop','trailhead','motorway','motorway_link','trunk_link','primary_link','secondary_link','tertiary_link'}
JUNK = re.compile(r'^[\d\s\.\-&/]+$|方面|出入口|^\d+階|右折|左折|止まれ|交差点\)$|^\(')
POI_KEYS = ('amenity','shop','tourism','leisure','office','healthcare','historic')
KIND_ZH = {'restaurant':'餐廳','cafe':'咖啡店','fast_food':'快餐店','bar':'酒吧','pub':'酒吧',
 'bank':'銀行','atm':'自動櫃員機','pharmacy':'藥房','hospital':'醫院','clinic':'診所','dentist':'牙科診所',
 'school':'學校','university':'大學','college':'學院','kindergarten':'幼稚園','library':'圖書館',
 'post_office':'郵局','police':'警署','fire_station':'消防局','townhall':'市政廳','place_of_worship':'宗教場所',
 'fuel':'加油站','parking':'停車場','bus_stop':'巴士站','convenience':'便利店','supermarket':'超級市場',
 'department_store':'百貨公司','clothes':'服裝店','electronics':'電器店','books':'書店','bakery':'麵包店',
 'hotel':'酒店','museum':'博物館','park':'公園','garden':'花園','attraction':'景點','building':'建築物',
 'company':'公司','government':'政府機構','doctors':'診所','veterinary':'獸醫診所','marketplace':'市場',
 'theatre':'劇院','cinema':'戲院','sports_centre':'體育中心','stadium':'體育場','shrine':'神社','temple':'寺院'}

WORDS = {'通り':'通','どおり':'通','とおり':'通','の':'之','ヶ':'之','ケ':'之','が':'之',
 'さくら':'櫻','つつじ':'杜鵑','いちょう':'銀杏','けやき':'櫸','もみじ':'紅葉','かえで':'楓',
 'あじさい':'繡球','ひまわり':'向日葵','すずらん':'鈴蘭','ばら':'薔薇','うめ':'梅','まつ':'松',
 'たけ':'竹','ふじ':'藤','ゆり':'百合','あやめ':'菖蒲','きく':'菊','はな':'花','みどり':'綠',
 'ひかり':'光','あさひ':'朝日','ゆうひ':'夕日','ほし':'星','つき':'月','そら':'空','うみ':'海',
 'かわ':'川','はし':'橋','やま':'山','もり':'森','はやし':'林','いけ':'池','いずみ':'泉',
 'にし':'西','ひがし':'東','みなみ':'南','きた':'北','ちゅうおう':'中央','しん':'新',
 'おお':'大','こ':'小','たか':'高','ひろ':'廣','なが':'長','ふる':'古','あか':'赤','あお':'青',
 'しろ':'白','くろ':'黑','きん':'金','ぎん':'銀','どう':'道','まち':'町','むら':'村','さか':'坡',
 'だい':'台','がおか':'丘','おか':'丘','はら':'原','のう':'農','こう':'港','えき':'站',
 'じんじゃ':'神社','てら':'寺','がっこう':'學校','びょういん':'醫院','こうえん':'公園',
 'しょうてんがい':'商店街','アーケード':'拱廊','ロード':'路','ストリート':'街','アベニュー':'大道',
 'ブリッジ':'橋','パーク':'公園','ヒルズ':'山莊','タワー':'塔','プラザ':'廣場','センター':'中心'}
SYL = dict(zip('あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわをん',
               '阿伊宇江尾加木久介古佐志須世曾太千津天都奈尼奴根之波比布部保真美武芽毛也由與良里留禮路和遠恩'))
SYL.update({'が':'賀','ぎ':'義','ぐ':'具','げ':'藝','ご':'吾','ざ':'座','じ':'治','ず':'豆','ぜ':'是','ぞ':'造',
 'だ':'田','ぢ':'地','づ':'都','で':'出','ど':'度','ば':'馬','び':'備','ぶ':'部','べ':'邊','ぼ':'保',
 'ぱ':'巴','ぴ':'皮','ぷ':'普','ぺ':'平','ぽ':'波','ぁ':'阿','ぃ':'伊','ぅ':'宇','ぇ':'江','ぉ':'尾',
 'ゃ':'也','ゅ':'由','ょ':'與','っ':'','ー':'','ゎ':'和','ゐ':'伊','ゑ':'江'})
def kana_to_zh(s):
    out, i = [], 0
    while i < len(s):
        matched = False
        for w in sorted(WORDS, key=len, reverse=True):
            if s.startswith(w, i):
                out.append(WORDS[w]); i += len(w); matched = True; break
        if matched: continue
        ch = s[i]
        if 'ァ' <= ch <= 'ヶ': ch = chr(ord(ch) - 0x60)  # katakana->hiragana
        if ch in SYL: out.append(SYL[ch])
        elif ch == '・': pass
        else: out.append(s[i])
        i += 1
    return ''.join(out)
def zh_name(name, osm_zh=''):
    if osm_zh: return osm_zh
    z = kana_to_zh(name)
    z = z.replace('通通','通').replace('之之','之')
    return z


def process(region):
    region_zh, lat0 = REGIONS[region]
    kx = 111320 * math.cos(math.radians(lat0)); ky = 111320.0
    def xy(lat, lon): return (lon * kx, lat * ky)
    def dist(a, b):
        x1, y1 = xy(*a); x2, y2 = xy(*b); return math.hypot(x2-x1, y2-y1)
    pbf = os.path.join(CACHE, region + '-latest.osm.pbf')
    outdir = os.path.join(OUT, region); os.makedirs(outdir, exist_ok=True)
    ways, pois, stations, places = [], [], [], []
    poi_ways = []  # (name, kind, node_ids)
    class H1(osmium.SimpleHandler):
        def node(self, n):
            if 'name' not in n.tags: return
            t = dict(n.tags); name = t['name']
            lat, lon = n.location.lat, n.location.lon
            if t.get('place') in ('city','town'):
                places.append((name, t.get('name:zh',''), lat, lon))
            if t.get('railway') in ('station','halt','tram_stop') or t.get('public_transport')=='station':
                stations.append({'name':name,'name_zh':t.get('name:zh',''),'lat':lat,'lon':lon,
                                 'kind':t.get('railway') or 'station','operator':t.get('operator',''),'network':t.get('network','')})
            elif any(k in t for k in POI_KEYS):
                kind = next(t[k] for k in POI_KEYS if k in t)
                pois.append((name, KIND_ZH.get(kind, kind), lat, lon))
            elif t.get('highway')=='bus_stop' or t.get('public_transport')=='platform':
                pois.append((name, '巴士站', lat, lon))
        def way(self, w):
            if 'name' not in w.tags: return
            t = dict(w.tags); name = t['name']
            if 'highway' in t and t['highway'] not in EXCLUDE_HW and not JUNK.search(name):
                ids = [nd.ref for nd in w.nodes]
                if len(ids) >= 2:
                    ways.append({'name':name,'name_zh':t.get('name:zh',''),'node_ids':ids})
            elif any(k in t for k in POI_KEYS+('building',)):
                kind = next((t[k] for k in POI_KEYS if k in t), 'building')
                poi_ways.append((name, KIND_ZH.get(kind, kind), [nd.ref for nd in w.nodes]))
    print(region, 'parse pass1...', flush=True)
    H1().apply_file(pbf)
    needed = set()
    for w in ways: needed.update(w['node_ids'])
    for _, _, ids in poi_ways: needed.update(ids)
    print(region, f'ways={len(ways)} poi_ways={len(poi_ways)} needed_nodes={len(needed)}', flush=True)
    coords = {}
    class H2(osmium.SimpleHandler):
        def node(self, n):
            if n.id in needed: coords[n.id] = (n.location.lat, n.location.lon)
    H2().apply_file(pbf)
    print(region, f'coords={len(coords)}', flush=True)
    ways = [w for w in ways if all(i in coords for i in w['node_ids'])]
    for w in ways: w['pts'] = [coords[i] for i in w['node_ids']]
    for name, kind, ids in poi_ways:
        pts = [coords[i] for i in ids if i in coords]
        if pts:
            pois.append((name, kind, sum(p[0] for p in pts)/len(pts), sum(p[1] for p in pts)/len(pts)))
    del poi_ways, coords, needed
    print(region, f'ways={len(ways)} pois={len(pois)} stations={len(stations)} places={len(places)}', flush=True)

    by_name = collections.defaultdict(list)
    for w in ways: by_name[w['name']].append(w)
    components = []
    for name, ws in by_name.items():
        parent = list(range(len(ws)))
        def find(a):
            while parent[a] != a: parent[a] = parent[parent[a]]; a = parent[a]
            return a
        node_first = {}
        for i, w in enumerate(ws):
            for nid in w['node_ids']:
                if nid in node_first:
                    a, b = find(i), find(node_first[nid])
                    if a != b: parent[a] = b
                else: node_first[nid] = i
        groups = collections.defaultdict(list)
        for i, w in enumerate(ws): groups[find(i)].append(w)
        for g in groups.values():
            components.append({'name':name,'name_zh':next((w['name_zh'] for w in g if w['name_zh']),''),'ways':g})
    del by_name
    node_comps = collections.defaultdict(set)
    for ci, c in enumerate(components):
        for w in c['ways']:
            for nid in set(w['node_ids']): node_comps[nid].add(ci)
    print(region, f'components={len(components)}', flush=True)

    def spine(c):
        adj = {}; coord = {}
        for w in c['ways']:
            for (a, na), (b, nb) in zip(zip(w['pts'], w['node_ids']), zip(w['pts'][1:], w['node_ids'][1:])):
                coord[na] = a; coord[nb] = b
                d = dist(a, b)
                if d == 0: continue
                adj.setdefault(na, []).append((nb, d)); adj.setdefault(nb, []).append((na, d))
        if not adj: return [], []
        def dijkstra(src):
            D = {src:0.0}; prev = {}; pq = [(0.0, src)]
            while pq:
                d, u = heapq.heappop(pq)
                if d > D.get(u, 1e18): continue
                for v, wgt in adj.get(u, []):
                    nd = d + wgt
                    if nd < D.get(v, 1e18): D[v] = nd; prev[v] = u; heapq.heappush(pq, (nd, v))
            far = max(D, key=D.get); return far, D, prev
        a, _, _ = dijkstra(next(iter(adj)))
        b, D, prev = dijkstra(a)
        path = [b]
        while path[-1] != a: path.append(prev[path[-1]])
        path.reverse()
        return path, [coord[n] for n in path]

    # 最近城市／町（grid 0.2 度，逐圈擴大）
    place_grid = collections.defaultdict(list)
    for p in places: place_grid[(int(p[2]//0.2), int(p[3]//0.2))].append(p)
    def nearest_place(lat, lon):
        ci, cj = int(lat//0.2), int(lon//0.2); best = None
        for ring in range(0, 4):
            for di in range(-ring, ring+1):
                for dj in range(-ring, ring+1):
                    if max(abs(di), abs(dj)) != ring: continue
                    for p in place_grid.get((ci+di, cj+dj), []):
                        d = dist((lat, lon), (p[2], p[3]))
                        if best is None or d < best[0]: best = (d, p)
            if best and best[0] < ring * 0.2 * 90000: break
        return best[1] if best else None

    streets = []
    for ci, c in enumerate(components):
        nodes, pts = spine(c)
        if len(pts) < 2: continue
        cum = [0.0]
        for a, b in zip(pts, pts[1:]): cum.append(cum[-1] + dist(a, b))
        length = cum[-1]
        if length < 20: continue
        slug = 'jp-' + hashlib.md5((region + str(ci) + c['name'] + str(round(pts[0][0],4)) + str(round(pts[0][1],4))).encode()).hexdigest()[:10] + '.html'
        junc = {}
        for nid, along in zip(nodes, cum):
            for oc in node_comps.get(nid, ()):
                if oc != ci: junc.setdefault(round(along), set()).add(oc)
        lat = sum(p[0] for p in pts)/len(pts); lon = sum(p[1] for p in pts)/len(pts)
        place = nearest_place(lat, lon)
        city = place[0] if place else region_zh
        city_zh = zh_name(place[0], place[1]) if place else region_zh
        streets.append({'ci':ci,'slug':slug,'name':c['name'],'name_zh':zh_name(c['name'], c['name_zh']),
                        'pts':pts,'cum':cum,'length':length,'junc':junc,'lat':lat,'lon':lon,
                        'city':city,'city_zh':city_zh,'area':city_zh + '（' + region_zh + '）'})
    del components, node_comps, ways
    slug_of_ci = {s['ci']: s['slug'] for s in streets}
    name_of_ci = {s['ci']: s['name'] for s in streets}
    print(region, f'streets={len(streets)}', flush=True)

    CELL = 100.0
    grid = collections.defaultdict(list)
    for si, s in enumerate(streets):
        for i, ((lat, lon), along) in enumerate(zip(s['pts'], s['cum'])):
            x, y = xy(lat, lon)
            grid[(int(x//CELL), int(y//CELL))].append((si, along, lat, lon, i))
    def nearest(lat, lon, maxd=60):
        x, y = xy(lat, lon); best = None
        for dx in (-1,0,1):
            for dy in (-1,0,1):
                for si, along, plat, plon, i in grid.get((int(x//CELL)+dx, int(y//CELL)+dy), []):
                    d = dist((lat,lon),(plat,plon))
                    if d <= maxd and (best is None or d < best[0]):
                        s = streets[si]
                        a = s['pts'][max(0,i-1)]; b = s['pts'][min(len(s['pts'])-1,i+1)]
                        ax, ay = xy(*a); bx, by = xy(*b)
                        cross = (bx-ax)*(y-ay) - (by-ay)*(x-ax)
                        best = (d, si, along, 'left' if cross > 0 else 'right')
        return best

    items = collections.defaultdict(list); assigned = 0; seen = set()
    for name, kind, lat, lon in pois:
        key = (name, round(lat,4), round(lon,4))
        if key in seen: continue
        seen.add(key)
        r = nearest(lat, lon)
        if r:
            d, si, along, side = r
            items[si].append((along, side, f"{name}（{kind}）")); assigned += 1
    del pois
    print(region, f'poi assigned={assigned}/{len(seen)}', flush=True)

    DIRS = ['由南至北','由西南至東北','由西至東','由西北至東南','由北至南','由東北至西南','由東至西','由東南至西北']
    def direction(s):
        a, b = s['pts'][0], s['pts'][-1]
        ax, ay = xy(*a); bx, by = xy(*b)
        if abs(bx-ax) >= abs(by-ay):
            if bx < ax: ax, ay, bx, by = bx, by, ax, ay
        elif by < ay: ax, ay, bx, by = bx, by, ax, ay
        ang = math.degrees(math.atan2(by-ay, bx-ax))
        return DIRS[int(round((90-ang)/45)) % 8]

    lats = [s['lat'] for s in streets]; lons = [s['lon'] for s in streets]
    lat_min, lat_max, lon_min, lon_max = min(lats), max(lats), min(lons), max(lons)
    def shard_id(s):
        r = min(3, int((s['lat']-lat_min)/max(1e-9,(lat_max-lat_min))*4))
        c = min(3, int((s['lon']-lon_min)/max(1e-9,(lon_max-lon_min))*4))
        return r*4+c
    shards = collections.defaultdict(list); entries = []
    total_items = total_junc = 0
    for si, s in enumerate(streets):
        bounds = sorted(a for a in s['junc'] if 0 < a < s['length']-1)
        bb = []
        for a in bounds:
            if not bb or a - bb[-1] > 5: bb.append(a)
        edges = [0] + bb + [round(s['length'])]
        segs = []; its = sorted(items.get(si, []))
        for k in range(len(edges)-1):
            lo, hi = edges[k], edges[k+1]
            left = [[int(round(a)), t] for a, side, t in its if (lo <= a < hi or (k==len(edges)-2 and a==hi)) and side=='left']
            right = [[int(round(a)), t] for a, side, t in its if (lo <= a < hi or (k==len(edges)-2 and a==hi)) and side=='right']
            nxt_slug, nxt_name, sign = '', '', -1
            others = s['junc'].get(hi)
            if hi < round(s['length']) and others:
                oc = next((o for o in others if o in slug_of_ci), None)
                if oc is not None: nxt_slug, nxt_name, sign = slug_of_ci[oc], name_of_ci[oc], 0
            segs.append([f"{lo}–{hi}", nxt_slug, nxt_name, hi if nxt_slug else -1, left, right, sign])
            total_items += len(left)+len(right)
        total_junc += len(bb)
        summary = f"全長約 {int(round(s['length']))} 米，沿街項目 {len(its)} 個，路口 {len(bb)} 個。"
        sid = shard_id(s)
        shards[sid].append([s['slug'], s['name'], summary, segs, s['name_zh'], direction(s), int(round(s['length']))])
        entries.append([s['name'], s['slug'], s['area'], s['name_zh'], f'jp-{region}-{sid}.json.gz', s['city_zh']])
    shard_files = []
    for sid in sorted(shards):
        fn = f'jp-{region}-{sid}.json.gz'
        with gzip.open(os.path.join(outdir, fn), 'wt', encoding='utf-8') as f:
            json.dump(shards[sid], f, ensure_ascii=False, separators=(',',':'))
        shard_files.append(fn)
    rail = []; seen_st = set()
    for st in stations:
        key = (st['name'], round(st['lat'],3), round(st['lon'],3))
        if key in seen_st: continue
        seen_st.add(key)
        r = nearest(st['lat'], st['lon'], maxd=300)
        entry = dict(st); entry['name_zh'] = zh_name(st['name'], st['name_zh'])
        place = nearest_place(st['lat'], st['lon'])
        entry['city_zh'] = zh_name(place[0], place[1]) if place else region_zh
        entry['area'] = entry['city_zh'] + '（' + region_zh + '）'
        if r:
            d, si, along, side = r
            entry['street'] = {'slug':streets[si]['slug'],'name':streets[si]['name'],
                               'along_m':int(round(along)),'side':side,'dist_m':int(round(d))}
        rail.append(entry)
    trans = {}
    for s in streets: trans[s['name']] = s['name_zh']
    with open(os.path.join(outdir,'index.json'),'w',encoding='utf-8') as f:
        json.dump({'region':region,'region_zh':region_zh,'entries':entries,'shard_files':shard_files}, f, ensure_ascii=False)
    with open(os.path.join(outdir,'rail.json'),'w',encoding='utf-8') as f:
        json.dump(rail, f, ensure_ascii=False)
    with open(os.path.join(outdir,'street-names-zh.json'),'w',encoding='utf-8') as f:
        json.dump(trans, f, ensure_ascii=False, sort_keys=True)
    manifest = {'region':region,'region_zh':region_zh,'streets':len(streets),'items':total_items,
                'junctions':total_junc,'stations':len(rail),'places':len(places),
                'unique_street_names':len(trans),'shard_files':shard_files,
                'bytes':sum(os.path.getsize(os.path.join(outdir,f)) for f in shard_files)}
    with open(os.path.join(outdir,'manifest.json'),'w',encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    print(json.dumps(manifest, ensure_ascii=False), flush=True)
    return manifest

def merge():
    os.makedirs(OUT, exist_ok=True)
    all_entries, shard_files, rail, trans, manifests = [], [], [], {}, []
    for region in REGIONS:
        d = os.path.join(OUT, region)
        idx = json.load(open(os.path.join(d,'index.json'),encoding='utf-8'))
        all_entries += idx['entries']; shard_files += idx['shard_files']
        rail += json.load(open(os.path.join(d,'rail.json'),encoding='utf-8'))
        trans.update(json.load(open(os.path.join(d,'street-names-zh.json'),encoding='utf-8')))
        manifests.append(json.load(open(os.path.join(d,'manifest.json'),encoding='utf-8')))
    # 街道少過 10 條嘅城市併入地區「其他城市」，避免瀏覽清單過長；城市名仍保留喺條目
    counts = collections.Counter(e[2] for e in all_entries)
    region_of_area = {}
    for e in all_entries: region_of_area[e[2]] = e[2].split('（')[-1].rstrip('）')
    for e in all_entries:
        if counts[e[2]] < 10: e[2] = region_of_area[e[2]] + '其他城市'
    area_counts = collections.Counter(e[2] for e in all_entries)
    region_order = {v[0]: i for i, v in enumerate(REGIONS.values())}
    def area_key(a):
        reg = a.split('（')[-1].rstrip('）') if '（' in a else a.replace('其他城市','')
        return (region_order.get(reg, 99), -area_counts[a], a)
    areas = sorted(area_counts, key=area_key)
    area_idx = {a:i for i,a in enumerate(areas)}
    shard_idx = {f:i for i,f in enumerate(shard_files)}
    # 同名同起點嘅街道 slug 會重複，逐個改名並同步分片行，避免互相覆蓋
    shard_rows = {}
    for region in REGIONS:
        d = os.path.join(OUT, region)
        for fn in os.listdir(d):
            if fn.startswith('jp-') and fn.endswith('.json.gz'):
                with gzip.open(os.path.join(d, fn), 'rt', encoding='utf-8') as f:
                    shard_rows[fn] = json.load(f)
    seen_slug = {}; renamed = 0
    for e in all_entries:
        slug = e[1]
        if slug not in seen_slug:
            seen_slug[slug] = 1; continue
        seen_slug[slug] += 1
        new_slug = slug[:-5] + '-' + str(seen_slug[slug]) + '.html'
        for row in shard_rows.get(e[4], []):
            if row[0] == slug and row[1] == e[0]:
                row[0] = new_slug; break
        e[1] = new_slug; renamed += 1
    for fn, rows in shard_rows.items():
        with gzip.open(os.path.join(OUT, fn), 'wt', encoding='utf-8') as f:
            json.dump(rows, f, ensure_ascii=False, separators=(',',':'))
    print('renamed duplicate slugs:', renamed)
    streets = [[e[0], e[1], area_idx[e[2]], e[3], shard_idx[e[4]], e[5]] for e in all_entries]
    with gzip.open(os.path.join(OUT,'jp-index.json.gz'),'wt',encoding='utf-8') as f:
        json.dump({'areas':areas,'streets':streets,'shardFiles':shard_files}, f, ensure_ascii=False, separators=(',',':'))
    with gzip.open(os.path.join(OUT,'jp-rail.json.gz'),'wt',encoding='utf-8') as f:
        json.dump(rail, f, ensure_ascii=False, separators=(',',':'))
    with gzip.open(os.path.join(OUT,'street-names-zh.json.gz'),'wt',encoding='utf-8') as f:
        json.dump(trans, f, ensure_ascii=False, separators=(',',':'))
    manifest = {'source':'OpenStreetMap (Geofabrik Japan subregion extracts), ODbL',
                'generated':time.strftime('%Y-%m-%d'),'regions':manifests,'areas':len(areas),
                'streets':len(streets),'stations':len(rail),'unique_street_names':len(trans),
                'items':sum(m['items'] for m in manifests),'junctions':sum(m['junctions'] for m in manifests),
                'shard_files':shard_files,
                'shard_bytes':sum(m['bytes'] for m in manifests)}
    with open(os.path.join(OUT,'manifest.json'),'w',encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    print(json.dumps({k:v for k,v in manifest.items() if k not in ('regions','shard_files')}, ensure_ascii=False, indent=1))

if __name__ == '__main__':
    args = sys.argv[1:]
    if args == ['--merge']: merge()
    else:
        for r in args: process(r)
