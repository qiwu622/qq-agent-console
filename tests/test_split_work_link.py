import importlib.util
from pathlib import Path
import shlex
import unittest

spec=importlib.util.spec_from_file_location('split_work_link',Path(__file__).resolve().parents[1]/'deploy/qq-reliability/split_work_link.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


class SplitLinkTests(unittest.TestCase):
    def test_lanes_keep_credentials_and_checks_without_sharing_forward_failures(self):
        unit='''[Service]
User=qq-work-link
LoadCredential=secret:/safe/file
ProtectSystem=strict
ExecStart=/usr/bin/ssh -NT -o ProxyCommand=/scoped/proxy -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -i /scoped/key -L 172.21.0.1:3006:127.0.0.1:3006 -L 172.21.0.1:3007:127.0.0.1:3007 -L 172.21.0.1:6191:127.0.0.1:6191 -L 127.0.0.1:8000:127.0.0.1:8000 -R 127.0.0.1:6190:/run/context.sock -R 127.0.0.1:6196:172.21.0.1:6196 qq-work-link@example
ExecStartPost=/check-local-listeners
'''
        forward,reverse=module.split_work_link(unit)
        def last(text):return shlex.split([x[10:] for x in text.splitlines() if x.startswith('ExecStart=') and len(x)>10][-1])
        first,second=last(forward),last(reverse)
        self.assertNotIn('-R',first);self.assertNotIn('-L',second)
        self.assertEqual(first.count('-L'),4);self.assertEqual(second.count('-R'),2)
        for args in [first,second]:
            for value in ['ProxyCommand=/scoped/proxy','StrictHostKeyChecking=yes','ExitOnForwardFailure=yes','/scoped/key']:
                self.assertIn(value,args)
        self.assertIn('LoadCredential=secret:/safe/file',reverse)
        self.assertIn('ProtectSystem=strict',reverse)
        self.assertTrue(reverse.endswith('ExecStartPost=\n'))
        with self.assertRaises(ValueError):module.split_work_link(unit.replace(':6190:',':9999:'))


if __name__=='__main__':unittest.main()
