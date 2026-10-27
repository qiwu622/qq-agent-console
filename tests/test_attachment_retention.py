import os
import time
import unittest
from pathlib import Path
import test_group_concurrency as base


class AttachmentRetentionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown=base.GroupConcurrencyTests.asyncTearDown
    async def test_100_mib_is_saved_but_one_extra_byte_is_rejected(self):
        source=Path(self.tmp.name)/'large.bin'
        self.plugin.config['max_file_mb']=100
        with source.open('wb') as f:f.truncate(100*1024*1024)
        saved=self.plugin._persist_sources([{'kind':'path','path':str(source)}])[0]
        self.assertNotIn('_archive_error',saved)
        self.assertNotEqual(saved['path'],str(source))
        self.assertEqual(Path(saved['path']).stat().st_size,100*1024*1024)
        with source.open('ab') as f:f.write(b'x')
        rejected=self.plugin._persist_sources([{'kind':'path','path':str(source)}])[0]
        self.assertIn('_archive_error',rejected)
        self.assertEqual(rejected['path'],str(source))

    async def test_runtime_reads_the_full_100_mib_and_rejects_oversize(self):
        from unittest.mock import patch
        with patch.object(base.runtime_mod,'AsyncHapiClient',lambda **kwargs:None):
            runtime=base.runtime_mod.CodexBridgeRuntime({},self.plugin.store,None)
        self.assertEqual(runtime.max_file_bytes,100*1024*1024)
        source=Path(self.tmp.name)/'runtime-large.bin'
        with source.open('wb') as f:f.truncate(100*1024*1024)
        raw,_,_=await runtime._read_source({'kind':'path','path':str(source)})
        self.assertEqual(len(raw),100*1024*1024)
        del raw
        with source.open('ab') as f:f.write(b'x')
        with self.assertRaises(ValueError):await runtime._read_source({'kind':'path','path':str(source)})
    async def test_old_source_mtime_does_not_expire_a_newly_received_file(self):
        source=Path(self.tmp.name)/'old-document.txt'
        source.write_text('important document')
        os.utime(source,(time.time()-90*86400,)*2)
        persisted=self.plugin._persist_sources([{'kind':'path','path':str(source),'name':'document.txt'}])[0]
        self.assertEqual(Path(persisted['path']).read_text(),'important document')
        self.assertLess(time.time()-Path(persisted['path']).stat().st_mtime,5)

    async def test_new_attachment_does_not_delete_existing_originals(self):
        self.plugin.ATTACHMENT_DIR.mkdir()
        old=self.plugin.ATTACHMENT_DIR/'existing.txt'
        old.write_text('referenced by unfinished work')
        os.utime(old,(time.time()-90*86400,)*2)
        self.plugin._persist_sources([{'kind':'url','url':'https://example.invalid/image'}])
        self.assertTrue(old.exists())


if __name__=='__main__':unittest.main()
