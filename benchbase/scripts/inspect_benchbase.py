"""Read BenchBase build metadata and local source checkouts without changing either."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[2]
BASE = Path('/home/nhan/database-recovery')
JAR = BASE / 'dist/postgres/benchbase-postgres/benchbase.jar'


def inspect_build(jar):
    found = {}
    with zipfile.ZipFile(jar) as archive:
        for name in archive.namelist():
            if name.lower().endswith('git.properties') or name.upper() == 'META-INF/MANIFEST.MF':
                entries = []
                for line in archive.read(name).decode('utf-8', errors='replace').splitlines():
                    if any(key in line.lower() for key in ('commit', 'revision', 'build-time', 'build-jdk', 'implementation-version', 'git.branch')):
                        entries.append(line)
                if entries:
                    found[name] = entries
    return found


def main():
    report = {'jar_path': str(JAR), 'jar_sha256': hashlib.sha256(JAR.read_bytes()).hexdigest(),
              'embedded_build_metadata': inspect_build(JAR), 'source_checkouts': [],
              'note': 'Source HEAD alone does not establish which source commit produced the installed JAR.'}
    for current, directories, files in os.walk(BASE):
        path = Path(current)
        if len(path.relative_to(BASE).parts) > 3:
            directories[:] = []
            continue
        if '.git' in directories or '.git' in files:
            def git(*args):
                result = subprocess.run(['git', '-C', str(path), *args], capture_output=True,
                                        text=True, encoding='utf-8', errors='replace', timeout=20)
                return result.stdout.strip() if result.returncode == 0 else None
            report['source_checkouts'].append({'path': str(path), 'head': git('rev-parse', 'HEAD'),
                                               'working_tree_status': git('status', '--porcelain')})
            directories[:] = []
        else:
            directories[:] = [name for name in directories if name not in ('target','dist','node_modules','backups')]
    destination = ROOT / 'docs/architecture/benchbase-provenance.json'
    destination.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, indent=2))
    print(f'Saved: {destination}')


if __name__ == '__main__':
    main()
