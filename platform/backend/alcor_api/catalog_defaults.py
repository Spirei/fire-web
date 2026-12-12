"""Install missing public artwork only. Never modify a catalog record or an existing file."""

import json
import logging
import os
from pathlib import Path

from .legacy_asset_directory import LegacyAssetDirectory

CN_BROKERS = json.loads((Path(__file__).parent / "data/catalog_cn_brokers.json").read_text())


def install(directory, parts, data):
    fd = directory.root_fd()
    try:
        for part in parts[:-1]:
            try:
                os.mkdir(part, 0o755, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        try:
            with open(parts[-1], "xb", opener=lambda name, flags: os.open(name, flags, dir_fd=fd)) as stream:
                stream.write(data)
        except FileExistsError:
            pass
    finally:
        os.close(fd)


def seed_brokers(root: Path, artwork: Path):
    if not root or not root.is_dir() or not artwork.is_dir():
        return
    directory = LegacyAssetDirectory(root)
    try:
        for code, name in CN_BROKERS.items():
            source = artwork / (code + ".jpg")
            if source.is_file():
                filename = name + code.upper() + ".jpg"
                install(directory, ("asset", "broker", "CN", filename), source.read_bytes())
    except OSError:
        logging.exception("券商默认图标写入失败，请检查公共素材目录权限")
