"""MCP boundary regressions: native images, scoped auth, and error propagation."""
import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('qq_context_mcp',Path(__file__).resolve().parents[1]/'infra/qq-context-mcp.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class ContextMcpTests(unittest.TestCase):
    def test_tool_boundary_notice_reaches_model_without_replacing_tool_result(self):
        value={'ok':True,'result':{'text':'original tool result','live_conversation':{
            'message_ids':['next'],'consumed':False,'instruction':'read inbox before next long tool'}}}
        with patch.object(m,'request',return_value=(json.dumps(value).encode(),'application/json')):
            response=m.execute({'token':'scoped','action':'call','tool_name':'example','arguments':{}})
        self.assertEqual(json.loads(response['content'][0]['text']),value)
        self.assertNotIn('isError',response)

    def test_document_page_preserves_tail_cursor_without_claiming_native_read(self):
        page={'text':'尾页内容','hasMore':True,'nextOffset':32000,'completeRead':False}
        with patch.object(m,'request',return_value=(json.dumps(page).encode(),'application/json')) as request:
            response=m.execute({'token':'scoped','action':'attachment','attachment_id':'file','offset':16000})
        self.assertIn('offset=16000',request.call_args.args[1])
        request.assert_called_once()
        self.assertEqual(json.loads(response['content'][0]['text']),page)

    def test_pc_forward_cannot_redirect_scoped_token_to_another_host(self):
        with patch.object(m,'ENDPOINT','http://example.com:6190'):
            with self.assertRaisesRegex(ValueError,'local SSH forward'):m.request('private','/v1/tools')

    def test_image_is_native_content_and_has_receipt(self):
        calls=[]
        def request(token,path,payload=None):
            calls.append((token,path,payload))
            return (b'\x89PNG\r\n\x1a\n','image/png') if payload is None else (b'{"ok":true}','application/json')
        with patch.object(m,'request',request):
            response=m.execute({'token':'scoped','action':'attachment','attachment_id':'image1'})
        self.assertEqual(response['content'][0]['type'],'image')
        self.assertEqual(calls[-1],('scoped','/v1/attachment-receipts',{'attachment_ids':['image1']}))

    def test_revoked_token_returns_error_without_fake_attachment(self):
        with patch.object(m,'request',side_effect=RuntimeError('QQ context HTTP 403')):
            response=m.handle({'method':'tools/call','params':{'name':'request','arguments':{'token':'expired','action':'attachment','attachment_id':'x'}}})
        self.assertTrue(response['isError'])
        self.assertEqual([c['type'] for c in response['content']],['text'])

    def test_failed_receipt_cannot_claim_native_image_delivered(self):
        with patch.object(m,'request',side_effect=[(b'png','image/png'),RuntimeError('scope revoked')]):
            response=m.handle({'method':'tools/call','params':{'name':'request','arguments':{'token':'expired','action':'attachment','attachment_id':'x'}}})
        self.assertTrue(response['isError'])

    def test_malformed_action_cannot_invoke_arbitrary_http_path(self):
        with patch.object(m,'request') as request:
            with self.assertRaises(ValueError):m.execute({'token':'scoped','action':'/admin/delete'})
            request.assert_not_called()

if __name__=='__main__':unittest.main()
