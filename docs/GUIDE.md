# Guide

## On the tablet

Open **My Tablet Server** on the tablet. Everything except the PC pages keeps working when your PC is off.

- **Pages**: swipe between pages, tap the dots or use the volume keys; hold the dots for an overview of all pages. Each page is a 12 × 6 grid of widgets (47 of them: clocks in six styles, weather, sun and moon, air quality, PC gauges, processes, now playing, power, shortcuts, notes, checklists, RSS, exchange rates, Home Assistant, Hermes inbox and tasks, notifications, a rotating stack ...). Portrait tablets reflow the grid. After a while idle it goes back to the first page; at night it shows a dim clock; the picture shifts a little now and then against burn-in.
- **Arranging pages** happens in the PC app (`tablet ui`, **Pages**): drag widgets, resize them by the corner, add ready-made pages (Home, PC, System, Media, Assistant, Tablet, Server, Night, Everyday, World, Store, Settings) and preview the result on the tablet before saving. `tablet layout` does the same from a terminal. On the tablet itself, hold the dots and pick **Edit pages** to reorder, hide, rename, change the icon of, delete or add pages.
- **Your own menus and look**: Tools & settings > **Edit** puts tools at the top (★) or hides them. 🎨 (or the page overview) opens the theme sheet: ten themes (dark, AMOLED, light, midnight, nord, forest, sunset, paper, high contrast, terminal), accent colours, text size and corner style, shown live before you save. The PC app's Panel settings have the same choices.
- **Speed & debloat**: pick which groups of preinstalled apps to freeze (Google, operator and vendor apps, cloud and sync, wallpapers and widgets, phone, stock apps, printing and Bluetooth; and if you want, the last everyday apps, background services and the launcher itself once the panel is the home screen), the animation speed, screen timeout, stay awake while charging, Wi-Fi in sleep and fixed brightness. "Free memory now" stops background apps. Without root the PC applies it over USB (`tablet debloat`, or the buttons on the tablet with the PC paired).
- **Settings for every tool**: hold any widget to open its settings sheet. The same settings are in the PC app (**Tools**) and in `tablet tool <id>`; they come from one schema ([`android/server/panel/tools.json`](../android/server/panel/tools.json)).
- **Jarvis and Hermes**: built-in offline commands (`what time is it`, `weather`, `volume 40`, `radio on`, `screen off`), and chat with an AI service of your choice (add a key under Settings; Groq and OpenAI also enable voice). "Hey Jarvis" is matched against your own recordings; it needs the numpy item from the store. The microphone is off by default and a notification shows when it is on.
- **Media**: internet radio, wake-up alarm (your own sounds go in `/sdcard/MyTabletServer/alarms`), video screensavers with clock, date and battery overlay, CCTV recording to `/sdcard/CCTV` with a size limit, YouTube audio and video.
- **Store**: apps and components, see below.
- **PC pages** (Linux and Windows): CPU, GPU (NVIDIA or AMD), memory, disks, temperatures, network and ping, the busiest programs (ending one needs `tablet tool pcagent set allow_kill=on`), media keys, volume, lock, sleep and Wake-on-LAN, through the small PC agent (`tablet service install`).
- **Hermes mail**: reads an IMAP inbox, shows unread mail, summarises it and drafts replies; nothing is sent without a tap on the panel to confirm.
- **The panel as the home screen** (Speed & debloat > Panel as home screen): the home button opens the panel. Only then can the tablet's own launcher be frozen; `tablet debloat restore` over USB brings it back at any time. 📱 in Tools & settings lists every app.
- **Lite mode** turns itself on under 1 GB of memory: no animations, slower refresh. The PC app's Panel settings can change that.

## Shortcuts, rules and webhooks

- **Shortcuts** (`tablet ui` > Shortcuts, or `tablet shortcuts`): buttons on the tablet that start a program, open an address, press keys or run a macro (several of those with waits in between) on the PC. Each can have an icon, a colour and an "ask first" question. The tablet only ever sees the names, never the commands.
- **Rules** (`tablet ui` > Rules, or `tablet rules`): *when* the CPU, GPU, memory or temperature is high, the PC battery is low, a program starts, stops or is in front, music starts or stops, the microphone or camera is in use, or at a time of day, *then* show a notification, set a value a widget shows, or switch the tablet to a page.
- **Webhooks**: each one is a secret address on the PC (`http://<pc>:5056/hook/<id>/<secret>`). Anything on your network (a build script, Home Assistant, a camera) can `POST` JSON to it, and the tablet shows it.

## Pairing over Wi-Fi

USB installs pair by themselves. For a tablet that already runs the app, `tablet pair` (or the PC app: Settings > Pair with a code) shows a 6-digit code and a QR code; on the tablet open **Settings > Pairing & devices > Pair with the code** and type it. The code is valid for five minutes and only used to seal the pairing key with PBKDF2; both sides then show the same check code.

The PC talks to the tablet through one signed HTTP channel (plain `adb` is only used to install and start).

## Store

`tablet store` lists everything; each file is checked against its SHA-256 in [`android/store/catalog.json`](../android/store/README.md). The helper apps are optional: install only the ones you want. Nothing is installed or copied to the tablet until you pick it.

Every app has one source, shown as a badge, and nothing comes from random APK sites:

- **Official**: open-source apps downloaded from their makers' own release page (VideoLAN, GitHub), pinned to one exact file.
- **F-Droid**: open-source apps built and signed by [F-Droid](https://f-droid.org). The catalog has about 30 that run on Android 4.4; `tablet store search <words>`, the PC app's Store tab and the tablet's store search the whole F-Droid index (through the PC) for more, and pick the newest version the tablet's Android and CPU can run. The file must match F-Droid's SHA-256.

Apps are downloaded only when you install them (`tablet store install <id>` over USB, or the tablet's store, through the paired PC or straight from the internet), and the PC deletes its download once the tablet has the app. `tablet store sync` leaves copies of the helper apps on the tablet for installing without internet.

On the tablet, tap an app for its details: Install, Open and Remove (Android asks to confirm).

| Item | Used for |
|---|---|
| Hermes Agent, Wake word engine (numpy) | Jarvis' brain and the "Hey Jarvis" detection |
| yt-dlp | Finds the stream behind a link for `yt`, `watch` and `anime play` (downloaded from PyPI by the tablet) |
| VLC | Plays video when the app's own player is not enough |
| Lightning Browser | Opens web pages (`anime web`, links) |
| SkyTube | YouTube client for old Android |
| bVNC | The tablet side of `second-screen` |
| Terminal Emulator | An on-device shell for the Linux component |
| Snapcast | Only for `speakers --snapcast` when the tablet has no Linux |
