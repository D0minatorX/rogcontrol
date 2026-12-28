#!/usr/bin/env python3
"""
rogcontrol-enforcer.py
Continuously re-pushes the active profile (CPU limits, GPU power/clock
offsets) - to fight the BIOS/firmware periodically resetting things back to
its own defaults. Runs as a long-lived systemd --user service
(Restart=always).

The profile upkeep pass leaves charge limits and keyboard brightness alone.
Independent workers handle an explicitly requested one-time full charge and
opt-in keyboard inactivity/display refresh policies, including while closed.

FAN CURVES ARE THE EXCEPTION: they are only re-pushed when the curve data
actually changes, readback detects drift, an external power-mode change is
detected, or the slower firmware safety refresh is due. Each
fan channel needs a CHANNEL_GAP_S gap from the next (asus-wmi EC
limitation, see apply_full_profile), so re-pushing all 3 unconditionally
every cycle -- which is what this originally did -- could interrupt the
fans before they'd finished settling on the values just written.

POWER-PROFILES-DAEMON ENFORCEMENT: on this hardware, asus-wmi's
throttle_thermal_policy (which is what changing GNOME's Power Mode
actually does under the hood via power-profiles-daemon/platform_profile)
disables custom fan curves as a side effect every time it changes -- this
is documented, confirmed kernel driver behavior, not a bug in this app.
That means every GNOME power-mode change was silently wiping whatever
fan curve we'd set. Per your request, control is now one-way from this
app: our profile sets GNOME's power mode to match, and if power-profiles-
daemon's mode is ever changed by anything else (GNOME's own quick
settings, a hardware key, etc.), this enforcer forces it back to match
our active profile AND re-applies the fan curve, rather than
waiting for the next hardware upkeep pass.

AC/BATTERY AUTO-SWITCH: the config's ac_profile/battery_profile are acted
on here too. They used to be checked by the GTK3 window's own poll loop,
which meant unplugging the laptop with the app closed did nothing at all --
and the app is closed most of the time. It then moved into this service's
60s cycle, which fixed that but made every switch land up to a minute after
the plug moved -- long enough to read as "auto-switching does not work".
It now has its own udev watcher for the plug moving, plus the 60s cycle as
the fallback, plus a remembered power source that survives a restart. See
the section further down.

CHARGER-CONNECT FLASH: opt-in, and hung off the same transition the
auto-switch reads, so the keys blink an acknowledgement about 0.8s after the
plug moves and then go back to exactly the lighting they were on. It refuses
to run at all for the modes whose previous state cannot be reconstructed
from the config -- see kbdcolor.FLASH_UNRESTORABLE_MODES.
"""

from contextlib import nullcontext
import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

# The shared modules sit beside this script's package in the repo, and under
# ~/.local/lib once installed -- this script is installed into ~/.local/bin,
# where there is no package next to it. The repo is tried first so that
# running from a checkout tests the checkout rather than what is installed.
_HERE = os.path.dirname(os.path.abspath(__file__))
for _candidate in (os.path.dirname(_HERE), os.path.expanduser("~/.local/lib")):
    if os.path.isfile(os.path.join(_candidate, "rogcontrol", "__init__.py")):
        if _candidate not in sys.path:
            sys.path.insert(0, _candidate)
        break

from rogcontrol import app_profiles
from rogcontrol import config as config_mod  # noqa: E402
from rogcontrol import fancurve  # noqa: E402
from rogcontrol import hardware  # noqa: E402
from rogcontrol import kbdcolor  # noqa: E402
from rogcontrol import profiles as profiles_mod  # noqa: E402
from rogcontrol import gamescope  # noqa: E402
from rogcontrol import profile_requests  # noqa: E402
from rogcontrol import daily_automation, keyboard_idle, hotkeys  # noqa: E402

# The package's path, not a fourth spelling of the same string. Three files
# wrote it out by hand; a config that moved would have moved for the window
# and stayed put for this service.
CONFIG_PATH = config_mod.CONFIG_PATH
# Upkeep cadence. Only the CPU limits and the fan-curve safety
# re-check run on this interval now, so it can be far slower than
# the old 15s without losing anything.
INTERVAL_SECONDS = 60
_cycle_wakeup = threading.Event()
_automation_stop = threading.Event()
_automation_threads = []

# Nominal gap; historical sysfs readback tests passed at 0.5s, which does
# not establish the physical RPM response of the fans.
CHANNEL_GAP_S = fancurve.CHANNEL_GAP_S

# Sysfs knobs whose value changing means the EC has just silently thrown
# away the custom fan curve (documented asus-wmi behavior). Cheap to read,
# so the enforcer samples them every cycle and forces a fan re-apply when
# either moves -- this is what stops a wiped curve from staying wiped.
PLATFORM_PROFILE_PATH = "/sys/firmware/acpi/platform_profile"
THROTTLE_POLICY_PATH = "/sys/devices/platform/asus-nb-wmi/throttle_thermal_policy"
_last_thermal_state = None

# Safety net: even with no detected trigger, re-push the curve this often.
# A dropped channel is otherwise invisible -- pwm<N>_enable reads back the
# driver's own cached flag, not what the EC actually accepted, so there is
# no way to detect a silently-ignored channel by reading sysfs. Readback
# catches visible drift every upkeep pass; this slower refresh covers the
# firmware state that those cached driver values cannot prove.
FAN_REVERIFY_SECONDS = 300
_last_fan_apply_time = 0.0

# (profile_name, fan-curve-json) of the last fan curve actually pushed to
# hardware. Each channel apply needs a CHANNEL_GAP_S gap from the others (see
# apply_full_profile below), so blindly re-running all 3 channels on every
# INTERVAL_SECONDS tick -- as this enforcer originally did -- meant a fresh
# 3-channel push could interrupt the previous one's fans before they'd even
# finished settling, on top of the raw per-channel timing issue. Tracking
# what's already been applied lets the periodic loop skip re-pushing when
# nothing has changed, while still reacting immediately to a real profile
# switch or a detected external PPD mode change (which is confirmed to
# silently disable the curve on this hardware -- see module docstring).
_last_applied_fans = None
_fan_repush = False  # an app-exit firmware reset dropped the fan curves

# Lightweight mode checks run independently of the slower hardware upkeep.
POWER_MODE_POLL_SECONDS = 2
POWER_MODE_RETRY_SECONDS = 30
POWER_MODE_MAX_RETRY_SECONDS = 300

# The keyboard colour this service last wrote, so a full apply that changes
# nothing about the profile does not cost a ~270 ms USB round trip through
# rogauracore. apply_full_profile(full=True) is reached on a profile switch
# (which is what this is for) but also at service start and on every
# platform_profile change, and repainting the keys the colour they are
# already showing is pure noise on the USB bus.
#
# Deliberately not persisted: after a restart the first full apply repaints
# once, which is exactly right -- the keys may well have been left on
# another profile's colour by whatever happened while this service was down.
_last_kbd_color_args = None

# Power and clock limits skipped by Cardwire's Integrated/Smart policy. Keep
# only the current profile's desired values; the periodic pass retries them
# after Hybrid access returns, including when the window is closed.
_pending_gpu_limits = {}
_pending_gpu_limits_lock = threading.RLock()
_gpu_profile_signature = None

def log(message, level="INFO", dedupe_key=None, dedupe_seconds=300):
    """Append one line to the shared app log, tagged as the enforcer's.

    The shared log is thread-safe and flock-rotated, which this service needs
    (ppd watcher, power-supply watcher and main loop all log)."""
    hardware.log(message, level, source="enforcer",
                 dedupe_key=dedupe_key, dedupe_seconds=dedupe_seconds)


notify = hardware.notify


def run_helper(*args):
    """Run a privileged action and log failure; return True on success."""
    return hardware.run_helper_logged(*args, source="enforcer", timeout=30)[0]


def run_nvidia_helper(*args):
    """A helper write that goes through nvidia-smi.

    wait_seconds=0: this loop must not sleep inside a cycle; an unreachable
    card is retried on the next pass (hence INFO-level logging)."""
    return hardware.run_nvidia_helper_logged(
        *args, source="enforcer", timeout=30)[0]


# -- power-profiles-daemon ----------------------------------------------------
# Lookup and read delegate to the package, which wraps busctl in try/except;
# an uncaught busctl failure in main() used to crash-loop the service.


def get_ppd_active_profile(service_name):
    """The OS power mode, or None. A None ``service_name`` means "no daemon"."""
    if not service_name:
        return None
    return hardware.read_power_mode()


def set_ppd_active_profile(service_name, mode):
    """Return whether the shared writer accepted the OS mode change."""
    if not service_name:
        return False
    return set_profile_power_mode(mode, service_name=service_name)


def set_profile_power_mode(mode, service_name=None):
    """Profile transitions rediscover PPD; reconciliation supplies its service.

    Rediscovery matters after PPD is stopped or installed while we are running.
    """
    try:
        ok, message = hardware.set_power_mode(mode, service_name=service_name)
        if not ok:
            log(f"could not set the OS power mode to '{mode}': {message}", "WARN",
                dedupe_key="ppdset")
        return bool(ok)
    except Exception as e:
        log(f"could not set the OS power mode to '{mode}': {e}", "WARN",
            dedupe_key="ppdset")
        return False


def epp_control_available():
    """True if cpufreq exposes an Energy Performance Preference."""
    return bool(glob.glob("/sys/devices/system/cpu/cpufreq/policy*/"
                          "energy_performance_preference"))


def clock_limit_available():
    """True if cpufreq exposes a per-policy maximum clock."""
    return bool(glob.glob("/sys/devices/system/cpu/cpufreq/policy*/"
                          "scaling_max_freq"))


def apply_full_profile(config, profile, force_fan_reapply=False, full=True):
    with profile_requests.hardware_apply_lock():
        if app_profiles.entries(config):
            config = config_mod.load_config(CONFIG_PATH)
            profile = config.get("profiles", {}).get(config.get("current_profile"))
        _apply_full_profile(config, profile, force_fan_reapply, full)


def _apply_full_profile(config, profile, force_fan_reapply, full):
    """Apply a profile to the hardware.

    full=True applies everything, and is what a profile switch, a detected
    external power-mode change, or startup needs.

    full=False is the periodic upkeep pass. It restores changed/deferred GPU
    settings and otherwise applies only settings measured to drift. With the enforcer
    stopped for 90 seconds, the GPU power limit, clock limit, temperature
    target, dynamic boost, charge threshold and keyboard brightness all
    held their values exactly -- they are firmware-backed and stay put.
    Re-writing them every cycle achieved nothing except ~36,000 sudo
    invocations a day, a journal entry for each, and in the keyboard's case
    actively undoing changes made with the Fn keys.

    force_fan_reapply should be True from callers reacting to a detected
    external PPD mode change -- that's exactly when the EC is known to have
    just silently disabled the curve, so the cache must be bypassed."""
    global _last_applied_fans, _last_fan_apply_time, _last_kbd_color_args

    # The keyboard's colour follows the active profile, when the user has
    # asked for that. This is the enforcer's share of a repaint that is made
    # from four places -- the window, the tray's apply, the hotkey cycler and
    # here -- because a profile switch is not one event in one process. This
    # is the copy that covers the ones nobody is watching: the OS power menu
    # being used while the app is closed (sync_active_profile_power_mode), and the
    # charger coming out (check_ac_auto_switch). Both funnel through here
    # with full=True, which is why the hook is on this function rather than
    # on each of them.
    #
    # full=False is the 60s upkeep pass and is deliberately excluded, on the
    # same grounds as the keyboard brightness below it: this service does not
    # re-assert keyboard state on a timer, because doing so fights the user.
    # Only an actual switch repaints.
    if full:
        args = kbdcolor.profile_color_args(app_profiles.lighting_config(config))
        if args is not None and args != _last_kbd_color_args:
            _last_kbd_color_args = args
            run_helper(*args)

    if profile:
        profile = app_profiles.active_profile(config, profile)
        # CPU limits are kept in the periodic pass: AMD firmware is known to
        # walk STAPM/PPT back on its own, so this one genuinely needs
        # re-asserting. It is cheap -- a single ryzenadj call.
        # Built by hardware.cpu_apply_plan, not by a chain of ifs here.
        # This code used to be a second, hand-maintained copy of the CPU
        # apply, and it drifted every time a setting was added: the clock
        # floor was added to the page and to the plan, and this pass -- which
        # writes cpuboost every cycle, and a boost write refreshes every
        # cpufreq policy and resets both the ceiling and the floor -- went on
        # re-asserting the ceiling and silently dropping the floor. The user
        # set a floor, the page saved it, and sixty seconds later it was gone
        # again with nothing logged.
        #
        # The plan also fixes the ordering for free: boost first, then the
        # ceiling, then the floor, which is the order the boost reset makes
        # mandatory.
        #
        # CPU limits stay in the periodic pass rather than behind `full`: AMD
        # firmware walks STAPM/PPT back on its own, and `full` is only true
        # when the thermal state moved, so a service restart or a fresh boot
        # would otherwise never assert any of this.
        cpu = profile.get("cpu")
        if cpu:
            # Compare the saved ASUS policy against live firmware even on the
            # periodic pass. A service restart has no previous thermal-state
            # sample, so a policy changed while it was down would otherwise
            # remain wrong until some other mode transition occurred.
            # A boot failure safeguard keeps an unsafe undervolt at stock.
            cpu_to_apply = (config_mod.stock_cpu_values(cpu)
                           if config.get("safety_tripped") else cpu)
            if full and cpu_to_apply.get("limits_enabled") is False:
                cpu_to_apply = dict(cpu_to_apply, reset_to_firmware=True)
                force_fan_reapply = True
            policy = cpu_to_apply.get("thermal_policy")
            throttle_available = os.path.exists(hardware.THROTTLE_POLICY_PATH)
            policy_drift = (throttle_available and type(policy) is int
                            and policy in (0, 1, 2)
                            and hardware.read_int(hardware.THROTTLE_POLICY_PATH) != policy)
            caps = {
                # Vendor, not the binary: ryzenadj installed on an Intel
                # machine still cannot reach a Ryzen SMU, and this pass
                # runs every 60 seconds.
                "ryzenadj": hardware.cpu_is_amd(),
                "cpu_boost": hardware.cpu_boost_control_available(),
                "cpu_epp": epp_control_available(),
                "cpu_clock": clock_limit_available(),
                # The Intel backend, kept in this periodic pass on the same
                # grounds as ryzenadj above: an ASUS firmware that walks
                # PL1/PL2 back on its own needs the same 60-second
                # re-assert, and cpu_apply_plan's ryzenadj branch above
                # already wins whenever it applies, so this never fires on
                # an AMD machine.
                "cpu_power_limits": hardware.cpu_power_limits_backend(),
                "throttle_policy": throttle_available and (full or policy_drift),
            }
            if policy_drift:
                force_fan_reapply = True
            for _step, args in hardware.cpu_apply_plan(cpu_to_apply, caps):
                run_helper(*args)

        # Manual switches can keep the same OS thermal mode. Detect saved
        # GPU changes independently, and recover skipped writes after wake.
        reconcile_gpu_profile(config, force=full, locked=True)

        # The fan boost, if one is in force, replaces the profile's curves
        # for as long as it lasts. This service is what makes the boost
        # survive the window being closed: the System page records a
        # deadline and writes the flat curve, and from then on the boost is
        # this loop's to maintain and to end. See hardware.FAN_BOOST_STATE_PATH.
        #
        # Substituting the curve rather than skipping the fan block is what
        # lets the enforcer keep doing its actual job during a boost: the EC
        # drops custom curves on every power-mode change, and a boost is not
        # a reason for the fans to fall back to firmware control halfway
        # through. It is also why the page no longer has to stop this
        # service -- there is nothing left to fight over.
        #
        # The signature carries the boost rather than the profile name, so
        # the moment the deadline passes and the profile's curves come back,
        # they differ from what was last pushed and are written immediately.
        fans = profile.get("fans", {})
        boost = hardware.read_fan_boost()
        if hardware.fan_boost_active(boost):
            fans = hardware.fan_boost_curves(boost["pct"])
            fans_signature = ("__fan_boost__", json.dumps(fans, sort_keys=True))
        else:
            fans_signature = (config.get("current_profile"),
                              json.dumps(fans, sort_keys=True))
        stale = (time.monotonic() - _last_fan_apply_time) >= FAN_REVERIFY_SECONDS
        policy = (profile.get("cpu") or {}).get("thermal_policy")
        policy_selected = full and type(policy) is int and policy in (0, 1, 2)
        if force_fan_reapply or policy_selected or stale or fans_signature != _last_applied_fans:
            pending_fans = list(fans.items())
        else:
            # Fresh driver reads detect visible drift, not physical fan
            # response. Unknown readback alone is not evidence of drift;
            # the slower safety refresh still covers silent EC resets.
            enabled = hardware.read_fan_curve_enabled()
            pending_fans = []
            for channel, points in fans.items():
                actual = hardware.read_fan_curve_points(channel)
                if fancurve.curve_needs_write(
                        points, actual, enabled.get(channel), write_when_unreadable=False):
                    pending_fans.append((channel, points))
        if pending_fans:
            fan_apply_ok = True
            for i, (channel, points) in enumerate(pending_fans):
                if i > 0:
                    # Preserve the shared nominal gap between writes.
                    # Historical readback checks passed at this interval;
                    # they were not physical fan-response tests.
                    time.sleep(CHANNEL_GAP_S)
                flat = fancurve.curve_to_flat(points)
                ok, _message = hardware.run_fan_helper_logged(
                    channel, *flat, source="enforcer")
                fan_apply_ok = fan_apply_ok and ok
            # Only cache curves that the helper actually applied. A timeout
            # or busy-lock error must be retried on the next enforcement pass.
            if fan_apply_ok:
                _last_applied_fans = fans_signature
                # Repairing one channel must not postpone the firmware
                # safety refresh for every other channel indefinitely.
                if len(pending_fans) == len(fans):
                    _last_fan_apply_time = time.monotonic()
            else:
                _last_applied_fans = None


def save_config(mutate, why):
    """Change our own keys in the config, and log a failure rather than
    raising into the cycle. ``why`` names the caller, because "could not
    save" on its own says nothing about which."""
    try:
        config_mod.update_config(mutate, CONFIG_PATH)
    except OSError as e:
        log(f"could not save {why}: {e}", "ERROR", dedupe_key="save")


def sync_active_profile_power_mode(config, actual_mode, service_name):
    """Restore the OS mode from the latest active app profile, never adopt it.

    A mode change can wipe the custom fan curve, so restore the mode before
    reapplying the profile's hardware settings. Custom profiles without a
    known OS mapping are left alone.
    """
    # A profile switch may have happened since the caller sampled the OS.
    # Always use the latest saved app selection.
    try:
        with open(CONFIG_PATH) as f:
            config = json.load(f)
    except (OSError, json.JSONDecodeError):
        pass

    current_profile_name = config.get("current_profile")
    profile = config.get("profiles", {}).get(current_profile_name)
    expected_mode = profiles_mod.expected_ppd_mode(current_profile_name, profile)
    if not expected_mode or profile is None or not service_name:
        return False
    if actual_mode == expected_mode:
        return True
    # Recheck immediately: an intervening app apply may have fixed the mode.
    if get_ppd_active_profile(service_name) != actual_mode:
        return False

    log(f"power mode changed externally to '{actual_mode}' -- "
        f"restoring '{expected_mode}' for '{current_profile_name}'")
    if not set_ppd_active_profile(service_name, expected_mode):
        return False
    apply_full_profile(config, profile, force_fan_reapply=True, full=True)
    return True


# -- AC / battery auto-switch -------------------------------------------------
#
# This used to live in the GTK3 window's own poll loop, which meant it only
# worked while the window happened to be open: unplugging the laptop with the
# app closed did nothing at all. It belongs here instead -- this service is
# always running, and it already owns "apply the profile the config names".
#
# The power source used to be sampled once per cycle and nowhere else, so a
# switch landed up to INTERVAL_SECONDS (60s) after the plug moved. That was
# argued for on the grounds that applying a profile already takes time.
# But up to sixty seconds of *nothing* happening is indistinguishable
# from a broken feature, and that is exactly how it was reported. So the plug
# moving is now watched for directly (power_supply_watcher_thread below) and
# the cycle is kept only as the fallback.
#
# Both paths go through check_ac_auto_switch, and _ac_lock serialises them:
# a switch holds the lock for the whole apply, so the watcher and
# the cycle can never be halfway through two different profiles at once.
_ac_lock = threading.Lock()

# Whether the machine was on mains last time we looked, and where that is
# remembered across restarts.
#
# WHY PERSIST IT: this was a plain in-memory global starting at None, and the
# first sample after any start was only recorded, never acted on. The service
# is Restart=always and every install restarts it, so "start while on battery
# with the AC profile active" left a real mismatch uncorrected until the plug
# next moved. Acting on the first sample instead would be worse -- a restart
# would then override a profile the user had deliberately picked by hand.
#
# Remembering the power source on disk dissolves the tension rather than
# picking a side: a restart is no longer confused with a transition, because
# there is something to compare against. Plain restart, power source
# unchanged -> previous == current -> nothing happens, the user's manual
# choice stands. Service was down (or the machine was off) while the plug
# actually moved -> previous != current -> the change is acted on, which is
# the correct answer for a change that really did happen. Genuinely first
# ever run, no file yet -> previous is None -> record only, act on the next
# one, which stays the conservative default for the one case where nothing
# can be inferred.
#
# It is written only when the value changes, not once a cycle: this is a
# 1440-writes-a-day loop otherwise, for a fact that changes twice a day.
_last_ac_state = None
AC_STATE_PATH = os.path.expanduser(
    "~/.local/share/rogcontrol/last-power-source")

# CHARGER-KIND NOTIFICATION: separate from the AC/battery auto-switch above
# on purpose. The switch only fires when ac_profile/battery_profile is
# configured and names a real change of profile -- someone with neither set
# would never hear anything when the plug moves. This tells you which
# charger you just connected (or disconnected) regardless of that config,
# same persist-across-restart shape as _last_ac_state so a service restart
# is never read as a charger swap.
_last_charger_kind = None
CHARGER_KIND_PATH = os.path.expanduser(
    "~/.local/share/rogcontrol/last-charger-kind")

CHARGER_KIND_LABELS = {"mains": "AC charger", "usb": "USB-C charger"}


def load_last_charger_kind():
    """The charger kind this service saw last time it ran, or None (first
    run, unusable file, or it was on battery)."""
    try:
        with open(CHARGER_KIND_PATH) as f:
            value = f.read().strip()
    except OSError:
        return None
    return value if value in CHARGER_KIND_LABELS else None


def store_last_charger_kind(kind):
    """Remember the charger kind for the next start. Best effort, temp file
    plus rename for the same reason store_last_ac_state uses it -- a start
    racing a write must read the old value or the new one, never a
    truncated one."""
    try:
        os.makedirs(os.path.dirname(CHARGER_KIND_PATH), exist_ok=True)
        tmp = CHARGER_KIND_PATH + ".tmp"
        with open(tmp, "w") as f:
            f.write(kind or "")
        os.replace(tmp, CHARGER_KIND_PATH)
    except OSError as e:
        log(f"could not remember charger kind: {e}", "WARN",
            dedupe_key="chargerkind")


def charger_kind_notify_message(previous_kind, current_kind):
    """The (title, body) to announce for a charger-kind change, or None for
    "nothing worth saying".

    Pure, like ac_switch_target -- same reasons: testable without I/O, and
    the rules here are all about when NOT to speak.

    * Unchanged kind is the common case every cycle and every udev event --
      say nothing.
    * previous_kind None with current_kind None is the first-ever sample on
      battery, or a restart on battery: nothing changed, nothing to say.
    * previous_kind None with current_kind set IS spoken, unlike
      ac_switch_target's first-sample rule -- there is no risk of
      re-applying a stale profile here, only of staying silent about a
      charger that is plugged in right now.
    * current_kind set and different from previous: a connect, worded for
      the kind that just showed up.
    * current_kind None and previous_kind set: a disconnect, worded for the
      kind that just left -- current_kind carries nothing to name."""
    if current_kind == previous_kind:
        return None
    if current_kind is not None:
        return ("ROG Control", f"{CHARGER_KIND_LABELS[current_kind]} connected")
    if previous_kind is not None:
        return ("ROG Control",
                f"{CHARGER_KIND_LABELS[previous_kind]} disconnected — "
                "on battery power")
    return None


def load_last_ac_state():
    """The power source this service saw last time it ran, or None if there
    is no usable record (first run, wiped state dir, unreadable file).

    None is the safe answer for every failure: it means "record the next
    sample, act on the one after", which is what the code did unconditionally
    before this file existed."""
    try:
        with open(AC_STATE_PATH) as f:
            value = f.read().strip()
    except OSError:
        return None
    if value == "AC":
        return True
    if value == "battery":
        return False
    return None


def store_last_ac_state(on_ac):
    """Remember the power source for the next start. Best effort.

    Written via a temp file and rename so a start that races a write reads
    either the old value or the new one, never a half-written one -- a
    truncated file would parse as None and silently cost one transition.
    Words rather than 0/1 so the file is readable when someone is trying to
    work out why a switch did or did not happen."""
    try:
        os.makedirs(os.path.dirname(AC_STATE_PATH), exist_ok=True)
        tmp = AC_STATE_PATH + ".tmp"
        with open(tmp, "w") as f:
            f.write("AC" if on_ac else "battery")
        os.replace(tmp, AC_STATE_PATH)
    except OSError as e:
        log(f"could not remember power source: {e}", "WARN", dedupe_key="acstate")


def power_source_changed(previous_ac, current_ac, previous_kind=None, current_kind=None):
    """A known plug or charger-kind transition, excluding first/unknown reads."""
    if previous_ac is None or current_ac is None:
        return False
    return (previous_ac != current_ac
            or (current_ac and previous_kind in ("mains", "usb")
                and current_kind in ("mains", "usb")
                and previous_kind != current_kind))


def ac_switch_target(previous_ac, current_ac, config, current_kind=None,
                     previous_kind=None):
    """The profile the power source change calls for, or None for "do
    nothing".

    Pure: state in, a name out, no I/O -- which is what makes the rules
    below testable, and they are all rules about when NOT to act:

    * ``current_ac`` None means there is no Mains supply to read (a desktop,
      or a kernel that does not expose one). Nothing can be inferred.
    * ``previous_ac`` None means nothing is known about the power source
      yet -- the genuinely-first run, before anything was ever recorded.
      Remember it, act on the next one; see _last_ac_state. Note this is now
      rare rather than once-per-restart, because the previous state is loaded
      back from disk at startup.
    * Unchanged source (including charger kind) is the common case -- this
      runs every 60 seconds and the plug moves maybe twice a day. Acting on it would
      re-apply the auto-switch profile over anything the user chose in
      between, once a minute, forever.
    * ``current_kind`` is only consulted while landing on AC: "usb" picks
      ``usbc_profile`` over ``ac_profile`` when the user has configured one,
      so a barrel-jack charger and a USB-C PD charger can target different
      profiles. Left unset (the default), a USB-C connect falls through to
      ``ac_profile`` exactly as before this key existed.
    * A null (or missing) ``ac_profile``/``battery_profile``/``usbc_profile``
      is how the Battery page stores "don't auto-switch" for that power
      source. It is not a failure and must not fall back to a default.
    * A stored profile that no longer exists -- renamed or deleted since it
      was chosen -- has nothing to switch to.
    * A target that is already current needs no switch. Applying it anyway
      would push all three fan curves for no reason.
    """
    if not power_source_changed(previous_ac, current_ac, previous_kind, current_kind):
        return None
    if not current_ac:
        key = "battery_profile"
    elif current_kind == "usb" and config.get("usbc_profile"):
        key = "usbc_profile"
    else:
        key = "ac_profile"
    target = config.get(key)
    if not target:
        return None
    if target not in (config.get("profiles") or {}):
        return None
    if target == config.get("current_profile"):
        return None
    return target


# -- the charger-connect flash ------------------------------------------------
#
# WHY IT LIVES HERE. The acknowledgement has to arrive whether or not the
# window is open, and the plug mostly moves with it closed -- which is the
# same argument that moved the AC/battery auto-switch into this service in
# the first place. This is also the only process that already knows a
# transition happened: _check_ac_auto_switch has both the previous and the
# current power source in hand, from the udev watcher within about half a
# second of the plug moving and from the 60s cycle as the fallback. Hanging
# the flash off that costs no new watcher, no new state file and no new
# process, and it inherits _ac_lock, so a flash can never interleave with a
# profile apply's own keyboard write.
#
# LATENCY the user actually sees, on the udev path: the uevent arrives
# essentially with the driver's own update to `online`, then
# POWER_SUPPLY_SETTLE_SECONDS (0.5s) to let the burst settle and avoid
# reading mid-update, then one ~270 ms helper round trip -- so the keys are
# lit roughly 0.8s after the plug moves. That reads as an acknowledgement.
# On a machine where the udev watcher could not start it degrades to the
# 60s poll, at which point the flash is meaningless as feedback; it is left
# on rather than disabled there because a late blink is not harmful and the
# alternative is a feature that silently does nothing on those machines.
#
# The flash goes BEFORE the auto-switch decision below, not after: the
# switch's own apply can take time, and an acknowledgement that lands
# after the fans have already changed pitch is answering a question the user
# has finished asking. It also fires regardless of whether ac_profile /
# battery_profile are configured, for the same reason the charger-kind
# notification does -- somebody with neither set would otherwise never see
# it.

# When the last flash STARTED, on the monotonic clock, or None for "not this
# run". Deliberately not persisted, unlike _last_ac_state: this only exists
# to collapse a burst of contact bounce that is seconds wide, and a service
# restart is already far longer than the debounce window.
_last_charger_flash_at = None


def charger_flash_event(previous_ac, current_ac):
    """"connected", "disconnected", or None for "nothing happened".

    Pure, and the same transition rule as ac_switch_target for the same
    reasons -- but returning the direction rather than a profile, because a
    flash fires on both edges while a switch only fires when a profile is
    configured for the side being moved to.

    Both edges are answered on purpose. Unplugging is the half people
    actually get wrong: a cable knocked out of a barrel jack, or a dock that
    quietly stopped delivering, is invisible until the battery is low, and
    the blink is the cheapest possible way to notice. Flashing only on
    connect would answer the question nobody was asking.

    * ``current_ac`` None means no power supply could be read at all -- a
      desktop, or a kernel that exposes none. Nothing can be inferred.
    * ``previous_ac`` None is the genuinely-first-ever run, before anything
      was recorded. Nothing to compare against, so nothing to acknowledge.
      Note this is rare rather than once-per-restart, because the previous
      state is loaded back from disk in main().
    * Unchanged is the overwhelmingly common case: this runs on every cycle
      and on every uevent, and the plug moves maybe twice a day.

    A restart therefore does not flash (same source before and after), while
    a plug that genuinely moved while this service was down does -- which is
    the right answer to "is the power source different from the last one you
    were told about?"
    """
    if current_ac is None or previous_ac is None:
        return None
    if current_ac == previous_ac:
        return None
    return "connected" if current_ac else "disconnected"


def charger_flash_due(last_flash_at, now, gap=None):
    """True when enough time has passed since the last flash to allow another.

    Pure, so the debounce can be pinned without a test that waits five real
    seconds. Measured from the START of the previous flash rather than its
    end, so the ~720 ms the flash itself occupies is inside the window rather
    than added to it.

    ``last_flash_at`` None means nothing has flashed yet this run, which is
    always allowed. See kbdcolor.FLASH_DEBOUNCE_SECONDS for why a refused
    flash is dropped rather than queued."""
    if gap is None:
        gap = kbdcolor.FLASH_DEBOUNCE_SECONDS
    if last_flash_at is None:
        return True
    return (now - last_flash_at) >= gap


def charger_flash(config, event):
    """Blink the keys twice and put them back. Returns True if it flashed.

    The I/O half, and the only part of this feature that sleeps or writes:
    every rule about *whether* to flash is in charger_flash_event,
    charger_flash_due and kbdcolor.charger_flash_plan, all of which are pure.

    The restore call is worked out BEFORE the flash colour is written, and
    the whole thing is abandoned if it cannot be. There is deliberately no
    path that puts the flash colour on the keys while still hoping to find
    out what to put back -- that path is how a "brief" flash becomes
    permanent.

    A failed FINAL restore is the one outcome that is worse than not
    flashing at all, so it is retried once and logged as an error either
    way. One retry rather than a loop: a second failure means the helper or
    the controller is gone, and the user has a bigger problem than the
    colour of their keyboard. The backlight brightness -- woken for the
    blink on every flash, see kbdcolor.brightness_wake_args -- gets the same
    treatment for the same reason: a keyboard stuck lit because the charger
    moved is exactly the kind of surprise this feature exists not to cause.
    """
    global _last_charger_flash_at, _last_kbd_color_args
    # Asked first, and again inside charger_flash_plan. Opted out is the
    # default and so the overwhelmingly common case, and there is no reason
    # to take any reading below for a feature nobody switched on.
    if not kbdcolor.charger_flash_enabled(config):
        return False
    # The one sensor read charger_flash_plan cannot take itself, because it
    # is pure. Looking at the saved mode costs nothing (a dict lookup, no
    # I/O) and picks at most one reading -- a GPU query in particular is a
    # subprocess call, not worth making for a Battery Level user. The
    # mode-to-reading mapping is the package's: this chain of branches also
    # existed in the Keyboard page and the hotkey cycler, so a live mode
    # added to one was silently unsupported by the other two.
    config = app_profiles.lighting_config(config)
    saved_mode = (config.get("kbd_rgb") or {}).get("mode")
    live_reading = hardware.read_live_color_reading(saved_mode)
    plan = kbdcolor.charger_flash_plan(
        config, brightness=hardware.read_kbd_brightness(),
        live_reading=live_reading)
    if plan is None:
        return False
    if not charger_flash_due(_last_charger_flash_at, time.monotonic()):
        log(f"charger {event} -- flash skipped, one was shown less than "
            f"{kbdcolor.FLASH_DEBOUNCE_SECONDS:g}s ago", "INFO",
            dedupe_key="flashdebounce", dedupe_seconds=60)
        return False
    flash_args, restore_args, brightness_wake, brightness_restore = plan
    _last_charger_flash_at = time.monotonic()
    # The wake pulse: the keyboard's EC cuts backlight power on its own idle
    # timer, independent of the LED class value, and a colour write alone
    # cannot revive it once that has happened -- confirmed on real hardware.
    # One or two writes, always run, always before the colour: there is no
    # way to read back whether the EC has already cut power, so this cannot
    # be made conditional on the current brightness reading. Best-effort --
    # a failed wake write does not abort the flash, since the colour writes
    # below are harmless (if pointless) on a backlight that stayed dark.
    for args in brightness_wake:
        if not run_helper(*args):
            log("charger flash: a brightness wake write failed, continuing",
                "ERROR", dedupe_key="flashwake")
    if not run_helper(*flash_args):
        # The colour write failed, but the wake pulse above may not have --
        # put the brightness back before giving up, or the one write that
        # DID land is exactly the stuck-lit keyboard this all exists to
        # prevent.
        run_helper(*brightness_restore)
        return False
    time.sleep(kbdcolor.FLASH_HOLD_SECONDS)
    # The middle blinks are best-effort: their own restore write is what
    # makes them read as a blink rather than one long flash, so a failure
    # here is logged and the sequence carries on into the next flash rather
    # than aborting -- the keys are not left on the flash colour either way,
    # since the very next write is another flash. Only the FINAL restore,
    # below, gets the retry-and-give-up treatment, because that is the one
    # failure that can strand the keyboard.
    for _ in range(kbdcolor.FLASH_BLINK_COUNT - 1):
        if not run_helper(*restore_args):
            log("charger flash: a mid-sequence restore failed, continuing",
                "ERROR", dedupe_key="flashrestore")
        if not run_helper(*flash_args):
            if not run_helper(*brightness_restore):
                log("charger flash could not lower the backlight back off",
                    "ERROR", dedupe_key="flashbrightness")
            return True
        time.sleep(kbdcolor.FLASH_HOLD_SECONDS)
    if not run_helper(*restore_args):
        log("charger flash could not restore the lighting -- retrying once",
            "ERROR", dedupe_key="flashrestore")
        if not run_helper(*restore_args):
            log("charger flash left the keyboard on the flash colour: the "
                f"restore call {' '.join(str(a) for a in restore_args)} "
                "failed twice", "ERROR", dedupe_key="flashrestore2")
            # The keys are now showing something this service did not intend,
            # so the "already painted, skip the write" cache is a lie. Cleared
            # so the next full apply repaints instead of skipping -- which is
            # the only chance Profile Color has of recovering without the
            # user opening the window.
            _last_kbd_color_args = None
    if not run_helper(*brightness_restore):
        log("charger flash could not lower the backlight back off -- "
            "retrying once", "ERROR", dedupe_key="flashbrightness")
        if not run_helper(*brightness_restore):
            log("charger flash left the backlight at the wrong level: the "
                f"restore call {' '.join(str(a) for a in brightness_restore)} "
                "failed twice", "ERROR", dedupe_key="flashbrightness2")
    return True


def gamescope_watcher_thread():
    """Wake the existing cycle on session/setting changes without applying.

    Poll only the two small systemd properties while enabled. All profile
    writes remain under the same lock as AC/battery switching.
    """
    previous = None
    while True:
        try:
            with open(CONFIG_PATH) as stream:
                selected = json.load(stream).get("gamescope_profile")
            pending = gamescope.has_saved_profile()
            active = gamescope.session_active() if selected or pending else False
            signature = (active, selected, pending)
            if signature != previous:
                previous = signature
                _cycle_wakeup.set()
        except (OSError, ValueError) as error:
            log(f"Gamescope monitor: {error}", "WARN", dedupe_key="gamescope-watch")
        time.sleep(2)


def check_gamescope_profile(config, service_name):
    """Reconcile the session before deciding whether the charger may switch."""
    if not config.get("gamescope_profile") and not gamescope.has_saved_profile():
        return False
    target = gamescope.reconcile(gamescope.session_active(), config_path=CONFIG_PATH)
    if target is None:
        return False
    with open(CONFIG_PATH) as stream:
        fresh = json.load(stream)
    config.clear()
    config.update(fresh)
    log(f"Gamescope session transition -- switched to '{target}'")
    mode = profiles_mod.expected_ppd_mode(target, config["profiles"].get(target))
    if mode:
        set_profile_power_mode(mode)
    apply_full_profile(config, config["profiles"][target],
                       force_fan_reapply=True, full=True)
    gamescope.complete_transition()
    return True


def check_ac_auto_switch(config, service_name, trigger="poll"):
    """Sample the power source and switch profile if it has just changed.

    Called from two places -- the udev watcher the moment the plug moves, and
    the periodic cycle as the fallback -- so it takes _ac_lock for its whole
    body, apply included. Without that, a udev event arriving while the cycle
    was mid-apply would start a second apply of a different profile
    over the top of the first, and the fan channels would be interleaved.
    Blocking the cycle behind the watcher is the right way round: the watcher
    is reacting to something that actually happened.

    ``trigger`` is only for the log, and only so that "the switch was late"
    and "the switch never fired at all" stop looking the same in there.

    Returns True if a profile was switched and applied, so the caller knows
    the hardware has already been dealt with this cycle."""
    with _ac_lock:
        # Both callers read before acquiring this lock. The other caller may
        # have finished a session transition while this one waited for it.
        try:
            with open(CONFIG_PATH) as stream:
                fresh = json.load(stream)
            if isinstance(fresh, dict):
                config.clear()
                config.update(fresh)
        except (OSError, ValueError):
            pass
        switched = check_gamescope_profile(config, service_name)
        ac_switched = _check_ac_auto_switch(
            config, service_name, trigger,
            suppress_switch=switched or gamescope.has_saved_profile())
        return switched or ac_switched


def _check_ac_auto_switch(config, service_name, trigger, suppress_switch=False):
    global _last_ac_state, _last_charger_kind, _gpu_profile_signature
    current_ac, current_kind = hardware.read_power_source()

    previous_kind = _last_charger_kind
    if current_kind != previous_kind:
        message = charger_kind_notify_message(previous_kind, current_kind)
        _last_charger_kind = current_kind
        store_last_charger_kind(current_kind)
        if message is not None:
            notify(*message)

    previous_ac = _last_ac_state
    if current_ac is not None and current_ac != _last_ac_state:
        _last_ac_state = current_ac
        # Only on a change: this runs every cycle and on every udev event,
        # and the answer is the same almost every time.
        store_last_ac_state(current_ac)

    if power_source_changed(previous_ac, current_ac, previous_kind, current_kind):
        # A charger transition may reset GPU settings even when both sources
        # select the same profile, or automatic selection is disabled.
        with _pending_gpu_limits_lock:
            _gpu_profile_signature = None
        _cycle_wakeup.set()

    # Before the switch decision, so the acknowledgement is not stuck behind
    # the apply a switch triggers. It is also independent of it:
    # the flash answers "the power source changed", which is true whether or
    # not a profile was configured to change with it.
    event = charger_flash_event(previous_ac, current_ac)
    if event is not None:
        try:
            charger_flash(config, event)
        except Exception as e:
            # A flash is cosmetic. It must never be the reason an auto-switch
            # did not happen.
            log(f"charger flash failed: {e}", "WARN", dedupe_key="flash")

    # Keep tracking plug changes (and showing the optional flash), so logout
    # cannot replay an old charger event over the restored desktop profile.
    if suppress_switch:
        return False
    target = ac_switch_target(previous_ac, current_ac, config, current_kind,
                              previous_kind)
    if target is None:
        return False

    source = "Type-C" if current_kind == "usb" else (
        "AC" if current_ac else "battery")

    # Re-read before writing back, exactly as sync_active_profile_power_mode does.
    # ``config`` was read at the top of this cycle and the window, the tray
    # or the hotkey cycler can have written the file since; saving the stale
    # copy would throw away whatever they changed -- a curve the user had
    # just edited, a charge limit, a keyboard colour. Updated in place, not
    # rebound, because the caller keeps using this dict for the rest of the
    # cycle.
    try:
        with open(CONFIG_PATH) as f:
            fresh = json.load(f)
        if isinstance(fresh, dict):
            config.clear()
            config.update(fresh)
    except (OSError, json.JSONDecodeError):
        pass

    # And re-decide against what is actually on disk now: the user may have
    # chosen this very profile in the window while we were reading. Applying
    # it again would push all three fan curves for nothing.
    if target not in (config.get("profiles") or {}):
        return False
    if target == config.get("current_profile"):
        log(f"power source changed to {source} (via {trigger}) -- "
            f"already on profile '{target}', nothing to do", "INFO")
        return False

    # INFO, and naming both the source and the profile, because this is the
    # one line that answers "did the auto-switch fire?". The last time this
    # was reported broken the log had nothing in it at all for the feature,
    # so there was no way to tell a wrong decision from a decision never
    # reached.
    log(f"power source changed to {source} (via {trigger}) -- "
        f"switching profile to '{target}'", "INFO")
    config["current_profile"] = target
    def switch(latest):
        if target in (latest.get("profiles") or {}):
            latest["current_profile"] = target

    save_config(switch, "auto-switched profile")

    # Notify before the apply so helper latency cannot delay feedback.
    # Fan writes use the shared nominal 0.5s inter-channel gap; total apply
    # time also depends on the CPU/GPU helpers and is not a fixed duration.
    notify("ROG Control",
           f"On {source} power — switched to “{target}”")

    # Take the OS power mode with us, exactly as a profile switch in the app
    # does. Without this the enforcer's own PPD check would find the mode
    # disagreeing with the profile we just chose on the very next cycle, and
    # leave the OS mode stale until the next reconciliation pass.
    # The sync watcher also reads the newly saved app selection, so it knows
    # the mode change that follows is ours.
    mode = profiles_mod.expected_ppd_mode(target, (config.get("profiles") or {}).get(target))
    if mode:
        set_profile_power_mode(mode)

    # Full apply, forcing the fans: a power-mode change is exactly when the
    # EC silently drops the custom curve, so the curve has to be pushed after
    # the mode write above rather than left to the signature check.
    apply_full_profile(config, (config.get("profiles") or {}).get(target),
                       force_fan_reapply=True, full=True)
    return True


# -- reacting to the plug the moment it moves ---------------------------------
#
# WHY UDEV, and not the two obvious alternatives:
#
# * UPower's PropertiesChanged on OnBattery would work and is the tidier API,
#   but it adds a dependency on a daemon that need not be installed. This
#   service already talks to power-profiles-daemon, and it is tempting to
#   assume that implies UPower -- it does not; PPD does not require it. A
#   watcher that silently never fires because a package is absent is the
#   failure mode being fixed here, not one to reintroduce.
#
# * Watching /sys/.../online with inotify cannot work at all. sysfs does not
#   raise inotify events when an attribute's value changes, and the
#   power_supply core does not sysfs_notify() that file either, so a poll() or
#   an inotify watch on it would sit there forever looking healthy and never
#   fire once. That is the worst of the three failure modes: undetectable.
#
# udev is what is left, and it is also the most direct: the kernel's
# power_supply driver emits a change uevent for exactly this event, and the
# `online` file this service already reads is written by the same driver in
# the same operation. Same source of truth, no new daemon, and udev is present
# on any system that can run this service at all.
#
# Unprivileged is the deciding practical detail. The PPD watcher below wanted
# `busctl --system monitor`, which needs root and quietly does nothing without
# it; `udevadm monitor --udev` reads udev's multicast group, which is readable
# by ordinary users -- verified on this machine as the user this service runs
# as.

# The uevent is emitted around the same moment the driver updates `online`,
# and a plug also produces a small burst of events (the mains supply and the
# battery both change). A short settle both avoids reading mid-update and
# collapses the burst into effectively one check -- the rest find nothing
# changed and cost a sysfs read each.
POWER_SUPPLY_SETTLE_SECONDS = 0.5

# Restart policy for the monitor, and the whole of the lesson from the PPD
# watcher below: an earlier version of that thread respawned a monitor that
# exited instantly, with no delay, and burned ~8.5% of a core doing it. So:
# never respawn without backing off, and give up entirely on a monitor that
# will not stay up, because a watcher that cannot run is not an emergency --
# INTERVAL_SECONDS polling still catches every transition, just later.
WATCH_BACKOFF_SECONDS = 5
WATCH_MIN_HEALTHY_SECONDS = 30
WATCH_MAX_FAILED_STARTS = 5


def spawn_power_supply_monitor():
    """A running `udevadm monitor` on the power_supply subsystem, or None if
    one cannot be started.

    None is a supported answer, not an error: every caller falls back to the
    periodic poll. Split out from the thread below mostly so the thread can be
    tested against a monitor whose events are under the test's control --
    the real one only speaks when the plug moves.

    stdbuf, when present, guarantees line buffering. udevadm was measured to
    flush its own output promptly through a pipe here, so this is belt and
    braces against a build that does not -- full 4KB block buffering would
    hold an event line back for hours, which would look exactly like the lag
    this whole watcher exists to remove."""
    if shutil.which("udevadm") is None:
        return None
    cmd = ["udevadm", "monitor", "--udev", "--subsystem-match=power_supply"]
    if shutil.which("stdbuf") is not None:
        cmd = ["stdbuf", "-oL"] + cmd
    try:
        return subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return None


def handle_power_supply_event(service_name):
    """One power_supply uevent: re-read the config and re-check the plug.

    The config is read here rather than passed in because this thread has no
    cycle to inherit one from, and the file is the only thing that knows which
    profile is current."""
    if not os.path.exists(CONFIG_PATH):
        return False
    try:
        with open(CONFIG_PATH) as f:
            config = json.load(f)
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(config, dict):
        return False
    return check_ac_auto_switch(config, service_name, trigger="udev")


def power_supply_watcher_thread(service_name):
    """Runs in the background for the life of the service. Turns "the plug
    moved" into a profile switch straight away instead of up to
    INTERVAL_SECONDS later.

    Everything here degrades to the poll rather than failing closed: no
    udevadm, a monitor that will not start, a monitor that keeps dying -- all
    end this thread quietly and leave the cycle in main() doing the same job
    a minute at a time."""
    failed_starts = 0
    while True:
        started = time.monotonic()
        proc = spawn_power_supply_monitor()
        if proc is None:
            log("no usable udevadm -- AC/battery switching falls back to the "
                f"{INTERVAL_SECONDS}s poll", "WARN", dedupe_key="acwatch")
            return
        try:
            for line in proc.stdout:
                # udevadm prints a two-line banner first; only real events
                # name the subsystem.
                if "power_supply" not in line:
                    continue
                if POWER_SUPPLY_SETTLE_SECONDS:
                    time.sleep(POWER_SUPPLY_SETTLE_SECONDS)
                try:
                    handle_power_supply_event(service_name)
                except Exception as e:
                    # One bad event must not take the watcher down -- that
                    # would silently drop the machine back to 60s lag.
                    log(f"power-supply watcher event failed: {e}", "WARN",
                        dedupe_key="acwatchev")
            proc.wait()
        except Exception as e:
            log(f"power-supply watcher error: {e}", "WARN",
                dedupe_key="acwatch")
            try:
                proc.kill()
            except Exception:
                pass

        # Only reached when the monitor ended. A monitor that ran for a decent
        # while and then stopped (udevd restarted, say) is worth reconnecting
        # to; one that dies immediately, every time, is not going to start
        # working, and retrying it forever is the tight loop this file has
        # already paid for once.
        if time.monotonic() - started < WATCH_MIN_HEALTHY_SECONDS:
            failed_starts += 1
        else:
            failed_starts = 0
        if failed_starts >= WATCH_MAX_FAILED_STARTS:
            log(f"udev power-supply monitor would not stay up "
                f"({failed_starts} short-lived starts) -- giving up, "
                f"AC/battery switching falls back to the {INTERVAL_SECONDS}s "
                "poll", "WARN", dedupe_key="acwatch")
            return
        time.sleep(WATCH_BACKOFF_SECONDS)


def ppd_watcher_thread():
    """Reconcile power mode promptly without a privileged D-Bus monitor.

    Unprivileged busctl monitor can exit immediately, leaving only the
    minute-long upkeep loop. A two-second read also works in that case;
    hardware settings are written only after PPD accepts a correction.
    Unavailable services retry after 30 seconds, doubling up to five minutes.
    Event waits keep shutdown prompt even during backoff.
    """
    service_name = None
    retry_seconds = POWER_MODE_RETRY_SECONDS
    while not _automation_stop.is_set():
        delay = POWER_MODE_POLL_SECONDS
        try:
            if not service_name:
                service_name = hardware.ppd_service_name()
            if service_name and os.path.exists(CONFIG_PATH):
                with open(CONFIG_PATH) as f:
                    config = json.load(f)
                name = config.get("current_profile")
                expected_mode = profiles_mod.expected_ppd_mode(name, config.get("profiles", {}).get(name))
                if expected_mode:
                    actual_mode = get_ppd_active_profile(service_name)
                    if not actual_mode:
                        service_name = None
                    if actual_mode and actual_mode != expected_mode:
                        sync_active_profile_power_mode(config, actual_mode, service_name)
        except Exception as e:
            log(f"PPD watcher error: {e}", "WARN", dedupe_key="ppdwatch")
            service_name = None
        if not service_name:
            delay = retry_seconds
            retry_seconds = min(retry_seconds * 2, POWER_MODE_MAX_RETRY_SECONDS)
        else:
            retry_seconds = POWER_MODE_RETRY_SECONDS
        if _automation_stop.wait(delay):
            return



def expire_fan_boost():
    """End a fan boost whose time is up. True when one just ended.

    Only the deadline passing ends a boost here -- an active one is left
    exactly as it is. Clearing the record is all this does: apply_full_profile
    reads it on the same cycle and, finding no boost, pushes the profile's own
    curves back, which is the restore.

    This is the half of the feature that made it safe to close the window
    mid-boost, so it runs on every cycle including the first after a start:
    a boost recorded by a window that has since been closed -- or by one that
    was killed, or before a reboot -- expires here with nobody watching."""
    state = hardware.read_fan_boost()
    if state is None or hardware.fan_boost_active(state):
        return False
    hardware.clear_fan_boost()
    log(f"fan boost finished -- restoring the fan curve of "
        f"'{state.get('profile') or 'the active profile'}'")
    return True


def seconds_until_next_cycle():
    """How long to sleep before the next pass.

    INTERVAL_SECONDS normally. Shorter while a fan boost is running, so the
    fans come off the flat curve when the boost actually ends rather than up
    to a minute later -- a two minute boost that stops after three is the
    kind of imprecision that reads as the feature being broken."""
    state = hardware.read_fan_boost()
    if state is None:
        return INTERVAL_SECONDS
    remaining = state["until"] - time.time()
    if 0 < remaining < INTERVAL_SECONDS:
        # A second past it, not exactly on it: waking a hair early would
        # find the boost still active and sleep another full cycle.
        return max(1.0, remaining + 1)
    return INTERVAL_SECONDS


def read_thermal_state():
    """Current (platform_profile, throttle_thermal_policy). Either changing
    means the EC has just discarded the custom fan curve."""
    state = []
    for path in (PLATFORM_PROFILE_PATH, THROTTLE_POLICY_PATH):
        try:
            with open(path) as f:
                state.append(f.read().strip())
        except OSError:
            state.append(None)
    return tuple(state)


def thermal_state_changed():
    """True when the EC-wipe trigger fired since the last check. Returns
    False on the very first call so startup isn't treated as a change --
    the initial apply happens anyway via the fan-signature check."""
    global _last_thermal_state
    current = read_thermal_state()
    changed = _last_thermal_state is not None and current != _last_thermal_state
    _last_thermal_state = current
    return changed


# -- GPU clock offsets that arrived before the graphical session -------------
#
# The nvidia-settings fallback needs the user's X/Xwayland display; NVML
# does not. An offset on the fallback path written before the session exists
# cannot land. That is not rare and it is not an error: this service is
# Restart=always, is wanted by default.target, and its first full apply is
# routinely reached at boot seconds before the compositor has published a
# display -- and on a machine sitting at a display-manager greeter there is no
# session at all until somebody logs in, which can be minutes or never.
#
# What made this a bug rather than a delay is WHERE the offsets are written:
# only inside apply_full_profile's `full` branch, which is reached on a
# profile switch, an external power-mode change and startup -- and NOT by the
# 60-second upkeep pass. So the one attempt made at boot was also the last
# one, and a user with a real overclock configured ran the whole session
# without it while the log said only that it had "failed". No amount of
# waiting inside the call fixes that (a fixed wait was tried, at three seconds
# and then at six, and lost the race again on 2026-09-02); the offset has to
# outlive the attempt.
#
# So a no-display failure parks the offset here and the cycle retries it,
# cheaply -- session_display_ready is a couple of reads -- until it lands.
_pending_gpu_offsets = {}
_pending_powermizer_mode = None
_pending_voltage_boost = None
_pending_offsets_since = None

# How long a deferred offset may sit here before it is worth a WARN. Below
# this it is the ordinary boot race and saying anything is noise; above it,
# something is actually wrong (no session is ever coming, or nvidia-settings
# is unusable) and the user is entitled to know why their overclock is not on.
PENDING_OFFSET_WARN_SECONDS = 600


def _defer_offset(kind, mhz, reason=None):
    """Park one offset until the thing it is waiting on exists.

    ``reason`` is the missing piece in the daemon's own words -- no session,
    or no driver. Two things can be absent and the log has to say which: an
    overclock waiting for a login and one waiting for the card to come back
    out of Integrated are the same line otherwise."""
    global _pending_offsets_since
    if not _pending_gpu_offsets:
        _pending_offsets_since = time.monotonic()
    _pending_gpu_offsets[kind] = mhz
    log(f"GPU {kind} clock offset deferred: "
        f"{reason or hardware.NO_DISPLAY_MESSAGE} "
        f"-- retrying every {INTERVAL_SECONDS}s until it does", "INFO",
        dedupe_key=f"nvdefer{kind}", dedupe_seconds=3600)


def retry_pending_gpu_limits(gpu, force=False):
    # The power/profile watchers and periodic cycle share this retry queue.
    with _pending_gpu_limits_lock:
        _retry_pending_gpu_limits(gpu, force)


def reconcile_gpu_profile(config, force=False, locked=False):
    """Recover the latest saved GPU settings without rewriting stable ones.

    The UI/shortcut may skip a sleeping card or fail a write in another
    process. A changed saved profile is therefore a retry trigger itself;
    it must not depend on a thermal-mode change or this process seeing the
    original failure. Share the UI's hardware lock and read again after
    acquiring it so a stale upkeep snapshot cannot undo a newer selection.
    """
    global _gpu_profile_signature, _pending_powermizer_mode
    global _pending_voltage_boost, _pending_offsets_since
    profile = (config.get("profiles") or {}).get(config.get("current_profile")) or {}
    if (not profile.get("gpu") and _gpu_profile_signature is None
            and not _pending_gpu_limits and not _pending_gpu_offsets
            and _pending_powermizer_mode is None and _pending_voltage_boost is None):
        return
    lock = nullcontext() if locked else profile_requests.hardware_apply_lock()
    with lock, _pending_gpu_limits_lock:
        try:
            with open(CONFIG_PATH) as stream:
                fresh = json.load(stream)
        except (OSError, ValueError) as error:
            log(f"GPU profile reconciliation deferred: {error}", "WARN",
                dedupe_key="gpu-config")
            return
        name = fresh.get("current_profile")
        baseline = (fresh.get("profiles") or {}).get(name) or {}
        gpu = app_profiles.active_profile(fresh, baseline).get("gpu") or {}
        signature = (name, json.dumps(baseline.get("gpu") or {}, sort_keys=True))
        changed = force or signature != _gpu_profile_signature

        # Retry values always belong to the current profile, including keys
        # removed by an import or a switch to a profile with fewer settings.
        for kind, key in (("core", "clock_offset"), ("memory", "mem_clock_offset")):
            if kind in _pending_gpu_offsets:
                if key in gpu:
                    _pending_gpu_offsets[kind] = gpu[key]
                else:
                    del _pending_gpu_offsets[kind]
        if _pending_powermizer_mode is not None:
            _pending_powermizer_mode = gpu.get("powermizer_mode")
        if _pending_voltage_boost is not None:
            _pending_voltage_boost = gpu.get("voltage_boost")

        retry_pending_gpu_limits(gpu, force=changed)
        if not gpu:
            _gpu_profile_signature = signature
            _pending_offsets_since = None
            return
        if hardware.nvidia_access_error() or hardware.dgpu_is_suspended() is True:
            # Do not mark the profile handled while its session settings
            # have not had an opportunity to run. Retry on the next pass.
            _gpu_profile_signature = None
            return
        if changed:
            apply_gpu_clock_offsets(gpu)
            _gpu_profile_signature = signature
        else:
            retry_pending_gpu_offsets()


def _retry_pending_gpu_limits(gpu, force=False):
    """Apply the current profile's NVIDIA limits when access is available.

    A full profile apply queues both values. The ordinary upkeep pass only
    writes if a prior pass found access blocked or a write failed, so it does
    not continuously reassert firmware-backed limits.
    """
    desired = {key: gpu[key] for key in ("watts", "clock_limit") if key in gpu}
    if not desired:
        _pending_gpu_limits.clear()
        return
    access_error = hardware.nvidia_access_error()
    if access_error or hardware.dgpu_is_suspended() is True:
        _pending_gpu_limits.clear()
        _pending_gpu_limits.update(desired)
        return
    if force:
        _pending_gpu_limits.update(desired)
    # A profile may have changed while access was blocked. Do not restore a
    # limit belonging to the previous profile or a setting since removed.
    for key in tuple(_pending_gpu_limits):
        if key not in desired:
            del _pending_gpu_limits[key]
        else:
            _pending_gpu_limits[key] = desired[key]
    if "watts" in _pending_gpu_limits:
        # A probe immediately after Hybrid returns can fail while NVML is
        # still coming up. Keep the saved limit for the next periodic pass.
        if (hardware.gpu_power_limit_supported()
                and run_nvidia_helper("gpu", _pending_gpu_limits["watts"])):
            del _pending_gpu_limits["watts"]
    if "clock_limit" in _pending_gpu_limits:
        clock = _pending_gpu_limits["clock_limit"]
        arg = hardware.gpu_clock_limit_arg(clock, hardware.gpu_clock_limit_max()) if clock else "reset"
        if run_nvidia_helper("gpuclocklimit", arg):
            del _pending_gpu_limits["clock_limit"]


def retry_pending_gpu_offsets():
    """Re-apply offsets parked by _defer_offset, once a session exists.

    Called from the cycle rather than from apply_full_profile, because the
    whole point is to keep trying on the pass that runs every minute -- the
    full apply that first tried may not happen again this session."""
    global _pending_offsets_since
    if (not _pending_gpu_offsets and _pending_powermizer_mode is None
            and _pending_voltage_boost is None):
        return
    # Cardwire may leave the NVIDIA kernel module loaded while intentionally
    # refusing new clients.  Do not turn that policy into three failed
    # driver probes every minute.  The pending values remain parked and the
    # next cycle naturally retries them after Hybrid access returns.
    access_error = hardware.nvidia_access_error()
    if access_error:
        if access_error == hardware.CARDWIRE_BLOCKED_MESSAGE:
            log("Pending NVIDIA profile settings are waiting for Cardwire "
                "Hybrid mode", "INFO", dedupe_key="nvcardwirepending",
                dedupe_seconds=3600)
        return
    # Voltage Boost goes straight to the NVIDIA driver rather than the
    # display-server-bound nvidia-settings, so it can be retried before a
    # graphical session exists. NVML clock offsets can also work headlessly.
    if _pending_voltage_boost is not None:
        percent = _pending_voltage_boost
        if set_voltage_boost(percent):
            log("GPU Voltage Boost applied now that the NVIDIA driver is up",
                "INFO")
    for kind, mhz in list(_pending_gpu_offsets.items()):
        if set_clock_offset(kind, mhz):
            log(f"GPU {kind} clock offset applied ({mhz} MHz)", "INFO")
    if (not _pending_gpu_offsets and _pending_powermizer_mode is None):
        if _pending_voltage_boost is None:
            _pending_offsets_since = None
        return
    if not hardware.session_display_ready():
        waited = time.monotonic() - (_pending_offsets_since or time.monotonic())
        if waited >= PENDING_OFFSET_WARN_SECONDS:
            log(f"GPU session settings still not applied after {waited / 60:.0f} "
                f"minutes: {hardware.NO_DISPLAY_MESSAGE}", "WARN",
                dedupe_key="nvpending", dedupe_seconds=3600)
        return
    if _pending_powermizer_mode is not None:
        mode = _pending_powermizer_mode
        if set_powermizer_mode(mode):
            log("GPU PowerMizer mode applied now that the graphical session "
                "is up", "INFO")
    if (not _pending_gpu_offsets and _pending_powermizer_mode is None
            and _pending_voltage_boost is None):
        _pending_offsets_since = None


def set_clock_offset(kind, mhz):
    """Write one clock offset, deferring it when there is no session yet.

    Through hardware.set_nvidia_clock_offset, not a hand-built command line.
    Both copies of this ran nvidia-settings with NO timeout, in a service that
    is a single loop: one hung call and the enforcer stops enforcing anything,
    for good, with nothing logged -- and on the auto-switch path it hangs
    while holding _ac_lock. The package's call has a timeout and turns a
    failure into (ok, message) rather than an exception.

    The no-display case is not a failure to report, it is work to do later --
    see _defer_offset. Everything else still goes in the log as an error,
    because a driver that rejected the offset is a real problem and must not
    be quietly retried once a minute forever."""
    ok, message = hardware.set_nvidia_clock_offset(kind, mhz)
    if ok:
        _pending_gpu_offsets.pop(kind, None)
        return True
    if message in (hardware.NO_DISPLAY_MESSAGE, hardware.NO_DRIVER_MESSAGE,
                   hardware.CARDWIRE_BLOCKED_MESSAGE,
                   hardware.NVIDIA_CLOCK_BUSY_MESSAGE):
        # Both are "not yet", not "no". The card being gone is the same shape
        # of wait as the session being gone -- Integrated mode, or a switch
        # part-way through -- and the retry costs one procfs read while it
        # lasts, so it stays parked rather than being reported once a minute.
        _defer_offset(kind, mhz, message)
        return False
    log(f"GPU {kind} clock offset failed: {message}", "ERROR",
        dedupe_key=f"nv{kind}")
    return False


def set_powermizer_mode(mode):
    """Write PowerMizer, deferring through the same session race as offsets."""
    global _pending_offsets_since, _pending_powermizer_mode
    ok, message = hardware.set_nvidia_powermizer_mode(mode)
    if ok:
        _pending_powermizer_mode = None
        return True
    if message == hardware.NVIDIA_POWERMIZER_UNSUPPORTED_MESSAGE:
        _pending_powermizer_mode = None
        return False
    if message in (hardware.NO_DISPLAY_MESSAGE, hardware.NO_DRIVER_MESSAGE,
                   hardware.CARDWIRE_BLOCKED_MESSAGE,
                   hardware.NVIDIA_POWERMIZER_QUERY_MESSAGE):
        if not _pending_gpu_offsets and _pending_powermizer_mode is None:
            _pending_offsets_since = time.monotonic()
        _pending_powermizer_mode = mode
        log(f"GPU PowerMizer mode deferred: {message} -- retrying every "
            f"{INTERVAL_SECONDS}s until it does", "INFO",
            dedupe_key="nvdeferpowermizer", dedupe_seconds=3600)
        return False
    log(f"GPU PowerMizer mode failed: {message}", "ERROR",
        dedupe_key="nvpowermizer")
    return False


def set_voltage_boost(percent):
    """Write Voltage Boost and retain a transient driver failure for retry."""
    global _pending_offsets_since, _pending_voltage_boost
    # Zero is the stock setting, not a driver override.  Do not probe or
    # queue it: Integrated mode commonly has no NVIDIA driver loaded, and
    # there is nothing to apply until a non-zero boost is requested.
    if int(percent) == 0:
        _pending_voltage_boost = None
        return True
    ok, message = hardware.set_nvidia_voltage_boost(percent)
    if ok:
        _pending_voltage_boost = None
        return True
    if message == hardware.NVIDIA_VOLTAGE_BOOST_UNSUPPORTED_MESSAGE:
        _pending_voltage_boost = None
        return False
    if message in (hardware.NO_DRIVER_MESSAGE,
                   hardware.CARDWIRE_BLOCKED_MESSAGE):
        if (not _pending_gpu_offsets and _pending_powermizer_mode is None
                and _pending_voltage_boost is None):
            _pending_offsets_since = time.monotonic()
        _pending_voltage_boost = percent
        log(f"GPU Voltage Boost deferred: {message} -- retrying every "
            f"{INTERVAL_SECONDS}s until it does", "INFO",
            dedupe_key="nvdefervoltageboost", dedupe_seconds=3600)
        return False
    log(f"GPU Voltage Boost failed: {message}", "ERROR",
        dedupe_key="nvvoltageboost")
    return False


def apply_gpu_clock_offsets(gpu):
    if "powermizer_mode" in gpu:
        set_powermizer_mode(gpu["powermizer_mode"])
    if "voltage_boost" in gpu:
        set_voltage_boost(gpu["voltage_boost"])
    if "clock_offset" in gpu:
        set_clock_offset("core", gpu["clock_offset"])
    ok, message = hardware.nv_apply_settings(gpu)
    if not ok:
        log(f"GPU firmware settings failed: {message}", "ERROR",
            dedupe_key="nvfirmware")
    if "mem_clock_offset" in gpu:
        set_clock_offset("memory", gpu["mem_clock_offset"])


def _on_terminate(_signum, _frame):
    """systemd sends SIGTERM here on every stop -- a real shutdown/reboot, a
    logout for a user-session service, or `systemctl --user stop`. Recording
    it as a clean end is what tells the next login apply's crash-loop
    counter (config.record_boot_attempt) that THIS session did not freeze,
    so a deliberate reboot for an unrelated reason never looks like one of
    the two straight crashes that force the undervolt back to stock.
    Re-raised as SystemExit rather than swallowed, so this still shuts the
    service down the way it would have with no handler installed."""
    _automation_stop.set()
    # Recorded before the joins: systemd's stop timeout is 10s, and a slow
    # worker must not get us killed before the marker is written.
    try:
        # Timed: this may have interrupted the frame holding the config lock.
        config_mod.mark_clean_shutdown(timeout=2)
    except OSError:
        pass
    for worker in _automation_threads:
        worker.join(timeout=1)
    raise SystemExit(0)


def record_boot_start():
    """Count this boot (once) and re-arm the crash-loop breaker, before
    anything here writes the undervolt."""
    if not os.path.exists(CONFIG_PATH):
        return
    try:
        config_mod.update_config(config_mod.record_boot_attempt, CONFIG_PATH)
    except OSError as e:
        log(f"could not record the boot attempt: {e}", "ERROR",
            dedupe_key="bootrecord")


def boot_survival_thread(stop):
    """Mark this boot proven BOOT_SURVIVAL_SECONDS after its first attempt.

    Lives here because this process does: a child of the oneshot login apply
    is killed with that unit's cgroup."""
    try:
        with open(CONFIG_PATH) as stream:
            delay = config_mod.boot_survival_delay(json.load(stream))
        if delay is None or stop.wait(delay):
            return
        config_mod.mark_boot_survived(CONFIG_PATH)
    except (OSError, ValueError) as error:
        log(f"could not record boot survival: {error}", "WARN",
            dedupe_key="bootsurvival")


def reconcile_app_profiles(stop):
    """Apply changed override fields between normal enforcer upkeep passes."""
    journal = profile_requests.directory() / "app-profile-fields.json"
    previous = {}
    try:
        pending = {(section, key) for section, key in json.loads(journal.read_text())
                   if key in app_profiles.FIELDS.get(section, ())}
    except (OSError, ValueError, TypeError):
        pending = set()
    stamp = None
    configured = False
    while not stop.is_set():
        try:
            config_stamp = os.stat(CONFIG_PATH).st_mtime_ns
            if stamp != config_stamp or configured or pending:
                with open(CONFIG_PATH) as stream:
                    config = json.load(stream)
                paths = app_profiles.running_paths(config)
                base = app_profiles.effective_profile(config, [])
                effective = app_profiles.effective_profile(config, paths)
                # An override that turns limits on over a limits-off profile marks every
                # limit key: the ryzenadj call is atomic, and exit must reset them all.
                forced = effective.get("cpu", {}).get("limits_enabled") != base.get("cpu", {}).get("limits_enabled")
                overrides = {(section, key): value
                             for section, fields in app_profiles.FIELDS.items()
                             for key, value in effective.get(section, {}).items()
                             if key in fields and (value != app_profiles.baseline_value(section, key, base.get(section, {}))
                                                   or (forced and section == "cpu" and key in app_profiles.LIMIT_KEYS))}
                pending.update(field for field in previous.keys() | overrides.keys()
                               if previous.get(field) != overrides.get(field))
                if stamp != config_stamp:
                    pending.update(overrides)
                for section, key in pending - overrides.keys():
                    values = effective.get(section, {})
                    restore = app_profiles.baseline_value(section, key, values)
                    if restore is not None:
                        effective.setdefault(section, {})[key] = restore
                if pending:
                    with profile_requests.hardware_apply_lock(), _pending_gpu_limits_lock:
                        if os.stat(CONFIG_PATH).st_mtime_ns != config_stamp:
                            continue
                        # Record fields before touching hardware so a restart can
                        # restore them even if the executable exited meanwhile.
                        record_app_fields(journal, pending | overrides.keys())
                        pending = apply_app_changes(config, effective, pending)
                        record_app_fields(journal, pending | overrides.keys())
                    global _fan_repush
                    if _fan_repush:  # re-push now instead of waiting for the 60 s pass
                        _fan_repush = False
                        apply_full_profile(config, None, force_fan_reapply=True, full=False)
                previous = overrides
                # A configured app can launch even when the file has not changed.
                stamp = config_stamp
                configured = bool(app_profiles.entries(config))
        except (OSError, ValueError, TypeError) as error:
            log(f"Application profile reconciliation deferred: {error}", "WARN",
                dedupe_key="app-profiles")
        stop.wait(2)


def record_app_fields(journal, fields):
    if fields:
        temp = journal.with_suffix(".tmp")
        temp.write_text(json.dumps(sorted(fields)))
        temp.replace(journal)
    else:
        journal.unlink(missing_ok=True)


def apply_app_changes(config, effective, pending):
    global _last_applied_fans, _fan_repush
    remaining = set(pending)
    cpu = effective.get("cpu", {})
    if config.get("safety_tripped"):
        cpu = config_mod.stock_cpu_values(cpu)
    cpu_keys = {key for section, key in pending if section == "cpu"}
    if cpu_keys:
        power_keys = cpu_keys - {"boost", "max_freq", "min_freq"}
        clock_keys = cpu_keys & {"max_freq", "min_freq"}
        # A boost write resets every policy's ceiling, so rewrite it after.
        if "boost" in cpu_keys:
            clock_keys.add("max_freq")
        caps = {"ryzenadj": hardware.cpu_is_amd(),
                "cpu_power_limits": hardware.cpu_power_limits_backend(),
                "cpu_clock": clock_limit_available(),
                "cpu_boost": hardware.cpu_boost_control_available(),
                "fw_power_reset": (os.path.exists(hardware.THROTTLE_POLICY_PATH)
                                   or os.path.exists(hardware.PLATFORM_PROFILE_PATH))}
        # ryzenadj has no reset: when the profile has limits off, an app's limits
        # leave only by the same firmware reset the CPU page's "off" uses.
        reset = power_keys and cpu.get("limits_enabled") is False
        if reset:
            cpu = dict(cpu, reset_to_firmware=True)
        # A ceiling write can lower the live floor. If the floor is part of
        # this transition and must go down first, write it before the ceiling.
        plan = hardware.cpu_apply_plan(cpu, caps)
        ceiling = cpu.get("max_freq")
        if "max_freq" in clock_keys and ceiling:
            live_floors = [hardware.read_int(path) for path in
                           glob.glob(hardware.CPUFREQ_GLOB + "/scaling_min_freq")]
            if live_floors and any(floor is None or floor > ceiling for floor in live_floors):
                if "min_freq" in clock_keys:
                    plan.sort(key=lambda item: item[0] != "minclock")
                else:
                    clock_keys.discard("max_freq")
        release_ok = True
        release_steps = set()
        for step, args in plan:
            keys = {"limits": power_keys, "costock": power_keys, "fwreset": power_keys, "boost": cpu_keys & {"boost"},
                    "clock": clock_keys & {"max_freq"},
                    "minclock": clock_keys & {"min_freq"}}.get(step)
            if not keys:
                continue
            ok = run_helper(*args)
            if reset and step in ("costock", "fwreset"):
                release_ok = release_ok and ok
                release_steps.add(step)
            elif ok:
                remaining.difference_update(("cpu", key) for key in keys)
            if ok:
                if step == "fwreset":
                    _last_applied_fans = None  # the EC drops fan curves
                    _fan_repush = True
        if reset and release_ok and "fwreset" in release_steps:
            remaining.difference_update(("cpu", key) for key in power_keys)
    gpu_keys = {key for section, key in pending if section == "gpu"}
    if gpu_keys and not hardware.nvidia_access_error() and not hardware.dgpu_is_suspended():
        gpu = effective.get("gpu", {})
        for key in gpu_keys & gpu.keys():
            if key == "watts":
                success = hardware.gpu_power_limit_supported() and run_nvidia_helper("gpu", gpu[key])
            elif key == "clock_limit":
                arg = (hardware.gpu_clock_limit_arg(gpu[key], hardware.gpu_clock_limit_max())
                       if gpu[key] else "reset")
                success = run_nvidia_helper("gpuclocklimit", arg)
            else:
                success = set_clock_offset("core" if key == "clock_offset" else "memory", gpu[key])
            if success:
                remaining.discard(("gpu", key))
    if not hardware.fan_boost_active(hardware.read_fan_boost()):
        fans = effective.get("fans", {})
        channels = sorted(key for section, key in pending if section == "fans" and key in fans)
        for index, key in enumerate(channels):
            if index:
                time.sleep(CHANNEL_GAP_S)
            ok, _ = hardware.run_fan_helper_logged(
                key, *fancurve.curve_to_flat(fans[key]), source="enforcer")
            if ok:
                remaining.discard(("fans", key))
    keyboard = effective.get("keyboard", {})
    if ("keyboard", "brightness") in pending and "brightness" in keyboard:
        # Idle dimming retains ownership until input wakes the keyboard.
        from rogcontrol import keyboard_idle
        if keyboard_idle.is_dimmed() or run_helper(*kbdcolor.kbd_brightness_args(keyboard["brightness"])):
            remaining.discard(("keyboard", "brightness"))
    if ("keyboard", "rgb") in pending and "rgb" in keyboard:
        lighting = dict(config, kbd_rgb=keyboard["rgb"])
        mode = keyboard["rgb"].get("mode")
        if mode in kbdcolor.LIVE_COLOUR_MODES:
            color, _ = hardware.read_live_color(mode)
            args = kbdcolor.static_args(color) if color else None
        else:
            args = kbdcolor.flash_restore_args(lighting)
        if args and run_helper(*args):
            remaining.discard(("keyboard", "rgb"))
    return {field for field in remaining if field[1] in effective.get(field[0], {})}


def main():
    signal.signal(signal.SIGTERM, _on_terminate)
    record_boot_start()
    for target in (daily_automation.run, keyboard_idle.run, hotkeys.run,
                   reconcile_app_profiles, boot_survival_thread):
        worker = threading.Thread(target=target, args=(_automation_stop,),
                                  daemon=True)
        _automation_threads.append(worker)
        worker.start()
    # A lightweight watcher checks modes every two seconds; the main loop
    # below remains a fallback alongside its slower hardware upkeep.
    watcher = threading.Thread(target=ppd_watcher_thread, daemon=True)
    watcher.start()

    ppd_service_name = hardware.ppd_service_name()

    # Pick the power source back up from where the last run left it, BEFORE
    # the first cycle samples it. This is what makes the first cycle able to
    # tell "the service restarted" (same source: do nothing, leave the user's
    # profile alone) from "the plug moved while the service was down or the
    # machine was off" (different source: switch, it really did change).
    global _last_ac_state, _last_charger_kind
    _last_ac_state = load_last_ac_state()
    _last_charger_kind = load_last_charger_kind()

    # And react to the plug the moment it moves, rather than up to
    # INTERVAL_SECONDS later. Falls back to the cycle below if it cannot run.
    ac_watcher = threading.Thread(target=power_supply_watcher_thread,
                                  args=(ppd_service_name,), daemon=True)
    ac_watcher.start()

    threading.Thread(target=gamescope_watcher_thread, daemon=True).start()

    while True:
        _cycle_wakeup.clear()
        try:
            if os.path.exists(CONFIG_PATH):
                with open(CONFIG_PATH) as f:
                    config = json.load(f)

                # First, because it can change which profile the rest of this
                # cycle is about. It applies the new profile itself when it
                # switches.
                #
                # This is the fallback path now -- the udev watcher normally
                # gets there within a second of the plug moving -- but it is
                # still what catches a transition on a system where the
                # watcher could not start, and it is what acts on a plug that
                # moved while this service was not running.
                switched = check_ac_auto_switch(config, ppd_service_name,
                                                trigger="poll")

                current_profile_name = config.get("current_profile")
                profile = config.get("profiles", {}).get(current_profile_name)
                # A platform_profile / throttle_thermal_policy change means
                # the EC just dropped the curve, so force a re-push even if
                # the curve data itself is unchanged. Sampled even after an
                # auto-switch, so that the mode change the switch just made
                # itself becomes the new baseline instead of looking like an
                # external one next cycle.
                thermal_changed = thermal_state_changed()
                # A boost whose deadline has passed is ended here, before the
                # apply below -- which then finds no boost on record and
                # pushes the profile's own curves back. That IS the restore,
                # and it happens whether or not a window is open.
                boost_ended = expire_fan_boost()
                if not switched:
                    apply_full_profile(config, profile,
                                       force_fan_reapply=thermal_changed
                                       or boost_ended,
                                       full=thermal_changed)

                # Keyboard brightness and charge limit are NOT re-applied
                # here. Both were measured to hold their values with the
                # enforcer stopped, so re-writing them every cycle only
                # produced noise -- and for the keyboard it actively fought
                # the user, reverting an Fn-key change within one cycle
                # whenever the app was not running to sync it back.
                #
                # Nor does this enforcer's own AC/battery auto-switch touch
                # them: it goes through apply_full_profile, which writes the
                # profile and only the profile. The charge limit is applied
                # at boot and on a profile switch; the keyboard is applied at
                # boot and when the user changes it. Separate convenience
                # workers own charge-once restoration and opt-in keyboard
                # idle dimming; they do not reset preferences on profile
                # changes. Previously, a
                # profile switch that reset the backlight to the config's
                # last value was the same fight in a different place.

                # Same app-authoritative reconciliation as the fast watcher.
                expected_mode = profiles_mod.expected_ppd_mode(
                    current_profile_name, (config.get("profiles") or {}).get(current_profile_name))
                if expected_mode and ppd_service_name:
                    actual_mode = get_ppd_active_profile(ppd_service_name)
                    if actual_mode and actual_mode != expected_mode:
                        sync_active_profile_power_mode(config, actual_mode,
                                                       ppd_service_name)
        except Exception as e:
            # Never let one bad cycle kill the service, but do not hide it
            # either -- this was a silent 'pass' before.
            log(f"cycle failed: {e}", "ERROR", dedupe_key="cycle")
        _cycle_wakeup.wait(seconds_until_next_cycle())


if __name__ == "__main__":
    main()
