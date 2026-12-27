"""Inert, offline HTML view of a captured text file. Never opens a filesystem path."""

import html
import re
from html.parser import HTMLParser

# Keep structural elements, text and simple styling. Navigation, forms, script,
# subresources and active content are not part of an evidence preview.
_ELEMENTS = frozenset(
    [
        "article",
        "section",
        "header",
        "footer",
        "main",
        "nav",
        "aside",
        "address",
        "div",
        "p",
        "span",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "b",
        "strong",
        "em",
        "code",
        "pre",
        "blockquote",
        "hr",
        "br",
        "small",
        "mark",
        "time",
        "label",
        "kbd",
        "ins",
        "del",
        "s",
        "i",
        "u",
        "sub",
        "sup",
        "ul",
        "ol",
        "li",
        "dl",
        "dt",
        "dd",
        "table",
        "caption",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "th",
        "td",
        "colgroup",
        "col",
        "details",
        "summary",
        "figure",
        "figcaption",
        "abbr",
        "output",
        "data",
    ]
)
_ATTRS = frozenset(
    [
        "class",
        "id",
        "title",
        "lang",
        "dir",
        "rowspan",
        "colspan",
        "open",
        "start",
        "value",
    ]
)
_DROP = frozenset(
    [
        "script",
        "iframe",
        "noscript",
        "template",
        "object",
        "svg",
        "math",
        "audio",
        "video",
        "textarea",
        "title",
    ]
)
_UNSAFE_STYLE = re.compile(
    r"[@\\<>]|(?:url|image-set|image|paint|expression)\s*\(", re.IGNORECASE
)
_HEAD = (
    '<!doctype html><html><head><meta charset="utf-8">'
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
    "base-uri 'none'; object-src 'none'; connect-src 'none'; form-action 'none'; "
    "script-src 'none'; font-src 'none'; img-src 'none'; frame-src 'none'; "
    'style-src \'unsafe-inline\'"><meta name="referrer" content="no-referrer">'
    "<style>body{overflow-wrap:anywhere}pre{white-space:pre-wrap}</style></head><body>"
)


class _StaticPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = [_HEAD]
        self.skipping = None
        self.styling = False
        self.rules = []

    def handle_starttag(self, tag, attrs):
        if self.skipping or self.styling:
            return
        if tag in _DROP:
            self.skipping = tag
            return
        if tag == "style":
            self.styling = True
            return
        if tag not in _ELEMENTS:
            return
        fields = []
        for k, v in attrs:
            if (
                k == "style"
                and v
                and not _UNSAFE_STYLE.search(v)
                and "{" not in v
                and "}" not in v
            ):
                # Desktop restricts inline styles. Group declarations in one
                # scoped stylesheet which can carry the host's style nonce.
                key = len(self.rules)
                fields.append(f' data-asg-rule="{key}"')
                self.rules.append(f'[data-asg-rule="{key}"]{{{v}}}')
            elif k in _ATTRS:
                fields.append(f' {k}="{html.escape(v or "")}"')
        self.parts.extend(("<", tag, *fields, ">"))

    def handle_endtag(self, tag):
        if self.skipping:
            if tag == self.skipping:
                self.skipping = None
        elif tag == "style":
            self.styling = False
        elif tag in _ELEMENTS and not self.styling:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if self.skipping:
            return
        if self.styling:
            if not _UNSAFE_STYLE.search(data):
                self.parts.extend(("<style>", data, "</style>"))
        else:
            self.parts.append(html.escape(data, quote=False))


def static_document(text):
    page = _StaticPage()
    try:
        page.feed(text)
        page.close()
    except (ValueError, AssertionError, RecursionError):
        return None
    if page.rules:
        page.parts.extend(("<style>", "".join(page.rules), "</style>"))
    return "".join(page.parts) + "</body></html>"
