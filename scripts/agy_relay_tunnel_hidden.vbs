Option Explicit

Dim fso, shell, scriptDir, psScript, i, arg, extraArgs, pwshExe, cmd, exitCode
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
psScript = fso.BuildPath(scriptDir, "agy_relay_tunnel.ps1")

extraArgs = ""
For i = 0 To WScript.Arguments.Count - 1
    arg = CStr(WScript.Arguments(i))
    If InStr(arg, " ") > 0 Or InStr(arg, """") > 0 Or Len(arg) = 0 Then
        arg = """" & Replace(arg, """", "\""") & """"
    End If
    extraArgs = extraArgs & " " & arg
Next

pwshExe = "pwsh.exe"
If fso.FileExists("C:\Program Files\PowerShell\7\pwsh.exe") Then
    pwshExe = """C:\Program Files\PowerShell\7\pwsh.exe"""
End If

cmd = pwshExe & " -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & psScript & """" & extraArgs
On Error Resume Next
exitCode = shell.Run(cmd, 0, True)
If Err.Number <> 0 Then
    Err.Clear
    cmd = "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & psScript & """" & extraArgs
    exitCode = shell.Run(cmd, 0, True)
End If
On Error GoTo 0

WScript.Quit exitCode
