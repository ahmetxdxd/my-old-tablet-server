"""Freezing preinstalled bloatware from the PC over adb, for tablets without root.

The tablet's own debloater needs root. The adb shell user can freeze apps anyway: `pm block` on
Android 4.4, `pm disable-user` on 5.0 and later. So for a tablet without root the PC does it.

The package list is the tablet's (android/server/sh/debloat_packages.txt) and the speed and power
settings match the tablet's debloater, so both paths leave the tablet in the same state.
"""

import os
import re
import shutil

from . import config, paths

REMOTE_SCRIPT = "/data/local/tmp/mytablet_debloat.sh"
PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")
GROUP_RE = re.compile(r"^##\s*group\s+([a-z0-9_]+)\s+(on|off)\s*:\s*(.+)$")
# Same choices as android/server/features/debloat.py (the Debloat tool's settings on the tablet)
ANIMATIONS = {"off": "0", "fast": "0.5", "normal": "1"}
TIMEOUTS = {"1 min": 60000, "5 min": 300000, "10 min": 600000, "30 min": 1800000}
DEFAULT_OPTIONS = {"animations": "fast", "stay_awake": True, "wifi_on": True, "fixed_brightness": True,
                   "screen_timeout": "10 min", "no_scan": False}
# Frozen only while the panel is the default home screen (same list as on the tablet)
LAUNCHERS = frozenset({"com.android.launcher", "com.android.launcher2", "com.android.launcher3",
                       "com.google.android.launcher", "com.cyanogenmod.trebuchet"})
TIMEOUT = 900       # pm starts a Java VM per call: about two seconds each on these tablets


def groups():
    """[{id, title, default, packages}] from the tablet's list (android/server/sh/debloat_packages.txt)."""
    out, current = [], None
    try:
        with open(paths.repo_path("android", "server", "sh", "debloat_packages.txt"), encoding="utf-8") as handle:
            for line in handle:
                match = GROUP_RE.match(line.strip())
                if match:
                    current = {"id": match.group(1), "default": match.group(2) == "on", "title": match.group(3).strip(),
                               "packages": []}
                    out.append(current)
                    continue
                name = line.split("#", 1)[0].strip()
                if not PACKAGE_RE.match(name):
                    continue
                if current is None:
                    current = {"id": "other", "default": True, "title": "Other", "packages": []}
                    out.append(current)
                if all(name not in g["packages"] for g in out):
                    current["packages"].append(name)
    except OSError:
        return []
    return out


def listed_packages(chosen=None):
    """The tablet's list is the single source: every group, or only the `chosen` group ids."""
    return [n for g in groups() if chosen is None or g["id"] in chosen for n in g["packages"]]


def clean_options(raw):
    """The owner's choices (from the tablet's Debloat tool or the command line), checked; defaults fill the gaps."""
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_OPTIONS)
    if raw.get("animations") in ANIMATIONS:
        out["animations"] = raw["animations"]
    if raw.get("screen_timeout") in TIMEOUTS:
        out["screen_timeout"] = raw["screen_timeout"]
    for key in ("stay_awake", "wifi_on", "fixed_brightness", "no_scan"):
        if isinstance(raw.get(key), bool):
            out[key] = raw[key]
    ids = [g["id"] for g in groups()]
    chosen = raw.get("groups")
    out["groups"] = [i for i in ids if i in chosen] if isinstance(chosen, list) else \
        [g["id"] for g in groups() if g["default"]]
    return out


def speed_lines(opts):
    scale = ANIMATIONS[opts["animations"]]
    lines = [f"settings put global {key} {scale} >/dev/null 2>&1"
             for key in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale")]
    if opts["wifi_on"]:
        lines.append("settings put global wifi_sleep_policy 2 >/dev/null 2>&1")
    if opts["no_scan"]:
        lines += [f"settings put {item} >/dev/null 2>&1" for item in
                  ("global wifi_scan_always_enabled 0", "secure location_mode 0",
                   "secure location_providers_allowed -gps", "secure location_providers_allowed -network")]
    if opts["fixed_brightness"]:
        lines.append("settings put system screen_brightness_mode 0 >/dev/null 2>&1")
    lines.append(f"settings put system screen_off_timeout {TIMEOUTS[opts['screen_timeout']]} >/dev/null 2>&1")
    lines.append(f"svc power stayon {'true' if opts['stay_awake'] else 'false'} >/dev/null 2>&1")
    return lines


def apply_script(names, opts=None):
    """Freeze each package (4.4: pm block, 5.0+: pm disable-user) and print FROZE <name> for each one that took."""
    opts = opts or clean_options({})
    names = " ".join(n for n in names if PACKAGE_RE.match(n))
    lines = speed_lines(opts)
    if names:
        lines += [
            f"for pkg in {names}; do",
            '  am force-stop "$pkg" >/dev/null 2>&1',
            '  out=$(pm block "$pkg" 2>&1)',
            '  case "$out" in',
            '    *"state: true"*) echo "FROZE $pkg" ;;',
            '    *) out=$(pm disable-user --user 0 "$pkg" 2>&1)',
            '       case "$out" in *"disabled-user"*) echo "FROZE $pkg" ;; *) echo "KEPT $pkg" ;; esac ;;',
            "  esac",
            "done",
        ]
    lines.append("echo DEBLOAT_OK")
    return "\n".join(lines) + "\n"


def restore_script(names):
    """Re-enable the listed apps that are frozen: unblock the hidden ones, enable the disabled ones.

    Only what is needed is called: the adb shell user may not `pm enable` on Android 4.4, and each
    refused call crashes pm with a stack trace in the log. Names are matched as whole lines
    (com.google.android.gsf must not match com.google.android.gsf.login). `-u` also lists hidden apps.
    """
    names = " ".join(n for n in names if PACKAGE_RE.match(n))
    return ("nl='\n'\n"
            'all="$nl$(pm list packages -u 2>/dev/null)$nl"\n'
            'visible="$nl$(pm list packages 2>/dev/null)$nl"\n'
            'disabled="$nl$(pm list packages -d 2>/dev/null)$nl"\n'
            f"for pkg in {names}; do\n"
            '  case "$all" in *"${nl}package:$pkg$nl"*) ;; *) continue ;; esac\n'
            '  case "$visible" in *"${nl}package:$pkg$nl"*) ;; *) pm unblock "$pkg" >/dev/null 2>&1; '
            'pm unhide "$pkg" >/dev/null 2>&1 ;; esac\n'
            '  case "$disabled" in *"${nl}package:$pkg$nl"*) pm enable "$pkg" >/dev/null 2>&1 ;; esac\n'
            "done\n"
            "echo RESTORE_OK\n")


def frozen(adb, serial):
    """Listed packages that are frozen now: hidden by pm block, or disabled."""
    def names(flag):
        out = adb.shell(serial, f"pm list packages {flag}".strip(), timeout=60).out
        return {line.split(":", 1)[1].strip() for line in out.splitlines() if line.startswith("package:")}
    hidden = names("-u") - names("")
    return sorted((hidden | names("-d")) & set(listed_packages()))


def _run_script(adb, serial, text, timeout):
    tmp = config.private_temp_dir()
    try:
        local = os.path.join(tmp, "script.sh")
        with open(local, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        adb.push(serial, local, REMOTE_SCRIPT)      # a file: old adbd refuses shell commands over 4 KB
        result = adb.shell(serial, f"sh {REMOTE_SCRIPT}", timeout=timeout)
        adb.shell(serial, f"rm -f {REMOTE_SCRIPT}", timeout=10)
        return result.out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def apply(adb, serial, keep=(), say=print, options=None, home=False):
    """Freeze the chosen groups' apps that are on the tablet (except `keep`) and apply the speed settings.
    The launcher is only frozen when `home` says the panel is the default home screen.
    Returns a one-line summary."""
    opts = clean_options(options)
    present, keep = adb.packages(serial), set(keep)
    if not home:
        keep |= LAUNCHERS
    names = [n for n in listed_packages(opts["groups"]) if n in present and n not in keep]
    if names:
        say(f"Freezing {len(names)} apps (about {max(1, len(names) * 3 // 60)} min)...")
    out = _run_script(adb, serial, apply_script(names, opts), TIMEOUT)
    if "DEBLOAT_OK" not in out:
        raise RuntimeError("The debloater did not finish: " + out.strip()[-200:])
    done = sum(1 for line in out.splitlines() if line.startswith("FROZE "))
    left = [line.split(" ", 1)[1].strip() for line in out.splitlines() if line.startswith("KEPT ")]
    text = (f"Froze {done} apps" if names else "Nothing new to freeze") + f"; animations {opts['animations']}."
    if left:
        text += f" Android refused {len(left)}: {', '.join(left[:5])}{' ...' if len(left) > 5 else ''}."
        if "com.google.android.gms" in left:
            text += (" Google Play services is a device administrator: untick it in Android's Settings > Security > "
                     "Device administrators, then run this again.")
    if not home and "launcher" in opts["groups"]:
        text += " The launcher stays: make the panel the home screen first (Speed & debloat tool on the tablet)."
    # Apps of groups that are no longer chosen, and the never-freeze list, come back
    thaw = [n for n in listed_packages() if n not in names]
    if thaw and "RESTORE_OK" in _run_script(adb, serial, restore_script(thaw), TIMEOUT):
        text += " Apps outside the chosen groups are enabled."
    return text


def speed(adb, serial, options=None):
    """Only the speed and power settings; nothing is frozen."""
    opts = clean_options(options)
    out = _run_script(adb, serial, "\n".join(speed_lines(opts) + ["echo SPEED_OK"]) + "\n", 60)
    if "SPEED_OK" not in out:
        raise RuntimeError("The settings did not apply: " + out.strip()[-200:])
    return f"Applied the speed settings (animations {opts['animations']}, screen off after {opts['screen_timeout']})."


def restore(adb, serial, say=print):
    names = listed_packages()
    say("Re-enabling the frozen apps...")
    out = _run_script(adb, serial, restore_script(names), TIMEOUT)
    if "RESTORE_OK" not in out:
        raise RuntimeError("Restoring did not finish: " + out.strip()[-200:])
    return "Re-enabled the apps the debloater froze."
