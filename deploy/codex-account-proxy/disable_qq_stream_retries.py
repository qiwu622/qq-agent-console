#!/usr/bin/env python3
"""Disable implicit stream replay for the selected QQ Codex providers.

  disable_qq_stream_retries.py apply --lease-owner OWNER
  disable_qq_stream_retries.py rollback BACKUP_PATH --lease-owner OWNER

The caller owns, renews and releases the deployment lease and drains active
work before applying. This script never calls a model, restarts a process or
changes request retries, credentials, model selection, Fast or permissions.
Backups are independent of enable_qq_fast.py and contain private configuration.
"""
import argparse
import copy
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
import tomllib

from enable_qq_fast import Failure, atomic, digest, require_lease


PATHS = (Path('/root/.codex/qq-opencode/config.toml'),
         Path('/home/qqcodex/.codex/qq-opencode/config.toml'))
BACKUPS = Path('/root/qq-official-backups')
PREFIX = 'qq-stream-retries-'


def transformed(content):
    """Modify only the effective provider; reject unfamiliar TOML layouts."""
    try:
        text = content.decode('utf-8')
        before = tomllib.loads(text)
        name = before.get('model_provider')
        providers = before.get('model_providers', {})
        provider = providers.get(name) if isinstance(name, str) and isinstance(providers, dict) else None
        if not name or not isinstance(provider, dict) or provider.get('wire_api') != 'responses':
            raise Failure('selected_responses_provider_required')
        expected = copy.deepcopy(before)
        expected['model_providers'][name]['stream_max_retries'] = 0
        # Parsing each header handles dotted/quoted provider names without
        # matching a different provider or synthesizing a duplicate TOML table.
        headers = list(re.finditer(r'(?m)^[ \t]*\[[^\r\n]*\](?:[ \t]*#[^\r\n]*)?[ \t]*(?:\r?\n|$)', text))
        matched = []
        for index, header in enumerate(headers):
            try:
                parsed = tomllib.loads(header.group().rstrip('\r\n') + '\n__qq_probe__ = 1\n')
            except tomllib.TOMLDecodeError:
                continue
            if parsed == {'model_providers': {name: {'__qq_probe__': 1}}}:
                matched.append((index, header))
        if len(matched) != 1:
            raise Failure('unsupported_provider_toml_layout')
        index, header = matched[0]
        start = header.end()
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        newline = '\r\n' if '\r\n' in text else '\n'
        block = text[start:end]
        key = r'(?:stream_max_retries|"stream_max_retries"|\'stream_max_retries\')'
        pattern = r'(?m)^[ \t]*' + key + r'[ \t]*=[^\r\n]*'
        if re.search(pattern, block):
            block = re.sub(pattern, 'stream_max_retries = 0', block, count=1)
        else:
            block = 'stream_max_retries = 0' + newline + block
        separator = newline if start and text[start - 1] not in '\r\n' else ''
        result = (text[:start] + separator + block + text[end:]).encode('utf-8')
        if tomllib.loads(result.decode('utf-8')) != expected:
            raise Failure('unexpected_toml_semantic_change')
        return result
    except (UnicodeError, tomllib.TOMLDecodeError):
        # TOML parser errors may include a credential-bearing source line.
        raise Failure('invalid_provider_toml') from None


def metadata_matches(path, record):
    if path.is_symlink() or not path.is_file():
        return False
    current = path.stat()
    return (stat.S_IMODE(current.st_mode) == record['mode']
            and current.st_uid == record['uid'] and current.st_gid == record['gid'])


def validated_backup(folder):
    folder = Path(folder)
    if folder.is_symlink():
        raise Failure('invalid_backup_path')
    folder = folder.resolve()
    if folder.parent != BACKUPS.resolve() or not folder.name.startswith(PREFIX):
        raise Failure('invalid_backup_path')
    manifest = folder / 'manifest.json'
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 16384:
        raise Failure('invalid_backup_manifest')
    records = json.loads(manifest.read_text())
    if not isinstance(records, list) or len(records) != len(PATHS) or any(not isinstance(r, dict) for r in records):
        raise Failure('invalid_backup_manifest')
    if [r.get('path') for r in records] != [str(p) for p in PATHS]:
        raise Failure('unexpected_backup_targets')
    for index, record in enumerate(records):
        if record.get('saved') != str(index) + '.toml':
            raise Failure('invalid_backup_filename')
        if (any(type(record.get(k)) is not int or record[k] < 0 for k in ('mode', 'uid', 'gid'))
                or record['mode'] > 0o777
                or any(not isinstance(record.get(k), str) or not re.fullmatch('[0-9a-f]{64}', record[k])
                       for k in ('beforeSha256', 'afterSha256'))):
            raise Failure('invalid_backup_manifest')
        saved = folder / record['saved']
        if saved.is_symlink() or not saved.is_file():
            raise Failure('invalid_backup_file')
        original = saved.read_bytes()
        if digest(original) != record['beforeSha256']:
            raise Failure('backup_digest_mismatch')
        if digest(transformed(original)) != record['afterSha256']:
            raise Failure('backup_transform_mismatch')
    return folder, records


def rollback(folder, owner):
    require_lease(owner)
    folder, records = validated_backup(folder)
    # Validate both before restoring either; later config edits must survive.
    for path, record in zip(PATHS, records):
        if (not metadata_matches(path, record)
                or digest(path.read_bytes()) not in (record['beforeSha256'], record['afterSha256'])):
            raise Failure('config_changed_since_stream_update')
    for path, record in zip(PATHS, records):
        require_lease(owner)
        if (not metadata_matches(path, record)
                or digest(path.read_bytes()) not in (record['beforeSha256'], record['afterSha256'])):
            raise Failure('config_changed_during_rollback')
        atomic(path, (folder / record['saved']).read_bytes(), record['mode'], record['uid'], record['gid'])
        if not metadata_matches(path, record) or digest(path.read_bytes()) != record['beforeSha256']:
            raise Failure('rollback_verification_failed')
    require_lease(owner)
    return folder


def apply(owner):
    require_lease(owner)
    prepared = []
    for path in PATHS:
        if path.is_symlink() or not path.is_file():
            raise Failure('config_must_be_regular_file')
        current = path.stat()
        content = path.read_bytes()
        prepared.append((path, current, content, transformed(content)))
    BACKUPS.mkdir(mode=0o700, exist_ok=True)
    folder = BACKUPS / (PREFIX + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(4))
    folder.mkdir(mode=0o700)
    records = []
    for index, (path, current, content, updated) in enumerate(prepared):
        name = str(index) + '.toml'
        atomic(folder / name, content)
        records.append(dict(path=str(path), saved=name, uid=current.st_uid, gid=current.st_gid,
                            mode=stat.S_IMODE(current.st_mode), beforeSha256=digest(content), afterSha256=digest(updated)))
    atomic(folder / 'manifest.json', json.dumps(records).encode())
    validated_backup(folder)
    print(json.dumps(dict(stage='backup', backup=str(folder))), flush=True)
    # Recheck both targets after backups, before the first target mutation.
    for path, record in zip(PATHS, records):
        if not metadata_matches(path, record) or digest(path.read_bytes()) != record['beforeSha256']:
            raise Failure('config_changed_during_preflight')
    try:
        for (path, _, _, updated), record in zip(prepared, records):
            require_lease(owner)
            if not metadata_matches(path, record) or digest(path.read_bytes()) != record['beforeSha256']:
                raise Failure('config_changed_during_preflight')
            atomic(path, updated, record['mode'], record['uid'], record['gid'])
            if not metadata_matches(path, record) or path.read_bytes() != updated:
                raise Failure('stream_config_verification_failed')
        require_lease(owner)
    except BaseException:
        try:
            rollback(folder, owner)
            print(json.dumps(dict(stage='rollback_verified', backup=str(folder))), flush=True)
        except BaseException:
            print(json.dumps(dict(stage='rollback_incomplete', backup=str(folder))), flush=True)
        raise
    return folder


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('apply', 'rollback'))
    parser.add_argument('backup', nargs='?')
    parser.add_argument('--lease-owner', required=True)
    args = parser.parse_args()
    if not hasattr(os, 'geteuid') or os.geteuid() != 0:
        raise Failure('linux_root_required')
    if (args.action == 'rollback') != bool(args.backup):
        raise Failure('backup_required_only_for_rollback')
    os.umask(0o077)
    folder = apply(args.lease_owner) if args.action == 'apply' else rollback(args.backup, args.lease_owner)
    print(json.dumps(dict(stage='applied' if args.action == 'apply' else 'restored', backup=str(folder),
                          implicitStreamRetriesDisabled=args.action == 'apply', modelCalls=0, restarts=0)), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(json.dumps(dict(stage='failed', reason=str(exc) if isinstance(exc, Failure) else type(exc).__name__)), flush=True)
        raise SystemExit(1)
