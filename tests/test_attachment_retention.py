import os
import time
import unittest
from pathlib import Path
import test_group_concurrency as base


class AttachmentRetentionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=base.GroupConcurrencyTests.asyncSetUp
    asyncTearDown=base.GroupConcurrencyTests.asyncTearDown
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
