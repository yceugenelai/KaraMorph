"""Exercise the native launcher's incremental runtime update in an isolated tree."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CSC = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'

FAKE_PROCESS = r'''
using System;
using System.IO;
class FakeProcess {
    static int Main(string[] args) {
        string root=Environment.GetEnvironmentVariable("KARAMORPH_TEST_ROOT");
        string executable=Path.GetFileName(Environment.GetCommandLineArgs()[0]).ToLowerInvariant();
        File.AppendAllText(Path.Combine(root,"calls.txt"),executable+" "+String.Join(" ",args)+"\n");
        if(executable=="python.exe" && args.Length>0 && args[0]=="-c" &&
           File.Exists(Path.Combine(root,"invalid-python.flag"))) return 7;
        if(executable=="python.exe" && args.Length>0 && args[0].EndsWith("check_runtime.py")) {
            string flag=Path.Combine(root,"package-status.txt");
            return File.Exists(flag) ? Int32.Parse(File.ReadAllText(flag)) : 0;
        }
        if(executable=="uv.exe" && args.Length>0 && args[0]!="--version") {
            if(Array.IndexOf(args,"sync")>=0) return 9;
            if(args.Length>2 && args[1]=="python" && args[2]=="install") {
                if(!File.Exists(Path.Combine(root,"allow-python-install.flag"))) return 9;
                string managed=Path.Combine(root,".runtime/python/cpython-3.11.16-windows-x86_64-none");
                Directory.CreateDirectory(managed);
                File.Copy(Path.Combine(root,"fake-python-template.exe"),Path.Combine(managed,"python.exe"),true);
                return 0;
            }
            if(File.Exists(Path.Combine(root,"delay.flag"))) System.Threading.Thread.Sleep(5000);
            File.WriteAllText(Path.Combine(root,"package-status.txt"),"0");
        }
        return 0;
    }
}
'''

UPDATE_HARNESS = r'''
using System;
using System.IO;
using System.Reflection;
using System.Windows.Forms;
class UpdateHarness {
    [STAThread] static int Main() {
        Application.EnableVisualStyles();
        string root=AppDomain.CurrentDomain.BaseDirectory;
        Type type=Assembly.LoadFrom(Path.Combine(root,"KaraMorph.exe")).GetType("BootstrapPoc");
        object app=Activator.CreateInstance(type,true);
        var flags=BindingFlags.Instance|BindingFlags.NonPublic;
        bool completed=(bool)type.GetMethod("Completed",flags).Invoke(app,null);
        bool previous=(bool)type.GetMethod("PreviouslyCompleted",flags).Invoke(app,null);
        if(completed || !previous) return 3;
        type.GetField("noLaunch",flags).SetValue(app,!File.Exists(Path.Combine(root,"verify-launch.flag")));
        type.GetMethod("BeginUpdate",flags).Invoke(app,null);
        Form form=(Form)app;
        form.Opacity=0; form.ShowInTaskbar=false;
        bool started=false, cancelled=false;
        var timer=new Timer(); timer.Interval=100;
        timer.Tick+=(s,e)=>{
            var worker=(System.ComponentModel.BackgroundWorker)type.GetField("worker",flags).GetValue(app);
            if(worker.IsBusy) started=true;
            string calls=Path.Combine(root,"calls.txt");
            if(!cancelled && File.Exists(Path.Combine(root,"cancel.flag")) && File.Exists(calls) &&
               File.ReadAllText(calls).Contains("pip install")) {
                ((Button)type.GetField("cancel",flags).GetValue(app)).PerformClick(); cancelled=true;
            }
            if(started && !worker.IsBusy) { timer.Stop();form.Close(); }
        };
        timer.Start();Application.Run(form);
        return started ? 0 : 4;
    }
}
'''


@unittest.skipUnless(os.name == 'nt' and CSC.is_file(), 'Windows .NET Framework compiler required')
class BootstrapUpdateTests(unittest.TestCase):
    def setUp(self):
        temp_root = ROOT / '.app_data/cache/tmp'
        temp_root.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=temp_root)
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        self.environment = dict(os.environ, TEMP=str(self.root), TMP=str(self.root), KARAMORPH_TEST_ROOT=str(self.root))
        for path in ('scripts', '.runtime/styling/Lib/site-packages', '.tools/bin', '.app_data'):
            (self.root / path).mkdir(parents=True, exist_ok=True)
        # Keep the production verification logic but use a synthetic DLL fixture.
        launcher = (ROOT / 'scripts/BootstrapPoc.cs').read_text(encoding='utf-8')
        launcher = launcher.replace('33caafa82b5e89e66d2ca4f9e2137aae1a1e2693f119c62236295878c61406ea',
                                    hashlib.sha256(b'test-soundtouch').hexdigest())
        source = self.root / 'launcher.cs'
        source.write_text(launcher, encoding='utf-8')
        self.compile(source, self.root / 'KaraMorph.exe', winexe=True)
        source = self.root / 'fake.cs'
        source.write_text(FAKE_PROCESS, encoding='utf-8')
        self.compile(source, self.root / '.runtime/styling/python.exe')
        shutil.copyfile(self.root / '.runtime/styling/python.exe', self.root / 'fake-python-template.exe')
        shutil.copyfile(self.root / '.runtime/styling/python.exe', self.root / '.tools/bin/uv.exe')
        uv = self.root / '.tools/bin/uv.exe'
        (self.root / '.tools/bin/uv.exe.sha256').write_text(hashlib.sha256(uv.read_bytes()).hexdigest(), encoding='utf-8')
        (self.root / 'scripts/requirements-styling-windows.lock.txt').write_text('example==1.0\n', encoding='utf-8')
        (self.root / 'scripts/check_runtime.py').write_text('# fake interpreter handles the check\n', encoding='utf-8')
        (self.root / '.runtime/styling/.python-copied').write_text('3.11.16', encoding='utf-8')
        (self.root / '.runtime/styling/Lib/site-packages/keep.txt').write_text('existing package', encoding='utf-8')
        (self.root / '.app_data/bootstrap-styling.ready').write_text('old lock hash', encoding='utf-8')

    def compile(self, source, output, winexe=False):
        args = [str(CSC), '/nologo', '/target:' + ('winexe' if winexe else 'exe'), '/platform:x64',
                '/reference:System.Web.Extensions.dll', '/reference:System.Drawing.dll',
                '/reference:System.Windows.Forms.dll', '/reference:System.IO.Compression.dll',
                '/reference:System.IO.Compression.FileSystem.dll', '/out:' + str(output), str(source)]
        subprocess.run(args, check=True, capture_output=True, text=True, env=self.environment)

    def prepare(self):
        return subprocess.run([str(self.root / 'KaraMorph.exe'), '--prepare-styling'],
                              cwd=self.root, env=self.environment, capture_output=True, timeout=30)

    def setup_existing_installation(self, partial=False, outdated_ui=False):
        (self.root / '.runtime/ui').mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.root / '.runtime/styling/python.exe', self.root / '.runtime/ui/python.exe')
        (self.root / '.runtime/ui/.python-copied').write_text('3.10.21', encoding='utf-8')
        ui_lock = self.root / 'scripts/requirements-ui-windows.lock.txt'
        ui_lock.write_text('example==1.0\n', encoding='utf-8')
        (self.root / '.app_data/bootstrap-ui.ready').write_text(
            'old' if outdated_ui else hashlib.sha256(ui_lock.read_bytes()).hexdigest(), encoding='utf-8')
        dll = self.root / '.tools/soundtouch/2.3.3/SoundTouchDLL_x64.dll'
        dll.parent.mkdir(parents=True, exist_ok=True)
        dll.write_bytes(b'test-soundtouch')
        selection = ('{"separation":true,"styling":true,"completed":true,"allow_partial":true}' if partial else
                     '{"separation":false,"styling":true,"completed":true,"allow_partial":false}')
        (self.root / '.app_data/bootstrap-selection.json').write_text(selection, encoding='utf-8')
        (self.root / '.app_data/settings.json').write_text('{"ui_language":"zh_TW","keep":"original"}', encoding='utf-8')
        harness = self.root / 'harness.cs'
        harness.write_text(UPDATE_HARNESS, encoding='utf-8')
        self.compile(harness, self.root / 'harness.exe')
        return selection

    def run_update(self):
        return subprocess.run([str(self.root / 'harness.exe')], cwd=self.root,
                              env=self.environment, capture_output=True, timeout=30)

    def test_missing_packages_are_installed_without_rebuilding_python_or_removing_extras(self):
        (self.root / 'package-status.txt').write_text('1', encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 0)
        calls = (self.root / 'calls.txt').read_text(encoding='utf-8')
        self.assertIn('pip install', calls)
        self.assertNotIn('pip sync', calls)
        self.assertNotIn('python install', calls)
        self.assertEqual((self.root / '.runtime/styling/Lib/site-packages/keep.txt').read_text(), 'existing package')
        lock = self.root / 'scripts/requirements-styling-windows.lock.txt'
        self.assertEqual((self.root / '.app_data/bootstrap-styling.ready').read_text(), hashlib.sha256(lock.read_bytes()).hexdigest())

    def test_matching_ready_marker_does_not_skip_missing_packages(self):
        lock = self.root / 'scripts/requirements-styling-windows.lock.txt'
        (self.root / '.app_data/bootstrap-styling.ready').write_text(hashlib.sha256(lock.read_bytes()).hexdigest(), encoding='utf-8')
        (self.root / 'package-status.txt').write_text('1', encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 0)
        calls = (self.root / 'calls.txt').read_text(encoding='utf-8')
        self.assertIn('check_runtime.py', calls)
        self.assertIn('pip install', calls)
        self.assertNotIn('python install', calls)
        self.assertEqual((self.root / '.runtime/styling/Lib/site-packages/keep.txt').read_text(), 'existing package')

    def test_already_installed_pins_do_not_need_uv(self):
        (self.root / 'package-status.txt').write_text('0', encoding='utf-8')
        (self.root / '.tools/bin/uv.exe').unlink()
        (self.root / '.tools/bin/uv.exe.sha256').unlink()
        result = self.prepare()
        self.assertEqual(result.returncode, 0)
        calls = (self.root / 'calls.txt').read_text(encoding='utf-8')
        self.assertNotIn('uv.exe', calls)
        self.assertFalse((self.root / '.runtime/python').exists())

    def test_invalid_existing_interpreter_is_not_overwritten(self):
        (self.root / 'invalid-python.flag').write_text('1', encoding='utf-8')
        original = (self.root / '.runtime/styling/python.exe').read_bytes()
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / '.runtime/styling/python.exe').read_bytes(), original)
        self.assertNotIn('uv.exe', (self.root / 'calls.txt').read_text(encoding='utf-8'))

    def test_missing_interpreter_is_recreated_even_with_old_marker(self):
        (self.root / '.runtime/styling/python.exe').unlink()
        (self.root / 'allow-python-install.flag').write_text('1', encoding='utf-8')
        (self.root / 'package-status.txt').write_text('1', encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 0)
        self.assertTrue((self.root / '.runtime/styling/python.exe').is_file())
        self.assertEqual((self.root / '.runtime/styling/Lib/site-packages/keep.txt').read_text(), 'existing package')

    def test_interrupted_python_copy_resumes_without_removing_packages(self):
        (self.root / '.runtime/styling/.python-copy-in-progress').write_text('3.11.16', encoding='utf-8')
        lock = self.root / 'scripts/requirements-styling-windows.lock.txt'
        (self.root / '.app_data/bootstrap-styling.ready').write_text(hashlib.sha256(lock.read_bytes()).hexdigest(), encoding='utf-8')
        (self.root / 'allow-python-install.flag').write_text('1', encoding='utf-8')
        (self.root / 'package-status.txt').write_text('0', encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 0)
        self.assertFalse((self.root / '.runtime/styling/.python-copy-in-progress').exists())
        self.assertEqual((self.root / '.runtime/styling/Lib/site-packages/keep.txt').read_text(), 'existing package')

    def test_invalid_package_check_does_not_install_or_mark_ready(self):
        (self.root / 'package-status.txt').write_text('2', encoding='utf-8')
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        calls = (self.root / 'calls.txt').read_text(encoding='utf-8')
        self.assertNotIn('uv.exe', calls)
        self.assertEqual((self.root / '.app_data/bootstrap-styling.ready').read_text(), 'old lock hash')

    def test_existing_installation_updates_automatically_and_preserves_selection(self):
        selection = self.setup_existing_installation()
        (self.root / 'verify-launch.flag').write_text('1', encoding='utf-8')
        (self.root / 'package-status.txt').write_text('1', encoding='utf-8')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = (self.root / 'calls.txt').read_text(encoding='utf-8')
        self.assertIn('pip install', calls)
        self.assertNotIn('python install', calls)
        self.assertNotIn('bootstrap_models.py prepare', calls)
        self.assertIn('run_app.py', calls)
        self.assertEqual((self.root / '.app_data/bootstrap-selection.json').read_text(), selection)
        self.assertEqual((self.root / '.app_data/settings.json').read_text(), '{"ui_language":"zh_TW","keep":"original"}')

    def test_partial_installation_updates_ui_without_adding_optional_features(self):
        selection = self.setup_existing_installation(partial=True, outdated_ui=True)
        (self.root / 'package-status.txt').write_text('1', encoding='utf-8')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = (self.root / 'calls.txt').read_text(encoding='utf-8')
        self.assertIn('requirements-ui-windows.lock.txt', calls)
        self.assertNotIn('requirements-styling-windows.lock.txt', calls)
        self.assertEqual((self.root / '.app_data/bootstrap-selection.json').read_text(), selection)

    def test_cancelling_update_keeps_prior_selection(self):
        selection = self.setup_existing_installation()
        for name in ('cancel.flag', 'delay.flag'):
            (self.root / name).write_text('1', encoding='utf-8')
        (self.root / 'package-status.txt').write_text('1', encoding='utf-8')
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / '.app_data/bootstrap-selection.json').read_text(), selection)
        self.assertEqual((self.root / '.app_data/bootstrap-styling.ready').read_text(), 'old lock hash')
        self.assertFalse((self.root / '.app_data/bootstrap-ui.ready').exists())

    def test_bootstrap_archive_includes_runtime_checker(self):
        from scripts.build_bootstrap_poc import package
        target = self.root / 'KaraMorph-bootstrap-poc'
        (target / 'scripts').mkdir(parents=True)
        (target / 'scripts/check_runtime.py').write_text('checker', encoding='utf-8')
        for name in ('KaraMorph.exe', 'run_app.py', 'runtime_config.py', 'LICENSE', 'README.md',
                     'README.zh-TW.md', 'README.ja.md', 'THIRD_PARTY_NOTICES.md',
                     'README.txt', 'bootstrap-launcher.json'):
            (target / name).write_text('fixture', encoding='utf-8')
        with patch('scripts.build_bootstrap_poc.source_paths', return_value=[ROOT / 'scripts/check_runtime.py']):
            package(target, False)
        with zipfile.ZipFile(target.with_suffix('.zip')) as archive:
            self.assertEqual(archive.read('KaraMorph-bootstrap-poc/scripts/check_runtime.py'), b'checker')
