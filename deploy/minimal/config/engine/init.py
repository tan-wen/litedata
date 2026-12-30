"""One-shot Compose jobs. Restrict each long-running service to its own files."""
import base64
import ipaddress
import json
import os
from pathlib import Path
import secrets
import sys

import bootstrap


ROOT = Path('/opt/platform/runtime')
STATE = Path('/state')
LOG = Path('/host-log')
KEYS = ROOT / 'credentials.json'
PASSWORDS = (
    'MYSQL_ROOT_PASSWORD', 'PLATFORM_DB_PASSWORD', 'DOLPHINSCHEDULER_DB_PASSWORD',
    'DOLPHINSCHEDULER_ADMIN_PASSWORD', 'DORIS_ROOT_PASSWORD', 'DORIS_PASSWORD',
    'DORIS_WRITER_PASSWORD', 'PLATFORM_ADMIN_PASSWORD', 'PLATFORM_INTERNAL_TOKEN',
)


def write(path, value, uid=0):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(value, encoding='utf-8')
    temporary.chmod(0o600)
    os.chown(temporary, uid, uid)
    temporary.replace(path)


def nodes():
    addresses = {role: ipaddress.IPv4Address(os.environ[f'DORIS_{role}_IP']) for role in ('FE', 'BE')}
    if addresses['FE'] == addresses['BE'] or any(ip.is_loopback or ip.is_unspecified for ip in addresses.values()):
        raise SystemExit('Doris requires two distinct, reachable IPv4 addresses.')
    return {role: str(address) for role, address in addresses.items()}


def prepare():
    ROOT.mkdir(exist_ok=True)
    ROOT.chmod(0o700)
    identity = ROOT / 'doris-nodes.json'
    expected = nodes()
    stores = [STATE / name for name in ('doris/fe', 'doris/be')]
    if identity.exists():
        if json.loads(identity.read_text()) != expected:
            raise SystemExit('Doris node addresses changed. Restore the original DORIS_NET_PREFIX before startup.')
    elif any(path.is_dir() and any(path.iterdir()) for path in stores):
        raise SystemExit('Unrecognized Doris data. Restore doris-nodes.json or migrate the old all-in-one installation.')
    if not KEYS.exists():
        mysql = STATE / 'mysql'
        if identity.exists() or (ROOT / 'engine.json').exists() or (mysql.is_dir() and any(mysql.iterdir())):
            raise SystemExit('Existing data without credentials.json. Restore data/secrets from backup.')
        values = {key: secrets.token_hex(24) for key in PASSWORDS}
        values['PLATFORM_ENCRYPTION_KEY'] = base64.b64encode(secrets.token_bytes(32)).decode()
        write(KEYS, json.dumps(values, indent=2))
    values = json.loads(KEYS.read_text())
    if any(len(values[key]) != 48 or not all(c in '0123456789abcdef' for c in values[key])
           for key in PASSWORDS) or len(base64.b64decode(values['PLATFORM_ENCRYPTION_KEY'], validate=True)) != 32:
        raise SystemExit('Invalid credentials.json. Restore the original file.')
    if not identity.exists():
        write(identity, json.dumps(expected))

    for role, uid in (('mysql', 999), ('doris', 0), ('scheduler', 0), ('platform', 10001)):
        directory = ROOT / role
        directory.mkdir(exist_ok=True)
        directory.chmod(0o700)
        os.chown(directory, uid, uid)
        logs = LOG / ('dolphinscheduler' if role == 'scheduler' else role)
        logs.mkdir(exist_ok=True)
        logs.chmod(0o750)
        os.chown(logs, uid, uid)
    for key in ('MYSQL_ROOT_PASSWORD', 'PLATFORM_DB_PASSWORD', 'DOLPHINSCHEDULER_DB_PASSWORD',
                'DOLPHINSCHEDULER_ADMIN_PASSWORD'):
        write(ROOT / 'mysql' / key, values[key], 999)
    write(ROOT / 'doris/root', values['DORIS_ROOT_PASSWORD'])
    write(ROOT / 'scheduler/worker.env',
          'SPRING_DATASOURCE_PASSWORD=' + values['DOLPHINSCHEDULER_DB_PASSWORD'] + '\n'
          'PLATFORM_INTERNAL_TOKEN=' + values['PLATFORM_INTERNAL_TOKEN'] + '\n'
          'DORIS_WRITER_PASSWORD=' + values['DORIS_WRITER_PASSWORD'] + '\n')
    print('Service credentials ready.')


def initialize():
    if json.loads((ROOT / 'doris-nodes.json').read_text()) != nodes():
        raise SystemExit('Unexpected Doris node addresses. Check DORIS_NET_PREFIX.')
    values = json.loads(KEYS.read_text())
    for key in ('DORIS_ROOT_PASSWORD', 'DORIS_PASSWORD', 'DORIS_WRITER_PASSWORD',
                'DOLPHINSCHEDULER_ADMIN_PASSWORD'):
        os.environ[key] = values[key]
    # Register the fixed BE heartbeat endpoint only once and wait for Alive.
    bootstrap.main()
    values.update(json.loads((ROOT / 'engine.json').read_text()))
    keys = ('PLATFORM_DB_PASSWORD', 'PLATFORM_ENCRYPTION_KEY', 'PLATFORM_ADMIN_PASSWORD',
            'PLATFORM_INTERNAL_TOKEN', 'DORIS_PASSWORD', 'DORIS_WRITER_PASSWORD',
            'DOLPHINSCHEDULER_PROJECT_CODE', 'DOLPHINSCHEDULER_TOKEN')
    write(ROOT / 'platform/secrets.properties', ''.join(f'{key}={values[key]}\n' for key in keys), 10001)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        {'prepare': prepare, 'initialize': initialize}[sys.argv[1]]()
    except Exception as error:
        # SQL, request bodies and connection errors can contain credentials.
        raise SystemExit(f'Initialization failed ({type(error).__name__}). Check data/secrets and service health.')
