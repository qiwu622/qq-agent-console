"""Load AstrBot once for the isolated runtime checks on small production hosts."""
import faulthandler
import runpy
from pathlib import Path


if __name__=='__main__':
    root=Path(__file__).resolve().parent
    # Bound the interpreter itself so a lost docker/SSH parent cannot leave an
    # unlimited isolated test process behind. This never targets the live bot.
    faulthandler.dump_traceback_later(150,exit=True)
    try:
        for name in ('verify_reply_isolation.py','verify_inbox_interruption.py',
                     'verify_followup_boundaries.py','verify_qq_receipt_confirmation.py',
                     'verify_chat_commands.py','verify_managed_desktop.py'):
            print('Isolated check: '+name,flush=True)
            try:
                runpy.run_path(str(root/name),run_name='__main__')
            except SystemExit as result:
                if result.code not in (0,None):raise
    finally:
        faulthandler.cancel_dump_traceback_later()
