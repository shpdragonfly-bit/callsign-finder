"""오픈스트리트맵(Overpass): PANC·VVNB 의 aeroway=parking_position(스탠드) 개수와 번호 있는 개수 → probe/stands/ (ODbL, © OpenStreetMap contributors)"""
import json, os, urllib.parse, urllib.request
os.makedirs("probe/stands", exist_ok=True)
APS = {"PANC": (61.1744, -149.9964), "VVNB": (21.2212, 105.807)}
out = {}
for ap, (la, lo) in APS.items():
    q = '[out:json][timeout:60];(node["aeroway"="parking_position"](around:5000,%s,%s);way["aeroway"="parking_position"](around:5000,%s,%s););out center tags;' % (la, lo, la, lo)
    req = urllib.request.Request("https://overpass-api.de/api/interpreter", data=urllib.parse.urlencode({"data": q}).encode(), headers={"User-Agent": "callsign-finder/1.0 (github.com/shpdragonfly-bit/callsign-finder)"})
    try:
        d = json.loads(urllib.request.urlopen(req, timeout=90).read().decode())
    except Exception as e:
        out[ap] = {"error": str(e)}; continue
    els = d.get("elements", [])
    pts = []
    for e in els:
        c = e.get("center") or {"lat": e.get("lat"), "lon": e.get("lon")}
        t = e.get("tags", {})
        pts.append({"ref": t.get("ref") or t.get("name") or "", "lat": round(c["lat"], 6), "lon": round(c["lon"], 6)})
    out[ap] = {"stands": len(pts), "with_ref": sum(1 for p in pts if p["ref"]), "sample": [p["ref"] for p in pts if p["ref"]][:40]}
    json.dump(pts, open("probe/stands/%s.json" % ap, "w"), ensure_ascii=False)
json.dump(out, open("probe/stands/summary.json", "w"), ensure_ascii=False, indent=1)
print(json.dumps(out, ensure_ascii=False, indent=1))
