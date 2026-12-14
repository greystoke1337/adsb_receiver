---
name: Pi Deploy Method
description: How to get files onto the Pi — key auth via `ssh piproxy`, scp or paramiko, no heredocs
type: feedback
---

Key-based SSH works: `ssh piproxy` (user `pi`, key `~/.ssh/pi_proxy`, defined in `~/.ssh/config`). Use scp or paramiko with that key; never store the Pi password in this repo.

**Why:** heredocs break on single quotes in Python source, and PowerShell 5.1 strips embedded double quotes from ssh arguments.

**How to apply:** When deploying updated scripts:
1. Write the file locally in the repo (`tft_display.py`)
2. `scp tft_display.py piproxy:/tmp/tft_display.py`, then `python3 -m py_compile` it on the Pi and copy to `/home/pi/tft_display.py`
3. `sudo systemctl restart tft-display`

For multi-line remote commands, pipe a script file to `bash -s` instead of quoting it inline.
