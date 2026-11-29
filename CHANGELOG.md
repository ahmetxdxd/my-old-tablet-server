# Changelog

## 4.0.0

The panel becomes pages of widgets you arrange from the PC, every tool gets a status widget and a settings panel, and setup becomes one line. Tested on a real Android 4.4 tablet without root (see `docs/TESTING.md` for what is still to check).

### Added
- **Pages of widgets:** the tablet panel is a set of pages, each a 12 × 6 grid (portrait tablets reflow it). Swipe, page dots, an overview on a long press of the dots, and the volume keys change pages (panel setting `volume_keys`). Idle return to the first page, a night clock, burn-in shift, dark, AMOLED and light themes, a lite mode for slow tablets. Live data over Server-Sent Events with a polling fallback, sampled only for the widgets on screen.
- **47 widgets** (`android/server/panel/widgets.json`): clocks in six styles, analog and world clocks, calendar, countdown, Pomodoro, alarm; weather, sun and moon, air quality; PC gauges, system card, network and ping, processes (end one with confirmation), now playing, power; shortcuts; tablet stats and controls, launcher, screensaver, radio, player, sounds, store, modes; Jarvis, Hermes chat, inbox and tasks; Linux server status, CCTV, notifications; note, checklist, counter, quote, title, RSS/Atom, exchange rates and crypto, pushed values, Home Assistant, a rotating stack, a status card for any tool.
- **12 ready-made pages** (`templates.json`); old v3 settings (clock style, idle time) carry over into the first layout.
- **Every tool has a status widget, a settings sheet on the tablet (hold the widget), a page in the PC app and a `tablet tool <id>` command**, all generated from one schema (`android/server/panel/tools.json`, 24 tools). A test fails if a tool lacks any of them.
- **PC app (`tablet ui`):** a pages editor (drag, resize by the corner, widget options, add by search, templates, live preview on the tablet, import/export, panel settings), Tools, Shortcuts, Rules and webhooks, pairing by code with a QR code, and a first-run checklist.
- **Tablet server:** alarms with volume ramp and snooze, battery guard, night server mode, CCTV schedule and radio sleep timer (`scheduler.py`); Hermes mail (IMAP inbox, summaries, reply drafts, SMTP send only after a confirmation tap) and Hermes cron tasks; RSS/Atom, exchange rates, crypto, Home Assistant, weather units, sun times and air quality; notifications, pushed values and show-page events (`panel_push`).
- **PC agent:** Windows metrics and actions through ctypes (CPU, memory, disks, battery, network, processes, media keys, volume, lock, screen off, sleep, notifications), GPU (nvidia-smi, AMD sysfs), ping, the busiest programs and ending one (off until `allow_kill`), shortcuts, PC-side tools over `/api/tool/<id>`.
- **Shortcuts:** start a program, open an address, press keys or run a macro (keys, url, command and wait steps); icon, colour, "ask first". The tablet only sees names.
- **Rules and webhooks:** when CPU, GPU, memory or temperature is high, the PC battery is low, a program starts, stops or is in front, music starts or stops, the microphone or camera is in use, or at a time of day, then notify, set a value or show a page on the tablet. Webhooks are secret addresses on the PC that anything on the LAN can POST to.
- **Pairing over Wi-Fi with a 6-digit code** (`tablet pair`, the PC app or the tablet's Pairing tool); the code seals the pairing token (PBKDF2) and never crosses the network; both sides show a check code. A dependency-free QR encoder shows the address and code.
- **One-line installers** `setup.sh` and `setup.ps1` (download the release, check SHA-256, unpack, add `tablet`, start the wizard) and the wizard itself, `tablet setup`.
- New commands: `tablet tool`, `layout`, `pair`, `push`, `shortcuts`, `rules`, `setup`.
- **Update check** (Tools > Updates) against GitHub releases.
- **A store with known sources only:** about 35 open-source apps that run on Android 4.4, downloaded from F-Droid or their makers' release pages when someone installs one (the project carries no third-party APKs, and the PC deletes each download once the tablet has it). `tablet store search`, the PC app's Store tab and the tablet's store search all of F-Droid through the PC, picking the newest version for the tablet's Android and CPU; every file must match its SHA-256. The tablet installs from a local copy, else from the paired PC over Wi-Fi, else straight from the internet, else it says what to do. Store cards show icon, size, source and state; details offer Install, Open and Remove.
- **Speed & debloat options:** groups of apps to freeze, animation speed, screen timeout, stay awake, Wi-Fi in sleep, fixed brightness, "Speed settings only" and "Free memory now" (no root needed). Without root the tablet's buttons ask the paired PC to do it over USB.
- **Edit the menus on the tablet:** Tools & settings > Edit (star a tool to the top, hide tools); Edit pages in the page overview (reorder, hide, rename, icon, delete, add from a template).
- **Themes:** midnight, nord, forest, sunset, paper, high contrast and terminal join dark, AMOLED and light; accent colours, text size and corner style; a theme sheet with live preview on the tablet and the same choices in the PC app.
- **Linux without root:** Alpine with SSH (port 8022), bash, tmux and nano runs through proot in the app's own folder, from Android 4.4 on. `tablet linux install|start|stop|status|key|remove`; `tablet terminal` and `tablet run` work on stock tablets. Over USB the PC resolves and checks the Alpine packages (`mytablet/alpine.py`), so the tablet needs no Wi-Fi; with Wi-Fi it downloads them itself. The proot build (`android/store/runtime/proot/`) fixes failed execs on ARM kernels before 3.15, sshd's privilege-separation chroot and tmux's client check.
- **The panel as the home screen** (Speed & debloat > Panel as home screen, off by default): the home button opens the panel, and then the tablet's own launcher can be frozen too. Freezing it is refused while the panel is not the default home screen, and the panel cannot give the role back while no other launcher is there. "All apps" (the 📱 button in Tools & settings, or the `apps` widget) and "Android settings" on the offline screen replace the launcher.
- **More to switch off, each opt-in:** the groups `apps` (clock, calculator, gallery, contacts, camera...), `background` (music effects, backup, VPN and proxy helpers, face unlock...) and `launcher`; location and background Wi-Fi scanning off; "Free memory by itself every" 15 min to 1 hour.
- **Lite mode by itself** on tablets with under 1 GB of memory (panel setting `lite_auto`): no animations or text shadows, widgets refresh half as often.
- The store's F-Droid search keeps versions up to Android 14, so newer tablets find apps such as Termux.

### Changed
- The panel is a new set of files under `android/server/panel/` (`index.html`, `core.js`, `widgets/*.js`, the JSON registries and `strings.json`); the old single-page `android/server/index.html` is gone. It is still ES5 for Chrome 30 / Android 4.4 WebView, checked by a test.
- The app forwards the volume keys to the panel while the panel asks for them; the APK is 4.0.0 (versionCode 8).
- The PC agent's status reply is version 2 (adds `gpu`, `ping`, `processes`, `kill_allowed`); the PC agent settings decide what is shared (processes, media).
- **Debloat works without root again**, as it did in 2.x: on a tablet without root the PC freezes the apps over adb (`pm block` on Android 4.4, `pm disable-user` on 5.0+) and applies the same faster animations and power settings. `tablet debloat [apply|restore|status]` (alias `optimize`); `tablet install` does it too when you say yes.
- **Apps are installed only when asked for:** `tablet install` and `tablet update` no longer copy APKs to the tablet. `tablet store sync` (or `--with-apps`) leaves checksummed copies in `/sdcard/MyTabletServer/apps` for a place without internet, and the tablet installs from there. A failed download now says the tablet has no internet and how to copy the apps. `tablet store install yt-dlp` fetches the wheel on the PC for a tablet that is offline.
- The Store tool sheet shows the app list, not only a count; `tablet store` marks Hermes, numpy and yt-dlp as installed from the tablet's own answer.

### Removed
- The old screensaver videos and wallpapers, whose origin was unclear: the five videos are drawn by `extras/screensavers/build.py` now.
- The closed-source games and apps of the retro store: the store has open-source apps only, and `tablet game` (was `tablet retro`) starts open-source games.
- The built-in anime sites and app: the Anime button opens the site or app you set yourself (Tools > YouTube & anime).

### Fixed
- Windows: output of `ping`, `arp`, `tasklist` and others in the console's own code page could crash the PC app on a Turkish Windows; the PC agent's firewall button crashed everywhere, and gives a `netsh` command on Windows now; the Start menu fallback broke in folders with non-ASCII names; the time zone was always UTC.
- Icons that Android 4.4 cannot draw (⚙) were empty boxes.
- Restoring frozen apps (`tablet uninstall`, Debloat > Restore all) skipped apps hidden by `pm block`, because a plain `pm list packages` leaves them out.
- Store downloads from archive.org mirrors are gone; some of them were modified builds.
- The Tools & settings grid had cards of different heights, and rows broke apart.
- A row of choice chips in a tool form was a `<label>`, so every tap also toggled the first chip.

## Earlier versions

- **3.0.0**: rebuilt around one PC app, one APK and one signed control channel.
- **2.2**: package store, Hermes Agent, tablets without root.
- **2.1**: the panel works without a PC; weather, Jarvis and the wake word.
- **2.0**: tablet control panel and PC agent.
- **1.x**: Linux server, second screen and speakers for rooted tablets.
