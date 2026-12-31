#!/usr/bin/env python3
"""
인천 도착편의 출발지 예정 출발시각 (AeroDataBox) → web/dep.json

  python3 updater/adb.py            받기 (3일마다, 키 있을 때만)  → data/adb_icn.json (저장소에 넣지 않음, Actions 캐시)
  python3 updater/adb.py --export   web/data.json 의 인천 도착편에 맞춰 web/dep.json 만들기 (배포용, 저장소에 넣지 않음)
  python3 updater/adb.py --force    주기와 상관없이 받기

- 공공데이터(인천공항)에는 도착편의 '인천 도착 시각'만 있어서, 출발지 현지 출발 예정시각(STD)은 AeroDataBox 에서 받음
  · FIDS(공항 도착 목록, by time range) + withLeg=true → 편마다 departure.scheduledTime(출발 공항 현지·UTC)
- 키: 환경변수 ADB_KEY (GitHub Secret). 없으면 아무것도 안 함. ADB_HOST 기본 aerodatabox.p.rapidapi.com
- 무료(Basic) 요금제: 월 400 units(초과 시 차단), FIDS 1회 = 2 units
  · 예정 출발시각: 6.5일마다 앞으로 7일치(12시간 창 14번 = 28 units), 월 4~5번 = 약 120~140 units
  · 실제 이륙·착륙(runwayTime): 6시간마다 '6시간 전~6시간 뒤' 도착+출발편 1번(direction=Both, 2 units — 2026-10-22 시험으로 확인), 월 약 248 units
    → 지난 1주 운항 기록(이륙·착륙·게이트 출발/도착·비행시간)도 여기서 쌓임 (보관 7일과 같은 기간)
  · 합계 약 370~390 units. 응답의 남은 units 가 40 아래면 실제 이륙시각 받기는 쉼
- 이용 조건
  · 출처 표시 필수 → 앱 화면에 'AeroDataBox' 표시
  · 보관 7일 → 받은 지 7일 지난 기록은 지우고, 저장소(공개 기록)에는 커밋하지 않음 (Actions 캐시 · 배포 파일만)
- 같은 편 · 같은 출발지 · 같은 요일 · 같은 인천 도착 시각일 때만 그 요일 기록의 출발~도착 간격을 다른 날짜에 씀
  (정기편도 요일마다 출발시각이 다를 수 있어서). 표시는 'd'
"""
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "data", "adb_icn.json")
OUT = os.path.join(ROOT, "web", "dep.json")
DATA = os.path.join(ROOT, "web", "data.json")
LIVE = "https://shpdragonfly-bit.github.io/callsign-finder/dep.json"
KST = dt.timezone(dt.timedelta(hours=9))
EVERY_H = 156           # 예정 출발시각 7일치: 6.5일마다 (보관 7일 안에 새로 받음) → 월 4~5번 × 28 units
NEAR_H = 5.5            # 실제 이륙시각: 6시간마다 앞으로 12시간 도착편 1번 → 하루 4번 × 2 units
UNITS_FLOOR = 40        # 남은 units 가 이보다 적으면 실제 이륙시각 받기는 쉼 (예정 출발시각 몫을 남김)
DAYS = 7                # 앞으로 7일치 (요일별 출발시각이 모두 들어오게)
KEEP_H = 7 * 24 - 2     # 이용 조건: 보관 7일

_env = os.path.join(ROOT, "config", "local.env")
if os.path.exists(_env):
    for line in open(_env, encoding="utf-8-sig"):
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            if v.strip() and not os.environ.get(k.strip()):
                os.environ[k.strip()] = v.strip()
KEY = os.environ.get("ADB_KEY", "").strip()
HOST = (os.environ.get("ADB_HOST") or "aerodatabox.p.rapidapi.com").strip()
NOW = dt.datetime.now(dt.timezone.utc)
LIMIT = {}
STAMP = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")


def ts(s):
    try:
        return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except Exception:
        return None


def load():
    try:
        return json.load(open(RAW, encoding="utf-8"))
    except Exception:
        return {"checked": "", "f": {}}


def purge(db):
    """받은 지 7일 지난 기록 삭제 (이용 조건)"""
    for t in ("f", "d"):
        m = db.setdefault(t, {})
        for fn in list(m):
            m[fn] = {k: v for k, v in m[fn].items() if len(v) > 3 and ts(v[3]) and (NOW - ts(v[3])).total_seconds() < KEEP_H * 3600}
            if not m[fn]:
                del m[fn]


def tm(s):
    """'2026-10-21 22:40-07:00' / '2026-10-22 05:40Z' → (UTC 'YYYYMMDDHHMM', 시차 분)"""
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d)(?::\d\d)?(Z|[+-]\d\d:?\d\d)?", s or "")
    if not m:
        return None, None
    t = dt.datetime(*map(int, m.groups()[:5]))
    z = m.group(6) or "Z"
    off = 0 if z == "Z" else (1 if z[0] == "+" else -1) * (int(z[1:3]) * 60 + int(z[-2:]))
    return (t - dt.timedelta(minutes=off)).strftime("%Y%m%d%H%M"), off


def call(frm, to, direction="Arrival"):
    url = "https://%s/flights/airports/iata/ICN/%s/%s?%s" % (HOST, frm, to, urllib.parse.urlencode({
        "withLeg": "true", "direction": direction, "withCancelled": "true", "withCodeshared": "false",
        "withCargo": "true", "withPrivate": "false", "withLocation": "false"}))
    h = {"Accept": "application/json", "User-Agent": "callsign-finder/1.0", "X-RapidAPI-Key": KEY, "X-RapidAPI-Host": HOST}
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=60) as r:
        rl = {k.lower(): v for k, v in r.headers.items() if k.lower().startswith("x-ratelimit")}   # 남은 사용량 (비밀값 아님)
        if rl:
            LIMIT.update(rl)
        return json.loads(r.read().decode("utf-8") or "{}")


def units_left():
    for k, v in LIMIT.items():
        if "units" in k and "remaining" in k:
            try:
                return int(v)
            except ValueError:
                pass
    return None


def keep(old, i, new):
    return new or (old[i] if len(old) > i else "")


def gate(side):
    """해외 공항 게이트 번호 (공항에 따라 없음). 이상한 값은 버림"""
    g = str(side.get("gate") or "").strip().upper()
    return g if re.match(r"^[A-Z0-9][A-Z0-9 ./-]{0,7}$", g) else ""


def take(db, res):
    """응답 → db. 도착편 db['f'][편][인천도착예정UTC], 출발편 db['d'][편][인천출발예정UTC]"""
    got = 0
    for x in res.get("arrivals") or []:
        fn = re.sub(r"\s+", "", x.get("number") or "").upper()
        dep, arr = x.get("departure") or {}, x.get("arrival") or {}
        st = dep.get("scheduledTime") or {}
        std, _ = tm(st.get("utc") or "")
        _, off = tm(st.get("local") or "")
        sta, _ = tm((arr.get("scheduledTime") or {}).get("utc") or "")
        if not (fn and std and sta):
            continue
        u = lambda o, k: tm((o.get(k) or {}).get("utc") or "")[0] or ""
        old = db["f"].get(fn, {}).get(sta) or []
        # [출발예정, 출발지시차, 출발지, 받은때, 실제이륙, 변경·실제출발(게이트), 인천착륙, 인천도착(게이트), 도착함, 출발지 게이트 번호]
        db["f"].setdefault(fn, {})[sta] = [std, off or 0, ((dep.get("airport") or {}).get("iata") or "").upper(), STAMP,
                                           keep(old, 4, u(dep, "runwayTime")), keep(old, 5, u(dep, "revisedTime")),
                                           keep(old, 6, u(arr, "runwayTime")), keep(old, 7, u(arr, "revisedTime") if x.get("status") == "Arrived" else ""),
                                           1 if x.get("status") == "Arrived" else (old[8] if len(old) > 8 else 0), keep(old, 9, gate(dep))]
        got += 1
    for x in res.get("departures") or []:
        fn = re.sub(r"\s+", "", x.get("number") or "").upper()
        dep, arr = x.get("departure") or {}, x.get("arrival") or {}
        std, _ = tm((dep.get("scheduledTime") or {}).get("utc") or "")
        at = arr.get("scheduledTime") or {}
        sta, _ = tm(at.get("utc") or "")
        _, aoff = tm(at.get("local") or "")
        if not (fn and std):
            continue
        u = lambda o, k: tm((o.get(k) or {}).get("utc") or "")[0] or ""
        old = db.setdefault("d", {}).get(fn, {}).get(std) or []
        dn = x.get("status") in ("Departed", "EnRoute", "Approaching", "Arrived", "Diverted")
        # [목적지, 도착예정, 목적지시차, 받은때, 인천이륙, 인천출발(게이트), 목적지착륙, 목적지도착(게이트), 목적지 게이트 번호]
        db["d"].setdefault(fn, {})[std] = [((arr.get("airport") or {}).get("iata") or "").upper(), sta or "", aoff or 0, STAMP,
                                           keep(old, 4, u(dep, "runwayTime")), keep(old, 5, u(dep, "revisedTime") if dn else ""),
                                           keep(old, 6, u(arr, "runwayTime")), keep(old, 7, u(arr, "revisedTime") if x.get("status") == "Arrived" else ""), keep(old, 8, gate(arr))]
        got += 1
    return got


def fetch(db, days=DAYS, sample=None, back=0, direction="Arrival"):
    now = dt.datetime.now(KST).replace(second=0, microsecond=0) - dt.timedelta(hours=back)
    got = calls = 0
    for k in range(max(1, days * 2)):                           # 12시간 창 (API 한 번에 최대 12시간)
        a = now + dt.timedelta(hours=12 * k)
        b = a + dt.timedelta(hours=12, minutes=-1)
        try:
            res = call(a.strftime("%Y-%m-%dT%H:%M"), b.strftime("%Y-%m-%dT%H:%M"), direction)
            calls += 1
        except Exception as e:
            print("AeroDataBox 실패: %s" % (getattr(e, "code", "") or type(e).__name__))   # 키가 로그에 남지 않게 주소는 출력하지 않음
            if getattr(e, "code", 0) in (401, 403, 429):
                break
            continue
        got += take(db, res)
        time.sleep(1)
    print("AeroDataBox(%s): 호출 %d회(약 %d units), %d편" % (direction, calls, calls * 2, got))
    if LIMIT:
        print("  남은 사용량: %s" % ", ".join("%s=%s" % kv for kv in sorted(LIMIT.items())))
    return calls


FLEET = "https://raw.githubusercontent.com/shpdragonfly-bit/callsign-finder/fleet/recent.json"


def export():
    r = _export()
    try:
        merge_adsb()
    except Exception as e:
        print("ADS-B 합치기 실패: %s" % type(e).__name__)
    return r


def merge_adsb():
    """'지난 1주 운항'(h)의 빈 이륙·착륙을 fleet 브랜치 ADS-B 구간(15분 간격 추정)으로 채우고, 인천을 거치지 않는 구간은 X 줄로 추가.
    채운 칸은 행 끝 표시(13번째)에 t(이륙)·l(착륙), X 줄은 s(STD 없음). 추정값이라 앱에서 ~ 표시"""
    if not os.path.exists(OUT):
        return
    dj = json.load(open(OUT, encoding="utf-8"))
    try:
        with urllib.request.urlopen(FLEET + "?t=%d" % int(time.time()), timeout=30) as r:
            rcdoc = json.loads(r.read().decode("utf-8"))
            rc = rcdoc.get("f") or {}
    except Exception as e:
        print("ADS-B 구간 못 받음: %s" % type(e).__name__); return
    try:                                                         # 기번 → 기종 (14번째 칸에 넣어 앱 날짜 옆 표시)
        with urllib.request.urlopen(FLEET.replace("recent.json", "index.json") + "?t=%d" % int(time.time()), timeout=30) as r:
            tyof = {k: (v.get("ty") or "") for k, v in (json.loads(r.read().decode("utf-8")).get("regs") or {}).items()}
    except Exception:
        tyof = {}
    d = json.load(open(DATA, encoding="utf-8"))
    tzs = {}
    for k, v in (d.get("airports") or {}).items():
        if isinstance(v, list) and len(v) > 7 and v[0]:
            tzs[v[0]] = v[7]
    try:
        from zoneinfo import ZoneInfo
    except Exception:
        ZoneInfo = None

    def off(ap, k):
        if ap == "ICN" or not ZoneInfo or ap not in tzs:
            return 540
        try:
            t = dt.datetime.strptime(k, "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc)
            return int(t.astimezone(ZoneInfo(tzs[ap])).utcoffset().total_seconds() // 60)
        except Exception:
            return 540

    def mins(a, b):
        return int((dt.datetime.strptime(a, "%Y%m%d%H%M") - dt.datetime.strptime(b, "%Y%m%d%H%M")).total_seconds() // 60)
    H = dj.setdefault("h", {})
    for cs in list(H):                                           # 이전에 넣은 X 줄은 다시 만듦
        H[cs] = [r for r in H[cs] if r[0] != "X"]
    fill = add = bad = icn = 0
    for cs in H:                                                 # 예정(SDT~SAT)의 60%도 안 되는 비행 = 잘못 받은 착륙 시각 → 버리고 ADS-B로 다시 채움
        for r in H[cs]:
            if r[0] in ("A", "D") and r[6] is not None and r[7] is not None and r[10] and r[7] - r[6] < r[10] * 0.6:
                r[7] = None; bad += 1
    now_k = NOW.strftime("%Y%m%d%H%M")

    def pattern(rows, dep, arr):
        """같은 편 다른 날의 예정: (방향, 출발예정 UTC 시분, 예정 비행분) — 가장 흔한 것"""
        from collections import Counter
        c = Counter((r[0], r[1][8:], r[10]) for r in rows if r[0] in ("A", "D") and r[2] == dep and r[3] == arr and r[10])
        return c.most_common(1)[0][0] if c else None
    def K(t):
        return dt.datetime.strptime(t, "%Y%m%d%H%M")

    def trips(legs):
        """같은 기체·같은 편명 구간을 '한 번의 운항'으로 묶음: 인천에서 새로 출발하거나, 기체가 바뀌거나, 18시간 넘게 쉬면 새 운항.
        이륙을 못 보고 출발 공항을 '인천'으로 추정한 구간은 앞 구간이 내린 공항에서 출발한 것으로 고침"""
        out, prev = [], None
        for lg in sorted(legs, key=lambda x: x[3]):
            reg, dep, arr, o, n, q = lg
            if o > now_k:
                continue
            gap = (K(o) - K(prev[4])).total_seconds() / 3600 if prev else 99
            if prev and prev[0] == reg and gap <= 18 and prev[2] not in ("ICN", "?") and "d" in q and dep in ("ICN", "?"):
                dep = prev[2]
            lg = [reg, dep, arr, o, n, q]
            if not out or prev[0] != reg or gap > 18 or dep == "ICN" or prev[2] == "ICN":
                out.append([])
            out[-1].append(lg); prev = lg
        return out

    def chain(trip, base):
        return [[d_, a_, None if "o" in q_ else mins(o_, base), None if "n" in q_ else mins(n_, base)] for _, d_, a_, o_, n_, q_ in trip]
    stamp = lambda t: dt.datetime.strptime(t, "%Y%m%d%H%M").strftime("%Y-%m-%dT%H:%M:00Z")
    SC = rcdoc.get("s") or {}
    for cs, legs in rc.items():
        rows = H.get(cs, [])
        sch = SC.get(cs, [])
        for trip in trips(legs):
            if all("o" in x[5] and "n" in x[5] for x in trip):
                continue                                         # 이륙·착륙을 하나도 못 본 운항은 넣지 않음
            reg = trip[0][0]
            ty = tyof.get(reg, "")
            # (1) AeroDataBox 줄이 있으면 그 줄을 채움 (같은 출발 공항 구간의 이륙이 예정 -90분~+6시간)
            hit, hl = None, None
            for lg in trip:
                hit = next((r for r in rows if r[0] in ("A", "D") and r[2] == lg[1] and -90 <= mins(lg[3], r[1]) <= 6 * 60), None)
                if hit:
                    hl = lg; break
            if hit:
                while len(hit) < 14:
                    hit.append(None if len(hit) < 12 else "")
                if ty:
                    hit[13] = ty
                fl, q = hit[12] or "", hl[5]
                if hit[6] is None and "o" not in q:
                    hit[6] = mins(hl[3], hit[1]); fl += "t"
                if hit[7] is None and "n" not in q:
                    hit[7] = mins(hl[4], hit[1]); fl += "l"
                if fl != (hit[12] or ""):
                    hit[12] = fl; fill += 1
                if len(trip) > 1:
                    hit[13:] = [hit[13], chain(trip, hit[1])]
                continue
            f0, fz = trip[0], trip[-1]
            # (2) 인천 출발: 인천공항 자료의 예정 출발(SDT)·게이트 출발로 보통 줄 (화물편 등 AeroDataBox 에 없는 편)
            sd = next((x for x in sch if x[0] == "D" and x[4] == reg and -90 <= mins(f0[3], x[1]) <= 6 * 60), None) if f0[1] == "ICN" else None
            if sd:
                std = sd[1]
                done = fz[2] == (sd[3] or fz[2]) and "n" not in fz[5]          # 최종 목적지에 내렸을 때만 착륙 시각
                row = ["D", std, "ICN", sd[3] or fz[2], 540, off(sd[3] or fz[2], fz[4]), None if "o" in f0[5] else mins(f0[3], std),
                       mins(fz[4], std) if done else None, mins(sd[2], std) if sd[2] else None, None, None, stamp(fz[4]),
                       ("" if "o" in f0[5] else "t") + ("l" if done else ""), ty]
                if len(trip) > 1 or fz[2] != row[3]:
                    row.append(chain(trip, std))
                H.setdefault(cs, []).append(row); rows = H[cs]; icn += 1
                continue
            # (3) 같은 편 다른 날 예정 시각으로 (인천 구간 하나짜리)
            pt = pattern(rows, f0[1], fz[2]) if len(trip) == 1 and "ICN" in (f0[1], fz[2]) else None
            if pt:
                std = None
                for dd in (0, -1, 1):
                    k = (K(f0[3]) + dt.timedelta(days=dd)).strftime("%Y%m%d") + pt[1]
                    if -90 <= mins(f0[3], k) <= 6 * 60:
                        std = k; break
                if std:
                    q = f0[5]
                    row = [pt[0], std, f0[1], f0[2], off(f0[1], std), off(f0[2], f0[4]), None if "o" in q else mins(f0[3], std), None if "n" in q else mins(f0[4], std),
                           None, None, pt[2], stamp(f0[4]), ("" if "o" in q else "t") + ("" if "n" in q else "l"), ty]
                    H.setdefault(cs, []).append(row); rows = H[cs]; icn += 1
                    continue
            # (4) 그 밖: X 줄 하나 = 한 번의 운항 (여러 구간이면 구간 목록). 인천 도착이면 인천공항 예정 도착(STA)·게이트 도착을 15번째 칸에
            o = f0[3]
            sa = next((x for x in sch if x[0] == "A" and x[4] == reg and -240 <= mins(fz[4], x[1]) <= 240), None) if fz[2] == "ICN" else None
            row = ["X", o, f0[1], fz[2], off(f0[1], o), off(fz[2], fz[4]), None if "o" in f0[5] else 0, None if "n" in fz[5] else mins(fz[4], o),
                   None, None, None, stamp(fz[4]), "s" + ("" if "o" in f0[5] else "t") + ("" if "n" in fz[5] else "l"), ty, chain(trip, o) if len(trip) > 1 else None]
            if sa:
                row.append([mins(sa[1], o), mins(sa[2], o) if sa[2] else None])
            elif row[14] is None:
                row.pop()
            H.setdefault(cs, []).append(row); add += 1
    for cs in H:
        H[cs].sort(key=lambda r: r[1], reverse=True)
    dj["adsb"] = "adsb.lol"
    json.dump(dj, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("dep.json: ADS-B 로 채운 편 %d · 인천 구간 추가 %d · 인천 밖 구간 %d · 잘못된 착륙 시각 버림 %d" % (fill, icn, add, bad))


def _export():
    """web/data.json 의 인천 도착편(콜사인 · 인천 도착 예정 UTC)에 출발 예정시각을 붙여 web/dep.json"""
    db = load(); purge(db)
    if not db["f"]:                                             # 캐시가 없으면 지금 배포된 것을 그대로 (이용 기간 안일 때만)
        try:
            with urllib.request.urlopen(LIVE, timeout=30) as r:
                old = json.loads(r.read().decode("utf-8"))
            if ts(old.get("fetched", "")) and (NOW - ts(old["fetched"])).total_seconds() < KEEP_H * 3600:
                json.dump(old, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
                print("dep.json: 배포된 것 유지")
                return 0
        except Exception:
            pass
        if os.path.exists(OUT):
            os.remove(OUT)
        print("dep.json: 자료 없음")
        return 0
    d = json.load(open(DATA, encoding="utf-8"))
    iata = {a.get("iata"): k for k, a in (d.get("airlines") or {}).items() if isinstance(a, dict) and a.get("iata")}
    idx = {}
    for fn, recs in db["f"].items():
        m = re.match(r"^([A-Z0-9]{2})0*(\d+[A-Z]?)$", fn)
        if m and m.group(1) in iata:
            idx.setdefault(iata[m.group(1)] + m.group(2), {}).update(recs)

    def kst(k):
        x = dt.datetime.strptime(k, "%Y%m%d%H%M") + dt.timedelta(hours=9)
        return x.isoweekday(), x.strftime("%H%M")

    def mins(a, b):
        return int((dt.datetime.strptime(a, "%Y%m%d%H%M") - dt.datetime.strptime(b, "%Y%m%d%H%M")).total_seconds() // 60)

    out = {}
    for cs, f in (d.get("flights") or {}).items():
        recs = idx.get(cs)
        if not recs or not isinstance(f, dict):
            continue
        for i in ((f.get("sch") or {}).get("inst") or []):
            if i[2] != "A":
                continue
            sta, ap = i[0], i[3]
            r = recs.get(sta) or next((recs[k] for k in recs if abs(mins(k, sta)) <= 180 and (not recs[k][2] or recs[k][2] == ap)), None)
            if r:
                # [출발예정, 시차, x, 실제이륙, 변경출발, 받은때] — 받은때: 앱이 편마다 보관 7일을 확인 (파일 전체가 아니라)
                out.setdefault(cs, {})[sta] = [r[0], r[1], "x", r[4] if len(r) > 4 else "", r[5] if len(r) > 5 else "", r[3]]
                continue
            same = sorted(k for k, v in recs.items() if (not ap or not v[2] or v[2] == ap) and kst(k) == kst(sta))
            if same:
                k = same[-1]; v = recs[k]
                dd = dt.datetime.strptime(sta, "%Y%m%d%H%M") - dt.timedelta(minutes=mins(k, v[0]))
                out.setdefault(cs, {})[sta] = [dd.strftime("%Y%m%d%H%M"), v[1], "d", "", "", v[3]]
    # 지난 1주 운항 기록: 콜사인 → [[방향, 출발예정UTC, 출발지, 도착지, 출발지시차, 도착지시차, 이륙, 착륙, 게이트출발, 게이트도착(분, 출발예정 기준)]]
    def cs_of(fn):
        m = re.match(r"^([A-Z0-9]{2})0*(\d+[A-Z]?)$", fn)
        return m and m.group(1) in iata and iata[m.group(1)] + m.group(2)

    def rel(t, base):
        return mins(t, base) if t else None
    # 기간은 날짜가 아니라 '마지막으로 받은 때 + 7일'(이용 조건). 착륙 뒤 몇 시간 안에 마지막으로 받으므로
    # 지난주 같은 요일 편이 이번 주 같은 편 출발 무렵까지 남음. 앱도 행마다 받은 때(맨 끝)로 7일을 다시 확인
    hist = {}
    now_k = NOW.strftime("%Y%m%d%H%M")
    for fn, recs in db["f"].items():
        cs = cs_of(fn)
        for sta, v in (recs.items() if cs else ()):
            v = v + [""] * (9 - len(v))
            if v[0] > now_k or not (v[4] or v[6]):
                continue
            hist.setdefault(cs, []).append(["A", v[0], v[2], "ICN", v[1], 540, rel(v[4], v[0]), rel(v[6], v[0]), rel(v[5], v[0]) if (v[4] or v[8]) else None, rel(v[7], v[0]), rel(sta, v[0]), v[3]])
    for fn, recs in (db.get("d") or {}).items():
        cs = cs_of(fn)
        for std, v in (recs.items() if cs else ()):
            if std > now_k or not (v[4] or v[6]):
                continue
            hist.setdefault(cs, []).append(["D", std, "ICN", v[0], 540, v[2], rel(v[4], std), rel(v[6], std), rel(v[5], std), rel(v[7], std), rel(v[1], std), v[3]])
    for cs in hist:
        hist[cs].sort(key=lambda r: r[1], reverse=True)
    # 해외 공항 게이트 (인천 조회에 함께 온 상대 공항 값): 콜사인 → [[방향, 인천 예정시각UTC, 해외공항, 게이트, 받은때]] — 최근 30시간·앞으로 것만
    gates, g0 = {}, (NOW - dt.timedelta(hours=30)).strftime("%Y%m%d%H%M")
    for t, io, ga, pa in (("f", "A", 9, 2), ("d", "D", 8, 0)):
        for fn, recs in (db.get(t) or {}).items():
            cs = cs_of(fn)
            for k, v in (recs.items() if cs else ()):
                if k >= g0 and len(v) > ga and v[ga] and v[pa]:
                    gates.setdefault(cs, []).append([io, k, v[pa], v[ga], v[3]])
    oldest = min((v[3] for t in ("f", "d") for recs in (db.get(t) or {}).values() for v in recs.values()), default=STAMP)
    json.dump({"generated": STAMP, "fetched": oldest, "near": db.get("near", ""), "src": "AeroDataBox", "f": out, "h": hist, "g": gates}, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("dep.json: 콜사인 %d개, %d편 · 지난 기록 %d개 %d편 · 해외 게이트 %d편" % (len(out), sum(len(v) for v in out.values()), len(hist), sum(len(v) for v in hist.values()), sum(len(v) for v in gates.values())))
    return 0


def main():
    if "--export" in sys.argv:
        return export()
    if not KEY:
        print("AeroDataBox: 키(ADB_KEY) 없음 → 건너뜀")
        return 0
    db = load(); purge(db)
    if "--probe" in sys.argv:                                  # 시험: 도착만 vs 도착+출발 요금 비교, 필드 이름·개수만 (자료는 저장하지 않음)
        now = dt.datetime.now(KST).replace(second=0, microsecond=0)
        a, b = (now - dt.timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M"), (now + dt.timedelta(hours=5, minutes=59)).strftime("%Y-%m-%dT%H:%M")
        out = []
        for d in ("Arrival", "Both"):
            LIMIT.clear(); res = call(a, b, d); time.sleep(2)
            out.append("[%s] 남은 사용량: %s" % (d, ", ".join("%s=%s" % kv for kv in sorted(LIMIT.items()))))
            for side in ("arrivals", "departures"):
                xs = res.get(side) or []
                c = lambda f: sum(1 for x in xs if f(x))
                g = lambda x, s1, s2: ((x.get(s1) or {}).get(s2) or {}).get("utc")
                out.append("  %s %d건 · 출발필드 %s · 도착필드 %s" % (side, len(xs), sorted({k for x in xs for k in (x.get("departure") or {})}), sorted({k for x in xs for k in (x.get("arrival") or {})})))
                out.append("    dep.runway %d · dep.revised %d · arr.runway %d · arr.revised %d · arr.predicted %d · status %s" % (
                    c(lambda x: g(x, "departure", "runwayTime")), c(lambda x: g(x, "departure", "revisedTime")),
                    c(lambda x: g(x, "arrival", "runwayTime")), c(lambda x: g(x, "arrival", "revisedTime")), c(lambda x: g(x, "arrival", "predictedTime")),
                    sorted({x.get("status") for x in xs})))
        print("\n".join(out))
        os.makedirs(os.path.join(ROOT, "probe", "adb"), exist_ok=True)
        open(os.path.join(ROOT, "probe", "adb", "probe.txt"), "w", encoding="utf-8").write("\n".join(out) + "\n")
        return 0
    if "--sample" in sys.argv:                                 # 시험: 12시간 창 1번만 받고 응답 앞부분 저장 (키는 저장하지 않음)
        now = dt.datetime.now(KST).replace(second=0, microsecond=0)
        res = call(now.strftime("%Y-%m-%dT%H:%M"), (now + dt.timedelta(hours=11, minutes=59)).strftime("%Y-%m-%dT%H:%M"))
        arr = res.get("arrivals") or []
        ok = [x for x in arr if ((x.get("departure") or {}).get("scheduledTime") or {}).get("utc")]
        print("필드:", sorted({k for x in arr[:5] for k in (x.get("departure") or {})}))      # 자료 자체는 저장·출력하지 않음 (보관 조건)
        print("출발 예정시각 있는 편 %d / %d" % (len(ok), len(arr)))
        print("남은 사용량:", ", ".join("%s=%s" % kv for kv in sorted(LIMIT.items())))
        print("시험 호출: 도착편 %d건" % len(arr))
        return 0
    last, near = ts(db.get("checked") or ""), ts(db.get("near") or "")
    if "--force" in sys.argv or not last or (NOW - last).total_seconds() >= EVERY_H * 3600:
        if fetch(db):                                            # 7일치 (첫 창이 '앞으로 12시간'이라 실제 이륙시각도 함께)
            db["checked"] = db["near"] = STAMP
    elif not near or (NOW - near).total_seconds() >= NEAR_H * 3600:
        left = db.get("units_left")
        if left is not None and left < UNITS_FLOOR:
            print("AeroDataBox: 남은 units %s → 실제 이륙시각 받기 쉼" % left)
        elif fetch(db, days=0, back=6, direction="Both"):         # 6시간 전 ~ 6시간 뒤 도착·출발편 1번 (지난 1주 기록 · 실제 이륙)
            db["near"] = STAMP
    else:
        print("AeroDataBox: 예정 %.1f시간 전 · 실제 이륙 %.1f시간 전에 받음 → 건너뜀" % ((NOW - last).total_seconds() / 3600, (NOW - near).total_seconds() / 3600))
    if units_left() is not None:
        db["units_left"] = units_left()
    os.makedirs(os.path.dirname(RAW), exist_ok=True)
    json.dump(db, open(RAW, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
