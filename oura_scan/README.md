# Oura Scan Test

A temporary Home Assistant add-on that answers one question: can `open_oura` find the ring using the Home Assistant laptop's Bluetooth?

It runs only the `scan` command. It never connects to, pairs with, resets or writes to the ring. If the Bluetooth adapter is off, it turns it on for the test and off again afterwards.

## Use

1. Add this repository's address to the Home Assistant add-on store.
2. Install **Oura Scan Test**. The first build compiles `open_oura` on the machine, so it takes a while.
3. Put the ring beside the laptop and start the add-on.
4. Read the result in its **Log** tab. It stops by itself.

Uninstall it when the test is finished. If step 1 of the log says access was denied, the add-on's default AppArmor profile is the first thing to check.
