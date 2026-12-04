"""Brain-Eleven v2 Obsidian-first Markdown vault and SQLite index."""

from .compact import companion_compact
from .compilations import compile_apply, compile_candidates, compile_prepare
from .context_pack import build_context_pack
from .doctor import doctor
from .frontmatter import (
    extract_links,
    extract_title,
    extract_wikilinks,
    parse_note,
    render_note,
    resolve_trace_id,
    validate_trace_id,
)
from .hooks import (
    MAX_PROMPT_CHARS,
    MAX_SESSION_START_CHARS,
    MAX_SKILL_CHARS,
    MAX_SUBAGENT_CHARS,
    dispatch_hook,
    get_model_cards_text,
    resolve_project_label,
)
from .index import build_match_excerpt, build_query_context, find_similar_notes, get_note_links, search_notes, sync_vault
from .init_vault import ensure_project_companion_files, init_vault
from .mining import (
    enqueue_mining_job,
    find_stale_mined_notes,
    mine_apply,
    mine_prepare,
    mine_report,
    parse_transcript_jsonl,
)
from .paths import (
    VAULT_DIRS,
    default_vault_config_path,
    get_default_vault,
    is_v2_vault,
    resolve_vault_note,
    set_default_vault,
    state_dir_for_vault,
)
from .project_map import generate_all_project_maps, generate_project_map
from .questions import ask_question, list_questions, parse_questions_markdown
from .records import log_daily_activity, vault_recap, vault_yakala, write_learning, write_receipt
from .search_text import STOP_WORDS, meaningful_tokens, normalize_turkish, token_matches, tokenize
from .standards import standard_init, standard_list, standard_record
from .synonyms import SYNONYM_EXPANSION_WEIGHT, expand_query_tokens, load_synonyms
from .tags import canonicalize_tags, fix_vault_tags, list_tags, load_tag_dictionary
from .tasks import TaskRevisionConflictError, list_tasks, task_create, task_update
from .writer import (
    NoteConflictError,
    NoteExistsError,
    NoteNotFoundError,
    VaultLockTimeout,
    VaultSafetyError,
    note_create,
    note_edit,
    note_lock,
    note_read,
    recover_intents,
)

__all__ = [
    "MAX_PROMPT_CHARS",
    "MAX_SESSION_START_CHARS",
    "MAX_SKILL_CHARS",
    "MAX_SUBAGENT_CHARS",
    "NoteConflictError",
    "NoteExistsError",
    "NoteNotFoundError",
    "STOP_WORDS",
    "SYNONYM_EXPANSION_WEIGHT",
    "TaskRevisionConflictError",
    "VAULT_DIRS",
    "VaultLockTimeout",
    "VaultSafetyError",
    "ask_question",
    "build_context_pack",
    "build_match_excerpt",
    "build_query_context",
    "canonicalize_tags",
    "companion_compact",
    "compile_apply",
    "compile_candidates",
    "compile_prepare",
    "default_vault_config_path",
    "dispatch_hook",
    "doctor",
    "enqueue_mining_job",
    "ensure_project_companion_files",
    "expand_query_tokens",
    "extract_links",
    "extract_title",
    "extract_wikilinks",
    "find_similar_notes",
    "find_stale_mined_notes",
    "fix_vault_tags",
    "generate_all_project_maps",
    "generate_project_map",
    "get_default_vault",
    "get_model_cards_text",
    "get_note_links",
    "init_vault",
    "is_v2_vault",
    "list_questions",
    "list_tags",
    "list_tasks",
    "load_synonyms",
    "load_tag_dictionary",
    "log_daily_activity",
    "meaningful_tokens",
    "mine_apply",
    "mine_prepare",
    "mine_report",
    "normalize_turkish",
    "note_create",
    "note_edit",
    "note_lock",
    "note_read",
    "parse_note",
    "parse_questions_markdown",
    "parse_transcript_jsonl",
    "recover_intents",
    "render_note",
    "resolve_project_label",
    "resolve_trace_id",
    "resolve_vault_note",
    "search_notes",
    "set_default_vault",
    "standard_init",
    "standard_list",
    "standard_record",
    "state_dir_for_vault",
    "sync_vault",
    "task_create",
    "task_update",
    "token_matches",
    "tokenize",
    "validate_trace_id",
    "vault_recap",
    "vault_yakala",
    "write_learning",
    "write_receipt",
]
