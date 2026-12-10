# Idle Shutdown

Turns the computer off when nobody has used it for **10 minutes**.

- Shows a **warning notification 1 minute before** shutting down. Move the mouse or press a key to cancel.
- **Doesn't shut down while you're watching a video** (or anything else that asks the system to stay awake, such as a presentation or `systemd-inhibit --what=idle`).
- Works on GNOME (Wayland and X11). On other X11 desktops it needs `xprintidle`.
- Installs for your user only. No `sudo` and no extra packages are needed.

> ⚠️ A shutdown closes every app **without saving**. The warning notification is the
> only chance to stop it. Music players usually don't register an idle inhibitor, so
> **playing audio alone won't keep the computer on**. Videos in a browser normally do.

## Install

```bash
cd idle-shutdown
./install.sh
```

It starts right away, and again every time you log in.

## Settings

Edit `~/.config/idle-shutdown/config.ini`, then run `systemctl --user restart idle-shutdown`.

| Setting              | Default    | Meaning                                                      |
|----------------------|------------|--------------------------------------------------------------|
| `idle_minutes`       | `10`       | Minutes with no keyboard or mouse input before acting         |
| `warn_seconds`       | `60`       | How long the warning is shown before acting                  |
| `respect_inhibitors` | `true`     | Skip while an app blocks idle (video and so on)               |
| `action`             | `poweroff` | `poweroff`, `suspend` or `hibernate`                          |
| `dry_run`            | `false`    | Only log and notify, never actually act                      |

## Everyday commands

```bash
idle-shutdown --status                     # current idle time, and whether anything is blocking
journalctl --user -u idle-shutdown -f      # live log
systemctl --user stop idle-shutdown        # pause until the next login
systemctl --user start idle-shutdown       # resume
```

Try it safely without waiting 10 minutes:

```bash
python3 src/idle_shutdown.py --dry-run --idle-seconds 30 --warn-seconds 10
```

Then leave the mouse and keyboard alone for 30 seconds.

## Uninstall

```bash
./uninstall.sh          # keep settings
./uninstall.sh --purge  # delete settings too
```

## How it works

A systemd **user** service (`idle-shutdown.service`) runs inside your graphical session.
It reads the idle time from GNOME's `org.gnome.Mutter.IdleMonitor`, and uses `xprintidle` on
other X11 desktops. Before acting, it checks for idle inhibitors in both GNOME's session
manager and logind. It then calls logind's `PowerOff` with `interactive=false`, so it never
gets stuck on a password prompt.

If another user is logged in at the same time, logind may need a password to power off.
The service then logs an error and shows a notification instead of shutting down.
