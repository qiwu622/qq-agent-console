"""Run test files separately: older fixtures intentionally replace imported modules."""
import os
import pathlib
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
root = pathlib.Path(__file__).resolve().parents[1]
failures = []
for path in sorted((root / 'tests').glob('test_*.py')):
    run = subprocess.run([sys.executable, '-X', 'utf8', str(path)], cwd=root, capture_output=True, text=True, encoding='utf8', errors='replace')
    print(path.name, 'PASS' if run.returncode == 0 else 'FAIL', flush=True)
    if run.returncode:
        failures.append(path.name)
        print((run.stdout + run.stderr)[-5000:])
print('Failed:', len(failures))
raise SystemExit(bool(failures))
