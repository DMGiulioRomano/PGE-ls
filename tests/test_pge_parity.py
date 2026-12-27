"""
tests/test_pge_parity.py

Test di PARITÀ tra i mirror statici di PGE-ls e la superficie reale di PGE.

PGE-ls replica a mano parti della superficie pubblica di PythonGranularEngine
(nomi strategy, accordi, bounds delle unità pitch, nomi finestra, bounds dei
parametri). Questi mirror possono divergere dal motore senza che nessun altro
test se ne accorga: la suite "normale" verifica i valori ricopiandoli a mano
nelle fixture, non importandoli da PGE.

Questo modulo importa il sorgente PGE reale e confronta. Salta in modo pulito
se PGE non è disponibile (sviluppo locale senza checkout sibling); in CI il
repo PythonGranularEngine viene clonato e il path passato via env PGE_SRC, così
la parità gira davvero, e PGE_REQUIRE_PARITY=1 fa dell'assenza un rosso.

Quando al motore manca ciò che un patto legge, il patto chiama
`engine_lacks(...)`, non `pytest.skip(...)`: salta contro un motore più vecchio
del commit registrato in tests/pge_engine.py, fallisce contro uno che lo
contiene — lì «manca X» vuol dire X spostato, non X ancora da scrivere. Gli
unici `pytest.skip` rimasti sono quelli che non dipendono dall'età del motore
(numpy assente, un input che il motore rifiuta), e test_pge_engine.py li conta.

Drift storici che questo test avrebbe intercettato:
  - pan strategy rinominate linear/random/additive -> range/stochastic/step
    (PGE 1845ad3)
  - bound minimo pitch ratio 0.125 -> 0.001 (PGE 5219aa3)
  - alias finestra 'triangle' assente lato LS
"""
import sys
from pathlib import Path

import pytest


# Dove sta il motore, e il ripiego dei patti quando gli manca cio' che
# leggono: in tests/pge_engine.py, condivisi con test_stream_files.py e con la
# riga di chiusura della run (#70). Senza motore il modulo salta; che quello
# skip diventi un rosso quando la parita' e' pretesa (PGE_REQUIRE_PARITY=1)
# lo dice test_pge_engine.py, una volta sola invece che per ogni patto.
from tests.pge_engine import (  # noqa: E402
    ABSENT_REASON, PGE_SRC, engine_lacks,
)

pytestmark = pytest.mark.skipif(PGE_SRC is None, reason=ABSENT_REASON)


# Package top-level di PGE: importarli inquina sys.modules. Il teardown del
# fixture li rimuove per non perturbare test successivi (es. test_schema_bridge,
# che importa progetti 'parameters' sintetici via from_python_path).
# 'pge' e' il package unico del layout corrente (refactor PGE PR #162);
# gli altri sono i top-level del layout legacy flat.
_PGE_TOP_PACKAGES = (
    'pge',
    'parameters', 'strategies', 'controllers', 'shared',
    'core', 'engine', 'envelopes', 'export', 'rendering',
)


@pytest.fixture(scope='module')
def pge():
    """Importa i moduli sorgente di PGE (eseguito solo se non skippato)."""
    added_path = PGE_SRC not in sys.path
    if added_path:
        sys.path.insert(0, PGE_SRC)
    before = set(sys.modules)
    from types import SimpleNamespace
    # Import dual-layout: 'pge.<mod>' (corrente) o '<mod>' flat (legacy).
    from granular_ls.schema_bridge import _import_pge_module
    _pitch_strat = _import_pge_module('strategies.voice_pitch_strategy')
    VOICE_PITCH_STRATEGIES = _pitch_strat.VOICE_PITCH_STRATEGIES
    CHORD_INTERVALS = _pitch_strat.CHORD_INTERVALS
    VOICE_ONSET_STRATEGIES = _import_pge_module(
        'strategies.voice_onset_strategy').VOICE_ONSET_STRATEGIES
    VOICE_POINTER_STRATEGIES = _import_pge_module(
        'strategies.voice_pointer_strategy').VOICE_POINTER_STRATEGIES
    VOICE_PAN_STRATEGIES = _import_pge_module(
        'strategies.voice_pan_strategy').VOICE_PAN_STRATEGIES
    PITCH_UNIT_PRESETS = _import_pge_module(
        'parameters.pitch_unit').PITCH_UNIT_PRESETS
    GRANULAR_PARAMETERS = _import_pge_module(
        'parameters.parameter_definitions').GRANULAR_PARAMETERS
    WindowRegistry = _import_pge_module(
        'controllers.window_registry').WindowRegistry
    _stream_config = _import_pge_module('core.stream_config')
    StreamContext = _stream_config.StreamContext
    StreamConfig = _stream_config.StreamConfig
    from dataclasses import fields as dc_fields
    # Chiavi stream-level attese: campi di StreamContext (meno sample_dur_sec)
    # + campi di StreamConfig (meno il riferimento context) + flag del Generator.
    expected_stream_keys = (
        [f.name for f in dc_fields(StreamContext) if f.name != 'sample_dur_sec']
        + [f.name for f in dc_fields(StreamConfig) if f.name != 'context']
        + ['solo', 'mute']
    )
    yield SimpleNamespace(
        voice_strategies={
            'pitch': VOICE_PITCH_STRATEGIES,
            'onset_offset': VOICE_ONSET_STRATEGIES,
            'pointer': VOICE_POINTER_STRATEGIES,
            'pan': VOICE_PAN_STRATEGIES,
        },
        CHORD_INTERVALS=CHORD_INTERVALS,
        PITCH_UNIT_PRESETS=PITCH_UNIT_PRESETS,
        GRANULAR_PARAMETERS=GRANULAR_PARAMETERS,
        WindowRegistry=WindowRegistry,
        expected_stream_keys=expected_stream_keys,
    )
    # Teardown: ripristina sys.modules/sys.path allo stato precedente.
    for name in set(sys.modules) - before:
        root = name.split('.')[0]
        if root in _PGE_TOP_PACKAGES:
            sys.modules.pop(name, None)
    if added_path and PGE_SRC in sys.path:
        sys.path.remove(PGE_SRC)


# =============================================================================
# Voice strategy names
# =============================================================================

# Superficie che il language server supporta in ANTICIPO sul motore mergiato:
# strategy presenti su un branch PGE non ancora in main. La parità le tollera
# come solo-LS finché l'engine non le assorbe (allora la voce diventa innocua e
# va rimossa). Serve solo per aggiunte deliberate, non maschera drift genuino:
# lo squilibrio solo-PGE resta un errore in ogni caso.
#
#   'chord_progression' — PGE issue #86 (branch claude/chord-interpolation),
#   PGE-ls issue #28. Rimuovere quando #86 è mergiata in main.
PENDING_LS_AHEAD = {
    'pitch': {'chord_progression'},
}


@pytest.mark.parametrize('dimension', ['pitch', 'onset_offset', 'pointer', 'pan'])
def test_voice_strategy_names_match(pge, dimension):
    from granular_ls.voice_strategies import get_strategies_for_dimension
    ls_names = set(get_strategies_for_dimension(dimension))
    pge_names = set(pge.voice_strategies[dimension].keys())
    pending = PENDING_LS_AHEAD.get(dimension, set())
    only_ls = ls_names - pge_names - pending
    only_pge = pge_names - ls_names
    assert not only_ls and not only_pge, (
        f"Drift nei nomi strategy per '{dimension}': "
        f"solo-LS={only_ls}, solo-PGE={only_pge} "
        f"(pending tollerati: {pending & (ls_names - pge_names)})"
    )


# =============================================================================
# Chord intervals
# =============================================================================

def test_chord_keys_match(pge):
    from granular_ls.voice_strategies import CHORD_INTERVALS as LS_CHORD
    assert set(LS_CHORD) == set(pge.CHORD_INTERVALS), (
        f"Drift accordi: solo-LS={set(LS_CHORD) - set(pge.CHORD_INTERVALS)}, "
        f"solo-PGE={set(pge.CHORD_INTERVALS) - set(LS_CHORD)}"
    )


def test_chord_intervals_match(pge):
    from granular_ls.voice_strategies import CHORD_INTERVALS as LS_CHORD
    for name, intervals in pge.CHORD_INTERVALS.items():
        assert tuple(LS_CHORD[name]) == tuple(intervals), (
            f"Intervalli diversi per '{name}': LS={LS_CHORD[name]} PGE={intervals}"
        )


# =============================================================================
# Pitch unit bounds
# =============================================================================

def test_pitch_unit_bounds_match(pge):
    from granular_ls.pitch_units import PITCH_UNIT_PRESETS as LS_PRESETS
    assert set(LS_PRESETS) == set(pge.PITCH_UNIT_PRESETS)
    for key, factory in pge.PITCH_UNIT_PRESETS.items():
        bounds = factory().value_bounds()
        info = LS_PRESETS[key]
        assert info.min_val == bounds.min_val, f"{key}.min_val"
        assert info.max_val == bounds.max_val, f"{key}.max_val"
        assert info.max_range == bounds.max_range, f"{key}.max_range"
        assert info.variation_mode == bounds.variation_mode, f"{key}.variation_mode"


# =============================================================================
# Grain envelope / window names (inclusi gli alias)
# =============================================================================

def test_grain_envelope_names_match(pge):
    from granular_ls.schema_bridge import SchemaBridge
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    ls_names = set(bridge.get_grain_envelope_names())
    pge_names = set(pge.WindowRegistry.all_names())
    assert ls_names == pge_names, (
        f"Drift finestre grano: solo-LS={ls_names - pge_names}, "
        f"solo-PGE={pge_names - ls_names}"
    )


# =============================================================================
# Parameter bounds (bridge vs GRANULAR_PARAMETERS)
# =============================================================================

def test_parameter_bounds_match(pge):
    from granular_ls.schema_bridge import SchemaBridge
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    for name, b in pge.GRANULAR_PARAMETERS.items():
        raw = bridge.get_raw_bounds(name)
        assert raw is not None, f"Parametro '{name}' assente nel bridge"
        assert raw['min_val'] == b.min_val, f"{name}.min_val"
        assert raw['max_val'] == b.max_val, f"{name}.max_val"
        assert raw['min_range'] == b.min_range, f"{name}.min_range"
        assert raw['max_range'] == b.max_range, f"{name}.max_range"
        assert raw['variation_mode'] == b.variation_mode, f"{name}.variation_mode"


# =============================================================================
# Distribution modes
# =============================================================================

def test_distribution_modes_match(pge):
    """Le modalita' le chiede `DistributionFactory.modes()`, il punto pubblico.

    Leggeva `_registry`: un nome privato pinnato da fuori, e rinominarlo nel
    motore non faceva fallire niente — il bridge ripiegava sulla copia statica
    senza una riga, e anche questo patto leggeva lo stesso nome (#70).
    """
    from granular_ls.schema_bridge import SchemaBridge, _import_pge_module
    DistributionFactory = _import_pge_module(
        'shared.distribution_strategy').DistributionFactory
    if not callable(getattr(DistributionFactory, 'modes', None)):
        engine_lacks("engine precede DistributionFactory.modes()")
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    ls_modes = set(bridge.get_distribution_modes())
    assert ls_modes == set(DistributionFactory.modes())


def test_il_bridge_non_ripiega_sul_motore_vero(pge):
    """Contro il motore vero nessuna lettura del bridge ripiega (#70).

    Ogni ripiego di `from_python_path` scrive una riga su stderr e resta in
    `read_fallbacks`; qui si pretende che la lista sia vuota. E' la domanda
    che prima arrivava solo per via traversa — un enum statico che coincideva
    o no con quello del motore — e per le letture senza patto dedicato non
    arrivava affatto.

    Contro un motore piu' vecchio di una lettura il ripiego e' legittimo, e
    lo dice `engine_lacks`: salta li', fallisce contro un motore che contiene
    il commit registrato.
    """
    from granular_ls.schema_bridge import SchemaBridge
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    if bridge.read_fallbacks:
        engine_lacks("il bridge ripiega: " + "; ".join(
            f"{lettura} ({errore})"
            for lettura, errore in bridge.read_fallbacks))


def test_range_anchors_match(pge):
    """L'enum di range_anchor del LS non deve divergere da RANGE_ANCHORS di PGE.

    Skip se l'engine precede la feature (RANGE_ANCHORS assente): la parità è un
    guardrail contro il drift, non un requisito che l'engine sia già aggiornato.
    Stessa filosofia dello skip di modulo quando PGE_SRC manca — si attiva da
    solo appena l'engine espone la costante.
    """
    from granular_ls.schema_bridge import SchemaBridge, _import_pge_module
    RANGE_ANCHORS = getattr(
        _import_pge_module('shared.distribution_strategy'),
        'RANGE_ANCHORS', None)
    if RANGE_ANCHORS is None:
        engine_lacks("engine precede RANGE_ANCHORS (range-anchor-mode non ancora "
                    "in questo checkout di PGE)")
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    assert set(bridge.get_range_anchors()) == set(RANGE_ANCHORS)


def _range_unit_definitions():
    """Il modulo del motore che dichiara le unita' del `_range` (PGE #267)."""
    from granular_ls.schema_bridge import _import_pge_module
    defs = _import_pge_module('parameters.parameter_definitions')
    if not hasattr(defs, 'RANGE_UNITS'):
        engine_lacks("engine precede RANGE_UNITS (PGE #267)")
    return defs


def test_range_units_letti_dal_vivo(pge):
    """Vocabolario e dominio vengono dal motore, non dal fallback statico.

    L'ordine conta: la prima grafia e' il default che l'hover dichiara e che
    la completion propone per primo, e il motore la chiama canonica.
    """
    from granular_ls.schema_bridge import SchemaBridge
    defs = _range_unit_definitions()
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    assert bridge.get_range_units() == list(defs.RANGE_UNITS)
    assert bridge.get_range_units()[0] == defs.RANGE_UNIT_DEFAULT
    assert bridge.get_relative_range_bounds() == tuple(
        defs.RELATIVE_RANGE_BOUNDS)


def test_la_grafia_relativa_e_quella_del_motore(pge):
    """`relative` e' l'unica grafia che il LS confronta per nome.

    Il vocabolario arriva dal vivo, ma quale delle sue voci voglia dire
    «frazione della base» e' semantica, non un elenco: la decide
    `range_unit_is_relative`, e qui si pretende che dica la stessa cosa.
    """
    from granular_ls.range_unit import RANGE_UNIT_RELATIVE, is_relative
    defs = _range_unit_definitions()
    assert RANGE_UNIT_RELATIVE == defs.RANGE_UNIT_RELATIVE
    for grafia in (*defs.RANGE_UNITS, None, '', 'Relative', 1):
        assert is_relative(grafia) == defs.range_unit_is_relative(grafia), grafia


def test_range_unit_path_letto_dal_vivo(pge):
    """Ogni `ParameterSpec.range_unit_path` del motore diventa un legame.

    E' il meccanismo dichiarativo di #267: cablare un secondo parametro nel
    motore e' una riga nello schema, e qui deve bastare la stessa riga.
    """
    from granular_ls.schema_bridge import SchemaBridge, _import_pge_module
    _range_unit_definitions()
    schema = _import_pge_module('parameters.parameter_schema')
    attesi = {
        spec.range_unit_path: spec.name
        for specs in schema.ALL_SCHEMAS.values() for spec in specs
        if getattr(spec, 'range_unit_path', None)
    }
    assert attesi, "il motore dichiara RANGE_UNITS ma nessun range_unit_path"
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    letti = {l.unit_path: l.base.name for l in bridge.get_range_unit_bindings()}
    assert letti == attesi


def _literal_from_engine_source(relpath: str, name: str):
    """Legge un letterale di modulo dal sorgente PGE senza importarlo.

    `core/stream.py` tira dentro soundfile e numpy, che la CI del language
    server non installa (installa solo pygls, lsprotocol, PyYAML e pytest, per
    restare veloce). Importarlo qui farebbe fallire la parità proprio dove
    dovrebbe girare. L'AST basta: la costante è un letterale, e leggerla così
    non esegue nulla del motore.

    Legge `NOME = ...` e anche `NOME: T = ...`: l'annotazione è lo stile di
    casa nel motore, e un lettore che la ignora fa skippare il patto invece
    di farlo fallire.

    Ritorna None se il file o il nome non esistono — engine più vecchio.
    """
    import ast
    source = Path(PGE_SRC) / relpath
    if not source.exists():
        return None
    tree = ast.parse(source.read_text(encoding='utf-8'))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                try:
                    return ast.literal_eval(node.value)
                except ValueError:
                    return None
    return None


def test_grain_duration_units_match(pge):
    """L'enum di grain.duration_unit del LS non deve divergere da PGE.

    È il drift che ha prodotto l'issue #36: PGE ha aggiunto 'milliseconds' e il
    LS ha continuato a segnalare come errore uno YAML valido, perché la tupla
    era ricopiata a mano e nulla la confrontava con l'originale.
    """
    from granular_ls.providers.diagnostic_provider import _GRAIN_DURATION_UNITS
    engine_units = _literal_from_engine_source(
        'pge/core/stream.py', 'GRAIN_DURATION_UNITS')
    if engine_units is None:
        engine_units = _literal_from_engine_source(
            'core/stream.py', 'GRAIN_DURATION_UNITS')
    if engine_units is None:
        engine_lacks("engine precede GRAIN_DURATION_UNITS")
    assert set(_GRAIN_DURATION_UNITS) == set(engine_units)


def _loop_unit_literal(*names: str):
    """Un letterale del vocabolario di `loop_unit`, via AST.

    Si chiamava `_pointer_controller_literal` e guardava solo li'. Da PGE #246
    `LOOP_UNITS` e le chiavi che interpreta stanno in
    `pge/parameters/loop_unit.py`, un modulo che non importa niente, fatto
    apposta perche' chi le legge possa farlo: il motore ha registrato in
    quella issue che tre repository ne dipendevano, e due di questi patti sono
    fra i suoi lettori. Qui si continua a leggere l'AST — la CI del language
    server installa solo pygls, lsprotocol, PyYAML e pytest, e
    `pointer_controller` tirava dentro numpy — ma il path da guardare e'
    cambiato, e il vecchio resta per i motori anteriori.

    **I nomi sono piu' di uno** perche' `_LOOP_UNIT_SCOPE` ha perso
    l'underscore nello spostamento: era privato di nome e non di fatto, con
    tre repository che lo mirroravano. Si prova il pubblico, poi lo storico.

    Perche' conta leggere dal posto giusto: il ripiego di questi patti e'
    `pytest.skip("engine precede ...")`, cioe' **verde**. Letto dal path
    vecchio su un motore nuovo, il patto non avrebbe fallito — avrebbe detto
    che il motore precede PGE #222 proprio mentre lo segue, che e' la stessa
    bugia che `test_il_lettore_ast_vede_l_assegnazione_annotata` teme per
    un'altra via.
    """
    for relpath in ('pge/parameters/loop_unit.py',
                    'pge/controllers/pointer_controller.py',
                    'controllers/pointer_controller.py'):
        for name in names:
            value = _literal_from_engine_source(relpath, name)
            if value is not None:
                return value
    return None


def test_il_lettore_ast_vede_l_assegnazione_annotata(tmp_path, monkeypatch):
    """`NOME: T = ...` e' lo stesso letterale di `NOME = ...`.

    L'annotazione e' lo stile di casa nel motore (`GRANULAR_PARAMETERS`,
    `PITCH_UNIT_PRESETS`). Se il lettore conosce solo `ast.Assign`, il giorno
    che `LOOP_UNITS` prende un tipo il patto non fallisce: skippa, dicendo
    che il motore «precede PGE #222» proprio mentre lo segue.
    """
    modulo = tmp_path / 'm.py'
    modulo.write_text(
        "from typing import Tuple\n"
        "ANNOTATA: Tuple[str, ...] = ('a', 'b')\n"
        "SOLO_TIPO: int\n",
        encoding='utf-8')
    monkeypatch.setattr(sys.modules[__name__], 'PGE_SRC', str(tmp_path))
    assert _literal_from_engine_source('m.py', 'ANNOTATA') == ('a', 'b')
    assert _literal_from_engine_source('m.py', 'SOLO_TIPO') is None


def _density_controller_literal(name: str):
    """Un letterale di `controllers/density_controller.py`, via AST.

    Il modulo importa lo schema e l'orchestratore, cioe' numpy: stessa
    ragione di `_literal_from_engine_source`.
    """
    for relpath in ('pge/controllers/density_controller.py',
                    'controllers/density_controller.py'):
        value = _literal_from_engine_source(relpath, name)
        if value is not None:
            return value
    return None


# =============================================================================
# Parametri senza tetto (PGE #272, PGE-ls #51)
# =============================================================================

def test_density_notice_threshold_match(pge):
    """Il tetto di DISEGNO di density e' la soglia d'avviso del motore.

    Non e' un bound — nessuna diagnostica lo legge — ma e' dichiarato come
    «il punto oltre cui il motore scrive sul clip log», e questo lo resta
    solo finche' i due numeri coincidono.
    """
    from granular_ls.envelope_snippets import DENSITY_NOTICE_THRESHOLD
    engine = _density_controller_literal('DENSITY_NOTICE_THRESHOLD')
    if engine is None:
        engine_lacks("engine precede DENSITY_NOTICE_THRESHOLD (PGE #272)")
    assert DENSITY_NOTICE_THRESHOLD == engine


def test_ogni_parametro_senza_tetto_ha_un_tetto_di_disegno(pge):
    """Il giorno che un altro parametro perde il tetto, lo si deve decidere.

    Senza una voce in `OPEN_CEILING_DRAW_MAX` snippet e GUI ripiegano su un
    tetto di comodo generico: e' quello che #51 chiama «`_DEFAULT_Y_MAX` per
    caso». Qui il caso diventa un test rosso che nomina il parametro.

    Nel verso opposto basta che ogni voce nomini un parametro che esiste:
    una voce su un parametro che il tetto ce l'ha non viene mai letta.
    """
    from granular_ls.envelope_snippets import OPEN_CEILING_DRAW_MAX
    from granular_ls.schema_bridge import SchemaBridge
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    senza_tetto = {
        p.yaml_path for p in bridge.get_completion_parameters()
        if p.min_val is not None and p.max_val is None
    }
    assert senza_tetto - set(OPEN_CEILING_DRAW_MAX) == set()
    esistenti = {p.yaml_path for p in bridge.get_all_parameters()}
    assert set(OPEN_CEILING_DRAW_MAX) - esistenti == set()


def test_density_senza_tetto_dal_vivo(pge):
    """Il pavimento di density resta misurato sul registro vero."""
    from granular_ls.providers.diagnostic_provider import DiagnosticProvider
    from granular_ls.schema_bridge import SchemaBridge
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    density = bridge.get_parameter('density')
    if density.max_val is not None:
        engine_lacks("engine precede PGE #272: density ha ancora un tetto")
    assert density.min_val is not None

    provider = DiagnosticProvider(bridge)

    def errori(valore):
        doc = ("streams:\n"
               "  - stream_id: s1\n"
               "    onset: 0.0\n"
               "    duration: 10.0\n"
               "    sample: f.wav\n"
               f"    density: {valore}\n")
        return [d for d in provider.get_diagnostics(doc)
                if d.range.start.line == 5 and d.severity == 1]

    assert len(errori(0)) == 1
    assert len(errori(-5)) == 1
    assert errori(density.min_val) == []
    assert errori(50000) == []
    assert f'Range: ≥ {density.min_val}' in bridge.get_documentation(density)


def test_loop_units_match(pge):
    """Il vocabolario di `pointer.loop_unit` (PGE #222) e' ricopiato a mano.

    Prima di #222 non c'era niente da confrontare: «tutto cio' che non e'
    normalized» valeva assoluto. Ora un'unita' fuori da `LOOP_UNITS` ferma il
    render, e il LS la segnala, la completa e ne decide i bounds: un valore
    che il motore aggiunge e il LS no diventerebbe un errore rosso su YAML
    valido — il drift di #36 su `duration_unit`, spostato di un blocco.

    L'ordine conta: la prima grafia e' la canonica, ed e' il default che la
    completion propone per primo.
    """
    from granular_ls.loop_unit import LOOP_UNITS, LOOP_UNIT_DEFAULT
    engine_units = _loop_unit_literal('LOOP_UNITS')
    if engine_units is None:
        engine_lacks("engine precede LOOP_UNITS (PGE #222)")
    assert tuple(LOOP_UNITS) == tuple(engine_units)
    assert LOOP_UNIT_DEFAULT == engine_units[0]


def test_loop_unit_scope_match(pge):
    """Le chiavi che `loop_unit` interpreta sono le posizioni dei bounds.

    `_check_pointer_param_bounds`, l'hover e i semantic token applicano la
    stessa unita' a queste quattro chiavi. Se il motore ne aggiungesse una (o
    togliesse `start`), il LS la misurerebbe nella scala sbagliata.
    """
    from granular_ls.loop_unit import LOOP_UNIT_SCOPE
    # Pubblico da PGE #246, privato prima: si prova in quest'ordine.
    engine_scope = _loop_unit_literal('LOOP_UNIT_SCOPE', '_LOOP_UNIT_SCOPE')
    if engine_scope is None:
        engine_lacks("engine precede LOOP_UNIT_SCOPE (PGE #222)")
    assert tuple(LOOP_UNIT_SCOPE) == tuple(engine_scope)


def test_loop_unit_non_eredita_piu_da_time_mode(pge):
    """La premessa di tutto il lato LS di #222, letta nel metodo che la fa.

    `_get_effective_unit_mode` era un mirror verbatim di
    `params.get('loop_unit') or config.time_mode`: se quella riga tornasse
    nel motore, il LS misurerebbe di nuovo in secondi posizioni che il motore
    scala. Si guarda il corpo di `_pre_normalize_loop_params` senza i
    docstring — dove `time_mode` resta nominato per spiegare perche' no.
    """
    import ast

    tree = None
    for relpath in ('pge/controllers/pointer_controller.py',
                    'controllers/pointer_controller.py'):
        path = Path(PGE_SRC) / relpath
        if path.exists():
            tree = ast.parse(path.read_text(encoding='utf-8'))
            break
    if tree is None:
        engine_lacks("pointer_controller.py non trovato in questo checkout")
    metodo = next((n for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef)
                   and n.name == '_pre_normalize_loop_params'), None)
    if metodo is None:
        engine_lacks("engine senza _pre_normalize_loop_params")
    nomi = {n.attr for n in ast.walk(metodo) if isinstance(n, ast.Attribute)}
    nomi |= {n.id for n in ast.walk(metodo) if isinstance(n, ast.Name)}
    assert 'time_mode' not in nomi, (
        "_pre_normalize_loop_params legge di nuovo time_mode: l'unita' delle "
        "posizioni nel sample non e' piu' indipendente")


def test_milliseconds_factor_matches(pge):
    """Il fattore di conversione dei millisecondi è ricopiato: se PGE lo cambia,
    i bound in ms del LS scivolano di un ordine di grandezza senza dirlo."""
    from granular_ls.providers.diagnostic_provider import (
        _GRAIN_DURATION_UNIT_SECONDS,
    )
    from granular_ls.schema_bridge import _import_pge_module
    factor = getattr(
        _import_pge_module('shared.constants'), 'SECONDS_PER_MILLISECOND', None)
    if factor is None:
        engine_lacks("engine precede SECONDS_PER_MILLISECOND")
    assert _GRAIN_DURATION_UNIT_SECONDS['milliseconds'] == factor


def test_output_sr_matches(pge):
    """`_OUTPUT_SR` è una costante del motore ricopiata a mano, e da essa
    dipendono tutti i conti sulla durata del grano: il fattore di `samples`,
    il minimo in ogni unità, i tetti nei messaggi. Se PGE cambia sample rate
    e questo numero resta indietro, il LS misura durate in un'unità che il
    motore non usa più — senza dirlo."""
    from granular_ls.providers.diagnostic_provider import _OUTPUT_SR
    from granular_ls.schema_bridge import _import_pge_module
    engine_sr = getattr(
        _import_pge_module('shared.constants'), 'DEFAULT_OUTPUT_SR', None)
    if engine_sr is None:
        engine_lacks("engine precede DEFAULT_OUTPUT_SR")
    assert _OUTPUT_SR == engine_sr


def test_grain_duration_min_e_un_campione(pge):
    """Il motore **sostituisce** il minimo di `grain_duration` col campione.

    `parse_parameter` chiama `get_parameter_definition(..., output_sr=...)`, e
    `output_sr` arriva da `StreamContext`, dove è una costante globale del
    motore e non una chiave dello YAML: l'override è quindi sempre in vigore,
    e il `min_val` del registro non è mai quello applicato. È la premessa di
    `_ENGINE_MIN_OVERRIDES`, e se il motore la togliesse il LS diventerebbe
    più permissivo del motore senza accorgersene.
    """
    from granular_ls.providers.diagnostic_provider import (
        _ENGINE_MIN_OVERRIDES, _OUTPUT_SR,
    )
    from granular_ls.schema_bridge import _import_pge_module

    definizioni = _import_pge_module('parameters.parameter_definitions')
    get_bounds = getattr(definizioni, 'get_parameter_definition', None)
    if get_bounds is None:
        engine_lacks("engine senza get_parameter_definition")

    dichiarato = get_bounds('grain_duration')
    applicato = get_bounds('grain_duration', output_sr=_OUTPUT_SR)

    assert applicato.min_val == 1.0 / _OUTPUT_SR
    assert applicato.min_val < dichiarato.min_val, (
        "l'override non abbassa più il minimo: se il registro è sceso sotto "
        "il campione, _ENGINE_MIN_OVERRIDES ora allarga invece di stringere"
    )
    assert _ENGINE_MIN_OVERRIDES['grain.duration'] == applicato.min_val
    assert applicato.max_val == dichiarato.max_val


def test_non_seconds_units_all_have_a_factor(pge):
    """Ogni unità non-secondi dev'essere convertibile: una nuova unità che PGE
    aggiunge senza fattore qui produrrebbe bound in secondi su valori che
    secondi non sono."""
    from granular_ls.providers.diagnostic_provider import (
        _GRAIN_DURATION_UNITS, _GRAIN_DURATION_UNIT_SECONDS,
        _GRAIN_DURATION_UNIT_LABELS,
    )
    non_seconds = set(_GRAIN_DURATION_UNITS) - {'seconds'}
    assert non_seconds <= set(_GRAIN_DURATION_UNIT_SECONDS)
    assert non_seconds <= set(_GRAIN_DURATION_UNIT_LABELS)


# =============================================================================
# Stream context keys (StreamContext + StreamConfig + flag Generator)
# =============================================================================

def test_le_chiavi_scalate_dall_unita(pge):
    """`duration_unit` scala `duration` e `duration_range`, il range se assoluto.

    `_pre_normalize_grain_params` porta in secondi le chiavi nell'unita'
    dichiarata, e il parser le valida poi ciascuna coi suoi bound. Il language
    server converte i bound delle stesse chiavi (`_check_grain_duration_unit`),
    e da PGE #267 lascia fuori il range relativo, che e' una frazione della
    base: se il motore smettesse di scalarne una, ne aggiungesse una terza o
    cambiasse la regola del range, qui i due lati si direbbero cose diverse.

    Prima era una regex sul sorgente, e #267 l'ha rotta proprio come doveva:
    la tupla fissa e' diventata una scelta. Ora il metodo vero si esegue e si
    guarda che cosa sposta; la sola cosa letta dal sorgente e' l'insieme delle
    chiavi che il metodo nomina, perche' una terza chiave scalata non si
    vedrebbe da un dizionario di prova che non la contiene.
    """
    import ast

    pre_normalize = _load_pre_normalize_grain_params()

    def scalate(grain):
        dopo = pre_normalize({'grain': dict(grain)})['grain']
        return {k for k in grain if dopo[k] != grain[k]}

    grain = {'duration_unit': 'milliseconds', 'duration': 50,
             'duration_range': 5}
    assert scalate(grain) == {'duration', 'duration_range'}
    assert scalate({**grain, 'duration_range_unit': 'absolute'}) == {
        'duration', 'duration_range'}
    assert scalate({**grain, 'duration_range_unit': 'relative'}) == {
        'duration'}

    fn, _ = _pre_normalize_grain_params_ast()
    nominate = {
        elt.value
        for node in ast.walk(fn) if isinstance(node, ast.Tuple)
        for elt in node.elts
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
    }
    assert nominate == {'duration', 'duration_range'}, (
        "le chiavi scalate da grain.duration_unit non sono piu' quelle che "
        "_check_grain_duration_unit converte")


def test_bound_del_range_di_grain_duration(pge):
    """`grain.duration_range` porta i bound del range del padre.

    È la premessa della conversione: il LS divide per il fattore dell'unità i
    bound di `grain.duration_range`, non quelli di `grain.duration`, perché il
    motore valida il range contro `min_range`/`max_range`. Se il bridge
    smettesse di risolverli, dividerebbe i numeri sbagliati.
    """
    from granular_ls.schema_bridge import SchemaBridge

    bridge = SchemaBridge.from_python_path(PGE_SRC)
    per_path = {p.yaml_path: p for p in bridge.get_all_parameters()}
    base = per_path.get('grain.duration')
    rng = per_path.get('grain.duration_range')
    if base is None or rng is None:
        engine_lacks("engine senza grain.duration/duration_range nello schema")
    assert (rng.min_val, rng.max_val) == (base.min_range, base.max_range)


def test_stream_context_keys_match(pge):
    from granular_ls.schema_bridge import SchemaBridge
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    ls_keys = set(bridge.get_stream_context_keys())
    pge_keys = set(pge.expected_stream_keys)
    assert ls_keys == pge_keys, (
        f"Drift stream context keys: solo-LS={ls_keys - pge_keys}, "
        f"solo-PGE={pge_keys - ls_keys}"
    )


# =============================================================================
# Fedeltà dello snapshot: la modalità distribuzione (.vsix) non deve perdere
# superficie rispetto alla modalità --src.
# =============================================================================

def test_snapshot_roundtrip_preserves_surface(pge):
    import os
    import tempfile
    from granular_ls.schema_bridge import SchemaBridge

    src_bridge = SchemaBridge.from_python_path(PGE_SRC)
    snap = src_bridge.generate_snapshot()
    fd, path = tempfile.mkstemp(suffix='.json')
    try:
        with os.fdopen(fd, 'w') as fh:
            fh.write(snap)
        snap_bridge = SchemaBridge.from_snapshot(path)
    finally:
        os.unlink(path)

    for getter in ('get_deviation_probability_keys', 'get_stream_context_keys',
                   'get_grain_envelope_names', 'get_distribution_modes',
                   'get_range_anchors', 'get_range_units'):
        assert set(getattr(snap_bridge, getter)()) == set(getattr(src_bridge, getter)()), (
            f"Lo snapshot perde superficie su {getter}()"
        )
    # PGE #267: il legame fra una chiave `_range_unit` e i suoi due parametri.
    def legami(bridge):
        return {(l.unit_path, l.base.name, l.range.name)
                for l in bridge.get_range_unit_bindings()}
    assert legami(snap_bridge) == legami(src_bridge)
    assert (snap_bridge.get_relative_range_bounds()
            == src_bridge.get_relative_range_bounds())
    # Regressione del bug snapshot: le deviation_probability keys non devono essere vuote.
    assert snap_bridge.get_deviation_probability_keys()


# =============================================================================
# grain.read_direction: il mirror decide come il motore (PGE #207)
# =============================================================================
#
# `granular_ls/read_direction.py` replica a mano la semantica della chiave —
# dominio a due valori, `step` imposto, guard sulle macro-forme — e i bound dei
# costruttori del registro delle distribuzioni temporali. Il motore quei bound
# li applica costruendo; il LS non ha niente da costruire, quindi li ricopia.
# È il punto del modulo che può divergere in silenzio, e questo test è il posto
# che se ne accorge: stessa domanda ai due lati, stessa risposta attesa.
#
# Il confronto è accetta/rifiuta, non sul messaggio: gli hint sono scritti per
# due superfici diverse (un errore di render, una diagnostica nell'editor) e
# pretenderli identici legherebbe il LS a una stringa del motore.

READ_DIRECTION_CORPUS = [
    # scalari, compresi i casi che i soli bounds [-1, 1] non distinguono
    1, -1, 1.0, -1.0, 0, 0.5, -0.5, 2, -2, None, True, False, 'avanti',
    [], {}, 10 ** 400,
    # envelope come lista di breakpoint
    [[0, 1], [12, -1]], [[0, 1], [12, 0.5]], [[0, 1]],
    [[0, 1, 'step'], [12, -1]], [[0, 1, 'linear'], [12, -1]],
    # dict {points, type}
    {'points': [[0, 1], [12, -1]]},
    {'type': 'step', 'points': [[0, 1], [12, -1]]},
    {'type': 'linear', 'points': [[0, 1], [12, -1]]},
    {'type': 'step'},
    {'points': [[0, 1], [12, -1]], 'time_unit': 'normalized'},
    # forma dict per-punto
    [{'t': 0, 'v': 1}, {'t': 5, 'v': -1}],
    [{'t': 'x', 'v': 1}],
    [{'t': 0, 'v': 1, 'type': 'linear'}],
    # BP group
    [[[0, 1], [5, -1]], 'step'], [[[0, 1], [5, -1]], 'linear'],
    [[[0, 1]], 'step'], [[], 'step'],
    # formato compatto: arità, segno, percentuali del pattern
    [[[0, 1], [50, -1]], 2.0, 2],
    [[[0, 1], [50, -1]], 2.0, 2, 'step'],
    [[[0, 1], [50, -1]], 2.0, 2, 'linear'],
    [[[0, 1], [50, -1]], 2.0, 0],
    [[[0, 1], [50, -1]], 2.0, True],
    [[[0, 1], [50, -1]], True, 2],
    [[[0, 1], [50, -1]], 0, 2],
    [[[0, 1], [50, -1]], float('inf'), 2],
    [[[0, 1], [50, -1]], float('-inf'), 2],
    [[[0, 1], [50, -1]], float('nan'), 2],
    [[[0, 1], [150, -1]], 2.0, 2],
    [[[0, 1], [-10, -1]], 2.0, 2],
    [[[100, 1], [0, -1]], 2.0, 2],
    [[[50, 1], [50, -1]], 2.0, 2],
    [[], 2.0, 2],
    [[[[0, 1], [5, -1]], 'step'], 2.0, 2],
    # distribuzione temporale: nomi e bound dei costruttori
    [[[0, 1], [50, -1]], 2.0, 2, 'step', 'exponential'],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', 'geo'],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', 'bogus'],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', None],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 'bogus'}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 5}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'ratio': 1.5}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 'geometric', 'ratio': 0}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 'geometric', 'ratio': 1.5}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 'exponential', 'rate': 0}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 'exponential', 'rate': 2}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 'exponential', 'ratio': 2}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 'logarithmic', 'base': 1}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 'logarithmic', 'base': 2}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 'power', 'exponent': 'x'}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', {'type': 'power', 'exponent': 2}],
    [[[0, 1], [50, -1]], 2.0, 2, 'step', 'linear', True],
    # liste miste
    [[0, 1], [[[0, 1], [50, -1]], 5.0, 2]],
    [[0, 1], [[[0, 1], [50, -1]], 5.0, 2, 'linear']],
]


@pytest.mark.parametrize('raw', READ_DIRECTION_CORPUS,
                         ids=lambda v: repr(v)[:60])
def test_read_direction_mirror_matches_engine(pge, raw, tmp_path, monkeypatch):
    """Il mirror rifiuta esattamente i corpi che il motore rifiuta.

    **La strada e' quella del motore, non meta'.** Fino alla PGE #211 i guard
    sulla forma — arita' del gruppo, cicli e percentuali del formato compatto,
    distribuzione temporale — stavano dentro `normalize_read_direction`, e
    chiedere solo a lei bastava. La #211 li ha spostati in `EnvelopeBuilder`,
    perche' non erano semantica del verso ma del formato envelope, e li' li
    attraversa ogni chiave: da allora `normalize` accetta quei corpi e a
    rifiutarli e' il builder, piu' avanti. Questo patto chiedeva ancora alla
    sola `normalize`, quindi misurava meta' del motore e accusava il mirror di
    diciannove falsi rossi che falsi non erano.

    Il discriminante fra le due strade e' del motore, non nostro: `normalize`
    torna un **float** per uno scalare e un **dict** per ogni forma envelope
    (vedi il suo docstring), e solo il dict arriva a `create_scaled_envelope`.
    Uno scalare non passa mai dal builder, quindi mandarcelo qui direbbe che
    il motore rifiuta `1`, che e' il verso in avanti.
    """
    from granular_ls.read_direction import check_read_direction
    from granular_ls.schema_bridge import _import_pge_module

    try:
        normalize = _import_pge_module(
            'parameters.read_direction').normalize_read_direction
        create_scaled_envelope = _import_pge_module(
            'envelopes.envelope').create_scaled_envelope
    except Exception:
        engine_lacks("engine precede grain.read_direction (PGE #207 non ancora "
                    "in questo checkout)")

    eccezioni = _import_pge_module('shared.exceptions')
    monkeypatch.chdir(tmp_path)  # il logger del builder scrive in logs/

    try:
        value = normalize(raw)
        if isinstance(value, dict):
            create_scaled_envelope(value, 10.0, 'absolute')
        motore_rifiuta = False
    except (eccezioni.InvalidFieldValueError, eccezioni.ParameterBoundError):
        motore_rifiuta = True

    ls_rifiuta = check_read_direction(raw) is not None

    assert ls_rifiuta == motore_rifiuta, (
        f"Drift su {raw!r}: motore "
        f"{'rifiuta' if motore_rifiuta else 'accetta'}, "
        f"LS {'rifiuta' if ls_rifiuta else 'accetta'}"
    )


# La coppia che trabocca sotto `grain.read_direction`: il motore valida il
# corpo intero in `normalize_read_direction` e trabocca solo dopo, costruendo
# l'envelope. Qui si percorre la stessa strada, e si confronta anche *quale*
# errore arriva per primo — con un verso sbagliato piu' avanti nella lista e'
# quello, non la coppia.
_CICLO_RD = [[0, 1], [100, -1]]

READ_DIRECTION_OVERFLOW_CORPUS = [
    ([_CICLO_RD, 10.0, 400, 'step', {'type': 'geometric', 'ratio': 10}], 'overflow'),
    ([_CICLO_RD, 10.0, 309, 'step', {'type': 'geometric', 'ratio': 10}], None),
    ([_CICLO_RD, 10.0, 309, 'step', {'type': 'geometric', 'ratio': 10.0}], 'overflow'),
    ({'points': [_CICLO_RD, 10.0, 400, 'step', {'type': 'geometric', 'ratio': 10}]},
     'overflow'),
    ([[0, 1], [_CICLO_RD, 20.0, 400, 'step', {'type': 'power', 'exponent': 150.0}]],
     'overflow'),
    ([_CICLO_RD, 10.0, 4, 'step', {'type': 'power', 'exponent': float('nan')}],
     'overflow'),
    ([[_CICLO_RD, 10.0, 400, 'step', {'type': 'geometric', 'ratio': 10}], [20, 0.5]],
     'valore'),
]


@pytest.mark.parametrize('raw, atteso', READ_DIRECTION_OVERFLOW_CORPUS,
                         ids=lambda v: repr(v)[:50])
def test_read_direction_overflow_come_il_motore(pge, raw, atteso, tmp_path,
                                               monkeypatch):
    from granular_ls.read_direction import check_read_direction
    from granular_ls.schema_bridge import _import_pge_module

    try:
        normalize = _import_pge_module(
            'parameters.read_direction').normalize_read_direction
        create_scaled_envelope = _import_pge_module(
            'envelopes.envelope').create_scaled_envelope
    except Exception:
        engine_lacks("engine senza read_direction o Envelope importabili")

    eccezioni = _import_pge_module('shared.exceptions')
    monkeypatch.chdir(tmp_path)  # il logger del builder scrive in logs/

    try:
        create_scaled_envelope(normalize(raw), 10.0, 'absolute')
        motore = None
    except eccezioni.ParameterBoundError:
        motore = 'overflow'
    except eccezioni.InvalidFieldValueError:
        motore = 'valore'

    issue = check_read_direction(raw)
    if issue is None:
        ls = None
    else:
        # La frase dell'errore della distribuzione, con o senza la diagnosi
        # della coppia: un parametro `.nan` non la porta (PGE #219).
        ls = ('overflow' if 'il risultato non è un numero finito' in issue.hint
              else 'valore')

    assert motore == atteso, f"il motore non da' piu' {atteso!r} su {raw!r}"
    assert ls == motore


def test_read_direction_in_schema_bridge(pge):
    """La chiave arriva dal bridge con i metadati che la issue prevedeva."""
    from granular_ls.schema_bridge import SchemaBridge
    from granular_ls.read_direction import READ_DIRECTION_PATH

    bridge = SchemaBridge.from_python_path(PGE_SRC)
    param = next((p for p in bridge.get_all_parameters()
                  if p.yaml_path == READ_DIRECTION_PATH), None)
    if param is None:
        engine_lacks("engine precede grain.read_direction (PGE #207)")

    assert param.exclusive_group == 'grain_direction'
    assert (param.min_val, param.max_val) == (-1, 1)
    assert param.variation_mode == 'negate'
    # La chiave deviation_probability e' propria: 'reverse' resta legata alla
    # sua, quindi un vecchio deviation_probability non ribalta read_direction.
    assert 'read_direction' in bridge.get_deviation_probability_keys()


# =============================================================================
# grain.reverse con un valore (issue PGE-ls #56)
# =============================================================================
#
# Il motore vuole `grain.reverse` vuota e rifiuta qualunque valore in
# `Stream._init_grain_reverse`, dopo aver rifiutato la coppia con
# `read_direction`. Il bridge la espone con bound `[0, 1]`, e i controlli
# generici la trattavano come un numero qualsiasi: il corpus e' la tabella
# della issue, piu' le grafie del null e le forme che la chiave non costruisce
# mai. Si confronta *quale* campo nomina il primo errore, non solo se c'e', e
# si pretende che il language server non ne aggiunga altri.

def _load_init_grain_reverse():
    """`Stream._init_grain_reverse`, il metodo vero, senza importare stream.py.

    `core/stream.py` importa numpy e soundfile; il metodo usa solo
    `InvalidFieldValueError` e `READ_DIRECTION_FIELD`, che vivono in moduli
    importabili senza. Stessa estrazione di `_load_pre_normalize_grain_params`.
    """
    import ast
    from granular_ls.schema_bridge import _import_pge_module

    relpath = next((r for r in ('pge/core/stream.py', 'core/stream.py')
                    if (Path(PGE_SRC) / r).exists()), None)
    if relpath is None:
        engine_lacks("core/stream.py non trovato in questo checkout")
    sorgente = Path(PGE_SRC) / relpath
    tree = ast.parse(sorgente.read_text(encoding='utf-8'))
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef)
               and n.name == '_init_grain_reverse'), None)
    if fn is None:
        engine_lacks("engine senza Stream._init_grain_reverse")
    try:
        read_direction_field = _import_pge_module(
            'parameters.read_direction').READ_DIRECTION_FIELD
    except Exception:
        engine_lacks("engine precede grain.read_direction (PGE #207)")

    namespace = {
        'InvalidFieldValueError': _import_pge_module(
            'shared.exceptions').InvalidFieldValueError,
        'READ_DIRECTION_FIELD': read_direction_field,
    }
    modulo = ast.Module(body=[fn], type_ignores=[])
    ast.fix_missing_locations(modulo)
    exec(compile(modulo, str(sorgente), 'exec'), namespace)
    grezza = namespace['_init_grain_reverse']

    class _Stream:
        stream_id = 's1'

    return lambda params: grezza(_Stream(), params)


def _engine_grain_direction_field(stream: dict):
    """Il campo che il motore nomina rifiutando il verso, o None se accetta.

    Davanti c'e' il `Generator`, che valuta le espressioni su tutto lo YAML:
    `(1)` arriva come `1`, ed e' un valore come un altro.
    """
    from granular_ls.schema_bridge import _import_pge_module

    evaluate, _ = _load_eval_math_expressions()
    init_grain_reverse = _load_init_grain_reverse()
    errore = _import_pge_module('shared.exceptions').InvalidFieldValueError
    try:
        init_grain_reverse(evaluate(stream))
    except errore as err:
        return err.field
    return None


GRAIN_REVERSE_CORPUS = [
    # la chiave vuota e le grafie del null: il verso forzato all'indietro
    'reverse:',
    'reverse: null',
    'reverse: ~',
    # la tabella della issue
    'reverse: 1',
    'reverse: true',
    'reverse: false',
    'reverse: auto',
    'reverse: 5',
    'reverse: [[0, 0], [10, 5]]',
    'reverse: [[0, 0], [10, 1]]',
    # le altre grafie di un valore
    'reverse: 0',
    "reverse: 'auto'",
    "reverse: ''",
    'reverse: "1"',
    'reverse: (1)',
    'reverse: []',
    'reverse: {points: [[0, 0], [10, 1]]}',
    'reverse: [[[0, 0], [1, 1]], bogus]',
    'reverse:\n  - [0, 0]\n  - [10, 5]',
    # con read_direction accanto parla la coppia, prima del valore
    'reverse:\nread_direction: 1',
    'reverse: 1\nread_direction: 1',
    'reverse: 1\nread_direction: 0',
]


@pytest.mark.parametrize('righe', GRAIN_REVERSE_CORPUS,
                         ids=lambda v: v.replace('\n', ' | '))
def test_grain_reverse_mirror_matches_engine(pge, righe):
    import yaml as pyyaml
    from granular_ls.providers.diagnostic_provider import DiagnosticProvider
    from granular_ls.read_direction import (
        READ_DIRECTION_PATH, REVERSE_PATH, REVERSE_VALUE_HINT,
    )
    from granular_ls.schema_bridge import SchemaBridge
    from lsprotocol.types import DiagnosticSeverity

    grain = ''.join(f"      {r}\n" for r in righe.split('\n'))
    testo = ("streams:\n  - stream_id: s1\n    onset: 0.0\n"
             "    duration: 10.0\n    sample: f.wav\n    grain:\n" + grain)

    motore = _engine_grain_direction_field(
        pyyaml.safe_load(testo)['streams'][0])

    bridge = SchemaBridge.from_python_path(PGE_SRC)
    errori = [d for d in DiagnosticProvider(bridge).get_diagnostics(testo)
              if d.severity == DiagnosticSeverity.Error]
    # Per il testo e non per il path in testa: anche il vecchio «'grain.reverse':
    # valore 5.0 fuori range [0, 1]» cominciava cosi'.
    if any('grain_direction' in d.message for d in errori):
        ls = READ_DIRECTION_PATH
    elif any(REVERSE_VALUE_HINT in d.message for d in errori):
        ls = REVERSE_PATH
    else:
        ls = None

    assert ls == motore, (
        f"Drift su {righe!r}: il motore nomina {motore!r}, il language "
        f"server {ls!r}"
    )
    # Al posto dei controlli generici, non accanto: un errore per la chiave,
    # due per la coppia (una riga ciascuna), nessuno dove il motore accetta.
    atteso = {None: 0, REVERSE_PATH: 1, READ_DIRECTION_PATH: 2}[motore]
    assert len(errori) == atteso, [d.message for d in errori]


def test_grain_reverse_hint_ha_il_testo_del_motore(pge):
    """Chi legge la diagnostica e poi l'errore di render riconosce lo stesso
    problema: la prima frase del suggerimento e' quella del motore."""
    from granular_ls.read_direction import REVERSE_PATH, REVERSE_VALUE_HINT
    from granular_ls.schema_bridge import _import_pge_module

    init_grain_reverse = _load_init_grain_reverse()
    errore = _import_pge_module('shared.exceptions').InvalidFieldValueError
    with pytest.raises(errore) as info:
        init_grain_reverse({'grain': {'reverse': 1}})

    assert info.value.field == REVERSE_PATH
    prima_riga = info.value.hint.split('\n')[0]
    assert REVERSE_VALUE_HINT.startswith(prima_riga)


def test_time_distribution_names_match(pge):
    """I nomi replicati sono quelli del registro, alias compresi."""
    from granular_ls.read_direction import TIME_DISTRIBUTION_NAMES
    from granular_ls.schema_bridge import _import_pge_module

    factory = _import_pge_module(
        'envelopes.time_distribution').TimeDistributionFactory
    assert set(TIME_DISTRIBUTION_NAMES) == set(factory._DISTRIBUTIONS)


# =============================================================================
# La coppia (parametro, n_reps) che trabocca (PGE #212, issue #45)
# =============================================================================
#
# `time_distributions.check_time_distribution` non stima la soglia: rifà le
# operazioni del motore sugli stessi tipi, quindi i due lati devono rifiutare
# esattamente gli stessi `n_reps` — senza la banda di tolleranza che un mirror
# in un altro linguaggio deve accettare. Il bordo si cerca sul motore per
# bisezione e si confronta su una finestra attorno: abbastanza larga da
# contenere i due tratti che precedono il trabocco del peso, il
# `ZeroDivisionError` di `geometric` e la somma dei pesi di `exponential` e
# `power` che esce dai float (PGE #219). Errori tutti e due: il secondo era un
# collasso muto fino a #219, e lo specchio lo dichiarava non-errore.

# (spec, n_reps oltre il bordo). Le grafie int e float dello stesso numero
# stanno entrambe: e' l'unico punto dove il motore le distingue.
OVERFLOW_PROBES = [
    ('geometric', 2000),
    ({'type': 'geometric', 'ratio': 10}, 400),
    ({'type': 'geometric', 'ratio': 10.0}, 400),
    ({'type': 'geo', 'ratio': 2}, 1100),
    ({'type': 'geometric', 'ratio': 2.0}, 1100),
    ({'type': 'geometric', 'ratio': 1.1}, 8000),
    ({'type': 'exponential', 'rate': 0.5}, 1100),
    ({'type': 'exp', 'rate': 0.9}, 7000),
    # verso 1 la somma trabocca molto prima del peso: 458 cicli a 0.99
    ({'type': 'exponential', 'rate': 0.99}, 80000),
    ({'type': 'power', 'exponent': 150.0}, 200),
    ({'type': 'power', 'exponent': 100.5}, 1200),
    # un `rate` intero fuori dai float: il motore trabocca da `n_reps: 2`
    ({'type': 'exponential', 'rate': 10 ** 400}, 2),
]


def _engine_rejects(factory, spec, n_reps) -> bool:
    """True se il motore non costruisce la distribuzione per questo `n_reps`.

    Qualunque eccezione, non solo `ParameterBoundError`: nel tratto che
    precede il bordo `geometric` alza un `ZeroDivisionError` nudo, e il render
    fallisce lo stesso.
    """
    try:
        factory.create(spec).calculate_distribution(10.0, n_reps)
    except Exception:
        return True
    return False


def _ls_rejects(spec, n_reps) -> bool:
    from granular_ls.time_distributions import check_time_distribution
    issue = check_time_distribution(spec, n_reps)
    return issue is not None and issue.kind == 'overflow'


@pytest.mark.parametrize('spec, oltre', OVERFLOW_PROBES,
                         ids=lambda v: repr(v)[:40])
def test_overflow_bordo_coincide_col_motore(pge, spec, oltre):
    from granular_ls.schema_bridge import _import_pge_module

    factory = _import_pge_module(
        'envelopes.time_distribution').TimeDistributionFactory

    # Il sondaggio stesso: se la sonda non trabocca piu', va aggiornata, non
    # confrontata su una finestra dove non succede niente.
    assert _engine_rejects(factory, spec, oltre), \
        f"il motore non rifiuta piu' {spec!r} a n_reps={oltre}"

    basso, alto = 1, oltre  # il motore accetta `basso`, rifiuta `alto`
    while alto - basso > 1:
        medio = (basso + alto) // 2
        if _engine_rejects(factory, spec, medio):
            alto = medio
        else:
            basso = medio

    for n_reps in range(max(1, alto - 40), alto + 4):
        motore = _engine_rejects(factory, spec, n_reps)
        assert _ls_rejects(spec, n_reps) == motore, (
            f"{spec!r} a n_reps={n_reps}: il motore "
            f"{'rifiuta' if motore else 'accetta'}, il language server no"
        )


@pytest.mark.parametrize('spec', [
    {'type': 'power', 'exponent': 150},
    {'type': 'exponential', 'rate': 2},
    {'type': 'geometric', 'ratio': 0.5},
    'logarithmic', 'linear',
], ids=repr)
def test_overflow_cio_che_non_trabocca_mai(pge, spec):
    """Le grafie per cui il motore non ha soglia: nessun rifiuto su entrambi."""
    from granular_ls.schema_bridge import _import_pge_module

    factory = _import_pge_module(
        'envelopes.time_distribution').TimeDistributionFactory
    for n_reps in (1, 2, 400, 1100, 3000):
        assert not _engine_rejects(factory, spec, n_reps)
        assert not _ls_rejects(spec, n_reps)


@pytest.mark.parametrize('spec, n_reps', [
    ({'type': 'geometric', 'ratio': 10}, 400),
    ('geometric', 2000),
    ({'type': 'exponential', 'rate': 0.5}, 1100),
    ({'type': 'power', 'exponent': 150.0}, 200),
    ({'type': 'exponential', 'rate': 10 ** 400}, 2),
], ids=lambda v: repr(v)[:40])
def test_overflow_la_coppia_e_quella_che_nomina_il_motore(pge, spec, n_reps):
    """Parametro, valore e formula del messaggio sono quelli dell'errore del
    motore: chi legge la diagnostica e poi il render deve riconoscerli."""
    from granular_ls.schema_bridge import _import_pge_module
    from granular_ls.time_distributions import check_time_distribution

    modulo = _import_pge_module('envelopes.time_distribution')
    bound_error = _import_pge_module('shared.exceptions').ParameterBoundError

    with pytest.raises(bound_error) as preso:
        modulo.TimeDistributionFactory.create(spec).calculate_distribution(
            10.0, n_reps)
    errore = preso.value

    issue = check_time_distribution(spec, n_reps)
    assert issue.param == errore.param_name
    assert issue.param_value == errore.value
    assert issue.formula in errore.hint


# `.nan` e `.inf` passano i bound dei costruttori — i confronti con `nan` sono
# tutti falsi, `inf` li passa per definizione — e da PGE #219 il motore li
# prende sulla somma dei pesi. Il criterio e' la somma, non il parametro:
# `base: .inf` e `rate: .inf` danno una somma finita e rendono. E a un ciclo
# solo il primo peso di `exponential` e `power` vale 1 anche su `nan`.
_NAN, _INF = float('nan'), float('inf')

NON_FINITE_PROBES = [
    {'type': 'exponential', 'rate': _NAN},
    {'type': 'exponential', 'rate': _INF},
    {'type': 'exponential', 'rate': -_INF},
    {'type': 'geometric', 'ratio': _NAN},
    {'type': 'geometric', 'ratio': _INF},
    {'type': 'geometric', 'ratio': -_INF},
    {'type': 'logarithmic', 'base': _NAN},
    {'type': 'logarithmic', 'base': _INF},
    {'type': 'logarithmic', 'base': -_INF},
    {'type': 'power', 'exponent': _NAN},
    {'type': 'power', 'exponent': _INF},
    {'type': 'power', 'exponent': -_INF},
]


@pytest.mark.parametrize('spec', NON_FINITE_PROBES, ids=repr)
def test_parametri_non_finiti_come_il_motore(pge, spec):
    """Stesso verdetto, e dove il motore alza l'errore della somma la stessa
    diagnosi: la coppia (parametro, n_reps) solo se il valore e' finito."""
    from granular_ls.schema_bridge import _import_pge_module
    from granular_ls.time_distributions import (
        check_time_distribution, describe_issue,
    )

    factory = _import_pge_module(
        'envelopes.time_distribution').TimeDistributionFactory
    bound_error = _import_pge_module('shared.exceptions').ParameterBoundError

    for n_reps in (1, 2, 3, 50):
        try:
            factory.create(spec).calculate_distribution(10.0, n_reps)
            errore = None
        except Exception as e:
            errore = e
        issue = check_time_distribution(spec, n_reps)

        assert (issue is not None) == (errore is not None), (
            f"{spec!r} a n_reps={n_reps}: il motore "
            f"{'rifiuta' if errore else 'accetta'}, il language server no")
        # L'errore della somma si riconosce dalla forma, non dalla frase: un
        # hint e nessun bound, perche' la coppia non si stampa come [min, max].
        # `-inf` cade prima, sui bound del costruttore, ed e' anch'esso un
        # `ParameterBoundError`, ma col suo `min_bound`.
        somma = (isinstance(errore, bound_error) and errore.hint is not None
                 and errore.min_bound is None and errore.max_bound is None)
        assert (issue is not None and issue.kind == 'overflow') == somma, (
            spec, n_reps)
        if not somma:
            continue
        assert issue.param == errore.param_name
        assert issue.formula in errore.hint
        assert (('coppia a esplodere' in describe_issue(issue))
                == ('coppia a esplodere' in errore.hint)), (spec, n_reps)


def test_overflow_rimedi_come_il_motore(pge):
    """I rimedi per parametro (PGE #216) sono quelli del motore."""
    from granular_ls.schema_bridge import _import_pge_module
    from granular_ls.time_distributions import OVERFLOW_REMEDIES

    modulo = _import_pge_module('envelopes.time_distribution')
    rimedi = getattr(modulo, '_RIMEDI_OVERFLOW', None)
    if rimedi is None:
        engine_lacks("engine precede i rimedi per parametro (PGE #216)")
    assert OVERFLOW_REMEDIES == rimedi


# =============================================================================
# deviation_probability: il mirror decide come il motore (PGE #209)
# =============================================================================
#
# `granular_ls/deviation_probability.py` replica il criterio con cui il motore
# costruisce un envelope da quel corpo. Il rischio non è simmetrico: un mirror
# più permissivo tace su uno YAML che non renderà, un mirror più severo segnala
# uno YAML che rende — e quello è il modo peggiore in cui un language server
# può sbagliarsi. Il corpus tiene insieme le forme valide, quelle malformate, e
# i casi che distinguono questa chiave da `grain.read_direction`.
#
# Le stringhe che il `Generator` lascia intatte stanno qui: su quelle chiamare
# `create_gate` direttamente e' fedele, perche' l'evaluazione non le tocca.
# Quelle che invece trasforma — espressioni fra parentesi e stringhe numeriche
# — stanno in `EVALUATED_STRING_CORPUS`, che le fa passare prima dalla
# funzione vera del motore.

DEVIATION_PROBABILITY_CORPUS = [
    # scalari e le cinque scritture che disattivano (o no) la deviazione
    50, 0, 100, 150, -5, False, True, None, {},
    # forme valide
    [[0, 50], [10, 100]], [[0, 50]], [[0, 50, 'linear'], [10, 100]],
    {'points': [[0, 50], [10, 100]]}, {'points': [[0, 50]]},
    {'points': [[0, 50], [10, 100]], 'type': 'linear'},
    {'points': [[0, 50], [10, 100]], 'type': 'cubic'},
    {'points': [[0, 50], [10, 100]], 'type': 'step'},
    {'points': [[0, 50], [10, 100]], 'time_unit': 'normalized'},
    {'points': [[0, 50, 'linear'], [10, 100]]},
    [[[0, 50], [10, 100]], 'linear'],
    [{'t': 0, 'v': 50}, {'t': 10, 'v': 100}],
    [[[0, 50], [100, 100]], 10.0, 4],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear'],
    [[[0, 50], [100, 100]], 10.0, 4, None],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', 'linear', True],
    [[[0, 50], [100, 100]], 10.0, 1],
    [[[0, 50]], 10.0, 4],
    [[[0, 50, 'linear'], [100, 100]], 10.0, 4],
    [[0, 50], [[[0, 50], [100, 100]], 5.0, 2]],
    [[[[0, 50], [10, 100]], 'linear'], [20, 30]],
    # corpi che il motore rifiuta
    [], ['x'], {'punti': [[0, 50]]}, {'type': 'linear'}, [0, 50], [1, 2, 3],
    [[0, 50], 'x'], {'points': 'x'}, {'points': []}, {'points': [[0, 50], 'x']},
    [[0, 50], [10, 'x']], [['x', 50], [10, 100]],
    [[0, 50, 'bogus'], [10, 100]], [[[0, 50], [10, 100]], 'bogus'],
    {'points': [[0, 50], [10, 100]], 'type': 'bogus'},
    [[[0, 50]], 'linear'], [[[0, 50], [10, 100]], None],
    [[[0, 50], [100, 100]], 10.0, 0], [[[0, 50], [100, 100]], 0, 4],
    [[[0, 50], [100, 100]], 10.0, 4, 'bogus'],
    [[[0, 50], [100, 100]], 'x', 4], [[[0, 50], [100, 100]], 10.0, 'x'],
    [[[0, 50], [100, 100]], 10.0, 2.5], [[[0, 50], [100, 100]], 10.0, -3],
    [[[0, 'x'], [100, 100]], 10.0, 4], [['x', [100, 100]], 10.0, 4],
    [[], 10.0, 4], [[[0, 50, 'bogus'], [100, 100]], 10.0, 4],
    [{'t': 0}], [{'t': 'x', 'v': 50}], [{'t': 0, 'v': 50, 'type': 'bogus'}],
    [[[0, 50], [10, 100]]],
    # stringhe che l'evaluazione lascia intatte: il motore le vede come sono
    # scritte e le rifiuta, quindi la decisione torna al mirror.
    'abc', '', '1e3', 'true', '50%',
    [[0, 'abc'], [10, 100]], {'points': [[0, 'abc']]},
    # I guard sulla forma del ciclo. Questi quattro casi stavano qui sotto il
    # commento «li accetta questa chiave e read_direction no: i guard di PGE
    # #208 sono semantica del verso, non del formato envelope». Era vero fino
    # alla PGE #211, che li ha spostati in `EnvelopeBuilder` proprio perche'
    # NON erano semantica del verso: da li' valgono per ogni chiave, e il
    # motore li rifiuta anche qui.
    [[[0, 50], [150, 100]], 10.0, 4],
    [[[100, 50], [0, 100]], 10.0, 4],
    [[[0, 50], [100, 100]], 10.0, True],
    [[[0, 50], [100, 100]], True, 4],
    # `false` vale `0`, quindi cade sul segno e sull'arita' come ogni altro
    # zero: lo faceva anche prima della #211.
    [[[0, 50], [100, 100]], 10.0, False],
    [[[0, 50], [100, 100]], False, 4],
    # Un `end_time` non finito. Ogni confronto con `nan` e' falso, quindi un
    # guard scritto `end_time <= 0` lo lascia passare e il ciclo si espande in
    # breakpoint `nan`; `.inf` e `.nan` si scrivono nello YAML, quindi il caso
    # si raggiunge. Erano due silenzi su entrambe le chiavi.
    [[[0, 50], [100, 100]], float('inf'), 4],
    [[[0, 50], [100, 100]], float('-inf'), 4],
    [[[0, 50], [100, 100]], float('nan'), 4],
    [[0, -50], [10, 500]],
    # distribuzione temporale del ciclo
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', 'exp'],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', 'bogus'],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', None],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', {'type': 'geometric', 'ratio': 1.5}],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', {'type': 'geometric', 'ratio': 0}],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', {'type': 'exponential', 'rate': 0}],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', {'type': 'logarithmic', 'base': 1}],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', {'type': 'power', 'exponent': 2}],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', {'ratio': 1.5}],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', {'type': 5}],
    # la coppia (parametro, n_reps) che trabocca (PGE #212): il bordo dipende
    # dalla grafia, la somma dei pesi di `exponential` che esce dai float e' un
    # rifiuto da PGE #219, e il `ZeroDivisionError` di `geometric` lo era gia'
    [[[0, 50], [100, 100]], 10.0, 400, 'linear', {'type': 'geometric', 'ratio': 10}],
    [[[0, 50], [100, 100]], 10.0, 309, 'linear', {'type': 'geometric', 'ratio': 10}],
    [[[0, 50], [100, 100]], 10.0, 309, 'linear', {'type': 'geometric', 'ratio': 10.0}],
    [[[0, 50], [100, 100]], 10.0, 1023, 'linear', {'type': 'exponential', 'rate': 0.5}],
    [[[0, 50], [100, 100]], 10.0, 1024, 'linear', {'type': 'exponential', 'rate': 0.5}],
    [[[0, 50], [100, 100]], 10.0, 1025, 'linear', {'type': 'exponential', 'rate': 0.5}],
    [[[0, 50], [100, 100]], 10.0, 1749, 'linear', 'geometric'],
    # parametri non finiti (PGE #219): li prende la somma dei pesi, non i bound
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', {'type': 'power', 'exponent': float('nan')}],
    [[[0, 50], [100, 100]], 10.0, 1, 'linear', {'type': 'power', 'exponent': float('nan')}],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', {'type': 'exponential', 'rate': float('inf')}],
    [[[0, 50], [100, 100]], 10.0, 4, 'linear', {'type': 'geometric', 'ratio': float('nan')}],
    [[0, 50], [[[0, 50], [100, 100]], 20.0, 400, 'linear', {'type': 'geometric', 'ratio': 10}]],
]


@pytest.mark.parametrize('raw', DEVIATION_PROBABILITY_CORPUS,
                         ids=lambda v: repr(v)[:60])
def test_deviation_probability_mirror_matches_engine(pge, raw, tmp_path,
                                                     monkeypatch):
    from granular_ls.deviation_probability import check_envelope_body
    from granular_ls.schema_bridge import _import_pge_module

    try:
        GateFactory = _import_pge_module('parameters.gate_factory').GateFactory
    except Exception:
        engine_lacks("engine senza GateFactory importabile in questo checkout")

    # Il logger del motore apre un `logs/envelope_clips_*.log` relativo alla
    # cwd al primo gate costruito: senza questo chdir la parità lascerebbe
    # quei file dentro il repo del language server.
    monkeypatch.chdir(tmp_path)

    try:
        GateFactory.create_gate(deviation_probability={'volume': raw},
                                param_key='volume', duration=10.0)
        motore_rifiuta = False
    except Exception:
        motore_rifiuta = True

    ls_rifiuta = check_envelope_body(raw) is not None

    assert ls_rifiuta == motore_rifiuta, (
        f"Drift su {raw!r}: motore "
        f"{'rifiuta' if motore_rifiuta else 'accetta'}, "
        f"LS {'rifiuta' if ls_rifiuta else 'accetta'}"
    )


# =============================================================================
# Le chiavi che il motore consulta davvero (review PR #48, rilievo 2)
# =============================================================================
#
# Nella mappa per-parametro il motore guarda solo le chiavi dello schema
# (`if param_key in deviation_probability`, gate_factory): tutte le altre
# cadono nel gate range-only senza passare dalla costruzione dell'envelope.
# Un corpo malformato sotto una chiave che non esiste non e' un errore per
# nessuno, e segnalarlo era un Error rosso su uno YAML che rende.

DEVIATION_PROBABILITY_MAP_CORPUS = [
    # chiavi che il motore non legge: qualunque corpo, nessuno dei due parla
    {'chiave_inesistente': []},
    {'durations': []},
    {'speed_ratio': 'abc'},
    {'volume_range': [[0, 50], 'x']},
    # chiavi vere: il corpo torna a contare, da entrambi i lati
    {'volume': []},
    {'volume': 'abc'},
    {'volume': [[0, 50], [10, 100]]},
    {'volume': 50},
    # miste: la chiave vera decide, quella ignota non aggiunge niente
    {'chiave_inesistente': [], 'volume': [[0, 50], [10, 100]]},
    {'chiave_inesistente': [[0, 50], [10, 100]], 'volume': []},
]


@pytest.mark.parametrize('mappa', DEVIATION_PROBABILITY_MAP_CORPUS,
                         ids=lambda v: repr(v)[:60])
def test_deviation_probability_map_mirror_matches_engine(pge, mappa, tmp_path,
                                                         monkeypatch):
    """Parita' sulla **mappa**, non sul singolo corpo: e' li' che si decide
    quali chiavi vengono lette."""
    from granular_ls.deviation_probability import check_global_value
    from granular_ls.schema_bridge import SchemaBridge, _import_pge_module

    try:
        GateFactory = _import_pge_module('parameters.gate_factory').GateFactory
    except Exception:
        engine_lacks("engine senza GateFactory importabile in questo checkout")

    monkeypatch.chdir(tmp_path)
    known = SchemaBridge.from_python_path(PGE_SRC).get_deviation_probability_keys()

    # Il motore costruisce un gate per parametro: rifiuta la mappa se rifiuta
    # per almeno uno dei parametri che consulta.
    motore_rifiuta = False
    for param_key in known:
        try:
            GateFactory.create_gate(deviation_probability=mappa,
                                    param_key=param_key, duration=10.0)
        except Exception:
            motore_rifiuta = True
            break

    ls_rifiuta = check_global_value(mappa, known_keys=known) is not None

    assert ls_rifiuta == motore_rifiuta, (
        f"Drift su {mappa!r}: motore "
        f"{'rifiuta' if motore_rifiuta else 'accetta'}, "
        f"LS {'rifiuta' if ls_rifiuta else 'accetta'}"
    )


# =============================================================================
# Il tetto della banda sotto `range_anchor: min` (issue #37)
# =============================================================================
#
# Il motore rifiuta al parse una banda `[base, base + range]` che sfora il
# tetto del parametro, ma solo dove il massimo della somma è calcolabile da un
# solo lato. La diagnostica ne replica i confini: qui si verifica che
# accetti e rifiuti le stesse coppie, non che il messaggio coincida.

BAND_CEILING_CORPUS = [
    # (base, range) su `volume`, bounds [-120, 12] e range [0, 24]
    (-6, 24), (0, 12), (0, 12.5), (-120, 24), (6, 12), (5, 6), (-6, 18),
    (12, 0), (11.9, 0.05), (None, 24), (-6, None),
    # sfora anche da centrata (11 + 12 = 23 > 12): il motore la rifiuta lo
    # stesso, ma li' cambiare ancora non sarebbe la via d'uscita.
    (11, 24),
    ([[0, -60], [10, 6]], 12), (6, [[0, 1], [10, 20]]),
    ([[0, -60], [10, 6]], [[0, 1], [10, 20]]),
    ([[0, -60], [10, -20]], 12),
    # macro-forme: le Y stanno dentro l'elemento 0, e l'elemento 1 e'
    # l'`end_time` del ciclo o l'interp del gruppo. Il motore espande e prende
    # il picco vero; leggere l'elemento 1 come Y darebbe 10.0 al posto di 0.
    ([[[0, 0], [100, 0]], 10.0, 2], 4),
    ([[0, -60], [[[0, 0], [100, 0]], 10.0, 2]], 4),
    ([[0, -60], [[[0, 9], [100, 9]], 10.0, 2]], 4),
    ([[[0, 0], [10, 0]], 'linear'], 4),
    ([[0, -60], [[[0, 0], [10, 0]], 'linear']], 4),
    # stringhe numeriche: il Generator le converte prima che il parser le
    # veda, quindi la banda sfora davvero. Il mirror deve normalizzare come
    # lui invece di rinunciare al confronto.
    ('-6', 24), (-6, '24'), ('-6', '24'),
    ([[0, '-6'], [10, '-6']], 24), (-6, [[0, '24'], [10, '24']]),
    # e le stesse coppie sotto il tetto, per non scambiare la conversione con
    # un Error a prescindere
    ('-60', 24), (-6, '6'),
]


def _yaml_scalar(value) -> str:
    """Il valore come si scrive nello YAML.

    Le stringhe si riquotano: senza, `'-6'` finirebbe nel documento come il
    numero `-6` e il caso da verificare sparirebbe. Dentro le liste ci pensa
    gia' `repr` di Python, che e' flow YAML valido.
    """
    if isinstance(value, str):
        return f'"{value}"'
    return str(value)


def _band_ceiling_bridge():
    """Bridge con la coppia volume / volume_range e i bound veri del motore."""
    from granular_ls.schema_bridge import SchemaBridge

    def spec(name, yaml_path):
        return {'name': name, 'yaml_path': yaml_path, 'default': 0.0,
                'is_smart': True, 'exclusive_group': None, 'group_priority': 0,
                'range_path': None, 'deviation_probability_key': None,
                'is_internal': False}

    def bounds(mn, mx):
        return {'min_val': mn, 'max_val': mx, 'min_range': 0.0,
                'max_range': 0.0, 'default_jitter': 0.0,
                'variation_mode': 'additive'}

    return SchemaBridge({
        'specs': [spec('volume', 'volume'), spec('volume_range', 'volume_range')],
        'bounds': {'volume': bounds(-120.0, 12.0),
                   'volume_range': bounds(0.0, 24.0)},
    })


@pytest.mark.parametrize('base,mod_range', BAND_CEILING_CORPUS,
                         ids=lambda v: repr(v)[:40])
def test_band_ceiling_mirror_matches_engine(pge, base, mod_range, tmp_path,
                                            monkeypatch):
    from granular_ls.providers.diagnostic_provider import DiagnosticProvider
    from granular_ls.schema_bridge import _import_pge_module

    parser_mod = _import_pge_module('parameters.parser')
    GranularParser = getattr(parser_mod, 'GranularParser', None)
    ANCHOR_MIN = getattr(
        _import_pge_module('shared.distribution_strategy'), 'ANCHOR_MIN', None)
    if GranularParser is None or ANCHOR_MIN is None:
        engine_lacks("engine precede range_anchor / GranularParser")

    ParameterBoundError = _import_pge_module(
        'shared.exceptions').ParameterBoundError

    class _Ctx:
        sample_dur_sec = 10.0
        output_sr = 48000
        stream_id = 's1'
        rng_id = 'r1'
        duration = 10.0

    class _Cfg:
        context = _Ctx()
        time_mode = 'absolute'
        distribution_mode = 'uniform'
        range_anchor = ANCHOR_MIN
        duration = 10.0
        seed = None

    # Il logger del motore apre un file relativo alla cwd al primo parse.
    monkeypatch.chdir(tmp_path)

    # `base is None` è la chiave assente nello YAML: al parser non arriva mai
    # None, arriva il default della spec — è l'orchestrator a sostituirlo.
    base_engine = 0.0 if base is None else base

    # Al parser i valori arrivano gia' passati dal Generator, non come sono
    # scritti: senza questa riga le stringhe numeriche verrebbero confrontate
    # con una pipeline che nel motore non esiste.
    evaluate, _ = _load_eval_math_expressions()
    base_engine = evaluate(base_engine)
    range_engine = evaluate(mod_range)

    try:
        GranularParser(_Cfg()).parse_parameter('volume', base_engine,
                                               range_engine)
        motore_rifiuta = False
    except ParameterBoundError:
        motore_rifiuta = True

    body = "    range_anchor: min\n"
    if base is not None:
        body += f"    volume: {_yaml_scalar(base)}\n"
    if mod_range is not None:
        body += f"    volume_range: {_yaml_scalar(mod_range)}\n"
    yaml = ("streams:\n  - stream_id: s1\n    duration: 10.0\n"
            "    sample: f.wav\n" + body)

    provider = DiagnosticProvider(_band_ceiling_bridge())
    ls_rifiuta = any(
        'banda' in d.message.lower() and 'range_anchor' in d.message
        for d in provider.get_diagnostics(yaml)
    )

    assert ls_rifiuta == motore_rifiuta, (
        f"Drift su base={base!r} range={mod_range!r}: motore "
        f"{'rifiuta' if motore_rifiuta else 'accetta'}, "
        f"LS {'rifiuta' if ls_rifiuta else 'accetta'}"
    )


# =============================================================================
# La banda relativa: `grain.duration_range_unit` (PGE #267, issue #50)
# =============================================================================
#
# La stessa domanda al motore e al language server: questo blocco grain rende
# o no? Il motore risponde con la sua catena vera, nell'ordine in cui la
# percorre — `Generator._eval_math_expressions` sulle stringhe,
# `Stream._pre_normalize_grain_params` sull'unita' della durata (che lascia
# fuori il range relativo), `ParameterOrchestrator._range_unit_from_spec` sul
# vocabolario e sul range mancante, `GranularParser.parse_parameter` sui bound
# e sul tetto della banda. Nessuno di questi pezzi importa numpy, e
# `stream.py` — che invece lo importa — non si importa: il metodo si estrae
# dal sorgente come `_eval_math_expressions`.
#
# Il confronto e' accetta/rifiuta, sull'intero blocco: i messaggi sono scritti
# per due superfici diverse.

GRAIN_RANGE_UNIT_CORPUS = [
    # (id, righe del blocco grain, range_anchor)
    ('assoluto', "duration: 0.05\nduration_range: 0.5", 'center'),
    ('assoluto-fuori', "duration: 0.05\nduration_range: 1.5", 'center'),
    ('relativo', "duration: 0.05\nduration_range: 0.5\n"
                 "duration_range_unit: relative", 'center'),
    ('relativo-fuori', "duration: 0.05\nduration_range: 1.5\n"
                       "duration_range_unit: relative", 'center'),
    ('relativo-stringa', 'duration: 0.05\nduration_range: "1.5"\n'
                         'duration_range_unit: relative', 'center'),
    ('relativo-envelope', "duration: 0.05\n"
                          "duration_range: [[0, 0.2], [10, 0.8]]\n"
                          "duration_range_unit: relative", 'center'),
    ('relativo-envelope-fuori', "duration: 0.05\n"
                                "duration_range: [[0, 0.2], [10, 1.5]]\n"
                                "duration_range_unit: relative", 'center'),
    # Il breakpoint dict `{t, v, type?}`: il motore lo normalizza in `[t, v]`.
    ('relativo-envelope-dict', "duration: 0.05\n"
                               "duration_range: [{t: 0, v: 0.2}, "
                               "{t: 10, v: 0.8}]\n"
                               "duration_range_unit: relative", 'center'),
    ('relativo-envelope-dict-fuori', "duration: 0.05\n"
                                     "duration_range: [{t: 0, v: 0.2}, "
                                     "{t: 10, v: 1.5}]\n"
                                     "duration_range_unit: relative",
     'center'),
    ('relativo-points-dict-fuori', "duration: 0.05\n"
                                   "duration_range: {type: linear, points: "
                                   "[{t: 0, v: 0.2}, {t: 10, v: 1.5}]}\n"
                                   "duration_range_unit: relative", 'center'),
    ('assoluto-esplicito', "duration: 0.05\nduration_range: 0.5\n"
                           "duration_range_unit: absolute", 'center'),
    # Il vocabolario, la chiave vuota e il range mancante.
    ('grafia-sconosciuta', "duration: 0.05\nduration_range: 0.5\n"
                           "duration_range_unit: relativo", 'center'),
    ('grafia-maiuscola', "duration: 0.05\nduration_range: 0.5\n"
                         "duration_range_unit: Relative", 'center'),
    ('grafia-null', "duration: 0.05\nduration_range: 0.5\n"
                    "duration_range_unit: null", 'center'),
    ('grafia-vuota', "duration: 0.05\nduration_range: 0.5\n"
                     "duration_range_unit:", 'center'),
    ('relativo-senza-range', "duration: 0.05\n"
                             "duration_range_unit: relative", 'center'),
    ('relativo-range-null', "duration: 0.05\nduration_range: null\n"
                            "duration_range_unit: relative", 'center'),
    ('assoluto-senza-range', "duration: 0.05\n"
                             "duration_range_unit: absolute", 'center'),
    # L'unita' della durata: scala il range assoluto, non la frazione.
    ('ms-relativo', "duration_unit: milliseconds\nduration: 50\n"
                    "duration_range: 0.5\nduration_range_unit: relative",
     'center'),
    ('ms-relativo-cinque', "duration_unit: milliseconds\nduration: 50\n"
                           "duration_range: 5\nduration_range_unit: relative",
     'center'),
    ('ms-assoluto-cinque', "duration_unit: milliseconds\nduration: 50\n"
                           "duration_range: 5", 'center'),
    ('ms-assoluto-fuori', "duration_unit: milliseconds\nduration: 50\n"
                          "duration_range: 1500", 'center'),
    ('campioni-relativo', "duration_unit: samples\nduration: 2400\n"
                          "duration_range: 0.9\nduration_range_unit: relative",
     'center'),
    ('campioni-relativo-fuori', "duration_unit: samples\nduration: 2400\n"
                                "duration_range: 2400\n"
                                "duration_range_unit: relative", 'center'),
    # Il tetto della banda sotto `min`: base + range * |base|.
    ('tetto-relativo', "duration: 8\nduration_range: 0.5\n"
                       "duration_range_unit: relative", 'min'),
    ('tetto-assoluto', "duration: 8\nduration_range: 0.5", 'min'),
    ('tetto-relativo-dentro', "duration: 6\nduration_range: 0.5\n"
                              "duration_range_unit: relative", 'min'),
    ('tetto-relativo-ms', "duration_unit: milliseconds\nduration: 8000\n"
                          "duration_range: 0.5\nduration_range_unit: relative",
     'min'),
    ('tetto-relativo-base-envelope', "duration: [[0, 1], [10, 8]]\n"
                                     "duration_range: 0.5\n"
                                     "duration_range_unit: relative", 'min'),
    ('tetto-relativo-base-dict', "duration: [{t: 0, v: 1}, {t: 10, v: 8}]\n"
                                 "duration_range: 0.5\n"
                                 "duration_range_unit: relative", 'min'),
    ('tetto-relativo-base-dict-dentro', "duration: [{t: 0, v: 1}, "
                                        "{t: 10, v: 6}]\n"
                                        "duration_range: 0.5\n"
                                        "duration_range_unit: relative",
     'min'),
    ('tetto-relativo-range-envelope', "duration: 8\n"
                                      "duration_range: [[0, 0.1], [10, 0.5]]\n"
                                      "duration_range_unit: relative", 'min'),
    ('tetto-relativo-base-default', "duration_range: 0.5\n"
                                    "duration_range_unit: relative", 'min'),
    ('tetto-relativo-center', "duration: 8\nduration_range: 0.5\n"
                              "duration_range_unit: relative", 'center'),
]


def _pre_normalize_grain_params_ast():
    """Il nodo AST di `Stream._pre_normalize_grain_params` e il suo file."""
    import ast

    relpath = next((r for r in ('pge/core/stream.py', 'core/stream.py')
                    if (Path(PGE_SRC) / r).exists()), None)
    if relpath is None:
        engine_lacks("core/stream.py non trovato in questo checkout")
    tree = ast.parse((Path(PGE_SRC) / relpath).read_text(encoding='utf-8'))
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef)
               and n.name == '_pre_normalize_grain_params'), None)
    if fn is None:
        engine_lacks("engine senza _pre_normalize_grain_params")
    return fn, relpath


def _load_pre_normalize_grain_params():
    """`Stream._pre_normalize_grain_params`, il metodo vero, senza stream.py.

    `core/stream.py` importa numpy e soundfile; il metodo no. Si estrae dal
    sorgente e si esegue con i nomi che usa, presi dai moduli del motore che
    li definiscono (quelli si importano senza numpy) o, per i letterali di
    `stream.py`, riletti via AST.
    """
    import ast
    from granular_ls.schema_bridge import _import_pge_module

    fn, relpath = _pre_normalize_grain_params_ast()
    sorgente = Path(PGE_SRC) / relpath
    defs = _range_unit_definitions()
    exc = _import_pge_module('shared.exceptions')
    namespace = {
        'GRAIN_DURATION_UNITS': _literal_from_engine_source(
            relpath, 'GRAIN_DURATION_UNITS'),
        '_GRAIN_DURATION_UNIT_LABELS': _literal_from_engine_source(
            relpath, '_GRAIN_DURATION_UNIT_LABELS'),
        'InvalidFieldValueError': exc.InvalidFieldValueError,
        'MissingFieldError': exc.MissingFieldError,
        'SECONDS_PER_MILLISECOND': _import_pge_module(
            'shared.constants').SECONDS_PER_MILLISECOND,
        'range_unit_is_relative': defs.range_unit_is_relative,
        'scale_raw_param_values': _import_pge_module(
            'envelopes.envelope').scale_raw_param_values,
    }
    modulo = ast.Module(body=[fn], type_ignores=[])
    ast.fix_missing_locations(modulo)
    exec(compile(modulo, str(sorgente), 'exec'), namespace)
    grezza = namespace['_pre_normalize_grain_params']

    class _Stream:
        stream_id = 's1'

    return lambda params: grezza(_Stream(), params, 48000)


def _engine_rejects_grain(stream: dict, anchor: str) -> bool:
    """La catena del motore su `grain_duration`, dal Generator al parser."""
    from types import SimpleNamespace
    from granular_ls.schema_bridge import _import_pge_module

    evaluate, _ = _load_eval_math_expressions()
    pre_normalize = _load_pre_normalize_grain_params()
    exc = _import_pge_module('shared.exceptions')
    schema = _import_pge_module('parameters.parameter_schema')
    orchestrator = _import_pge_module(
        'parameters.parameter_orchestrator').ParameterOrchestrator
    GranularParser = _import_pge_module('parameters.parser').GranularParser
    spec = next(s for specs in schema.ALL_SCHEMAS.values() for s in specs
                if s.name == 'grain_duration')

    context = SimpleNamespace(sample_dur_sec=10.0, output_sr=48000,
                              stream_id='s1', rng_id='r1', duration=10.0)
    config = SimpleNamespace(context=context, time_mode='absolute',
                             distribution_mode='uniform', range_anchor=anchor,
                             duration=10.0, seed=None)
    try:
        params = pre_normalize(evaluate(stream))
        value = schema.resolve_yaml_path(params, spec.yaml_path, spec.default)
        range_val = schema.resolve_yaml_path(params, spec.range_path, None)
        unit = orchestrator._range_unit_from_spec(
            SimpleNamespace(_config=config), spec, params, range_val)
        GranularParser(config).parse_parameter(
            spec.name, value, range_val, range_unit=unit)
    except exc.ConfigError:
        return True
    return False


@pytest.mark.parametrize('caso,righe,anchor', GRAIN_RANGE_UNIT_CORPUS,
                         ids=[c[0] for c in GRAIN_RANGE_UNIT_CORPUS])
def test_range_unit_mirror_matches_engine(pge, caso, righe, anchor, tmp_path,
                                         monkeypatch):
    import yaml as pyyaml
    from granular_ls.providers.diagnostic_provider import DiagnosticProvider
    from granular_ls.schema_bridge import SchemaBridge
    from lsprotocol.types import DiagnosticSeverity

    # Il logger del motore apre un file relativo alla cwd al primo parse.
    monkeypatch.chdir(tmp_path)

    grain = ''.join(f"      {r}\n" for r in righe.split('\n'))
    testo = ("streams:\n  - stream_id: s1\n    onset: 0.0\n"
             "    duration: 10.0\n    sample: f.wav\n"
             f"    range_anchor: {anchor}\n    grain:\n" + grain)

    motore_rifiuta = _engine_rejects_grain(
        pyyaml.safe_load(testo)['streams'][0], anchor)

    bridge = SchemaBridge.from_python_path(PGE_SRC)
    ls_rifiuta = any(
        d.severity == DiagnosticSeverity.Error
        for d in DiagnosticProvider(bridge).get_diagnostics(testo)
    )

    assert ls_rifiuta == motore_rifiuta, (
        f"Drift su {caso}: motore "
        f"{'rifiuta' if motore_rifiuta else 'accetta'}, "
        f"LS {'rifiuta' if ls_rifiuta else 'accetta'}"
    )


# =============================================================================
# Le stringhe che il Generator trasforma: la pipeline reale, non il solo gate
# =============================================================================
#
# `Generator._eval_math_expressions` gira su **tutto** lo YAML prima che
# qualunque controller veda i valori, e ricorre dentro liste e dict. Trasforma
# due famiglie di stringhe: quelle con un'espressione fra parentesi (`(50/2)`
# arriva come `25`) e quelle che `int`/`float` accettano anche senza parentesi
# (`"50"` arriva come `50`), a qualunque profondita'. I due mirror la
# rispecchiano in due modi: tacciono sulle prime, il cui esito non e'
# prevedibile, e convertono le seconde come lui prima di guardare la forma.
#
# I corpus qui sopra non se ne accorgerebbero: interrogano `create_gate` e
# `normalize_read_direction`, cioè il gradino **a valle** dell'evaluazione, e
# le stringhe ne sono escluse di proposito. Questo corpus rimette davanti il
# gradino mancante, chiamando la funzione vera del motore.
#
# La parità qui è a senso unico, e va detto: si pretende che il motore accetti
# ⇒ il language server taccia. L'implicazione opposta no — su un'espressione
# che il motore rifiuta dopo averla valutata (`(abc)` resta stringa) il mirror
# tace lo stesso, perché prevederne l'esito vorrebbe dire rifare
# `_eval_math_expressions`. Tacere di troppo costa una diagnostica mancata;
# segnalare di troppo costa un errore rosso su uno YAML che rende.


def _load_eval_math_expressions():
    """La funzione vera del motore, senza importarne il modulo.

    `_eval_math_expressions` vive dentro `Generator`, e importare
    `pge.engine.generator` tira dentro numpy e soundfile — dipendenze del
    render che la CI del language server non installa (vedi lo step `install
    deps` in .github/workflows). Il corpo della funzione però non ne usa
    nessuna: solo `re` e `math`. Si estrae dal sorgente con `ast` e si compila
    da sola, così la parità gira davvero invece di skippare.

    Returns:
        `(evaluate, pattern)`: la funzione applicata a un oggetto YAML, e la
        stringa del regex con cui il motore riconosce un'espressione.
    """
    import ast
    import math
    import re as _re

    root = Path(PGE_SRC)
    for cand in (root / 'pge' / 'engine' / 'generator.py',
                 root / 'engine' / 'generator.py'):
        if cand.exists():
            sorgente = cand
            break
    else:
        engine_lacks("generator.py non trovato in questo checkout del motore")

    tree = ast.parse(sorgente.read_text(encoding='utf-8'))
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef)
               and n.name == '_eval_math_expressions'), None)
    if fn is None:
        engine_lacks("il motore non valuta piu' le espressioni in questo punto")

    modulo = ast.Module(body=[fn], type_ignores=[])
    ast.fix_missing_locations(modulo)
    namespace = {'math': math, 're': _re}
    exec(compile(modulo, str(sorgente), 'exec'), namespace)
    grezza = namespace['_eval_math_expressions']

    # Il primo argomento e' `self`, e serve solo alla ricorsione: si passa un
    # oggetto che rimanda alla funzione stessa.
    class _Portatore:
        def _eval_math_expressions(self, obj):
            return grezza(self, obj)

    # Il pattern letterale, per confrontarlo col mirror.
    pattern = next(
        (n.value.value for n in ast.walk(fn)
         if isinstance(n, ast.Assign)
         and any(getattr(t, 'id', None) == 'pattern' for t in n.targets)
         and isinstance(n.value, ast.Constant)
         and isinstance(n.value.value, str)),
        None,
    )
    return _Portatore()._eval_math_expressions, pattern


def test_math_expression_pattern_matches_engine(pge):
    """Il regex del mirror e' quello del motore, carattere per carattere.

    Se il motore allarga o restringe cio' che valuta, il mirror tace su un
    insieme di stringhe diverso: da una parte diagnostiche mancate, dall'altra
    falsi positivi. E' una riga sola, ed e' quella che va inseguita.
    """
    from granular_ls.envelope_shapes import _MATH_EXPRESSION_RE

    _, pattern = _load_eval_math_expressions()
    if pattern is None:
        engine_lacks("pattern non estraibile dal sorgente del motore")
    assert _MATH_EXPRESSION_RE.pattern == pattern


# Stringhe su cui si confronta la conversione, non la forma: quella coda della
# funzione il mirror la riproduce invece di tacere, quindi deve dare lo stesso
# risultato carattere per carattere.
NUMERIC_STRING_CORPUS = [
    '50', ' 50 ', '1.5', '.5', '-3', '0', '1_000',
    'abc', '', '1e3', 'true', '50%', 'nan', '1,5', '+', '- 3',
]


@pytest.mark.parametrize('testo', NUMERIC_STRING_CORPUS,
                         ids=lambda v: repr(v)[:20])
def test_numeric_string_value_matches_engine(pge, testo):
    """`numeric_string_value` decide come la coda di `_eval_math_expressions`.

    E' la riga che separa la stringa che il motore vede da quella che gli
    arriva come numero: sbagliarla in un verso segnala uno YAML che rende,
    nell'altro tace su uno che non rende.
    """
    from granular_ls.envelope_shapes import numeric_string_value

    evaluate, _ = _load_eval_math_expressions()
    atteso = evaluate(testo)
    ottenuto = numeric_string_value(testo)

    if isinstance(atteso, str):
        assert ottenuto is None, (
            f"{testo!r}: il motore la lascia stringa, il mirror la converte a "
            f"{ottenuto!r}")
    else:
        assert ottenuto == atteso, (
            f"{testo!r}: il motore consegna {atteso!r}, il mirror {ottenuto!r}")


# Corpi con un'espressione o una stringa numerica, nei posti dove il mirror
# prima non le vedeva.
# Ogni voce e' scelta perche' dopo l'evaluazione il motore la **accetta**: e'
# lo YAML che rende e che il language server segnalava in rosso.
EVALUATED_STRING_CORPUS = [
    '(50/2)',
    [[0, '(50/2)'], [10, 100]],
    [['(5*2)', 50], [20, 100]],
    [[0, '(50/2)', 'linear'], [10, 100]],
    {'points': [[0, '(50/2)'], [10, 100]]},
    {'points': [[0, '(50/2)']], 'type': 'linear'},
    [[[0, '(50/2)'], [100, 100]], 'linear'],
    [[[0, '(50/2)'], [100, 100]], 10.0, 4],
    [[[0, 50], [100, 100]], '(5*2)', 4],
    [[[0, 50], [100, 100]], 10.0, '(2*2)'],
    [{'t': 0, 'v': '(50/2)'}, {'t': 10, 'v': 100}],
    [[0, '(50/2)'], [[[0, 50], [100, 100]], 5.0, 2]],
    # stringhe numeriche senza parentesi: la coda della funzione le converte
    # lo stesso, e chiamare `create_gate` sul grezzo qui non sarebbe fedele.
    '50', '1.5', '.5',
    [[0, '50'], [10, '100']], [['0', 50], ['10', 100]],
    {'points': [[0, '50'], [10, 100]]},
    [[[0, '50'], [100, 100]], '10.0', '4'],
    # dentro il dict della distribuzione temporale: `_eval_math_expressions`
    # ricorre sui valori, quindi anche qui la stringa non e' il valore.
    [[[0, 50], [100, 100]], 10.0, 4, 'linear',
     {'type': 'geometric', 'ratio': '(3/2)'}],
    [[0, '(pi*10)'], [10, 100]],
]


@pytest.mark.parametrize('raw', EVALUATED_STRING_CORPUS,
                         ids=lambda v: repr(v)[:60])
def test_deviation_probability_mirror_non_segnala_cio_che_il_motore_accetta(pge, raw,
                                                             tmp_path,
                                                             monkeypatch):
    """Il motore costruisce il gate dal corpo valutato: il mirror deve tacere."""
    from granular_ls.deviation_probability import check_envelope_body
    from granular_ls.schema_bridge import _import_pge_module

    try:
        GateFactory = _import_pge_module('parameters.gate_factory').GateFactory
    except Exception:
        engine_lacks("engine senza GateFactory importabile in questo checkout")

    evaluate, _ = _load_eval_math_expressions()
    monkeypatch.chdir(tmp_path)  # il logger del motore scrive relativo alla cwd

    valutato = evaluate(raw)
    try:
        GateFactory.create_gate(deviation_probability={'volume': valutato},
                                param_key='volume', duration=10.0)
        motore_accetta = True
    except Exception:
        motore_accetta = False

    if not motore_accetta:
        pytest.skip(f"il motore rifiuta {valutato!r} anche dopo l'evaluazione: "
                    f"il mirror tace lo stesso, e va bene cosi'")

    assert check_envelope_body(raw) is None, (
        f"Falso positivo su {raw!r}: il Generator lo valuta a {valutato!r} e "
        f"il motore ne costruisce il gate, ma il language server lo segnala."
    )


# Gli stessi posti, per il verso di lettura: `(0-1)` e' -1, che e' un verso.
READ_DIRECTION_EVALUATED_CORPUS = [
    '(0-1)',
    '(1)',
    '1', '-1',
    [[0, '1'], [10, '-1']], [['0', 1], ['10', -1]],
    {'points': [[0, '1'], [10, '-1']]},
    [[0, '(0-1)'], [10, 1]],
    [['(5*2)', 1], [20, -1]],
    {'points': [[0, '(0-1)'], [10, 1]]},
    [[[0, '(0-1)'], [10, 1]], 'step'],
    [[[0, '(0-1)'], [50, 1]], 10.0, 4],
    [[[0, 1], [50, -1]], '(5*2)', 4],
    [{'t': 0, 'v': '(0-1)'}, {'t': 10, 'v': 1}],
]


@pytest.mark.parametrize('raw', READ_DIRECTION_EVALUATED_CORPUS,
                         ids=lambda v: repr(v)[:60])
def test_read_direction_mirror_non_segnala_cio_che_il_motore_accetta(pge, raw):
    from granular_ls.read_direction import check_read_direction
    from granular_ls.schema_bridge import _import_pge_module

    try:
        normalize = _import_pge_module(
            'parameters.read_direction').normalize_read_direction
    except Exception:
        engine_lacks("engine precede grain.read_direction (PGE #207 non ancora "
                    "in questo checkout)")

    InvalidFieldValueError = _import_pge_module(
        'shared.exceptions').InvalidFieldValueError

    evaluate, _ = _load_eval_math_expressions()
    valutato = evaluate(raw)
    try:
        normalize(valutato)
    except InvalidFieldValueError:
        pytest.skip(f"il motore rifiuta {valutato!r} anche dopo l'evaluazione")

    assert check_read_direction(raw) is None, (
        f"Falso positivo su {raw!r}: il Generator lo valuta a {valutato!r} e "
        f"il motore lo normalizza, ma il language server lo segnala."
    )


def test_il_silenzio_copre_anche_le_espressioni_che_il_motore_rifiuta(pge):
    """L'altra meta' della parita' a senso unico, dichiarata come tale.

    `(abc)` non si valuta: il motore stampa un warning e lascia la stringa,
    poi la rifiuta. Il mirror tace lo stesso — prevedere quali espressioni
    sopravvivono all'`eval` vorrebbe dire rifarlo. E' una diagnostica mancata,
    non un falso positivo: il costo sta dalla parte giusta.
    """
    from granular_ls.deviation_probability import check_envelope_body
    from granular_ls.read_direction import check_read_direction

    evaluate, _ = _load_eval_math_expressions()
    assert evaluate('(abc)') == '(abc)'
    assert check_envelope_body([[0, '(abc)'], [10, 100]]) is None
    assert check_read_direction([[0, '(abc)'], [10, 1]]) is None


# =============================================================================
# `pointer.start` non e' un numero (review PR #48, rilievo 6)
# =============================================================================
#
# Il guard del motore e' `not isinstance(self.start, (int, float))`
# (`PointerController._init_params`): qualunque cosa non sia un numero, non le
# sole strutture. Fra il testo e quel guard sta pero' il `Generator`, quindi la
# parita' si fa sul valore **valutato**, com'e' per gli altri due mirror.

POINTER_START_CORPUS = [
    'abc', '"1e3"', '"0.5"', '"(10/2)"', '"1"', '0.5', '-3', 'true', 'null',
    '', '[[0, 0], [10, 1]]', '{points: [[0, 0]]}', '[0, 1]',
]


def _pointer_start_engine_accetta(valore) -> bool:
    """Il motore costruisce un PointerController con questo `start`?

    Si intercetta il **solo** `InvalidFieldValueError`, che e' il rifiuto: un
    `except Exception` largo trasformerebbe in "rifiuta" anche il
    `ModuleNotFoundError` di numpy/soundfile, e la parita' misurerebbe
    l'assenza di una dipendenza invece del guard del motore.
    """
    from granular_ls.schema_bridge import _import_pge_module

    PointerController = _import_pge_module(
        'controllers.pointer_controller').PointerController
    stream_config = _import_pge_module('core.stream_config')
    InvalidFieldValueError = _import_pge_module(
        'shared.exceptions').InvalidFieldValueError
    contesto = stream_config.StreamContext.from_yaml(
        {'stream_id': 's1', 'sample': 'f.wav', 'duration': 10.0, 'onset': 0.0},
        sample_dur_sec=10.0,
    )
    try:
        PointerController({'start': valore},
                          stream_config.StreamConfig(context=contesto))
        return True
    except InvalidFieldValueError:
        return False


@pytest.mark.parametrize('scritto', POINTER_START_CORPUS,
                         ids=lambda v: repr(v)[:24])
def test_pointer_start_mirror_matches_engine(pge, scritto, tmp_path,
                                             monkeypatch):
    import yaml as _yaml

    from granular_ls.schema_bridge import SchemaBridge
    from granular_ls.providers.diagnostic_provider import DiagnosticProvider

    # Sonda su un valore che il motore accetta di sicuro: se qui vola
    # qualcosa, non e' il guard — sono le dipendenze che nella CI del
    # language server non ci sono.
    try:
        assert _pointer_start_engine_accetta(0.0)
    except ImportError:
        pytest.skip("PointerController non costruibile senza numpy/soundfile")

    monkeypatch.chdir(tmp_path)
    evaluate, _ = _load_eval_math_expressions()
    valutato = evaluate(_yaml.safe_load(f'v: {scritto}')['v'])
    motore_accetta = _pointer_start_engine_accetta(valutato)

    documento = (
        "streams:\n"
        "  - stream_id: s1\n"
        "    sample: f.wav\n"
        "    duration: 10.0\n"
        "    pointer:\n"
        f"      start: {scritto}\n"
    )
    provider = DiagnosticProvider(SchemaBridge.from_python_path(PGE_SRC))
    ls_segnala = any('pointer.start' in d.message
                     for d in provider.get_diagnostics(documento))

    assert ls_segnala == (not motore_accetta), (
        f"Drift su `start: {scritto}`: il Generator lo valuta a "
        f"{valutato!r}, il motore {'accetta' if motore_accetta else 'rifiuta'}, "
        f"il LS {'segnala' if ls_segnala else 'tace'}"
    )


def test_pointer_start_guard_del_motore_e_ancora_isinstance(pge):
    """La riga che il mirror insegue, letta dal sorgente.

    Il corpus qui sopra salta dove `numpy`/`soundfile` non ci sono — cioe'
    nella CI del language server. Questo controllo no: se il motore stringe o
    allarga il guard, la forma cambia qui prima che altrove.
    """
    import re
    from pathlib import Path

    sorgente = None
    for candidato in ('pge/controllers/pointer_controller.py',
                      'controllers/pointer_controller.py'):
        percorso = Path(PGE_SRC) / candidato
        if percorso.exists():
            sorgente = percorso.read_text()
            break
    if sorgente is None:
        engine_lacks("pointer_controller non trovato in questo checkout")

    assert re.search(
        r'if not isinstance\(\s*self\.start\s*,\s*\(\s*int\s*,\s*float\s*\)\s*\)',
        sorgente,
    ), ("il guard di pointer.start non e' piu' `not isinstance(self.start, "
        "(int, float))`: il mirror in _check_pointer_start_envelope va "
        "riallineato")


# =============================================================================
# loop_end + loop_dur: chi vince, e la finestra degenere (#55)
# =============================================================================
#
# Scritti insieme, `ExclusiveGroupSelector` tiene il membro di `loop_bounds`
# con `group_priority` piu' bassa e porta l'altro a `None`; con `loop_dur` a
# `None`, `PointerController._validate_loop_bounds` valida `loop_end` e rifiuta
# la finestra degenere. PGE-ls diceva il contrario (vince `loop_dur`) e sulla
# stessa premessa spegneva l'Error.

def test_loop_bounds_vince_loop_end_nello_schema_del_motore(pge):
    """La premessa della doc del blocco `pointer` (hover), che e' prosa e non
    legge il bridge: gira anche senza numpy/soundfile."""
    from granular_ls.schema_bridge import _import_pge_module

    schema = _import_pge_module(
        'parameters.parameter_schema').POINTER_PARAMETER_SCHEMA
    spec = {s.name: s for s in schema}
    end, dur = spec['loop_end'], spec['loop_dur']
    assert end.exclusive_group is not None
    assert end.exclusive_group == dur.exclusive_group
    assert end.group_priority < dur.group_priority, (
        "il motore ora preferisce loop_dur a loop_end: la voce del blocco "
        "pointer in hover_provider._BLOCK_KEY_DOCS va riallineata")


def test_la_finestra_degenere_resta_segnalata_con_loop_dur_dal_vivo(pge):
    """Il lato LS col bridge vero: il gruppo esclusivo che la fase 10 legge
    deve arrivare dallo schema del motore, non solo dalle fixture."""
    from granular_ls.schema_bridge import SchemaBridge
    from granular_ls.providers.diagnostic_provider import DiagnosticProvider

    provider = DiagnosticProvider(SchemaBridge.from_python_path(PGE_SRC))
    assert _loop_ls_segnala(provider, {'loop_start': 0.5, 'loop_end': 0.2,
                                       'loop_dur': 0.1})


LOOP_BOUNDS_CORPUS = [
    {'loop_start': 0.5, 'loop_end': 0.2, 'loop_dur': 0.1},
    {'loop_start': 0.5, 'loop_end': 0.5, 'loop_dur': 0.1},
    {'loop_start': 0.5, 'loop_end': 0.2, 'loop_dur': 9.0},
    {'loop_start': 0.2, 'loop_end': 0.5, 'loop_dur': 0.1},
    {'loop_start': 0.5, 'loop_end': 0.2},
    {'loop_start': 0.2, 'loop_end': 0.5},
    {'loop_start': 0.5, 'loop_dur': 0.1},
]


def _loop_engine_accetta(pointer: dict) -> bool:
    """Il motore costruisce un PointerController con questo blocco?

    Solo `InvalidFieldValueError` e' il rifiuto (vedi
    `_pointer_start_engine_accetta`).
    """
    from granular_ls.schema_bridge import _import_pge_module

    PointerController = _import_pge_module(
        'controllers.pointer_controller').PointerController
    stream_config = _import_pge_module('core.stream_config')
    InvalidFieldValueError = _import_pge_module(
        'shared.exceptions').InvalidFieldValueError
    contesto = stream_config.StreamContext.from_yaml(
        {'stream_id': 's1', 'sample': 'f.wav', 'duration': 10.0, 'onset': 0.0},
        sample_dur_sec=10.0,
    )
    try:
        PointerController(dict(pointer),
                          stream_config.StreamConfig(context=contesto))
        return True
    except InvalidFieldValueError:
        return False


def _loop_ls_segnala(provider, pointer: dict) -> bool:
    from lsprotocol.types import DiagnosticSeverity

    documento = (
        "streams:\n"
        "  - stream_id: s1\n"
        "    sample: f.wav\n"
        "    duration: 10.0\n"
        "    pointer:\n"
        + ''.join(f"      {k}: {v}\n" for k, v in pointer.items())
    )
    return any(d.severity == DiagnosticSeverity.Error
               and 'degenere' in d.message
               for d in provider.get_diagnostics(documento))


@pytest.mark.parametrize('pointer', LOOP_BOUNDS_CORPUS,
                         ids=lambda p: ','.join(f'{k}={v}' for k, v in p.items()))
def test_loop_bounds_mirror_matches_engine(pge, pointer, tmp_path,
                                          monkeypatch):
    from granular_ls.schema_bridge import SchemaBridge
    from granular_ls.providers.diagnostic_provider import DiagnosticProvider

    # Il logger del motore scrive `logs/` nella cartella corrente.
    monkeypatch.chdir(tmp_path)
    try:
        assert _loop_engine_accetta({'loop_start': 0.2, 'loop_end': 0.5})
    except ImportError:
        pytest.skip("PointerController non costruibile senza numpy/soundfile")

    motore_accetta = _loop_engine_accetta(pointer)
    provider = DiagnosticProvider(SchemaBridge.from_python_path(PGE_SRC))
    ls_segnala = _loop_ls_segnala(provider, pointer)

    assert ls_segnala == (not motore_accetta), (
        f"Drift su {pointer}: il motore "
        f"{'accetta' if motore_accetta else 'rifiuta'}, il LS "
        f"{'segnala' if ls_segnala else 'tace'} la finestra degenere"
    )


# =============================================================================
# Bounds degli envelope: ogni grafia che il builder costruisce (issue #58)
# =============================================================================
#
# La stessa domanda al motore e al language server: quali Y di questo envelope
# escono dai bound? Il motore risponde con la sua catena, dal Generator al
# parser — `_eval_math_expressions` sulle stringhe, poi
# `GranularParser.parse_parameter`, che costruisce l'`Envelope` da qualunque
# grafia accetti e in `strict` alza `ParameterBoundError` con la lista dei
# breakpoint violati. Il language server risponde con i suoi Error «fuori dai
# bounds». Si confrontano gli **insiemi di Y**, non il si'/no: «segnala
# esattamente quelle che il motore rifiuta» vuol dire anche non una di piu'.
#
# Il corpus e' quello della tabella della issue, riletto dalla suite del
# provider perche' le due non divergano, piu' i quattro parametri che la
# issue nomina scritti come dict e i bordi esatti del dominio.

from tests.test_diagnostic_provider import GRAFIE_ISSUE_58  # noqa: E402

ENVELOPE_BOUNDS_CORPUS = [
    # (id, yaml_path, corpo con `{y}`, Y fuori, Y dentro)
    *[(f'fill_factor, {caso}', 'fill_factor', corpo, 0, 1)
      for caso, corpo, _riga in GRAFIE_ISSUE_58],
    # sopra il tetto, e il tetto stesso che e' ancora dentro
    ('fill_factor sopra il tetto, dict', 'fill_factor',
     "    fill_factor: {{type: step, points: [[0, 1], [10, {y}]]}}\n",
     999, 50.0),
    # `density` ha il pavimento e nessun tetto (PGE #272)
    ('density dict', 'density',
     "    density: {{type: cubic, points: [[0, {y}], [10, 5]]}}\n", 0, 0.01),
    ('density senza tetto', 'density',
     "    density: [[0, 1], [10, {y}]]\n", -1, 50000),
    ('volume dict', 'volume',
     "    volume: {{points: [[0, {y}], [10, 0]]}}\n", -121, -120),
    ('volume dict a blocchi', 'volume',
     "    volume:\n      type: linear\n      points:\n"
     "        - {{t: 0, v: 0}}\n        - {{t: 10, v: {y}}}\n", 13, 12),
    ('grain.duration dict', 'grain.duration',
     "    grain:\n"
     "      duration: {{type: linear, points: [[0, 0.05], [10, {y}]]}}\n",
     11, 10),
    ('grain.duration ciclo nel dict', 'grain.duration',
     "    grain:\n"
     "      duration: {{type: step, points: [[[0, 0.05], [100, {y}]], 10, 3]}}\n",
     11, 10),
    # stringhe numeriche: il Generator le converte prima del parser
    ('fill_factor, stringa numerica', 'fill_factor',
     "    fill_factor: [[0, \"{y}\"], [10, 5]]\n", 0, 1),
]

# Corpi che il motore rifiuta prima di guardare un bound: non sono envelope
# per il builder, quindi non hanno Y da confrontare. Il language server non
# deve dire «fuori dai bounds» — manderebbe a correggere la cosa sbagliata.
ENVELOPE_NON_ENVELOPE_CORPUS = [
    ('breakpoint singolo', 'volume', "    volume: [0.0, -200.0]\n"),
    ('dict senza points', 'volume', "    volume: {type: cubic}\n"),
]


def _envelope_stream(body: str) -> str:
    return ("streams:\n  - stream_id: s1\n    onset: 0.0\n"
            "    duration: 10.0\n    sample: f.wav\n" + body)


def _engine_envelope_verdict(testo: str, yaml_path: str):
    """Cosa fa il motore del valore a `yaml_path`.

    Returns:
        `('bound', {y violate})`, `('ok', set())`, o `('altro', eccezione)`
        se il motore rifiuta il valore per una ragione che non e' un bound.
    """
    import yaml as pyyaml
    from types import SimpleNamespace
    from granular_ls.schema_bridge import _import_pge_module

    evaluate, _ = _load_eval_math_expressions()
    exc = _import_pge_module('shared.exceptions')
    schema = _import_pge_module('parameters.parameter_schema')
    GranularParser = _import_pge_module('parameters.parser').GranularParser
    anchor = getattr(_import_pge_module('shared.distribution_strategy'),
                     'ANCHOR_CENTER', 'center')
    spec = next(s for specs in schema.ALL_SCHEMAS.values() for s in specs
                if s.yaml_path == yaml_path)

    context = SimpleNamespace(sample_dur_sec=10.0, output_sr=48000,
                              stream_id='s1', rng_id='r1', duration=10.0)
    config = SimpleNamespace(context=context, time_mode='absolute',
                             distribution_mode='uniform', range_anchor=anchor,
                             duration=10.0, seed=None)
    stream = evaluate(pyyaml.safe_load(testo)['streams'][0])
    value = schema.resolve_yaml_path(stream, spec.yaml_path, spec.default)
    try:
        GranularParser(config).parse_parameter(spec.name, value)
    except exc.ParameterBoundError as err:
        return 'bound', {float(y) for _t, y in err.violations}
    except Exception as err:  # noqa: BLE001 — la forma, non il bound
        return 'altro', err
    return 'ok', set()


def _ls_envelope_bounds(testo: str, yaml_path: str) -> set:
    """Le Y che il language server dichiara fuori dai bound di `yaml_path`."""
    import re
    from lsprotocol.types import DiagnosticSeverity
    from granular_ls.providers.diagnostic_provider import DiagnosticProvider
    from granular_ls.schema_bridge import SchemaBridge

    provider = DiagnosticProvider(SchemaBridge.from_python_path(PGE_SRC))
    ys = set()
    for d in provider.get_diagnostics(testo):
        if d.severity != DiagnosticSeverity.Error:
            continue
        m = re.match(r"Valore envelope (\S+) fuori dai bounds "
                     r"del parametro '([^']+)'", d.message)
        if m and m.group(2) == yaml_path:
            ys.add(float(m.group(1)))
    return ys


@pytest.mark.parametrize('dentro', [False, True], ids=['fuori', 'dentro'])
@pytest.mark.parametrize('caso,path,corpo,y_fuori,y_dentro',
                         ENVELOPE_BOUNDS_CORPUS,
                         ids=[c[0] for c in ENVELOPE_BOUNDS_CORPUS])
def test_envelope_bounds_mirror_matches_engine(pge, caso, path, corpo, y_fuori,
                                               y_dentro, dentro, tmp_path,
                                               monkeypatch):
    # Il logger del motore apre un file relativo alla cwd al primo parse.
    monkeypatch.chdir(tmp_path)
    testo = _envelope_stream(corpo.format(y=y_dentro if dentro else y_fuori))

    esito, dettaglio = _engine_envelope_verdict(testo, path)
    # Il corpus e' grammatica del motore: se una grafia smette di esserlo, il
    # confronto sui bound non direbbe piu' niente, e deve dirlo questo test.
    assert esito != 'altro', (
        f"{caso}: il motore non costruisce piu' questa grafia ({dettaglio!r})")

    motore = dettaglio if esito == 'bound' else set()
    ls = _ls_envelope_bounds(testo, path)
    assert ls == motore, (
        f"Drift su {caso}: il motore rifiuta le Y {sorted(motore)}, "
        f"il LS segnala {sorted(ls)}")
    # E il corpus fa la domanda che dice di fare: fuori e' fuori.
    assert bool(motore) == (not dentro)


@pytest.mark.parametrize('caso,path,corpo', ENVELOPE_NON_ENVELOPE_CORPUS,
                         ids=[c[0] for c in ENVELOPE_NON_ENVELOPE_CORPUS])
def test_envelope_bounds_tace_dove_il_motore_non_arriva_ai_bound(
        pge, caso, path, corpo, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    testo = _envelope_stream(corpo)

    esito, _ = _engine_envelope_verdict(testo, path)
    assert esito == 'altro', f"{caso}: il motore ora lo costruisce ({esito})"
    assert _ls_envelope_bounds(testo, path) == set()


# =============================================================================
# voices.num_voices / voices.scatter come envelope (issue #59)
# =============================================================================
#
# Le due chiavi hanno i bound in `GRANULAR_PARAMETERS` e nessuno
# `ParameterSpec`, quindi `ALL_SCHEMAS` non le nomina e la domanda non si puo'
# fare attraverso uno spec come per gli altri envelope: il motore le passa a
# `parse_parameter` per nome, e la parita' fa la stessa cosa. Si confrontano
# gli insiemi di Y, come per #58: «segnala esattamente quelle che il motore
# rifiuta» vuol dire anche non una di piu'.
#
# Il corpus e' quello della suite del provider, riletto da qui perche' le due
# non divergano.

from tests.test_diagnostic_provider import (  # noqa: E402
    GRAFIE_ISSUE_59, SCALARI_ISSUE_59,
)


def _engine_voices_verdict(testo: str, yaml_path: str):
    """Cosa fa il motore del valore scritto a `voices.<key>`.

    Returns:
        `('bound', {y violate})`, `('ok', set())`, o `('altro', eccezione)`
        se il motore lo rifiuta per una ragione che non e' un bound.
    """
    import yaml as pyyaml
    from types import SimpleNamespace
    from granular_ls.schema_bridge import _import_pge_module

    evaluate, _ = _load_eval_math_expressions()
    exc = _import_pge_module('shared.exceptions')
    GranularParser = _import_pge_module('parameters.parser').GranularParser
    anchor = getattr(_import_pge_module('shared.distribution_strategy'),
                     'ANCHOR_CENTER', 'center')
    nome = yaml_path.split('.')[-1]

    context = SimpleNamespace(sample_dur_sec=10.0, output_sr=48000,
                              stream_id='s1', rng_id='r1', duration=10.0)
    config = SimpleNamespace(context=context, time_mode='absolute',
                             distribution_mode='uniform', range_anchor=anchor,
                             duration=10.0, seed=None)
    stream = evaluate(pyyaml.safe_load(testo)['streams'][0])
    value = (stream.get('voices') or {})[nome]
    try:
        GranularParser(config).parse_parameter(nome, value,
                                               value_field=yaml_path)
    except exc.ParameterBoundError as err:
        return 'bound', {float(y) for _t, y in err.violations}
    except Exception as err:  # noqa: BLE001 — la forma, non il bound
        return 'altro', err
    return 'ok', set()


def _ls_voices_out_of_bounds(testo: str, yaml_path: str) -> set:
    """Le Y che il language server dichiara fuori dai bound di `yaml_path`.

    Scalare ed envelope hanno due messaggi — «valore X fuori range» e «Valore
    envelope X fuori dai bounds» — perche' sono quelli di ogni altro
    parametro: la domanda qui e' il numero, non la frase.
    """
    import re
    from lsprotocol.types import DiagnosticSeverity
    from granular_ls.providers.diagnostic_provider import DiagnosticProvider
    from granular_ls.schema_bridge import SchemaBridge

    provider = DiagnosticProvider(SchemaBridge.from_python_path(PGE_SRC))
    ys = set()
    for d in provider.get_diagnostics(testo):
        if d.severity != DiagnosticSeverity.Error:
            continue
        env = re.match(r"Valore envelope (\S+) fuori dai bounds "
                       r"del parametro '([^']+)'", d.message)
        scalare = re.match(r"'([^']+)': valore (\S+) fuori range", d.message)
        if env and env.group(2) == yaml_path:
            ys.add(float(env.group(1)))
        elif scalare and scalare.group(1) == yaml_path:
            ys.add(float(scalare.group(2)))
    return ys


_VOICES_BOUNDS_CORPUS = [
    (caso, path, corpo, y_fuori, y_dentro)
    for caso, path, corpo, y_fuori, y_dentro, _riga in GRAFIE_ISSUE_59
] + list(SCALARI_ISSUE_59)


@pytest.mark.parametrize('dentro', [False, True], ids=['fuori', 'dentro'])
@pytest.mark.parametrize('caso,path,corpo,y_fuori,y_dentro',
                         _VOICES_BOUNDS_CORPUS,
                         ids=[c[0] for c in _VOICES_BOUNDS_CORPUS])
def test_voices_envelope_bounds_mirror_matches_engine(
        pge, caso, path, corpo, y_fuori, y_dentro, dentro, tmp_path,
        monkeypatch):
    # Il logger del motore apre un file relativo alla cwd al primo parse.
    monkeypatch.chdir(tmp_path)
    testo = _envelope_stream(corpo.format(y=y_dentro if dentro else y_fuori))

    esito, dettaglio = _engine_voices_verdict(testo, path)
    # Il corpus e' grammatica del motore: se una grafia smette di esserlo, il
    # confronto sui bound non direbbe piu' niente, e deve dirlo questo test.
    assert esito != 'altro', (
        f"{caso}: il motore non costruisce piu' questa grafia ({dettaglio!r})")

    motore = dettaglio if esito == 'bound' else set()
    ls = _ls_voices_out_of_bounds(testo, path)
    # Lo scalare non e' un envelope: il motore non ha breakpoint da elencare
    # e alza `ParameterBoundError` con `violations` vuota. Li' la domanda che
    # ha risposta e' il si'/no.
    if esito == 'bound' and not motore:
        assert ls, f"{caso}: il motore lo rifiuta, il LS tace"
    else:
        assert ls == motore, (
            f"Drift su {caso}: il motore rifiuta le Y {sorted(motore)}, "
            f"il LS segnala {sorted(ls)}")
    # E il corpus fa la domanda che dice di fare: fuori e' fuori.
    assert (esito == 'bound') == (not dentro)


def test_il_motore_passa_ancora_le_due_chiavi_al_parser(pge):
    """La premessa del controllo: il motore le parsa come ogni altro parametro.

    Senza quella chiamata i bound non li applicherebbe nessuno al parse, e
    l'Error del language server diventerebbe un falso positivo su YAML che
    rende. Si legge il sorgente, non si importa: il modulo che le parsa tira
    dentro numpy, che la CI del language server non installa.

    Si cerca in tutto il sorgente del motore e non in un file fisso: la
    chiamata stava in `Stream._init_voice_manager` (`core/stream.py`) e con
    PGE #284 e' passata a `VoicesController` (`controllers/voices_controller.py`).
    Il patto e' «qualcuno le passa a `parse_parameter` con quel
    `value_field`», non «le passa quel file»: un trasloco del genere non deve
    far diventare rossa la parita', e la scomparsa della chiamata si'.
    """
    import ast

    from granular_ls.voice_strategies import VOICE_ENVELOPE_KEYS

    sorgenti = sorted(p for p in Path(PGE_SRC).rglob('*.py')
                      if '__pycache__' not in p.parts)
    assert sorgenti, f"nessun sorgente Python sotto {PGE_SRC}"

    chiamate = set()
    for sorgente in sorgenti:
        try:
            albero = ast.parse(sorgente.read_text(encoding='utf-8'))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(albero):
            if (not isinstance(node, ast.Call)
                    or not isinstance(node.func, ast.Attribute)
                    or node.func.attr != 'parse_parameter'
                    or not node.args
                    or not isinstance(node.args[0], ast.Constant)):
                continue
            campo = next((kw.value.value for kw in node.keywords
                          if kw.arg == 'value_field'
                          and isinstance(kw.value, ast.Constant)), None)
            chiamate.add((node.args[0].value, campo))

    for key in VOICE_ENVELOPE_KEYS:
        assert (key, f'voices.{key}') in chiamate, (
            f"'{key}' non arriva piu' a parse_parameter come "
            f"'voices.{key}': {sorted(chiamate)}")


def test_i_bound_delle_due_chiavi_si_leggono_senza_spec(pge):
    """`get_raw_value_domain` risponde dove `get_value_domain` non ha nulla.

    Il dominio e' quello del registro, e nessuna delle due chiavi ha uno spec
    in `ALL_SCHEMAS`: se un giorno ce l'avessero, il ramo dedicato nel
    provider diventerebbe un doppione del generico, e lo dice questo test.
    """
    from granular_ls.schema_bridge import SchemaBridge, _import_pge_module
    from granular_ls.voice_strategies import VOICE_ENVELOPE_KEYS

    schema = _import_pge_module('parameters.parameter_schema')
    bridge = SchemaBridge.from_python_path(PGE_SRC)
    con_spec = {s.yaml_path for specs in schema.ALL_SCHEMAS.values()
                for s in specs}

    for key in VOICE_ENVELOPE_KEYS:
        assert f'voices.{key}' not in con_spec, (
            f"'voices.{key}' ora ha uno spec: il dominio lo da' "
            f"get_value_domain, e il ramo dedicato e' un doppione")
        assert bridge.get_parameter(key) is None
        bounds = pge.GRANULAR_PARAMETERS[key]
        assert bridge.get_raw_value_domain(key) == (bounds.min_val,
                                                    bounds.max_val)


# =============================================================================
# Lo specchio unico dei guard di forma (PGE #211, #288; PGE-ls #62)
# =============================================================================
#
# `envelope_guards.check_envelope_shape` e' il mirror della strada che ogni
# chiave percorre verso un envelope: `create_scaled_envelope` → `Envelope`
# (forma dict, slot interp, corpo vuoto) → `EnvelopeBuilder.parse` →
# `_parse_segments` (tipo per punto). Il patto confronta la **sotto-posizione**,
# non il solo verdetto: e' il campo di ripiego che il motore nomina quando non
# conosce la chiave (`envelope.<where>`), e dice quale guard ha parlato per
# primo. La coppia che trabocca e' un `ParameterBoundError`, non un
# `InvalidFieldValueError`: e' lo stesso slot, la distribuzione.

def _engine_shape_where(body, time_mode, tmp_path, monkeypatch):
    """La sotto-posizione che il motore rifiuta costruendo `body`, o None."""
    from granular_ls.schema_bridge import _import_pge_module

    try:
        create_scaled_envelope = _import_pge_module(
            'envelopes.envelope').create_scaled_envelope
    except Exception:
        engine_lacks("engine senza Envelope importabile in questo checkout")
    eccezioni = _import_pge_module('shared.exceptions')
    monkeypatch.chdir(tmp_path)  # il logger del builder scrive in logs/

    try:
        create_scaled_envelope(body, 10.0, time_mode)
    except eccezioni.InvalidFieldValueError as exc:
        if not str(exc.field).startswith('envelope.'):
            pytest.fail(f"campo inatteso senza chiave: {exc.field!r}")
        return exc.field[len('envelope.'):]
    except eccezioni.ParameterBoundError:
        return 'compact.time_dist'
    return None


_PAT = [[0, 1], [100, 2]]

ENVELOPE_SHAPE_CORPUS = [
    # validi
    [[0, 1], [1, 2]],
    [[0, 1, 'cubic'], [1, 2]],
    [{'t': 0, 'v': 1}, {'t': 1, 'v': 2, 'type': 'step'}],
    [[[0, 1], [1, 2]], 'cubic'],
    [_PAT, 1.0, 2],
    [_PAT, 1.0, 2, 'Step'],
    [_PAT, 1.0, 2, ''],
    [_PAT, 1.0, 2, None, 'exponential', True],
    [_PAT, 1.0, 2, None, None, None],
    {'points': [[0, 1], [1, 2]]},
    {'type': 'Cubic', 'points': [[0, 1], [1, 2]]},
    {'type': ' linear ', 'points': [_PAT, 1.0, 2]},
    {'points': [_PAT, 1.0, 2, 'banana']},
    [[_PAT, 1.0, 2, 'linear'], [_PAT, 2.0, 2, 'banana']],
    [[[0, 1], [50, 1], [50, 2], [100, 2]], 1.0, 2],
    [[_PAT, 1.0, 4], [_PAT, 1.1, 2]],
    [[[[0, 1], [50, 2]], 1.0, 4], [_PAT, 0.9, 2]],
    # forma dict (PGE #288)
    {}, {'type': 'linear'}, {'points': None}, {'points': 3},
    {'type': 'banana', 'points': [[0, 1]]},
    {'type': '', 'points': [[0, 1]]},
    {'type': '   ', 'points': [[0, 1]]},
    {'type': None, 'points': [[0, 1]]},
    {'type': 'banana', 'points': []},
    {'points': []},
    {'points': 'ab'},
    {'points': {'k': 1}},
    # forma lista: slot interp, corpo vuoto (PGE #288)
    [],
    [_PAT, 1.0, 2, 'cubicc'],
    [_PAT, 1.0, 2, '   '],
    [_PAT, 1, True, 'cubicc'],
    [[0, 0], [_PAT, 1.0, 2, None], [_PAT, 2.0, 2, 'cubicc'],
     [_PAT, 3.0, 2, 'banana']],
    # il builder (PGE #211)
    [[[0, 1]], 'linear'],
    [[], 'cubic'],
    [[[0, 1], [1, 2]], 'Step'],
    [[[[0, 1]], 'linear'], [1.0, 1]],
    [[[0.0, 10], [1.0]], 'cubic'],
    [_PAT, 1.0, 0],
    [_PAT, 1.0, True],
    [_PAT, 1.0, 2.0],
    [_PAT, True, 2],
    [_PAT, 0, 2],
    [_PAT, float('inf'), 2],
    [_PAT, float('nan'), 2],
    [[], 1.0, 2],
    [[[0, 1], [150, 2]], 1.0, 2],
    [[[-10, 1], [100, 2]], 1.0, 2],
    [[[100, 1], [0, 2]], 1.0, 2],
    [[[0, 'a'], [100, 2]], 1.0, 2],
    [[[0, True], [100, 2]], 1.0, 2],
    [[[0, 1, 5], [100, 2]], 1.0, 2],
    [[[[[0, 1], [1, 2]], 'linear'], [100, 2]], 1.0, 2],
    [_PAT, 1.0, 2, None, 'banana'],
    [_PAT, 1.0, 2, None, {'type': None}],
    [_PAT, 1.0, 2, None, {'type': 5}],
    [_PAT, 1.0, 2, None, {'ratio': 1.5}],
    [_PAT, 10.0, 400, 'linear', {'type': 'geometric', 'ratio': 10}],
    [[0, 0], [1, 10], 'cycle'],
    [[0, 0], {'t': 0, 'v': 'a'}],
    [[0, 0], [1]],
    # l'istante da cui comincia un compatto
    [[0, 1], [0.5, 2], [_PAT, 0.5, 2]],
    [[0, 1], [0.5, 2], [_PAT, 0.6, 2]],
    [[[[0, 1], [2, 2]], 'linear'], [_PAT, 1.0, 2]],
    [[_PAT, 1.0, 4], [_PAT, 1.0, 2]],
    [[[[0, 1], [50, 2]], 1.0, 4], [_PAT, 0.875, 2]],
    [[_PAT, 1.0, 4, None, 'exponential'], [_PAT, 0.5, 2]],
    [[_PAT, 1.0, 4, None, 'exponential'], [_PAT, 1.5, 2]],
    [[[[0, 1], [50, 2]], 1.0, 4, None, None, True], [_PAT, 0.99, 2]],
    # il tipo per punto (Envelope._parse_segments), alla lettera
    [[0, 1, 'banana'], [1, 2]],
    [[0, 1, 'Step'], [1, 2]],
    [[0, 1], {'t': 1, 'v': 2, 'type': 'cubicc'}],
    [[[0, 1, 'x'], [1, 2]], 'linear'],
    [[[0, 1, 'x'], [100, 2]], 1.0, 2],
    [[0, 1, 'banana'], [1, 2], [1]],
]


@pytest.mark.parametrize('time_mode', ['absolute', 'normalized'])
@pytest.mark.parametrize('body', ENVELOPE_SHAPE_CORPUS,
                         ids=lambda v: repr(v)[:60])
def test_envelope_shape_mirror_matches_engine(pge, body, time_mode, tmp_path,
                                              monkeypatch):
    """Stesso corpo, stesso primo guard: la sotto-posizione coincide.

    Sotto `normalized` i corpi del bordo (due compatti che finiscono allo
    stesso istante) il mirror li tace per scelta: la scala cambia gli
    arrotondamenti. Li' il patto chiede solo di non dire il falso.
    """
    from granular_ls.envelope_guards import check_envelope_shape

    motore = _engine_shape_where(body, time_mode, tmp_path, monkeypatch)
    issue = check_envelope_shape(body, time_mode)
    ls = None if issue is None else issue.where

    if ls is None and motore is not None and time_mode == 'normalized':
        return  # silenzio dichiarato, mai il contrario
    assert ls == motore, (
        f"Drift su {body!r} ({time_mode}): motore {motore!r}, LS {ls!r}")


# Il tetto delle ripetizioni (PGE #324, PGE-ls #85). Sta fuori dal corpus
# perche' un motore piu' vecchio del tetto espande questi corpi, e li' il patto
# deve saltare, non dare torto al mirror. Mai piu' di 100 001 ripetizioni verso
# il motore: se il suo guard sparisse, la memoria la riempirebbe chi lancia i
# test. Per questo i due numeri sono scritti, e non presi dalla costante.

@pytest.fixture
def tetto_motore(pge):
    from granular_ls.schema_bridge import _import_pge_module

    builder = _import_pge_module('envelopes.envelope_builder')
    if not hasattr(builder, 'COMPACT_REPS_MAX'):
        engine_lacks("engine senza COMPACT_REPS_MAX (PGE #324)")
    return builder.COMPACT_REPS_MAX


def test_il_tetto_delle_ripetizioni_e_quello_del_motore(tetto_motore):
    from granular_ls.envelope_shapes import COMPACT_REPS_MAX

    assert COMPACT_REPS_MAX == tetto_motore


@pytest.mark.parametrize('n_reps, atteso', [
    (100_000, None), (100_001, 'compact.n_reps')])
@pytest.mark.parametrize('forma', ['diretta', 'in_lista', 'dict'])
def test_il_bordo_del_tetto_coincide_col_motore(tetto_motore, forma, n_reps,
                                                atteso, tmp_path,
                                                monkeypatch):
    from granular_ls.envelope_guards import check_envelope_shape
    from granular_ls.read_direction import check_read_direction

    compatto = [[[0, 1], [100, -1]], 2.0, n_reps]
    body = {'diretta': compatto, 'in_lista': [[0, 1], compatto],
            'dict': {'points': compatto}}[forma]
    assert _engine_shape_where(body, 'absolute', tmp_path,
                               monkeypatch) == atteso
    issue = check_envelope_shape(body)
    assert (None if issue is None else issue.where) == atteso
    assert (check_read_direction(body) is None) == (atteso is None)


@pytest.mark.parametrize('name', [
    'linear', 'cubic', 'step', 'Cubic', 'CUBIC', ' cubic ', '\tStep\n',
    'cubicc', '', '   ', None, 5, True, ['cubic'],
], ids=repr)
def test_canonical_interp_matches_engine(pge, name):
    """Il nome che l'editor d'inviluppo tiene e' quello che tiene `Envelope`
    (PGE #300, PGE-ls #72)."""
    from granular_ls.envelope_guards import canonical_interp
    from granular_ls.schema_bridge import _import_pge_module

    factory = _import_pge_module(
        'envelopes.envelope_factory').InterpolationStrategyFactory
    if not hasattr(factory, 'canonical'):
        engine_lacks("InterpolationStrategyFactory.canonical assente")
    assert canonical_interp(name) == factory.canonical(name)


def _random_envelope_bodies(seed: int, n: int):
    """Corpi casuali che mescolano ogni forma, validi e malformati, scritti
    come li scrive uno YAML (bool, null, stringhe, infiniti)."""
    import random

    R = random.Random(seed)
    nums = [0, 1, 0.5, 2, 5, 10, 100, 150, -10, True, False, 'a', None,
            float('inf'), [1, 2]]
    interps = ['linear', 'cubic', 'step', 'Step', ' linear ', '', '   ',
               'banana', None, 5]
    dists = [None, 'linear', 'exponential', 'logarithmic', 'banana',
             {'type': 'geometric', 'ratio': 1.5}, {'type': None},
             {'type': 5}, {'ratio': 1.5}, {},
             {'type': 'power', 'exponent': 2}]

    def num():
        if R.random() < 0.3:
            return R.choice(nums)
        return R.choice([0, 0.1, 0.3, 0.5, 1, 2])

    def punto():
        r = R.random()
        if r < 0.6:
            return [num(), num()]
        if r < 0.8:
            return [num(), num(), R.choice(interps)]
        if r < 0.9:
            if R.random() < 0.5:
                return {'t': num(), 'v': num()}
            return {'t': num(), 'v': num(), 'type': R.choice(interps)}
        return R.choice([[num()], 'x', 3, [num(), num(), num(), num()]])

    def punto_pattern():
        x = (R.choice([0, 25, 50, 75, 100, 150, -10, True, 'a'])
             if R.random() < 0.2 else R.choice([0, 25, 50, 75, 100]))
        r = R.random()
        if r < 0.7:
            return [x, num() if R.random() < 0.3 else 1]
        if r < 0.9:
            return [x, 1, R.choice(interps)]
        return R.choice([[[0, 1], [1, 2]], [x], 'q'])

    def x_di(p):
        if isinstance(p, list) and p and isinstance(p[0], (int, float)):
            return p[0]
        return 0

    def compatto():
        n_reps = (R.choice([1, 2, 4, 0, True, 2.0]) if R.random() < 0.3
                  else R.choice([1, 2, 4]))
        pattern = [punto_pattern() for _ in range(R.randint(0, 4))]
        if R.random() < 0.8:
            pattern.sort(key=x_di)
        fine = num() if R.random() < 0.3 else R.choice([0.5, 1, 2, 3, 5])
        c = [pattern, fine, n_reps]
        lunghezza = R.randint(3, 6)
        if lunghezza >= 4:
            c.append(R.choice(interps) if R.random() < 0.5 else None)
        if lunghezza >= 5:
            c.append(R.choice(dists))
        if lunghezza >= 6:
            c.append(R.choice([True, False, None]))
        return c

    def gruppo():
        return [[punto() for _ in range(R.randint(0, 3))], R.choice(interps)]

    def elemento():
        r = R.random()
        if r < 0.5:
            return punto()
        return compatto() if r < 0.75 else gruppo()

    def corpo():
        r = R.random()
        if r < 0.2:
            b = compatto()
        elif r < 0.3:
            b = gruppo()
        elif r < 0.35:
            b = []
        else:
            b = [elemento() for _ in range(R.randint(1, 4))]
        if R.random() < 0.25:
            d = {'points': b}
            if R.random() < 0.5:
                d['type'] = R.choice(interps)
            if R.random() < 0.15:
                d['time_unit'] = 'normalized'
            return d
        return b

    return [(corpo(), R.choice(['absolute', 'normalized']))
            for _ in range(n)]


def test_envelope_shape_mirror_fuzz_matches_engine(pge, tmp_path,
                                                   monkeypatch):
    """Duemila corpi seminati: dove il mirror parla, dice il guard del motore.

    Il contratto ha un verso: un rosso del mirror su un corpo che il motore
    costruisce, o un rosso su un guard diverso dal suo, e' un errore; un
    silenzio del mirror dove il motore rifiuta e' ammesso — e' la direzione
    sicura, e succede dove l'istante di partenza di un compatto non si decide
    (vedi `envelope_guards`) — ma resta raro: se cresce, il mirror ha perso
    un guard. Un rifiuto del motore che non e' un errore di forma (una
    divisione per zero nelle tangenti della cubica con una y infinita) non
    e' affare del mirror e non conta.
    """
    from granular_ls.envelope_guards import check_envelope_shape
    from granular_ls.schema_bridge import _import_pge_module

    try:
        create_scaled_envelope = _import_pge_module(
            'envelopes.envelope').create_scaled_envelope
    except Exception:
        engine_lacks("engine senza Envelope importabile in questo checkout")
    eccezioni = _import_pge_module('shared.exceptions')
    monkeypatch.chdir(tmp_path)

    corpi = _random_envelope_bodies(seed=62, n=2000)
    silenzi, falsi = 0, []
    for body, time_mode in corpi:
        try:
            create_scaled_envelope(body, 10.0, time_mode)
            motore = None
        except eccezioni.InvalidFieldValueError as exc:
            motore = str(exc.field)[len('envelope.'):]
        except eccezioni.ParameterBoundError:
            motore = 'compact.time_dist'
        except (ValueError, TypeError, ZeroDivisionError, OverflowError):
            continue
        issue = check_envelope_shape(body, time_mode)
        ls = None if issue is None else issue.where
        if ls == motore:
            continue
        if ls is None:
            silenzi += 1
        else:
            falsi.append((body, time_mode, motore, ls))

    assert falsi == [], "\n".join(
        f"{b!r} ({tm}): motore {m!r}, LS {l!r}" for b, tm, m, l in falsi[:10])
    assert silenzi <= len(corpi) // 100, (
        f"{silenzi} silenzi su {len(corpi)}: il mirror tace dove il motore "
        f"rifiuta piu' di quanto l'istante indecidibile giustifichi")


def _load_parse_strategy_kwarg():
    """`_parse_strategy_kwarg`, la funzione vera, senza voices_controller.py.

    Il modulo importa il `VoiceManager` e con lui numpy; la funzione usa solo
    `Envelope`, le eccezioni e il riconoscimento delle espressioni, che si
    importano senza. Stessa estrazione di `_load_init_grain_reverse`.
    """
    import ast
    from granular_ls.schema_bridge import _import_pge_module

    sorgente = Path(PGE_SRC) / 'pge' / 'controllers' / 'voices_controller.py'
    if not sorgente.exists():
        engine_lacks("controllers/voices_controller.py non in questo checkout")
    tree = ast.parse(sorgente.read_text(encoding='utf-8'))
    nodi = [n for n in tree.body
            if (isinstance(n, ast.FunctionDef)
                and n.name == '_parse_strategy_kwarg')
            or (isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == '_STRATEGY_KWARG_HINT'
                for t in n.targets))]
    if not any(isinstance(n, ast.FunctionDef) for n in nodi):
        engine_lacks("engine senza _parse_strategy_kwarg (PGE #288)")
    try:
        envelope = _import_pge_module('envelopes.envelope')
        espressioni = _import_pge_module('expressions.expression')
        campi = _import_pge_module('expressions.fields')
    except Exception:
        engine_lacks("engine senza i moduli di _parse_strategy_kwarg")
    eccezioni = _import_pge_module('shared.exceptions')
    namespace = {
        'Envelope': envelope.Envelope,
        'create_scaled_envelope': envelope.create_scaled_envelope,
        'outer_parenthesized': espressioni.outer_parenthesized,
        'EXPRESSION_FIELDS': campi.EXPRESSION_FIELDS,
        'InvalidFieldValueError': eccezioni.InvalidFieldValueError,
        'ExpressionError': getattr(eccezioni, 'ExpressionError', Exception),
    }
    import __future__
    modulo = ast.Module(body=nodi, type_ignores=[])
    ast.fix_missing_locations(modulo)
    # Il modulo del motore ha `from __future__ import annotations`: le
    # annotazioni della firma restano stringhe, come la' dentro.
    exec(compile(modulo, str(sorgente), 'exec',
                 flags=__future__.annotations.compiler_flag,
                 dont_inherit=True), namespace)
    return namespace['_parse_strategy_kwarg']


VOICE_KWARG_CORPUS = [
    3, 0.5, 'major', [[0, 1], [1, 2]], {'points': [[0, 1], [1, 2]]},
    [_PAT, 1.0, 2], [[[0, 1], [1, 2]], 'step'],
    [1, 2, 3], [], {'a': 1}, [[1, 2, 3]], {'type': 'linear'},
    [_PAT, 1.0, 0], [[[0, 1]], 'linear'], {'points': None},
    {'time_mode': 'normalized', 'points': [_PAT, 1.0, True]},
]


@pytest.mark.parametrize('value', VOICE_KWARG_CORPUS,
                         ids=lambda v: repr(v)[:50])
def test_voice_kwarg_mirror_matches_engine(pge, value, tmp_path,
                                           monkeypatch):
    """Un kwarg che non e' un envelope si ferma al parse (PGE #288); uno che
    lo e' passa dai guard di forma. Il campo e' quello del kwarg."""
    from granular_ls.envelope_guards import check_voice_kwarg
    from granular_ls.schema_bridge import _import_pge_module

    parse = _load_parse_strategy_kwarg()
    eccezioni = _import_pge_module('shared.exceptions')
    monkeypatch.chdir(tmp_path)

    try:
        parse(value, 10.0, 'absolute', field='voices.pan.step')
        motore = None
    except eccezioni.InvalidFieldValueError as exc:
        assert exc.field == 'voices.pan.step'
        motore = 'rifiuta'
    issue = check_voice_kwarg(value, 'absolute')
    ls = None if issue is None else 'rifiuta'
    assert ls == motore, f"Drift su {value!r}: motore {motore}, LS {ls}"


# La tabella per chiave del motore (tests/core/test_stream_guard_di_forma.py),
# attraverso il provider con lo schema vero: ogni chiave che il motore
# costruisce come envelope deve arrivare alla fase 20 con il suo nome. Una
# chiave che lo schema rinominasse, o che `_envelope_value_nodes` smettesse di
# elencare, cadrebbe qui invece di tornare un falso verde.
_STREAM_FORMA = (
    "streams:\n"
    "  - stream_id: s1\n"
    "    onset: 0.0\n"
    "    duration: 2.0\n"
    "    sample: tone.wav\n"
)

CHIAVI_FORMA_MOTORE = {
    'density': "    density: {c}\n",
    'volume': "    volume: {c}\n",
    'grain.duration': "    grain:\n      duration: {c}\n",
    'grain.duration_range': "    grain:\n      duration_range: {c}\n",
    'pointer.speed_ratio': "    pointer:\n      speed_ratio: {c}\n",
    'pitch.semitones': "    pitch:\n      semitones: {c}\n",
    'voices.num_voices': "    voices:\n      num_voices: {c}\n",
    'voices.scatter': "    voices:\n      num_voices: 2\n      scatter: {c}\n",
    'voices.pan.step': ("    voices:\n      num_voices: 2\n      pan:\n"
                        "        strategy: step\n        step: {c}\n"),
    'grain.envelope.curve': ("    grain:\n      envelope:\n"
                             "        from: hanning\n        to: bartlett\n"
                             "        curve: {c}\n"),
}

CORPI_FORMA_MOTORE = {
    'bp_group_un_punto': [[[[0, 0]], 'linear'], [1.0, 0]],
    'n_reps_zero': [[[0, 0], [100, 0]], 1.0, 0],
    'n_reps_oltre_il_tetto': [[[0, 0], [100, 0]], 1.0, 100_001],
    'n_reps_booleano': [[[0, 0], [100, 0]], 1.0, True],
    'end_time_booleano': [[[0, 0], [100, 0]], True, 2],
    'x_oltre_cento': [[[0, 0], [150, 0]], 1.0, 2],
    'x_indietro': [[[100, 0], [0, 0]], 1.0, 2],
    'y_non_numerica': [[[0, 'a'], [100, 0]], 1.0, 2],
    'y_booleana': [[[0, True], [100, 0]], 1.0, 2],
    'distribuzione_ignota': [[[0, 0], [100, 0]], 1.0, 2, 'linear', 'banana'],
    'interp_per_punto_ignoto': [[0, 0, 'banana'], [1.0, 0]],
}


@pytest.mark.parametrize('difetto', list(CORPI_FORMA_MOTORE))
@pytest.mark.parametrize('campo', list(CHIAVI_FORMA_MOTORE))
def test_forma_envelope_sotto_ogni_chiave_dello_schema(pge, campo, difetto):
    import json
    from granular_ls.providers.diagnostic_provider import DiagnosticProvider
    from granular_ls.schema_bridge import SchemaBridge

    bridge = SchemaBridge.from_python_path(PGE_SRC)
    corpo = json.dumps(CORPI_FORMA_MOTORE[difetto])
    yaml_text = _STREAM_FORMA + CHIAVI_FORMA_MOTORE[campo].format(c=corpo)
    errs = [d for d in DiagnosticProvider(bridge).get_diagnostics(yaml_text)
            if d.message.startswith(f"'{campo}':")
            and 'non è ammesso' in d.message]
    assert len(errs) == 1, (campo, difetto,
                            [d.message for d in errs])


# Le due chiavi con un mirror proprio passano dallo stesso specchio dopo la
# loro semantica: il corpus della forma, sotto ciascuna, deve dare lo stesso
# verdetto del motore. Sotto `deviation_probability` le y del corpus (1, 2)
# sono probabilita' lecite; sotto `grain.read_direction` il 2 diventa -1.

def _verso(obj):
    """Il corpo con le y del corpus portate nel dominio del verso."""
    if isinstance(obj, list):
        if (len(obj) >= 2 and isinstance(obj[0], (int, float))
                and not isinstance(obj[0], bool)
                and obj[1] == 2 and not isinstance(obj[1], bool)):
            obj = [obj[0], -1] + obj[2:]
        return [_verso(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _verso(v) for k, v in obj.items()}
    return obj


@pytest.mark.parametrize('body', ENVELOPE_SHAPE_CORPUS,
                         ids=lambda v: repr(v)[:60])
def test_deviation_probability_passa_dallo_specchio_unico(pge, body,
                                                         tmp_path,
                                                         monkeypatch):
    import copy
    from granular_ls.deviation_probability import check_envelope_body
    from granular_ls.schema_bridge import _import_pge_module

    try:
        GateFactory = _import_pge_module('parameters.gate_factory').GateFactory
    except Exception:
        engine_lacks("engine senza GateFactory importabile in questo checkout")
    monkeypatch.chdir(tmp_path)

    try:
        GateFactory.create_gate(
            deviation_probability={'volume': copy.deepcopy(body)},
            param_key='volume', duration=10.0)
        motore_rifiuta = False
    except Exception:
        motore_rifiuta = True
    ls_rifiuta = check_envelope_body(copy.deepcopy(body),
                                     param_key='volume') is not None
    assert ls_rifiuta == motore_rifiuta, (
        f"Drift su {body!r}: motore "
        f"{'rifiuta' if motore_rifiuta else 'accetta'}, "
        f"LS {'rifiuta' if ls_rifiuta else 'accetta'}")


@pytest.mark.parametrize('body', [_verso(b) for b in ENVELOPE_SHAPE_CORPUS],
                         ids=lambda v: repr(v)[:60])
def test_read_direction_passa_dallo_specchio_unico(pge, body, tmp_path,
                                                   monkeypatch):
    import copy
    from granular_ls.read_direction import check_read_direction
    from granular_ls.schema_bridge import _import_pge_module

    try:
        normalize = _import_pge_module(
            'parameters.read_direction').normalize_read_direction
        create_scaled_envelope = _import_pge_module(
            'envelopes.envelope').create_scaled_envelope
    except Exception:
        engine_lacks("engine senza read_direction o Envelope importabili")
    eccezioni = _import_pge_module('shared.exceptions')
    monkeypatch.chdir(tmp_path)

    try:
        value = normalize(copy.deepcopy(body))
        if isinstance(value, dict):
            create_scaled_envelope(value, 10.0, 'absolute')
        motore_rifiuta = False
    except (eccezioni.InvalidFieldValueError, eccezioni.ParameterBoundError):
        motore_rifiuta = True
    ls_rifiuta = check_read_direction(copy.deepcopy(body)) is not None
    assert ls_rifiuta == motore_rifiuta, (
        f"Drift su {body!r}: motore "
        f"{'rifiuta' if motore_rifiuta else 'accetta'}, "
        f"LS {'rifiuta' if ls_rifiuta else 'accetta'}")
