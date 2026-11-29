# Package store

Everything the project can put on a tablet, in one place. `catalog.json` lists each item with its
version and SHA-256, and every install checks the file against it first.

| Install from | Command |
|---|---|
| The tablet | My Tablet Server app > **Store** tab |
| The PC, terminal | `tablet store` then `tablet store install hermes` |
| The PC, browser | `tablet ui` > **Store** tab |

## What is here

| Folder | Contents |
|---|---|
| `hermes/` | Hermes Agent (source layout, which is what upstream supports) and the armv7 libraries it needs |
| `runtime/` | Python and numpy from Alpine, plus a static busybox: the app's server runs on these |
| (makers' sites, F-Droid) | Open-source helper apps (`PINNED_APKS` in `build.py`), one exact build each |
| `runtime/alpine-minirootfs-*.tar.gz` | The Linux component's root filesystem (catalog item `rootfs`, not shown in the store) |
| (PyPI) | `yt-dlp` is a pure-Python wheel the tablet downloads and unpacks into its runtime |
| F-Droid | Open-source apps (`FDROID_APPS` in `build.py`); `--fdroid` pins the version for Android 4.4, its size and SHA-256 from F-Droid's index |

Hermes is installed by default. Its optional features that need libraries without an armv7 build
(image handling, browser automation) stay unavailable on the tablet.

## Rebuilding

```bash
python3 android/store/build.py --hermes-tag v0.22.5
```

The script only downloads and packs; it does not run what it fetches. Hermes comes from that exact
git tag, so local changes in your own checkout cannot end up in a release. After changing
`VERSION`, refresh the catalog's download reference with `--catalog-only`. The pinned helper apps and the yt-dlp wheel are recorded in `build.py`.
