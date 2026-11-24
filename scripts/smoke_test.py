"""Run on a Moonraker host with its Python environment.

Reads the local Unix socket and API key without printing credentials. With
--write-test, creates temporary FilaMan inventory, tests updates/assignments,
then restores the active spool and deletes the temporary inventory. No G-code
or physical extrusion is requested.
"""

import argparse
import asyncio
import datetime
import json
import pathlib
import socket
import urllib.request


class Moonraker:
    def __init__(self, data_path):
        self.socket_path = str(data_path / 'comms/moonraker.sock')
        self.sequence = 0

    def rpc(self, method, params=None):
        self.sequence += 1
        request = {'jsonrpc': '2.0', 'id': self.sequence,
                   'method': method, 'params': params or {}}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(15)
            connection.connect(self.socket_path)
            connection.sendall(json.dumps(request).encode() + b'\x03')
            data = b''
            while True:
                block = connection.recv(65536)
                if not block:
                    raise RuntimeError('Moonraker socket closed before response')
                data += block
                while b'\x03' in data:
                    packet, data = data.split(b'\x03', 1)
                    result = json.loads(packet)
                    if result.get('id') == self.sequence:
                        if 'error' in result:
                            raise RuntimeError(result['error'])
                        return result['result']

    def proxy(self, method, path, body=None, v2=True):
        params = {'request_method': method, 'path': path, 'use_v2_response': v2}
        if body is not None:
            params['body'] = body
        result = self.rpc('server.spoolman.proxy', params)
        if not v2:
            return result
        if result['error'] is not None:
            raise RuntimeError(result['error'])
        return result['response']


async def read_until(connection, predicate, timeout=10):
    observed = []
    async def receive():
        while True:
            message = await connection.read_message()
            if message is None:
                raise RuntimeError('WebSocket closed before expected event')
            event = json.loads(message)
            observed.append({key: event[key] for key in ['resource', 'type', 'method', 'id'] if key in event})
            if predicate(event):
                return event
    try:
        return await asyncio.wait_for(receive(), timeout)
    except TimeoutError:
        raise TimeoutError('Expected WebSocket event missing; observed metadata: ' + repr(observed[-10:])) from None


async def run(args):
    from tornado.httpclient import HTTPRequest
    from tornado.websocket import websocket_connect

    client = Moonraker(args.data_path)
    info = client.rpc('server.info')
    assert {'filaman', 'spoolman'} <= set(info['components'])
    assert not info['failed_components'], info['failed_components']
    config = client.rpc('server.config')['config']
    public_url = config['spoolman']['server'].rstrip('/')
    client.spoolman_url = public_url
    assert 'api_key' not in config['spoolman']
    status = client.rpc('server.filaman.status')
    assert status['filaman_connected'] and status['spoolman_connected'], status
    print('PASS component discovery, public config, both API connections', flush=True)

    for path in ['/v1/info', '/v1/health', '/v1/vendor?limit=1',
                 '/v1/filament?limit=1', '/v1/spool?limit=1000',
                 '/v1/setting/currency', '/v1/field/filament']:
        client.proxy('GET', path)
    spools = client.proxy('GET', '/v1/spool?limit=1', v2=False)
    assert isinstance(spools, list)
    if spools:
        detail = client.proxy('GET', '/v1/spool/' + str(spools[0]['id']))
        assert isinstance(detail['filament'], dict)
    native = client.rpc('server.filaman.proxy', {
        'request_method': 'GET', 'path': '/api/v1/spools', 'query': 'page=1&page_size=1'
    })
    assert isinstance(native['items'], list)
    print('PASS Mainsail/Fluidd initialization, HelixScreen queries, proxy v1/v2, native API', flush=True)

    # Obtain the existing Moonraker API key through the local privileged socket.
    # Do not log the key or include it in URLs.
    api_key = client.rpc('access.get_api_key')
    port = config['server']['port']
    request = urllib.request.Request(
        'http://127.0.0.1:' + str(port) + '/server/spoolman/status',
        headers={'X-Api-Key': api_key},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        assert json.load(response)['result']['spoolman_connected']
    moonraker_ws = await websocket_connect(HTTPRequest(
        'ws://127.0.0.1:' + str(port) + '/websocket',
        headers={'X-Api-Key': api_key}, connect_timeout=10,
    ))
    ws_base = ('wss://' + public_url[8:] if public_url.startswith('https://')
               else 'ws://' + public_url[7:]) + '/api/v1/'
    backend_ws = await websocket_connect(HTTPRequest(
        ws_base, headers={'Origin': args.origin}, connect_timeout=10,
    ))
    spool_ws = await websocket_connect(HTTPRequest(
        ws_base + 'spool', headers={'Origin': args.origin}, connect_timeout=10,
    ))
    try:
        moonraker_ws.write_message(json.dumps({'jsonrpc': '2.0', 'id': 1,
                                              'method': 'server.spoolman.status'}))
        reply = await read_until(moonraker_ws, lambda event: event.get('id') == 1)
        assert reply['result']['spoolman_connected']
        print('PASS authenticated HTTP + Moonraker WebSocket RPC; backend root/spool WebSockets', flush=True)
        if args.write_test:
            await write_tests(client, moonraker_ws, backend_ws, spool_ws)
    finally:
        moonraker_ws.close()
        backend_ws.close()
        spool_ws.close()


async def write_tests(client, moonraker_ws, backend_ws, spool_ws):
    printer = client.rpc('printer.objects.query', {'objects': {'print_stats': None, 'toolhead': ['extruder']}})['status']
    assert printer['print_stats']['state'] in {'standby', 'complete', 'cancelled'}
    extruder = printer['toolhead']['extruder']
    original = client.rpc('server.filaman.get_spool_id', {'extruder': extruder})['spool_id']
    name = '__filaman_compat_smoke_' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    created = []
    backend_failures = []
    async def backend_event(connection, predicate):
        try:
            await read_until(connection, predicate)
        except TimeoutError as exc:
            backend_failures.append(str(exc))
            print('UPSTREAM LIMITATION backend event delivery: ' + str(exc), flush=True)
    try:
        vendor = client.proxy('POST', '/v1/vendor', {'name': name})
        created.append(('vendor', vendor['id']))
        filament = client.proxy('POST', '/v1/filament', {
            'name': name, 'vendor_id': vendor['id'], 'material': 'PLA',
            'density': 1.24, 'diameter': 1.75, 'weight': 100, 'color_hex': '123456',
        })
        created.append(('filament', filament['id']))
        spool = client.proxy('POST', '/v1/spool', {
            'filament_id': filament['id'], 'initial_weight': 100, 'used_weight': 0,
        })
        sid = spool['id']
        created.append(('spool', sid))
        for connection in [backend_ws, spool_ws]:
            await backend_event(connection, lambda event: event.get('resource') == 'spool'
                             and event.get('type') == 'added' and event.get('payload', {}).get('id') == sid)
        print('PASS temporary vendor/filament/spool creation', flush=True)

        client.rpc('server.spoolman.post_spool_id', {'spool_id': sid})
        assert client.rpc('server.filaman.status')['spool_id'] == sid
        observed = set()
        for _ in range(2):
            event = await read_until(moonraker_ws, lambda event: event.get('method') in {
                'notify_filaman_active_spool_set', 'notify_active_spool_set'
            } and event.get('params', [{}])[0].get('spool_id') == sid)
            observed.add(event['method'])
        assert len(observed) == 2, observed
        client.rpc('server.filaman.post_spool_id', {'spool_id': None, 'extruder': extruder})
        assert client.rpc('server.spoolman.get_spool_id')['spool_id'] is None
        print('PASS shared assignment/clear + FilaMan and Spoolman WebSocket notifications', flush=True)

        remaining = client.proxy('GET', '/v1/spool/' + str(sid))['remaining_weight']
        client.proxy('PUT', '/v1/spool/' + str(sid) + '/use', {'use_weight': 1})
        client.rpc('server.filaman.proxy', {
            'request_method': 'POST', 'path': '/api/v1/spools/' + str(sid) + '/consumptions',
            'body': {'delta_weight_g': -0.5},
        })
        updated = client.proxy('PATCH', '/v1/spool/' + str(sid), {'comment': name})
        assert abs(updated['remaining_weight'] - (remaining - 1.5)) < 0.001, updated['remaining_weight']
        assert updated['comment'] == name
        await backend_event(backend_ws, lambda event: event.get('resource') == 'spool'
                         and event.get('type') == 'updated' and event.get('payload', {}).get('id') == sid)
        print('PASS compatible updates/use, native consumption, shared balance', flush=True)

        client.rpc('server.filaman.post_spool_id', {'spool_id': sid, 'extruder': extruder})
        client.proxy('DELETE', '/v1/spool/' + str(sid))
        assert client.rpc('server.spoolman.get_spool_id')['spool_id'] is None
        await backend_event(backend_ws, lambda event: event.get('resource') == 'spool'
                         and event.get('type') == 'deleted' and event.get('payload', {}).get('id') == sid)
        archived = client.proxy('GET', '/v1/spool/' + str(sid))
        assert archived['archived']
        # Core intentionally archives rather than removing compatible DELETEs.
        # Unarchive our temporary spool, then remove it outside Moonraker to
        # check the HTTP poll as well as the immediate local deletion path.
        client.proxy('PATCH', '/v1/spool/' + str(sid), {'archived': False})
        client.rpc('server.filaman.post_spool_id', {'spool_id': sid, 'extruder': extruder})
        with urllib.request.urlopen(urllib.request.Request(
            client.spoolman_url + '/api/v1/spool/' + str(sid), method='DELETE'
        ), timeout=10) as response:
            assert response.status == 200
        missing = client.rpc('server.spoolman.proxy', {
            'request_method': 'GET', 'path': '/v1/spool/2147483647', 'use_v2_response': True,
        })
        assert missing['error']['status_code'] == 404
        print('Waiting for HTTP deletion poll to clear the temporary assignment...', flush=True)
        for _ in range(40):
            if client.rpc('server.filaman.status')['extruder_spools'].get(extruder) is None:
                break
            await asyncio.sleep(1)
        else:
            raise AssertionError('Deleted spool was not cleared within 40 seconds')
        print('PASS deletion events, immediate local clear, exact 404, external archival cleared by HTTP poll', flush=True)
        if backend_failures:
            raise AssertionError('Backend WebSocket delivery was incomplete: ' + repr(backend_failures))
        print('PASS backend added/updated/deleted events on root and spool channels', flush=True)
    finally:
        failures = []
        try:
            client.rpc('server.filaman.post_spool_id', {'spool_id': original, 'extruder': extruder})
        except Exception as exc:
            failures.append(('assignment', original, str(exc)))
        for resource, resource_id in reversed(created):
            try:
                if resource == 'spool':
                    # Compatibility DELETE archives. Permanently remove only
                    # this test's spool so inventory and its events are cleaned.
                    client.rpc('server.filaman.proxy', {
                        'request_method': 'DELETE',
                        'path': '/api/v1/spools/' + str(resource_id) + '/permanent',
                    })
                    continue
                client.proxy('DELETE', '/v1/' + resource + '/' + str(resource_id))
            except Exception as exc:
                # Some FilaMan plugin versions cannot delete filaments with
                # native child records. Clean up only our own generated data
                # through Core's deletion API and report the backend limitation.
                paths = {
                    'spool': '/api/v1/spools/' + str(resource_id) + '/permanent',
                    'filament': '/api/v1/filaments/' + str(resource_id) + '?force=true',
                    'vendor': '/api/v1/manufacturers/' + str(resource_id),
                }
                try:
                    client.rpc('server.filaman.proxy', {
                        'request_method': 'DELETE', 'path': paths[resource],
                    })
                except Exception as cleanup_exc:
                    failures.append((resource, resource_id, str(cleanup_exc)))
                else:
                    print('UPSTREAM LIMITATION compatible DELETE ' + resource + ': ' + str(exc)
                          + '; native cleanup succeeded', flush=True)
        if failures:
            raise RuntimeError('Temporary inventory cleanup failed: ' + repr(failures))
        print('PASS restored active spool and deleted temporary inventory', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-path', type=pathlib.Path, default=pathlib.Path.home() / 'printer_data')
    parser.add_argument('--origin', required=True, help='Actual browser origin for backend WebSocket tests')
    parser.add_argument('--write-test', action='store_true')
    asyncio.run(run(parser.parse_args()))
