"""Build PostgreSQL and MySQL BenchBase from the same pinned source and JDK.

Run in Ubuntu/WSL. No Docker, SQL, workload, pull, commit, merge or push.
Builds in a new local clone; never replaces existing distributions or source files.
Maven may download build dependencies. Reports/logs are saved in ignored paths.
"""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import zipfile
import tempfile
import uuid

from scripts.common import check_benchbase_pair as pair
from scripts.postgres import matched_protocol as protocol


def git(source, *args):
    result = subprocess.run(['git','-C',str(source),*args],capture_output=True,
                            text=True,encoding='utf-8',errors='replace',timeout=30)
    if result.returncode:
        raise ValueError('Local Git inspection failed: ' + (result.stderr or result.stdout).strip())
    return result.stdout.strip()


def source_guard(source, commit):
    if git(source,'rev-parse','HEAD').lower() != commit:
        raise ValueError('Local source HEAD differs from installed PostgreSQL JAR. Stop; do not pull/checkout/reset it automatically.')
    if git(source,'status','--porcelain','--untracked-files=no'):
        raise ValueError('Local source has tracked changes. Stop; changes will not be discarded.')
    for name in ('pom.xml','mvnw'):
        if not (source/name).is_file():
            raise ValueError('Missing source file: ' + str(source/name))


def safe_members(archive, destination):
    """Accept ordinary distribution files only; no traversal or link extraction."""
    destination = Path(destination).resolve()
    members = archive.getmembers()
    for member in members:
        name = member.name
        if (name.startswith(('/','\\')) or '\\' in name or
            not (member.isfile() or member.isdir())):
            raise ValueError('Unsupported path or link in distribution archive')
        (destination/name).resolve().relative_to(destination)
    return members


def extract_distribution(archive, stage):
    for member in safe_members(archive,stage):
        target = stage/member.name
        if member.isdir():
            target.mkdir(parents=True,exist_ok=True)
            continue
        target.parent.mkdir(parents=True,exist_ok=True)
        with archive.extractfile(member) as original,target.open('xb') as output:
            shutil.copyfileobj(original,output)
        target.chmod(member.mode & 0o777)


def run(args):
    pg_dist = args.pg_dist.expanduser().resolve()
    source = args.source.expanduser().resolve()
    pg_build = pair.jar_info(pg_dist,'postgres')
    java = pair.java_info(args.java_bin)
    source_guard(source,pg_build['embedded_commit'])
    executable = Path(java['executable'])
    java_home = executable.parent.parent
    javac = java_home/'bin/javac'
    if not javac.is_file():
        raise ValueError('Selected Java is not a full JDK: javac is missing')
    compiler = subprocess.run([str(javac),'-version'],capture_output=True,text=True,timeout=20)
    match = re.search(r'javac\s+(\d+)',compiler.stdout+compiler.stderr)
    if compiler.returncode or not match or int(match[1]) != java['major']:
        raise ValueError('javac and selected Java runtime versions do not match')
    if pg_build['max_base_class_major'] > java['major']+44:
        raise ValueError('Selected Java is too old for installed PostgreSQL BenchBase')
    if args.check_only:
        return {'passed':True,'check_only':True,'source':str(source),'commit':pg_build['embedded_commit'],
                'java':java,'profiles':['postgres','mysql'],'database_modified':False,'benchmark_executed':False}
    out = protocol.output_directory(None,'benchbase-pair-build')
    builds = Path.home()/'database-recovery/builds'
    builds.mkdir(parents=True,exist_ok=True)
    token = pg_build['embedded_commit'][:12]+'-'+uuid.uuid4().hex[:10]
    clone = builds/('paired-'+token)
    release = Path.home()/'database-recovery/dist/paired'/token
    log_path = out/'build.log'
    metadata = {'source':str(source),'build_clone':str(clone),'commit':pg_build['embedded_commit'],
                'java':java,'release':str(release),'database_modified':False,'benchmark_executed':False}
    (out/'build-plan.json').write_text(json.dumps(metadata,indent=2)+'\n',encoding='utf-8')
    env = dict(os.environ)
    env['JAVA_HOME'] = str(java_home)
    env['PATH'] = str(java_home/'bin')+os.pathsep+env.get('PATH','')
    print('Build log: '+str(log_path),flush=True)
    with log_path.open('wb') as log:
        # A local clone copies tracked files and Git provenance; no remote fetch/pull.
        cloned = subprocess.run(['git','clone','--local','--no-hardlinks','--no-tags',str(source),str(clone)],
                                stdout=log,stderr=subprocess.STDOUT,timeout=120)
        if cloned.returncode:
            raise ValueError('Local clone failed; see '+str(log_path))
        source_guard(clone,pg_build['embedded_commit'])
        release.mkdir(parents=True,exist_ok=False)
        completed_builds = {}
        for engine in ('postgres','mysql'):
            print('Building '+engine+' profile in isolated source clone; this may take several minutes.',flush=True)
            log.write(('\n=== PROFILE '+engine+' ===\n').encode())
            log.flush()
            built = subprocess.run(['bash','./mvnw','-B','clean','package','-P',engine],cwd=clone,env=env,
                                   stdout=log,stderr=subprocess.STDOUT,timeout=3600)
            if built.returncode:
                raise ValueError(engine+' Maven build failed; existing source/distributions/DB unchanged. See '+str(log_path))
            # Copy first profile to the release before the second clean can remove target/.
            archive_path = clone/('target/benchbase-'+engine+'.tgz')
            if not archive_path.is_file():
                raise ValueError('Build did not produce '+str(archive_path))
            engine_root = release/engine
            engine_root.mkdir()
            destination = engine_root/('benchbase-'+engine)
            with tempfile.TemporaryDirectory(prefix='.stage-',dir=engine_root) as temporary:
                stage = Path(temporary)
                with tarfile.open(archive_path,'r:gz') as archive:
                    extract_distribution(archive,stage)
                jars = list(stage.rglob('benchbase.jar'))
                if len(jars)!=1:
                    raise ValueError('Expected one distribution benchbase.jar for '+engine)
                candidate = jars[0].parent
                build = pair.jar_info(candidate,engine)
                if build['embedded_commit'] != pg_build['embedded_commit']:
                    raise ValueError('Built '+engine+' JAR commit does not match pinned source')
                candidate.rename(destination)
            completed_builds[engine] = pair.jar_info(destination,engine)
    source_guard(source,pg_build['embedded_commit'])
    compared = pair.compare({'build':completed_builds['postgres'],'java':java},
                            {'build':completed_builds['mysql'],'java':java})
    if not compared['passed']:
        raise ValueError('New build pair failed runtime/bytecode gate: '+str(compared['problems']))
    result = {'passed':True,'built':True,'profiles':['postgres','mysql'],
              **metadata,'pair':compared,'build_log':str(log_path),'output':str(out),
              'postgres_distribution':str(release/'postgres/benchbase-postgres'),
              'mysql_distribution':str(release/'mysql/benchbase-mysql')}
    # This marker exists only for a complete, validated pair; partial builds are preserved.
    (release/'pair.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    return result


def main():
    base = Path.home()/'database-recovery'
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,default=base/'tools/benchbase')
    parser.add_argument('--pg-dist',type=Path,default=base/'dist/postgres/benchbase-postgres')
    parser.add_argument('--java-bin',default=os.environ.get('JAVA_BIN','java'))
    parser.add_argument('--check-only',action='store_true')
    args=parser.parse_args()
    try:
        result=run(args)
    except (OSError,ValueError,subprocess.TimeoutExpired,tarfile.TarError,zipfile.BadZipFile) as error:
        result={'passed':False,'error':str(error),'database_modified':False,'benchmark_executed':False}
    if result.get('output'):
        (Path(result['output'])/'result.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,indent=2))
    return 0 if result['passed'] else 2


if __name__=='__main__':
    raise SystemExit(main())
