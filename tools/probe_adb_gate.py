"""AeroDataBox: 해외 공항(HAN·ANC) 출도착 목록에 게이트·스탠드가 나오는지 시험 (공항마다 12시간 창 1번 = 2 units).
저장하는 것은 개수와 필드 유무뿐 (편명·시각 등 AeroDataBox 자료는 저장하지 않음 · 이용 조건)."""
import datetime as dt, json, os, urllib.parse, urllib.request
KEY, HOST = os.environ.get("ADB_KEY", ""), os.environ.get("ADB_HOST") or "aerodatabox.p.rapidapi.com"
APS = {"HAN": 7, "ANC": -9}
out = {}
os.makedirs("probe/adbgate", exist_ok=True)
for ap, off in APS.items():
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(hours=off)
    frm, to = (now - dt.timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M"), (now + dt.timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M")
    url = "https://%s/flights/airports/iata/%s/%s/%s?%s" % (HOST, ap, frm, to, urllib.parse.urlencode({
        "withLeg": "true", "direction": "Both", "withCancelled": "true", "withCodeshared": "false",
        "withCargo": "true", "withPrivate": "false", "withLocation": "false"}))
    h = {"Accept": "application/json", "User-Agent": "callsign-finder/1.0", "X-RapidAPI-Key": KEY, "X-RapidAPI-Host": HOST}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=60) as r:
            left = {k.lower(): v for k, v in r.headers.items() if "units-remaining" in k.lower()}
            d = json.loads(r.read().decode("utf-8") or "{}")
    except Exception as e:
        out[ap] = {"error": type(e).__name__ + " " + str(getattr(e, "code", ""))}; continue
    st = {"left": left}
    for kind, side in (("departures", "departure"), ("arrivals", "arrival")):
        L = d.get(kind) or []
        here = lambda f: f.get(side) or {}                      # 그 공항 쪽(출발편이면 departure)
        ke = [f for f in L if (f.get("airline") or {}).get("iata") == "KE" or str(f.get("number", "")).startswith("KE")]
        st[kind] = {"편수": len(L), "gate있음": sum(1 for f in L if here(f).get("gate")), "terminal있음": sum(1 for f in L if here(f).get("terminal")),
                    "화물편": sum(1 for f in L if f.get("isCargo")), "화물편gate": sum(1 for f in L if f.get("isCargo") and here(f).get("gate")),
                    "KE편": len(ke), "KE_gate": sum(1 for f in ke if here(f).get("gate")), "KE_화물": sum(1 for f in ke if f.get("isCargo")),
                    "필드": sorted({k for f in L[:50] for k in here(f).keys()})}
    out[ap] = st
json.dump(out, open("probe/adbgate/result.json", "w"), ensure_ascii=False, indent=1)
print(json.dumps(out, ensure_ascii=False, indent=1))
