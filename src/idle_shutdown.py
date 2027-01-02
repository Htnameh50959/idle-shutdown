#!/usr/bin/env python3
"""Idle Shutdown - power off the computer after it has been idle for a while.

Runs as a systemd *user* service inside the graphical session.  It reads the
idle time from GNOME (Mutter's IdleMonitor), from Wayland desktops that offer
ext-idle-notify (GleamOS), or from xprintidle on X11.  It shows a warning notification shortly before the limit, and powers off through
logind once the limit is reached.  Nothing happens while an app is blocking
idle (a video playing, a presentation, `systemd-inhibit --what=idle ...`).
It also powers off once the laptop's lid has been closed for a while, whether
or not an app blocks idle.
"""

import argparse
import configparser
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

DEFAULT_CONFIG = os.path.expanduser("~/.config/idle-shutdown/config.ini")

DEFAULTS = {
    "idle_minutes": "10",
    "lock_idle_minutes": "",  # empty = same as idle_minutes
    "warn_seconds": "60",
    "respect_inhibitors": "true",
    "action": "poweroff",
    "lid_minutes": "10",  # "off" = leave the lid to the system
    "dry_run": "false",
}

# logind D-Bus method and the matching "Can..." query for each action.
ACTIONS = {
    "poweroff": ("PowerOff", "CanPowerOff"),
    "suspend": ("Suspend", "CanSuspend"),
    "hibernate": ("Hibernate", "CanHibernate"),
}

GSM_INHIBIT_IDLE = 8  # org.gnome.SessionManager inhibit flag for "idle"


def log(msg):
    print(msg, flush=True)  # stdout goes to the journal under systemd


def run(cmd, timeout=10):
    """Run a command; return stdout, or None if it failed."""
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def gdbus(bus, dest, path, method, *args):
    return run(["gdbus", "call", f"--{bus}", "--dest", dest,
                "--object-path", path, "--method", method, *args])


# ---------------------------------------------------------------- idle time

class WaylandIdle:
    """Idle time from the Wayland protocol ext-idle-notify-v1.

    The compositor only says "idle now" and "active again", so this keeps one
    connection open and notes the time of each.  It speaks the wire protocol
    itself, so that no extra package is needed.  An app that inhibits idle
    (a playing video) counts as activity here.
    """

    TIMEOUT = 5.0  # seconds without input before the compositor says "idle now"
    REGISTRY, SYNC1, SEAT, NOTIFIER, NOTIFICATION, SYNC2 = range(2, 8)  # object ids

    def __init__(self):
        """Connect; raises OSError if this desktop can't tell us."""
        path = os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""),
                            os.environ.get("WAYLAND_DISPLAY") or "wayland-0")
        self.buf = b""
        self.globals = {}
        self.idle_since = None  # time.monotonic() of the last input, None = active
        self.alive = True
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.settimeout(5)
            self.sock.connect(path)
            self._send(1, 1, struct.pack("=I", self.REGISTRY))
            self._sync(self.SYNC1)
            for iface in ("wl_seat", "ext_idle_notifier_v1"):
                if iface not in self.globals:
                    raise OSError(f"the desktop has no {iface}")
            self._bind("wl_seat", self.SEAT)
            self._bind("ext_idle_notifier_v1", self.NOTIFIER)
            self._send(self.NOTIFIER, 1, struct.pack(
                "=III", self.NOTIFICATION, int(self.TIMEOUT * 1000), self.SEAT))
            self._sync(self.SYNC2)
            self.sock.settimeout(None)
        except OSError:
            self.sock.close()
            raise

    def watch(self):
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def seconds(self):
        since = self.idle_since
        return 0.0 if since is None else time.monotonic() - since

    def close(self):
        self.sock.close()

    def _send(self, obj, opcode, args):
        self.sock.sendall(struct.pack("=II", obj, (8 + len(args)) << 16 | opcode) + args)

    def _bind(self, iface, new_id):
        name = iface.encode() + b"\0"
        self._send(self.REGISTRY, 0, struct.pack("=II", self.globals[iface], len(name))
                   + name.ljust((len(name) + 3) & ~3, b"\0") + struct.pack("=II", 1, new_id))

    def _sync(self, callback):
        """Wait until the compositor has handled everything sent so far."""
        self._send(1, 0, struct.pack("=I", callback))
        while self._event() != callback:
            pass

    def _read(self, n):
        while len(self.buf) < n:
            data = self.sock.recv(4096)
            if not data:
                raise OSError("the desktop closed the connection")
            self.buf += data
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _event(self):
        """Handle one event; return the id of the object it was for."""
        obj, word = struct.unpack("=II", self._read(8))
        opcode, body = word & 0xFFFF, self._read((word >> 16) - 8)
        if obj == 1 and opcode == 0:
            raise OSError("the desktop reported a Wayland protocol error")
        if obj == self.REGISTRY and opcode == 0:
            name, size = struct.unpack_from("=II", body)
            self.globals.setdefault(body[8:8 + size - 1].decode(), name)
        elif obj == self.NOTIFICATION:
            self.idle_since = time.monotonic() - self.TIMEOUT if opcode == 0 else None
        return obj

    def _loop(self):
        try:
            while True:
                self._event()
        except (OSError, struct.error) as e:
            log(f"lost the connection to the desktop: {e}")
        self.alive = False
        self.close()


wayland = None  # the WaylandIdle in use, if any


def idle_seconds():
    """Seconds since the last keyboard/mouse/touch input, or None if unknown."""
    global wayland
    if wayland and wayland.alive:
        return wayland.seconds()
    wayland = None
    out = gdbus("session", "org.gnome.Mutter.IdleMonitor",
                "/org/gnome/Mutter/IdleMonitor/Core",
                "org.gnome.Mutter.IdleMonitor.GetIdletime")
    if out:
        m = re.search(r"(\d+),\)", out)  # "(uint64 6115,)" -> milliseconds
        if m:
            return int(m.group(1)) / 1000.0
    if os.environ.get("WAYLAND_DISPLAY"):
        # Not xprintidle here: through Xwayland it misses input to other windows.
        try:
            wayland = WaylandIdle().watch()
        except OSError:
            return None
        return wayland.seconds()
    if shutil.which("xprintidle"):  # X11 sessions outside GNOME
        out = run(["xprintidle"])
        if out and out.isdigit():
            return int(out) / 1000.0
    return None


def screen_locked():
    """True or False, or None if logind can't say."""
    session = run(["loginctl", "show-user", str(os.getuid()), "-p", "Display", "--value"])
    if not session:
        return None
    hint = run(["loginctl", "show-session", session, "-p", "LockedHint", "--value"])
    return {"yes": True, "no": False}.get(hint)


# --------------------------------------------------------------- inhibitors

def idle_inhibited():
    """Return a reason string if some app is blocking idle, else None."""
    out = gdbus("session", "org.gnome.SessionManager", "/org/gnome/SessionManager",
                "org.gnome.SessionManager.IsInhibited", str(GSM_INHIBIT_IDLE))
    if out and "true" in out:
        return "an app asked GNOME to stay awake (video, presentation, ...)"

    # logind inhibitors: a(ssssuu) = what, who, why, mode, uid, pid
    out = gdbus("system", "org.freedesktop.login1", "/org/freedesktop/login1",
                "org.freedesktop.login1.Manager.ListInhibitors")
    if out:
        for what, who, why, mode in re.findall(
                r"\('([^']*)', '([^']*)', '([^']*)', '([^']*)'", out):
            if "idle" in what.split(":") and mode == "block":
                return f"{who} is blocking idle ({why})"
    return None


# ------------------------------------------------------------ notifications

def notify(title, body, replaces_id=0):
    """Show (or update) a critical notification; return its id (0 on failure)."""
    out = gdbus("session", "org.freedesktop.Notifications",
                "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications.Notify",
                "Idle Shutdown", str(replaces_id), "system-shutdown",
                title, body, "[]", "{'urgency': <byte 2>}", "0")
    m = re.search(r"(\d+),\)", out or "")  # "(uint32 42,)"
    if not m:
        log(f"WARNING: could not show notification: {title}")
        return 0
    return int(m.group(1))


def close_notification(nid):
    if nid:
        gdbus("session", "org.freedesktop.Notifications",
              "/org/freedesktop/Notifications",
              "org.freedesktop.Notifications.CloseNotification", str(nid))


# ------------------------------------------------------------------ actions

def can_do(action):
    _, can_method = ACTIONS[action]
    out = gdbus("system", "org.freedesktop.login1", "/org/freedesktop/login1",
                f"org.freedesktop.login1.Manager.{can_method}")
    m = re.search(r"'(\w+)'", out or "")
    return m.group(1) if m else "unknown"


def do_action(action):
    method, _ = ACTIONS[action]
    # interactive=false: never pop up a password prompt nobody is there to answer.
    return gdbus("system", "org.freedesktop.login1", "/org/freedesktop/login1",
                 f"org.freedesktop.login1.Manager.{method}", "false") is not None


# --------------------------------------------------------------- laptop lid

LID_LOCK_NAME = "Idle Shutdown"
lid_countdown = threading.Event()  # set while the lid's time counts instead of the idle time


def lid_state():
    """(lid closed, docked or external monitor connected); None = unknown."""
    out = gdbus("system", "org.freedesktop.login1", "/org/freedesktop/login1",
                "org.freedesktop.DBus.Properties.GetAll", "org.freedesktop.login1.Manager")
    found = dict(re.findall(r"'(LidClosed|Docked)': <(true|false)>", out or ""))
    return tuple({"true": True, "false": False}.get(found.get(k)) for k in ("LidClosed", "Docked"))


def desktop_handles_lid():
    """True if another program (GleamOS, KDE, ...) took over the lid from logind.

    logind won't suspend then, so it has to be asked to.
    """
    out = gdbus("system", "org.freedesktop.login1", "/org/freedesktop/login1",
                "org.freedesktop.login1.Manager.ListInhibitors")
    return any("handle-lid-switch" in what.split(":") and who != LID_LOCK_NAME
               for what, who in re.findall(r"\('([^']*)', '([^']*)'", out or ""))


def battery_low():
    """True if the battery is nearly empty, when the system may have to hibernate."""
    out = gdbus("system", "org.freedesktop.UPower", "/org/freedesktop/UPower/devices/DisplayDevice",
                "org.freedesktop.DBus.Properties.Get", "org.freedesktop.UPower.Device", "WarningLevel")
    m = re.search(r"<uint32 (\d+)>", out or "")
    return bool(m) and int(m.group(1)) >= 3  # 3 = low, 4 = critical, 5 = action


class Lock:
    """An inhibitor from logind (or GNOME's session manager), for as long as it is held."""

    def __init__(self, what, gnome=False):
        self.what = what
        why = "Turns off by itself when the lid stays closed"
        # cat ends when our end of the pipe closes, so the lock can't outlive us.
        self.cmd = (["gnome-session-inhibit", "--app-id", LID_LOCK_NAME, "--reason", why,
                     "--inhibit", what, "cat"] if gnome else
                    ["systemd-inhibit", f"--what={what}", "--mode=block",
                     f"--who={LID_LOCK_NAME}", f"--why={why}", "cat"])
        self.proc = None
        self.retry_at = 0.0

    def hold(self):
        if self.proc and self.proc.poll() is None:
            return
        if self.proc:
            log(f"WARNING: lost the {self.what} lock; the system may suspend when the lid closes")
            self.release()
            self.retry_at = time.monotonic() + 30
        if time.monotonic() < self.retry_at:
            return
        try:
            self.proc = subprocess.Popen(
                self.cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            log(f"WARNING: cannot take the {self.what} lock: {e}")
            self.retry_at = time.monotonic() + 300

    def release(self):
        if self.proc:
            self.proc.stdin.close()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc = None


class LidTrigger:
    """Decides when the lid has been closed for long enough."""

    def __init__(self, limit):
        self.limit = limit
        self.armed = False  # only after the lid was seen open, so never right after a login
        self.closed_at = None

    def update(self, closed, docked, now):
        """Return True once, when it is time to act."""
        if closed is None:
            return False
        if not closed:
            self.armed = True
        if not closed or docked:  # with an external monitor the laptop is still in use
            if self.closed_at is not None:
                log("lid opened or external monitor connected - lid countdown cancelled")
            self.closed_at = None
            return False
        if not self.armed:
            return False
        if self.closed_at is None:
            self.closed_at = now
            log(f"lid closed: acting in {fmt(self.limit)} unless it is opened")
        if now - self.closed_at < self.limit:
            return False
        self.armed = False
        self.closed_at = None
        return True


class LidMonitor:
    """Wakes up when logind reports a change, so nothing has to poll an open lid."""

    def __init__(self):
        self.proc = None

    def wait(self, timeout):
        if self.proc is None:
            try:
                self.proc = subprocess.Popen(
                    ["gdbus", "monitor", "--system", "--dest", "org.freedesktop.login1",
                     "--object-path", "/org/freedesktop/login1"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError:
                time.sleep(min(timeout, 2.0))
                return
        fd = self.proc.stdout.fileno()
        if select.select([fd], [], [], timeout)[0] and not os.read(fd, 65536):
            self.proc.stdout.close()  # it ended; start a new one next time
            self.proc.wait()
            self.proc = None
            time.sleep(1)


def release_all(locks):
    for lock in locks:
        lock.release()


def watch_lid(action, limit, dry_run):
    """Run the action once the lid has been closed for limit seconds.  Never returns."""
    lid_lock = Lock("handle-lid-switch")  # logind must not suspend when the lid closes
    awake = [Lock("sleep")]  # nor may the desktop, usually only while the lid is closed
    gnome = "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "")
    if gnome and shutil.which("gnome-session-inhibit"):
        awake.append(Lock("suspend", gnome=True))  # GNOME's automatic suspend ignores logind's
    trigger, monitor = LidTrigger(limit), LidMonitor()
    while True:
        closed, docked = lid_state()
        act = trigger.update(closed, docked, time.monotonic())
        if trigger.closed_at is not None:
            lid_countdown.set()
        elif not act:
            lid_countdown.clear()
        if act:
            if dry_run:
                log(f"DRY RUN: lid closed for {fmt(limit)} - would {action} now")
                done = True
            else:
                log(f"lid closed for {fmt(limit)} - running {action}")
                if action != "poweroff":
                    release_all(awake)  # it would block our own request as well
                done = do_action(action)
            if dry_run or not done or action != "poweroff":
                release_all(awake)
                lid_lock.release()  # logind now suspends if the lid is still closed
            if not done:
                log(f"ERROR: logind refused to {action} (logind says: {can_do(action)}); suspending instead")
                # Never keep running in a closed bag.
                if desktop_handles_lid() and not do_action("suspend"):
                    log("ERROR: logind refused to suspend as well")
        elif trigger.closed_at is not None:
            lid_lock.hold()
            for lock in awake:
                lock.hold()
        elif trigger.armed:
            lid_lock.hold()
            # GleamOS asks to suspend milliseconds after the lid closes, before a lock taken
            # then could stop it, so there it has to be held beforehand.  That blocks the
            # desktop's Sleep button too.  Not with another action: it would block our own.
            if action == "poweroff" and not gnome and desktop_handles_lid() and not battery_low():
                for lock in awake:
                    lock.hold()
            else:
                release_all(awake)
        timeout = 30.0
        if closed and trigger.armed:  # Docked has no change signal, so look now and then
            left = limit if trigger.closed_at is None else trigger.closed_at + limit - time.monotonic()
            timeout = min(max(left, 0.1), 5.0)
        monitor.wait(timeout)


# --------------------------------------------------------------------- main

def load_config(path):
    cp = configparser.ConfigParser()
    cp.read_dict({"idle-shutdown": DEFAULTS})
    cp.read(path)
    sec = cp["idle-shutdown"]
    action = sec.get("action").strip().lower()
    if action not in ACTIONS:
        sys.exit(f"config: action must be one of {', '.join(ACTIONS)}, got {action!r}")
    idle = sec.getfloat("idle_minutes") * 60
    lock = sec.get("lock_idle_minutes").strip()
    lid = sec.get("lid_minutes").strip().lower()
    return {
        "idle": idle,
        "lock_idle": float(lock) * 60 if lock else None,
        "warn": sec.getfloat("warn_seconds"),
        "respect_inhibitors": sec.getboolean("respect_inhibitors"),
        "action": action,
        "lid": float(lid) * 60 if lid not in ("", "off") else None,
        "dry_run": sec.getboolean("dry_run"),
    }


def minutes_or_off(text):
    if text.lower() == "off":
        return ""
    try:
        value = float(text)
    except ValueError:
        value = 0
    if not 0 < value < 1e6:  # also refuses "nan" and "inf"
        raise argparse.ArgumentTypeError(f"give a number of minutes above 0, or 'off', not {text!r}")
    return f"{value:g}"


def save_setting(path, key, value):
    """Set one setting in the config file, keeping its comments and other settings."""
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    new = f"{key} = {value}".rstrip()
    for i, line in enumerate(lines):
        if re.match(rf"\s*{key}\s*[=:]", line, re.I):
            lines[i] = new
            break
    else:
        header = next((i for i, line in enumerate(lines)
                       if line.strip() == "[idle-shutdown]"), None)
        if header is None:
            lines.append("[idle-shutdown]")
            header = len(lines) - 1
        lines.insert(header + 1, new)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def set_lock_minutes(path, value):
    save_setting(path, "lock_idle_minutes", value)
    action = load_config(path)["action"]
    if value:
        print(f"On the lock screen: {action} after {fmt(float(value) * 60)} without input.")
    else:
        print("On the lock screen: same time as when unlocked.")


def set_lid_minutes(path, value):
    save_setting(path, "lid_minutes", value or "off")
    action = load_config(path)["action"]
    if value:
        print(f"Lid closed: {action} after {fmt(float(value) * 60)}.")
    else:
        print("Lid closed: left to the system.")


def apply_settings():
    if run(["systemctl", "--user", "is-active", "idle-shutdown"]) != "active":
        print("Saved. The service isn't running; start it with: "
              "systemctl --user start idle-shutdown")
    elif run(["systemctl", "--user", "restart", "idle-shutdown"]) is None:
        sys.exit("Saved, but the service didn't restart. Run: "
                 "systemctl --user restart idle-shutdown")


def fmt(secs):
    secs = int(round(secs))
    return f"{secs // 60} min {secs % 60} s" if secs >= 60 else f"{secs} s"


def warning_time(warn, limit):
    """At most half the limit, so there is always a time without a warning to go back to."""
    return max(0.0, min(warn, limit / 2))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--dry-run", action="store_true",
                    help="log what would happen instead of powering off")
    ap.add_argument("--idle-seconds", type=float, help="override idle_minutes (testing)")
    ap.add_argument("--warn-seconds", type=float, help="override warn_seconds")
    ap.add_argument("--lock-minutes", type=minutes_or_off, metavar="MINUTES",
                    help="save how long the locked screen may be idle, and apply it now; "
                         "'off' = same as unlocked")
    ap.add_argument("--lid-minutes", type=minutes_or_off, metavar="MINUTES",
                    help="save how long the lid may stay closed, and apply it now; "
                         "'off' = leave the lid to the system")
    ap.add_argument("--lid-seconds", type=float, help="override lid_minutes (testing)")
    ap.add_argument("--lock-seconds", type=float, help="override lock_idle_minutes (testing)")
    ap.add_argument("--status", action="store_true",
                    help="print current idle time / inhibitor state and exit")
    args = ap.parse_args()

    if args.lock_minutes is not None or args.lid_minutes is not None:
        if args.lock_minutes is not None:
            set_lock_minutes(args.config, args.lock_minutes)
        if args.lid_minutes is not None:
            set_lid_minutes(args.config, args.lid_minutes)
        apply_settings()
        return

    cfg = load_config(args.config)
    if args.idle_seconds is not None:
        cfg["idle"] = args.idle_seconds
    if args.warn_seconds is not None:
        cfg["warn"] = args.warn_seconds
    if args.dry_run:
        cfg["dry_run"] = True
    if args.lock_seconds is not None:
        cfg["lock_idle"] = args.lock_seconds
    if args.lid_seconds is not None:
        cfg["lid"] = args.lid_seconds
    action = cfg["action"]

    if args.status:
        idle = idle_seconds()
        # Wayland only reports idling as it happens, so a new connection has no past.
        shown = "watched by the service" if wayland else fmt(idle) if idle is not None else "unknown"
        lock = cfg["lock_idle"]
        locked = {True: "yes", False: "no", None: "unknown"}[screen_locked()]
        service = run(["systemctl", "--user", "show", "-p", "ActiveState", "--value", "idle-shutdown"])
        print(f"service     : {service or 'unknown'}")
        print(f"idle time   : {shown}")
        print(f"limit       : {fmt(cfg['idle'])} (warning {fmt(warning_time(cfg['warn'], cfg['idle']))} before)")
        shown = "same limit" if lock is None else f"{fmt(lock)}, warning {fmt(warning_time(cfg['warn'], lock))} before"
        print(f"lock screen : {shown} (locked now: {locked})")
        closed, docked = lid_state()
        shown = {True: "closed", False: "open", None: "unknown"}[closed]
        print(f"lid         : {'left to the system' if cfg['lid'] is None else action + ' after ' + fmt(cfg['lid']) + ' closed'} "
              f"(now: {shown}{', external monitor or dock' if docked else ''})")
        print(f"inhibited   : {idle_inhibited() or 'no'}")
        print(f"can {action:<8}: {can_do(action)}")
        return

    allowed = can_do(action)
    log(f"started: {action} after {fmt(cfg['idle'])} idle "
        f"({fmt(cfg['lock_idle']) if cfg['lock_idle'] is not None else 'same'} when locked), warning {fmt(cfg['warn'])} "
        f"before (at most half the limit); respect_inhibitors={cfg['respect_inhibitors']}; dry_run={cfg['dry_run']}; "
        f"logind says can {action} = {allowed}")
    if allowed == "challenge":
        log(f"WARNING: {action} needs a password here (another user logged in?); "
            "it will fail unattended.")

    if cfg["lid"] is not None:
        log(f"lid closed for {fmt(cfg['lid'])}: {action}, unless an external monitor or dock is connected")
        threading.Thread(target=watch_lid, args=(action, cfg["lid"], cfg["dry_run"]), daemon=True).start()

    nid = 0          # id of the warning notification currently on screen
    warned_at = None # monotonic time the current warning first appeared
    fired = False    # action already attempted for this idle period
    last_inhibit = None
    fail_logged = False
    locked_since = None  # monotonic time the screen was first seen locked
    lock_unknown_logged = False
    lid_until = None  # monotonic time the last lid countdown was seen running

    while True:
        if lid_countdown.is_set():  # the lid has its own time; don't act before it is up
            if nid:
                close_notification(nid)
                nid = 0
            warned_at = None
            fired = False
            lid_until = time.monotonic()
            time.sleep(1)
            continue
        idle = idle_seconds()
        if idle is None:
            if not fail_logged:
                log("cannot read idle time (no GNOME, ext-idle-notify or xprintidle?); retrying")
                fail_logged = True
            time.sleep(10)  # right after login the desktop may be too busy to answer
            continue
        fail_logged = False
        if lid_until is not None:  # opening the lid starts the idle time again
            idle = min(idle, time.monotonic() - lid_until)

        limit = cfg["idle"]
        longest_sleep = 60.0
        if cfg["lock_idle"] is not None:
            longest_sleep = 5.0  # notice soon that the screen was locked or unlocked
            locked = screen_locked()
            if locked is None and not lock_unknown_logged:
                log("cannot tell whether the screen is locked; using the normal limit")
                lock_unknown_logged = True
            if locked:
                if locked_since is None:
                    locked_since = time.monotonic()
                    log(f"screen locked: limit is now {fmt(cfg['lock_idle'])}")
                limit = cfg["lock_idle"]
                # Count from locking, so an automatic lock doesn't use up the time.
                idle = min(idle, time.monotonic() - locked_since)
            elif locked_since is not None:
                locked_since = None
                log(f"screen unlocked: limit is now {fmt(limit)}")
        warn = warning_time(cfg["warn"], limit)
        warn_at = limit - warn

        # Activity since the last check: reset everything.
        if idle < warn_at:
            if nid:
                close_notification(nid)
                nid = 0
                log("activity detected - shutdown cancelled")
            warned_at = None
            fired = False
            time.sleep(min(max(warn_at - idle, 1.0), longest_sleep))
            continue

        if fired:  # already tried; wait for the user to come back
            time.sleep(5)
            continue

        reason = idle_inhibited() if cfg["respect_inhibitors"] else None
        if reason != last_inhibit:
            log(f"idle is inhibited: {reason}" if reason else "idle no longer inhibited")
            last_inhibit = reason
        if reason:
            if nid:
                close_notification(nid)
                nid = 0
            warned_at = None
            time.sleep(30)
            continue

        # Always show the full warning first, even if the limit was already passed
        # (e.g. a video just ended, or the service was restarted while idle).
        now = time.monotonic()
        if warned_at is None:
            warned_at = now
        remaining = max(limit - idle, warn - (now - warned_at))
        if remaining > 0:
            verb = {"poweroff": "shut down", "suspend": "suspend",
                    "hibernate": "hibernate"}[action]
            nid = notify(f"Computer will {verb} soon",
                         f"No activity for {fmt(idle)}. It will {verb} in about "
                         f"{fmt(remaining)}.\nMove the mouse or press a key to cancel.",
                         nid)
            time.sleep(min(max(remaining, 0.5), 5.0))
            continue

        # Limit reached and nobody is around.
        fired = True
        if cfg["dry_run"]:
            log(f"DRY RUN: idle {fmt(idle)} - would {action} now")
            nid = notify("Idle Shutdown (dry run)", f"Would {action} now.", nid)
            continue
        log(f"idle {fmt(idle)} - running {action}")
        if not do_action(action):
            log(f"ERROR: logind refused to {action} (logind says: {can_do(action)})")
            nid = notify("Idle Shutdown failed", f"Could not {action} the computer.", nid)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
