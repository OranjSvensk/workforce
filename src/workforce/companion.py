# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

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


def place(box, size, area):
    """Resize a window from its nearest screen corner, and keep all of it on screen.

    box and area are (left, top, right, bottom); size is (width, height). Returns (left, top).
    """
    left, top, right, bottom = box
    x = right - size[0] if left + right > area[0] + area[2] else left
    y = bottom - size[1] if top + bottom > area[1] + area[3] else top
    return (max(area[0], min(x, area[2] - size[0])), max(area[1], min(y, area[3] - size[1])))


class Bridge:
    """The only things the page may ask of the window. pywebview hides names that start with _."""

    def __init__(self, app):
        self._app = app

    def state(self):
        return {"on_top": self._app.settings["on_top"]}

    def fit(self, small, width, height, scale):
        self._app.fit(bool(small), float(width), float(height), float(scale))

    def pin(self, value):
        return self._app.pin(bool(value))

    def drag(self):
        self._app.drag()


class Companion:
    def __init__(self, port):
        import webview
        self.webview, self.quitting, self.tray = webview, False, None
        self.small, self.pill, self.placed = True, None, None
        self.away = threading.Event()  # set while a full-screen app has the screen
        self.hidden = False
        self.settings = {"on_top": True, "x": None, "y": None, **self.load()}
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        self.window = webview.create_window(
            "Workforce", f"http://127.0.0.1:{port}/", js_api=Bridge(self), width=340, height=60, min_size=(40, 30),
            frameless=True, easy_drag=False, hidden=True, on_top=self.settings["on_top"], text_select=True)
        self.window.events.closing += self.closing

    # What is remembered between runs -----------------------------------------
    @staticmethod
    def load():
        try:
            found = json.loads((ROOT / "logs" / "companion-window.json").read_text(encoding="utf-8"))
            return {"on_top": found["on_top"] is True, "x": int(found["x"]), "y": int(found["y"])}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def save(self):
        path = ROOT / "logs" / "companion-window.json"
        try:
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(self.settings), encoding="utf-8")
        except OSError:
            pass  # it only costs the remembered position

    # Size and position -------------------------------------------------------
    def on_window(self, action):
        """Run on the window's own thread and wait for the result."""
        from System import Func, Object
        return self.window.native.Invoke(Func[Object](action))

    def fit(self, small, width, height, scale):
        def action():
            from System.Drawing import Rectangle
            from System.Windows.Forms import Screen
            form = self.window.native
            now = form.Bounds
            box = (now.Left, now.Top, now.Right, now.Bottom)
            if self.pill is None:  # first run: bottom right, or where it was left
                home = Screen.PrimaryScreen.WorkingArea
                x, y = self.settings["x"], self.settings["y"]
                box = (x, y, x, y) if x is not None else (home.Right - 16, home.Bottom - 16) * 2
            elif small and not self.small and box[:2] == self.placed:
                box = self.pill  # not moved while open, so go back to exactly where it was
            work = Screen.FromRectangle(Rectangle(int(box[0]), int(box[1]), max(1, int(box[2] - box[0])),
                                                  max(1, int(box[3] - box[1])))).WorkingArea
            area = (work.Left, work.Top, work.Right, work.Bottom)
            size = (min(round(width * scale), work.Width), min(round(height * scale), round(work.Height * .8)))
            x, y = place(box, size, area)
            form.SetBounds(x, y, *size)
            first, self.small, self.placed = self.pill is None, small, (x, y)
            if small:
                self.pill = (x, y, x + size[0], y + size[1])
                self.remember()
            if first:
                self.dress()
                self.reveal()
        self.on_window(action)

    def remember(self):
        self.settings.update(x=self.pill[0], y=self.pill[1])
        self.save()

    def drag(self):
        def action():
            user, form = ctypes.windll.user32, self.window.native
            handle = ctypes.c_void_p(form.Handle.ToInt64())
            user.ReleaseCapture()
            user.SendMessageW(handle, 0xA1, 2, 0)  # let Windows move it, as if by a title bar
            now = form.Bounds
            if self.small:
                self.pill = (now.Left, now.Top, now.Right, now.Bottom)
                self.remember()
        self.on_window(action)

    def dress(self):
        """Rounded corners, and no taskbar button because the tray icon does that job."""
        handle = ctypes.c_void_p(self.window.native.Handle.ToInt64())
        corners = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, 33, ctypes.byref(corners), 4)
        style = ctypes.windll.user32.GetWindowLongW(handle, -20)
        ctypes.windll.user32.SetWindowLongW(handle, -20, (style | 0x80) & ~0x40000)

    # Showing and hiding ------------------------------------------------------
    def reveal(self, visible=True):
        """Show without taking the keyboard from whatever is being typed in."""
        user, handle = ctypes.windll.user32, ctypes.c_void_p(self.window.native.Handle.ToInt64())
        user.ShowWindow(handle, 4 if visible else 0)
        if visible:
            top = -1 if self.settings["on_top"] else 0
            user.SetWindowPos(handle, ctypes.c_void_p(top), 0, 0, 0, 0, 0x13)

    def pin(self, value):
        self.settings["on_top"] = value
        self.save()

        def action():
            handle = ctypes.c_void_p(self.window.native.Handle.ToInt64())
            ctypes.windll.user32.SetWindowPos(handle, ctypes.c_void_p(-1 if value else -2), 0, 0, 0, 0, 0x13)
            if self.tray is not None:
                self.pin_item.Checked = value
        self.on_window(action)
        return value

    def pin_from_tray(self):
        value = self.pin(not self.settings["on_top"])
        self.window.evaluate_js(f"window.setPinned({'true' if value else 'false'})")

    def closing(self):
        if self.quitting or self.tray is None:
            return True
        # Hide from another thread: the window is busy handling the close click.
        threading.Thread(target=self.hide, daemon=True).start()
        return False

    def hide(self):
        self.hidden = True
        self.window.evaluate_js("window.setAsleep(true)")
        self.on_window(lambda: self.reveal(False))

    def show(self):
        self.hidden = False
        self.on_window(self.reveal)
        self.window.evaluate_js("window.setAsleep(false)")

    def open(self):
        self.show()
        self.window.evaluate_js("window.openPanel()")

    def quit(self):
        self.quitting = True
        self.window.destroy()

    def step_aside(self):
        """Stay out of the way while a game, video or presentation fills the screen."""
        state = ctypes.c_int()
        while not self.quitting:
            time.sleep(3)
            if self.hidden or self.pill is None:
                continue
            failed = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
            full = not failed and state.value in (2, 3, 4)
            if full != self.away.is_set():
                self.away.set() if full else self.away.clear()
                self.on_window(lambda: self.reveal(not full))

    def add_tray(self):
        """Uses the Windows Forms parts that pywebview already loads."""
        import clr
        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        from System.Drawing import Icon, SystemIcons
        from System.Windows.Forms import ContextMenuStrip, NotifyIcon, ToolStripMenuItem

        def later(action):
            return lambda *_: threading.Thread(target=action, daemon=True).start()

        def build():
            menu = ContextMenuStrip()
            menu.Items.Add("Open").Click += later(self.open)
            menu.Items.Add("Hide").Click += later(self.hide)
            self.pin_item = ToolStripMenuItem("Keep on top")
            self.pin_item.Checked = self.settings["on_top"]
            self.pin_item.Click += later(self.pin_from_tray)
            menu.Items.Add(self.pin_item)
            menu.Items.Add("Quit").Click += later(self.quit)
            tray = NotifyIcon()
            own = ROOT / "icon.ico"
            tray.Icon = Icon(str(own)) if own.is_file() else SystemIcons.Application
            self.window.native.Icon = tray.Icon
            tray.Text = "Workforce"
            tray.ContextMenuStrip = menu
            tray.DoubleClick += later(self.open)
            tray.Visible = True
            self.tray = tray

        self.window.events.loaded.wait(20)
        self.on_window(build)
        threading.Thread(target=self.step_aside, daemon=True).start()

    def run(self):
        self.webview.start(self.add_tray)
        self.quitting = True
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
        copy.on_wake(app.open)
        app.run()
    finally:
        if process is not None:
            request(port, "POST", "/api/shutdown")
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
    return 0
