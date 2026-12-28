"""G29 Query-time synonym expansion (built-in engineering terms + owner Bilgi/Eşanlamlılar.md)."""

from __future__ import annotations

from pathlib import Path
import re

from .paths import validate_vault_root
from .search_text import STOP_WORDS, normalize_turkish, tokenize

SYNONYM_EXPANSION_WEIGHT = 0.5
MAX_EXPANSIONS_PER_TOKEN = 8
OWNER_SYNONYMS_REL_PATH = "Bilgi/Eşanlamlılar.md"
BUILTIN_SYNONYMS_PATH = Path(__file__).with_name("synonyms_builtin.txt")

_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_PLURAL_SUFFIX = re.compile(
    r"l[ae]r"                              # plural
    r"(?:[iu][mn](?:[iu]z)?|[iu]n?)?"     # possessive
    r"(?:[aeiu]|[dt][ae](?:n|ki)?|l[ae])?"  # case endings
)
_SYNONYM_CACHE: dict[tuple[str, int, int], dict[str, list[str]]] = {}


def _parse_group_tokens(raw_line: str) -> list[str]:
    """Extract normalized single search tokens from one ``|``-separated synonym line."""
    tokens: list[str] = []
    seen: set[str] = set()
    for part in raw_line.split("|"):
        cleaned = normalize_turkish(part).strip()
        if not cleaned:
            continue
        part_toks = [t for t in tokenize(cleaned) if t not in STOP_WORDS]
        if len(part_toks) == 1:
            tok = part_toks[0]
            if tok not in seen:
                seen.add(tok)
                tokens.append(tok)
    return tokens


def _parse_synonym_lines(raw_text: str) -> tuple[list[list[str]], list[list[str]]]:
    """Return ``(extend_groups, override_groups)`` parsed from text."""
    cleaned = _HTML_COMMENT_RE.sub("", raw_text or "")
    extends: list[list[str]] = []
    overrides: list[list[str]] = []
    for raw_ln in cleaned.splitlines():
        line = raw_ln.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        if line.startswith("---"):
            continue
        is_override = line.startswith("!")
        if is_override:
            line = line[1:].strip()
        if "|" not in line:
            continue
        grp = _parse_group_tokens(line)
        if len(grp) < 2:
            continue
        if is_override:
            overrides.append(grp)
        else:
            extends.append(grp)
    return extends, overrides


def load_synonyms(vault: str | Path | None = None) -> dict[str, list[str]]:
    """Load built-in synonym groups merged with optional owner ``Bilgi/Eşanlamlılar.md`` overrides.

    Built-in lines form direct synsets (without chaining unrelated built-in groups together).
    Owner lines either extend existing peer sets or, when prefixed with ``!``, override prior entries.
    """
    b_mtime = BUILTIN_SYNONYMS_PATH.stat().st_mtime_ns if BUILTIN_SYNONYMS_PATH.is_file() else 0
    vault_root: Path | None = None
    o_mtime = 0
    if vault is not None:
        vault_root = validate_vault_root(vault)
        owner_file = vault_root / OWNER_SYNONYMS_REL_PATH
        if owner_file.is_file():
            o_mtime = owner_file.stat().st_mtime_ns
    cache_key = (str(vault_root or ""), b_mtime, o_mtime)
    cached = _SYNONYM_CACHE.get(cache_key)
    if cached is not None:
        return cached

    direct_peers: dict[str, set[str]] = {}

    def _add_direct(grp: list[str]) -> None:
        gset = set(grp)
        for tok in grp:
            direct_peers.setdefault(tok, set()).update(gset - {tok})

    if BUILTIN_SYNONYMS_PATH.is_file():
        b_ext, _ = _parse_synonym_lines(BUILTIN_SYNONYMS_PATH.read_text(encoding="utf-8-sig"))
        for grp in b_ext:
            _add_direct(grp)

    if vault_root is not None:
        owner_file = vault_root / OWNER_SYNONYMS_REL_PATH
        if owner_file.is_file():
            raw_owner = owner_file.read_text(encoding="utf-8-sig", errors="replace")
            if raw_owner.startswith("---"):
                parts = raw_owner.split("---", 2)
                if len(parts) == 3:
                    raw_owner = parts[2]
            o_ext, o_over = _parse_synonym_lines(raw_owner)
            for grp in o_over:
                ov_set = set(grp)
                for tok in ov_set:
                    old_peers = direct_peers.pop(tok, set())
                    for peer in old_peers:
                        if peer in direct_peers:
                            direct_peers[peer].discard(tok)
                for tok in grp:
                    direct_peers[tok] = set(ov_set - {tok})
            for grp in o_ext:
                expanded_group = set(grp)
                for tok in grp:
                    expanded_group.update(direct_peers.get(tok, ()))
                _add_direct(sorted(expanded_group))

    syn_map: dict[str, list[str]] = {}
    for tok, peers in sorted(direct_peers.items()):
        cleaned_peers = sorted(p for p in peers if p != tok)
        if cleaned_peers:
            syn_map[tok] = cleaned_peers[:MAX_EXPANSIONS_PER_TOKEN]

    if len(_SYNONYM_CACHE) > 64:
        _SYNONYM_CACHE.clear()
    _SYNONYM_CACHE[cache_key] = syn_map
    return syn_map


def expand_query_tokens(
    tokens: list[str],
    *,
    vault: str | Path | None = None,
    weight: float = SYNONYM_EXPANSION_WEIGHT,
    synonyms_map: dict[str, list[str]] | None = None,
) -> tuple[list[tuple[str, float, bool]], dict[str, list[str]]]:
    """Expand normalized *tokens* at query time with ``weight`` and return ``(weighted_terms, expansions_used)``."""
    orig_tokens = list(dict.fromkeys(t for t in tokens if t))
    if not orig_tokens:
        return [], {}

    orig_set = set(orig_tokens)
    smap = synonyms_map if synonyms_map is not None else load_synonyms(vault)

    weighted: list[tuple[str, float, bool]] = [(tok, 1.0, True) for tok in orig_tokens]
    expansions_used: dict[str, list[str]] = {}
    added_expansions: set[str] = set()

    for tok in orig_tokens:
        peers = smap.get(tok) or []
        # Turkish -sız/-siz/-suz/-süz reverses the sense of the base word.
        if not peers and len(tok) >= 5 and not tok.endswith(("siz", "suz")):
            best_key = ""
            for key in smap:
                if len(key) < 3 or len(key) <= len(best_key) or not tok.startswith(key):
                    continue
                suffix = tok[len(key):]
                if (len(key) >= 4 and len(suffix) <= 5) or _PLURAL_SUFFIX.fullmatch(suffix):
                    best_key = key
            if best_key:
                peers = [p for p in smap[best_key] if p != tok]
        tok_added: list[str] = []
        for syn in peers:
            if syn in orig_set or syn in STOP_WORDS:
                continue
            tok_added.append(syn)
            if syn not in added_expansions:
                added_expansions.add(syn)
                weighted.append((syn, weight, False))
        if tok_added:
            expansions_used[tok] = tok_added

    return weighted, expansions_used
