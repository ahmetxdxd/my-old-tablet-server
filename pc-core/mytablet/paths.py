"""Where things live: the repository, bundled data files and payloads."""

import os

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(PACKAGE_DIR, "data")
REPO_ROOT = os.path.dirname(os.path.dirname(PACKAGE_DIR))
LAUNCHER = os.path.join(REPO_ROOT, "pc-core", "tablet.py")


def repo_path(*parts):
    return os.path.join(REPO_ROOT, *parts)


def data_path(name):
    return os.path.join(DATA_DIR, name)
