"""The 2.0 definition: golden files, names, categories, and the fetch with a fake browser."""
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from datoso.domain.rules import matches
from datoso.seed import DatInfo, SeedFetchError, SeedProcessError
from datoso.testing import check_definition, golden, name_info, run_offline
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.common.by import By

from datoso_seed_nointro import datomatic
from datoso_seed_nointro.seed import CATEGORIES, SEED

TESTS = Path(__file__).parent
FETCH = TESTS / 'fixtures' / 'fetch'
PACK = FETCH / json.loads((FETCH / 'responses.json').read_text(encoding='utf-8'))['download']


def test_definition():
    assert check_definition(SEED) == []


def test_golden(update_golden):
    assert golden(SEED, TESTS / 'golden', update=update_golden) == []


def test_names():
    def parts(name, description=None):
        return name_info(SEED, DatInfo(name, description or name, file=Path('x (20260102-030405).dat')), 'No-Intro')[0]
    assert parts('A - B - C - D').system == 'B - C - D'
    assert parts('Unofficial - A - B').suffixes == ('UnofficialDiscs',)
    assert parts('Unofficial - A - Magazine Scans').suffixes == ()
    assert parts('A - B (X) (Y)').suffixes == ('X', 'Y')
    assert parts('A - B').date == '20260102-030405'
    with pytest.raises(SeedProcessError):
        parts('Source Code')


class Element:
    tag_name = 'input'

    def __init__(self, driver, name):
        self.driver, self.name = driver, name

    def get_attribute(self, attribute):
        return {'name': self.name, 'value': self.name}[attribute]

    def is_selected(self):
        return self.name == 'set[1]'

    def click(self):
        self.driver.clicked.append(self.name)
        if self.name == 'download_file' and self.driver.pack:
            shutil.copy(self.driver.pack, self.driver.folder)


class Browser:
    """A Datomatic where every element is there once and visible."""

    page_source = '<html/>'

    def __init__(self, pack=PACK):
        self.pack, self.clicked, self.closed, self.folder, self.missing = pack, [], False, None, None

    def get(self, url):
        pass

    def implicitly_wait(self, seconds):
        pass

    def execute_script(self, script, *_args):
        return ''

    def save_screenshot(self, path):
        Path(path).write_bytes(b'png')

    def quit(self):
        self.closed = True

    def find_elements(self, by, selector):
        if selector.startswith("form[name='daily']"):
            return []
        if 'terms_accept' in selector:
            return [Element(self, 'terms_accept')]
        if selector == datomatic.BUTTONS:
            return [Element(self, 'download_file')]
        if by == By.XPATH:
            return [Element(self, 'Daily' if 'Daily' in selector else 'Download')]
        name = 'Request' if 'Request' in selector else selector.split("'")[1]
        return [] if name == self.missing else [Element(self, name)]


@pytest.fixture
def fetch(monkeypatch, tmp_path):
    monkeypatch.setattr(datomatic, 'sleep_time', lambda: None)
    monkeypatch.setattr(datomatic, 'POLL', 0)
    (tmp_path / 'responses.json').write_text('{"responses": []}')

    def fetch(browser, **settings):
        def opened(ctx):
            browser.folder = ctx.work
            return browser
        monkeypatch.setattr(datomatic, 'open_browser', opened)
        return run_offline(SEED, tmp_path, tmp_path, {('NOINTRO', key): value for key, value in settings.items()})
    return fetch


def test_run(fetch):
    browser = Browser()
    run = fetch(browser)
    assert (run.fetched.result, run.processed.exit_code) == ('ok', 0)
    assert len(run.placed) == len([file for file in run.downloaded if file.endswith('.dat')]) > 5
    boxes = {box for _, box in CATEGORIES.values()} - {'set[1]'}  # that one is ticked already
    assert boxes <= set(browser.clicked)
    assert browser.clicked[-2:] == ['Request', 'download_file']
    assert browser.closed


def test_only_the_chosen_categories(fetch):
    browser = Browser()
    run = fetch(browser, include_categories='no-intro, unofficial', exclude_categories='unofficial')
    assert run.fetched.coverage.folders == {'No-Intro': None}
    assert 'set[3]' not in browser.clicked


def test_a_page_that_changed_is_saved(fetch, tmp_path):
    browser = Browser()
    browser.missing = 'set[4]'
    run = fetch(browser)
    assert 'Expected one visible non_redump checkbox, found 0' in run.fetched.error
    assert (tmp_path / 'downloads/nointro/datomatic-error.html').read_text() == '<html/>'
    assert browser.closed


def test_browser_problems(fetch, monkeypatch):
    browser = Browser()
    browser.get = lambda _url: (_ for _ in ()).throw(TimeoutException('page load timed out'))
    browser.save_screenshot = lambda _path: (_ for _ in ()).throw(WebDriverException('dead'))
    error = fetch(browser).fetched.error
    assert 'page load timed out' in error
    assert 'could not be saved' in error
    browser = Browser()
    browser.page_source = 'Downloads are temporary suspended'
    assert 'suspended or throttled' in fetch(browser).fetched.error
    monkeypatch.setattr(datomatic, 'STALLED', -1)
    assert 'did not advance' in fetch(Browser(pack=None)).fetched.error


def test_firefox_that_cannot_start(monkeypatch, tmp_path):
    def no_firefox(**_kwargs):
        raise WebDriverException('no driver')
    monkeypatch.setattr(datomatic.webdriver, 'Firefox', no_firefox)
    settings = SimpleNamespace(get=lambda _key: None, boolean=lambda _key, default: default)
    with pytest.raises(SeedFetchError, match='Could not start Firefox: no driver'):
        datomatic.open_browser(SimpleNamespace(settings=settings, work=tmp_path))


def test_import_knows_the_converted_redump_dats():
    """Their headers say redump.info, so this rule must be tried before those of redump."""
    header = {'name': 'Nintendo - Wii U - WUX', 'homepage': 'redump.info', 'url': 'https://redump.info/',
              'comment': 'Redump.org ISOs converted to WUX'}
    found = [rule for rule in SEED.rules if matches(rule, header)]
    assert [(rule['source'], rule['priority'] > 60) for rule in found] == [('Redump Custom', True)]
