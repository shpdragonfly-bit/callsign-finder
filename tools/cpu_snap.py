"""
중계 PC CPU 사용 점검: 실행될 때마다(기번 수집 10분 주기) 프로세스별 누적 CPU 시간을 저장하고,
직전 기록과의 차이로 '그 사이 평균 CPU %'를 계산해 private\\cpu_snap.log 에 상위 항목을 남김.
  - PC 에만 남김 (GitHub 에 올리지 않음)
  - 한 번에 1~2초 걸리는 가벼운 작업
"""
import datetime as dt, json, os, re, subprocess, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREV = os.path.join(ROOT, "private", "cpu_snap.json")
LOGF = os.path.join(ROOT, "private", "cpu_snap.log")
PS = ("$c=(Get-CimInstance Win32_ComputerSystem).NumberOfLogicalProcessors;"
      "$o=(Get-CimInstance Win32_OperatingSystem);"
      "$p=Get-Process | Select-Object Id,ProcessName,@{n='C';e={[math]::Round($_.CPU,1)}},@{n='M';e={[int]($_.WorkingSet64/1MB)}};"
      "@{cores=$c;free=[int]($o.FreePhysicalMemory/1024);total=[int]($o.TotalVisibleMemorySize/1024);p=$p} | ConvertTo-Json -Depth 3 -Compress")


def _write(lines):
    old = open(LOGF, encoding="utf-8").read().splitlines()[-3000:] if os.path.exists(LOGF) else []
    open(LOGF, "w", encoding="utf-8").write("\n".join(old + lines) + "\n")


def snap(extra=""):
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    d = json.loads(r.stdout)
    now = time.time()
    cur = {"%s:%s" % (x["ProcessName"], x["Id"]): [x["ProcessName"], x.get("C") or 0, x.get("M") or 0] for x in d["p"]}
    prev = json.load(open(PREV, encoding="utf-8")) if os.path.exists(PREV) else None
    json.dump({"t": now, "p": cur}, open(PREV, "w", encoding="utf-8"))
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    mem = "메모리 여유 %d/%d MB" % (d["free"], d["total"])
    if not prev:
        _write(["%s 첫 기록 · 코어 %d · %s %s" % (stamp, d["cores"], mem, extra)])
        return
    el = now - prev["t"]
    by, one = {}, []
    for k, (n, c, m) in cur.items():
        p = prev["p"].get(k)
        dc = c - (p[1] if p else 0)
        if dc < 0:
            continue
        if n != "Idle" and dc / el >= 0.3:                      # 코어 1개의 30% 이상을 쓴 개별 프로세스
            one.append((dc / el * 100, n, k.rsplit(":", 1)[1], "" if p else " (새로 뜸)"))
        a = by.setdefault(n, [0.0, 0, 0])
        a[0] += dc; a[1] += m; a[2] += 1
    tot = sum(a[0] for n, a in by.items() if n != "Idle")
    top = sorted(((a[0], n, a[1], a[2]) for n, a in by.items() if n != "Idle"), reverse=True)[:12]
    pct = lambda s: 100.0 * s / (el * d["cores"])
    lines = ["%s 지난 %.0f분 평균 CPU %.0f%% · 코어 %d · %s %s" % (stamp, el / 60, pct(tot), d["cores"], mem, extra)]
    lines += ["    %5.1f%%  %-28s %5d MB  x%d" % (pct(s), n[:28], m, k) for s, n, m, k in top if pct(s) >= 0.3]
    cmd = {}
    if one:                                                     # 어떤 python 인지 구분: 스크립트 파일 이름만 (인자는 남기지 않음)
        try:
            q = "Get-CimInstance Win32_Process -Filter '%s' | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress" % " or ".join("ProcessId=%s" % x[2] for x in one)
            o = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", q], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            j = json.loads(o)
            for x in j if isinstance(j, list) else [j]:
                m = re.search(r"([^\\/\s\"]+\.py)\b", x.get("CommandLine") or "") or re.search(r"\s-m\s+([\w.]+)", x.get("CommandLine") or "")
                cmd[str(x["ProcessId"])] = m.group(1) if m else ""
        except Exception:
            pass
    lines += ["    코어1개 %3.0f%%  %s pid %s %s%s" % (c, n, i, cmd.get(i, ""), w) for c, n, i, w in sorted(one, reverse=True)[:8]]
    _write(lines)


if __name__ == "__main__":
    snap()
