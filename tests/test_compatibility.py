"""Protocol tests with Moonraker services replaced at the component boundary."""

import asyncio
import copy
import enum
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock


class RequestType(enum.IntFlag):
    GET = 1
    POST = 2


class ServerError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


class HistoryField:
    def __init__(self, name, provider, *args, **kwargs):
        self.name, self.provider = name, provider
        self.values = []
        self.tracker = types.SimpleNamespace(update=self.values.append)


package = types.ModuleType('_filaman_test')
package.__path__ = []
components = types.ModuleType('_filaman_test.components')
components.__path__ = []
common = types.ModuleType('_filaman_test.common')
common.RequestType = RequestType
common.HistoryFieldData = HistoryField
sys.modules.update({'_filaman_test': package, '_filaman_test.components': components,
                    '_filaman_test.common': common})
spec = importlib.util.spec_from_file_location(
    '_filaman_test.components.filaman', pathlib.Path(__file__).parents[1] / 'filaman.py'
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Response:
    def __init__(self, data=None, status=200, headers=None):
        self.data = {} if data is None else data
        self.status_code = status
        self.error = 'upstream failure' if status >= 400 else None
        self.headers = headers or {'content-type': 'application/json'}
        self.content = b'json'

    def json(self):
        return self.data

    def has_error(self):
        return self.status_code >= 400

    def raise_for_status(self):
        if self.has_error():
            raise ServerError(str(self.error), self.status_code)


class HttpClient:
    def __init__(self):
        self.responses, self.calls = [], []

    async def request(self, **kwargs):
        self.calls.append(kwargs)
        if not self.responses:
            raise AssertionError('Unexpected upstream request: ' + kwargs['url'])
        response = self.responses.pop(0)
        if callable(response):
            return response()
        return response


class Database:
    def __init__(self):
        self.data = {}

    async def get_item(self, namespace, key, default=None):
        return copy.deepcopy(self.data.get(key, default))

    def insert_item(self, namespace, key, value):
        self.data[key] = copy.deepcopy(value)


class Timer:
    def __init__(self):
        self.starts = 0

    def start(self):
        self.starts += 1

    def stop(self):
        pass


class Server:
    error = ServerError

    def __init__(self):
        self.http, self.db = HttpClient(), Database()
        self.fields, self.events, self.notifications = [], [], []
        self.notification_names = {}
        self.endpoints, self.methods, self.handlers, self.components = {}, {}, {}, {}
        self.timer = Timer()
        self.tasks = []
        self.services = {
            'http_client': self.http, 'database': self.db,
            'klippy_apis': types.SimpleNamespace(),
            'history': types.SimpleNamespace(register_auxiliary_field=self.fields.append),
            'announcements': types.SimpleNamespace(register_feed=lambda name: None),
        }

    def get_event_loop(self):
        return types.SimpleNamespace(
            register_timer=lambda callback: self.timer,
            create_task=self.create_task,
            get_loop_time=lambda: asyncio.get_running_loop().time(),
        )

    def create_task(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.append(task)
        return task

    def lookup_component(self, name):
        return self.services[name]

    def register_component(self, name, component):
        if name in self.components:
            raise ServerError('Duplicate component')
        self.components[name] = component

    def register_endpoint(self, name, methods, callback):
        self.endpoints[name] = (methods, callback)

    def register_notification(self, name, notify_name=None):
        self.notifications.append(name)
        self.notification_names[name] = notify_name or name.split(':')[-1]

    def register_remote_method(self, name, callback):
        self.methods[name] = callback

    def register_event_handler(self, name, callback):
        self.handlers[name] = callback

    def send_event(self, name, payload):
        self.events.append((name, copy.deepcopy(payload)))


class Config:
    error = ServerError

    def __init__(self, moonraker_server, **options):
        self.server = moonraker_server
        self.options = {'server': 'https://filaman.test', 'api_key': 'private-key', **options}
        self.parsed = {'filaman': {}}
        self.sections = {'filaman'}

    def get_server(self):
        return self.server

    def has_section(self, name):
        return name in self.sections

    def get(self, option, default=None):
        return self.options.get(option, default)

    def getint(self, option, default=None, **kwargs):
        return int(self.get(option, default))

    def getfloat(self, option, default=None, **kwargs):
        return float(self.get(option, default))

    def getboolean(self, option, default=None):
        return self.get(option, default)

    def getdict(self, option, default=None):
        return self.get(option, default)


class Request:
    def __init__(self, request_type=RequestType.POST, **params):
        self.params, self.request_type = params, request_type

    def get(self, name, default=None):
        return self.params.get(name, default)

    get_str = get
    get_boolean = get

    def get_int(self, name, default=None):
        if name not in self.params:
            return default
        try:
            return int(self.params[name])
        except (TypeError, ValueError):
            raise ServerError('Unable to convert argument to int')

    def get_request_type(self):
        return self.request_type


class Klippy:
    def __init__(self, manager, states):
        self.manager, self.states = manager, states
        self.commands, self.subscriptions, self.queries = [], [], []
        self.emit_updates = True

    async def get_object_list(self, default=None):
        return list(self.states)

    async def query_objects(self, objects):
        self.queries.append(objects)
        return {name: (copy.deepcopy(self.states[name]) if fields is None else
                       {field: copy.deepcopy(self.states[name].get(field)) for field in fields})
                for name, fields in objects.items()}

    async def subscribe_objects(self, objects, callback, default):
        self.subscriptions.append(objects)
        return await self.query_objects(objects)

    async def run_gcode(self, command):
        self.commands.append(command)
        for line in command.splitlines():
            parts = dict(part.split('=', 1) for part in line.split()[1:])
            value = None if parts['VALUE'] == 'None' else int(parts['VALUE'])
            if line.startswith('SAVE_VARIABLE '):
                self.states['save_variables']['variables'][parts['VARIABLE']] = value
            else:
                macro = 'gcode_macro ' + parts['MACRO']
                self.states[macro]['spool_id'] = value
                if self.emit_updates:
                    self.manager._handle_status_update({macro: {'spool_id': value}}, 0)


class CompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = Server()
        self.config = Config(self.server)
        self.manager = module.load_component(self.config)

    async def asyncTearDown(self):
        await asyncio.sleep(0)
        await self.manager.close()
        results = await asyncio.gather(*self.server.tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                raise result

    async def proxy(self, path='/v1/spool', method='GET', **params):
        self.manager.spoolman_connected = True
        return await self.manager._proxy_spoolman_request(
            Request(path=path, request_method=method, **params)
        )

    def test_native_api_and_component_alias_registered(self):
        self.assertIs(self.server.components['spoolman'], self.manager)
        self.assertEqual(self.config.parsed['spoolman'], {'server': 'https://filaman.test/spoolman'})
        self.assertNotIn('api_key', self.config.parsed['spoolman'])
        for prefix in ['filaman', 'spoolman']:
            for endpoint in ['spool_id', 'status', 'proxy', 'spool_ids', 'repush']:
                self.assertIn('/server/' + prefix + '/' + endpoint, self.server.endpoints)
            self.assertIn(prefix + '_set_active_spool', self.server.methods)
            self.assertIn(prefix + ':active_spool_set', self.server.notifications)
        self.assertEqual(self.server.endpoints['/server/spoolman/proxy'][1], self.manager._proxy_spoolman_request)
        self.assertEqual(self.server.endpoints['/server/filaman/proxy'][1], self.manager._proxy_filaman_request)
        self.assertEqual(self.server.notification_names['spoolman:active_spool_set'], 'active_spool_set')
        self.assertEqual(self.server.notification_names['filaman:active_spool_set'], 'filaman_active_spool_set')

    def test_spoolman_section_rejected_before_registration(self):
        config = Config(Server())
        config.sections.add('spoolman')
        with self.assertRaisesRegex(ServerError, 'Configure only'):
            module.load_component(config)
        self.assertFalse(config.server.endpoints)

    def test_server_url_with_native_api_suffix(self):
        for suffix in ['', '/api', '/api/v1', '/api/v1/']:
            config = Config(Server(), server='https://filaman.test/prefix' + suffix)
            manager = module.load_component(config)
            self.assertEqual(manager.api_url, 'https://filaman.test/prefix/api/v1')
            self.assertEqual(manager.spoolman_api_url, 'https://filaman.test/prefix/spoolman/api')

    def test_custom_spoolman_url_is_published(self):
        config = Config(Server(), spoolman_server='spools.test/compat/')
        manager = module.load_component(config)
        self.assertEqual(manager.spoolman_api_url, 'http://spools.test/compat/api')
        self.assertEqual(config.parsed['spoolman']['server'], 'http://spools.test/compat')

    def test_credentials_cannot_be_embedded_in_public_url(self):
        with self.assertRaisesRegex(ServerError, 'Invalid URL'):
            module.load_component(Config(Server(), spoolman_server='https://secret:token@filaman.test'))

    async def test_mainsail_and_fluidd_initialization(self):
        for path, data in [('/v1/info', {'version': '1.0.0'}),
                           ('/v1/health', {'status': 'healthy'}),
                           ('/v1/vendor', [{'id': 4, 'name': 'Vendor'}]),
                           ('/v1/spool', [{'id': 42, 'filament': {'name': 'PLA'}}]),
                           ('/v1/spool/42', {'id': 42}),
                           ('/v1/setting/currency', {'value': 'CAD', 'is_set': True, 'type': 'string'})]:
            with self.subTest(path=path):
                self.server.http.responses.append(Response(data))
                result = await self.proxy(path, use_v2_response=True)
                self.assertEqual(result['response'], data)
                self.assertIsNone(result['error'])
                self.assertEqual(self.server.http.calls[-1]['url'], 'https://filaman.test/spoolman/api' + path)
                self.assertEqual(self.server.http.calls[-1]['headers'], {})

    async def test_helixscreen_inline_query_and_separate_query(self):
        self.server.http.responses.append(Response([]))
        self.assertEqual(await self.proxy('/v1/filament?vendor.id=3', query='limit=1000'), [])
        self.assertEqual(self.server.http.calls[0]['url'], 'https://filaman.test/spoolman/api/v1/filament?vendor.id=3&limit=1000')

    async def test_all_supported_verbs_forward_body_unchanged(self):
        for method, path, body in [('POST', '/v1/spool', {'filament_id': 3}),
                                   ('PATCH', '/v1/spool/42', {'remaining_weight': 500}),
                                   ('PUT', '/v1/spool/42/use', {'use_weight': 2}),
                                   ('DELETE', '/v1/vendor/3', None)]:
            with self.subTest(method=method):
                self.server.http.responses.append(Response({'id': 42}))
                self.assertEqual(await self.proxy(path, method, body=body), {'id': 42})
                self.assertEqual(self.server.http.calls[-1]['method'], method)
                self.assertEqual(self.server.http.calls[-1]['body'], body)
        self.assertEqual(len(self.server.http.calls), 4)

    async def test_404_write_never_falls_back_to_native_api(self):
        self.server.http.responses.append(Response({'message': 'No spool'}, 404))
        result = await self.proxy('/v1/spool/42', 'PATCH', body={'comment': 'edit'}, use_v2_response=True)
        self.assertEqual(result, {'response': None, 'error': {'status_code': 404, 'message': 'No spool'}})
        self.assertEqual(len(self.server.http.calls), 1)

    async def test_unsupported_backend_operation_preserves_501(self):
        self.server.http.responses.append(Response({'detail': {'message': 'Use FilaMan'}}, 501))
        result = await self.proxy('/v1/field/filament/foo', 'POST', body={}, use_v2_response=True)
        self.assertEqual(result['error'], {'status_code': 501, 'message': 'Use FilaMan'})

    async def test_v1_error_raises(self):
        self.server.http.responses.append(Response({}, 403))
        with self.assertRaises(ServerError) as raised:
            await self.proxy()
        self.assertEqual(raised.exception.status_code, 403)

    async def test_v2_response_preserves_pagination_headers(self):
        self.server.http.responses.append(Response([], headers={'x-total-count': '57'}))
        result = await self.proxy(use_v2_response=True)
        self.assertEqual(result['response_headers'], {'x-total-count': '57'})

    async def test_offline_envelopes(self):
        request = Request(path='/v1/spool', request_method='GET', use_v2_response=True)
        result = await self.manager._proxy_spoolman_request(request)
        self.assertEqual(result['error']['status_code'], 503)
        request.params['use_v2_response'] = False
        with self.assertRaises(ServerError) as raised:
            await self.manager._proxy_spoolman_request(request)
        self.assertEqual(raised.exception.status_code, 503)
        self.assertFalse(self.server.http.calls)

    async def test_invalid_paths_cannot_escape_compatibility_api(self):
        for path in ['/v10/spool', '/api/v1/spool', '//other.test/v1/spool',
                     'https://other.test/v1/spool', '/v1/../admin',
                     '/v1/%2e%2e/admin', '/v1/%252e%252e/admin', '/v1/spool#secret',
                     '/v1/spool\\..\\admin', '/v1/spool\r\nX-Key: injected']:
            with self.subTest(path=path), self.assertRaises(ServerError):
                await self.proxy(path)
        self.assertFalse(self.server.http.calls)

    async def test_get_body_and_invalid_method_rejected(self):
        for params in [{'body': {}}, {'method': 'HEAD'}]:
            with self.assertRaises(ServerError):
                await self.proxy(**params)
        self.assertFalse(self.server.http.calls)

    async def test_filaman_native_proxy_retains_authentication_and_shape(self):
        data = {'items': [{'id': 42, 'filament': {'designation': 'PLA'}}], 'total': 1}
        self.server.http.responses.append(Response(data))
        result = await self.manager._proxy_filaman_request(
            Request(request_method='GET', path='/api/v1/spools', query='page=1', use_v2_response=True)
        )
        self.assertEqual(result['response'], data)
        self.assertEqual(self.server.http.calls[0]['url'], 'https://filaman.test/api/v1/spools?page=1')
        self.assertEqual(self.server.http.calls[0]['headers'], {'Authorization': 'ApiKey private-key'})

    async def test_assignment_is_shared_between_api_families(self):
        self.manager._known_extruders = {'extruder', 'extruder1'}
        self.server.http.responses.append(Response({'id': 42}))
        await self.manager._handle_spool_id_request(Request(spool_id=42))
        await asyncio.sleep(0)
        result = await self.manager._handle_spool_id_request(Request(RequestType.GET))
        self.assertEqual(result['spool_id'], 42)
        self.assertEqual(self.server.db.data['filaman.spool_id'], 42)
        self.assertEqual(self.server.db.data['spoolman.spool_id'], 42)
        for prefix in ['filaman', 'spoolman']:
            self.assertIn((prefix + ':active_spool_set', {'spool_id': 42}), self.server.events)
        self.assertEqual(self.manager.spool_history.values, [42])
        self.assertEqual(self.manager.spoolman_history.values, [42])
        await self.manager._handle_spool_id_request(Request(spool_id=9, extruder='extruder1'))
        self.assertEqual(self.manager.spool_id, 42)
        await self.manager._handle_spool_id_request(Request(spool_id=None))
        self.assertIsNone(self.manager.spool_id)
        self.assertEqual(self.manager.extruder_spools['extruder1'], 9)

    async def test_generic_printer_skips_snapmaker_only_push(self):
        await self.manager._push_spool_to_printer('extruder', 42)
        await self.manager._push_spool_to_printer('extruder', None)
        self.assertFalse(self.server.http.calls)

    async def test_availability_distinguishes_native_and_compatibility_api(self):
        self.server.http.responses.extend([Response({'items': []}), Response({}, 404)])
        await self.manager._check_api_available()
        await asyncio.sleep(0)
        status = await self.manager._handle_status_request(Request())
        self.assertTrue(status['filaman_connected'])
        self.assertFalse(status['spoolman_connected'])
        self.assertIn('Spoolman API plugin', status['spoolman_error'])
        self.server.http.responses.extend([Response({'items': []}), Response({'status': 'healthy'})])
        await self.manager._check_api_available()
        self.assertTrue(self.manager.spoolman_connected)
        self.assertIn(('spoolman:spoolman_status_changed', {'spoolman_connected': True}), self.server.events)
        self.manager._set_connected(False)
        self.assertFalse(self.manager.spoolman_connected)

    async def test_lifecycle_alias_starts_only_one_report_timer(self):
        self.manager._availability_loop = AsyncMock()
        await self.manager.component_init()
        await self.manager.component_init()
        await asyncio.sleep(0)
        self.manager._availability_loop.assert_awaited_once()
        self.assertEqual(self.server.timer.starts, 1)
        await self.manager.close()
        await self.manager.close()

    async def test_deleted_spool_clears_all_affected_extruders(self):
        self.manager.extruder_spools = {'extruder': 42, 'extruder1': 42, 'extruder2': 99}
        self.manager.spool_id = 42
        self.manager.pending_reports = {42: 5}
        self.server.http.responses.extend([Response({}, 404), Response({'id': 99})])
        # The component groups assignments by spool; use the requested ID
        # rather than relying on set iteration order.
        async def request(**kwargs):
            return Response({}, 404) if kwargs['url'].endswith('/42') else Response({'id': 99})
        self.server.http.request = request
        await self.manager._check_spool_deleted()
        self.assertEqual(self.manager.extruder_spools, {'extruder': None, 'extruder1': None, 'extruder2': 99})
        self.assertNotIn(42, self.manager.pending_reports)

    async def test_deletion_response_cannot_clear_new_assignment(self):
        self.manager.extruder_spools = {'extruder': 42}
        def changed_assignment():
            self.manager.extruder_spools['extruder'] = 99
            return Response({}, 404)
        self.server.http.responses.append(changed_assignment)
        await self.manager._check_spool_deleted()
        self.assertEqual(self.manager.extruder_spools['extruder'], 99)

    async def test_backend_archival_clears_assignment_during_poll(self):
        self.manager.spoolman_connected = True
        self.manager.extruder_spools = {'extruder': 42}
        self.manager.spool_id = 42
        self.server.http.responses.append(Response({'id': 42, 'archived': True}))
        await self.manager._check_spool_deleted()
        self.assertIsNone(self.manager.spool_id)
        self.assertTrue(self.server.http.calls[0]['url'].endswith('/spoolman/api/v1/spool/42'))
        self.assertEqual(self.server.http.calls[0]['headers'], {})

    async def test_successful_compatibility_delete_clears_assignment_immediately(self):
        self.manager.extruder_spools = {'extruder': 42, 'extruder1': 42}
        self.manager.spool_id = 42
        self.server.http.responses.append(Response({'message': 'deleted'}))
        await self.proxy('/v1/spool/42', 'DELETE')
        self.assertIsNone(self.manager.spool_id)
        self.assertEqual(self.manager.extruder_spools, {'extruder': None, 'extruder1': None})

    async def test_usage_remains_single_native_consumption_request(self):
        self.manager.api_connected = True
        self.manager.pending_reports = {42: 1000}
        self.server.http.responses.extend([
            Response({'id': 42, 'filament': {'density_g_cm3': 1.24, 'diameter_mm': 1.75}}),
            Response({'id': 1}),
        ])
        await self.manager.report_extrusion(0)
        self.assertEqual(len(self.server.http.calls), 2)
        self.assertTrue(self.server.http.calls[1]['url'].endswith('/api/v1/spools/42/consumptions'))
        self.assertLess(self.server.http.calls[1]['body']['delta_weight_g'], 0)
        self.assertFalse(self.manager.pending_reports)

    async def tool_printer(self, extra=None):
        states = {
            'extruder': {}, 'extruder1': {},
            'toolhead': {'extruder': 'extruder', 'position': [0, 0, 0, 0]},
            'tool T0': {'extruder': 'extruder'},
            'tool T1': {'extruder': 'extruder1'},
            'gcode_macro T0': {'spool_id': 10},
            'gcode_macro T1': {'spool_id': 11},
        }
        if extra:
            states.update(extra)
        klippy = Klippy(self.manager, states)
        self.manager.klippy_apis = klippy
        self.manager.repush_on_startup = False
        self.manager._check_spool_deleted = AsyncMock()
        await self.manager._handle_klippy_ready()
        return klippy

    async def test_tool_macro_startup_imports_each_extruder(self):
        klippy = await self.tool_printer()
        self.assertEqual(self.manager.extruder_spools, {'extruder': 10, 'extruder1': 11})
        self.assertEqual(self.manager.spool_id, 10)
        self.assertEqual(klippy.subscriptions[0]['gcode_macro T1'], ['spool_id'])
        self.assertFalse(klippy.commands)

    async def test_frontend_tool_edit_and_clear_update_filaman_without_echo(self):
        klippy = await self.tool_printer()
        self.manager._handle_status_update({'gcode_macro T1': {'spool_id': 19}}, 0)
        self.assertEqual(self.manager.extruder_spools['extruder1'], 19)
        self.assertEqual(self.manager.spool_id, 10)
        self.manager._handle_status_update({'gcode_macro T1': {'spool_id': None}}, 0)
        self.assertIsNone(self.manager.extruder_spools['extruder1'])
        self.assertFalse(klippy.commands)

    async def test_native_assignment_updates_macro_once(self):
        klippy = await self.tool_printer()
        self.manager.set_extruder_spool('extruder1', 21)
        await self.manager._tool_sync_task
        self.assertEqual(klippy.commands, ['SET_GCODE_VARIABLE MACRO=T1 VARIABLE=spool_id VALUE=21'])
        self.assertEqual(self.manager.extruder_spools['extruder1'], 21)
        self.assertFalse(self.manager._pending_tool_spools)
        self.assertFalse(self.manager._tool_spool_errors)

    async def test_klipper_restart_restores_saved_spool_into_unset_macro(self):
        self.manager.extruder_spools = {'extruder': 10, 'extruder1': 22}
        klippy = await self.tool_printer({'gcode_macro T1': {'spool_id': None}})
        await self.manager._tool_sync_task
        self.assertEqual(self.manager.extruder_spools['extruder1'], 22)
        self.assertEqual(klippy.states['gcode_macro T1']['spool_id'], 22)

    async def test_tool_object_mapping_overrides_macro_number(self):
        await self.tool_printer({'tool T7': {'extruder': 'extruder1'},
                                 'gcode_macro T7': {'spool_id': 70}})
        # T1 and T7 both claim extruder1; neither is a safe source.
        self.assertNotIn('extruder1', self.manager.extruder_spools)
        self.manager.klippy_apis.states.pop('gcode_macro T1')
        await self.manager._handle_klippy_ready()
        self.assertEqual(self.manager.extruder_spools['extruder1'], 70)
        self.assertEqual(self.manager._tool_macro_extruders['gcode_macro T7'], 'extruder1')

    async def test_numbered_macro_fallback_without_tool_objects(self):
        klippy = await self.tool_printer()
        klippy.states.pop('tool T0')
        klippy.states.pop('tool T1')
        await self.manager._handle_klippy_ready()
        self.assertEqual(self.manager._tool_macro_extruders, {
            'gcode_macro T0': 'extruder', 'gcode_macro T1': 'extruder1'
        })

    async def test_macro_without_spool_variable_is_not_written(self):
        klippy = await self.tool_printer({'gcode_macro T1': {'active': 1}})
        self.manager.set_extruder_spool('extruder1', 20)
        self.assertNotIn('gcode_macro T1', self.manager._tool_macro_extruders)
        self.assertIsNone(klippy.queries[0]['gcode_macro T1'])
        self.assertIsNone(self.manager._tool_sync_task)
        self.assertFalse(klippy.commands)

    async def test_mmu_macros_are_not_mapped_as_independent_extruders(self):
        klippy = await self.tool_printer()
        for name in ['tool T0', 'tool T1', 'extruder1']:
            klippy.states.pop(name)
        await self.manager._handle_klippy_ready()
        self.assertFalse(self.manager._tool_macro_extruders)

    async def test_excess_macros_disable_numbered_mapping(self):
        klippy = await self.tool_printer({'gcode_macro T2': {'spool_id': 12}})
        klippy.states.pop('tool T0')
        klippy.states.pop('tool T1')
        await self.manager._handle_klippy_ready()
        self.assertFalse(self.manager._tool_macro_extruders)

    async def test_bad_macro_values_do_not_clear_assignments(self):
        await self.tool_printer()
        for value in [True, False, 1.5, 'garbage', [], {}]:
            self.manager._handle_status_update({'gcode_macro T1': {'spool_id': value}}, 0)
            self.assertEqual(self.manager.extruder_spools['extruder1'], 11)

    async def test_tool_change_selects_imported_spool(self):
        await self.tool_printer()
        self.manager._handle_status_update({'toolhead': {'extruder': 'extruder1'}}, 0)
        self.assertEqual(self.manager.spool_id, 11)
        self.assertEqual(self.server.db.data['spoolman.spool_id'], 11)

    async def test_rapid_native_writes_ignore_old_command_echo(self):
        klippy = await self.tool_printer()
        entered, release = asyncio.Event(), asyncio.Event()
        original = klippy.run_gcode
        async def delayed(command):
            if not entered.is_set():
                entered.set()
                await release.wait()
            await original(command)
        klippy.run_gcode = delayed
        self.manager.set_extruder_spool('extruder1', 20)
        await entered.wait()
        self.manager.set_extruder_spool('extruder1', 21)
        release.set()
        await self.manager._tool_sync_task
        self.assertEqual(self.manager.extruder_spools['extruder1'], 21)
        self.assertEqual(klippy.states['gcode_macro T1']['spool_id'], 21)
        self.assertEqual(len(klippy.commands), 2)

    async def test_frontend_edit_during_write_is_reconciled(self):
        klippy = await self.tool_printer()
        original = klippy.run_gcode
        async def edited(command):
            await original(command)
            self.manager._handle_status_update({'gcode_macro T1': {'spool_id': 30}}, 0)
        klippy.run_gcode = edited
        self.manager.set_extruder_spool('extruder1', 20)
        await self.manager._tool_sync_task
        self.assertEqual(self.manager.extruder_spools['extruder1'], 30)

    async def test_failed_write_keeps_assignment_and_can_retry_same_id(self):
        klippy = await self.tool_printer()
        original = klippy.run_gcode
        klippy.run_gcode = AsyncMock(side_effect=ServerError('Klipper disconnected'))
        self.manager.set_extruder_spool('extruder1', 20)
        await self.manager._tool_sync_task
        self.assertEqual(self.manager.extruder_spools['extruder1'], 20)
        self.assertIn('gcode_macro T1', self.manager._tool_spool_errors)
        klippy.run_gcode = original
        self.manager.set_extruder_spool('extruder1', 20)
        await self.manager._tool_sync_task
        self.assertEqual(klippy.states['gcode_macro T1']['spool_id'], 20)
        self.assertFalse(self.manager._tool_spool_errors)

    async def test_missing_echo_is_confirmed_by_query(self):
        klippy = await self.tool_printer()
        klippy.emit_updates = False
        self.manager.set_extruder_spool('extruder1', 20)
        await self.manager._tool_sync_task
        self.assertEqual(self.manager._tool_macro_spools['gcode_macro T1'], 20)
        self.assertFalse(self.manager._tool_spool_errors)

    async def test_native_tool_assignment_updates_existing_saved_variable(self):
        klippy = await self.tool_printer({'save_variables': {'variables': {'t1__spool_id': 11}}})
        self.manager.set_extruder_spool('extruder1', 20)
        await self.manager._tool_sync_task
        self.assertEqual(klippy.states['save_variables']['variables']['t1__spool_id'], 20)
        self.manager.set_extruder_spool('extruder1', None)
        await self.manager._tool_sync_task
        self.assertIsNone(klippy.states['save_variables']['variables']['t1__spool_id'])


if __name__ == '__main__':
    unittest.main()
