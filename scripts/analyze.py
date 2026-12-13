#!/usr/bin/env python3
"""Read probe JSON, normalized CSV, or legacy panel JSON. No machine access."""
import argparse
import bisect
import csv
import datetime as dt
import json
import re
from pathlib import Path
from statistics import mean, median
from probe import save, num

ALIASES = {
    "w": "package_w", "pkg": "package_w", "sys": "platform_w",
    "temp": "cpu_sensor_c", "cpu": "cpu_sensor_c", "hinge": "hinge_c",
    "board": "soc_sensor_c", "soc": "soc_sensor_c", "use": "load_pct",
    "load": "load_pct", "peak": "peak_ghz", "mean": "mean_ghz", "avg": "mean_ghz",
    "pl": "pl1", "hot": "core_thermal", "other": "electrical_or_other",
    "pr": "oem_profile", "policy": "oem_profile", "rate": "work_per_s",
}
FLAGS = ("pl1", "pl2", "core_thermal", "electrical_or_other", "platform_pl1")
FIELDS = ("package_w", "platform_w", "input_w", "firmware_pl1_w", "msr_pl1_w",
          "mmio_pl1_w", "dtt_pl1_w", "dtt_avg_w", "load_pct", "cpu_sensor_c",
          "soc_sensor_c", "hinge_c", "reported_mhz", "peak_ghz", "mean_ghz",
          "work_per_s", "battery_charge_w", "battery_discharge_w")


def clock(text):
    """Return seconds in the supplied clock's own timezone, without silently converting to UTC."""
    m = re.search(r"(?:^|[ T])(\d{2}):(\d{2}):(\d{2}(?:\.\d+)?)", text)
    if not m:
        raise ValueError("Missing local HH:MM:SS in timestamp")
    h, minute, sec = map(float, m.groups())
    if h >= 24 or minute >= 60 or sec >= 60:
        raise ValueError("Invalid timestamp")
    return 3600*h + 60*minute + sec


def read_rows(path, phase=None):
    raw = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".csv":
        samples = list(csv.DictReader(raw.splitlines()))
        info = {}
    else:
        data = json.loads(raw)
        samples = data.get("samples") if isinstance(data, dict) else data
        info = data.get("meta", {}) if isinstance(data, dict) else {}
    if not isinstance(samples, list) or not all(isinstance(v, dict) for v in samples):
        raise ValueError("Expected an array of sample objects")
    rows = []
    for v in samples:
        if phase is not None and v.get("phase") != phase:
            continue
        r = dict(v)
        for old, new in ALIASES.items():
            if old in r:
                r.setdefault(new, r[old])
        stamp = str(r.get("at") or r.get("time") or "")
        if stamp:
            r["at"] = stamp
        t = num(r.get("elapsed_s"))
        if t is None:
            parsed = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("Use elapsed_s or an ISO timestamp with an offset")
            t = parsed.timestamp()
        if rows and rows[-1]["_t"] >= t:
            raise ValueError("Non-increasing time. Separate runs and remove duplicated samples.")
        r["_t"] = t
        rows.append(r)
    if not rows:
        raise ValueError("No matching samples")
    return rows, info


def match_dtt(rows, file, tolerance):
    # Multiple providers may report the same event. Match nearest event, never by row number.
    if not all(r.get("at") for r in rows):
        raise ValueError("DTT matching requires an absolute timestamp on every sample")
    if rows[-1]["_t"]-rows[0]["_t"] >= 86400:
        raise ValueError("Split multi-day captures before matching time-only ETW logs")
    points = {}
    prior = None
    day = 0
    with file.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if "PLCalculator Version" not in line:
                continue
            t = clock(line)
            if prior is not None and prior-t > 43200:
                day += 86400
            prior = t
            fields = dict(re.findall(r"\b(ActualPL1|AveragePower|TDP|SEN9_TripPoint|SEN9_PL1Min|SEN9_PL1Max)\s*=\s*(\d+)\b",line))
            if "ActualPL1" not in fields:
                continue
            points[t+day] = fields
    if not points:
        raise ValueError("No numeric DTT ActualPL1 records")
    times = sorted(points)
    if times[-1]-times[0] >= 86400:
        raise ValueError("DTT clock is ambiguous across multiple days")
    skews = []
    base = clock(rows[0]["at"])
    for row in rows:
        local = clock(row["at"])
        target = base + row["_t"]-rows[0]["_t"]
        if abs((local-target+43200) % 86400 - 43200) > max(1,tolerance):
            raise ValueError("Local timestamps and elapsed_s disagree")
        best = None
        for shift in (-86400, 0, 86400):
            x = target + shift
            idx = bisect.bisect_left(times, x)
            for when in times[max(0,idx-1):idx+1]:
                pair = abs(x-when),when
                if best is None or pair < best:
                    best = pair
        if best is None or best[0] > tolerance:
            continue
        skews.append(best[0])
        fields = points[best[1]]
        for key,label in (("ActualPL1","dtt_pl1_w"), ("AveragePower","dtt_avg_w"),
                          ("TDP","dtt_base_w"), ("SEN9_PL1Min","sen9_min_w"), ("SEN9_PL1Max","sen9_max_w")):
            if key in fields:
                row[label] = int(fields[key])/1000
        if "SEN9_TripPoint" in fields:
            row["sen9_target_c"] = (int(fields["SEN9_TripPoint"])-2732)/10
    if not skews:
        raise ValueError("No aligned samples. Check clock, date, time zone and phase.")
    return {"matched":len(skews), "total":len(rows), "max_skew_s":round(max(skews),4),
            "event_reuse_possible":True}


def stats(series):
    return {"n":len(series),"mean":round(mean(series),3),"median":round(median(series),3),
            "min":min(series),"max":max(series)}


def summary(rows, seconds, threshold):
    duration = rows[-1]["_t"] - rows[0]["_t"]
    gaps = [b["_t"]-a["_t"] for a,b in zip(rows,rows[1:])]
    final = [r for r in rows if rows[-1]["_t"]-r["_t"] < seconds]
    warnings = []
    metrics = {}
    keys = {k for r in rows for k in r}
    for k in sorted(keys):
        if k not in FIELDS and not k.endswith(("_rpm","_pct","_w","_c","_a","_v","_mhz")):
            continue
        s = [num(r.get(k)) for r in rows]
        v = [x for x in s if x is not None]
        if v:
            tail = [x for r in final if (x:=num(r.get(k))) is not None]
            metrics[k] = dict(stats(v), last_mean=round(mean(tail),3) if tail else None,
                              last_n=len(tail), missing=len(s)-len(v))
    flags = {}
    for k in FLAGS:
        valid = [v for r in rows if (v:=num(r.get(k))) in (0,1)]
        if valid:
            flags[k] = {"active":int(sum(valid)),"valid":len(valid),
                        "sample_pct":round(100*mean(valid),2)}
    if duration < seconds:
        warnings.append("Tail window incomplete. No sustained-power conclusion.")
    if gaps and max(gaps) > 2.5*median(gaps):
        warnings.append("Sampling gaps. Arithmetic means are not time-weighted.")
    if "package_w" not in metrics:
        warnings.append("CPU package watts unavailable. Do not substitute limits, battery power or frequency.")
    if len({r.get("ac_online") for r in rows if r.get("ac_online") is not None})>1:
        warnings.append("Power source changed. Split this run before comparing.")
    states = {}
    for field in ("plan","oem_profile","ac_online","phase","ctdp_level","msr","mmio"):
        seq = list(dict.fromkeys(r[field] for r in rows if r.get(field) is not None))
        if seq:
            states[field] = seq
    if any(len(states.get(k,[]))>1 for k in ("plan","oem_profile","phase","ctdp_level")):
        warnings.append("Mixed profiles or phases. Inspect transitions and split the run.")
    result = {"samples":len(rows),"duration_s":round(duration,3),"tail_s":seconds,
              "tail_complete":duration>=seconds,"max_gap_s":round(max(gaps,default=0),3),
              "states":states,"metrics":metrics,"flags":flags,"warnings":warnings}
    if threshold is not None and "package_w" in metrics:
        v = [num(r.get("package_w")) for r in final]
        valid = [x for x in v if x is not None]
        result["threshold"] = {"w":threshold,"tail_valid":len(valid),
            "tail_above":sum(x>threshold for x in valid),
            "tail_all_samples_above":all(x>threshold for x in valid)
                if duration>=seconds and len(valid)==len(final) and not warnings else None}
    together=[r for r in rows if num(r.get("package_w")) is not None and num(r.get("dtt_pl1_w")) is not None]
    if together:
        result["paired_dtt"]={"n":len(together), "allowance_w":stats([float(r["dtt_pl1_w"]) for r in together]),
              "package_w":stats([float(r["package_w"]) for r in together]),
              "note":"An allowance gap alone does not identify the limiting controller."}
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("file",type=Path)
    p.add_argument("--compare",type=Path)
    p.add_argument("--phase",help="filter both files by exact phase")
    p.add_argument("--tail",type=float,default=60)
    p.add_argument("--above",type=float,help="strictly greater than these package watts")
    p.add_argument("--dtt",type=Path,help="first trace's same-clock Intel PLCalculator text log")
    p.add_argument("--compare-dtt",type=Path)
    p.add_argument("--skew",type=float,default=0.65)
    p.add_argument("--out")
    a=p.parse_args()
    if num(a.tail) is None or num(a.skew) is None or a.tail<=0 or a.skew<0 or (a.above is not None and num(a.above) is None):
        p.error("Invalid numeric option")
    if a.compare_dtt and not a.compare:
        p.error("--compare-dtt requires --compare")
    try:
        data={}
        meta=[]
        for k,path,etw in (("a",a.file,a.dtt),("b",a.compare,a.compare_dtt)):
            if path is None:
                continue
            rows,info=read_rows(path,a.phase)
            meta.append(info)
            match=match_dtt(rows,etw,a.skew) if etw else None
            data[k]=summary(rows,a.tail,a.above)
            if match:
                data[k]["alignment"]=match
        if a.compare:
            left,right=data["a"]["metrics"],data["b"]["metrics"]
            data["delta_b_minus_a"]={k:round(right[k]["last_mean"]-left[k]["last_mean"],3)
                for k in sorted(left.keys() & right.keys())
                if left[k]["last_mean"] is not None and right[k]["last_mean"] is not None}
            data["review"]=["Descriptive deltas only. Check workload, ambient temperature, source and coverage."]
            for key in ("vendor","model","firmware","package_source","workload","cpu"):
                if meta[0].get(key)!=meta[1].get(key):
                    data["review"].append("Mismatch: "+key)
        save(data,a.out)
    except (ValueError,KeyError,TypeError,OSError) as e:
        p.error(str(e))


if __name__ == "__main__":
    main()
