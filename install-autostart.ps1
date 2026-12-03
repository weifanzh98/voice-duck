# Installs voice-duck to run at logon (Startup folder shortcut) and starts it now.
# Usage:  powershell -ExecutionPolicy Bypass -File install-autostart.ps1
# Note: if you run this from inside a sandboxed/packaged app (e.g. an AI agent session),
# AppData writes may be virtualized; run it from a normal PowerShell window instead.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = (Get-Command python.exe -ErrorAction Stop).Source
$pyw = Join-Path (Split-Path $py) 'pythonw.exe'
if (-not (Test-Path $pyw)) { throw "pythonw.exe not found next to $py" }
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'voice-duck.lnk'
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = "`"$dir\voice_duck.py`""
$s.WorkingDirectory = $dir
$s.Description = 'Lower other apps volume while Claude dictation is active'
$s.Save()
Start-Process -FilePath $pyw -ArgumentList "`"$dir\voice_duck.py`"" -WorkingDirectory $dir
Write-Output "Installed: $lnk"
