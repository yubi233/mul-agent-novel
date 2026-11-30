"""Remove credentials, not whole audit fields, before serializing a public replay."""
from __future__ import annotations

import re
from urllib.parse import quote, quote_plus

REDACTED = '[REDACTED]'
CREDENTIAL_KEY = re.compile(
    r'(?:[a-z0-9]+)?(?:apikey|accesskey|secretkey|clientsecret|authorization|password|passwd|'
    r'accesstoken|refreshtoken|idtoken|authtoken|githubtoken|ghtoken|bearertoken|sessiontoken|'
    r'privatekey|cookie|credentials?)$'
)
# These patterns cover credentials embedded in the recorded model text, URL query,
# shell snippets, and JSON strings (including JSON quoted inside another message).
INLINE = re.compile(
    r"(?i)(?P<label>\b(?:[a-z][\w-]*[_-])?(?:api[_-]?key|access[_-]?key|secret[_-]?key|"
    r"client[_-]?secret|access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|"
    r"github[_-]?token|gh[_-]?token|authorization|password|passwd|token)\b(?:\\?[\"'])?[ \t]*[:=][ \t]*)"
    r"(?P<value>\\?\"[^\"\n]*\\?\"|'[^'\n]*'|(?:Bearer[ \t]+|Basic[ \t]+)?(?:\[REDACTED\]|[^\s&,;\"'<>\]}]+))"
)
BEARER = re.compile(r'(?i)\b(Bearer|Basic)([ \t]+)([A-Za-z0-9_./+~=-]{12,})\b')
PROVIDER = re.compile(
    r'(?<![\w-])(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{18,}|'
    r'gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|'
    r'AIza[A-Za-z0-9_-]{35}|(?:AKIA|ASIA)[A-Z0-9]{16}|xox[baprs]-[\w-]{12,}|'
    r'eyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{8,})(?![\w-])'
)
USERINFO = re.compile(r'(\b[a-zA-Z][\w+.-]*://)([^\s/@<>"\']+)@')
PRIVATE_KEY = re.compile(r'-----BEGIN ([A-Z ]*PRIVATE KEY)-----[\s\S]*?-----END \1-----')
SUSPECT = re.compile(
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----|(?i:\b(?:aws_secret_access_key|x-api-key|'
    r'proxy-authorization|authorization)\b(?:\\?["\'])?[ \t]*[:=][ \t]*(?:\\?["\'])?'
    r'(?!\[REDACTED\])[^\s"\',;<>\]}]{12,})'
)


def credential_key(key):
    normalized = re.sub(r'[^a-z0-9]', '', key.lower())
    return normalized in ('key', 'token', 'secret', 'auth') or bool(CREDENTIAL_KEY.fullmatch(normalized))


class CredentialFilter:
    def __init__(self, literals=()):
        # Optional private list of known values; nothing reads workbench credentials.
        variants = {variant for value in literals if value for variant in
                    (value, quote(value, safe=''), quote_plus(value, safe=''))}
        self.literals = re.compile('|'.join(map(re.escape, sorted(variants, key=lambda v: (-len(v), v))))) if variants else None
        self.redactions = 0

    def _sub(self, pattern, replacement, value):
        value, count = pattern.subn(replacement, value)
        self.redactions += count
        return value

    def text(self, value):
        if self.literals:
            value = self._sub(self.literals, REDACTED, value)
        value = self._sub(PRIVATE_KEY, REDACTED, value)
        value = self._sub(USERINFO, lambda m: m[1] + REDACTED + '@', value)
        value = self._sub(BEARER, lambda m: m[1] + m[2] + REDACTED, value)
        value = self._sub(PROVIDER, REDACTED, value)

        def inline(match):
            original = match['value']
            bare = original.strip('\\\"\'')
            if bare in ('', REDACTED, 'null', 'None', 'true', 'false') or bare.startswith(('$', '<')):
                return match[0]
            if original.startswith('\\"') and original.endswith('\\"'):
                return match['label'] + '\\"' + REDACTED + '\\"'
            if original[0] in '\"\'' and original[-1] == original[0]:
                return match['label'] + original[0] + REDACTED + original[-1]
            return match['label'] + REDACTED

        updated = INLINE.sub(inline, value)
        if updated != value:
            self.redactions += 1
        return updated

    def clean(self, value):
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if credential_key(key):
                    self.redactions += 1
                    continue
                safe_key = self.text(key)
                if safe_key in result:
                    raise ValueError('Credential filtering produced a duplicate JSON key.')
                result[safe_key] = self.clean(item)
            return result
        if isinstance(value, list):
            return [self.clean(item) for item in value]
        return self.text(value) if isinstance(value, str) else value

    def verify(self, value, filename):
        def walk(item):
            if isinstance(item, dict):
                return any(credential_key(key) or walk(key) or walk(val) for key, val in item.items())
            if isinstance(item, list):
                return any(map(walk, item))
            if not isinstance(item, str):
                return False
            return bool(PROVIDER.search(item) or BEARER.search(item) or SUSPECT.search(item) or
                        (self.literals and self.literals.search(item)))

        if walk(value):
            raise ValueError(f'Possible credential in {filename}; review the source privately before publication.')
