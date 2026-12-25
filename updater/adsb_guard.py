"""adsb.lol 호출 공용 창구 (PC 전용 · 기번 수집 fleet.py 와 주기 위치 따라가기 park_pc.py 가 같이 씀)

  · 429(요청 너무 많음)를 받으면 private/adsb_block.json 에 '이 시각까지 쉬기'를 적고, 그동안 두 작업 모두 부르지 않음
    - 서버가 Retry-After 를 주면 그대로, 없으면 30분 → 쉬고 나서 또 429 면 두 배씩(최대 6시간)
    - 쉬는 동안 계속 부르면 제한이 더 길어지는 것으로 보여서(2026-12 하루 대부분 429) 만든 장치
  · 하루 호출 수를 private/adsb_count.json 에 날짜(UTC)별로 셈 → 한도 추정용
  · 429 응답 머리글(Retry-After · X-RateLimit-*)은 처음 몇 번만 기록
"""
import datetime as dt, json, os, time, urllib.error, urllib.request

PRIV = os.environ.get("ADSB_PRIV") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "private")
BLOCK = os.path.join(PRIV, "adsb_block.json")
COUNT = os.path.join(PRIV, "adsb_count.json")
UA = "callsign-finder/1.0 (personal, non-commercial; github.com/shpdragonfly-bit/callsign-finder)"


class Blocked(Exception):
    pass


def _load(p, d):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return d


def _dump(o, p):
    try:
        tmp = p + ".tmp"
        json.dump(o, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass


def blocked_until():
    b = _load(BLOCK, {})
    u = b.get("until", 0)
    return u if u > time.time() else 0


def _hdr(h):
    try:
        rem, rst = h.get("x-ratelimit-remaining"), h.get("x-ratelimit-reset")
        if rem is not None and rst is not None:
            return int(str(rem).split(",")[0].strip()), int(str(rst).split(",")[0].strip())
    except Exception:
        pass
    return None


def left():
    """(남은 횟수, 초기화까지 초) — 모르면 None"""
    b = _load(BLOCK, {})
    r = b.get("rem")
    if not r or r[2] + r[1] < time.time():
        return None
    return r[0], r[2] + r[1] - time.time()


def reserve():
    """10분 수집이 초기화 때까지 쓸 몫 (+여유 5)"""
    l = left()
    return (int(l[1] // 600) + 1 + 5) if l else 0


def _count(who, code):
    c = _load(COUNT, {})
    day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    d = c.setdefault(day, {})
    k = "%s_%s" % (who, code)
    d[k] = d.get(k, 0) + 1
    for old in sorted(c)[:-10]:
        c.pop(old, None)
    _dump(c, COUNT)


def get(path, who="fleet", timeout=30):
    """path 예: '/v2/reg/HL7xxx,HL8xxx'. 쉬는 중이면 Blocked, 429 면 쉬기 기록 후 Blocked"""
    if blocked_until():
        raise Blocked()
    req = urllib.request.Request("https://api.adsb.lol" + path, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8") or "{}")
            hv = _hdr(r.headers)
        _count(who, 200)
        b = _load(BLOCK, {})
        b["n"] = 0                                              # 쉰 뒤 정상 → 다음 쉬기는 다시 30분부터
        if hv:
            b["rem"] = [hv[0], hv[1], time.time()]              # 남은 횟수 · 초기화까지 초 · 받은 시각
        _dump(b, BLOCK)
        return data
    except urllib.error.HTTPError as e:
        _count(who, e.code)
        if e.code == 429:
            b = _load(BLOCK, {})
            ra = (e.headers.get("Retry-After") or "").strip() if e.headers else ""
            n = int(b.get("n", 0)) + 1
            hv = _hdr(e.headers) if e.headers else None
            wait = int(ra) if ra.isdigit() else (hv[1] + 120 if hv and hv[1] > 0 else min(1800 * 2 ** (n - 1), 6 * 3600))
            if hv:
                b["rem"] = [0, hv[1], time.time()]
            b.update({"until": time.time() + wait, "n": n, "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M"), "who": who})
            hl = b.setdefault("hdr", [])
            if len(hl) < 5 and e.headers:
                hl.append({k: v for k, v in e.headers.items() if k.lower().startswith(("retry", "x-rate", "ratelimit", "cf-", "server", "date"))})
            _dump(b, BLOCK)
            raise Blocked()
        raise
