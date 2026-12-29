#!/bin/bash
# Scan-only test. The only open_oura command used here is "scan": this script never
# connects to, pairs with, resets or writes to a ring.
set -u
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket
OPTIONS=${OPTIONS:-/data/options.json}
seconds=$(jq -r '.scan_seconds // 20' "$OPTIONS")
passes=$(jq -r '.passes // 3' "$OPTIONS")

bluez() { dbus-send --system --print-reply=literal --dest=org.bluez "$@" 2>&1; }

echo "== 1. Bluetooth service"
if ! objects=$(bluez / org.freedesktop.DBus.ObjectManager.GetManagedObjects); then
    echo "FAIL: cannot reach the Bluetooth service: $objects"
    exit 1
fi
adapter=$(grep -oE '/org/bluez/hci[0-9]+' <<<"$objects" | sort -u | head -n 1)
if [ -z "$adapter" ]; then
    echo "FAIL: the Bluetooth service is running but has no adapter."
    exit 1
fi
echo "OK: found ${adapter##*/}"

echo "== 2. Adapter power"
power() { bluez "$adapter" org.freedesktop.DBus.Properties.Get string:org.bluez.Adapter1 string:Powered; }
set_power() { bluez "$adapter" org.freedesktop.DBus.Properties.Set string:org.bluez.Adapter1 string:Powered "variant:boolean:$1"; }
state=$(power)
if grep -q 'boolean true' <<<"$state"; then
    echo "OK: already on"
elif grep -q 'boolean false' <<<"$state"; then
    if ! reply=$(set_power true); then
        echo "FAIL: could not turn the adapter on: $reply"
        exit 1
    fi
    trap 'set_power false >/dev/null; echo "Adapter turned off again, as it was before."' EXIT
    sleep 2
    echo "OK: turned on for this test"
else
    echo "FAIL: could not read the adapter's state: $state"
    exit 1
fi

echo "== 3. Looking for the ring: $passes scans of $seconds seconds"
found=0
errors=0
for ((i = 1; i <= passes; i++)); do
    if ! output=$(timeout $((seconds + 30)) oura --scan-timeout "$seconds" scan 2>&1); then
        errors=$((errors + 1))
        echo "Scan $i: ERROR: $output"
    elif grep -q ' dBm ' <<<"$output"; then
        found=$((found + 1))
        echo "Scan $i: $output"
    else
        echo "Scan $i: no ring heard"
    fi
done

echo "== Result"
if ((found > 0)); then
    echo "PASS: open_oura found the ring in $found of $passes scans."
    exit 0
fi
if ((errors == passes)); then
    echo "FAIL: every scan ended with an error."
    exit 1
fi
echo "FAIL: no ring found. Checking whether the adapter hears anything at all:"
# Print only the total, so neighbours' device names stay out of the log.
timeout 60 rawscan 2>&1 | grep '^==' || echo "The general scan gave no result."
exit 1
