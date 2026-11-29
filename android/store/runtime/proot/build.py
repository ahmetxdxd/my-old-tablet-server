#!/usr/bin/env python3
"""Rebuild ../proot-armv7 from source: proot 5.4.0, Alpine's patches and ours, static for ARMv7.

Needs: zig (C cross compiler), ld.lld, llvm-objcopy, llvm-objdump, llvm-strip, make, patch, openssl.
Every download is checked: the proot tarball against Alpine's SHA-512, and the Alpine build
packages (talloc, uthash, sys/queue.h) against the signing keys in the Alpine root filesystem
that sits next to this folder.

    python3 build.py [work folder]
"""

import glob
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
RUNTIME = os.path.dirname(HERE)
OUTPUT = os.path.join(RUNTIME, "proot-armv7")
SOURCE = ("https://github.com/proot-me/proot/archive/v5.4.0/proot-5.4.0.tar.gz",
          "c4d7b7428758c0d8f6a89ecaa01d1d7d5d9663a84b7e730e8160bc2a2385a7e2"
          "78589f5dd86f5cd4f8e0736f09b3097b9efea7814096fd2d28e6032435b9ee63")
ALPINE = "https://dl-cdn.alpinelinux.org/alpine/v3.24/{repo}/armv7/{name}.apk"
BUILD_PACKAGES = (("main", "talloc-dev-2.4.4-r1"), ("main", "talloc-static-2.4.4-r1"),
                  ("community", "uthash-dev-2.3.0-r0"), ("main", "bsd-compat-headers-0.7.2-r6"))
PATCHES = ("fix-basename", "clone3", "loongarch64", "riscv64", "gcc15", "old-arm-kernels", "fake-chroot", "fake-peercred")
TARGET = "-target arm-linux-musleabihf -mcpu=generic+v7a+vfp3d16+thumb2"


def fetch(url, dest):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "proot-build"}), timeout=120) as r, \
            open(dest, "wb") as out:
        shutil.copyfileobj(r, out)
    return dest


def gzip_streams(data):
    """An Alpine .apk is three gzip streams back to back: signature, control, data."""
    parts = []
    while data:
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        d.decompress(data)
        used = len(data) - len(d.unused_data)
        parts.append(data[:used])
        data = d.unused_data
    return parts


def verify_apk(path, keys):
    parts = gzip_streams(open(path, "rb").read())
    sig_tar = tarfile.open(fileobj=io.BytesIO(zlib.decompress(parts[0], 16 + zlib.MAX_WBITS)))
    member = next(m for m in sig_tar.getmembers() if m.name.startswith(".SIGN.RSA."))
    key = os.path.join(keys, member.name[len(".SIGN.RSA."):])
    with tempfile.TemporaryDirectory() as tmp:
        sig, ctl = os.path.join(tmp, "sig"), os.path.join(tmp, "ctl")
        open(sig, "wb").write(sig_tar.extractfile(member).read())
        open(ctl, "wb").write(parts[1])
        ok = subprocess.run(["openssl", "dgst", "-sha1", "-verify", key, "-signature", sig, ctl],
                            capture_output=True).returncode == 0
    if not ok:
        sys.exit(f"{os.path.basename(path)}: the Alpine signature does not verify")


def main():
    work = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="proot-build-"))
    os.makedirs(work, exist_ok=True)
    rootfs = sorted(glob.glob(os.path.join(RUNTIME, "alpine-minirootfs-*-armv7.tar.gz")))[-1]
    keys = os.path.join(work, "keys")
    with tarfile.open(rootfs) as tar:
        members = [m for m in tar.getmembers() if m.name.startswith("./etc/apk/keys/") and m.isfile()]
        os.makedirs(keys, exist_ok=True)
        for m in members:
            open(os.path.join(keys, os.path.basename(m.name)), "wb").write(tar.extractfile(m).read())

    sysroot = os.path.join(work, "sysroot")
    for repo, name in BUILD_PACKAGES:
        apk = fetch(ALPINE.format(repo=repo, name=name), os.path.join(work, name + ".apk"))
        verify_apk(apk, keys)
        os.makedirs(sysroot, exist_ok=True)
        subprocess.run(["tar", "-xzf", apk, "-C", sysroot], stderr=subprocess.DEVNULL, check=False)

    tarball = fetch(SOURCE[0], os.path.join(work, "proot-5.4.0.tar.gz"))
    if hashlib.sha512(open(tarball, "rb").read()).hexdigest() != SOURCE[1]:
        sys.exit("proot-5.4.0.tar.gz does not match Alpine's checksum")
    src = os.path.join(work, "proot-5.4.0")
    shutil.rmtree(src, ignore_errors=True)
    subprocess.run(["tar", "-xzf", tarball, "-C", work], check=True)
    for name in PATCHES:
        with open(os.path.join(HERE, "patches", name + ".patch"), "rb") as fh:
            subprocess.run(["patch", "-p1", "-s"], cwd=src, stdin=fh, check=True)

    cc = os.path.join(work, "zcc")
    with open(cc, "w") as fh:
        fh.write(f'#!/bin/sh\nexec zig cc {TARGET} "$@"\n')
    os.chmod(cc, 0o755)
    env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=os.path.join(work, "zig-cache"),
               ZIG_LOCAL_CACHE_DIR=os.path.join(work, "zig-cache"))
    make = ["make", "-C", os.path.join(src, "src"), f"CC={cc}", f"LD={cc}", "OBJCOPY=llvm-objcopy",
            "OBJDUMP=llvm-objdump", "STRIP=llvm-strip", "VERSION=5.4.0", f"CFLAGS=-I{sysroot}/usr/include -O2",
            f"LDFLAGS=-static -L{sysroot}/usr/lib -ltalloc", f"-j{os.cpu_count() or 2}"]
    # zig's linker has no -Ttext, which the loader needs: build its objects, link them with ld.lld
    subprocess.run(make + ["loader/loader.o", "loader/assembly.o"], env=env, check=True)
    address = subprocess.run([cc, "-E", "-dM", "-DNO_LIBC_HEADER", os.path.join(src, "src", "arch.h")],
                             env=env, capture_output=True, text=True, check=True).stdout
    address = next(line.split()[2] for line in address.splitlines() if line.split()[1:2] == ["LOADER_ADDRESS"])
    loader = os.path.join(src, "src", "loader")
    subprocess.run(["ld.lld", "-static", "-nostdlib", "--build-id=none", f"-Ttext={address}", "-z", "noexecstack",
                    "-o", os.path.join(loader, "loader"), os.path.join(loader, "loader.o"),
                    os.path.join(loader, "assembly.o")], check=True)
    subprocess.run(make + ["proot"], env=env, check=True)
    subprocess.run(["llvm-strip", "-o", OUTPUT, os.path.join(src, "src", "proot")], check=True)
    os.chmod(OUTPUT, 0o755)
    print(OUTPUT, hashlib.sha256(open(OUTPUT, "rb").read()).hexdigest())


if __name__ == "__main__":
    main()
