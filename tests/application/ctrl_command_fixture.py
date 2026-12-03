import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final
from unittest import TestCase

from relay_engine.infrastructure.ctrl_files import open_ctrl_files

ROOT: Final = Path(__file__).resolve().parents[2]


class ControllerCase(TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory(prefix='ctrl-t6a-')
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        (self.workspace / 'runtime').mkdir(mode=0o700)
        self.config = self.workspace / 'runtime' / 'config.json'
        self.config.write_text(json.dumps({
            'schema_version': 1, 'storage': {'sqlite_path': 'runtime/inbox.db'},
        }), encoding='utf-8')
        self.environment = {**os.environ, 'PYTHONPATH': str(ROOT / 'src'),
                            'PYTHONDONTWRITEBYTECODE': '1'}

    def invoke(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            (sys.executable, '-m', 'relay_engine.cli_ctrl', '--workspace', str(self.workspace),
             *arguments), cwd=ROOT, env=self.environment, capture_output=True,
            text=True, check=False, timeout=20,
        )

    def establish_storage(self) -> None:
        with open_ctrl_files(self.workspace, create=True):
            pass

    def select_config(self) -> None:
        self.establish_storage()
        result = self.invoke('config', 'use', 'runtime/config.json')
        self.assertEqual(result.returncode, 0, result.stderr)
