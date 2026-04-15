"""Minimal anti-detection patches applied via Playwright init scripts.

These hide the most common automation fingerprints that Workday (and similar
platforms) check for.  This is NOT a full stealth solution — it handles the
low-hanging fruit so basic navigation works.
"""
from __future__ import annotations

from playwright.sync_api import BrowserContext

REALISTIC_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

_STEALTH_JS = """
// Hide the webdriver flag
Object.defineProperty(navigator, 'webdriver', {
    get: () => false,
});

// Fake a realistic plugin array (length > 0 signals a real browser)
Object.defineProperty(navigator, 'plugins', {
    get: () => {
        const arr = [1, 2, 3, 4, 5];
        arr.item = i => arr[i];
        arr.namedItem = () => null;
        arr.refresh = () => {};
        return arr;
    },
});

// Realistic languages
Object.defineProperty(navigator, 'languages', {
    get: () => ['en-US', 'en'],
});

// Chrome runtime stub
if (!window.chrome) window.chrome = {};
if (!window.chrome.runtime) window.chrome.runtime = {};

// Permissions API patch
if (navigator.permissions) {
    const _origQuery = navigator.permissions.query.bind(navigator.permissions);
    navigator.permissions.query = (params) =>
        params.name === 'notifications'
            ? Promise.resolve({ state: Notification.permission })
            : _origQuery(params);
}
"""


def apply_stealth(context: BrowserContext) -> None:
    """Inject anti-detection patches into every page opened in *context*."""
    context.add_init_script(_STEALTH_JS)
