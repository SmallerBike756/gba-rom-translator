#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Etapa 2 — integridade das fixtures em tests/fixtures/.

Estes testes NÃO testam gba_text_format.py (ele ainda não existe). Eles provam
que a BASE de testes é consistente:

  * o perfil de teste carrega no loader ATUAL e segue a especificação (§12);
  * as mensagens reais/sintéticas, os tokens esperados, as representações
    (`view`/`canonical`) e os casos de validação concordam entre si, com o
    oráculo independente (fixtures/fixture_oracle.py) e com o Codec EXISTENTE;
  * o censo esperado bate com a ROM (opcional: exige a ROM).

Somente leitura. Não altera nenhum arquivo do projeto.
"""
import dataclasses
import json
import sys
import unittest
import zlib
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
FIX = TESTS / 'fixtures'
sys.path.insert(0, str(FIX))
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(ROOT))

import fixture_oracle as O  # noqa: E402
from test_protected_files import find_file, find_rom  # noqa: E402  (só utilitários)

TERM = b'\xff\x0a\x00'
ALLOWED_CMD_KEYS = {'op', 'length', 'param_values', 'structure', 'evidence_level', 'n',
                    'hypothesis', 'role', 'preservation'}


def load(name):
    return json.loads((FIX / name).read_text(encoding='utf-8'))


def tt_module():
    import gba_table_text as tt
    return tt


_CACHE = {}


def ctx():
    """Carrega (uma vez) perfil de teste, oráculo, codec do snapshot da .tbl."""
    if not _CACHE:
        tt = tt_module()
        prof = load('profile_textformat_test.json')
        codec = tt.Codec.from_tbl(str(FIX / 'minha.tbl'))
        _CACHE.update(tt=tt, prof=prof, spec=O.spec_from_profile(prof),
                      codec=codec, dec=codec.dec, enc=codec.enc,
                      census=load('census_expected.json'))
    return _CACHE


# ------------------------------------------------------------------ .tbl
class TblSnapshotTest(unittest.TestCase):
    def test_snapshot_igual_a_tbl_real(self):
        real = find_file('minha.tbl')
        if real is None:
            self.skipTest('minha.tbl real ausente neste checkout')
        self.assertEqual((FIX / 'minha.tbl').read_bytes(), real.read_bytes(),
                         'o snapshot difere da .tbl real; se a .tbl mudou de propósito '
                         '(ex.: TD-07), regenere com build_fixtures.py')

    def test_codec_sem_ff_nem_controles_nem_chaves(self):
        dec = ctx()['dec']
        self.assertNotIn(0xFF, dec)
        self.assertEqual([b for b in dec if b < 0x20], [])
        self.assertNotIn(0x7B, dec)
        self.assertNotIn(0x7D, dec)

    def test_bytes_usados_como_raw_nas_fixtures_nao_sao_mapeados(self):
        dec = ctx()['dec']
        for b in (0x82, 0x97, 0xB4):
            self.assertNotIn(b, dec)


# ------------------------------------------------------------------ perfil de teste
class ProfileFixtureTest(unittest.TestCase):
    def test_carrega_no_loader_atual_e_igual_ao_real(self):
        c = ctx()
        tt = c['tt']
        fixture = tt.load_profile(str(FIX / 'profile_textformat_test.json'))
        real_path = find_file('mario_luigi_ss.json')
        if real_path is None:
            self.skipTest('perfil real ausente neste checkout')
        real = tt.load_profile(str(real_path))
        skip = {'name', 'source'}
        f = {k: v for k, v in dataclasses.asdict(fixture).items() if k not in skip}
        r = {k: v for k, v in dataclasses.asdict(real).items() if k not in skip}
        self.assertEqual(f, r, 'o perfil de teste deve ser o real + text_format')
        self.assertTrue(fixture.name.endswith('_textformat_test'))

    def test_text_format_segue_a_especificacao(self):
        c = ctx()
        tf = c['prof']['text_format']
        cmds = tf['commands']
        ops = [x['op'] for x in cmds]
        self.assertEqual(tf['version'], 1)
        self.assertEqual(len(ops), len(set(ops)), 'op duplicado')
        self.assertEqual(len(ops), 26)
        self.assertNotIn('0A', ops, 'FF 0A é o terminador, não um comando')
        for x in cmds:
            with self.subTest(op=x['op']):
                self.assertRegex(x['op'], r'^[0-9A-F]{2}$')
                self.assertIn(x['length'], (2, 3))
                self.assertIn(x['structure'], ('C', 'P'))
                self.assertEqual(x['evidence_level'], 'observed')
                self.assertEqual(x['structure'], 'C' if x['n'] >= 30 else 'P',
                                 'critério de estrutura da SPEC §7')
                if x['length'] == 2:
                    self.assertIsNone(x['param_values'])
                else:
                    pv = x['param_values']
                    self.assertTrue(pv and pv == sorted(set(pv)))
                    for v in pv:
                        self.assertRegex(v, r'^[0-9A-F]{2}$')
                self.assertLessEqual(set(x), ALLOWED_CMD_KEYS)
        mh = tf['message_header']
        self.assertTrue(mh['enabled'])
        self.assertEqual(mh['length'], 2)
        self.assertEqual(sorted(tf['glyph_bytes']), tf['glyph_bytes'])

    def test_nenhuma_confirmacao_em_emulador_e_hipoteses_so_metadado(self):
        tf = ctx()['prof']['text_format']
        everything = list(tf['commands']) + [tf['message_header']]
        for x in everything:
            self.assertNotEqual(x.get('evidence_level'), 'emulator_confirmed')
            if 'hypothesis' in x:
                self.assertEqual(x['hypothesis']['level'], 'hypothesis')
                self.assertEqual(set(x['hypothesis']), {'summary', 'level'})

    def test_n_do_perfil_igual_ao_censo(self):
        c = ctx()
        by_op = c['census']['commands']['by_op']
        cmds = c['prof']['text_format']['commands']
        self.assertEqual({x['op'] for x in cmds}, set(by_op))
        for x in cmds:
            self.assertEqual(x['n'], by_op[x['op']]['n'])
            if x['length'] == 3:
                self.assertEqual(set(by_op[x['op']]['params']), set(x['param_values']))
        self.assertEqual(sum(x['n'] for x in cmds), c['census']['commands']['total'])

    def test_lider_ff_nao_esta_no_codec(self):
        self.assertNotIn(0xFF, ctx()['dec'])


# ------------------------------------------------------------------ helpers de round-trip
class _RoundTrip:
    def check(self, tc, data, tokens_str, view, canonical):
        c = ctx()
        codec, spec, dec, enc = c['codec'], c['spec'], c['dec'], c['enc']
        toks = O.compact_to_tokens(tokens_str)
        tc.assertEqual(b''.join(t.data for t in toks), data, 'T1: tokens cobrem os bytes')
        got, _ = O.tokenize(data, spec, dec)
        tc.assertEqual(got, toks, 'oráculo != tokens esperados')
        tc.assertEqual(O.render_view(toks, dec), view)
        tc.assertEqual(O.view_to_bytes(view, enc), data, 'view -> bytes')
        tc.assertEqual(O.render_canonical(toks, dec), canonical)
        # Codec EXISTENTE (read-only): a forma canônica {XX} volta aos mesmos bytes
        tc.assertEqual(codec.encode_parts(codec.parse_text(canonical)), data, 'canônico -> bytes')
        tc.assertEqual(codec.encode_parts(codec.decode(data)), data, 'Codec lossless')


RT = _RoundTrip()


# ------------------------------------------------------------------ sintéticas
class SyntheticFixturesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = load('messages_synthetic.json')
        cls.cases = cls.doc['cases']

    def test_ids_unicos_e_dsl_consistente(self):
        ids = [x['id'] for x in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        for x in self.cases:
            with self.subTest(caso=x['id']):
                self.assertEqual(O.dsl_bytes(x['dsl']).hex().upper(), x['hex'])

    def test_tokens_view_canonico_e_avisos(self):
        c = ctx()
        for x in self.cases:
            with self.subTest(caso=x['id']):
                data = bytes.fromhex(x['hex'])
                RT.check(self, data, x['tokens'], x['view'], x['canonical'])
                _, warns = O.tokenize(data, c['spec'], c['dec'])
                got = sorted(w for w in warns if w in O.SPEC_WARNINGS)
                if x['warnings'] is not None:
                    self.assertEqual(got, sorted(x['warnings']))

    def test_cobertura_das_regras_da_especificacao(self):
        kinds, warns = set(), set()
        for x in self.cases:
            kinds |= {t.kind for t in O.compact_to_tokens(x['tokens'])}
            warns |= set(x['warnings'] or [])
        self.assertEqual(kinds, set(O.KIND_CODE.values()),
                         'faltam tipos de token nos casos sintéticos')
        self.assertEqual(warns, set(O.SPEC_WARNINGS))
        hexes = {x['hex'] for x in self.cases}
        # T8: argumento FF consumido; T5: FF FF; T13: FF 0A 00 no corpo; D7: B4 82 97
        for needle in ('FF0CFF', 'FFFF', 'FF0A00', 'B48297'):
            self.assertTrue(any(needle in h for h in hexes), needle)

    def test_decisoes_q2_q3_q4_nos_avisos(self):
        """Nenhum caso deixa avisos em aberto (Q1–Q4 aprovadas)."""
        by_id = {x['id']: x for x in self.cases}
        for x in self.cases:
            self.assertIsInstance(x['warnings'], list, x['id'])
        for cid in ('s12-P-arg-nao-observado', 's14-P-arg-nao-observado-texto',
                    's31-C-arg-FF', 's32-C-arg-nao-observado', 's39-P-arg-nao-observado-seguido-de-comando',
                    's40-P-arg-nao-observado-FF', 's41-C-arg-nao-observado-nao-muda-comprimento'):
            self.assertEqual(by_id[cid]['warnings'], ['arg_nao_observado'], cid)
        self.assertEqual(by_id['s33-vazia']['warnings'], ['cabecalho_ausente'])      # Q3
        # Q4 literal: FF 10 41 78 -> C:FF10 + T:"Ax"
        s14 = by_id['s14-P-arg-nao-observado-texto']
        self.assertEqual(s14['hex'], '16 05 FF 10 41 78'.replace(' ', ''))
        self.assertEqual(s14['tokens'], 'H:1605 C:FF10 T:4178')
        # Q2: o argumento não observado NÃO muda o comprimento de uma estrutura C
        self.assertEqual(by_id['s41-C-arg-nao-observado-nao-muda-comprimento']['tokens'],
                         'H:1605 C:FF0C07 T:78')


# ------------------------------------------------------------------ reais
class RealFixturesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = load('messages_real.json')
        cls.cases = cls.doc['cases']

    def test_tokens_view_canonico_sem_avisos(self):
        c = ctx()
        for x in self.cases:
            with self.subTest(caso=x['id']):
                data = bytes.fromhex(x['hex'])
                RT.check(self, data, x['tokens'], x['view'], x['canonical'])
                _, warns = O.tokenize(data, c['spec'], c['dec'])
                self.assertEqual(warns, [])
                self.assertEqual(x['warnings'], [])
                self.assertNotIn(b'\xff\x0a', data, 'corpo não contém FF 0A')

    def test_cabecalho_universal_e_valores_conhecidos(self):
        census = ctx()['census']['header']
        for x in self.cases:
            with self.subTest(caso=x['id']):
                toks = O.compact_to_tokens(x['tokens'])
                self.assertEqual(toks[0].kind, 'header')
                self.assertEqual(toks[1].data, b'\xff\x0b\x01')
                self.assertIn('%02X' % toks[0].data[0], census['b0'])
                self.assertIn('%02X' % toks[0].data[1], census['b1'])

    def test_cobertura_de_todos_os_comandos_e_argumentos(self):
        c = ctx()
        feats = set()
        for x in self.cases:
            feats |= set(x['features'])
        for op, e in c['census']['commands']['by_op'].items():
            self.assertIn(f'op:{op}', feats)
            for pp in e['params']:
                self.assertIn(f'op:{op}:{pp}', feats, f'argumento {op} {pp} sem exemplo real')
        for g in c['prof']['text_format']['glyph_bytes']:
            self.assertIn(f'glyphbyte:{g}', feats)
        for need in ('raw:97', 'raw:0A', 'end:FF1101', 'end:FF0CFF', 'end:FF05', 'end:FF35',
                     'seq:menu', 'seq:pagina', 'hdr:b0=00', 'hdr:b0=1D',
                     'English|start:FF35', 'English|start:other'):
            self.assertIn(need, feats)
        for lang in c['census']['messages']['per_slot']:
            self.assertIn(f'lang:{lang}', feats)

    def test_proveniencia_na_rom(self):
        rom_path = find_rom()
        if rom_path is None:
            self.skipTest('ROM ausente (defina GBA_TEST_ROM)')
        rom = rom_path.read_bytes()
        crc = f'{zlib.crc32(rom) & 0xFFFFFFFF:08X}'
        if crc != self.doc['_meta']['rom_crc32']:
            self.skipTest(f'ROM diferente (CRC32 {crc})')
        for x in self.cases:
            with self.subTest(caso=x['id']):
                off = int(x['offset_hex'], 16)
                data = bytes.fromhex(x['hex'])
                self.assertEqual(rom[off:off + len(data)], data)
                self.assertEqual(rom[off + len(data):off + len(data) + 3], TERM)


# ------------------------------------------------------------------ censo
class CensusFixtureTest(unittest.TestCase):
    def test_consistencia_interna(self):
        c = ctx()
        cen = c['census']
        cm = cen['commands']
        self.assertEqual(sum(e['n'] for e in cm['by_op'].values()), cm['total'])
        for op, e in cm['by_op'].items():
            if e['params']:
                self.assertEqual(sum(e['params'].values()), e['n'], op)
        # todo byte FF é: início de comando, argumento FF, FF solto, desconhecido ou truncado
        self.assertEqual(cen['ff_bytes'],
                         cm['total'] + cm['ff_param_ff'] + cen['unknown'] + cen['lone_ff'] + cen['truncated'])
        self.assertEqual((cen['unknown'], cen['lone_ff'], cen['truncated'], cen['ff0a_in_body']), (0, 0, 0, 0))
        self.assertEqual(cen['tokenization_warnings'], {})
        self.assertEqual(cen['header']['present'], cen['messages']['total'])
        self.assertEqual(cen['header']['followed_by_FF0B01'], cen['messages']['total'])
        self.assertEqual(cen['tokens_by_kind']['header'], cen['messages']['total'])

    def test_bate_com_os_numeros_da_investigacao_da_etapa_3(self):
        cen = ctx()['census']
        self.assertEqual(cen['messages']['total'], 11935)
        self.assertEqual(cen['body_bytes'], 1054510)
        self.assertEqual(cen['ff_bytes'], 94187)
        self.assertEqual(cen['commands']['total'], 94162)
        self.assertEqual(cen['commands']['ff_param_ff'], 25)
        raw = cen['raw_byte_counts']
        self.assertEqual(sum(v for k, v in raw.items() if k not in ('1C', '1D', '1E', '1F')), 778)
        self.assertEqual(cen['raw_other_byte_counts'], {'0A': 25, '97': 28})
        self.assertEqual(cen['last_token']['FF1101'], 10443)
        self.assertEqual(cen['ff35_immediately_after_FF0B01']['English'], 120)

    def test_bate_com_a_rom(self):
        rom_path = find_rom()
        if rom_path is None:
            self.skipTest('ROM ausente (defina GBA_TEST_ROM)')
        c = ctx()
        tt = c['tt']
        rom = tt.read_rom(str(rom_path))
        crc = f'{zlib.crc32(rom) & 0xFFFFFFFF:08X}'
        if crc != c['census']['_meta']['rom_crc32']:
            self.skipTest(f'ROM diferente (CRC32 {crc})')
        real_prof = find_file('mario_luigi_ss.json')
        if real_prof is None:
            self.skipTest('perfil real ausente')
        profile = tt.load_profile(str(real_prof))
        table = tt.Table(rom, profile)
        entries, problems = tt.extract_entries(rom, profile, c['codec'], table, slots=['all'])
        self.assertEqual(len(problems), 0)
        msgs = {}
        for e in entries:
            si = profile.slot_index(e['slot'])
            for rec in e['records']:
                msgs[(rec, si)] = bytes.fromhex(e['original_hex'])
        now = O.compute_census(msgs, profile.slot_names, c['spec'], c['dec'])
        expected = {k: v for k, v in c['census'].items() if k != '_meta'}
        self.assertEqual(json.loads(json.dumps(now)), expected)


# ------------------------------------------------------------------ validação
class ValidationFixturesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = load('validation_cases.json')['cases']

    def test_bytes_e_expectativas_conferem_com_o_oraculo(self):
        c = ctx()
        for x in self.cases:
            with self.subTest(caso=x['id']):
                o, t = O.dsl_bytes(x['original_dsl']), O.dsl_bytes(x['translated_dsl'])
                self.assertEqual(o.hex().upper(), x['original_hex'])
                self.assertEqual(t.hex().upper(), x['translated_hex'])
                errors, order = O.validate(o, t, c['spec'], c['dec'])
                self.assertEqual(sorted(errors), sorted(x['errors']))
                self.assertEqual(order, x['order_warning'])

    def test_w2_avalia_somente_a_traducao_q1(self):
        doc = load('validation_cases.json')
        c = ctx()
        w2 = doc['w2_cases']
        self.assertGreaterEqual(len(w2), 12)
        by_id = {x['id']: x for x in w2}
        for x in w2:
            with self.subTest(caso=x['id']):
                o, t = O.dsl_bytes(x['original_dsl']), O.dsl_bytes(x['translated_dsl'])
                self.assertEqual(o.hex().upper(), x['original_hex'])
                self.assertEqual(t.hex().upper(), x['translated_hex'])
                self.assertEqual(O.w2_present(t, c['spec'], c['dec']), x['w2'])
        self.assertEqual({x['w2'] for x in w2}, {True, False})
        # Q1 em duas frases: o que só existe no ORIGINAL nunca gera V-W2
        for cid in ('w03-desconhecido-perdido', 'w06-ff-solto-perdido',
                    'w08-cabecalho-so-no-original', 'w10-arg-nao-observado-so-no-original'):
            self.assertFalse(by_id[cid]['w2'], cid)
        # ...e o que existe na TRADUÇÃO gera
        for cid in ('w02-desconhecido-preservado', 'w04-desconhecido-introduzido',
                    'w07-cabecalho-perdido', 'w09-arg-nao-observado-na-traducao'):
            self.assertTrue(by_id[cid]['w2'], cid)

    def test_cobertura_dos_codigos_de_validacao(self):
        codes = set()
        for x in self.cases:
            codes |= set(x['errors'])
        self.assertEqual(codes, {'V-E1', 'V-E2'})
        self.assertTrue(any(x['order_warning'] for x in self.cases))
        self.assertTrue(any(not x['errors'] and not x['order_warning'] for x in self.cases))

    def test_caracterizacao_check_tags_atual(self):
        """Documenta (não corrige) o comportamento do check_tags EXISTENTE."""
        c = ctx()
        tt, codec = c['tt'], c['codec']
        for x in self.cases:
            if x['check_tags'] is None:
                continue
            with self.subTest(caso=x['id']):
                o, t = bytes.fromhex(x['original_hex']), bytes.fromhex(x['translated_hex'])
                errs, _ = tt.check_tags(codec.decode(o), codec.decode(t))
                self.assertEqual('detects' if errs else 'blind', x['check_tags'])

    def test_td03_check_tags_atual_nao_ve_opcode_imprimivel_corrompido(self):
        """TD-03: FF 6E -> FF 6D (opcode 'n' vira 'm') passa no check_tags atual,
        mas é erro V-E1 no domínio de bytes. Se um dia o check_tags for corrigido,
        atualize esta caracterização."""
        case = next(x for x in self.cases if x['id'] == 'v15-opcode-corrompido')
        self.assertEqual(case['errors'], ['V-E1'])
        self.assertEqual(case['check_tags'], 'blind')


if __name__ == '__main__':
    unittest.main(verbosity=2)
