"""Run real model probes locally on the server, without sending QQ messages."""
import base64
import concurrent.futures
import json
import struct
import time
import urllib.request
import uuid
import zlib

MODEL = 'mimo-v2.6-flash-free'
BASE = 'http://127.0.0.1:8790/v1'


def request(input, **extra):
    body = dict(model=MODEL, input=input, stream=False, max_output_tokens=1500, reasoning={'effort': 'low'}, **extra)
    req = urllib.request.Request(BASE + '/responses', json.dumps(body).encode(), {'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=160) as response:
        return json.load(response)


def answer(result):
    assert result['status'] == 'completed', result.get('status')
    return '\n'.join(p.get('text', '') for item in result['output'] for p in item.get('content', []))


def tool_roundtrip():
    tools = [{'type': 'function', 'name': 'lookup_validation_code', 'description': 'Get the current validation code.',
              'parameters': {'type': 'object', 'properties': {'key': {'type': 'string'}}, 'required': ['key']}}]
    items = [{'role': 'user', 'content': 'Call lookup_validation_code with key "check". Then repeat the tool result verbatim. Do not guess the result.'}]
    first = request(items, tools=tools)
    calls = [item for item in first['output'] if item['type'] == 'function_call']
    assert len(calls) == 1 and calls[0]['name'] == 'lookup_validation_code', first
    assert json.loads(calls[0]['arguments'])['key'] == 'check'
    code = 'VERIFIED_' + uuid.uuid4().hex[:12]
    items.extend(first['output'])
    items.append({'type': 'function_call_output', 'call_id': calls[0]['call_id'], 'output': code})
    result = answer(request(items, tools=tools))
    assert code in result, result
    return {'toolCall': True, 'toolResultReturned': True}


def png(rgb):
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data) & 0xffffffff)
    raw = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', 128, 128, 8, 2, 0, 0, 0))
    raw += chunk(b'IDAT', zlib.compress((b'\0' + bytes(rgb) * 128) * 128)) + chunk(b'IEND', b'')
    return 'data:image/png;base64,' + base64.b64encode(raw).decode()


def four_images():
    parts = [{'type': 'input_text', 'text': 'Name the solid color of EACH of these four images in order. Reply with four English color names only.'}]
    parts.extend({'type': 'input_image', 'image_url': png(rgb)} for rgb in [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)])
    result = answer(request([{'role': 'user', 'content': parts}])).lower()
    positions = [result.find(color) for color in ['red', 'green', 'blue', 'yellow']]
    assert all(pos >= 0 for pos in positions) and positions == sorted(positions), result
    return {'images': 4, 'answer': result}


if __name__ == '__main__':
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        pending = {pool.submit(fn): name for name, fn in [('tools', tool_roundtrip), ('four_images', four_images)]}
        for future in concurrent.futures.as_completed(pending):
            try:
                print(json.dumps({'test': pending[future], 'passed': True, 'result': future.result()}, ensure_ascii=False), flush=True)
            except Exception as exc:
                print(json.dumps({'test': pending[future], 'passed': False, 'error': str(exc)[:1000]}, ensure_ascii=False), flush=True)
