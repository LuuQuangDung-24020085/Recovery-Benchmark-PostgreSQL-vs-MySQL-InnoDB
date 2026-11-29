"""Offline build isolation tests with synthetic archives; Maven/Java are mocked."""
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('build_benchbase_pair',ROOT/'scripts/common/build_benchbase_pair.py')
build=importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
COMMIT='a'*40


def jar_bytes():
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w') as jar:
        jar.writestr('git.properties','git.commit.id.full='+COMMIT+'\ngit.dirty=false\n')
        jar.writestr('Example.class',bytes.fromhex('cafebabe00000041'))
    return output.getvalue()


def dist_files(engine):
    return {'benchbase.jar':jar_bytes(),'config/plugin.xml':b'<plugins/>',
            f'config/{engine}/sample_smallbank_config.xml':b'<parameters/>'}


class BuildTests(unittest.TestCase):
    def test_source_mismatch_or_dirty_is_not_reset(self):
        with patch.object(build,'git',return_value='b'*40):
            with self.assertRaisesRegex(ValueError,'differs'):
                build.source_guard(Path('/source'),COMMIT)
        with patch.object(build,'git',side_effect=[COMMIT,' M pom.xml']):
            with self.assertRaisesRegex(ValueError,'tracked changes'):
                build.source_guard(Path('/source'),COMMIT)

    def test_tar_links_and_traversal_are_rejected(self):
        for name,kind in (('../outside',tarfile.REGTYPE),('/absolute',tarfile.REGTYPE),('link',tarfile.SYMTYPE)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                member=tarfile.TarInfo(name)
                member.type=kind
                archive=SimpleNamespace(getmembers=lambda:[member])
                with self.assertRaises(ValueError):
                    build.safe_members(archive,Path(directory))

    def test_both_profiles_built_with_one_jdk_old_distribution_preserved(self):
        # Keep synthetic release paths below Windows' legacy path length limit.
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as directory:
            home=Path(directory)
            original=home/'old-postgres'
            for name,data in dist_files('postgres').items():
                path=original/name
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(data)
            original_jar=(original/'benchbase.jar').read_bytes()
            source=home/'source'
            source.mkdir()
            (source/'keep.txt').write_text('original source')
            jdk=home/'jdk/bin'
            jdk.mkdir(parents=True)
            (jdk/'javac').write_text('mock')
            runtime={'executable':str(jdk/'java'),'major':21,'java.runtime.version':'21.0.9+10',
                     'java.vendor':'test','java.vm.name':'test-vm','os.arch':'amd64'}
            out=home/'logs'
            out.mkdir()
            commands=[]
            built_profiles=[]
            def execute(command,**kwargs):
                commands.append(command)
                if command[0].endswith('javac'):
                    return subprocess.CompletedProcess(command,0,'javac 21.0.9','')
                if command[:2]==['git','clone']:
                    self.assertIn('--local',command)
                    Path(command[-1]).mkdir()
                elif command[0]=='bash':
                    engine=command[-1]
                    built_profiles.append(engine)
                    self.assertEqual(kwargs['env']['JAVA_HOME'],str(jdk.parent))
                    target=Path(kwargs['cwd'])/'target'
                    target.mkdir(exist_ok=True)
                    if engine=='mysql':
                        # A real Maven clean removes the first profile's target archive.
                        self.assertTrue(list((home/'database-recovery/dist/paired').glob('*/postgres/benchbase-postgres/benchbase.jar')))
                        (target/'benchbase-postgres.tgz').unlink()
                    with tarfile.open(target/f'benchbase-{engine}.tgz','w:gz') as archive:
                        for name,data in dist_files(engine).items():
                            member=tarfile.TarInfo(f'benchbase-{engine}/{name}')
                            member.size=len(data)
                            archive.addfile(member,io.BytesIO(data))
                else:
                    raise AssertionError('Unexpected external process: '+str(command))
                return subprocess.CompletedProcess(command,0,'','')
            args=SimpleNamespace(pg_dist=original,source=source,java_bin='java',check_only=False)
            with patch.object(build.Path,'home',return_value=home), patch.object(build.pair,'java_info',return_value=runtime), patch.object(build,'source_guard'), patch.object(build.protocol,'output_directory',return_value=out), patch.object(build.subprocess,'run',side_effect=execute):
                result=build.run(args)
            self.assertTrue(result['passed'])
            self.assertEqual(built_profiles,['postgres','mysql'])
            self.assertEqual((original/'benchbase.jar').read_bytes(),original_jar)
            self.assertEqual((source/'keep.txt').read_text(),'original source')
            self.assertTrue((Path(result['release'])/'pair.json').is_file())
            for command in commands:
                self.assertNotIn(command[0],('docker','wsl'))
                if command[0]=='git':
                    self.assertNotIn(command[1],('pull','push','merge','commit','reset','checkout'))


if __name__=='__main__':
    unittest.main()
