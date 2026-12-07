from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from playwright.async_api import async_playwright


BASE_URL = "https://lh3.googleusercontent.com/grass-cs/"


class GeneralGalleryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        base_directory = self.enterContext(TemporaryDirectory())
        with patch.dict("os.environ", {"CRAWL4_AI_BASE_DIRECTORY": base_directory}):
            from crawl_images import build_js_code

        playwright = await self.enterAsyncContext(async_playwright())
        executable = playwright.chromium.executable_path
        if not Path(executable).is_file():
            self.skipTest("Playwright Chromium is not installed")
        browser = await playwright.chromium.launch(executable_path=executable)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        await self.page.route("https://**", lambda route: route.abort())
        await self.page.expose_function("moveMouse", self.page.mouse.move)
        await self.page.expose_function("wheelScroll", self.page.mouse.wheel)
        self.build_js_code = build_js_code

    @staticmethod
    def photo(name):
        return f'<img width="120" height="100" src="{BASE_URL}{name}=w120-h100">'

    async def run_gallery(self, media, *, title="Fixture Restaurant", caption=None, menu="", before=""):
        caption = caption or f"Photos of {title}"
        script = self.build_js_code(enable_menu=bool(menu), max_general_images=35)
        menu_tabs = f'''
            <div role="tablist">
                <button role="tab" aria-label="Overview of {title}" aria-selected="false"
                    onclick="document.querySelector('#hero').hidden = false; document.querySelector('#menu-panel').hidden = true">
                    Overview
                </button>
                <button role="tab" aria-selected="true">Menu</button>
            </div>
        ''' if menu else ''
        await self.page.set_content(f'''
            <main role="main" aria-label="{title}">
                <h1>{title}</h1>
                {menu_tabs}
                <button id="hero" {'hidden' if menu else ''} aria-label="Photo of {title}"
                    onclick="document.querySelector('#album').hidden = false">
                    See photos
                </button>
                <div style="height: 160px; overflow-y: auto">{self.photo('other-place')}</div>
                <div id="menu-panel">
                    {menu}
                </div>
            </main>
            <div id="album" role="dialog" aria-label="{caption}" hidden>
                <div id="feed" role="feed" style="height: 200px; width: 400px; overflow-y: auto">
                    {media}<div style="height: 4000px"></div>
                </div>
            </div>
            {before}
        ''')
        return await self.page.evaluate(f"""async () => {{
            let payload;
            window.saveCrawlData = data => {{ payload = data; }};
            await (async () => {{ {script} }})();
            return payload;
        }}""")

    async def test_menu_scrolls_horizontally_and_named_gallery_scrolls_up_to_cap(self):
        photos = "".join(self.photo(f"own-{index}") for index in range(34))
        photos += f'<div hidden>{self.photo("hidden")}</div>'
        photos += f'<div class="Ymd7jc" role="link" aria-label="Another venue">{self.photo("suggestion")}</div>'
        menu_start = ''.join(self.photo(f'menu-page-{index}') for index in range(4))
        menu_remaining = ''.join(self.photo(f'menu-page-{index}') for index in range(4, 12))
        result = await self.run_gallery(photos, menu=f'''
            <button role="tab" aria-label="Overview" aria-selected="true">Overview</button>
            <h2>Menu</h2>
            <div id="menu" class="cRLbXd" style="height: 120px; width: 420px; overflow-x: auto; white-space: nowrap">
                {menu_start}
            </div>
            <h2>Highlights</h2>
        ''', before=f'''
            <script>
                document.querySelector('#menu').addEventListener('wheel', event => {{
                    if (event.deltaX === 500) event.currentTarget.insertAdjacentHTML('beforeend', '{menu_remaining}');
                }}, {{once: true}});
                document.querySelector('#feed').addEventListener('wheel', event => {{
                    if (event.deltaY === 900) {{
                        event.currentTarget.insertAdjacentHTML('afterbegin', '{self.photo("own-34")}{self.photo("own-35")}');
                    }}
                }}, {{once: true}});
            </script>
        ''')
        self.assertEqual(result["general_gallery_status"], "ready")
        self.assertEqual(len(result["general_urls"]), 35)
        self.assertIn(f"{BASE_URL}own-34=w120-h100", result["general_urls"])
        self.assertTrue(all(url.startswith(f"{BASE_URL}own-") for url in result["general_urls"]))
        self.assertEqual(len(result["menu_urls"]), 12)
        self.assertTrue(all(url.startswith(f"{BASE_URL}menu-page-") for url in result["menu_urls"]))

    async def test_street_view_only_and_wrong_place_are_distinct(self):
        panorama = '<img width="120" height="100" src="https://streetviewpixels-pa.googleapis.com/v1/thumbnail">'
        result = await self.run_gallery(panorama, title="Dimsum Đài Loan", caption="Ảnh của Dimsum Đài Loan")
        self.assertEqual(result["general_gallery_status"], "ready")
        self.assertEqual(result["general_urls"], [])

        result = await self.run_gallery(self.photo("wrong-place"), caption="Photos of Another Restaurant")
        self.assertEqual(result["general_gallery_status"], "unavailable")
        self.assertEqual(result["general_urls"], [])
