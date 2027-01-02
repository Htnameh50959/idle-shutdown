# Idle Shutdown

Turns the computer off when nobody has used it for **10 minutes**.

- Shows a **warning notification 1 minute before** shutting down. Move the mouse or press a key to cancel.
- **Doesn't shut down while you're watching a video** (or anything else that asks the system to stay awake, such as a presentation or `systemd-inhibit --what=idle`).
- Can use a **different time on the lock screen**: `idle-shutdown --lock-minutes 5`.
- **Closing the laptop's lid** turns it off too, after 10 minutes. Change it with `idle-shutdown --lid-minutes 5` ([details](#closing-the-lid)).
- Works on GNOME (Wayland and X11) and GleamOS. On other X11 desktops it needs `xprintidle`.
- Installs for your user only. No `sudo` and no extra packages are needed.

> ⚠️ A shutdown closes every app **without saving**. When idle, the warning notification
> is the only chance to stop it; closing the lid gives no warning. Music players usually don't register an idle inhibitor, so
> **playing audio alone won't keep the computer on**. Videos in a browser normally do.

## Setup

| | Linux | Windows | Phone |
|---|---|---|---|
| Needs | systemd, Python 3, and GNOME or GleamOS (or another X11 desktop with `xprintidle`) | not available | not available |
| Download | [idle-shutdown-1.3.0.tar.gz](https://github.com/Htnameh50959/idle-shutdown/releases/download/linux-v1.3.0/idle-shutdown-1.3.0.tar.gz) | | |

### Linux

1. Download **[idle-shutdown-1.3.0.tar.gz](https://github.com/Htnameh50959/idle-shutdown/releases/download/linux-v1.3.0/idle-shutdown-1.3.0.tar.gz)**.
2. Open a terminal in the folder it's in and run, without `sudo`:

   ```bash
   tar xf idle-shutdown-1.3.0.tar.gz
   cd idle-shutdown-1.3.0
   ./install.sh
   ```
3. Optional: use a different time on the lock screen, here 5 minutes:

   ```bash
   ~/.local/bin/idle-shutdown --lock-minutes 5
   ```
4. Check it with `~/.local/bin/idle-shutdown --status`. The short form `idle-shutdown` usually
   works too, once you've logged out and back in.

The steps are the same on GNOME and GleamOS. You can delete the download folder afterwards.


* **Change the time or action:** see [Settings](#settings) and [Lock screen time](#lock-screen-time).
* **Update:** unpack the newer version and run its `./install.sh`. Your settings stay.
* **Remove:** `~/.local/share/idle-shutdown/uninstall.sh` (see [Uninstall](#uninstall))
* **GleamOS** needs version 1.1.0 or newer; 1.0.0 never shuts down there.
* Other Wayland desktops (KDE, Sway) should work if they offer `ext-idle-notify-v1`, but this is untested.

### Windows

There is no Windows version. Windows has its own setting for sleep: **Settings → System → Power**.

## Install from a clone

```bash
git clone https://github.com/Htnameh50959/idle-shutdown.git
cd idle-shutdown
./install.sh
```

It starts right away, and again every time you log in.

## Settings window

Open **Idle Shutdown** from your apps, or run `idle-shutdown-settings`. You can change every
setting there, pause the service until the next login, and see whether an app is keeping the
computer on. Changes apply when you press **Save**.

This needs version 1.3.0 or newer, GTK 4, and
libadwaita 1.4 or newer with their Python bindings (Ubuntu 24.04 has them). Without them
everything else still works, and the installer leaves the window out. Tested on GNOME 46, not yet on GleamOS.

## Lock screen time

Run this in a terminal to use a different time while the screen is locked:

```bash
idle-shutdown --lock-minutes 5     # turn off after 5 idle minutes on the lock screen
idle-shutdown --lock-minutes off   # back to the same time as when unlocked
```

It's saved and applied right away. The time counts from locking the screen, or from the last
key press or mouse movement after that. The lock screen may hide the warning notification.

## Closing the lid

The computer shuts down with the lid open or closed, each with its own time:

| Lid | Shuts down after | Warning | Change the time |
|---|---|---|---|
| Open | 10 minutes without keyboard or mouse input, also on the lock screen | 1 minute before | `idle_minutes` in the [settings](#settings) |
| Closed | 10 minutes closed | none | `idle-shutdown --lid-minutes 5` |

This needs version 1.2.0 or newer.

Open the lid before the time is up to cancel.
Change the time in a terminal, as often as you like; it's saved and applied right away:

```bash
idle-shutdown --lid-minutes 5     # turn off after 5 minutes with the lid closed
idle-shutdown --lid-minutes off   # leave the lid to the system (usually suspend)
```

- **The laptop stays on until then** instead of suspending, so give it air: not straight into a bag.
- Only the lid's time counts while it's closed; the idle time starts again when you open it.
- A playing video doesn't stop it, and you won't see a warning.
- With an external monitor or dock connected, closing the lid does nothing.
- **On GleamOS (and other desktops that handle the lid themselves, except GNOME) the Sleep button doesn't work**
  while this is on. GleamOS suspends the moment the lid closes, so sleep has to be blocked beforehand.
  `idle-shutdown --lid-minutes off` brings it back. While the battery is low, sleep is allowed
  again, so closing the lid suspends the laptop instead. The same goes for an `action` other than `poweroff`.
- It works while you're logged in. At the login screen the system's own setting applies.
- If the shutdown is refused (another user is logged in, for example), the laptop suspends instead.

## Settings

Use the [settings window](#settings-window), or edit `~/.config/idle-shutdown/config.ini` and run `systemctl --user restart idle-shutdown`.

| Setting              | Default    | Meaning                                                      |
|----------------------|------------|--------------------------------------------------------------|
| `idle_minutes`       | `10`       | Minutes with no keyboard or mouse input before acting         |
| `lock_idle_minutes`  | empty      | The same while the screen is locked; empty = `idle_minutes`  |
| `warn_seconds`       | `60`       | How long the warning is shown before acting; at most half the limit |
| `respect_inhibitors` | `true`     | Skip while an app blocks idle (video and so on)               |
| `action`             | `poweroff` | `poweroff`, `suspend` or `hibernate`                          |
| `lid_minutes`        | `10`       | Minutes the lid may stay closed before acting; `off` = leave it to the system |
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
~/.local/share/idle-shutdown/uninstall.sh          # keep settings
~/.local/share/idle-shutdown/uninstall.sh --purge  # delete settings too
```

The installer puts that file there, so you can delete the download folder. If it's missing
(installed with 1.0.0), run `./uninstall.sh` from the download folder, or download
[uninstall.sh](https://github.com/Htnameh50959/idle-shutdown/releases/download/linux-v1.3.0/uninstall.sh)
and run `bash uninstall.sh`.

## How it works

A systemd **user** service (`idle-shutdown.service`) runs inside your graphical session.
It reads the idle time from GNOME's `org.gnome.Mutter.IdleMonitor`, from the Wayland protocol
`ext-idle-notify-v1` on GleamOS, and from `xprintidle` on other X11 desktops. With
`ext-idle-notify-v1`, a playing video always counts as activity, even with
`respect_inhibitors = false`. Whether the screen is locked comes from logind's `LockedHint`.
GleamOS doesn't activate `graphical-session.target`, so an autostart entry starts the service there.

Before acting, it checks for idle inhibitors in both GNOME's session
manager and logind. It then calls logind's `PowerOff` with `interactive=false`, so it never
gets stuck on a password prompt.

For the lid, it holds a logind `handle-lid-switch` inhibitor, so the system doesn't suspend
at once, and a `sleep` inhibitor (on GNOME also a session one) while the lid is closed. Where the desktop
handles the lid itself, as on GleamOS, it holds the `sleep` one with the lid open too. It watches logind's `LidClosed`.

If another user is logged in at the same time, logind may need a password to power off.
The service then logs an error and shows a notification instead of shutting down.

## What's new

### 1.3.1

- Fixed on GleamOS: closing the lid suspended the laptop, so it never shut down. The Sleep button
  [no longer works there](#closing-the-lid) while the lid's time is on.

Tested on GleamOS 1.2.4 in a virtual machine with a simulated lid and built-in screen. Not yet tested on a real GleamOS laptop.

### 1.3.0

- A [settings window](#settings-window): open **Idle Shutdown** from your apps.

Tested on GNOME 46. Not yet tested on GleamOS.

### 1.2.0

- Turns the computer off when the lid stays closed for 10 minutes: `idle-shutdown --lid-minutes 5`
  changes the time, `off` leaves the lid to the system.

Tested on GleamOS 1.2.4 in a virtual machine with a simulated lid. Not yet tested with a real laptop
lid, on GNOME, or on other desktops such as KDE, which may suspend before the time is up.

### 1.1.0

- Works on GleamOS. 1.0.0 never shut down there and didn't start at login.
- A separate time for the lock screen: `idle-shutdown --lock-minutes 5`.
- The uninstaller stays on the computer, so the download folder can be deleted.
- The warning is shown for at most half the idle time, so short times work properly.

Tested on GleamOS 1.2.4 and GNOME 46. The lock screen time hasn't been tested on GNOME yet.

### 1.0.0

- First version, for GNOME, and X11 desktops with `xprintidle`.
