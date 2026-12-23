"""The 2.0 definition of the seed (datoso 2 uses it from phase 8 of the overhaul; until then the 1.x modules)."""
from datoso.seed import (
    DatInfo,
    FetchContext,
    NameContext,
    NameParts,
    SeedDefinition,
    SeedOption,
    SeedProcessError,
    SeedSettings,
    Source,
    groups,
    last_group,
    split_name,
)

from datoso_seed_nointro import __description__, __version__

CATEGORIES = {  # name: (its folder in the pack, its checkbox in Datomatic)
    'no-intro': ('No-Intro', 'set[1]'),
    'source_code': ('Source Code', 'set[2]'),
    'source_code_aftermarket': ('Source Code/Aftermarket', 'set[2]'),
    'unofficial': ('Unofficial', 'set[3]'),
    'non_redump': ('Non-Redump', 'set[4]'),
    'non_game': ('Non-Game', 'set[5]'),
    'redump_custom': ('Redump Custom', 'set_redump_custom'),
    'aftermarket': ('No-Intro/Aftermarket', 'include_aftermarket'),
}


def name(dat: DatInfo, ctx: NameContext) -> NameParts:
    """Name a DAT: ``[<kind> - ]<company> - <system>[ - <part>] (<suffix>)…``."""
    suffixes = groups(dat.full_name)
    title = (dat.name or '').replace(' '.join(f'({suffix})' for suffix in suffixes), '').strip()
    parts, modifier = split_name(title), None
    if parts[0] == 'Non-Redump':
        parts.pop(0)
        suffixes.append('ExtraDiscs')
    elif parts[0] == 'Unofficial':
        parts.pop(0)
        if 'Magazine Scans' not in title:
            suffixes.append('UnofficialDiscs')
    if parts and parts[0] == 'Source Code':
        modifier = parts.pop(0)
    if not parts or not parts[-1]:
        msg = f'Could not parse {dat.name!r}: expected <company> - <system>'
        raise SeedProcessError(msg)
    company = parts.pop(0) if len(parts) > 1 else None
    system = f' {ctx.settings.general("UnionCharacter", "-")} '.join(parts)
    if '(DoM Version)' in system:
        system, suffixes = parts[0], ['BIOS Images', 'DoM Version']
    return NameParts(company=company, system=system, suffixes=tuple(suffixes), modifier=modifier,
                     date=last_group(dat.file.name) or dat.header.get('version'))


def categories(settings: SeedSettings) -> dict[str, tuple[str, str]]:
    """Return the categories that the settings include."""
    include, exclude = ({one.strip() for one in (settings.get(key) or '').split(',') if one.strip()}
                        for key in ('include_categories', 'exclude_categories'))
    return {key: value for key, value in CATEGORIES.items() if (not include or key in include) and key not in exclude}


def sources(settings: SeedSettings) -> tuple[Source, ...]:
    """Return one source for each category."""
    return tuple(Source(folder=folder, namer=name) for folder, _ in categories(settings).values())


def fetch(ctx: FetchContext) -> None:
    """Download the daily pack of Datomatic with a browser."""
    from datoso_seed_nointro.datomatic import download_pack  # noqa: PLC0415 - selenium is slow to import
    chosen = categories(ctx.settings)
    ctx.extract(download_pack(ctx, [(key, link) for key, (_, link) in chosen.items()]))
    for folder, _ in chosen.values():
        ctx.covered(folder)


CHOICES = tuple(CATEGORIES)

SEED = SeedDefinition(
    name='nointro', prefix='nointro', description=__description__, version=__version__,
    fetch=fetch,
    sources=sources,
    rules=(
        {'name': 'No-Intro', 'source': 'No-Intro', 'rules': [
            {'key': 'url', 'operator': 'contains', 'value': 'www.no-intro.org'},
            {'key': 'homepage', 'value': 'No-Intro'},
        ]},
        # above redump's rules (60): the headers of these DATs say redump.info
        {'name': 'Redump converted', 'priority': 70, 'source': 'Redump Custom',
         'key': 'comment', 'operator': 'starts_with', 'value': 'Redump.org ISOs converted'},
        {'name': 'Audio CD - Spillover Tracks', 'priority': 70, 'source': 'Redump Custom',
         'key': 'name', 'value': 'Audio CD - Spillover Tracks'},
    ),
    options=(
        SeedOption('--headless/--visible', '-hl/-vi', kind=bool, config='headless',
                   help='Run with browser headless (default) or visible'),
        SeedOption('-i', '--include', kind=list, choices=CHOICES, config='include_categories',
                   help='Include only these categories'),
        SeedOption('-e', '--exclude', kind=list, choices=CHOICES, config='exclude_categories',
                   help='Exclude categories'),
    ),
)
