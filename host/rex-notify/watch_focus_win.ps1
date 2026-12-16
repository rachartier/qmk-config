param(
    [string[]]$ProcessNames = @('rexapp', 'rex', 'rex-win32'),
    [int]$VendorId = 0x36B0,
    [int]$ProductId = 0x313C,
    [int]$UsagePage = 0xFF60
)

$ErrorActionPreference = 'Stop'

$hidSource = Get-Content -Raw -Path (Join-Path $PSScriptRoot 'geonix_hid.cs')
$bridgeSource = @"
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;

public static class RexWindowsBridge
{
    private const uint EVENT_SYSTEM_FOREGROUND = 0x0003;
    private const uint WINEVENT_OUTOFCONTEXT = 0x0000;
    private const uint WM_QUIT = 0x0012;
    private const uint WM_HOTKEY = 0x0312;
    private const int HOTKEY_CLEAR = 9;
    private const int HOTKEY_SLOT_BASE = 10;
    private const int HOTKEY_PRIORITY = 14;
    private const uint VK_F19 = 0x82;
    private const uint VK_F20 = 0x83;
    private const uint VK_F24 = 0x87;
    private const int SW_RESTORE = 9;

    private delegate void WinEventDelegate(
        IntPtr hWinEventHook,
        uint eventType,
        IntPtr hwnd,
        int idObject,
        int idChild,
        uint dwEventThread,
        uint dwmsEventTime);

    [StructLayout(LayoutKind.Sequential)]
    private struct MSG
    {
        public IntPtr hwnd;
        public uint message;
        public UIntPtr wParam;
        public IntPtr lParam;
        public uint time;
        public int ptX;
        public int ptY;
    }

    [DllImport("user32.dll")]
    private static extern IntPtr SetWinEventHook(
        uint eventMin,
        uint eventMax,
        IntPtr hmodWinEventProc,
        WinEventDelegate lpfnWinEventProc,
        uint idProcess,
        uint idThread,
        uint dwFlags);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool UnhookWinEvent(IntPtr hWinEventHook);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    private static extern int GetMessage(out MSG lpMsg, IntPtr hWnd, uint wMsgFilterMin, uint wMsgFilterMax);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool TranslateMessage(ref MSG lpMsg);

    [DllImport("user32.dll")]
    private static extern IntPtr DispatchMessage(ref MSG lpMsg);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool PostThreadMessage(uint idThread, uint msg, UIntPtr wParam, IntPtr lParam);

    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool UnregisterHotKey(IntPtr hWnd, int id);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool IsIconic(IntPtr hWnd);

    private static readonly object _stdoutLock = new object();
    private static HashSet<string> _targets;
    private static WinEventDelegate _callback;
    private static long _suppressFocusUntilTicks = 0;
    private static bool? _lastFocused = null;
    private static uint _mainThreadId = 0;
    private static ushort _vid;
    private static ushort _pid;
    private static ushort _usagePage;

    private static void EmitLine(string json)
    {
        lock (_stdoutLock)
        {
            Console.Out.WriteLine(json);
            Console.Out.Flush();
        }
    }

    private static void EmitJump(string json)
    {
        _suppressFocusUntilTicks = DateTime.UtcNow.AddMilliseconds(1000).Ticks;
        if (FocusRexWindow())
        {
            _lastFocused = true;
        }
        EmitLine(json);
    }

    private static string GetProcessNameForWindow(IntPtr hwnd)
    {
        if (hwnd == IntPtr.Zero) return null;
        uint procId;
        GetWindowThreadProcessId(hwnd, out procId);
        if (procId == 0) return null;
        try
        {
            using (Process proc = Process.GetProcessById((int)procId))
            {
                return proc.ProcessName;
            }
        }
        catch
        {
            return null;
        }
    }

    private static void ReportForegroundWindow(IntPtr hwnd, bool force)
    {
        string name = GetProcessNameForWindow(hwnd);
        bool focused = name != null && _targets.Contains(name);
        if (!force && _lastFocused.HasValue && _lastFocused.Value == focused) return;
        _lastFocused = focused;
        if (focused)
        {
            EmitLine("{\"type\":\"host_app_focus\",\"payload\":{\"focused\":true,\"process\":\"" + name + "\"}}");
        }
        else
        {
            EmitLine("{\"type\":\"host_app_focus\",\"payload\":{\"focused\":false}}");
        }
    }

    private static bool FocusRexWindow()
    {
        foreach (string target in _targets)
        {
            try
            {
                foreach (Process proc in Process.GetProcessesByName(target))
                {
                    using (proc)
                    {
                        IntPtr hwnd = proc.MainWindowHandle;
                        if (hwnd != IntPtr.Zero)
                        {
                            if (IsIconic(hwnd)) ShowWindow(hwnd, SW_RESTORE);
                            return SetForegroundWindow(hwnd);
                        }
                    }
                }
            }
            catch
            {
                // Ignore transient process inspection errors.
            }
        }
        return false;
    }

    private static void StdinPump()
    {
        try
        {
            string line;
            while ((line = Console.In.ReadLine()) != null)
            {
                line = line.Trim();
                if (!line.StartsWith("slots ")) continue;
                string[] parts = line.Substring(6).Split(';');
                if (parts.Length != 4) continue;
                byte[] payload = new byte[12];
                bool ok = true;
                for (int i = 0; i < 4; i++)
                {
                    string[] rgb = parts[i].Split(',');
                    byte r, g, b;
                    if (rgb.Length != 3 || !byte.TryParse(rgb[0], out r) || !byte.TryParse(rgb[1], out g) || !byte.TryParse(rgb[2], out b))
                    {
                        ok = false;
                        break;
                    }
                    payload[i * 3] = r;
                    payload[i * 3 + 1] = g;
                    payload[i * 3 + 2] = b;
                }
                if (ok && GeonixHidSender.Send(0x02, payload, _vid, _pid, _usagePage) != 0)
                {
                    Console.Error.WriteLine("Warning: failed to write VIA slots report to Geonix");
                }
            }
        }
        catch
        {
            // Exit cleanly when parent closes stdin.
        }
        finally
        {
            if (_mainThreadId != 0)
            {
                PostThreadMessage(_mainThreadId, WM_QUIT, UIntPtr.Zero, IntPtr.Zero);
            }
        }
    }

    private static void OnWinEvent(
        IntPtr hWinEventHook,
        uint eventType,
        IntPtr hwnd,
        int idObject,
        int idChild,
        uint dwEventThread,
        uint dwmsEventTime)
    {
        if (hwnd == IntPtr.Zero) return;
        if (DateTime.UtcNow.Ticks < _suppressFocusUntilTicks) return;
        ReportForegroundWindow(hwnd, false);
    }

    private static void TryRegisterHotKey(List<int> registeredHotkeys, int id, uint vk, string label)
    {
        if (RegisterHotKey(IntPtr.Zero, id, 0, vk))
        {
            registeredHotkeys.Add(id);
        }
        else
        {
            Console.Error.WriteLine("Warning: failed to register hotkey " + label + " (win32 error " + Marshal.GetLastWin32Error() + ")");
        }
    }

    public static void Run(string[] processNames, ushort vid, ushort pid, ushort usagePage)
    {
        _targets = new HashSet<string>(processNames, StringComparer.OrdinalIgnoreCase);
        _vid = vid;
        _pid = pid;
        _usagePage = usagePage;
        _mainThreadId = GetCurrentThreadId();
        // Keep delegate rooted for the lifetime of the hook so GC does not collect it.
        _callback = new WinEventDelegate(OnWinEvent);

        IntPtr hook = SetWinEventHook(
            EVENT_SYSTEM_FOREGROUND,
            EVENT_SYSTEM_FOREGROUND,
            IntPtr.Zero,
            _callback,
            0,
            0,
            WINEVENT_OUTOFCONTEXT);

        if (hook == IntPtr.Zero)
        {
            throw new InvalidOperationException("SetWinEventHook failed");
        }

        List<int> registeredHotkeys = new List<int>();
        TryRegisterHotKey(registeredHotkeys, HOTKEY_CLEAR, VK_F19, "F19");
        for (int slot = 0; slot < 4; slot++)
        {
            TryRegisterHotKey(registeredHotkeys, HOTKEY_SLOT_BASE + slot, VK_F20 + (uint)slot, "F" + (20 + slot));
        }
        TryRegisterHotKey(registeredHotkeys, HOTKEY_PRIORITY, VK_F24, "F24");

        Thread stdinThread = new Thread(StdinPump);
        stdinThread.IsBackground = true;
        stdinThread.Start();

        ReportForegroundWindow(GetForegroundWindow(), true);

        try
        {
            MSG msg;
            while (GetMessage(out msg, IntPtr.Zero, 0, 0) > 0)
            {
                if (msg.message == WM_HOTKEY)
                {
                    int hkId = (int)msg.wParam;
                    if (hkId == HOTKEY_CLEAR)
                    {
                        EmitLine("{\"type\":\"clear_all\",\"payload\":{}}");
                        continue;
                    }
                    if (hkId >= HOTKEY_SLOT_BASE && hkId < HOTKEY_SLOT_BASE + 4)
                    {
                        int slot = hkId - HOTKEY_SLOT_BASE;
                        EmitJump("{\"type\":\"jump_to_slot\",\"payload\":{\"slot\":" + slot + "}}");
                        continue;
                    }
                    if (hkId == HOTKEY_PRIORITY)
                    {
                        EmitJump("{\"type\":\"jump_to_waiting\",\"payload\":{}}");
                        continue;
                    }
                }
                TranslateMessage(ref msg);
                DispatchMessage(ref msg);
            }
        }
        finally
        {
            foreach (int hkId in registeredHotkeys)
            {
                UnregisterHotKey(IntPtr.Zero, hkId);
            }
            UnhookWinEvent(hook);
            GC.KeepAlive(_callback);
        }
    }
}
"@

$hidClass = $hidSource -replace '(?m)^using\s+[^;]+;\r?\n', ''
Add-Type -TypeDefinition ($bridgeSource + "`n" + $hidClass)

[RexWindowsBridge]::Run($ProcessNames, [uint16]$VendorId, [uint16]$ProductId, [uint16]$UsagePage)
