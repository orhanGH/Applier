using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Windows.Forms;

internal sealed class PassphraseStore
{
    const int Iterations = 600000;
    const int KeySize = 32;
    const int AttemptLimit = 5;
    static readonly TimeSpan Cooldown = TimeSpan.FromMinutes(5);
    readonly string directory;
    readonly string path;
    readonly Func<DateTime> utcNow;

    internal PassphraseStore(string directory, Func<DateTime> utcNow)
    {
        this.directory = directory;
        this.utcNow = utcNow;
        path = Path.Combine(directory, "passphrase-v1.dat");
    }

    sealed class State
    {
        internal byte[] Salt, Hash;
        internal int Failures;
        internal long RetryAfter;
    }

    internal bool IsConfigured()
    {
        if (!Directory.Exists(directory)) return false;
        using (Lock()) return Read() != null;
    }

    internal bool Configure(string first, string second)
    {
        if (first.Length < 12 || first.Length > 256 || !String.Equals(first, second, StringComparison.Ordinal))
            return false;
        using (Lock()) {
            if (Read() != null) return false;
            var salt = new byte[KeySize];
            using (var random = RandomNumberGenerator.Create()) random.GetBytes(salt);
            Write(new State {Salt = salt, Hash = Derive(first, salt)}, false);
            return true;
        }
    }

    internal string Verify(string passphrase)
    {
        using (Lock()) {
            var state = Read();
            if (state == null) return "SetupRequired";
            var now = utcNow();
            if (state.RetryAfter > now.Ticks) return "RateLimited";
            var candidate = Derive(passphrase, state.Salt);
            int difference = 0;
            try {
                for (int i = 0; i < KeySize; i++) difference |= candidate[i] ^ state.Hash[i];
            } finally { Array.Clear(candidate, 0, candidate.Length); }

            if (difference == 0) {
                if (state.Failures != 0 || state.RetryAfter != 0) {
                    state.Failures = 0;
                    state.RetryAfter = 0;
                    Write(state, true);
                }
                return "Verified";
            }
            if (state.RetryAfter != 0) state.Failures = 0;
            state.RetryAfter = ++state.Failures >= AttemptLimit ? now.Add(Cooldown).Ticks : 0;
            Write(state, true);
            return state.RetryAfter != 0 ? "RateLimited" : "Incorrect";
        }
    }

    FileStream Lock()
    {
        Directory.CreateDirectory(directory);
        if ((File.GetAttributes(directory) & FileAttributes.ReparsePoint) != 0)
            throw new IOException("Invalid approval directory.");
        return new FileStream(Path.Combine(directory, "passphrase.lock"), FileMode.OpenOrCreate,
                              FileAccess.ReadWrite, FileShare.None);
    }

    State Read()
    {
        if (!File.Exists(path)) return null;
        if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
            throw new IOException("Invalid approval file.");
        using (var reader = new BinaryReader(File.OpenRead(path))) {
            if (reader.BaseStream.Length != KeySize * 2 + sizeof(int) + sizeof(long))
                throw new IOException("Invalid approval file.");
            var state = new State {
                Salt = reader.ReadBytes(KeySize), Hash = reader.ReadBytes(KeySize),
                Failures = reader.ReadInt32(), RetryAfter = reader.ReadInt64()
            };
            if (state.Failures < 0 || state.Failures > AttemptLimit || state.RetryAfter < 0)
                throw new IOException("Invalid approval file.");
            return state;
        }
    }

    void Write(State state, bool replace)
    {
        var temporary = Path.Combine(directory, Guid.NewGuid().ToString("N") + ".tmp");
        try {
            using (var stream = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            using (var writer = new BinaryWriter(stream)) {
                writer.Write(state.Salt);
                writer.Write(state.Hash);
                writer.Write(state.Failures);
                writer.Write(state.RetryAfter);
                writer.Flush();
                stream.Flush(true);
            }
            if (replace) File.Replace(temporary, path, null);
            else File.Move(temporary, path);
        } finally { File.Delete(temporary); }
    }

    static byte[] Derive(string passphrase, byte[] salt)
    {
        var input = Encoding.UTF8.GetBytes(passphrase);
        try {
            using (var kdf = new Rfc2898DeriveBytes(input, salt, Iterations, HashAlgorithmName.SHA256))
                return kdf.GetBytes(KeySize);
        } finally { Array.Clear(input, 0, input.Length); }
    }
}

public static class ApplierPassphrase
{
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] static extern bool FlashWindow(IntPtr window, bool invert);

    public static string Run(string mode, string prompt, bool synthetic, Action<string> progress)
    {
        if (!Environment.UserInteractive || Process.GetCurrentProcess().SessionId == 0) return "NoInteractiveDesktop";
        var localData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (String.IsNullOrEmpty(localData) || !Path.IsPathRooted(localData)) return "Unavailable";
        var directory = Path.Combine(localData, "Applier", synthetic ? "SyntheticApproval" : "Approval");
        var store = new PassphraseStore(directory, () => DateTime.UtcNow);
        bool configured = store.IsConfigured();
        if (mode == "Probe") return configured ? "Configured" : "SetupRequired";
        if (mode == "Setup" && configured) return "Configured";
        if (mode == "Confirm" && !configured) return "SetupRequired";
        return Show(store, mode == "Setup", prompt, progress);
    }

    internal static string Show(PassphraseStore store, bool setup, string prompt, Action<string> progress = null)
    {
        using (var form = new Form())
        using (var timer = new Timer()) {
            form.Text = setup ? "Set Applier passphrase" : "Approve Applier autofill";
            form.StartPosition = FormStartPosition.Manual;
            form.TopMost = true;
            form.ShowInTaskbar = true;
            form.MinimumSize = new Size(480, 340);
            form.ClientSize = new Size(640, setup ? 330 : 530);
            var monitor = Screen.FromHandle(GetForegroundWindow()).WorkingArea;
            form.Location = new Point(monitor.X + Math.Max(0, (monitor.Width - form.Width) / 2),
                                      monitor.Y + Math.Max(0, (monitor.Height - form.Height) / 2));
            var layout = new TableLayoutPanel {
                Dock = DockStyle.Fill, Padding = new Padding(16), ColumnCount = 1, RowCount = setup ? 7 : 5
            };
            layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            for (int i = 1; i < layout.RowCount; i++) layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            form.Controls.Add(layout);

            var description = new TextBox {
                Dock = DockStyle.Fill, ReadOnly = true, Multiline = true, ScrollBars = ScrollBars.Vertical,
                TabStop = false,
                Text = setup
                    ? "Create an Applier-only passphrase with at least 12 characters. Choose a new passphrase for this app. This setup does not authorize any application."
                    : prompt
            };
            layout.Controls.Add(description);
            layout.Controls.Add(new Label {Text = "Applier passphrase", AutoSize = true});
            var first = SecretBox("Applier passphrase");
            layout.Controls.Add(first);
            var second = SecretBox("Repeat Applier passphrase");
            using (second) {
                if (setup) {
                    layout.Controls.Add(new Label {Text = "Repeat passphrase", AutoSize = true});
                    layout.Controls.Add(second);
                }
                var feedback = new Label {AutoSize = true, ForeColor = Color.DarkRed};
                layout.Controls.Add(feedback);
                var actions = new FlowLayoutPanel {AutoSize = true, Dock = DockStyle.Fill};
                var accept = new Button {Text = setup ? "Save passphrase" : "Authorize autofill", AutoSize = true};
                var cancel = new Button {Text = "Cancel", DialogResult = DialogResult.Cancel, AutoSize = true};
                actions.Controls.Add(accept);
                actions.Controls.Add(cancel);
                layout.Controls.Add(actions);
                form.AcceptButton = accept;
                form.CancelButton = cancel;
                var result = "Cancelled";
                accept.Click += delegate {
                    try {
                        if (setup) {
                            if (store.Configure(first.Text, second.Text)) {
                                result = "Configured";
                                form.Close();
                            } else feedback.Text = "Enter two matching passphrases of at least 12 characters.";
                        } else {
                            var check = store.Verify(first.Text);
                            if (check == "Verified") {
                                result = "Verified";
                                form.Close();
                            } else if (check == "RateLimited") {
                                result = "RateLimited";
                                feedback.Text = "Too many incorrect attempts. Close this window and try again after the five-minute cooldown.";
                                accept.Enabled = false;
                            } else if (check == "SetupRequired") {
                                result = check;
                                form.Close();
                            } else {
                                feedback.Text = "Incorrect passphrase. Try again.";
                                if (progress != null) progress("Incorrect");
                            }
                        }
                    } catch (IOException) {
                        result = "Unavailable";
                        form.Close();
                    } catch (UnauthorizedAccessException) {
                        result = "Unavailable";
                        form.Close();
                    } finally {
                        first.Clear();
                        second.Clear();
                    }
                    if (!form.IsDisposed) first.Focus();
                };
                timer.Interval = setup ? 270000 : 110000;
                timer.Tick += delegate { result = "Expired"; form.Close(); };
                form.Shown += delegate {
                    form.Activate();
                    SetForegroundWindow(form.Handle);
                    first.Focus();
                    timer.Start();
                    bool foreground = GetForegroundWindow() == form.Handle;
                    if (!foreground) FlashWindow(form.Handle, true);
                    if (progress != null) progress(foreground ? "Foreground" : "Visible");
                };
                form.ShowDialog();
                timer.Stop();
                first.Clear();
                second.Clear();
                return result;
            }
        }
    }

    static TextBox SecretBox(string name)
    {
        return new TextBox {
            AccessibleName = name, UseSystemPasswordChar = true,
            MaxLength = 256, Dock = DockStyle.Fill
        };
    }
}
