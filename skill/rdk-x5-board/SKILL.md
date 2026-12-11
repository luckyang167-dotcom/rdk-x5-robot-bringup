---
name: rdk-x5-board
description: Connect to the user's D-Robotics RDK X5 board and run commands on it yourself, over SSH (Host rdkx5) or the UART serial cable (/dev/ttyUSB0). Use this whenever a task has to happen ON the board rather than on the laptop - installing packages, building or launching the ROS 2 workspace (~/chuyun_ws, Yahboom/LEAP robot code), checking Wi-Fi/IP, disk, logs, boot output, services, copying files to the board - or when the user says "connect to my board", "on the board", "开发板", "RDK", "sunrise@ubuntu", or pastes board terminal output. Prefer this over asking the user to type commands into a terminal.
---

# RDK X5 board access

The board runs Ubuntu 22.04 + ROS 2 Humble (`/opt/ros/humble`, plus `/opt/tros/humble`), user `sunrise`, 8 cores, ~3 GB RAM + 4 GB swap, 32 GB SD card. The laptop runs Ubuntu 26.04 + ROS 2 **Lyrical**, so a command run on the laptop by mistake gives very different results (16 cores, `lyrical`). This mix-up happened several times when the user typed board commands into the laptop's shell, which is the main reason this skill exists: run board commands yourself with `scripts/board.py` instead of handing them to the user.

## How to connect

Everything goes through one script (path relative to this skill's folder):

```bash
python3 scripts/board.py status                      # always run first
python3 scripts/board.py run -- 'df -h /; hostname -I'
python3 scripts/board.py run --timeout 600 -- 'cd ~/chuyun_ws && ls install'
```

`run` picks SSH when it works, otherwise the serial console. Quote the whole remote command as one argument. It runs under `bash -c` with stdin closed and pagers off, and returns the remote exit code.

What the status/exit codes mean and what to do:

| Situation | What to do |
|---|---|
| ssh `OK` | Use it. File copies: `scp`/`rsync ... rdkx5:` |
| ssh `not set up` | Ask the user to run `bash scripts/setup_ssh.sh` once (it needs the board password; see "Passwords"). The laptop must be on the same network as the board. |
| ssh `not working` | The board's IP probably changed (it uses DHCP on a phone hotspot), or the laptop is on another network. Run `board.py update-ip` (reads `hostname -I` over serial), then retry. |
| exit 3, serial `NOT logged in` / `at password prompt` | The board rebooted or the login timed out. Ask the user to log in on the console (`screen /dev/ttyUSB0 <baud>`, baud from `status` or `~/.cache/rdkx5_baud`; user `sunrise`), then quit screen (Ctrl+A, K, Y) - they stay logged in. |
| exit 4, serial `busy` | A foreground command is running on the console (e.g. a long `colcon build`). Don't send Ctrl+C unless the user agrees; wait, or use SSH. |
| exit 5, port in use | `screen`/`minicom` holds the port. Ask the user to close it. |
| exit 6, nothing works / no port | Board may be off or rebooting, or the cable unplugged. `board.py tail-serial --seconds 20` while the user powers it on shows the boot log. |

The console baud rate is not fixed: the boot log came at 115200, but after a later reboot the login console ran at 921600. `board.py` probes 115200/921600/1500000, keeps the one that answers in readable text, and caches it in `~/.cache/rdkx5_baud`. If the user opens `screen` with the wrong speed they see garbage, so tell them the baud from `status`.

Serial at 921600 can drop bytes on long output (a 12-line `dpkg -l` came back with two lines missing and one mangled). For anything you will base a decision on, make the board do the checking and print a short answer (`grep -c`, `awk` filters such as "print only versions that are wrong", `md5sum`), or run the command twice and compare. Over SSH this is not a problem.

The serial console is a single shared shell: commands run there one at a time, and anything you leave running blocks it. That is why long jobs go to the background (below).

## Long-running work (builds, apt, launches)

SSH sessions end on timeout, and a foreground command on serial blocks the console. So start long jobs detached with a log, then poll:

```bash
python3 scripts/board.py run -- 'cd ~/chuyun_ws && nohup bash -c "source /opt/ros/humble/setup.bash && MAKEFLAGS=-j2 colcon build --parallel-workers 2 --continue-on-error" > ~/build.log 2>&1 & echo started'
python3 scripts/board.py run -- 'tail -n 20 ~/build.log; pgrep -f "colcon build" >/dev/null && echo RUNNING || echo DONE'
```

Use `-j2 / --parallel-workers 2` for C++ builds: 3 GB RAM runs out with more. ROS launch files and nodes that should keep running also go under `nohup ... &` (or `setsid`), with their output in a log.

## ROS environment

Non-interactive shells do not read `~/.bashrc`, so source explicitly in every command: `source /opt/ros/humble/setup.bash` and, for the robot workspace, `source ~/chuyun_ws/install/setup.bash`.

## Passwords and sudo

Never type a password yourself (board login, sudo, Wi-Fi). If a step needs one, give the user the exact command to run in their own terminal. On the current RDK OS 3.5.0 image `sudo` is already passwordless for `sunrise` (and `setup_ssh.sh` makes sure of it), so `sudo` commands work through `board.py`; check with `status` (`sudo=passwordless`). If it says `needs-password`, hand sudo commands to the user.

## Things to confirm with the user first

Ask before anything hard to undo or that moves the robot: rebooting or powering off, deleting files outside `/tmp`, changing network settings (the board could drop off the network you are using), flashing firmware, and starting nodes that publish `/cmd_vel` or drive motors/servos.

## Reporting back

Show the user the important lines of the output (not the whole log), say whether it worked, and say which transport was used if it matters (for example, "over serial, because the laptop isn't on the hotspot").
