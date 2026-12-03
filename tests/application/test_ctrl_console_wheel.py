import os
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

from tests.application.ctrl_console_fixture import (
    ROOT,
    ConsoleLaunch,
    environment,
    managed_workspace,
)
from tests.application.ctrl_console_fixture import established_console_process as console_process


def test_opens_packaged_repl_when_actual_wheel_entrypoint_is_loaded(tmp_path: Path) -> None:
    # Given a wheel built by the provisioned backend, without installing any package.
    script = '''
from setuptools import setup
import sys
root = sys.argv[1]
setup(script_args=['build', '--build-base=' + root + '/build',
                  'egg_info', '--egg-base=' + root,
                  'bdist_wheel', '--dist-dir=' + root + '/dist',
                  '--bdist-dir=' + root + '/bdist'])
'''
    built = subprocess.run((sys.executable, '-c', script, str(tmp_path)), cwd=ROOT,
                           env=environment(), capture_output=True, check=False, timeout=60)
    evidence = Path(os.environ.get('CTRL_T7B_EVIDENCE', tmp_path))
    (evidence / 'wheel-build.log').write_bytes(built.stdout + built.stderr)
    assert built.returncode == 0, built.stderr
    archive, = (tmp_path / 'dist').glob('*.whl')
    imported = tmp_path / 'wheel-imports'
    with ZipFile(archive) as wheel:
        wheel.extractall(imported)
    packaged = environment() | {'PYTHONPATH': str(imported), 'CTRL_T7B_WHEEL_ROOT': str(imported)}
    entry = '''
import os
from pathlib import Path
from importlib.metadata import distribution
import relay_engine
assert Path(relay_engine.__file__).is_relative_to(Path(os.environ['CTRL_T7B_WHEEL_ROOT']))
entry = next(item for item in distribution('relay-engine').entry_points
             if item.name == 'notify_bot_ctrl')
raise SystemExit(entry.load()())
'''
    workspace = tmp_path / 'workspace'
    workspace.mkdir(mode=0o700)
    # When the real packaged entrypoint opens a TTY console and manages a minimal Runtime.
    with managed_workspace(workspace), console_process(ConsoleLaunch(
        workspace, ('-c', 'runtime/config.yaml'), environment=packaged, entry=('-c', entry),
    )) as child:
        child.prompt()
        child.command('help logs', b'notify_bot_ctrl logs')
        child.command('start --wait-seconds 10', b'"ready": true')
        child.command('process status', b'"process": "running"')
        # Then explicit physical stop permits exit and no checkout source import was needed.
        assert child.finish(b'exit --stop --wait-seconds 10\r') == 0
