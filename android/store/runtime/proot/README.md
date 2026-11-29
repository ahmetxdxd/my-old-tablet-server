# proot for the tablet's Linux without root

`../proot-armv7` is PRoot 5.4.0 built statically for ARMv7, so it runs on Android 4.4 and newer
without root. `build.py` rebuilds it from the upstream tarball, which is checked against
Alpine's SHA-512. It uses Alpine's patches and three of ours:

| Patch | Why |
|---|---|
| `old-arm-kernels.patch` | ARM kernels before Linux 3.15 send SIGILL when a system call is skipped by setting it to -1. Every failed exec (each PATH lookup in a shell) killed the program. getpid(2) runs in its place and the real result is written back at the exit stage. |
| `fake-chroot.patch` | With `-0`, a chroot into any directory reports success. sshd's privilege separation chroots into `/var/empty`, and the guest root filesystem is the boundary anyway. |
| `fake-peercred.patch` | With `-0`, `SO_PEERCRED` shows the emulated ids, as getuid(2) does. Without it, tmux refuses its own clients ("access not allowed"). |

Needs zig, ld.lld, the llvm binutils, make, patch and openssl. Run:

    python3 build.py [work folder]

The talloc, uthash and `sys/queue.h` build inputs come from Alpine packages. Each one is checked
against the Alpine signing keys in the root filesystem next to this folder.
