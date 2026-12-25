"""대한항공 월별 운항 계획 CSV → 편별 요약 plan.json (PC 전용, 원본 CSV 는 PC 에만)

  · 읽는 곳: config\\local.env 의 PLAN_DIR (없으면 아래 기본 폴더) 안의 *.csv 전부
    열: 대상 월, 목적지, 목적지 이름, 편명, 기종, 기종 코드, 도착 공항, 출발 시각, 운항 요일, 주 운항 횟수, 운항 주 수, 상태, 마지막 변경
    (한 줄 = 그 달 인천 출발편 하나의 주간 패턴. 파일 이름이 아니라 '대상 월' 열로 구분, 같은 달은 나중에 바뀐 파일이 우선)
  · 쓰는 곳: fleet 브랜치 plan.json (fleet_pc.py 가 다른 수집 파일과 함께 올림)
    {"src": "...", "at": "YYYY-MM-DD", "months": ["2027-01", ...],
     "f": {"KAL647": {"d": "SIN", "m": {"2027-01": ["1", "0130", ["B789"]], ...}}}}
      m[월] = [운항 요일(1=월…7=일), 인천 출발 시각(KST HHMM), 기종(ICAO), 1(그 달에 한 주만 운항할 때만)]
  · 지난 달은 뺌. 시각·요일·기종 말고 다른 열(목적지 이름 등)은 올리지 않음
"""
import csv, datetime as dt, glob, json, os

DEFAULT_DIR = r"C:\Users\shpark_server1\webdata_collector\output\koreanair.com"
WD = {"월": "1", "화": "2", "수": "3", "목": "4", "금": "5", "토": "6", "일": "7"}
# 항공사 예약 화면의 IATA 기종 코드 → 앱이 쓰는 ICAO 코드
TY = {"223": "BCS3", "321": "A321", "32Q": "A21N", "333": "A333", "359": "A359", "388": "A388",
      "74H": "B748", "772": "B772", "773": "B773", "77W": "B77W", "781": "B78X", "789": "B789",
      "73H": "B738", "73J": "B739", "739": "B739", "7M8": "B38M", "7M9": "B39M", "77L": "B77L", "74N": "B748"}
NAME = {"A220-300": "BCS3", "A321": "A321", "A321neo": "A21N", "A330-300": "A333", "A330-200": "A332", "A350-900": "A359",
        "A380-800": "A388", "B747-8I": "B748", "B777-200ER": "B772", "B777-300": "B773", "B777-300ER": "B77W",
        "B787-10": "B78X", "B787-9": "B789", "B737-800": "B738", "B737-900": "B739", "B737-900ER": "B739", "B737 MAX 8": "B38M"}


def plan_dir(root):
    p = os.path.join(root, "config", "local.env")
    try:
        for ln in open(p, encoding="utf-8-sig"):
            k, _, v = ln.strip().partition("=")
            if k.strip() == "PLAN_DIR" and v.strip():
                return v.strip().strip('"')
    except Exception:
        pass
    return DEFAULT_DIR


def build(src_dir, out_path, log=print):
    files = sorted(glob.glob(os.path.join(src_dir, "*.csv")), key=os.path.getmtime)   # 오래된 파일부터 → 같은 달은 새 파일이 덮어씀
    if not files:
        return False
    now_m = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=9)).strftime("%Y-%m")
    by_m, unk = {}, set()
    for fpath in files:
        try:
            rows = list(csv.DictReader(open(fpath, encoding="utf-8-sig")))
        except UnicodeDecodeError:
            rows = list(csv.DictReader(open(fpath, encoding="cp949")))
        cur = {}
        for r in rows:
            m, fl = (r.get("대상 월") or "").strip(), (r.get("편명") or "").strip().upper()
            if len(m) != 7 or not fl.startswith("KE") or m < now_m:
                continue
            num = "".join(c for c in fl[2:] if c.isdigit())
            if not num:
                continue
            cs = "KAL" + str(int(num))
            codes = [c.strip() for c in (r.get("기종 코드") or "").split(",") if c.strip()]
            names = [c.strip() for c in (r.get("기종") or "").split(",") if c.strip()]
            tys = []
            for i, c in enumerate(codes or names):
                t = TY.get(c) or NAME.get(names[i] if i < len(names) else c)
                if not t:
                    unk.add(c); continue
                if t not in tys:
                    tys.append(t)
            wd = "".join(sorted({WD[ch] for ch in (r.get("운항 요일") or "") if ch in WD}))
            hm = (r.get("출발 시각") or "").replace(":", "").strip()[:4]
            x = cur.setdefault(m, {}).setdefault(cs, {"d": (r.get("도착 공항") or r.get("목적지") or "").strip()[:3], "w": set(), "t": hm, "ty": [], "n": 0})
            wk = (r.get("운항 주 수") or "").strip()
            x["n"] = max(x["n"], int(wk) if wk.isdigit() else 9)          # 9 = 모름
            x["w"] |= set(wd)
            x["ty"] += [t for t in tys if t not in x["ty"]]
        for m, v in cur.items():                      # 이 파일에 있는 달은 통째로 바꿈
            by_m[m] = v
    if unk:
        log("운항 계획: 모르는 기종 코드 %s (plan_pc.py TY 에 추가 필요)" % ", ".join(sorted(unk)))
    f = {}
    for m in sorted(by_m):
        for cs, x in by_m[m].items():
            e = f.setdefault(cs, {"d": x["d"], "m": {}})
            e["m"][m] = ["".join(sorted(x["w"])), x["t"], x["ty"]] + ([1] if x["n"] == 1 else [])
    at = dt.datetime.fromtimestamp(max(os.path.getmtime(p) for p in files)).strftime("%Y-%m-%d")
    doc = {"src": "대한항공 월별 운항 계획 (인천 출발)", "at": at, "months": sorted(by_m), "f": dict(sorted(f.items()))}
    txt = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    old = open(out_path, encoding="utf-8").read() if os.path.exists(out_path) else ""
    if old != txt:
        open(out_path, "w", encoding="utf-8").write(txt)
        log("운항 계획: %s · %d편 (%s 자료)" % (", ".join(doc["months"]), len(f), at))
    return True


if __name__ == "__main__":                            # 시험: python tools/plan_pc.py <CSV 폴더> <출력 파일>
    import sys
    build(sys.argv[1], sys.argv[2])
