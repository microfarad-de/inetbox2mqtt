"""Simulated notifications of venus-platform, only accepts the format required by the real one
Refuses the first notification, as may happen shortly after booting"""
import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

DBusGMainLoop(set_as_default=True)
bus   = dbus.SystemBus()
name  = dbus.service.BusName('com.victronenergy.platform', bus)
IFACE = 'com.victronenergy.BusItem'
KEYS  = ('Type', 'DeviceName', 'Description', 'Service', 'Trigger', 'Active', 'Acknowledged')
# Types of services which are known to the real one, switches are not supported
KNOWN = 'battery vebus solarcharger tank genset inverter system temperature digitalinput platform'.split()
slots, calls = [], 0


class Item(dbus.service.Object):
    def __init__(self, path, value):
        super().__init__(bus, '/Notifications/' + path)
        self.value = value

    @dbus.service.method(IFACE, out_signature='v')
    def GetValue(self):
        return self.value

    @dbus.service.method(IFACE, in_signature='v', out_signature='i')
    def SetValue(self, value):
        self.value = value
        return 0


class Inject(dbus.service.Object):
    @dbus.service.method(IFACE, in_signature='v', out_signature='i')
    def SetValue(self, value):
        global calls
        calls += 1
        fields = str(value).split('\t')
        if len(fields) != 5:
            return -1
        service = fields[3]
        if calls == 1 or service.split('.')[2] not in KNOWN or not bus.name_has_owner(service):
            return -4
        index = len(slots)
        slots.append([Item(f'{index}/{key}', value) for key, value in zip(KEYS, [int(fields[0]), *fields[1:], 1, 0])])
        return index


class Root(dbus.service.Object):
    @dbus.service.method(IFACE, out_signature='v')
    def GetValue(self):
        values = {f'{i}/{key}': item.value for i, slot in enumerate(slots) for key, item in zip(KEYS[:5], slot)}
        return dbus.Dictionary({**values, 'Alarm': 0}, signature='sv')


root   = Root(bus, '/Notifications')
inject = Inject(bus, '/Notifications/Inject')
GLib.MainLoop().run()
