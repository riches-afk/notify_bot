from html import escape

from relay_engine.domain.models import TextPresentation


def render_matrix_html(presentation: TextPresentation) -> str:
    fragments: list[str] = []
    for span in presentation.spans:
        fragment = escape(span.text, quote=True).replace("\n", "<br>")
        if span.bold:
            fragment = f"<strong>{fragment}</strong>"
        if span.url is not None:
            fragment = f'<a href="{escape(span.url, quote=True)}">{fragment}</a>'
        fragments.append(fragment)
    return "".join(fragments)
