#!/usr/bin/env python3
"""Run commands on the RDK X5 board over SSH (preferred) or the UART serial console.

Usage:
  board.py status                      which transports work, IP, sudo, ROS
  board.py run [--via auto|ssh|serial] [--timeout S] [--kill-on-timeout] -- CMD
  board.py update-ip [IP]              write the board IP into ~/.ssh/config (Host rdkx5)
  board.py tail-serial [--seconds S]   print raw console output (e.g. boot log)

Exit codes: the remote command's own exit code, or
  3 serial console not logged in (user must log in)   4 serial shell busy (not at a prompt)
  5 serial port in use by another program            6 no transport available
  124 timed out (command may still be running on the board)
"""
import argparse, base64, glob, os, re, secrets, subprocess, sys, time

HOST = "rdkx5"
SSH_CONFIG = os.path.expanduser("~/.ssh/config")
KEY = os.path.expanduser("~/.ssh/id_ed25519_rdkx5")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Za-z0-9]|\x1b[=>]")
PROMPT = re.compile(r"[\w.-]+@[\w.-]+:[^\n]*[$#]\s*$")
LOGIN = re.compile(r"login:\s*$")
PASSWORD = re.compile(r"[Pp]assword[^\n:]*:\s*$")
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]


def clean(raw: bytes) -> str:
    return ANSI.sub("", raw.decode("utf-8", "replace")).replace("\r", "")


def wrap(cmd: str) -> str:
    """Remote shell line that runs CMD in bash, stdin closed, no pagers."""
    b64 = base64.b64encode(cmd.encode()).decode()
    return (f'env PAGER=cat SYSTEMD_PAGER=cat GIT_PAGER=cat TERM=dumb '
            f'bash -c "$(echo {b64} | base64 -d)" </dev/null 2>&1')


# ---------------- SSH ----------------
def ssh_configured() -> bool:
    try:
        return re.search(rf"^\s*Host\s+{HOST}\s*$", open(SSH_CONFIG).read(), re.M) is not None
    except OSError:
        return False


def ssh_ok() -> bool:
    if not ssh_configured():
        return False
    r = subprocess.run(["ssh", *SSH_OPTS, "-o", "ConnectTimeout=3", HOST, "true"],
                       capture_output=True, timeout=15)
    return r.returncode == 0


def ssh_run(cmd: str, timeout: float) -> int:
    try:
        r = subprocess.run(["ssh", *SSH_OPTS, HOST, wrap(cmd)], timeout=timeout)
        return r.returncode
    except subprocess.TimeoutExpired:
        print(f"\n[board.py] timed out after {timeout}s over SSH; the remote command was "
              "stopped when the SSH session closed.", file=sys.stderr)
        return 124


# ---------------- Serial ----------------
def find_port(explicit):
    if explicit:
        return explicit
    if os.environ.get("RDK_SERIAL"):
        return os.environ["RDK_SERIAL"]
    ports = sorted(glob.glob("/dev/serial/by-id/*1a86*")) or sorted(glob.glob("/dev/ttyUSB*"))
    if len(ports) == 1:
        return os.path.realpath(ports[0])
    if not ports:
        return None
    sys.exit(f"[board.py] several serial ports found {ports}; pass --port or set RDK_SERIAL")


def port_users(dev: str):
    """Other processes holding DEV open (screen, minicom, another board.py)."""
    users, real = [], os.path.realpath(dev)
    for fd in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            if os.path.realpath(fd) == real:
                pid = fd.split("/")[2]
                if int(pid) != os.getpid():
                    users.append(f"{open(f'/proc/{pid}/comm').read().strip()}({pid})")
        except OSError:
            pass
    return sorted(set(users))


BAUD_CACHE = os.path.expanduser("~/.cache/rdkx5_baud")


def baud_order():
    """Bauds to try: $RDK_BAUD, last one that worked, then the usual console speeds."""
    order = [int(os.environ["RDK_BAUD"])] if os.environ.get("RDK_BAUD") else []
    try:
        order.append(int(open(BAUD_CACHE).read()))
    except (OSError, ValueError):
        pass
    order += [115200, 921600, 1500000]
    return list(dict.fromkeys(order))


def open_serial(port, probe=True):
    """Open the console. With probe, find the baud that gives readable text and
    return (serial, state) where state is prompt/login/password/busy:<tail>."""
    import serial  # pyserial
    if not port or not os.path.exists(port):
        print("[board.py] no serial port found: is the UART cable plugged in?", file=sys.stderr)
        sys.exit(6)
    users = port_users(port)
    if users:
        print(f"[board.py] {port} is in use by {', '.join(users)}. Close it first "
              "(in screen: Ctrl+A then K then Y).", file=sys.stderr)
        sys.exit(5)
    if not probe:
        return serial.Serial(port, baud_order()[0], timeout=0.2), None
    fallback = None
    for baud in baud_order():
        s = serial.Serial(port, baud, timeout=0.2)
        st, raw = serial_state(s)
        printable = sum(32 <= c < 127 or c in (9, 10, 13) for c in raw)
        if st != "busy" or (raw and printable / len(raw) > 0.9):
            os.makedirs(os.path.dirname(BAUD_CACHE), exist_ok=True)
            open(BAUD_CACHE, "w").write(str(baud))
            return s, st if st != "busy" else "busy:" + clean(raw)[-400:]
        if not raw and fallback is None:
            fallback = baud  # silent: right speed but a foreground command, or board off
        s.close()
    baud = fallback or baud_order()[0]
    return serial.Serial(port, baud, timeout=0.2), "busy:(no readable reply at any baud rate)"


def read_for(s, seconds: float) -> bytes:
    buf, end = b"", time.time() + seconds
    while time.time() < end:
        buf += s.read(4096)
    return buf


def serial_state(s):
    """Press Enter; return (state, raw_bytes). state: prompt/login/password/busy."""
    s.reset_input_buffer()
    s.write(b"\r")
    raw = b""
    end = time.time() + 5  # a failed login takes ~3 s before the next prompt
    while time.time() < end:
        raw += s.read(4096)
        last = clean(raw).rstrip(" ").split("\n")[-1]
        if PROMPT.search(last):
            return "prompt", raw
        if LOGIN.search(last):
            return "login", raw
        if PASSWORD.search(last):
            return "password", raw
    return "busy", raw


def check_ready(st) -> None:
    if st == "prompt":
        return
    if st in ("login", "password"):
        print("[board.py] the serial console is not logged in. Ask the user to log in "
              "(e.g. `screen /dev/ttyUSB0 <baud>`, user sunrise; baud in ~/.cache/rdkx5_baud), then close screen.",
              file=sys.stderr)
        sys.exit(3)
    print("[board.py] the serial shell is not at a prompt; a command is probably still "
          "running in the foreground. Last output:\n" + st[5:], file=sys.stderr)
    sys.exit(4)


def send_line(s, line: str) -> None:
    data = line.encode() + b"\r"
    for i in range(0, len(data), 256):
        s.write(data[i:i + 256])
        time.sleep(0.02)


def serial_run(cmd: str, timeout: float, port, kill: bool) -> int:
    s, st = open_serial(find_port(port))
    check_ready(st)
    n = secrets.token_hex(4)
    b64 = base64.b64encode(cmd.encode()).decode()
    tmp = f"/tmp/.board_{n}"
    if len(b64) > 1500:  # stay well under the tty line limit (4096)
        send_line(s, f": > {tmp}")
        for i in range(0, len(b64), 1500):
            send_line(s, f"printf %s {b64[i:i + 1500]} >> {tmp}")
            time.sleep(0.1)
        payload = f'bash -c "$(base64 -d {tmp})"'
    else:
        payload = f'bash -c "$(echo {b64} | base64 -d)"'
    send_line(s, f"printf '\\n__BEG_%s__\\n' {n}; env PAGER=cat SYSTEMD_PAGER=cat "
                 f"GIT_PAGER=cat TERM=dumb {payload} </dev/null 2>&1; "
                 f"printf '__END_%s_%s__\\n' {n} $?; rm -f {tmp}")
    beg, endre = re.compile(rf"__BEG_{n}__\n"), re.compile(rf"__END_{n}_(\d+)__")
    raw, printed, deadline = b"", 0, time.time() + timeout
    while time.time() < deadline:
        raw += s.read(4096)
        text = clean(raw)
        m = beg.search(text)
        if not m:
            continue
        body = text[m.end():]
        e = endre.search(body)
        out = body[:e.start()] if e else body[:max(0, body.rfind("\n") + 1)]
        sys.stdout.write(out[printed:])
        sys.stdout.flush()
        printed = len(out)
        if e:
            return int(e.group(1))
    print(f"\n[board.py] timed out after {timeout}s; the command is still running on the "
          "board's serial console.", file=sys.stderr)
    if kill:
        s.write(b"\x03")
        print("[board.py] sent Ctrl+C.", file=sys.stderr)
    return 124


# ---------------- commands ----------------
def run_any(cmd, via, timeout, port, kill) -> int:
    if via in ("auto", "ssh") and ssh_ok():
        return ssh_run(cmd, timeout)
    if via == "ssh":
        print("[board.py] SSH to rdkx5 is not working (see `board.py status`).", file=sys.stderr)
        return 6
    return serial_run(cmd, timeout, port, kill)


def capture(cmd, via, port) -> str:
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        run_any(cmd, via, 30, port, True)
    return buf.getvalue().strip()


def cmd_status(a) -> int:
    ssh = ssh_ok()
    print(f"ssh ({HOST}): {'OK' if ssh else 'not working' if ssh_configured() else 'not set up'}")
    port = find_port(a.port)
    serial_info = "no port"
    if port and os.path.exists(port):
        users = port_users(port)
        if users:
            serial_info = f"{port} busy ({', '.join(users)})"
        else:
            s, st = open_serial(port)
            serial_info = f"{port} @{s.baudrate} " + {"prompt": "logged in, idle", "login": "NOT logged in",
                                         "password": "at password prompt"}.get(st, "busy (command running)")
            s.close()
    print(f"serial: {serial_info}")
    via = "ssh" if ssh else "serial"
    if not ssh and "idle" not in serial_info:
        print("no usable transport: " + ("log in on the serial console first" if "logged in" in serial_info or "password" in serial_info else "set up SSH or free/check the serial console"))
        return 6
    info = capture("echo ip=$(hostname -I | awk '{print $1}'); "
                   "sudo -n true 2>/dev/null && echo sudo=passwordless || echo sudo=needs-password; "
                   "echo ros=$(ls /opt/ros 2>/dev/null | tr '\\n' ' '); uptime -p", via, a.port)
    print(info)
    return 0


def cmd_update_ip(a) -> int:
    ip = a.ip
    if not ip:
        ip = capture("hostname -I | awk '{print $1}'", "serial", a.port).splitlines()[-1].strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip or ""):
        print(f"[board.py] could not get an IPv4 address (got {ip!r})", file=sys.stderr)
        return 1
    block = (f"# >>> rdkx5 (managed by rdk-x5-board skill)\nHost {HOST}\n  HostName {ip}\n"
             f"  User sunrise\n  IdentityFile {KEY}\n  IdentitiesOnly yes\n"
             f"  StrictHostKeyChecking accept-new\n  ServerAliveInterval 15\n# <<< rdkx5\n")
    old = open(SSH_CONFIG).read() if os.path.exists(SSH_CONFIG) else ""
    pat = re.compile(r"# >>> rdkx5.*?# <<< rdkx5\n?", re.S)
    new = pat.sub(block, old) if pat.search(old) else block + ("\n" + old if old else "")
    os.makedirs(os.path.dirname(SSH_CONFIG), mode=0o700, exist_ok=True)
    with open(SSH_CONFIG, "w") as f:
        f.write(new)
    os.chmod(SSH_CONFIG, 0o600)
    print(f"Host {HOST} -> {ip} written to {SSH_CONFIG}")
    return 0


def cmd_tail(a) -> int:
    s, _ = open_serial(find_port(a.port), probe=False)
    sys.stdout.write(clean(read_for(s, a.seconds)))
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", help="serial device (default: auto, or $RDK_SERIAL)")
    sub = p.add_subparsers(dest="sub", required=True)
    sub.add_parser("status")
    r = sub.add_parser("run")
    r.add_argument("--via", choices=["auto", "ssh", "serial"], default="auto")
    r.add_argument("--timeout", type=float, default=120)
    r.add_argument("--kill-on-timeout", action="store_true")
    r.add_argument("cmd", nargs=argparse.REMAINDER)
    u = sub.add_parser("update-ip")
    u.add_argument("ip", nargs="?")
    t = sub.add_parser("tail-serial")
    t.add_argument("--seconds", type=float, default=10)
    a = p.parse_args()
    if a.sub == "status":
        sys.exit(cmd_status(a))
    if a.sub == "update-ip":
        sys.exit(cmd_update_ip(a))
    if a.sub == "tail-serial":
        sys.exit(cmd_tail(a))
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    if not cmd:
        p.error("run needs a command after --")
    sys.exit(run_any(" ".join(cmd), a.via, a.timeout, a.port, a.kill_on_timeout))


if __name__ == "__main__":
    main()
