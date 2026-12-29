"""Talk to the ring through the open_oura command line."""
import os
import re
import subprocess
import threading
import time

import bluez

KEY, DB = "/data/oura.key", "/data/oura.db"
# Everything the collector may ask of a ring. The reset command is deliberately absent.
ALLOWED = {"sync", "info", "features", "pair"}
QUIET_LIMIT_S, TOTAL_LIMIT_S = 180, 30 * 60


class NotNearby(Exception):
    """The ring is out of range. This is normal."""


class RingError(Exception):
    pass


def run(command, *options, address=None, name="Oura", quiet=QUIET_LIMIT_S, total=TOTAL_LIMIT_S,
        program="oura"):
    if command not in ALLOWED:
        raise ValueError(f"'{command}' is not a permitted ring command")
    args = [program, "--name", name, "--key-file", KEY, "--db", DB]
    if address:
        args += ["--address", address]
    process = subprocess.Popen([*args, command, *options], stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, errors="replace")
    lines, heard = [], [time.monotonic()]

    def read():
        for line in process.stdout:
            heard[0] = time.monotonic()
            lines.append(line.rstrip())
            print("  " + line.rstrip(), flush=True)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    started, stopped = time.monotonic(), None
    while process.poll() is None:
        now = time.monotonic()
        if now - heard[0] > quiet or now - started > total:
            stopped = "no progress" if now - heard[0] > quiet else "it ran too long"
            process.kill()
            break
        time.sleep(0.2)
    process.wait()
    reader.join(5)
    output = "\n".join(lines)
    if stopped or process.returncode:
        if "no matching Oura ring found" in output:
            raise NotNearby
        # A command that ends badly can leave the link open, which hides the ring.
        bluez.disconnect()
        raise RingError(f"{command} stopped: {stopped}" if stopped else
                        (lines[-1] if lines else f"{command} failed"))
    return output


def sync():
    if not os.path.exists(KEY):
        raise RingError("no ring key yet, so pair the ring first")
    address = bluez.bonded_address()
    if not address:
        raise RingError("the ring is not bonded with this machine")
    run("sync", address=address)
    try:
        found = re.search(r"Battery\s*:\s*(\d+)%", run("info", address=address))
    except (NotNearby, RingError):
        return None  # the sync itself worked; only the battery level is missing
    return int(found[1]) if found else None


def pair():
    """Bond with a freshly reset ring, install our key and turn on measurements."""
    address = bluez.bond()
    run("pair", address=address, name="")
    address = bluez.bonded_address() or address
    run("features", "--enable-hr", "--enable-spo2", address=address, name="")
