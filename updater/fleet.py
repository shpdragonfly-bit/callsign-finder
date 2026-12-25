#!/usr/bin/env python3
"""
기번별 운항 기록 (앱의 항공사 전체: 대한항공 · 아시아나 · 진에어 · 제주항공 · 트리니티 · 이스타, 전 기종) → fleet 브랜치 reg/{기번}.json
  + recent.json: 최근 8일 구간(콜사인별) — adb.py --export 가 '지난 1주 운항'의 빈 이착륙 시각을 채울 때 씀

  python3 updater/fleet.py OUTDIR      10분마다(PC): 기번 목록으로 ADS-B 한 번 조회 → 구간 만들기 + 인천공항 실제 시각 합치기

출처
  - 인천 출발·도착 구간: 인천공항 공공데이터 (data/public_cache.json, update.yml 이 6시간마다 갱신) — 계획·실제(게이트) 시각
  - 그 밖의 구간(화물기 해외 간 등): adsb.lol 공개 ADS-B (키 없음 · 한도 유동 → 호출 사이 3초 이상)
    · airplanes.live 는 GitHub 실행 서버에서 403(사전 연락 필요)이라 쓰지 않음 (2026-11-02 시험)
    · 10분마다 기번 목록(약 300대)을 100대씩 묶어 조회(/v2/reg/a,b,c…) → 그 순간 날고 있는 우리 항공기만 받음
    · 기번 목록은 인천공항 자료 · ADS-B 기종 관측(observations.json)의 기번 + 실행마다 기종 1개씩 돌아가며 조회해 새 기체 추가
  - 위치 기록은 남기지 않고 구간(콜사인 · 출발/도착 공항 · 이륙/착륙 추정 시각)만 저장. 2개월(61일) 보관
상태(기번 목록 · 진행 중 구간)는 같은 브랜치의 state.json (공개 ADS-B 위치 몇 개뿐)
"""
import datetime as dt
import json
import math
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from update import normalize_callsign  # noqa: E402
import adsb_guard  # noqa: E402  (429 쉬기 · 호출 수 기록 — PC)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICN = os.environ.get("FLEET_ICN") or os.path.join(ROOT, "data", "public_cache.json")     # PC 실행 때는 main 의 최신본 경로
DATA = os.environ.get("FLEET_DATA") or os.path.join(ROOT, "web", "data.json")
TYPES = ["B772", "B773", "B77W", "B77L", "B744", "B748", "B788", "B789", "B78X", "A359", "A35K",
         "A321", "A21N", "A320", "A20N", "A332", "A333", "A339", "A388", "B737", "B738", "B739", "B38M", "BCS3"]
OBS = os.environ.get("FLEET_OBS") or os.path.join(ROOT, "data", "observations.json")
try:
    AL = tuple(a["icao"] for a in json.load(open(os.path.join(ROOT, "config", "airlines.json"), encoding="utf-8"))["airlines"] if a.get("enabled", True))
except Exception:
    AL = ("KAL", "AAR", "JNA", "JJA", "TWB", "ESR")
RECENT_D = 8
KEEP_DAYS = 61
GAP_H = 16                      # 같은 콜사인이 이 시간 안에 다시 보이면 같은 구간 (대양 위 수신 공백)
LAND_MIN = 40                   # 낮은 고도에서 마지막으로 본 뒤 이만큼 안 보이면 착륙으로 봄
LOW_FT = 8000                   # 이보다 낮으면 공항 근처(이륙 직후 · 착륙 직전)로 봄
UA = "callsign-finder/1.0 (personal, non-commercial; github.com/shpdragonfly-bit/callsign-finder)"
NOW = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
K = lambda d: d.strftime("%Y%m%d%H%M")
P = lambda s: dt.datetime.strptime(s, "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc)
LOG = []


def log(m):
    print(m); LOG.append(m)


def get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def load(p, d):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return d


def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def alt_of(ac):
    """고도(ft). 모르면 None — 0 으로 보면 순항 중인데 '낮은 고도'로 잘못 보고 구간을 끊음"""
    a = ac.get("alt_baro")
    if a == "ground":
        return 0
    if isinstance(a, (int, float)):
        return a
    g = ac.get("alt_geom")
    return g if isinstance(g, (int, float)) else None


# ---------- 공항 · 노선 ----------
D = load(DATA, {})
APS = {k: (v[4], v[5], v[0]) for k, v in (D.get("airports") or {}).items() if isinstance(v, list) and len(v) > 5 and v[4] is not None}
ROUTES = {k: f.get("r") or [] for k, f in (D.get("flights") or {}).items() if isinstance(f, dict)}


def near_ap(pos, cands=None, lim=60):
    best = None
    for c in (cands or APS):
        if c in APS:
            d = km(pos, APS[c][:2])
            if best is None or d < best[0]:
                best = (d, c)
    return best[1] if best and (cands or best[0] <= lim) else None


def iata(icao):
    return (APS.get(icao) or (0, 0, ""))[2] or icao or "?"


# ---------- 기번 목록 ----------
def seed_from_icn(st):
    icn = load(ICN, {}).get("icn") or {}
    n = 0
    for cs, rows in icn.items():
        if not cs.startswith(AL):
            continue
        for r in rows:
            reg, ty = (r.get("reg") or "").upper(), (r.get("ty") or "").upper()
            if reg.startswith("HL") and ty:
                x = st["regs"].setdefault(reg, {"ty": ty, "al": cs[:3]})
                x["ty"], x["al"] = ty, cs[:3]
                st.get("drop", {}).pop(reg, None)              # 인천공항 배정 자료가 있으면 다시 대상
                n += 1
    for cs, tys in (load(OBS, {}) or {}).items():                      # ADS-B 기종 관측에 남은 기번
        if not cs.startswith(AL):
            continue
        for ty, r in (tys or {}).items():
            reg = (r.get("reg") or "").upper() if isinstance(r, dict) else ""
            if reg.startswith("HL") and reg not in st["regs"] and reg not in st.get("drop", {}):
                st["regs"][reg] = {"ty": ty, "al": cs[:3]}
    return icn


def discover(st):
    """새 기체 찾기: 실행마다 기종 1개씩 돌아가며 조회 (11종 한 바퀴 ≈ 3시간). 한 번에 몰아 부르면 adsb.lol 이 429"""
    if st.get("disc") and NOW - P(st["disc"]) < dt.timedelta(minutes=115):
        return                                                    # 2시간에 한 번만 (adsb.lol 하루 500번 한도 · 2026-12-25)
    tl = sorted(set(TYPES) | {x.get("ty", "") for x in st["regs"].values()} - {""})
    i = int(st.get("disc_i", 0)) % len(tl)
    t = tl[i]
    st["disc_i"] = i + 1
    try:
        res = adsb_guard.get("/v2/type/" + t, "disc")
    except adsb_guard.Blocked:
        st["disc"] = K(NOW); return
    except Exception as e:
        log("  기종 조회 실패 %s (%s)" % (t, getattr(e, "code", "") or type(e).__name__)); return
    found = 0
    for ac in res.get("ac") or []:
        cs, reg = normalize_callsign(ac.get("flight")), (ac.get("r") or "").upper()
        if reg.startswith("HL") and cs.startswith(AL) and reg not in st.get("drop", {}):
            new = reg not in st["regs"]
            x = st["regs"].setdefault(reg, {"ty": t, "al": cs[:3]})
            x["hex"] = ac.get("hex") or x.get("hex", "")
            found += new
    st["disc"] = K(NOW)
    if found:
        log("새 기번 %d대 (%s)" % (found, t))
    time.sleep(6)


# ---------- ADS-B 한 번 조회 → 구간 ----------
def poll(regs):
    lst = sorted(regs)
    out = []
    u = adsb_guard.blocked_until()
    if u:
        log("  adsb.lol 제한으로 쉬는 중 (~%s UTC)" % dt.datetime.fromtimestamp(u, dt.timezone.utc).strftime("%H:%M"))
        return None
    for i in range(0, len(lst), 450):                            # 한 번에 전체(약 400대) 조회 — 하루 500번 한도라 묶음 수 = 호출 수
        part = ",".join(lst[i:i + 450])
        for k in range(2):
            try:
                out += adsb_guard.get("/v2/reg/" + part, "poll").get("ac") or []
                break
            except adsb_guard.Blocked:
                log("  adsb.lol 429 → 쉬기 시작")
                return None
            except Exception as e:
                log("  adsb.lol 실패 (%s)" % (getattr(e, "code", "") or type(e).__name__))
                if k:
                    return None
                time.sleep(20)
        time.sleep(3.5)
    return out


LAST = {}                                                        # 기번 → [마지막으로 내린 공항, 시각] (state.json "lastarr")


def close(reg, cur, landed, out):
    """진행 중 구간을 끝내 out[reg] 에 추가. landed: 낮은 고도에서 사라짐/지상 확인"""
    cs = cur["cs"]
    route = [c for c in (ROUTES.get(cs) or []) if c in APS]
    p0, p1 = cur["p0"], cur["p1"]
    q = ""
    def seg(pos):                     # 노선(여러 구간)에서 이 위치가 지나는 구간 (A→B 사이 우회 거리가 가장 작은 것)
        pr = [(km(APS[x][:2], pos[:2]) + km(pos[:2], APS[y][:2]) - km(APS[x][:2], APS[y][:2]), x, y) for x, y in zip(route, route[1:])]
        return min(pr)[1:] if pr else (None, None)
    dep = near_ap(p0[:2]) if p0[2] < LOW_FT else None
    if not dep:
        q += "d"                                                       # 처음 본 곳이 높은 고도 → 출발 공항 추정
        la = LAST.get(reg)                                             # 같은 기체가 18시간 안에 내린 공항이 있으면 거기서 출발 (예: KE9575 HAN→VIE 가 ICN→VIE 로 잡히던 것)
        if la and la[0] and la[0] != "?" and dt.datetime.strptime(cur["t0"], "%Y%m%d%H%M") - dt.datetime.strptime(la[1], "%Y%m%d%H%M") <= dt.timedelta(hours=18):
            dep = next((k for k, v in APS.items() if iata(k) == la[0]), None) or seg(p0)[0]
        else:
            dep = seg(p0)[0]
    arr = near_ap(p1[:2]) if landed and p1[2] < LOW_FT else None
    if not arr:
        arr = seg(p1)[1]; q += "a"
    if p0[2] >= LOW_FT:
        q += "o"                                                       # 이륙 시각 = 처음 본 시각 (실제는 더 이름)
    if not landed:
        q += "n"                                                       # 착륙 미확인 = 마지막 본 시각
    leg = {"c": cs, "d": iata(dep) if dep else "?", "a": iata(arr) if arr else "?", "o": cur["t0"], "n": cur["t1"], "src": "adsb"}
    if q:
        leg["q"] = q
    out.setdefault(reg, []).append(leg)
    LAST[reg] = [leg["a"], cur["t1"]]


def track(st, acs):
    cur, out = st.setdefault("cur", {}), {}
    seen = set()
    for ac in acs or []:
        reg = (ac.get("r") or "").upper()
        if reg not in st["regs"]:
            continue
        cs = normalize_callsign(ac.get("flight")) or (cur.get(reg) or {}).get("cs", "")
        lat, lon = ac.get("lat"), ac.get("lon")
        if lat is None or lon is None:
            continue
        seen.add(reg)
        alt, gs = alt_of(ac), ac.get("gs")
        t = K(NOW - dt.timedelta(seconds=float(ac.get("seen_pos") or 0)))
        c = cur.get(reg)
        if alt is None:                                                # 고도를 모르면 직전 고도 유지 (없으면 순항으로 봄)
            alt = c["p1"][2] if c else 30000
        pos = [round(lat, 3), round(lon, 3), int(alt)]
        # 지상: 'ground' 표시이거나, 속도를 알고 느리면서 낮은 고도일 때만 (속도 정보가 없는 MLAT 등은 지상으로 보지 않음)
        if ac.get("alt_baro") == "ground" or (isinstance(gs, (int, float)) and gs < 60 and alt < 1500):
            if c:
                c["p1"] = pos; close(reg, c, True, out); cur.pop(reg, None)
            continue
        if c and c["cs"] == cs and (P(t) - P(c["t1"])).total_seconds() < GAP_H * 3600:
            c["t1"], c["p1"] = t, pos
            continue
        if c:
            close(reg, c, c["p1"][2] < LOW_FT, out)
        cur[reg] = {"cs": cs, "t0": t, "p0": pos, "t1": t, "p1": pos}
    for reg in list(cur):
        if reg in seen:
            continue
        c = cur[reg]; age = (NOW - P(c["t1"])).total_seconds() / 60
        if (c["p1"][2] < LOW_FT and age > LAND_MIN) or age > GAP_H * 60:
            close(reg, c, c["p1"][2] < LOW_FT, out); cur.pop(reg)
    return out, len(seen)


MERGED = {"AAR": "KAL"}                                        # 2026-12-16 아시아나항공 → 대한항공 통합


def prune(st, outdir):
    """다른 항공사 기체가 잘못 들어온 경우 정리: 최근 기록의 80% 이상이 다른 콜사인이면
    그 항공사가 대상이면 소속만 고치고, 대상이 아니면(예: 에어로케이 EOK) 목록과 파일에서 뺌"""
    from collections import Counter
    for reg, info in list(st["regs"].items()):
        if info.get("al") in MERGED and MERGED[info["al"]] in AL:
            log("소속 고침 %s %s → %s (통합)" % (reg, info["al"], MERGED[info["al"]])); info["al"] = MERGED[info["al"]]
        p = os.path.join(outdir, "reg", reg + ".json")
        f = load(p, {})
        cs = [x["c"] for x in f.get("legs", []) if x.get("c")] + [x["c"] for x in f.get("icn", []) if x.get("c")]
        if len(cs) < 6:
            continue
        top, n = Counter(c[:3] for c in cs).most_common(1)[0]
        if top == info.get("al") or n < 0.8 * len(cs):
            continue
        top = MERGED.get(top, top)                               # 통합된 항공사(아시아나 → 대한항공) 기체는 빼지 않고 소속만 바꿈
        if top == info.get("al"):
            continue
        if top in AL:
            log("소속 고침 %s %s → %s" % (reg, info.get("al"), top)); info["al"] = top
        else:
            log("다른 항공사 기체 제외 %s (%s, 기록 %d건 중 %d건)" % (reg, top, len(cs), n))
            st["regs"].pop(reg); st["cur"].pop(reg, None)
            st.setdefault("drop", {})[reg] = top
            if os.path.exists(p):
                os.remove(p)


# ---------- 저장 ----------
def save(outdir, st, new, icn):
    os.makedirs(os.path.join(outdir, "reg"), exist_ok=True)
    cut = K(NOW - dt.timedelta(days=KEEP_DAYS))
    idx, changed = {}, 0
    for reg, info in sorted(st["regs"].items()):
        p = os.path.join(outdir, "reg", reg + ".json")
        f = load(p, {"reg": reg, "legs": [], "icn": []})
        before = json.dumps(f, sort_keys=True)
        f["ty"], f["al"] = info.get("ty", ""), info.get("al", "")
        f["legs"] = [x for x in f.get("legs", []) if x.get("o", "") >= cut] + new.get(reg, [])
        # 인천공항 자료: 이 기번이 배정된 지난 편(출발·도착 확인된 것) — 계획·실제(게이트) 시각
        ic = {(x["c"], x["t"]): x for x in f.get("icn", []) if x.get("t", "") >= cut}
        for cs, rows in icn.items():
            if not cs.startswith(AL):
                continue
            for r in rows:
                if (r.get("reg") or "").upper() == reg and r.get("st") in ("출발", "도착", "착륙") and r.get("t", "") <= K(NOW):
                    ic[(cs, r["t"])] = {"c": cs, "io": r.get("io"), "ap": r.get("ap"), "t": r["t"], "e": r.get("e") or "", "st": r.get("st")}
        f["icn"] = sorted(ic.values(), key=lambda x: x["t"])
        f["legs"] = sorted({(x["c"], x["o"]): x for x in f["legs"]}.values(), key=lambda x: x["o"])    # 같은 구간 중복 제거
        if json.dumps(f, sort_keys=True) != before:
            json.dump(f, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":")); changed += 1
        allt = [x["o"] for x in f["legs"]] + [x["t"] for x in f["icn"]]
        idx[reg] = {"ty": f["ty"], "al": f["al"], "n": len(f["legs"]) + len(f["icn"]), "last": max(allt) if allt else ""}
    # 최근 8일 구간 (콜사인별): [기번, 출발, 도착, 이륙(추정), 착륙(추정), q]
    rc, cut8 = {}, K(NOW - dt.timedelta(days=RECENT_D))
    for reg in st["regs"]:
        f = load(os.path.join(outdir, "reg", reg + ".json"), {})
        for x in f.get("legs", []):
            if x.get("n", "") >= cut8 and x.get("c"):
                rc.setdefault(x["c"], []).append([reg, x["d"], x["a"], x["o"], x["n"], x.get("q", "")])
    # 최근 8일 인천공항 자료 (콜사인별): [출발D/도착A, 예정(UTC), 실제(게이트, UTC), 상대 공항, 기번] — 화물편처럼 AeroDataBox 에 없는 편의 SDT/STA
    sc = {}
    for reg in st["regs"]:
        f = load(os.path.join(outdir, "reg", reg + ".json"), {})
        for x in f.get("icn", []):
            if x.get("t", "") >= cut8 and x.get("c"):
                sc.setdefault(x["c"], []).append([x.get("io", ""), x["t"], x.get("e", ""), x.get("ap", ""), reg])
    # 편명·날짜 → 등록부호 (앱 로그북 등록 창이 자동으로 채움): 최근 15일, [시각(UTC), 기번, 출발, 도착]
    bf, cut15 = {}, K(NOW - dt.timedelta(days=15))
    for reg in st["regs"]:
        f = load(os.path.join(outdir, "reg", reg + ".json"), {})
        for x in f.get("icn", []):
            if x.get("t", "") >= cut15:
                bf.setdefault(x["c"], []).append([x["t"], reg, "ICN" if x.get("io") == "D" else x.get("ap", ""), x.get("ap", "") if x.get("io") == "D" else "ICN"])
        for x in f.get("legs", []):
            if x.get("o", "") >= cut15 and x.get("c"):
                bf.setdefault(x["c"], []).append([x["o"], reg, x.get("d", ""), x.get("a", "")])
    json.dump({"updated": K(NOW), "f": bf}, open(os.path.join(outdir, "byflt.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump({"updated": K(NOW), "days": RECENT_D, "f": rc, "s": sc}, open(os.path.join(outdir, "recent.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump({"updated": K(NOW), "keep_days": KEEP_DAYS, "types": TYPES, "airlines": AL,
               "src": ["인천공항 공공데이터", "airplanes.live / adsb.lol (ADS-B)"], "regs": idx},
              open(os.path.join(outdir, "index.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    return changed


def main():
    outdir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "_fleet")
    STATE = os.path.join(outdir, "state.json")
    st = load(STATE, {"regs": {}, "cur": {}})
    st.setdefault("regs", {}); st.setdefault("cur", {})
    LAST.clear(); LAST.update({k: v for k, v in (st.get("lastarr") or {}).items() if v[1] >= K(NOW - dt.timedelta(days=2))})
    st["lastarr"] = LAST
    icn = seed_from_icn(st)
    discover(st)
    acs = poll(st["regs"])
    if acs is None:
        new, n = {}, 0
    else:
        new, n = track(st, acs)
    prune(st, outdir)
    ch = save(outdir, st, new, icn)
    st["last"] = K(NOW)
    json.dump(st, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    log("기번 %d대 · 비행 중 %d대 · 진행 중 구간 %d · 새로 끝난 구간 %d · 바뀐 파일 %d" % (len(st["regs"]), n, len(st["cur"]), sum(len(v) for v in new.values()), ch))
    lp = os.path.join(outdir, "log.txt")
    old = open(lp, encoding="utf-8").read().splitlines()[-499:] if os.path.exists(lp) else []
    open(lp, "w", encoding="utf-8").write("\n".join(old + [K(NOW) + " " + " | ".join(LOG)]) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
