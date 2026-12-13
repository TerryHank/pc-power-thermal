# 平台与采样

先写清机器、运行系统、传感器所在系统。如果 SSH、远程桌面、虚拟机或 WSL 叠在一起，在实际负载所在机器上读取本机接口，核对厂商、产品代号、CPU、固件版本与连接身份。完整主机名、账号、内网地址和序列号通常无需进入共享报告。多个同型号目标仍要分别确认。

## Windows

```powershell
powershell.exe -NoProfile -File scripts/windows.ps1 -Count 3 -Interval 2
python -B scripts/probe.py --plan-events --nvidia --count 65 --interval 2 --out run.json
powercfg.exe /getactivescheme
powercfg.exe /qh SCHEME_CURRENT SUB_PROCESSOR
```

- 优先读取 CIM 的计算机、主板、BIOS、CPU、显示控制器、驱动和电池。虚拟显卡或远程显示驱动不是物理 GPU。识别代号以主板与固件为准。
- `reported_mhz` 是 Windows 报告的聚合频率，不能代表最高活跃核心。`perf_limit_pct`、`win_limit_flags` 是 Windows 侧线索，不直接解码成 PL1。在异构 CPU 上另记 P/E/低功耗核心、线程亲和性、停放状态、EPP 及长短线程调度。
- `Win32_Fan` 对象数量、ACPI 热区、LibreHardwareMonitor 的独立通道都可能缺失或重复。热区 `TZ00` 未经映射不能称为 CPU 核心。可选硬件监控程序必须已由机主部署并启动；本工具不安装驱动。NVIDIA 风扇百分比是控制量或报告值，不能当 RPM。
- 电源方案 GUID、Windows 电源模式叠加层、OEM 模式、驱动策略和实际限制分别读。`--plan-events` 摘取最近一天中最多 2000 条 UserModePowerService 事件 12 内的 30 次实质 GUID 切换，不输出程序完整路径。启动、恢复、供电变化和 OEM 服务重载后可能再次切换。
- 使用已有授权连接远程运行时显式处理 UTF-8、交互桌面会话和主机密钥。只读 CLI 成功不代表桌面按钮生效。源脚本使用 UTF-8 BOM 兼容 Windows PowerShell 5.1。若组织策略禁止脚本，使用单独的只读系统命令，不绕开策略。

[Microsoft 电源管理命令](https://learn.microsoft.com/en-us/windows-hardware/design/device-experiences/powercfg-command-line-options) · [风扇对象语义](https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-fan) · [异构调度](https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/configuration-for-hetero-power-scheduling-heteroincreasethreshold)

## Linux

在物理宿主优先用 `python3 -B scripts/probe.py --count 4 --interval 1`。确认容器、命名空间和权限。若存在桌面电源管理器，同时记录其实际选项及守护进程是否接管策略。

| 来源 | 如何解释 |
|---|---|
| `/sys/class/hwmon/hwmon*/` | 用 `name`、设备链接、标签和通道号配对。重启后编号会漂移。温度常为毫摄氏度，某些热敏电阻以毫伏报告，须查驱动说明。风扇输入为 RPM，PWM 需另查语义 |
| `/sys/class/thermal/thermal_zone*/` | 读 `type`、`temp`、trip 和关联冷却设备。温度目标、被动调节、临界关机的角色不同 |
| `/sys/class/powercap/` | 包级 `energy_uj` 的差除以实测秒数再除以一百万。先确认 `max_energy_range_uj`、复位与回绕。多插槽单列，不与子域重复相加。约束序号要配合名称 |
| `/sys/class/power_supply/` | 读取电源类型、在线状态和电池状态。常见电量单位见 [供电与电池](power.md) |
| `/sys/devices/system/cpu/cpufreq/policy*/` | 报告给策略域的频率可能是请求值。对照调速驱动、governor、EPP、上下界和已完成工作量 |
| `/sys/firmware/acpi/platform_profile*` | 只使用实际枚举出来的档位。新机也可能只提供每设备 class 接口；存在多个提供者时先确认所有者 |

参考 [hwmon 标准](https://docs.kernel.org/hwmon/sysfs-interface.html)、[powercap](https://docs.kernel.org/power/powercap.html)、[平台配置](https://docs.kernel.org/userspace-api/sysfs-platform_profile.html)。WSL 验证的是客体环境和降级路径。CPU 名称可见并不表示能够访问主机风扇。

## macOS

用 `system_profiler SPHardwareDataType` 时只摘取型号、芯片和容量，过滤序列号等唯一标识。先跑 `pmset -g batt`、`pmset -g therm` 与 `sysctl -n hw.model`。根据本机帮助和设备支持情况使用 `powermetrics`，需要特权时说明原因。Apple Silicon 与 Intel Mac 的可用采样器不同。`CPU_Speed_Limit` 不是摄氏度。无风扇型号、固定散热设备和只提供系统温压状态的型号不能套用 SMC 风扇控制。模式以实际支持的系统入口为准。

[Apple 电源模式](https://support.apple.com/en-us/101613) · [Apple 风扇与噪声](https://support.apple.com/en-us/101576)

## 处理器和加速器分支

- **Intel** 见 [限制层与测量](intel.md)。NPU/GPU 工作可与 CPU 共享平台预算。小核频率下降时同步核实实际分配给各核的工作。
- **AMD** 先区分移动端与桌面端、代际、平台配置、处理器包与独显。按支持情况比对 PPT、TDC、EDC、温度和移动平台 STAPM 及其时间窗。电流限制用 A，功率用 W。不要把 Intel MSR 编号或 PL1 表直接移植。优先使用驱动、OEM 监控或 [AMD SMI](https://rocm.docs.amd.com/projects/amdsmi/en/latest/how-to/amdsmi-cli-tool.html)，后者覆盖范围取决于受支持设备。
- **NVIDIA** 用 [nvidia-smi](https://docs.nvidia.com/deploy/nvidia-smi/index.html) 的本机查询帮助核对支持字段，记录功率、限额、温度、时钟、限频原因和利用率。笔记本独显可能共享整机预算。`N/A` 要保留为缺测。
- **其他 ARM、服务器或迷你主机** 用平台设备树、BMC 或板厂正式接口。若 BMC 拥有风扇控制权，不与其争写。没有内置采样器时，按 [输入格式](formats.md) 导入数据，明确可见边界。
