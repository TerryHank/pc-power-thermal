#!/usr/bin/env python3
"""Preview or briefly try a listed OS profile. Explicit --apply and a new journal are required to change anything."""
import argparse
import datetime
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time
from probe import text

GUID = r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b"


class Profiles:
    def __init__(self):
        self.system = platform.system()
        if self.system == "Windows":
            self.program = str(Path(os.environ["SystemRoot"]) / "System32/powercfg.exe")
        elif self.system == "Linux":
            self.value = Path("/sys/firmware/acpi/platform_profile")
            self.options = self.value.with_name("platform_profile_choices")
            if "microsoft" in platform.release().lower() or not self.options.is_file():
                raise ValueError("No host ACPI profile interface here. Keep the current policy.")
        else:
            raise ValueError("No generic write adapter. Consult the OEM power-mode controls.")

    def guids(self, *args):
        result = subprocess.run([self.program, *args], check=True, timeout=12, capture_output=True)
        return re.findall(GUID, result.stdout.decode("ascii", "ignore").lower())

    def current(self):
        if self.system == "Windows":
            active = self.guids("/getactivescheme")
            if len(active) != 1:
                raise ValueError("Ambiguous Windows scheme")
            return active[0]
        return text(self.value)

    def choices(self):
        if self.system == "Windows":
            return self.guids("/list")
        return (text(self.options) or "").split()

    def set(self, target):
        if target not in self.choices():
            raise ValueError("Target no longer offered by this system")
        if self.system == "Windows":
            self.guids("/setactive", target)
        else:
            # Use an existing kernel attribute only. Do not create or edit a regular file.
            with self.value.open("r+", encoding="ascii") as out:
                out.write(target+"\n")
                out.flush()


def trial(device, target, seconds, audit, wait=time.sleep):
    before = device.current()
    choices = device.choices()
    if not before or before not in choices or target not in choices or target == before:
        raise ValueError("Need two distinct listed policies including a recoverable original")
    audit("before", original=before, requested=target, duration_s=seconds)
    if device.current()!=before:
        raise RuntimeError("State changed before trial")
    try:
        device.set(target)
        observed=device.current()
        audit("after_request", observed=observed)
        if observed!=target:
            raise RuntimeError("Requested profile was not observed")
        wait(seconds)
        last=device.current()
        audit("end", observed=last)
        if last!=target:
            raise RuntimeError("Profile changed during the trial")
    finally:
        current=device.current()
        if current==target:
            device.set(before)
            restored=device.current()
            audit("restore", observed=restored)
            if restored!=before:
                raise RuntimeError("Restore failed. Consult the first line of the journal")
        elif current!=before:
            audit("external_change_preserved", observed=current)
            raise RuntimeError("A third profile is active; no competing write attempted")
        else:
            audit("already_original", observed=before)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--target")
    p.add_argument("--seconds", type=float)
    p.add_argument("--journal",type=Path)
    p.add_argument("--apply",action="store_true")
    args=p.parse_args()
    try:
        d=Profiles()
        print(json.dumps(dict(current=d.current(), choices=d.choices(), requested=args.target, apply=args.apply)))
        if not args.apply:
            return
        if not args.target or not args.journal or not args.seconds or not math.isfinite(args.seconds) or args.seconds<=0:
            p.error("A trial needs --target, positive --seconds and --journal")
        with args.journal.open("x",encoding="utf-8") as log:
            def audit(event,**fields):
                stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
                log.write(json.dumps(dict(at=stamp,event=event,**fields))+"\n")
                log.flush()
                os.fsync(log.fileno())
            trial(d,args.target,args.seconds,audit)
        print("Original policy verified.")
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as e:
        p.error(str(e))
    except KeyboardInterrupt:
        print("Interrupted. Check journal and current policy.",file=sys.stderr)
        return 130


if __name__=="__main__":
    sys.exit(main())
