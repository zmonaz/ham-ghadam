from urllib.parse import urljoin

from django.conf import settings
from django.template.loader import render_to_string
from playwright.sync_api import sync_playwright


_ORIGIN = "https://gantt.invalid/"
_ASSETS = (
    "css/gantt-print.css",
    "fonts/damoon-farsi-variable.woff2",
)


def render_gantt_pdf(context):
    """Print the Django layout in an isolated, offline Chromium context."""
    html = render_to_string("projects/gantt_print.html", context)
    static_url = urljoin(_ORIGIN, settings.STATIC_URL)
    # Report missing files before starting Chromium, outside the asynchronous route callback.
    assets = {
        urljoin(static_url, name): (settings.BASE_DIR / "static" / name).read_bytes()
        for name in _ASSETS
    }

    # The virtual origin lets the print stylesheet resolve its relative font URLs.
    def serve(route):
        url = route.request.url
        if url == _ORIGIN:
            route.fulfill(content_type="text/html; charset=utf-8", body=html)
        elif url in assets:
            content_type = "text/css" if url.endswith(".css") else "font/woff2"
            route.fulfill(content_type=content_type, body=assets[url])
        else:
            route.abort()

    with (
        sync_playwright() as playwright,
        playwright.chromium.launch(chromium_sandbox=True) as browser,
    ):
        page = browser.new_page(offline=True, java_script_enabled=False, service_workers="block")
        page.route("**/*", serve)
        page.emulate_media(media="print")
        page.goto(_ORIGIN)
        # fonts.ready alone also resolves if a font failed and a fallback was used.
        if not page.evaluate("""async () => {
            await document.fonts.ready;
            return [...document.fonts].some(face => face.family === 'Damoon' && face.status === 'loaded');
        }"""):
            raise RuntimeError("The Damoon print font did not load.")
        return page.pdf(prefer_css_page_size=True, tagged=True, outline=True)
