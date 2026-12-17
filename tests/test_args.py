"""CLI flags of the nointro seed (datoso 2.0 args contract)."""

from unittest import mock

import pytest
from datoso.commands import cli
from datoso.configuration import config
from datoso_seed_nointro.args import OPTIONS, init_config
from typer.testing import CliRunner

runner = CliRunner()


@pytest.fixture(autouse=True)
def seed_config(monkeypatch):
    """Fresh NOINTRO section; the seed command itself is not run."""
    monkeypatch.setattr(cli, 'command_seed', mock.Mock())
    monkeypatch.setattr(cli, 'initial_setup', mock.Mock())
    saved = dict(config['NOINTRO']) if config.has_section('NOINTRO') else None
    config.remove_section('NOINTRO')
    init_config()
    yield
    config.remove_section('NOINTRO')
    if saved is not None:
        config['NOINTRO'] = saved


def test_help_lists_every_option():
    result = runner.invoke(cli.app, ['nointro', '-h'])
    assert result.exit_code == 0, result.output
    for option in OPTIONS:
        assert option.opts[0] in result.output


@pytest.mark.parametrize(
    ('argv', 'expected'),
    [
        (
            ['-i', 'aftermarket,unofficial', '-e', 'non_game', '-vi'],
            {'include_categories': 'aftermarket,unofficial', 'exclude_categories': 'non_game', 'headless': 'False'},
        ),
        (['-hl'], {'headless': 'True'}),
    ],
)
def test_flags_are_stored_in_config(argv, expected):
    result = runner.invoke(cli.app, ['nointro', '-p', *argv])
    assert result.exit_code == 0, result.output
    for key, value in expected.items():
        assert config['NOINTRO'][key] == value


def test_unused_flags_keep_config():
    before = dict(config['NOINTRO'])
    assert runner.invoke(cli.app, ['nointro', '-p']).exit_code == 0
    assert dict(config['NOINTRO']) == before


@pytest.mark.parametrize('argv', [['-i', 'nope']])
def test_invalid_values(argv):
    assert runner.invoke(cli.app, ['nointro', '-p', *argv]).exit_code == 2
