"""Offline checks. All writes use a synthetic directory or in-memory fake device."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
import struct
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
import analyze
import decode_itmt
import fan_curve
import map_acpi
import probe
import profile_trial


class Fake:
    def __init__(self):
        self.active="a"
        self.history=[]

    def choices(self):
        return ["a","b","c"]

    def current(self):
        return self.active

    def set(self,value):
        self.history.append(value)
        self.active=value


class ProfileTests(unittest.TestCase):
    def test_rollback(self):
        dev=Fake()
        history=[]
        profile_trial.trial(dev,"b",1,lambda event,**kw: history.append(event),lambda _: None)
        self.assertEqual(dev.history,["b","a"])
        self.assertEqual(history,["before","after_request","end","restore"])

    def test_interrupt_rolls_back(self):
        def fail(_):
            raise KeyboardInterrupt()
        dev=Fake()
        with self.assertRaises(KeyboardInterrupt):
            profile_trial.trial(dev,"b",2,lambda *a,**k: None,fail)
        self.assertEqual(dev.current(),"a")

    def test_external_change_wins(self):
        dev=Fake()
        with self.assertRaises(RuntimeError):
            profile_trial.trial(dev,"b",1,lambda *a,**k: None,lambda _: dev.set("c"))
        self.assertEqual(dev.history,["b","c"])

    def test_unlisted_no_write(self):
        dev=Fake()
        with self.assertRaises(ValueError):
            profile_trial.trial(dev,"made-up",5,lambda *a,**k: None)
        self.assertEqual(dev.history,[])

    def test_dry_run(self):
        dev=Fake()
        with patch.object(sys,"argv",["profile_trial.py","--target","b"]), \
             patch.object(profile_trial,"Profiles",return_value=dev), patch("builtins.print"):
            profile_trial.main()
        self.assertEqual(dev.history,[])


class Sensors(unittest.TestCase):
    def test_wrap_and_reset(self):
        self.assertAlmostEqual(probe.power_delta(950000,50000,0.5,1000000),0.2)
        self.assertIsNone(probe.power_delta(400000,1,1,1000000))
        self.assertIsNone(probe.power_delta(None,1,1,1000000))
        self.assertIsNone(probe.power_delta(1,2,0,None))

    def test_linux(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            def put(key,value):
                f=root/"sys"/"class"/key
                f.parent.mkdir(parents=True,exist_ok=True)
                f.write_text(str(value),encoding="utf-8")
            put("hwmon/hwmon5/name","cpu_chip")
            put("hwmon/hwmon5/fan2_input",3320)
            put("hwmon/hwmon5/temp4_input",47750)
            put("hwmon/hwmon5/pwm2_enable",2)
            put("powercap/rapl-domain/name","package-0")
            put("powercap/rapl-domain/energy_uj",500)
            put("powercap/rapl-subzone/name","core")
            put("powercap/rapl-subzone/energy_uj",900)
            put("power_supply/BAT1/power_now",5200000)
            put("power_supply/BAT1/type","Battery")
            put("power_supply/AC/type","Mains")
            put("power_supply/AC/online",1)
            put("power_supply/AC/current_max",3000000)
            with patch.object(probe.time,"monotonic",side_effect=[0,2]):
                reader=probe.Linux(root)
                s=reader.sample()
                self.assertNotIn("package_w",s)
                self.assertEqual(s["hwmon5.cpu_chip.fan2_rpm"],3320)
                self.assertEqual(s["hwmon5.cpu_chip.temp4_c"],47.75)
                self.assertEqual(s["BAT1_power_w"],5.2)
                self.assertEqual(s["AC_limit_a"],3)
                self.assertTrue(s["ac_online"])
                self.assertNotIn("input_w",s)
                put("powercap/rapl-domain/energy_uj",44000500)
                self.assertEqual(reader.sample()["package_w"],22)

    def test_mac_missing_temperature(self):
        r=probe.mac_values("Now drawing from 'AC Power'\n 97%; charged","CPU_Speed_Limit = 93")
        self.assertEqual(r,{"battery_pct":97,"ac_online":True,"cpu_speed_limit":93})
        self.assertNotIn("cpu_sensor_c",r)

    def test_no_invented_gpu_fan(self):
        with patch.object(probe.shutil,"which",return_value="/app/tool"), \
             patch.object(probe,"command",return_value="21.5, 55, 88, 1455, [N/A]"):
            self.assertEqual(probe.nvidia(),{"gpu0_w":21.5,"gpu0_temp_c":55,"gpu0_load_pct":88,"gpu0_clock_mhz":1455})

    def test_generic_fallback(self):
        with patch.object(probe.platform,"system",return_value="Unlisted"):
            report=probe.take(1,1)
        self.assertEqual(report["samples"],[])
        self.assertTrue(report["notes"])

    def test_no_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            f=Path(folder)/"sample.json"
            probe.save({"a":1},f)
            with self.assertRaises(FileExistsError):
                probe.save({"a":2},f)
            self.assertEqual(json.loads(f.read_text()),{"a":1})


class Evidence(unittest.TestCase):
    def test_examples(self):
        for name in ["before","after"]:
            rows,_=analyze.read_rows(ROOT/"examples"/(name+".csv"),"steady")
            s=analyze.summary(rows,60,22)
            self.assertEqual(s["metrics"]["package_w"]["last_mean"],22)
            self.assertFalse(s["threshold"]["tail_all_samples_above"])
            self.assertGreater(s["paired_dtt"]["allowance_w"]["mean"],22)

    def test_missing(self):
        stats=analyze.summary([{"_t":0,"pl1":"N/A"},{"_t":1,"pl1":1,"package_w":23}],60,22)
        self.assertEqual(stats["flags"]["pl1"]["valid"],1)
        self.assertNotIn("core_thermal",stats["flags"])
        self.assertIsNone(stats["threshold"]["tail_all_samples_above"])

    def test_midnight(self):
        rows=[{"at":"2000-01-01T23:59:59+00:00","_t":0},{"at":"2000-01-02T00:00:01+00:00","_t":2}]
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"events.txt"
            f.write_text("23:59:59.100 PLCalculator Version = 1, ActualPL1 = 25000, AveragePower = 21500\n"
                         "00:00:00.950 PLCalculator Version = 1, ActualPL1 = 27000, AveragePower = X\n")
            self.assertEqual(analyze.match_dtt(rows,f,0.3)["matched"],2)
            self.assertEqual(rows[1]["dtt_pl1_w"],27)
            self.assertNotIn("dtt_avg_w",rows[1])

    def test_no_false_timestamp_match(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"events.txt"
            f.write_text("12:00:01.300 PLCalculator Version = 1, ActualPL1 = 32000\n")
            with self.assertRaises(ValueError):
                analyze.match_dtt([{"at":"2000-01-01T12:00:00Z","_t":1}],f,0.3)

    def test_duplicate_clock(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"data.csv"
            f.write_text("elapsed_s,package_w\n1,0\n1,22\n")
            with self.assertRaises(ValueError):
                analyze.read_rows(f)

    def test_thermal_index(self):
        s='Device (FAN0) { // Method (FAKE,0) {}\nMethod (_FST,0) { Return (ECRD (One)) }\nMethod (PAT0,1) { ADBG ("}") } }'
        x=map_acpi.index(s)
        self.assertEqual(len(x),2)
        self.assertIn("ECRD",x[0]["calls"])
        self.assertIn("possibly empty or debug only",x[1]["review"])

    def test_virtual_table_and_corruption(self):
        def f(v):
            if isinstance(v,int):
                return struct.pack("<IQ",4,v)
            return struct.pack("<IQ",8,len(v)+1)+v.encode()+b"\0"
        row=b"".join(f(v) for v in [2,"BOARD",3202,"11000","14000","MAX",4,"PKG",1,0])
        key=b"/shared/tables/itmt/example\0"
        payload=struct.pack("<HII",0xa0d8,1,len(key))+key+struct.pack("<II",7,len(row))+row
        blob=struct.pack("<HHI",0x1fe5,148,0x02000000)+bytes(100)+hashlib.sha256(payload).digest()+struct.pack("<I",len(payload))+b"KEYS"+payload
        y=decode_itmt.decode(blob)["variants"][0]["tables"][key[:-1].decode()][0]
        self.assertEqual((y["target_c"],y["max_w"],y["sustained_pl2_w"]),(47,14,None))
        with self.assertRaises(ValueError):
            decode_itmt.decode(blob[:-1]+b"a")


class Fans(unittest.TestCase):
    def setUp(self):
        self.demo=json.loads((ROOT/"examples/curve.json").read_text())

    def test_curve(self):
        v=list(fan_curve.simulate(self.demo,[45,55,54,50,None,35]))
        self.assertEqual(v[0]["targets"],[1900,1550])
        self.assertEqual(v[2]["targets"],v[1]["targets"])
        self.assertEqual(v[3]["control_c"],52)
        self.assertIsNone(v[4]["targets"])
        self.assertEqual(v[5]["control_c"],35)

    def test_reject_unsafe_and_bad_curve(self):
        for row in ([55,3000,3000],[80,0,3000],[80,4700,2400],[80,2100,1900]):
            with self.assertRaises(ValueError):
                fan_curve.validate(dict(self.demo,points=self.demo["points"][:2]+[row]))


if __name__=="__main__":
    unittest.main()
