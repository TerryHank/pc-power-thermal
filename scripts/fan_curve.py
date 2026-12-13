#!/usr/bin/env python3
"""Offline multichannel fan-curve simulator. Never writes to hardware."""
import argparse
import json
import math
from pathlib import Path
from probe import save, num


def validate(cfg):
    if cfg.get("units") not in ("rpm","percent","pwm_255"):
        raise ValueError("Declare units explicitly")
    points=cfg["points"]
    if not cfg.get("sensor") or not isinstance(points,list) or len(points)<2:
        raise ValueError("Choose a sensor and at least two breakpoints")
    limits=cfg["channels"]
    if not isinstance(limits,list) or not limits:
        raise ValueError("No fan channels")
    for channel in limits:
        low,high=channel["min"],channel["max"]
        if not all(type(v) in (int,float) and math.isfinite(v) for v in (low,high)):
            raise ValueError("Channel limits must be finite")
        if not 0 < low <= high or high > {"percent":100,"pwm_255":255,"rpm":math.inf}[cfg["units"]]:
            raise ValueError("Use manufacturer-confirmed, nonzero channel bounds")
    previous=-math.inf
    for row in points:
        if len(row)!=len(limits)+1 or not all(type(v) in (int,float) and math.isfinite(v) for v in row):
            raise ValueError("Expected temperature and one numeric target per channel")
        if row[0]<=previous:
            raise ValueError("Temperatures must strictly increase")
        previous=row[0]
        for target,ch in zip(row[1:],limits):
            if not ch["min"]<=target<=ch["max"]:
                raise ValueError("Requested value exceeds declared channel bounds")
    for a,b in zip(points,points[1:]):
        if any(x>y for x,y in zip(a[1:],b[1:])):
            raise ValueError("Do not slow down as temperature rises")
    h=cfg.get("cooling_hysteresis_c",0)
    if type(h) not in (int,float) or not math.isfinite(h) or h<0:
        raise ValueError("Invalid hysteresis")
    return cfg


def interpolate(points,t):
    if t<=points[0][0]:
        return points[0][1:]
    for a,b in zip(points,points[1:]):
        if t<=b[0]:
            ratio=(t-a[0])/(b[0]-a[0])
            return [round(x+(y-x)*ratio,2) for x,y in zip(a[1:],b[1:])]
    return points[-1][1:]


def simulate(cfg,temperatures):
    validate(cfg)
    last=None
    for s in temperatures:
        t=num(s)
        if t is None:
            last=None
            yield dict(input_c=None,action="release_to_oem",targets=None)
            continue
        # Heating is immediate. Only a fall uses hysteresis.
        last=t if last is None else max(t,min(last,t+cfg.get("cooling_hysteresis_c",0)))
        yield dict(input_c=t,control_c=last,targets=interpolate(cfg["points"],last),action="preview")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("curve",type=Path)
    p.add_argument("temperatures",nargs="+",help="Temperatures in C; missing simulates unavailable input")
    args=p.parse_args()
    try:
        cfg=json.loads(args.curve.read_text(encoding="utf-8-sig"))
        save(dict(simulation=True,sensor=cfg["sensor"],units=cfg["units"],
                  channels=[i["name"] for i in cfg["channels"]],
                  points=list(simulate(cfg,args.temperatures))),None)
    except (ValueError,KeyError,TypeError,OSError) as e:
        p.error(str(e))


if __name__=="__main__":
    main()
