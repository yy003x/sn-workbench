import re


SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN(?: [A-Z0-9]+)* PRIVATE KEY-----.*?"
            r"-----END(?: [A-Z0-9]+)* PRIVATE KEY-----",
            re.DOTALL,
        ),
        "<redacted-private-key>",
    ),
    (
        re.compile(
            r"(?im)\b(authorization|cookie)\b(?!\s*[:=]\s*<redacted>)(\s*[:=]\s*)[^\r\n]+"
        ),
        r"\1\2<redacted>",
    ),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"), "Bearer <redacted>"),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|access[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|"
            r"client[_-]?secret|password|passwd|private[_-]?key|signature|webhook|open[_-]?id|"
            r"chat[_-]?id)\b(?![\"']?\s*[:=]\s*[\"']?<redacted>)([\"']?\s*[:=]\s*)"
            r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
        ),
        r"\1\2<redacted>",
    ),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "<redacted-openai-key>"),
    (re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "<redacted-github-token>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<redacted-aws-access-key>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"), "<redacted-jwt>"),
    (
        re.compile(r"(?i)https://[^\s]+/(?:webhook|hook)/[^\s]+"),
        "<redacted-webhook-url>",
    ),
    (
        re.compile(r"(?i)([?&](?:api[_-]?key|token|secret|signature|auth)=)[^&#\s]+"),
        r"\1<redacted>",
    ),
)


def redact_text(value: object) -> tuple[str, int]:
    """Preserve task text verbatim except deterministic credential redaction."""
    text = "" if value is None else str(value)
    count = 0
    for pattern, replacement in SECRET_PATTERNS:
        text, hits = pattern.subn(replacement, text)
        count += hits
    return text, count
