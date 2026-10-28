"""Bounded document pages. Reading a page never implies the whole file was read."""
import codecs
import hashlib
from pathlib import Path
import zipfile
import xml.etree.ElementTree as ET

TEXT_SUFFIXES={'.txt','.md','.csv','.tsv','.json','.jsonl','.xml','.html','.htm','.log','.py','.js','.ts','.tsx','.jsx','.css','.yaml','.yml','.toml','.ini','.sql','.sh','.java','.c','.cpp','.h','.rs','.go'}


def text_parts(path, mime, name):
    suffix=Path(name).suffix.lower()
    if suffix=='.docx':
        with zipfile.ZipFile(path) as archive:
            info=archive.getinfo('word/document.xml')
            if info.file_size>32*1024*1024:raise ValueError('DOCX 解压内容超过 32MiB，未完整读取')
            with archive.open(info) as source:
                for _,node in ET.iterparse(source,events=('end',)):
                    if node.tag.endswith('}t') and node.text:yield node.text
                    elif node.tag.endswith('}p'):yield '\n'
                    node.clear()
        return
    if suffix=='.pdf' or mime=='application/pdf':
        from pypdf import PdfReader
        with open(path,'rb') as source:
            reader=PdfReader(source)
            if reader.is_encrypted:raise ValueError('PDF 已加密，需要先提供可读取的版本')
            for page in reader.pages:
                yield (page.extract_text() or '')+'\n'
        return
    if suffix not in TEXT_SUFFIXES and not mime.startswith('text/') and mime not in ('application/json','application/xml'):
        raise ValueError('此格式暂不支持文本解析；可下载原文件交给相应工具，不能视为已读取')
    with open(path,'rb') as source:sample=source.read(8192)
    if sample.startswith((codecs.BOM_UTF16_LE,codecs.BOM_UTF16_BE)):encoding='utf-16'
    else:
        if b'\0' in sample:raise ValueError('文件包含二进制内容，不能按文本读取')
        try:codecs.getincrementaldecoder('utf-8-sig')().decode(sample,final=False);encoding='utf-8-sig'
        except UnicodeDecodeError:
            try:sample.decode('gb18030');encoding='gb18030'
            except UnicodeDecodeError:raise ValueError('文本编码无法确认，请提供 UTF-8 文件')
    with open(path,encoding=encoding,errors='strict') as source:
        while True:
            part=source.read(8192)
            if not part:break
            yield part


def read_page(path, mime, name, offset=0, limit=16000):
    if not isinstance(offset,int) or offset<0 or offset>100*1024*1024:raise ValueError('invalid text offset')
    if not isinstance(limit,int) or not 1<=limit<=32000:raise ValueError('invalid text limit')
    stat=Path(path).stat()
    revision=hashlib.sha256(f'{stat.st_size}:{stat.st_mtime_ns}'.encode()).hexdigest()
    parts=text_parts(path,mime,name);selected=[];position=0;has_more=False
    try:
        for part in parts:
            end=position+len(part)
            if end>offset: selected.append(part[max(0,offset-position):max(0,offset+limit-position)])
            position=end
            if position>offset+limit:has_more=True;break
    finally:parts.close()
    text=''.join(selected)
    if offset==0 and not has_more and not text.strip():raise ValueError('文件未提取出可读文本；扫描 PDF 需要 OCR，未标记为已读')
    return dict(text=text,offset=offset,end=offset+len(text),hasMore=has_more,
                nextOffset=offset+len(text) if has_more else None,revision=revision,
                note='分页读取；hasMore=true 时继续使用 nextOffset，不能把本页当成完整文件')


if __name__=='__main__':
    import json
    import sys
    try:
        if sys.platform!='win32':
            import resource
            resource.setrlimit(resource.RLIMIT_AS,(512*1024*1024,512*1024*1024))
            resource.setrlimit(resource.RLIMIT_CPU,(20,20))
        print(json.dumps(read_page(sys.argv[1],sys.argv[2],sys.argv[3],int(sys.argv[4])),ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({'error':str(exc)[:300] or type(exc).__name__},ensure_ascii=False))
        sys.exit(1)
