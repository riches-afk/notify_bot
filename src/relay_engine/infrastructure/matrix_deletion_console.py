import json
from pathlib import Path
from typing import TextIO

from relay_engine.domain.matrix_deletion import MatrixDeletionPlan
from relay_engine.infrastructure.matrix_onboarding_terminal import MatrixOnboardingTerminal


class MatrixDeletionConsole:
    def __init__(
        self, input_stream: TextIO | None = None, output_stream: TextIO | None = None,
    ) -> None:
        self._terminal = MatrixOnboardingTerminal(input_stream, output_stream)
        self._workspace = Path.cwd()

    async def confirm_deletion(self, plan: MatrixDeletionPlan) -> bool:
        config, root = (path.relative_to(self._workspace, walk_up=True) if path.is_absolute()
                        else path for path in (plan.config_path, plan.root_path))
        lines = [f'Terminal deletion of Matrix ID {json.dumps(plan.client_id)}',
                 f'Configuration: {json.dumps(str(config))}',
                 f'Matrix root: {json.dumps(str(root))}',
                 'Files relative to the Matrix root:']
        lines.extend(f'  {json.dumps(entry.relative_path, ensure_ascii=True)}'
                     + (' (directory)' if entry.is_directory else '') for entry in plan.files)
        if not plan.files:
            lines.append('  (none)')
        lines.append('Configuration changes by key:')
        lines.extend(f'  {json.dumps(change.key)}: {json.dumps(change.old_values)}'
                     f' -> {json.dumps(change.new_values)}' for change in plan.config_changes)
        if not plan.config_changes:
            lines.append('  (none)')
        lines.append(
            'Retirement metadata: retain retired ID; complete pending deletion.' if plan.pending
            else 'Retirement metadata: permanently retire this ID and record deletion intent.',
        )
        lines.append('Delete the listed state? Type lowercase y to confirm [y/N]: ')
        try:
            answer = await self._terminal.read_line('\n'.join(lines))
        except EOFError:
            return False
        return answer.strip() == 'y'
