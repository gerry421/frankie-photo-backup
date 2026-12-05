# frankie-photo-backup

Automatically back up mounted camera cards to a network share on Raspberry Pi
Desktop. Python 3.9 or later is required; there are no external Python packages.

## Setup

1. Mount the network share using the desktop or your system's normal mount
   configuration. Create the backup directory on that share first.
2. Create a `.env` file in the directory from which you run the script:

   ```dotenv
   BACKUP_MOUNT="/mnt/photos"
   BACKUP_DESTINATION="/mnt/photos/camera-backups"
   # Optional: colon-separated roots containing desktop-mounted cards
   MEDIA_ROOTS="/media:/run/media"
   POLL_INTERVAL=10
   ```

   `BACKUP_MOUNT` must be the actual mountpoint of the network share, not just
   a directory on it. `BACKUP_DESTINATION` must be that mountpoint or a
   directory inside it. The script refuses to copy when the mount is missing,
   preventing backups from silently going to an unmounted local directory.
   The env file accepts `KEY=value` lines with optional shell-style quotes; it
   does not execute shell commands or expand environment variables.
3. Run `python3 photo_backup.py` and leave it running while inserting cards.
   Use `--env /path/to/config.env` to choose another config file, or `--once`
   for a single scan (exit status 1 if a backup fails).

The desktop must mount the card first. The script checks mounted filesystems
under the media roots for a top-level `DCIM` directory, and copies all regular
files beneath it to `BACKUP_DESTINATION/DCIM`, preserving subdirectories.
Symbolic links are not followed. It never deletes or changes card files.

Duplicates are detected by SHA-256 content across the backup's `DCIM` tree.
When different files have the same relative name, both are retained, with a
checksum added to the new name. Copies are verified before being published.
If a card or share becomes unavailable, completed files remain in place and
the script retries on the next poll; a later run also resumes by comparing
content. Temporary files left by an interrupted process are cleaned on retry.
Wait for the “Backup complete” log message before removing a card. A card is
processed once per insertion; reinsert it to pick up files added afterwards.
Run only one instance against a given destination at a time.

Run the focused checks with `python3 -m unittest discover -s tests`.
