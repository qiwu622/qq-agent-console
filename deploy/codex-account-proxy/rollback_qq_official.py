"""Restore this cutover's previous QQ selections and native Fast defaults.

Leaves the task DB, official login, account adapter and independent proxy intact.
Refuses to overwrite later operator changes. No model calls or message replay.
"""
import json
from pathlib import Path
import subprocess
import sys

from upgrade_qq_runners import MaintenanceLease,guard_function,HapiStatus,wait_idle
import enable_qq_fast


def main():
    backup=json.loads(Path('/root/qq-official-cutover/native-fast-backup.json').read_text())['backup']
    lease=MaintenanceLease(guard_function())
    try:
        lease.acquire();wait_idle(lease,HapiStatus(),180)
        subprocess.run([sys.executable,str(Path(__file__).with_name('select_official_profiles.py')),'rollback'],check=True,timeout=100)
        enable_qq_fast.rollback(backup,lease.owner)
        print(json.dumps({'restored':True,'taskDatabaseReplaced':False,'QQReplay':False}),flush=True)
    finally:lease.release()


if __name__=='__main__':main()
