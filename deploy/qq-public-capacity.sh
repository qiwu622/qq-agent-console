#!/bin/sh
set -eu
# HAPI + Node + Codex use multiple threads even with a single model turn.
# Keep the existing memory cap and sandbox; avoid pthread EAGAIN at TasksMax=96.
systemctl set-property hapi-runner-public.service TasksMax=256
systemctl show hapi-runner-public.service -p TasksCurrent -p TasksMax -p MemoryMax
