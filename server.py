#!/usr/bin/env python3
"""
server.py - Entry point del PGE Language Server.

Avvio:
    python server.py                          # usa snapshot se disponibile
    python server.py --src /path/to/granular/src  # importa moduli Python reali

Architettura:
    SchemaBridge  ->  tre provider  ->  server pygls  ->  VSCode

Il server e' stateless rispetto ai documenti: ogni richiesta riceve
il testo completo del documento (LSP full sync mode) e lo processa
da zero. Unica eccezione: la diagnostica, che sul didChange e'
debounced e mantiene una piccola cache per-uri (testo -> risultato)
per evitare ricalcoli su testo identico (vedi sezione DIAGNOSTICA).
"""

import argparse
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Dict, Optional, Tuple

from pygls.server import LanguageServer
from lsprotocol.types import (
    TEXT_DOCUMENT_COMPLETION,
    TEXT_DOCUMENT_HOVER,
    TEXT_DOCUMENT_DID_CHANGE,
    TEXT_DOCUMENT_DID_CLOSE,
    TEXT_DOCUMENT_DID_OPEN,
    TEXT_DOCUMENT_DID_SAVE,
    TEXT_DOCUMENT_CODE_ACTION,
    TEXT_DOCUMENT_DEFINITION,
    TEXT_DOCUMENT_DOCUMENT_LINK,
    TEXT_DOCUMENT_SEMANTIC_TOKENS_FULL,
    SemanticTokens,
    SemanticTokensLegend,
    SemanticTokensParams,
    CodeAction,
    DocumentLink,
    DocumentLinkOptions,
    DocumentLinkParams,
    DefinitionParams,
    Location,
    LocationLink,
    CodeActionKind,
    CodeActionOptions,
    CodeActionParams,
    CompletionList,
    CompletionOptions,
    CompletionParams,
    DidChangeTextDocumentParams,
    DidCloseTextDocumentParams,
    DidOpenTextDocumentParams,
    DidSaveTextDocumentParams,
    HoverParams,
    OptionalVersionedTextDocumentIdentifier,
    Position,
    PublishDiagnosticsParams,
    Range,
    TextDocumentEdit,
    TextDocumentSyncKind,
    TextEdit,
    WorkspaceEdit,
)

# Aggiungiamo la directory del server al path per permettere
# import di granular_ls dall'interno del package vscode-client.
_HERE = Path(__file__).parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from granular_ls.schema_bridge import SchemaBridge
from granular_ls.yaml_analyzer import YamlAnalyzer, is_pge_file
from granular_ls.providers.completion_provider import (
    CompletionProvider,
    DEFAULT_END_TIME,
)
from granular_ls.providers.hover_provider import HoverProvider
from granular_ls.providers.diagnostic_provider import DiagnosticProvider
from granular_ls.envelope_snippets import build_envelope_n_points, draw_bounds
from granular_ls.envelope_guards import canonical_interp
from granular_ls.envelope_shapes import VALID_INTERP_TYPES, is_bp_group
from granular_ls.loop_unit import LOOP_UNIT_SCOPE
from granular_ls.stream_files import resolve_import_path, value_span

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('pge-ls')

# =============================================================================
# INIZIALIZZAZIONE SERVER
# =============================================================================

server = LanguageServer(
    name='pge-ls',
    version='0.1.0',
)

# I provider vengono inizializzati dopo il parsing degli argomenti.
# Usiamo Optional per permettere l'inizializzazione lazy.
_completion_provider: Optional[CompletionProvider] = None
_hover_provider: Optional[HoverProvider] = None
_diagnostic_provider: Optional[DiagnosticProvider] = None
_src_path: Optional[str] = None


def _init_providers(bridge: SchemaBridge) -> None:
    """Inizializza i provider con il bridge fornito."""
    global _completion_provider, _hover_provider, _diagnostic_provider
    refs_dir = None
    if _src_path:
        candidate = (Path(_src_path) / '..' / 'refs').resolve()
        if candidate.is_dir():
            refs_dir = candidate
    _completion_provider = CompletionProvider(bridge, refs_dir=refs_dir)
    _hover_provider = HoverProvider(bridge, refs_dir=str(refs_dir) if refs_dir else '')
    _diagnostic_provider = DiagnosticProvider(bridge, refs_dir=str(refs_dir) if refs_dir else '')
    logger.info(
        f"Provider inizializzati con "
        f"{len(bridge.get_all_parameters())} parametri."
    )


# =============================================================================
# HELPER: testo documento
# =============================================================================

def _get_document_text(server: LanguageServer, uri: str) -> str:
    """
    Recupera il testo corrente di un documento dalla workspace di pygls.
    Ritorna stringa vuota se il documento non e' nel workspace.
    """
    try:
        doc = server.workspace.get_text_document(uri)
        return doc.source or ''
    except Exception:
        return ''


def _document_path(uri: str) -> Optional[str]:
    """Il path su disco di un documento `file://`, o None.

    Serve alle voci `file:` del master (PGE #290), il cui path e' relativo
    alla cartella del master: diagnostica e go-to-file lo risolvono da qui.
    """
    try:
        from pygls.uris import to_fs_path
        return to_fs_path(uri)
    except Exception:
        return None


def _file_import_target(uri: str, line: str):
    """`(inizio, fine, Path)` del file importato da una riga `file:`, o None.

    None anche quando il file non esiste: il link e il go-to-file portano
    solo dove c'e' qualcosa da aprire, e il file che manca lo dice la
    diagnostica.
    """
    span = value_span(line)
    if span is None:
        return None
    master = _document_path(uri)
    if not master:
        return None
    target = resolve_import_path(master, span[2])
    if not target.is_file():
        return None
    return span[0], span[1], target.resolve()


# =============================================================================
# SEMANTIC TOKENS
# =============================================================================

# Token types:
#   0 = 'pge-normalized'  — chiavi pointer in modalita' normalized (verde teal)
#   1 = 'pge-block-key'   — chiavi blocco strutturali: pointer, pitch, grain, deviation_probability, voices
_SEMANTIC_LEGEND = SemanticTokensLegend(
    token_types=['pge-normalized', 'pge-block-key'],
    token_modifiers=[],
)
_TOKEN_NORMALIZED = 0
_TOKEN_BLOCK_KEY  = 1

# Parametri pointer soggetti a colorazione normalized: le posizioni nel
# sample che `loop_unit` interpreta (registry condiviso con hover e diagnostica).
_POINTER_UNIT_PARAMS = frozenset(LOOP_UNIT_SCOPE)

# Chiavi blocco strutturali sempre colorate
_BLOCK_KEYS = {'pointer', 'pitch', 'grain', 'deviation_probability', 'voices'}


def _compute_semantic_tokens(document_text: str) -> list:
    """
    Scansiona il documento e ritorna i dati semantic tokens delta-encoded.

    Formato LSP: [deltaLine, deltaStartChar, length, tokenType, tokenModifiers]
    Tutti i valori relativi al token precedente.

    Tipi emessi:
      _TOKEN_BLOCK_KEY  (1) — chiavi blocco (pointer, pitch, grain, deviation_probability, voices)
                              a 4 spazi di indent, sempre colorate.
      _TOKEN_NORMALIZED (0) — chiavi pointer (start, loop_start, loop_end, loop_dur)
                              solo quando l'unita' effettiva e' 'normalized'.
    """
    if not document_text:
        return []

    import re as _re
    from granular_ls.providers.hover_provider import _get_effective_unit_mode

    lines = document_text.split('\n')
    # lista di (line, start_char, length, token_type)
    tokens = []

    # Trova i confini di ogni stream
    stream_starts = [
        i for i, line in enumerate(lines)
        if (line.strip().startswith('- ') or line.strip() == '-')
        and (len(line) - len(line.lstrip())) == 2
    ]
    stream_ranges = [
        (s, stream_starts[i + 1] if i + 1 < len(stream_starts) else len(lines))
        for i, s in enumerate(stream_starts)
    ]

    for stream_start, stream_end in stream_ranges:
        for i in range(stream_start, stream_end):
            raw = lines[i]
            stripped = raw.strip()
            leading = len(raw) - len(raw.lstrip())

            # --- Token tipo 1: chiavi blocco a 4 spazi ---
            if leading == 4:
                m = _re.match(r'^([a-zA-Z_][a-zA-Z0-9_]*)\s*:', stripped)
                if m and m.group(1) in _BLOCK_KEYS:
                    tokens.append((i, leading, len(m.group(1)), _TOKEN_BLOCK_KEY))
                    continue

            # --- Token tipo 0: chiavi pointer normalized a 6 spazi ---
            if leading == 6:
                m = _re.match(r'^([a-zA-Z_][a-zA-Z0-9_]*)\s*:', stripped)
                if not m:
                    continue
                key = m.group(1)
                if key not in _POINTER_UNIT_PARAMS:
                    continue
                # Verifica che siamo dentro un blocco pointer: di questo stream
                # Cerca la prima riga con indent < 6 scorrendo verso l'alto.
                pointer_block = False
                for k in range(i - 1, stream_start - 1, -1):
                    r = lines[k]
                    if not r.strip():
                        continue
                    r_leading = len(r) - len(r.lstrip())
                    if r_leading < 6:
                        if r_leading == 4 and r.strip().startswith('pointer:'):
                            pointer_block = True
                        break
                if not pointer_block:
                    continue
                mode, _ = _get_effective_unit_mode(document_text, i)
                if mode == 'normalized':
                    tokens.append((i, leading, len(key), _TOKEN_NORMALIZED))

    if not tokens:
        return []

    # Delta-encode (ordine: line asc, col asc)
    data = []
    prev_line = 0
    prev_col = 0
    for (line_n, col, length, tok_type) in sorted(tokens, key=lambda t: (t[0], t[1])):
        delta_line = line_n - prev_line
        delta_col = col - prev_col if delta_line == 0 else col
        data.extend([delta_line, delta_col, length, tok_type, 0])
        prev_line = line_n
        prev_col = col
    return data


# =============================================================================
# FEATURE HANDLERS
# =============================================================================

@server.feature(
    TEXT_DOCUMENT_COMPLETION,
    CompletionOptions(trigger_characters=[' ', '\n', ':', '-']),
)
def handle_completion(params: CompletionParams) -> CompletionList:
    """
    Chiamato quando VSCode chiede completamenti.

    Flusso:
    1. Verifica che il file sia un PGE file
    2. Recupera il testo del documento
    3. Costruisce il YamlContext dalla posizione del cursore
    4. Chiede i completamenti al provider
    5. Ritorna CompletionList a VSCode
    """
    uri = params.text_document.uri

    if not is_pge_file(uri):
        return CompletionList(is_incomplete=False, items=[])

    if _completion_provider is None:
        return CompletionList(is_incomplete=False, items=[])

    text = _get_document_text(server, uri)
    line = params.position.line
    character = params.position.character

    context = YamlAnalyzer.get_context(text, line, character)
    logger.info(
        f"COMPLETION: line={line} char={character} "
        f"type={context.context_type!r} "
        f"key={context.current_key!r} "
        f"parent={context.parent_path} "
        f"in_stream={context.in_stream_element}"
    )
    items = _completion_provider.get_completions(context, text)
    logger.info(f"COMPLETION: n={len(items)}")
    return CompletionList(is_incomplete=False, items=items)


@server.feature(TEXT_DOCUMENT_HOVER)
def handle_hover(params: HoverParams) -> Optional[object]:
    """
    Chiamato quando il cursore si ferma su una parola.

    Per hover, vogliamo la parola COMPLETA sotto il cursore, non solo
    il prefisso fino al carattere. Usiamo get_word_at_cursor per questo.
    """
    uri = params.text_document.uri

    if not is_pge_file(uri):
        return None

    if _hover_provider is None:
        return None

    text = _get_document_text(server, uri)
    line = params.position.line
    character = params.position.character

    # Ottieni la parola completa sotto il cursore
    full_word = YamlAnalyzer.get_word_at_cursor(text, line, character)
    logger.info(f"HOVER: line={line} char={character} full_word={full_word!r}")

    if not full_word:
        return None

    # Ottieni il contesto base per parent_path e in_stream_element
    context = YamlAnalyzer.get_context(text, line, character)
    logger.info(f"HOVER: context_type={context.context_type!r} current_text={context.current_text!r} parent_path={context.parent_path} in_stream={context.in_stream_element}")

    # Per hover forziamo sempre context_type='key' con la parola intera.
    # Non importa dove il cursore e' posizionato sulla riga: se c'e' una
    # parola sotto il cursore, proviamo a trovare la sua documentazione.
    from granular_ls.yaml_analyzer import YamlContext
    hover_context = YamlContext(
        context_type='key',
        current_text=full_word,
        parent_path=context.parent_path,
        indent_level=context.indent_level,
        in_stream_element=context.in_stream_element,
        cursor_line=line,
    )

    result = _hover_provider.get_hover(hover_context, document_text=text)
    logger.info(f"HOVER: result={'Hover' if result else 'None'}")
    return result


@server.feature(
    TEXT_DOCUMENT_CODE_ACTION,
    CodeActionOptions(code_action_kinds=[CodeActionKind.QuickFix]),
)
def handle_code_action(params: CodeActionParams):
    """
    Propone azioni di refactoring quando duration cambia.

    Rileva se il cursore e' sulla riga 'duration: X' in uno stream
    con time_mode non-normalized e propone il ricalcolo proporzionale
    delle X di tutti i breakpoints envelope in quello stream.
    """
    uri = params.text_document.uri
    if not is_pge_file(uri):
        return []

    text = _get_document_text(server, uri)
    if not text:
        return []

    lines = text.split('\n')
    cursor_line = params.range.start.line

    if cursor_line >= len(lines):
        return []

    stripped = lines[cursor_line].strip()

    # Controlla se siamo sulla riga duration:
    if not (stripped.startswith('duration:') and ':' in stripped):
        return []

    # Estrai il nuovo valore di duration
    try:
        new_duration = float(stripped.split(':')[1].strip())
    except (ValueError, IndexError):
        return []

    # Recupera il contesto dello stream
    stream_ctx = YamlAnalyzer.get_stream_context_at_line(text, cursor_line)

    # Non proporre se normalized
    if stream_ctx['time_mode'] == 'normalized':
        return []

    # Calcola il vecchio end_time (duration precedente)
    # Scansiona i breakpoints dello stream per trovare il max X
    old_end_time = _find_max_x_in_stream(text, cursor_line)
    if old_end_time <= 0:
        return []

    actions = []

    # Costruisci la lista di TextEdit per riscalare le X
    edits = _build_rescale_edits(text, cursor_line, old_end_time, new_duration)

    # Azione 1: riscala X dei breakpoints standard
    if edits:
        actions.append(CodeAction(
            title=f'Riscala X breakpoints: {old_end_time:.4g} -> {new_duration:.4g}',
            kind=CodeActionKind.QuickFix,
            edit=WorkspaceEdit(
                document_changes=[
                    TextDocumentEdit(
                        text_document=OptionalVersionedTextDocumentIdentifier(uri=uri),
                        edits=edits,
                    )
                ]
            ),
        ))

    # Azione 2: aggiorna end_time nei compact loop
    compact_edits = _build_compact_end_time_edits(text, cursor_line, old_end_time, new_duration)
    if compact_edits:
        actions.append(CodeAction(
            title=f'Aggiorna end_time compact loop: {old_end_time:.4g} -> {new_duration:.4g}',
            kind=CodeActionKind.QuickFix,
            edit=WorkspaceEdit(
                document_changes=[
                    TextDocumentEdit(
                        text_document=OptionalVersionedTextDocumentIdentifier(uri=uri),
                        edits=compact_edits,
                    )
                ]
            ),
        ))

    return actions


def _find_max_x_in_stream(text: str, cursor_line: int) -> float:
    """
    Trova il tempo massimo tra tutti gli envelope nello stream corrente.

    Scansiona:
    - Breakpoints standard [x, y]: usa x come tempo
    - Compact loop [[[...]], end_time, n_reps]: usa end_time come tempo
    - Dict envelope (type: .., points: [...]): usa il max x dei points
    """
    import ast
    lines = text.split('\n')
    max_x = 0.0
    stream_text = '\n'.join(lines[slice(*_get_stream_bounds(lines, cursor_line))])

    # Scansione riga per riga
    for i, line in enumerate(lines[slice(*_get_stream_bounds(lines, cursor_line))]):
        stripped = line.strip()

        # Breakpoint standard: - [x, y]
        if stripped.startswith('- [') and not stripped.startswith('- [[['):
            try:
                parsed = ast.literal_eval(stripped[2:].strip())
                if isinstance(parsed, list) and len(parsed) >= 1:
                    max_x = max(max_x, float(parsed[0]))
            except Exception:
                pass

        # Compact loop: - [[[...]], end_time, n_reps, ...]
        elif stripped.startswith('- [[['):
            try:
                parsed = ast.literal_eval(stripped[2:].strip())
                if isinstance(parsed, list) and len(parsed) >= 2:
                    max_x = max(max_x, float(parsed[1]))
            except Exception:
                pass

        # Valore scalare con end_time inline come tipo: [[[...]], 30.0, 4]
        # (riga senza '- ', dentro un valore di parametro con : )
        elif stripped.startswith('[[['):
            try:
                parsed = ast.literal_eval(stripped)
                if isinstance(parsed, list) and len(parsed) >= 2:
                    max_x = max(max_x, float(parsed[1]))
            except Exception:
                pass

    return max_x


def _build_rescale_edits(text: str, cursor_line: int,
                          old_end: float, new_end: float):
    """Costruisce TextEdit per riscalare proporzionalmente le X dei breakpoints."""
    import ast
    import re
    lines = text.split('\n')
    edits = []
    ratio = new_end / old_end

    start, end = _get_stream_bounds(lines, cursor_line)
    for i in range(start, end):
        raw = lines[i]
        stripped = raw.strip()
        # Solo breakpoints standard [x, y], non compact [[[...]]]
        if not (stripped.startswith('- [') and not stripped.startswith('- [[[')):
            continue
        try:
            inner = stripped[2:].strip()
            parsed = ast.literal_eval(inner)
            if not (isinstance(parsed, list) and len(parsed) >= 2):
                continue
            old_x = float(parsed[0])
            new_x = round(old_x * ratio, 6)
            # Ricostruisce la riga con nuovo X
            new_inner = str([new_x] + list(parsed[1:]))
            leading = raw[:len(raw) - len(raw.lstrip())]
            new_line = leading + '- ' + new_inner
            edits.append(TextEdit(
                range=Range(
                    start=Position(line=i, character=0),
                    end=Position(line=i, character=len(raw)),
                ),
                new_text=new_line,
            ))
        except Exception:
            pass
    return edits


def _build_compact_end_time_edits(text: str, cursor_line: int,
                                  old_end: float, new_end: float):
    """
    Costruisce TextEdit per aggiornare l'end_time nei compact loop.

    Gestisce tutte le varianti:
    - Riga '- [[[...]], old_end, n_reps]' (compact con marcatore lista)
    - Riga '[[[...]], old_end, n_reps]' (compact inline senza marcatore)
    """
    import ast
    lines = text.split('\n')
    edits = []
    start, end_line = _get_stream_bounds(lines, cursor_line)

    # Tutti i valori da sostituire (gestisce int e float)
    old_strs = set()
    old_strs.add(str(old_end))
    if old_end == int(old_end):
        old_strs.add(str(int(old_end)) + '.0')
        old_strs.add(str(int(old_end)))
    new_str = str(new_end) if new_end != int(new_end) else str(int(new_end)) + '.0'

    for i in range(start, end_line):
        raw = lines[i]
        stripped = raw.strip()

        # Rimuovi prefisso '- ' per analisi
        has_dash = stripped.startswith('- ')
        inner = stripped[2:].strip() if has_dash else stripped

        if not inner.startswith('[[['):
            continue

        try:
            parsed = ast.literal_eval(inner)
            if not (isinstance(parsed, list) and len(parsed) >= 2):
                continue
            current_end = float(parsed[1])
        except Exception:
            continue

        # Controlla se e' il valore da aggiornare
        matched_old = None
        for os in old_strs:
            try:
                if float(os) == current_end:
                    matched_old = os
                    break
            except Exception:
                pass

        if matched_old is None:
            continue

        # Ricostruisce la riga sostituendo end_time
        parsed[1] = new_end
        new_inner = repr(parsed).replace('(', '[').replace(')', ']')
        # Usa ast per una rappresentazione pulita
        try:
            import json
            new_inner = json.dumps(parsed, separators=(', ', ': '))
            new_inner = new_inner.replace('"', '')
        except Exception:
            new_inner = str(parsed)

        leading = raw[:len(raw) - len(raw.lstrip())]
        prefix = '- ' if has_dash else ''
        new_line = leading + prefix + new_inner

        edits.append(TextEdit(
            range=Range(
                start=Position(line=i, character=0),
                end=Position(line=i, character=len(raw)),
            ),
            new_text=new_line,
        ))

    return edits


def _get_stream_bounds(lines, cursor_line):
    """Ritorna (start, end) dello stream che contiene cursor_line."""
    stream_start = 0
    for i in range(cursor_line, -1, -1):
        raw = lines[i]
        stripped = raw.strip()
        leading = len(raw) - len(raw.lstrip())
        if (stripped.startswith('- ') or stripped == '-') and leading == 2:
            stream_start = i
            break

    stream_end = len(lines)
    for i in range(stream_start + 1, len(lines)):
        raw = lines[i]
        stripped = raw.strip()
        leading = len(raw) - len(raw.lstrip())
        if (stripped.startswith('- ') or stripped == '-') and leading == 2:
            stream_end = i
            break

    return stream_start, stream_end



@server.feature(
    TEXT_DOCUMENT_DOCUMENT_LINK,
    DocumentLinkOptions(resolve_provider=False),
)
def handle_document_link(params: DocumentLinkParams):
    """
    Sottolinea il nome del file in 'sample: "file.wav"' quando esiste in refs/.
    Cmd+Click apre il file audio.

    Sottolinea anche il path di '- file: streams/x.yml' (PGE #290) quando il
    documento importato esiste: e' relativo alla cartella del master, quindi
    non serve --src.
    """
    uri = params.text_document.uri
    if not is_pge_file(uri):
        return []

    text = _get_document_text(server, uri)
    if not text:
        return []

    import re
    from pathlib import Path
    links = []

    for line_n, line in enumerate(text.split('\n')):
        found = _file_import_target(uri, line)
        if found is not None:
            links.append(DocumentLink(
                range=Range(
                    start=Position(line=line_n, character=found[0]),
                    end=Position(line=line_n, character=found[1]),
                ),
                target=found[2].as_uri(),
            ))

    if not _src_path:
        return links
    refs_dir = (Path(_src_path) / '..' / 'refs').resolve()

    for line_n, line in enumerate(text.split('\n')):
        stripped = line.strip()
        if not re.match(r'sample\s*:', stripped):
            continue

        colon_idx = line.find(':')
        if colon_idx < 0:
            continue

        after_colon = line[colon_idx + 1:].lstrip()
        if not after_colon:
            continue

        value_start_in_line = len(line) - len(line[colon_idx + 1:].lstrip()) + colon_idx + 1

        if after_colon[0] in ('"', "'"):
            quote_char = after_colon[0]
            end_quote = after_colon.find(quote_char, 1)
            if end_quote < 0:
                continue
            filename = after_colon[1:end_quote]
            char_start = value_start_in_line + 1
            char_end   = value_start_in_line + end_quote
        else:
            m = re.match(r'([^\s]+)', after_colon)
            if not m:
                continue
            filename = m.group(1)
            char_start = value_start_in_line
            char_end   = value_start_in_line + len(filename)

        if not filename:
            continue

        target = refs_dir / filename
        if not target.exists():
            continue

        links.append(DocumentLink(
            range=Range(
                start=Position(line=line_n, character=char_start),
                end=Position(line=line_n, character=char_end),
            ),
            target=target.as_uri(),
        ))

    return links


@server.feature(TEXT_DOCUMENT_DEFINITION)
def handle_definition(params: DefinitionParams):
    """
    Cmd+Click su 'sample: "file.wav"' apre il file audio.

    Percorso ricostruito: {src_path}/../refs/{filename}

    Funziona solo se --src e' stato passato al server.

    Cmd+Click su '- file: streams/x.yml' (PGE #290) apre il documento
    importato, risolto sulla cartella del master: questo non chiede --src.
    """
    uri = params.text_document.uri
    if not is_pge_file(uri):
        return None

    text = _get_document_text(server, uri)
    if not text:
        return None

    lines = text.split('\n')
    line_n = params.position.line
    if line_n >= len(lines):
        return None

    line = lines[line_n]
    found = _file_import_target(uri, line)
    if found is not None:
        return Location(
            uri=found[2].as_uri(),
            range=Range(
                start=Position(line=0, character=0),
                end=Position(line=0, character=0),
            ),
        )

    if not _src_path:
        return None
    stripped = line.strip()

    # Controlla che la riga sia 'sample: ...' ed estrae il nome file.
    # Gestisce: file.wav, "file with spaces.wav", 'file.wav'
    import re
    if not re.match(r'sample\s*:', stripped):
        return None
    colon_idx = stripped.find(':')
    raw_value = stripped[colon_idx + 1:].strip()
    if ((raw_value.startswith('"') and raw_value.endswith('"')) or
            (raw_value.startswith("'") and raw_value.endswith("'"))):
        filename = raw_value[1:-1]
    else:
        filename = raw_value.split()[0] if raw_value else ''
    if not filename:
        return None

    # Ricostruisce il percorso: src/../refs/filename
    from pathlib import Path
    refs_dir = (Path(_src_path) / '..' / 'refs').resolve()
    target = refs_dir / filename

    if not target.exists():
        logger.warning(f"File audio non trovato: {target}")
        return None

    target_uri = target.as_uri()
    logger.info(f"Definition -> {target_uri}")

    return Location(
        uri=target_uri,
        range=Range(
            start=Position(line=0, character=0),
            end=Position(line=0, character=0),
        ),
    )


# =============================================================================
# DIAGNOSTICA: DEBOUNCE + CACHE
# =============================================================================

# Ritardo di pubblicazione dopo un didChange: una raffica di keystroke
# produce un solo ricalcolo (col testo dell'ultimo evento). Con valore <= 0
# la pubblicazione e' sincrona (niente timer): usato nei test per
# determinismo, e comportamento identico al server pre-debounce.
DIAGNOSTICS_DEBOUNCE_S = 0.2

_diag_lock = threading.Lock()
# Timer di debounce pendente per uri.
_diag_timers: Dict[str, threading.Timer] = {}
# Contatore per-uri: un timer pubblica solo se la sua generation e' ancora
# quella corrente (sopprime i publish stale quando cancel() perde la corsa
# con un timer gia' in esecuzione).
_diag_generation: Dict[str, int] = {}
# Cache per-uri: (testo, diagnostics). Hit per uguaglianza di stringa:
# indipendente dalla semantica di version del client (e da version=None).
_diag_cache: Dict[str, Tuple[str, list]] = {}


def _cancel_pending_diagnostics(uri: str) -> None:
    """Invalida (generation) e cancella il timer di debounce pendente."""
    with _diag_lock:
        _diag_generation[uri] = _diag_generation.get(uri, 0) + 1
        timer = _diag_timers.pop(uri, None)
    if timer is not None:
        timer.cancel()


def _compute_and_publish(uri: str, text: str, use_cache: bool) -> None:
    """
    Calcola (o riusa dalla cache) e pubblica i diagnostici per (uri, testo).

    Chiamabile da qualsiasi thread: il testo e' gia' stato letto dal
    workspace (che NON e' thread-safe) sul main thread, e
    publish_diagnostics di pygls serializza sul transport.
    """
    if _diagnostic_provider is None:
        return

    if use_cache:
        with _diag_lock:
            cached = _diag_cache.get(uri)
        if cached is not None and cached[0] == text:
            server.publish_diagnostics(uri, cached[1])
            return

    diagnostics = _diagnostic_provider.get_diagnostics(
        text, _document_path(uri))
    with _diag_lock:
        _diag_cache[uri] = (text, diagnostics)

    server.publish_diagnostics(uri, diagnostics)
    logger.debug(f"Pubblicati {len(diagnostics)} diagnostici per {uri}")


def _publish_diagnostics(uri: str) -> None:
    """
    Analizza il documento e pubblica SUBITO i diagnostici (didOpen/didSave).

    Bypassa la cache: l'apertura e il salvataggio restano un refresh
    autorevole — rileggono anche le durate WAV usate dai bounds pointer,
    che possono cambiare su disco a testo YAML invariato.
    """
    if not is_pge_file(uri):
        return
    if _diagnostic_provider is None:
        return

    _cancel_pending_diagnostics(uri)
    text = _get_document_text(server, uri)
    _compute_and_publish(uri, text, use_cache=False)


def _schedule_diagnostics(uri: str) -> None:
    """
    Pubblicazione debounced per didChange.

    Il testo viene letto SUBITO sul main thread (il Workspace pygls non e'
    thread-safe): il timer riceve testo e generation gia' catturati.
    La cache evita il ricalcolo quando il testo coincide (es. undo/redo).
    """
    if not is_pge_file(uri):
        return
    if _diagnostic_provider is None:
        return

    text = _get_document_text(server, uri)

    if DIAGNOSTICS_DEBOUNCE_S <= 0:
        _compute_and_publish(uri, text, use_cache=True)
        return

    with _diag_lock:
        generation = _diag_generation.get(uri, 0) + 1
        _diag_generation[uri] = generation
        previous = _diag_timers.pop(uri, None)
    if previous is not None:
        previous.cancel()

    def _fire() -> None:
        with _diag_lock:
            if _diag_generation.get(uri) != generation:
                return  # un evento successivo ha invalidato questo timer
            _diag_timers.pop(uri, None)
        _compute_and_publish(uri, text, use_cache=True)

    timer = threading.Timer(DIAGNOSTICS_DEBOUNCE_S, _fire)
    timer.daemon = True
    with _diag_lock:
        _diag_timers[uri] = timer
    timer.start()


@server.feature(
    TEXT_DOCUMENT_SEMANTIC_TOKENS_FULL,
    _SEMANTIC_LEGEND,
)
def handle_semantic_tokens_full(ls: LanguageServer,
                                 params: SemanticTokensParams) -> SemanticTokens:
    """Emette semantic tokens per colorare le chiavi pointer in modalita' normalized."""
    uri = params.text_document.uri
    if not is_pge_file(uri):
        return SemanticTokens(data=[])
    text = _get_document_text(ls, uri)
    return SemanticTokens(data=_compute_semantic_tokens(text))


@server.feature(TEXT_DOCUMENT_DID_OPEN)
def handle_did_open(params: DidOpenTextDocumentParams) -> None:
    """Documento aperto: pubblica subito i diagnostici iniziali."""
    _publish_diagnostics(params.text_document.uri)


@server.feature(TEXT_DOCUMENT_DID_CHANGE)
def handle_did_change(params: DidChangeTextDocumentParams) -> None:
    """Documento modificato: diagnostica debounced (vedi _schedule_diagnostics)."""
    _schedule_diagnostics(params.text_document.uri)


@server.feature(TEXT_DOCUMENT_DID_SAVE)
def handle_did_save(params: DidSaveTextDocumentParams) -> None:
    """Documento salvato: ricalcola i diagnostici anche al salvataggio."""
    _publish_diagnostics(params.text_document.uri)


@server.feature(TEXT_DOCUMENT_DID_CLOSE)
def handle_did_close(params: DidCloseTextDocumentParams) -> None:
    """Documento chiuso: cancella il debounce pendente ed evita la cache."""
    uri = params.text_document.uri
    _cancel_pending_diagnostics(uri)
    with _diag_lock:
        _diag_cache.pop(uri, None)


def _resolve_pitch_bounds(current_key: str, text: str, line: int):
    """
    Bounds (y_min, y_max) per una chiave del blocco pitch unit-driven.
    None se la chiave non ha envelope (edo) o non e' risolvibile.
    """
    from granular_ls.pitch_units import (
        PITCH_UNIT_KEYS, PITCH_UNIT_PRESETS,
        get_unit_info, get_pitch_block_entries, parse_edo_divisions,
    )
    if current_key == 'edo':
        return None
    if current_key in PITCH_UNIT_PRESETS:
        info = PITCH_UNIT_PRESETS[current_key]
        return (info.min_val, info.max_val)
    entries = get_pitch_block_entries(text, line)
    if current_key == 'value':
        divisions = parse_edo_divisions(entries.get('edo', ''))
        if divisions is None:
            return None
        return (-3.0 * divisions, 3.0 * divisions)
    if current_key == 'range':
        present = [k for k in PITCH_UNIT_KEYS if k in entries]
        unit_key = present[0] if present else 'semitones'
        divisions = (parse_edo_divisions(entries.get('edo', ''))
                     if unit_key == 'edo' else None)
        info = get_unit_info(unit_key, divisions)
        if info is None:
            return None
        return (0.0, info.max_range)
    return None


def _resolve_envelope_context(
    text: str,
    line: int,
    character: int,
    param_time_unit: str = None,
) -> dict:
    """
    Risolve bounds (y_min, y_max) e end_time per il parametro alla posizione cursore.
    Ritorna {'y_min': float, 'y_max': float, 'end_time': float}.

    Precedenza per end_time:
      1. param_time_unit (dal dict del parametro envelope, se presente)
      2. time_mode dello stream padre
      3. duration dello stream padre (default 10.0)
    """
    context = YamlAnalyzer.get_context(text, line, character)

    y_min, y_max = 0.0, 1.0
    if context.current_key and context.parent_path == ['pitch']:
        # Blocco pitch unit-driven: bounds dal registry pitch_units,
        # non dal bridge (che non ha piu' spec per il pitch).
        bounds = _resolve_pitch_bounds(context.current_key, text, line)
        if bounds is not None:
            y_min, y_max = bounds
    elif context.current_key and _completion_provider:
        bridge = _completion_provider._bridge
        # Lookup O(1) per chiave locale o yaml_path completo.
        # Il fallback sui raw bounds scatta solo se NESSUN parametro
        # corrisponde: un parametro trovato ma senza bounds tiene i default.
        # La finestra e' quella degli snippet (`draw_bounds`): con
        # `max_val=None` qui si ricadeva su (0, 1), density disegnata sotto
        # il suo pavimento (PGE-ls #51).
        p = bridge.get_parameter_by_key(context.current_key)
        if p is not None:
            window = draw_bounds(p.yaml_path, p.min_val, p.max_val)
            y_min, y_max = window.y_min, window.y_max
        else:
            raw = bridge.get_raw_bounds(context.current_key)
            if raw:
                # Il path YAML, come lo passa la completion: `voices.scatter`.
                path = '.'.join([*context.parent_path, context.current_key])
                window = draw_bounds(
                    path, raw.get('min_val'), raw.get('max_val'))
                y_min, y_max = window.y_min, window.y_max

    stream_ctx = YamlAnalyzer.get_stream_context_at_line(text, line)
    if param_time_unit == 'normalized':
        end_time = 1.0
    elif stream_ctx.get('time_mode') == 'normalized':
        end_time = 1.0
    else:
        # Stessa costante della completion: le due strade calcolano lo
        # stesso end_time sullo stesso YAML e non devono poter divergere.
        end_time = float(stream_ctx.get('duration') or DEFAULT_END_TIME)

    return {
        'y_min': float(y_min),
        'y_max': float(y_max),
        'end_time': end_time,
        'param_name': context.current_key or '',
    }


@server.command('pge.buildEnvelope')
def handle_build_envelope(ls: LanguageServer, args):
    """
    Genera N breakpoints equidistanziati per il parametro sotto il cursore.

    args: [uri, line, character, n_points]  (passati direttamente da pygls)
    Risposta: stringa da inserire, es. ' [[0.0, 0.0], [5.0, 0.5], [10.0, 1.0]]'
    """
    args = list(args) if args else []
    uri       = str(args[0]) if len(args) > 0 else ''
    line      = int(args[1]) if len(args) > 1 else 0
    character = int(args[2]) if len(args) > 2 else 0
    n_points  = max(2, int(args[3])) if len(args) > 3 else 3

    try:
        text = ls.workspace.get_text_document(uri).source
    except Exception:
        text = ''

    ctx = _resolve_envelope_context(text, line, character)
    return ' ' + build_envelope_n_points(ctx['y_min'], ctx['y_max'], ctx['end_time'], n_points)


@server.command('pge.getEnvelopeContext')
def handle_get_envelope_context(ls: LanguageServer, args):
    """
    Ritorna il contesto envelope per la posizione cursore.

    args: [uri, line, character]
    Risposta: {'y_min': float, 'y_max': float, 'end_time': float}
    Usato da extension.js prima di aprire la GUI envelope_gui.py.
    """
    args = list(args) if args else []
    uri       = str(args[0]) if len(args) > 0 else ''
    line      = int(args[1]) if len(args) > 1 else 0
    character = int(args[2]) if len(args) > 2 else 0

    try:
        text = ls.workspace.get_text_document(uri).source
    except Exception:
        text = ''

    return _resolve_envelope_context(text, line, character)


def _is_compact_loop(item) -> bool:
    """True se item è una sezione loop compatta: [[[%,v],...], et, n, ...]"""
    return (
        isinstance(item, list) and len(item) >= 3
        and isinstance(item[0], list) and len(item[0]) > 0
        and isinstance(item[0][0], list)
        and isinstance(item[1], (int, float))
        and isinstance(item[2], (int, float))
    )


def _parse_loop_segment(item, abs_start: float = 0.0) -> dict:
    """Parsa un compact loop item in un segment dict (per formato misto)."""
    pattern   = item[0]
    end_time  = float(item[1])
    n_reps    = int(item[2])
    loop_dist = 'base'
    ratio     = 1.5
    exponent  = 2.0

    if len(item) >= 4:
        fourth = item[3]
        if canonical_interp(fourth) == 'cubic':
            loop_dist = 'cubic'
        elif isinstance(fourth, str):
            if len(item) >= 5:
                timing = item[4]
                if isinstance(timing, str):
                    loop_dist = 'accelerando' if timing == 'exponential' else 'ritardando'
                elif isinstance(timing, dict):
                    t_type = timing.get('type')
                    if t_type == 'geometric':
                        loop_dist = 'geometrico'
                        ratio = float(timing.get('ratio', 1.5))
                    elif t_type == 'power':
                        loop_dist = 'power'
                        exponent = float(timing.get('exponent', 2.0))

    # end_time è assoluto; abs_start è il tempo di inizio della sezione
    duration = end_time - abs_start
    if duration <= 0:
        duration = end_time
    pts = [[duration * float(pct) / 100.0, float(v)] for pct, v in pattern]

    return {
        'type':      'loop',
        'loop_dist': loop_dist,
        'n_reps':    n_reps,
        'ratio':     ratio,
        'exponent':  exponent,
        'duration':  duration,
        'abs_start': abs_start,
        'end_time':  duration,   # usato dalla GUI come xlim del canvas
        'points':    pts,
    }


def _is_bp_group_zone(item) -> bool:
    """
    True se item è un BP group [points, interp] (PGE #64) editabile in GUI:
    strutturalmente valido, interp valido, almeno 2 punti, tutti [t, v].
    I gruppi con punti 3-tuple [t, v, type] (override per-punto) non sono
    modellabili dalla GUI senza perdita → esclusi (tolleranza: la GUI non
    si apre, nessuna riscrittura silenziosa).
    """
    if not is_bp_group(item):
        return False
    points, interp = item
    if interp not in VALID_INTERP_TYPES or len(points) < 2:
        return False
    return all(len(p) == 2 for p in points)


def _parse_bp_group_segment(item) -> dict:
    """Parsa un BP group in un segment dict breakpoints (per formato misto)."""
    points, interp = item
    pts = [[float(t), float(v)] for t, v in points]
    return {
        'type':     'breakpoints',
        'interp':   interp,
        'bp_group': True,
        'points':   pts,
        'end_time': max(t for t, v in pts),
    }


def _try_parse_mixed(val) -> list:
    """
    Prova a interpretare val come formato misto/multi-loop.
    Ritorna lista di segment dict oppure None.

    Formato misto: lista i cui elementi sono [t,v] oppure sezioni loop compatte.
    Multi-loop: lista di sole sezioni loop compatte.
    """
    segments  = []
    bp_points = []
    abs_time  = 0.0

    for item in val:
        if not isinstance(item, list):
            return None

        if _is_compact_loop(item):
            if bp_points:
                abs_time = max(t for t, v in bp_points)
                segments.append({
                    'type':     'breakpoints',
                    'interp':   'linear',
                    'points':   bp_points[:],
                    'end_time': abs_time,
                })
                bp_points = []

            loop_seg = _parse_loop_segment(item, abs_start=abs_time)
            segments.append(loop_seg)
            abs_time = loop_seg['abs_start'] + loop_seg['duration']

        elif _is_bp_group_zone(item):
            if bp_points:
                abs_time = max(t for t, v in bp_points)
                segments.append({
                    'type':     'breakpoints',
                    'interp':   'linear',
                    'points':   bp_points[:],
                    'end_time': abs_time,
                })
                bp_points = []

            group_seg = _parse_bp_group_segment(item)
            if group_seg is None:
                return None
            segments.append(group_seg)
            abs_time = group_seg['end_time']

        elif (len(item) == 2
              and isinstance(item[0], (int, float))
              and isinstance(item[1], (int, float))):
            bp_points.append([float(item[0]), float(item[1])])

        else:
            return None   # elemento sconosciuto

    if bp_points:
        segments.append({
            'type':     'breakpoints',
            'interp':   'linear',
            'points':   bp_points[:],
            'end_time': max(t for t, v in bp_points),
        })

    # Deve avere almeno un loop o un BP group, e almeno 2 segmenti totali
    has_loop  = any(s['type'] == 'loop' for s in segments)
    has_group = any(s.get('bp_group') for s in segments)
    if not (has_loop or has_group) or len(segments) < 2:
        return None

    return segments


def _parse_envelope_value(value_str: str) -> dict:
    """
    Parsa un valore envelope YAML (flow) e ritorna un dict strutturato.
    Ritorna None se la stringa non è un envelope valido.

    Formati supportati:
      [[t, v], ...]                             → breakpoints linear
      {type: cubic/step, points: [[t,v],...]}   → breakpoints cubic/step
      [[[%, v], ...], et, n]                    → loop base
      [[[%, v], ...], et, n, "cubic"]           → loop cubic
      [[[%, v], ...], et, n, "linear", "exponential"|"logarithmic"]
      [[[%, v], ...], et, n, "linear", {type: geometric, ratio: r}]
      [[[%, v], ...], et, n, "linear", {type: power, exponent: e}]
      [[t,v],...,[[[%,v],...],et,n],...]        → misto (breakpoints + loop)
      [[[[%,v],...],et1,n1],[[[%,v],...],et2,n2]] → multi-loop
    """
    import yaml  # pyyaml

    try:
        val = yaml.safe_load(value_str.strip())
    except Exception:
        return None

    if val is None:
        return None

    # ── Dict: {type: ..., points: [...]} o {points: [...], time_unit: ...} ──
    if isinstance(val, dict) and 'points' in val:
        # Il nome canonico, come lo tiene il motore (PGE #300). Uno che il
        # motore rifiuta resta com'e' scritto: lo accusa la diagnostica.
        tipo = val.get('type', 'linear')
        interp = canonical_interp(tipo) or str(tipo)   # 'linear' | 'cubic' | 'step'
        pts = [[float(t), float(v)] for t, v in val['points']]
        result = {
            'struttura': 'breakpoints',
            'interp': interp,
            'loop_dist': 'base',
            'n_reps': 4,
            'ratio': 1.5,
            'exponent': 2.0,
            'points': pts,
        }
        time_unit = val.get('time_unit')
        if time_unit is not None:
            result['time_unit'] = str(time_unit)
        return result

    if not isinstance(val, list) or len(val) == 0:
        return None

    # ── Lista piatta [[t, v], ...] ────────────────────────────────────────
    if all(
        isinstance(x, list) and len(x) == 2
        and isinstance(x[0], (int, float)) and isinstance(x[1], (int, float))
        for x in val
    ):
        pts = [[float(t), float(v)] for t, v in val]
        return {
            'struttura': 'breakpoints',
            'interp': 'linear',
            'loop_dist': 'base',
            'n_reps': 4,
            'ratio': 1.5,
            'exponent': 2.0,
            'points': pts,
        }

    # ── BP group diretto [points, interp] (PGE #64) ───────────────────────
    if _is_bp_group_zone(val):
        seg = _parse_bp_group_segment(val)
        return {
            'struttura': 'breakpoints',
            'interp':    seg['interp'],
            'bp_group':  True,
            'loop_dist': 'base',
            'n_reps':    4,
            'ratio':     1.5,
            'exponent':  2.0,
            'points':    seg['points'],
        }

    # ── Compact loop [[[%, v], ...], et, n, ...] ──────────────────────────
    if (
        isinstance(val[0], list) and len(val) >= 3
        and isinstance(val[1], (int, float))
        and isinstance(val[2], (int, float))
    ):
        pattern  = val[0]       # [[pct, v], ...]
        end_time = float(val[1])
        n_reps   = int(val[2])
        loop_dist = 'base'
        ratio     = 1.5
        exponent  = 2.0

        if len(val) >= 4:
            fourth = val[3]
            if canonical_interp(fourth) == 'cubic':
                loop_dist = 'cubic'
            elif isinstance(fourth, str):   # 'linear' (o altro interp)
                if len(val) >= 5:
                    timing = val[4]
                    if isinstance(timing, str):
                        loop_dist = 'accelerando' if timing == 'exponential' else 'ritardando'
                    elif isinstance(timing, dict):
                        t_type = timing.get('type')
                        if t_type == 'geometric':
                            loop_dist = 'geometrico'
                            ratio = float(timing.get('ratio', 1.5))
                        elif t_type == 'power':
                            loop_dist = 'power'
                            exponent = float(timing.get('exponent', 2.0))

        # Converte percentuali → coordinate tempo
        pts = [[end_time * float(pct) / 100.0, float(v)] for pct, v in pattern]
        return {
            'struttura': 'loop',
            'interp': 'linear',
            'loop_dist': loop_dist,
            'n_reps': n_reps,
            'ratio': ratio,
            'exponent': exponent,
            'end_time': end_time,
            'points': pts,
        }

    # ── Misto / multi-loop ────────────────────────────────────────────────────
    mixed_segs = _try_parse_mixed(val)
    if mixed_segs is not None:
        return {
            'struttura': 'misto',
            'segments':  mixed_segs,
            'points':    [],
            'interp':    'linear',
            'loop_dist': 'base',
            'n_reps':    4,
            'ratio':     1.5,
            'exponent':  2.0,
        }

    return None


@server.command('pge.getEnvelopeAtCursor')
def handle_get_envelope_at_cursor(ls: LanguageServer, args):
    """
    Parsa l'envelope sulla riga del cursore e ritorna struttura + punti + range da sostituire.

    args: [uri, line, character]
    Risposta:
      {points, struttura, interp, loop_dist, n_reps, ratio, exponent,
       y_min, y_max, end_time,
       replace_range: {line, start_char, end_char}}
    oppure null se il cursore non è su un envelope.
    """
    args      = list(args) if args else []
    uri       = str(args[0])  if len(args) > 0 else ''
    line      = int(args[1])  if len(args) > 1 else 0
    character = int(args[2])  if len(args) > 2 else 0

    try:
        text = ls.workspace.get_text_document(uri).source
    except Exception:
        return None

    lines = text.splitlines()
    if line >= len(lines):
        return None

    line_text = lines[line]

    # Trova il valore dopo ': ' oppure 'key:' senza valore inline (block YAML)
    colon_idx = line_text.find(': ')
    if colon_idx < 0:
        # Block YAML: riga che termina con ':' senza valore inline
        stripped = line_text.rstrip()
        if not stripped.endswith(':'):
            return None
        colon_idx = len(stripped) - 1

    value_str = line_text[colon_idx + 2:].strip() if colon_idx + 2 < len(line_text) else ''

    # Formato block YAML: il valore è su righe successive più indentate
    last_block_line = line
    if not value_str:
        key_indent = len(line_text) - len(line_text.lstrip())
        block_parts = []
        for i in range(line + 1, len(lines)):
            l = lines[i]
            if l.strip() == '':
                continue
            if (len(l) - len(l.lstrip())) > key_indent:
                block_parts.append(l)
                last_block_line = i
            else:
                break
        if not block_parts:
            return None
        import textwrap
        value_str = textwrap.dedent('\n'.join(block_parts))

    envelope = _parse_envelope_value(value_str)
    if envelope is None:
        return None

    # Bounds e end_time dal contesto LSP
    param_time_unit = envelope.get('time_unit')
    ctx = _resolve_envelope_context(text, line, colon_idx + 2, param_time_unit=param_time_unit)

    replace_range = {
        'line':       line,
        'start_char': colon_idx + 2,
        'end_char':   len(lines[last_block_line]),
    }
    if last_block_line != line:
        replace_range['end_line'] = last_block_line

    return {
        'points':    envelope['points'],
        'struttura': envelope['struttura'],
        'segments':  envelope.get('segments', []),
        'interp':    envelope.get('interp', 'linear'),
        'bp_group':  envelope.get('bp_group', False),
        'loop_dist': envelope.get('loop_dist', 'base'),
        'n_reps':    envelope.get('n_reps', 4),
        'ratio':     envelope.get('ratio', 1.5),
        'exponent':  envelope.get('exponent', 2.0),
        'y_min':       ctx['y_min'],
        'y_max':       ctx['y_max'],
        'end_time':    envelope.get('end_time', ctx['end_time']),
        'param_name':  ctx['param_name'],
        'replace_range': replace_range,
    }


# =============================================================================
# ENTRY POINT
# =============================================================================

def main() -> None:
    parser = argparse.ArgumentParser(
        description='PGE Language Server per file PGE_*.yaml'
    )
    parser.add_argument(
        '--src',
        type=str,
        default=None,
        help='Path alla directory src del progetto granulare. '
             'Se non fornito, usa lo snapshot JSON se disponibile.'
    )
    parser.add_argument(
        '--snapshot',
        type=str,
        default=None,
        help='Path a un file snapshot JSON generato da SchemaBridge.'
    )
    args, _ = parser.parse_known_args()

    # Strategia di caricamento del bridge (in ordine di preferenza):
    # 1. --src fornito esplicitamente: importa i moduli Python reali
    # 2. --snapshot fornito esplicitamente: carica da JSON
    # 3. snapshot.json nella stessa directory del server: carica da JSON
    # 4. Nessuna fonte disponibile: avvia con bridge vuoto (degraded mode)

    bridge = None

    global _src_path
    if args.src:
        _src_path = args.src
        try:
            logger.info(f"Caricamento schema da: {args.src}")
            bridge = SchemaBridge.from_python_path(args.src)
        except Exception as e:
            logger.error(f"Errore caricamento da --src: {e}")

    if bridge is None and args.snapshot:
        try:
            logger.info(f"Caricamento snapshot da: {args.snapshot}")
            bridge = SchemaBridge.from_snapshot(args.snapshot)
        except Exception as e:
            logger.error(f"Errore caricamento da --snapshot: {e}")

    if bridge is None:
        default_snapshot = _HERE / 'schema_snapshot.json'
        if default_snapshot.exists():
            try:
                logger.info(f"Caricamento snapshot default: {default_snapshot}")
                bridge = SchemaBridge.from_snapshot(str(default_snapshot))
            except Exception as e:
                logger.error(f"Errore snapshot default: {e}")

    if bridge is None:
        logger.warning(
            "Nessuna fonte schema disponibile. "
            "Il server funzionera' senza autocompletion. "
            "Usa --src o --snapshot per abilitare le funzionalita'."
        )
        bridge = SchemaBridge({'specs': [], 'bounds': {}})

    _init_providers(bridge)

    # Avvia il server in modalita' stdio: legge da stdin, scrive su stdout.
    # E' la modalita' standard per Language Server lanciati da VSCode.
    logger.info("PGE Language Server avviato (stdio mode).")
    server.start_io()


if __name__ == '__main__':
    main()
