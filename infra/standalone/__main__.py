"""python -m infra.standalone init|check|run|password"""
import argparse
import getpass
import json
import logging
from pathlib import Path

from .config import initialize, load, write_private


def main():
    parser = argparse.ArgumentParser(description='QQ Agent standalone host (OneBot + model API + Harness)')
    sub = parser.add_subparsers(dest='action',required=True)
    init = sub.add_parser('init',help='Create a new instance; never overwrite existing data')
    for option in ('directory','admin-qq','bot-qq','onebot-url','api-base','model'):
        init.add_argument('--'+option,required=True)
    init.add_argument('--origin',default='http://127.0.0.1:6193')
    init.add_argument('--username',default='admin')
    init.add_argument('--harness',choices=['claude-code','deepseek-harness'],default='deepseek-harness')
    for action in ('run','check','password'):
        command=sub.add_parser(action)
        command.add_argument('--config',required=True)
    args=parser.parse_args()
    try:
        if args.action=='init':
            path=initialize(args.directory,admin_qq=args.admin_qq,bot_qq=args.bot_qq,onebot_url=args.onebot_url,
                onebot_token=getpass.getpass('OneBot access token: '),username=args.username,
                password=getpass.getpass('New panel password (12+ characters): '),origin=args.origin,
                api_base=args.api_base,api_key=getpass.getpass('Model API key: '),model=args.model,harness=args.harness)
            print(f'Created {path}. Install/configure the native Harness service, then run check and run. No QQ message was sent.')
            return
        config=load(args.config)
        if args.action=='check':
            from plugin.astrbot_plugin_codex_qq_bridge.engine import QQConversationEngine
            print('Configuration and independent engine imports OK; no network or model call made.')
            return
        if args.action=='password':
            from .lock import InstanceLock
            from infra.admin_panel.local_auth import password_record
            from infra.admin_panel.state import PanelState
            path=Path(config['panelConfig']);panel=json.loads(path.read_text(encoding='utf-8'))
            lock=InstanceLock(Path(panel['bridgeDb']).parent)
            try:
                panel['localAdmin']=password_record(panel['localAdmin']['username'],getpass.getpass('New panel password: '))
                write_private(path,panel)
                with PanelState(panel['stateDir'],panel['bridgeDb']).db() as db: db.execute('DELETE FROM sessions')
            finally: lock.close()
            print('Password updated and sessions revoked. Start the standalone service to load it.')
            return
        from aiohttp import web
        from .service import create_app
        panel=json.loads(Path(config['panelConfig']).read_text(encoding='utf-8'))
        logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(name)s %(message)s')
        web.run_app(create_app(config),host='127.0.0.1',port=int(panel['port']),access_log=None,print=None)
    except (ValueError,KeyError,OSError,RuntimeError) as error:
        parser.exit(2,f'Configuration error: {type(error).__name__}. Check the required fields and local file permissions.\n')


if __name__=='__main__': main()
