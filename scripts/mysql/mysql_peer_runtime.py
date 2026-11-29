"""Prepare the supplied MySQL BenchBase runtime; read-only JDBC check by default.

The supplied dirty build is explicitly accepted as an independent MySQL runtime,
not proof of source equality with PostgreSQL. No SQL import/reset or Maven build.
"""

# Support direct CLI execution and repository package imports.
if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from urllib.parse import urlsplit
import uuid
import xml.etree.ElementTree as ET
import zipfile

from scripts.common.premeasurement_check import ROOT, config_check
from scripts.common import check_benchbase_pair as pair
from scripts.common.build_benchbase_pair import extract_distribution
from scripts.postgres import matched_protocol as protocol
from scripts.postgres import smallbank_seed

ARCHIVE=ROOT/'results/raw/benchbase-peer-incoming/benchbase-mysql.tar.gz'
ARCHIVE_SHA='48b3db88f2c9c96e8b3d01acee56d70d42de91f1d757202ddee981406431851b'
JAR_SHA='d43d46e948258813f41b4748ec144391279b8d7469391ea6c9e0b4d58c055bef'


def inspect_supplied(distribution):
    jar=distribution/'benchbase.jar'
    if smallbank_seed.sha(jar)!=JAR_SHA:
        raise ValueError('Installed MySQL JAR differs from supplied package; no execution')
    # This path is specific to the user-approved supplied archive, not a global gate bypass.
    with zipfile.ZipFile(jar) as archive:
        properties=dict(line.split('=',1) for line in archive.read('git.properties').decode().splitlines()
                        if '=' in line and not line.startswith('#'))
        classes=[]
        for name in archive.namelist():
            if name.endswith('.class') and not name.startswith('META-INF/versions/'):
                with archive.open(name) as stream:
                    header=stream.read(8)
                if len(header)!=8 or header[:4]!=b'\xca\xfe\xba\xbe':
                    raise ValueError('Invalid class header')
                classes.append(int.from_bytes(header[6:8],'big'))
        manifest=archive.read('META-INF/MANIFEST.MF').decode().replace('\r\n','\n').replace('\n ','')
    if not classes:
        raise ValueError('No Java base classes')
    classpath=next(line.split(': ',1)[1].split() for line in manifest.splitlines() if line.startswith('Class-Path:'))
    for name in classpath:
        path=(distribution/name).resolve()
        path.relative_to(distribution.resolve())
        if not path.is_file():
            raise ValueError('Missing supplied JAR dependency: '+name)
    if not (distribution/'config/plugin.xml').is_file():
        raise ValueError('Missing plugin.xml')
    return {'jar_sha256':JAR_SHA,'embedded_commit':properties.get('git.commit.id.full'),
            'branch':properties.get('git.branch'),'source_dirty':properties.get('git.dirty'),
            'minimum_java_major':max(classes)-44,'dependencies':len(classpath),
            'source_equality_with_postgres':'unconfirmed; supplied package accepted for independent MySQL execution'}


def install_distribution():
    if smallbank_seed.sha(ARCHIVE)!=ARCHIVE_SHA:
        raise ValueError('Incoming archive checksum changed; inspect the new file before execution')
    root=Path.home()/'.local/share/dbms-benchbase'/('mysql-'+ARCHIVE_SHA[:12])
    destination=root/'benchbase-mysql'
    if not destination.exists():
        root.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.install-',dir=root) as temporary:
            stage=Path(temporary)
            with tarfile.open(ARCHIVE,'r:gz') as archive:
                extract_distribution(archive,stage)
            staged=stage/'benchbase-mysql'
            inspect_supplied(staged)
            staged.rename(destination)
    return destination,inspect_supplied(destination)


def download_jdk(major):
    arch={'x86_64':'x64','amd64':'x64','aarch64':'aarch64'}.get(platform.machine().lower())
    if not sys.platform.startswith('linux') or not arch:
        raise ValueError('Automatic private JDK install is supported only inside Linux/WSL')
    destination=Path.home()/'.local/jdks'/('temurin-'+str(major))
    if destination.exists():
        raise ValueError('JDK destination exists but was not selected; refusing overwrite: '+str(destination))
    api=f'https://api.adoptium.net/v3/assets/latest/{major}/hotspot?architecture={arch}&image_type=jdk&os=linux&vendor=eclipse'
    request=urllib.request.Request(api,headers={'User-Agent':'DBMS-Recovery-Lab'})
    with urllib.request.urlopen(request,timeout=60) as response:
        assets=json.load(response)
    packages=[a['binary']['package'] for a in assets if a.get('binary',{}).get('image_type')=='jdk']
    if not packages:
        raise ValueError('No matching Temurin JDK release available')
    package=packages[0]
    if urlsplit(package['link']).scheme!='https' or not re.fullmatch('[0-9a-fA-F]{64}',package['checksum']):
        raise ValueError('Invalid JDK download metadata')
    destination.parent.mkdir(parents=True,exist_ok=True)
    print(f'Downloading private Temurin JDK {major}; existing Java installations remain unchanged.',flush=True)
    with tempfile.TemporaryDirectory(prefix='.jdk-download-',dir=destination.parent) as temporary:
        stage=Path(temporary)
        downloaded=stage/'jdk.tar.gz'
        digest=hashlib.sha256()
        with urllib.request.urlopen(package['link'],timeout=120) as response,downloaded.open('xb') as output:
            for block in iter(lambda:response.read(1024*1024),b''):
                digest.update(block)
                output.write(block)
        if digest.hexdigest()!=package['checksum'].lower():
            raise ValueError('JDK archive checksum mismatch; installation aborted')
        extracted=stage/'extracted'
        extracted.mkdir()
        if not hasattr(tarfile,'data_filter'):
            raise ValueError('Python lacks safe tar data extraction; use an existing JDK path instead')
        with tarfile.open(downloaded,'r:gz') as archive:
            archive.extractall(extracted,filter='data')
        candidates=list(extracted.glob('*/bin/java'))
        if len(candidates)!=1:
            raise ValueError('Unexpected JDK archive layout')
        jdk=candidates[0].parent.parent
        runtime=pair.java_info(str(jdk/'bin/java'))
        if runtime['major']!=major:
            raise ValueError('Downloaded JDK version differs from requested version')
        jdk.rename(destination)
    return pair.java_info(str(destination/'bin/java'))


def choose_java(explicit,minimum,install):
    candidates=[explicit] if explicit else [str(Path.home()/'.local/jdks/temurin-23/bin/java'),'java']
    if not explicit:
        candidates += [str(p) for base in (Path.home()/'.local/jdks',Path('/usr/lib/jvm')) if base.is_dir() for p in base.glob('*/bin/java')]
    found=[]
    for candidate in dict.fromkeys(candidates):
        try:
            runtime=pair.java_info(candidate)
            if runtime['major']>=minimum and (Path(runtime['executable']).parent/'javac').is_file():
                found.append(runtime)
        except (OSError,ValueError,subprocess.TimeoutExpired):
            continue
    if found:
        return min(found,key=lambda value:value['major'])
    if install and not explicit:
        return download_jdk(minimum)
    raise ValueError(f'No full JDK >= {minimum}; provide --java-bin or use --install-jdk for a separate private installation')


def private_config(env,directory):
    if env.get('MYSQL_DATABASE')!='benchbase' or not env.get('MYSQL_USER') or not env.get('MYSQL_PASSWORD'):
        raise ValueError('Container lacks expected benchbase application credentials; no credentials are guessed or changed')
    template=ROOT/'benchbase/configs/mysql/smallbank_baseline.xml'
    if not config_check(template)['passed']:
        raise ValueError('MySQL baseline XML differs from agreed protocol')
    tree=ET.parse(template)
    root=tree.getroot()
    root.find('url').text='jdbc:mysql://127.0.0.1:3307/benchbase?rewriteBatchedStatements=true&allowPublicKeyRetrieval=true&sslMode=DISABLED'
    root.find('username').text=env['MYSQL_USER']
    root.find('password').text=env['MYSQL_PASSWORD']
    directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    destination=directory/('smallbank-'+uuid.uuid4().hex+'.xml')
    destination.touch(mode=0o600)
    tree.write(destination,encoding='utf-8',xml_declaration=True)
    return destination


PROBE='''import java.nio.file.*;
import java.sql.*;
import javax.xml.parsers.*;
public class PeerJdbcCheck {
 public static void main(String[] args) throws Exception {
  var f=DocumentBuilderFactory.newInstance();
  f.setFeature("http://apache.org/xml/features/disallow-doctype-decl",true);
  var d=f.newDocumentBuilder().parse(Path.of(args[0]).toFile());
  var e=d.getDocumentElement();
  String url=e.getElementsByTagName("url").item(0).getTextContent();
  String user=e.getElementsByTagName("username").item(0).getTextContent();
  String pass=e.getElementsByTagName("password").item(0).getTextContent();
  Class.forName("com.mysql.cj.jdbc.Driver");
  try(var c=DriverManager.getConnection(url,user,pass)) {
   c.setReadOnly(true); c.setAutoCommit(false);
   try(var s=c.createStatement();var r=s.executeQuery("SELECT VERSION(),DATABASE(),(SELECT COUNT(*) FROM accounts),(SELECT COUNT(*) FROM checking),(SELECT COUNT(*) FROM savings)")) {
    if(!r.next() || !"benchbase".equals(r.getString(2)) || r.getLong(3)!=1000000 || r.getLong(4)!=1000000 || r.getLong(5)!=1000000) throw new IllegalStateException("Unexpected SmallBank database or row counts");
    System.out.println("JDBC_OK version="+r.getString(1)+" database=benchbase rows=1000000/1000000/1000000");
   }
   c.rollback();
  }
 }
}
'''


def setup(args):
    distribution,build=install_distribution()
    java=choose_java(args.java_bin,build['minimum_java_major'],args.install_jdk)
    cli=smallbank_seed.docker_command()[0]
    inspected=subprocess.run([cli,'inspect','mysql-db'],capture_output=True,text=True,timeout=30)
    if inspected.returncode:
        raise ValueError('Cannot inspect mysql-db')
    container=json.loads(inspected.stdout)[0]
    if not container['State']['Running']:
        raise ValueError('mysql-db is not running')
    # Docker Env is consumed in memory only; never printed or saved to logs.
    env=dict(item.split('=',1) for item in container['Config']['Env'] if '=' in item)
    secret=env.get('MYSQL_PASSWORD','')
    private=Path.home()/'.config/dbms-recovery/mysql-peer'
    config=private_config(env,private)
    out=protocol.output_directory(None,'mysql-runtime-check')
    def run(command,cwd=None):
        executed=subprocess.run(command,cwd=cwd,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=90)
        output=executed.stdout+executed.stderr
        for value in (secret,env.get('MYSQL_ROOT_PASSWORD','')):
            if value:
                output=output.replace(value,'REDACTED')
        if executed.returncode:
            raise ValueError(output[-6000:])
        return output
    help_text=run([java['executable'],'-jar','benchbase.jar','-h'],cwd=distribution)
    (out/'benchbase-help.log').write_text(help_text,encoding='utf-8')
    with tempfile.TemporaryDirectory(prefix='mysql-jdbc-probe-') as temporary:
        probe=Path(temporary)/'PeerJdbcCheck.java'
        probe.write_text(PROBE,encoding='utf-8')
        jdbc=run([java['executable'],'--class-path',str(distribution/'benchbase.jar')+os.pathsep+str(distribution/'lib/*'),str(probe),str(config)])
    if 'JDBC_OK' not in jdbc:
        raise ValueError('JDBC probe did not produce a success marker')
    (out/'jdbc-check.log').write_text(jdbc,encoding='utf-8')
    return {'passed':True,'distribution':str(distribution),'java':java,'build':build,
            'private_config':str(config),'jdbc':jdbc.strip(),'output':str(out),
            'dataset_modified':False,'benchmark_executed':False,
            'next_step':'Application connection is ready. Run a separately authorized single baseline trial using this exact Java, distribution and private config.',
            'completed_at':datetime.now(timezone.utc).isoformat()}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--java-bin')
    parser.add_argument('--install-jdk',action='store_true',help='If required, install a checksum-verified Temurin JDK in ~/.local/jdks without altering default Java')
    args=parser.parse_args()
    try:
        result=setup(args)
    except (OSError,ValueError,KeyError,StopIteration,subprocess.TimeoutExpired,tarfile.TarError,zipfile.BadZipFile) as error:
        result={'passed':False,'error':str(error),'dataset_modified':False,'benchmark_executed':False}
    if result.get('output'):
        (Path(result['output'])/'result.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,indent=2))
    return 0 if result['passed'] else 2


if __name__=='__main__':
    raise SystemExit(main())
