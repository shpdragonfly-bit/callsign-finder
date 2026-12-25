"""AeroDataBox: 해외 공항 게이트가 나오는지 시험 (호출 1번 = 2 units, 최대 6번).
① 인천 출도착 조회(앱이 이미 쓰는 것)에 상대 공항 게이트가 함께 오는지 ② 주요 공항 출도착 목록에 게이트가 있는지.
저장하는 것은 개수뿐 (편명·시각·게이트 값 등 AeroDataBox 자료는 저장하지 않음 · 이용 조건)."""
import collections, datetime as dt, json, os, time, urllib.parse, urllib.request
KEY, HOST = os.environ.get("ADB_KEY", ""), os.environ.get("ADB_HOST") or "aerodatabox.p.rapidapi.com"
UTC = lambda: dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
LEFT = {}


def get(ap, off, back):
    a = UTC() + dt.timedelta(hours=off - back); b = a + dt.timedelta(hours=11, minutes=59)
    url = "https://%s/flights/airports/iata/%s/%s/%s?%s" % (HOST, ap, a.strftime("%Y-%m-%dT%H:%M"), b.strftime("%Y-%m-%dT%H:%M"), urllib.parse.urlencode({
        "withLeg": "true", "direction": "Both", "withCancelled": "true", "withCodeshared": "false",
        "withCargo": "true", "withPrivate": "false", "withLocation": "false"}))
    h = {"Accept": "application/json", "User-Agent": "callsign-finder/1.0", "X-RapidAPI-Key": KEY, "X-RapidAPI-Host": HOST}
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=60) as r:
        LEFT.update({k.lower(): v for k, v in r.headers.items() if "units-remaining" in k.lower()})
        return json.loads(r.read().decode("utf-8") or "{}")


iske = lambda f: (f.get("airline") or {}).get("iata") == "KE" or str(f.get("number", "")).startswith("KE")
out = {}
try:
    d = get("ICN", 9, 12); C = collections.defaultdict(lambda: [0, 0, 0, 0]); io = {}
    for kind, there in (("departures", "arrival"), ("arrivals", "departure")):
        L = d.get(kind) or []
        io[kind] = {"편수": len(L), "상대공항 gate": sum(1 for f in L if (f.get(there) or {}).get("gate")), "KE": sum(map(iske, L)),
                    "KE 상대공항 gate": sum(1 for f in L if iske(f) and (f.get(there) or {}).get("gate")),
                    "상대공항 필드": sorted({k for f in L for k in (f.get(there) or {})})}
        for f in L:
            t = f.get(there) or {}; c = C[(t.get("airport") or {}).get("iata") or "?"]; j = 0 if kind == "departures" else 2
            c[j] += 1; c[j + 1] += bool(t.get("gate"))
    out["ICN조회"] = {"합계": io, "공항별[도착편수,도착gate,출발편수,출발gate]": {k: v for k, v in sorted(C.items()) if v[1] or v[3]}, "gate 없는 공항": sorted(k for k, v in C.items() if not (v[1] or v[3]))}
except Exception as e:
    out["ICN조회"] = {"error": type(e).__name__ + " " + str(getattr(e, "code", ""))}
for ap, off in {"NRT": 9, "LAX": -8, "JFK": -5, "CDG": 1, "SIN": 8}.items():
    if LEFT and min(int(v) for v in LEFT.values()) < 60:
        out[ap] = "건너뜀(남은 사용량 적음)"; continue
    time.sleep(1.5)
    try:
        d = get(ap, off, 6)
    except Exception as e:
        out[ap] = {"error": type(e).__name__ + " " + str(getattr(e, "code", ""))}; continue
    st = {}
    for kind, side in (("departures", "departure"), ("arrivals", "arrival")):
        L = d.get(kind) or []; g = lambda X: sum(1 for f in X if (f.get(side) or {}).get("gate")); ke = [f for f in L if iske(f)]
        st[kind] = {"편수": len(L), "gate": g(L), "KE": len(ke), "KE gate": g(ke)}
    out[ap] = st
out["남은 사용량"] = LEFT
os.makedirs("probe/adbgate", exist_ok=True)
json.dump(out, open("probe/adbgate/result2.json", "w"), ensure_ascii=False, indent=1)
print(json.dumps(out, ensure_ascii=False))
