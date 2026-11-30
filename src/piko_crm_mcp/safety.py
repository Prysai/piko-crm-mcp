"""The safety floor shared by auto-watch and CRM capture. Pure functions, no state.

`unsafe(text)` is true when text holds something that must never be stored, quoted or sent by an
unattended agent: a payment card number (Luhn-valid, 13-19 digits), an 18-character national ID
number, or a 4-12 character code right after a code / password word. Phone numbers written with a
leading `+` are not mistaken for cards.
"""
import re
import unicodedata

_RUN = re.compile(r'\+?\d(?:[ \-]?\d)*')
_ID_NUMBER = re.compile(r'(?<![0-9])[0-9]{17}[0-9Xx](?![0-9A-Za-z])')
_CODE = re.compile(r'(?:验证码|驗證碼|校验码|校驗碼|动态码|動態碼|密码|密碼|口令|'
                   r'\b(?:password|passcode|otp|pin|verification code|security code|one-time code)\b)'
                   r'.{0,12}?(?<![A-Za-z0-9])[A-Za-z0-9]{4,12}(?![A-Za-z0-9])', re.I | re.S)
# Asking the other side for secrets is never something an auto-reply may do.
_ASKS_SECRET = re.compile(r'(?:验证码|驗證碼|密码|密碼|银行卡|銀行卡|卡号|卡號|cvv|cvc|'
                          r'\b(?:password|passcode|one-time code|verification code|security code|card number|pin code)\b)',
                          re.I)


def fold(text):
    """NFKC, every whitespace run → one space, trimmed. Lengths are counted in code points after folding."""
    return ' '.join(unicodedata.normalize('NFKC', str(text or '')).split())


def digits(text):
    return ''.join(c for c in str(text or '') if '0' <= c <= '9')


def _luhn(number):
    total = 0
    for position, char in enumerate(reversed(number)):
        n = ord(char) - 48
        if position % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def has_card_number(text):
    """A Luhn-valid number of 13-19 digits, in any span of whole digit groups (joined by single spaces or hyphens).
    A span at the very start of a run beginning with '+' is a phone number and is not tested."""
    text = unicodedata.normalize('NFKC', str(text or ''))
    for match in _RUN.finditer(text):
        run = match.group(0)
        plus = run.startswith('+')
        groups = re.split(r'[ \-]', run.lstrip('+'))
        for start in range(len(groups)):
            number = ''
            for end in range(start, len(groups)):
                number += groups[end]
                if len(number) > 19:
                    break
                if len(number) >= 13 and not (plus and start == 0) and _luhn(number):
                    return True
    return False


def unsafe(text):
    text = unicodedata.normalize('NFKC', str(text or ''))
    return has_card_number(text) or bool(_ID_NUMBER.search(text)) or bool(_CODE.search(text))


def asks_for_secret(text):
    """True when an outgoing reply mentions passwords, codes or card details at all. Auto-watch never sends those."""
    return bool(_ASKS_SECRET.search(unicodedata.normalize('NFKC', str(text or ''))))
