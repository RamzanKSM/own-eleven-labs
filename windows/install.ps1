$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'LimanVoice'
$python = 'D:\DeveloperStaff\tools\venv-audio\Scripts\python.exe'
& $python -c 'import requests, whisper, torch'
if ($LASTEXITCODE -ne 0) { throw 'Проверьте окружение видеосистемы' }
New-Item $root -ItemType Directory -Force | Out-Null
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent()
& icacls.exe $root /inheritance:r /grant:r ("*" + $user.User.Value + ':(OI)(CI)F') '*S-1-5-18:(OI)(CI)F'
if ($LASTEXITCODE -ne 0) { throw 'Не удалось ограничить доступ к данным узла' }
Copy-Item "$PSScriptRoot\worker.py" "$root\worker.py" -Force
$token = Read-Host 'Токен Windows-узла' -AsSecureString
if ($token.Length -eq 0) { throw 'Пустой токен' }
[IO.File]::WriteAllText("$root\token.txt", [Net.NetworkCredential]::new('', $token).Password)
$action = New-ScheduledTaskAction -Execute $python -Argument ('"' + $root + '\worker.py"') -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId $user.Name -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName LimanVoice -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask LimanVoice
