"""Upgrade file paging without changing a production MCP's image/auth policy."""
def upgrade(source):
    changes=[
        ("'limit':{'type':'integer','minimum':1,'maximum':100}},", "'limit':{'type':'integer','minimum':1,'maximum':100},\n    'offset':{'type':'integer','minimum':0,'description':'文件文本分页起点，续读使用上一页 nextOffset'}},"),
        ("elif action=='attachment':path='/v1/attachments/'+quote(args['attachment_id'])", "elif action=='attachment':path='/v1/attachments/'+quote(args['attachment_id'])+'?view=content&offset='+str(max(0,int(args.get('offset',0))))"),
        ("            return {'content':[{'type':'text','text':raw.decode('utf8','replace')[:16000]}]}",
         "            if mime!='application/json':raise ValueError('附件服务未提供文本分页；不能将二进制或截断内容当成已读')\n            page=json.loads(raw)\n            return {'content':[{'type':'text','text':json.dumps(page,ensure_ascii=False)}]}")]
    for old,new in changes:
        if source.count(old)!=1:raise ValueError('Production MCP changed; manual comparison required')
        source=source.replace(old,new,1)
    compile(source,'qq-context-mcp.py','exec')
    return source
