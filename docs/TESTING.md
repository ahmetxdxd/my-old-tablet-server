# Testing

## Automated

PC app and end-to-end tests, tablet server and panel tests, Android helper tests (commands in the README). CI also runs the PC tests on Windows and Python 3.9.

## Checked on a real tablet

V_TAB_7_LITE_II, Android 4.4.2, kernel 3.4, 855 MB of memory, 1024x600, no root, USB only (November 2026):

- `tablet install`, `update`, `doctor`; every page, swipes, page overview, volume keys, tool sheets, theme sheet, page and tool editing on the tablet.
- Alarm with snooze, notifications and page changes pushed from the PC.
- Store installs without internet; the apps in the catalog start.
- Freezing apps by group and restoring them; Google Play services cannot be frozen while it is a device administrator.
- The panel as home screen with the launcher frozen, across a reboot: 191 of 855 MB in use. Lite mode was on by itself.
- Linux without root: install over USB in 24 seconds, SSH, tmux, `tablet run`, back by itself after a reboot.
- Idle: the server at 1 to 3 % CPU and about 30 MB; first paint of the panel in about 2 seconds.

`adb shell input swipe` cannot scroll a WebView on Android 4.4: scroll by finger when testing.

## Known limits

- **QR scanning on the tablet:** the PC shows a QR code, but the tablet does not scan it. Old WebViews cannot use the camera and the APK has no QR decoder. Pairing on the tablet is by typing the 6-digit code; the QR code is there for a later scanner (its text is `mts-pair:<address>#<code>`).
- **PC UI strings:** the tablet panel has its catalog (`panel/strings.json`, checked by a test). The PC app's strings are still written inline in `index.html` and `app.js`. They are all English, but there is no `ui/strings.json`.
- **Rules:** "a calendar event" and "a Hermes event" are not conditions yet. A Hermes job can call a webhook instead.
- **App in front:** needs `xdotool` (X11) or `kdotool` (KDE Wayland) on Linux. On other Wayland desktops this condition never fires. On Windows it uses the Win32 API.
- **Music conditions:** need `playerctl` on Linux. On Windows they never fire, because the agent has no media information there, only media keys.
- **Panel JS tests:** the ES5 syntax check, the string keys and the registry checks run in the unit tests. The headless-browser run was by hand, not in CI.

## Still to check

### Install and setup
- [ ] Old v3 settings (clock style, idle time) carry over into the first layout.
- [ ] `tablet setup` on a fresh PC with the tablet on USB: install, PC service, pairing, then pick a page.
- [ ] `setup.sh` from a real GitHub release (once `v4.0.0` is tagged): download, checksum, `tablet` on PATH, wizard on `/dev/tty`. Run it a second time to update.
- [ ] `setup.ps1` on Windows: download, checksum, PATH entry, Start menu entry, wizard. Run it a second time and check that the service restarts.
- [ ] APK update over v3 keeps the data (versionCode 4 → 8, same signing key).

### Panel on the device
- [ ] Volume keys change pages, snooze a ringing alarm and close an open sheet (pages and snooze checked). With "Volume keys change pages" off in the PC editor, they change the volume again.
- [ ] Portrait rotation reflows the page.
- [ ] Live data over EventSource on Chrome 30, and the polling fallback.
- [ ] Idle return to the first page, the night clock and the burn-in shift.
- [ ] Shortcut tiles show their colour, and "ask first" asks before running.
- [ ] Memory with Hermes and the panel on a 1 GB tablet, and idle CPU use.

### Tools on the tablet
- [ ] Battery guard pauses and resumes charging (root).
- [ ] Night server mode and the CCTV schedule switch on time. The radio sleep timer stops the radio.
- [ ] Hermes: gateway start/stop, tasks list/add/run, inbox with a real IMAP account, summary, draft, send only after the confirmation.
- [ ] Home Assistant toggle, RSS, exchange rates, crypto, air quality, sun and moon.

### Speed & debloat
- [ ] Finger-scroll the Speed & debloat sheet, the tools grid and the store list on the tablet.
- [ ] Tablet without root, paired over Wi-Fi, USB cable in: "Freeze and speed up" in the sheet. The PC freezes only the chosen groups and a notification "Speed & debloat" arrives on the tablet when it is done. Then turn a group off and apply again: that group's apps come back.
- [ ] Same from the PC app's Tools tab (runs over adb as a job, then the card shows the new count).
- [ ] "Restore all" re-enables every listed app. The never-freeze list is respected by both paths.
- [ ] Rooted tablet: the same buttons run on the tablet itself.
- [ ] The three opt-in groups on a Samsung and on Android 5+ (other launchers, `pm disable-user`), and on a rooted tablet. Samsung's own launcher is never frozen.
- [ ] "Turn off location and background Wi-Fi scanning" with Wi-Fi in use; "Free memory by itself every 15 min" over a day.
- [ ] The app uninstalled by hand while the launcher is frozen: `tablet debloat restore` over USB must bring the launcher back.

### Custom menus
- [ ] Hide every tool, then Edit shows them again; the Tools & settings sheet from the overview (when no page has the grid) has the same Edit button.
- [ ] Page edits made on the tablet show up in the PC editor after "Load from the tablet", and the PC editor's Panel settings dialog keeps the tool order and hidden tools when it saves.
- [ ] The last visible page cannot be hidden and the last page cannot be deleted (a message says so).

### Themes
- [ ] PC app > Pages > Panel settings: pick each theme (the accent follows it), an accent preset, text size and corners, Save, and the tablet changes. The tablet's tool order and hidden tools survive.
- [ ] Every theme on every page: text readable, gauges and charts visible (light, paper and high contrast especially). Close the theme sheet with × or the volume key after previewing: the saved look comes back.
- [ ] Extra large text on a 7" tablet: widgets and tool cards still fit.

### Linux without root
- [ ] `tablet linux install` over Wi-Fi only: the tablet downloads the root filesystem, proot and the packages itself.
- [ ] Install with no PC key: the password appears on the tablet's Linux card; `tablet linux key` then turns it off.
- [ ] `tablet terminal` from a PC whose own key is in `~/.ssh`, over USB and over Wi-Fi (port 8022).
- [ ] `apk add htop python3` with Wi-Fi; `tablet linux remove` leaves nothing behind.
- [ ] An Android 5–10 tablet (newer kernel: the -1 skip works there; the getpid stand-in must too).

### PC and tablet together
- [ ] Pairing by code: `tablet pair` and the PC app (Settings > Pair with a code). On the tablet: Pairing & devices > Pair with the code. The check codes match. Five wrong codes end the code.
- [ ] PC editor: load, move and resize, add a template page, live preview on the tablet (it ends by itself after 5 minutes), save, export and import.
- [ ] Tools page: the cards show each tool's status. Change a tablet tool setting and a PC tool setting, and run an action with a confirmation.
- [ ] `tablet tool`, `tablet layout`, `tablet push notify|value|page` against the real tablet.
- [ ] PC metrics on the tablet: CPU, RAM, disks, temperatures, network, ping. GPU with NVIDIA (nvidia-smi) and with AMD (sysfs).
- [ ] Processes widget: the list updates. Ending a program needs `allow_kill`, and it asks first.
- [ ] Shortcuts: each kind (command, url, keys on X11, macro). Check that the tablet never receives the command line.
- [ ] Rules: CPU above, temperature above, program starts and stops, app in front (X11 or KDE with kdotool), music playing (playerctl), microphone and camera in use, time of day. Each must fire once and re-arm. Check the "for N seconds" hold time.
- [ ] Webhooks: `curl -X POST -H 'Content-Type: application/json' -d '{"message":"hi"}' <url>` shows a notification. A wrong secret gives 404, and repeated wrong secrets get locked out.
- [ ] Updates tool: with no release it says "up to date". After `v4.0.0` is published it compares versions.

### Windows PC
- [ ] Turkish Windows: the ping widget, rules (tasklist) and `arp -a` no longer crash on cp857 output (compat.TEXT); text reads right.
- [ ] `tablet pc-agent firewall` shows and runs the netsh rule (administrator PowerShell).
- [ ] The Start-menu fallback .cmd starts the UI from a folder with non-ASCII letters.
- [ ] `tablet linux install` and `tablet terminal` with Windows' own OpenSSH client.
- [ ] `windows\tablet.cmd service install` (logon task). The agent answers from the tablet.
- [ ] Metrics: CPU, memory, disks, battery, network, processes, uptime, OS name.
- [ ] Actions: media keys, volume, lock, screen off, sleep, ending a program, notifications (PowerShell balloon).
- [ ] Shortcuts: command, url (`os.startfile`), keys (SendInput), macro.
- [ ] Rules: app in front, microphone and camera in use (CapabilityAccessManager registry).
- [ ] The ping parser with a non-English Windows (the `[=<]\s*([\d.,]+)\s*ms` pattern).
