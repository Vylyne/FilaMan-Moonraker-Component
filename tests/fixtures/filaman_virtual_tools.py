"""Klipper fixture for a software-only second extruder on a test printer.

Copy to Klipper's klippy/extras and enable [filaman_virtual_tools]. This is
deliberately restricted to kinematics:none. It adds no pins, heaters, steppers,
extrusion capability, or tool-selection commands.
"""


class VirtualExtruder:
    def get_trapq(self):
        return None

    def get_status(self, eventtime):
        return {'temperature': 0.0, 'target': 0.0, 'power': 0.0, 'can_extrude': False}


def load_config(config):
    if config.getsection('printer').get('kinematics') != 'none':
        raise config.error('filaman_virtual_tools is only for kinematics:none test printers')
    printer = config.get_printer()
    if printer.lookup_object('extruder1', None) is not None:
        raise config.error('The virtual tool must not replace an existing extruder1')
    extruder = VirtualExtruder()
    printer.add_object('extruder1', extruder)
    return extruder
