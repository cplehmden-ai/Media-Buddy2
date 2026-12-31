// Native Windows GUI-subsystem launcher. The private Python console is hidden,
// but exists so existing pipe-based scraper subprocesses can still use stdout.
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
            startup.dwFlags = 1; // STARTF_USESHOWWINDOW
            startup.wShowWindow = 0; // SW_HIDE
            PROCESS_INFORMATION info;
            if (!CreateProcessW(python, command, IntPtr.Zero, IntPtr.Zero, false,
                    0x10, IntPtr.Zero, app, ref startup, out info)) // CREATE_NEW_CONSOLE
                throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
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
