import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from unittest import mock

import photo_backup


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.card = self.root / "media" / "card" / "DCIM"
        self.card.mkdir(parents=True)
        self.mount = self.root / "share"
        self.destination = self.mount / "photos"
        self.destination.mkdir(parents=True)
        self.mounts = [("1", self.card.parent), ("2", self.mount)]
        patcher = mock.patch("photo_backup.mounts", side_effect=lambda: self.mounts)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_detects_mounted_cards_not_plain_directories(self):
        unmounted = self.root / "media" / "other" / "DCIM"
        unmounted.mkdir(parents=True)
        cards = list(photo_backup.camera_cards([self.root / "media"], self.mount))
        self.assertEqual([card for _, card in cards], [self.card])

    def test_deduplicates_content_and_preserves_name_collisions(self):
        (self.card / "image.jpg").write_bytes(b"first")
        (self.card / "copy.jpg").write_bytes(b"first")
        photo_backup.backup_card(self.card, self.destination, self.mount)
        files = list((self.destination / "DCIM").iterdir())
        self.assertEqual(len(files), 1)

        # A new card can reuse a camera filename for different content.
        original_name = files[0].name
        (self.card / original_name).write_bytes(b"second")
        photo_backup.backup_card(self.card, self.destination, self.mount)
        self.assertEqual(sorted(path.read_bytes() for path in (self.destination / "DCIM").iterdir()),
                         [b"first", b"second"])
        photo_backup.backup_card(self.card, self.destination, self.mount)
        self.assertEqual(len(list((self.destination / "DCIM").iterdir())), 2)

    def test_existing_backups_are_hashed_once_and_then_indexed(self):
        (self.card / "a.jpg").write_bytes(b"aaaa")
        photo_backup.backup_card(self.card, self.destination, self.mount)
        (self.destination / photo_backup.INDEX_NAME).unlink()
        real_digest = photo_backup.digest
        with mock.patch("photo_backup.digest", side_effect=real_digest) as spy:
            photo_backup.backup_card(self.card, self.destination, self.mount)
            self.assertEqual(spy.call_count, 2)  # rebuilt index + duplicate check
        with mock.patch("photo_backup.digest", side_effect=real_digest) as spy:
            photo_backup.backup_card(self.card, self.destination, self.mount)
            self.assertEqual(spy.call_count, 1)  # index reused; only duplicate check
        self.assertEqual(len(list((self.destination / "DCIM").iterdir())), 1)

    def test_new_files_are_hashed_while_copying_not_read_twice(self):
        (self.card / "new.jpg").write_bytes(b"brand new content")
        photo_backup.backup_card(self.card, self.destination, self.mount)
        (self.card / "another.jpg").write_bytes(b"different length content!")
        with mock.patch("photo_backup.digest", side_effect=photo_backup.digest) as spy:
            photo_backup.backup_card(self.card, self.destination, self.mount)
            checked = [call.args[0] for call in spy.call_args_list]
        self.assertNotIn(self.card / "another.jpg", checked)
        self.assertEqual(len(list((self.destination / "DCIM").iterdir())), 2)

    def test_changed_backup_file_is_rehashed(self):
        (self.card / "a.jpg").write_bytes(b"original")
        photo_backup.backup_card(self.card, self.destination, self.mount)
        copied = self.destination / "DCIM" / "a.jpg"
        copied.write_bytes(b"tampered contents")
        (self.card / "b.jpg").write_bytes(b"original")
        # The damaged copy no longer matches, so the card file is backed up again.
        photo_backup.backup_card(self.card, self.destination, self.mount)
        self.assertEqual(sorted(p.read_bytes() for p in (self.destination / "DCIM").iterdir()),
                         [b"original", b"tampered contents"])

    def test_corrupt_index_is_ignored(self):
        (self.card / "a.jpg").write_bytes(b"aaaa")
        photo_backup.backup_card(self.card, self.destination, self.mount)
        (self.destination / photo_backup.INDEX_NAME).write_text("{not json")
        with self.assertLogs("photo-backup", level="WARNING"):
            photo_backup.backup_card(self.card, self.destination, self.mount)
        self.assertEqual(len(list((self.destination / "DCIM").iterdir())), 1)

    def test_interrupted_copy_is_removed_and_retry_resumes(self):
        (self.card / "one.jpg").write_bytes(b"one")
        (self.card / "two.jpg").write_bytes(b"two")
        original_copy = photo_backup.shutil.copyfileobj
        calls = 0

        def fail_second(source, target, length):
            nonlocal calls
            calls += 1
            if calls == 2:
                target.write(b"partial")
                raise OSError("share disconnected")
            return original_copy(source, target, length)

        with mock.patch("photo_backup.shutil.copyfileobj", side_effect=fail_second):
            with self.assertRaises(OSError):
                photo_backup.backup_card(self.card, self.destination, self.mount)
        self.assertEqual(len(list((self.destination / "DCIM").iterdir())), 1)
        self.assertEqual(list((self.destination / ".photo-backup-partial").iterdir()), [])
        photo_backup.backup_card(self.card, self.destination, self.mount)
        self.assertEqual(sorted(path.read_bytes() for path in (self.destination / "DCIM").iterdir()),
                         [b"one", b"two"])

    def test_refuses_missing_mount_and_destination_symlink(self):
        (self.card / "photo.jpg").write_bytes(b"photo")
        self.mounts = [("1", self.card.parent)]
        with self.assertRaisesRegex(RuntimeError, "not mounted"):
            photo_backup.backup_card(self.card, self.destination, self.mount)
        self.mounts.append(("2", self.mount))
        (self.destination / "DCIM").symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            photo_backup.backup_card(self.card, self.destination, self.mount)

    def test_source_symlinks_are_not_followed(self):
        (self.card / "link.jpg").symlink_to(self.root / "outside.jpg")
        (self.root / "outside.jpg").write_bytes(b"outside")
        photo_backup.backup_card(self.card, self.destination, self.mount)
        self.assertEqual(list((self.destination / "DCIM").iterdir()), [])

    def test_config_and_once(self):
        config = self.root / "config.env"
        config.write_text(f'BACKUP_MOUNT="{self.mount}"\n'
                          f'BACKUP_DESTINATION="{self.destination}"\n'
                          f'MEDIA_ROOTS="{self.root / "media"}"\nPOLL_INTERVAL=1\n')
        (self.card / "image.jpg").write_bytes(b"photo")
        self.assertEqual(photo_backup.main(["--env", str(config), "--once"]), 0)
        self.assertEqual((self.destination / "DCIM" / "image.jpg").read_bytes(), b"photo")
        self.mounts.pop()
        with mock.patch("photo_backup.subprocess.run",
                        return_value=CompletedProcess([], 1, "", "permission denied")):
            self.assertEqual(photo_backup.main(["--env", str(config), "--once"]), 1)

    def test_setup_creates_config_and_preserves_partial_settings(self):
        config = self.root / "config.env"
        config.write_text(f'# existing settings\nBACKUP_MOUNT={self.mount}\n'
                          'BACKUP_DESTINATION=\nPOLL_INTERVAL=3')
        destination = self.mount / "photo backups"
        with mock.patch("photo_backup.sys.stdin.isatty", return_value=True), \
             mock.patch("builtins.input", return_value=str(destination)):
            parsed = photo_backup.setup_config(config)
        self.assertEqual(parsed[:2], (destination, self.mount))
        self.assertEqual(parsed[3], 3)
        self.assertIn("# existing settings", config.read_text())
        self.assertEqual(photo_backup.load_config(config), parsed)

        config.unlink()
        with mock.patch("photo_backup.sys.stdin.isatty", return_value=True), \
             mock.patch("builtins.input", side_effect=[str(self.mount), str(destination)]):
            self.assertEqual(photo_backup.setup_config(config)[:2], (destination, self.mount))
        self.assertEqual(photo_backup.load_config(config)[:2], (destination, self.mount))

    def test_setup_requires_terminal_and_does_not_save_invalid_values(self):
        config = self.root / "config.env"
        with mock.patch("photo_backup.sys.stdin.isatty", return_value=False):
            with self.assertRaisesRegex(ValueError, "run interactively"):
                photo_backup.setup_config(config)
        self.assertFalse(config.exists())
        with mock.patch("photo_backup.sys.stdin.isatty", return_value=True), \
             mock.patch("builtins.input", side_effect=[str(self.mount), str(self.root / "outside")]):
            with self.assertRaisesRegex(ValueError, "inside"):
                photo_backup.setup_config(config)
        self.assertFalse(config.exists())

    def test_mount_is_attempted_and_verified(self):
        self.mounts.pop()

        def mount_share(*args, **kwargs):
            self.mounts.append(("2", self.mount))
            return CompletedProcess(args[0], 0, "", "")

        with mock.patch("photo_backup.subprocess.run", side_effect=mount_share) as run:
            photo_backup.ensure_destination(self.destination, self.mount)
        self.assertEqual(run.call_args.args[0], ["mount", "--", str(self.mount)])
        with mock.patch("photo_backup.subprocess.run") as run:
            photo_backup.ensure_destination(self.destination, self.mount)
            run.assert_not_called()

        self.mounts.pop()
        with mock.patch("photo_backup.subprocess.run",
                        return_value=CompletedProcess([], 0, "", "")):
            with self.assertRaisesRegex(RuntimeError, "not mounted"):
                photo_backup.ensure_destination(self.destination, self.mount)

    def test_mount_failures_are_reported_without_cards(self):
        config = self.root / "config.env"
        config.write_text(f"BACKUP_MOUNT={self.mount}\nBACKUP_DESTINATION={self.destination}\n")
        self.mounts = []
        with mock.patch("photo_backup.subprocess.run",
                        return_value=CompletedProcess([], 1, "", "permission denied")), \
             self.assertLogs("photo-backup", level="ERROR") as logs:
            self.assertEqual(photo_backup.main(["--env", str(config), "--once"]), 1)
        self.assertIn("permission denied", "\n".join(logs.output))
        with mock.patch("photo_backup.subprocess.run",
                        side_effect=TimeoutExpired("mount", 30)):
            with self.assertRaisesRegex(RuntimeError, "could not mount"):
                photo_backup.ensure_destination(self.destination, self.mount)


if __name__ == "__main__":
    unittest.main()
