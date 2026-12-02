"""Local runtime CLI. Canonical changes require explicit commands or opt-in."""
import argparse
import json
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m brain_eleven')
    parser.add_argument('--vault', default=str(Path(__file__).resolve().parents[1]))
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('install', 'uninstall', 'doctor', 'serve', 'status'):
        sub.add_parser(name)
    worker = sub.add_parser('worker')
    worker_mode = worker.add_mutually_exclusive_group(required=True)
    worker_mode.add_argument('--once', action='store_true')
    worker_mode.add_argument('--retry-dead-letter', nargs='*', metavar='ERROR_CODE',
                             help='requeue dead-lettered captures (default: fixed transcript-read codes)')
    context = sub.add_parser('context')
    context.add_argument('request')
    context.add_argument('--project-root', default='.')
    context.add_argument('--project', default=None)
    context.add_argument('--limit', type=int, default=6)
    context.add_argument('--max-chars', type=int, default=3500)
    init_vault_cmd = sub.add_parser('init-vault', help='initialize a v2 Obsidian vault directory layout and SQLite index')
    init_vault_cmd.add_argument('path', nargs='?', default=None)
    sync_cmd = sub.add_parser('sync', help='synchronize v2 vault Markdown notes into SQLite index')
    sync_cmd.add_argument('--force', action='store_true')
    review = sub.add_parser('review')
    review.add_argument('--no-open', action='store_true')
    rollout = sub.add_parser('rollout')
    rollout.add_argument('mode', choices=['OFF', 'SHADOW', 'CANARY', 'ACTIVE'])
    approval = sub.add_parser('approval')
    approval.add_argument('state', choices=['OFF', 'ON'])
    shadow_accept = sub.add_parser('shadow-accept')
    shadow_accept.add_argument('state', choices=['OFF', 'ON'])
    shadow_recall = sub.add_parser('shadow-recall', help='deliver V1 per-prompt memory while staying in SHADOW (owner opt-in)')
    shadow_recall.add_argument('state', choices=['OFF', 'ON'])
    migration = sub.add_parser('migration')
    migration.add_argument('action', choices=['upgrade', 'rollback'])
    recall = sub.add_parser('recall-probe', help="automated owner recall test against bootstrap or prompt-time context")
    recall.add_argument('--project-root', default=None)
    recall.add_argument('--questions', default=None,
                        help='local questions file (same format); default: the owner five in evals/recall_probe')
    recall.add_argument('--mode', choices=['bootstrap', 'prompt'], default='bootstrap',
                        help='context path to measure (default: bootstrap)')
    explain = sub.add_parser('bootstrap-explain', help='why each active memory is or is not in the SessionStart context')
    explain.add_argument('--project-root', default=None)
    measure = sub.add_parser('measure', help='real-use measurement snapshot (capture, review noise, staleness, bootstrap)')
    measure.add_argument('--since', help='ISO time; default: last native install')
    backfill = sub.add_parser('backfill', help='re-run the current extractor on recent transcripts; review queue only')
    backfill.add_argument('--days', type=int, default=14)
    backfill.add_argument('--apply', action='store_true', help='add to the review queue (default: count only)')
    backfill.add_argument('--reoffer-expired', action='store_true',
                          help='offer candidates whose 7 days ran out without a decision again')
    triage = sub.add_parser('triage', help='apply the automatic noise filter to pending review candidates')
    triage.add_argument('--apply', action='store_true', help='reject matches with a note (default: count only)')
    sub.add_parser('digest', help="the day's most valuable review candidates")
    recap_cmd = sub.add_parser('recap', help='recent sessions and new memories, without a model call')
    recap_cmd.add_argument('--days', type=int, help='last N local days including today (default 7)')
    recap_cmd.add_argument('--since', help='YYYY-MM-DD (local day) or a timestamp with Z/offset')
    recap_cmd.add_argument('--until', help='YYYY-MM-DD (whole local day) or a timestamp with Z/offset')
    recap_cmd.add_argument('--project', help='project label or id')
    recap_cmd.add_argument('--limit', type=int, default=50)
    recap_cmd.add_argument('--json', action='store_true', help='print counts and text as JSON')
    applier = sub.add_parser('apply-suggestions', help="apply the model's review verdicts (ACCEPT writes, REJECT hides)")
    applier.add_argument('--apply', action='store_true', help='write accepts (default: count only)')
    decide_cmd = sub.add_parser('decide', help="apply the owner's spoken decisions on digest items (ids from `digest`)")
    decide_cmd.add_argument('--accept', nargs='*', default=[], metavar='REVIEW_ID')
    decide_cmd.add_argument('--reject', nargs='*', default=[], metavar='REVIEW_ID')
    decide_cmd.add_argument('--topic', default=None, help='topic name for the memories these accepts write')
    topic_cmd = sub.add_parser('topic', help='name the topic of memories; with no name, list topics and records without one')
    topic_cmd.add_argument('name', nargs='?', help="topic name ('' clears)")
    topic_cmd.add_argument('memory_ids', nargs='*')
    topic_cmd.add_argument('--project-root', default=None, help='for the listing; default: current folder')
    auto = sub.add_parser('queue-triage', help='pre-evaluate the review queue: rules reject noise, a local model decides the rest')
    auto.add_argument('state', nargs='?', choices=['OFF', 'ON'], help='turn the service schedule on/off (default: run once)')
    auto.add_argument('--no-model', action='store_true', help='rules only')
    auto.add_argument('--limit', type=int, help='at most this many model calls')
    auto.add_argument('--apply', action='store_true', help='also apply the verdicts (ACCEPT writes, REJECT hides)')
    auto.add_argument('--accept-model', action='store_true', help='for this run, write VERIFIED candidates even if auto_accept_verified is off')
    auto.add_argument('--accept-verified', choices=['OFF', 'ON'], help='turn automatic writing of VERIFIED candidates on/off')
    audit = sub.add_parser('memory-audit', help='weekly memory audit: retire guarded exact duplicates, suggest the rest')
    audit.add_argument('state', nargs='?', choices=['OFF', 'ON'], help='turn the weekly service run on/off (default: run once, dry)')
    audit.add_argument('--apply', action='store_true', help='retire guarded exact duplicates (default: report only)')
    audit.add_argument('--no-model', action='store_true', help='skip the local-model duplicate/conflict check')
    probation = sub.add_parser('probation', help='re-check memories written without a person (rules retire, model flags)')
    probation.add_argument('state', nargs='?', choices=['OFF', 'ON'], help='turn the service run on/off (default: run once, dry)')
    probation.add_argument('--apply', action='store_true', help='retire rule hits and record verdicts (default: report only)')
    project_cmd = sub.add_parser('project', help='enroll a project folder for memory capture')
    project_cmd.add_argument('action', choices=['add'])
    project_cmd.add_argument('root')
    project_cmd.add_argument('--label')
    study = sub.add_parser('study', help='study a project folder or GitHub repo for decisions/lessons (used by /study)')
    study.add_argument('action', choices=['status', 'write', 'mark'])
    study.add_argument('target', help='enrolled project folder or https://github.com/<owner>/<repo>')
    study.add_argument('--items', help='write: JSON file with the owner-approved items')
    study.add_argument('--commit', help='write/mark: the commit the study read')
    study.add_argument('--no-sync', action='store_true', help='status: do not fetch an external repo')
    cross = sub.add_parser('cross-project', help="prompts also get other projects' relevant decisions/lessons as references")
    cross.add_argument('state', choices=['OFF', 'ON'])
    cross.add_argument('--private', nargs='*', metavar='PROJECT', help='project labels or ids never shared with other projects')
    receipt_cmd = sub.add_parser('receipt', help='record a work outcome for this project (agent-written, immutable)')
    receipt_cmd.add_argument('summary', help='what was finished, one or two sentences')
    receipt_cmd.add_argument('--next', dest='next_step', help='the next step, if any')
    receipt_cmd.add_argument('--source', action='append', default=[], help='relative path, URL, commit id or #PR (repeatable)')
    receipt_cmd.add_argument('--project-root', default=None, help='default: current folder')
    receipt_cmd.add_argument('--client', default='manual', choices=['claude', 'codex', 'manual'])
    yakala_cmd = sub.add_parser('yakala', help='inbox: capture a link, file or text; list, mark done, install the hotkey')
    yakala_cmd.add_argument('action', choices=['ekle', 'pano', 'liste', 'bitti', 'kur'])
    yakala_cmd.add_argument('value', nargs='?', help='ekle: URL, file path or text; bitti: inbox item file name')
    yakala_cmd.add_argument('--not', dest='note', help='bitti: the knowledge note the item became')
    yakala_cmd.add_argument('--hepsi', action='store_true', help='liste: include processed items')
    why_cmd = sub.add_parser('why', help='where a memory came from: its source role, approval and the original text if still available')
    why_cmd.add_argument('memory_id')
    sub.add_parser('notes', help='rewrite the readable memory notes under Companion/Hafıza now')
    profile_cmd = sub.add_parser('profile', help='how much context hooks inject: normal, economical (session start only, short), manual (none) or map (topic notes instead of records at session start)')
    profile_cmd.add_argument('profile', nargs='?', choices=['normal', 'economical', 'manual', 'map'], help='omit to show the current profile')
    milestone_cmd = sub.add_parser('close-milestone', help="mark this project's current milestone completed; the session-start state line stops showing it")
    milestone_cmd.add_argument('--project-root', default=None, help='default: current folder')
    karne_cmd = sub.add_parser('karne', help="print the models' report card (approved 'Model karnesi' lessons) for tools that build their own prompts")
    karne_cmd.add_argument('--project-root', default=None, help='default: current folder; need not be enrolled')
    retire_cmd = sub.add_parser('retire', help='retire memories by id (status resolved; nothing is deleted)')
    retire_cmd.add_argument('memory_ids', nargs='+')
    retire_cmd.add_argument('--note', default='Sahip: yanlış veya gereksiz kayıt.')
    args = parser.parse_args(argv)
    try:
        if args.command in {'install', 'uninstall', 'doctor'}:
            from .runtime import install
            result = getattr(install, args.command)(args.vault)
        elif args.command in {'serve', 'status'}:
            from .runtime.service import serve, runtime_status
            result = serve(args.vault) if args.command == 'serve' else runtime_status(args.vault)
        elif args.command == 'worker':
            from .runtime.worker import Worker, RETRYABLE_DEAD_LETTER_CODES
            if args.retry_dead_letter is not None:
                from .runtime.capture_queue import CaptureQueue
                codes = args.retry_dead_letter or sorted(RETRYABLE_DEAD_LETTER_CODES)
                result = {'requeued': CaptureQueue(args.vault).requeue_dead_letters(codes), 'error_codes': codes}
            else:
                result = Worker(args.vault).once()
        elif args.command == 'init-vault':
            from .vault import init_vault
            target_vault = args.vault if args.path is None else args.path
            result = init_vault(target_vault)
        elif args.command == 'sync':
            from .vault import is_v2_vault, sync_vault
            if not is_v2_vault(args.vault):
                raise ValueError('Not a v2 vault; pass --vault <v2_vault> or run init-vault first')
            result = sync_vault(args.vault, force=args.force)
        elif args.command == 'context':
            from .vault import build_query_context, is_v2_vault
            if is_v2_vault(args.vault):
                result = build_query_context(
                    args.vault,
                    args.request,
                    project=args.project,
                    limit=args.limit,
                    max_chars=args.max_chars,
                )
            else:
                from .runtime.context import compile_context
                result = compile_context(args.vault, args.project_root, args.request)
        elif args.command == 'rollout':
            from .runtime.storage import RuntimeConfig
            result = RuntimeConfig(args.vault).set_mode(args.mode)
        elif args.command == 'approval':
            from .runtime.storage import RuntimeConfig
            result = RuntimeConfig(args.vault).set_human_approval(args.state == 'ON')
        elif args.command == 'shadow-accept':
            from .runtime.storage import RuntimeConfig
            result = RuntimeConfig(args.vault).set_shadow_accept(args.state == 'ON')
        elif args.command == 'shadow-recall':
            from .runtime.storage import RuntimeConfig
            result = RuntimeConfig(args.vault).set_shadow_recall(args.state == 'ON')
        elif args.command == 'migration':
            from .runtime.migration import migrate, rollback
            result = migrate(args.vault) if args.action == 'upgrade' else rollback(args.vault)
        elif args.command == 'recall-probe':
            from .runtime.recall_probe import probe
            result = probe(args.vault, args.project_root, questions_path=args.questions, mode=args.mode)
        elif args.command == 'bootstrap-explain':
            from .runtime.context import explain_bootstrap
            result = explain_bootstrap(args.vault, args.project_root or args.vault)
        elif args.command == 'measure':
            from .runtime.measure import measure as run_measure
            result = run_measure(args.vault, since=args.since)
        elif args.command == 'backfill':
            from .runtime.backfill import backfill as run_backfill
            result = run_backfill(args.vault, days=args.days, apply=args.apply,
                                  reoffer_expired=args.reoffer_expired)
        elif args.command == 'triage':
            from .runtime.triage import triage_existing
            result = triage_existing(args.vault, apply=args.apply)
        elif args.command == 'apply-suggestions':
            from .runtime.value import apply_suggestions
            result = apply_suggestions(args.vault, apply=args.apply)
        elif args.command == 'decide':
            from .runtime.value import decide
            result = decide(args.vault, accept=args.accept, reject=args.reject, topic=args.topic)
        elif args.command == 'queue-triage':
            if args.accept_verified:
                from .runtime.storage import RuntimeConfig
                result = RuntimeConfig(args.vault).set_auto_accept_verified(args.accept_verified == 'ON')
            elif args.state:
                from .runtime.storage import RuntimeConfig
                result = RuntimeConfig(args.vault).set_queue_triage(args.state == 'ON')
            else:
                from .runtime.queue_triage import triage
                from .runtime.value import apply_suggestions
                from .runtime.storage import RuntimeConfig
                accept = args.accept_model or bool(RuntimeConfig(args.vault).load().get('auto_accept_verified'))
                result = {'triage': triage(args.vault, use_model=not args.no_model, limit=args.limit,
                                          accept_verified=accept)}
                if args.apply:
                    result['applied'] = apply_suggestions(args.vault, apply=True)
        elif args.command == 'memory-audit':
            if args.state:
                from .runtime.storage import RuntimeConfig
                result = RuntimeConfig(args.vault).set_memory_audit(args.state == 'ON')
            else:
                from .runtime.memory_audit import audit
                result = audit(args.vault, apply=args.apply, use_model=not args.no_model)
        elif args.command == 'probation':
            if args.state:
                from .runtime.storage import RuntimeConfig
                result = RuntimeConfig(args.vault).set_probation_review(args.state == 'ON')
            else:
                from .runtime.probation import review as probation_review
                result = probation_review(args.vault, apply=args.apply)
        elif args.command == 'project':
            from .runtime.storage import RuntimeConfig
            result = RuntimeConfig(args.vault).enroll_project(args.root, label=args.label)
        elif args.command == 'study':
            from .runtime import study as study_module
            if args.action == 'status':
                result = study_module.status(args.vault, args.target, sync=not args.no_sync)
            elif args.action == 'mark':
                result = study_module.mark(args.vault, args.target, commit=args.commit)
            else:
                if not args.items:
                    raise ValueError('study write needs --items <file>')
                items = json.loads(Path(args.items).read_text(encoding='utf-8-sig'))
                result = study_module.write(args.vault, args.target, items, commit=args.commit)
        elif args.command == 'receipt':
            import os
            from .runtime.receipts import submit
            result = submit(args.vault, args.project_root or os.getcwd(), args.summary, next_step=args.next_step,
                            sources=args.source, client=args.client)
        elif args.command == 'yakala':
            from .runtime import yakala
            if args.action == 'ekle':
                result = yakala.add(args.vault, args.value or '')
            elif args.action == 'pano':
                result = yakala.clipboard(args.vault)
            elif args.action == 'liste':
                result = yakala.items(args.vault, status=None if args.hepsi else yakala.PENDING)
                attempt = yakala.last_attempt(args.vault)
                if attempt:
                    result['son_deneme'] = attempt
            elif args.action == 'bitti':
                result = yakala.done(args.vault, args.value or '', args.note)
            else:
                result = yakala.install_shortcut(args.vault)
        elif args.command == 'why':
            from .runtime.why import why
            result = why(args.vault, args.memory_id)
        elif args.command == 'topic':
            from .runtime import memory_notes
            if args.memory_ids:
                result = memory_notes.set_topic(args.vault, args.memory_ids, args.name)
            else:
                import os
                from .projects.registry import ProjectRegistry
                project = ProjectRegistry(args.vault).resolve_containing(args.project_root or os.getcwd())
                if not project:
                    raise ValueError('Project folder is not enrolled (project add)')
                result = memory_notes.topics(args.vault, project['project_id'])
        elif args.command == 'notes':
            from .runtime.memory_notes import refresh
            result = refresh(args.vault, force=True)
        elif args.command == 'karne':
            import os
            from .runtime.context import model_cards
            from .runtime.worker import allowed
            project = allowed(args.vault, args.project_root or os.getcwd())
            result = {'text': model_cards(args.vault, project['project_id'] if project else None).rstrip()}
        elif args.command == 'profile':
            from .runtime.storage import RuntimeConfig
            config = RuntimeConfig(args.vault)
            if args.profile:
                config.set_context_profile(args.profile)
            result = {'context_profile': config.load()['context_profile']}
        elif args.command == 'cross-project':
            from .runtime.storage import RuntimeConfig
            private = None
            if args.private is not None:
                from .projects.registry import ProjectRegistry
                known = {p['project_id']: p for p in ProjectRegistry(args.vault).list_projects()}
                by_label = {str(p.get('project_label') or ''): pid for pid, p in known.items()}
                private = []
                for name in args.private:
                    if name not in known and name not in by_label:
                        raise ValueError(f'Unknown project: {name}')
                    private.append(name if name in known else by_label[name])
            result = RuntimeConfig(args.vault).set_cross_project_recall(args.state == 'ON', private=private)
        elif args.command == 'close-milestone':
            import os
            from .projects.registry import ProjectRegistry
            from .state import StateService
            project = ProjectRegistry(args.vault).resolve(args.project_root or os.getcwd())
            if not project:
                raise ValueError('Project folder is not enrolled (project add)')
            service = StateService(args.vault)
            state = service.store.get_project(project['project_id']) or {}
            milestone = (state.get('current') or {}).get('milestone')
            if not milestone or milestone['status'] in {'COMPLETED', 'CANCELLED'}:
                raise ValueError('No open milestone')
            # PLANNED and BLOCKED cannot go straight to COMPLETED in the state machine.
            target = 'COMPLETED' if milestone['status'] == 'ACTIVE' else 'CANCELLED'
            service.transition_milestone(project['project_id'], milestone_id=milestone['id'], target_status=target,
                                         expected_revision=state['revision'],
                                         source={'type': 'user', 'reference': 'close-milestone'})
            result = {'status': target, 'title': milestone['title']}
        elif args.command == 'retire':
            from .runtime.staleness import retire
            result = {'retired': [], 'failed': {}}
            for memory_id in args.memory_ids:
                try:
                    retire(args.vault, memory_id, args.note, resolved_by='owner')
                    result['retired'].append(memory_id)
                except ValueError as exc:
                    result['failed'][memory_id] = str(exc)[:120]
        elif args.command == 'recap':
            from .runtime.recap import recap
            result = recap(args.vault, days=args.days, since=args.since, until=args.until,
                           project=args.project, limit=args.limit)
            if not args.json:
                print(result['text'], end='')
                return 0
        elif args.command == 'digest':
            from .runtime.value import digest
            result = digest(args.vault)
        elif args.command == 'review':
            from .runtime.launcher import ensure_service
            from .runtime.storage import RuntimeConfig, read_json
            if not ensure_service(args.vault, wait=True):
                raise ValueError('Local service unavailable; check doctor and rollout mode')
            service = read_json(RuntimeConfig(args.vault).root / 'service.json')
            url = 'http://127.0.0.1:' + str(service['port']) + '/review#token=' + service['token']
            if not args.no_open:
                import webbrowser
                webbrowser.open(url)
            result = {'url': url}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == 'doctor' and result.get('status') != 'READY':
            return 1
        if args.command in {'retire', 'study', 'decide'} and result.get('failed'):
            return 1
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({'status': 'FAILED', 'error': str(exc)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
