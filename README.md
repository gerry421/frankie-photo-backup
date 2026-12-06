# frankie-photo-backup

Automatically back up mounted camera cards to a network share on Raspberry Pi
Desktop. Python 3.9 or later is required; there are no external Python packages.

## Setup on a Raspberry Pi

These instructions use an **SMB/CIFS network share** (for example, a Windows
or NAS shared folder) as the backup drive. They do not configure an NFS share
or a directly attached USB drive; those need their own system mount
configuration. You need:

- A Raspberry Pi with Raspberry Pi OS Desktop, a user account with `sudo`
  access, an internet connection, and a card reader.
- A reachable SMB server, the share name, and a share account with permission
  to create and modify files. The server must already have the share enabled.
- The server's IP address or resolvable hostname. In the example below,
  `192.168.1.50` is the server and `photos` is the share; replace both with
  your own values. `/mnt/photos` is the local mountpoint.

If starting with a blank Pi, install Raspberry Pi OS Desktop using Raspberry Pi
Imager, configure your user and network, boot the Pi, and sign in. Open a
terminal on the desktop and run the following commands as your normal user.

### 1. Install prerequisites and clone

```sh
sudo apt update
sudo apt install -y git python3 cifs-utils
python3 --version
git clone https://github.com/gerry421/frankie-photo-backup.git
cd frankie-photo-backup
```

Python must be version 3.9 or later. No additional Python packages are needed.
If the clone directory already exists, use that existing checkout rather than
running `git clone` again.

### 2. Configure and mount the share

1. Create a mountpoint and a root-only directory for the share credentials:

   ```sh
   sudo mkdir -p /mnt/photos
   sudo install -d -m 700 /etc/frankie-photo-backup
   sudo touch /etc/frankie-photo-backup/smb-credentials
   sudo chmod 600 /etc/frankie-photo-backup/smb-credentials
   sudo nano /etc/frankie-photo-backup/smb-credentials
   ```

2. In the editor, enter the **share account** username and password, replacing
   the example values. Add `domain=YOUR_DOMAIN` on another line only if your
   server requires it:

   ```text
   username=YOUR_SHARE_USERNAME
   password=YOUR_SHARE_PASSWORD
   ```

   Save with Ctrl+O, Enter, then exit with Ctrl+X. This file contains a
   password: keep it root-only and do not put it in the repository.

3. Find the numeric user and group IDs of the account that will run the
   backup:

   ```sh
   id -u
   id -g
   ```

4. Open the mount configuration:

   ```sh
   sudo nano /etc/fstab
   ```

   Add **one line** at the end, replacing the server, share, `YOUR_UID`, and
   `YOUR_GID` with your own values from above:

   ```text
   //192.168.1.50/photos /mnt/photos cifs credentials=/etc/frankie-photo-backup/smb-credentials,uid=YOUR_UID,gid=YOUR_GID,_netdev,nofail 0 0
   ```

   Save with Ctrl+O, Enter, and exit with Ctrl+X. `uid` and `gid` map ownership
   to your Pi account; the share account must still have write permission on
   the server. `_netdev` marks this as a network mount; `nofail` lets the Pi
   boot if the share is unavailable. Correct any errors in this entry before
   rebooting. For paths containing spaces, use the appropriate fstab escapes.

5. Reload the mount configuration, mount it, and verify the **exact**
   mountpoint:

   ```sh
   sudo systemctl daemon-reload
   sudo mount /mnt/photos
   findmnt -M /mnt/photos
   ```

   `findmnt` should show `/mnt/photos`, the intended server/share, and type
   `cifs`. If mounting fails or the output is missing or incorrect, fix that
   before continuing; do not write backups into the unmounted directory.
   The fstab entry makes the system attempt the mount on subsequent boots.
   If the network or server is not ready at boot, mount it again with
   `sudo mount /mnt/photos` when available.

6. Only after verifying the mount, create the backup directory as your normal
   user and check that you can write to it:

   ```sh
   mountpoint -q /mnt/photos && mkdir -p /mnt/photos/camera-backups && \
     python3 -c 'import tempfile; f = tempfile.NamedTemporaryFile(dir="/mnt/photos/camera-backups"); f.write(b"test"); f.flush(); f.close()'
   ```

   If either command fails, check the mount and share permissions before
   proceeding. The temporary file is removed by Python when it closes.

### 3. Configure and run the backup

From the cloned repository directory, start the script:

```sh
cd ~/frankie-photo-backup
python3 photo_backup.py
```

On the first run, enter `/mnt/photos` for **Backup share mountpoint** and
`/mnt/photos/camera-backups` for **Backup directory on the share**. Adjust
these if you used different paths. The script saves the answers in `.env` in
the current directory. Existing settings are preserved when it fills in missing
required values.

Alternatively, create `.env` before starting the script, particularly for
unattended use:

```dotenv
BACKUP_MOUNT="/mnt/photos"
BACKUP_DESTINATION="/mnt/photos/camera-backups"
# Optional: colon-separated roots containing desktop-mounted cards
MEDIA_ROOTS="/media:/run/media"
POLL_INTERVAL=10
```

`BACKUP_MOUNT` must be the actual mountpoint, not just a directory on it.
`BACKUP_DESTINATION` must already exist and be that mountpoint or a directory
inside it. The env file accepts `KEY=value` lines with optional shell-style
quotes; it does not execute shell commands or expand environment variables.
Use `--env /path/to/config.env` to choose another config file. Without a
terminal, missing settings are reported rather than prompted for.

Leave the terminal and script running, insert a camera card, and let the
desktop mount it. Wait for the `Backup complete` message, then check
`/mnt/photos/camera-backups/DCIM` for the files before safely ejecting the card.
Stop the script with Ctrl+C. Start it again after a reboot; it is not installed
as an automatic startup service.

For a single scan instead, insert and mount the card first, then run:

```sh
python3 photo_backup.py --once
```

It exits with status 1 if the destination is unavailable or a backup fails.
A successful scan does not guarantee a card was detected: check for the
`Backup complete` message.

### Mount troubleshooting

If the share is missing, the script attempts `mount /mnt/photos` using the
permissions of the user running it; it does not use `sudo`. A standard
root-managed CIFS mount may require the manual `sudo mount /mnt/photos` step
above. Mount failures are logged and retried on the next poll; configure a
user-permitted system mount separately if you need the script itself to
remount it. The script does not configure the share or create the destination.

If the mount or write check fails, verify network connectivity, the server and
share name, credentials, server-side write permissions, and the fstab entry.
Use `findmnt -M /mnt/photos` to confirm the mount; if the card is not detected,
check that the desktop mounted it under `/media` or `/run/media`, or set
`MEDIA_ROOTS` to include its mount's parent directory.

The desktop must mount the card first. The script checks mounted filesystems
under the media roots for a top-level `DCIM` directory, and copies all regular
files beneath it to `BACKUP_DESTINATION/DCIM`, preserving subdirectories.
Symbolic links are not followed. It never deletes or changes card files.

Duplicates are detected by SHA-256 content across the backup's `DCIM` tree.
To avoid re-reading the whole backup over the network on every run, checksums
of existing backup files are cached in `BACKUP_DESTINATION/.photo-backup-index.json`,
keyed by size and modification time. Only new or changed backup files are
re-hashed. A card file is read for a duplicate check only when its size matches
a file already backed up; otherwise it is hashed while it is copied, so each new
file is read from the card once. The index is a cache: if it is missing or
unreadable it is rebuilt (slowly, once) and nothing is lost.
When different files have the same relative name, both are retained, with a
checksum added to the new name. Copies are verified before being published.
If a card or share becomes unavailable, completed files remain in place and
the script retries on the next poll; a later run also resumes by comparing
content. Temporary files left by an interrupted process are cleaned on retry.
Wait for the “Backup complete” log message before removing a card. A card is
processed once per insertion; reinsert it to pick up files added afterwards.
Run only one instance against a given destination at a time.

Run the focused checks with `python3 -m unittest discover -s tests`.
