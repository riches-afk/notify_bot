import json
import sys
from typing import Literal

from relay_engine.domain.ctrl_repair import RepairPreview

type RepairConsent = Literal['approved', 'declined', 'cancelled', 'unavailable']


def confirm_repair(preview: RepairPreview) -> RepairConsent:
    print(json.dumps({'repair_preview': preview.model_dump(mode='json')}),
          file=sys.stderr, flush=True)
    for action in preview.actions:
        before = 'missing' if action.before is None else f'{action.before.mode:04o}'
        print(f'{action.operation} {action.path}: {before} -> {action.mode:04o}',
              file=sys.stderr, flush=True)
    if not preview.actions or not sys.stdin.isatty() or not sys.stderr.isatty():
        return 'unavailable'
    print('Apply this repair? [y/N]: ', end='', file=sys.stderr, flush=True)
    try:
        answer = sys.stdin.readline()
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 'cancelled'
    print(file=sys.stderr)
    return 'approved' if answer in ('y\n', 'y\r\n') else 'declined'
