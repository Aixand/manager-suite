"""Choose a native conversation followed by its execution profile."""
from pathlib import Path
from agent_manager.errors import Error


def continue_session(manager, args=(), *, session=None, profile=None, picker=None, model=None, **options):
    from agent_manager.profiles.sessions import check_reference, find, require_retained_resume, execution_profiles, listing, validate_execution_home, continue_session as launch
    require_retained_resume(manager)
    from agent_manager.providers.installation.software import require_enabled
    require_enabled(manager)
    can_open = (manager.provider == 'codex' and not args and model is None
                and not (options.get('labels') or options.get('metadata'))
                and any(row.get('runtime') == 'codex-live' for row in manager.state()['runs'].values()))
    if session is not None and profile is not None:
        if can_open:
            from agent_manager.runtime.native.codex_live import attach, find_live
            saved = find(manager, session)
            record = find_live(manager, saved, profile)
            if record is not None:
                return attach(manager, saved, record)
        return launch(manager, session, profile=profile, args=args, model=model, **options)
    if picker is None:
        from agent_manager.interfaces.cli.tui import pick, require_terminal
        require_terminal()
        picker = pick
    if session is None:
        rows = listing(manager, cwd=Path.cwd(), discovered_only=manager.provider == 'codex')
        if not rows:
            from agent_manager.interfaces.cli.native_sessions import native_session
            return native_session(manager, args, picker=picker, profile=profile, model=model, **options)
        from agent_manager.runtime.continuation.registry import for_manager
        columns, choices = for_manager(manager).picker(manager, rows)
        selected = picker("Choose a native session", columns, choices, manager.provider)
        if selected is None: return 0
        saved = rows[selected]
        session = saved['ref']
    else:
        saved = find(manager, session)
    if args: raise Error('Continue uses captured session settings; forwarded overrides are not supported')
    if can_open:
        from agent_manager.runtime.native.codex_live import attach, find_live
        record = find_live(manager, saved, profile)
        if record is not None:
            choice = picker('Conversation is running', ['Action', 'Details'],
                            [('Open live session', 'Connect using the original profile')], manager.provider)
            return 0 if choice is None else attach(manager, saved, record)
    if profile is None:
        from agent_manager.interfaces.cli.profile_picker import pick_profile, verify
        profiles = execution_profiles(manager, saved)
        if not profiles:
            validate_execution_home(manager, saved, None)
            raise Error("Connect an execution profile before continuing a session")
        choice = pick_profile(manager, profiles, picker=picker, title='Choose an execution profile',
            detail='Use the selected native login', model=model)
        if choice is None: return 0
        profile = choice.target
        options['validate'] = lambda: verify(manager, choice)
    check_reference(manager, saved)
    return launch(manager, session, profile=profile, args=args, model=model, **options)
