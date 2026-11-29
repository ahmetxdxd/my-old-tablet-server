# Security Policy

My Tablet Server can run commands as root on a tablet and expose PC status to it, so security reports are welcome.

**Report privately** using GitHub → *Security* → *Report a vulnerability* on this repository (please do not open a public issue for exploitable bugs).

## Threat model in short
- The desktop dashboard and the tablet's panel pages only listen on loopback (peer, `Host` and `Origin` are checked, a per-run session token is required, no CORS).
- The PC agent (port 5056) and the tablet's PC API (`/api/remote/*`, port 5057) listen on the LAN: signed requests (HMAC-SHA256 over method, path, time, nonce and body), private-address clients only, rate limiting, allow-listed actions. Only `/api/ping` (app, version, a token fingerprint, the model) is open to the LAN. Traffic is **not encrypted**; anyone who can sniff your LAN can *see* status but cannot forge requests without the token. Do not run either on untrusted networks.
- Wi-Fi passwords are only sent to the tablet over USB.
- Shutdown/reboot of the PC from the tablet is disabled by default (`tablet pc-agent allow-power on`).
- The tablet runs an Android 4.4-era system with known, unpatched holes; treat it as a hobby device, not a hardened one.
- The tablet server runs inside one app's sandbox as the app user; root is only used through `su` for the actions that need it. The app unpacks bundles from shared storage only when started by the shell user (adb), which other apps cannot do. Its bridge to Android and the microphone port listen on loopback and need a per-start token. The audio port 4711 accepts loopback clients only, until `speakers open` hands out a one-time key to a LAN client.
- The Linux without root runs as the app's own user through proot, which is not a sandbox: whoever logs in over SSH (or runs `tablet run`) can read the app's files, including AI keys. SSH is key-only once the PC's key is installed; until then it uses a random root password shown only on the tablet's Linux card.
- Hermes' one-shot mode skips its approval prompts, so typed panel messages can use Hermes' tools. Spoken commands are limited to web tools: anyone in the room, or a television, can say a sentence.
- Store downloads are checked against the SHA-256 in `android/store/catalog.json`. Closed-source games are never downloaded.

## Supported versions
Only the latest release on `main`.

## How the parts are protected

- The tablet's panel pages listen on loopback only, with a per-run session token and Host/Origin checks. The signed PC API (`/api/remote/*`) listens on the LAN and accepts only private addresses, HMAC-signed requests (the pairing token never crosses the network), and locks out clients that fail repeatedly. Traffic is **not encrypted**: anyone on your LAN can read what goes by, but not forge requests.
- The app's Android bridge and microphone ports are loopback with a per-start token. The audio port (4711) accepts only loopback clients until `speakers open` hands out a one-time key.
- The PC agent (port 5056) has the same signing, LAN-only and rate-limit rules; shutting the PC down from the tablet stays off until `tablet pc-agent allow-power on`, and ending programs stays off until `allow_kill` is turned on. Shortcut commands live only on the PC.
- Pairing by code: the 6-digit code never crosses the network; it derives (PBKDF2) the key that seals the pairing token. Five wrong tries end the code. Webhook addresses carry a long random secret; wrong secrets count towards the same lock-out.
- The one-line installers check the release against its `SHA256SUMS.txt` before unpacking anything.
- The app unpacks bundles from shared storage only when the shell user (adb) asks it to; other apps cannot.
- Store downloads are checked against the catalog or F-Droid's index (SHA-256, HTTPS only). Closed-source games are never downloaded; the store only installs a copy you keep on the PC, and checks it has not changed.
- Android 4.4 has known, unpatched holes. Any other app on the tablet can reach loopback ports, so keep untrusted apps off it. Hermes' one-shot mode skips its approval prompts: typed messages can use all its tools, spoken ones only its web tools.
