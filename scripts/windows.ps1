#requires -Version 5.1
[CmdletBinding()]
param([ValidateRange(1,2147483647)][int]$Count=1,
      [ValidateRange(0.1,86400)][double]$Interval=2,
      [switch]$HonorRead, [switch]$PlanEvents, [switch]$Nvidia)
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$warnings=[System.Collections.Generic.HashSet[string]]::new()
function Warn-Missing([string]$text){ $null=$warnings.Add($text) }
function Read-Class([string]$Class,[string]$Namespace='root\cimv2') {
    try { Get-CimInstance -Namespace $Namespace -ClassName $Class -OperationTimeoutSec 6 -ErrorAction Stop }
    catch { Warn-Missing "$Namespace/$Class unavailable" }
}
function Read-Digest([string]$subkey) {
    $k=Get-Item -LiteralPath ('HKLM:\HARDWARE\ACPI\'+$subkey)
    $sha=[Security.Cryptography.SHA256]::Create()
    try { [BitConverter]::ToString($sha.ComputeHash([byte[]]$k.GetValue($k.GetValueNames()[0]))).Replace('-','') }
    finally { $sha.Dispose() }
}
function Get-Plan {
    try {
        $g=(Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\Power\User\PowerSchemes').ActivePowerScheme
        if($g){return ([guid]$g).ToString()}
    } catch { Warn-Missing 'active Windows power plan unavailable' }
}
$cs=Read-Class Win32_ComputerSystem|Select-Object -First 1
$bios=Read-Class Win32_BIOS|Select-Object -First 1
$board=Read-Class Win32_BaseBoard|Select-Object -First 1
$processors=@(Read-Class Win32_Processor)
$gpu=@()
try{ $gpu=@(Get-CimInstance -ClassName Win32_VideoController -Property Name -OperationTimeoutSec 12|ForEach-Object {$_.Name}) }
catch { Warn-Missing 'video controller inventory unavailable' }
$meta=[ordered]@{
    os='Windows'; model=$cs.Model; vendor=$cs.Manufacturer; board=$board.Product
    firmware=$bios.SMBIOSBIOSVersion; cpu=@($processors|ForEach-Object {$_.Name.Trim()})
    threads=$cs.NumberOfLogicalProcessors; gpu=$gpu
    memory_gib=$(if($cs.TotalPhysicalMemory){[math]::Round($cs.TotalPhysicalMemory/1GB,1)})
    plan=(Get-Plan); fan_objects=@(Read-Class Win32_Fan).Count
    control='observation only'; honor_reader='off'
}
# Record class names only. Presence never grants permission or proves support.
$meta['hints']=@(Read-Class Win32_SystemDriver|Where-Object {
    $_.State -eq 'Running' -and $_.Name -match '^(ipf_|dptf|intcpmt|amdpmf|amdpower|HNOs2EC|OS2SOC|asus.*ctrl|lenovo.*thermal|dell.*power|acpitz)'
}|ForEach-Object {$_.Name})
if($PlanEvents){
    $meta['plan_events']=@()
    try {
        $events=Get-WinEvent -FilterHashtable @{LogName='System';ProviderName='Microsoft-Windows-UserModePowerService';Id=12;StartTime=(Get-Date).AddDays(-1)} -MaxEvents 2000
        $meta['plan_events']=@($events|ForEach-Object {
            $v=$_.Properties.Value
            if($v.Count -ge 4 -and $v[2] -ne $v[3]){
                [ordered]@{at=$_.TimeCreated.ToUniversalTime().ToString('o');process=[IO.Path]::GetFileName([string]$v[0]);from=[string]$v[2];to=[string]$v[3]}
            }
        }|Select-Object -First 30)
    }catch{ Warn-Missing 'power-plan event history empty or unavailable' }
}
$honor=$null
if($HonorRead){
    $meta.honor_reader='unsupported'
    try {
        if($cs.Manufacturer -ne 'HONOR' -or $cs.Model -ne 'MRA-XXX' -or
            $bios.SMBIOSBIOSVersion -ne '3.05' -or
            (Read-Digest 'DSDT\HONOR\MTL\00000002') -ne 'DCE45D26A5CCEF62A30EA55861A2BABA926319B224E0E8A2E27E7B520FCA6765' -or
            (Read-Digest 'SSDF\HONOR\WmiTable\00001000') -ne '8AF79B81F4642AE8641B80E94ECB9D722236803A81D54E5CA29348B0BBA78C1D'){
            throw 'different hardware mapping'
        }
        $honor=Read-Class OemWMIMethod 'root\wmi'|Where-Object InstanceName -eq 'ACPI\PNP0C14\HWMI_0'|Select-Object -First 1
        if(-not $honor){throw 'missing method'}
        $meta.honor_reader='matched'
    } catch { $honor=$null;Warn-Missing 'Optional HONOR reader skipped. Identity, ACPI hash or interface did not match.' }
}
function Read-VerifiedHonor([string]$key) {
    # Named getters only. No passthrough command and no firmware setter.
    $codes=@{temperature=0x050202; hinge=0x1f0202; voltage=0x000902; current=0x100902;
        adapter=0x010e02; plan=0x050e03; fan0=0x000802; fan1=0x010802; pl1=0x010c03}
    if(-not $codes.ContainsKey($key)){throw 'unknown getter'}
    $b=[byte[]]::new(64)
    [BitConverter]::GetBytes([int]$codes[$key]).CopyTo($b,0)
    $o=Invoke-CimMethod -InputObject $honor -MethodName OemWMIfun -Arguments @{u8Input=$b} -OperationTimeoutSec 4
    $v=[byte[]]$o.u8Output
    if(-not $o.ReturnValue -or $v.Length -lt 4 -or $v[0] -ne 0){throw 'No firmware acknowledgement'}
    switch($key){
        'temperature'{if($v[1]){return -[int]$v[2]} return [int]$v[2]}
        'hinge'{return [BitConverter]::ToInt16($v,2)/10.0}
        'voltage'{return [BitConverter]::ToUInt16($v,2)/1000.0}
        'current'{return [BitConverter]::ToUInt16($v,2)/1000.0}
        'pl1'{return [int]$v[1]}
        'plan'{return [int]$v[1]}
        default{return [BitConverter]::ToUInt16($v,1)}
    }
}
$channels=@{'temperature'='soc_sensor_c';'hinge'='hinge_c';'voltage'='port0_negotiated_v';'current'='port0_contract_a';
    'adapter'='adapter_rating_w';'plan'='oem_profile';'fan0'='fan0_rpm';'fan1'='fan1_rpm';'pl1'='firmware_pl1_w'}
$providers=@()
foreach($ns in 'root\LibreHardwareMonitor','root\OpenHardwareMonitor'){
    try{if(Get-CimClass -ClassName Sensor -Namespace $ns -OperationTimeoutSec 5 -ErrorAction Stop){$providers+=$ns}}catch{}
}
$meta['hardware_monitors']=$providers
$rows=[System.Collections.Generic.List[object]]::new()
$elapsed=[Diagnostics.Stopwatch]::StartNew()
for($i=0;$i -lt $Count;$i++){
    if($i -gt 0){Start-Sleep -Milliseconds ([int][math]::Round(1000*$Interval))}
    $r=[ordered]@{at=[DateTime]::UtcNow.ToString('o');elapsed_s=[math]::Round($elapsed.Elapsed.TotalSeconds,3);plan=(Get-Plan)}
    $cpu=Read-Class Win32_PerfFormattedData_Counters_ProcessorInformation|Where-Object Name -eq '_Total'|Select-Object -First 1
    if($cpu){
        $r['load_pct']=$cpu.PercentProcessorTime
        $r['reported_mhz']=$cpu.ProcessorFrequency
        $r['perf_limit_pct']=$cpu.PercentPerformanceLimit
        $r['win_limit_flags']=$cpu.PerformanceLimitFlags
    }
    $bat=@(Read-Class BatteryStatus 'root\wmi'|Where-Object Active)
    if($bat.Count){
        $r['ac_online']=[bool]($bat.PowerOnline -contains $true)
        if($bat.Count -eq 1){
            $b=$bat[0]
            foreach($field in 'DischargeRate','ChargeRate'){
                $v=$b.$field
                if($null -ne $v -and $v -ge 0 -and $v -lt 2147483648){
                     $r[('battery_'+$field.ToLowerInvariant().Replace('rate','')+'_w')]=$v/1000.0
                }
            }
            $r['battery_discharging']=[bool]$b.Discharging
        }
    }
    $zones=@(Read-Class MSAcpi_ThermalZoneTemperature 'root\wmi')
    foreach($z in $zones){
        $n=($z.InstanceName -split '\\')[-1] -replace '[^a-zA-Z0-9_-]','_'
        if($z.CurrentTemperature -gt 0 -and $z.CurrentTemperature -lt 65535){
            $r["acpi_${n}_c"]=[math]::Round($z.CurrentTemperature/10.0-273.15,1)
        }
    }
    foreach($ns in $providers){
        $source=($ns -split '\\')[-1]
        foreach($s in (Read-Class Sensor $ns)){
            if($null -eq $s.Value){continue}
            $unit=@{'Fan'='rpm';'Temperature'='c';'Power'='w';'Control'='pct';'Clock'='mhz'}[[string]$s.SensorType]
            if(-not $unit){continue}
            $id=($s.Identifier -replace '[^a-zA-Z0-9_-]','_')
            if([double]::IsNaN($s.Value) -or [double]::IsInfinity($s.Value)){continue}
            $r["${source}${id}_${unit}"]=$s.Value
            if($s.Name -eq 'CPU Package' -and $s.SensorType -eq 'Power' -and $processors.Count -eq 1 -and -not $r.Contains('package_w')){
                $r['package_w']=$s.Value; $meta['package_source']=$source+$s.Identifier
            }
        }
    }
    if($honor){
        foreach($k in $channels.Keys){
            try{$r[$channels[$k]]=Read-VerifiedHonor $k}
            catch{Warn-Missing ("HONOR getter unavailable: "+$k)}
        }
    }
    if($Nvidia){
        $nv=Get-Command 'nvidia-smi.exe' -CommandType Application -ErrorAction SilentlyContinue|Select-Object -First 1
        if($nv){
            if($i -eq 0){
                try {
                    $models=@(& $nv.Source '--query-gpu=name' '--format=csv,noheader' 2>$null)
                    if($LASTEXITCODE -eq 0){$meta['nvidia_models']=$models}
                }catch{ Warn-Missing 'NVIDIA model query unavailable' }
            }
            $j=0
            try {
                $deviceRows=& $nv.Source '--query-gpu=power.draw,temperature.gpu,utilization.gpu,clocks.current.graphics,fan.speed' '--format=csv,noheader,nounits' 2>$null
                if($LASTEXITCODE -ne 0){throw 'GPU unavailable'}
                foreach($line in $deviceRows){
                    $parts=$line -split ','
                    if($parts.Count -ne 5){continue}
                    $names='w','temp_c','load_pct','clock_mhz','fan_pct'
                    for($k=0;$k -lt 5;$k++){
                        $d=0.0
                        if([double]::TryParse($parts[$k],[Globalization.NumberStyles]::Float,[CultureInfo]::InvariantCulture,[ref]$d) -and -not [double]::IsNaN($d) -and -not [double]::IsInfinity($d)){
                            $r[('gpu'+$j+'_'+$names[$k])]=$d
                        }
                    }
                    $j++
                }
            } catch {Warn-Missing 'nvidia-smi query failed'}
        } else {Warn-Missing 'nvidia-smi not installed'}
    }
    $rows.Add($r)
}
[ordered]@{schema='pc-power-thermal/1';meta=$meta;samples=$rows;notes=@($warnings)}|ConvertTo-Json -Depth 6 -Compress
