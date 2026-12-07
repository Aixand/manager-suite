"""Implemented native startup paths, independent of account readiness."""
import sys


def native_startup_support(provider):
    supported = provider in ('codex', 'opencode') and sys.platform in ('linux', 'darwin', 'win32')
    return dict(supported=supported, platform=sys.platform,
                transport='stdio' if provider == 'codex' and supported else 'private-http' if supported else None,
                scope='local' if supported else None,
                verification='not-verified-with-account',
                reason=None if supported else 'No implemented native conversation startup for this provider/platform')


def conversation_startup_support(provider):
    if provider not in ('claude', 'copilot', 'antigravity'):
        return native_startup_support(provider)
    supported = sys.platform in ('linux', 'darwin', 'win32')
    label = {'claude': 'Claude Agent SDK', 'copilot': 'Copilot SDK', 'antigravity': 'Antigravity ACP'}[provider]
    transport = 'acp-stdio' if provider == 'antigravity' else 'sdk'
    return dict(supported=supported, platform=sys.platform, transport=transport if supported else None,
                scope='local' if supported else None, verification='not-verified-with-account',
                reason=None if supported else label + ' startup is unavailable on this platform')


def claude_sdk_support():
    return sdk_support('claude')


def sdk_support(provider):
    from importlib import metadata
    from .provider_policy import compatibility, component

    try:
        version = metadata.version(component(provider, 'sdk')['package'])
    except metadata.PackageNotFoundError:
        version = None
    return compatibility(provider, version, kind='sdk')


def antigravity_acp_support(version):
    from .provider_policy import compatibility

    return compatibility('antigravity', version, backend='antigravity-acp')
