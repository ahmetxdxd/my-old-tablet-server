# Commands

`tablet` (`linux/tablet` or `windows\tablet` before `install.sh` / `install.cmd` has added it) with one of:

| Command | What it does |
|---|---|
| `status` | Battery, memory, temperature, mode |
| `screen` | Screen on/off and brightness |
| `volume` | Speaker volume |
| `mode` | Server / Android / hybrid mode (root) |
| `screensaver` | Screensaver videos and overlay |
| `radio` | Internet radio |
| `yt` | YouTube audio on the tablet |
| `watch` | Video on the tablet screen |
| `play` | Play a sound file on the tablet |
| `alarm` | Wake-up alarm |
| `anime` | Your own anime site or app, or play a link |
| `cctv` | Security camera recorder |
| `game` | Install and start a game |
| `debloat` | Freeze preinstalled apps by group and speed the tablet up (`groups`, `speed`, `--groups`, `--animations`; without root over USB) |
| `second-screen` | Use the tablet as a second monitor |
| `speakers` | PC audio on the tablet speakers |
| `linux` | Alpine Linux on the tablet, with or without root (`install`, `start`, `stop`, `status`, `key`, `remove`) |
| `terminal` | The tablet's Linux console over SSH (`tablet linux install` first) |
| `run` | Run a command in the tablet's Linux |
| `wifi` | Copy this PC's Wi-Fi to the tablet (root, over USB only) |
| `devices` | List, select, add, scan tablets |
| `doctor` | Health checks and repairs |
| `store` | Apps and components |
| `install`, `update`, `uninstall` | Set up, upgrade, remove |
| `panel` | Tablet panel: pair, open, logs |
| `layout` | The panel's pages: export, import, preview, templates |
| `tool` | Every tool's status, settings and actions (the same as the PC app and the tablet's settings sheets) |
| `pair` | Pair a tablet over Wi-Fi with a 6-digit code (and a QR code) |
| `push` | Show a notification, a value or a page on the tablet |
| `shortcuts` | Buttons on the tablet that act on this PC |
| `rules` | PC events (CPU hot, a program starts, music plays ...) and webhooks shown on the tablet |
| `setup` | Step-by-step first setup |
| `ui` | Open the desktop dashboard |
| `service` | The PC background service |
| `pc-agent` | The PC agent the tablet talks to |
| `battery-guard` | Keep the battery between 45 and 80 % (root) |
| `shortcut` | Create the app-menu launcher |
| `forget-host` | Forget a pinned Wi-Fi SSH host key |
| `menu`, `help`, `version` | Menu, command list, version |

`-s <device>` picks a tablet (USB serial or `wifi:<ip>`) for one call. Any other word is run inside the tablet's Linux, e.g. `tablet htop`. `tablet <command> --help` shows the details.
