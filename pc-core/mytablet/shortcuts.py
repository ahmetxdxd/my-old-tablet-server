"""ONE desktop / app-menu launcher for the dashboard (replaces the 48 per-action launcher files)."""

import os
import subprocess
import sys

from . import compat
from . import paths

APP_NAME = "My Tablet Server"
DESKTOP_FILE = "my-tablet-server.desktop"
OLD_DESKTOP_FILE = "My-Tablet-Server.desktop"
ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "icon.png")


EXEC_RESERVED = ' \t\n"\'\\><~|&;$*?#()`'


def quote_exec(arg):
    """Quote one argument for a freedesktop Exec= line (quotes, then the file-level backslash doubling)."""
    if not any(c in arg for c in EXEC_RESERVED):
        return arg
    out = []
    for char in arg:
        if char == "\\":
            out.append("\\\\\\\\")      # four backslashes in the file
        elif char in '"`$':
            out.append("\\\\" + char)       # two backslashes in the file
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def desktop_entry(launcher):
    return "\n".join([
        "[Desktop Entry]", "Version=1.0", "Type=Application", f"Name={APP_NAME}",
        "GenericName=Tablet Control Center",
        "Comment=Manage old Android tablets: second screen, speakers, screensavers, Linux micro-server",
        f"Exec={quote_exec(launcher)} ui", f"Icon={ICON}", "Terminal=false",
        "Categories=Utility;System;AudioVideo;", "StartupNotify=true", ""])


def _is_windows():
    return os.name == "nt"


def desktop_dir():
    try:
        out = subprocess.run(["xdg-user-dir", "DESKTOP"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **compat.TEXT,
                             timeout=5, stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    if out and os.path.isdir(out):
        return out
    home_desktop = os.path.expanduser("~/Desktop")
    return home_desktop if os.path.isdir(home_desktop) else None


def local_bin():
    return os.path.expanduser("~/.local/bin")


def start_menu_dir():
    return os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Microsoft", "Windows", "Start Menu", "Programs")


def _write_executable(file_path, text):
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(file_path, 0o755)


def link_launcher():
    """~/.local/bin/tablet -> the launcher, so `tablet` works from any terminal."""
    target = os.path.join(local_bin(), "tablet")
    os.makedirs(local_bin(), exist_ok=True)
    if os.path.lexists(target):
        os.remove(target)
    os.symlink(paths.LAUNCHER, target)
    return target


def remove_stale_links():
    """Links made by the old bash installer (tablet-terminal, tablet-menu, ...) point into the old bin/."""
    removed = []
    folder = local_bin()
    old_bin = os.path.join(paths.REPO_ROOT, "bin") + os.sep
    old_shortcuts = os.path.join(paths.REPO_ROOT, "shortcuts") + os.sep
    try:
        names = os.listdir(folder)
    except OSError:
        return removed
    for name in names:
        full = os.path.join(folder, name)
        if os.path.islink(full) and os.readlink(full).startswith((old_bin, old_shortcuts)):
            os.remove(full)
            removed.append(name)
    return removed


def _windows_shortcuts(launcher):
    """Start menu and desktop .lnk files; without PowerShell a .cmd in the Start menu."""
    menu = start_menu_dir()
    os.makedirs(menu, exist_ok=True)
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    target = pythonw if os.path.exists(pythonw) else sys.executable
    esc = lambda text: text.replace("'", "''")  # noqa: E731
    script = ("$w=New-Object -ComObject WScript.Shell;"
              "foreach($d in '%s',[Environment]::GetFolderPath('Desktop')){if($d){"
              "$p=Join-Path $d '%s.lnk';$s=$w.CreateShortcut($p);$s.TargetPath='%s';"
              "$s.Arguments='\"%s\" ui';$s.WorkingDirectory='%s';$s.Save()}}"
              % (esc(menu), APP_NAME, esc(target), esc(launcher), esc(paths.REPO_ROOT)))
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=30)
    written = [p for p in _windows_links() if os.path.exists(p)]
    if written:
        return written
    cmd = os.path.join(menu, APP_NAME + ".cmd")
    # newline="\r\n" turns each "\n" into CRLF; chcp 65001 lets cmd read a path such as "klasör" in UTF-8
    with open(cmd, "w", encoding="utf-8", newline="\r\n") as handle:
        handle.write(f'@echo off\nchcp 65001 >nul\n"{target}" "{launcher}" ui\n')
    return [cmd]


def windows_desktop_dir():
    """The desktop, which OneDrive may have moved."""
    script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8;[Environment]::GetFolderPath('Desktop')"
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=30, **compat.TEXT).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    return out or os.path.expanduser("~/Desktop")


def _windows_links():
    return [os.path.join(folder, APP_NAME + ".lnk") for folder in (start_menu_dir(), windows_desktop_dir())]


def install():
    """Create the launcher(s); returns a list of paths written."""
    launcher = paths.LAUNCHER
    if _is_windows():
        return _windows_shortcuts(launcher)
    written = []
    app_file = os.path.join(os.path.expanduser("~/.local/share/applications"), DESKTOP_FILE)
    _write_executable(app_file, desktop_entry(launcher))
    written.append(app_file)
    desktop = desktop_dir()
    if desktop:
        desktop_file = os.path.join(desktop, OLD_DESKTOP_FILE)
        _write_executable(desktop_file, desktop_entry(launcher))
        _trust(desktop_file)
        written.append(desktop_file)
    written.append(link_launcher())
    remove_stale_links()
    return written


def _trust(desktop_file):
    try:
        subprocess.run(["gio", "set", desktop_file, "metadata::trusted", "true"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass  # no gio: the file is simply not marked trusted


def remove():
    removed = []
    candidates = [os.path.join(os.path.expanduser("~/.local/share/applications"), DESKTOP_FILE),
                  os.path.join(os.path.expanduser("~/Desktop"), OLD_DESKTOP_FILE)]
    desktop = desktop_dir()
    if desktop:
        candidates.append(os.path.join(desktop, OLD_DESKTOP_FILE))
    if _is_windows():
        candidates += _windows_links() + [os.path.join(start_menu_dir(), APP_NAME + ".cmd")]
    for file_path in candidates:
        if os.path.exists(file_path):
            os.remove(file_path)
            removed.append(file_path)
    target = os.path.join(local_bin(), "tablet")
    if os.path.islink(target) and os.readlink(target) == paths.LAUNCHER:
        os.remove(target)
        removed.append(target)
    removed += [os.path.join(local_bin(), n) for n in remove_stale_links()]
    return removed
