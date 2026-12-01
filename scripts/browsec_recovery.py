#!/usr/bin/env python3
"""Bounded recovery of the existing, validated Browsec container.

No direct networking, profile edits, container recreation or GUI injection.
A failed or ambiguous probe never authorizes a restart.
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time

UNIT = "npcore-browsec-stable.service"
CONTAINER = "npcore-browsec-gui-153-compact-20261130"
CONTAINER_ID = "020bf7f26a525d9655ce694cd3ab809a8206f8f165fce8af0081ea6a9827512e"
LIFECYCLE = Path("/usr/local/libexec/npcore/browsec-stable.sh")
CONFIG = Path("/etc/npcore/browsec-recovery.json")
PAUSE = Path("/etc/npcore/browsec-recovery.pause")
STATE = Path("/var/lib/npcore-browsec-recovery/state.json")
GUARD = "d9e7ec9b748a0ec5de1acf1ba6d50d4a44554915efa46be97042d124caa9967f"
ORIGINAL = "ddf3a5c6f7594b18992c1b374e1694d12fe0e3e37accef7b97c6f987dd7b7479"
BINARY = "/opt/Browsec/resources/xray/browbox"
SAVED = "/opt/Browsec/resources/xray/.npcore-original/browbox"
PB = ["runuser", "-u", "npcore-browsec", "--", "env", "-u",
      "DBUS_SESSION_BUS_ADDRESS", "HOME=/var/lib/npcore-browsec",
      "XDG_RUNTIME_DIR=/run/user/997", "/usr/bin/podman", "--cgroup-manager=cgroupfs"]
BUSY_UNITS = ("e2e_nightly.service", "rem_canary.service")
BUSY_LOCKS = ("/root/ai_ops/e2e_status.json.lock", "/root/ai_ops/e2e-run.lock",
              "/tmp/rem_canary.lock")


def command(args, timeout=8):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=timeout, check=True,
                            cwd="/")
    return result.stdout


def active_state(unit):
    return command(["systemctl", "show", unit, "-p", "ActiveState", "--value"]).decode().strip()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def trusted_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("untrusted file")
    return path.read_bytes()


def verified_lifecycle():
    cfg = json.loads(trusted_file(CONFIG))
    if set(cfg) != {"script_sha256", "unit_sha256"}:
        return False
    return (digest(trusted_file(LIFECYCLE)) == cfg["script_sha256"]
            and digest(command(["systemctl", "cat", UNIT, "--no-pager"])) == cfg["unit_sha256"])


def container_verified():
    value = command(PB + ["inspect", "--format",
                          "{{.Id}} {{.State.Running}} {{.HostConfig.AutoRemove}}", CONTAINER])
    return value.decode().strip() == CONTAINER_ID + " true false"


def guard_verified():
    result = command(PB + ["exec", "--user", "0", CONTAINER, "sha256sum", BINARY, SAVED])
    lines = result.decode().splitlines()
    return lines == [GUARD + "  " + BINARY, ORIGINAL + "  " + SAVED]


def proxy_present():
    return bool(command(["ss", "-H", "-lnt", "sport = :1086"]).strip())


def inspect_vpn():
    """Only explicit absence of all three readiness markers authorizes recovery."""
    if PAUSE.exists() or PAUSE.is_symlink():
        return "paused"
    if active_state(UNIT) != "active":
        return "unit-not-active"
    if proxy_present():
        return "proxy-present"
    if not verified_lifecycle() or not container_verified() or not guard_verified():
        return "integrity-mismatch"
    result = command(PB + ["exec", "--user", "0", CONTAINER, "sh", "-ec", r'''
if pgrep -x browbox >/dev/null; then
    echo CORE_PRESENT
else
    rc=$?
    test "$rc" = 1
    links=$(ip -o link show)
    if printf '%s\n' "$links" | grep -Eq '^[0-9]+: browbox-tun(@[^: ]+)?:'; then
        echo TUN_PRESENT
    else
        rc=$?
        test "$rc" = 1
        echo VPN_ABSENT
    fi
fi
''']).decode().strip()
    if result == "VPN_ABSENT" and not proxy_present():
        return "vpn-absent"
    return "ambiguous"


def busy():
    return any(active_state(unit) not in ("inactive", "failed") for unit in BUSY_UNITS)


@contextlib.contextmanager
def exclusive(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
            raise ValueError("untrusted lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def decide(state, status, now):
    """Three consecutive samples, at most two attempts/hour, 5-minute cooldown."""
    last = state.get("last", 0)
    attempts = state.get("attempts", [])
    count = state.get("count", 0)
    if (type(last) is not int or type(count) is not int or not 0 <= count <= 3
            or not isinstance(attempts, list) or len(attempts) > 2
            or any(type(t) is not int or t < 0 or t > now for t in attempts)
            or last < 0 or last > now):
        raise ValueError("invalid state or clock rollback")
    attempts = [t for t in attempts if now - t < 3600]
    if status != "vpn-absent":
        count = 0
    elif not last or now - last > 150:
        count = 1
    elif now - last >= 45:
        count = min(3, count + 1)
    # Quick manual repeated calls do not count as independent samples.
    new = {"last": now if not last or now - last >= 45 or status != "vpn-absent" else last,
           "count": count, "attempts": attempts}
    allowed = (status == "vpn-absent" and count >= 3 and len(attempts) < 2
               and (not attempts or now - max(attempts) >= 300))
    return new, allowed


def save_state(state):
    fd, tmp = tempfile.mkstemp(prefix=".state.", dir=STATE.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, STATE)
        dfd = os.open(STATE.parent, os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def sample():
    try:
        return inspect_vpn()
    except (OSError, ValueError, subprocess.SubprocessError):
        return "probe-error"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if not args.apply:
        status = sample()
        print("RECOVERY_PROBE=" + status, flush=True)
        return 0 if status in ("proxy-present", "vpn-absent", "ambiguous", "paused") else 1
    try:
        with exclusive(STATE.parent / "recovery.lock"):
            state = json.loads(trusted_file(STATE)) if STATE.exists() else {}
            if not isinstance(state, dict):
                raise ValueError("invalid state")
            status = sample()
            new, allowed = decide(state, status, int(time.time()))
            save_state(new)
            print("RECOVERY_PROBE=%s count=%d attempts=%d" %
                  (status, new["count"], len(new["attempts"])), flush=True)
            if not allowed or busy():
                return 0
            with contextlib.ExitStack() as stack:
                for path in BUSY_LOCKS:
                    stack.enter_context(exclusive(path))
                if busy():
                    print("RECOVERY_DEFERRED", flush=True)
                    return 0
                final_status = sample()
                if final_status != "vpn-absent":
                    new, _ = decide(new, final_status, int(time.time()))
                    save_state(new)
                    print("RECOVERY_DEFERRED=" + final_status, flush=True)
                    return 0
                # Persist reservation before touching systemd, even on timeout.
                new["attempts"].append(int(time.time()))
                new["count"] = 0
                new["last"] = int(time.time())
                save_state(new)
                command(["systemctl", "restart", "--no-block", UNIT])
                print("RECOVERY_RESTART_REQUESTED", flush=True)
        return 0
    except BlockingIOError:
        print("RECOVERY_DEFERRED_LOCK", flush=True)
        return 0
    except (OSError, ValueError, subprocess.SubprocessError):
        print("RECOVERY_REFUSED_OR_REQUEST_FAILED", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
