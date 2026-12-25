"""해외 공항 주기 위치(스탠드) 추정 — PC 전용 (기번 수집 fleet_pc.py 가 부름)

  · 대상: 대한항공 기체가 PARK_APS 공항(ANC·HAN)에 내릴 때 + 대한항공 B777 은 모든 해외 공항 (2026-12-23)
  · 분석용(당분간): 따라가기 시작 시각 · 이유(접근 거리·고도 / 착륙 후) · 시작→착륙 분(lead)을 함께 남김
  · 10분 수집에서 그 공항 80NM 안(20,000ft 아래) 또는 8,000ft 아래로 접근 중인 기체, 막 내린 기체를 대기열(park_q.json)에 넣음
  · 따라가기 작업은 하나만 떠서 대기열의 기체를 한 번에(adsb.lol 기번 묶음 조회) 30초마다 물음
    착륙 후 30분이 되거나, 내린 뒤 신호가 6분 넘게 끊기면 그 기체는 끝 → 마지막 위치 = 세운 자리
  · 30초 · 1분 비교(당분간): 같은 기록에서 1분 간격만 골라 낸 마지막 위치·스탠드도 함께 남김 (s60, d60 = 두 위치 거리 m)
  · 스탠드: 오픈스트리트맵 aeroway=parking_position (data/stands/ICAO.json)
  · 결과: private/fleet/park.json (fleet 브랜치로 올라감, 8일 보관)
  · 출처: ADS-B adsb.lol (ODbL) · 스탠드 © OpenStreetMap contributors (ODbL)
"""
import datetime as dt, json, math, os, subprocess, sys, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "updater"))
import adsb_guard  # noqa: E402  (429 쉬기 공용)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "private", "fleet")
PRIV = os.path.join(ROOT, "private")
QUEUE = os.path.join(PRIV, "park_q.json")
LOCK = os.path.join(PRIV, "park_follow.lock")
UA = "callsign-finder/1.0 (personal, non-commercial; github.com/shpdragonfly-bit/callsign-finder)"
PARK_APS = {"PANC": ("ANC", 61.1744, -149.9964), "VVNB": ("HAN", 21.2212, 105.807)}   # 대한항공 모든 기체
B777 = {"B77W", "B773", "B772", "B77L"}                         # 대한항공 B777 은 모든 해외 공항
SRC_DATA = os.path.join(ROOT, "private", "fleet_src", "data.json")


def airports():
    """ICAO → (IATA, 위도, 경도) — 국내 공항 제외. 앱 자료(data.json)의 공항 목록"""
    d = load(SRC_DATA, {}).get("airports") or {}
    out = dict(PARK_APS)
    for k, v in d.items():
        if isinstance(v, list) and len(v) > 5 and v[4] is not None and v[3] != "KR" and not k.startswith("RK"):
            out.setdefault(k, (v[0] or k, float(v[4]), float(v[5])))
    return out


def ensure_stands(icao, ap, log=print):
    """처음 보는 공항이면 오픈스트리트맵 스탠드를 한 번 받아 둠 (30일마다 다시)"""
    p = os.path.join(ROOT, "data", "stands", icao + ".json")
    if os.path.exists(p) and time.time() - os.path.getmtime(p) < 30 * 86400:
        return
    la, lo = ap[1], ap[2]
    q = '[out:json][timeout:60];(node["aeroway"="parking_position"](around:6000,%s,%s);way["aeroway"="parking_position"](around:6000,%s,%s););out center tags;' % (la, lo, la, lo)
    try:
        import urllib.parse
        req = urllib.request.Request("https://overpass-api.de/api/interpreter", data=urllib.parse.urlencode({"data": q}).encode(), headers={"User-Agent": UA})
        els = json.loads(urllib.request.urlopen(req, timeout=90).read().decode()).get("elements", [])
        pts = []
        for e in els:
            c = e.get("center") or {"lat": e.get("lat"), "lon": e.get("lon")}
            t = e.get("tags", {})
            if c.get("lat") is not None:
                pts.append({"ref": t.get("ref") or t.get("name") or "", "lat": round(c["lat"], 6), "lon": round(c["lon"], 6)})
        os.makedirs(os.path.dirname(p), exist_ok=True)
        jdump(pts, p)
        log("스탠드 지도 %s(%s): %d곳 · 번호 %d곳" % (ap[0], icao, len(pts), sum(1 for x in pts if x["ref"])))
    except Exception as e:
        log("스탠드 지도 받기 실패 %s (%s)" % (icao, type(e).__name__))
NM80 = 148.2          # 80NM (km)
EVERY = 60            # 따라가기 간격(초) — 2026-12-25 30초와 1분 비교 11건 모두 같은 스탠드·0m → 1분
AFTER_MIN = 30        # 착륙 후 이만큼 따라감
LOST_MIN = 6          # 내린 뒤 신호가 이만큼 끊기면 끝 (트랜스폰더 끔)
MAX_MIN = 90          # 착륙을 못 보면 이만큼 뒤 끝 (회항 · 지나가는 편)
KEEP_D = 8


def K(t):
    return t.strftime("%Y%m%d%H%M")


def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def load(p, d):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return d


def jdump(obj, p):
    tmp = p + ".tmp"
    json.dump(obj, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, p)


def save_park(rec):
    p = os.path.join(OUT, "park.json")
    d = load(p, {})
    cut = K(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=KEEP_D))
    lst = [x for x in d.get("p", []) if x.get("te", "") >= cut and not (x.get("r") == rec["r"] and x.get("tl") == rec["tl"])]
    lst.append(rec); lst.sort(key=lambda x: x.get("te", ""), reverse=True)
    jdump({"src": "ADS-B adsb.lol (ODbL) · 스탠드 © OpenStreetMap contributors (ODbL)", "p": lst}, p)


STAND_M = 45          # 스탠드로 인정하는 거리(m) — 2026-12-23 150 → 45 (개발서버 요청: 40~50m)


def stand(icao, lat, lon):
    """가장 가까운 주기 자리 (번호 없는 자리 포함). 반환 (번호, 거리m, 같은 번호 수)
    · 가장 가까운 자리가 번호 없는 자리면 번호는 빈칸 · 45m 넘게 떨어져도 빈칸
    · 같은 번호가 그 공항에 두 곳 이상이면 그 수 (오픈스트리트맵에 다른 구역의 같은 번호가 있는 경우)"""
    pts = load(os.path.join(ROOT, "data", "stands", icao + ".json"), [])
    best = None
    for x in pts:
        m = km((lat, lon), (x["lat"], x["lon"])) * 1000
        if best is None or m < best[0]:
            best = (m, x.get("ref") or "")
    if not best:
        return "", -1, 0
    m, ref = int(best[0]), best[1]
    if not ref or m > STAND_M:
        return "", m, 0
    n = sum(1 for x in pts if (x.get("ref") or "") == ref)
    return ref, m, n if n > 1 else 0


def on_ground(ac):
    a, gs = ac.get("alt_baro"), ac.get("gs")
    return a == "ground" or (isinstance(gs, (int, float)) and gs < 60 and isinstance(a, (int, float)) and a < 1500)


def alive():
    return os.path.exists(LOCK) and time.time() - os.path.getmtime(LOCK) < 120


# ---------- 10분 수집 뒤: 따라갈 기체를 대기열에 넣고, 따라가기 작업이 없으면 띄움 ----------
def launch(log=print):
    st = load(os.path.join(OUT, "state.json"), {})
    regs, now = st.get("regs") or {}, dt.datetime.now(dt.timezone.utc)
    want = {}
    APX = airports()
    cand = lambda reg: PARK_APS if (regs.get(reg) or {}).get("ty") not in B777 else APX   # B777 은 모든 해외 공항, 그 밖은 ANC·HAN
    for reg, c in (st.get("cur") or {}).items():                      # 접근 중: 80NM 안(20,000ft 아래 = 지나가는 순항편 제외) 또는 8,000ft 아래
        if (regs.get(reg) or {}).get("al") != "KAL":
            continue
        p, p0 = c.get("p1") or [], c.get("p0") or []
        if len(p) < 3:
            continue
        try:                                                          # 15분 넘게 새 위치가 없는 진행 기록은 무시 (같은 기체를 오래된 위치로 계속 넣던 문제)
            if now - dt.datetime.strptime(c.get("t1", ""), "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc) > dt.timedelta(minutes=15):
                continue
        except Exception:
            continue
        best = None
        for icao, (ia, la, lo) in cand(reg).items():
            if len(p0) >= 2 and km(p0[:2], (la, lo)) <= 40:
                continue                                              # 이 구간이 바로 그 공항에서 출발 = 떠나는 편
            d = km(p[:2], (la, lo))
            if ((d <= NM80 and p[2] < 20000) or (p[2] <= 8000 and d <= 200)) and (best is None or d < best[0]):
                best = (d, icao)
        if best:
            want[reg] = [best[1], c.get("cs", ""), "접근 %dNM %dft" % (best[0] / 1.852, p[2])]
    byia = {v[0]: k for k, v in APX.items()}
    for reg, la in (st.get("lastarr") or {}).items():                 # 지난 12분 안에 내림 (접근을 못 본 경우)
        if (regs.get(reg) or {}).get("al") != "KAL" or not la or len(la) < 2:
            continue
        icao = byia.get(la[0])
        if icao and icao in cand(reg) and now - dt.datetime.strptime(la[1], "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc) <= dt.timedelta(minutes=12):
            want.setdefault(reg, [icao, "", "착륙 후"])
    if adsb_guard.blocked_until():
        want = {}                                                     # adsb.lol 제한 중: 새로 넣지 않음 (위치도 오래된 것)
    q = load(QUEUE, {})
    done = load(os.path.join(PRIV, "park_done.json"), {})            # 방금 끝낸 기체는 2시간 동안 다시 넣지 않음 (같은 착륙)
    new = [r for r in want if r not in q and time.time() - done.get(r, 0) > 7200]
    for r in new:
        icao = want[r][0]
        q[r] = {"ap": icao, "ia": APX[icao][0], "lat": APX[icao][1], "lon": APX[icao][2], "cs": want[r][1], "t0": time.time(), "why": want[r][2]}
        ensure_stands(icao, APX[icao], log)
    if new:
        jdump(q, QUEUE)
        log("주기 위치 따라가기 대기열 + %s" % ", ".join("%s(%s %s)" % (r, q[r]["ia"], q[r]["why"]) for r in new))
    if q and not alive():
        open(LOCK, "w").write(str(time.time()))
        exe = sys.executable
        if exe.lower().endswith("python.exe") and os.path.exists(exe[:-10] + "pythonw.exe"):
            exe = exe[:-10] + "pythonw.exe"
        kw = {"creationflags": 0x00000008 | 0x08000000} if os.name == "nt" else {}   # DETACHED_PROCESS | CREATE_NO_WINDOW
        subprocess.Popen([exe, os.path.abspath(__file__), "--follow"], cwd=ROOT, close_fds=True, **kw)


# ---------- 따라가기 (작업 하나가 대기열 전체를 30초마다) ----------
STATE = os.path.join(PRIV, "park_state.json")


def _ser(S):
    f = lambda v: v.strftime("%Y-%m-%dT%H:%M:%S") if isinstance(v, dt.datetime) else v
    return {r: {k: ({kk: f(vv) for kk, vv in v.items()} if isinstance(v, dict) else f(v)) for k, v in s.items()} for r, s in S.items()}


def _deser(d):
    g = lambda v: dt.datetime.strptime(v, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc) if isinstance(v, str) and len(v) == 19 and v[10] == "T" else v
    return {r: {k: ({kk: g(vv) for kk, vv in v.items()} if isinstance(v, dict) else g(v)) for k, v in s.items()} for r, s in d.items()}


def nearest_ap(APX, lat, lon, lim=6):
    best = None
    for icao, (ia, la, lo) in APX.items():
        d = km((lat, lon), (la, lo))
        if d <= lim and (best is None or d < best[0]):
            best = (d, icao, ia)
    return best


def follow():
    S = _deser(load(STATE, {}))                                       # 기번 → 진행 상태 (코드가 바뀌어 다시 떴으면 이어서)
    APX = airports()
    n = 0
    me = os.path.getmtime(os.path.abspath(__file__))
    lg = open(os.path.join(PRIV, "park.log"), "a", encoding="utf-8")
    try:
        while True:
            open(LOCK, "w").write(str(time.time()))
            q = load(QUEUE, {})
            if not q:
                break
            now = dt.datetime.now(dt.timezone.utc)
            acs = {}
            if adsb_guard.blocked_until():                            # adsb.lol 제한 중: 대기열 비우고 끝 (계속 부르면 제한이 길어짐)
                lg.write("%s adsb.lol 제한 중 → 따라가기 중단 (대기열 %d대 비움)\n" % (K(now), len(q)))
                jdump({}, QUEUE); jdump({}, STATE)
                break
            l = adsb_guard.left()
            if l and l[0] <= adsb_guard.reserve():                    # 하루 한도: 10분 수집 몫은 남겨 둠 → 이번 회차는 묻지 않음
                time.sleep(EVERY); continue
            try:
                for ac in adsb_guard.get("/v2/reg/" + ",".join(sorted(q)), "park").get("ac") or []:
                    if ac.get("lat") is not None:
                        acs[(ac.get("r") or "").upper()] = ac
            except adsb_guard.Blocked:
                continue
            except Exception:
                pass
            fin = []
            for reg, qi in q.items():
                s = S.setdefault(reg, {"landed": None, "l30": None, "miss": None, "cs": qi.get("cs") or ""})
                icao = qi["ap"]; ia, la, lo = qi.get("ia") or PARK_APS.get(icao, ("?", 0, 0))[0], qi.get("lat", PARK_APS.get(icao, (0, 0, 0))[1]), qi.get("lon", PARK_APS.get(icao, (0, 0, 0))[2])
                ac = acs.get(reg)
                if ac:
                    t = now - dt.timedelta(seconds=float(ac.get("seen_pos") or 0))
                    fl = (ac.get("flight") or "").strip()
                    if fl and not s["cs"]:
                        s["cs"] = fl
                    s["seen"] = [round(km((ac["lat"], ac["lon"]), (la, lo)), 1), ac.get("alt_baro"), ac.get("gs"), K(t)]   # 원인 분석용: 마지막으로 본 거리km·고도·속도·시각
                    if on_ground(ac):
                        na = nearest_ap(APX, ac["lat"], ac["lon"])              # 실제로 내린 공항 (근처 다른 공항 오인 방지: ORD/RFD, TPE/TSA, CTS/HKD)
                        if na and not s["landed"] and na[1] != icao:
                            s["ap"], s["ia"] = na[1], na[2]
                            ensure_stands(na[1], APX[na[1]], lambda m: lg.write(K(now) + " " + m + "\n"))
                    if on_ground(ac) and nearest_ap(APX, ac["lat"], ac["lon"]):
                        s["landed"] = s["landed"] or t
                        p = {"t": t, "lat": ac["lat"], "lon": ac["lon"], "gs": ac.get("gs") or 0}
                        s["l30"] = p
                    s["miss"] = None
                elif s["landed"]:
                    s["miss"] = s["miss"] or now
                el = (now - s["landed"]).total_seconds() / 60 if s["landed"] else None
                if s["landed"] and (el >= AFTER_MIN or (s["miss"] and (now - s["miss"]).total_seconds() / 60 >= LOST_MIN)):
                    fin.append(reg)
                elif not s["landed"] and s.get("seen") and s["seen"][0] <= 15 and isinstance(s["seen"][1], (int, float)) and s["seen"][1] <= 3000 \
                        and not ac and (now - dt.datetime.strptime(s["seen"][3], "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc)).total_seconds() >= 15 * 60:
                    fin.append(reg)                                   # 공항 15km 안 3,000ft 아래에서 끊김 → 착륙 추정 · 지상 미수신
                elif not s["landed"] and time.time() - qi.get("t0", time.time()) >= MAX_MIN * 60:
                    fin.append(reg)
            for reg in fin:
                s, icao, qi = S.pop(reg, {}), q[reg]["ap"], q[reg]
                ia = qi.get("ia") or PARK_APS.get(icao, ("?",))[0]
                if s.get("ap"):
                    icao, ia = s["ap"], s["ia"]                       # 실제로 내린 공항
                t0 = dt.datetime.fromtimestamp(qi.get("t0", time.time()), dt.timezone.utc)
                if s.get("landed") and s.get("l30"):
                    a = s["l30"]
                    st30, m30, sn = stand(icao, a["lat"], a["lon"])
                    rec = {"c": s["cs"], "r": reg, "ap": ia, "tl": K(s["landed"]), "te": K(a["t"]), "lat": round(a["lat"], 5), "lon": round(a["lon"], 5),
                           "s": st30, "m": m30, "q": "stop" if a["gs"] < 3 else "move", "sn": sn,   # sn: 같은 번호 자리 수(2 이상일 때만, 아니면 0)
                           "ts": K(t0), "lead": round((s["landed"] - t0).total_seconds() / 60, 1), "why": qi.get("why", "")}   # 분석용: 따라가기 시작 → 착륙 (분)
                    save_park(rec)
                    lg.write("%s %s %s %s 시작 %s(%s) 착륙 %s (%+.0f분) 마지막 %s 스탠드 %s(%dm)%s\n" % (
                        K(dt.datetime.now(dt.timezone.utc)), reg, ia, rec["c"], rec["ts"], rec["why"], rec["tl"], rec["lead"], rec["te"], st30 or "-", m30, " 같은 번호 %d곳" % sn if sn else ""))
                elif s.get("seen") and s["seen"][0] <= 15 and isinstance(s["seen"][1], (int, float)) and s["seen"][1] <= 3000:
                    rec = {"c": s["cs"], "r": reg, "ap": ia, "tl": s["seen"][3], "te": s["seen"][3], "s": "", "m": -1, "q": "lost", "sn": 0,
                           "ts": K(t0), "why": qi.get("why", "")}       # 착륙 추정 · 지상 미수신 (스탠드 모름)
                    save_park(rec)
                    lg.write("%s %s %s %s 시작 %s(%s) 착륙 추정 · 지상 미수신 (마지막 %s km %s ft %s)\n" % (
                        K(dt.datetime.now(dt.timezone.utc)), reg, ia, rec["c"], rec["ts"], rec["why"], s["seen"][0], s["seen"][1], s["seen"][3]))
                else:
                    lg.write("%s %s %s 시작 %s(%s) 착륙 못 봄 · 마지막으로 본 곳 %s\n" % (K(dt.datetime.now(dt.timezone.utc)), reg, ia, K(t0), qi.get("why", ""), s.get("seen") or "없음"))
                lg.flush()
                dn = load(os.path.join(PRIV, "park_done.json"), {})
                dn[reg] = time.time(); dn = {k: v for k, v in dn.items() if time.time() - v < 86400}
                jdump(dn, os.path.join(PRIV, "park_done.json"))
            if fin:
                q2 = load(QUEUE, {})                                  # 그 사이 10분 수집이 넣은 기체는 남김
                for reg in fin:
                    q2.pop(reg, None)
                jdump(q2, QUEUE)
            n += 1
            jdump(_ser(S), STATE)
            if os.path.getmtime(os.path.abspath(__file__)) != me:     # 코드가 바뀜 → 상태 저장해 두고 새 코드로 다시 뜸
                exe = sys.executable
                kw = {"creationflags": 0x00000008 | 0x08000000} if os.name == "nt" else {}
                subprocess.Popen([exe, os.path.abspath(__file__), "--follow"], cwd=ROOT, close_fds=True, **kw)
                lg.write("%s 따라가기 코드 바뀜 → 다시 시작 (진행 %d대)\n" % (K(dt.datetime.now(dt.timezone.utc)), len(S)))
                return
            time.sleep(EVERY)
    finally:
        lg.close()
        if not load(QUEUE, {}):
            for f in (LOCK, STATE):
                try:
                    os.remove(f)
                except Exception:
                    pass


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--follow":
        follow()
    else:
        launch()
