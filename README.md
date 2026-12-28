# ROG Control

ROG Control is a Linux control panel for ASUS ROG laptops and an Armoury Crate alternative. It manages fans, CPU settings, NVIDIA GPU controls, battery charging, keyboard lighting, and performance profiles through a Qt desktop app, tray icon, and background services.

> **Tested only on an ASUS ROG Strix G16 (G614PR) on Arch/CachyOS with GNOME on Wayland.** Installation paths for CachyOS and Bazzite are documented below, but hardware behavior has not been verified on other ROG models or on Bazzite.
>
> **NVIDIA GPU only.** GPU controls go through `nvidia-smi`/`nvidia-settings`, so Intel and AMD GPUs are not supported. CPU support depends on the vendor: on AMD, power limits and the Curve Optimizer go through `ryzenadj`; on Intel, PL1/PL2, turbo boost, the energy preference and the clock ceiling and floor work where the model's firmware exposes them (no undervolt, no temperature target — neither has an Intel equivalent). A CPU with none of those firmware nodes gets a notice on the CPU page instead of a control that would only fail.

![Overview page](docs/screenshots/overview.png)

| | |
|---|---|
| ![CPU page](docs/screenshots/cpu.png) | ![GPU page](docs/screenshots/gpu.png) |
| ![Fans page](docs/screenshots/fans.png) | ![Keyboard lighting](docs/screenshots/v1.0.2.0/keyboard-lighting.png) |
| ![Keyboard power states and key bindings](docs/screenshots/v1.0.2.0/keyboard-bindings.png) | ![System page](docs/screenshots/system.png) |

## Table of contents

- [Features](#features)
- [What you need](#what-you-need)
- [Installing](#installing)
- [Keyboard shortcuts](#keyboard-shortcuts)
- [Sample config](#sample-config)
- [Updating](#updating)
- [Uninstalling](#uninstalling)
- [Warnings](#warnings)
- [Hardware support and contributions](#hardware-support-and-contributions)
- [Credits](#credits)
- [License](#license)

## 🚀 Features

Every feature below is followed by what it needs to work. If a dependency is missing, the app disables that control rather than failing silently — the installer's final summary and each control's tooltip say exactly why.

### 🗂️ Profiles
Four to start with — Quiet, Balanced Power, Balanced Performance, Performance — and you can add your own. A profile holds everything at once: CPU power limits, undervolt, turbo on/off, a maximum clock, an energy preference, GPU limits, and a fan curve for each of the three fans. Switching profile applies all of it and moves the OS power mode to match. The active app profile stays in control: the background enforcer checks for an OS power-mode mismatch every two seconds and restores the app’s mode without switching profiles.

PPD is optional. When it is unavailable, stock profile switches use the kernel's
ACPI `platform_profile` directly, validating supported choices and reading back
the result. Quiet uses `quiet`, or `low-power` if that is the supported choice.
The fallback selects an advertised dynamic governor (`powersave` on active
AMD/Intel P-State; `schedutil` or `ondemand` on recognized legacy drivers), then
the usual CPU apply keeps the profile's saved EPP, boost and limits. Unknown
CPU drivers are left alone. Unsupported firmware modes and failed writes are
reported, not treated as success. A reachable PPD that rejects a change is not
bypassed, avoiding competing writers; custom profiles without a stock-mode
mapping keep their existing behavior.

Per-App Profiles can select installed native apps and Flatpaks by name, choose
from running apps, or browse for an executable, script, or AppImage. Flatpaks
match their application ID; AppImages match their original file path, so their
temporary mount directories do not break profiles. Moving an AppImage requires
selecting its new location. Launchers that share a single executable may share
a profile; the running-app picker helps identify what is actually running.

Per-app overrides include keyboard brightness (0 turns it off), firmware
lighting effects, colors, animation speed, and Profile Color. The background
enforcer applies overrides while the app runs and restores global lighting on
exit. RGB overrides require a supported keyboard and a saved global lighting
mode that can be restored; Ambient cannot be overridden, and Ambient and
sensor-driven modes are not offered as per-app effects. Inherited settings
continue to follow the selected global profile.

Export writes everything — every profile, the charge limit, keyboard settings, auto-switch targets, fan RPM calibration — to one JSON file, doubling as a full backup. Import can restore from that backup or merge in a single older profile export.

*Requires: nothing extra — always available.*

Quick Access detects Gamescope at installation and app startup. When detected,
**Gamescope profile** lets you choose a profile for the Gamescope login session,
or **Don't auto-switch** (the default). On logout it restores the profile that
was selected before entry, even with the window closed. AC/battery switching
pauses during the session and resumes afterward. The saved desktop profile
survives an enforcer restart; if that profile was deleted, the current profile
is kept instead. Choosing **Don't auto-switch** during a session restores it
immediately.

Without Gamescope, the settings are hidden and **Recheck for Gamescope** remains
available. Session switching uses `gamescope-session.target` or
`gamescope-session.service`, as in the standalone `rogcontrol-gamescope-profile`
add-on; launching an individual game inside nested Gamescope is not a login
session. Uninstall the standalone add-on before enabling this built-in option
to avoid duplicate switching.

When the **ROG Control Decky plugin** is installed on the same Linux user
account, its Quick Access panel can select profiles and change the active
profile's CPU boost and clock ceiling in Gamescope. The System → Updates
section detects the plugin and downloads and installs it from a versioned
plugin package and SHA-256 sidecar attached to the latest GitHub release. If
those release assets are missing, Install reports that instead of opening a
browser. The plugin also checks that release for updates. Build a package locally with
`python3 scripts/package_decky.py`; attach the ZIP and `.sha256` files to a
release to enable the in-app install/update actions.

### 🌀 Fans
An eight-point curve per fan, dragged on a graph showing real RPM. "Calibrate fan RPM" measures how your own fans respond so the graph is accurate for your machine, not the developer's.

*Requires: nothing extra — reads/writes the embedded controller directly.*

### ⚡ CPU
STAPM, fast and slow power limits, temperature target, Curve Optimizer undervolt, turbo boost, and a maximum core clock.
On ASUS models exposing `throttle_thermal_policy`, the CPU page also saves a
firmware power mode per profile: Default, Overboost, Silent, or Follow OS power
mode. An explicit choice sets the matching OS power mode and restores custom
fan curves after the firmware change.

*CPU limits and undervolting require `ryzenadj` (AMD only), and on some kernels
the `ryzen_smu` module. Firmware power mode requires ASUS's
`throttle_thermal_policy` control.*

### 🎮 GPU

**NVIDIA display power saving:** “Allow lower display memory clocks” toggles
`NVreg_RegistryDwords="RmDisableDisplayGlitchPerfLimit=1"` (off writes `0`).
NVIDIA 615.71.09 or newer is required. This can reduce multi-monitor idle power,
but may cause brief display glitches. The setting is system-wide, not part of
a performance profile. It preserves other NVIDIA options, backs up the existing
configuration, rebuilds boot images, and requires a reboot. The page shows the
running driver state separately from the saved setting.

Supported rebuild paths are Limine (including configuration enrollment),
mkinitcpio presets, Debian/Ubuntu update-initramfs, and dracut. Atomic systems
and ambiguous/externally managed RegistryDwords overrides are refused with an
explanation. If rebuilding fails, the app restores the original configuration
and attempts to rebuild it; recovery errors are reported explicitly.

Core/memory clock offsets, a clock ceiling, NVIDIA Dynamic Boost, and temperature target. The GPU power-limit slider appears only when this GPU and driver accept a verified limit change; a reported min/max range alone is not enough. Clock ceiling, core offset, and memory offset are detected independently using temporary writes; unsupported controls stay hidden. Offset probes read back the changed value and restore the original. The clock-ceiling probe resets the lock afterward because NVIDIA does not provide a reliable readback of a pre-existing lock, so installing or opening the app may clear a clock lock set by another tool. The GPU tab can also offer an experimental per-profile **Voltage Boost** slider (0–100%): it is shown only when a live same-value write confirms that the active NVIDIA GPU and driver expose the required voltage-rail control. It defaults to 0% (stock); a non-zero interactive apply always asks for confirmation because it can raise heat/power use and cause instability. Quick Access also offers the NVIDIA PowerMizer mode per profile; it is shown only when the active GPU and driver advertise the attribute, and defaults to driver-controlled Auto. Live temperature and fan speed for both CPU and GPU are also shown.

Clock offsets prefer a privileged NVML backend, on both Wayland and X11, with verified `nvidia-settings` fallback where available. Each GPU/domain must pass a temporary write, readback and restoration check. The global NVML offset APIs preserve all-performance-level behavior; a P0-only API is not silently substituted. Both Cardwire and Supergfx use this backend, including background profile application. Blocked/offline GPUs defer writes; NVML retries do not require a graphical session. Slider ranges stay within the driver's range and the existing ±1000 MHz UI limits. Avoid concurrent clock management by other tools while probing or applying offsets.

*Requires: `nvidia-utils` (temperature and, where verified, power limit), NVIDIA's NVML library (preferred clock-offset backend), `nvidia-settings` (offset fallback and PowerMizer), and a compatible installed NVIDIA driver for Voltage Boost — NVIDIA only.*

Graphics access switching uses the backend selected during installation:

* **Supergfx** (`supergfxctl`) supports Integrated, Hybrid, and NVIDIA-only
  (AsusMuxDgpu) modes. Switching modes may require logging out or rebooting.
* **Cardwire** supports live Integrated, Hybrid, and Smart GPU-access policies
  on Wayland. Already-running applications can retain their existing GPU
  access until restarted. Direct NVIDIA controls are parked while Integrated
  or Smart blocks the card; returning to Hybrid redetects the card's real
  limits and supported controls. The background service also retries saved
  power and clock limits after access returns when the window is closed.

The installer asks which backend to use on Wayland. Outside Wayland it selects
Supergfx automatically. External-monitor routing still depends on the laptop's
physical display wiring, the compositor, and the selected backend; ROG Control
does not move display connectors between GPUs or override a mode refused by
the backend.

### Hardware support and contributions

If your device supports a hardware feature or setting that ROG Control does
not expose—or exposes incorrectly—please [report it](https://github.com/D0minatorX/rogcontrol/issues/new/choose)
or submit a pull request with a fix. The project cannot test every laptop, so
include your exact model, GPU, kernel and driver versions, logs, and the steps
that reproduce the difference. Pull requests should preserve the automatic
detection behavior and keep unsupported hardware unaffected.

Wide windows arrange controls into columns; smaller windows reflow vertically.
The settings, supported ranges, actions, and colour palette are unchanged.

### ⌨️ Keyboard
The G614-style keyboard illustration reacts to brightness, colours, effects,
and speed. Sensor-driven colours and Ambient reuse the app's existing readings
and capture samples; the preview does not add hardware polling or request
screen capture. Individual keys are decorative, not per-key lighting controls.
Animation timing is illustrative. The lighting controls and key assignments
remain in their existing sub-tabs.

Brightness uses four direct choices: **Off**, **Low**, **Medium**, and **High**.
The colour dialog includes **Pick colour from screen**, using the desktop's
native eyedropper. Picked colours remain a draft until you press **Select**;
cancelling keeps the existing colour.

Brightness and ten lighting modes: Static, Breathing, Pulse, Colour Cycle, Rainbow, Gradient Static, GPU Temp Colour, CPU Temp Colour, Battery Level, and Ambient (follows what's on screen, via the desktop's screen-sharing portal).

On the **G614PR with the ASUS 19b6 controller**, **Lighting power states**
adds separate Keyboard and Lightbar controls for Boot, Sleep, Shutdown,
Awake on AC/USB-C, and Awake on Battery. Enable **Manage lighting power
states** to apply them; existing firmware settings are left untouched until
you opt in. These checkboxes show saved preferences, because the controller
does not provide verified power-state readback. Turning management off stops
applying the policy and leaves its last settings in place.

The Battery checkbox replaces that zone's Awake setting while unplugged.
The background service detects power changes within about five seconds,
even with the window closed and automatic profile switching disabled.
Saved hardware settings are applied at boot before login, and failed writes are retried.
Power-state controls allow lighting; they do not raise zero brightness or
replace the selected effect. Avoid enabling lighting management in both
ROG Control and G-Helper at the same time, since they control the same device.

Power-zone support is intentionally limited to this identified controller
and model; other ASUS models need their own verified zone/protocol mapping.

*Requires: `rogauracore`. Modes your hardware can't perform are not offered.*

### 🔋 Battery
A charge limit, and automatic profile switching on plug/unplug — runs in the background so it works whether or not the window is open.

**Charge to 100% once** temporarily overrides your usual limit for a trip.
The Battery page shows whether the override is confirmed or still pending,
and lets you cancel it. Your usual limit returns after a full charge or after
unplugging once external power has been detected. The request survives app
and service restarts; a failed restore is retried in the background.

*Requires: nothing extra — always available.*

### Daily automation

- **Keyboard → Backlight inactivity timeout:** choose separate timeouts in
  seconds for external power and battery. Zero disables a timeout (the
  default). Keyboard or pointer activity restores the previous brightness.
  Supports GNOME on Wayland/X11, KDE on X11, and KDE Wayland through
  `ext-idle-notify` (detected from the compositor, with no extra package).
  Protocol version 2 tracks input inactivity even during video playback;
  version 1 respects idle inhibitors, so playback may keep the keys lit.
  Other Wayland compositors exposing the same protocol can also work.
  Missing protocols or unusual multi-seat sessions leave the light unchanged.
- **Quick Access → Display:** use the dropdown beside **Automatic refresh
  switching** to choose the internal-panel rate for battery power (for example,
  60 Hz). Enable the toggle to apply it on battery. Reconnecting AC or USB-C
  restores the rate used before the battery change, keeping the current
  resolution. Disabling the toggle also restores that rate. The saved restore
  state survives a background-service restart. Requires GNOME's `gdctl` or
  KDE Plasma's `kscreen-doctor` in a graphical user session. Mirrored panels
  are skipped; external monitor modes and layout are preserved. The installer
  checks supported rates on fresh installs and updates. **Desktop availability**
  is hidden when working and appears with a retry button if a check fails.

Display sits directly below Performance and also contains panel overdrive
and AMD panel self-refresh on supported hardware. **Quick Access → Startup**,
below Gamescope, groups **Start on boot** and **Boot sound**. Start on boot
is on by default: saved-profile apply and background enforcement start at
OS boot, as soon as the user manager and hardware are available. The tray
starts after graphical login without opening the window. GPU settings that
need a display and desktop features wait for the graphical session. A login
hook restarts the enforcer to pick up the desktop environment. This
uses `loginctl enable-linger` for your account; services still run as you.
Your home directory must be available at boot (a home unlocked only at login
cannot provide the installed app or settings before login). Turn the switch
off to disable ROG Control's automatic startup without interrupting the
current session. Updates preserve your choice. Lingering remains enabled
when this switch is off or the app is uninstalled, since other user services
may depend on it; `loginctl disable-linger` can undo it if no longer needed.

Both automatic features default to off and run in the existing user enforcer
service with the window closed. Display and charging changes are checked
about every five seconds; keyboard inactivity about once a second. Unsupported
desktop interfaces are explained in the app. Hardware behavior still depends
on the model, firmware, and compositor.

### ⚙️ System

Under **Services**, the graphics-daemon button shows **Disable** when the
selected Supergfx/Cardwire service is running and **Enable** when it is stopped.
Disable stops it, disables boot startup, and masks automatic activation; Enable
unmasks it and starts it with boot startup enabled. GPU mode switching is
unavailable while the daemon is disabled. Missing or unknown service states
leave the button unavailable, and failed operations are reported.

Shows whether `asusd` (asusctl's daemon) is installed and running, since it drives the same hardware and the two will fight over fans and lighting if both run. Buttons to stop/disable it and put it back — no uninstall button, since removing a package is shown to you as the exact command to run yourself.

A switch for the boot chime, remembered so a boot-apply service can restore it after a BIOS update resets the firmware.

*Requires: nothing extra — always available. The asusd conflict check needs asusctl to be present to say anything.*

### ✨ Also
- Slider values can be typed directly: Enter or leaving the field accepts the number, Escape cancels typing. Existing ranges, increments, and Apply behavior still apply.
- Overview offers List and compact Dashboard views; the selector remembers your choice, with List retained by default.
- System settings are organized into General, Services, Updates, and Diagnostics sections.
- CPU, GPU, and fan edits show a pending-change count, highlighted controls, and Discard/Apply actions. CPU/GPU edits are discarded when leaving the page, with an explicit warning; Quick Access shows the same warning for staged CPU changes.
- Bundled interface icons that stay consistent when the desktop icon pack changes
- System, Light, and Dark appearance under **System → Appearance**, saved between launches
- Live RAM and VRAM use on the overview page
- A Qt tray icon that shows and switches the active profile (requires a desktop tray host). On GNOME with Status Tray, the existing menu uses a native glass profile grid with system colours, profile symbols, and open/quit buttons. Its click preferences stay unchanged. Log out and back in after first installing this layout so GNOME loads the updated menu renderer.
- Optional ASUS button assignments and software Fn Lock, plus commands for custom desktop shortcuts (see [Keyboard shortcuts](#keyboard-shortcuts))
- Desktop notifications for background events (needs `libnotify`)
- Profiles and app preferences live in `~/.config/rogcontrol.json`; system-wide NVIDIA boot options live in `/etc/modprobe.d/`.

## 📋 What you need

ROG Control uses Python and Qt Quick (PySide6/QML); it is designed for Linux desktops, including GNOME and KDE Plasma.

The desktop and tray use **Python + PySide6 / Qt Quick (QML)**. They do not
require GTK, libadwaita, HTML, or a browser engine. PyGObject remains for
Gio/GLib desktop integrations such as screen capture and power management.

**Required**, checked by the installer with the system `python3`:

```sh
# Arch / CachyOS
sudo pacman -S pyside6 qt6-declarative qt6-svg qt6-wayland python-gobject
# Fedora (traditional)
sudo dnf install python3-pyside6 qt6-qtdeclarative qt6-qtsvg qt6-qtwayland python3-gobject
```

On Debian/Ubuntu, run `./install.sh` to install the distribution's modular
PySide6 bindings and Qt 6 QML Controls, Layouts, Templates, Window, Models,
WorkerScript, SVG and Wayland runtime packages. Older releases without these
packages need a newer supported distribution release; the installer does not
modify system Python using pip. Package references: [Arch PySide6](https://archlinux.org/packages/extra/x86_64/pyside6/),
[Fedora PySide6](https://packages.fedoraproject.org/pkgs/python-pyside6/python3-pyside6/),
[Debian Qt Quick bindings](https://packages.debian.org/stable/python/python3-pyside6.qtquick).

For a fixture-only preview from the repository (no hardware or saved settings):

```sh
python3 -m rogcontrol --demo
```

For live read-only CPU/GPU readings with simulated controls:

```bash
python3 -m rogcontrol --demo --live-readings
```

To diagnose the installed Qt/QML dependencies without accessing hardware:

```sh
python3 -m rogcontrol.qt.runtime
```

**On Bazzite or any other atomic/ostree Fedora system, don't run that Fedora line by hand** — the host must use `rpm-ostree`, even if a `dnf` command is available for containers. Just run `./install.sh`; it detects the atomic system, tells you which packages will be layered, and uses `rpm-ostree` itself (see the Bazzite section below).

**Optional**, each only costing the feature that needs it — the installer detects what's missing and offers to install it:

| Package | Enables |
|---|---|
| `ryzenadj` | CPU power limits and undervolt (AMD only) |
| `nvidia-utils` | GPU temperature and power limit when the driver accepts verified writes |
| `nvidia-settings` | GPU clock offsets and PowerMizer (when supported by the active GPU) |
| NVIDIA driver `libnvidia-api.so` | Experimental Voltage Boost, only when the active GPU/driver passes the live same-value write probe |
| `supergfxctl` | Integrated, Hybrid, and NVIDIA-only graphics modes |
| [`cardwire`](https://github.com/OpenGamingCollective/cardwire) | Live Integrated, Hybrid, and Smart GPU-access modes on Wayland |
| `rogauracore` | Keyboard colours and lighting modes |
| `libnotify` | Desktop notifications |

## 📦 Installing

Version 1.0.4.0 fixes fan curve apply failing (Invalid argument) when a curve
dips; curves are now kept non-decreasing; hides the transient "curve mismatch"
warning during profile switches.

Version 1.0.3.9 fixes the undervolt crash-loop safety, makes keyboard input
access opt-in, and verifies update and package checksums (with Decky plugin
0.1.8).

Version 1.0.3.8 restores the native tray panel after Status Tray updates.

Version 1.0.3.7 lets the desktop launcher use the selected icon theme, with
the bundled ROG Control icon as its fallback.

Version 1.0.3.6 adds a graphical setup window for installation and in-app
updates, with live dependency states, version and device information, password
prompts, installation logs, and retry handling. The terminal installer remains
available with `--cli`.

Version 1.0.3.5 replaces the GPU backend dropdown with two visible choices
in a compact card below Voltage, keeping the tuning controls at the top.

Version 1.0.3.4 adds a graphics backend selector in the GPU tab. The installer
ensures both supergfxctl and Cardwire are installed, defaults new installs to
supergfxctl, and preserves the selected backend on upgrades. CPU energy
preference help now explains every option, including dynamic.

Version 1.0.3.3 fixes the Decky plugin update check so it finds plugin releases
published separately (decky-vX.Y.Z). Version 1.0.3.2 added per-app tuning
profiles, per-app CPU power limits, tray updates, and enforcer fixes.

Version 1.0.3.1 refines the graphite backdrop, sidebar artwork, rounded window
corners, and profile hover and selection indicators.

Version 1.0.3.0 adds an angular ROG interface across all tabs, a continuous
graphite background, textured header artwork, and a redesigned profile bar.
It includes responsive wide layouts, a reactive ROG G614 keyboard lighting preview,
a four-zone LED strip, and unified notifications that dismiss after two seconds.
Existing settings and actions are preserved. Hardware profile services continue
to start at OS boot before login.

**For this 1.0.3.0 update, install manually from a terminal opened from your
desktop.** The older app's updater can terminate its own installer when the
tray service stops. The installer now refuses that unsafe path before changing
the system; the bundled updater isolates future update terminals from the tray.

For the 1.0.4.0 release archive, extract `Rog-Control-V1.0.4.0.zip`, then run:

```sh
cd rogcontrol
bash install.sh
```

The archive includes the Qt controllers, QML pages, JavaScript helpers, and
icons. To preview the extracted application before installing, run
`python3 -m rogcontrol --demo` from the directory containing the extracted `rogcontrol/` folder.

To install from a Git checkout:

```
cd ~
git clone https://github.com/D0minatorX/rogcontrol.git
cd rogcontrol/rogcontrol
./install.sh
```

The `cd ~` first matters: `git clone` puts the `rogcontrol` folder wherever your terminal currently is, and on some setups that's `~/Downloads` (a file manager's "Open Terminal Here", or a terminal that starts there by default) rather than your home folder — then `cd rogcontrol/rogcontrol` still works, it just leaves the clone sitting in Downloads instead of somewhere sensible.

If you used GitHub's green **Code → Download ZIP** button instead of `git clone`, the extracted folder is named `rogcontrol-main`, not `rogcontrol` — `cd rogcontrol/rogcontrol` will fail with "No such file or directory" in that case. Either extract and `cd` into that folder's own `rogcontrol` subfolder instead (e.g. `cd rogcontrol-main/rogcontrol`), or just use `git clone` as above.

One command on every supported distro. The installer reads `/etc/os-release`, so derivatives are handled by family rather than by name — CachyOS is treated as Arch, Bazzite as Fedora — and it detects your desktop (GNOME or KDE Plasma) to tell you whether the tray needs anything extra.

On Wayland, the installer asks whether to use Supergfx or Cardwire. Supergfx
requires `supergfxctl`; Cardwire requires Wayland, a kernel with BPF LSM
support, and `cardwire`. If Cardwire is not available from your distribution's
repositories, install it using its [distribution instructions](https://opengamingcollective.github.io/cardwire/getting-started/installation.html)
before choosing it, then enable `cardwired.service`. Outside Wayland, the
installer selects Supergfx automatically.

### On Bazzite and other atomic systems

Fedora Atomic images (Bazzite, Silverblue, Kinoite — GNOME and KDE Plasma spins alike) have a read-only `/usr`, so packages can't simply be installed the normal way. Even when `dnf` is present for container use, the host package path is `rpm-ostree`. The installer handles all of this itself:

- **PySide6/Qt Quick** (required) are listed clearly and automatically layered onto the system with `rpm-ostree`; then it tells you to reboot and run `./install.sh` once more — the second run finishes automatically.
- **Supergfx** (optional, GPU mode switching) is installed when selected; Fedora users may need the asus-linux repository.
- **Cardwire** (optional, live GPU access switching) is preinstalled on Bazzite. Fedora users can obtain it from Terra; Arch users can use the Open Gaming Collective repository or AUR. Debian/Ubuntu packages are published on Cardwire's releases page.
- **power-profiles-daemon** (optional, OS power-mode sync) is skipped automatically if Bazzite's `tuned-ppd` is already on the system — the two packages conflict (both provide the same service), and the app already talks to `tuned-ppd` just as well, so there's nothing to install or resolve yourself.

Everything else — the privileged helper, the sudoers rule, the background services, the suspend hook and your settings — installs onto the real system exactly as it does everywhere else. The one cost is the reboot(s) for whatever got layered, and layered packages can make future OS updates slower and occasionally break them.

### On CachyOS and other Arch systems

Nothing special: `./install.sh` follows the normal pacman path, and builds `ryzenadj` (AMD CPUs only) and `rogauracore` from the AUR. CachyOS's default Plasma desktop shows tray icons natively, so there's no extra step for the tray there.

### The tray icon on GNOME

GNOME Shell has no built-in support for tray icons and needs the **AppIndicator and KStatusNotifierItem Support** extension as a host for the Qt tray icon — without it the tray runs but shows nothing. The installer checks for it and tells you if it's missing. KDE Plasma needs nothing extra.

Do **not** run it as root. It asks for your password twice, and only for the two things that genuinely need it:

- installing the privileged helper to `/usr/local/bin/rogcontrol-helper`
- adding a sudoers rule so the app can call that one helper without a password prompt every time you move a slider

The rule grants exactly one binary to your user, and is validated with `visudo` before being put in place.

The installer will:

- check PySide6 and required QML modules, then install missing Qt runtime packages
- confirm the machine is an ASUS
- install missing optional dependencies, with your permission
- build `ryzenadj` (AMD CPUs only) and `rogauracore` from source if your distro has no package for them — Arch/CachyOS only, via an AUR helper; on Fedora and Debian/Ubuntu it only warns, since it carries no source build for those toolchains
- install the app to `~/.local/lib/rogcontrol` and a launcher on your PATH
- install the tray, the background services, the icon and the menu entry
- on a fresh install, write defaults and apply them; on an update, keep every setting and back the file up first
- on a non-AMD CPU, write a hardware report to your Downloads folder and print the path
- end by listing which features work on your machine and which don't, and why

After installing:

```
rogcontrol          # open the window
rogcontrol-tray      # the tray icon (starts at login when Start on boot is on)
```

The window is also in your applications menu as "ROG Control". Open the Fans page once and press **Calibrate fan RPM** — it takes about two minutes and makes the graphs true for your own hardware.

Full details, including binding the keyboard shortcuts, are in [1-HOW-TO-INSTALL.txt](rogcontrol/1-HOW-TO-INSTALL.txt).

## ⌨️ Keyboard shortcuts

**Built-in ASUS bindings and Fn Lock:** open **Keyboard → Key bindings and FN lock**.
Both features are disabled by default. Quit G-Helper and remove overlapping desktop
shortcuts before enabling them; passive button assignments do not suppress actions
performed by other applications or the firmware.

- Assign the ROG/M5, Fn+F4 (Aura), and Fn+F5/M4 (Performance) buttons to show/hide
  ROG Control, cycle profiles or lighting effects, adjust lighting brightness/speed,
  or take no ROG Control action.
- Enable **FN lock** for the ASUS `0b05:19b6` built-in keyboard, then choose
  media actions for F1–F12. **Super+F2** switches between normal F-keys and media
  actions. Ctrl/Alt/Shift/Super shortcuts keep their F-key behavior (except Super+F2).
  The physical Fn modifier remains controlled by the firmware.
- The enforcer handles input with the window closed, on X11 or Wayland. It pauses
  while logind reports a locked/inactive local graphical session and reconnects
  after resume. Release held keys before enabling Fn Lock. Input availability is checked before enabling the controls.

Run the updated installer to install `python-evdev` and update the background
service. Enabling key bindings or Fn Lock loads `uinput` and installs udev rules
(removed again when both are off) that grant the active local session access to the
ASUS WMI hotkeys, the supported `19b6` keyboard, and `/dev/uinput`. They do not add
users to the `input` group or make devices world-writable. Software Fn Lock needs
access to the full built-in keyboard stream to forward normal typing; ordinary
keys are never logged. The input backend is currently limited to these ASUS devices;
other keyboard models and arbitrary user-defined key combinations remain available
through desktop shortcuts below. GNOME was used for local validation; physical
KDE key presses still need verification.

The implementation was informed by [G-Helper Linux's ASUS event handling](https://github.com/utajum/g-helper-linux/blob/4165a2ae96194dc1871c73c7b212b6f0e7468092/src/Platform/Linux/Asus/LinuxAsusWmi.cs)
and its separate software Fn Lock design, with independently implemented Python
input handling. The decoder follows the [Linux input event protocol](https://www.kernel.org/doc/html/latest/input/event-codes.html).

For custom desktop shortcuts, the installer does not bind these commands for you — a hotkey is a personal choice, and every desktop binds them differently. These scripts are installed to `~/.local/bin`, ready to bind to any key you like:

| Command | Does |
|---|---|
| `rogcontrol-cycle-profile.py` | Next profile |
| `rogcontrol-cycle-kbdlight.py` | Next keyboard lighting mode |
| `rogcontrol-adjust-kbdbrightness.py up\|down` | Keyboard backlight brightness |
| `rogcontrol-adjust-kbdspeed.py up\|down` | Current lighting effect's speed |
| `rogcontrol --show` | Bring the window up |
| `rogcontrol --hide` | Put it away without quitting |
| `rogcontrol --toggle` | Show/hide depending on current state |

The same shortcut behavior is also available through a single command:

Profile shortcuts report the requested target immediately. A shared background
worker applies profiles one at a time; additional presses advance the pending
target, so rapid presses are counted without applying every intermediate profile.
Pending hardware-button requests are cancelled if their feature is disabled,
the desktop locks, or another source changes the profile. A cancelled request
does not change the saved active profile. An apply already in progress completes
before the next accepted target starts.

CPU boost, EPP and clock controls skip writes only after fresh matching readback;
GPU power limits also check their effective value. Dynamic Boost and temperature
targets share one helper call. ASUS firmware values and fan curves may be cached
by the driver, so their recovery writes remain enabled. Visible fan drift is
repaired per channel, with the existing five-minute firmware safety refresh.
Fan writes share a nominal 0.5-second gap; historical cached readback checks are
not a physical fan-response guarantee. Run the updated installer to update both
the application and its privileged helper.

```sh
rogcontrol profile next
rogcontrol keyboard next
rogcontrol keyboard brightness up
rogcontrol keyboard speed down
rogcontrol report
```

The existing script names remain supported for desktop key bindings.

The brightness and speed scripts take one argument, so each needs its own binding for `up` and one for `down` — four bindings, not two. The speed one only does anything on Breathing, Pulse, Color Cycle or Rainbow; on any other mode it's a no-op, since those are a fixed picture with no animation to speed up.

`--show`/`--hide` are two ends of one thing, not a toggle: `--show` always brings the window up, `--hide` always puts it away without quitting — the window stays alive, invisible, so the next `--show` is instant. `--toggle` is what the tray's own "Show window" item uses if you'd rather have one key do either.

**On GNOME:** Settings → Keyboard → View and Customize Shortcuts → Custom Shortcuts → **+**. Point the command at the full path, e.g. `/home/YOUR_USERNAME/.local/bin/rogcontrol-cycle-profile.py` (GNOME needs the full path, not `~`). For `--show`/`--hide`/`--toggle`, the command is just `rogcontrol --show` — it's already on your PATH.

**On KDE Plasma:** System Settings → Keyboard → Shortcuts → **Add Command**. Same commands, same need for a full path rather than `~`. Plasma calls the entry a "Command/URL" shortcut; the trigger key is set on the same page once the command is in.

Every one of these notifies when it fails, and says what went wrong — a missing helper, a controller that did not answer, a mode with nothing to read a colour from. The same failure is also written to `~/.local/share/rogcontrol/rogcontrol.log`, which is where to look if the notification has already gone.

These bindings live in your desktop's own settings (GNOME stores them under dconf), not in the app — uninstalling or wiping `~/.config/rogcontrol.json` doesn't remove them, and a fresh install doesn't restore them either. Re-add them once after any clean install.

## 🧪 Sample config

[rogcontrol.sample.json](rogcontrol.sample.json) is the developer's own working config from a G614PR — five profiles (Quiet, Balanced Power, Balanced Performance, Performance, and a stress-test "Test" profile) with tuned CPU/GPU limits and fan curves.

To try it: open the header menu → **Import**, and pick this file. It has no profiles named the same as the stock ones colliding, they come in as "Name (2)" — your existing profiles, keyboard settings, charge limit and fan calibration are untouched, since Import only merges in the profiles a plain file like this contains. **Still run Calibrate fan RPM on the Fans page** before trusting any of these curves — the RPM numbers on the graph are for the developer's fans, not yours; the shape carries over, the numbers don't. The "Test" profile pushes power limits well past what most chips sustain; treat it as a curiosity, not something to select and forget.

## 🔄 Updating

In the app, open **System → Check for updates → Check**, then choose **Update**.
The app downloads the release and opens an independent **ROG Control Setup** window.
It shows the target and installed versions, detected hardware, and each dependency’s
actual status. Existing packages receive a green check; package-manager output
identifies downloading, building, or installing. Password and optional component
choices appear in the setup window. When setup opens for an in-app update, it
closes ROG Control, waits for it to exit, and starts the installation. After success
it reopens the updated app. Setup closes automatically only when there are no
warnings, errors, or required reboots; otherwise it stays open for review. Profiles,
settings, and calibration are kept.

Run `./install.sh` from the newer version. On a graphical desktop it opens the same
setup window with its own title bar and window controls. Setup detaches once its
window is ready, allowing a dedicated installer terminal to exit. An existing
single-tab Ptyxis terminal also closes automatically after the installer returns
to its idle shell, using the terminal's normal close action. No `exec` command is
needed. Windows with other tabs or background jobs, unsupported terminals, or
unavailable desktop accessibility are left open. Setup never kills a shell or
terminal process to force closure.
If the window cannot start, installation continues
in the terminal. If Qt is missing, the terminal first bootstraps the required runtime;
atomic systems may require a reboot before the window is available. Use
`./install.sh --cli` for the terminal installer, which is also used without a
graphical session. It detects the existing install and keeps your profiles, fan curves, calibration and keyboard settings — your settings file is backed up with a date stamp first.

## 🗑️ Uninstalling

```
~/.local/bin/rogcontrol-uninstall.sh
```

Removes the app, the helper, the sudoers rule and the background services. Leaves your settings file (`~/.config/rogcontrol.json`) alone unless you ask it to go too.

## ⚠️ Warnings

- **The Curve Optimizer undervolt can freeze your machine.** Too negative locks the system solid under load — this happened on the development laptop at −20. Move two or three counts at a time and test before going further.
- **Import replaces everything.** Importing a full backup is a restore, not a merge — it asks to confirm, and there is no undo. A single-profile export is safe to import at any time; it merges in without touching anything else.
- **Removing asusd is your call, not the app's.** The System page shows the exact removal command for your distro rather than running it, because uninstalling a package is a transaction you should see and confirm yourself.
- **This has been verified on one laptop.** The ROG Strix G16 (G614PR) is the only machine this has been tested against. Other ASUS ROG models use different embedded-controller firmware; behaviour — especially the fan curve and CPU/GPU limit ranges — is not guaranteed elsewhere.

## ❤️ Credits

This app talks to hardware through tools built and maintained by other people. None of them are bundled here — the installer detects and installs them, or builds them from source, but the projects and their licenses are their own:

- **[asusctl](https://gitlab.com/asus-linux/asusctl)** (asus-linux) — the reference for how this hardware talks to Linux, and the daemon this app coexists with (or replaces) on your system.
- **[ryzenadj](https://github.com/FlyGoat/RyzenAdj)** (FlyGoat) — CPU power limit and undervolt access on AMD Ryzen.
- **[rogauracore](https://github.com/aaaaaomg/rogauracore)** — keyboard RGB colour and lighting modes.
- **[supergfxctl](https://gitlab.com/asus-linux/supergfxctl)** (asus-linux) — Integrated, Hybrid, and NVIDIA-only graphics modes.
- **[Cardwire](https://github.com/OpenGamingCollective/cardwire)** (Open Gaming Collective) — live GPU access policy switching through eBPF on Wayland.
- **[Qt for Python](https://doc.qt.io/qtforpython-6/)** — PySide6, Qt Quick/QML, and the native system tray.

Special thanks to the **[G-Helper](https://github.com/seerge/g-helper)** developer — G-Helper is what a Windows-side ASUS control panel should look like, and it's the direct inspiration for what this app tries to be on Linux. The bug report template also borrows its structure from G-Helper's own — thanks for that too.

## 📄 License

[GPL-3.0](LICENSE). See the [LICENSE](LICENSE) file for the full text.
