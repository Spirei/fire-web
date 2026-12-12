"""Read-only compatibility for explicitly public uploads/asset folders.

No seeding, renaming, chmod, database writes, or traversal of private uploads.
Registered metadata and tombstones always take precedence over filename hints.
"""

import asyncio
import errno
import hashlib
import io
import json
import logging
from collections import OrderedDict
from importlib.resources import files
import os
import re
import stat
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException

# Bind verification to the inode and change time as well as size and mtime.
_VERIFIED_CACHE = OrderedDict()
_VERIFIED_CACHE_MAX = 8192


def _cache_verified(key, fingerprint, info):
    _VERIFIED_CACHE.pop(key, None)
    _VERIFIED_CACHE[key] = (fingerprint, info)
    if len(_VERIFIED_CACHE) > _VERIFIED_CACHE_MAX:
        _VERIFIED_CACHE.popitem(last=False)

from .system_asset_codec import FOLDERS
from .legacy_asset_codec import display_bytes

REGION_NAMES = json.loads(files("alcor_api").joinpath("data/asset_region_names.json").read_text())

EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "svg"}
LIMIT = 10 * 1024 * 1024
SVG_LIMIT = 2 * 1024 * 1024

MARKET_NAMES = {
    "US": "美股",
    "HK": "港股",
    "CN": "A股",
    "JP": "日股",
    "KR": "韩股",
    "SG": "新加坡",
    "UK": "英国",
    "DE": "德国",
    "FR": "法国",
    "AU": "澳大利亚",
    "CA": "加拿大",
    "IN": "印度",
    "TW": "台湾",
    "BR": "巴西",
    "SPX": "标普500",
}
MARKET_ALIASES = {label + key: key for key, label in MARKET_NAMES.items()} | {"美国US": "US"}


def public_upload_root(settings):
    # Fire keeps public uploads separate from private originals and backups.
    if settings.connections_from_environment:
        return settings.public_upload_root
    return settings.public_upload_root or settings.file_root


def market_key(stem):
    raw = stem.upper()
    if raw in MARKET_NAMES:
        return raw
    if stem in MARKET_ALIASES:
        return MARKET_ALIASES[stem]
    match = re.fullmatch(r"([A-Z]{2,3})-[a-fA-F0-9]{12,64}", stem)
    return match[1] if match and match[1] in MARKET_NAMES else raw


def filename_fields(kind, stem):
    # Match the old Web category parser, retaining each physical original.
    suffix = re.search(r"([A-Z0-9]{2,})$" if kind in ('crypto', 'metal') else r"([A-Za-z0-9][A-Za-z0-9._-]*)$", stem)
    code = (suffix[1] if suffix else stem).upper()
    name = stem[:suffix.start()].rstrip(" _-") if suffix and suffix.start() else stem
    if kind == 'flag' and name.upper() == code:
        name = REGION_NAMES.get(code, name)
    if kind == 'market':
        code = market_key(stem)
        name = MARKET_NAMES.get(code, stem)
    return code, name or stem


def parts_for(path):
    parts = path.split("/")
    if (
        len(parts) < 3
        or len(parts) > 7
        or parts[0] != "asset"
        or parts[1] not in FOLDERS
        or (parts[1] == "group" and len(parts) != 3)
        or any(not p or p.startswith(".") or "\\" in p or any(ord(c) < 32 for c in p) for p in parts)
        or Path(parts[-1]).suffix.lower().lstrip(".") not in EXTENSIONS
    ):
        raise HTTPException(404, "素材不存在")
    return parts


class LegacyAssetDirectory:
    def __init__(self, root):
        self.root = root
        self.cached = None
        self.grouped = None
        self.by_code = {}
        self.until = 0
        self.lock = asyncio.Lock()
        self.refresh_task = None
        self.refresh_error = None

    def root_fd(self):
        if self.root is None:
            raise FileNotFoundError()
        return os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def path_parts(self, path):
        return parts_for(path)

    def read_original(self, path):
        parts = self.path_parts(path)
        limit = SVG_LIMIT if Path(parts[-1]).suffix.lower() == ".svg" else LIMIT
        return self.read_parts(parts, limit)

    def read_parts(self, parts, limit):
        fd = None
        try:
            fd = self.root_fd()
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            child = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(child, "rb") as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= limit:
                    raise HTTPException(404, "素材格式或大小不受支持")
                raw = stream.read(limit + 1)
                after = os.fstat(stream.fileno())
                if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                ) or len(raw) != before.st_size:
                    raise HTTPException(409, "素材正在变化，请重新读取")
            return raw
        except (OSError, ValueError):
            raise HTTPException(404, "素材不存在或挂载不可读") from None
        finally:
            if fd is not None:
                os.close(fd)

    def open_bytes(self, path, expected=None):
        raw = self.read_original(path)
        served, media_type = display_bytes(raw, Path(path).suffix[1:])
        sha = hashlib.sha256(served).hexdigest()
        if expected is not None and (not re.fullmatch(r"[a-f0-9]{64}", expected) or expected != sha):
            raise HTTPException(404, "素材摘要不匹配")
        return {
            "media_type": media_type,
            "served_size": len(served),
            "served_sha256": sha,
            "original_size": len(raw),
            "original_sha256": hashlib.sha256(raw).hexdigest(),
        }, io.BytesIO(served)

    def scan(self):
        records = []
        inspected = 0

        def walk(fd, parents):
            nonlocal inspected
            with os.scandir(fd) as entries:
                for entry in entries:
                    inspected += 1
                    if inspected > 20000:
                        raise HTTPException(503, "目录超过扫描预算，请缩小公共素材目录")
                    if (
                        entry.name.startswith(".")
                        or "\\" in entry.name
                        or any(ord(c) < 32 for c in entry.name)
                    ):
                        continue
                    if entry.is_dir(follow_symlinks=False) and len(parents) < 6 and parents[1] != "group":
                        child = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                        try:
                            walk(child, [*parents, entry.name])
                        finally:
                            os.close(child)
                    elif (
                        entry.is_file(follow_symlinks=False)
                        and Path(entry.name).suffix.lower()[1:] in EXTENSIONS
                    ):
                        parts = [*parents, entry.name]
                        info = entry.stat(follow_symlinks=False)
                        limit = SVG_LIMIT if Path(entry.name).suffix.lower() == ".svg" else LIMIT
                        if not 0 < info.st_size <= limit:
                            continue
                        kind = parts[1]
                        # Folder and terminal ticker are filename metadata, never a security master.
                        stem = Path(entry.name).stem
                        code, name = filename_fields(kind, stem)
                        market = (
                            parts[2].upper()
                            if kind in ("stock", "broker") and len(parts) >= 4
                            else code
                            if kind == "market"
                            else ""
                        )
                        path = "/".join(parts)
                        records.append(
                            {
                                "id": "legacy-file:" + hashlib.sha256(path.encode()).hexdigest()[:32],
                                "type": kind,
                                "market": market,
                                "code": code,
                                "name": name or stem,
                                "legacyPath": "/uploads/" + quote(path, safe="/"),
                                "relativePath": path,
                                "coverage": "filename-only",
                                "readOnly": True,
                            }
                        )

        fd = None
        try:
            try:
                fd = self.root_fd()
                asset = os.open("asset", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                # An unconfigured/empty legacy root has no public directory.
                return []
            try:
                for kind in sorted(FOLDERS):
                    try:
                        child = os.open(kind, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=asset)
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                            continue  # Never follow a symlink or another special node.
                        raise
                    try:
                        walk(child, ["asset", kind])
                    finally:
                        os.close(child)
            finally:
                os.close(asset)
        except OSError:
            raise HTTPException(503, "公共素材目录不可读，请核对 uploads 挂载权限") from None
        finally:
            if fd is not None:
                os.close(fd)
        return sorted(records, key=lambda r: (r["type"], r["market"], r["code"], r["relativePath"]))

    async def inventory(self):
        if time.monotonic() >= self.until and self.refresh_task is None:
            self.refresh_task = asyncio.create_task(self._refresh())
        if self.cached is None and self.refresh_task is not None:
            # A cancelled HTTP request must not detach the filesystem thread and
            # start another full scan when a second caller arrives.
            await asyncio.shield(self.refresh_task)
        if self.cached is None:
            raise HTTPException(503, self.refresh_error or "公共素材目录暂不可读")
        return self.cached

    async def _refresh(self):
        try:
            self.cached, self.grouped, self.by_code = await asyncio.to_thread(self.scan_grouped)
            self.refresh_error = None
        except Exception as exc:
            self.refresh_error = exc.detail if isinstance(exc, HTTPException) else "公共素材目录暂不可读"
            logging.getLogger(__name__).warning("legacy_asset_inventory_refresh_failed type=%s", type(exc).__name__)
        finally:
            # Keep the last good snapshot and use the normal refresh interval
            # for retries, including when the first scan failed.
            self.until = time.monotonic() + 5
            self.refresh_task = None

    async def entries(self):
        await self.inventory()
        return self.grouped

    def scan_grouped(self):
        files = self.scan()
        by_stem = {}
        for row in files:
            parent, _, filename = row["relativePath"].rpartition("/")
            stem = os.path.splitext(filename)[0].lower()
            by_stem[parent, stem] = row
        groups = {}
        for row in files:
            parent, _, filename = row["relativePath"].rpartition("/")
            stem = os.path.splitext(filename)[0].lower()
            peer = by_stem.get((parent, stem[:-5])) if stem.endswith("-dark") else None
            key_row = peer or row
            key = (key_row["type"], key_row["market"], key_row["code"])
            groups.setdefault(key, []).append({**row, "darkVariant": peer is not None})
        entries = []
        for (kind, market, code), variants in groups.items():
            variants.sort(
                key=lambda r: (
                    r["darkVariant"],
                    os.path.splitext(os.path.basename(r["relativePath"]))[0].upper() != code,
                    r["relativePath"],
                )
            )
            primary = variants[0]
            name = next(
                (r["name"] for r in variants if not r["darkVariant"] and r["name"].upper() != r["code"]),
                primary["name"],
            )
            identity = primary['id'] if kind == 'card' else 'legacy-file:' + hashlib.sha256(('logical:' + kind + '\0' + market + '\0' + code).encode()).hexdigest()[:32]
            entries.append({**primary, "id": identity, "code": code, "name": name, "fileVariants": variants})
        # A market may share flag bytes, but has its own identity for edits and removal.
        flags = {row["code"]: row for row in entries if row["type"] == "flag"}
        markets = {row["market"] for row in entries if row["type"] == "market"}
        for code, name in MARKET_NAMES.items():
            flag = flags.get("GB" if code == "UK" else code)
            if flag and code not in markets and code != "SPX":
                entries.append({**flag, "type": "market", "market": code, "code": code,
                                "name": name, "id": "market:" + code})
        for row in entries:
            if row["type"] == "broker" and row["market"] == "CN":
                row["brokerMarkets"] = ["CN"]
        entries.sort(key=lambda r: (r["type"], r["market"], r["code"]))
        by_code = {}
        for index, row in enumerate(entries):
            market = row["market"] if row["type"] == "stock" else ""
            by_code.setdefault((row["type"], market, row["code"]), []).append((index, row))
        return files, entries, by_code

    async def matching(self, kind, market, codes):
        await self.entries()
        market = market if kind == "stock" else ""
        matches = [item for code in set(codes) for item in self.by_code.get((kind, market, code), ())]
        return [row for _, row in sorted(matches)]

    def stat_bytes(self, relative_path):
        parts = self.path_parts(relative_path)
        fd = None
        try:
            fd = self.root_fd()
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            child = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                info = os.fstat(child)
                if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
                    raise ValueError()
                return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
            finally:
                os.close(child)
        finally:
            if fd is not None:
                os.close(fd)

    async def project(self, row, budget):
        result = {k: v for k, v in row.items() if k not in ("relativePath", "fileVariants", "darkVariant")}
        variants = []
        for variant in row.get("fileVariants", [row]):
            item = {"path": variant["legacyPath"], "dark": variant.get("darkVariant", False)}
            key = (str(self.root), variant["relativePath"])
            try:
                fingerprint = await asyncio.to_thread(self.stat_bytes, variant["relativePath"])
            except (OSError, ValueError):
                fingerprint = None
            cached = _VERIFIED_CACHE.get(key)
            if cached is not None and cached[0] == fingerprint:
                info = cached[1]
            else:
                info = None
                if fingerprint is not None:
                    try:
                        image, stream = await asyncio.to_thread(self.open_bytes, variant["relativePath"])
                        stream.close()
                        budget["bytes"] += image["served_size"]
                        if budget["bytes"] > 64 * 1024 * 1024:
                            raise HTTPException(503, "素材校验超过读取预算，请缩小分页")
                        info = image
                    except HTTPException as exc:
                        if exc.status_code == 503:
                            raise
                    except (OSError, ValueError):
                        info = None
                _cache_verified(key, fingerprint, info)
            if info is not None:
                item.update(
                    imageUrl=variant["legacyPath"] + "?sha256=" + info["served_sha256"],
                    originalSha256=info["original_sha256"],
                    imageState="read-only-original",
                )
            else:
                item.update(imageUrl=None, imageState="unavailable-or-unsafe")
            variants.append(item)
        primary = variants[0]
        dark = next((v for v in variants if v["dark"] and v.get("imageUrl")), None)
        result.update(
            imageUrl=primary.get("imageUrl"),
            imageUrlDark=dark["imageUrl"] if dark else None,
            originalSha256=primary.get("originalSha256"),
            imageState=primary["imageState"],
            fileVariants=variants,
        )
        return result


class LegacyCelebPortraits(LegacyAssetDirectory):
    """Read a named public portrait from the existing uploads mount; never enumerate or write."""
    def path_parts(self, path):
        if not re.fullmatch(r"celebs/[A-Za-z0-9][A-Za-z0-9_-]{0,150}\.(?:png|jpg|jpeg|webp|gif)", path):
            raise HTTPException(404, "人物图片路径无效")
        return path.split("/")
