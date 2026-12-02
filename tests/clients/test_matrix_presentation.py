from relay_engine.domain.models import TextContent, TextPresentation, TextSpan
from tests.clients.matrix_fixture import MatrixFixture, request


class MatrixPresentationTests(MatrixFixture):
    async def test_renders_safe_html_when_saved_spans_are_presented(self) -> None:
        """Given saved spans; When consumed; Then escape literals and render explicit styles."""
        cases = (
            (
                (TextSpan(text='**literal** <img src="x"> & \'quoted\'\n\n\u96ea\n'),),
                '**literal** &lt;img src=&quot;x&quot;&gt; &amp; &#x27;quoted&#x27;'
                '<br><br>\u96ea<br>',
            ),
            ((TextSpan(text="62.5% & <70%", bold=True),),
             "<strong>62.5% &amp; &lt;70%</strong>"),
            (
                (TextSpan(text='Title "A"', url='https://example.invalid/?a="<b>"&c=\'d\''),),
                '<a href="https://example.invalid/?a=&quot;&lt;b&gt;&quot;&amp;c=&#x27;d&#x27;">'
                'Title &quot;A&quot;</a>',
            ),
            (
                (TextSpan(text="1. "), TextSpan(text="", bold=True),
                 TextSpan(text="Title &\nnext", bold=True, url="https://example.invalid/event"),
                 TextSpan(text="\nChance: "), TextSpan(text="50%", bold=True)),
                '1. <strong></strong><a href="https://example.invalid/event">'
                '<strong>Title &amp;<br>next</strong></a><br>Chance: <strong>50%</strong>',
            ),
        )
        for spans, expected in cases:
            with self.subTest(expected=expected):
                # Given: the persisted domain representation, without any HTML field.
                presentation = TextPresentation(spans=spans)
                content = TextContent.model_validate_json(TextContent(
                    text=presentation.render_text(), presentation=presentation,
                ).model_dump_json())

                # When: the Matrix consumer receives the saved presentation.
                await self.client.send(request(content))

                # Then: plain text is unchanged and HTML contains only escaped span markup.
                outgoing = self.session.messages[-1]
                self.assertEqual(outgoing.body, content.text)
                self.assertEqual(outgoing.formatted_body, expected)

    async def test_omits_html_when_legacy_text_contains_markup(self) -> None:
        """Given text without spans; When consumed; Then never interpret Markdown or raw HTML."""
        content = TextContent(text='**literal** <strong>raw</strong> & "quoted"\nnext')

        await self.client.send(request(content))

        self.assertEqual(self.session.messages[0].body, content.text)
        self.assertIsNone(self.session.messages[0].formatted_body)
