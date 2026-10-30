"""An OS-held instance lock; stale files alone never block a restart."""
import os
from pathlib import Path


class InstanceLock:
    def __init__(self, directory):
        path=Path(directory)/'.standalone.lock'
        self.handle=open(path,'a+b')
        path.chmod(0o600)
        try:
            if path.stat().st_size == 0:
                self.handle.write(b'0');self.handle.flush()
            self.handle.seek(0)
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self.handle.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            raise RuntimeError('This standalone instance is already running') from None

    def close(self):
        if not self.handle.closed:self.handle.close()
