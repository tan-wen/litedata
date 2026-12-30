"""Assemble deploy/minimal from the repo. Never copy or use an installation's data."""
import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess
import zipfile

DEPLOY = Path(__file__).resolve().parent
REPO = DEPLOY.parent
DEST = DEPLOY / 'minimal'
EMPTY_DIRS = ('data', 'log', 'log/mysql', 'log/doris/fe', 'log/doris/be',
              'log/dolphinscheduler', 'log/platform')


def copy_text(source, destination):
    destination.write_bytes(source.read_bytes().replace(b'\r\n', b'\n'))


def write_archive(files):
    # Explicit payload list: never include an operator's data/, .env or other local files.
    output = REPO / 'output/litedata-minimal.zip'
    output.parent.mkdir(exist_ok=True)
    temporary = output.with_suffix('.zip.tmp')
    with zipfile.ZipFile(temporary, 'w') as archive:
        for directory in EMPTY_DIRS:
            archive.writestr(f'minimal/{directory}/', b'')
        for path in files:
            relative = path.relative_to(DEST) if path.is_relative_to(DEST) else Path(path.name)
            name = 'minimal/' + relative.as_posix()
            entry = zipfile.ZipInfo.from_file(path, name)
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | (0o755 if path.suffix == '.sh' else 0o644)) << 16
            if path.suffix in ('.jar', '.gz'):
                with path.open('rb') as source, archive.open(entry, 'w') as destination:
                    shutil.copyfileobj(source, destination)
            else:
                archive.writestr(entry, path.read_bytes().replace(b'\r\n', b'\n'), zipfile.ZIP_DEFLATED)
    temporary.replace(output)
    print('Deployment ZIP: ' + str(output))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--jar', type=Path, help='Use an existing executable platform JAR instead of running Maven')
    parser.add_argument('--engine-image', help='Reuse a local image built from deploy/dolphinscheduler/Dockerfile')
    args = parser.parse_args()
    jar = args.jar
    if not jar:
        wrapper = REPO / ('mvnw.cmd' if os.name == 'nt' else 'mvnw')
        subprocess.run([str(wrapper), '-B', '-ntp', 'verify'], cwd=REPO, check=True)
        jars = list((REPO / 'target').glob('litedata-*.jar'))
        if len(jars) != 1:
            raise SystemExit('Expected one executable target/litedata-*.jar')
        jar = jars[0]
    with zipfile.ZipFile(jar) as packaged:
        if 'BOOT-INF/classes/com/litedata/PlatformApplication.class' not in packaged.namelist():
            raise SystemExit('Expected an executable LiteData JAR')
    image = args.engine_image or 'litedata/engine-build:3.4.0-v1'
    if not args.engine_image:
        subprocess.run(['docker', 'build', '-t', image, '-f', 'deploy/dolphinscheduler/Dockerfile', '.'],
                       cwd=REPO, check=True)

    engine = DEST / 'config/engine/generated'
    mysql = DEST / 'config/mysql/generated'
    for directory in (engine, mysql, *(DEST / name for name in EMPTY_DIRS)):
        directory.mkdir(parents=True, exist_ok=True)
    # Include only DataX, JDBC and the matching task plugin from the clean build image.
    payload = engine / 'runtime.tar.gz'
    temporary = payload.with_suffix('.tmp')
    try:
        with temporary.open('wb') as output:
            subprocess.run(['docker', 'run', '--rm', '--network=none', '--entrypoint', 'tar', image,
                            '-C', '/opt', '-czf', '-', 'datax',
                            'dolphinscheduler/standalone-server/libs/mysql-connector-j-8.4.0.jar',
                            'dolphinscheduler/plugins/task-plugins/dolphinscheduler-task-shell.jar'],
                           stdout=output, check=True)
        temporary.replace(payload)
    finally:
        temporary.unlink(missing_ok=True)
    sources = {
        engine / 'bootstrap.py': DEPLOY / 'production/engine/bootstrap.py',
        **{engine / name: DEPLOY / 'dolphinscheduler' / name for name in
           ('run_pipeline.py', 'run_sql_task.py', 'start_worker.sh')},
        **{mysql / name: DEPLOY / 'mysql-platform' / name for name in
           ('01-scheduler.sh', 'dolphinscheduler_mysql.sql')},
    }
    for destination, source in sources.items():
        copy_text(source, destination)
    if jar.resolve() != DEST / 'litedata.jar':
        shutil.copyfile(jar, DEST / 'litedata.jar')
    for extra in ([], ['-f', 'compose.ports.yaml']):
        subprocess.run(['docker', 'compose', '-f', 'compose.yaml', *extra, 'config', '--quiet'], cwd=DEST, check=True)
    write_archive([DEST / 'compose.yaml', DEST / 'compose.ports.yaml', DEST / 'README.md', DEST / 'litedata.jar',
                   DEST / 'config/application.yml', DEST / 'config/doris.sh', DEST / 'config/log-maintenance.sh',
                   DEST / 'config/fe.conf', DEST / 'config/be.conf',
                   mysql.parent / 'init.sh',
                   engine.parent / 'Dockerfile', engine.parent / 'init.py',
                   payload, *sources, REPO / 'LICENSE', REPO / 'NOTICE'])
    print('Ready: deploy/minimal (docker compose up -d)')


if __name__ == '__main__':
    main()
