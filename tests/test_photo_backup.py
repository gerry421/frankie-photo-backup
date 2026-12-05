import tempfile
import unittest
from pathlib import Path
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
        self.assertEqual(photo_backup.main(["--env", str(config), "--once"]), 1)


if __name__ == "__main__":
    unittest.main()
