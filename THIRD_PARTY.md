# Third-party software

The repository carries no third-party Android apps: the store downloads them from F-Droid or their makers' release pages, under their own licenses. The runtime files below are bundled so the installer works offline. They are **not** covered by this project's MIT license; each keeps its own license and belongs to its authors. Please verify and update the entries below before redistributing.

| Path | Software | Upstream / license (verify) |
|---|---|---|
| `android/store/runtime/alpine-minirootfs-*.tar.gz` | Alpine Linux mini root filesystem | https://alpinelinux.org – various (mostly MIT / GPL / BSD) |
| `android/store/runtime/proot-armv7` | PRoot 5.4.0, static for ARMv7, built by `android/store/runtime/proot/build.py` with Alpine's patches and ours (`patches/`); talloc is linked in | https://proot-me.github.io – GPL-2.0-or-later (talloc: LGPL-3.0-or-later). The source is the upstream tarball plus the patches in that folder. |
| Alpine packages for the tablet's Linux (openssh, bash, tmux, nano and what they need) | downloaded from Alpine when Linux is installed, not stored here | https://alpinelinux.org – each package's own license |
| `android/store/runtime/busybox-armv7` | BusyBox (Alpine `busybox-static`) | https://busybox.net – GPLv2 |
| `android/store/runtime/python-armv7.tar.gz` | Python and its libraries (Alpine packages: OpenSSL, SQLite, zlib, musl, ...) | https://alpinelinux.org, https://python.org – PSF and the packages' own licenses |
| `android/store/runtime/numpy-armv7.tar.gz` | numpy and OpenBLAS (Alpine packages) | https://numpy.org – BSD |
| `android/store/hermes/hermes-agent-*.tar.gz` | Hermes Agent, unmodified subset of the release tag | https://github.com/NousResearch/hermes-agent – MIT (`LICENSE` is inside the archive) |
| `android/store/hermes/wheels/*.whl` | Hermes' Python libraries | each wheel carries its own license (mostly MIT / BSD / Apache-2.0) |
| yt-dlp (downloaded by the tablet from PyPI, not stored here) | yt-dlp | https://github.com/yt-dlp/yt-dlp – Unlicense |
| Windows release: `windows/python/` | Python embeddable package (downloaded when the release is built) | https://python.org – PSF |

GPL components are redistributed unmodified; their corresponding source is available from the upstream links above.
