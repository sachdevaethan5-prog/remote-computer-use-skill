$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'remote-computer-use.lnk'
if (Test-Path $lnk) { Remove-Item $lnk; "removed $lnk" } else { "no logon shortcut" }
