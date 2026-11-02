"""Render two independent SSH lanes from the installed, credential-scoped unit.

This only renders configuration. Deployment must drain work and back up units.
"""
import shlex


def split_work_link(effective_unit):
    commands = [line.removeprefix('ExecStart=') for line in effective_unit.splitlines()
                if line.startswith('ExecStart=') and line != 'ExecStart=']
    argv = shlex.split(commands[-1])
    if argv[0] != '/usr/bin/ssh':raise ValueError('expected SSH unit')
    options=[];local=[];remote=[];i=0
    while i < len(argv):
        if argv[i] in ('-L','-R'):
            (local if argv[i]=='-L' else remote).extend(argv[i:i+2]);i+=2
        else:options.append(argv[i]);i+=1
    if len(local)!=8 or len(remote)!=4:raise ValueError('unexpected forward layout')
    if {x.split(':')[1] for x in local[1::2]}!={'3006','3007','6191','8000'}:
        raise ValueError('unexpected local ports')
    if {x.split(':')[1] for x in remote[1::2]}!={'6190','6196'}:
        raise ValueError('unexpected reverse ports')
    if not options[-1].startswith('qq-work-link@'):raise ValueError('unexpected SSH identity')
    def command(forwards):
        return shlex.join(options[:-1]+forwards+options[-1:])
    forward='[Service]\nExecStart=\nExecStart='+command(local)+'\n'
    # Preserve the same systemd sandbox, credentials, SSH key and host-key checks.
    # Clear readiness checks for local listeners which this reverse lane lacks.
    reverse=effective_unit+'\n[Unit]\nDescription=Independent QQ tools and model return link\n[Service]\nExecStart=\nExecStart='+command(remote)+'\nExecStartPost=\n'
    return forward,reverse
