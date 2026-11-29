<h1 align="center">My Old Tablet Server</h1>

<p align="center">Give an old Android tablet a new job: a wall panel, a PC companion, an assistant and a tiny Linux server.</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-blue.svg"></a>
  <img alt="Android 4.4+" src="https://img.shields.io/badge/Android-4.4%2B%20ARMv7-3ddc84.svg">
  <img alt="Python 3.9+" src="https://img.shields.io/badge/Python-3.9%2B-3776ab.svg">
  <img alt="Root optional" src="https://img.shields.io/badge/root-optional-brightgreen.svg">
</p>

<p align="center"><img src="docs/images/home.png" width="760" alt="The home page: clock, weather, assistant, tablet status and notifications"></p>

One app on the tablet and one command on the PC. Nothing is flashed, no account is needed, and everything except the PC pages keeps working when the PC is off.

| | |
|---|---|
| ![PC page](docs/images/pc.png) | ![Tools](docs/images/settings.png) |
| **PC companion**: CPU, GPU, memory, media keys, shortcut buttons | **24 tools**, each with a status card and its own settings |
| ![Everyday page](docs/images/everyday.png) | ![Themes](docs/images/themes.png) |
| **47 widgets** on pages you arrange by dragging | **Ten themes**, accent colours, text size and corners |

## What it does

- **Wall panel**: clocks, weather, calendar, notes, RSS, exchange rates, Home Assistant, a dim clock at night.
- **PC companion** (Linux and Windows): live metrics, media and power keys, shortcuts and macros, rules and webhooks that show things on the tablet.
- **Second screen and speakers** for a Linux PC.
- **Assistant**: offline commands, chat with an AI service of your choice, "Hey Jarvis", and [Hermes Agent](https://github.com/NousResearch/hermes-agent) for mail and tasks.
- **Media**: internet radio, alarm clock, screensavers, YouTube audio and video, security camera recording.
- **Linux with or without root**: Alpine with SSH, tmux and `apk`, through proot on stock tablets.
- **Faster old tablets**: freeze up to 209 preinstalled apps by group, let the panel replace the launcher, lite mode under 1 GB of memory. All of it can be undone.
- **A store with known sources**: F-Droid and files on your own PC, each checked against its SHA-256.

## Install

You need an ARMv7 tablet with Android 4.4 or newer and USB debugging on, and a PC with Python 3.9+ and [`adb`](https://developer.android.com/tools/releases/platform-tools).

```bash
# Linux
curl -fsSL https://raw.githubusercontent.com/ahmetxdxd/my-old-tablet-server/main/setup.sh | sh
```

```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/ahmetxdxd/my-old-tablet-server/main/setup.ps1 | iex
```

This downloads the latest release, checks its SHA-256 and starts a step-by-step setup. Run it again to update.

From a download or a git checkout, **double-click `start.sh` (Linux) or `start.cmd` (Windows)** to open the PC app. `linux/install.sh` or `windows\install.cmd` adds an icon to the desktop and the app menu.

With the terminal, connect the tablet over USB:

```bash
linux/install.sh        # adds the `tablet` command (Windows: windows\install.cmd)
tablet install          # asks before anything big
tablet ui               # the PC app: arrange pages, tools, shortcuts
```

`tablet doctor` finds and fixes common problems. `tablet uninstall` removes everything and brings frozen apps back. Every command: [docs/COMMANDS.md](docs/COMMANDS.md).

## With or without root

| | Without root | With root |
|---|---|---|
| Panel, assistant, radio, alarm, screensavers, camera | yes | yes |
| PC speakers and second screen | yes | yes |
| Store apps | Android asks for each one | installed silently |
| Freezing apps, faster animations | from the PC over USB | from the PC or the tablet |
| Linux (SSH, tmux, `apk add`) | proot, SSH on port 8022 | chroot with OpenRC, SSH on port 22 |
| Screen off, server modes, charging control, Wi-Fi copy | no | yes |

With root, installing Linux replaces an earlier `/data/local/linux` and adds a boot hook to `/system`.

## Status

Version 4.0 runs on a real tablet (Android 4.4.2, 855 MB of memory, no root) connected over USB. **Not yet tried:** a real Windows PC, the PC pages over Wi-Fi, rooted and Samsung tablets with this version, Android 5 and newer. [docs/TESTING.md](docs/TESTING.md) has the list; reports are welcome.

## Security

This is a hobby project for devices that no longer get security updates. Keep it on your home network and never expose it to the internet. Requests are signed but **not encrypted**. How each part is protected, and how to report a problem: [SECURITY.md](SECURITY.md).

## Project layout

| Folder | Contents |
|---|---|
| `android/app/` | The tablet app (Java), built into `android/MyTabletServer.apk` |
| `android/server/` | The server inside the app (Python) and the panel (`panel/`) |
| `android/store/` | The runtime and the store catalog |
| `pc-core/` | The PC app, shared by Linux and Windows |
| `linux/`, `windows/` | Launchers, installers and release packaging |
| `extras/` | Screensavers |
| `docs/` | [Guide](docs/GUIDE.md), [commands](docs/COMMANDS.md), [testing](docs/TESTING.md) |

```bash
python3 -m unittest discover -s pc-core/tests
python3 -m unittest discover -s android/server/tests
bash android/app/test/run-tests.sh
```

Pushing a `v<version>` tag that matches `VERSION` runs the tests and publishes a release.

## License

[MIT](LICENSE) for the project's own code. Bundled libraries and downloaded apps keep their own licenses: [THIRD_PARTY.md](THIRD_PARTY.md). You are responsible for what you install and stream with third-party apps.
