$ErrorActionPreference = 'Stop'
$trackerRoot = $PSScriptRoot
# The installed Python, not a tool's private copy that can move. The task stops running if this folder or Python moves.
$trackerPython = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\pythonw.exe'
if (-not (Test-Path -LiteralPath $trackerPython)) { $trackerPython = (Get-Command pythonw.exe -ErrorAction Stop).Source }
$trackerUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$trackerAction = New-ScheduledTaskAction -Execute $trackerPython -Argument ('"' + (Join-Path $trackerRoot 'dispatch_workflow.py') + '"') -WorkingDirectory $trackerRoot
$trackerTimer = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
$trackerLogon = New-ScheduledTaskTrigger -AtLogOn -User $trackerUser
$trackerPrincipal = New-ScheduledTaskPrincipal -UserId $trackerUser -LogonType Interactive -RunLevel Limited
$trackerSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 3)
Register-ScheduledTask -TaskName 'Roblox Tracker - GitHub Collection' -Action $trackerAction -Trigger @($trackerTimer, $trackerLogon) -Principal $trackerPrincipal -Settings $trackerSettings -Description 'Dispatch Roblox collection every 15 minutes while signed in. Uses existing GitHub Git credentials; skips fresh or active collections.' -Force | Select-Object TaskName, State
