"""Brain-Eleven v2 Obsidian-first Markdown vault and SQLite index.

Names are loaded on first use (PEP 562): a hook process imports only the modules its event needs,
instead of every submodule (doctor, compile, embeddings HTTP, mining...) on each prompt.
"""

from __future__ import annotations

from importlib import import_module
import sys
from types import ModuleType
from typing import TYPE_CHECKING, Any

_EXPORTS: dict[str, str] = {
    "companion_compact": "compact",
    "compile_apply": "compilations",
    "compile_candidates": "compilations",
    "compile_prepare": "compilations",
    "build_context_pack": "context_pack",
    "doctor": "doctor",
    "DEFAULT_EMBED_DIMS": "embeddings",
    "DEFAULT_EMBED_MODEL": "embeddings",
    "DEFAULT_EMBED_URL": "embeddings",
    "EMBED_KEEP_ALIVE": "embeddings",
    "EMBED_WARM_CONNECT_TIMEOUT_S": "embeddings",
    "EMBED_WARM_TIMEOUT_S": "embeddings",
    "HOOK_VECTOR_MIN_SIM": "embeddings",
    "RRF_K": "embeddings",
    "EmbedError": "embeddings",
    "chunk_note_for_embedding": "embeddings",
    "disable_embeddings": "embeddings",
    "enable_embeddings": "embeddings",
    "get_embed_stats": "embeddings",
    "get_embed_status": "embeddings",
    "load_embed_config": "embeddings",
    "rrf_fuse": "embeddings",
    "save_embed_config": "embeddings",
    "set_embed_fn_override": "embeddings",
    "sync_embeddings": "embeddings",
    "validate_embed_url": "embeddings",
    "warm_embeddings": "embeddings",
    "extract_links": "frontmatter",
    "extract_title": "frontmatter",
    "extract_wikilinks": "frontmatter",
    "parse_note": "frontmatter",
    "render_note": "frontmatter",
    "resolve_trace_id": "frontmatter",
    "validate_trace_id": "frontmatter",
    "MAX_PROMPT_CHARS": "hooks",
    "MAX_SESSION_START_CHARS": "hooks",
    "MAX_SKILL_CHARS": "hooks",
    "MAX_SUBAGENT_CHARS": "hooks",
    "dispatch_hook": "hooks",
    "get_model_cards_text": "hooks",
    "resolve_project_label": "hooks",
    "deleted_notes": "history",
    "note_delete": "history",
    "note_history": "history",
    "note_restore": "history",
    "note_version_read": "history",
    "HOOK_SYNC_INTERVAL_S": "index",
    "build_match_excerpt": "index",
    "build_query_context": "index",
    "find_similar_notes": "index",
    "get_note_links": "index",
    "last_full_sync_path": "index",
    "read_last_full_sync": "index",
    "search_notes": "index",
    "should_run_hook_sync": "index",
    "sync_vault": "index",
    "sync_vault_if_needed": "index",
    "ensure_project_companion_files": "init_vault",
    "init_vault": "init_vault",
    "enqueue_mining_job": "mining",
    "find_stale_mined_notes": "mining",
    "mine_apply": "mining",
    "mine_prepare": "mining",
    "mine_report": "mining",
    "parse_transcript_jsonl": "mining",
    "VAULT_DIRS": "paths",
    "default_vault_config_path": "paths",
    "get_default_vault": "paths",
    "is_v2_vault": "paths",
    "resolve_vault_note": "paths",
    "set_default_vault": "paths",
    "state_dir_for_vault": "paths",
    "generate_all_project_maps": "project_map",
    "generate_project_map": "project_map",
    "ask_question": "questions",
    "list_questions": "questions",
    "parse_questions_markdown": "questions",
    "log_daily_activity": "records",
    "stale_notes": "records",
    "vault_recap": "records",
    "vault_yakala": "records",
    "write_learning": "records",
    "write_receipt": "records",
    "STOP_WORDS": "search_text",
    "meaningful_tokens": "search_text",
    "normalize_turkish": "search_text",
    "token_matches": "search_text",
    "tokenize": "search_text",
    "agents_block": "standards",
    "standard_essence": "standards",
    "standard_init": "standards",
    "standard_list": "standards",
    "standard_load": "standards",
    "standard_record": "standards",
    "standard_rules": "standards",
    "SYNONYM_EXPANSION_WEIGHT": "synonyms",
    "expand_query_tokens": "synonyms",
    "load_synonyms": "synonyms",
    "canonicalize_tags": "tags",
    "fix_vault_tags": "tags",
    "list_tags": "tags",
    "load_tag_dictionary": "tags",
    "TaskRevisionConflictError": "tasks",
    "list_tasks": "tasks",
    "task_create": "tasks",
    "task_update": "tasks",
    "NoteConflictError": "writer",
    "NoteExistsError": "writer",
    "NoteNotFoundError": "writer",
    "VaultLockTimeout": "writer",
    "VaultSafetyError": "writer",
    "note_create": "writer",
    "note_edit": "writer",
    "note_lock": "writer",
    "note_read": "writer",
    "recover_intents": "writer",
}

__all__ = [
    "DEFAULT_EMBED_DIMS",
    "DEFAULT_EMBED_MODEL",
    "DEFAULT_EMBED_URL",
    "EMBED_KEEP_ALIVE",
    "EMBED_WARM_CONNECT_TIMEOUT_S",
    "EMBED_WARM_TIMEOUT_S",
    "EmbedError",
    "HOOK_SYNC_INTERVAL_S",
    "HOOK_VECTOR_MIN_SIM",
    "MAX_PROMPT_CHARS",
    "MAX_SESSION_START_CHARS",
    "MAX_SKILL_CHARS",
    "MAX_SUBAGENT_CHARS",
    "NoteConflictError",
    "NoteExistsError",
    "NoteNotFoundError",
    "RRF_K",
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
    "chunk_note_for_embedding",
    "companion_compact",
    "compile_apply",
    "compile_candidates",
    "compile_prepare",
    "default_vault_config_path",
    "disable_embeddings",
    "dispatch_hook",
    "doctor",
    "enable_embeddings",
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
    "get_embed_stats",
    "get_embed_status",
    "get_model_cards_text",
    "get_note_links",
    "init_vault",
    "is_v2_vault",
    "last_full_sync_path",
    "list_questions",
    "list_tags",
    "list_tasks",
    "load_embed_config",
    "load_synonyms",
    "load_tag_dictionary",
    "log_daily_activity",
    "meaningful_tokens",
    "mine_apply",
    "mine_prepare",
    "mine_report",
    "normalize_turkish",
    "note_create",
    "note_delete",
    "note_edit",
    "note_history",
    "note_lock",
    "note_read",
    "note_restore",
    "note_version_read",
    "parse_note",
    "parse_questions_markdown",
    "parse_transcript_jsonl",
    "read_last_full_sync",
    "recover_intents",
    "render_note",
    "resolve_project_label",
    "resolve_trace_id",
    "resolve_vault_note",
    "rrf_fuse",
    "save_embed_config",
    "search_notes",
    "set_default_vault",
    "set_embed_fn_override",
    "should_run_hook_sync",
    "standard_essence",
    "standard_init",
    "standard_list",
    "standard_load",
    "standard_rules",
    "agents_block",
    "standard_record",
    "state_dir_for_vault",
    "sync_embeddings",
    "sync_vault",
    "sync_vault_if_needed",
    "task_create",
    "task_update",
    "token_matches",
    "tokenize",
    "validate_embed_url",
    "validate_trace_id",
    "warm_embeddings",
    "vault_recap",
    "vault_yakala",
    "stale_notes",
    "write_learning",
    "write_receipt",
]


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f".{module_name}", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS))


# `doctor` and `init_vault` are both submodules and exported functions. Loading the submodule would
# otherwise replace the package attribute with the module; the old eager package always exposed the
# function, so keep that.
_SHADOWED = frozenset(name for name, module in _EXPORTS.items() if name == module)


class _Package(ModuleType):
    def __setattr__(self, name: str, value: Any) -> None:
        if name in _SHADOWED and isinstance(value, ModuleType):
            return
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _Package


if TYPE_CHECKING:  # static analysers and IDEs see the eager imports

    from .compact import companion_compact
    from .compilations import compile_apply, compile_candidates, compile_prepare
    from .context_pack import build_context_pack
    from .doctor import doctor
    from .embeddings import (
        DEFAULT_EMBED_DIMS,
        DEFAULT_EMBED_MODEL,
        DEFAULT_EMBED_URL,
        EMBED_KEEP_ALIVE,
        EMBED_WARM_CONNECT_TIMEOUT_S,
        EMBED_WARM_TIMEOUT_S,
        HOOK_VECTOR_MIN_SIM,
        RRF_K,
        EmbedError,
        chunk_note_for_embedding,
        disable_embeddings,
        enable_embeddings,
        get_embed_stats,
        get_embed_status,
        load_embed_config,
        rrf_fuse,
        save_embed_config,
        set_embed_fn_override,
        sync_embeddings,
        validate_embed_url,
        warm_embeddings,
    )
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
    from .index import (
        HOOK_SYNC_INTERVAL_S,
        build_match_excerpt,
        build_query_context,
        find_similar_notes,
        get_note_links,
        last_full_sync_path,
        read_last_full_sync,
        search_notes,
        should_run_hook_sync,
        sync_vault,
        sync_vault_if_needed,
    )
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
    from .records import log_daily_activity, stale_notes, vault_recap, vault_yakala, write_learning, write_receipt
    from .search_text import STOP_WORDS, meaningful_tokens, normalize_turkish, token_matches, tokenize
    from .standards import (
        agents_block,
        standard_essence,
        standard_init,
        standard_list,
        standard_load,
        standard_record,
        standard_rules,
    )
    from .synonyms import SYNONYM_EXPANSION_WEIGHT, expand_query_tokens, load_synonyms
    from .tags import canonicalize_tags, fix_vault_tags, list_tags, load_tag_dictionary
    from .tasks import TaskRevisionConflictError, list_tasks, task_create, task_update
    from .history import deleted_notes, note_delete, note_history, note_restore, note_version_read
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
