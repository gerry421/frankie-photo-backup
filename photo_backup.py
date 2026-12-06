#!/usr/bin/env python3
"""Back up mounted camera cards to a network share."""

import argparse
import hashlib
import logging
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time


LOG = logging.getLogger("photo-backup")
TEMP_PREFIX = ".photo-backup-"
CHUNK_SIZE = 1024 * 1024


def read_config(path):
    values = {}
    with open(path, encoding="utf-8") as file:
        for number, line in enumerate(file, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if not separator or not re.fullmatch(r"[A-Z_][A-Z_0-9]*", key.strip()):
                raise ValueError(f"{path}:{number}: expected KEY=value")
            parts = shlex.split(value, comments=True)
            if len(parts) > 1:
                raise ValueError(f"{path}:{number}: expected a single value")
            values[key.strip()] = parts[0] if parts else ""

    return values


def parse_config(values):
    try:
        if not values["BACKUP_DESTINATION"] or not values["BACKUP_MOUNT"]:
            raise ValueError("BACKUP_DESTINATION and BACKUP_MOUNT must not be empty")
        destination = Path(values["BACKUP_DESTINATION"]).expanduser().resolve()
        mount = Path(values["BACKUP_MOUNT"]).expanduser().resolve()
    except KeyError as error:
        raise ValueError(f"missing configuration: {error.args[0]}") from error
    roots = [Path(root).expanduser().resolve() for root in
             values.get("MEDIA_ROOTS", "/media:/run/media").split(os.pathsep) if root]
    interval = float(values.get("POLL_INTERVAL", "10"))
    if not roots or not 0 < interval < float("inf"):
        raise ValueError("MEDIA_ROOTS must not be empty and POLL_INTERVAL must be positive")
    if mount == Path("/") or not destination.is_relative_to(mount):
        raise ValueError("BACKUP_DESTINATION must be inside a non-root BACKUP_MOUNT")
    return destination, mount, roots, interval


def load_config(path):
    return parse_config(read_config(path))


def setup_config(path):
    path = Path(path)
    try:
        values = read_config(path)
    except FileNotFoundError:
        values = {}

    missing = [key for key in ("BACKUP_MOUNT", "BACKUP_DESTINATION")
               if not values.get(key)]
    if not missing:
        return parse_config(values)
    if not sys.stdin.isatty():
        raise ValueError(
            f"missing configuration: {', '.join(missing)}; "
            f"run interactively to set up {path}, or create the configuration file"
        )

    prompts = {
        "BACKUP_MOUNT": "Backup share mountpoint",
        "BACKUP_DESTINATION": "Backup directory on the share",
    }
    new_values = {}
    for key in missing:
        try:
            value = input(f"{prompts[key]}: ").strip()
        except EOFError as error:
            raise ValueError("setup cancelled: input ended") from error
        if not value:
            raise ValueError(f"{key} must not be empty")
        new_values[key] = value
    values.update(new_values)
    config = parse_config(values)

    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    with path.open("a", encoding="utf-8") as file:
        if existing and not existing.endswith("\n"):
            file.write("\n")
        for key, value in new_values.items():
            file.write(f"{key}={shlex.quote(value)}\n")
    LOG.info("Saved configuration to %s", path)
    return config


def mounts():
    """Return mount IDs and paths from Linux mountinfo, decoding escaped paths."""
    result = []
    with open("/proc/self/mountinfo", encoding="utf-8") as file:
        for line in file:
            fields = line.split()
            path = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[4])
            result.append((fields[0], Path(path)))
    return result


def check_destination(destination, mount):
    if not any(path == mount for _, path in mounts()):
        raise RuntimeError(f"backup mount is not mounted: {mount}")
    if not destination.is_dir() or not destination.resolve().is_relative_to(mount):
        raise RuntimeError(f"backup destination is unavailable: {destination}")


def ensure_destination(destination, mount):
    if not any(path == mount for _, path in mounts()):
        LOG.info("Backup mount %s is not mounted; attempting to mount it", mount)
        try:
            result = subprocess.run(
                ["mount", "--", str(mount)], stdin=subprocess.DEVNULL,
                capture_output=True, text=True, check=False, timeout=30
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f"could not mount backup share {mount}: {error}") from error
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip() or f"exit status {result.returncode}"
            raise RuntimeError(f"could not mount backup share {mount}: {detail}")
        if not any(path == mount for _, path in mounts()):
            raise RuntimeError(f"mount command succeeded but backup mount is not mounted: {mount}")
        LOG.info("Mounted backup share: %s", mount)
    check_destination(destination, mount)


def camera_cards(roots, backup_mount):
    for mount_id, path in mounts():
        if path.is_relative_to(backup_mount) or not any(path.is_relative_to(root) for root in roots):
            continue
        try:
            for child in path.iterdir():
                if child.name.lower() == "dcim" and child.is_dir() and not child.is_symlink():
                    yield (mount_id, path, child), child
        except OSError as error:
            LOG.warning("Cannot inspect mount %s: %s", path, error)


def walk_files(root):
    def onerror(error):
        raise error

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
        base = Path(directory)
        dirs[:] = [name for name in dirs if not (base / name).is_symlink()]
        for name in files:
            path = base / name
            if stat.S_ISREG(path.lstat().st_mode):
                yield path


def digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(CHUNK_SIZE), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def safe_directory(root, relative):
    directory = root
    for part in relative.parts:
        directory = directory / part
        if directory.is_symlink():
            raise RuntimeError(f"refusing destination symlink: {directory}")
        directory.mkdir(exist_ok=True)
    return directory


def backup_card(card, destination, mount):
    check_destination(destination, mount)
    backup_root = safe_directory(destination, Path("DCIM"))
    partial_root = safe_directory(destination, Path(".photo-backup-partial"))
    for path in partial_root.iterdir():
        if path.name.startswith(TEMP_PREFIX) and not path.is_dir():
            path.unlink()
    known = {digest(path) for path in walk_files(backup_root)}
    for source in walk_files(card):
        check_destination(destination, mount)
        before = source.stat()
        checksum = digest(source)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise RuntimeError(f"source changed while reading: {source}")
        if checksum in known:
            LOG.info("Already backed up: %s", source)
            continue

        relative = source.relative_to(card)
        directory = safe_directory(destination, Path("DCIM") / relative.parent)
        target = directory / relative.name
        if target.exists() or target.is_symlink():
            target = directory / f"{source.stem}-{checksum}{source.suffix}"
            number = 1
            while target.exists() or target.is_symlink():
                target = directory / f"{source.stem}-{checksum}-{number}{source.suffix}"
                number += 1

        fd, temporary = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=partial_root)
        try:
            with os.fdopen(fd, "wb") as output, source.open("rb") as input_file:
                shutil.copyfileobj(input_file, output, CHUNK_SIZE)
                output.flush()
                os.fsync(output.fileno())
            if digest(Path(temporary)) != checksum:
                raise RuntimeError(f"copy verification failed: {source}")
            check_destination(destination, mount)
            os.replace(temporary, target)
            known.add(checksum)
            LOG.info("Backed up %s to %s", source, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", default=".env", help="configuration file (default: .env)")
    parser.add_argument("--once", action="store_true", help="scan once, then exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        destination, mount, roots, interval = setup_config(args.env)
    except (OSError, ValueError) as error:
        LOG.error("Configuration error: %s", error)
        return 1

    completed = set()
    while True:
        failed = False
        try:
            cards = list(camera_cards(roots, mount))
            completed.intersection_update(key for key, _ in cards)
            ensure_destination(destination, mount)
            for key, card in cards:
                if key in completed:
                    continue
                try:
                    backup_card(card, destination, mount)
                    completed.add(key)
                    LOG.info("Backup complete: %s", card)
                except (OSError, RuntimeError) as error:
                    failed = True
                    LOG.error("Backup failed for %s; will retry: %s", card, error)
        except (OSError, RuntimeError) as error:
            failed = True
            LOG.error("Backup unavailable; will retry: %s", error)
        if args.once:
            return 1 if failed else 0
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
