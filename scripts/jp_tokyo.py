#!/usr/bin/env python3
"""東京 StreetBrowser 數據：OSM 有名道路 + POI + 車站 -> output/jp-tokyo/ 分片。
格式鏡像香港 district 分片：[slug, name, summary, segments, name_zh, direction, length_m]
segments: [[range, next_slug, next_name, next_along, left[[dist,text]], right[[dist,text]], sign], ...]
來源 OSM (BBBike Tokyo extract), ODbL。"""
import collections, gzip, hashlib, heapq, json, math, os, re, sys, time
import osmium

HERE = os.path.dirname(os.path.abspath(__file__))
PBF = os.path.join(HERE, 'cache', 'tokyo-bbbike.osm.pbf')
OUT = os.path.join(HERE, 'output', 'jp-tokyo')
os.makedirs(OUT, exist_ok=True)
LAT0 = 35.68
KX = 111320 * math.cos(math.radians(LAT0)); KY = 111320.0
def xy(lat, lon): return (lon * KX, lat * KY)
def dist(a, b):
    x1, y1 = xy(*a); x2, y2 = xy(*b); return math.hypot(x2-x1, y2-y1)

EXCLUDE_HW = {'footway','path','steps','cycleway','corridor','platform','elevator',
              'construction','proposed','track','service','bus_stop','trailhead','motorway','motorway_link','trunk_link','primary_link','secondary_link','tertiary_link'}
JUNK = re.compile(r'^[\d\s\.\-&/]+$|方面|出入口|^\d+階|右折|左折|止まれ|交差点\)$|^\(')
POI_KEYS = ('amenity','shop','tourism','leisure','office','healthcare','historic')

ways, pois, stations = [], [], []
class H(osmium.SimpleHandler):
    def node(self, n):
        t = dict(n.tags); name = t.get('name','')
        if not name: return
        if t.get('railway') in ('station','halt','tram_stop') or t.get('public_transport')=='station':
            stations.append({'name':name,'name_zh':t.get('name:zh',''),'lat':n.location.lat,'lon':n.location.lon,
                             'kind':t.get('railway') or 'station','operator':t.get('operator',''),'network':t.get('network','')})
        elif any(k in t for k in POI_KEYS):
            kind = next(t[k] for k in POI_KEYS if k in t)
            pois.append({'name':name,'kind':kind,'lat':n.location.lat,'lon':n.location.lon})
        elif t.get('highway')=='bus_stop' or t.get('public_transport')=='platform':
            pois.append({'name':name,'kind':'bus_stop','lat':n.location.lat,'lon':n.location.lon})
    def way(self, w):
        t = dict(w.tags); name = t.get('name','')
        if 'highway' in t and name and t['highway'] not in EXCLUDE_HW and not JUNK.search(name):
            try: pts = [(nd.location.lat, nd.location.lon) for nd in w.nodes]
            except Exception: return
            if len(pts) >= 2:
                ways.append({'name':name,'name_zh':t.get('name:zh',''),'pts':pts,
                             'node_ids':[nd.ref for nd in w.nodes],'highway':t['highway']})
        elif name and any(k in t for k in POI_KEYS+('building',)):
            try: pts = [(nd.location.lat, nd.location.lon) for nd in w.nodes]
            except Exception: return
            if pts:
                kind = next((t[k] for k in POI_KEYS if k in t), 'building')
                pois.append({'name':name,'kind':kind,
                             'lat':sum(p[0] for p in pts)/len(pts),'lon':sum(p[1] for p in pts)/len(pts)})
print('parse...', flush=True)
H().apply_file(PBF, locations=True)
print(f'ways={len(ways)} pois={len(pois)} stations={len(stations)}', flush=True)

# ---- 中文譯名：漢字保留，假名翻譯/音譯 ----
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

# ---- 同名連通分量 ----
by_name = collections.defaultdict(list)
for w in ways: by_name[w['name']].append(w)
node_to_ways = collections.defaultdict(list)
for i, w in enumerate(ways):
    for nid in set(w['node_ids']): node_to_ways[nid].append(i)

components = []  # {name, name_zh, way_idx[]}
for name, ws in by_name.items():
    idx = [ways.index(w) for w in ws] if False else None
    # union-find by shared nodes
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
print(f'components={len(components)} unique_names={len(by_name)}', flush=True)

# node -> component ids (junction resolution)
node_comps = collections.defaultdict(set)
for ci, c in enumerate(components):
    for w in c['ways']:
        for nid in set(w['node_ids']): node_comps[nid].add(ci)

def spine(c):
    adj = {}
    for w in c['ways']:
        for (a, na), (b, nb) in zip(zip(w['pts'], w['node_ids']), zip(w['pts'][1:], w['node_ids'][1:])):
            d = dist(a, b)
            if d == 0: continue
            adj.setdefault(na, []).append((nb, d, b)); adj.setdefault(nb, []).append((na, d, a))
    if not adj: return [], []
    def dijkstra(src):
        D = {src:0.0}; prev = {}; pq = [(0.0, src)]
        while pq:
            d, u = heapq.heappop(pq)
            if d > D.get(u, 1e18): continue
            for v, wgt, _ in adj.get(u, []):
                nd = d + wgt
                if nd < D.get(v, 1e18): D[v] = nd; prev[v] = u; heapq.heappush(pq, (nd, v))
        far = max(D, key=D.get); return far, D, prev
    a, _, _ = dijkstra(next(iter(adj)))
    b, D, prev = dijkstra(a)
    path = [b]
    while path[-1] != a: path.append(prev[path[-1]])
    path.reverse()
    coord = {}
    for w in c['ways']:
        for p, nid in zip(w['pts'], w['node_ids']): coord[nid] = p
    return path, [coord[n] for n in path]

streets = []
for ci, c in enumerate(components):
    nodes, pts = spine(c)
    if len(pts) < 2: continue
    cum = [0.0]
    for a, b in zip(pts, pts[1:]): cum.append(cum[-1] + dist(a, b))
    length = cum[-1]
    if length < 20: continue
    slug = 'jp-' + hashlib.md5((c['name'] + str(round(pts[0][0],4)) + str(round(pts[0][1],4))).encode()).hexdigest()[:10] + '.html'
    # junctions: spine nodes belonging to other components
    junc = {}
    for nid, along in zip(nodes, cum):
        for oc in node_comps.get(nid, ()):
            if oc != ci:
                junc.setdefault(round(along), set()).add(oc)
    streets.append({'ci':ci,'slug':slug,'name':c['name'],'name_zh':zh_name(c['name'], c['name_zh']),
                    'pts':pts,'cum':cum,'length':length,'junc':junc,
                    'lat':sum(p[0] for p in pts)/len(pts),'lon':sum(p[1] for p in pts)/len(pts)})
slug_of_ci = {s['ci']: s['slug'] for s in streets}
name_of_ci = {s['ci']: s['name'] for s in streets}
print(f'streets={len(streets)}', flush=True)

# ---- POI 投影（grid index over spine points）----
CELL = 100.0
grid = collections.defaultdict(list)
for si, s in enumerate(streets):
    for (lat, lon), along in zip(s['pts'], s['cum']):
        x, y = xy(lat, lon)
        grid[(int(x//CELL), int(y//CELL))].append((si, along, lat, lon))
def nearest(lat, lon, maxd=60):
    x, y = xy(lat, lon); best = None
    for dx in (-1,0,1):
        for dy in (-1,0,1):
            for si, along, plat, plon in grid.get((int(x//CELL)+dx, int(y//CELL)+dy), []):
                d = dist((lat,lon),(plat,plon))
                if d <= maxd and (best is None or d < best[0]):
                    # side: cross product with local direction approx via spine neighbours
                    s = streets[si]
                    i = min(range(len(s['cum'])), key=lambda k: abs(s['cum'][k]-along))
                    a = s['pts'][max(0,i-1)]; b = s['pts'][min(len(s['pts'])-1,i+1)]
                    ax, ay = xy(*a); bx, by = xy(*b)
                    cross = (bx-ax)*(y-ay) - (by-ay)*(x-ax)
                    best = (d, si, along, 'left' if cross > 0 else 'right')
    return best

items = collections.defaultdict(list)  # si -> [(along, side, text)]
assigned = 0
seen = set()
for p in pois:
    key = (p['name'], round(p['lat'],4), round(p['lon'],4))
    if key in seen: continue
    seen.add(key)
    r = nearest(p['lat'], p['lon'])
    if r:
        d, si, along, side = r
        items[si].append((along, side, f"{p['name']}（{p['kind']}）")); assigned += 1
print(f'poi assigned={assigned}/{len(seen)}', flush=True)

DIRS = ['由南至北','由西南至東北','由西至東','由西北至東南','由北至南','由東北至西南','由東至西','由東南至西北']
def direction(s):
    a, b = s['pts'][0], s['pts'][-1]
    ax, ay = xy(*a); bx, by = xy(*b)
    # orient south/west start like HK
    if abs(bx-ax) >= abs(by-ay):
        if bx < ax: ax, ay, bx, by = bx, by, ax, ay
    elif by < ay: ax, ay, bx, by = bx, by, ax, ay
    ang = math.degrees(math.atan2(by-ay, bx-ax))  # 0=E,90=N
    idx = int(round((90-ang)/45)) % 8
    return DIRS[idx]

# ---- 分片：3x3 grid over Tokyo bbox ----
lats = [s['lat'] for s in streets]; lons = [s['lon'] for s in streets]
lat_min, lat_max, lon_min, lon_max = min(lats), max(lats), min(lons), max(lons)
def shard_id(s):
    r = min(2, int((s['lat']-lat_min)/max(1e-9,(lat_max-lat_min))*3))
    c = min(2, int((s['lon']-lon_min)/max(1e-9,(lon_max-lon_min))*3))
    return r*3+c

shards = collections.defaultdict(list)
total_items = total_junc = 0
for si, s in enumerate(streets):
    bounds = sorted(a for a in s['junc'] if 0 < a < s['length']-1)
    # dedupe bounds within 5m
    bb = []
    for a in bounds:
        if not bb or a - bb[-1] > 5: bb.append(a)
    edges = [0] + bb + [round(s['length'])]
    segs = []
    its = sorted(items.get(si, []))
    for k in range(len(edges)-1):
        lo, hi = edges[k], edges[k+1]
        left = [[int(round(a)), t] for a, side, t in its if lo <= a < hi or (k==len(edges)-2 and a==hi) if side=='left']
        right = [[int(round(a)), t] for a, side, t in its if lo <= a < hi or (k==len(edges)-2 and a==hi) if side=='right']
        # next junction at hi
        nxt_slug, nxt_name, sign = '', '', -1
        others = s['junc'].get(hi) or s['junc'].get(round(s['length']))
        if hi < round(s['length']) and others:
            oc = next((o for o in others if o in slug_of_ci), None)
            if oc is not None: nxt_slug, nxt_name, sign = slug_of_ci[oc], name_of_ci[oc], 0
        segs.append([f"{lo}–{hi}", nxt_slug, nxt_name, hi if nxt_slug else -1, left, right, sign])
        total_items += len(left)+len(right)
    total_junc += len(bb)
    summary = f"全長約 {int(round(s['length']))} 米，沿街項目 {len(its)} 個，路口 {len(bb)} 個。"
    shards[shard_id(s)].append([s['slug'], s['name'], summary, segs, s['name_zh'], direction(s), int(round(s['length']))])

manifest = {'region':'jp-tokyo','source':'OpenStreetMap (BBBike Tokyo extract), ODbL',
            'generated':time.strftime('%Y-%m-%d'),'bbox':[lat_min,lon_min,lat_max,lon_max],
            'streets':len(streets),'items':total_items,'junctions':total_junc,'shards':[]}
for sid in sorted(shards):
    fn = f'tokyo-{sid}.json.gz'
    with gzip.open(os.path.join(OUT, fn), 'wt', encoding='utf-8') as f:
        json.dump(shards[sid], f, ensure_ascii=False, separators=(',',':'))
    manifest['shards'].append({'file':fn,'streets':len(shards[sid]),
                               'bytes':os.path.getsize(os.path.join(OUT, fn))})

# 車站 -> 最近街道
rail = []
seen_st = set()
for st in stations:
    key = (st['name'], round(st['lat'],3), round(st['lon'],3))
    if key in seen_st: continue
    seen_st.add(key)
    r = nearest(st['lat'], st['lon'], maxd=300)
    entry = dict(st); entry['name_zh'] = zh_name(st['name'], st['name_zh'])
    if r:
        d, si, along, side = r
        entry['street'] = {'slug':streets[si]['slug'],'name':streets[si]['name'],
                           'along_m':int(round(along)),'side':side,'dist_m':int(round(d))}
    rail.append(entry)
with gzip.open(os.path.join(OUT,'rail-tokyo.json.gz'),'wt',encoding='utf-8') as f:
    json.dump(rail, f, ensure_ascii=False, separators=(',',':'))

# 中文翻譯街道名列表
trans = {}
for s in streets: trans[s['name']] = s['name_zh']
with open(os.path.join(OUT,'street-names-zh.json'),'w',encoding='utf-8') as f:
    json.dump(trans, f, ensure_ascii=False, indent=0, sort_keys=True)
with gzip.open(os.path.join(OUT,'street-names-zh.json.gz'),'wt',encoding='utf-8') as f:
    json.dump(trans, f, ensure_ascii=False, separators=(',',':'))

manifest['stations'] = len(rail)
manifest['unique_street_names'] = len(trans)
manifest['total_bytes'] = sum(os.path.getsize(os.path.join(OUT,f)) for f in os.listdir(OUT))
with open(os.path.join(OUT,'manifest.json'),'w',encoding='utf-8') as f:
    json.dump(manifest, f, ensure_ascii=False, indent=1)
print(json.dumps(manifest, ensure_ascii=False, indent=1))
