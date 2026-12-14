param(
    [switch]$InstallTask,
    [switch]$UninstallTask,
    [switch]$StartDetached,
    [switch]$TestOnce,
    [string]$RemoteHost = "",
    [string]$RemoteUser = "ubuntu",
    [int]$LocalPort = 51520,
    [int]$RemotePort = 51520,
    [string]$PublicUrl = "",
    [string]$KeyPath = "$env:USERPROFILE\.ssh\relay_ed25519"
)

$ErrorActionPreference = "Stop"
$TaskName = "AGY-Relay-Tunnel"
$RunKeyPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"

function Assert-RelayParams {
    param([switch]$RequirePublicUrl)
    if ([string]::IsNullOrWhiteSpace($RemoteHost)) {
        throw "Missing required -RemoteHost. Usage: agy_relay_tunnel.ps1 -RemoteHost <host-or-ip> -PublicUrl <https://your-relay-domain> [-RemoteUser ubuntu] [-KeyPath <path>]"
    }
    if ($RequirePublicUrl -and [string]::IsNullOrWhiteSpace($PublicUrl)) {
        throw "Missing required -PublicUrl for -TestOnce. Usage: agy_relay_tunnel.ps1 -TestOnce -RemoteHost <host-or-ip> -PublicUrl <https://your-relay-domain>"
    }
}

function Get-SshArgs {
    return @(
        "-N", "-T",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "BatchMode=yes",
        "-o", "IdentitiesOnly=yes",
        "-i", $KeyPath,
        "-R", "127.0.0.1:${RemotePort}:127.0.0.1:${LocalPort}",
        "${RemoteUser}@${RemoteHost}"
    )
}

function Get-WscriptPath {
    $cmd = Get-Command wscript.exe -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) { return $cmd.Source }
    return (Join-Path $env:SystemRoot "System32\wscript.exe")
}

function Get-VbsPath {
    param([string]$ScriptPath)
    return (Join-Path (Split-Path -Parent $ScriptPath) "agy_relay_tunnel_hidden.vbs")
}

function Get-TunnelArgStr {
    param([string]$ScriptPath)
    $vbsPath = Get-VbsPath -ScriptPath $ScriptPath
    return "//nologo `"$vbsPath`" -RemoteHost `"$RemoteHost`" -RemoteUser `"$RemoteUser`" -LocalPort $LocalPort -RemotePort $RemotePort -PublicUrl `"$PublicUrl`" -KeyPath `"$KeyPath`""
}

if ($InstallTask) {
    Assert-RelayParams
    $scriptPath = $PSCommandPath
    $wscriptExe = Get-WscriptPath
    $argStr = Get-TunnelArgStr -ScriptPath $scriptPath
    $currentUser = if ($env:USERDOMAIN) { "$env:USERDOMAIN\$env:USERNAME" } else { $env:USERNAME }
    try {
        $action = New-ScheduledTaskAction -Execute $wscriptExe -Argument $argStr
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $currentUser
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Days 0)
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "Keep AGY Hub reverse SSH tunnel open to remote relay" -Force | Out-Null
        Remove-ItemProperty -Path $RunKeyPath -Name $TaskName -ErrorAction SilentlyContinue
        Write-Output "Installed Scheduled Task: $TaskName ($currentUser)"
    } catch {
        New-Item -Path $RunKeyPath -Force | Out-Null
        Set-ItemProperty -Path $RunKeyPath -Name $TaskName -Value "`"$wscriptExe`" $argStr"
        Write-Output "Task Scheduler denied; installed HKCU Run fallback: $TaskName"
    }
    exit 0
}

if ($UninstallTask) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Remove-ItemProperty -Path $RunKeyPath -Name $TaskName -ErrorAction SilentlyContinue
    Write-Output "Removed Scheduled Task and HKCU Run entry (if present): $TaskName"
    exit 0
}

Assert-RelayParams -RequirePublicUrl:$TestOnce

if (-not (Test-Path $KeyPath)) {
    throw "SSH key not found: $KeyPath"
}

if ($StartDetached) {
    $existing = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -and $_.CommandLine -match 'agy_relay_tunnel\.ps1' -and $_.CommandLine -notmatch '-(StartDetached|InstallTask|UninstallTask|TestOnce)'
    }
    if ($existing) {
        Write-Output "Tunnel loop already running (PID: $(($existing | Select-Object -ExpandProperty ProcessId) -join ','))"
        exit 0
    }
    $wscriptExe = Get-WscriptPath
    $argStr = Get-TunnelArgStr -ScriptPath $PSCommandPath
    $p = Start-Process -FilePath $wscriptExe -ArgumentList $argStr -PassThru
    Write-Output "Started detached relay tunnel loop via silent wrapper (PID: $($p.Id))"
    exit 0
}

if ($TestOnce) {
    $sshArgs = Get-SshArgs
    $proc = Start-Process -FilePath "ssh.exe" -ArgumentList $sshArgs -WindowStyle Hidden -PassThru
    $hubStartedLocalProbe = $false
    $probeListener = $null
    try {
        Start-Sleep -Seconds 3
        if ($proc.HasExited) {
            throw "Temporary ssh tunnel exited prematurely with code $($proc.ExitCode)"
        }
        $hubAlive = $false
        try {
            $null = Invoke-RestMethod -Uri "http://127.0.0.1:${LocalPort}/health" -TimeoutSec 1
            $hubAlive = $true
        } catch {
            $hubAlive = $false
        }
        $viaTunnel = ""
        if ($hubAlive) {
            $viaTunnel = (& curl.exe -fsS --max-time 8 "${PublicUrl}/health")
        } else {
            # Bind a temporary HTTP responder on 127.0.0.1:$LocalPort only to verify end-to-end reverse forwarding
            $probeListener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $LocalPort)
            $probeListener.Start()
            $curlPsi = [System.Diagnostics.ProcessStartInfo]::new("curl.exe", "-fsS --max-time 8 `"${PublicUrl}/health`"")
            $curlPsi.RedirectStandardOutput = $true
            $curlPsi.RedirectStandardError = $true
            $curlPsi.UseShellExecute = $false
            $curlPsi.CreateNoWindow = $true
            $curlProc = [System.Diagnostics.Process]::Start($curlPsi)
            $deadline = [DateTime]::UtcNow.AddSeconds(9)
            while (-not $curlProc.HasExited -and [DateTime]::UtcNow -lt $deadline) {
                if ($probeListener.Pending()) {
                    $client = $probeListener.AcceptTcpClient()
                    try {
                        $stream = $client.GetStream()
                        $stream.ReadTimeout = 1000
                        $reader = [System.IO.StreamReader]::new($stream)
                        while ($true) {
                            $line = $reader.ReadLine()
                            if ([string]::IsNullOrEmpty($line)) { break }
                        }
                        $body = '{"status":"probe_ok"}'
                        $respBytes = [System.Text.Encoding]::UTF8.GetBytes("HTTP/1.1 200 OK`r`nContent-Type: application/json`r`nContent-Length: $($body.Length)`r`nConnection: close`r`n`r`n$body")
                        $stream.Write($respBytes, 0, $respBytes.Length)
                        $stream.Flush()
                    } catch {
                    } finally {
                        $client.Close()
                    }
                } else {
                    Start-Sleep -Milliseconds 50
                }
            }
            $curlProc.WaitForExit(2000) | Out-Null
            $viaTunnel = $curlProc.StandardOutput.ReadToEnd().Trim()
        }
        [pscustomobject]@{
            ok = ($viaTunnel -match '"status"\s*:\s*"?(probe_)?ok' -or $viaTunnel -match '\bok\b')
            public_url = $PublicUrl
            tunnel_health = $viaTunnel
            hub_was_running = $hubAlive
        } | ConvertTo-Json -Compress
    } finally {
        if ($probeListener) {
            try { $probeListener.Stop() } catch {}
        }
        if ($proc -and -not $proc.HasExited) {
            Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        }
    }
    exit 0
}

while ($true) {
    $sshArgs = Get-SshArgs
    & ssh.exe @sshArgs
    Start-Sleep -Seconds 5
}
