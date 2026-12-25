#!/usr/bin/env python3
"""Brightness slider popup for the waybar backlight module.

Runs as a layer-shell surface opened under the pointer, so it lines up with the
module wherever it sits on the bar. Launching it while it is already open
closes it, so the waybar click acts as a toggle. The slider never goes below
the same floor the brightnessctl wrapper enforces.
"""

import json
import os
import signal
import subprocess
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import GLib, Gtk, GtkLayerShell  # noqa: E402

# wrapper in ~/.local/bin clamps to the floor even if this script is bypassed
BRIGHTNESSCTL = os.path.expanduser("~/.local/bin/brightnessctl")
MIN_PERCENT = int(os.environ.get("BRIGHTNESS_MIN_PERCENT", "5"))
PIDFILE = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "brightness-popup.pid")
# pointer may leave the popup briefly; only close after it stays away this long
LEAVE_CLOSE_MS = 1500
POPUP_WIDTH = 330

CSS = b"""
window {
  background-color: #1e1e2e;
  border: 2px solid #fab387;
  border-radius: 8px;
}
* { font-family: UbuntuMono Nerd Font; color: #cdd6f4; }
#device { font-size: 13px; color: #a6adc8; }
#icon { font-size: 16px; min-width: 20px; }
#value { font-size: 15px; min-width: 44px; }
scale trough { min-height: 6px; border-radius: 3px; background-color: #45475a; }
/* theme paints these with gradients and borders, so clear those too */
scale trough highlight { border-radius: 3px; border-color: #fab387; background-image: none; background-color: #fab387; }
scale slider { min-width: 16px; min-height: 16px; border-radius: 8px; border-color: #cdd6f4; background-image: none; background-color: #cdd6f4; box-shadow: none; }
"""

ICONS = ["󰃞", "󰃟", "󰃠"]


def toggle_existing():
    """Close an already-open popup; return True if one was open."""
    try:
        with open(PIDFILE) as f:
            pid = int(f.read().strip())
        # guard against a stale pidfile whose pid now belongs to another process
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            if b"brightness_popup" not in f.read():
                return False
        os.kill(pid, signal.SIGTERM)
        return True
    except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
        return False


def read_brightness():
    """Return (label, percent) from brightnessctl's machine-readable output."""
    out = subprocess.run([BRIGHTNESSCTL, "-m"], capture_output=True, text=True).stdout
    # e.g. intel_backlight,backlight,4800,20%,24000
    parts = out.strip().split(",")
    if len(parts) < 5:
        return "Display", MIN_PERCENT
    current, maximum = int(parts[2]), int(parts[4])
    return "Display", round(current * 100 / maximum) if maximum else MIN_PERCENT


def right_margin():
    """Margin from the monitor's right edge that centers the popup on the pointer."""
    try:
        cursor = json.loads(subprocess.run(["hyprctl", "cursorpos", "-j"], capture_output=True, text=True).stdout)
        monitors = json.loads(subprocess.run(["hyprctl", "monitors", "-j"], capture_output=True, text=True).stdout)
        x = cursor["x"]
        mon = next(m for m in monitors if m["x"] <= x < m["x"] + m["width"] / m["scale"])
        right_edge = mon["x"] + mon["width"] / mon["scale"]
        return max(6, int(right_edge - x - POPUP_WIDTH / 2))
    except (ValueError, KeyError, StopIteration, FileNotFoundError):
        return 6


class Popup(Gtk.Window):
    def __init__(self):
        super().__init__()
        self.leave_timer = None
        self.syncing = False

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.RIGHT, True)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, 6)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.RIGHT, right_margin())
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        GtkLayerShell.set_namespace(self, "brightness-popup")

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            self.get_screen(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(14)
        self.add(box)

        self.device = Gtk.Label(xalign=0)
        self.device.set_name("device")
        box.pack_start(self.device, False, False, 0)

        row = Gtk.Box(spacing=10)
        box.pack_start(row, False, False, 0)

        self.icon = Gtk.Label()
        self.icon.set_name("icon")
        row.pack_start(self.icon, False, False, 0)

        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, MIN_PERCENT, 100, 1)
        self.scale.set_draw_value(False)
        self.scale.set_size_request(240, -1)
        self.scale.connect("value-changed", self.on_scale)
        row.pack_start(self.scale, True, True, 0)

        self.value = Gtk.Label(xalign=1)
        self.value.set_name("value")
        row.pack_start(self.value, False, False, 0)

        self.connect("key-press-event", self.on_key)
        self.connect("enter-notify-event", self.on_enter)
        self.connect("leave-notify-event", self.on_leave)
        self.connect("destroy", Gtk.main_quit)

        self.sync()
        # follow changes made elsewhere (brightness keys, bar scroll)
        GLib.timeout_add(400, self.sync)

    def show_value(self, percent):
        self.value.set_text(f"{percent}%")
        self.icon.set_text(ICONS[min(len(ICONS) - 1, percent * len(ICONS) // 101)])

    def sync(self):
        device, percent = read_brightness()
        self.syncing = True
        self.scale.set_value(max(MIN_PERCENT, min(percent, 100)))
        self.syncing = False
        self.show_value(percent)
        self.device.set_text(device)
        return True

    def on_scale(self, scale):
        if self.syncing:
            return
        percent = max(MIN_PERCENT, int(scale.get_value()))
        subprocess.run([BRIGHTNESSCTL, "-q", "set", f"{percent}%"])
        self.show_value(percent)

    def on_key(self, _w, event):
        name = Gtk.accelerator_name(event.keyval, 0)
        if name == "Escape":
            self.destroy()
        return False

    def on_enter(self, _w, _event):
        if self.leave_timer:
            GLib.source_remove(self.leave_timer)
            self.leave_timer = None

    def on_leave(self, _w, event):
        # GTK fires leave when crossing into child widgets; ignore those
        if event.detail == 2:  # Gdk.NotifyType.INFERIOR
            return
        if self.leave_timer:
            GLib.source_remove(self.leave_timer)
        self.leave_timer = GLib.timeout_add(LEAVE_CLOSE_MS, self.destroy)


def main():
    if toggle_existing():
        return
    with open(PIDFILE, "w") as f:
        f.write(str(os.getpid()))
    # GLib-level handler so SIGTERM is seen while blocked in the GTK main loop
    try:
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix

        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, Gtk.main_quit)
    except (ImportError, ValueError):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, Gtk.main_quit)
    try:
        Popup().show_all()
        Gtk.main()
    finally:
        try:
            os.remove(PIDFILE)
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    sys.exit(main())
