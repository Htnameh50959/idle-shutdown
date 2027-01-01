#!/usr/bin/env python3
"""Idle Shutdown - settings window (GTK 4 and libadwaita 1.4 or newer).

Edits the same config.ini as the command line, and restarts the service once
after saving.  The service itself (idle_shutdown.py) never needs this file.
"""

import argparse
import configparser
import math
import os
import sys
import threading

import idle_shutdown as core

try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk
    if (Adw.MAJOR_VERSION, Adw.MINOR_VERSION) < (1, 4):
        raise ImportError("libadwaita is older than 1.4")
except (ImportError, ValueError) as e:
    sys.exit(f"The settings window needs GTK 4 and libadwaita 1.4 or newer ({e}).\n"
             f"You can edit {core.DEFAULT_CONFIG} instead; see idle-shutdown --help.")

APP_ID = "io.github.htnameh50959.IdleShutdown"
SERVICE = "idle-shutdown.service"
ACTIONS = ["poweroff", "suspend", "hibernate"]
ACTION_LABELS = ["Shut down", "Suspend", "Hibernate"]
ACTION_VERBS = {"poweroff": "Shuts down", "suspend": "Suspends", "hibernate": "Hibernates"}

CSS = """
.status-badge { border-radius: 9999px; padding: 14px; }
.status-badge.on { background: alpha(@success_color, .16); color: @success_color; }
.status-badge.off { background: alpha(currentColor, .1); }
.status-badge.failed { background: alpha(@error_color, .16); color: @error_color; }
"""


def minutes(secs):
    value = f"{secs / 60:g}"
    return f"{value} minute" + ("" if value == "1" else "s")


def systemctl(*args):
    return core.run(["systemctl", "--user", *args], timeout=20)


def service_state():
    """'active', 'inactive', 'failed', ... or 'missing' / 'unknown'."""
    out = systemctl("show", "-p", "LoadState,ActiveState", SERVICE)
    found = dict(line.split("=", 1) for line in (out or "").splitlines() if "=" in line)
    if found.get("LoadState") == "not-found":
        return "missing"
    return found.get("ActiveState", "unknown")


def start_service(verb):
    """Start or restart the service; return True if it is running afterwards."""
    systemctl("reset-failed", SERVICE)  # so that saving often can't hit systemd's start limit
    return systemctl(verb, SERVICE) is not None and service_state() == "active"


def read_config(path):
    """Return (settings, None) or (None, what is wrong with the file)."""
    try:
        cfg = core.load_config(path)
        for key in ("idle", "lock_idle", "warn", "lid"):
            if cfg[key] is not None and not math.isfinite(cfg[key]):
                raise ValueError("a time is not a normal number")
        return cfg, None
    except (SystemExit, ValueError, OSError, configparser.Error) as e:
        return None, str(e).replace("\n", " ")


def in_background(work, done):
    """Run work() without freezing the window, then done(result) in the window's thread."""
    def finish(result):
        done(result)
        return GLib.SOURCE_REMOVE
    threading.Thread(target=lambda: GLib.idle_add(finish, work()), daemon=True).start()


class Window(Adw.ApplicationWindow):
    def __init__(self, app, config):
        super().__init__(application=app, title="Idle Shutdown",
                         default_width=520, default_height=760)
        self.set_size_request(340, 300)
        self.path = config
        # Another config file is for trying things out: leave the real service alone.
        self.live = os.path.realpath(config) == os.path.realpath(core.DEFAULT_CONFIG)
        self.cfg = None
        self.saved = {}
        self.state = None
        self.can = {}
        self.busy = False
        self.refreshing = False
        self.loading = False

        self.save_button = Gtk.Button(label="Save", sensitive=False,
                                      tooltip_text="Save and apply (Ctrl+S)")
        self.save_button.add_css_class("suggested-action")
        self.save_button.connect("clicked", lambda *_: self.save())
        header = Adw.HeaderBar()
        header.pack_end(self.save_button)

        self.banner = Adw.Banner(use_markup=False)
        self.banner.connect("button-clicked", self.on_banner)
        self.page = Adw.PreferencesPage()
        self.toasts = Adw.ToastOverlay(child=self.page)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(header)
        view.add_top_bar(self.banner)
        self.set_content(view)

        self.build_status()
        self.build_settings()
        self.load()

        save = Gio.SimpleAction.new("save", None)
        save.connect("activate", lambda *_: self.save())
        self.add_action(save)
        self.connect("close-request", self.on_close)

        in_background(lambda: {a: core.can_do(a) for a in ACTIONS}, self.show_can)
        self.refresh()
        self.timer = GLib.timeout_add_seconds(5, self.refresh)
        self.connect("destroy", lambda *_: GLib.source_remove(self.timer))

    # ------------------------------------------------------------- layout

    def build_status(self):
        group = Adw.PreferencesGroup()
        self.badge = Gtk.Image(icon_name="system-shutdown-symbolic", pixel_size=24,
                               valign=Gtk.Align.CENTER)
        self.badge.add_css_class("status-badge")
        self.status_title = Gtk.Label(xalign=0, wrap=True)
        self.status_title.add_css_class("title-3")
        self.status_text = Gtk.Label(xalign=0, wrap=True)
        self.status_text.add_css_class("dim-label")
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True,
                       valign=Gtk.Align.CENTER)
        text.append(self.status_title)
        text.append(self.status_text)
        self.pause_button = Gtk.Button(valign=Gtk.Align.CENTER, visible=False)
        self.pause_button.add_css_class("pill")
        self.pause_button.connect("clicked", self.on_pause)
        box = Gtk.Box(spacing=16, margin_top=18, margin_bottom=18, margin_start=18, margin_end=18)
        for child in (self.badge, text, self.pause_button):
            box.append(child)
        status = Adw.PreferencesRow(child=box, activatable=False, focusable=False,
                                    title="Status")
        group.add(status)
        self.awake_row = Adw.ActionRow(title="Kept on by", subtitle="Checking…", use_markup=False)
        self.awake_row.add_css_class("property")
        group.add(self.awake_row)
        self.page.add(group)

    def build_settings(self):
        idle = Adw.PreferencesGroup(title="When nobody is using it")
        self.action = self.add(idle, Adw.ComboRow(
            title="What to do", model=Gtk.StringList.new(ACTION_LABELS)), "selected")
        self.idle = self.add_spin(idle, "After", "Minutes without keyboard or mouse input", 1440)
        self.warn = self.add_spin(idle, "Warn before", "Seconds", 3600)
        self.inhibit = self.add(idle, Adw.SwitchRow(
            title="Stay on during videos",
            subtitle="And while any other app asks to keep the computer awake. "
                     "Music alone usually doesn't."), "active")
        self.page.add(idle)

        lock = Adw.PreferencesGroup(title="On the lock screen")
        self.lock_on = self.add(lock, Adw.SwitchRow(
            title="Use a different time", subtitle="The warning may be hidden while locked"), "active")
        self.lock = self.add_spin(lock, "After", "Minutes without input while locked", 1440)
        self.lock_on.bind_property("active", self.lock, "visible", 2)  # 2 = SYNC_CREATE
        self.page.add(lock)

        lid = Adw.PreferencesGroup(title="With the lid closed")
        self.lid_on = self.add(lid, Adw.SwitchRow(title="Act when the lid stays closed"), "active")
        self.lid = self.add_spin(lid, "After", "Minutes closed. There is no warning, and videos "
                                 "don't stop it.", 1440)
        self.lid_on.bind_property("active", self.lid, "visible", 2)
        self.page.add(lid)

        test = Adw.PreferencesGroup()
        self.dry = self.add(test, Adw.SwitchRow(
            title="Test mode", subtitle="Only show what would happen. The computer stays on."), "active")
        self.page.add(test)
        self.groups = [idle, lock, lid, test]

    def add(self, group, row, prop):
        row.connect(f"notify::{prop}", self.on_edit)
        group.add(row)
        return row

    def add_spin(self, group, title, subtitle, upper):
        row = Adw.SpinRow.new_with_range(1, upper, 1)
        row.set_title(title)
        row.set_subtitle(subtitle)
        row.connect("changed", self.on_edit)  # so Save works while a number is still being typed
        return self.add(group, row, "value")

    def spins(self):
        return (self.idle, self.warn, self.lock, self.lid)

    def typing(self):
        """True if a field holds a number that isn't its value yet."""
        return any(row.get_text() != f"{row.get_value():.{row.get_digits()}f}" for row in self.spins())

    # ----------------------------------------------------------- settings

    @staticmethod
    def set_spin(row, value):
        """Show value as it is, even if it was written by hand and is unusual."""
        adj = row.get_adjustment()
        adj.set_lower(min(1, value))
        adj.set_upper(max(adj.get_upper(), value))
        row.set_digits(0 if value == int(value) else 2)
        row.set_value(value)

    def load(self):
        cfg, error = read_config(self.path)
        for group in self.groups:
            group.set_sensitive(cfg is not None)
        self.cfg = cfg
        if cfg is None:
            self.saved = {}
            self.banner.set_title(f"Can't read the settings: {error}")
            self.banner.set_button_label("Open file")
            self.banner.set_revealed(True)
            self.save_button.set_sensitive(False)
            return
        self.loading = True
        self.action.set_selected(ACTIONS.index(cfg["action"]))
        self.set_spin(self.idle, cfg["idle"] / 60)
        self.set_spin(self.warn, cfg["warn"])
        self.inhibit.set_active(cfg["respect_inhibitors"])
        self.lock_on.set_active(cfg["lock_idle"] is not None)
        self.set_spin(self.lock, (cfg["idle"] if cfg["lock_idle"] is None else cfg["lock_idle"]) / 60)
        self.lid_on.set_active(cfg["lid"] is not None)
        self.set_spin(self.lid, 10 if cfg["lid"] is None else cfg["lid"] / 60)
        self.dry.set_active(cfg["dry_run"])
        self.loading = False
        self.saved = self.values()
        self.banner.set_button_label(None)
        self.banner.set_title("Test mode is on: the computer won't turn off"
                              if self.live else f"Trying out {self.path}")
        self.banner.set_revealed(cfg["dry_run"] or not self.live)
        self.on_edit()

    def values(self):
        """The settings in the window, as they would be written to the file."""
        def number(row):
            return f"{round(row.get_value(), 2):.12g}"

        def switch(row):
            return "true" if row.get_active() else "false"
        return {
            "idle_minutes": number(self.idle),
            "lock_idle_minutes": number(self.lock) if self.lock_on.get_active() else "",
            "warn_seconds": number(self.warn),
            "respect_inhibitors": switch(self.inhibit),
            "action": ACTIONS[self.action.get_selected()],
            "lid_minutes": number(self.lid) if self.lid_on.get_active() else "off",
            "dry_run": switch(self.dry),
        }

    def changes(self):
        if self.cfg is None:
            return {}
        return {k: v for k, v in self.values().items() if v != self.saved.get(k)}

    def on_edit(self, *_):
        if self.loading:
            return
        self.save_button.set_sensitive((bool(self.changes()) or self.typing()) and not self.busy)
        limits = [self.idle.get_value()] + ([self.lock.get_value()] if self.lock_on.get_active() else [])
        cap = min(limits) * 30
        self.warn.set_subtitle("Seconds. Move the mouse or press a key to cancel."
                               if self.warn.get_value() <= cap else
                               f"Seconds. At most half the time is used, here {core.fmt(cap)}.")
        can = self.can.get(ACTIONS[self.action.get_selected()])
        self.action.set_subtitle({
            "na": "This computer doesn't support it",
            "no": "The system doesn't allow it",
            "challenge": "Needs a password right now, so it won't work unattended",
        }.get(can, ""))

    def show_can(self, can):
        self.can = can
        self.on_edit()

    def save(self, then=None):
        if self.cfg is None or self.busy:
            return
        for row in self.spins():
            row.update()  # take over a number that is still being typed
        changes = self.changes()
        if not changes:
            self.on_edit()
            return
        self.set_busy(True)

        def work():
            try:
                for key, value in changes.items():
                    core.save_setting(self.path, key, value)
            except OSError as e:
                return f"Couldn't save: {e.strerror}", False
            if not self.live:
                return "Saved", True
            if service_state() != "active":
                return "Saved. It applies when you turn Idle Shutdown on.", True
            if start_service("restart"):
                return "Saved and applied", True
            return "Saved, but the service didn't restart", True

        def done(result):
            message, ok = result
            self.set_busy(False)
            self.toast(message)
            if ok:
                self.load()
            self.on_edit()
            self.refresh()
            if ok and then:
                then()
        in_background(work, done)

    def set_busy(self, busy):
        self.busy = busy
        self.pause_button.set_sensitive(not busy)
        self.save_button.set_sensitive(not busy and bool(self.changes()))
        for group in self.groups:
            group.set_sensitive(not busy and self.cfg is not None)

    # ------------------------------------------------------------- status

    def refresh(self):
        if not self.refreshing:
            self.refreshing = True
            in_background(lambda: (service_state() if self.live else "preview",
                                   core.idle_inhibited()), self.show_status)
        return GLib.SOURCE_CONTINUE

    def show_status(self, result):
        self.refreshing = False
        self.state, reason = result
        if self.cfg is None:
            self.load()  # the file may have been corrected by now
        cfg = self.cfg
        rule = (f"{ACTION_VERBS[cfg['action']]} after {minutes(cfg['idle'])} without input"
                if cfg else "The settings file has a mistake in it")
        look, title, text, button = {
            "active": ("on", "On", rule, "Pause"),
            "activating": ("failed", "Keeps restarting", "See: journalctl --user -u idle-shutdown", "Pause"),
            "inactive": ("off", "Paused", "Starts again the next time you log in", "Turn on"),
            "failed": ("failed", "Stopped by an error", "See: journalctl --user -u idle-shutdown", "Turn on"),
            "missing": ("off", "Not installed", "Run ./install.sh from the download folder", None),
            "preview": ("off", "Trying out settings", rule, None),
        }.get(self.state, ("off", "Status unknown", "systemd didn't answer", None))
        if self.state == "active" and cfg and cfg["dry_run"]:
            title = "On, in test mode"
        for name in ("on", "off", "failed"):
            self.badge.remove_css_class(name)
        self.badge.add_css_class(look)
        self.status_title.set_label(title)
        self.status_text.set_label(text)
        self.pause_button.set_visible(button is not None)
        if button:
            self.pause_button.set_label(button)
        if not reason:
            shown = "Nothing right now"
        elif cfg and not cfg["respect_inhibitors"]:
            shown = f"Nothing. Ignored: {reason}"
        else:
            shown = reason[0].upper() + reason[1:]
        self.awake_row.set_subtitle(shown)

    def on_pause(self, *_):
        pausing = self.state in ("active", "activating")
        self.set_busy(True)

        def work():
            if pausing:
                return systemctl("stop", SERVICE) is not None
            return start_service("start")

        def done(ok):
            self.set_busy(False)
            if not ok:
                self.toast("Couldn't pause it" if pausing else "Couldn't turn it on")
            elif pausing:
                self.toast("Paused until you log in again")
            self.refresh()
        in_background(work, done)

    # -------------------------------------------------------------- other

    def toast(self, message):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(message)))

    def on_banner(self, *_):
        Gtk.FileLauncher.new(Gio.File.new_for_path(self.path)).launch(self, None, None)

    def on_close(self, *_):
        for row in self.spins():
            row.update()
        if not self.changes():
            return False
        dialog = Adw.MessageDialog(transient_for=self, heading="Save your changes?",
                                   body="Changes you don't save are lost.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("discard", "Discard")
        dialog.add_response("save", "Save")
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save")
        dialog.set_close_response("cancel")

        def answer(_, response):
            if response == "discard":
                self.destroy()
            elif response == "save":
                self.save(then=self.destroy)
        dialog.connect("response", answer)
        dialog.present()
        return True


class App(Adw.Application):
    def __init__(self, config):
        # A window for another config file must not just raise the one already open.
        flags = (Gio.ApplicationFlags.DEFAULT_FLAGS if config == core.DEFAULT_CONFIG
                 else Gio.ApplicationFlags.NON_UNIQUE)
        super().__init__(application_id=APP_ID, flags=flags)
        self.config = config
        self.set_accels_for_action("win.save", ["<Control>s"])
        self.set_accels_for_action("window.close", ["<Control>w", "<Control>q"])

    def do_activate(self):
        window = self.get_active_window()
        if not window:
            css = Gtk.CssProvider()
            css.load_from_data(CSS.encode())
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            window = Window(self, self.config)
        window.present()


def main():
    ap = argparse.ArgumentParser(description="Settings window for Idle Shutdown.")
    ap.add_argument("--config", default=core.DEFAULT_CONFIG,
                    help="edit another file, without touching the running service")
    args = ap.parse_args()
    GLib.set_prgname(APP_ID)
    GLib.set_application_name("Idle Shutdown")
    return App(args.config).run([])


if __name__ == "__main__":
    sys.exit(main())
