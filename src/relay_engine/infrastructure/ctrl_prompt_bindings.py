from collections.abc import Iterable

from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.key_processor import KeyPressEvent

from relay_engine.infrastructure.ctrl_completion import CtrlCompletion


def completer(engine: CtrlCompletion) -> Completer:
    class CatalogCompleter(Completer):
        def get_completions(self, document: Document,
                            complete_event: CompleteEvent) -> Iterable[Completion]:
            for candidate in engine.complete(document.text, document.cursor_position):
                yield Completion(candidate.text, candidate.start - document.cursor_position,
                                 display=candidate.value)

    return CatalogCompleter()


def command_bindings(engine: CtrlCompletion) -> KeyBindings:
    bindings = KeyBindings()

    @bindings.add('c-c', eager=True)
    def clear_input(event: KeyPressEvent) -> None:
        event.current_buffer.reset()

    @bindings.add('c-z', eager=True)
    @bindings.add('c-x', 'c-e', eager=True)
    @bindings.add('escape', '!', eager=True)
    def blocked_escape(event: KeyPressEvent) -> None:
        event.app.output.bell()

    @bindings.add('c-d', eager=True)
    def eof_or_delete(event: KeyPressEvent) -> None:
        if event.current_buffer.text:
            event.current_buffer.delete()
        else:
            event.app.exit(exception=EOFError)

    @bindings.add('tab', eager=True)
    def tab(event: KeyPressEvent) -> None:
        buffer = event.current_buffer
        if buffer.complete_state is not None:
            buffer.complete_next()
            return
        candidates = engine.complete(buffer.text, buffer.cursor_position)
        if candidates:
            buffer.delete(candidates[0].end - buffer.cursor_position)
            if len(candidates) == 1:
                candidate = candidates[0]
                buffer.apply_completion(Completion(
                    candidate.text, candidate.start - buffer.cursor_position,
                    display=candidate.value,
                ))
            else:
                buffer.start_completion(select_first=True)

    return bindings
