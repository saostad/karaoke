// Karaoke.exe: the Windows app's launcher (C# 5, built in CI with the csc.exe that comes with
// Windows' .NET Framework 4: no extra runtime is needed).
//
// Starts Karaoke without a console window. The first start downloads uv (a small tool that
// installs Python and libraries), then Python and the app's libraries (about 130 MB) into
// %USERPROFILE%\Karaoke\runtime, showing a small progress window; later starts only check
// them (a second or so). Then it starts the Karaoke menu, an icon next to the clock
// (pythonw -m karaoke tray), and exits. Arguments are passed on: --background (started at
// login), --quit (quit the running Karaoke; used by the uninstaller and upgrades).
//
// KARAOKE_DATA_DIR changes the data folder (default %USERPROFILE%\Karaoke).

using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("Karaoke")]
[assembly: System.Reflection.AssemblyProduct("Karaoke")]
[assembly: System.Reflection.AssemblyDescription("Karaoke launcher")]

static class Launcher
{
    [DllImport("user32.dll")]
    static extern bool SetProcessDPIAware();

    static string logPath;
    static readonly object logLock = new object();

    [STAThread]
    static int Main(string[] args)
    {
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        string exe = Application.ExecutablePath;
        string here = Path.GetDirectoryName(exe);
        string app = Path.Combine(here, "app");
        string data = Environment.GetEnvironmentVariable("KARAOKE_DATA_DIR");
        if (string.IsNullOrEmpty(data))
            data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Karaoke");
        string runtime = Path.Combine(data, "runtime");
        Directory.CreateDirectory(runtime);
        Directory.CreateDirectory(Path.Combine(data, "logs"));
        logPath = Path.Combine(Path.Combine(data, "logs"), "launcher.log");
        File.WriteAllText(logPath, "");
        bool quit = Array.IndexOf(args, "--quit") >= 0;
        if (!File.Exists(Path.Combine(app, "pyproject.toml")))
            return Fail("Karaoke's files are missing. Install Karaoke again.", quit);

        // Keep everything the app downloads under the data folder, so deleting it removes all.
        string uv = FindOnPath("uv.exe");
        if (uv == null)
        {
            uv = Path.Combine(Path.Combine(runtime, "uv"), "uv.exe");
            Set("UV_CACHE_DIR", Path.Combine(runtime, "uv-cache"));
            Set("UV_PYTHON_INSTALL_DIR", Path.Combine(runtime, "python"));
        }
        string env = Path.Combine(runtime, "app-env");
        string scripts = Path.Combine(env, "Scripts");
        Set("UV_PROJECT_ENVIRONMENT", env);
        // uv's own Python, not one installed on the computer: updating or removing that
        // one would break the app (the user can still choose with UV_NO_MANAGED_PYTHON)
        if (Environment.GetEnvironmentVariable("UV_NO_MANAGED_PYTHON") == null)
            Set("UV_MANAGED_PYTHON", "1");
        Set("PYTHONPATH", app);
        Set("PYTHONPYCACHEPREFIX", Path.Combine(runtime, "pycache"));
        Set("PYTHONUTF8", "1");
        Set("KARAOKE_LAUNCHER", exe);
        Set("UV", uv);  // the app installs the AI components with it

        if (quit)
        {
            string python = Path.Combine(scripts, "python.exe");
            if (!File.Exists(python))
                return 0;  // never started on this account
            return Wait(python, "-m karaoke tray --quit");
        }

        if (!SetupWindow.Prepare(uv, app, Path.Combine(scripts, "pythonw.exe")))
            return 1;  // it has told the user

        var start = new ProcessStartInfo(Path.Combine(scripts, "pythonw.exe"),
                                         "-m karaoke tray " + JoinArgs(args));
        start.UseShellExecute = false;
        start.WorkingDirectory = data;
        try
        {
            Process.Start(start);
        }
        catch (Exception e)
        {
            Log("could not start the Karaoke menu: " + e);
            return Fail("Couldn't start Karaoke. Details: " + logPath, false);
        }
        return 0;
    }

    static void Set(string name, string value)
    {
        Environment.SetEnvironmentVariable(name, value);
    }

    internal static void Log(string line)
    {
        lock (logLock)
        {
            // no byte order mark: the log is plain UTF-8 text like the app's other logs
            File.AppendAllText(logPath, line + Environment.NewLine, new UTF8Encoding(false));
        }
    }

    internal static string LogPath { get { return logPath; } }

    static int Fail(string message, bool quiet)
    {
        Log("ERROR: " + message);
        if (!quiet)
            MessageBox.Show(message, "Karaoke couldn't start", MessageBoxButtons.OK, MessageBoxIcon.Error);
        return 1;
    }

    static string FindOnPath(string name)
    {
        string path = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (string dir in path.Split(';'))
        {
            if (dir.Trim().Length == 0)
                continue;
            try
            {
                string candidate = Path.Combine(dir.Trim().Trim('"'), name);
                if (File.Exists(candidate))
                    return candidate;
            }
            catch (ArgumentException e)  // a PATH entry with characters a path can't have
            {
                Log("skipping PATH entry " + dir + ": " + e.Message);
            }
        }
        return null;
    }

    internal static string Quote(string arg)
    {
        if (arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '"' }) < 0)
            return arg;
        return "\"" + arg.Replace("\\\"", "\\\\\"").Replace("\"", "\\\"") + "\"";
    }

    static string JoinArgs(string[] args)
    {
        var parts = new string[args.Length];
        for (int i = 0; i < args.Length; i++)
            parts[i] = Quote(args[i]);
        return string.Join(" ", parts);
    }

    // Runs a console program without a window, logs its output, returns its exit code.
    internal static int Wait(string file, string arguments)
    {
        return Wait(file, arguments, null, null);
    }

    internal static int Wait(string file, string arguments, Action<ProcessStartInfo> setup,
                             Action<string> onLine)
    {
        Log("> " + file + " " + arguments);
        var psi = new ProcessStartInfo(file, arguments);
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.RedirectStandardOutput = true;
        psi.RedirectStandardError = true;
        psi.StandardOutputEncoding = Encoding.UTF8;
        psi.StandardErrorEncoding = Encoding.UTF8;
        if (setup != null)
            setup(psi);
        using (var p = new Process())
        {
            p.StartInfo = psi;
            DataReceivedEventHandler handler = delegate(object sender, DataReceivedEventArgs e)
            {
                if (e.Data == null)
                    return;
                Log(e.Data);
                if (onLine != null)
                    onLine(e.Data);
            };
            p.OutputDataReceived += handler;
            p.ErrorDataReceived += handler;
            try
            {
                p.Start();
            }
            catch (Exception e)
            {
                Log("could not run " + file + ": " + e.Message);
                return -1;
            }
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            p.WaitForExit();
            Log("exit code " + p.ExitCode);
            return p.ExitCode;
        }
    }
}

// Downloads uv (first start), then brings Python and the app's libraries up to date. The
// window shows on the first start, or when that takes longer than a moment (after updates).
class SetupWindow : Form
{
    readonly string uv, app, pythonw;
    readonly bool firstStart;
    readonly Label detail = new Label();
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
    readonly Stopwatch clock = Stopwatch.StartNew();
    readonly ManualResetEvent done = new ManualResetEvent(false);
    volatile string latest = "";
    string error;

    public static bool Prepare(string uv, string app, string pythonw)
    {
        var window = new SetupWindow(uv, app, pythonw);
        var work = new Thread(window.Work);
        work.IsBackground = true;
        work.Start();
        Application.Run(window);  // invisible until it is worth showing; closes when done
        work.Join();
        if (window.error == null)
            return true;
        MessageBox.Show(window.error + Environment.NewLine + Environment.NewLine + "Details: " +
                        Launcher.LogPath, "Karaoke couldn't start", MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
        return false;
    }

    SetupWindow(string uv, string app, string pythonw)
    {
        this.uv = uv;
        this.app = app;
        this.pythonw = pythonw;
        firstStart = !File.Exists(uv) || !File.Exists(pythonw);

        Text = "Karaoke";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        MinimizeBox = true;
        StartPosition = FormStartPosition.CenterScreen;
        Font = SystemFonts.MessageBoxFont;
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(460, 132);
        Opacity = 0;
        ShowInTaskbar = false;

        var title = new Label();
        title.Text = firstStart
            ? "Setting up Karaoke: downloading what it needs (about 130 MB). This happens once."
            : "Updating Karaoke's components…";
        title.Font = new Font(Font, FontStyle.Bold);
        title.SetBounds(16, 14, 428, 40);
        detail.SetBounds(16, 58, 428, 20);
        detail.AutoEllipsis = true;
        var bar = new ProgressBar();
        bar.Style = ProgressBarStyle.Marquee;
        bar.SetBounds(16, 90, 428, 18);
        Controls.Add(title);
        Controls.Add(detail);
        Controls.Add(bar);

        timer.Interval = 200;
        timer.Tick += delegate
        {
            if (done.WaitOne(0))
            {
                timer.Stop();
                Close();
                return;
            }
            if (Opacity == 0 && (firstStart || clock.ElapsedMilliseconds > 1500))
            {
                Opacity = 1;
                ShowInTaskbar = true;
                Activate();
            }
            detail.Text = latest;
        };
        timer.Start();
    }

    void Work()
    {
        try
        {
            if (!File.Exists(uv))
            {
                latest = "Downloading uv…";
                string dir = Path.GetDirectoryName(uv);
                Launcher.Wait("powershell.exe",
                    "-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command \"irm https://astral.sh/uv/install.ps1 | iex\"",
                    delegate(ProcessStartInfo psi)
                    {
                        psi.EnvironmentVariables["UV_INSTALL_DIR"] = dir;
                        psi.EnvironmentVariables["UV_NO_MODIFY_PATH"] = "1";
                        // inherited from PowerShell 7, it stops Windows PowerShell's own modules
                        psi.EnvironmentVariables.Remove("PSModulePath");
                    },
                    delegate(string line) { latest = line; });
                if (!File.Exists(uv))
                {
                    error = "Couldn't download Karaoke's components. Check the internet connection and try again.";
                    return;
                }
            }
            latest = "Getting Python and the app's libraries ready…";
            int code = Launcher.Wait(uv, "sync --project " + Launcher.Quote(app) +
                                     " --frozen --no-dev --no-install-project --color never",
                                     null, delegate(string line) { latest = line.Trim(); });
            if (code != 0 || !File.Exists(pythonw))
                error = "Couldn't download the app's libraries. Check the internet connection and try again.";
        }
        catch (Exception e)
        {
            Launcher.Log("setup failed: " + e);
            error = "Karaoke couldn't get ready.";
        }
        finally
        {
            done.Set();
        }
    }
}
