"""The desktop companion: a small window over the local Workforce server.

It holds no keys and makes no decisions. Closing the window keeps it in the
tray; Quit in the tray menu ends it, along with any server it started itself.
"""

import ctypes
import http.client
import json
import os
import subprocess
import threading
import time
import webbrowser

from .auth import ROOT
from .server import NO_WINDOW, command, make_server
from .session import SessionError

ALREADY_EXISTS = 183


def request(port, method, path):
    """Ask the local server something. None means nothing answered."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        body = "{}" if method == "POST" else None
        connection.request(method, path, body, {"X-Workforce": "1", "Content-Type": "application/json"})
        response = connection.getresponse()
        data = response.read()
        return json.loads(data) if response.status == 200 else None
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def start_server(port):
    """Reuse a running server, or start one without a console window."""
    if (request(port, "GET", "/api/health") or {}).get("app") == "workforce":
        return None
    process = subprocess.Popen(command("serve", "--port", port), stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    for _ in range(60):
        if request(port, "GET", "/api/health"):
            return process
        if process.poll() is not None:
            break
        time.sleep(.25)
    process.kill()
    raise SessionError(f"The local server didn't start. Port {port} may be in use, so try --port.")


class OneCopy:
    """A second launch wakes the first window instead of opening another."""

    def __init__(self, name):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateEventW.restype = ctypes.c_void_p
        self.event = ctypes.c_void_p(self.kernel.CreateEventW(None, False, False, name))
        self.first = ctypes.get_last_error() != ALREADY_EXISTS

    def wake_first(self):
        self.kernel.SetEvent(self.event)

    def on_wake(self, action):
        def wait():
            while self.kernel.WaitForSingleObject(self.event, 0xFFFFFFFF) == 0:
                action()
        threading.Thread(target=wait, daemon=True).start()


class Companion:
    def __init__(self, port):
        import webview
        self.webview, self.quitting, self.tray = webview, False, None
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        self.window = webview.create_window("Workforce", f"http://127.0.0.1:{port}/",
                                            width=380, height=680, min_size=(320, 420), text_select=True)
        self.window.events.closing += self.closing

    def closing(self):
        if self.quitting or self.tray is None:
            return True
        # Hide from another thread: the window is busy handling the close click.
        threading.Thread(target=self.hide, daemon=True).start()
        return False

    def hide(self):
        self.window.evaluate_js("window.setAsleep(true)")
        self.window.hide()

    def show(self):
        self.window.show()
        self.window.restore()
        self.window.evaluate_js("window.setAsleep(false)")

    def quit(self):
        self.quitting = True
        self.window.destroy()

    def add_tray(self):
        """Uses the Windows Forms parts that pywebview already loads."""
        import clr
        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        from System import Action
        from System.Drawing import Icon, SystemIcons
        from System.Windows.Forms import ContextMenuStrip, NotifyIcon, ToolStripMenuItem

        def later(action):
            return lambda *_: threading.Thread(target=action, daemon=True).start()

        def build():
            menu = ContextMenuStrip()
            menu.Items.Add("Open").Click += later(self.show)
            on_top = ToolStripMenuItem("Keep on top")
            on_top.CheckOnClick = True

            def pin(*_):
                self.window.on_top = bool(on_top.Checked)
            on_top.Click += pin
            menu.Items.Add(on_top)
            menu.Items.Add("Quit").Click += later(self.quit)
            tray = NotifyIcon()
            own = ROOT / "icon.ico"
            tray.Icon = Icon(str(own)) if own.is_file() else SystemIcons.Application
            self.window.native.Icon = tray.Icon
            tray.Text = "Workforce"
            tray.ContextMenuStrip = menu
            tray.DoubleClick += later(self.show)
            tray.Visible = True
            self.tray = tray

        self.window.events.shown.wait(15)
        self.window.native.Invoke(Action(build))

    def run(self):
        self.webview.start(self.add_tray)
        if self.tray is not None:
            self.tray.Visible = False
            self.tray.Dispose()


def open_companion(port, browser=False, hub=None):
    if browser or os.name != "nt":
        # The window and tray are Windows-only. Everywhere else the same page opens in a browser.
        server = make_server(port, hub)
        address = f"http://127.0.0.1:{server.server_address[1]}/"
        print(f"Workforce companion on {address} (Ctrl+C stops it)")
        threading.Timer(.5, webbrowser.open, (address,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            server.RequestHandlerClass.hub.owner.sign_out()
        finally:
            server.server_close()
        return 0
    try:
        import webview  # noqa: F401
    except ImportError as error:
        raise SessionError("The window needs one more package: pip install workforce[window]. "
                           "Or use --browser.") from error
    copy = OneCopy(f"Local\\WorkforceCompanion-{port}")
    if not copy.first:
        copy.wake_first()
        return 0
    process = None
    try:
        if hub:  # the demo runs inside this process
            server = make_server(port, hub)
            threading.Thread(target=server.serve_forever, daemon=True).start()
        else:
            process = start_server(port)
        app = Companion(port)
        copy.on_wake(app.show)
        app.run()
    finally:
        if process is not None:
            request(port, "POST", "/api/shutdown")
            try:
                process.wait(45)  # it signs out of GitHub first
            except subprocess.TimeoutExpired:
                process.kill()
    return 0
