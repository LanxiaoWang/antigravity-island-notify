<#
.SYNOPSIS
    Antigravity Windows Dynamic Island (CCIsland-Style) Resident Notification & Approval Overlay.
    STA WPF + HttpListener daemon. Zero external dependencies.
#>

[CmdletBinding()]
param(
    [int]$Port = 51519,
    [switch]$NoAutoHide,
    [switch]$TestCard,
    [string]$PythonExe = ""
)

$ErrorActionPreference = 'Stop'

# Ensure STA mode
if ([System.Threading.Thread]::CurrentThread.GetApartmentState() -ne [System.Threading.ApartmentState]::STA) {
    $script = $MyInvocation.MyCommand.Definition
    $argsList = @("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-STA", "-File", $script)
    if ($NoAutoHide) { $argsList += "-NoAutoHide" }
    if ($TestCard) { $argsList += "-TestCard" }
    if ($PythonExe) { $argsList += @("-PythonExe", $PythonExe) }
    Start-Process -FilePath "powershell.exe" -ArgumentList $argsList
    exit
}

$createdNew = $false
$islandMutex = [System.Threading.Mutex]::new($true, "Local\AntigravityDynamicIslandDaemon", [ref]$createdNew)
if (-not $createdNew) {
    exit 0
}
$global:IslandMutex = $islandMutex

# Win32 HiDPI, Focus & Mouse-Activate helper (must initialize DPI awareness BEFORE loading WPF)
$win32Source = @"
using System;
using System.Runtime.InteropServices;

public static class IslandWin32 {
    public const int GWL_EXSTYLE = -20;
    public const int WS_EX_NOACTIVATE = 0x08000000;
    public const int WS_EX_TOOLWINDOW = 0x00000080;
    public const int WM_MOUSEACTIVATE = 0x0021;
    public const int MA_NOACTIVATE = 3;

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr dpiFlag);

    [DllImport("shcore.dll")]
    private static extern int SetProcessDpiAwareness(int awareness);

    [DllImport("user32.dll")]
    private static extern bool SetProcessDPIAware();

    public static void EnableHiDpi() {
        try {
            // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (IntPtr)(-4)
            if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return;
        } catch {}
        try {
            // PROCESS_PER_MONITOR_DPI_AWARE = 2
            if (SetProcessDpiAwareness(2) == 0) return;
        } catch {}
        try {
            SetProcessDPIAware();
        } catch {}
    }

    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtr", SetLastError = true)]
    public static extern IntPtr GetWindowLongPtr64(IntPtr hWnd, int nIndex);

    [DllImport("user32.dll", EntryPoint = "GetWindowLong", SetLastError = true)]
    public static extern int GetWindowLong32(IntPtr hWnd, int nIndex);

    [DllImport("user32.dll", EntryPoint = "SetWindowLongPtr", SetLastError = true)]
    public static extern IntPtr SetWindowLongPtr64(IntPtr hWnd, int nIndex, IntPtr dwNewLong);

    [DllImport("user32.dll", EntryPoint = "SetWindowLong", SetLastError = true)]
    public static extern int SetWindowLong32(IntPtr hWnd, int nIndex, int dwNewLong);

    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();

    public const int SW_HIDE = 0;
    public const int SW_SHOWNOACTIVATE = 4;
    public static readonly IntPtr HWND_TOPMOST = new IntPtr(-1);
    public const uint SWP_NOMOVE = 0x0002;
    public const uint SWP_NOSIZE = 0x0001;
    public const uint SWP_NOACTIVATE = 0x0010;
    public const uint SWP_SHOWWINDOW = 0x0040;

    public static void ApplyNoActivate(IntPtr hwnd) {
        if (IntPtr.Size == 8) {
            IntPtr ex = GetWindowLongPtr64(hwnd, GWL_EXSTYLE);
            long val = ex.ToInt64() | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW;
            SetWindowLongPtr64(hwnd, GWL_EXSTYLE, new IntPtr(val));
        } else {
            int ex = GetWindowLong32(hwnd, GWL_EXSTYLE);
            int val = ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW;
            SetWindowLong32(hwnd, GWL_EXSTYLE, val);
        }
    }

    public static void ShowNoActivate(IntPtr hwnd) {
        if (hwnd == IntPtr.Zero) return;
        ApplyNoActivate(hwnd);
        ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW);
    }

    public static void HideWindow(IntPtr hwnd) {
        if (hwnd == IntPtr.Zero) return;
        ShowWindow(hwnd, SW_HIDE);
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct POINT {
        public int x;
        public int y;
        public POINT(int x, int y) {
            this.x = x;
            this.y = y;
        }
    }

    public const int MONITOR_DEFAULTTONEAREST = 2;
    public const int MDT_EFFECTIVE_DPI = 0;

    [DllImport("user32.dll")]
    public static extern IntPtr MonitorFromPoint(POINT pt, int dwFlags);

    [DllImport("shcore.dll")]
    public static extern int GetDpiForMonitor(IntPtr hmonitor, int dpiType, out uint dpiX, out uint dpiY);

    public static double GetMonitorScale(int physX, int physY) {
        try {
            IntPtr hMon = MonitorFromPoint(new POINT(physX, physY), MONITOR_DEFAULTTONEAREST);
            if (hMon != IntPtr.Zero) {
                uint dpiX = 96, dpiY = 96;
                if (GetDpiForMonitor(hMon, MDT_EFFECTIVE_DPI, out dpiX, out dpiY) == 0 && dpiX > 0) {
                    return (double)dpiX / 96.0;
                }
            }
        } catch {}
        return 1.0;
    }

    public static IntPtr WndProcHook(IntPtr hwnd, int msg, IntPtr wParam, IntPtr lParam, ref bool handled) {
        if (msg == WM_MOUSEACTIVATE) {
            handled = true;
            return new IntPtr(MA_NOACTIVATE);
        }
        return IntPtr.Zero;
    }
}
"@
Add-Type -TypeDefinition $win32Source
[void][IslandWin32]::EnableHiDpi()

Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase, System.Windows.Forms, System.Drawing

# Paths
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$configScript = Join-Path $scriptDir "agy_notify.py"
$pythonPrefixArgs = ""
$resolvedPy = $null
if ($PythonExe -and (Test-Path $PythonExe)) {
    $resolvedPy = $PythonExe
} else {
    $pyCmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pyCmd -and $pyCmd.Source -and (Test-Path $pyCmd.Source)) {
        $resolvedPy = $pyCmd.Source
    }
}
if ($resolvedPy) {
    $pythonExe = $resolvedPy
    $candidateW = Join-Path (Split-Path -Parent $resolvedPy) "pythonw.exe"
    $pythonw = if (Test-Path $candidateW) { $candidateW } else { $resolvedPy }
} else {
    $pyLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($pyLauncher -and $pyLauncher.Source) {
        $pythonExe = $pyLauncher.Source
        $pywLauncher = Join-Path (Split-Path -Parent $pyLauncher.Source) "pyw.exe"
        $pythonw = if (Test-Path $pywLauncher) { $pywLauncher } else { $pyLauncher.Source }
        $pythonPrefixArgs = "-3 "
    } else {
        $pythonExe = "python.exe"
        $pythonw = "pythonw.exe"
    }
}

$scratchDir = [System.IO.Path]::Combine($env:USERPROFILE, ".gemini\antigravity\scratch")
if (-not (Test-Path $scratchDir)) { [System.IO.Directory]::CreateDirectory($scratchDir) | Out-Null }
$stateFile = if ($env:AGY_ISLAND_STATE_PATH) { $env:AGY_ISLAND_STATE_PATH } else { [System.IO.Path]::Combine($scratchDir, "agy_island_state.json") }
$configJsonFile = if ($env:AGY_NOTIFY_CONFIG_PATH) { $env:AGY_NOTIFY_CONFIG_PATH } else { Join-Path (Split-Path -Parent $scriptDir) "config.json" }

# State & Configuration
$global:CurrentEvent = $null
$global:CurrentState = "Hidden" # "Hidden", "Pill", "Expanded"
$global:DirectSubmitMode = "all" # "safe", "all", "off"
$global:Token = [System.Guid]::NewGuid().ToString("N")
$global:ApprovalPollingActive = $false
$global:IsMouseHovering = $false
$script:WindowHandle = [IntPtr]::Zero
$script:WindowLoaded = $false
$script:PendingProcs = New-Object System.Collections.ArrayList
$script:IslandQueue = New-Object System.Collections.ArrayList
$script:EventGeneration = 0
$script:IsResolvingAction = $false
$script:UserCustomPos = $false
$script:CustomCenterPhysX = 0
$script:CustomPhysTop = 0
$script:DidDragMove = $false
$script:DragStartScreenPos = [System.Drawing.Point]::Empty
$global:DebugState = [System.Collections.Concurrent.ConcurrentDictionary[string,string]]::new()
$global:DebugState["state"] = "Hidden"
$global:DebugState["last_error"] = ""
$global:DebugState["events_seen"] = "0"

function Start-AsyncPython {
    param(
        [string]$Arguments,
        [scriptblock]$OnCompleted = $null,
        [switch]$UsePythonW,
        [hashtable]$Context = $null
    )
    $exe = if ($UsePythonW) { $script:pythonw } else { $script:pythonExe }
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $exe
    $psi.Arguments = "$($script:pythonPrefixArgs)$Arguments"
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = ($null -ne $OnCompleted)
    $psi.RedirectStandardError = $false
    $psi.CreateNoWindow = $true
    if ($OnCompleted) {
        $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    }

    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    try {
        [void]$proc.Start()
        [void]$script:PendingProcs.Add([pscustomobject]@{
            Proc      = $proc
            Callback  = $OnCompleted
            StartedAt = [DateTime]::UtcNow
            Context   = $Context
        })
    } catch {
        try { $proc.Dispose() } catch {}
    }
}

function Reload-DirectSubmitConfig() {
    try {
        $cfgFile = if ($env:AGY_NOTIFY_CONFIG_PATH) { $env:AGY_NOTIFY_CONFIG_PATH } else { $script:configJsonFile }
        if (Test-Path $cfgFile) {
            $cfgJson = [System.IO.File]::ReadAllText($cfgFile, [System.Text.Encoding]::UTF8)
            if ($cfgJson) {
                $cfgObj = $cfgJson | ConvertFrom-Json
                if ($cfgObj.island_direct_submit) {
                    $global:DirectSubmitMode = [string]$cfgObj.island_direct_submit
                }
            }
        }
    } catch {}
    UpdateDirectSubmitUi
}


# Read direct_submit config directly from config.json (avoids blocking cold startup on python.exe)
try {
    $cfgFile = $script:configJsonFile
    if (Test-Path $cfgFile) {
        $cfgJson = [System.IO.File]::ReadAllText($cfgFile, [System.Text.Encoding]::UTF8)
        if ($cfgJson) {
            $cfgObj = $cfgJson | ConvertFrom-Json
            if ($cfgObj.island_direct_submit) {
                $global:DirectSubmitMode = [string]$cfgObj.island_direct_submit
            }
        }
    }
} catch {}

# Find available listening port
$listener = $null
$activePort = $Port
for ($p = $Port; $p -le ($Port + 30); $p++) {
    try {
        $l = New-Object System.Net.HttpListener
        $l.Prefixes.Add("http://127.0.0.1:$p/")
        $l.Start()
        $listener = $l
        $activePort = $p
        break
    } catch {
        if ($l) { try { $l.Close() } catch {} }
    }
}

if (-not $listener) {
    Write-Error "Could not bind HttpListener to any port between $Port and $($Port + 30)"
    exit 1
}

# Write State File
$stateObj = @{
    port = $activePort
    pid = $PID
    token = $global:Token
}
$stateJson = $stateObj | ConvertTo-Json -Compress
[System.IO.File]::WriteAllText($stateFile, $stateJson, (New-Object System.Text.UTF8Encoding($false)))

# XAML UI Markup
[xml]$xaml = @"
<Window
    xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
    xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
    x:Name="IslandWindow"
    Title="Antigravity Dynamic Island"
    Width="540" Height="42"
    WindowStyle="None"
    AllowsTransparency="True"
    Background="Transparent"
    Topmost="True"
    ShowInTaskbar="False"
    ShowActivated="False"
    Focusable="False"
    UseLayoutRounding="True"
    SnapsToDevicePixels="True"
    TextOptions.TextFormattingMode="Display"
    TextOptions.TextRenderingMode="ClearType"
    RenderOptions.BitmapScalingMode="HighQuality"
    FontFamily="Microsoft YaHei UI, Segoe UI"
    SizeToContent="Height">
    <Grid>
        <Border x:Name="RootBorder"
                Background="#F2101216"
                BorderBrush="#38FFFFFF"
                BorderThickness="1"
                CornerRadius="21"
                Margin="6"
                SnapsToDevicePixels="True">
            <Border.Effect>
                <DropShadowEffect Color="#000000" BlurRadius="22" ShadowDepth="4" Opacity="0.55"/>
            </Border.Effect>
            <Grid>
                <!-- Compact Pill View -->
                <Grid x:Name="CompactView" Visibility="Visible" Height="36" Cursor="Hand" Background="Transparent">
                    <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="Auto"/>
                        <ColumnDefinition Width="*"/>
                        <ColumnDefinition Width="Auto"/>
                    </Grid.ColumnDefinitions>
                    
                    <StackPanel Orientation="Horizontal" Grid.Column="0" VerticalAlignment="Center" Margin="14,0,0,0">
                        <Ellipse x:Name="CompactDot" Width="8" Height="8" Fill="#10B981" Margin="0,0,10,0"/>
                        <TextBlock x:Name="CompactTitle" Text="Antigravity" Foreground="#FFFFFF" FontSize="12.5" FontWeight="SemiBold" VerticalAlignment="Center"/>
                    </StackPanel>
                    
                    <StackPanel Orientation="Horizontal" Grid.Column="1" VerticalAlignment="Center" Margin="10,0,0,0">
                        <Border x:Name="CompactBadgeBorder" Background="#222C38" CornerRadius="8" Padding="7,2" VerticalAlignment="Center">
                            <TextBlock x:Name="CompactBadgeText" Text="通知" Foreground="#93C5FD" FontSize="11" FontWeight="Medium"/>
                        </Border>
                        <Border x:Name="CompactQueueBadge" Background="#312E81" BorderBrush="#4F46E5" BorderThickness="1" CornerRadius="8" Padding="6,2" Margin="6,0,0,0" VerticalAlignment="Center" Visibility="Collapsed">
                            <TextBlock x:Name="CompactQueueText" Text="+1" Foreground="#C7D2FE" FontSize="10.5" FontWeight="Bold"/>
                        </Border>
                    </StackPanel>

                    <TextBlock x:Name="CompactExpandArrow" Grid.Column="2" Text="▾" Foreground="#9CA3AF" FontSize="14" Margin="0,0,14,0" VerticalAlignment="Center"/>
                </Grid>

                <!-- Expanded Panel View -->
                <Grid x:Name="ExpandedView" Visibility="Collapsed" Margin="16,14,16,16">
                    <Grid.RowDefinitions>
                        <RowDefinition Height="Auto"/>
                        <RowDefinition Height="*"/>
                        <RowDefinition Height="Auto"/>
                    </Grid.RowDefinitions>

                    <!-- Row 0: Header -->
                    <Grid Grid.Row="0" Margin="0,0,0,10">
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="Auto"/>
                            <ColumnDefinition Width="*"/>
                            <ColumnDefinition Width="Auto"/>
                        </Grid.ColumnDefinitions>

                        <!-- Left: Risk Pill + Session Title + Queue Badge -->
                        <StackPanel Grid.Column="0" Orientation="Horizontal" VerticalAlignment="Center">
                            <Border x:Name="ExpRiskBadge" Background="#1A2D23" BorderBrush="#2A4837" BorderThickness="1" CornerRadius="10" Padding="8,3" Margin="0,0,8,0">
                                <TextBlock x:Name="ExpRiskText" Text="📄 低风险" Foreground="#34D399" FontSize="11" FontWeight="Bold"/>
                            </Border>
                            <TextBlock x:Name="ExpSessionTitle" Text="ProjectB · 总指挥" Foreground="#FFFFFF" FontSize="13" FontWeight="Bold" VerticalAlignment="Center" MaxWidth="180" TextTrimming="CharacterEllipsis"/>
                            <Border x:Name="ExpQueueBadge" Background="#312E81" BorderBrush="#4F46E5" BorderThickness="1" CornerRadius="8" Padding="6,2" Margin="6,0,0,0" VerticalAlignment="Center" Visibility="Collapsed">
                                <TextBlock x:Name="ExpQueueText" Text="+1" Foreground="#C7D2FE" FontSize="10.5" FontWeight="Bold"/>
                            </Border>
                        </StackPanel>

                        <!-- Right: Direct Submit Toggle + Collapse + Close -->
                        <StackPanel Grid.Column="2" Orientation="Horizontal" VerticalAlignment="Center">
                            <Border x:Name="ExpDirectSubmitBtn" Background="#1E2430" BorderBrush="#3B4252" BorderThickness="1" CornerRadius="9" Padding="8,3" Margin="0,0,10,0" Cursor="Hand">
                                <TextBlock x:Name="ExpDirectSubmitText" Text="直批: 仅低风险" Foreground="#60A5FA" FontSize="11" FontWeight="Medium"/>
                            </Border>
                            <Border x:Name="ExpCollapseBtn" Padding="4" Margin="0,0,6,0" Cursor="Hand" Background="Transparent">
                                <TextBlock Text="▴" Foreground="#9CA3AF" FontSize="14" VerticalAlignment="Center"/>
                            </Border>
                            <Border x:Name="ExpCloseBtn" Padding="4" Cursor="Hand" Background="Transparent">
                                <TextBlock Text="✕" Foreground="#9CA3AF" FontSize="12" VerticalAlignment="Center"/>
                            </Border>
                        </StackPanel>
                    </Grid>

                    <!-- Row 1: Body -->
                    <StackPanel Grid.Row="1" Margin="0,0,0,12">
                        <TextBlock x:Name="ExpPurposeText" Text="清理报告与下载文件" Foreground="#FFFFFF" FontSize="13.5" FontWeight="SemiBold" Margin="0,0,0,8" TextWrapping="Wrap"/>
                        
                        <!-- Reason / Impact Strip -->
                        <Border x:Name="ExpReasonStrip" Background="#191D26" BorderBrush="#3B82F6" BorderThickness="3,0,0,0" CornerRadius="4" Padding="10,7" Margin="0,0,0,10">
                            <TextBlock x:Name="ExpReasonText" Text="在工作区外且对话未点名" Foreground="#D1D5DB" FontSize="12" TextWrapping="Wrap" LineHeight="17"/>
                        </Border>

                        <!-- Monospace Scrollable Box -->
                        <Border x:Name="ExpTargetsBox" Background="#090B0E" BorderBrush="#222731" BorderThickness="1" CornerRadius="10" Padding="10,8" MaxHeight="165">
                            <ScrollViewer VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled">
                                <StackPanel>
                                    <TextBlock x:Name="ExpTargetsList" Text="• 目标路径列表" Foreground="#A5B4FC" FontFamily="Consolas, Cascadia Code, monospace" FontSize="11.5" TextWrapping="Wrap" LineHeight="17"/>
                                    <TextBlock x:Name="ExpCommandPreview" Text="" Foreground="#818CF8" FontFamily="Consolas, Cascadia Code, monospace" FontSize="11" Margin="0,8,0,0" TextWrapping="Wrap" LineHeight="16" Visibility="Collapsed"/>
                                </StackPanel>
                            </ScrollViewer>
                        </Border>
                    </StackPanel>

                    <!-- Row 2: Footer Status Hint + Action Bar -->
                    <StackPanel Grid.Row="2">
                        <TextBlock x:Name="ExpStatusHint" Text="" Foreground="#9CA3AF" FontSize="11" TextWrapping="Wrap" Margin="0,0,0,8" Visibility="Collapsed"/>

                        <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" VerticalAlignment="Center">
                            <!-- Submit Button -->
                            <Border x:Name="ExpSubmitBtn" Background="#2F7CF6" CornerRadius="9" Padding="14,6" Margin="0,0,8,0" Cursor="Hand">
                                <TextBlock x:Name="ExpSubmitText" Text="✓ 批准 (Submit)" Foreground="#FFFFFF" FontSize="12" FontWeight="SemiBold"/>
                            </Border>

                            <!-- Skip Button -->
                            <Border x:Name="ExpSkipBtn" Background="#232731" BorderBrush="#3F4656" BorderThickness="1" CornerRadius="9" Padding="12,6" Margin="0,0,8,0" Cursor="Hand">
                                <TextBlock x:Name="ExpSkipText" Text="⏭ 跳过 (Skip)" Foreground="#E5E7EB" FontSize="12"/>
                            </Border>

                            <!-- Switch to AGY Button -->
                            <Border x:Name="ExpFocusBtn" Background="#1A202C" BorderBrush="#374151" BorderThickness="1" CornerRadius="9" Padding="12,6" Cursor="Hand">
                                <TextBlock x:Name="ExpFocusText" Text="↗ 切回 AGY" Foreground="#93C5FD" FontSize="12"/>
                            </Border>

                            <!-- Dismiss Button (for non-approval) -->
                            <Border x:Name="ExpDismissBtn" Background="#232731" CornerRadius="9" Padding="14,6" Cursor="Hand" Visibility="Collapsed">
                                <TextBlock x:Name="ExpDismissText" Text="知道了" Foreground="#FFFFFF" FontSize="12"/>
                            </Border>
                        </StackPanel>
                    </StackPanel>
                </Grid>
            </Grid>
        </Border>
    </Grid>
</Window>
"@

$reader = New-Object System.Xml.XmlNodeReader $xaml
$window = [System.Windows.Markup.XamlReader]::Load($reader)

# Get Named Controls
$rootBorder = $window.FindName("RootBorder")
$compactView = $window.FindName("CompactView")
$compactDot = $window.FindName("CompactDot")
$compactTitle = $window.FindName("CompactTitle")
$compactBadgeBorder = $window.FindName("CompactBadgeBorder")
$compactBadgeText = $window.FindName("CompactBadgeText")
$compactQueueBadge = $window.FindName("CompactQueueBadge")
$compactQueueText = $window.FindName("CompactQueueText")
$expandedView = $window.FindName("ExpandedView")
$expRiskBadge = $window.FindName("ExpRiskBadge")
$expRiskText = $window.FindName("ExpRiskText")
$expSessionTitle = $window.FindName("ExpSessionTitle")
$expQueueBadge = $window.FindName("ExpQueueBadge")
$expQueueText = $window.FindName("ExpQueueText")
$expDirectSubmitBtn = $window.FindName("ExpDirectSubmitBtn")
$expDirectSubmitText = $window.FindName("ExpDirectSubmitText")
$expCollapseBtn = $window.FindName("ExpCollapseBtn")
$expCloseBtn = $window.FindName("ExpCloseBtn")
$expPurposeText = $window.FindName("ExpPurposeText")
$expReasonStrip = $window.FindName("ExpReasonStrip")
$expReasonText = $window.FindName("ExpReasonText")
$expTargetsBox = $window.FindName("ExpTargetsBox")
$expTargetsList = $window.FindName("ExpTargetsList")
$expCommandPreview = $window.FindName("ExpCommandPreview")
$expStatusHint = $window.FindName("ExpStatusHint")
$expSubmitBtn = $window.FindName("ExpSubmitBtn")
$expSubmitText = $window.FindName("ExpSubmitText")
$expSkipBtn = $window.FindName("ExpSkipBtn")
$expSkipText = $window.FindName("ExpSkipText")
$expFocusBtn = $window.FindName("ExpFocusBtn")
$expDismissBtn = $window.FindName("ExpDismissBtn")

# Setup No-Activate on Source Initialized
$window.Add_SourceInitialized({
    $hwnd = (New-Object System.Windows.Interop.WindowInteropHelper($window)).Handle
    $script:WindowHandle = $hwnd
    [IslandWin32]::ApplyNoActivate($hwnd)
    $source = [System.Windows.Interop.HwndSource]::FromHwnd($hwnd)
    $script:WndHookDelegate = [Delegate]::CreateDelegate(
        [System.Windows.Interop.HwndSourceHook],
        [IslandWin32].GetMethod("WndProcHook")
    )
    $source.AddHook($script:WndHookDelegate)
})

$window.Add_Loaded({
    $script:WindowLoaded = $true
    if ($global:CurrentState -eq "Hidden") {
        CollapseAndHide
    } elseif ($global:CurrentState -eq "Pill") {
        SwitchToCompact
    } elseif ($global:CurrentState -eq "Expanded") {
        SwitchToExpanded
    }
})

function UpdateQueueUi() {
    try {
        $qCount = $script:IslandQueue.Count
        if ($qCount -gt 0) {
            $expQueueText.Text = "+$qCount"
            $expQueueBadge.Visibility = [System.Windows.Visibility]::Visible
            $compactQueueText.Text = "+$qCount"
            $compactQueueBadge.Visibility = [System.Windows.Visibility]::Visible
        } else {
            $expQueueBadge.Visibility = [System.Windows.Visibility]::Collapsed
            $compactQueueBadge.Visibility = [System.Windows.Visibility]::Collapsed
        }
    } catch {}
}

function Get-CurrentWindowScale() {
    try {
        $source = [System.Windows.PresentationSource]::FromVisual($window)
        if ($source -and $source.CompositionTarget) {
            $m11 = [double]$source.CompositionTarget.TransformToDevice.M11
            if ($m11 -gt 0) { return $m11 }
        }
    } catch {}
    return 1.0
}

function Get-ScreenDipsRect([System.Windows.Forms.Screen]$scr, [double]$scale = 0.0) {
    if ($scale -le 0) { $scale = Get-CurrentWindowScale }
    if ($scale -le 0) { $scale = 1.0 }
    return [pscustomobject]@{
        Left   = [double]$scr.WorkingArea.Left / $scale
        Top    = [double]$scr.WorkingArea.Top / $scale
        Width  = [double]$scr.WorkingArea.Width / $scale
        Height = [double]$scr.WorkingArea.Height / $scale
        Right  = [double]$scr.WorkingArea.Right / $scale
        Bottom = [double]$scr.WorkingArea.Bottom / $scale
    }
}

function PositionWindow([double]$targetWidth) {
    $window.Width = $targetWidth
    try { $window.UpdateLayout() } catch {}

    $curScreen = $null
    if ($script:UserCustomPos) {
        $pt = New-Object System.Drawing.Point([int]$script:CustomCenterPhysX, [int]$script:CustomPhysTop)
        $curScreen = [System.Windows.Forms.Screen]::FromPoint($pt)
    }
    if (-not $curScreen) {
        $curPt = [System.Windows.Forms.Cursor]::Position
        $curScreen = [System.Windows.Forms.Screen]::FromPoint($curPt)
    }
    if (-not $curScreen) {
        $curScreen = [System.Windows.Forms.Screen]::PrimaryScreen
    }

    $winScale = Get-CurrentWindowScale
    $dips = Get-ScreenDipsRect $curScreen $winScale

    $newLeft = 0.0
    $newTop = 0.0

    if ($script:UserCustomPos) {
        $centerDipX = $script:CustomCenterPhysX / $winScale
        $topDipY = $script:CustomPhysTop / $winScale
        $newLeft = $centerDipX - ($targetWidth / 2.0)
        $newTop = $topDipY
    } else {
        $newLeft = $dips.Left + (($dips.Width - $targetWidth) / 2.0)
        $newTop = $dips.Top + 10.0
    }

    $actualH = if ($window.ActualHeight -gt 0) { $window.ActualHeight } else { 48.0 }

    # Clamp within that monitor's DIP WorkingArea
    if ($newLeft -lt ($dips.Left + 4.0)) { $newLeft = $dips.Left + 4.0 }
    if (($newLeft + $targetWidth) -gt ($dips.Right - 4.0)) { $newLeft = $dips.Right - $targetWidth - 4.0 }
    if ($newTop -lt ($dips.Top + 4.0)) { $newTop = $dips.Top + 4.0 }
    if (($newTop + $actualH) -gt ($dips.Bottom - 4.0)) { $newTop = $dips.Bottom - $actualH - 4.0 }

    return [pscustomobject]@{ Left = $newLeft; Top = $newTop }
}

# Initial position docked near top of active screen
$initPos = PositionWindow 540.0
$window.Left = $initPos.Left
$window.Top = $initPos.Top

# Allow dragging window on header/pill with drag memory and no false-expand
$compactView.Add_MouseLeftButtonDown({
    $script:DragStartScreenPos = [System.Windows.Forms.Cursor]::Position
    $script:DidDragMove = $false
    $window.BeginAnimation([System.Windows.Window]::LeftProperty, $null)
    $window.BeginAnimation([System.Windows.Window]::WidthProperty, $null)
    try { $window.DragMove() } catch {}
    $endPos = [System.Windows.Forms.Cursor]::Position
    if ([Math]::Abs($endPos.X - $script:DragStartScreenPos.X) -gt 4 -or [Math]::Abs($endPos.Y - $script:DragStartScreenPos.Y) -gt 4) {
        $script:DidDragMove = $true
        $script:UserCustomPos = $true
        $scale = [IslandWin32]::GetMonitorScale($endPos.X, $endPos.Y)
        if ($scale -le 0) { $scale = 1.0 }
        $script:CustomCenterPhysX = [int](($window.Left + ($window.Width / 2.0)) * $scale)
        $script:CustomPhysTop = [int]($window.Top * $scale)
    }
})

$compactView.Add_MouseLeftButtonUp({
    if (-not $script:DidDragMove) {
        SwitchToExpanded
    }
    $script:DidDragMove = $false
})

$window.FindName("ExpandedView").Add_MouseLeftButtonDown({
    # Only drag if clicking outside buttons/scroll
    $pt = [System.Windows.Input.Mouse]::GetPosition($window)
    if ($pt.Y -lt 40) {
        $startPos = [System.Windows.Forms.Cursor]::Position
        $window.BeginAnimation([System.Windows.Window]::LeftProperty, $null)
        $window.BeginAnimation([System.Windows.Window]::WidthProperty, $null)
        try { $window.DragMove() } catch {}
        $endPos = [System.Windows.Forms.Cursor]::Position
        if ([Math]::Abs($endPos.X - $startPos.X) -gt 4 -or [Math]::Abs($endPos.Y - $startPos.Y) -gt 4) {
            $script:UserCustomPos = $true
            $scale = [IslandWin32]::GetMonitorScale($endPos.X, $endPos.Y)
            if ($scale -le 0) { $scale = 1.0 }
            $script:CustomCenterPhysX = [int](($window.Left + ($window.Width / 2.0)) * $scale)
            $script:CustomPhysTop = [int]($window.Top * $scale)
        }
    }
})

# Dismiss Timer for info / success / non-approval
$dismissTimer = New-Object System.Windows.Threading.DispatcherTimer
$dismissTimer.Interval = [TimeSpan]::FromSeconds(5)
$dismissTimer.Add_Tick({
    $dismissTimer.Stop()
    if ($dismissTimer.Tag -eq $script:EventGeneration -and -not $global:IsMouseHovering -and $global:CurrentState -ne "Hidden" -and $global:CurrentEvent -and $global:CurrentEvent.type -ne "approval") {
        AdvanceQueueOrHide
    }
})

$script:PreClickFgHwnd = [long]0
function Capture-NonIslandForeground() {
    try {
        $fg = [IslandWin32]::GetForegroundWindow()
        if ($fg -ne [IntPtr]::Zero -and $fg -ne $script:WindowHandle) {
            $script:PreClickFgHwnd = $fg.ToInt64()
        }
    } catch {}
}

$window.Add_MouseEnter({
    $global:IsMouseHovering = $true
    Capture-NonIslandForeground
})
$window.Add_PreviewMouseLeftButtonDown({
    Capture-NonIslandForeground
})
$window.Add_MouseLeave({
    $global:IsMouseHovering = $false
    if ($global:CurrentState -ne "Hidden" -and $global:CurrentEvent -and $global:CurrentEvent.type -ne "approval" -and -not $NoAutoHide) {
        $dismissTimer.Stop()
        $dismissTimer.Interval = [TimeSpan]::FromSeconds(2.5)
        $dismissTimer.Tag = $script:EventGeneration
        $dismissTimer.Start()
    }
})

# Approval Background Polling Timer (every 900ms) with DOM race fix
$script:ApprovalShownAt = [DateTime]::UtcNow
$script:ApprovalSeenPending = $false
$script:ApprovalMissStreak = 0
$script:ApprovalCheckInFlight = $false

$pollApprovalTimer = New-Object System.Windows.Threading.DispatcherTimer
$pollApprovalTimer.Interval = [TimeSpan]::FromMilliseconds(900)
$pollApprovalTimer.Add_Tick({
    if (-not $global:ApprovalPollingActive -or -not $global:CurrentEvent) {
        $pollApprovalTimer.Stop()
        return
    }
    if ($script:ApprovalCheckInFlight) { return }

    $cid = [string]$global:CurrentEvent.conversation_id
    if (-not $cid) { return }

    $curGen = $script:EventGeneration
    $script:ApprovalCheckInFlight = $true
    $argsStr = "`"$configScript`" check-approval --conversation-id `"$cid`""
    Start-AsyncPython -Arguments $argsStr -UsePythonW -Context @{ Generation = $curGen; ConversationId = $cid } -OnCompleted {
        param($out, $ctx)
        try {
            if ($ctx -and $ctx.Generation -ne $script:EventGeneration) { return }
            if ($out) {
                $chk = $out | ConvertFrom-Json
                if ($chk.pending -eq $true) {
                    $script:ApprovalSeenPending = $true
                    $script:ApprovalMissStreak = 0
                } elseif ($chk.pending -eq $false -and $chk.status -eq "resolved") {
                    $elapsed = ([DateTime]::UtcNow - $script:ApprovalShownAt).TotalSeconds
                    if ((-not $script:ApprovalSeenPending) -and ($elapsed -lt 2.2)) {
                        # Grace period for AGY DOM mount, ignore
                    } else {
                        $script:ApprovalMissStreak++
                        if (($script:ApprovalSeenPending -and $script:ApprovalMissStreak -ge 2) -or ($script:ApprovalMissStreak -ge 3)) {
                            $ctxCid = if ($ctx) { [string]$ctx.ConversationId } else { "" }
                            if ($global:CurrentEvent -and [string]$global:CurrentEvent.conversation_id -eq $ctxCid) {
                                $pollApprovalTimer.Stop()
                                $global:ApprovalPollingActive = $false
                                AdvanceQueueOrHide
                            }
                        }
                    }
                }
            }
        } catch {}
        finally {
            $script:ApprovalCheckInFlight = $false
        }
    }
})

function UpdateDirectSubmitUi() {
    switch ($global:DirectSubmitMode) {
        "safe" {
            $expDirectSubmitText.Text = "直批: 仅低风险"
            $expDirectSubmitText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#60A5FA")
        }
        "all" {
            $expDirectSubmitText.Text = "直批: 全开"
            $expDirectSubmitText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#34D399")
        }
        "off" {
            $expDirectSubmitText.Text = "直批: 关"
            $expDirectSubmitText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#9CA3AF")
        }
    }
    RefreshApprovalSubmitButtonState
}

function CycleDirectSubmit() {
    switch ($global:DirectSubmitMode) {
        "safe" { $global:DirectSubmitMode = "all" }
        "all" { $global:DirectSubmitMode = "off" }
        "off" { $global:DirectSubmitMode = "safe" }
    }
    UpdateDirectSubmitUi
    $mode = $global:DirectSubmitMode
    $argsStr = "`"$configScript`" config --direct-submit $mode"
    Start-AsyncPython -Arguments $argsStr -UsePythonW
}

function Set-StatusHint([string]$text, [string]$colorHex = "#9CA3AF") {
    $expStatusHint.Text = $text
    if ($text) {
        $expStatusHint.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString($colorHex)
        $expStatusHint.Visibility = [System.Windows.Visibility]::Visible
    } else {
        $expStatusHint.Visibility = [System.Windows.Visibility]::Collapsed
    }
}

function RefreshApprovalSubmitButtonState() {
    if (-not $global:CurrentEvent -or $global:CurrentEvent.type -ne "approval") { return }
    if ($script:IsResolvingAction) {
        $expSubmitBtn.IsEnabled = $false
        return
    }
    $risk = "low"
    if ($global:CurrentEvent.meta -and $global:CurrentEvent.meta.risk_level) {
        $risk = [string]$global:CurrentEvent.meta.risk_level
    }

    $isLocked = ($global:DirectSubmitMode -eq "off") -or ($global:DirectSubmitMode -eq "safe" -and $risk -ne "low")

    if ($isLocked) {
        $expSubmitBtn.IsEnabled = $false
        $expSubmitBtn.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#232731")
        $expSubmitBtn.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#374151")
        $expSubmitBtn.BorderThickness = 1
        $expSubmitText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#6B7280")
        $expSubmitText.Text = "🔒 需切回或开直批"
        Set-StatusHint "🔒 仅低风险可直批（点击上方开关解锁或点切回）" "#FBBF24"
    } else {
        $expSubmitBtn.IsEnabled = $true
        $expSubmitBtn.BorderThickness = 0
        $expSubmitText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#FFFFFF")
        switch ($risk) {
            "high" {
                $expSubmitBtn.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#DC2626")
                $expSubmitText.Text = "✓ 批准高危 (Submit)"
                Set-StatusHint "⚠ 高危直批已开启：点击将直接提交" "#FCA5A5"
            }
            "warn" {
                $expSubmitBtn.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#D97706")
                $expSubmitText.Text = "✓ 批准 (Submit)"
                Set-StatusHint "⚠ 留意级直批：点击将直接提交" "#FCD34D"
            }
            default {
                $expSubmitBtn.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#2F7CF6")
                $expSubmitText.Text = "✓ 批准 (Submit)"
                Set-StatusHint ""
            }
        }
    }
}

function Sync-DebugState([double]$targetW = 0.0, [double]$targetL = [double]::NaN, [double]$targetT = [double]::NaN) {
    try {
        $w = if ($targetW -gt 0) { [int]$targetW } else { [int]$window.ActualWidth }
        if ($w -le 0) { $w = [int]$window.Width }
        $left = if (-not [double]::IsNaN($targetL)) { [int]$targetL } else { [int]$window.Left }
        $top = if (-not [double]::IsNaN($targetT)) { [int]$targetT } else { [int]$window.Top }
        $h = [int]$window.ActualHeight
        if ($h -le 0) { $h = [int]$window.Height }
        $global:DebugState["state"] = [string]$global:CurrentState
        $global:DebugState["visible"] = [string]$window.IsVisible
        $global:DebugState["bounds"] = "$left,$top,$w,$h"
    } catch {}
}

function Invoke-IslandTransition([double]$targetWidth, [System.Windows.Visibility]$compactVis, [System.Windows.Visibility]$expandedVis, [double]$cornerRadius, [string]$targetState) {
    $global:CurrentState = $targetState
    $wasVisible = ($window.Visibility -eq [System.Windows.Visibility]::Visible)
    $prevW = if ($window.ActualWidth -gt 0) { $window.ActualWidth } else { $window.Width }
    $prevL = $window.Left

    $window.BeginAnimation([System.Windows.Window]::WidthProperty, $null)
    $window.BeginAnimation([System.Windows.Window]::LeftProperty, $null)
    $window.BeginAnimation([System.Windows.Window]::OpacityProperty, $null)

    $compactView.Visibility = $compactVis
    $expandedView.Visibility = $expandedVis
    $rootBorder.CornerRadius = New-Object System.Windows.CornerRadius($cornerRadius)

    $pos = PositionWindow $targetWidth
    $window.Width = $targetWidth
    $window.Left = $pos.Left
    $window.Top = $pos.Top
    $window.Opacity = 1.0

    $ease = New-Object System.Windows.Media.Animation.CubicEase
    $ease.EasingMode = [System.Windows.Media.Animation.EasingMode]::EaseOut

    if ($wasVisible -and $prevW -gt 0 -and [Math]::Abs($prevW - $targetWidth) -gt 1.0) {
        $animW = New-Object System.Windows.Media.Animation.DoubleAnimation
        $animW.From = $prevW
        $animW.To = $targetWidth
        $animW.Duration = New-Object System.Windows.Duration([TimeSpan]::FromMilliseconds(160))
        $animW.EasingFunction = $ease
        $animW.FillBehavior = [System.Windows.Media.Animation.FillBehavior]::Stop

        $animL = New-Object System.Windows.Media.Animation.DoubleAnimation
        $animL.From = $prevL
        $animL.To = $pos.Left
        $animL.Duration = New-Object System.Windows.Duration([TimeSpan]::FromMilliseconds(160))
        $animL.EasingFunction = $ease
        $animL.FillBehavior = [System.Windows.Media.Animation.FillBehavior]::Stop

        $window.BeginAnimation([System.Windows.Window]::WidthProperty, $animW)
        $window.BeginAnimation([System.Windows.Window]::LeftProperty, $animL)
    }

    if (-not $wasVisible) {
        $animOp = New-Object System.Windows.Media.Animation.DoubleAnimation
        $animOp.From = 0.0
        $animOp.To = 1.0
        $animOp.Duration = New-Object System.Windows.Duration([TimeSpan]::FromMilliseconds(140))
        $animOp.FillBehavior = [System.Windows.Media.Animation.FillBehavior]::Stop
        $window.BeginAnimation([System.Windows.Window]::OpacityProperty, $animOp)
    }

    $window.Visibility = [System.Windows.Visibility]::Visible
    if ($script:WindowHandle -ne [IntPtr]::Zero) {
        [IslandWin32]::ShowNoActivate($script:WindowHandle)
    }
    Sync-DebugState $targetWidth $pos.Left $pos.Top
}

function SwitchToCompact() {
    Invoke-IslandTransition 340.0 ([System.Windows.Visibility]::Visible) ([System.Windows.Visibility]::Collapsed) 20 "Pill"
}

function SwitchToExpanded() {
    Invoke-IslandTransition 540.0 ([System.Windows.Visibility]::Collapsed) ([System.Windows.Visibility]::Visible) 22 "Expanded"
}

function AdvanceQueueOrHide([switch]$ForceHide) {
    if (-not $ForceHide -and $script:IslandQueue.Count -gt 0) {
        $nextEv = $script:IslandQueue[0]
        $script:IslandQueue.RemoveAt(0)
        UpdateQueueUi
        RenderEvent $nextEv
        return
    }
    CollapseAndHide
}

function CollapseAndHide() {
    $script:EventGeneration++
    $script:IsResolvingAction = $false
    $global:CurrentState = "Hidden"
    $pollApprovalTimer.Stop()
    $global:ApprovalPollingActive = $false
    $dismissTimer.Stop()
    $window.Visibility = [System.Windows.Visibility]::Collapsed
    if ($script:WindowHandle -ne [IntPtr]::Zero) {
        [IslandWin32]::HideWindow($script:WindowHandle)
    }
    Sync-DebugState
}

function RenderEvent($ev) {
    $script:EventGeneration++
    $script:IsResolvingAction = $false
    $dismissTimer.Stop()
    Reload-DirectSubmitConfig
    $global:CurrentEvent = $ev
    $isApproval = ($ev.type -eq "approval")
    $meta = $ev.meta

    # Compact pill updates
    $dotBrush = switch ($ev.level) {
        "success" { "#10B981" }
        "question" { "#F59E0B" }
        "warn" { "#F59E0B" }
        "error" { "#EF4444" }
        "urgent" { "#EF4444" }
        default { "#3B82F6" }
    }
    $compactDot.Fill = [System.Windows.Media.BrushConverter]::new().ConvertFromString($dotBrush)
    
    $cTitle = if ($ev.conversation_title) { $ev.conversation_title } else { "Antigravity" }
    $compactTitle.Text = $cTitle
    
    $badgeText = if ($isApproval) {
        "待审批"
    } else {
        switch ($ev.level) {
            "success" { "已完成" }
            "question" { "待确认" }
            "warn" { "需留意" }
            "error" { "报错" }
            "urgent" { "加急" }
            default { "通知" }
        }
    }
    $compactBadgeText.Text = $badgeText

    UpdateQueueUi

    $expSessionTitle.Text = $cTitle

    if ($isApproval) {
        $expDirectSubmitBtn.Visibility = [System.Windows.Visibility]::Visible
        # Risk badge & reason strip for approvals
        $risk = "low"
        if ($meta -and $meta.risk_level) { $risk = [string]$meta.risk_level }
        switch ($risk) {
            "high" {
                $expRiskBadge.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#321616")
                $expRiskBadge.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#6B2121")
                $expRiskText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#F87171")
                $expRiskText.Text = "🛑 高危"
                $expReasonStrip.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#EF4444")
            }
            "warn" {
                $expRiskBadge.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#322616")
                $expRiskBadge.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#664918")
                $expRiskText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#FBBF24")
                $expRiskText.Text = "⚠️ 需留意"
                $expReasonStrip.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#F59E0B")
            }
            default {
                $expRiskBadge.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#1A2D23")
                $expRiskBadge.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#2A4837")
                $expRiskText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#34D399")
                $expRiskText.Text = "📄 低风险"
                $expReasonStrip.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#10B981")
            }
        }

        # Purpose & Reason
        $purpose = ""
        if ($meta -and $meta.purpose) { $purpose = [string]$meta.purpose }
        if (-not $purpose) { $purpose = [string]$ev.title }
        $expPurposeText.Text = $purpose

        $reason = ""
        if ($meta -and $meta.reason_detail) { $reason = "原因：" + [string]$meta.reason_detail }
        elseif ($meta -and $meta.summary) { $reason = [string]$meta.summary }
        elseif ($ev.message) { $reason = [string]$ev.message }
        $expReasonText.Text = $reason

        # Targets & Monospace Box
        $lines = @()
        if ($meta -and $meta.targets -and $meta.targets.Count -gt 0) {
            foreach ($t in $meta.targets) {
                $p = if ($t.path) { $t.path } else { [string]$t }
                $sz = if ($t.size_str) { " [" + $t.size_str + "]" } else { "" }
                $lines += "• $p$sz"
            }
        } elseif ($meta -and $meta.summary) {
            $lines += "• " + [string]$meta.summary
        } elseif ($ev.message) {
            $lines += "• " + [string]$ev.message
        }
        $expTargetsList.Text = ($lines -join "`n")

        if ($meta -and $meta.command) {
            $expCommandPreview.Text = "$ " + [string]$meta.command
            $expCommandPreview.Visibility = [System.Windows.Visibility]::Visible
        } else {
            $expCommandPreview.Visibility = [System.Windows.Visibility]::Collapsed
        }
        $expTargetsBox.Visibility = [System.Windows.Visibility]::Visible

        UpdateDirectSubmitUi

        # Action bar buttons
        $expSubmitBtn.Visibility = [System.Windows.Visibility]::Visible
        $expSkipBtn.Visibility = [System.Windows.Visibility]::Visible
        $expSkipBtn.IsEnabled = $true
        $expSkipText.Text = "⏭ 跳过 (Skip)"
        $expFocusBtn.Visibility = [System.Windows.Visibility]::Visible
        $expDismissBtn.Visibility = [System.Windows.Visibility]::Collapsed
        RefreshApprovalSubmitButtonState

        # Start polling AGY DOM for pending card
        if ($ev.conversation_id) {
            $script:ApprovalShownAt = [DateTime]::UtcNow
            $script:ApprovalSeenPending = $false
            $script:ApprovalMissStreak = 0
            $script:ApprovalCheckInFlight = $false
            $global:ApprovalPollingActive = $true
            $pollApprovalTimer.Start()
        }

        SwitchToExpanded
    } else {
        # Non-approval Notification UI
        $expDirectSubmitBtn.Visibility = [System.Windows.Visibility]::Collapsed

        switch ($ev.level) {
            "success" {
                $expRiskBadge.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#1A2D23")
                $expRiskBadge.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#2A4837")
                $expRiskText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#10B981")
                $expRiskText.Text = "✓ 已完成"
                $expReasonStrip.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#10B981")
            }
            "question" {
                $expRiskBadge.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#322616")
                $expRiskBadge.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#664918")
                $expRiskText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#F59E0B")
                $expRiskText.Text = "❓ 待确认"
                $expReasonStrip.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#F59E0B")
            }
            "warn" {
                $expRiskBadge.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#322616")
                $expRiskBadge.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#664918")
                $expRiskText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#F59E0B")
                $expRiskText.Text = "⚠ 需留意"
                $expReasonStrip.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#F59E0B")
            }
            "error" {
                $expRiskBadge.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#321616")
                $expRiskBadge.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#6B2121")
                $expRiskText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#EF4444")
                $expRiskText.Text = "✕ 阻塞报错"
                $expReasonStrip.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#EF4444")
            }
            "urgent" {
                $expRiskBadge.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#321616")
                $expRiskBadge.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#6B2121")
                $expRiskText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#EF4444")
                $expRiskText.Text = "✕ 阻塞报错"
                $expReasonStrip.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#EF4444")
            }
            default {
                $expRiskBadge.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#192338")
                $expRiskBadge.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#243352")
                $expRiskText.Foreground = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#3B82F6")
                $expRiskText.Text = "ℹ 通知"
                $expReasonStrip.BorderBrush = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#3B82F6")
            }
        }

        # Avoid duplicate text
        $expPurposeText.Text = [string]$ev.title
        $expReasonText.Text = [string]$ev.message

        $hasTargets = ($meta -and $meta.targets -and $meta.targets.Count -gt 0)
        $hasCommand = ($meta -and $meta.command)
        if (-not $hasTargets -and -not $hasCommand) {
            $expTargetsBox.Visibility = [System.Windows.Visibility]::Collapsed
        } else {
            $lines = @()
            if ($hasTargets) {
                foreach ($t in $meta.targets) {
                    $p = if ($t.path) { $t.path } else { [string]$t }
                    $sz = if ($t.size_str) { " [" + $t.size_str + "]" } else { "" }
                    $lines += "• $p$sz"
                }
            }
            $expTargetsList.Text = ($lines -join "`n")
            if ($hasCommand) {
                $expCommandPreview.Text = "$ " + [string]$meta.command
                $expCommandPreview.Visibility = [System.Windows.Visibility]::Visible
            } else {
                $expCommandPreview.Visibility = [System.Windows.Visibility]::Collapsed
            }
            $expTargetsBox.Visibility = [System.Windows.Visibility]::Visible
        }

        # Action bar buttons for notification
        $expSubmitBtn.Visibility = [System.Windows.Visibility]::Collapsed
        $expSkipBtn.Visibility = [System.Windows.Visibility]::Collapsed
        $expFocusBtn.Visibility = [System.Windows.Visibility]::Visible
        $expDismissBtn.Visibility = [System.Windows.Visibility]::Visible
        Set-StatusHint ""
        $pollApprovalTimer.Stop()
        $global:ApprovalPollingActive = $false

        if (-not $NoAutoHide) {
            $dismissTimer.Interval = [TimeSpan]::FromSeconds(5)
            $dismissTimer.Tag = $script:EventGeneration
            $dismissTimer.Start()
        }

        # Auto-expand for question/error/urgent/-TestCard, compact pill for info/success
        if ($ev.level -in @("question", "error", "urgent") -or $TestCard) {
            SwitchToExpanded
        } else {
            SwitchToCompact
        }
    }
}

# Event Handlers
$expCollapseBtn.Add_MouseLeftButtonUp({
    SwitchToCompact
})

$expCloseBtn.Add_MouseLeftButtonUp({
    if ($script:IslandQueue.Count -gt 0) {
        AdvanceQueueOrHide
    } else {
        CollapseAndHide
    }
})

$expDirectSubmitBtn.Add_MouseLeftButtonUp({
    CycleDirectSubmit
})

$expFocusBtn.Add_MouseLeftButtonUp({
    $uri = if ($global:CurrentEvent -and $global:CurrentEvent.uri) { $global:CurrentEvent.uri } else { "agy-focus://focus" }
    $argsStr = "`"$configScript`" focus `"$uri`""
    Start-AsyncPython -Arguments $argsStr -UsePythonW
    AdvanceQueueOrHide
})

$expDismissBtn.Add_MouseLeftButtonUp({
    AdvanceQueueOrHide
})

$expSubmitBtn.Add_MouseLeftButtonUp({
    if (-not $expSubmitBtn.IsEnabled) { return }
    $cid = if ($global:CurrentEvent) { [string]$global:CurrentEvent.conversation_id } else { "" }
    $evId = if ($global:CurrentEvent -and $global:CurrentEvent.event_id) { [string]$global:CurrentEvent.event_id } else { "" }
    $fgNow = [IslandWin32]::GetForegroundWindow()
    $callerHwnd = if ($fgNow -ne [IntPtr]::Zero -and $fgNow -ne $script:WindowHandle) { $fgNow.ToInt64() } else { $script:PreClickFgHwnd }
    $curGen = $script:EventGeneration
    $script:IsResolvingAction = $true
    $expSubmitBtn.IsEnabled = $false
    $expSubmitText.Text = "提交中..."

    if ($evId) {
        $argsStr = "`"$configScript`" resolve-event --event-id `"$evId`" --conversation-id `"$cid`" --action submit --source island --caller-hwnd $callerHwnd"
    } else {
        $argsStr = "`"$configScript`" resolve-approval --conversation-id `"$cid`" --action submit --caller-hwnd $callerHwnd"
    }
    if ($global:CurrentEvent -and $global:CurrentEvent.meta -and $global:CurrentEvent.meta.command) {
        $rawCmd = [string]$global:CurrentEvent.meta.command
        if ($rawCmd) {
            $cmdB64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($rawCmd))
            $argsStr += " --expected-command-b64 `"$cmdB64`""
        }
    }

    Start-AsyncPython -Arguments $argsStr -UsePythonW -Context @{ Generation = $curGen; ConversationId = $cid } -OnCompleted {
        param($out, $ctx)
        if ($ctx -and $ctx.Generation -ne $script:EventGeneration) { return }
        $res = $null
        try { if ($out) { $res = $out | ConvertFrom-Json } } catch {}
        if ($res -and ($res.ok -or $res.error -eq "already_resolved")) {
            $expSubmitText.Text = if ($res.ok) { "已批准 ✓" } else { "已在其他端处理" }
            $expSubmitBtn.Background = [System.Windows.Media.BrushConverter]::new().ConvertFromString("#10B981")
            $oneShot = New-Object System.Windows.Threading.DispatcherTimer
            $oneShot.Interval = [TimeSpan]::FromMilliseconds(600)
            $oneShot.Tag = $ctx.Generation
            $oneShot.Add_Tick({
                param($sender, $e)
                $sender.Stop()
                if ($sender.Tag -ne $script:EventGeneration) { return }
                AdvanceQueueOrHide
            })
            $oneShot.Start()
        } else {
            $script:IsResolvingAction = $false
            $riskNow = if ($global:CurrentEvent -and $global:CurrentEvent.meta -and $global:CurrentEvent.meta.risk_level) { [string]$global:CurrentEvent.meta.risk_level } else { "low" }
            $isLockedNow = ($global:DirectSubmitMode -eq "off") -or ($global:DirectSubmitMode -eq "safe" -and $riskNow -ne "low")
            if ($isLockedNow) {
                RefreshApprovalSubmitButtonState
            } else {
                $why = if ($res -and $res.reason) { [string]$res.reason } elseif ($res -and $res.detail -and $res.detail.reason) { [string]$res.detail.reason } elseif ($res -and $res.error) { [string]$res.error } else { "no_reply" }
                $expSubmitText.Text = "↻ 未命中 · 重试"
                Set-StatusHint "⚠ 未命中卡片 ($why)，请点「切回 AGY」确认" "#FCA5A5"
                $expSubmitBtn.IsEnabled = $true
            }
        }
    }
})

$expSkipBtn.Add_MouseLeftButtonUp({
    if (-not $expSkipBtn.IsEnabled) { return }
    $cid = if ($global:CurrentEvent) { [string]$global:CurrentEvent.conversation_id } else { "" }
    $evId = if ($global:CurrentEvent -and $global:CurrentEvent.event_id) { [string]$global:CurrentEvent.event_id } else { "" }
    $fgNow = [IslandWin32]::GetForegroundWindow()
    $callerHwnd = if ($fgNow -ne [IntPtr]::Zero -and $fgNow -ne $script:WindowHandle) { $fgNow.ToInt64() } else { $script:PreClickFgHwnd }
    $curGen = $script:EventGeneration
    $script:IsResolvingAction = $true
    $expSkipBtn.IsEnabled = $false
    $expSkipText.Text = "跳过中..."

    if ($evId) {
        $argsStr = "`"$configScript`" resolve-event --event-id `"$evId`" --conversation-id `"$cid`" --action skip --source island --caller-hwnd $callerHwnd"
    } else {
        $argsStr = "`"$configScript`" resolve-approval --conversation-id `"$cid`" --action skip --caller-hwnd $callerHwnd"
    }
    if ($global:CurrentEvent -and $global:CurrentEvent.meta -and $global:CurrentEvent.meta.command) {
        $rawCmd = [string]$global:CurrentEvent.meta.command
        if ($rawCmd) {
            $cmdB64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($rawCmd))
            $argsStr += " --expected-command-b64 `"$cmdB64`""
        }
    }

    Start-AsyncPython -Arguments $argsStr -UsePythonW -Context @{ Generation = $curGen; ConversationId = $cid } -OnCompleted {
        param($out, $ctx)
        if ($ctx -and $ctx.Generation -ne $script:EventGeneration) { return }
        $res = $null
        try { if ($out) { $res = $out | ConvertFrom-Json } } catch {}
        if ($res -and ($res.ok -or $res.error -eq "already_resolved")) {
            $expSkipText.Text = if ($res.ok) { "已跳过" } else { "已在其他端处理" }
            $oneShot = New-Object System.Windows.Threading.DispatcherTimer
            $oneShot.Interval = [TimeSpan]::FromMilliseconds(500)
            $oneShot.Tag = $ctx.Generation
            $oneShot.Add_Tick({
                param($sender, $e)
                $sender.Stop()
                if ($sender.Tag -ne $script:EventGeneration) { return }
                AdvanceQueueOrHide
            })
            $oneShot.Start()
        } else {
            $script:IsResolvingAction = $false
            $expSkipText.Text = "⏭ 跳过 (Skip)"
            $expSkipBtn.IsEnabled = $true
        }
    }
})

# System Tray Setup
$trayIcon = New-Object System.Windows.Forms.NotifyIcon
$trayIcon.Text = "Antigravity Dynamic Island"

# Create a clean tray icon bitmap
$bmp = New-Object System.Drawing.Bitmap 16, 16
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$g.Clear([System.Drawing.Color]::FromArgb(16, 18, 22))
$pen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(47, 124, 246), 2)
$g.DrawEllipse($pen, 2, 2, 11, 11)
$g.Dispose()
$pen.Dispose()
$trayIcon.Icon = [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
$trayIcon.Visible = $true

$contextMenu = New-Object System.Windows.Forms.ContextMenuStrip
$miToggle = $contextMenu.Items.Add("展开 / 收起")
$miToggle.add_Click({
    $window.Dispatcher.Invoke([Action]{
        if ($global:CurrentState -eq "Hidden") {
            SwitchToExpanded
        } else {
            CollapseAndHide
        }
    })
})

$miTest = $contextMenu.Items.Add("测试展示 (Demo)")
$miTest.add_Click({
    $window.Dispatcher.Invoke([Action]{
        $demo = @{
            type = "approval"
            title = "Antigravity · 待你批准操作"
            message = "测试删除操作"
            level = "warn"
            conversation_id = ""
            conversation_title = "Demo 会话"
            uri = "agy-focus://focus"
            meta = @{
                kind = "delete_ask"
                risk_level = "warn"
                purpose = "Clean up expired temporary reports and build artifacts"
                reason_detail = "Outside workspace and not explicitly named in prompt"
                summary = "Delete quarterly_report.pdf and 1 other item"
                targets = @(
                    @{ path = "C:\demo\quarterly_report.pdf"; exists = $true; is_dir = $false; size_str = "1.2 MB" },
                    @{ path = "C:\demo\build_log.txt"; exists = $true; is_dir = $false; size_str = "840 KB" }
                )
                command = 'foreach ($f in @("...")) { Remove-Item $f -Force }'
            }
        }
        RenderEvent($demo)
    })
})

$contextMenu.Items.Add("-") | Out-Null
$miExit = $contextMenu.Items.Add("退出 Island")
$miExit.add_Click({
    $window.Dispatcher.Invoke([Action]{
        $window.Close()
    })
})
$trayIcon.ContextMenuStrip = $contextMenu

# Cleanup on Window Close
$window.Add_Closed({
    try { $trayIcon.Visible = $false; $trayIcon.Dispose() } catch {}
    try { $listener.Stop(); $listener.Close() } catch {}
    try {
        if (Test-Path $stateFile) {
            $currState = Get-Content -Raw -Path $stateFile -ErrorAction SilentlyContinue | ConvertFrom-Json
            if ($currState -and $currState.pid -eq $PID) {
                Remove-Item -Force $stateFile -ErrorAction SilentlyContinue
            }
        }
    } catch {}
    try {
        if ($global:IslandMutex) {
            $global:IslandMutex.ReleaseMutex()
            $global:IslandMutex.Dispose()
        }
    } catch {}
    if ($script:AppRef) {
        try { $script:AppRef.Shutdown() } catch {}
    }
    [System.Windows.Forms.Application]::Exit()
})

# Background HTTP Listener Loop & Pending Subprocess Polling
$global:EventQueue = New-Object 'System.Collections.Concurrent.ConcurrentQueue[psobject]'
$queueTimer = New-Object System.Windows.Threading.DispatcherTimer
$queueTimer.Interval = [TimeSpan]::FromMilliseconds(40)
$queueTimer.Add_Tick({
    $item = $null
    while ($global:EventQueue.TryDequeue([ref]$item)) {
        try {
            $cnt = 0
            [void][int]::TryParse($global:DebugState["events_seen"], [ref]$cnt)
            $global:DebugState["events_seen"] = [string]($cnt + 1)
            if ($item.action -eq "render") {
                $payload = $item.payload
                $isCurrentVisible = ($global:CurrentState -ne "Hidden")
                $isCurrentApproval = ($isCurrentVisible -and $global:CurrentEvent -and $global:CurrentEvent.type -eq "approval")
                $isNewApproval = ($payload.type -eq "approval")

                if ($isCurrentApproval) {
                    if ($isNewApproval) {
                        $sameConv = ($payload.conversation_id -eq $global:CurrentEvent.conversation_id)
                        $sameMsg = ($payload.message -eq $global:CurrentEvent.message)
                        if ($sameConv -and $sameMsg) {
                            RenderEvent $payload
                        } else {
                            $script:IslandQueue.Add($payload) | Out-Null
                            UpdateQueueUi
                        }
                    } else {
                        $script:IslandQueue.Add($payload) | Out-Null
                        UpdateQueueUi
                    }
                } else {
                    if ($isCurrentVisible -and -not $isNewApproval) {
                        $script:IslandQueue.Add($payload) | Out-Null
                        UpdateQueueUi
                    } else {
                        RenderEvent $payload
                    }
                }
            } elseif ($item.action -eq "collapse") {
                $script:IslandQueue.Clear()
                UpdateQueueUi
                CollapseAndHide
            } elseif ($item.action -eq "dismiss_event") {
                $targetEvId = [string]$item.event_id
                if ($targetEvId) {
                    for ($qi = $script:IslandQueue.Count - 1; $qi -ge 0; $qi--) {
                        if ([string]$script:IslandQueue[$qi].event_id -eq $targetEvId) {
                            $script:IslandQueue.RemoveAt($qi)
                        }
                    }
                    UpdateQueueUi
                    if ($global:CurrentEvent -and [string]$global:CurrentEvent.event_id -eq $targetEvId -and $global:CurrentState -ne "Hidden") {
                        AdvanceQueueOrHide
                    }
                }
            } elseif ($item.action -eq "reload_config") {
                Reload-DirectSubmitConfig
            }
            $global:DebugState["state"] = [string]$global:CurrentState
            $global:DebugState["visible"] = [string]$window.IsVisible
            $global:DebugState["bounds"] = "$([int]$window.Left),$([int]$window.Top),$([int]$window.ActualWidth),$([int]$window.ActualHeight)"
        } catch {
            $global:DebugState["last_error"] = $_.Exception.ToString()
        }
    }

    if ($script:PendingProcs.Count -gt 0) {
        $nowUtc = [DateTime]::UtcNow
        for ($i = $script:PendingProcs.Count - 1; $i -ge 0; $i--) {
            $entry = $script:PendingProcs[$i]
            $p = $entry.Proc
            $done = $false
            $out = $null
            try {
                if ($p.HasExited) {
                    $done = $true
                    if ($entry.Callback) {
                        $out = $p.StandardOutput.ReadToEnd()
                    }
                } elseif (($nowUtc - $entry.StartedAt).TotalSeconds -gt 20) {
                    $done = $true
                }
            } catch {
                $done = $true
            }
            if ($done) {
                $script:PendingProcs.RemoveAt($i)
                try { $p.Dispose() } catch {}
                if ($entry.Callback -and $null -ne $out) {
                    try { & $entry.Callback $out $entry.Context } catch {}
                }
            }
        }
    }
})
$queueTimer.Start()

$httpWorker = {
    param($listenerRef, $tokenRef, $queueRef, $debugRef)
    while ($listenerRef.IsListening) {
        try {
            $context = $listenerRef.GetContext()
        } catch {
            if (-not $listenerRef.IsListening) { break }
            continue
        }
        $request = $context.Request
        $response = $context.Response
        try {
            $path = $request.Url.AbsolutePath
            $method = $request.HttpMethod

            # CORS / Headers
            $response.Headers.Add("Access-Control-Allow-Origin", "*")

            if ($path -eq "/health" -and $method -eq "GET") {
                $bytes = [System.Text.Encoding]::UTF8.GetBytes('{"status":"ok","pid":' + $PID + '}')
                $response.ContentType = "application/json; charset=utf-8"
                $response.ContentEncoding = [System.Text.Encoding]::UTF8
                $response.OutputStream.Write($bytes, 0, $bytes.Length)
            } elseif ($path -eq "/status" -and $method -eq "GET") {
                $statusJson = @{
                    status = "ok"
                    pid = $PID
                    state = $debugRef["state"]
                    visible = $debugRef["visible"]
                    bounds = $debugRef["bounds"]
                    events_seen = $debugRef["events_seen"]
                    last_error = $debugRef["last_error"]
                } | ConvertTo-Json -Compress
                $bytes = [System.Text.Encoding]::UTF8.GetBytes($statusJson)
                $response.ContentType = "application/json; charset=utf-8"
                $response.ContentEncoding = [System.Text.Encoding]::UTF8
                $response.OutputStream.Write($bytes, 0, $bytes.Length)
            } else {
                $reqToken = $request.Headers["X-Island-Token"]
                if ($reqToken -ne $tokenRef) {
                    $response.StatusCode = 403
                    $bytes = [System.Text.Encoding]::UTF8.GetBytes('{"error":"invalid_token"}')
                    $response.ContentType = "application/json; charset=utf-8"
                    $response.ContentEncoding = [System.Text.Encoding]::UTF8
                    $response.OutputStream.Write($bytes, 0, $bytes.Length)
                } elseif ($path -eq "/event" -and $method -eq "POST") {
                    $reader = New-Object System.IO.StreamReader($request.InputStream, [System.Text.Encoding]::UTF8)
                    $body = $reader.ReadToEnd()
                    $eventObj = $body | ConvertFrom-Json
                    
                    $item = [pscustomobject]@{ action = "render"; payload = $eventObj }
                    $queueRef.Enqueue($item)

                    $bytes = [System.Text.Encoding]::UTF8.GetBytes('{"ok":true}')
                    $response.ContentType = "application/json; charset=utf-8"
                    $response.ContentEncoding = [System.Text.Encoding]::UTF8
                    $response.OutputStream.Write($bytes, 0, $bytes.Length)
                } elseif ($path -eq "/dismiss" -and $method -eq "POST") {
                    $item = [pscustomobject]@{ action = "collapse" }
                    $queueRef.Enqueue($item)

                    $bytes = [System.Text.Encoding]::UTF8.GetBytes('{"ok":true}')
                    $response.ContentType = "application/json; charset=utf-8"
                    $response.ContentEncoding = [System.Text.Encoding]::UTF8
                    $response.OutputStream.Write($bytes, 0, $bytes.Length)
                } elseif ($path -eq "/dismiss-event" -and $method -eq "POST") {
                    $reader = New-Object System.IO.StreamReader($request.InputStream, [System.Text.Encoding]::UTF8)
                    $body = $reader.ReadToEnd()
                    $reqObj = $null
                    try { if ($body) { $reqObj = $body | ConvertFrom-Json } } catch {}
                    $targetEvId = if ($reqObj -and $reqObj.event_id) { [string]$reqObj.event_id } else { "" }
                    $item = [pscustomobject]@{ action = "dismiss_event"; event_id = $targetEvId }
                    $queueRef.Enqueue($item)

                    $bytes = [System.Text.Encoding]::UTF8.GetBytes('{"ok":true}')
                    $response.ContentType = "application/json; charset=utf-8"
                    $response.ContentEncoding = [System.Text.Encoding]::UTF8
                    $response.OutputStream.Write($bytes, 0, $bytes.Length)
                } elseif ($path -eq "/reload-config" -and $method -eq "POST") {
                    $item = [pscustomobject]@{ action = "reload_config" }
                    $queueRef.Enqueue($item)

                    $bytes = [System.Text.Encoding]::UTF8.GetBytes('{"ok":true}')
                    $response.ContentType = "application/json; charset=utf-8"
                    $response.ContentEncoding = [System.Text.Encoding]::UTF8
                    $response.OutputStream.Write($bytes, 0, $bytes.Length)
                } else {
                    $response.StatusCode = 404
                }
            }
        } catch {
            try {
                $response.StatusCode = 400
                $bytes = [System.Text.Encoding]::UTF8.GetBytes('{"error":"bad_request"}')
                $response.ContentType = "application/json; charset=utf-8"
                $response.ContentEncoding = [System.Text.Encoding]::UTF8
                $response.OutputStream.Write($bytes, 0, $bytes.Length)
            } catch {}
        } finally {
            try { $response.Close() } catch {}
        }
    }
}

$psRunspace = [PowerShell]::Create()
$psRunspace.AddScript($httpWorker).AddArgument($listener).AddArgument($global:Token).AddArgument($global:EventQueue).AddArgument($global:DebugState) | Out-Null
$asyncHandle = $psRunspace.BeginInvoke()

$app = New-Object System.Windows.Application
$app.ShutdownMode = [System.Windows.ShutdownMode]::OnExplicitShutdown
$script:AppRef = $app
$app.add_DispatcherUnhandledException({
    param($sender, $e)
    $global:DebugState["last_error"] = $e.Exception.ToString()
    $e.Handled = $true
})

# If started with -TestCard, enqueue demo so queueTimer renders cleanly inside running WPF Dispatcher
if ($TestCard) {
    $demo = @{
        type = "approval"
        title = "Antigravity · 待你批准操作"
        message = "测试删除操作"
        level = "warn"
        conversation_id = ""
        conversation_title = "Demo Session"
        uri = "agy-focus://focus"
        meta = @{
            kind = "delete_ask"
            risk_level = "warn"
            purpose = "Clean up expired temporary reports and build artifacts"
            reason_detail = "Outside workspace and not explicitly named in prompt"
            summary = "Delete quarterly_report.pdf and 1 other item"
            targets = @(
                @{ path = "C:\demo\quarterly_report.pdf"; exists = $true; is_dir = $false; size_str = "1.2 MB" },
                @{ path = "C:\demo\build_log.txt"; exists = $true; is_dir = $false; size_str = "840 KB" }
            )
            command = 'foreach ($f in @("...")) { Remove-Item $f -Force }'
        }
    }
    $global:EventQueue.Enqueue([pscustomobject]@{ action = "render"; payload = $demo })
}

$window.Opacity = 0
$window.Show()
$app.Run() | Out-Null
