import asyncio
import json
import os
import pathlib
import tempfile
import types
import unittest
from unittest.mock import patch

import api_helpers
from express_race import RaceModels, wrap_race_client
from google.genai import types as sdk
from models import OpenAIRequest


class Limited(Exception):
    code = 429


def answer(text, reason='STOP'):
    return sdk.GenerateContentResponse(candidates=[sdk.Candidate(index=0,
        content=sdk.Content(role='model', parts=[sdk.Part(text=text)]), finish_reason=reason)])


class BufferedModeTests(unittest.IsolatedAsyncioTestCase):
    def client(self, handlers):
        started, closed = [], []
        def factory(index):
            class Models:
                async def generate_content(self, **kwargs):
                    started.append(index)
                    return await handlers[index]()
                async def generate_content_stream(self, **kwargs):
                    raise AssertionError('Upstream streaming must not be called in buffered mode')
            class Client:
                aio = types.SimpleNamespace(models=Models())
                async def aclose(self): closed.append(index)
            return Client()
        with tempfile.TemporaryDirectory() as temp:
            proxies = pathlib.Path(temp) / 'proxies.json'
            proxies.write_text(json.dumps(['http://lane.invalid:1001', 'http://lane.invalid:1002']))
            with patch.dict(os.environ, {'VERTEX_RACE_PROXIES_FILE': str(proxies), 'VERTEX_RACE_WIDTH': '2'}):
                client = wrap_race_client(types.SimpleNamespace(), {'key': 'isolated-test'})
        client.aio.models = RaceModels([lambda i=i: factory(i) for i in range(2)])
        return client, started, closed

    def settings(self):
        return patch.object(api_helpers.app_state, 'get_setting', side_effect=lambda k,d=None:
            {'fake_streaming': True, 'fake_streaming_interval': 0.01,
             'retry_max': 2, 'retry_backoff_seconds': 0, 'safety_score': False}.get(k,d))

    async def test_stream_client_gets_no_text_before_complete_answer(self):
        gate = asyncio.Event()
        async def partial(): return answer('MUST_NOT_LEAK', 'MAX_TOKENS')
        async def complete():
            await gate.wait()
            return answer('COMPLETE_391')
        client, started, closed = self.client([partial, complete])
        request = OpenAIRequest(model='gemini-4-argon', stream=True,
            messages=[{'role':'user','content':'mock test'}])
        frames=[]
        async def read():
            response=await api_helpers.execute_gemini_call(client,'gemini-4-argon',lambda m:[],{},request)
            async for frame in response.body_iterator: frames.append(frame)
        with self.settings():
            task=asyncio.create_task(read())
            try:
                for _ in range(50):
                    if len(started)==2: break
                    await asyncio.sleep(.01)
                self.assertEqual(len(started),2)
                self.assertFalse(task.done())
                self.assertNotIn('MUST_NOT_LEAK',''.join(frames))
                self.assertNotIn('COMPLETE_391',''.join(frames))
                gate.set()
                await asyncio.wait_for(task,2)
            finally:
                if not task.done():task.cancel()
                await asyncio.gather(task,return_exceptions=True)
        body=''.join(frames)
        self.assertIn('COMPLETE_391',body)
        self.assertNotIn('MUST_NOT_LEAK',body)
        self.assertIn('[DONE]',body)
        self.assertIn('"finish_reason": "stop"',body)
        self.assertCountEqual(closed,[0,1])

    async def test_all_429_has_no_content_and_no_second_race(self):
        async def limited(): raise Limited('quota busy')
        client, started, closed=self.client([limited,limited])
        request=OpenAIRequest(model='gemini-4-argon',stream=True,messages=[{'role':'user','content':'mock test'}])
        with self.settings():
            response=await api_helpers.execute_gemini_call(client,'gemini-4-argon',lambda m:[],{},request)
            frames=''.join([f async for f in response.body_iterator])
        self.assertIn('429',frames)
        self.assertNotIn('"finish_reason": "stop"',frames)
        for line in frames.splitlines():
            if line.startswith('data:') and line[5:].strip()!='[DONE]':
                data=json.loads(line[5:])
                for choice in data.get('choices',[]):self.assertFalse(choice.get('delta',{}).get('content'))
        self.assertEqual(len(started),2)
        self.assertCountEqual(closed,[0,1])

    async def test_fast_complete_does_not_wait_for_slow_lane(self):
        cancelled=asyncio.Event()
        async def slow():
            try:await asyncio.Event().wait()
            finally:cancelled.set()
        async def fast():return answer('FIRST_COMPLETE')
        client,started,closed=self.client([slow,fast])
        result=await asyncio.wait_for(client.aio.models.generate_content(model='gemini-4-argon'),.5)
        self.assertEqual(result.candidates[0].content.parts[0].text,'FIRST_COMPLETE')
        self.assertTrue(cancelled.is_set())
        self.assertEqual(len(started),2)
        self.assertCountEqual(closed,[0,1])

    async def test_nonstream_client_receives_complete_json(self):
        async def partial(): return answer('MUST_NOT_LEAK','MAX_TOKENS')
        async def complete(): return answer('COMPLETE_391')
        client,started,closed=self.client([partial,complete])
        request=OpenAIRequest(model='gemini-4-argon',stream=False,messages=[{'role':'user','content':'mock test'}])
        with self.settings():
            response=await api_helpers.execute_gemini_call(client,'gemini-4-argon',lambda m:[],{},request)
        self.assertEqual(response.status_code,200)
        data=json.loads(response.body)
        self.assertEqual(data['choices'][0]['message']['content'],'COMPLETE_391')
        self.assertEqual(data['choices'][0]['finish_reason'],'stop')
        self.assertEqual(len(started),2)
        self.assertCountEqual(closed,[0,1])

if __name__=='__main__':unittest.main()
