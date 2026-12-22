# claude-teleop 开机自启（用户登录后启动）。用法：右键"使用 PowerShell 运行"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

$action = New-ScheduledTaskAction -Execute (Join-Path $here 'venv\Scripts\python.exe') -Argument 'bot.py' -WorkingDirectory $here
$trigger = New-ScheduledTaskTrigger -AtLogOn

Register-ScheduledTask -TaskName 'claude-teleop' -Action $action -Trigger $trigger -Force | Out-Null
Write-Output 'registered claude-teleop (at logon)'

Get-ScheduledTask -TaskName 'claude-teleop' | Select-Object TaskName, State | Format-Table
