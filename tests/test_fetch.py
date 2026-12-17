"""Tests for picking Datomatic's Download button."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from datoso.configuration import config
from datoso.errors import SeedFetchError
from selenium.common.exceptions import TimeoutException, WebDriverException

from datoso_seed_nointro import fetch
from datoso_seed_nointro.fetch import FetchSteps, button_label, downloaded_size, pick_download_button, pick_visible


class Button:
    def __init__(self, value: str, name: str = '', *, tag: str = 'input', hidden: str = '') -> None:
        self.value, self.name, self.tag_name, self.hidden = value, name, tag, hidden

    def get_attribute(self, attribute: str) -> str:
        return {'value': self.value, 'name': self.name, 'textContent': self.value}[attribute]


def reason(button: Button) -> str:
    return button.hidden


def pick(buttons, form=()):
    return pick_download_button(list(buttons), list(form), reason)


REQUEST = Button('Request', 'download_request')


@pytest.mark.parametrize('label', ['Download!!', 'Download...', 'DOWNLOAD', 'D-o-w-n-l-o-a-d', 'Dwnld?'])
def test_by_stable_name_whatever_the_label(label):
    real = Button(label, 'download_file')
    assert pick([REQUEST, real, Button('Go', 'search')]) is real


@pytest.mark.parametrize('label', ['Download!!', 'DOWNLOAD...', 'download'])
def test_by_label_when_the_name_changes(label):
    real = Button(label, 'x123')
    assert pick([Button('Go'), real]) is real


def test_button_element_label():
    assert button_label(Button(' Download!! ', tag='button')) == 'download'


def test_hidden_decoys_are_never_chosen():
    real = Button('Download!!', 'download_file')
    decoys = [Button('Download!!', 'download_file', hidden=why) for why in ('display:none', 'off-screen', 'opacity 0')]
    assert pick([*decoys, real, *decoys]) is real


def test_only_hidden_candidates_is_not_found():
    with pytest.raises(LookupError, match='not found'):
        pick([REQUEST, Button('Download!!', 'download_file', hidden='display:none')], [REQUEST])


def test_two_visible_candidates_refuses_to_guess():
    with pytest.raises(LookupError, match='refusing to guess'):
        pick([Button('Download!!', 'download_file'), Button('Download!!!', 'other')])


def test_form_fallback_only_without_any_download_like_button():
    real = Button('Get pack', 'zz')
    assert pick([REQUEST, real, Button('Go')], [REQUEST, real]) is real


def test_form_fallback_ignores_hidden_buttons():
    with pytest.raises(LookupError):
        pick([REQUEST], [REQUEST, Button('Get pack', 'zz'), Button('Get', 'yy')])
    real = Button('Get pack', 'zz')
    assert pick([REQUEST], [REQUEST, real, Button('Get', 'yy', hidden='clip')]) is real


def test_pick_visible_skips_hidden_copies():
    real = Button('Daily')
    assert pick_visible([Button('Daily', hidden='display:none'), real], reason, 'Daily link') is real


@pytest.mark.parametrize('elements', [[], [Button('Daily', hidden='off-screen')], [Button('Daily'), Button('Daily')]])
def test_pick_visible_needs_exactly_one(elements):
    with pytest.raises(LookupError, match='Expected one visible Daily link'):
        pick_visible(elements, reason, 'Daily link')


def test_steps_advance_and_label(monkeypatch):
    monkeypatch.setitem(config['COMMAND'], 'Quiet', 'true')
    with FetchSteps(3) as steps:
        steps.step('Opening Datomatic')
        task = steps.progress.tasks[0]
        assert (task.completed, task.description) == (0, 'Opening Datomatic')  # the first step only starts
        steps.step('Downloading')
        steps.label('Downloading (1.0 MB)')
        assert (task.completed, task.description) == (1, 'Downloading (1.0 MB)')
        steps.finish('Fetched')
        assert (task.completed, task.total, task.description) == (3, 3, 'Fetched')
        assert steps.progress.disable


def test_total_steps_counts_categories(monkeypatch):
    monkeypatch.setattr(fetch, 'get_categories', lambda: iter([('a', {}), ('b', {})]))
    assert fetch.total_steps() == fetch.FIXED_STEPS + 2 + 1


def test_downloaded_size(tmp_path):
    folders = SimpleNamespace(download=tmp_path)
    assert downloaded_size(folders) == ''
    (tmp_path / 'pack.zip.part').write_bytes(b'0' * 2_500_000)
    assert downloaded_size(folders) == '2.5 MB'


class FakeDriver:
    """Just enough of a Selenium driver for the fetch's error paths."""

    def __init__(self, page_source: str = '') -> None:
        self.page_source = page_source
        self.quit_called = False

    def get(self, url: str) -> None:
        pass

    def find_elements(self, by: str, selector: str) -> list:
        return []

    def quit(self) -> None:
        self.quit_called = True


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(fetch, 'sleep_time', lambda: None)


def run_daily(monkeypatch, tmp_path, driver, request_daily=None):
    monkeypatch.setattr(fetch, 'start_browser', lambda folder_helper: driver)
    if request_daily is not None:
        monkeypatch.setattr(fetch, 'request_daily', request_daily)
    with FetchSteps(3) as steps:
        fetch.download_daily(SimpleNamespace(download=tmp_path), steps)


def test_page_changes_are_fetch_errors_and_close_the_browser(monkeypatch, tmp_path):
    def missing_button(*args):
        raise LookupError('Download button not found')
    driver = FakeDriver()
    with pytest.raises(SeedFetchError, match='not as expected.*Download button not found'):
        run_daily(monkeypatch, tmp_path, driver, missing_button)
    assert driver.quit_called


def test_browser_errors_are_fetch_errors(monkeypatch, tmp_path):
    def timeout(*args):
        raise TimeoutException('page load timed out')
    driver = FakeDriver()
    with pytest.raises(SeedFetchError, match='Browser error on Datomatic: page load timed out'):
        run_daily(monkeypatch, tmp_path, driver, timeout)
    assert driver.quit_called


def test_suspended_downloads_are_a_fetch_error(monkeypatch, tmp_path, no_wait):
    driver = FakeDriver('<p>Downloads are temporary suspended</p>')
    with pytest.raises(SeedFetchError, match='suspended or throttled'):
        run_daily(monkeypatch, tmp_path, driver)
    assert driver.quit_called


def test_unexpected_errors_still_reach_core(monkeypatch, tmp_path):
    def bug(*args):
        raise ZeroDivisionError
    driver = FakeDriver()
    with pytest.raises(ZeroDivisionError):
        run_daily(monkeypatch, tmp_path, driver, bug)
    assert driver.quit_called


def test_firefox_that_cannot_start_is_a_fetch_error(monkeypatch, tmp_path):
    def no_firefox(**kwargs):
        raise WebDriverException('Unable to obtain driver for firefox')
    monkeypatch.setattr(fetch.webdriver, 'Firefox', no_firefox)
    with pytest.raises(SeedFetchError, match='Could not start Firefox: Unable to obtain driver.*geckodriver'):
        fetch.start_browser(SimpleNamespace(download=tmp_path))


def test_no_zip_after_the_download_is_a_fetch_error(tmp_path):
    with pytest.raises(SeedFetchError, match='No downloaded zip found'):
        fetch.get_downloaded_file(SimpleNamespace(download=tmp_path))


class PageDriver(FakeDriver):
    """Fake driver that can save the page."""

    def save_screenshot(self, path: str) -> bool:
        Path(path).write_bytes(b'png')
        return True


def page_steps(monkeypatch, tmp_path, answers, *, debug=True):
    """PageSteps whose prompt returns ``answers`` in order; records what it was shown."""
    monkeypatch.setitem(config['COMMAND'], 'Quiet', 'true')
    monkeypatch.setattr(fetch, 'debug_mode', lambda: debug)
    shown = []
    steps = FetchSteps(1)
    answers = iter(answers)
    steps.ask = lambda error, notes: shown.append((error, notes)) or next(answers)
    return fetch.PageSteps(PageDriver('<html/>'), SimpleNamespace(download=tmp_path), steps), shown


def failing(times):
    """Action failing ``times`` times with a LookupError, then returning 'ok'."""
    calls = []

    def action():
        calls.append(1)
        if len(calls) <= times:
            raise LookupError('Expected one visible redump_bios checkbox, found 0')
        return 'ok'
    return action, calls


def test_without_debug_errors_propagate(monkeypatch, tmp_path):
    page, shown = page_steps(monkeypatch, tmp_path, [], debug=False)
    action, _ = failing(1)
    with pytest.raises(LookupError):
        page.run(action)
    assert shown == []


def test_debug_retry_runs_the_step_again(monkeypatch, tmp_path):
    page, shown = page_steps(monkeypatch, tmp_path, ['r'])
    action, calls = failing(1)
    assert page.run(action) == 'ok'
    assert len(calls) == 2
    error, notes = shown[0]
    assert 'redump_bios' in error
    assert any('datomatic-error.png' in note for note in notes)
    assert (tmp_path / 'datomatic-error.html').read_text() == '<html/>'


def test_debug_continue_skips_the_step(monkeypatch, tmp_path):
    page, _ = page_steps(monkeypatch, tmp_path, ['c'])
    action, calls = failing(5)
    assert page.run(action) is None
    assert len(calls) == 1


def test_debug_stop_raises_the_error(monkeypatch, tmp_path):
    page, _ = page_steps(monkeypatch, tmp_path, ['s'])
    action, _ = failing(5)
    with pytest.raises(LookupError, match='redump_bios'):
        page.run(action)


def test_headless_hint(monkeypatch, tmp_path):
    page, _ = page_steps(monkeypatch, tmp_path, [])
    if not config.has_section('NOINTRO'):  # no user config on CI
        config.add_section('NOINTRO')
    monkeypatch.setitem(config['NOINTRO'], 'headless', 'true')
    assert any('--visible' in note for note in page.notes())
    monkeypatch.setitem(config['NOINTRO'], 'headless', 'false')
    assert not any('--visible' in note for note in page.notes())


def test_debug_mode_needs_the_flag_and_a_terminal(monkeypatch):
    monkeypatch.setitem(config['COMMAND'], 'Debug', 'true')
    monkeypatch.setattr(fetch.sys.stdin, 'isatty', lambda: True)
    assert fetch.debug_mode()
    monkeypatch.setattr(fetch.sys.stdin, 'isatty', lambda: False)
    assert not fetch.debug_mode()
    monkeypatch.setitem(config['COMMAND'], 'Debug', 'false')
    monkeypatch.setattr(fetch.sys.stdin, 'isatty', lambda: True)
    assert not fetch.debug_mode()


def test_ask_pauses_the_bar_and_reads_the_answer(monkeypatch):
    monkeypatch.setitem(config['COMMAND'], 'Quiet', 'true')
    monkeypatch.setattr(fetch.Prompt, 'get_input', staticmethod(lambda console, prompt, password, stream=None: 'r'))
    with FetchSteps(1) as steps:
        assert steps.ask('boom [x]', ['note']) == 'r'
