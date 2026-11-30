using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

// The hosted test sometimes runs as an administrator with no filtered token.
// Build a restricted version of this process's own token on the same desktop.
public static class FinboardTauriTestTokens
{
    private const uint TokenQuery = 0x0008;
    private const uint TokenDuplicate = 0x0002;
    private const uint TokenAssignPrimary = 0x0001;
    private const uint TokenAdjustDefault = 0x0080;
    private const uint DisableMaxPrivilege = 0x0001;
    private const uint GroupIntegrity = 0x0020;
    private const uint QueryLimitedProcess = 0x1000;
    private const uint CreateNoWindow = 0x08000000;
    private const uint TokenIntegrityLevel = 25;

    public static Process StartSameUserMedium(string executable, string arguments, string directory)
    {
        Check(OpenProcessToken(GetCurrentProcess(),
            TokenQuery | TokenDuplicate | TokenAssignPrimary | TokenAdjustDefault, out var primary), "OpenProcessToken");
        using (primary)
        {
            Check(ConvertStringSidToSid("S-1-5-32-544", out var administrators));
            try
            {
                var disabled = new SidAndAttributes { Sid = administrators };
                Check(CreateRestrictedToken(primary, DisableMaxPrivilege, 1, ref disabled,
                    0, IntPtr.Zero, 0, IntPtr.Zero, out var restricted), "CreateRestrictedToken");
                using (restricted)
                {
                    SetMediumIntegrity(restricted);
                    // With an empty Desktop, Windows uses the caller's existing
                    // interactive desktop and grants this same user access to it.
                    var startup = new StartupInfo { Size = Marshal.SizeOf<StartupInfo>() };
                    var command = new StringBuilder("\"" + executable + "\" " + arguments);
                    Check(CreateProcessWithToken(restricted, 0, executable, command,
                        CreateNoWindow, IntPtr.Zero, directory, ref startup, out var created), "CreateProcessWithTokenW");
                    try
                    {
                        var process = Process.GetProcessById((int)created.ProcessId);
                        _ = process.Handle; // Keep an owned process handle after closing the startup handles.
                        return process;
                    }
                    finally
                    {
                        CloseHandle(created.Thread);
                        CloseHandle(created.Process);
                    }
                }
            }
            finally { LocalFree(administrators); }
        }
    }

    public static int IntegrityOfProcess(int id)
    {
        IntPtr process = OpenProcess(QueryLimitedProcess, false, id);
        Check(process != IntPtr.Zero);
        try
        {
            Check(OpenProcessToken(process, TokenQuery, out var token));
            using (token)
            {
                GetTokenInformation(token, TokenIntegrityLevel, IntPtr.Zero, 0, out var length);
                if (length <= 0) throw new Win32Exception(Marshal.GetLastWin32Error());
                IntPtr buffer = Marshal.AllocHGlobal(length);
                try
                {
                    Check(GetTokenInformation(token, TokenIntegrityLevel, buffer, length, out _));
                    var label = Marshal.PtrToStructure<SidAndAttributes>(buffer);
                    var count = Marshal.ReadByte(GetSidSubAuthorityCount(label.Sid));
                    return Marshal.ReadInt32(GetSidSubAuthority(label.Sid, (uint)count - 1));
                }
                finally { Marshal.FreeHGlobal(buffer); }
            }
        }
        finally { CloseHandle(process); }
    }

    private static void SetMediumIntegrity(SafeAccessTokenHandle token)
    {
        Check(ConvertStringSidToSid("S-1-16-8192", out var medium));
        try
        {
            var label = new SidAndAttributes { Sid = medium, Attributes = GroupIntegrity };
            Check(SetTokenInformation(token, TokenIntegrityLevel, ref label,
                (uint)Marshal.SizeOf<SidAndAttributes>() + GetLengthSid(medium)), "SetTokenInformation");
        }
        finally { LocalFree(medium); }
    }

    private static void Check(bool result, string operation = null)
    {
        if (result) return;
        int error = Marshal.GetLastWin32Error();
        if (operation == null) throw new Win32Exception(error);
        throw new Win32Exception(error, $"{operation} failed (Windows error {error}).");
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct SidAndAttributes
    {
        public IntPtr Sid;
        public uint Attributes;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct StartupInfo
    {
        public int Size;
        public string Reserved, Desktop, Title;
        public uint X, Y, XSize, YSize, XChars, YChars, Fill, Flags;
        public ushort ShowWindow, ReservedSize;
        public IntPtr Reserved2, Input, Output, Error;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessInformation
    {
        public IntPtr Process, Thread;
        public uint ProcessId, ThreadId;
    }

    [DllImport("kernel32.dll")]
    private static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr OpenProcess(uint access, bool inherit, int id);
    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr memory);
    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool OpenProcessToken(IntPtr process, uint access, out SafeAccessTokenHandle token);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool ConvertStringSidToSid(string value, out IntPtr sid);
    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool CreateRestrictedToken(SafeAccessTokenHandle token, uint flags, uint disableCount,
        ref SidAndAttributes disabled, uint privilegeCount, IntPtr privileges,
        uint restrictCount, IntPtr restrictions, out SafeAccessTokenHandle restricted);
    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool SetTokenInformation(SafeAccessTokenHandle token, uint kind,
        ref SidAndAttributes value, uint size);
    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool GetTokenInformation(SafeAccessTokenHandle token, uint kind,
        IntPtr buffer, int size, out int needed);
    [DllImport("advapi32.dll")]
    private static extern uint GetLengthSid(IntPtr sid);
    [DllImport("advapi32.dll")]
    private static extern IntPtr GetSidSubAuthorityCount(IntPtr sid);
    [DllImport("advapi32.dll")]
    private static extern IntPtr GetSidSubAuthority(IntPtr sid, uint index);
    [DllImport("advapi32.dll", EntryPoint = "CreateProcessWithTokenW", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CreateProcessWithToken(SafeAccessTokenHandle token, uint logonFlags,
        string executable, StringBuilder command, uint flags, IntPtr environment,
        string directory, ref StartupInfo startup, out ProcessInformation created);
}
