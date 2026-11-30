"""Languages of the human-facing text (tool titles, approval reviews). Model-facing text is always English."""

LANGUAGES = ('zh-Hans', 'zh-Hant', 'en')
DEFAULT_LANGUAGE = 'en'


def language(header):
    """The language for an Accept-Language style string: zh-Hans, zh-Hant or en, falling back to en."""
    choices = []
    for position, part in enumerate(str(header or '')[:512].split(',')):
        tag, _, rest = part.strip().partition(';')
        quality, rest = 1.0, rest.strip()
        if rest.startswith('q='):
            try:
                quality = float(rest[2:])
            except ValueError:
                quality = 0.0
        if tag.strip() and quality > 0:
            choices.append((-quality, position, tag.strip().lower()))
    for _, _, tag in sorted(choices):
        parts = tag.replace('_', '-').split('-')
        if parts[0] == 'zh':
            return 'zh-Hant' if any(p in ('hant', 'tw', 'hk', 'mo') for p in parts[1:]) else 'zh-Hans'
        if parts[0] == 'en':
            return 'en'
    return 'en'


def say(words, lang):
    """`words` is (zh-Hans, zh-Hant, en)."""
    return words[LANGUAGES.index(lang) if lang in LANGUAGES else 2]
