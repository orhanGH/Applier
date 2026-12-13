using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;

public static class ApplierHello
{
    const string Verifier = "Windows.Security.Credentials.UI.UserConsentVerifier";
    static Guid Statics = new Guid("af4f3f91-564c-4ddc-b8b5-973447627c65");
    static Guid Interop = new Guid("39e050c3-4e74-441a-8dc0-b81104df949c");
    static Guid ResultOperation = new Guid("fd596ffd-2318-558f-9dbe-d21df43764a5");
    static Guid AsyncInfo = new Guid("00000036-0000-0000-c000-000000000046");

    [DllImport("combase.dll")] static extern int RoInitialize(uint mode);
    [DllImport("combase.dll")] static extern void RoUninitialize();
    [DllImport("combase.dll", CharSet = CharSet.Unicode)]
    static extern int WindowsCreateString(string text, int length, out IntPtr value);
    [DllImport("combase.dll")] static extern int WindowsDeleteString(IntPtr value);
    [DllImport("combase.dll")] static extern int RoGetActivationFactory(IntPtr name, ref Guid iid, out IntPtr value);

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    delegate int AsyncCall(IntPtr self, out IntPtr operation);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    delegate int VerifyCall(IntPtr self, IntPtr window, IntPtr message, ref Guid iid, out IntPtr operation);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    delegate int ReadInt(IntPtr self, out int result);

    static T Slot<T>(IntPtr value, int slot) where T : class
    {
        var address = Marshal.ReadIntPtr(Marshal.ReadIntPtr(value), slot * IntPtr.Size);
        return (T)(object)Marshal.GetDelegateForFunctionPointer(address, typeof(T));
    }

    static IntPtr Factory(Guid iid)
    {
        IntPtr name, value;
        Marshal.ThrowExceptionForHR(WindowsCreateString(Verifier, Verifier.Length, out name));
        try {
            Marshal.ThrowExceptionForHR(RoGetActivationFactory(name, ref iid, out value));
            return value;
        } finally { WindowsDeleteString(name); }
    }

    static int ReadOperation(IntPtr operation, Form owner)
    {
        IntPtr info;
        Marshal.ThrowExceptionForHR(Marshal.QueryInterface(operation, ref AsyncInfo, out info));
        try {
            var elapsed = Stopwatch.StartNew();
            var status = Slot<ReadInt>(info, 7); // IAsyncInfo.Status
            while (elapsed.ElapsedMilliseconds < 90000 && (owner == null || !owner.IsDisposed)) {
                int current;
                Marshal.ThrowExceptionForHR(status(info, out current));
                if (current == 1) {
                    int result;
                    Marshal.ThrowExceptionForHR(Slot<ReadInt>(operation, 8)(operation, out result));
                    return result;
                }
                if (current != 0) return -1;
                Application.DoEvents();
                Thread.Sleep(35);
            }
            return -1;
        } finally { Marshal.Release(info); }
    }

    static int Availability()
    {
        var factory = Factory(Statics);
        IntPtr operation = IntPtr.Zero;
        try {
            Marshal.ThrowExceptionForHR(Slot<AsyncCall>(factory, 6)(factory, out operation));
            return ReadOperation(operation, null);
        } finally {
            if (operation != IntPtr.Zero) Marshal.Release(operation);
            Marshal.Release(factory);
        }
    }

    static int Verify(Form owner, string message)
    {
        var factory = Factory(Interop);
        IntPtr text = IntPtr.Zero, operation = IntPtr.Zero;
        try {
            Marshal.ThrowExceptionForHR(WindowsCreateString(message, message.Length, out text));
            Marshal.ThrowExceptionForHR(Slot<VerifyCall>(factory, 6)(
                factory, owner.Handle, text, ref ResultOperation, out operation));
            return ReadOperation(operation, owner);
        } finally {
            if (operation != IntPtr.Zero) Marshal.Release(operation);
            if (text != IntPtr.Zero) WindowsDeleteString(text);
            Marshal.Release(factory);
        }
    }

    public static string Run(string message, bool probe)
    {
        Marshal.ThrowExceptionForHR(RoInitialize(0));
        try {
            int availability = Availability();
            if (availability != 0) return "Unavailable:" + availability;
            if (probe) return "Available";
            using (var owner = new Form()) {
                owner.Text = "Applier approval";
                owner.Width = 560;
                owner.Height = 200;
                owner.StartPosition = FormStartPosition.CenterScreen;
                owner.TopMost = true;
                var review = new Label {
                    Text = message, Dock = DockStyle.Fill, Padding = new Padding(18),
                    AutoEllipsis = true
                };
                var verify = new Button {Text = "Verify with Windows Hello", Dock = DockStyle.Bottom, Height = 36};
                var cancel = new Button {Text = "Cancel", Dock = DockStyle.Bottom, Height = 32};
                owner.CancelButton = cancel;
                owner.Controls.Add(review);
                owner.Controls.Add(verify);
                owner.Controls.Add(cancel);
                var result = "Declined";
                cancel.Click += delegate { owner.Close(); };
                verify.Click += delegate {
                    verify.Enabled = false;
                    try {
                        if (Verify(owner, message) == 0 && owner.Visible) result = "Verified";
                    } catch (COMException) {
                        result = "Unavailable";
                    }
                    owner.Close();
                };
                owner.ShowDialog();
                return result;
            }
        } finally { RoUninitialize(); }
    }
}
