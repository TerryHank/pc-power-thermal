# PC Power & Thermal

**跨平台的电脑功耗、温控与风扇诊断 Skill** ｜ v1.0.0

一台电脑显示“41 W”，满载却只跑 22 W。先分清哪个数是寄存器上限、哪个数是驱动请求、哪个数是实际功耗。这个技能把排查过程整理成可复用的采样、接口定位和复测工具。

适用于 Codex 等可读取 `SKILL.md` 的智能体。脚本也可独立使用。通用流程从当前设备重新识别能力，无需连接作者的电脑、云盘或局域网。

## 安装

在想使用的电脑上任选一个仓库。以下示例使用 Codex 默认技能目录。如果已配置 `CODEX_HOME`，把目标目录改成该目录下的 `skills/pc-power-thermal`。

**GitHub**

```sh
git clone https://github.com/TerryHank/pc-power-thermal.git "$HOME/.codex/skills/pc-power-thermal"
```

**Gitee**

```sh
git clone https://gitee.com/TerryHank/pc-power-thermal.git "$HOME/.codex/skills/pc-power-thermal"
```

以上命令适用于 PowerShell、Bash 和 zsh。已安装的副本可在该仓库执行 `git pull --ff-only`。要固定首个版本，可在克隆时加 `--branch v1.0.0`。重新打开 Codex 会话，使用下列提示。

> $pc-power-thermal 先只读检查这台电脑。列出可用温度、功耗、转速和电源策略。找出持续降频的证据，不打断当前工作。

> $pc-power-thermal 查清这台新型号的风扇手动和自动模式。先给我接口证据与回退办法，在证据不足时不要写 EC。

> $pc-power-thermal 比较两次同负载测试，解释功耗上限升高后吞吐量是否改善。区分短时峰值与最后一分钟。

## 支持范围

| 环境 | 已实现 | 需要额外条件 |
| --- | --- | --- |
| Windows | PowerShell 独立采样、活动方案与切换事件、供电、可用监控传感器、限时电源方案试验 | 可选读取已运行的 LibreHardwareMonitor 或 OpenHardwareMonitor；特定固件可显式启用荣耀只读适配器 |
| Linux | hwmon、thermal、power_supply、powercap、CPU 调频、平台配置试验 | 取决于内核、传感器驱动、可读权限和设备暴露的配置档 |
| macOS | 基础设备信息、电池、电源、pmset 热状态字段；使用 Apple 官方模式的操作指南 | 没有通用风扇写入；本版本仅验证解析样例，未做 Mac 实机测试 |
| 虚拟机、WSL、其他主机 | 识别可见能力、离线分析与接口适配方法 | 客体读不到的物理传感器须在宿主机验证；未知系统只返回基础清单 |
| 通用离线工具 | 风扇曲线预演、采样比较、DTT 时间对齐、ACPI 候选索引、ITMT v2 提取 | 静态证据不能代替实际读回；风扇预演不驱动硬件 |

## 快速试用

进入技能目录，使用 Python 3.9 以上版本，无需额外 Python 包。Linux、macOS 可将 `python` 改成 `python3`。

```sh
cd "$HOME/.codex/skills/pc-power-thermal"
python -B scripts/probe.py
python -B scripts/fan_curve.py examples/curve.json 35 55 70 68 missing 42
python -B scripts/analyze.py examples/before.csv --compare examples/after.csv --tail 60 --above 22
python -B -m unittest discover -s tests -v
```

示例 CSV 和曲线为合成数据。没有 Python 的 Windows 主机可用 `powershell.exe -NoProfile -File scripts/windows.ps1 -Count 3 -Interval 2`。没有脚本运行条件时，直接让智能体按 [SKILL.md](SKILL.md) 和 [平台指南](references/platforms.md) 使用本机已有工具。

## 实测与边界

在两种不同厂商的 Windows 笔记本上验证了检测分流，并验证 Linux 子系统不会被当成物理传感器齐全的宿主机。Intel 固件解析器已在实际导出的表上解出两套变体。分析器用两轮各 120 秒的采样复算，分别对齐 103 和 107 个有效样本。详细记录见 [诊断实例](references/case-meteorlake.md)。

默认命令只读或离线。只有 `profile_trial.py --apply` 会改变系统档位，具体见 [使用限制和恢复](references/controller.md)。本仓库不分发厂商驱动、固件、私有配置、原始用户日志或专用控制程序。未确认接口的设备不会收到通用 EC 写命令。

采样在本机完成。报告可能含有机型、固件版本、程序文件名、时间与传感器标识，公开前请检查。
