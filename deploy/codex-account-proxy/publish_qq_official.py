"""Publish verified official profiles and native Fast defaults while QQ drains.

Use after select_official_profiles.py stage, the real executor acceptance, and
writing runtime-acceptance.json. No model calls, task replay, or runner restart.
"""
import json
from pathlib import Path
import subprocess
import sys

from upgrade_qq_runners import MaintenanceLease,guard_function,HapiStatus,wait_idle
import enable_qq_fast


def main():
    lease=MaintenanceLease(guard_function())
    backup=None
    try:
        lease.acquire()
        wait_idle(lease,HapiStatus(),180)
        backup=enable_qq_fast.apply(lease.owner)
        subprocess.run([sys.executable,str(Path(__file__).with_name('select_official_profiles.py')),'publish'],check=True,timeout=100)
        path=Path('/root/qq-official-cutover/native-fast-backup.json')
        path.write_text(json.dumps({'backup':str(backup)}));path.chmod(0o600)
        lease.assert_owned()
        print(json.dumps({'published':True,'scopes':['admin','public'],'nativeFast':True,'effort':'high'}),flush=True)
    except BaseException:
        if backup:
            try:enable_qq_fast.rollback(backup,lease.owner)
            except BaseException:print(json.dumps({'nativeFastRollback':'unconfirmed','backup':str(backup)}),flush=True)
        raise
    finally:lease.release()


if __name__=='__main__':main()
