#!/usr/bin/env python3
"""Idle Shutdown - power off the computer after it has been idle for a while.

Runs as a systemd *user* service inside the graphical session.  It reads the
idle time from GNOME (Mutter's IdleMonitor; xprintidle as a fallback on X11),
shows a warning notification shortly before the limit, and powers off through
logind once the limit is reached.  Nothing happens while an app is blocking
idle (a video playing, a presentation, `systemd-inhibit --what=idle ...`).
"""

import argparse
import configparser
import os
import re
import shutil
import subprocess
import sys
import time

DEFAULT_CONFIG = os.path.expanduser("~/.config/idle-shutdown/config.ini")

DEFAULTS = {
    "idle_minutes": "10",
    "warn_seconds": "60",
    "respect_inhibitors": "true",
    "action": "poweroff",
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

def idle_seconds():
    """Seconds since the last keyboard/mouse/touch input, or None if unknown."""
    out = gdbus("session", "org.gnome.Mutter.IdleMonitor",
                "/org/gnome/Mutter/IdleMonitor/Core",
                "org.gnome.Mutter.IdleMonitor.GetIdletime")
    if out:
        m = re.search(r"(\d+),\)", out)  # "(uint64 6115,)" -> milliseconds
        if m:
            return int(m.group(1)) / 1000.0
    if shutil.which("xprintidle"):  # X11 sessions outside GNOME
        out = run(["xprintidle"])
        if out and out.isdigit():
            return int(out) / 1000.0
    return None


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


# --------------------------------------------------------------------- main

def load_config(path):
    cp = configparser.ConfigParser()
    cp.read_dict({"idle-shutdown": DEFAULTS})
    cp.read(path)
    sec = cp["idle-shutdown"]
    action = sec.get("action").strip().lower()
    if action not in ACTIONS:
        sys.exit(f"config: action must be one of {', '.join(ACTIONS)}, got {action!r}")
    return {
        "idle": sec.getfloat("idle_minutes") * 60,
        "warn": sec.getfloat("warn_seconds"),
        "respect_inhibitors": sec.getboolean("respect_inhibitors"),
        "action": action,
        "dry_run": sec.getboolean("dry_run"),
    }


def fmt(secs):
    secs = int(round(secs))
    return f"{secs // 60} min {secs % 60} s" if secs >= 60 else f"{secs} s"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--dry-run", action="store_true",
                    help="log what would happen instead of powering off")
    ap.add_argument("--idle-seconds", type=float, help="override idle_minutes (testing)")
    ap.add_argument("--warn-seconds", type=float, help="override warn_seconds")
    ap.add_argument("--status", action="store_true",
                    help="print current idle time / inhibitor state and exit")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.idle_seconds is not None:
        cfg["idle"] = args.idle_seconds
    if args.warn_seconds is not None:
        cfg["warn"] = args.warn_seconds
    if args.dry_run:
        cfg["dry_run"] = True
    cfg["warn"] = max(0.0, min(cfg["warn"], cfg["idle"]))
    action = cfg["action"]

    if args.status:
        idle = idle_seconds()
        print(f"idle time   : {fmt(idle) if idle is not None else 'unknown'}")
        print(f"limit       : {fmt(cfg['idle'])} (warning {fmt(cfg['warn'])} before)")
        print(f"inhibited   : {idle_inhibited() or 'no'}")
        print(f"can {action:<8}: {can_do(action)}")
        return

    allowed = can_do(action)
    log(f"started: {action} after {fmt(cfg['idle'])} idle, warning {fmt(cfg['warn'])} "
        f"before; respect_inhibitors={cfg['respect_inhibitors']}; dry_run={cfg['dry_run']}; "
        f"logind says can {action} = {allowed}")
    if allowed == "challenge":
        log(f"WARNING: {action} needs a password here (another user logged in?); "
            "it will fail unattended.")

    nid = 0          # id of the warning notification currently on screen
    warned_at = None # monotonic time the current warning first appeared
    fired = False    # action already attempted for this idle period
    last_inhibit = None
    fail_logged = False

    while True:
        idle = idle_seconds()
        if idle is None:
            if not fail_logged:
                log("cannot read idle time (no GNOME/Mutter or xprintidle?); retrying")
                fail_logged = True
            time.sleep(30)
            continue
        fail_logged = False

        warn_at = cfg["idle"] - cfg["warn"]

        # Activity since the last check: reset everything.
        if idle < warn_at:
            if nid:
                close_notification(nid)
                nid = 0
                log("activity detected - shutdown cancelled")
            warned_at = None
            fired = False
            time.sleep(min(max(warn_at - idle, 1.0), 60.0))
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
        remaining = max(cfg["idle"] - idle, cfg["warn"] - (now - warned_at))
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
