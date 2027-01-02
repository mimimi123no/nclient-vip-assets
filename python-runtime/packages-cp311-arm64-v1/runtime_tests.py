"""Real in-game computation tests. No print(), no Lua-generated success values.

Inputs contain a fresh nonce, matrices, numbers, graph and bytes supplied by the
host. Expected numerical answers are NOT supplied. The host independently checks
the JSON/SQLite/binary artifacts after this script completes in the game process.
"""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import heapq
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
import traceback
import zlib

ROOT = Path('/data/data/com.sandboxol.blockymods.channel.official/Media')
fixture = json.loads((ROOT / 'python_test_input.json').read_text(encoding='utf-8'))
nonce = fixture['nonce']
report = {'nonce': nonce, 'pid': os.getpid(), 'python': sys.version.split()[0],
          'started': time.time(), 'tests': {}, 'ok': False}


def record(name, operation):
    begin = time.perf_counter()
    try:
        value = operation()
        report['tests'][name] = {'ok': True, 'result': value, 'seconds': time.perf_counter() - begin}
    except BaseException:
        report['tests'][name] = {'ok': False, 'traceback': traceback.format_exc(),
                                 'seconds': time.perf_counter() - begin}


def imports():
    result = {}
    for name in ['pip', 'requests', 'openai', 'mcp', 'pydantic', 'pydantic_core', 'jiter', 'httpx', 'anyio']:
        module = importlib.import_module(name)
        distribution = name.replace('_', '-')
        result[name] = {'version': importlib.metadata.version(distribution), 'file': module.__file__}
    import pydantic_core._pydantic_core as core
    import jiter
    assert str(core.__file__).endswith('.so')
    assert str(jiter.__file__).endswith('.so')
    assert jiter.from_json(b'{"native":[3,5,8]}')['native'] == [3, 5, 8]
    assert core.from_json(b'{"answer":42}')['answer'] == 42
    result['native_extensions'] = {'pydantic_core': core.__file__, 'jiter': jiter.__file__}
    return result


def matrix_product():
    left, right = fixture['matrix_a'], fixture['matrix_b']
    assert len(left[0]) == len(right)
    return [[sum(left[i][k] * right[k][j] for k in range(len(right)))
             for j in range(len(right[0]))] for i in range(len(left))]


def graph_shortest_paths():
    nodes = fixture['graph_nodes']
    graph = [[] for _ in range(nodes)]
    for source, target, weight in fixture['graph_edges']:
        assert weight >= 0
        graph[source].append((target, weight))
    distance = [float('inf')] * nodes
    distance[0] = 0
    pending = [(0, 0)]
    while pending:
        cost, node = heapq.heappop(pending)
        if cost != distance[node]: continue
        for neighbor, weight in graph[node]:
            candidate = cost + weight
            if candidate < distance[neighbor]:
                distance[neighbor] = candidate
                heapq.heappush(pending, (candidate, neighbor))
    return [None if value == float('inf') else value for value in distance]


def sqlite_transactions():
    path = ROOT / ('python-test-' + nonce + '.sqlite')
    with sqlite3.connect(path) as connection:
        connection.execute('create table samples (position integer primary key, value integer not null)')
        connection.executemany('insert into samples values (?, ?)', enumerate(fixture['numbers']))
        connection.commit()
        original = connection.execute('select sum(value), count(*) from samples').fetchone()
        connection.execute('begin')
        connection.execute('update samples set value = 0')
        connection.rollback()
        assert connection.execute('select sum(value), count(*) from samples').fetchone() == original
    with sqlite3.connect(path) as connection:
        total, count = connection.execute('select sum(value), count(*) from samples').fetchone()
    return {'sum': total, 'count': count, 'file': str(path), 'rollback_verified': True}


def binary_roundtrip():
    original = base64.b64decode(fixture['binary_base64'], validate=True)
    compressed = zlib.compress(original, 9)
    assert zlib.decompress(compressed) == original
    path = ROOT / ('python-test-' + nonce + '.zlib')
    path.write_bytes(compressed)
    return {'input_bytes': len(original), 'compressed_bytes': len(compressed), 'file': str(path)}


def threading_work():
    lock = threading.Lock()
    counter = 0
    def run(start):
        nonlocal counter
        subtotal = 0
        for value in fixture['numbers'][start::4]:
            subtotal += value * value
            with lock: counter += 1
        return subtotal
    with ThreadPoolExecutor(max_workers=4) as pool:
        result = sum(pool.map(run, range(4)))
    assert counter == len(fixture['numbers'])
    return {'sum_of_squares': result, 'counter': counter, 'workers': 4}


def async_work():
    async def task(index, value, semaphore):
        async with semaphore:
            await asyncio.sleep(0)
            return (index + 1) * value
    async def run():
        semaphore = asyncio.Semaphore(7)
        return await asyncio.gather(*(task(i, v, semaphore) for i, v in enumerate(fixture['numbers'])))
    values = asyncio.run(run())
    return {'weighted_sum': sum(values), 'tasks': len(values)}


def requests_loopback():
    import requests
    observed = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert payload['nonce'] == nonce
            observed.append({'path': self.path, 'user_agent': self.headers.get('User-Agent')})
            response = json.dumps({'nonce': payload['nonce'], 'sum': sum(payload['values'])}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(response)))
            self.end_headers()
            self.wfile.write(response)
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(f'http://127.0.0.1:{server.server_port}/compute',
                                    json={'nonce': nonce, 'values': fixture['numbers']}, timeout=10)
            response.raise_for_status()
            payload = response.json()
            assert payload['nonce'] == nonce
            assert payload['sum'] == sum(fixture['numbers'])
            assert observed and 'python-requests/' in observed[0]['user_agent']
            return {'response': payload, 'server_observed': observed, 'port': server.server_port}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def openai_sdk_models():
    import httpx
    from openai import OpenAI
    from openai.types.chat import ChatCompletion
    # No API key was supplied: test actual SDK construction/model validation,
    # and explicitly make no claim of calling a model or the OpenAI service.
    with OpenAI(api_key='local-runtime-test-no-api-call', http_client=httpx.Client(trust_env=False)) as client:
        assert client.chat.completions is not None
        assert client.models is not None
    model = ChatCompletion.model_validate({
        'id': nonce, 'object': 'chat.completion', 'created': 0, 'model': 'schema-test-only',
        'choices': [], 'usage': {'prompt_tokens': 7, 'completion_tokens': 11, 'total_tokens': 18}})
    assert model.usage.total_tokens == 18
    return {'client_constructed': True, 'model_id': model.id,
            'parsed_token_total': model.usage.total_tokens, 'real_api_called': False}


def mcp_roundtrip():
    import anyio
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session
    server = FastMCP('nclient-' + nonce)
    @server.tool()
    def weighted_sum(values: list[int]) -> int:
        return sum((i + 1) * value for i, value in enumerate(values))
    async def run():
        with anyio.fail_after(15):
            async with create_connected_server_and_client_session(server._mcp_server) as client:
                tools = await client.list_tools()
                assert any(tool.name == 'weighted_sum' for tool in tools.tools)
                answer = await client.call_tool('weighted_sum', {'values': fixture['numbers']})
                assert not answer.isError
                value = int(answer.content[0].text)
                assert value == sum((i + 1) * n for i, n in enumerate(fixture['numbers']))
                return {'tools': [tool.name for tool in tools.tools], 'weighted_sum': value,
                        'transport': 'real MCP client/server memory streams', 'is_error': answer.isError}
    return anyio.run(run)


for name, operation in [
    ('imports_and_native_extensions', imports), ('matrix_product', matrix_product),
    ('dijkstra_shortest_paths', graph_shortest_paths), ('sqlite_transactions', sqlite_transactions),
    ('binary_zlib_roundtrip', binary_roundtrip), ('thread_pool', threading_work),
    ('asyncio_tasks', async_work), ('requests_http_loopback', requests_loopback),
    ('openai_sdk_models', openai_sdk_models), ('mcp_client_server_roundtrip', mcp_roundtrip),
]:
    record(name, operation)

report['ok'] = all(test['ok'] for test in report['tests'].values())
report['finished'] = time.time()
temporary = ROOT / 'python_test_report.json.tmp'
temporary.write_text(json.dumps(report, indent=2), encoding='utf-8')
temporary.replace(ROOT / 'python_test_report.json')
if not report['ok']:
    raise AssertionError('Some Python runtime tests failed; see python_test_report.json')
