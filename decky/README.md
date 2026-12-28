# ROG Control Decky plugin

This plugin exposes saved ROG Control profiles, the active profile's CPU
Turbo Boost setting, CPU and GPU clock ceilings, and live hardware readings
in Decky Quick Access while using Gamescope. Version 0.1.8 respects the desktop app's
safety trip, shares its hardware lock, and no longer writes GPU clocks when
refreshing. Version 0.1.7 accompanies the
ROG Control session-check fix for Aura Glass/Joydesk Game Mode that keeps
GNOME logged in. Update the desktop app from the matching source as well:
older profile workers check only the primary login and reject requests when
the secondary Gamescope session is active. Locked, remote, and other users’
sessions remain blocked.

Version 0.1.5 hides the routine
“Updated … ago” line while retaining loading, stale, and error messages. Matching CPU
and GPU cards show usage, current clock, temperature, and power draw,
with a separate fan-speed row. Readings refresh
approximately once per second when the hardware responds in time; NVIDIA GPU
readings refresh about every 10 seconds to avoid querying the GPU more than needed.

CPU usage measures aggregate busy time across all cores over a short sampling
interval; CPU clock shows the highest current clock across cpufreq policies.
CPU power is package power, including SoC components where reported by the
hardware. GPU readings refer to the NVIDIA GPU. Sleeping GPUs are not queried;
unsupported sensors show **Unavailable**, and old readings are marked stale.
The sensor helper is bundled with the plugin and uses the existing ROG Control
hardware readers, so these readings do not require a newer desktop app.

ROG Control must be installed for the same Linux user as Decky, with the
Decky v0.1.2 or later CLI support included in the matching ROG Control source version.
Install the updated ROG Control app first; older app versions do not report
profile completion and cannot provide every plugin feature. The plugin
uses ROG Control's command line and saved profile configuration; CPU controls
are shown only when the kernel exposes them. The profile chooser submits a
profile request through ROG Control's background worker. CPU edits are saved
to the active profile after they have been applied successfully.

## Install from the ZIP

Install Decky Loader and ROG Control for your Linux user first. Extract the
plugin ZIP, open a terminal in the extracted `ROG-Control` folder, and run:

```sh
./install.sh
```

Run the installer as your normal user. It installs the plugin and asks for
sudo to install into Decky’s plugin folder and restart Decky Loader. You can also install or update the plugin from
ROG Control under System → Updates.

The **Check for plugin updates** section reads the latest release from
[ROG Control Releases](https://github.com/D0minatorX/rogcontrol/releases).
An update is installed only when that release includes the versioned
`ROG-Control-Decky-vX.Y.Z.zip` package and its `.sha256` sidecar. Reload Decky
after updating to activate the new backend and frontend. In-plugin install is
offered only when your user can write to Decky's plugins folder (normally it is
owned by root); otherwise use the desktop app’s System → Updates page or the
ZIP installer instead.

For maintainers, build an installable package with:

```sh
python3 scripts/package_decky.py
```

Attach both generated files to a ROG Control GitHub release:

- `ROG-Control-Decky-vX.Y.Z.zip`
- `ROG-Control-Decky-vX.Y.Z.zip.sha256`

The desktop app's System → Updates page checks the same release assets and
offers Install or Update. No plugin release is included until those assets are
published.
