import tempfile
import unittest
import zipfile
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'plugin'))
from astrbot_plugin_codex_qq_bridge.document_reader import read_page


class DocumentReaderTests(unittest.TestCase):
    def test_text_tail_is_available_in_contiguous_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'a.txt';content='中文'*20000+'TAIL';p.write_text(content,encoding='utf8')
            offset=0;parts=[]
            while True:
                page=read_page(p,'text/plain','a.txt',offset)
                parts.append(page['text'])
                if not page['hasMore']:break
                offset=page['nextOffset']
            self.assertEqual(''.join(parts),content)

    def test_docx_extracts_text_not_zip_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'a.docx'
            with zipfile.ZipFile(p,'w') as z:z.writestr('word/document.xml','<w:document xmlns:w="urn:word"><w:p><w:r><w:t>测试文档</w:t></w:r></w:p></w:document>')
            self.assertIn('测试文档',read_page(p,'application/octet-stream',p.name)['text'])

    def test_binary_and_invalid_offset_are_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'a.zip';p.write_bytes(b'PK\0\1')
            with self.assertRaises(ValueError):read_page(p,'application/octet-stream',p.name)
            with self.assertRaises(ValueError):read_page(p,'text/plain',p.name,-1)

    def test_pdf_text_and_encryption_are_distinguished(self):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'a.pdf';writer=PdfWriter();page=writer.add_blank_page(width=300,height=200)
            font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
            page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font})})
            stream=DecodedStreamObject();stream.set_data(b'BT /F1 12 Tf 10 100 Td (PDF text verified) Tj ET')
            page[NameObject('/Contents')]=writer._add_object(stream)
            with p.open('wb') as f:writer.write(f)
            self.assertIn('PDF text verified',read_page(p,'application/pdf',p.name)['text'])
            writer.encrypt('test-only')
            with p.open('wb') as f:writer.write(f)
            with self.assertRaisesRegex(ValueError,'加密'):read_page(p,'application/pdf',p.name)
            blank=PdfWriter();blank.add_blank_page(width=300,height=200)
            with p.open('wb') as f:blank.write(f)
            with self.assertRaisesRegex(ValueError,'OCR'):read_page(p,'application/pdf',p.name)


if __name__=='__main__':unittest.main()
