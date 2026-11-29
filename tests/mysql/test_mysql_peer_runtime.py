"""Offline tests; no real JVM, network download, workload or database access."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('mysql_peer_runtime',ROOT/'scripts/mysql/mysql_peer_runtime.py')
peer=importlib.util.module_from_spec(spec)
spec.loader.exec_module(peer)


class PeerTests(unittest.TestCase):
    def test_java21_is_not_accepted_and_explicit_choice_is_not_overridden(self):
        with patch.object(peer.pair,'java_info',return_value={'major':21}), patch.object(peer,'download_jdk') as download:
            with self.assertRaisesRegex(ValueError,'No full JDK'):
                peer.choose_java('/jdk21/bin/java',23,True)
        download.assert_not_called()

    def test_installed_java23_is_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            (base/'javac').touch()
            runtime={'major':23,'executable':str(base/'java')}
            with patch.object(peer.pair,'java_info',return_value=runtime), patch.object(peer,'download_jdk') as download:
                self.assertEqual(peer.choose_java(str(base/'java'),23,True),runtime)
            download.assert_not_called()

    def test_missing_jdk_only_installs_with_flag(self):
        with patch.object(peer.pair,'java_info',side_effect=ValueError('missing')), patch.object(peer,'download_jdk',return_value={'major':23}) as download:
            with self.assertRaises(ValueError):
                peer.choose_java(None,23,False)
            download.assert_not_called()
            self.assertEqual(peer.choose_java(None,23,True),{'major':23})
            download.assert_called_once_with(23)

    def test_checksum_failure_prevents_jdk_install(self):
        metadata=[{'binary':{'image_type':'jdk','package':{'link':'https://example.invalid/jdk.tar.gz','checksum':'0'*64}}}]
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as directory:
            with patch.object(peer.Path,'home',return_value=Path(directory)), patch.object(peer.sys,'platform','linux'), patch.object(peer.platform,'machine',return_value='x86_64'), patch.object(peer.urllib.request,'urlopen',side_effect=[io.BytesIO(json.dumps(metadata).encode()),io.BytesIO(b'bad download')]):
                with self.assertRaisesRegex(ValueError,'checksum mismatch'):
                    peer.download_jdk(23)
            self.assertFalse((Path(directory)/'.local/jdks/temurin-23').exists())

    def test_private_credentials_preserved_without_editing_shared_config(self):
        template=ROOT/'benchbase/configs/mysql/smallbank_baseline.xml'
        before=template.read_bytes()
        secret='private<&"password'
        with tempfile.TemporaryDirectory() as directory:
            path=peer.private_config({'MYSQL_DATABASE':'benchbase','MYSQL_USER':'admin','MYSQL_PASSWORD':secret},Path(directory))
            config=peer.ET.parse(path).getroot()
            self.assertEqual(config.findtext('password'),secret)
            self.assertEqual(config.findtext('username'),'admin')
            self.assertIn('127.0.0.1:3307/benchbase',config.findtext('url'))
        self.assertEqual(template.read_bytes(),before)

    def test_supplied_dirty_provenance_is_recorded_and_java23_required(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            (base/'lib').mkdir()
            (base/'lib/driver.jar').touch()
            (base/'config').mkdir()
            (base/'config/plugin.xml').write_text('<plugins/>')
            jar=base/'benchbase.jar'
            with zipfile.ZipFile(jar,'w') as z:
                z.writestr('git.properties','git.commit.id.full='+'a'*40+'\ngit.dirty=true\ngit.branch=experiment/test\n')
                z.writestr('META-INF/MANIFEST.MF','Class-Path: lib/driver.jar\n')
                z.writestr('Example.class',bytes.fromhex('cafebabe00000043'))
            with patch.object(peer,'JAR_SHA',hashlib.sha256(jar.read_bytes()).hexdigest()):
                result=peer.inspect_supplied(base)
            self.assertEqual(result['minimum_java_major'],23)
            self.assertEqual(result['source_dirty'],'true')
            self.assertIn('unconfirmed',result['source_equality_with_postgres'])

    def test_jdbc_probe_has_no_data_write_statement(self):
        self.assertIn('setReadOnly(true)',peer.PROBE)
        self.assertIn('executeQuery',peer.PROBE)
        for statement in ('executeUpdate','TRUNCATE','DELETE FROM','INSERT INTO','UPDATE '):
            self.assertNotIn(statement,peer.PROBE)


if __name__=='__main__':
    unittest.main()
