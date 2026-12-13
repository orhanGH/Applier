using System;
using System.Collections.Generic;
using System.IO;
using System.Windows.Forms;

public static class PassphraseTests
{
    static void Check(bool condition, string message)
    {
        if (!condition) throw new Exception(message);
    }

    static IEnumerable<Control> Controls(Control parent)
    {
        foreach (Control child in parent.Controls) {
            yield return child;
            foreach (var nested in Controls(child)) yield return nested;
        }
    }

    static string Dialog(PassphraseStore store, bool setup, Action<Form> exercise)
    {
        Exception failure = null;
        using (var testTimer = new Timer {Interval = 100}) {
            testTimer.Tick += delegate {
                if (Application.OpenForms.Count == 0) return;
                testTimer.Stop();
                var form = Application.OpenForms[0];
                try { exercise(form); }
                catch (Exception error) { failure = error; form.Close(); }
            };
            testTimer.Start();
            var result = ApplierPassphrase.Show(store, setup, "Synthetic review. No application or data transfer.");
            if (failure != null) throw failure;
            return result;
        }
    }

    static void Enter(Form form, string synthetic)
    {
        foreach (var child in Controls(form)) {
            var input = child as TextBox;
            if (input != null && !input.ReadOnly) {
                Check(input.UseSystemPasswordChar, "The passphrase control must be masked.");
                input.Text = synthetic;
            }
        }
        form.AcceptButton.PerformClick();
    }

    public static void Run()
    {
        var temp = Path.GetFullPath(Path.GetTempPath());
        var root = Path.Combine(temp, "Applier-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        try {
            var utc = DateTime.UtcNow;
            var store = new PassphraseStore(root, () => utc);
            var synthetic = Guid.NewGuid().ToString("N");
            var incorrect = Guid.NewGuid().ToString("N");
            Check(Dialog(store, true, form => form.CancelButton.PerformClick()) == "Cancelled",
                  "The native setup should cancel.");
            Check(!store.IsConfigured(), "Cancel must never configure a passphrase.");
            Check(Dialog(store, true, form => Enter(form, synthetic)) == "Configured",
                  "Native setup failed.");
            Check(Dialog(store, false, form => {
                Enter(form, incorrect);
                bool sawError = false;
                foreach (var child in Controls(form)) {
                    if (child.Text == "Incorrect passphrase. Try again.") sawError = true;
                }
                Check(sawError, "An incorrect passphrase must show an error.");
                form.CancelButton.PerformClick();
            }) == "Cancelled", "An incorrect attempt followed by cancel must not authorize.");
            Check(Dialog(store, false, form => Enter(form, synthetic)) == "Verified",
                  "The native confirmation did not verify.");

            var secondPath = Path.Combine(root, "independent");
            var second = new PassphraseStore(secondPath, () => utc);
            Check(second.Configure(synthetic, synthetic), "Independent test setup failed.");
            var firstData = File.ReadAllBytes(Path.Combine(root, "passphrase-v1.dat"));
            var secondData = File.ReadAllBytes(Path.Combine(secondPath, "passphrase-v1.dat"));
            int saltDifference = 0, hashDifference = 0;
            for (int i = 0; i < 32; i++) {
                saltDifference |= firstData[i] ^ secondData[i];
                hashDifference |= firstData[i + 32] ^ secondData[i + 32];
            }
            Check(saltDifference != 0 && hashDifference != 0, "Each verifier must have an independent salt.");
            Check(!store.Configure(incorrect, incorrect), "Setup must refuse to replace or reset the verifier.");
            for (int attempt = 1; attempt <= 5; attempt++)
                Check(store.Verify(incorrect) == (attempt == 5 ? "RateLimited" : "Incorrect"), "Incorrect rate limit.");
            var reopened = new PassphraseStore(root, () => utc);
            Check(reopened.Verify(synthetic) == "RateLimited", "Cooldown must persist across dialog processes.");
            Check(!reopened.Configure(incorrect, incorrect), "Setup must not bypass the cooldown.");
            utc = utc.AddMinutes(6);
            Check(reopened.Verify(synthetic) == "Verified", "Correct passphrase should work after cooldown.");
            Console.WriteLine("Passed native synthetic setup, masked entry, incorrect passphrase, cancellation, confirmation, salts and persisted cooldown.");
        } finally {
            var full = Path.GetFullPath(root);
            if (String.Equals(Path.GetDirectoryName(full), temp.TrimEnd(Path.DirectorySeparatorChar),
                              StringComparison.OrdinalIgnoreCase) && Path.GetFileName(full).StartsWith("Applier-test-"))
                Directory.Delete(full, true);
        }
    }
}
