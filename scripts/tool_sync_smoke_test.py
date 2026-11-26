"""Test two independent tools on an idle, kinematics:none Klipper fixture.

Run with Moonraker's Python environment on the test host. Creates temporary
spools, tests macro/API updates and a Klipper restart, then restores assignments
and permanently removes only the test spools. Sends no motion or heat commands.
"""

import argparse
import json
import pathlib
import time

from smoke_test import Moonraker


def wait_until(predicate, description, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except RuntimeError:
            pass  # Klipper is temporarily unavailable during restart.
        time.sleep(0.2)
    raise AssertionError(description)


def run(data_path):
    client = Moonraker(data_path)
    wait_until(lambda: client.rpc('server.info')['klippy_state'] == 'ready',
               'Klipper is not ready', timeout=40)
    wait_until(lambda: bool(client.rpc('server.filaman.status').get('tool_macro_extruders')),
               'Tool discovery did not complete', timeout=15)
    wait_until(lambda: client.rpc('server.filaman.status')['spoolman_connected'],
               'FilaMan compatibility API is not available', timeout=40)
    snapshot = client.rpc('printer.objects.query', {'objects': {
        'print_stats': ['state'], 'configfile': ['config'],
        'gcode_macro T0': ['spool_id'], 'gcode_macro T1': ['spool_id'],
    }})['status']
    assert snapshot['print_stats']['state'] in {'standby', 'complete', 'cancelled'}
    assert snapshot['configfile']['config']['printer']['kinematics'] == 'none'
    assert 'filaman_virtual_tools' in snapshot['configfile']['config']
    status = client.rpc('server.filaman.status')
    assert status['filaman_connected'] and status['spoolman_connected']
    assert status['tool_macro_extruders'] == {
        'gcode_macro T0': 'extruder', 'gcode_macro T1': 'extruder1'
    }
    original = {name: status['extruder_spools'].get(name) for name in ['extruder', 'extruder1']}
    macros = {tool: snapshot['gcode_macro ' + tool]['spool_id'] for tool in ['T0', 'T1']}
    created = []

    def state():
        return client.rpc('server.filaman.status')

    def macro(tool):
        return client.rpc('printer.objects.query', {'objects': {
            'gcode_macro ' + tool: ['spool_id']
        }})['status']['gcode_macro ' + tool]['spool_id']

    def assign(extruder, spool):
        client.rpc('server.filaman.post_spool_id', {'extruder': extruder, 'spool_id': spool})

    try:
        filament = client.proxy('GET', '/v1/filament?limit=1')[0]['id']
        for _ in range(3):
            spool = client.proxy('POST', '/v1/spool', {
                'filament_id': filament, 'initial_weight': 10, 'used_weight': 0,
                'comment': '__filaman_tool_sync_smoke__',
            })
            created.append(spool['id'])
        first, second, replacement = created
        client.rpc('printer.gcode.script', {'script': f'SET_GCODE_VARIABLE MACRO=T1 VARIABLE=spool_id VALUE={second}'})
        wait_until(lambda: state()['extruder_spools'].get('extruder1') == second,
                   'T1 macro edit did not reach the extruder1 assignment')
        assert state()['spool_id'] == original['extruder']
        client.rpc('printer.gcode.script', {'script': f'SET_GCODE_VARIABLE MACRO=T0 VARIABLE=spool_id VALUE={first}'})
        wait_until(lambda: state()['spool_id'] == first, 'T0 macro edit did not set the active spool')
        print('PASS T0/T1 macro edits imported into separate extruder assignments', flush=True)

        assign('extruder1', replacement)
        wait_until(lambda: macro('T1') == replacement, 'Native T1 assignment did not update its macro')
        assert macro('T0') == first
        assign('extruder1', None)
        wait_until(lambda: macro('T1') is None, 'Native clear did not clear the T1 macro')
        assert state()['spool_id'] == first
        assign('extruder1', second)
        wait_until(lambda: macro('T1') == second, 'Native reassignment did not reach T1')
        assert not state()['tool_spool_errors'], state()['tool_spool_errors']
        print('PASS native assignment/reassignment/clear updated only the correct macro', flush=True)

        client.rpc('printer.restart')
        wait_until(lambda: client.rpc('server.info')['klippy_state'] != 'ready',
                   'Klipper did not enter a restart', timeout=10)
        wait_until(lambda: client.rpc('server.info')['klippy_state'] == 'ready', 'Klipper restart failed', timeout=40)
        wait_until(lambda: macro('T0') == first and macro('T1') == second,
                   'Saved assignments were not restored into reset macros after Klipper restart')
        assert state()['extruder_spools'] == {'extruder': first, 'extruder1': second}
        assert not state()['tool_spool_errors'], state()['tool_spool_errors']
        print('PASS Klipper restart restored both saved assignments into the reset tool macros', flush=True)
    finally:
        failures = []
        for extruder, spool in original.items():
            try:
                assign(extruder, spool)
            except Exception as exc:
                failures.append(str(exc))
        try:
            wait_until(lambda: all(macro(tool) == value for tool, value in macros.items()),
                       'Original tool macros were not restored')
        except Exception as exc:
            failures.append(str(exc))
        for spool in created:
            try:
                client.rpc('server.filaman.proxy', {
                    'request_method': 'DELETE', 'path': f'/api/v1/spools/{spool}/permanent'
                })
            except Exception as exc:
                failures.append(str(exc))
        if failures:
            raise RuntimeError('Cleanup failed: ' + repr(failures))
        print('PASS original assignments/macros restored; temporary spools permanently removed', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-path', type=pathlib.Path, default=pathlib.Path.home() / 'printer_data')
    run(parser.parse_args().data_path)
