#!/usr/bin/env python3
"""Portable read-only sampling, Python 3.9+ standard library. No network calls."""
import argparse
import csv
import datetime as dt
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time

SCHEMA = "pc-power-thermal/1"
HERE = Path(__file__).resolve().parent


def text(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def num(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def command(args, timeout=10):
    try:
        return subprocess.run(args, capture_output=True, check=True, timeout=timeout,
                              encoding="utf-8", errors="replace").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def save(data, path):
    content = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if path:
        with Path(path).open("x", encoding="utf-8") as stream:
            stream.write(content)
    else:
        print(content, end="")


def tag(value):
    return re.sub(r"[^a-zA-Z0-9_.-]", "_", str(value)).strip("_") or "unknown"


def power_delta(previous, energy, secs, rollover):
    """microjoules -> average watts. At most one wrap within a short interval."""
    if previous is None or energy is None or secs <= 0:
        return None
    delta = energy - previous
    if delta < 0:
        if not rollover or previous > rollover or previous < 0.75 * rollover or energy > 0.25 * rollover:
            return None
        delta += rollover
    return round(delta / 1e6 / secs, 4)


def supply(row, path):
    kind = text(path / "type")
    name = tag(path.name)
    if kind == "Battery":
        state = text(path / "status")
        row[name + "_status"] = state
        for attr, unit, div in (("capacity", "_pct", 1), ("power_now", "_power_w", 1e6),
                                ("voltage_now", "_v", 1e6), ("current_now", "_a", 1e6)):
            raw = num(text(path / attr))
            if raw is not None:
                row[name + unit] = raw / div
    elif kind in {"Mains", "USB", "USB_C", "USB_PD", "USB_PD_DRP", "USB_CDP", "USB_DCP", "Wireless"}:
        online = num(text(path / "online"))
        if online is not None:
            row[name + "_online"] = online > 0
            row["ac_online"] = row.get("ac_online", False) or online > 0
        for attr, suffix in (("voltage_now", "_v"), ("current_now", "_a"), ("power_now", "_w"),
                             ("current_max", "_limit_a"), ("voltage_max", "_limit_v")):
            val = num(text(path / attr))
            if val is not None:
                row[name + suffix] = val / 1e6


class Linux:
    def __init__(self, root=Path("/")):
        self.root = root
        self.sys = root / "sys"
        self.history = {}
        self.proc = None
        self.rapl = []
        self.notes = set()
        self.meta = {}
        dmi = self.sys / "class/dmi/id"
        for key, attr in (("vendor", "sys_vendor"), ("model", "product_name"),
                          ("board", "board_name"), ("firmware", "bios_version")):
            self.meta[key] = text(dmi / attr)
        cpu = text(root / "proc/cpuinfo") or ""
        desc = re.search(r"^(?:model name|Hardware|Model)\s*:\s*(.+)", cpu, re.M)
        self.meta["cpu"] = desc.group(1) if desc else platform.machine()
        self.meta["threads"] = os.cpu_count()
        mem = re.search(r"^MemTotal:\s+(\d+) kB", text(root / "proc/meminfo") or "", re.M)
        if mem:
            self.meta["memory_gib"] = round(int(mem.group(1))/1048576, 2)
        self.meta["profile_choices"] = (text(self.sys / "firmware/acpi/platform_profile_choices") or "").split()
        virt = (text(root / "proc/sys/kernel/osrelease") or "").lower()
        if "microsoft" in virt:
            self.notes.add("WSL guest: query host hardware again from Windows.")
            self.meta["guest"] = "WSL"
        zones = self.sys / "class/powercap"
        # Only top-level domains. Never sum package, cores, DRAM and platform counters.
        for zone in sorted(zones.glob("*")):
            label = text(zone / "name") or ""
            if re.fullmatch(r"(?:package(?:-\d+)?|psys)", label, re.I):
                if any(z.resolve() == zone.resolve() for z, _ in self.rapl):
                    continue
                self.rapl.append((zone, label))
        self.meta["energy_domains"] = {z.name: label for z, label in self.rapl}
        if len([name for _, name in self.rapl if name.lower().startswith("package")])>1:
            self.notes.add("Multiple package domains. Inspect each separately to avoid double counting.")
        self.meta["hwmon"] = {h.name: text(h / "name") for h in sorted((self.sys / "class/hwmon").glob("hwmon*"))}
        self.meta["pwm_candidates"] = [str(f.relative_to(self.sys)) for f in
                                       sorted((self.sys / "class/hwmon").glob("hwmon*/pwm[0-9]*_enable"))]

    def sample(self):
        row = {}
        stat = (text(self.root / "proc/stat") or "").splitlines()
        if stat and stat[0].startswith("cpu "):
            a = [int(x) for x in stat[0].split()[1:9]]
            total, idle = sum(a), sum(a[3:5])
            if self.proc and total > self.proc[0]:
                row["load_pct"] = round(100 * (1 - (idle-self.proc[1]) / (total-self.proc[0])), 2)
            self.proc = total, idle
        plan = text(self.sys / "firmware/acpi/platform_profile")
        if plan:
            row["plan"] = plan
        for ps in sorted((self.sys / "class/power_supply").glob("*")):
            supply(row, ps)
        for hname, chip in self.meta["hwmon"].items():
            h = self.sys / "class/hwmon" / hname
            if chip != text(h / "name"):
                self.notes.add("hwmon mapping changed. Start a new run.")
                continue
            for f in sorted(h.glob("*_input")):
                m = re.fullmatch(r"(temp|fan|power)(\d+)_input", f.name)
                if not m:
                    continue
                raw = num(text(f))
                if raw is None:
                    continue
                kind, index = m.groups()
                base = kind + index
                suffix, unit = {"temp": ("c", 1000), "power": ("w", 1e6), "fan": ("rpm", 1)}[kind]
                label = text(h / (base + "_label"))
                name = ".".join([hname, tag(chip), base] + ([tag(label)] if label else []))
                row[name + "_" + suffix] = raw / unit
        for z in (self.sys / "class/thermal").glob("thermal_zone*"):
            v = num(text(z / "temp"))
            if v is not None:
                row[z.name + "." + tag(text(z / "type")) + "_c"] = v/1000
        freqs = [num(text(i)) for i in (self.sys / "devices/system/cpu/cpufreq").glob("policy*/scaling_cur_freq")]
        if any(freqs):
            row["policy_peak_mhz"] = max(v for v in freqs if v is not None) / 1000
        for zone, label in self.rapl:
            name = tag(zone.name) + "." + tag(label)
            cur = num(text(zone / "energy_uj"))
            now = time.monotonic()
            prev, t0 = self.history.get(zone, (None, now))
            self.history[zone] = cur, now
            if cur is None:
                self.notes.add("Energy counter unavailable for " + name)
            value = power_delta(prev, cur, now-t0, num(text(zone / "max_energy_range_uj")))
            if value is not None:
                row[name + "_w"] = value
                if label.lower() == "psys":
                    row["platform_w"] = value
                elif sum(k.lower().startswith("package") for _, k in self.rapl) == 1:
                    row["package_w"] = value
                    self.meta["package_source"] = name
            for f in zone.glob("constraint_*_power_limit_uw"):
                val = num(text(f))
                lbl = text(f.with_name(f.name.replace("_power_limit_uw", "_name")))
                if val is not None:
                    row[name + "." + f.name.split("_")[1] + "." + tag(lbl) + "_cap_w"] = val/1e6
        return row


def mac_values(batt, therm):
    row = {}
    if "AC Power" in batt or "Battery Power" in batt:
        row["ac_online"] = "AC Power" in batt
    pct = re.search(r"(\d+)%", batt)
    if pct:
        row["battery_pct"] = int(pct.group(1))
    for key in ("CPU_Speed_Limit", "CPU_Scheduler_Limit", "CPU_Available_CPUs"):
        m = re.search(key + r"\s*=\s*(\d+)", therm)
        if m:
            row[key.lower()] = int(m.group(1))
    return row


class Mac:
    def __init__(self):
        self.notes = {"macOS: pmset limits are not temperatures. No generic Apple fan or power writes."}
        self.meta = {"vendor": "Apple", "model": command(["/usr/sbin/sysctl","-n","hw.model"]),
                     "cpu": command(["/usr/sbin/sysctl","-n","machdep.cpu.brand_string"]),
                     "threads": os.cpu_count()}
    def sample(self):
        return mac_values(command(["/usr/bin/pmset","-g","batt"]) or "",
                          command(["/usr/bin/pmset","-g","therm"]) or "")


def nvidia():
    binary = shutil.which("nvidia-smi")
    if not binary:
        return {}
    names = ("power.draw", "temperature.gpu", "utilization.gpu", "clocks.current.graphics", "fan.speed")
    out = command([binary, "--query-gpu="+",".join(names), "--format=csv,noheader,nounits"], 5)
    vals = {}
    for i, fields in enumerate(csv.reader((out or "").splitlines())):
        for key, raw in zip(("w", "temp_c", "load_pct", "clock_mhz", "fan_pct"), fields):
            number = num(raw)
            if number is not None:
                vals["gpu%d_%s" % (i, key)] = number
    return vals


def take(count, interval, honor=False, events=False, gpu=False):
    system = platform.system()
    if system == "Windows":
        binary = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        args = [str(binary), "-NoProfile", "-NonInteractive", "-File", str(HERE/"windows.ps1"),
                "-Count", str(count), "-Interval", str(interval)]
        if honor:
            args.append("-HonorRead")
        if events:
            args.append("-PlanEvents")
        if gpu:
            args.append("-Nvidia")
        proc = subprocess.run(args, capture_output=True, timeout=90+count*(interval+60))
        if proc.returncode:
            raise RuntimeError("Windows provider failed. Check local script policy and CIM access. Run windows.ps1 directly for details.")
        return json.loads(proc.stdout.decode("utf-8-sig"))
    if honor or events:
        raise ValueError("--honor-read and --plan-events require the Windows host")
    provider = Linux() if system == "Linux" else Mac() if system == "Darwin" else None
    if provider is None:
        return {"schema": SCHEMA, "meta": {"os": system, "cpu": platform.machine(), "threads": os.cpu_count()},
                "samples": [], "notes": ["No native adapter. Use the discovery workflow and imported telemetry."]}
    provider.meta.update(os=system, control="observation only")
    rows = []
    t0 = time.monotonic()
    for i in range(count):
        if i:
            time.sleep(interval)
        stamp = dt.datetime.now(dt.timezone.utc).isoformat()
        sec = round(time.monotonic()-t0, 4)
        row = provider.sample()
        if gpu:
            vals = nvidia()
            if not vals:
                provider.notes.add("nvidia-smi unavailable or no readings")
            row.update(vals)
        rows.append(dict(row, at=stamp, elapsed_s=sec))
    return {"schema": SCHEMA, "meta": provider.meta, "samples": rows, "notes": sorted(provider.notes)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--interval", type=float, default=2, help="seconds between completed queries")
    parser.add_argument("--honor-read", action="store_true", help="opt in to firmware-matched HONOR getters")
    parser.add_argument("--plan-events", action="store_true", help="Windows plan changes, with process file names")
    parser.add_argument("--nvidia", action="store_true", help="read installed nvidia-smi if available")
    parser.add_argument("--out", help="new JSON file; otherwise stdout")
    a = parser.parse_args()
    if a.count < 1 or not 0.1 <= a.interval <= 86400:
        parser.error("Use a positive count and an interval from 0.1 to 86400 seconds")
    if a.out and Path(a.out).exists():
        parser.error("Use a new output path")
    try:
        save(take(a.count, a.interval, a.honor_read, a.plan_events, a.nvidia), a.out)
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as e:
        parser.error(str(e))


if __name__ == "__main__":
    main()
