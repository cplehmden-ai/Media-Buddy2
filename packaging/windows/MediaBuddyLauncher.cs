// Native Windows GUI-subsystem launcher. Start console Python without creating
// a console, NOT with SW_HIDE: the latter can suppress Qt's first GUI window.
// Inherited NUL handles keep Python's standard streams usable (no console flash).
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

internal static class Program
{
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct STARTUPINFO
    {
        public uint cb;
        public string lpReserved, lpDesktop, lpTitle;
        public uint dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public ushort wShowWindow, cbReserved2;
        public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct SECURITY_ATTRIBUTES
    {
        public uint nLength;
        public IntPtr lpSecurityDescriptor;
        [MarshalAs(UnmanagedType.Bool)]
        public bool bInheritHandle;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PROCESS_INFORMATION
    {
        public IntPtr hProcess, hThread;
        public uint dwProcessId, dwThreadId;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern bool CreateProcessW(string application, StringBuilder command,
        IntPtr processAttributes, IntPtr threadAttributes, bool inheritHandles,
        uint flags, IntPtr environment, string directory, ref STARTUPINFO startup,
        out PROCESS_INFORMATION info);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern IntPtr CreateFileW(string fileName, uint desiredAccess, uint shareMode,
        ref SECURITY_ATTRIBUTES security, uint creationDisposition, uint flags, IntPtr template);

    [DllImport("kernel32.dll")]
    private static extern uint WaitForSingleObject(IntPtr handle, uint timeout);
    [DllImport("kernel32.dll")]
    private static extern bool GetExitCodeProcess(IntPtr handle, out uint exitCode);
    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr handle);

    // Standard Windows command line quoting, including trailing backslashes.
    private static string Quote(string arg)
    {
        var b = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in arg)
        {
            if (c == '\\') { slashes++; continue; }
            b.Append('\\', c == '"' ? slashes * 2 + 1 : slashes);
            slashes = 0;
            b.Append(c);
        }
        b.Append('\\', slashes * 2);
        b.Append('"');
        return b.ToString();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string python = Path.Combine(root, "runtime", "python.exe");
            string app = Path.Combine(root, "app");
            string script = Path.Combine(app, "Media_Buddy.py");
            if (!File.Exists(python) || !File.Exists(script))
                throw new FileNotFoundException("The Media-Buddy installation is incomplete.");
            var command = new StringBuilder(Quote(python) + " -B " + Quote(script));
            foreach (string arg in args) command.Append(" " + Quote(arg));
            var startup = new STARTUPINFO();
            startup.cb = (uint)Marshal.SizeOf(typeof(STARTUPINFO));
            // Only specify standard handles, never STARTF_USESHOWWINDOW.
            startup.dwFlags = 0x100; // STARTF_USESTDHANDLES
            var sa = new SECURITY_ATTRIBUTES();
            sa.nLength = (uint)Marshal.SizeOf(typeof(SECURITY_ATTRIBUTES));
            sa.bInheritHandle = true;
            IntPtr nul = CreateFileW("NUL", 0xC0000000, 3, ref sa, 3, 0x80, IntPtr.Zero);
            if (nul == new IntPtr(-1))
                throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            PROCESS_INFORMATION info;
            try
            {
                startup.hStdInput = nul;
                startup.hStdOutput = nul;
                startup.hStdError = nul;
                if (!CreateProcessW(python, command, IntPtr.Zero, IntPtr.Zero, true,
                        0x08000000, IntPtr.Zero, app, ref startup, out info)) // CREATE_NO_WINDOW
                    throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            }
            finally
            {
                CloseHandle(nul);
            }
            CloseHandle(info.hThread);
            WaitForSingleObject(info.hProcess, 0xFFFFFFFF);
            uint code;
            bool ok = GetExitCodeProcess(info.hProcess, out code);
            CloseHandle(info.hProcess);
            if (!ok) return 1;
            return unchecked((int)code);
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, "Media-Buddy", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
