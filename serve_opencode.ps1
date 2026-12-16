param(
    [string]$HostAddr = "127.0.0.1",
    [int]$Port = 4096
)

$exe = (Get-Command opencode -ErrorAction Stop).Source
Write-Host "Starting OpenCode server on http://$HostAddr`:$Port using $exe ..."
if ($exe -match '\.(cmd|bat)$') {
    & cmd.exe /d /s /c $exe serve --hostname $HostAddr --port $Port
} else {
    & $exe serve --hostname $HostAddr --port $Port
}
