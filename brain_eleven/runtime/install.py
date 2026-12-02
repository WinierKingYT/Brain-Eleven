"""Additive, reversible native client configuration; never changes hook trust."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import sys
from .storage import RuntimeConfig, identity, read_json, write_json, now, runtime_file_lock as file_lock

# PostToolUse (Skill tool only) and UserPromptExpansion hand an opened skill its "why" notes.
EVENTS = ('SessionStart', 'UserPromptSubmit', 'Stop', 'SessionEnd', 'SubagentStart', 'PostToolUse', 'UserPromptExpansion')
# Codex has no subagent lifecycle hook and no skill hooks.
CLIENT_EVENTS = {'claude': EVENTS, 'codex': ('SessionStart', 'UserPromptSubmit', 'Stop', 'SessionEnd')}


def hook_python():
    executable = Path(sys.executable).resolve()
    if os.name == 'nt':
        executable = executable.with_name('pythonw.exe')
        if not executable.is_file():
            raise ValueError('Windowless Python executable is required for Windows hooks')
    return str(executable)


def hook_command(vault, client, event):
    launcher = Path(__file__).with_name('launcher.py').resolve()
    args = [hook_python(), str(launcher), '--vault', str(Path(vault).resolve()), '--client', client, '--event', event]
    if os.name == 'nt':
        if client == 'codex':
            return windows_codex_command(args)
        # Claude's default hook shell on Windows is bash.
        return ' '.join("'" + part.replace("'", "'\"'\"'") + "'" for part in args)
    return shlex.join(args)


_SHELL_NEUTRAL = re.compile(r'^[A-Za-z0-9_:\\/.\-]+$')


def windows_codex_command(args):
    """A Codex hook command that runs under cmd.exe and PowerShell alike.

    The earlier ``& '...'`` form assumed PowerShell; measured on a real
    Windows machine it never reached the launcher (zero Codex deliveries,
    ``cmd /c`` fails with "& was unexpected"). Bare arguments are valid in
    both shells, so they are used whenever no argument needs quoting.
    """
    if all(_SHELL_NEUTRAL.match(part) for part in args):
        return ' '.join(args)
    # A space or metacharacter cannot be quoted for both shells at once.
    return '& ' + ' '.join("'" + part.replace("'", "''") + "'" for part in args)


SKILLS = ('beyin', 'beyin-doktor', 'beyin-guncelle', 'beyin-yakala')
SKILL_TEMPLATES = Path(__file__).resolve().parents[2] / 'templates' / 'claude' / 'skills'


def _sha(text):
    import hashlib
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def render_skill(name, vault):
    text = (SKILL_TEMPLATES / name / 'SKILL.md').read_text(encoding='utf-8')
    repo_root = Path(__file__).resolve().parents[2].as_posix()
    return (
        text.replace('{{PYTHON}}', Path(sys.executable).resolve().as_posix())
        .replace('{{VAULT_PATH}}', str(Path(vault).resolve()))
        .replace('{{REPO_PATH}}', repo_root)
    )


COMMANDS = ('remember', 'study')
COMMAND_TEMPLATES = SKILL_TEMPLATES.parent / 'commands'


def render_command(name, vault):
    """A slash command runs its line in a shell: forward slashes, shell-quoted."""
    import shlex
    text = (COMMAND_TEMPLATES / f'{name}.md').read_text(encoding='utf-8')
    return (text.replace('{{PYTHON}}', shlex.quote(Path(sys.executable).resolve().as_posix()))
            .replace('{{VAULT_PATH}}', shlex.quote(Path(vault).resolve().as_posix())))


def _legacy_command_hashes(root):
    """Hashes the old scripts/install-cross-project-memory.py recorded, so its files count as ours."""
    recorded = (read_json(root / '.brain-eleven-install.json', {}) or {}).get('files')
    return {Path(path).stem: value for path, value in recorded.items()} if isinstance(recorded, dict) else {}


def _write_owned(targets, previous):
    """Write each {name: (path, text)}; never overwrite a file someone else changed.

    ``previous`` maps a name to the hashes Brain-Eleven wrote before. A file
    that exists with any other content is left alone and reported.
    """
    written, skipped = {}, []
    for name, (path, text) in targets.items():
        if path.exists():
            current = _sha(path.read_text(encoding='utf-8'))
            if current not in previous.get(name, ()) and current != _sha(text):
                skipped.append(name)
                continue
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_text(text, encoding='utf-8')
        temporary.replace(path)
        written[name] = {'path': str(path), 'sha256': _sha(text)}
    return written, skipped


def install_skills(vault, home, previous):
    """Write the skills under ~/.claude/skills; ``previous`` maps a skill to the hash last written."""
    root = (Path(home) if home else Path.home()) / '.claude' / 'skills'
    return _write_owned({name: (root / name / 'SKILL.md', render_skill(name, vault)) for name in SKILLS},
                        {name: (value,) for name, value in previous.items()})


def install_commands(vault, home, previous):
    """Write /remember and /study under ~/.claude/commands, taking over the legacy installer's copies."""
    root = (Path(home) if home else Path.home()) / '.claude'
    legacy = _legacy_command_hashes(root)
    return _write_owned({name: (root / 'commands' / f'{name}.md', render_command(name, vault)) for name in COMMANDS},
                        {name: (previous.get(name), legacy.get(name)) for name in COMMANDS})


def uninstall_skills(recorded):
    """Remove only the skill files whose content is still what Brain-Eleven wrote."""
    removed = []
    for name, item in recorded.items():
        path = Path(item['path'])
        try:
            if path.is_file() and _sha(path.read_text(encoding='utf-8')) == item['sha256']:
                path.unlink()
                removed.append(name)
                try:
                    path.parent.rmdir()
                except OSError:
                    pass
        except OSError:
            continue
    return removed


def merge_hooks(document, additions, previous=None):
    value = deepcopy(document)
    hooks = value.setdefault('hooks', {})
    if not isinstance(hooks, dict):
        raise ValueError('Client hooks must be an object')
    for event in EVENTS:
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError('Client hook event must be a list')
        old = (previous or {}).get(event)
        if old:
            entries[:] = [entry for entry in entries if entry != old]
        addition = additions.get(event)
        if addition and addition not in entries:
            entries.append(deepcopy(addition))
        if not entries:
            hooks.pop(event, None)
    return value


def client_paths(home=None):
    home = Path(home) if home else Path.home()
    return {'claude': home / '.claude' / 'settings.json',
            'codex': (Path(os.environ['CODEX_HOME']) if home == Path.home() and os.environ.get('CODEX_HOME') else home / '.codex') / 'hooks.json'}


def owned_entries(item):
    """Keep every journaled command until all client replacements succeed."""
    history = list(item.get('owned_entries', []))
    if item.get('entries') and item['entries'] not in history:
        history.append(item['entries'])
    return history


def remove_owned(document, item):
    for entries in owned_entries(item):
        document = merge_hooks(document, {}, entries)
    return document


def suspend_legacy(document, home):
    """Only replace the exact historical global Brain-Eleven commands."""
    value = deepcopy(document)
    suspended = {}
    base = Path(home).as_posix()
    wsl = '/mnt/' + base[0].lower() + base[2:] if len(base) > 1 and base[1] == ':' else base
    for event, filename in [('SessionStart', 'brain-eleven-session-start'), ('SessionEnd', 'brain-eleven-remember-opt-in')]:
        command = f'bash {base}/.claude/hooks/{filename} || bash {wsl}/.claude/hooks/{filename}'
        entries = value.get('hooks', {}).get(event, [])
        kept = []
        for entry in entries:
            removed = [hook for hook in entry.get('hooks', []) if hook == {'type': 'command', 'command': command}]
            remaining = [hook for hook in entry.get('hooks', []) if hook not in removed]
            if removed:
                suspended.setdefault(event, []).append({**entry, 'hooks': removed})
            if remaining or not removed:
                kept.append({**entry, 'hooks': remaining} if removed else entry)
        if event in value.get('hooks', {}):
            value['hooks'][event] = kept
    return value, suspended


def install(vault, *, home=None, clients=('claude', 'codex')):
    from .migration import migrate
    from brain_eleven.projects.registry import ProjectRegistry
    from brain_eleven.state import StateService, StateStore
    cfg = RuntimeConfig(vault)
    missing = [name for name in ('fastapi', 'uvicorn', 'httpx', 'networkx') if importlib.util.find_spec(name) is None]
    if missing:
        raise ValueError('Install requirements.txt in this Python environment first: ' + ', '.join(missing))
    cfg.ensure_root()
    with file_lock(cfg.root / 'install'):
        manifest = read_json(cfg.root / 'installation.json', {'clients': {}})
        paths = client_paths(home)
        # Validate every destination before any client configuration is changed.
        plans = []
        for client in clients:
            path = paths[client]
            before = read_json(path, {})
            if not isinstance(before, dict):
                raise ValueError('Invalid client configuration')
            additions = {event: {'hooks': [{'type': 'command', 'command': hook_command(vault, client, event), 'timeout': 3}]} for event in CLIENT_EVENTS[client]}
            if client == 'claude':
                # Native exec form avoids Git Bash / PowerShell differences.
                for event, entry in additions.items():
                    entry['hooks'][0].update(command=hook_python(),
                        args=[str(Path(__file__).with_name('launcher.py').resolve()), '--vault', str(Path(vault).resolve()), '--client', client, '--event', event])
                additions['PostToolUse']['matcher'] = 'Skill'
            if client == 'codex':
                additions['UserPromptSubmit']['hooks'][0]['additionalContextLimit'] = 3500
            old = manifest['clients'].get(client, {})
            cleaned = remove_owned(before, old)
            cleaned, suspended = suspend_legacy(cleaned, path.parent.parent) if client == 'claude' else (cleaned, {})
            for event, entries in old.get('suspended_legacy', {}).items():
                for entry in entries:
                    if entry not in suspended.setdefault(event, []):
                        suspended[event].append(entry)
            plans.append((client, path, before, additions, merge_hooks(cleaned, additions), suspended))
        registry = ProjectRegistry(vault)
        project = registry.resolve(Path(vault).resolve())
        if project is None:
            project = registry.register(vault, proactive_capture=True)
        elif project['status'] != 'active':
            raise ValueError('Canary project is archived')
        else:
            registry.set_proactive_capture(project['project_id'], True)
        if StateStore(vault).project_revision(project['project_id']) is None:
            StateService(vault).init_project(project['project_id'], source={'type': 'user', 'reference': 'runtime-install'})
        migrate(vault)
        def update_runtime_config(config):
            config['project_ids'] = list(dict.fromkeys(config['project_ids'] + [project['project_id']]))
            if config['mode'] == 'OFF':
                # No quality gates: a fresh install goes straight to ACTIVE and
                # keeps every captured memory behind the owner's review.
                config['mode'] = 'ACTIVE'
                config['b1_human_approval'] = True

        config = cfg._mutate_current(update_runtime_config)
        for client, path, before, entries, after, suspended in plans:
            # Journal before each replace permits recovery from partial installs.
            prior = manifest['clients'].get(client, {})
            history = owned_entries(prior)
            if entries not in history:
                history.append(entries)
            manifest['clients'][client] = {'path': str(path), 'entries': entries, 'owned_entries': history,
                                           'suspended_legacy': suspended,
                                           'original': prior.get('original', before), 'installed_at': now()}
            write_json(cfg.root / 'installation.json', manifest)
            with file_lock(path):
                current = read_json(path, {})
                if current != before:
                    raise ValueError('Client settings changed during installation; retry')
                write_json(path, after)
            manifest['clients'][client]['owned_entries'] = [entries]
            write_json(cfg.root / 'installation.json', manifest)
        write_json(cfg.root / 'native-hooks-installed.json', {'clients': list(manifest['clients'])})
        from .companion import ensure_starters
        ensure_starters(vault)
        skills, skipped, commands, commands_skipped = {}, [], {}, []
        if 'claude' in clients:
            previous = {name: item.get('sha256') for name, item in manifest.get('skills', {}).items()}
            skills, skipped = install_skills(vault, home, previous)
            manifest['skills'] = {**manifest.get('skills', {}), **skills}
            previous = {name: item.get('sha256') for name, item in manifest.get('commands', {}).items()}
            commands, commands_skipped = install_commands(vault, home, previous)
            manifest['commands'] = {**manifest.get('commands', {}), **commands}
            write_json(cfg.root / 'installation.json', manifest)
        return {'status': 'INSTALLED', 'mode': config['mode'], 'clients': list(clients), 'project_id': project['project_id'],
                'hook_trust': 'CLIENT_REVIEW_REQUIRED', 'skills': sorted(skills), 'skills_skipped_modified': skipped,
                'commands': sorted(commands), 'commands_skipped_modified': commands_skipped}


def uninstall(vault):
    cfg = RuntimeConfig(vault)
    cfg.set_mode('OFF')
    from .launcher import request_service
    try:
        request_service(vault, '/api/runtime/stop', {})
    except (OSError, ValueError, KeyError):
        pass
    with file_lock(cfg.root / 'install'):
        manifest = read_json(cfg.root / 'installation.json', {'clients': {}})
        for item in manifest['clients'].values():
            path = Path(item['path'])
            with file_lock(path):
                current = read_json(path, {})
                restored = remove_owned(current, item)
                for event, entries in item.get('suspended_legacy', {}).items():
                    for entry in entries:
                        hooks = restored.setdefault('hooks', {}).setdefault(event, [])
                        if entry not in hooks:
                            hooks.append(entry)
                write_json(path, restored)
        uninstall_skills(manifest.get('skills', {}))
        uninstall_skills(manifest.get('commands', {}))
        write_json(cfg.root / 'installation.json', {'clients': {}, 'uninstalled_at': now()})
        (cfg.root / 'native-hooks-installed.json').unlink(missing_ok=True)
    return {'status': 'UNINSTALLED', 'canonical_data': 'PRESERVED'}


def _session_start_health(vault):
    observations = []
    path = Path(vault) / '.claude' / 'session-run-result.json'
    try:
        result = read_json(path, {})
    except (OSError, ValueError, TypeError):
        result = {}
    timestamp = result.get('timestamp') if isinstance(result, dict) else None
    exit_status = result.get('exit_status') if isinstance(result, dict) else None
    state = 'unknown'
    if type(exit_status) is int:
        state = 'ok' if exit_status == 0 else 'failed'
    if isinstance(timestamp, str) and timestamp:
        observations.append((timestamp, f'last SessionStart: {state} at {timestamp}', state == 'failed'))

    cfg = RuntimeConfig(vault)
    bootstrap_hash = identity('turn_', 'bootstrap')
    for receipt_path in (cfg.root / 'deliveries').glob('*.json'):
        try:
            receipt = read_json(receipt_path, {})
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(receipt, dict) or receipt.get('status') != 'EMITTED':
            continue
        event = receipt.get('event')
        if event != 'SessionStart' and not (event is None and receipt.get('turn_hash') == bootstrap_hash):
            continue
        observed_at = receipt.get('at')
        delivered = receipt.get('context_delivered')
        if not isinstance(observed_at, str) or not observed_at or not isinstance(delivered, bool):
            continue
        detail = 'context delivered' if delivered else 'context empty'
        observations.append((observed_at, f'last SessionStart: ok at {observed_at} (native; {detail})', False))

    if not observations:
        return 'last SessionStart: unknown', False

    def ordering(item):
        try:
            parsed = datetime.fromisoformat(item[0].replace('Z', '+00:00'))
            return parsed.timestamp()
        except (OverflowError, ValueError):
            return float('-inf')

    _timestamp, message, failed = max(observations, key=ordering)
    return message, failed


def _native_session_start_receipt(cfg):
    """Latest native SessionStart receipt: its stage and why it was not delivered."""
    latest = None
    for path in (cfg.root / 'deliveries').glob('*.json'):
        try:
            record = read_json(path, {})
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(record, dict) and record.get('event') == 'SessionStart' and isinstance(record.get('at'), str):
            if latest is None or record['at'] > latest['at']:
                latest = record
    if latest is None:
        return 'last native SessionStart: no receipt'
    reason = f" ({latest['reason']})" if latest.get('reason') else ''
    return f"last native SessionStart: {latest.get('stage', 'UNKNOWN')}{reason} at {latest['at']} via {latest.get('client')}"


def _last_transcript_signal(cfg):
    """Advisory transcript-drift signal from the last capture; {} when absent or malformed.

    It never affects readiness: a transcript that carries no conversation records
    is worth seeing (the client format may have drifted) but is not a failure.
    """
    try:
        stats = read_json(cfg.root / 'last-transcript-stats.json', {})
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(stats, dict):
        return {}
    seen, conversation, ignored = stats.get('records_seen'), stats.get('conversation_records'), stats.get('ignored_record_types')
    if not all(isinstance(value, int) and not isinstance(value, bool) for value in (seen, conversation)):
        return {}
    if not isinstance(ignored, dict) or not isinstance(stats.get('at'), str):
        return {}
    return {'at': stats['at'], 'records_seen': seen, 'conversation_records': conversation,
            'ignored_record_types': ignored, 'no_conversation_records': seen > 0 and conversation == 0}


def client_file_state(path):
    """Whether a native client can parse its hook file: OK, MISSING, BOM or INVALID_JSON.

    A UTF-8 BOM makes Codex reject hooks.json outright ("expected value at
    line 1 column 1") and silently run none of its hooks; our own reader
    tolerates it, so it has to be checked on the raw bytes.
    """
    path = Path(path)
    if not path.exists():
        return 'MISSING'
    try:
        raw = path.read_bytes()
    except OSError:
        return 'INVALID_JSON'
    if raw.startswith(b'\xef\xbb\xbf'):
        return 'BOM'
    try:
        json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return 'INVALID_JSON'
    return 'OK'


def codex_toml_hook_events(path):
    """Hook events defined in Codex config.toml (its [hooks.state] trust records excluded)."""
    try:
        import tomllib
        document = tomllib.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError, ImportError):
        return []
    hooks = document.get('hooks') if isinstance(document, dict) else None
    if not isinstance(hooks, dict):
        return []
    return sorted(str(key) for key in hooks if key != 'state')


TREND_DAYS = 7


def measurement_trend(paths, *, days=TREND_DAYS):
    """Counts from saved measurements of the last ``days`` days, oldest first (no memory text)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    trend = []
    for path in paths:
        try:
            item = read_json(path, {}) or {}
        except (OSError, ValueError):
            continue
        at = item.get('measured_at')
        if not isinstance(at, str) or at < since:
            continue
        capture = item.get('capture') or {}
        totals = capture.get('totals') or {}
        recall = item.get('recall_probe') or {}
        trend.append({'at': at, 'recall_score': recall.get('score'), 'capture_verdict': capture.get('verdict'),
                      'sessions': totals.get('sessions'), 'missing': totals.get('missing'),
                      'dead_letter': totals.get('dead_letter')})
    return sorted(trend, key=lambda t: t['at'])


def _pipeline_health(vault, cfg, home=None):
    """Cheap day-to-day pipeline view: file counts and last records only, no scans.

    Advisory: it never changes READY/ATTENTION, it lists what to do next.
    """
    from .worker import RETRYABLE_DEAD_LETTER_CODES
    health, suggestions = {}, []
    capture_root = Path(vault) / '.brain-eleven' / 'capture'
    queue = {name: len(list((capture_root / name).glob('cap_*.json')))
             for name in ('queued', 'processing', 'dead-letter')}
    dead_codes = {}
    for path in (capture_root / 'dead-letter').glob('cap_*.json'):
        try:
            code = str((read_json(path, {}) or {}).get('last_error_code'))
        except (OSError, ValueError, TypeError):
            code = 'UNREADABLE'
        dead_codes[code] = dead_codes.get(code, 0) + 1
    queue['dead_letter_by_code'] = dead_codes
    health['capture_queue'] = queue
    retryable = sum(n for code, n in dead_codes.items() if code in RETRYABLE_DEAD_LETTER_CODES)
    if retryable:
        suggestions.append(f'{retryable} dead-lettered capture(s) are retryable: python -m brain_eleven worker --retry-dead-letter')

    last_capture = {}
    for client in ('claude', 'codex'):
        record = read_json(cfg.root / f'last-capture-{client}.json', {}) or {}
        if isinstance(record, dict) and record.get('at'):
            last_capture[client] = {k: record.get(k) for k in ('at', 'event', 'outcome', 'error')}
            if record.get('outcome') in {'CWD_NOT_REGISTERED', 'CWD_MISSING', 'DEGRADED'}:
                suggestions.append(f"last {client} capture was {record.get('outcome')}"
                                   + (f" ({record.get('error')})" if record.get('error') else '')
                                   + (": that session's folder is not enrolled, which is normal for a project you do not"
                                      ' want captured; otherwise run python -m brain_eleven project add <folder>'
                                      if record.get('outcome') == 'CWD_NOT_REGISTERED' else ''))
    health['last_capture'] = last_capture

    from .yakala import last_attempt
    attempt = last_attempt(vault)
    if attempt:
        health['last_yakala'] = attempt
        if attempt['status'] == 'FAILED':
            suggestions.append(f"last Ctrl+Alt+B capture failed: {attempt.get('error')}")

    pending = expiring = 0
    soon = (datetime.now(timezone.utc) + timedelta(hours=48)).isoformat()
    for path in (cfg.root / 'review').glob('rev_*.json'):
        try:
            item = read_json(path, {}) or {}
            if item.get('status') == 'PENDING':
                pending += 1
                # Committed decisions are the candidates most worth keeping before they expire.
                if (item.get('candidate') or {}).get('commitment') == 'COMMITTED' and str(item.get('expires_at', '')) < soon:
                    expiring += 1
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    health['review_pending'] = pending
    from .triage import summary as triage_summary
    health['auto_triage'] = {k: v for k, v in triage_summary(vault).items() if k in ('since', 'total', 'by_rule')}
    health['review_expiring_committed'] = expiring
    if expiring:
        suggestions.append(f'{expiring} committed review candidate(s) expire within 48h; review or keep them (7 gün daha sakla)')
    if pending > 200:
        suggestions.append(f'{pending} review candidates pending; use Toplu temizlik on the review screen')

    measurements = sorted((cfg.root / 'measurements').glob('*.json'))
    if measurements:
        latest = read_json(measurements[-1], {}) or {}
        health['last_measurement'] = {'at': latest.get('measured_at'),
                                      'capture_verdict': (latest.get('capture') or {}).get('verdict')}
    else:
        health['last_measurement'] = None
        suggestions.append('no measurement yet: python -m brain_eleven measure')
    trend = measurement_trend(measurements)
    health['measurement_trend'] = trend
    scores = [t['recall_score'] for t in trend if isinstance(t['recall_score'], int)]
    if len(scores) >= 2 and scores[-1] < max(scores):
        suggestions.append(f'recall score dropped to {scores[-1]} (7-day best {max(scores)}): '
                           'python -m brain_eleven recall-probe shows which question')
    if len(trend) >= 2 and (trend[-1]['missing'] or 0) > (trend[0]['missing'] or 0):
        suggestions.append('capture misses grew over the last 7 days: python -m brain_eleven measure')
    for client, path in client_paths(home).items():
        state = client_file_state(path)
        if state in {'BOM', 'INVALID_JSON'}:
            suggestions.append(f'{client} hook file {path} is {state}: the client will not run any hook; '
                               'rerun python -m brain_eleven install to rewrite it')
    codex_hooks = client_paths(home).get('codex')
    toml_events = codex_toml_hook_events(codex_hooks.parent / 'config.toml') if codex_hooks else []
    if toml_events and client_file_state(codex_hooks) == 'OK':
        suggestions.append('codex loads hooks from both hooks.json and config.toml ('
                           + ', '.join(toml_events) + '); Codex warns about this and asks for a single representation.'
                           ' Brain-Eleven writes only hooks.json: the config.toml entry belongs to another tool')
    health['suggestions'] = suggestions
    return health


RETENTION_ADVICE_DAYS = 90


def transcript_retention(home=None):
    """Claude Code deletes transcripts after cleanupPeriodDays (30 by default); `why` needs them.

    Advisory only: never changes the owner's settings and never affects READY.
    """
    path = (Path(home) if home else Path.home()) / '.claude' / 'settings.json'
    value = read_json(path, {})
    days = value.get('cleanupPeriodDays', 30) if isinstance(value, dict) else 30
    days = days if isinstance(days, int) and not isinstance(days, bool) else 30
    result = {'claude_days': days, 'ok': days >= RETENTION_ADVICE_DAYS}
    if not result['ok']:
        result['advice'] = (f'Claude Code konuşma dökümlerini {days} gün sonra siliyor; bundan eski hafızaların '
                            f'kaynağı `why` ile gösterilemez. Uzatmak için ~/.claude/settings.json içine '
                            f'"cleanupPeriodDays": 365 ekle.')
    return result


def doctor(vault, *, home=None):
    cfg = RuntimeConfig(vault)
    checks = {'python': {'version': sys.version.split()[0], 'executable': sys.executable}}
    checks['dependencies'] = {name: importlib.util.find_spec(name) is not None for name in ('fastapi', 'uvicorn', 'httpx', 'networkx')}
    manifest = read_json(cfg.root / 'installation.json', {'clients': {}})
    checks['clients'] = {}
    for client, path in client_paths(home).items():
        entry = manifest['clients'].get(client)
        file_state = client_file_state(path)
        try:
            document = read_json(path, {})
        except (OSError, ValueError):
            document = {}
        if not isinstance(document, dict):
            document = {}
        installed = bool(entry) and all(item in document.get('hooks', {}).get(event, []) for event, item in entry['entries'].items())
        checks['clients'][client] = {'configured': installed and file_state == 'OK', 'file': file_state,
                                     'trust': 'VERIFY_IN_NATIVE_CLIENT'}
    checks['mode'] = cfg.load()['mode']
    from .launcher import request_service
    try:
        request_service(vault, '/api/runtime/status')
        checks['service'] = 'RUNNING'
    except (OSError, ValueError, KeyError):
        checks['service'] = 'STOPPED'
    try:
        last_hook = read_json(cfg.root / 'last-hook.json', {})
    except (OSError, ValueError, TypeError):
        last_hook = {}
    checks['last_hook'] = last_hook if isinstance(last_hook, dict) else {}
    checks['last_session_start'], session_failed = _session_start_health(vault)
    checks['last_native_session_start'] = _native_session_start_receipt(cfg)
    stale = read_json(cfg.root / 'staleness.json', {}) or {}
    checks['stale_memories'] = (f"{len(stale.get('stale_candidates', []))} stale_candidate at {stale.get('scanned_at')}"
                                if stale.get('scanned_at') else 'not scanned yet (open the review screen)')
    checks['last_transcript'] = _last_transcript_signal(cfg)
    checks.update(_pipeline_health(vault, cfg, home))
    native_hook_failed = checks['last_hook'].get('status') == 'DEGRADED'
    checks['status'] = 'READY' if (
        all(checks['dependencies'].values())
        and all(x['configured'] for x in checks['clients'].values())
        and not session_failed and not native_hook_failed
    ) else 'ATTENTION'
    checks['transcript_retention'] = transcript_retention(home)
    return checks
