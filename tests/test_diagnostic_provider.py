# tests/test_diagnostic_provider.py
"""
Suite TDD - FASE RED per diagnostic_provider.py

Modulo sotto test (non ancora esistente):
    granular_ls/providers/diagnostic_provider.py

Responsabilita' del modulo:
    Analizzare un documento YAML completo e produrre una lista di
    Diagnostic LSP che segnalano errori e avvisi all'utente.

Differenza rispetto agli altri provider:
    CompletionProvider e HoverProvider lavorano su un singolo punto
    del documento (posizione cursore). DiagnosticProvider lavora
    sull'intero documento e viene chiamato ogni volta che il testo cambia.
    Non riceve un YamlContext: analizza il documento da solo.

Tipi di diagnostica implementati:

    1. EXCLUSIVE_GROUP VIOLATION (Warning)
       Due o piu' parametri dello stesso exclusive_group sono presenti
       nello stesso documento. Es. 'fill_factor' e 'density' insieme.
       Severita': Warning (l'utente potrebbe volerlo, ma e' sospetto).

    2. VALUE OUT OF BOUNDS (Error)
       Un valore numerico e' fuori dal range [min_val, max_val] del parametro.
       Es. density: -5  (min e' 0.01)
       Severita': Error (il motore granulare rifiutera' il valore).

Struttura Diagnostic LSP attesa:
    range    : Range(start=Position(line, char), end=Position(line, char))
    message  : stringa descrittiva del problema
    severity : DiagnosticSeverity.Warning o DiagnosticSeverity.Error
    source   : 'granular-ls' (identifica il nostro server)

Parsing del documento:
    Il DiagnosticProvider fa il suo parsing interno riga per riga,
    simile a YamlAnalyzer ma con obiettivo diverso: estrarre coppie
    chiave-valore con le loro posizioni di riga per costruire il Range.

Organizzazione:
    1.  DiagnosticProvider - costruzione
    2.  get_diagnostics - documento vuoto ritorna lista vuota
    3.  get_diagnostics - documento valido senza problemi ritorna vuoto
    4.  get_diagnostics - exclusive_group violation (Warning)
    5.  get_diagnostics - valore fuori bounds (Error)
    6.  get_diagnostics - struttura Diagnostic (range, message, severity, source)
    7.  get_diagnostics - valore non numerico ignorato (no crash)
    8.  get_diagnostics - parametro senza bounds ignorato
    9.  get_diagnostics - multipli problemi nello stesso documento
    10. Edge cases
"""

import pytest
from lsprotocol.types import Diagnostic, DiagnosticSeverity

from granular_ls.schema_bridge import SchemaBridge
from granular_ls.providers.diagnostic_provider import DiagnosticProvider


# =============================================================================
# FIXTURES
# =============================================================================

def make_raw_spec(name, yaml_path, default=0.0, is_smart=True,
                  exclusive_group=None, group_priority=99):
    return {
        'name': name, 'yaml_path': yaml_path, 'default': default,
        'is_smart': is_smart, 'exclusive_group': exclusive_group,
        'group_priority': group_priority, 'range_path': None, 'deviation_probability_key': None,
    }

def make_raw_bounds(min_val, max_val, variation_mode='additive'):
    return {
        'min_val': min_val, 'max_val': max_val,
        'min_range': 0.0, 'max_range': 0.0,
        'default_jitter': 0.0, 'variation_mode': variation_mode,
    }


@pytest.fixture
def bridge():
    raw = {
        'specs': [
            make_raw_spec('density', 'density', default=None,
                          exclusive_group='density_mode', group_priority=2),
            make_raw_spec('fill_factor', 'fill_factor', default=2,
                          exclusive_group='density_mode', group_priority=1),
            make_raw_spec('distribution', 'distribution', default=0.0),
            make_raw_spec('volume', 'volume', default=0.0),
            make_raw_spec('grain_duration', 'grain.duration', default=0.05),
            make_raw_spec('pitch_semitones', 'pitch.semitones', default=None,
                          exclusive_group='pitch_mode', group_priority=1),
            make_raw_spec('pitch_ratio', 'pitch.ratio', default=1.0,
                          exclusive_group='pitch_mode', group_priority=2),
            make_raw_spec('effective_density', '_internal_calc_',
                          default=0.0, is_smart=False),
        ],
        'bounds': {
            # Nessun tetto da PGE #272: resta il pavimento, guardia contro
            # la divisione in `1.0 / density`.
            'density':        make_raw_bounds(0.01, None),
            'fill_factor':    make_raw_bounds(0.001, 50.0),
            'distribution':   make_raw_bounds(0.0, 1.0),
            'volume':         make_raw_bounds(-60.0, 0.0),
            'grain_duration': make_raw_bounds(0.001, 10.0),
            'pitch_semitones':make_raw_bounds(-48.0, 48.0,
                                              variation_mode='quantized'),
            'pitch_ratio':    make_raw_bounds(0.01, 10.0),
        },
        # Le chiavi che il motore consulta dentro `deviation_probability:`
        # (gate_factory: `if param_key in deviation_probability`). Gli spec
        # sintetici qui sopra non portano `deviation_probability_key`, quindi
        # senza questo override la mappa non avrebbe nessuna chiave nota e
        # ogni corpo verrebbe saltato. Ricopiate dal motore reale, dove la
        # parita' le rilegge dallo schema.
        'deviation_probability_keys': [
            'volume', 'pan', 'duration', 'envelope', 'reverse',
            'read_direction', 'pointer', 'pitch',
        ],
    }
    return SchemaBridge(raw)


# =============================================================================
# 1. DiagnosticProvider - costruzione
# =============================================================================

class TestDiagnosticProviderConstruction:

    def test_costruzione_con_bridge(self, bridge):
        provider = DiagnosticProvider(bridge)
        assert provider is not None

    def test_richiede_bridge(self):
        with pytest.raises(TypeError):
            DiagnosticProvider()


# =============================================================================
# 2. get_diagnostics - documento vuoto
# =============================================================================

class TestGetDiagnosticsDocumentoVuoto:

    def test_documento_vuoto_ritorna_lista_vuota(self, bridge):
        provider = DiagnosticProvider(bridge)
        result = provider.get_diagnostics("")
        assert result == []

    def test_documento_solo_commenti_ritorna_lista_vuota(self, bridge):
        provider = DiagnosticProvider(bridge)
        result = provider.get_diagnostics("# commento\n# altro commento\n")
        assert result == []

    def test_documento_solo_newline_ritorna_lista_vuota(self, bridge):
        provider = DiagnosticProvider(bridge)
        result = provider.get_diagnostics("\n\n\n")
        assert result == []

    def test_ritorna_sempre_lista(self, bridge):
        provider = DiagnosticProvider(bridge)
        assert isinstance(provider.get_diagnostics(""), list)
        assert isinstance(provider.get_diagnostics("density: 100"), list)


# =============================================================================
# 3. get_diagnostics - documento valido senza problemi
# =============================================================================

class TestGetDiagnosticsDocumentoValido:

    def test_solo_density_nessun_problema(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density: 100\n"
        result = provider.get_diagnostics(yaml)
        assert result == []

    def test_solo_fill_factor_nessun_problema(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "fill_factor: 5\n"
        result = provider.get_diagnostics(yaml)
        assert result == []

    def test_volume_nel_range_nessun_problema(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "volume: -6\n"
        result = provider.get_diagnostics(yaml)
        assert result == []

    def test_piu_parametri_validi_nessun_problema(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density: 100\nvolume: -6\ndistribution: 0.5\n"
        result = provider.get_diagnostics(yaml)
        assert result == []


# =============================================================================
# 4. get_diagnostics - exclusive_group violation
# =============================================================================

class TestGetDiagnosticsExclusiveGroup:

    def test_density_e_fill_factor_insieme_produce_warning(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "fill_factor: 5\ndensity: 100\n"
        result = provider.get_diagnostics(yaml)
        assert len(result) >= 1

    def test_violation_e_warning_non_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "fill_factor: 5\ndensity: 100\n"
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning]
        assert len(warnings) >= 1

    def test_violation_message_menziona_il_gruppo(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "fill_factor: 5\ndensity: 100\n"
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning]
        assert any('density_mode' in d.message for d in warnings)

    def test_violation_message_menziona_entrambe_le_chiavi(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "fill_factor: 5\ndensity: 100\n"
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning]
        messages = ' '.join(d.message for d in warnings)
        assert 'fill_factor' in messages or 'density' in messages

    def test_pitch_semitones_e_ratio_insieme_produce_error(self, bridge):
        # Superficie unit-driven: piu' chiavi-unità nello stesso blocco
        # pitch e' un Error del motore (non piu' Warning da pitch_mode).
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    pitch:\n"
            "      semitones: 12\n"
            "      ratio: 2.0\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'sola unit' in d.message.lower()]
        assert len(errors) == 2  # uno per ciascuna chiave-unità

    def test_un_solo_membro_del_gruppo_nessun_warning(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "fill_factor: 5\n"
        result = provider.get_diagnostics(yaml)
        exclusive_warnings = [
            d for d in result
            if d.severity == DiagnosticSeverity.Warning
            and 'density_mode' in d.message
        ]
        assert exclusive_warnings == []


# =============================================================================
# 5. get_diagnostics - valore fuori bounds
# =============================================================================

class TestGetDiagnosticsValueOutOfBounds:

    def test_density_negativa_produce_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density: -5\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert len(errors) >= 1

    def test_density_zero_produce_error(self, bridge):
        """density min_val e' 0.01, quindi 0 e' fuori range."""
        provider = DiagnosticProvider(bridge)
        yaml = "density: 0\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert len(errors) >= 1

    def test_density_nel_range_nessun_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density: 100\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert errors == []

    def test_volume_sopra_zero_produce_error(self, bridge):
        """volume max_val e' 0.0, quindi 5 e' fuori range."""
        provider = DiagnosticProvider(bridge)
        yaml = "volume: 5\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert len(errors) >= 1

    def test_volume_sotto_meno60_produce_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "volume: -100\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert len(errors) >= 1

    def test_error_message_menziona_nome_parametro(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density: -5\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert any('density' in d.message for d in errors)

    def test_error_message_menziona_il_range(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density: -5\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        messages = ' '.join(d.message for d in errors)
        assert '0.01' in messages or '4000' in messages


# =============================================================================
# 6. get_diagnostics - struttura Diagnostic
# =============================================================================

class TestGetDiagnosticsStruttura:

    def _get_first_diagnostic(self, bridge, yaml):
        provider = DiagnosticProvider(bridge)
        result = provider.get_diagnostics(yaml)
        assert len(result) > 0
        return result[0]

    def test_diagnostic_e_oggetto_lsp(self, bridge):
        d = self._get_first_diagnostic(bridge, "density: -5\n")
        assert isinstance(d, Diagnostic)

    def test_diagnostic_ha_range(self, bridge):
        d = self._get_first_diagnostic(bridge, "density: -5\n")
        assert d.range is not None

    def test_diagnostic_range_line_corretto(self, bridge):
        """density e' alla riga 0 del documento."""
        d = self._get_first_diagnostic(bridge, "density: -5\n")
        assert d.range.start.line == 0

    def test_diagnostic_range_line_seconda_riga(self, bridge):
        """Se il problema e' alla riga 1, range.start.line deve essere 1."""
        provider = DiagnosticProvider(bridge)
        yaml = "volume: -6\ndensity: -5\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert any(d.range.start.line == 1 for d in errors)

    def test_diagnostic_ha_message_non_vuoto(self, bridge):
        d = self._get_first_diagnostic(bridge, "density: -5\n")
        assert isinstance(d.message, str)
        assert len(d.message) > 0

    def test_diagnostic_source_e_granular_ls(self, bridge):
        d = self._get_first_diagnostic(bridge, "density: -5\n")
        assert d.source == 'granular-ls'

    def test_diagnostic_severity_e_impostata(self, bridge):
        d = self._get_first_diagnostic(bridge, "density: -5\n")
        assert d.severity in (DiagnosticSeverity.Error,
                               DiagnosticSeverity.Warning,
                               DiagnosticSeverity.Information,
                               DiagnosticSeverity.Hint)


# =============================================================================
# 7. get_diagnostics - valori non numerici ignorati
# =============================================================================

class TestGetDiagnosticsValoriNonNumerici:
    """
    Valori non numerici (stringhe, liste, None) non devono causare errori
    di bounds: non possiamo confrontarli con min/max numerici.
    """

    def test_valore_stringa_non_produce_bounds_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density: molto_denso\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert errors == []

    def test_valore_lista_non_produce_bounds_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density: [[0, 100], [5, 200]]\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert errors == []

    def test_valore_vuoto_non_produce_bounds_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density:\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert errors == []

    def test_nessun_crash_su_yaml_malformato(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density: { broken: yaml\nvolume: -6\n"
        result = provider.get_diagnostics(yaml)
        assert isinstance(result, list)


# =============================================================================
# 8. get_diagnostics - parametro senza bounds ignorato
# =============================================================================

class TestGetDiagnosticsParametroSenzaBounds:

    def test_parametro_senza_bounds_non_produce_error(self):
        raw = {
            'specs': [make_raw_spec('orphan', 'orphan')],
            'bounds': {},
        }
        b = SchemaBridge(raw)
        provider = DiagnosticProvider(b)
        yaml = "orphan: 999\n"
        result = provider.get_diagnostics(yaml)
        assert result == []


# =============================================================================
# 9. get_diagnostics - multipli problemi
# =============================================================================

class TestGetDiagnosticsMultipliProblemi:

    def test_due_valori_fuori_range_produce_due_errori(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "density: -5\nvolume: 10\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert len(errors) >= 2

    def test_exclusive_group_e_bounds_insieme(self, bridge):
        """Entrambi i tipi di problema nello stesso documento."""
        provider = DiagnosticProvider(bridge)
        yaml = "fill_factor: 5\ndensity: -5\n"
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning]
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error]
        assert len(warnings) >= 1
        assert len(errors) >= 1

    def test_tutti_i_diagnostici_hanno_source(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = "fill_factor: 5\ndensity: -5\nvolume: 10\n"
        result = provider.get_diagnostics(yaml)
        for d in result:
            assert d.source == 'granular-ls'


# =============================================================================
# 10. Edge cases
# =============================================================================

class TestGetDiagnosticsEdgeCases:

    def test_bridge_vuoto_sempre_lista_vuota(self):
        b = SchemaBridge({'specs': [], 'bounds': {}})
        provider = DiagnosticProvider(b)
        assert provider.get_diagnostics("qualsiasi: testo\n") == []

    def test_documento_none_non_solleva(self, bridge):
        provider = DiagnosticProvider(bridge)
        result = provider.get_diagnostics(None)
        assert isinstance(result, list)

    def test_chiamate_ripetute_stesso_risultato(self, bridge):
        """Idempotenza: stesso documento -> stessi diagnostici."""
        provider = DiagnosticProvider(bridge)
        yaml = "density: -5\n"
        r1 = provider.get_diagnostics(yaml)
        r2 = provider.get_diagnostics(yaml)
        assert len(r1) == len(r2)
        assert all(d1.message == d2.message for d1, d2 in zip(r1, r2))

    def test_parametro_interno_non_analizzato(self, bridge):
        """effective_density e' interno, non deve produrre diagnostici."""
        provider = DiagnosticProvider(bridge)
        yaml = "effective_density: -999\n"
        result = provider.get_diagnostics(yaml)
        assert result == []

    def test_chiave_sconosciuta_ignorata(self, bridge):
        """Chiavi non nel bridge vengono ignorate silenziosamente."""
        provider = DiagnosticProvider(bridge)
        yaml = "parametro_sconosciuto: 999\n"
        result = provider.get_diagnostics(yaml)
        assert result == []


# =============================================================================
# MODIFICA E - Parser lista nel DiagnosticProvider
# =============================================================================

class TestGetDiagnosticsListaStreams:
    """
    Il DiagnosticProvider deve analizzare correttamente la struttura
    con streams in lista. I parametri dentro ogni elemento lista
    devono essere valutati come se fossero a root level dello stream,
    non come figli del blocco 'streams:'.

    Struttura:
        streams:
          - stream_id: s1
            onset: 0.0
            density: -5        <- deve produrre Error (fuori bounds)
            fill_factor: 3
            density: 100       <- violation exclusive_group (density_mode)
    """

    def test_valore_fuori_bounds_dentro_stream_lista(self, bridge):
        """density: -5 dentro uno stream lista produce Error."""
        provider = DiagnosticProvider(bridge)
        yaml = "streams:\n  - stream_id: s1\n    density: -5\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error]
        assert len(errors) >= 1

    def test_error_riga_corretta_dentro_lista(self, bridge):
        """L'errore punta alla riga corretta dentro la lista."""
        provider = DiagnosticProvider(bridge)
        yaml = "streams:\n  - stream_id: s1\n    density: -5\n"
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error]
        assert any(d.range.start.line == 2 for d in errors)

    def test_exclusive_group_violation_dentro_lista(self, bridge):
        """fill_factor e density insieme dentro uno stream producono Warning."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    fill_factor: 3\n"
            "    density: 100\n"
        )
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning]
        assert len(warnings) >= 1

    def test_stream_valido_nella_lista_nessun_errore(self, bridge):
        """Uno stream corretto dentro la lista non produce diagnostici."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: file.wav\n"
            "    density: 100\n"
            "    volume: -6\n"
        )
        result = provider.get_diagnostics(yaml)
        assert result == []

    def test_due_stream_nella_lista_errori_separati(self, bridge):
        """Errori in stream diversi vengono tutti rilevati."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    density: -5\n"
            "  - stream_id: s2\n"
            "    volume: 10\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error]
        assert len(errors) >= 2

    def test_parametri_annidati_dentro_stream_lista(self, bridge):
        """Parametri in blocchi annidati (grain:) dentro la lista vengono analizzati."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    grain:\n"
            "      duration: -0.5\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error]
        assert len(errors) >= 1

    def test_blocco_streams_senza_trattino_ignorato(self, bridge):
        """Un valore direttamente su 'streams:' non causa crash."""
        provider = DiagnosticProvider(bridge)
        yaml = "streams: null\n"
        result = provider.get_diagnostics(yaml)
        assert isinstance(result, list)


# =============================================================================
# Diagnostica campi obbligatori mancanti nello stream
# =============================================================================

class TestGetDiagnosticsMandatoryStreamFields:
    """
    I campi obbligatori di ogni stream sono due: stream_id, sample.
    Se uno manca, il provider deve produrre un Warning con il nome del campo.

    Fuori restano i due campi che il motore risolve da solo: `duration`
    (PGE #205) vale la durata del file audio dichiarato in `sample`, `onset`
    (PGE #220) vale l'origine della timeline.
    """

    def test_stream_completo_nessun_warning(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: file.wav\n"
        )
        result = provider.get_diagnostics(yaml)
        mandatory_warnings = [
            d for d in result
            if d.severity == DiagnosticSeverity.Warning
            and any(f in d.message for f in ['stream_id','onset','duration','sample'])
        ]
        assert mandatory_warnings == []

    def test_stream_senza_stream_id_produce_warning(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: file.wav\n"
        )
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result if 'stream_id' in d.message]
        assert len(warnings) >= 1

    def test_stream_senza_onset_non_produce_diagnostiche(self, bridge):
        """PGE #220: `onset` e' opzionale — assente vale l'origine della
        timeline. Segnalarlo sarebbe un falso positivo su ogni YAML valido che
        sfrutta il default, come lo era per `duration` prima di PGE #205."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    duration: 10.0\n"
            "    sample: file.wav\n"
        )
        result = provider.get_diagnostics(yaml)
        assert result == []

    def test_onset_senza_valore_non_produce_diagnostiche(self, bridge):
        """`onset:` senza valore e' `onset: null`, che per il motore vale come
        chiave assente (PGE #220)."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset:\n"
            "    duration: 10.0\n"
            "    sample: file.wav\n"
        )
        result = provider.get_diagnostics(yaml)
        assert result == []

    def test_stream_con_le_due_sole_condizioni_non_produce_diagnostiche(self, bridge):
        """Lo stream minimo assoluto dopo PGE #205 e #220: stream_id e sample.
        E' il caso che riassume la nuova superficie — nessuno dei due default
        deve accendere un Warning, ne' da solo ne' insieme all'altro."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    sample: file.wav\n"
        )
        result = provider.get_diagnostics(yaml)
        assert result == []

    def test_stream_senza_duration_non_produce_diagnostiche(self, bridge):
        """PGE #205: `duration` e' opzionale — assente vale la durata del
        sample. Segnalarla sarebbe un falso positivo su ogni YAML valido che
        sfrutta il default."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    sample: file.wav\n"
        )
        result = provider.get_diagnostics(yaml)
        assert result == []

    def test_duration_senza_valore_non_produce_diagnostiche(self, bridge):
        """`duration:` senza valore e' `duration: null`, che per il motore
        vale come chiave assente (PGE #205)."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration:\n"
            "    sample: file.wav\n"
        )
        result = provider.get_diagnostics(yaml)
        assert result == []

    def test_stream_senza_sample_produce_warning(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
        )
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result if 'sample' in d.message]
        assert len(warnings) >= 1

    def test_warning_punta_alla_riga_del_trattino(self, bridge):
        """Il Warning deve puntare alla riga del marcatore '- ' dello stream."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: file.wav\n"
        )
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result if 'stream_id' in d.message]
        assert len(warnings) >= 1
        assert warnings[0].range.start.line == 1

    def test_due_stream_mancanze_separate(self, bridge):
        """Ogni stream segnala i propri campi mancanti indipendentemente."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - onset: 0.0\n"        # manca stream_id
            "    duration: 10.0\n"
            "    sample: a.wav\n"
            "  - stream_id: s2\n"
            "    onset: 5.0\n"
            "    duration: 5.0\n"     # manca sample
        )
        result = provider.get_diagnostics(yaml)
        stream_id_warn = [d for d in result if 'stream_id' in d.message]
        sample_warn    = [d for d in result if 'sample' in d.message]
        assert len(stream_id_warn) >= 1
        assert len(sample_warn) >= 1

    def test_severity_e_warning_non_error(self, bridge):
        """Campo mancante e' Warning, non Error."""
        provider = DiagnosticProvider(bridge)
        yaml = "streams:\n  - onset: 0.0\n    duration: 10.0\n    sample: f.wav\n"
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result if 'stream_id' in d.message]
        assert all(d.severity == DiagnosticSeverity.Warning for d in warnings)


# =============================================================================
# Diagnostica valori envelope fuori bounds
# =============================================================================

class TestGetDiagnosticsEnvelopeBounds:
    """
    Il DiagnosticProvider deve controllare i valori Y dei breakpoints
    negli envelope e produrre Error se escono dai bounds del parametro.
    """

    def test_envelope_standard_valore_valido_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density:\n"
            "      - [0.0, 100.0]\n"
            "      - [10.0, 500.0]\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error
                  and 'envelope' in d.message.lower()]
        assert errors == []

    def test_envelope_standard_valore_sopra_max_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    fill_factor:\n"
            "      - [0.0, 2.0]\n"
            "      - [10.0, 9999.0]\n"   # 9999 > 50 (max fill_factor)
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error]
        assert len(errors) >= 1

    def test_envelope_standard_valore_sotto_min_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density:\n"
            "      - [0.0, -5.0]\n"    # -5 < 0.01 (min density)
            "      - [10.0, 100.0]\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error]
        assert len(errors) >= 1

    def test_errore_punta_alla_riga_del_breakpoint(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density:\n"
            "      - [0.0, 100.0]\n"
            "      - [10.0, -5.0]\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error]
        # La riga del breakpoint fuori bounds e' la riga 7 (0-indexed)
        assert any(d.range.start.line == 7 for d in errors)

    def test_volume_valore_valido(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    volume:\n"
            "      - [0.0, -6.0]\n"
            "      - [10.0, 0.0]\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error
                  and 'envelope' in d.message.lower()]
        assert errors == []


class TestEnvelopeBoundsInline:
    """
    Envelope inline sulla riga della chiave: key: [[t, v], ...]

    Prima di questo check venivano validati solo i breakpoint block-style
    ('- [t, v]' su righe separate sotto una chiave nuda). Dalla issue #58 il
    valore si legge come YAML e le Y le estrae `envelope_y_paths`, per ogni
    grafia che il builder del motore costruisce: le altre sono in
    `TestEnvelopeBoundsOgniGrafia`.
    """

    @staticmethod
    def _stream(body: str) -> str:
        return (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            + body
        )

    def test_inline_fuori_bounds_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._stream("    density: [[0.0, 100.0], [10.0, -5.0]]\n")
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error
                  and 'fuori dai bounds' in d.message]
        assert len(errors) == 1
        assert "'density'" in errors[0].message
        assert '-5' in errors[0].message

    def test_inline_errore_punta_alla_riga_della_chiave(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._stream("    density: [[0.0, 100.0], [10.0, -5.0]]\n")
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error
                  and 'fuori dai bounds' in d.message]
        assert errors[0].range.start.line == 5

    def test_inline_dentro_bounds_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._stream("    density: [[0.0, 100.0], [10.0, 500.0]]\n")
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error]
        assert errors == []

    def test_inline_compact_loop_valida_y_del_pattern(self, bridge):
        provider = DiagnosticProvider(bridge)
        # Compact: [[[x_pct, y], ...], end_time, n_reps] — -5 nel pattern
        yaml = self._stream(
            "    density: [[[0, 100.0], [50, -5.0], [100, 100.0]], 10, 3]\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error
                  and 'fuori dai bounds' in d.message]
        assert len(errors) == 1
        assert '-5' in errors[0].message

    def test_inline_breakpoint_singolo_non_e_un_envelope(self, bridge):
        """`[t, v]` senza parentesi esterne non e' un envelope per il motore.

        `EnvelopeBuilder.parse` lo scorre elemento per elemento e alza
        `ValueError` sul primo numero, prima che un bound venga guardato: il
        render fallisce qualunque sia la Y. Dire «-80 fuori dai bounds»
        mandava a correggere la Y, e con `-30` al posto di `-80` il render
        sarebbe fallito lo stesso (issue #58).
        """
        provider = DiagnosticProvider(bridge)
        yaml = self._stream("    volume: [0.0, -80.0]\n")
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error
                  and 'fuori dai bounds' in d.message]
        assert errors == []

    def test_inline_risoluzione_per_chiave_locale(self, bridge):
        provider = DiagnosticProvider(bridge)
        # 'duration' dentro grain: risolve grain.duration (0.001, 10) per
        # chiave locale, come gia' avviene per i breakpoint block-style.
        yaml = self._stream(
            "    grain:\n"
            "      duration: [[0.0, 0.05], [10.0, 99.0]]\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error
                  and 'fuori dai bounds' in d.message]
        assert len(errors) == 1
        assert "'grain.duration'" in errors[0].message

    def test_inline_lista_non_numerica_ignorata(self, bridge):
        provider = DiagnosticProvider(bridge)
        # Lista di nomi (grain.envelope) e lista non parseabile su chiave
        # con bounds: entrambe ignorate (tolleranza, come il block-style).
        yaml = self._stream(
            "    grain:\n"
            "      envelope: [hanning, hamming]\n"
            "    density: [alto, basso]\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if d.severity == DiagnosticSeverity.Error
                  and 'fuori dai bounds' in d.message]
        assert errors == []


# Le grafie della issue #58: ogni forma che il builder del motore costruisce,
# inline e a blocchi. `{y}` e' la Y del breakpoint in esame; il test la riempie
# con `0` (sotto il pavimento di fill_factor, 0.001) e con `1` (dentro).
#
#   (id, corpo sotto lo stream, riga 0-based dove sta la Y)
#
# Prima di #58 le righe da «bp group nudo» in giu' tacevano tutte: il valore
# veniva letto riga per riga con `ast.literal_eval`, che non e' YAML — una
# parola nuda (`cubic`) o una chiave senza virgolette (`{t: 0}`) non e' un
# letterale Python, e un valore che comincia con `{` non entrava nemmeno.
GRAFIE_ISSUE_58 = [
    ('lista inline', "    fill_factor: [[0, {y}], [10, 5]]\n", 5),
    ('lista a blocchi',
     "    fill_factor:\n      - [0, {y}]\n      - [10, 5]\n", 6),
    ('compact', "    fill_factor: [[[0, {y}], [100, 5]], 10, 4]\n", 5),
    ('bp group quotato',
     "    fill_factor: [[[0, {y}], [10, 5]], 'cubic']\n", 5),
    ('bp group nudo', "    fill_factor: [[[0, {y}], [10, 5]], cubic]\n", 5),
    ('bp group a blocchi',
     "    fill_factor:\n      - [[0, {y}], [10, 5]]\n      - cubic\n", 6),
    ('misto', "    fill_factor: [[0, 1], [[[5, {y}], [10, 5]], cubic]]\n", 5),
    ('interp per punto', "    fill_factor: [[0, {y}, step], [10, 5]]\n", 5),
    ('dict type/points',
     "    fill_factor: {{type: cubic, points: [[0, {y}], [10, 5]]}}\n", 5),
    ('dict a blocchi',
     "    fill_factor:\n      type: cubic\n      points:\n"
     "        - [0, {y}]\n        - [10, 5]\n", 8),
    ('breakpoint dict', "    fill_factor: [{{t: 0, v: {y}}}, {{t: 10, v: 5}}]\n", 5),
    ('breakpoint dict a blocchi',
     "    fill_factor:\n      - {{t: 0, v: {y}}}\n      - {{t: 10, v: 5}}\n", 6),
    # Il dict per punto scritto come mapping a blocchi: la Y sta sulla riga
    # di `v`, non su quella del trattino.
    ('breakpoint dict mapping a blocchi',
     "    fill_factor:\n      - t: 0\n        v: {y}\n      - [10, 5]\n", 7),
]


def _stream_58(body: str) -> str:
    return (
        "streams:\n"
        "  - stream_id: s1\n"
        "    onset: 0.0\n"
        "    duration: 10.0\n"
        "    sample: f.wav\n"
        + body
    )


def _envelope_bounds_errors(diags):
    return [d for d in diags
            if d.severity == DiagnosticSeverity.Error
            and 'fuori dai bounds' in d.message]


class TestEnvelopeBoundsOgniGrafia:
    """I bound delle Y valgono per ogni grafia che il motore costruisce.

    Il motore, in `strict`, costruisce l'`Envelope` da qualunque grafia
    accetti e alza `ParameterBoundError` se anche un solo breakpoint esce dai
    bound (`GranularParser._validate_and_clip`). Le grafie che il language
    server non vedeva davano un render che falliva senza nessuna diagnostica
    (issue #58). La parita' col motore sta in
    `test_pge_parity.test_envelope_bounds_mirror_matches_engine`.
    """

    @pytest.mark.parametrize('caso,corpo,riga', GRAFIE_ISSUE_58,
                             ids=[g[0] for g in GRAFIE_ISSUE_58])
    def test_y_fuori_bounds_segnalata(self, bridge, caso, corpo, riga):
        diags = DiagnosticProvider(bridge).get_diagnostics(
            _stream_58(corpo.format(y=0)))
        errs = _envelope_bounds_errors(diags)
        assert len(errs) == 1, errs
        assert "'fill_factor'" in errs[0].message
        assert 'Valore envelope 0 ' in errs[0].message
        assert '[0.001, 50.0]' in errs[0].message

    @pytest.mark.parametrize('caso,corpo,riga', GRAFIE_ISSUE_58,
                             ids=[g[0] for g in GRAFIE_ISSUE_58])
    def test_ancorata_alla_riga_della_y(self, bridge, caso, corpo, riga):
        diags = DiagnosticProvider(bridge).get_diagnostics(
            _stream_58(corpo.format(y=0)))
        errs = _envelope_bounds_errors(diags)
        assert [d.range.start.line for d in errs] == [riga]

    @pytest.mark.parametrize('caso,corpo,riga', GRAFIE_ISSUE_58,
                             ids=[g[0] for g in GRAFIE_ISSUE_58])
    def test_y_dentro_i_bounds_tace(self, bridge, caso, corpo, riga):
        """Il gemello valido: la grafia da sola non e' un errore."""
        diags = DiagnosticProvider(bridge).get_diagnostics(
            _stream_58(corpo.format(y=1)))
        assert _envelope_bounds_errors(diags) == []

    def test_dict_sopra_il_tetto(self, bridge):
        """Vale in entrambe le direzioni: il tetto come il pavimento."""
        diags = DiagnosticProvider(bridge).get_diagnostics(_stream_58(
            "    fill_factor: {type: step, points: [[0, 1], [10, 999]]}\n"))
        errs = _envelope_bounds_errors(diags)
        assert len(errs) == 1
        assert 'Valore envelope 999 ' in errs[0].message

    @pytest.mark.parametrize('corpo,path', [
        ("    density: {type: cubic, points: [[0, 0], [10, 5]]}\n",
         'density'),
        ("    volume: {points: [[0, -80], [10, 0]]}\n", 'volume'),
        ("    grain:\n"
         "      duration: {type: linear, points: [[0, 0.05], [10, 99]]}\n",
         'grain.duration'),
    ], ids=['density', 'volume', 'grain.duration'])
    def test_ogni_parametro_scritto_come_dict(self, bridge, corpo, path):
        diags = DiagnosticProvider(bridge).get_diagnostics(_stream_58(corpo))
        errs = _envelope_bounds_errors(diags)
        assert len(errs) == 1
        assert f"'{path}'" in errs[0].message

    def test_ogni_y_fuori_ha_il_suo_errore_sulla_sua_riga(self, bridge):
        diags = DiagnosticProvider(bridge).get_diagnostics(_stream_58(
            "    fill_factor:\n"
            "      type: cubic\n"
            "      points:\n"
            "        - [0, 0]\n"
            "        - [5, 2]\n"
            "        - {t: 10, v: 999}\n"))
        errs = _envelope_bounds_errors(diags)
        assert [d.range.start.line for d in errs] == [8, 10]

    def test_l_espressione_salta_solo_il_suo_breakpoint(self, bridge):
        """`(1/2)` non si prevede senza rifare l'`eval`; il resto si'."""
        diags = DiagnosticProvider(bridge).get_diagnostics(_stream_58(
            "    fill_factor: [[0, (1/2)], [10, 0]]\n"))
        errs = _envelope_bounds_errors(diags)
        assert len(errs) == 1
        assert 'Valore envelope 0 ' in errs[0].message

    def test_dict_in_millisecondi_non_misurato_in_secondi(self, bridge):
        """La soppressione di `duration_unit` copre anche la grafia dict:
        50 ms non sono cinquanta volte il tetto in secondi."""
        diags = DiagnosticProvider(bridge).get_diagnostics(_stream_58(
            "    grain:\n"
            "      duration_unit: milliseconds\n"
            "      duration:\n"
            "        type: linear\n"
            "        points: [[0, 50], [10, 80]]\n"))
        errs = [d for d in _envelope_bounds_errors(diags)
                if 'grain.duration' in d.message]
        assert errs == []

    def test_uno_stream_a_meta_scrittura_non_spegne_gli_altri(self, bridge):
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    fill_factor: [[0, 0], [10, 5]\n"      # flow non chiuso
            "  - stream_id: s2\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    fill_factor: {points: [[0, 0], [10, 5]]}\n"
        )
        errs = _envelope_bounds_errors(
            DiagnosticProvider(bridge).get_diagnostics(yaml))
        assert [d.range.start.line for d in errs] == [8]

    def test_chiave_risolta_per_path_non_per_nome_locale(self, bridge):
        """`duration` dello stream non e' `grain.duration`.

        Il lettore riga per riga risolveva la chiave per nome locale, primo
        match: `duration:` a livello di stream prendeva i bound della durata
        del grano. La durata dello stream non e' un parametro envelope, e i
        suoi bound non sono quelli.
        """
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    sample: f.wav\n"
            "    duration:\n"
            "      - [0, 0]\n"
            "      - [10, 99]\n"
        )
        errs = _envelope_bounds_errors(
            DiagnosticProvider(bridge).get_diagnostics(yaml))
        assert errs == []


# =============================================================================
# Punto 3: exclusive group - errore su entrambe le righe con priorita'
# =============================================================================

class TestExclusiveGroupBothLines:
    """
    Quando due parametri mutuamente esclusivi sono presenti,
    il Warning deve comparire su ENTRAMBE le righe e indicare
    quale parametro ha la priorita' (group_priority piu' basso = priorita' alta).
    """

    def test_warning_su_entrambe_le_righe(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    fill_factor: 2\n"   # riga 5, density_mode priority=1
            "    density: 100\n"    # riga 6, density_mode priority=2
        )
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning
                    and 'density_mode' in d.message]
        lines_with_warning = {d.range.start.line for d in warnings}
        assert 5 in lines_with_warning
        assert 6 in lines_with_warning

    def test_messaggio_indica_quale_ha_priorita(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    fill_factor: 2\n"
            "    density: 100\n"
        )
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning
                    and 'density_mode' in d.message]
        assert len(warnings) >= 1
        # fill_factor ha group_priority=1 (piu' alta), deve essere indicato
        assert any('fill_factor' in d.message for d in warnings)

    def test_severity_e_warning_non_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    fill_factor: 2\n"
            "    density: 100\n"
        )
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if 'density_mode' in d.message]
        assert all(d.severity == DiagnosticSeverity.Warning for d in warnings)


# =============================================================================
# Diagnostica chiavi duplicate dentro uno stream
# =============================================================================

class TestGetDiagnosticsDuplicateKeys:
    """
    Se una chiave appare due volte nello stesso stream, il provider
    produce un Error su ENTRAMBE le occorrenze.
    """

    def test_parametro_scalare_duplicato_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density: 100\n"
            "    density: 200\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if 'duplicat' in d.message.lower()
                  and 'density' in d.message]
        assert len(errors) == 2

    def test_blocco_duplicato_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    pitch:\n"
            "      ratio: 1.5\n"
            "    pitch:\n"
            "      ratio: 2.0\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if 'duplicat' in d.message.lower()
                  and 'pitch' in d.message]
        assert len(errors) == 2

    def test_errore_su_entrambe_le_righe(self, bridge):
        """L'errore deve puntare alla riga di ogni occorrenza."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density: 100\n"
            "    density: 200\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if 'duplicat' in d.message.lower()
                  and 'density' in d.message]
        lines = {d.range.start.line for d in errors}
        assert 5 in lines
        assert 6 in lines

    def test_duplicato_in_stream_diversi_non_da_errore(self, bridge):
        """La stessa chiave in stream diversi non e' un duplicato."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density: 100\n"
            "  - stream_id: s2\n"
            "    onset: 5.0\n"
            "    duration: 5.0\n"
            "    sample: f.wav\n"
            "    density: 200\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if 'duplicat' in d.message.lower()]
        assert errors == []

    def test_chiave_singola_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density: 100\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if 'duplicat' in d.message.lower()]
        assert errors == []

    def test_severity_e_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density: 100\n"
            "    density: 200\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if 'duplicat' in d.message.lower()]
        assert all(d.severity == DiagnosticSeverity.Error for d in errors)


# =============================================================================
# TestCheckMissingValues
# =============================================================================

class TestCheckMissingValues:
    """
    Parametri numerici (con bounds) scritti come 'chiave:' senza valore
    devono produrre un Error. Parametri flag (solo, mute) e chiavi di
    contesto stream (range_always_active, ecc.) non devono essere toccati.
    """

    def _missing_errors(self, result):
        return [d for d in result if 'richiede un valore' in d.message]

    def test_parametro_con_valore_scalare_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density: 100\n"
        )
        result = provider.get_diagnostics(yaml)
        assert self._missing_errors(result) == []

    def test_parametro_senza_valore_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density:\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = self._missing_errors(result)
        assert len(errors) == 1
        assert 'density' in errors[0].message

    def test_parametro_con_envelope_lista_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density:\n"
            "      - [0, 100]\n"
            "      - [1, 200]\n"
        )
        result = provider.get_diagnostics(yaml)
        assert self._missing_errors(result) == []

    def test_parametro_con_envelope_dict_nessun_errore(self, bridge):
        # Formato dict envelope: type + points → non deve essere segnalato
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    distribution:\n"
            "      type: compact\n"
            "      points:\n"
            "        - [0, 0.5]\n"
            "        - [1, 0.8]\n"
        )
        result = provider.get_diagnostics(yaml)
        assert self._missing_errors(result) == []

    def test_parametro_annidato_senza_valore_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    grain:\n"
            "      duration:\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = self._missing_errors(result)
        assert len(errors) == 1
        assert 'grain.duration' in errors[0].message

    def test_parametro_annidato_con_envelope_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    grain:\n"
            "      duration:\n"
            "        - [0, 0.05]\n"
        )
        result = provider.get_diagnostics(yaml)
        assert self._missing_errors(result) == []

    def test_severity_e_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density:\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = self._missing_errors(result)
        assert errors[0].severity == DiagnosticSeverity.Error

    def test_errore_punta_alla_riga_del_parametro(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density:\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = self._missing_errors(result)
        assert errors[0].range.start.line == 5  # riga 'density:' (0-based)

    def test_chiave_omonima_dentro_voices_non_da_errore(self, bridge):
        # 'distribution' dentro voices è un sub-blocco dimension, non il parametro
        # numerico 'distribution' dello stream → non deve essere segnalato
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices: 4\n"
            "      pitch:\n"
            "        strategy: step\n"
            "        step: 3.0\n"
            "      distribution:\n"        # omonimo ma è voices.distribution (sub-blocco)
            "        strategy: linear\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = self._missing_errors(result)
        assert errors == []

    def test_time_mode_senza_valore_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    time_mode:\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if 'time_mode' in d.message]
        assert len(errors) == 1
        assert errors[0].severity == DiagnosticSeverity.Error

    def test_time_mode_con_valore_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    time_mode: normalized\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if 'time_mode' in d.message]
        assert errors == []

    # --- Campi obbligatori stream ---

    def test_duration_senza_valore_non_produce_errore(self, bridge):
        """PGE #205: `duration` non e' piu' un campo che richiede un valore.
        `duration:` nudo e' `duration: null` — durata del sample, non una
        dichiarazione lasciata a meta'."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration:\n"
            "    sample: f.wav\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if "'duration'" in d.message and 'richiede' in d.message]
        assert errors == []

    def test_onset_senza_valore_non_produce_errore(self, bridge):
        """PGE #220: `onset` non e' piu' un campo che richiede un valore.
        `onset:` nudo e' `onset: null` — l'origine della timeline, non una
        dichiarazione lasciata a meta'."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset:\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if "'onset'" in d.message and 'richiede' in d.message]
        assert errors == []

    def test_sample_senza_valore_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample:\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if "'sample'" in d.message and 'richiede' in d.message]
        assert len(errors) == 1
        assert errors[0].severity == DiagnosticSeverity.Error

    # --- voices.num_voices e voices.scatter ---

    def test_num_voices_senza_valore_produce_errore(self, bridge):
        # Richiede bridge con raw_bounds per num_voices
        raw = {
            'specs': [],
            'bounds': {},
            'extra_bounds': {'num_voices': {'min_val': 1.0, 'max_val': 256.0,
                                            'min_range': 0.0, 'max_range': 0.0,
                                            'default_jitter': 0.0, 'variation_mode': 'additive'}},
        }
        from granular_ls.schema_bridge import SchemaBridge
        b = SchemaBridge({'specs': [], 'bounds': {'num_voices': {
            'min_val': 1.0, 'max_val': 256.0, 'min_range': 0.0,
            'max_range': 0.0, 'default_jitter': 0.0, 'variation_mode': 'additive'}}})
        provider = DiagnosticProvider(b)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices:\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = self._missing_errors(result)
        assert len(errors) == 1
        assert 'voices.num_voices' in errors[0].message

    # --- Voice kwargs ---

    def test_voice_kwarg_senza_valore_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices: 4\n"
            "      pitch:\n"
            "        strategy: step\n"
            "        step:\n"          # kwarg senza valore
        )
        result = provider.get_diagnostics(yaml)
        errors = self._missing_errors(result)
        assert len(errors) == 1
        assert 'voices.pitch.step' in errors[0].message
        assert errors[0].severity == DiagnosticSeverity.Error

    def test_voice_strategy_senza_valore_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices: 4\n"
            "      pitch:\n"
            "        strategy:\n"     # strategy senza valore
        )
        result = provider.get_diagnostics(yaml)
        errors = self._missing_errors(result)
        assert len(errors) == 1
        assert 'voices.pitch.strategy' in errors[0].message

    def test_voice_strategy_senza_valore_no_double_error(self, bridge):
        # Non deve esserci anche l'errore "Strategy `` non valida" da _check_voice_strategies
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices: 4\n"
            "      pitch:\n"
            "        strategy:\n"
        )
        result = provider.get_diagnostics(yaml)
        # Non deve comparire "Strategy `` non valida"
        bogus = [d for d in result if 'non valida' in d.message and 'strategy' in d.message.lower()]
        assert bogus == []

    def test_voice_inline_dict_nessun_errore(self, bridge):
        # pan: {strategy: range, spread: 90} non deve produrre warning "richiede strategy"
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices: 4\n"
            "      pan: {strategy: range, spread: 90}\n"
        )
        result = provider.get_diagnostics(yaml)
        strategy_warnings = [d for d in result if 'richiede la chiave `strategy`' in d.message]
        assert strategy_warnings == []

    def test_voice_kwarg_con_valore_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices: 4\n"
            "      pitch:\n"
            "        strategy: step\n"
            "        step: 3.0\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = self._missing_errors(result)
        assert errors == []

    # --- voices.pointer normalized ---

    def test_pointer_normalized_true_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices: 4\n"
            "      pointer:\n"
            "        strategy: linear\n"
            "        step: 0.1\n"
            "        normalized: true\n"
        )
        result = provider.get_diagnostics(yaml)
        bool_errors = [d for d in result if 'normalized' in d.message]
        assert bool_errors == []

    def test_pointer_normalized_false_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices: 4\n"
            "      pointer:\n"
            "        strategy: stochastic\n"
            "        pointer_range: 0.05\n"
            "        normalized: false\n"
        )
        result = provider.get_diagnostics(yaml)
        bool_errors = [d for d in result if 'normalized' in d.message]
        assert bool_errors == []

    def test_rng_group_senza_valore_produce_errore(self, bridge):
        """rng_group vuoto (PGE #169) e' un silent no-op: l'engine ricade
        sull'identita' stream_id e la sequenza NON viene condivisa, ma
        l'utente crede di aver creato il gruppo."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    rng_group:\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = self._missing_errors(result)
        assert len(errors) == 1
        assert 'rng_group' in errors[0].message

    def test_rng_group_lista_produce_errore(self, bridge):
        """rng_group e' un'identita' testuale: una lista finirebbe all'engine
        come identita' \"['a', 'b']\" (f-string sul valore), silenziosamente.
        Parita' con la diagnostica rng-group-type di gl-ls."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    rng_group: [a, b]\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result if 'rng_group' in d.message]
        assert len(errors) == 1
        assert 'identit' in errors[0].message

    def test_rng_group_dict_inline_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    rng_group: {values: [a, b]}\n"
        )
        result = provider.get_diagnostics(yaml)
        assert [d for d in result if 'rng_group' in d.message]

    def test_rng_group_stringa_quotata_nessun_errore(self, bridge):
        """Una stringa quotata che contiene parentesi non e' una lista."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            '    rng_group: "[cugini]"\n'
        )
        result = provider.get_diagnostics(yaml)
        assert [d for d in result if 'rng_group' in d.message] == []

    def test_rng_group_con_valore_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    rng_group: cugini\n"
        )
        result = provider.get_diagnostics(yaml)
        assert self._missing_errors(result) == []

    def test_pointer_normalized_valore_invalido_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices: 4\n"
            "      pointer:\n"
            "        strategy: linear\n"
            "        step: 0.1\n"
            "        normalized: yes\n"   # non è bool YAML-LSP valido
        )
        result = provider.get_diagnostics(yaml)
        bool_errors = [d for d in result if 'normalized' in d.message]
        assert len(bool_errors) == 1
        assert 'true' in bool_errors[0].message or 'false' in bool_errors[0].message

    def test_pointer_assente_normalized_nessun_warning_richiesto(self, bridge):
        # normalized è opzionale: non deve produrre warning se assente
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    voices:\n"
            "      num_voices: 4\n"
            "      pointer:\n"
            "        strategy: linear\n"
            "        step: 0.1\n"
        )
        result = provider.get_diagnostics(yaml)
        normalized_warnings = [d for d in result if 'normalized' in d.message]
        assert normalized_warnings == []


# =============================================================================
# BLOCCO PITCH UNIT-DRIVEN (issue #9) - validazione strict
# =============================================================================

def _stream_yaml(body: str) -> str:
    """Costruisce uno stream completo con il corpo indicato (indent 4)."""
    return (
        "streams:\n"
        "  - stream_id: s1\n"
        "    onset: 0.0\n"
        "    duration: 10.0\n"
        "    sample: f.wav\n"
        + body
    )


def _pitch_errors(result):
    return [d for d in result
            if d.severity == DiagnosticSeverity.Error
            and 'pitch' in d.message.lower()]


class TestPitchBlockStrict:
    """Validazione strict del blocco pitch (speculare a _select_unit di PGE)."""

    def test_blocco_valido_semitones_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      semitones: 12\n")
        assert _pitch_errors(provider.get_diagnostics(yaml)) == []

    def test_pitch_vuoto_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert len(errors) == 1
        assert 'ometti' in errors[0].message

    def test_pitch_scalare_non_mapping_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch: 3.0\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert len(errors) == 1
        assert 'mapping' in errors[0].message

    def test_pitch_lista_non_mapping_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch: [[0, -12], [10, 12]]\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert len(errors) == 1

    def test_pitch_mapping_vuoto_valido(self, bridge):
        # pitch: {} -> default semitoni neutro, indistinguibile da assente
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch: {}\n")
        assert _pitch_errors(provider.get_diagnostics(yaml)) == []

    def test_chiave_sconosciuta_produce_errore(self, bridge):
        # refuso tipico: semitone invece di semitones
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      semitone: 12\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('sconosciuta' in e.message.lower() for e in errors)
        assert any('semitone' in e.message for e in errors)

    def test_chiave_sconosciuta_inline_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch: {semitone: 12}\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('sconosciuta' in e.message.lower() for e in errors)

    def test_value_senza_edo_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      semitones: 3\n      value: 5\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('solo con `edo' in e.message for e in errors)

    def test_solo_range_senza_unita_valido(self, bridge):
        # 0 chiavi-unità + modificatore: default semitoni, valido
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      range: 6\n")
        assert _pitch_errors(provider.get_diagnostics(yaml)) == []


class TestPitchBlockEdo:
    """Grammatica appiattita: edo: N + value: X a fianco."""

    def test_edo_valido_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      edo: 31\n      value: 18\n")
        assert _pitch_errors(provider.get_diagnostics(yaml)) == []

    def test_forma_annidata_inline_hard_break(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    pitch:\n      edo: {divisions: 31, value: 18}\n"
        )
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('annidata' in e.message for e in errors)

    def test_forma_annidata_block_style_hard_break(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    pitch:\n      edo:\n        divisions: 31\n        value: 18\n"
        )
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('annidata' in e.message for e in errors)

    def test_edo_non_intero_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      edo: 2.5\n      value: 1\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('intero > 0' in e.message for e in errors)

    def test_edo_zero_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      edo: 0\n      value: 1\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('intero > 0' in e.message for e in errors)

    def test_edo_senza_value_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      edo: 31\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('serve `value' in e.message for e in errors)

    def test_value_fuori_bounds_dinamici(self, bridge):
        # edo: 31 -> bounds ±93
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      edo: 31\n      value: 94\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('fuori range' in e.message
                   and '93' in e.message for e in errors)

    def test_value_envelope_dentro_bounds(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    pitch:\n      edo: 31\n      value: [[0, -93], [10, 93]]\n"
        )
        assert _pitch_errors(provider.get_diagnostics(yaml)) == []


class TestPitchBlockBounds:
    """Bounds per-unità: scalari ed envelope."""

    @pytest.mark.parametrize('chiave, valore, limite', [
        ('semitones', '37', '36'),
        ('semitones', '-37', '36'),
        ('cents', '3700', '3600'),
        ('quarter_tone', '73', '72'),
        ('eighth_tone', '-145', '144'),
        ('ratio', '9', '8'),
        ('ratio', '0.0005', '0.001'),
    ])
    def test_scalare_fuori_bounds(self, bridge, chiave, valore, limite):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(f"    pitch:\n      {chiave}: {valore}\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('fuori range' in e.message and limite in e.message
                   for e in errors), errors

    @pytest.mark.parametrize('chiave, valore', [
        ('semitones', '36'),
        ('semitones', '-36'),
        ('cents', '50'),
        ('ratio', '1.5'),
        ('ratio', '0.05'),
    ])
    def test_scalare_dentro_bounds(self, bridge, chiave, valore):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(f"    pitch:\n      {chiave}: {valore}\n")
        assert _pitch_errors(provider.get_diagnostics(yaml)) == []

    def test_envelope_inline_y_fuori_bounds(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    pitch:\n      semitones: [[0, -50], [10, 50]]\n"
        )
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert len(errors) == 2  # entrambi gli Y fuori da [-36, 36]

    def test_envelope_block_style_y_fuori_bounds(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    pitch:\n"
            "      semitones:\n"
            "        - [0, -50]\n"
            "        - [10, 12]\n"
        )
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert len(errors) == 1
        assert '-50' in errors[0].message

    def test_envelope_compact_y_fuori_bounds(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    pitch:\n      semitones: [[[0, 0], [50, -48], [100, 0]], 10, 3]\n"
        )
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('-48' in e.message for e in errors)

    def test_unita_senza_valore_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      semitones:\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('richiede un valore' in e.message for e in errors)

    def test_range_con_ratio_fuori_bounds(self, bridge):
        # max_range dell'unità ratio: 2.0
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      ratio: 1.5\n      range: 3\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('pitch.range' in e.message for e in errors)

    def test_range_default_semitoni(self, bridge):
        # senza unità: default semitones, max_range 36
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      range: 40\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('pitch.range' in e.message and '36' in e.message
                   for e in errors)

    def test_legacy_snapshot_pitch_spec_ignorate(self, bridge):
        # il bridge fixture ha ancora pitch_semitones [-48, 48] (snapshot
        # legacy): i bounds validi sono quelli dell'unità ([-36, 36])
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    pitch:\n      semitones: 40\n")
        errors = _pitch_errors(provider.get_diagnostics(yaml))
        assert any('36' in e.message for e in errors)


# =============================================================================
# VOICES.PITCH UNIT-AWARE (issue #10)
# =============================================================================

def _voices_yaml(body: str) -> str:
    return _stream_yaml(
        "    voices:\n      num_voices: 4\n      pitch:\n" + body
    )


class TestVoicePitchUnit:
    """Validazione di voices.pitch: unit, lock semitoni, pitch_range."""

    def test_semitone_range_produce_errore_rename(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: range\n        semitone_range: 12\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'pitch_range' in d.message]
        assert len(errors) == 1
        # nessun warning ridondante 'richiede il kwarg pitch_range'
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning
                    and 'pitch_range' in d.message]
        assert warnings == []

    def test_pitch_range_valido_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: range\n        pitch_range: 12\n"
        )
        result = provider.get_diagnostics(yaml)
        assert [d for d in result
                if d.severity == DiagnosticSeverity.Error] == []

    def test_range_con_unit_ratio_valido(self, bridge):
        # issue #10: range/stochastic VALIDI con unit: ratio
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: range\n"
            "        pitch_range: 2.0\n"
            "        unit: ratio\n"
        )
        result = provider.get_diagnostics(yaml)
        assert [d for d in result
                if d.severity == DiagnosticSeverity.Error] == []

    def test_ampiezza_zero_con_ratio_produce_warning(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: range\n"
            "        pitch_range: 0\n"
            "        unit: ratio\n"
        )
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning
                    and 'identit' in d.message]
        assert len(warnings) == 1

    def test_step_negativo_con_ratio_produce_warning(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: step\n"
            "        step: -1.0\n"
            "        unit: ratio\n"
        )
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning
                    and 'identit' in d.message]
        assert len(warnings) == 1

    def test_step_negativo_senza_ratio_nessun_warning(self, bridge):
        # con la famiglia EDO step negativo e' una progressione discendente
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: step\n        step: -1.0\n"
        )
        result = provider.get_diagnostics(yaml)
        warnings = [d for d in result
                    if d.severity == DiagnosticSeverity.Warning
                    and 'identit' in d.message]
        assert warnings == []

    @pytest.mark.parametrize('strategy, extra', [
        ('chord', '        chord: dom7\n'),
        ('spectral', ''),
    ])
    def test_semitone_locked_con_unit_diversa(self, bridge, strategy, extra):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            f"        strategy: {strategy}\n{extra}        unit: cents\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'semiton' in d.message]
        assert len(errors) == 1
        assert 'ometti `unit`' in errors[0].message

    def test_semitone_locked_con_edo_dict(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord\n"
            "        chord: maj\n"
            "        unit: {edo: 24}\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'semiton' in d.message]
        assert len(errors) == 1

    def test_chord_con_unit_semitones_valido(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord\n"
            "        chord: dom7\n"
            "        unit: semitones\n"
        )
        result = provider.get_diagnostics(yaml)
        assert [d for d in result
                if d.severity == DiagnosticSeverity.Error] == []

    def test_unit_refuso_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: step\n        step: 3\n        unit: semitone\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'voices.pitch.unit' in d.message]
        assert len(errors) == 1
        assert '{edo: N}' in errors[0].message

    def test_unit_edo_nudo_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: step\n        step: 3\n        unit: edo\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'voices.pitch.unit' in d.message]
        assert len(errors) == 1

    def test_unit_edo_dict_valido(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: stochastic\n"
            "        pitch_range: 6\n"
            "        unit: {edo: 24}\n"
        )
        result = provider.get_diagnostics(yaml)
        assert [d for d in result
                if d.severity == DiagnosticSeverity.Error] == []

    def test_unit_edo_zero_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: step\n        step: 3\n        unit: {edo: 0}\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'voices.pitch.unit' in d.message]
        assert len(errors) == 1

    def test_accordo_esteso_dom9_valido(self, bridge):
        # registry accordi allineato a PGE (22 accordi)
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord\n        chord: dom9\n"
        )
        result = provider.get_diagnostics(yaml)
        assert [d for d in result
                if d.severity == DiagnosticSeverity.Error] == []

    def test_inversion_valida_nessun_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord\n"
            "        chord: dom7\n"
            "        inversion: 3\n"
        )
        result = provider.get_diagnostics(yaml)
        assert [d for d in result
                if d.severity == DiagnosticSeverity.Error] == []

    def test_inversion_fuori_range_produce_errore(self, bridge):
        # maj ha 3 note: inversion valida in [0, 2]
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord\n"
            "        chord: maj\n"
            "        inversion: 3\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'inversion' in d.message]
        assert len(errors) == 1
        assert '[0, 2]' in errors[0].message

    def test_inversion_non_intera_produce_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord\n"
            "        chord: maj\n"
            "        inversion: x\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'inversion' in d.message]
        assert len(errors) == 1


# =============================================================================
# loop_end <= loop_start (finestra di loop degenere) — PGE commit ec61242
# =============================================================================

class TestLoopEndLeLoopStart:
    """Fase 10: loop_end <= loop_start (valori scalari) -> Error."""

    def _stream(self, pointer_body: str) -> str:
        return (
            "streams:\n"
            "  - stream_id: s1\n"
            "    duration: 10.0\n"
            "    sample: a.wav\n"
            "    pointer:\n"
            + pointer_body
        )

    def test_loop_end_minore_di_loop_start_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._stream(
            "      loop_start: 2.0\n"
            "      loop_end: 1.0\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'loop_end' in d.message]
        assert len(errors) == 1

    def test_loop_end_uguale_a_loop_start_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._stream(
            "      loop_start: 2.0\n"
            "      loop_end: 2.0\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'loop_end' in d.message]
        assert len(errors) == 1

    def test_loop_end_maggiore_di_loop_start_ok(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._stream(
            "      loop_start: 1.0\n"
            "      loop_end: 2.0\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'loop_end' in d.message]
        assert len(errors) == 0

    @staticmethod
    def _degeneri(provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error
                and 'degenere' in d.message]

    def test_loop_dur_accanto_a_loop_end_non_spegne_il_controllo(
            self, loop_bridge):
        """#55: scritti insieme, il gruppo esclusivo `loop_bounds` tiene
        `loop_end` (group_priority=1) e scarta `loop_dur`. Il motore valida
        quindi la finestra e rifiuta lo stream: l'Error deve restare."""
        yaml = self._stream(
            "      loop_start: 2.0\n"
            "      loop_end: 1.0\n"
            "      loop_dur: 3.0\n"
        )
        errori = self._degeneri(DiagnosticProvider(loop_bridge), yaml)
        assert len(errori) == 1
        assert errori[0].range.start.line == 6

    def test_con_loop_dur_scartato_il_rimedio_e_togliere_loop_end(
            self, loop_bridge):
        """`loop_dur` e' gia' scritto: consigliare di usarlo e' il rimedio
        che l'utente ha gia' provato, e sulla stessa riga il Warning del
        gruppo dice di rimuoverlo. La finestra che voleva e' quella di
        `loop_dur`, e a spegnerla e' `loop_end`."""
        yaml = self._stream(
            "      loop_start: 2.0\n"
            "      loop_end: 1.0\n"
            "      loop_dur: 3.0\n"
        )
        [errore] = self._degeneri(DiagnosticProvider(loop_bridge), yaml)
        assert 'usa `loop_dur`' not in errore.message
        assert 'rimuovi `loop_end`' in errore.message

    def test_senza_loop_dur_il_rimedio_resta_usare_loop_dur(
            self, loop_bridge):
        yaml = self._stream(
            "      loop_start: 2.0\n"
            "      loop_end: 1.0\n"
        )
        [errore] = self._degeneri(DiagnosticProvider(loop_bridge), yaml)
        assert 'usa `loop_dur`' in errore.message

    def test_loop_dur_accanto_a_loop_end_finestra_valida(self, loop_bridge):
        yaml = self._stream(
            "      loop_start: 1.0\n"
            "      loop_end: 2.0\n"
            "      loop_dur: 3.0\n"
        )
        assert self._degeneri(DiagnosticProvider(loop_bridge), yaml) == []

    def test_se_vincesse_loop_dur_il_controllo_tacerebbe(self):
        """Chi vince non e' scritto nella fase 10: lo dice il bridge, come
        per `_check_exclusive_groups`. Con le priorita' invertite il motore
        costruirebbe `loop_dur` e non validerebbe l'ordine."""
        invertito = SchemaBridge({
            'specs': [
                make_raw_spec('loop_start', 'pointer.loop_start', default=None),
                make_raw_spec('loop_end', 'pointer.loop_end', default=None,
                              exclusive_group='loop_bounds', group_priority=99),
                make_raw_spec('loop_dur', 'pointer.loop_dur', default=None,
                              exclusive_group='loop_bounds', group_priority=1),
            ],
            'bounds': {
                'loop_start': make_raw_bounds(0, None),
                'loop_end': make_raw_bounds(0.0, None),
                'loop_dur': make_raw_bounds(0.005, None),
            },
        })
        yaml = self._stream(
            "      loop_start: 2.0\n"
            "      loop_end: 1.0\n"
            "      loop_dur: 3.0\n"
        )
        assert self._degeneri(DiagnosticProvider(invertito), yaml) == []

    def test_bridge_senza_il_gruppo_non_dichiara_chi_vince(self, bridge):
        """Un bridge che non conosce `loop_bounds` non sa se il motore
        costruira' `loop_dur`: niente Error, la direzione sicura."""
        yaml = self._stream(
            "      loop_start: 2.0\n"
            "      loop_end: 1.0\n"
            "      loop_dur: 3.0\n"
        )
        assert self._degeneri(DiagnosticProvider(bridge), yaml) == []

    def test_loop_end_envelope_esente(self, bridge):
        # Endpoint dinamici (envelope): nessun controllo statico.
        provider = DiagnosticProvider(bridge)
        yaml = self._stream(
            "      loop_start: 2.0\n"
            "      loop_end: [[0.0, 1.0], [1.0, 0.5]]\n"
        )
        result = provider.get_diagnostics(yaml)
        errors = [d for d in result
                  if d.severity == DiagnosticSeverity.Error
                  and 'loop_end' in d.message and 'degenere' in d.message]
        assert len(errors) == 0


class TestLoopEndLoopDurInsieme:
    """#55: `loop_end` e `loop_dur` nello stesso blocco dicono una cosa sola.

    Chi vince lo dice `_check_exclusive_groups`, dalle priorita' del bridge:
    `loop_end`. Una seconda regola scritta a mano diceva il contrario sulle
    stesse righe (Warning che si contraddicevano a due a due).
    """

    DOC = (
        "streams:\n"
        "  - stream_id: s1\n"
        "    duration: 10.0\n"
        "    sample: a.wav\n"
        "    pointer:\n"
        "      loop_start: 1.0\n"
        "      loop_end: 2.0\n"
        "      loop_dur: 3.0\n"
    )
    RIGA_END, RIGA_DUR = 6, 7

    def _sulla_riga(self, loop_bridge, riga):
        return [d for d in DiagnosticProvider(loop_bridge).get_diagnostics(self.DOC)
                if d.range.start.line == riga]

    def test_una_sola_diagnostica_per_riga(self, loop_bridge):
        assert len(self._sulla_riga(loop_bridge, self.RIGA_END)) == 1
        assert len(self._sulla_riga(loop_bridge, self.RIGA_DUR)) == 1

    def test_ignorato_e_loop_dur_non_loop_end(self, loop_bridge):
        su_end = self._sulla_riga(loop_bridge, self.RIGA_END)
        su_dur = self._sulla_riga(loop_bridge, self.RIGA_DUR)
        assert not any('ignorat' in d.message for d in su_end)
        assert all('ignorat' in d.message for d in su_dur)


# =============================================================================
# VOICES.PITCH chord_progression (PGE issue #86 / PGE-ls #28)
# =============================================================================

class TestChordProgression:
    """Validazione della strategy pitch `chord_progression`."""

    @staticmethod
    def _errors(result):
        return [d for d in result if d.severity == DiagnosticSeverity.Error]

    def test_progression_valida_a_blocco(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord_progression\n"
            "        progression:\n"
            "          - [0, maj7]\n"
            "          - [8, min7, 1]\n"
            "          - [16, {chord: dom7, inversion: 0}]\n"
        )
        errors = self._errors(provider.get_diagnostics(yaml))
        assert errors == []

    def test_progression_valida_inline(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord_progression\n"
            "        progression: [[0, maj7], [8, min7]]\n"
        )
        errors = self._errors(provider.get_diagnostics(yaml))
        assert errors == []

    def test_progression_vuota_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord_progression\n"
            "        progression:\n"
            "        interp: linear\n"
        )
        errors = self._errors(provider.get_diagnostics(yaml))
        assert any('vuota' in e.message for e in errors)

    def test_tempi_non_decrescenti(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord_progression\n"
            "        progression:\n"
            "          - [0, maj7]\n"
            "          - [4, min7]\n"
            "          - [2, dom7]\n"
        )
        errors = self._errors(provider.get_diagnostics(yaml))
        assert any('decrescenti' in e.message for e in errors)

    def test_accordo_non_valido(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord_progression\n"
            "        progression:\n"
            "          - [0, nonexistent]\n"
        )
        errors = self._errors(provider.get_diagnostics(yaml))
        assert any('nonexistent' in e.message and 'non valido' in e.message
                   for e in errors)

    def test_inversion_fuori_range(self, bridge):
        provider = DiagnosticProvider(bridge)
        # maj ha 3 note: inversion valido [0, 2]
        yaml = _voices_yaml(
            "        strategy: chord_progression\n"
            "        progression:\n"
            "          - [0, maj, 5]\n"
        )
        errors = self._errors(provider.get_diagnostics(yaml))
        assert any('inversion' in e.message for e in errors)

    def test_step_malformato(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord_progression\n"
            "        progression:\n"
            "          - [0]\n"
        )
        errors = self._errors(provider.get_diagnostics(yaml))
        assert any('tempo, accordo' in e.message for e in errors)

    def test_interp_enum_non_valido(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord_progression\n"
            "        progression:\n"
            "          - [0, maj7]\n"
            "        interp: parabolic\n"
        )
        errors = self._errors(provider.get_diagnostics(yaml))
        assert any('parabolic' in e.message for e in errors)

    def test_voice_leading_enum_non_valido(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord_progression\n"
            "        progression:\n"
            "          - [0, maj7]\n"
            "        voice_leading: random\n"
        )
        errors = self._errors(provider.get_diagnostics(yaml))
        assert any('random' in e.message for e in errors)

    def test_semitone_locked_unit_diversa(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _voices_yaml(
            "        strategy: chord_progression\n"
            "        progression:\n"
            "          - [0, maj7]\n"
            "        unit: cents\n"
        )
        errors = [d for d in provider.get_diagnostics(yaml)
                  if d.severity == DiagnosticSeverity.Error
                  and 'semiton' in d.message]
        assert len(errors) == 1


# =============================================================================
# grain.duration_unit (PGE #158): unità samples/seconds del blocco grain
# =============================================================================

class TestGrainDurationUnit:
    """Diagnostica per grain.duration_unit.

    Gemella di `pointer.loop_unit` (PGE #222): stesso default indipendente,
    stesso vocabolario chiuso, stesso errore su un'unita' ignota. La forma
    di questi test e' quella di `TestLoopUnitValue` in test_loop_unit.py.
    """

    @staticmethod
    def _grain(body: str) -> str:
        return _stream_yaml("    grain:\n" + body)

    def _errors(self, provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error]

    def test_invalid_unit_flagged(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 480\n"
            "      duration_unit: frames\n"
        )
        errs = self._errors(provider, yaml)
        assert any('duration_unit' in e.message and 'frames' in e.message
                   for e in errs)

    def test_valid_units_not_flagged(self, bridge):
        provider = DiagnosticProvider(bridge)
        for unit in ('seconds', 'samples'):
            body = "      duration: 0.05\n" if unit == 'seconds' else "      duration: 480\n"
            yaml = self._grain(body + f"      duration_unit: {unit}\n")
            errs = self._errors(provider, yaml)
            assert not any('duration_unit' in e.message for e in errs), unit

    def test_samples_requires_explicit_duration(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_range: 64\n"
            "      duration_unit: samples\n"
        )
        errs = self._errors(provider, yaml)
        assert any('duration' in e.message for e in errs)

    def test_samples_with_duration_ok(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 480\n"
            "      duration_range: 64\n"
            "      duration_unit: samples\n"
        )
        errs = self._errors(provider, yaml)
        assert errs == []

    def test_samples_scalar_not_flagged_against_seconds_bound(self, bridge):
        provider = DiagnosticProvider(bridge)
        # 480 campioni: NON deve essere segnalato come > 10 (bound in secondi)
        yaml = self._grain(
            "      duration: 480\n"
            "      duration_unit: samples\n"
        )
        bad = [e for e in self._errors(provider, yaml)
               if 'grain.duration' in e.message
               and ('fuori range' in e.message or 'fuori dai bounds' in e.message)]
        assert bad == []

    def test_samples_envelope_not_flagged(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: [[0.0, 48], [10.0, 4800]]\n"
            "      duration_unit: samples\n"
        )
        bad = [e for e in self._errors(provider, yaml)
               if 'grain.duration' in e.message
               and ('fuori range' in e.message or 'fuori dai bounds' in e.message)]
        assert bad == []

    def test_samples_below_one_flagged(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 0.5\n"
            "      duration_unit: samples\n"
        )
        errs = self._errors(provider, yaml)
        assert any('grain.duration' in e.message or 'campione' in e.message
                   for e in errs)

    def test_seconds_bound_still_enforced(self, bridge):
        """Nessuna regressione: in secondi il bound massimo resta attivo."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain("      duration: 999\n")  # default seconds, > 10
        bad = [e for e in self._errors(provider, yaml)
               if 'grain.duration' in e.message
               and ('fuori range' in e.message or 'fuori dai bounds' in e.message)]
        assert len(bad) == 1


# =============================================================================
# grain.read_direction (PGE #207)
# =============================================================================

@pytest.fixture
def rd_bridge():
    """Bridge con la coppia del gruppo 'grain_direction'.

    Il fixture `bridge` generale non ha le due chiavi del verso; qui servono
    entrambe, e con i metadati veri: `read_direction` ha bounds [-1, 1] e
    priorita' 2, `reverse` default 0 e priorita' 1. Sono esattamente i dati
    che rendono il check generico insufficiente — un bound continuo su un
    dominio di due valori, e un gruppo esclusivo che qui e' un errore e non
    una priorita'.
    """
    raw = {
        'specs': [
            make_raw_spec('density', 'density', default=None),
            make_raw_spec('reverse', 'grain.reverse', default=0,
                          exclusive_group='grain_direction', group_priority=1),
            make_raw_spec('read_direction', 'grain.read_direction',
                          default=None, exclusive_group='grain_direction',
                          group_priority=2),
        ],
        'bounds': {
            'density': make_raw_bounds(0.01, None),
            'reverse': make_raw_bounds(0, 1, variation_mode='invert'),
            'read_direction': make_raw_bounds(-1, 1, variation_mode='negate'),
        },
    }
    return SchemaBridge(raw)


class TestReadDirection:
    """Diagnostica di grain.read_direction: dominio, step imposto, gruppo."""

    @staticmethod
    def _grain(body: str) -> str:
        return _stream_yaml("    grain:\n" + body)

    def _errors(self, provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error]

    def _rd_errors(self, provider, yaml):
        return [d for d in self._errors(provider, yaml)
                if 'read_direction' in d.message]

    # --- dominio a due valori --------------------------------------------

    @pytest.mark.parametrize('valore', ['1', '-1', '1.0', '-1.0'])
    def test_i_due_versi_non_sono_segnalati(self, rd_bridge, valore):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(f"      read_direction: {valore}\n")
        assert self._errors(provider, yaml) == []

    def test_zero_segnalato_pur_essendo_nei_bounds(self, rd_bridge):
        """Il caso che il solo check sui bounds [-1, 1] lascerebbe passare."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      read_direction: 0\n")
        errs = self._rd_errors(provider, yaml)
        assert len(errs) == 1
        assert '-1' in errs[0].message and '+1' in errs[0].message

    def test_valore_intermedio_segnalato(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      read_direction: 0.5\n")
        assert len(self._rd_errors(provider, yaml)) == 1

    def test_una_sola_diagnostica_per_valore_fuori_scala(self, rd_bridge):
        """Fuori dai bounds E fuori dal dominio: un messaggio, non due.

        Il check generico direbbe 'fuori range [-1, 1]', che e' vero ma
        insufficiente; il dedicato dice perche' il dominio ha due soli valori.
        Sentirsi dire due cose diverse sullo stesso errore e' rumore.
        """
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      read_direction: 5\n")
        errs = self._rd_errors(provider, yaml)
        assert len(errs) == 1
        assert 'fuori range' not in errs[0].message

    def test_chiave_vuota_segnalata(self, rd_bridge):
        """A differenza di grain.reverse, la chiave vuota qui e' un errore."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      read_direction:\n")
        assert len(self._rd_errors(provider, yaml)) == 1

    def test_reverse_vuota_resta_valida(self, rd_bridge):
        """Nessuna regressione sulla chiave storica: la sua sintassi e' quella."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      reverse:\n")
        assert self._errors(provider, yaml) == []

    # --- step imposto -----------------------------------------------------

    def test_envelope_di_versi_non_segnalato(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      read_direction: [[0, 1], [12, -1]]\n")
        assert self._errors(provider, yaml) == []

    def test_interp_diverso_da_step_segnalato(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      read_direction: {type: linear, points: [[0, 1], [12, -1]]}\n"
        )
        errs = self._rd_errors(provider, yaml)
        assert len(errs) == 1
        assert 'step' in errs[0].message

    def test_step_esplicito_e_ridondanza_valida(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      read_direction: {type: step, points: [[0, 1], [12, -1]]}\n"
        )
        assert self._errors(provider, yaml) == []

    def test_envelope_block_style_letto(self, rd_bridge):
        """Il valore va riletto come YAML: le forme envelope sono cinque."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      read_direction:\n"
            "        - [0, 1]\n"
            "        - [12, 0.3]\n"
        )
        errs = self._rd_errors(provider, yaml)
        assert len(errs) == 1
        assert '0.3' in errs[0].message

    def test_envelope_block_style_valido_non_segnalato(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      read_direction:\n"
            "        - [0, 1]\n"
            "        - [12, -1]\n"
        )
        assert self._errors(provider, yaml) == []

    def test_ancoraggio_alla_riga_della_chiave(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      read_direction: 0\n")
        errs = self._rd_errors(provider, yaml)
        # streams(0) - stream_id(1) onset(2) duration(3) sample(4) grain(5)
        assert errs[0].range.start.line == 6

    # --- guard sulle macro-forme -----------------------------------------

    def test_distribuzione_temporale_ignota_segnalata(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      read_direction: [[[0, 1], [50, -1]], 2.0, 2, 'step', 'bogus']\n"
        )
        assert len(self._rd_errors(provider, yaml)) == 1

    def test_percentuale_del_pattern_fuori_scala_segnalata(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      read_direction: [[[0, 1], [150, -1]], 2.0, 2]\n"
        )
        assert len(self._rd_errors(provider, yaml)) == 1

    def test_ciclo_valido_non_segnalato(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      read_direction: [[[0, 1], [50, -1]], 2.0, 2]\n"
        )
        assert self._errors(provider, yaml) == []

    # --- gruppo esclusivo 'grain_direction' -------------------------------

    def test_reverse_e_read_direction_insieme_sono_errore(self, rd_bridge):
        """Errore, non warning: il motore rifiuta, non sceglie per priorita'."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      reverse:\n"
            "      read_direction: 1\n"
        )
        errs = self._errors(provider, yaml)
        assert len(errs) == 2
        assert all('grain_direction' in e.message for e in errs)

    def test_nessun_warning_di_priorita_sul_gruppo(self, rd_bridge):
        """Il messaggio generico direbbe 'vince quello a priorita' piu' alta',
        che qui e' falso: il render fallisce."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      reverse:\n"
            "      read_direction: 1\n"
        )
        warns = [d for d in provider.get_diagnostics(yaml)
                 if d.severity == DiagnosticSeverity.Warning
                 and 'grain_direction' in d.message]
        assert warns == []

    def test_le_due_righe_sono_entrambe_segnalate(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      reverse:\n"
            "      read_direction: 1\n"
        )
        righe = sorted(e.range.start.line for e in self._errors(provider, yaml))
        assert righe == [6, 7]

    def test_con_entrambe_non_si_segnala_anche_il_valore(self, rd_bridge):
        """Il motore rifiuta la coppia prima di guardare i valori: dire anche
        che 0 non e' un verso sposterebbe l'attenzione sul problema minore."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      reverse:\n"
            "      read_direction: 0\n"
        )
        errs = self._errors(provider, yaml)
        assert len(errs) == 2
        assert all('grain_direction' in e.message for e in errs)

    def test_gruppo_esclusivo_e_per_stream(self, rd_bridge):
        """Stream diversi possono usare chiavi diverse dello stesso gruppo."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    grain:\n"
            "      reverse:\n"
            "  - stream_id: s2\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    grain:\n"
            "      read_direction: -1\n"
        )
        assert self._errors(provider, yaml) == []

    # --- tolleranza -------------------------------------------------------

    def test_documento_a_meta_scrittura_non_segnalato(self, rd_bridge):
        """Frammento non interpretabile come YAML: si tace, non si indovina."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      read_direction: [[0, 1], [12,\n")
        assert self._rd_errors(provider, yaml) == []

    def test_chiave_assente_non_produce_niente(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      duration: 0.05\n")
        assert self._errors(provider, yaml) == []


# =============================================================================
# grain.reverse con un valore (issue PGE-ls #56)
# =============================================================================

class TestReverseConUnValore:
    """`grain.reverse` si scrive vuota, e con qualunque valore il motore la
    rifiuta (`Stream._init_grain_reverse`) prima di costruire alcunche'.

    Il bridge la espone come parametro smart con bound `[0, 1]`
    (`variation_mode: invert`), e i controlli generici la trattavano come un
    numero o un envelope qualsiasi: muti su `1`, `true`, `auto`, e su `5` un
    «fuori range [0, 1]» che suggeriva `0` e `1` come rimedio.
    """

    @staticmethod
    def _grain(body: str) -> str:
        return _stream_yaml("    grain:\n" + body)

    @staticmethod
    def _errors(provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error]

    @staticmethod
    def _reverse_errors(errs):
        return [d for d in errs if 'lasciato vuoto' in d.message]

    # --- la chiave vuota e' la sintassi -------------------------------------

    @pytest.mark.parametrize('riga', [
        'reverse:',
        'reverse: null',
        'reverse: Null',
        'reverse: ~',
        'reverse:  # sempre all\'indietro',
    ])
    def test_le_grafie_del_null_sono_valide(self, rd_bridge, riga):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(f"      {riga}\n")
        assert self._errors(provider, yaml) == []

    # --- qualunque valore e' un errore ---------------------------------------

    @pytest.mark.parametrize('valore', [
        '1', '0', '-1', '5', '0.5',
        'true', 'false', 'auto', "'auto'", "''",
        '[]', '{}',
        '[[0, 0], [10, 1]]',
        '[[0, 0], [10, 5]]',
        '{points: [[0, 0], [10, 1]]}',
        '(1)',
    ])
    def test_ogni_valore_e_un_errore(self, rd_bridge, valore):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(f"      reverse: {valore}\n")
        errs = self._errors(provider, yaml)
        assert len(errs) == 1, [e.message for e in errs]
        assert self._reverse_errors(errs) == errs

    def test_nessun_bound_zero_uno_nel_messaggio(self, rd_bridge):
        """Il bound del registro suggeriva `0` e `1` come rimedio, e il motore
        rifiuta anche quelli."""
        provider = DiagnosticProvider(rd_bridge)
        for valore in ('5', '[[0, 0], [10, 5]]'):
            errs = self._errors(provider, self._grain(f"      reverse: {valore}\n"))
            assert len(errs) == 1
            assert 'fuori' not in errs[0].message
            assert '[0, 1]' not in errs[0].message

    def test_il_messaggio_ha_il_testo_del_motore_e_il_valore(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        errs = self._errors(provider, self._grain("      reverse: true\n"))
        assert errs[0].message.startswith("'grain.reverse': True ")
        assert 'grain.reverse deve essere lasciato vuoto.' in errs[0].message

    def test_ancoraggio_alla_riga_della_chiave(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        errs = self._errors(provider, self._grain("      reverse: 1\n"))
        # streams(0) - stream_id(1) onset(2) duration(3) sample(4) grain(5)
        assert errs[0].range.start.line == 6

    def test_envelope_block_style_una_diagnostica_sulla_chiave(self, rd_bridge):
        """Il valore sulle righe sotto e' un valore: niente bound sui
        breakpoint, un errore solo, sulla chiave."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      reverse:\n"
            "        - [0, 0]\n"
            "        - [10, 5]\n"
        )
        errs = self._errors(provider, yaml)
        assert len(errs) == 1, [e.message for e in errs]
        assert self._reverse_errors(errs) == errs
        assert errs[0].range.start.line == 6

    def test_bp_group_malformato_non_aggiunge_un_secondo_errore(self, rd_bridge):
        """Il motore non costruisce mai quell'envelope: dire che l'interp non
        va manderebbe a correggere la cosa sbagliata."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      reverse: [[[0, 0], [1, 1]], bogus]\n")
        errs = self._errors(provider, yaml)
        assert len(errs) == 1, [e.message for e in errs]
        assert self._reverse_errors(errs) == errs

    def test_bp_group_block_style_non_aggiunge_un_secondo_errore(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      reverse:\n"
            "        - [[[0, 0], [1, 1]], bogus]\n"
        )
        errs = self._errors(provider, yaml)
        assert len(errs) == 1, [e.message for e in errs]
        assert self._reverse_errors(errs) == errs

    def test_senza_la_chiave_nello_schema_resta_un_errore(self, bridge):
        """La regola e' del motore, non del registro: uno snapshot che non ha
        `grain.reverse` fra i parametri non la spegne."""
        provider = DiagnosticProvider(bridge)
        errs = self._errors(provider, self._grain("      reverse: 1\n"))
        assert len(self._reverse_errors(errs)) == 1

    # --- con read_direction accanto parla la coppia ---------------------------

    def test_con_read_direction_parla_solo_la_coppia(self, rd_bridge):
        """Il motore alza la coppia prima di guardare il valore di reverse."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain(
            "      reverse: 1\n"
            "      read_direction: 1\n"
        )
        errs = self._errors(provider, yaml)
        assert len(errs) == 2
        assert all('grain_direction' in e.message for e in errs)
        assert self._reverse_errors(errs) == []

    # --- ambito ------------------------------------------------------------

    def test_la_regola_e_per_stream(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    grain:\n"
            "      reverse: 1\n"
            "  - stream_id: s2\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    grain:\n"
            "      reverse:\n"
        )
        errs = self._errors(provider, yaml)
        assert [e.range.start.line for e in errs] == [6]

    def test_la_chiave_di_deviation_probability_non_c_entra(self, rd_bridge):
        """`deviation_probability: {reverse: N}` e' la probabilita' del
        ribaltamento, non il verso: ha un valore per costruzione."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = _stream_yaml(
            "    grain:\n"
            "      reverse:\n"
            "    deviation_probability:\n"
            "      reverse: 50\n"
        )
        assert self._reverse_errors(self._errors(provider, yaml)) == []

    def test_documento_a_meta_scrittura_non_segnalato(self, rd_bridge):
        """Frammento non interpretabile come YAML: si tace, come altrove."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = self._grain("      reverse: [[0, 0], [10,\n")
        assert self._reverse_errors(self._errors(provider, yaml)) == []


# =============================================================================
# pointer.start con un envelope (PGE #199, PR #200 — issue PGE-ls #39)
# =============================================================================


class TestPointerStartEnvelope:
    """
    `pointer.start` non accetta envelope: la spec lo dichiara `is_smart=False`,
    quindi il valore resta grezzo e `PointerController.calculate` lo somma alla
    posizione (`self.start + sample_position`). Con una curva al suo posto il
    motore solleva `InvalidFieldValueError` all'inizializzazione dello stream.

    Gli altri tre scalari del blocco pointer (`loop_start`, `loop_end`,
    `loop_dur`) gli envelope li accettano davvero: la distinzione e' di `start`
    soltanto, non dell'intero `_POINTER_SCALAR_PARAMS`.
    """

    @staticmethod
    def _pointer(body: str) -> str:
        return _stream_yaml("    pointer:\n" + body)

    def _start_errors(self, provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error
                and 'pointer.start' in d.message]

    # --- forme envelope rifiutate ----------------------------------------

    def test_lista_di_breakpoint_inline_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: [[0, 0.0], [30, 0.5]]\n")
        errors = self._start_errors(provider, yaml)
        assert len(errors) == 1

    def test_formato_compatto_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: [[[0, 0.0], [100, 0.5]], 30, 4]\n")
        assert len(self._start_errors(provider, yaml)) == 1

    def test_dict_con_points_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer(
            "      start: {points: [[0, 0.0], [30, 0.5]], type: linear}\n"
        )
        assert len(self._start_errors(provider, yaml)) == 1

    def test_envelope_block_style_e_errore(self, bridge):
        """Block-style: il valore non sta sulla riga della chiave."""
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer(
            "      start:\n"
            "        - [0, 0.0]\n"
            "        - [30, 0.5]\n"
        )
        assert len(self._start_errors(provider, yaml)) == 1

    def test_dict_block_style_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer(
            "      start:\n"
            "        points: [[0, 0.0], [30, 0.5]]\n"
            "        type: linear\n"
        )
        assert len(self._start_errors(provider, yaml)) == 1

    # --- ancoraggio e messaggio ------------------------------------------

    def test_errore_ancorato_alla_riga_della_chiave(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer(
            "      start:\n"
            "        - [0, 0.0]\n"
            "        - [30, 0.5]\n"
        )
        errors = self._start_errors(provider, yaml)
        assert errors[0].range.start.line == 6  # la riga di 'start:'

    def test_messaggio_indica_le_due_strade_vere(self, bridge):
        """L'hint del motore nomina speed_ratio e il loop mobile."""
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: [[0, 0.0], [30, 0.5]]\n")
        message = self._start_errors(provider, yaml)[0].message
        assert 'speed_ratio' in message
        assert 'loop_start' in message

    def test_severita_error(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: [[0, 0.0], [30, 0.5]]\n")
        assert self._start_errors(provider, yaml)[0].severity == \
            DiagnosticSeverity.Error

    # --- cosa NON va segnalato -------------------------------------------

    def test_scalare_non_segnalato(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: 1.5\n")
        assert self._start_errors(provider, yaml) == []

    def test_espressione_matematica_non_segnalata(self, bridge):
        """`(10/2)` e' una stringa in YAML ma il Generator la valuta a 5.0
        prima che il PointerController la veda: non e' un envelope."""
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: (10/2)\n")
        assert self._start_errors(provider, yaml) == []

    def test_stringa_numerica_non_segnalata(self, bridge):
        """`"0.5"` il Generator la converte in numero senza bisogno di
        parentesi: il PointerController vede `0.5` e lo accetta."""
        provider = DiagnosticProvider(bridge)
        for scritto in ('"0.5"', '"1"', "'-3'"):
            yaml = self._pointer(f"      start: {scritto}\n")
            assert self._start_errors(provider, yaml) == [], scritto

    def test_booleano_non_segnalato(self, bridge):
        """`isinstance(True, int)` è vero: il motore lo accetta, e il mirror
        non può essere più severo."""
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: true\n")
        assert self._start_errors(provider, yaml) == []

    # --- non solo le strutture (review PR #48, rilievo 6) -----------------

    def test_stringa_che_resta_stringa_e_errore(self, bridge):
        """Il guard del motore è `not isinstance(self.start, (int, float))`:
        `abc` non è una struttura, ma nemmeno un numero."""
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: abc\n")
        assert len(self._start_errors(provider, yaml)) == 1

    def test_notazione_esponenziale_e_errore(self, bridge):
        """`"1e3"` la conversione del Generator non la prende (`int('1e3')`
        alza ValueError): resta stringa, e il motore la rifiuta."""
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer('      start: "1e3"\n')
        assert len(self._start_errors(provider, yaml)) == 1

    def test_chiave_vuota_e_errore(self, bridge):
        """`pointer.start` non ha bounds nella spec, quindi non entra fra i
        parametri numerici di `_check_missing_values` e nessuno la guardava.
        Il motore su `None` alza l'errore come su ogni altro non-numero."""
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start:\n      speed_ratio: 1.0\n")
        assert len(self._start_errors(provider, yaml)) == 1

    def test_null_esplicito_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: null\n")
        assert len(self._start_errors(provider, yaml)) == 1

    def test_il_messaggio_dello_scalare_non_parla_di_envelope(self, bridge):
        """L'hint sugli envelope resta dov'è utile: su una curva scritta al
        posto di un numero, non su un refuso."""
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: abc\n")
        assert 'envelope' not in self._start_errors(provider, yaml)[0].message

    def test_loop_start_envelope_resta_ammesso(self, bridge):
        """Il loop mobile e' proprio la strada che l'hint indica."""
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      loop_start: [[0, 0.0], [30, 0.5]]\n")
        errors = [d for d in provider.get_diagnostics(yaml)
                  if d.severity == DiagnosticSeverity.Error
                  and 'loop_start' in d.message]
        assert errors == []

    def test_loop_end_e_loop_dur_envelope_restano_ammessi(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer(
            "      loop_start: [[0, 0.0], [30, 0.5]]\n"
            "      loop_dur: [[0, 1.0], [30, 2.0]]\n"
        )
        errors = [d for d in provider.get_diagnostics(yaml)
                  if d.severity == DiagnosticSeverity.Error]
        assert errors == []

    def test_documento_a_meta_scrittura_non_segnalato(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      start: [[0, 0.0], [30,\n")
        assert self._start_errors(provider, yaml) == []

    def test_start_di_un_altro_blocco_non_confuso(self, bridge):
        """`loop_start` contiene 'start' ma non e' la chiave `start`."""
        provider = DiagnosticProvider(bridge)
        yaml = self._pointer("      loop_start: [[0, 0.0], [30, 0.5]]\n")
        assert self._start_errors(provider, yaml) == []


# =============================================================================
# grain.duration_unit: milliseconds (PGE v5.2.0 — issue PGE-ls #36)
# =============================================================================


class TestGrainDurationUnitMilliseconds:
    """
    Terza unita' di `grain.duration` / `grain.duration_range`: `milliseconds`.

    A differenza di `samples` il fattore e' fisso (`SECONDS_PER_MILLISECOND`,
    1e-3) e non dipende da `output_sr`. La motivazione della chiave e' la
    leggibilita': la grana udibile vive fra 1 e 1000 ms, dove in secondi si
    scrivono solo `.001` / `.0045` / `.35`.

    La regola della durata esplicita, finora scritta su misura per `samples`,
    vale ora per ogni unita' non-secondi: senza `grain.duration` la base
    resterebbe in secondi mentre `duration_range` sarebbe nell'unita'
    dichiarata — due domini nello stesso blocco.
    """

    @staticmethod
    def _grain(body: str) -> str:
        return _stream_yaml("    grain:\n" + body)

    def _errors(self, provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error]

    def _duration_errors(self, provider, yaml):
        """Errori sul VALORE di `grain.duration`, non sulla meta-chiave che
        la governa: 'grain.duration_unit' contiene 'grain.duration' come
        sottostringa, e il messaggio della durata esplicita nomina entrambe."""
        return [d for d in self._errors(provider, yaml)
                if 'grain.duration' in d.message
                and 'duration_unit' not in d.message]

    def _missing_duration_errors(self, provider, yaml):
        """L'errore che pretende una `grain.duration` esplicita."""
        return [d for d in self._errors(provider, yaml)
                if 'esplicita' in d.message]

    # --- 1. YAML valido non va segnalato ----------------------------------

    def test_milliseconds_e_una_unita_valida(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 50\n"
            "      duration_unit: milliseconds\n"
        )
        assert not any('duration_unit' in e.message
                       for e in self._errors(provider, yaml))

    def test_esempio_della_issue_non_produce_errori(self, bridge):
        """50 ms con +/- 4.5 ms: lo YAML dell'issue, corretto per v5.2.0."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: 50\n"
            "      duration_range: 4.5\n"
        )
        assert self._errors(provider, yaml) == []

    def test_enum_elenca_tutte_e_tre_le_unita(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 480\n"
            "      duration_unit: frames\n"
        )
        msg = [e.message for e in self._errors(provider, yaml)
               if 'duration_unit' in e.message][0]
        assert 'milliseconds' in msg
        assert 'samples' in msg and 'seconds' in msg

    # --- 2. durata esplicita per ogni unita' non-secondi -------------------

    def test_milliseconds_richiede_duration_esplicita(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_range: 4.5\n"
            "      duration_unit: milliseconds\n"
        )
        assert len(self._missing_duration_errors(provider, yaml)) == 1

    def test_hint_nomina_l_unita_dichiarata_e_i_suoi_valori(self, bridge):
        """Il messaggio non dice piu' 'campioni' a prescindere."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_range: 4.5\n"
            "      duration_unit: milliseconds\n"
        )
        msg = self._missing_duration_errors(provider, yaml)[0].message
        assert 'millisecondi' in msg
        assert 'campioni' not in msg

    def test_samples_conserva_il_proprio_hint(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_range: 64\n"
            "      duration_unit: samples\n"
        )
        msg = self._missing_duration_errors(provider, yaml)[0].message
        assert 'campioni' in msg

    def test_seconds_non_richiede_duration_esplicita(self, bridge):
        """In secondi il default 0.05 e' gia' nell'unita' giusta."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_range: 0.01\n"
            "      duration_unit: seconds\n"
        )
        assert self._errors(provider, yaml) == []

    # --- 3. bounds in millisecondi ----------------------------------------

    def test_valore_in_ms_non_segnalato_contro_il_bound_in_secondi(self, bridge):
        """50 ms non e' 50 secondi: il bound generico non deve scattare."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 50\n"
            "      duration_unit: milliseconds\n"
        )
        bad = [e for e in self._errors(provider, yaml)
               if 'grain.duration' in e.message
               and ('fuori range' in e.message or 'fuori dai bounds' in e.message)]
        assert bad == []

    def test_envelope_in_ms_non_segnalato_contro_il_bound_in_secondi(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: [[0.0, 5], [10.0, 500]]\n"
            "      duration_unit: milliseconds\n"
        )
        bad = [e for e in self._errors(provider, yaml)
               if 'grain.duration' in e.message
               and ('fuori range' in e.message or 'fuori dai bounds' in e.message)]
        assert bad == []

    def test_sopra_diecimila_ms_e_fuori_banda(self, bridge):
        """10000 ms = 10 s, il tetto del parametro."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 10001\n"
            "      duration_unit: milliseconds\n"
        )
        assert len(self._duration_errors(provider, yaml)) == 1

    def test_diecimila_ms_esatti_sono_ammessi(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 10000\n"
            "      duration_unit: milliseconds\n"
        )
        assert self._errors(provider, yaml) == []

    def test_sotto_un_campione_e_fuori_banda(self, bridge):
        """Il minimo resta 1 campione: a 48 kHz sono 1/48 di ms."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 0.01\n"
            "      duration_unit: milliseconds\n"
        )
        assert len(self._duration_errors(provider, yaml)) == 1

    def test_un_millisecondo_e_ammesso(self, bridge):
        """La grana corta della scala udibile: 1 ms non va segnalato."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 1\n"
            "      duration_unit: milliseconds\n"
        )
        assert self._errors(provider, yaml) == []

    def test_il_minimo_in_ms_non_e_quello_in_campioni(self, bridge):
        """0.5 e' sotto il minimo in campioni ma non in millisecondi."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 0.5\n"
            "      duration_unit: milliseconds\n"
        )
        assert self._errors(provider, yaml) == []

    # --- nessuna regressione su samples e seconds -------------------------

    def test_samples_resta_valido(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration: 480\n"
            "      duration_range: 64\n"
            "      duration_unit: samples\n"
        )
        assert self._errors(provider, yaml) == []

    def test_seconds_conserva_il_bound_massimo(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain("      duration: 999\n")
        bad = [e for e in self._errors(provider, yaml)
               if 'grain.duration' in e.message
               and ('fuori range' in e.message or 'fuori dai bounds' in e.message)]
        assert len(bad) == 1


# =============================================================================
# Il commento inline non e' parte del valore (review PR #48, rilievi 1 e 7)
# =============================================================================


class TestGrainCommentoInlineENull:
    """
    `_scan_grain_blocks` legge il valore **grezzo** dalla riga, non da
    `_safe_yaml`: il commento inline ci restava dentro.

    Costava due falsi positivi in cascata su una riga sola — l'unita' non
    veniva riconosciuta, e con l'unita' saltava anche la soppressione dei
    bound generici, cioe' proprio il falso positivo che quella soppressione
    esiste per evitare. La stessa lettura grezza toglieva dal controllo lo
    scalare della durata.

    Sulla stessa riga sta il null esplicito: per il motore
    (`grain.get('duration') is None`) non e' una durata dichiarata piu' di
    quanto lo sia la chiave assente.
    """

    @staticmethod
    def _grain(body: str) -> str:
        return _stream_yaml("    grain:\n" + body)

    def _errors(self, provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error]

    # --- 1. il commento non entra nell'unita' -----------------------------

    def test_commento_dopo_unita_valida_non_produce_errori(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: milliseconds  # unita' esplicita\n"
            "      duration: 50\n"
        )
        assert self._errors(provider, yaml) == []

    def test_commento_dopo_seconds_non_produce_errori(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: seconds  # esplicito\n"
            "      duration: 0.05\n"
        )
        assert self._errors(provider, yaml) == []

    def test_soppressione_dei_bound_generici_scatta_col_commento(self, bridge):
        """Il secondo Error della catena: `50` millisecondi misurati in
        secondi. Senza unita' riconosciuta la soppressione non scattava."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: milliseconds  # unita' esplicita\n"
            "      duration: 50\n"
        )
        assert not any('fuori range' in e.message
                       for e in self._errors(provider, yaml))

    def test_unita_ignota_col_commento_resta_un_errore(self, bridge):
        """Il commento sparisce dal valore, non il controllo sul valore."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: frames  # boh\n"
            "      duration: 480\n"
        )
        msgs = [e.message for e in self._errors(provider, yaml)
                if 'duration_unit' in e.message]
        assert len(msgs) == 1
        assert '`frames`' in msgs[0] and '#' not in msgs[0]

    # --- 2. il commento non entra nello scalare della durata --------------

    def test_durata_fuori_tetto_col_commento_resta_segnalata(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain("      duration: 50000  # oltre il tetto\n")
        assert any('grain.duration' in e.message
                   for e in self._errors(provider, yaml))

    def test_durata_fuori_tetto_nellunita_dichiarata_col_commento(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: milliseconds  # ms\n"
            "      duration: 50000  # oltre il tetto\n"
        )
        assert any('millisecondi' in e.message
                   for e in self._errors(provider, yaml))

    # --- 3. il cancelletto che non apre un commento ------------------------

    def test_cancelletto_dentro_le_virgolette_non_e_un_commento(self, bridge):
        """`"a#b"` e' il valore intero: resta un'unita' ignota, e il messaggio
        la riporta com'e' scritta."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            '      duration_unit: "a#b"\n'
            "      duration: 480\n"
        )
        msgs = [e.message for e in self._errors(provider, yaml)
                if 'duration_unit' in e.message]
        assert len(msgs) == 1 and 'a#b' in msgs[0]

    def test_il_minimo_in_campioni_concorda_col_valore(self):
        """Nit: «la durata minima è un campione (1 campioni)» si contraddiceva
        a metà."""
        from granular_ls.providers.diagnostic_provider import _unit_label

        assert _unit_label('samples', 1) == 'campione'
        assert _unit_label('samples', 480) == 'campioni'
        assert _unit_label('milliseconds', 1) == 'millisecondo'
        assert _unit_label('milliseconds', 0.02083) == 'millisecondi'

    def test_messaggio_del_minimo_in_campioni(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: samples\n"
            "      duration: 0.5\n"
        )
        msg = [e.message for e in self._errors(provider, yaml)
               if 'minima' in e.message][0]
        assert '(1 campione)' in msg

    def test_helper_riconosce_solo_i_commenti_veri(self):
        """La regola sta nell'helper, e li' si verifica per esteso: YAML apre
        un commento solo su un `#` fuori dalle virgolette e preceduto da uno
        spazio."""
        from granular_ls.providers.diagnostic_provider import (
            _strip_inline_comment)

        assert _strip_inline_comment('milliseconds  # nota') == 'milliseconds'
        assert _strip_inline_comment('50 # nota') == '50'
        assert _strip_inline_comment('# tutto commento') == ''
        # Nessuno di questi cancelletti apre un commento.
        assert _strip_inline_comment('50#x') == '50#x'
        assert _strip_inline_comment('"a # b"') == '"a # b"'
        assert _strip_inline_comment("'a # b'") == "'a # b'"
        assert _strip_inline_comment('"a" # b') == '"a"'
        assert _strip_inline_comment('milliseconds') == 'milliseconds'

    # --- 4. il null esplicito non e' una durata dichiarata ------------------

    def test_duration_null_con_unita_non_secondi_e_un_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: null\n"
        )
        assert any('esplicita' in e.message
                   for e in self._errors(provider, yaml))

    def test_duration_tilde_con_unita_non_secondi_e_un_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: samples\n"
            "      duration: ~\n"
        )
        assert any('esplicita' in e.message
                   for e in self._errors(provider, yaml))

    def test_duration_scritta_resta_una_durata(self, bridge):
        """La regressione: `null` non deve rendere sospetta ogni durata."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: 50\n"
        )
        assert not any('esplicita' in e.message
                       for e in self._errors(provider, yaml))


# =============================================================================
# La riga del blocco grain, in tutte le sue grafie
# =============================================================================

class TestRigaDelBloccoGrain:
    """
    `_scan_grain_blocks` riconosceva solo `    grain:` nudo. Con un commento
    inline (`grain:  # …`) o come prima chiave dello stream, sulla riga del
    trattino (`  - grain:`), il blocco non esisteva per le fasi che lo
    scandiscono: unità della durata (un falso positivo: 480 campioni sono
    10 ms) e verso del grano.

    Finché `grain.reverse` passava dai bound generici, che il blocco lo
    trovano da sé, il buco era coperto per caso; con la chiave fuori dai
    generici (issue #56) sarebbe diventato silenzio su uno YAML che il motore
    rifiuta.
    """

    @staticmethod
    def _col_commento(body: str) -> str:
        return _stream_yaml("    grain:  # granulazione\n" + body)

    @staticmethod
    def _sul_trattino(body: str) -> str:
        return ("streams:\n  - grain:\n" + body
                + "    stream_id: s1\n    onset: 0.0\n"
                  "    duration: 10.0\n    sample: f.wav\n")

    @staticmethod
    def _errors(provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error]

    @pytest.mark.parametrize('grafia', ['_col_commento', '_sul_trattino'])
    def test_soppressione_dei_bound_nell_unita_dichiarata(self, bridge, grafia):
        provider = DiagnosticProvider(bridge)
        yaml = getattr(self, grafia)(
            "      duration_unit: samples\n"
            "      duration: 480\n"
        )
        assert self._errors(provider, yaml) == []

    @pytest.mark.parametrize('grafia', ['_col_commento', '_sul_trattino'])
    def test_unita_ignota(self, bridge, grafia):
        provider = DiagnosticProvider(bridge)
        yaml = getattr(self, grafia)("      duration_unit: bogus\n")
        assert len(self._errors(provider, yaml)) == 1

    @pytest.mark.parametrize('grafia', ['_col_commento', '_sul_trattino'])
    @pytest.mark.parametrize('riga', ['reverse: 5', 'reverse: 1',
                                      'read_direction: 0'])
    def test_verso_del_grano(self, rd_bridge, grafia, riga):
        provider = DiagnosticProvider(rd_bridge)
        yaml = getattr(self, grafia)(f"      {riga}\n")
        errs = self._errors(provider, yaml)
        assert len(errs) == 1, [e.message for e in errs]
        assert 'non è ammesso' in errs[0].message
        # La riga della chiave, subito sotto quella del blocco.
        riga_grain = next(n for n, r in enumerate(yaml.split('\n'))
                          if 'grain:' in r)
        assert errs[0].range.start.line == riga_grain + 1

    @pytest.mark.parametrize('grafia', ['_col_commento', '_sul_trattino'])
    def test_reverse_vuota_resta_valida(self, rd_bridge, grafia):
        provider = DiagnosticProvider(rd_bridge)
        yaml = getattr(self, grafia)("      reverse:\n")
        assert self._errors(provider, yaml) == []


# =============================================================================
# deviation_probability: corpo che non si costruisce come envelope (PGE #209)
# =============================================================================


class TestDeviationProbabilityEnvelopeBody:
    """
    Fino a PGE #209 un corpo malformato sotto `deviation_probability` veniva
    accettato in silenzio e diventava un `AlwaysGate`: probabilita' 100%, la
    variazione applicata a tutti i grani. Piu' l'errore era grossolano, meno il
    sistema lo segnalava. Ora il motore solleva `InvalidFieldValueError`.

    Il criterio della diagnostica e' non essere piu' severi del motore: le
    forme accettate restano mute, comprese quelle che sorprendono (Y fuori da
    0-100, `n_reps` booleano, percentuali del pattern fuori scala).
    """

    def _errors(self, provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error
                and 'deviation_probability' in d.message]

    # --- i tre corpi dell'issue -------------------------------------------

    def test_lista_vuota_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      read_direction: []\n"
        )
        assert len(self._errors(provider, yaml)) == 1

    def test_lista_di_non_breakpoint_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: ['x']\n"
        )
        assert len(self._errors(provider, yaml)) == 1

    def test_dict_senza_points_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      pan: {punti: [[0, 50]]}\n"
        )
        assert len(self._errors(provider, yaml)) == 1

    # --- il campo e l'ancoraggio ------------------------------------------

    def test_messaggio_nomina_la_chiave_per_parametro(self, bridge):
        """Il motore attribuisce l'errore a `deviation_probability.<chiave>`."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: ['x']\n"
        )
        assert 'deviation_probability.volume' in \
            self._errors(provider, yaml)[0].message

    def test_errore_ancorato_alla_riga_della_chiave_sbagliata(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: 50\n"
            "      pan: ['x']\n"
        )
        assert self._errors(provider, yaml)[0].range.start.line == 7

    def test_forma_globale_ancorata_alla_sua_riga(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    deviation_probability: ['x']\n")
        errors = self._errors(provider, yaml)
        assert len(errors) == 1
        assert errors[0].range.start.line == 5

    # --- le cinque scritture che non sono errori ---------------------------

    def test_chiave_omessa(self, bridge):
        provider = DiagnosticProvider(bridge)
        assert self._errors(provider, _stream_yaml("    volume: -6\n")) == []

    def test_chiave_vuota_e_jitter_implicito_non_errore(self, bridge):
        """La sola delle cinque a NON disattivare la deviazione: vale 1%."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    deviation_probability:\n    volume: -6\n")
        assert self._errors(provider, yaml) == []

    def test_dict_vuoto_non_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    deviation_probability: {}\n")
        assert self._errors(provider, yaml) == []

    def test_false_non_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    deviation_probability: false\n")
        assert self._errors(provider, yaml) == []

    def test_chiave_a_null_non_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume:\n"
        )
        assert self._errors(provider, yaml) == []

    # --- forme valide che devono restare mute -----------------------------

    def test_scalare_non_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: 50\n"
        )
        assert self._errors(provider, yaml) == []

    def test_envelope_globale_non_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability: [[0, 100], [0.4, 100], [1, 1]]\n"
        )
        assert self._errors(provider, yaml) == []

    def test_dict_con_points_non_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      pan: {points: [[0, 50], [10, 100]]}\n"
        )
        assert self._errors(provider, yaml) == []

    def test_formato_compatto_non_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[[0, 50], [100, 100]], 10.0, 4, 'linear']\n"
        )
        assert self._errors(provider, yaml) == []

    def test_y_fuori_da_zero_cento_non_e_errore(self, bridge):
        """Il motore non li rifiuta: 150 e' un AlwaysGate legittimo."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[0, -50], [10, 500]]\n"
        )
        assert self._errors(provider, yaml) == []

    def test_i_guard_sulla_forma_del_ciclo_valgono_anche_qui(self, bridge):
        """Percentuali fuori scala e x decrescenti: il motore le rifiuta.

        Questi tre test dicevano il contrario, e con una ragione che era vera:
        erano «semantica di `grain.read_direction` (PGE #208), non del formato
        envelope — replicarle qui segnalerebbe YAML che rende». La PGE #211 li
        ha spostati in `EnvelopeBuilder` proprio perche' NON erano semantica
        del verso, e da li' valgono per ogni chiave. Il mirror ha continuato a
        tacere: quattro YAML che non rendono senza una riga rossa.

        A dire quale sia la verita' di oggi non e' questo file ma
        `tests/test_pge_parity.py`, che la chiede al motore a ogni run.
        """
        provider = DiagnosticProvider(bridge)
        for pattern in ("[[0, 50], [150, 100]]", "[[100, 50], [0, 100]]"):
            yaml = _stream_yaml(
                "    deviation_probability:\n"
                f"      volume: [{pattern}, 10.0, 4]\n"
            )
            assert len(self._errors(provider, yaml)) == 1, pattern

    def test_n_reps_booleano_e_un_errore(self, bridge):
        """`true` non e' `1`: `is_loop_block` lo lascia passare per sottoclasse
        di `int`, ed e' il guard a doverlo escludere -- come fa il motore."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[[0, 50], [100, 100]], 10.0, true]\n"
        )
        assert len(self._errors(provider, yaml)) == 1

    def test_n_reps_false_e_un_errore(self, bridge):
        """`false` vale `0`, il caso che il guard sull'arita' esiste per
        prendere. Rosso gia' prima della #211, per l'altra meta' del guard."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[[0, 50], [100, 100]], 10.0, false]\n"
        )
        assert len(self._errors(provider, yaml)) == 1

    def test_end_time_false_e_un_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[[0, 50], [100, 100]], false, 4]\n"
        )
        assert len(self._errors(provider, yaml)) == 1

    def test_end_time_booleano_vero_e_un_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[[0, 50], [100, 100]], true, 4]\n"
        )
        assert len(self._errors(provider, yaml)) == 1

    def test_end_time_non_finito_e_un_errore(self, bridge):
        """`.inf` e `.nan` si scrivono nello YAML, e il motore li rifiuta.

        Passavano il guard scritto `end_time <= 0` -- `nan` perche' ogni
        confronto con lui e' falso, `.inf` perche' e' positivo davvero -- e il
        ciclo si espandeva in breakpoint che nessuno aveva scritto.
        """
        provider = DiagnosticProvider(bridge)
        for valore in (".inf", ".nan"):
            yaml = _stream_yaml(
                "    deviation_probability:\n"
                f"      volume: [[[0, 50], [100, 100]], {valore}, 4]\n"
            )
            assert len(self._errors(provider, yaml)) == 1, valore

    def test_stringa_non_segnalata(self, bridge):
        """`(50/2)` e' una stringa che il Generator valuta a 25 prima del gate:
        distinguerla da un refuso vorrebbe dire rifare _eval_math_expressions."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: (50/2)\n"
        )
        assert self._errors(provider, yaml) == []

    # --- distribuzione temporale ------------------------------------------

    def test_distribuzione_ignota_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[[0, 50], [100, 100]], 10.0, 4, 'linear', 'bogus']\n"
        )
        errors = self._errors(provider, yaml)
        assert len(errors) == 1
        assert 'geometric' in errors[0].message  # l'hint elenca i nomi validi

    def test_parametro_estraneo_alla_distribuzione_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[[0, 50], [100, 100]], 10.0, 4, 'linear', "
            "{type: geometric, ratio: 0}]\n"
        )
        assert len(self._errors(provider, yaml)) == 1

    def test_distribuzione_valida_non_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[[0, 50], [100, 100]], 10.0, 4, 'linear', "
            "{type: geometric, ratio: 1.5}]\n"
        )
        assert self._errors(provider, yaml) == []

    # --- tolleranza --------------------------------------------------------

    def test_documento_a_meta_scrittura_non_segnalato(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    deviation_probability: [[0, 50], [10,\n")
        assert self._errors(provider, yaml) == []

    def test_piu_stream_indipendenti(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    deviation_probability:\n"
            "      volume: ['x']\n"
            "  - stream_id: s2\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    deviation_probability:\n"
            "      volume: 50\n"
        )
        errors = self._errors(provider, yaml)
        assert len(errors) == 1
        assert errors[0].range.start.line == 5

    # --- le stringhe: quelle che restano tali, e quelle che diventano numeri

    def test_stringa_non_numerica_e_errore(self, bridge):
        """`GateFactory._parse_raw_value` non trova ne' numero ne' struttura e
        alza `InvalidParameterError`. Il docstring del modulo lo prometteva
        gia'; mancava il ramo."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            '      volume: "abc"\n'
        )
        assert len(self._errors(provider, yaml)) == 1

    def test_stringa_non_numerica_nella_forma_globale(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    deviation_probability: abc\n")
        assert len(self._errors(provider, yaml)) == 1

    def test_stringa_vuota_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            '      volume: ""\n'
        )
        assert len(self._errors(provider, yaml)) == 1

    def test_stringa_numerica_non_e_errore(self, bridge):
        """La coda di `_eval_math_expressions` converte anche senza parentesi:
        `"50"` arriva al gate come `50`. Segnalarla sarebbe il falso positivo
        che il ramo, preso alla lettera, avrebbe introdotto."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            '      volume: "50"\n'
        )
        assert self._errors(provider, yaml) == []

    def test_stringa_numerica_con_decimali(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            '      volume: "1.5"\n'
        )
        assert self._errors(provider, yaml) == []

    def test_stringa_numerica_annidata_nei_punti(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            '      volume: [[0, "50"], [10, "100"]]\n'
        )
        assert self._errors(provider, yaml) == []

    def test_stringa_non_numerica_annidata_resta_un_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            '      volume: [[0, "abc"], [10, 100]]\n'
        )
        assert len(self._errors(provider, yaml)) == 1

    def test_notazione_esponenziale_resta_un_errore(self, bridge):
        """`int('1e3')` alza ValueError: il motore la lascia stringa."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            '      volume: "1e3"\n'
        )
        assert len(self._errors(provider, yaml)) == 1

    # --- la chiave scritta sulla riga del trattino -------------------------

    def test_chiave_sulla_riga_del_trattino_viene_letta(self, bridge):
        """La fase riconosce `deviation_probability` sulla riga del `- `, e
        deve anche leggerne il valore: prima la riconosceva e poi usciva in
        silenzio, perche' `- deviation_probability:` non e' una chiave nuda.
        Il motore rifiuta `[]`, e la diagnostica taceva."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - deviation_probability: []\n"
            '    stream_id: "a"\n'
            "    duration: 10.0\n"
            '    sample: "a.wav"\n'
        )
        errors = self._errors(provider, yaml)
        assert len(errors) == 1
        assert errors[0].range.start.line == 1

    def test_chiave_sul_trattino_con_corpo_block_style(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - deviation_probability:\n"
            "      volume: ['x']\n"
            '    stream_id: "a"\n'
            "    duration: 10.0\n"
            '    sample: "a.wav"\n'
        )
        errors = self._errors(provider, yaml)
        assert len(errors) == 1
        assert errors[0].range.start.line == 2

    def test_chiave_sul_trattino_con_corpo_valido_tace(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - deviation_probability: 50\n"
            '    stream_id: "a"\n'
            "    duration: 10.0\n"
            '    sample: "a.wav"\n'
        )
        assert self._errors(provider, yaml) == []

    def test_il_blocco_sul_trattino_non_inghiotte_le_chiavi_sorelle(self, bridge):
        """Le chiavi di livello stream che seguono non fanno parte del corpo:
        con `stream_id` dentro il frammento il valore letto sarebbe un altro."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - deviation_probability:\n"
            "      volume: 50\n"
            '    stream_id: "a"\n'
            "    duration: 10.0\n"
            '    sample: "a.wav"\n'
        )
        assert self._errors(provider, yaml) == []

    # --- l'ancoraggio non esce dal blocco ----------------------------------

    def test_flow_style_ancora_alla_chiave_non_a_un_omonima_di_stream(self, bridge):
        """In flow style la chiave interna non ha una riga propria: cercarla
        fino a fine stream la fa combaciare con la chiave omonima di livello
        stream, che e' corretta e non c'entra niente. Senza una riga sua,
        l'ancora resta su `deviation_probability`."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            '    deviation_probability: {volume: [1, 2, "x"]}\n'
            "    volume: -6\n"
        )
        errors = self._errors(provider, yaml)
        assert len(errors) == 1
        assert errors[0].range.start.line == 5

    def test_ancora_alla_chiave_interna_quando_la_riga_c_e(self, bridge):
        """Il caso normale non cambia: in block style la riga esiste."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: ['x']\n"
            "    volume: -6\n"
        )
        assert self._errors(provider, yaml)[0].range.start.line == 6

    def test_chiave_omonima_dopo_il_blocco_non_ruba_l_ancora(self, bridge):
        """La riga giusta e' quella dentro il blocco, non la prima trovata
        scorrendo fino a fine stream."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      pan: ['x']\n"
            "    volume: -6\n"
            "    pan: 0\n"
        )
        assert self._errors(provider, yaml)[0].range.start.line == 6

    # --- le espressioni matematiche ----------------------------------------

    def test_espressione_nella_y_di_un_punto(self, bridge):
        """`Generator._eval_math_expressions` ricorre dentro liste e dict e
        riconverte a numero: il gate vede `[[0, 25], [10, 100]]` e costruisce
        l'envelope. Segnalarlo qui sarebbe un falso positivo su YAML che
        rende."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[0, (50/2)], [10, 100]]\n"
        )
        assert self._errors(provider, yaml) == []

    def test_espressione_nella_x_di_un_punto(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[(5*2), 50], [20, 100]]\n"
        )
        assert self._errors(provider, yaml) == []

    def test_funzione_a_piu_argomenti_nella_y(self, bridge):
        """PGE #309: la virgola fra gli argomenti non spegne l'espressione.
        Fra virgolette, perche' in una flow sequence YAML la virgola nuda
        separerebbe gli elementi."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      pan: [[0, \"(max(0, 10))\"], [10, 100]]\n"
        )
        assert self._errors(provider, yaml) == []

    def test_espressione_dentro_points(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      pan: {points: [[0, (50/2)], [10, 100]]}\n"
        )
        assert self._errors(provider, yaml) == []

    def test_espressione_nella_forma_globale(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability: [[0, (50/2)], [10, 100]]\n"
        )
        assert self._errors(provider, yaml) == []

    def test_espressione_scalare(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: (50/2)\n"
        )
        assert self._errors(provider, yaml) == []

    def test_il_silenzio_e_per_chiave_non_per_blocco(self, bridge):
        """Un'espressione sotto `volume` non rende indecidibile `pan`: sono
        due envelope distinti, e il motore li costruisce separatamente."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[0, (50/2)], [10, 100]]\n"
            "      pan: ['x']\n"
        )
        errors = self._errors(provider, yaml)
        assert len(errors) == 1
        assert errors[0].range.start.line == 7

    def test_stringa_senza_parentesi_resta_un_errore(self, bridge):
        """Il Generator la lascia stringa: il valore è quello scritto."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[0, meta], [10, 100]]\n"
        )
        assert len(self._errors(provider, yaml)) == 1

    # --- chiavi che il motore non consulta (review PR #48, rilievo 2) ------

    def test_chiave_sconosciuta_non_viene_validata(self, bridge):
        """Il motore guarda solo le chiavi dello schema: sotto le altre non
        costruisce niente, quindi non c'è corpo da giudicare."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      chiave_inesistente: []\n"
        )
        assert self._errors(provider, yaml) == []

    def test_chiave_plausibile_ma_non_dello_schema_non_viene_validata(self, bridge):
        """`durations` e `speed_ratio` esistono nel motore, ma non fra le
        chiavi del gate: qui valgono quanto una chiave inventata."""
        provider = DiagnosticProvider(bridge)
        for riga in ("      durations: []\n", "      speed_ratio: 'abc'\n"):
            yaml = _stream_yaml("    deviation_probability:\n" + riga)
            assert self._errors(provider, yaml) == [], riga

    def test_chiave_nota_resta_validata(self, bridge):
        """La regressione: il filtro non deve zittire le chiavi vere."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: []\n"
        )
        assert len(self._errors(provider, yaml)) == 1

    # --- le Y sono probabilita', non valori del parametro (rilievo 3) -----
    #
    # Qui non vale `_errors`: il messaggio da NON vedere è quello dei bound
    # generici, che la chiave `deviation_probability` non la nomina.

    @staticmethod
    def _bounds_errors(provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error
                and 'fuori dai bounds' in d.message]

    def test_scala_percentuale_non_prende_i_bound_del_parametro(self, bridge):
        """La forma che l'hover insegna: 20 e 90 sono probabilità, non
        decibel, e il gate non le confronta mai coi bound di `volume`."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[0, 20], [10, 90]]\n"
        )
        assert self._bounds_errors(provider, yaml) == []

    def test_scala_percentuale_block_style(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume:\n"
            "        - [0, 20]\n"
            "        - [10, 90]\n"
        )
        assert self._bounds_errors(provider, yaml) == []

    def test_il_volume_di_stream_resta_dentro_i_suoi_bound(self, bridge):
        """La regressione: la soppressione è per blocco, e il blocco finisce
        dove finisce."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[0, 20], [10, 90]]\n"
            "    volume: [[0, 20], [10, 90]]\n"
        )
        errors = self._bounds_errors(provider, yaml)
        assert len(errors) == 2
        assert all(e.range.start.line == 7 for e in errors)

    def test_chiave_ignota_accanto_a_una_nota_non_copre_l_errore(self, bridge):
        """La chiave ignota non è un lasciapassare per il blocco."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      chiave_inesistente: []\n"
            "      volume: []\n"
        )
        errors = self._errors(provider, yaml)
        assert len(errors) == 1
        assert "deviation_probability.volume" in errors[0].message


# =============================================================================
# Il minimo di grain.duration è un campione, in ogni unità (review PR #48)
# =============================================================================


class TestGrainDurationMinimoUnCampione:
    """
    Il bound minimo che il motore fa rispettare su `grain.duration` non è
    quello del registro.

    `parse_parameter` passa per `get_parameter_definition(..., output_sr=...)`,
    e per `grain_duration` quella funzione **sostituisce** `min_val` con
    `1/output_sr` — un campione, ~20.8 µs. `output_sr` è una costante globale
    del motore e non una chiave dello YAML, quindi l'override è sempre in
    vigore: lo `0.001` del registro non è mai il minimo applicato.

    Le due unità non-secondi il conto lo facevano già
    (`min_in_unit = (1/output_sr)/factor`); i secondi restavano l'unica unità
    dove il minimo era un altro — cioè l'unica dove la regola che l'hover di
    `duration_unit` documenta («la durata minima è 1 campione in ogni unità»)
    non valeva, e una durata fra un campione e un millisecondo prendeva un
    Error rosso pur rendendo.
    """

    UN_CAMPIONE = 1.0 / 48000

    def _bounds_errors(self, provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error
                and 'grain.duration' in d.message
                and ('fuori range' in d.message or 'fuori dai bounds' in d.message)]

    def test_scalare_sotto_il_minimo_del_registro_ma_sopra_un_campione(self, bridge):
        """`0.0001` s sono 4.8 campioni: il motore li accetta."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    grain:\n      duration: 0.0001\n")
        assert self._bounds_errors(provider, yaml) == []

    def test_scalare_sotto_un_campione_resta_un_errore(self, bridge):
        """Il minimo si è abbassato, non è sparito."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    grain:\n      duration: 0.00002\n")
        errors = self._bounds_errors(provider, yaml)
        assert len(errors) == 1

    def test_envelope_sotto_il_minimo_del_registro_ma_sopra_un_campione(self, bridge):
        """La Y di un envelope segue la stessa regola dello scalare: erano due
        letture separate dei bound, e solo una aveva l'override."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    grain:\n      duration: [[0, 0.0001], [10, 0.05]]\n")
        assert self._bounds_errors(provider, yaml) == []

    def test_envelope_sotto_un_campione_resta_un_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    grain:\n      duration: [[0, 0.00001], [10, 0.05]]\n")
        errors = self._bounds_errors(provider, yaml)
        assert len(errors) == 1

    def test_gli_altri_parametri_tengono_i_bound_del_registro(self, bridge):
        """L'override è per `grain.duration`, non una tolleranza generale."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml("    density: 0.001\n")
        errors = [d for d in provider.get_diagnostics(yaml)
                  if d.severity == DiagnosticSeverity.Error
                  and "'density'" in d.message]
        assert len(errors) == 1

    def test_il_minimo_dichiarato_e_quello_del_motore(self, bridge):
        """Il numero, non solo il comportamento: chi legge il messaggio deve
        poter scrivere quel valore e vederlo accettato."""
        provider = DiagnosticProvider(bridge)
        param = provider._params_by_yaml_path['grain.duration']
        assert param.min_val == self.UN_CAMPIONE
        assert param.max_val == 10.0


# =============================================================================
# I bound nell'unità dichiarata valgono per tutto, non per il solo scalare
# di duration (review PR #48)
# =============================================================================


class TestBoundNellUnitaDichiarata:
    """
    `_scaled_unit_suppressed_lines` toglie ai bound generici le righe di
    `duration` / `duration_range` quando l'unità non è secondi, e ha ragione:
    quei bound sono in secondi e i valori no. Ma toglierle e basta le lasciava
    senza nessun controllo — l'unico rimesso nell'unità era lo scalare di
    `duration`.

    Il motore invece li scala tutti (`_pre_normalize_grain_params` passa su
    `duration` **e** `duration_range`, scalari ed envelope) e poi li valida
    come ogni altro parametro. Restavano fuori tre forme, tutte rifiutate dal
    motore e tutte mute qui: `duration_range`, la Y di un envelope, e lo
    scalare scritto fra virgolette.
    """

    @staticmethod
    def _grain(body: str) -> str:
        return _stream_yaml("    grain:\n" + body)

    def _errors(self, provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error]

    @pytest.fixture
    def bridge_ms(self):
        """Come il bridge comune, più `grain.duration_range`: nel motore è un
        parametro suo, coi bound del range del padre già risolti."""
        raw = {
            'specs': [
                make_raw_spec('grain_duration', 'grain.duration', default=0.05),
                make_raw_spec('grain_duration_range', 'grain.duration_range',
                              default=None),
            ],
            'bounds': {
                'grain_duration': make_raw_bounds(0.001, 10.0),
                'grain_duration_range': make_raw_bounds(0.0, 1.0),
            },
        }
        return SchemaBridge(raw)

    # --- duration_range ---------------------------------------------------

    def test_range_fuori_tetto_in_millisecondi(self, bridge_ms):
        provider = DiagnosticProvider(bridge_ms)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: 50\n"
            "      duration_range: 48000\n"
        )
        errors = [e for e in self._errors(provider, yaml)
                  if 'duration_range' in e.message]
        assert len(errors) == 1
        assert 'millisecondi' in errors[0].message
        assert '1000' in errors[0].message  # il tetto nell'unità, non 1.0s

    def test_range_dentro_il_tetto_tace(self, bridge_ms):
        """4.5 ms di banda su 50: lo YAML dell'issue #36."""
        provider = DiagnosticProvider(bridge_ms)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: 50\n"
            "      duration_range: 4.5\n"
        )
        assert self._errors(provider, yaml) == []

    def test_range_fuori_tetto_in_campioni(self, bridge_ms):
        provider = DiagnosticProvider(bridge_ms)
        yaml = self._grain(
            "      duration_unit: samples\n"
            "      duration: 2400\n"
            "      duration_range: 96000\n"
        )
        errors = [e for e in self._errors(provider, yaml)
                  if 'duration_range' in e.message]
        assert len(errors) == 1
        assert 'campioni' in errors[0].message

    def test_range_envelope_fuori_tetto(self, bridge_ms):
        provider = DiagnosticProvider(bridge_ms)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: 50\n"
            "      duration_range: [[0, 48000], [10, 100]]\n"
        )
        errors = [e for e in self._errors(provider, yaml)
                  if 'duration_range' in e.message]
        assert len(errors) == 1
        assert 'envelope' in errors[0].message

    # --- duration: envelope e scalare quotato ------------------------------

    def test_envelope_di_duration_sopra_il_tetto(self, bridge_ms):
        provider = DiagnosticProvider(bridge_ms)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: [[0, 50000], [10, 100]]\n"
        )
        errors = [e for e in self._errors(provider, yaml)
                  if 'grain.duration' in e.message
                  and 'duration_unit' not in e.message]
        assert len(errors) == 1
        assert '50000' in errors[0].message

    def test_envelope_di_duration_sotto_un_campione(self, bridge_ms):
        provider = DiagnosticProvider(bridge_ms)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: [[0, 0.001], [10, 100]]\n"
        )
        assert len([e for e in self._errors(provider, yaml)
                    if 'grain.duration' in e.message
                    and 'duration_unit' not in e.message]) == 1

    def test_envelope_dentro_i_bound_tace(self, bridge_ms):
        provider = DiagnosticProvider(bridge_ms)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: [[0, 50], [10, 100]]\n"
        )
        assert self._errors(provider, yaml) == []

    def test_scalare_quotato_fuori_tetto(self, bridge_ms):
        """Il `Generator` converte `"50000"` in numero prima del parser: il
        ramo dello scalare grezzo non lo riconosce, questo sì."""
        provider = DiagnosticProvider(bridge_ms)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            '      duration: "50000"\n'
        )
        assert len([e for e in self._errors(provider, yaml)
                    if 'grain.duration' in e.message
                    and 'duration_unit' not in e.message]) == 1

    # --- dove si tace -----------------------------------------------------

    def test_espressione_matematica_non_si_giudica(self, bridge_ms):
        """`(50*1000)` lo valuta il `Generator`, non noi: sul corpo che la
        contiene si tace, come ovunque nel repo."""
        provider = DiagnosticProvider(bridge_ms)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: (50*1000)\n"
        )
        assert [e for e in self._errors(provider, yaml)
                if 'fuori range' in e.message] == []

    def test_in_secondi_restano_i_bound_generici(self, bridge_ms):
        """Senza unità dichiarata non c'è niente da convertire: il controllo
        è quello di sempre, e non deve raddoppiare."""
        provider = DiagnosticProvider(bridge_ms)
        yaml = self._grain("      duration_range: 48\n")
        errors = [e for e in self._errors(provider, yaml)
                  if 'duration_range' in e.message]
        assert len(errors) == 1
        assert 'millisecondi' not in errors[0].message

    def test_senza_bound_del_range_nello_schema_tace(self, bridge):
        """Il bridge comune non dichiara `grain.duration_range`: non sappiamo
        i suoi bound, e non saperli non è un permesso a inventarli."""
        provider = DiagnosticProvider(bridge)
        yaml = self._grain(
            "      duration_unit: milliseconds\n"
            "      duration: 50\n"
            "      duration_range: 48000\n"
        )
        assert [e for e in self._errors(provider, yaml)
                if 'duration_range' in e.message] == []


# =============================================================================
# Distribuzione temporale del ciclo: la coppia (parametro, n_reps) che
# trabocca (PGE #212, issue #45), e il quinto elemento sotto ogni chiave
# =============================================================================

# Il ciclo dell'issue: `ratio: 10` e `n_reps: 400` legittimi da soli, e la
# coppia che non sta in un float.
_CICLO_ISSUE = ("[[[0, 5], [100, 50]], 10.0, 400, 'linear', "
                "{type: geometric, ratio: 10}]")


def _ciclo(n_reps=400, dist="{type: geometric, ratio: 10}",
           pattern="[[0, 5], [100, 50]]", interp="'linear'"):
    return f"[{pattern}, 10.0, {n_reps}, {interp}, {dist}]"


class TestDistribuzioneTemporaleDelCiclo:
    """
    Il motore alza `ParameterBoundError` sulla coppia che trabocca, qualunque
    sia la chiave: la distribuzione non sa sotto quale parametro sta. Qui la
    diagnostica arriva in scrittura, con la stessa aritmetica del motore — e
    quindi con la stessa distinzione fra `ratio: 10` e `ratio: 10.0`.

    Sotto le chiavi che non hanno un controllo dedicato del formato compatto
    (tutte tranne `grain.read_direction` e `deviation_probability`) il quinto
    elemento non era validato affatto: un nome sbagliato sotto `density`
    passava muto. Stessa regola, stessa fase.
    """

    def _errors(self, provider, yaml):
        return [d for d in provider.get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error]

    def _dist_errors(self, provider, yaml):
        return [d for d in self._errors(provider, yaml)
                if 'distribuzione' in d.message]

    def _overflow(self, provider, yaml):
        return [d for d in self._errors(provider, yaml)
                if 'coppia a esplodere' in d.message]

    # --- l'esempio dell'issue ----------------------------------------------

    def test_esempio_dell_issue_e_errore(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(f"    density: {_CICLO_ISSUE}\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert errs[0].range.start.line == 5
        assert "'density'" in errs[0].message
        assert 'ratio=10' in errs[0].message
        assert 'n_reps=400' in errs[0].message

    def test_il_rimedio_e_nel_messaggio(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(f"    density: {_CICLO_ISSUE}\n")
        assert 'avvicina ratio a 1' in self._overflow(provider, yaml)[0].message

    def test_una_sola_diagnostica(self, bridge):
        """Nessun'altra fase dice qualcosa della coppia: un errore, non due."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(f"    density: {_CICLO_ISSUE}\n")
        assert len(self._errors(provider, yaml)) == 1

    # --- la grafia conta ---------------------------------------------------

    def test_ratio_intero_rende_a_309(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(f"    density: {_ciclo(n_reps=309)}\n")
        assert self._dist_errors(provider, yaml) == []

    def test_ratio_float_non_rende_a_309(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density: "
            + _ciclo(n_reps=309, dist="{type: geometric, ratio: 10.0}") + "\n")
        assert len(self._overflow(provider, yaml)) == 1

    @pytest.mark.parametrize('scritto, errore', [
        ('"10"', False),    # il Generator la converte in int
        ('"10.0"', True),   # ... e questa in float
    ])
    def test_stringa_numerica_segue_la_conversione_del_motore(
            self, bridge, scritto, errore):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density: "
            + _ciclo(n_reps=309, dist=f"{{type: geometric, ratio: {scritto}}}")
            + "\n")
        assert bool(self._overflow(provider, yaml)) is errore

    def test_espressione_nel_ciclo_tace(self, bridge):
        """`(5*2)` il motore la valuta prima di costruire: il suo esito non si
        prevede, e sul ciclo intero si tace — nemmeno 'parametro non valido'."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density: "
            + _ciclo(dist="{type: geometric, ratio: (5*2)}") + "\n")
        assert self._dist_errors(provider, yaml) == []

    def test_funzione_a_piu_argomenti_nel_ciclo_tace(self, bridge):
        """PGE #309: `(max(2, 3))` il motore la valuta come `(5*2)`."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density: "
            + _ciclo(dist='{type: geometric, ratio: "(max(2, 3))"}') + "\n")
        assert self._dist_errors(provider, yaml) == []

    def test_la_somma_che_trabocca_e_errore(self, bridge):
        """A 1024 cicli `rate: 0.5` il peso piu' grande sta in un float e la
        somma dei pesi no. Prima di PGE #219 il motore faceva durare zero ogni
        ciclo senza alzare niente; ora rifiuta, e la diagnostica con lui. Un
        ciclo prima rende."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density: "
            + _ciclo(n_reps=1024, dist="{type: exponential, rate: 0.5}") + "\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert 'sum(rate ** -i)' in errs[0].message

        yaml = _stream_yaml(
            "    density: "
            + _ciclo(n_reps=1023, dist="{type: exponential, rate: 0.5}") + "\n")
        assert self._dist_errors(provider, yaml) == []

    def test_un_parametro_nan_e_errore(self, bridge):
        """`.nan` passa i bound dei costruttori (ogni confronto e' falso), e
        il motore lo prende sulla somma dei pesi: qui lo stesso, con la frase
        che accusa il valore e non la coppia."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density: "
            + _ciclo(n_reps=4, dist="{type: power, exponent: .nan}") + "\n")
        errs = self._dist_errors(provider, yaml)
        assert len(errs) == 1
        assert 'exponent=nan non è un numero finito' in errs[0].message
        assert self._overflow(provider, yaml) == []

    # --- le forme dell'envelope -------------------------------------------

    def test_block_style_ancorato_alla_riga_del_ciclo(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density:\n"
            "      - [0, 5]\n"
            f"      - {_CICLO_ISSUE}\n"
        )
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert errs[0].range.start.line == 7

    def test_dict_con_points(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(f"    density: {{points: {_CICLO_ISSUE}}}\n")
        assert len(self._overflow(provider, yaml)) == 1

    def test_due_cicli_il_primo_che_il_motore_incontra(self, bridge):
        """Il motore si ferma al primo ciclo che trabocca: il secondo lo dira'
        quando il primo sara' corretto. Due diagnostiche erano due errori di
        render promessi dove ne arriva uno, e da PGE #211 la distribuzione e'
        un guard di forma come gli altri, nello stesso ordine (fase 20)."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density:\n"
            f"      - {_ciclo(n_reps=400)}\n"
            "      - [[[0, 5], [100, 50]], 20.0, 400, 'linear', "
            "{type: geometric, ratio: 10}]\n"
        )
        righe = sorted(d.range.start.line for d in self._overflow(provider, yaml))
        assert righe == [6]

    def test_il_secondo_ciclo_quando_il_primo_e_corretto(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density:\n"
            f"      - {_ciclo(n_reps=4)}\n"
            "      - [[[0, 5], [100, 50]], 20.0, 400, 'linear', "
            "{type: geometric, ratio: 10}]\n"
        )
        righe = sorted(d.range.start.line for d in self._overflow(provider, yaml))
        assert righe == [7]

    # --- il quinto elemento sotto le chiavi generiche -----------------------

    def test_nome_sconosciuto_sotto_density(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(f"    density: {_ciclo(dist='bogus')}\n")
        errs = self._dist_errors(provider, yaml)
        assert len(errs) == 1
        assert 'elenco chiuso' in errs[0].message

    def test_parametri_non_validi_sotto_density(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density: "
            + _ciclo(dist="{type: geometric, ratio: 0}") + "\n")
        errs = self._dist_errors(provider, yaml)
        assert len(errs) == 1
        assert "'geometric'" in errs[0].message

    def test_ciclo_valido_tace(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    density: " + _ciclo(n_reps=4) + "\n")
        assert self._errors(provider, yaml) == []

    def test_chiave_che_il_motore_non_costruisce_tace(self, bridge):
        """Una chiave che non diventa envelope non ha un ciclo da espandere."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(f"    appunti: {_CICLO_ISSUE}\n")
        assert self._dist_errors(provider, yaml) == []

    # --- le altre chiavi che il motore costruisce come envelope -------------

    def test_blocco_grain(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    grain:\n"
            "      duration: "
            + _ciclo(pattern="[[0, 0.01], [100, 0.05]]") + "\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert "'grain.duration'" in errs[0].message

    def test_blocco_pitch(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    pitch:\n"
            "      semitones: "
            + _ciclo(pattern="[[0, 0], [100, 12]]") + "\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert "'pitch.semitones'" in errs[0].message

    def test_edo_non_e_un_envelope(self, bridge):
        """`edo: N` sono le divisioni dell'ottava; il valore sta in `value`."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    pitch:\n"
            "      edo: 31\n"
            "      value: " + _ciclo(pattern="[[0, 0], [100, 12]]") + "\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert "'pitch.value'" in errs[0].message

    def test_voices_num_voices(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    voices:\n"
            "      num_voices: " + _ciclo(pattern="[[0, 1], [100, 4]]") + "\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert "'voices.num_voices'" in errs[0].message

    def test_voices_kwarg_della_strategy(self, bridge):
        """Ogni kwarg envelope-like diventa un `Envelope` prima che la strategy
        sia costruita (`_parse_strategy_kwarg`)."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    voices:\n"
            "      num_voices: 2\n"
            "      pan:\n"
            "        strategy: step\n"
            "        step: " + _ciclo(pattern="[[0, 0], [100, 90]]") + "\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert "'voices.pan.step'" in errs[0].message

    def test_voices_progression_non_e_un_envelope(self, bridge):
        """`progression` e' strutturale in `chord_progression`: il motore la
        estrae prima di convertire i kwarg."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    voices:\n"
            "      num_voices: 3\n"
            "      pitch:\n"
            "        strategy: chord_progression\n"
            "        progression: " + _ciclo(pattern="[[0, 0], [100, 4]]") + "\n")
        assert self._overflow(provider, yaml) == []

    def test_curva_della_transizione_di_finestra(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    grain:\n"
            "      envelope:\n"
            "        from: hanning\n"
            "        to: expodec\n"
            "        curve: " + _ciclo(pattern="[[0, 0], [100, 1]]") + "\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert "'grain.envelope.curve'" in errs[0].message

    def test_curva_senza_transizione_non_e_costruita(self, bridge):
        """Senza `states` o `from`/`to` il motore non legge `curve`."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    grain:\n"
            "      envelope:\n"
            "        curve: " + _ciclo(pattern="[[0, 0], [100, 1]]") + "\n")
        assert self._overflow(provider, yaml) == []

    # --- le chiavi che il motore non costruisce, pur essendo dello schema ---

    def test_reverse_non_e_mai_un_envelope(self, rd_bridge):
        """`grain.reverse` il motore la vuole vuota (`Stream._init_grain_reverse`)
        e rifiuta qualunque valore prima di costruire alcunche': un ciclo li'
        non si espande mai, e «riduci n_reps» manderebbe a correggere la cosa
        sbagliata."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = _stream_yaml(
            "    grain:\n"
            "      reverse: "
            + _ciclo(pattern="[[0, 0], [100, 1]]") + "\n")
        assert self._dist_errors(provider, yaml) == []

    def test_il_perdente_del_gruppo_esclusivo_tace(self, bridge):
        """Con `fill_factor` e `density` insieme il motore costruisce solo
        `fill_factor` (`ExclusiveGroupSelector`): `density` resta nello YAML e
        non diventa mai un envelope. Il motore rende, e il gruppo lo dice gia'
        un Warning; un Error qui sarebbe piu' severo del motore."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    fill_factor: 2\n"
            f"    density: {_CICLO_ISSUE}\n")
        assert self._dist_errors(provider, yaml) == []

    def test_il_vincitore_del_gruppo_esclusivo_parla(self, bridge):
        """Il vincitore e' quello che il motore costruisce: la sua coppia
        trabocca come se fosse solo."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    fill_factor: "
            + _ciclo(pattern="[[0, 1], [100, 2]]") + "\n"
            "    density: 50\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert "'fill_factor'" in errs[0].message

    def test_il_perdente_si_decide_per_presenza_non_per_valore(self, bridge):
        """Per il motore una chiave scritta e vuota e' specificata
        (`_is_specified`): `fill_factor:` da solo basta a scartare `density`."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    fill_factor:\n"
            f"    density: {_CICLO_ISSUE}\n")
        assert self._dist_errors(provider, yaml) == []

    def test_il_gruppo_e_per_stream(self, bridge):
        """`fill_factor` in un altro stream non scarta niente qui."""
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    fill_factor: 2\n"
            "  - stream_id: s2\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            f"    density: {_CICLO_ISSUE}\n"
        )
        assert [d.range.start.line for d in self._overflow(provider, yaml)] \
            == [10]

    # --- le chiavi con un controllo dedicato ---------------------------------

    def test_deviation_probability_per_parametro(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: " + _ciclo(pattern="[[0, 50], [100, 100]]") + "\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert 'deviation_probability.volume' in errs[0].message
        assert errs[0].range.start.line == 6

    def test_deviation_probability_chiave_non_consultata_tace(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      appunti: " + _ciclo(pattern="[[0, 50], [100, 100]]") + "\n")
        assert self._overflow(provider, yaml) == []

    def test_read_direction(self, rd_bridge):
        provider = DiagnosticProvider(rd_bridge)
        yaml = _stream_yaml(
            "    grain:\n"
            "      read_direction: "
            + _ciclo(pattern="[[0, 1], [100, -1]]", interp="'step'") + "\n")
        errs = self._overflow(provider, yaml)
        assert len(errs) == 1
        assert 'read_direction' in errs[0].message

    def test_read_direction_prima_il_corpo_poi_la_coppia(self, rd_bridge):
        """Il motore valida tutto il corpo di `read_direction` prima di
        costruire l'envelope, e l'overflow nasce nella costruzione: con un
        verso sbagliato più avanti nella lista, l'errore che vede per primo è
        quello."""
        provider = DiagnosticProvider(rd_bridge)
        yaml = _stream_yaml(
            "    grain:\n"
            "      read_direction:\n"
            "        - " + _ciclo(pattern="[[0, 1], [100, -1]]",
                                  interp="'step'") + "\n"
            "        - [20, 0.5]\n")
        errs = [d for d in self._errors(provider, yaml)
                if 'read_direction' in d.message]
        assert len(errs) == 1
        assert '0.5' in errs[0].message
        assert 'coppia' not in errs[0].message

    def test_chiave_duplicata_vale_l_ultima(self, bridge):
        """PyYAML tiene l'ultima occorrenza, e il motore legge quella: la prima
        non viene mai costruita. Il doppione lo segnala gia' un'altra fase."""
        provider = DiagnosticProvider(bridge)
        yaml = _stream_yaml(
            f"    density: {_CICLO_ISSUE}\n"
            "    density: 50\n")
        assert self._overflow(provider, yaml) == []

    # --- tolleranza ---------------------------------------------------------

    def test_stream_illeggibile_non_spegne_gli_altri(self, bridge):
        provider = DiagnosticProvider(bridge)
        yaml = (
            "streams:\n"
            "  - stream_id: s1\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            "    density: [[[0, 5], [100, 50]], 10.0,\n"
            "  - stream_id: s2\n"
            "    onset: 0.0\n"
            "    duration: 10.0\n"
            "    sample: f.wav\n"
            f"    density: {_CICLO_ISSUE}\n"
        )
        errs = self._overflow(provider, yaml)
        assert [d.range.start.line for d in errs] == [10]


# =============================================================================
# density senza tetto (PGE #272, PGE-ls #51)
# =============================================================================

def _bounds_errors(diags):
    """I diagnostici dei bound generici, scalari ed envelope."""
    return [d for d in diags
            if d.severity == DiagnosticSeverity.Error
            and ('fuori range' in d.message or 'fuori dai bounds' in d.message)]


def _density_stream(body: str) -> str:
    return (
        "streams:\n"
        "  - stream_id: s1\n"
        "    onset: 0.0\n"
        "    duration: 10.0\n"
        "    sample: f.wav\n"
        + body
    )


class TestDensitySenzaTetto:
    """`max_val=None` e' «illimitato verso l'alto», non «bounds sconosciuti».

    Il pavimento resta un errore vero — l'inter-onset e' `1.0 / density` — e
    deve continuare a esserlo anche adesso che il tetto e' caduto. Prima i
    lettori chiedevano entrambi gli estremi con lo stesso `and`, e con il
    tetto spariva anche il pavimento.
    """

    def test_zero_e_sotto_il_pavimento(self, bridge):
        diags = DiagnosticProvider(bridge).get_diagnostics(
            _density_stream("    density: 0\n"))
        errs = _bounds_errors(diags)
        assert [d.range.start.line for d in errs] == [5]
        assert '≥ 0.01' in errs[0].message
        assert 'None' not in errs[0].message

    def test_negativo_e_sotto_il_pavimento(self, bridge):
        diags = DiagnosticProvider(bridge).get_diagnostics(
            _density_stream("    density: -5\n"))
        assert len(_bounds_errors(diags)) == 1

    def test_nessun_valore_sfora_un_tetto_che_non_c_e(self, bridge):
        """50000 era un errore contro il vecchio tetto; ora il motore lo rende
        (e ne parla sul clip log sopra DENSITY_NOTICE_THRESHOLD)."""
        diags = DiagnosticProvider(bridge).get_diagnostics(
            _density_stream("    density: 50000\n"))
        assert _bounds_errors(diags) == []

    def test_envelope_block_style_sotto_il_pavimento(self, bridge):
        diags = DiagnosticProvider(bridge).get_diagnostics(_density_stream(
            "    density:\n"
            "      - [0.0, 100.0]\n"
            "      - [5.0, 50000.0]\n"
            "      - [10.0, 0.0]\n"))
        errs = _bounds_errors(diags)
        assert [d.range.start.line for d in errs] == [8]
        assert '≥ 0.01' in errs[0].message

    def test_envelope_inline_sotto_il_pavimento(self, bridge):
        diags = DiagnosticProvider(bridge).get_diagnostics(_density_stream(
            "    density: [[0, 0], [5, 9000]]\n"))
        errs = _bounds_errors(diags)
        assert len(errs) == 1
        assert 'Valore envelope 0' in errs[0].message

    def test_envelope_inline_sopra_il_vecchio_tetto_e_valido(self, bridge):
        diags = DiagnosticProvider(bridge).get_diagnostics(_density_stream(
            "    density: [[0, 10], [5, 9000]]\n"))
        assert _bounds_errors(diags) == []


@pytest.fixture
def loop_bridge():
    """I `loop_*` hanno `max_val=None` da sempre: il tetto vero e' la durata
    del sample, passata dinamicamente dal motore."""
    raw = {
        'specs': [
            make_raw_spec('density', 'density', default=None),
            make_raw_spec('loop_start', 'pointer.loop_start', default=None),
            make_raw_spec('loop_end', 'pointer.loop_end', default=None,
                          exclusive_group='loop_bounds', group_priority=1),
            make_raw_spec('loop_dur', 'pointer.loop_dur', default=None,
                          exclusive_group='loop_bounds', group_priority=99),
        ],
        'bounds': {
            'density': make_raw_bounds(0.01, None),
            'loop_start': make_raw_bounds(0, None),
            'loop_end': make_raw_bounds(0.0, None),
            'loop_dur': make_raw_bounds(0.005, None),
        },
    }
    return SchemaBridge(raw)


class TestLoopRestanoAllaFase9:
    """Accendere il pavimento senza tetto non deve toccare i `loop_*`.

    I loro bounds del registro valgono DOPO che `loop_unit` li ha riscalati
    (`_pre_normalize_loop_params`): il `0.005` di `loop_dur` e' in secondi.
    Li misura la fase 9, che l'unita' la conosce. Il loro silenzio nei bound
    generici prima lo dava per caso `max_val=None`; ora e' dichiarato.
    """

    def test_loop_dur_normalized_sotto_0_005_e_valido(self, loop_bridge):
        diags = DiagnosticProvider(loop_bridge).get_diagnostics(_density_stream(
            "    pointer:\n"
            "      loop_unit: normalized\n"
            "      loop_start: 0.1\n"
            "      loop_dur: 0.003\n"))
        assert [d for d in diags if d.severity == DiagnosticSeverity.Error] == []

    def test_loop_dur_envelope_normalized_e_valido(self, loop_bridge):
        diags = DiagnosticProvider(loop_bridge).get_diagnostics(_density_stream(
            "    pointer:\n"
            "      loop_unit: normalized\n"
            "      loop_start: 0.1\n"
            "      loop_dur:\n"
            "        - [0.0, 0.003]\n"
            "        - [10.0, 0.5]\n"))
        assert _bounds_errors(diags) == []

    def test_loop_start_negativo_un_errore_solo(self, loop_bridge):
        """Quello della fase 9: il generico non ci aggiunge un doppione."""
        diags = DiagnosticProvider(loop_bridge).get_diagnostics(_density_stream(
            "    pointer:\n"
            "      loop_start: -1\n"
            "      loop_dur: 1.0\n"))
        errs = [d for d in diags if d.severity == DiagnosticSeverity.Error
                and d.range.start.line == 6]
        assert len(errs) == 1
        assert 'fuori range' not in errs[0].message


class TestVoicesRawBoundsSenzaTetto:
    """Il check scalare di `voices.num_voices`/`scatter` legge i raw bounds.

    Con `max_val=None` confrontava `val > None`: un TypeError che
    `get_diagnostics` inghiotte restituendo `[]`, cioe' TUTTA la diagnostica
    del documento spenta, non solo quella riga.
    """

    @pytest.fixture
    def voices_bridge(self):
        raw = {
            'specs': [make_raw_spec('density', 'density', default=None)],
            'bounds': {
                'density': make_raw_bounds(0.01, None),
                'num_voices': make_raw_bounds(1, None),
            },
        }
        return SchemaBridge(raw)

    def test_pavimento_misurato_e_il_resto_sopravvive(self, voices_bridge):
        diags = DiagnosticProvider(voices_bridge).get_diagnostics(_density_stream(
            "    density: -5\n"
            "    voices:\n"
            "      num_voices: 0\n"))
        linee = {d.range.start.line for d in diags
                 if d.severity == DiagnosticSeverity.Error}
        assert {5, 7} <= linee
        voce = next(d for d in diags if d.range.start.line == 7)
        assert '≥ 1' in voce.message and 'None' not in voce.message

    def test_nessun_tetto_da_sforare(self, voices_bridge):
        diags = DiagnosticProvider(voices_bridge).get_diagnostics(_density_stream(
            "    voices:\n"
            "      num_voices: 500\n"))
        assert [d for d in diags if d.severity == DiagnosticSeverity.Error
                and 'num_voices' in d.message] == []


# =============================================================================
# voices.num_voices / voices.scatter come envelope (issue #59)
# =============================================================================
#
# Le due chiavi hanno i bound in `GRANULAR_PARAMETERS` e nessuno
# `ParameterSpec`, quindi non diventano un `ParameterInfo`: prima di #59 il
# loro dominio lo leggeva solo un ramo di `_check_voice_strategies` che faceva
# `float(val_str)` e su un envelope passava oltre in silenzio. Il motore le
# passa (`VoicesController`, dalla PGE #284) a `parse_parameter` come ogni altro parametro, e in `strict` un
# breakpoint fuori bound alza `ParameterBoundError`: lo stesso valore dava un
# Error da scalare, niente da envelope, e un render che non partiva.
#
# Il corpus e' la tabella della issue piu' le grafie che il builder costruisce
# (`GRAFIE_ISSUE_58`, un livello piu' in dentro). La parita' col motore sta in
# `test_pge_parity.test_voices_envelope_bounds_mirror_matches_engine`, che lo
# rilegge da qui perche' le due non divergano.
#
#   (id, yaml_path, corpo sotto lo stream con `{y}`, Y fuori, Y dentro,
#    riga 0-based dove sta la Y)

GRAFIE_ISSUE_59 = [
    # la tabella della issue
    ('num_voices lista inline, sotto il pavimento', 'voices.num_voices',
     "    voices:\n      num_voices: [[0, {y}], [10, 4]]\n", 0, 1, 6),
    ('num_voices lista inline, sopra il tetto', 'voices.num_voices',
     "    voices:\n      num_voices: [[0, 1], [10, {y}]]\n", 999, 256, 6),
    ('num_voices a blocchi', 'voices.num_voices',
     "    voices:\n      num_voices:\n"
     "        - [0, {y}]\n        - [10, 4]\n", 0, 1, 7),
    ('scatter lista inline, sopra il tetto', 'voices.scatter',
     "    voices:\n      scatter: [[0, 0], [10, {y}]]\n", 5, 1, 6),
    ('scatter lista inline, sotto il pavimento', 'voices.scatter',
     "    voices:\n      scatter: [[0, {y}], [10, 0.5]]\n", -1, 0, 6),
    # le altre grafie del builder, un livello piu' in dentro di #58
    ('num_voices dict type/points', 'voices.num_voices',
     "    voices:\n"
     "      num_voices: {{type: linear, points: [[0, {y}], [10, 4]]}}\n",
     0, 1, 6),
    ('num_voices ciclo compatto', 'voices.num_voices',
     "    voices:\n      num_voices: [[[0, 1], [100, {y}]], 10, 3]\n",
     999, 4, 6),
    ('num_voices breakpoint dict', 'voices.num_voices',
     "    voices:\n      num_voices: [{{t: 0, v: {y}}}, {{t: 10, v: 4}}]\n",
     0, 1, 6),
    ('num_voices interp per punto', 'voices.num_voices',
     "    voices:\n      num_voices: [[0, {y}, step], [10, 4]]\n", 0, 1, 6),
    ('scatter a blocchi', 'voices.scatter',
     "    voices:\n      scatter:\n"
     "        - [0, {y}]\n        - [10, 0.5]\n", 5, 1, 7),
    ('scatter bp group nudo', 'voices.scatter',
     "    voices:\n      scatter: [[[0, 0], [10, {y}]], cubic]\n", 9, 1, 6),
    ('scatter dict a blocchi', 'voices.scatter',
     "    voices:\n      scatter:\n        type: step\n        points:\n"
     "          - [0, 0]\n          - [10, {y}]\n", 7, 1, 10),
    # le stringhe numeriche le converte il Generator, prima del parser
    ('scatter stringa numerica', 'voices.scatter',
     "    voices:\n      scatter: [[0, \"{y}\"], [10, 0.5]]\n", 5, 1, 6),
]

# Gli scalari della tabella: la meta' che parlava gia', e che deve continuare
# a parlare una volta sola.
#   (id, yaml_path, corpo con `{y}`, Y fuori, Y dentro)
SCALARI_ISSUE_59 = [
    ('num_voices: 0', 'voices.num_voices',
     "    voices:\n      num_voices: {y}\n", 0, 4),
    ('num_voices sopra il tetto', 'voices.num_voices',
     "    voices:\n      num_voices: {y}\n", 300, 256),
    ('scatter: 5', 'voices.scatter',
     "    voices:\n      scatter: {y}\n", 5, 1),
    ('scatter negativo', 'voices.scatter',
     "    voices:\n      scatter: {y}\n", -1, 0),
]


@pytest.fixture
def voices_env_bridge():
    """I bound veri delle due chiavi, che nel motore stanno in
    `GRANULAR_PARAMETERS` e in nessuno spec. La parita' li rilegge dal vivo."""
    return SchemaBridge({
        'specs': [make_raw_spec('density', 'density', default=None)],
        'bounds': {
            'density':    make_raw_bounds(0.01, None),
            'num_voices': make_raw_bounds(1.0, 256.0,
                                          variation_mode='quantized'),
            'scatter':    make_raw_bounds(0.0, 1.0),
        },
    })


def _voices_stream(body: str) -> str:
    return ("streams:\n  - stream_id: s1\n    onset: 0.0\n"
            "    duration: 10.0\n    sample: f.wav\n" + body)


class TestVoicesEnvelopeBounds:
    """Le Y degli envelope di `num_voices` e `scatter`, in ogni grafia."""

    @pytest.mark.parametrize('caso,path,corpo,y_fuori,y_dentro,riga',
                             GRAFIE_ISSUE_59,
                             ids=[g[0] for g in GRAFIE_ISSUE_59])
    def test_y_fuori_bounds_segnalata(self, voices_env_bridge, caso, path,
                                      corpo, y_fuori, y_dentro, riga):
        diags = DiagnosticProvider(voices_env_bridge).get_diagnostics(
            _voices_stream(corpo.format(y=y_fuori)))
        errs = _envelope_bounds_errors(diags)
        assert len(errs) == 1, errs
        assert f"'{path}'" in errs[0].message

    @pytest.mark.parametrize('caso,path,corpo,y_fuori,y_dentro,riga',
                             GRAFIE_ISSUE_59,
                             ids=[g[0] for g in GRAFIE_ISSUE_59])
    def test_ancorata_alla_riga_della_y(self, voices_env_bridge, caso, path,
                                        corpo, y_fuori, y_dentro, riga):
        diags = DiagnosticProvider(voices_env_bridge).get_diagnostics(
            _voices_stream(corpo.format(y=y_fuori)))
        errs = _envelope_bounds_errors(diags)
        assert [d.range.start.line for d in errs] == [riga]

    @pytest.mark.parametrize('caso,path,corpo,y_fuori,y_dentro,riga',
                             GRAFIE_ISSUE_59,
                             ids=[g[0] for g in GRAFIE_ISSUE_59])
    def test_y_dentro_i_bounds_tace(self, voices_env_bridge, caso, path,
                                    corpo, y_fuori, y_dentro, riga):
        """Il gemello valido: la grafia da sola non e' un errore, e il bordo
        del dominio (256 voci, scatter 1) sta dentro."""
        diags = DiagnosticProvider(voices_env_bridge).get_diagnostics(
            _voices_stream(corpo.format(y=y_dentro)))
        assert _envelope_bounds_errors(diags) == []

    def test_il_messaggio_e_quello_degli_altri_envelope(self,
                                                        voices_env_bridge):
        diags = DiagnosticProvider(voices_env_bridge).get_diagnostics(
            _voices_stream("    voices:\n      scatter: [[0, 0], [10, 5]]\n"))
        errs = _envelope_bounds_errors(diags)
        assert len(errs) == 1
        assert errs[0].message == (
            "Valore envelope 5 fuori dai bounds del parametro "
            "'voices.scatter': [0.0, 1.0].")

    def test_ogni_y_fuori_ha_il_suo_errore_sulla_sua_riga(self,
                                                          voices_env_bridge):
        """La grafia a blocchi della tabella, con tutte e due le Y fuori."""
        diags = DiagnosticProvider(voices_env_bridge).get_diagnostics(
            _voices_stream("    voices:\n      num_voices:\n"
                           "        - [0, 0]\n        - [10, 999]\n"))
        errs = _envelope_bounds_errors(diags)
        assert [d.range.start.line for d in errs] == [7, 8]

    def test_i_kwarg_della_strategy_non_si_spengono(self, voices_env_bridge):
        """Le due chiavi convivono con il resto del blocco voices."""
        diags = DiagnosticProvider(voices_env_bridge).get_diagnostics(
            _voices_stream("    voices:\n"
                           "      num_voices: [[0, 0], [10, 4]]\n"
                           "      pan:\n"
                           "        strategy: range\n"
                           "        spread: 0.5\n"))
        errs = _envelope_bounds_errors(diags)
        assert [d.range.start.line for d in errs] == [6]

    def test_anche_in_modalita_snapshot(self, voices_env_bridge, tmp_path):
        """I bound delle due chiavi viaggiano in `extra_bounds`: senza quel
        giro l'envelope tornerebbe muto solo nell'estensione pacchettizzata,
        che e' la modalita' in cui il language server gira davvero."""
        path = tmp_path / 'snap.json'
        path.write_text(voices_env_bridge.generate_snapshot())
        diags = DiagnosticProvider(
            SchemaBridge.from_snapshot(str(path))).get_diagnostics(
            _voices_stream("    voices:\n      scatter: [[0, 0], [10, 5]]\n"))
        errs = _envelope_bounds_errors(diags)
        assert len(errs) == 1
        assert "'voices.scatter'" in errs[0].message


class TestVoicesScalariUnaVoltaSola:
    """Lo scalare passa dalla stessa mappa, quindi parla ancora — e una volta.

    Il ramo dedicato in `_check_voice_strategies` leggeva il registro una
    terza volta: lasciato dov'era, l'aggiunta delle due chiavi a
    `self._value_domains` avrebbe messo due Error sulla stessa riga per lo
    stesso sbaglio.
    """

    @pytest.mark.parametrize('caso,path,corpo,y_fuori,y_dentro',
                             SCALARI_ISSUE_59,
                             ids=[s[0] for s in SCALARI_ISSUE_59])
    def test_un_errore_solo(self, voices_env_bridge, caso, path, corpo,
                            y_fuori, y_dentro):
        diags = DiagnosticProvider(voices_env_bridge).get_diagnostics(
            _voices_stream(corpo.format(y=y_fuori)))
        errs = [d for d in diags if d.severity == DiagnosticSeverity.Error
                and path in d.message]
        assert len(errs) == 1, [d.message for d in errs]
        assert errs[0].range.start.line == 6
        assert 'fuori range' in errs[0].message

    @pytest.mark.parametrize('caso,path,corpo,y_fuori,y_dentro',
                             SCALARI_ISSUE_59,
                             ids=[s[0] for s in SCALARI_ISSUE_59])
    def test_dentro_tace(self, voices_env_bridge, caso, path, corpo, y_fuori,
                         y_dentro):
        diags = DiagnosticProvider(voices_env_bridge).get_diagnostics(
            _voices_stream(corpo.format(y=y_dentro)))
        assert [d for d in diags if d.severity == DiagnosticSeverity.Error
                and path in d.message] == []

    @pytest.mark.parametrize('scritto', [
        "      scatter: 5\n",
        "      scatter: [[0, 0], [10, 5]]\n",
        "      scatter: {type: step, points: [[0, 0], [10, 5]]}\n",
    ], ids=['scalare', 'envelope', 'dict'])
    def test_lo_stesso_valore_parla_in_ogni_grafia(self, voices_env_bridge,
                                                   scritto):
        """Il cuore della issue: `5` non e' uno scatter, come lo si scriva."""
        diags = DiagnosticProvider(voices_env_bridge).get_diagnostics(
            _voices_stream("    voices:\n" + scritto))
        errs = [d for d in diags if d.severity == DiagnosticSeverity.Error
                and 'voices.scatter' in d.message]
        assert len(errs) == 1, [d.message for d in errs]
        assert '[0.0, 1.0]' in errs[0].message

    def test_una_stringa_non_e_un_valore_fuori_bounds(self,
                                                      voices_env_bridge):
        """Il motore la rifiuta per la forma (`InvalidParameterError`), non
        per un bound: dire «fuori range» manderebbe a correggere l'altra
        cosa."""
        diags = DiagnosticProvider(voices_env_bridge).get_diagnostics(
            _voices_stream("    voices:\n      num_voices: quattro\n"))
        assert [d for d in diags if 'fuori' in d.message] == []


# =============================================================================
# La forma dell'envelope sotto ogni chiave (PGE #211, #288) — fase 20
# =============================================================================

@pytest.fixture
def shape_bridge():
    """Le chiavi di primo livello e dei blocchi che la tabella del motore
    percorre; pitch, voices e la curva della finestra non passano dal bridge."""
    raw = {
        'specs': [
            make_raw_spec('density', 'density', default=None),
            make_raw_spec('volume', 'volume', default=0.0),
            make_raw_spec('grain_duration', 'grain.duration', default=0.05),
            make_raw_spec('grain_duration_range', 'grain.duration_range',
                          default=0.0),
            make_raw_spec('speed_ratio', 'pointer.speed_ratio', default=1.0),
        ],
        'bounds': {
            'density': make_raw_bounds(0.01, None),
            'volume': make_raw_bounds(-120.0, 12.0),
            'grain_duration': make_raw_bounds(0.001, 10.0),
            'grain_duration_range': make_raw_bounds(0.0, 10.0),
            'speed_ratio': make_raw_bounds(-100.0, 100.0),
        },
    }
    return SchemaBridge(raw)


def _flow(value) -> str:
    """Il corpo in flow YAML: JSON lo e', `true` compreso."""
    import json
    return json.dumps(value)


# Ogni riga: come si scrive il corpo sotto la chiave (indent 4), una y legale.
_CHIAVI_FORMA = {
    'density': (lambda c: f"    density: {c}\n", 10),
    'volume': (lambda c: f"    volume: {c}\n", -6),
    'grain.duration': (
        lambda c: f"    grain:\n      duration: {c}\n", 0.05),
    'grain.duration_range': (
        lambda c: f"    grain:\n      duration_range: {c}\n", 0.01),
    'pointer.speed_ratio': (
        lambda c: f"    pointer:\n      speed_ratio: {c}\n", 1),
    'pitch.semitones': (
        lambda c: f"    pitch:\n      semitones: {c}\n", 0),
    'voices.num_voices': (
        lambda c: f"    voices:\n      num_voices: {c}\n", 2),
    'voices.scatter': (
        lambda c: f"    voices:\n      num_voices: 2\n      scatter: {c}\n",
        0.5),
    'voices.pan.step': (
        lambda c: ("    voices:\n      num_voices: 2\n      pan:\n"
                   f"        strategy: step\n        step: {c}\n"), 10),
    'grain.envelope.curve': (
        lambda c: ("    grain:\n      envelope:\n        from: hanning\n"
                   f"        to: bartlett\n        curve: {c}\n"), 0.5),
}


def _corpi_forma(y):
    """La tabella di #211 (tests/core/test_stream_guard_di_forma.py nel
    motore), piu' i corpi che #288 ha portato sotto il builder."""
    pat = [[0, y], [100, y]]
    return {
        'bp_group_un_punto': [[[[0, y]], 'linear'], [1.0, y]],
        'n_reps_zero': [pat, 1.0, 0],
        'n_reps_oltre_il_tetto': [pat, 1.0, 100_001],
        'n_reps_booleano': [pat, 1.0, True],
        'end_time_booleano': [pat, True, 2],
        'x_oltre_cento': [[[0, y], [150, y]], 1.0, 2],
        'x_indietro': [[[100, y], [0, y]], 1.0, 2],
        'y_non_numerica': [[[0, 'a'], [100, y]], 1.0, 2],
        'y_booleana': [[[0, True], [100, y]], 1.0, 2],
        'distribuzione_ignota': [pat, 1.0, 2, 'linear', 'banana'],
        'interp_per_punto_ignoto': [[0, y, 'banana'], [1.0, y]],
        'dict_senza_points': {'type': 'linear'},
        'dict_points_null': {'points': None},
        'dict_type_ignoto': {'type': 'banana', 'points': [[0, y], [1, y]]},
        'dict_vuoto': {'points': []},
        'lista_vuota': [],
        'slot_interp_ignoto': [pat, 1.0, True, 'cubicc'],
        'elemento_sconosciuto': [[0, y], [1, y], 'cycle'],
    }


def _shape_errors(provider, yaml, campo):
    return [d for d in provider.get_diagnostics(yaml)
            if d.severity == DiagnosticSeverity.Error
            and d.message.startswith(f"'{campo}':")
            and 'non è ammesso' in d.message]


class TestFormaEnvelopeSottoOgniChiave:
    """
    Da PGE #211 i guard di forma valgono sotto ogni chiave che il motore
    costruisce come envelope, non solo sotto `grain.read_direction`: qui erano
    un falso verde. La tabella e' quella del motore, chiave per chiave.
    """

    @pytest.mark.parametrize('difetto', list(_corpi_forma(0)))
    @pytest.mark.parametrize('campo', list(_CHIAVI_FORMA))
    def test_un_errore_che_nomina_la_chiave(self, shape_bridge, campo,
                                            difetto):
        scrivi, y = _CHIAVI_FORMA[campo]
        corpo = _corpi_forma(y)[difetto]
        if campo == 'voices.pan.step' and difetto == 'lista_vuota':
            pytest.skip("[] sotto un kwarg non e' un envelope: lo dice "
                        "test_kwarg_che_non_e_un_envelope")
        yaml = _stream_yaml(scrivi(_flow(corpo)))
        errs = _shape_errors(DiagnosticProvider(shape_bridge), yaml, campo)
        assert len(errs) == 1, [d.message for d in errs]

    @pytest.mark.parametrize('campo', list(_CHIAVI_FORMA))
    def test_il_corpo_ben_formato_resta_valido(self, shape_bridge, campo):
        """La controprova: la stessa forma, scritta bene, tace."""
        scrivi, y = _CHIAVI_FORMA[campo]
        corpo = [[[0, y], [50, y], [100, y]], 1.0, 2, 'linear',
                 'exponential']
        yaml = _stream_yaml(scrivi(_flow(corpo)))
        assert _shape_errors(DiagnosticProvider(shape_bridge), yaml,
                             campo) == []

    @pytest.mark.parametrize('corpo', [
        {'type': 'Step', 'points': [[0, 1], [1, 2]]},
        {'type': ' cubic ', 'points': [[0, 1], [1, 2]]},
        [[[0, 1], [100, 2]], 1.0, 2, 'Step'],
        [[[0, 1], [100, 2]], 1.0, 2, ''],
    ])
    def test_la_factory_non_bada_a_maiuscole_e_spazi(self, shape_bridge,
                                                     corpo):
        """Uno specchio scritto alla lettera darebbe un falso rosso qui: la
        factory del motore legge `Step` e ' cubic ' (PGE #299)."""
        yaml = _stream_yaml(f"    density: {_flow(corpo)}\n")
        assert _shape_errors(DiagnosticProvider(shape_bridge), yaml,
                             'density') == []

    def test_l_ancora_e_la_riga_dell_elemento(self, shape_bridge):
        yaml = _stream_yaml(
            "    density:\n"
            "      - [0, 10]\n"
            "      - [[[0, 10]], linear]\n"
            "      - [1.0, 10]\n"
        )
        errs = _shape_errors(DiagnosticProvider(shape_bridge), yaml,
                             'density')
        assert [d.range.start.line for d in errs] == [7]
        assert 'almeno 2 punti' in errs[0].message

    def test_l_ancora_e_la_riga_dello_slot(self, shape_bridge):
        yaml = _stream_yaml(
            "    density:\n"
            "      type: banana\n"
            "      points: [[0, 10], [1, 10]]\n"
        )
        errs = _shape_errors(DiagnosticProvider(shape_bridge), yaml,
                             'density')
        assert [d.range.start.line for d in errs] == [6]

    def test_un_errore_per_chiave_il_primo(self, shape_bridge):
        """Il motore si ferma al primo guard: un `n_reps` zero prima di una
        distribuzione ignota nello stesso ciclo."""
        yaml = _stream_yaml(
            "    density: [[[0, 10], [100, 10]], 1.0, 0, linear, banana]\n")
        errs = _shape_errors(DiagnosticProvider(shape_bridge), yaml,
                             'density')
        assert len(errs) == 1
        assert 'ripetizioni' in errs[0].message

    def test_troppe_ripetizioni(self, shape_bridge):
        """L'esempio della #85: il motore si ferma al caricamento."""
        scritto = "    volume: [[[0, -20], [50, 0], [100, -20]], 10, {n}]\n"
        provider = DiagnosticProvider(shape_bridge)
        assert _shape_errors(provider, _stream_yaml(scritto.format(n=100_000)),
                             'volume') == []
        errs = _shape_errors(provider, _stream_yaml(scritto.format(n=100_001)),
                             'volume')
        assert len(errs) == 1
        assert 'al più 100000' in errs[0].message

    @pytest.mark.parametrize('corpo', ['[1, 2, 3]', '[]', '{a: 1}'])
    def test_kwarg_che_non_e_un_envelope(self, shape_bridge, corpo):
        yaml = _stream_yaml(
            "    voices:\n      num_voices: 2\n      pan:\n"
            f"        strategy: step\n        step: {corpo}\n")
        errs = _shape_errors(DiagnosticProvider(shape_bridge), yaml,
                             'voices.pan.step')
        assert len(errs) == 1
        assert 'voice strategy' in errs[0].message

    def test_lista_vuota_sotto_un_parametro_e_il_corpo_vuoto(self,
                                                             shape_bridge):
        yaml = _stream_yaml("    density: []\n")
        errs = _shape_errors(DiagnosticProvider(shape_bridge), yaml,
                             'density')
        assert len(errs) == 1
        assert 'almeno un breakpoint' in errs[0].message

    def test_la_curva_senza_transizione_non_si_costruisce(self, shape_bridge):
        """Con una finestra sola il motore non legge `curve`."""
        yaml = _stream_yaml(
            "    grain:\n      envelope:\n        name: hanning\n"
            "        curve: []\n")
        assert _shape_errors(DiagnosticProvider(shape_bridge), yaml,
                             'grain.envelope.curve') == []

    def test_un_espressione_tace(self, shape_bridge):
        yaml = _stream_yaml("    density: [[0, (10/2)], [1, 10], cycle]\n")
        assert _shape_errors(DiagnosticProvider(shape_bridge), yaml,
                             'density') == []

    def test_sotto_normalized_il_bordo_tace(self, shape_bridge):
        """Due compatti `linear` che finiscono allo stesso istante: in tempi
        assoluti e' un rifiuto certo, sotto la scala il mirror tace."""
        corpo = ("[[[[0, 10], [100, 10]], 1.0, 4],"
                 " [[[0, 10], [100, 10]], 1.0, 2]]")
        assoluto = _stream_yaml(f"    density: {corpo}\n")
        normalizzato = _stream_yaml(
            f"    time_mode: normalized\n    density: {corpo}\n")
        provider = DiagnosticProvider(shape_bridge)
        assert len(_shape_errors(provider, assoluto, 'density')) == 1
        assert _shape_errors(provider, normalizzato, 'density') == []


class TestLeChiaviDedicatePassanoDalloSpecchioUnico:
    """`deviation_probability` e `grain.read_direction` tengono la loro
    semantica davanti, ma la forma dell'envelope e' quella di ogni altra
    chiave (`envelope_guards`): una copia qui dentro era gia' divergita."""

    def _errs(self, bridge, yaml, campo):
        return [d for d in DiagnosticProvider(bridge).get_diagnostics(yaml)
                if d.severity == DiagnosticSeverity.Error
                and d.message.startswith(f"'{campo}")]

    @pytest.mark.parametrize('corpo', [
        "[[[0, 10], [100, 20]], 1.0, 2, Step]",
        "[[[0, 10], [100, 20]], 1.0, 2, '']",
        "{type: Cubic, points: [[0, 10], [1, 20]]}",
        "{points: [[[0, 10], [100, 20]], 1.0, 2, banana]}",
    ])
    def test_deviation_probability_non_e_piu_severa_del_motore(self, bridge,
                                                              corpo):
        yaml = _stream_yaml(f"    deviation_probability:\n"
                            f"      volume: {corpo}\n")
        assert self._errs(bridge, yaml, 'deviation_probability') == []

    def test_deviation_probability_vede_l_istante_di_partenza(self, bridge):
        yaml = _stream_yaml(
            "    deviation_probability:\n"
            "      volume: [[0, 10], [0.5, 20], [[[0, 10], [100, 20]], 0.5, 2]]\n")
        assert len(self._errs(bridge, yaml, 'deviation_probability')) == 1

    def test_read_direction_vede_l_istante_di_partenza(self, rd_bridge):
        yaml = _stream_yaml(
            "    grain:\n"
            "      read_direction: [[[[0, 1], [100, -1]], 1.0, 4],"
            " [[[0, 1], [100, -1]], 1.0, 2]]\n")
        assert len(self._errs(rd_bridge, yaml, 'grain.read_direction')) == 1

    def test_read_direction_sotto_normalized_tace_sul_bordo(self, rd_bridge):
        yaml = _stream_yaml(
            "    time_mode: normalized\n"
            "    grain:\n"
            "      read_direction: [[[[0, 1], [100, -1]], 1.0, 4],"
            " [[[0, 1], [100, -1]], 1.0, 2]]\n")
        assert self._errs(rd_bridge, yaml, 'grain.read_direction') == []
