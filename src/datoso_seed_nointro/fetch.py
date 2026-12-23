"""Fetch and download DAT files."""
import contextlib
import logging
import shutil
import sys
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Self

from datoso.configuration import config
from datoso.configuration.folder_helper import Folders
from datoso.errors import SeedFetchError
from datoso.helpers.file_utils import move_path
from rich.markup import escape
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.prompt import Prompt
from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver import FirefoxOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.firefox.service import Service

from datoso_seed_nointro import __prefix__
from datoso_seed_nointro.common import get_categories
from datoso_seed_nointro.datomatic import (  # noqa: F401 - the tests use them from here
    accept_terms,
    button_label,
    click_once,
    click_visible,
    downloads_disabled,
    find_download_button,
    find_visible,
    pick_download_button,
    pick_visible,
    sleep_time,
    tick_category,
)

logger = logging.getLogger(__name__)

FIXED_STEPS = 7  # open site, terms, download page, categories, request, download, wait (+ extract and categories)


class FetchSteps:
    """One progress bar for the fetch: each Selenium step advances it and becomes its label."""

    def __init__(self, total: int) -> None:
        """Bar of ``total`` steps, hidden with --quiet."""
        self.progress = Progress(
            SpinnerColumn(), TextColumn('{task.description}'), BarColumn(), MofNCompleteColumn(), TimeElapsedColumn(),
            disable=config.getboolean('COMMAND', 'Quiet', fallback=False),
        )  # fmt: skip
        self.task = self.progress.add_task('Starting', total=total)
        self.started = False

    def __enter__(self) -> Self:  # noqa: D105
        self.progress.start()
        return self

    def __exit__(self, *exc: object) -> None:  # noqa: D105
        self.progress.stop()

    def step(self, description: str) -> None:
        """Finish the current step and start ``description``."""
        self.progress.update(self.task, advance=1 if self.started else 0, description=description)
        self.started = True

    def label(self, description: str) -> None:
        """Change the current step's label without advancing."""
        self.progress.update(self.task, description=description)

    def finish(self, description: str = 'Done') -> None:
        """Finish the last step."""
        task = self.progress.tasks[0]
        self.progress.update(self.task, completed=task.total, description=description)

    def ask(self, error: str, notes: list[str]) -> str:
        """Pause the bar, show the error and ask what to do: 'c' (continue), 'r' (retry) or 's' (stop)."""
        self.progress.stop()
        try:
            console = self.progress.console
            console.print(f'[red]{escape(error)}[/red]', highlight=False)
            for note in notes:
                console.print(escape(note), highlight=False)
            return Prompt.ask(
                'c = continue (skip this step), r = retry it, s = stop the fetch',
                choices=['c', 'r', 's'], default='s', console=console,
            )
        finally:
            self.progress.start()


def debug_mode() -> bool:
    """Whether --debug was given and there is a terminal to ask on."""
    return config.getboolean('COMMAND', 'Debug', fallback=False) and sys.stdin.isatty()


class PageSteps:
    """Runs the page actions; with --debug a failed one pauses and asks to continue, retry or stop."""

    def __init__(self, driver: webdriver.Firefox, folder_helper: Folders, steps: FetchSteps) -> None:
        """Actions on ``driver``; with --debug the page is saved to the download folder when one fails."""
        self.driver, self.folder_helper, self.steps = driver, folder_helper, steps

    def run(self, action: Callable, *args: object) -> object:
        """Run ``action(*args)``; outside --debug its errors propagate as they are."""
        while True:
            try:
                return action(*args)
            except (LookupError, WebDriverException) as exc:
                if not debug_mode():
                    raise
                answer = self.steps.ask(str(exc).strip(), self.notes())
                if answer == 'r':
                    continue
                if answer == 'c':
                    logger.warning('Skipped after error: %s', exc)
                    return None
                raise

    def notes(self) -> list[str]:
        """Save the page (screenshot and HTML) and say where, plus a hint when the browser can't be seen."""
        notes = []
        folder = Path(self.folder_helper.download)
        try:
            self.driver.save_screenshot(str(folder / 'datomatic-error.png'))
            (folder / 'datomatic-error.html').write_text(self.driver.page_source, encoding='utf-8')
            notes.append(f'Page saved to {folder / "datomatic-error.png"} and .html')
        except (WebDriverException, OSError) as exc:
            notes.append(f'Could not save the page: {exc}')
        if config.getboolean('NOINTRO', 'headless', fallback=True):
            notes.append('The browser is headless: run with --visible to see (and fix) the page before retrying')
        return notes


def total_steps() -> int:
    """Count the steps of a full fetch: the fixed ones, one per category, and extracting."""
    return FIXED_STEPS + len(list(get_categories())) + 1


def downloaded_size(folder_helper: Folders) -> str:
    """Size of the file Firefox is writing (``*.part``), e.g. ``12.3 MB``, or empty."""
    parts = sorted(Path(folder_helper.download).glob('*.part'))
    size = sum(part.stat().st_size for part in parts if part.exists())
    return f'{size / 1_000_000:.1f} MB' if size else ''


def execute_with_retry(method: Callable, max_attempts: int) -> None:
    """Execute a method with several times until it fails all or is executed fine."""
    exc = None
    for _ in range(max_attempts):
        try:
            return method()
        except Exception as exc:  # noqa: BLE001
            logger.warning('Retrying after: %s', exc)
            time.sleep(1)
    if exc is not None:
        raise exc
    return None


def is_download_finished(folder_helper: Folders) -> bool:
    """Check if the download is finished."""
    firefox_temp_file = sorted(Path(folder_helper.download).glob('*.part'))
    chrome_temp_file = sorted(Path(folder_helper.download).glob('*.crdownload'))
    downloaded_files = sorted(Path(folder_helper.download).glob('*.zip'))
    return (len(firefox_temp_file) == 0) and \
       (len(chrome_temp_file) == 0) and \
       (len(downloaded_files) >= 1)


def delete_temp_files_if_exists(folder_helper: Folders) -> None:
    """Check if the files are in the folder."""
    firefox_temp_file = sorted(Path(folder_helper.download).glob('*.part'))
    chrome_temp_file = sorted(Path(folder_helper.download).glob('*.crdownload'))
    downloaded_files = sorted(Path(folder_helper.download).glob('*.zip'))
    for file in firefox_temp_file:
        file.unlink()
    for file in chrome_temp_file:
        file.unlink()
    for file in downloaded_files:
        file.unlink()


def get_geckodriver_path() -> str:
    """Get the geckodriver path from configuration or default."""
    geckodriver_path = config.get('NOINTRO', 'geckodriver_path', fallback=None)
    if geckodriver_path is None:
        # Try to find geckodriver in PATH
        geckodriver_executable = shutil.which('geckodriver')
        if geckodriver_executable:
            return geckodriver_executable
        # Fallback to 'geckodriver' and let Selenium handle it
        return None
    return geckodriver_path

def start_browser(folder_helper: Folders) -> webdriver.Firefox:
    """Start Firefox through geckodriver, downloading into the seed's download folder."""
    # ruff: noqa: FBT003
    options = FirefoxOptions()
    # change user agent
    options.set_preference('general.useragent.override', config.get('NOINTRO', 'user_agent', fallback="Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:141.0) Gecko/20100101 Firefox/141.0"))
    #change navigator platform
    options.set_preference('general.platform.override', config.get('NOINTRO', 'platform', fallback='Win32'))

    if config.getboolean('NOINTRO', 'headless', fallback=True):
        options.add_argument('--headless')
    # Marionette is enabled by default in modern Firefox
    options.set_preference('browser.download.folderList', 2)
    options.set_preference('browser.download.manager.showWhenStarting', False)
    # Use WSL path for download directory since we're using Linux Firefox
    options.set_preference('browser.download.dir', str(folder_helper.download))

    # Use Linux geckodriver
    geckodriver_path = get_geckodriver_path()
    service = Service(executable_path=geckodriver_path) if geckodriver_path is not None else None
    try:
        driver = webdriver.Firefox(service=service, options=options)
    except WebDriverException as exc:
        msg = (f'Could not start Firefox: {exc.msg}. Install Firefox and geckodriver '
               '(or set NOINTRO.geckodriver_path)')
        raise SeedFetchError(msg) from exc
    driver.implicitly_wait(10)
    return driver


def download_daily(folder_helper: Folders, steps: FetchSteps) -> None:
    """Download the Datomatic Love Pack; the browser is always closed, and failures raise SeedFetchError."""
    driver = start_browser(folder_helper)
    try:
        request_daily(driver, folder_helper, steps, PageSteps(driver, folder_helper, steps))
    except LookupError as exc:
        msg = f'Datomatic page is not as expected (it may have changed): {exc}'
        raise SeedFetchError(msg) from exc
    except WebDriverException as exc:
        msg = f'Browser error on Datomatic: {exc.msg}'
        raise SeedFetchError(msg) from exc
    finally:
        with contextlib.suppress(WebDriverException):  # a dead browser must not hide the real error
            driver.quit()


def request_daily(driver: webdriver.Firefox, folder_helper: Folders, steps: FetchSteps, page: PageSteps) -> None:
    """Walk Datomatic's pages to request and download the daily pack."""
    steps.step('Opening Datomatic')
    driver.get('https://www.google.com')
    driver.get('https://datomatic.no-intro.org')
    sleep_time()

    steps.step('Checking Terms and Conditions')
    page.run(accept_terms, driver, steps)
    if downloads_disabled(driver):
        steps.label('Downloads suspended')
        logger.debug(driver.page_source)
        msg = 'Datomatic downloads are suspended or throttled; try again later'
        raise SeedFetchError(msg)

    delete_temp_files_if_exists(folder_helper)

    steps.step('Getting to file download page')

    page.run(click_visible, driver, By.XPATH, "//a[contains(text(), 'Download')]", 'Download link')

    sleep_time()
    page.run(click_visible, driver, By.XPATH, "//a[contains(text(), 'Daily')]", 'Daily link')

    steps.step('Including categories')
    sleep_time()

    for category, metadata in get_categories():
        steps.step(f'Including {category}')
        page.run(tick_category, driver, category, metadata['link'])

    driver.execute_script('window.scrollTo(0, document.body.scrollHeight);')
    # now the name is daily_dl_2026-05-30 (with the date of the day)
    # <input type="submit" name="daily_dl_2026-05-30" value="Request">
    steps.step('Requesting the pack')
    request = "form input[type='submit'][value^='Request']"
    page.run(click_visible, driver, By.CSS_SELECTOR, request, 'Request button')
    sleep_time()

    steps.step('Downloading')
    sleep_time()
    page.run(lambda: click_once(find_download_button(driver)))

    steps.step('Waiting for download to finish')
    while not is_download_finished(folder_helper):
        size = downloaded_size(folder_helper)
        steps.label(f'Waiting for download to finish ({size})' if size else 'Waiting for download to finish')
        time.sleep(2)


def get_downloaded_file(folder_helper: Folders) -> str:
    """Get the downloaded file."""
    downloaded_files = sorted(Path(folder_helper.download).glob('*.zip'))
    if len(downloaded_files) == 0:
        msg = f'No downloaded zip found in {folder_helper.download}'
        raise SeedFetchError(msg)
    return downloaded_files[-1]


def extract_dats(downloaded_file: str, folder_helper: Folders) -> None:
    """Extract the DAT files."""
    with zipfile.ZipFile(downloaded_file, 'r') as zip_ref:
        zip_ref.extractall(folder_helper.dats)


def download_dats(folder_helper: Folders) -> None:
    """Download DAT files, with one progress bar over all the steps."""
    with FetchSteps(total_steps()) as steps:
        download_daily(folder_helper, steps)
        downloaded_file = get_downloaded_file(folder_helper)
        steps.step('Extracting dats')
        extract_dats(downloaded_file, folder_helper)
        move_path(downloaded_file, folder_helper.backup)
        steps.finish('Fetched')


def fetch() -> None:
    """Fetch and download DAT files."""
    folder_helper = Folders(seed=__prefix__)
    folder_helper.clean_dats()
    folder_helper.create_all()
    download_dats(folder_helper)
