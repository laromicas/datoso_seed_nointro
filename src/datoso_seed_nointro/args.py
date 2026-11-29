"""Argument parser for No-Intro seed."""
from datoso.commands.options import SeedOption
from datoso.configuration import config

from datoso_seed_nointro.common import categories

OPTIONS = [
    SeedOption('--headless/--visible', '-hl/-vi', kind=bool, config='headless',
               help='Run with browser headless (default) or visible'),
    SeedOption('-i', '--include', kind=list, choices=categories.keys(), config='include_categories',
               help='Include categories not configured'),
    SeedOption('-e', '--exclude', kind=list, choices=categories.keys(), config='exclude_categories',
               help='Exclude categories'),
]


def init_config() -> None:
    """Initialize the configuration."""
    default_values = {
        'headless': 'True',
        'include_categories': '',
        'exclude_categories': '',
    }
    if not config.has_section('NOINTRO'):
        config['NOINTRO'] = default_values
    for key, value in default_values.items():
        if not config.has_option('NOINTRO', key):
            config.set('NOINTRO', key, str(value))
