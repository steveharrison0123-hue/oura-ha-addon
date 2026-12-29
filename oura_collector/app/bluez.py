"""The Bluetooth steps open_oura leaves to the system on Linux: bonding and clean-up."""
import asyncio

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_method

OURA_COMPANY = 0x02B2
OURA_SERVICE = "98ed0001-a541-11e4-b6a0-0002a5d5c51b"
DEVICE, ADAPTER = "org.bluez.Device1", "org.bluez.Adapter1"
AGENT_PATH = "/oura_collector/agent"
SCAN_S = 60


class BluetoothError(Exception):
    pass


class Agent(ServiceInterface):
    """Accepts a "just works" pairing, and only for the one ring being paired."""

    def __init__(self):
        super().__init__("org.bluez.Agent1")
        self.device = None

    def check(self, device):
        if device != self.device:
            from dbus_fast import DBusError
            raise DBusError("org.bluez.Error.Rejected", "not the ring being paired")

    @dbus_method()
    def Release(self):
        pass

    @dbus_method()
    def RequestConfirmation(self, device: "o", passkey: "u"):
        self.check(device)

    @dbus_method()
    def RequestAuthorization(self, device: "o"):
        self.check(device)

    @dbus_method()
    def AuthorizeService(self, device: "o", uuid: "s"):
        self.check(device)

    @dbus_method()
    def Cancel(self):
        pass


def is_oura(device):
    def value(key, default):
        return device[key].value if key in device else default
    return (OURA_COMPANY in value("ManufacturerData", {}) or OURA_SERVICE in value("UUIDs", [])
            or value("Name", "").lower().startswith("oura"))


async def call(bus, path, interface, member, signature="", body=(), timeout=30):
    reply = await asyncio.wait_for(bus.call(Message(
        destination="org.bluez", path=path, interface=interface, member=member,
        signature=signature, body=list(body))), timeout)
    if reply.message_type == MessageType.ERROR:
        raise BluetoothError(f"{member}: {reply.error_name} {' '.join(map(str, reply.body))}")
    return reply.body


async def objects(bus):
    return (await call(bus, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"))[0]


async def rings(bus):
    return {path: found[DEVICE] for path, found in (await objects(bus)).items()
            if DEVICE in found and is_oura(found[DEVICE])}


def flag(device, key):
    return key in device and bool(device[key].value)


async def _bond():
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    agent = Agent()
    try:
        adapters = [p for p, found in (await objects(bus)).items() if ADAPTER in found]
        if not adapters:
            raise BluetoothError("no Bluetooth adapter found")
        adapter = sorted(adapters)[0]
        # A bond from before a reset can never work again and would block a new one.
        for path, device in (await rings(bus)).items():
            await call(bus, adapter, ADAPTER, "RemoveDevice", "o", [path])
        bus.export(AGENT_PATH, agent)
        manager = "org.bluez.AgentManager1"
        await call(bus, "/org/bluez", manager, "RegisterAgent", "os", [AGENT_PATH, "NoInputNoOutput"])
        await call(bus, adapter, ADAPTER, "SetDiscoveryFilter", "a{sv}", [{"Transport": Variant("s", "le")}])
        await call(bus, adapter, ADAPTER, "StartDiscovery")
        try:
            for _ in range(SCAN_S):
                await asyncio.sleep(1)
                near = {p: d["RSSI"].value for p, d in (await rings(bus)).items() if "RSSI" in d}
                if near:
                    break
            else:
                raise BluetoothError("no ring heard; put it on its charger beside this machine")
        finally:
            await call(bus, adapter, ADAPTER, "StopDiscovery")
        if len(near) > 1:
            raise BluetoothError("more than one Oura ring is nearby; move the other one away")
        agent.device = next(iter(near))
        await call(bus, agent.device, DEVICE, "Pair", timeout=60)
        await call(bus, agent.device, "org.freedesktop.DBus.Properties", "Set", "ssv",
                   [DEVICE, "Trusted", Variant("b", True)])
        device = (await rings(bus)).get(agent.device)
        if not device or not flag(device, "Paired"):
            raise BluetoothError("the ring did not stay bonded")
        return device["Address"].value
    finally:
        bus.disconnect()  # also removes the agent


async def _bonded_address():
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        for device in (await rings(bus)).values():
            if flag(device, "Paired"):
                return device["Address"].value
        return None
    finally:
        bus.disconnect()


async def _disconnect():
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        for path, device in (await rings(bus)).items():
            if flag(device, "Connected"):
                await call(bus, path, DEVICE, "Disconnect")
    finally:
        bus.disconnect()


def bond():
    return asyncio.run(_bond())


def bonded_address():
    return asyncio.run(_bonded_address())


def disconnect():
    try:
        asyncio.run(_disconnect())
    except Exception as err:  # best effort: the original error matters more
        print(f"Could not close the Bluetooth link: {err}", flush=True)
