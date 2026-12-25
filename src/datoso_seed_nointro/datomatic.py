"""Datomatic's pages: find what a person would click, and download the daily pack with Firefox."""
from __future__ import annotations

import contextlib
import logging
import random
import re
import shutil
import time
from typing import TYPE_CHECKING

from datoso.seed import SeedFetchError
from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver import FirefoxOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.firefox.service import Service

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from datoso.seed import FetchContext
    from selenium.webdriver.remote.webelement import WebElement

logger = logging.getLogger(__name__)

SITE = 'https://datomatic.no-intro.org'
AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:141.0) Gecko/20100101 Firefox/141.0'
STALLED = 600  # seconds with no new data before the download is given up
POLL = 2


def sleep_time() -> None:
    """Sleeps for a random time."""
    time.sleep(random.random() * 3 + 4)  # noqa: S311


def downloads_disabled(driver: webdriver.Firefox) -> bool:
    """Check if the downloads in Datomatic are disabled."""
    words = ['temporary suspended', 'temporary disabled', 'services may be down', 'temporarily throttled']
    return any(word in driver.page_source for word in words)

def accept_terms(driver: webdriver.Firefox, steps: object = None) -> None:
    """Accept the Terms and Conditions page if shown."""
    found = driver.find_elements(By.CSS_SELECTOR, "form input[type='submit'][name='terms_accept']")
    if any(not hidden_reason(driver, element) for element in found):
        if steps:
            steps.label('Accepting Terms and Conditions')
        else:
            logger.debug('Accepting Terms and Conditions')
        click_once(pick_visible(found, lambda element: hidden_reason(driver, element), 'I accept'))
        sleep_time()


DOWNLOAD_NAME = 'download_file'
BUTTONS = "input[type='submit'], input[type='button'], button"


def button_label(element: WebElement) -> str:
    """Button label as lowercase letters only ('Download!!' -> 'download')."""
    label = element.get_attribute('value') if element.tag_name == 'input' else element.get_attribute('textContent')
    return re.sub(r'[^a-z]', '', (label or '').lower())


# Returns why a button is hidden, or '' if visible. Hidden buttons may be bot traps.
HIDDEN_REASON_JS = """
const el = arguments[0];
if (el.disabled) return 'disabled';
if (el.type === 'hidden') return 'type=hidden';
if (el.closest('[hidden], [aria-hidden="true"], [inert]')) return 'hidden/aria-hidden/inert';
const style = getComputedStyle(el);
if (style.visibility !== 'visible') return 'visibility:' + style.visibility;
if (style.pointerEvents === 'none') return 'pointer-events:none';
let opacity = 1;
for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
  const s = getComputedStyle(node);
  if (s.display === 'none') return 'display:none';
  if (s.clipPath && s.clipPath !== 'none') return 'clip-path';
  if (s.clip && s.clip !== 'auto') return 'clip';
  opacity *= parseFloat(s.opacity);
}
if (opacity < 0.5) return 'opacity ' + opacity.toFixed(2);
el.scrollIntoView({block: 'center', inline: 'center'});
const r = el.getBoundingClientRect();
if (r.width < 8 || r.height < 8) return 'too small ' + Math.round(r.width) + 'x' + Math.round(r.height);
if (r.right <= 0 || r.bottom <= 0 || r.left >= innerWidth || r.top >= innerHeight) return 'off-screen';
const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
if (!top || !(top === el || el.contains(top))) return 'covered by another element';
return '';
"""


def is_download_candidate(button: WebElement) -> bool:
    """Whether the button looks like the Download button."""
    return button.get_attribute('name') == DOWNLOAD_NAME or button_label(button).startswith('download')


def pick_download_button(
    buttons: list[WebElement], daily_form_buttons: list[WebElement], reason: Callable[[WebElement], str],
) -> WebElement:
    """Return the only visible Download button; raise if there is none or more than one."""
    candidates = [button for button in buttons if is_download_candidate(button)]
    usable, hidden = [], []
    for button in candidates:
        why = reason(button)
        (hidden if why else usable).append((button, why))
    if hidden:
        logger.debug('Ignoring %i hidden download-like button(s): %s', len(hidden), [why for _, why in hidden])
    if len(usable) == 1:
        return usable[0][0]
    if len(usable) > 1:
        msg = f'{len(usable)} visible download-like buttons, refusing to guess: {[button_label(b) for b, _ in usable]}'
        raise LookupError(msg)
    if not candidates:
        others = [b for b in daily_form_buttons if button_label(b) != 'request' and not reason(b)]
        if len(others) == 1:
            return others[0]
    msg = f'Download button not found (buttons: {[button_label(button) for button in buttons]})'
    raise LookupError(msg)


def hidden_reason(driver: webdriver.Firefox, element: WebElement) -> str:
    """Why the element is hidden from a person, or '' if visible."""
    return driver.execute_script(HIDDEN_REASON_JS, element)


def pick_visible(elements: list[WebElement], reason: Callable[[WebElement], str], what: str) -> WebElement:
    """Return the only visible element; raise if there is none or more than one."""
    reasons = [reason(element) for element in elements]
    hidden = [why for why in reasons if why]
    visible = [element for element, why in zip(elements, reasons, strict=True) if not why]
    if hidden:
        logger.debug('Ignoring %i hidden %s: %s', len(hidden), what, hidden)
    if len(visible) != 1:
        msg = f'Expected one visible {what}, found {len(visible)}'
        raise LookupError(msg)
    return visible[0]


def find_visible(driver: webdriver.Firefox, by: str, selector: str, what: str) -> WebElement:
    """Find the only visible element matching the selector."""
    return pick_visible(driver.find_elements(by, selector), lambda element: hidden_reason(driver, element), what)


def find_download_button(driver: webdriver.Firefox) -> WebElement:
    """Find the Download button shown after 'Request'."""
    driver.implicitly_wait(0)
    try:
        buttons = driver.find_elements(By.CSS_SELECTOR, BUTTONS)
        daily_form = ', '.join(f"form[name='daily'] {button}" for button in BUTTONS.split(', '))
        in_form = driver.find_elements(By.CSS_SELECTOR, daily_form)
        return pick_download_button(buttons, in_form, lambda button: hidden_reason(driver, button))
    finally:
        driver.implicitly_wait(10)


def click_once(element: WebElement) -> None:
    """Click once, natively (no script click)."""
    element.click()


def tick_category(driver: webdriver.Firefox, category: str, link: str) -> None:
    """Tick the category's checkbox on the Daily page."""
    checkbox = find_visible(driver, By.CSS_SELECTOR, f"input[name='{link}']", f'{category} checkbox')
    if not checkbox.is_selected():
        click_once(checkbox)
        sleep_time()


def click_visible(driver: webdriver.Firefox, by: str, selector: str, what: str) -> None:
    """Click the only visible element matching the selector."""
    click_once(find_visible(driver, by, selector, what))


# --------------------------------------------------------------------------- the 2.0 fetch


def open_browser(ctx: FetchContext) -> webdriver.Firefox:
    """Start Firefox, which downloads into the fetch's temporary folder."""
    settings, options = ctx.settings, FirefoxOptions()
    options.set_preference('general.useragent.override', settings.get('user_agent') or AGENT)
    options.set_preference('general.platform.override', settings.get('platform') or 'Win32')
    if settings.boolean('headless', default=True):
        options.add_argument('--headless')
    options.set_preference('browser.download.folderList', 2)
    options.set_preference('browser.download.manager.showWhenStarting', False)  # noqa: FBT003
    options.set_preference('browser.download.dir', str(ctx.work))
    geckodriver = settings.get('geckodriver_path') or shutil.which('geckodriver')
    try:
        driver = webdriver.Firefox(service=Service(executable_path=geckodriver) if geckodriver else None,
                                   options=options)
    except WebDriverException as exc:
        msg = f'Could not start Firefox: {exc.msg}. Install Firefox and geckodriver (or set NOINTRO.geckodriver_path)'
        raise SeedFetchError(msg) from exc
    driver.implicitly_wait(10)
    return driver


def download_pack(ctx: FetchContext, categories: Iterable[tuple[str, str]]) -> Path:
    """Request the daily pack with these ``(name, checkbox)`` categories; return the zip and close the browser."""
    driver = open_browser(ctx)
    try:
        request_pack(ctx, driver, list(categories))
        return wait_for_zip(ctx)
    except LookupError as exc:
        msg = f'Datomatic page is not as expected (it may have changed): {exc}{save_page(ctx, driver)}'
        raise SeedFetchError(msg) from exc
    except WebDriverException as exc:
        msg = f'Browser error on Datomatic: {exc.msg}{save_page(ctx, driver)}'
        raise SeedFetchError(msg) from exc
    finally:
        with contextlib.suppress(WebDriverException):  # a dead browser must not hide the real error
            driver.quit()


def save_page(ctx: FetchContext, driver: webdriver.Firefox) -> str:
    """Save the page next to the download, to see what changed without a new request; return where, for the message."""
    folder = ctx.work.parent
    try:
        driver.save_screenshot(str(folder / 'datomatic-error.png'))
        (folder / 'datomatic-error.html').write_text(driver.page_source, encoding='utf-8')
    except (WebDriverException, OSError) as exc:
        return f' (the page could not be saved: {exc})'
    return f'. Page saved to {folder / "datomatic-error.png"} and .html'


def request_pack(ctx: FetchContext, driver: webdriver.Firefox, categories: list[tuple[str, str]]) -> None:
    """Walk Datomatic's pages up to the Download button."""
    total = len(categories) + 5
    ctx.progress('Opening Datomatic', 0, total)
    driver.get('https://www.google.com')
    driver.get(SITE)
    sleep_time()
    accept_terms(driver)
    if downloads_disabled(driver):
        msg = 'Datomatic downloads are suspended or throttled; try again later'
        raise SeedFetchError(msg)
    ctx.progress('Going to the Daily page', 1, total)
    click_visible(driver, By.XPATH, "//a[contains(text(), 'Download')]", 'Download link')
    sleep_time()
    click_visible(driver, By.XPATH, "//a[contains(text(), 'Daily')]", 'Daily link')
    sleep_time()
    for number, (category, link) in enumerate(categories, 2):
        ctx.progress(f'Including {category}', number, total)
        tick_category(driver, category, link)
    driver.execute_script('window.scrollTo(0, document.body.scrollHeight);')
    ctx.progress('Requesting the pack', total - 3, total)
    click_visible(driver, By.CSS_SELECTOR, "form input[type='submit'][value^='Request']", 'Request button')
    sleep_time()
    sleep_time()
    click_once(find_download_button(driver))


def wait_for_zip(ctx: FetchContext) -> Path:
    """Wait until Firefox has written the zip."""
    size, since = -1, time.monotonic()
    while True:
        parts = list(ctx.work.glob('*.part'))
        zips = sorted(ctx.work.glob('*.zip'))
        if zips and not parts:
            return zips[-1]
        now = sum(part.stat().st_size for part in parts if part.exists())
        if now != size:
            size, since = now, time.monotonic()
            ctx.progress('Downloading the pack', max(size, 0), size=True)
        elif time.monotonic() - since > STALLED:
            msg = f'The download of the pack did not advance for {STALLED // 60} minutes'
            raise SeedFetchError(msg)
        time.sleep(POLL)
