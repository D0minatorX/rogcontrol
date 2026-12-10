"""Sparse application overrides and Linux executable discovery."""
import os
import configparser
import shlex
import shutil
from copy import deepcopy
from pathlib import Path

FIELDS = {
    "cpu": ("stapm", "fast", "slow", "pl1", "pl2", "boost", "max_freq", "min_freq"),
    "gpu": ("watts", "clock_limit", "clock_offset", "mem_clock_offset"),
    "fans": ("1", "2", "3"),
    "keyboard": ("brightness", "rgb"),
}
LIMIT_KEYS = ("stapm", "fast", "slow", "pl1", "pl2")


def entries(config):
    profiles = config.get("app_profiles")
    return profiles if isinstance(profiles, dict) else {}


def _desktop_block(path, section="Desktop Entry"):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        parser.read_string(path.read_text())
        return dict(parser[section])
    except (OSError, UnicodeError, configparser.Error, KeyError):
        return {}


def _command_path(command):
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    if not args:
        return None
    if os.path.basename(args[0]) == "env":
        args = args[1:]
        while args and "=" in args[0] and not args[0].startswith("/"):
            args.pop(0)
    if not args or args[0].startswith("-"):
        return None
    executable = args[0] if os.path.isabs(args[0]) else shutil.which(args[0])
    if not executable:
        return None
    # Interpreter launchers identify the script, never every Python/shell app.
    if _interpreter(executable):
        if len(args) < 2 or not os.path.isabs(args[1]):
            return None
        executable = args[1]
    if os.path.basename(executable).lower() in ("flatpak", "sh", "bash", "env"):
        return None
    path = os.path.realpath(executable)
    return "appimage:" + path if path.lower().endswith(".appimage") else path


def installed_apps(directories=None):
    """Read XDG launchers, including Flatpak exports, without executing them."""
    if directories is None:
        roots = [os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))]
        roots += os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")
        roots += [os.path.expanduser("~/.local/share/flatpak/exports/share"),
                  "/var/lib/flatpak/exports/share"]
        directories = [Path(root) / "applications" for root in dict.fromkeys(roots) if root]
    seen, apps = set(), {}
    for directory in directories:
        for path in sorted(Path(directory).rglob("*.desktop")):
            desktop_id = str(path.relative_to(directory)).replace("/", "-")
            if desktop_id in seen:
                continue
            seen.add(desktop_id)
            block = _desktop_block(path)
            if (block.get("Type") != "Application" or not block.get("Name")
                    or block.get("Hidden", "false").lower() == "true"
                    or block.get("NoDisplay", "false").lower() == "true"):
                continue
            flatpak = block.get("X-Flatpak")
            identity = "flatpak:" + flatpak if flatpak else _command_path(block.get("Exec", ""))
            if not identity:
                continue
            apps.setdefault(identity, dict(path=identity, name=block["Name"],
                                           icon=block.get("Icon", "application-x-executable")))
    return sorted(apps.values(), key=lambda app: app["name"].casefold())


def _interpreter(path):
    name = os.path.basename(path)
    return name in ("sh", "bash", "dash", "zsh", "perl", "ruby", "node") or name.startswith("python")


def _processes(proc):
    for process in Path(proc).iterdir():
        if not process.name.isdecimal():
            continue
        try:
            if process.stat().st_uid != os.getuid():
                continue
            stat = (process / "stat").read_text().rsplit(")", 1)[1].split()
            if stat[0] == "Z":
                continue
            identity = (int(stat[19]), int(process.name))
            exe = os.readlink(process / "exe").removesuffix(" (deleted)")
        except (OSError, ValueError, IndexError, UnicodeError):
            continue
        paths = {exe}
        preferred = exe
        flatpak = _desktop_block(process / "root/.flatpak-info", "Application").get("name")
        if flatpak:
            preferred = "flatpak:" + flatpak
            paths.add(preferred)
        else:
            try:
                env = (process / "environ").read_bytes().split(b"\0")
                appimage = next((os.fsdecode(v[9:]) for v in env if v.startswith(b"APPIMAGE=")), "")
                if os.path.isabs(appimage):
                    preferred = "appimage:" + os.path.realpath(appimage)
                    paths.add(preferred)
                    paths.add(os.path.realpath(appimage))
            except OSError:
                pass
        if _interpreter(exe):
            try:
                args = (process / "cmdline").read_bytes().split(b"\0")
                if len(args) > 1 and args[1] and not args[1].startswith(b"-"):
                    script = os.fsdecode(args[1])
                    if not os.path.isabs(script):
                        script = os.path.join(os.readlink(process / "cwd"), script)
                    script = os.path.realpath(script)
                    paths.add(script)
                    if preferred == exe:
                        preferred = script
            except OSError:
                pass
        yield preferred, paths, identity


def running_paths(config, proc="/proc"):
    """Match stable app identities, ordered by their newest process start."""
    configured = entries(config)
    if not configured:
        return []
    newest = {}
    for _, paths, identity in _processes(proc):
        for path in configured.keys() & paths:
            newest[path] = max(identity, newest.get(path, identity))
    return sorted(newest, key=newest.__getitem__)


def running_apps(proc="/proc"):
    found = {}
    for preferred, _, _ in _processes(proc):
        found.setdefault(preferred, dict(path=preferred, name=app_name(preferred),
                                        icon="application-x-executable"))
    return sorted(found.values(), key=lambda app: app["name"].casefold())


def app_name(identity):
    return identity[8:] if identity.startswith("flatpak:") else os.path.basename(identity)


def lighting_config(config, paths=None):
    """Effective lighting preferences; never persist these over global values."""
    if paths is None:
        paths = running_paths(config)
    keyboard = effective_profile(config, paths).get("keyboard", {})
    result = dict(config)
    if "brightness" in keyboard:
        result["kbd_brightness"] = keyboard["brightness"]
    if "rgb" in keyboard:
        result["kbd_rgb"] = keyboard["rgb"]
    return result


def brightness_owned(config):
    """Keep temporary app brightness out of hardware readback persistence.

    The journal retains ownership after the last process exits, until the
    enforcer has restored the global brightness (including failed retries).
    """
    import json
    from . import profile_requests
    for path in running_paths(config):
        override = entries(config).get(path)
        if not isinstance(override, dict):
            continue
        keyboard = override.get("keyboard", {})
        if isinstance(keyboard, dict) and valid_value("keyboard", keyboard.get("brightness"), "brightness"):
            return True
    try:
        fields = json.loads((profile_requests.directory() / "app-profile-fields.json").read_text())
        return ["keyboard", "brightness"] in fields
    except (OSError, ValueError, TypeError):
        return False


def valid_value(section, value, key=None):
    if section == "keyboard":
        if key == "brightness":
            return type(value) is int and 0 <= value <= 3
        if key == "rgb":
            from . import kbdcolor
            return (isinstance(value, dict)
                    and value.get("mode") in kbdcolor.KBD_RGB_MODES
                    and value.get("mode") not in (*kbdcolor.LIVE_COLOUR_MODES, "Ambient")
                    and all(type(value[k]) is int and 0 <= value[k] <= 255
                            for k in ("r", "g", "b", "r2", "g2", "b2") if k in value)
                    and type(value.get("speed", 2)) is int and 1 <= value.get("speed", 2) <= 3)
        return False
    if key == "boost":
        return type(value) is bool
    if section == "fans":
        return (isinstance(value, list) and 2 <= len(value) <= 8
                and all(isinstance(point, list) and len(point) == 2
                        and all(type(n) is int and 0 <= n <= 100 for n in point)
                        for point in value)
                and all(a[0] < b[0] for a, b in zip(value, value[1:])))
    return type(value) is int


def baseline_value(section, key, values):
    if key in values:
        return values[key]
    if section == "cpu" and key in ("max_freq", "min_freq"):
        return 0
    if section == "cpu" and key == "boost":
        return True  # Profiles without the key leave the kernel default (boost on).
    if section == "gpu" and key == "clock_limit":
        return 0  # Explicit reset when the global profile has no ceiling.
    return None


def effective_profile(config, paths, baseline=None):
    if baseline is None:
        baseline = config.get("profiles", {}).get(config.get("current_profile")) or {}
    baseline = deepcopy(baseline)
    keyboard = {}
    if valid_value("keyboard", config.get("kbd_brightness"), "brightness"):
        keyboard["brightness"] = config["kbd_brightness"]
    from . import kbdcolor
    rgb = config.get("kbd_rgb")
    if isinstance(rgb, dict) and rgb.get("mode") in kbdcolor.KBD_RGB_MODES and rgb.get("mode") != "Ambient":
        keyboard["rgb"] = deepcopy(rgb)
    if keyboard:
        baseline["keyboard"] = keyboard
    if not paths:
        return baseline
    effective = deepcopy(baseline)
    for path in paths:
        overrides = entries(config).get(path)
        if not isinstance(overrides, dict):
            continue
        for section, keys in FIELDS.items():
            values = overrides.get(section)
            base = baseline.get(section)
            if not isinstance(values, dict) or not isinstance(base, dict):
                continue
            if section == "cpu":
                if base.get("boost") is False:
                    keys = tuple(key for key in keys if key != "max_freq")
            for key in keys:
                if (baseline_value(section, key, base) is not None and key in values
                        and valid_value(section, values[key], key)):
                    effective[section][key] = deepcopy(values[key])
                    # A limit override means "apply limits" even if the profile has them off.
                    if section == "cpu" and key in LIMIT_KEYS:
                        effective[section]["limits_enabled"] = True
    cpu = effective.get("cpu", {})
    if cpu.get("max_freq") and cpu.get("min_freq", 0) > cpu["max_freq"]:
        for key in ("max_freq", "min_freq"):
            if key in baseline["cpu"]:
                cpu[key] = baseline["cpu"][key]
            else:
                cpu.pop(key, None)
    return effective


def active_profile(config, baseline=None):
    paths = running_paths(config)
    if not paths and baseline is not None:
        return baseline
    return effective_profile(config, paths, baseline)
