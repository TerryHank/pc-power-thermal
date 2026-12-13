# 采样、导入与核对

在技能根目录运行。可将路径换成绝对路径。输出文件必须是新路径，避免覆盖已有证据。脚本不接触网络，不会自行执行工作负载。

```sh
python -B scripts/probe.py --count 70 --interval 2 --out before.json
python -B scripts/analyze.py before.json --tail 60
python -B scripts/analyze.py examples/before.csv --compare examples/after.csv --phase steady --tail 60 --above 22
```

`--interval` 是查询之间等待的秒数。系统接口有耗时，应使用实测时间。支持以下格式。

- `pc-power-thermal/1` 对象，含 `meta`、`samples`、`notes`。分析器也接受对象数组或带标题的 CSV。编码 UTF-8，允许 BOM。
- `elapsed_s` 是严格递增的秒数；也可用含时区的 ISO 8601 `at` 或 `time`。相邻两次采样同一时间时先修复源数据，不要伪造时间。`phase` 可选，按完全匹配过滤。
- 可选数值字段包括 `package_w`、`platform_w`、`input_w`、`msr_pl1_w`、`mmio_pl1_w`、`firmware_pl1_w`、`dtt_pl1_w`、`cpu_sensor_c`、`hinge_c`、`load_pct`、`peak_ghz`、`mean_ghz`、`work_per_s`。只填有证据且单位确定的字段。例子里的 22 W 仅为本次待检验的假设。
- `pl1`、`pl2`、`core_thermal`、`electrical_or_other`、`platform_pl1` 使用 0/1 或 JSON 布尔值。没有采到就留空，不能用 0 代替。`plan`、`oem_profile`、`ac_online`、`ctdp_level` 用于标记条件变化。简写别名仅兼容本项目历史面板的日志，见 `scripts/analyze.py` 的 `ALIASES`。外部数据先转换为明确字段。
- `--compare` 输出 B 减 A 的尾段均值。`--above` 使用严格大于，按末段有效采样点计算。间隔有明显缺口、时长不足、混合档位时不宣称持续达到。
- `--dtt 文件` 和 `--compare-dtt 文件` 接受与相应样本同日、同本地时钟的 Intel 日志，每行以 `HH:mm:ss.fff` 开头，包含 `PLCalculator Version` 和 `ActualPL1`。先把 ETL 通过 Windows 事件工具导成文本。时间没有日期，跨日只处理单次午夜回绕。不能混用 UTC 和未转换的本地日志。`--skew` 默认允许相差 0.65 秒。输出匹配覆盖和最大偏差，事件可以被多个样本复用。
- DTT 的 `ActualPL1`、`AveragePower` 等按该记录的毫瓦转换，不能混用。`SEN9_TripPoint` 使用此 ITMT 布局的换算；其他厂商未验证前不要把 SEN9 直接命名为转轴。

复现原有控制面板的 JSON 和 DTT 数据对照：

```sh
python -B scripts/analyze.py stock.json --phase active --dtt stock-dtt.txt --compare custom.json --compare-dtt custom-dtt.txt --above 22 --out comparison.json
```

若只看不同温度目标的效果，保持其余条件一致。CLI 输出算术均值，采样过稀、系统休眠、计数器回绕不明、跨设备或负载变化时需要人工解释。
