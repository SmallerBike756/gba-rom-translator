#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Etapa 4 — tipos do núcleo e carga/validação do perfil estendido
(gba_text_format.py). O tokenizador AINDA NÃO existe: nada aqui o testa.

Cobre: perfil de teste válido, perfil antigo (sem `text_format`), CADA regra de
validação inválida, o princípio R-EV1 (hipótese nunca vira regra de parser) como
propriedade testável, imutabilidade e isolamento do módulo (G2).
"""
import ast
import copy
import dataclasses
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
FIX = TESTS / 'fixtures'
for _p in (FIX, TESTS, ROOT):
    sys.path.insert(0, str(_p))

import gba_text_format as F  # noqa: E402
import fixture_oracle as O  # noqa: E402
from test_protected_files import find_file  # noqa: E402  (só utilitário)

C = F.Codes
_DEC = {}


def dec():
    """`Codec.dec` do snapshot da .tbl (container de bytes mapeados como texto)."""
    if not _DEC:
        import gba_table_text as tt
        _DEC['dec'] = tt.Codec.from_tbl(str(FIX / 'minha.tbl')).dec
    return _DEC['dec']


def prof():
    return json.loads((FIX / 'profile_textformat_test.json').read_text(encoding='utf-8'))


def cmd(p, op):
    return next(c for c in p['text_format']['commands'] if c['op'] == op)


def run(p, **kw):
    kw.setdefault('dec', dec())
    return F.validate_format_section(p, **kw)


# ------------------------------------------------------------------ perfil válido
class ValidProfileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = prof()
        cls.spec = F.FormatSpec.from_profile(cls.p, dec=dec())

    def test_carrega_sem_erros_nem_avisos(self):
        rep = run(self.p)
        self.assertTrue(rep.ok, rep.as_tuple())
        self.assertEqual(rep.warnings, [])
        self.assertTrue(self.spec.enabled)
        self.assertEqual(self.spec.version, 1)
        self.assertEqual(self.spec.terminator, b'\xff\x0a\x00')
        self.assertEqual(self.spec.warnings, ())

    def test_comandos_e_consultas(self):
        s = self.spec
        self.assertEqual(len(s.commands), 26)
        self.assertEqual(list(s.commands), sorted(s.commands), 'ordenado por op')
        c0c = s.command(0x0C)
        self.assertEqual((c0c.length, c0c.structure), (3, F.Structure.C))
        self.assertEqual(len(c0c.param_values), 24)
        self.assertTrue(c0c.has_param)
        self.assertTrue(c0c.accepts_param(0x3C))
        self.assertTrue(c0c.accepts_param(0xFF))
        self.assertFalse(c0c.accepts_param(0x07))
        c00 = s.command(0x00)
        self.assertFalse(c00.has_param)
        self.assertFalse(c00.accepts_param(0x00))
        self.assertIsNone(s.command(0x99))
        self.assertIsNone(s.command(0x0A), 'FF 0A é o terminador, não comando')

    def test_estrutura_p_e_c(self):
        p_ops = {op for op, c in self.spec.commands.items() if c.structure is F.Structure.P}
        self.assertEqual(p_ops, {0x0E, 0x10, 0x24, 0x30, 0x32})

    def test_sequencias_concretas(self):
        s = self.spec
        self.assertEqual(s.command(0x0B).sequence(0x01), b'\xff\x0b\x01')
        self.assertEqual(s.command(0x35).sequence(), b'\xff\x35')
        self.assertEqual([x.hex() for x in s.command(0x0F).sequences()],
                         ['ff0f01', 'ff0f02', 'ff0f03', 'ff0f06'])
        with self.assertRaises(ValueError):
            s.command(0x0B).sequence()
        with self.assertRaises(ValueError):
            s.command(0x35).sequence(0x01)

    def test_cabecalho_e_glifos(self):
        s = self.spec
        self.assertTrue(s.header.enabled)
        self.assertEqual(s.header.length, 2)
        self.assertEqual(s.header.role, 'layout')
        self.assertEqual(len(s.glyph_bytes), 18)
        self.assertTrue(s.is_glyph(0x1C))
        self.assertFalse(s.is_glyph(0x41))
        self.assertFalse(s.is_glyph(0xFF))

    def test_metadados_ficam_disponiveis(self):
        c = self.spec.command(0x00)
        self.assertEqual(c.hypothesis.summary, 'quebra de linha')
        self.assertIs(c.hypothesis.level, F.EvidenceLevel.HYPOTHESIS)
        self.assertEqual(c.role, 'layout')
        self.assertIs(c.preservation, F.Preservation.LAYOUT)
        self.assertEqual(c.n, 17220)
        self.assertIs(c.evidence_level, F.EvidenceLevel.OBSERVED)
        self.assertIsNone(self.spec.command(0x03).hypothesis)

    def test_equivale_ao_oraculo_independente(self):
        """O oráculo (fixture_oracle) lê o mesmo JSON de outro jeito: têm de concordar."""
        o = O.spec_from_profile(self.p)
        self.assertEqual(set(o.ops), set(self.spec.commands))
        for op, c in self.spec.commands.items():
            self.assertEqual(o.ops[op]['length'], c.length)
            self.assertEqual(o.ops[op]['structure'], c.structure.value)
            self.assertEqual(o.ops[op]['param_values'],
                             None if c.param_values is None else set(c.param_values))
        self.assertEqual((o.header_enabled, o.header_len),
                         (self.spec.header.enabled, self.spec.header.length))
        self.assertEqual(o.glyph, set(self.spec.glyph_bytes))

    def test_nao_muta_o_perfil_de_entrada(self):
        p = prof()
        before = copy.deepcopy(p)
        F.FormatSpec.from_profile(p, dec=dec())
        run(p)
        self.assertEqual(p, before)

    def test_imutavel(self):
        s = self.spec
        with self.assertRaises(TypeError):
            s.commands[0x99] = s.command(0x00)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            s.enabled = False
        with self.assertRaises(dataclasses.FrozenInstanceError):
            s.command(0x00).length = 3
        self.assertIsInstance(s.glyph_bytes, frozenset)

    def test_emulator_confirmed_e_aceito(self):
        p = prof()
        cmd(p, '00')['evidence_level'] = 'emulator_confirmed'
        cmd(p, '00')['hypothesis']['level'] = 'emulator_confirmed'
        p['text_format']['message_header']['evidence_level'] = 'emulator_confirmed'
        self.assertTrue(run(p).ok)

    def test_from_profile_file(self):
        s = F.FormatSpec.from_profile_file(FIX / 'profile_textformat_test.json', dec=dec())
        self.assertEqual(s.parser_view(), self.spec.parser_view())
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / 'ruim.json'
            bad.write_text('{ não é json', encoding='utf-8')
            for path in (bad, Path(d) / 'nao_existe.json'):
                with self.assertRaises(F.FormatProfileError) as cm:
                    F.FormatSpec.from_profile_file(path)
                self.assertIn(C.PERFIL_JSON_INVALIDO, cm.exception.report.error_codes())


# ------------------------------------------------------------------ perfil antigo
class OldProfileTest(unittest.TestCase):
    def test_perfil_sem_text_format_vira_formato_desativado(self):
        p = prof()
        del p['text_format']
        spec = F.FormatSpec.from_profile(p, dec=dec())
        self.assertFalse(spec.enabled)
        self.assertEqual(dict(spec.commands), {})
        self.assertIsNone(spec.header)
        self.assertEqual(spec.glyph_bytes, frozenset())
        self.assertEqual(spec.terminator, b'\xff\x0a\x00')
        self.assertTrue(run(p).ok)
        self.assertEqual(spec.parser_view(), {'header': None, 'commands': {}})

    def test_perfil_de_teste_menos_text_format_e_o_perfil_real(self):
        real = find_file('mario_luigi_ss.json')
        if real is None:
            self.skipTest('perfil real ausente neste checkout')
        r = json.loads(real.read_text(encoding='utf-8'))
        f = prof()
        for d in (r, f):
            d.pop('text_format', None)
            d.pop('name', None)
            d.pop('_fixture_note', None)
        self.assertEqual(f, r, 'o perfil de teste deve ser o real + text_format')

    def test_perfil_real_carrega_sem_erro(self):
        real = find_file('mario_luigi_ss.json')
        if real is None:
            self.skipTest('perfil real ausente neste checkout')
        # Desde a etapa 9 o perfil real tem `text_format` (detalhes em test_text_format_real_profile.py).
        spec = F.FormatSpec.from_profile_file(real, dec=dec())
        self.assertTrue(spec.enabled)
        self.assertEqual(spec.terminator, b'\xff\x0a\x00')

    def test_perfil_nao_objeto(self):
        for bad in ([], 'x', 5, None):
            with self.subTest(bad=bad):
                rep = F.validate_format_section(bad)
                self.assertEqual(rep.error_codes(), [C.PERFIL_INVALIDO])
                with self.assertRaises(F.FormatProfileError):
                    F.FormatSpec.from_profile(bad)


# ------------------------------------------------------------------ regras inválidas
def _set(op, key, value):
    def f(p):
        cmd(p, op)[key] = value
    return f


def _del(op, key):
    def f(p):
        del cmd(p, op)[key]
    return f


def _tf(key, value):
    def f(p):
        p['text_format'][key] = value
    return f


def _deltf(key):
    def f(p):
        del p['text_format'][key]
    return f


def _hdr(key, value):
    def f(p):
        p['text_format']['message_header'][key] = value
    return f


def _append_copy(base_op, **changes):
    def f(p):
        c = copy.deepcopy(cmd(p, base_op))
        c.update(changes)
        p['text_format']['commands'].append(c)
    return f


def _top(key, value=None, delete=False):
    def f(p):
        if delete:
            del p[key]
        else:
            p[key] = value
    return f


def M(name, fn, code, **kw):
    return (name, fn, code, kw)


MUTATIONS = [
    # text_format
    M('tf lista', _top('text_format', []), C.TF_TIPO),
    M('tf null', _top('text_format', None), C.TF_TIPO),
    M('version 2', _tf('version', 2), C.TF_VERSAO),
    M('version ausente', _deltf('version'), C.TF_VERSAO),
    M('version texto', _tf('version', '1'), C.TF_VERSAO),
    M('version bool', _tf('version', True), C.TF_VERSAO),
    M('commands ausente', _deltf('commands'), C.TF_COMMANDS),
    M('commands objeto', _tf('commands', {}), C.TF_COMMANDS),
    M('comando nao objeto', lambda p: p['text_format']['commands'].append('x'), C.CMD_TIPO),
    # chaves obrigatórias do comando
    *[M(f'comando sem {k}', _del('00', k), C.CMD_CHAVE_AUSENTE)
      for k in ('op', 'length', 'structure', 'evidence_level')],
    # op
    *[M(f'op {v!r}', _set('00', 'op', v), C.CMD_OP) for v in ('ZZ', '1', '001', 5, None, 'FF', 'ff')],
    M('op duplicado', _append_copy('00'), C.CMD_OP_DUPLICADO),
    M('op duplicado (minúsculas)', _append_copy('0C', op='0c'), C.CMD_OP_DUPLICADO),
    M('op 0A (início do terminador)', _append_copy('00', op='0A'), C.CMD_OP_CONFLITA_TERMINADOR),
    M('terminador FF0C05: op 0C conflita', lambda p: None, C.CMD_OP_CONFLITA_TERMINADOR,
      terminator=b'\xff\x0c\x05'),
    M('terminador 00 contido em FF 00', lambda p: None, C.CMD_CONTEM_TERMINADOR, terminator=b'\x00'),
    M('terminador 0B01 contido em FF 0B 01', lambda p: None, C.CMD_CONTEM_TERMINADOR,
      terminator=b'\x0b\x01'),
    # length / param_values
    *[M(f'length {v!r}', _set('00', 'length', v), C.CMD_LENGTH) for v in (1, 4, '3', True, None, 2.0)],
    M('2 bytes com param_values', _set('00', 'param_values', ['00']), C.CMD_PARAM_NAO_PERMITIDO),
    M('3 bytes sem param_values', _del('0B', 'param_values'), C.CMD_PARAM_AUSENTE),
    M('3 bytes param_values null', _set('0B', 'param_values', None), C.CMD_PARAM_AUSENTE),
    *[M(f'param_values {v!r}', _set('0B', 'param_values', v), C.CMD_PARAM_INVALIDO)
      for v in ([], '01', ['ZZ'], [1], ['1'], 'x')],
    M('param_values repetido', _set('0B', 'param_values', ['01', '01']), C.CMD_PARAM_DUPLICADO),
    M('param_values repetido (caixa)', _set('0B', 'param_values', ['0a', '0A']), C.CMD_PARAM_DUPLICADO),
    # structure / evidência / preservação / n / hypothesis / role
    *[M(f'structure {v!r}', _set('00', 'structure', v), C.CMD_STRUCTURE) for v in ('D', 'c', None, 1)],
    M('evidence_level inválido', _set('00', 'evidence_level', 'foo'), 'cmd' + C.EVIDENCIA_INVALIDA),
    M('evidence_level null', _set('00', 'evidence_level', None), 'cmd' + C.EVIDENCIA_INVALIDA),
    M('evidence_level hypothesis (R-EV1)', _set('00', 'evidence_level', 'hypothesis'),
      'cmd' + C.EVIDENCIA_INSUFICIENTE),
    M('preservation inválida', _set('00', 'preservation', 'free'), 'cmd' + C.PRESERVATION_INVALIDA),
    *[M(f'n {v!r}', _set('00', 'n', v), C.CMD_N) for v in (-1, 'x', True, 1.5)],
    *[M(f'hypothesis {v!r}', _set('00', 'hypothesis', v), 'cmd' + C.HYPOTHESIS_INVALIDA)
      for v in ('texto', {}, {'summary': '', 'level': 'hypothesis'},
                {'summary': 'x', 'level': 'observed'}, {'summary': 'x'})],
    *[M(f'role {v!r}', _set('00', 'role', v), 'cmd' + C.ROLE_INVALIDO) for v in ('', 5, '  ')],
    # cabeçalho
    M('header nao objeto', _tf('message_header', []), C.HDR_TIPO),
    M('header sem enabled', lambda p: p['text_format']['message_header'].pop('enabled'), C.HDR_ENABLED),
    M('header enabled texto', _hdr('enabled', 'yes'), C.HDR_ENABLED),
    *[M(f'header length {v!r}', _hdr('length', v), C.HDR_LENGTH) for v in (0, -1, '2', True, None)],
    M('header sem evidência', lambda p: p['text_format']['message_header'].pop('evidence_level'),
      'hdr' + C.EVIDENCIA_INVALIDA),
    M('header hypothesis (R-EV1)', _hdr('evidence_level', 'hypothesis'), 'hdr' + C.EVIDENCIA_INSUFICIENTE),
    M('header preservation', _hdr('preservation', 'x'), 'hdr' + C.PRESERVATION_INVALIDA),
    M('header hypothesis inválida', _hdr('hypothesis', 'x'), 'hdr' + C.HYPOTHESIS_INVALIDA),
    M('header role inválido', _hdr('role', ''), 'hdr' + C.ROLE_INVALIDO),
    # glifos
    M('glyph_bytes nao lista', _tf('glyph_bytes', 'AB'), C.GLYPH_TIPO),
    M('glyph ZZ', _tf('glyph_bytes', ['ZZ']), C.GLYPH_INVALIDO),
    M('glyph FF', _tf('glyph_bytes', ['FF']), C.GLYPH_INVALIDO),
    M('glyph repetido', _tf('glyph_bytes', ['01', '01']), C.GLYPH_DUPLICADO),
    M('glyph mapeado no codec', _tf('glyph_bytes', ['01', '41']), C.GLYPH_MAPEADO),
    # codec / terminador
    M('FF mapeado no codec', lambda p: None, C.LIDER_FF_NO_CODEC, dec_extra={0xFF}),
    M('perfil sem terminator', _top('terminator', delete=True), C.TERMINADOR_AUSENTE),
    M('terminator não-hex', _top('terminator', 'ZZ'), C.TERMINADOR_INVALIDO),
    M('terminator vazio', _top('terminator', ''), C.TERMINADOR_INVALIDO),
]


class InvalidRulesTest(unittest.TestCase):
    def test_base_valida(self):
        self.assertTrue(run(prof()).ok)

    def test_cada_regra_invalida_e_detectada(self):
        for name, fn, code, kw in MUTATIONS:
            with self.subTest(regra=name):
                p = prof()
                fn(p)
                kw = dict(kw)
                extra = kw.pop('dec_extra', None)
                d = (set(dec()) | extra) if extra else dec()
                rep = run(p, dec=d, **kw)
                self.assertFalse(rep.ok, f'{name}: deveria falhar')
                self.assertIn(code, rep.error_codes(), f'{name}: {rep.error_codes()}')
                with self.assertRaises(F.FormatProfileError) as cm:
                    F.FormatSpec.from_profile(p, dec=d, **kw)
                self.assertIn(code, cm.exception.report.error_codes())

    def test_todos_os_problemas_sao_coletados_de_uma_vez(self):
        p = prof()
        _set('00', 'length', 7)(p)
        _set('0C', 'structure', 'Z')(p)
        _tf('glyph_bytes', ['ZZ'])(p)
        _tf('version', 9)(p)
        codes = set(run(p).error_codes())
        self.assertTrue({C.CMD_LENGTH, C.CMD_STRUCTURE, C.GLYPH_INVALIDO, C.TF_VERSAO} <= codes, codes)

    def test_chaves_desconhecidas_sao_aviso_e_nao_erro(self):
        p = prof()
        cmd(p, '00')['foo'] = 1
        p['text_format']['bar'] = 2
        p['text_format']['message_header']['baz'] = 3
        cmd(p, '00')['hypothesis']['extra'] = 4
        rep = run(p)
        self.assertTrue(rep.ok)
        self.assertEqual(rep.warning_codes().count(C.CHAVE_DESCONHECIDA), 4)

    def test_chaves_com_underscore_sao_comentarios(self):
        p = prof()
        cmd(p, '00')['_nota'] = 'qualquer'
        p['text_format']['_comentario'] = 'x'
        rep = run(p)
        self.assertTrue(rep.ok)
        self.assertEqual(rep.warnings, [])

    def test_sem_codec_gera_aviso_e_pula_checagens_do_codec(self):
        p = prof()
        p['text_format']['glyph_bytes'] = ['01', '41']      # 41 é texto no codec, mas sem codec...
        rep = F.validate_format_section(p)                  # dec=None
        self.assertTrue(rep.ok)
        self.assertEqual(rep.warning_codes(), [C.CODEC_NAO_FORNECIDO])

    def test_header_desabilitado_nao_exige_demais(self):
        p = prof()
        p['text_format']['message_header'] = {'enabled': False}
        spec = F.FormatSpec.from_profile(p, dec=dec())
        self.assertFalse(spec.header.enabled)
        self.assertIsNone(spec.parser_view()['header'])

    def test_header_ausente_e_permitido(self):
        p = prof()
        del p['text_format']['message_header']
        spec = F.FormatSpec.from_profile(p, dec=dec())
        self.assertIsNone(spec.header)

    def test_terminador_pode_vir_por_argumento(self):
        p = prof()
        del p['terminator']
        spec = F.FormatSpec.from_profile(p, dec=dec(), terminator=b'\xff\x0a\x00')
        self.assertEqual(spec.terminator, b'\xff\x0a\x00')


# ------------------------------------------------------------------ R-EV1
class ParserViewTest(unittest.TestCase):
    """Hipótese/metadado NUNCA muda o que o parser enxerga; estrutura muda."""

    @classmethod
    def setUpClass(cls):
        cls.v0 = F.FormatSpec.from_profile(prof(), dec=dec()).parser_view()

    def view(self, mutate):
        p = prof()
        mutate(p)
        return F.FormatSpec.from_profile(p, dec=dec()).parser_view()

    def test_metadados_nao_alteram_a_visao_do_parser(self):
        def all_metadata(p):
            for c in p['text_format']['commands']:
                c['hypothesis'] = {'summary': 'qualquer coisa nova', 'level': 'hypothesis'}
                c['role'] = 'outro'
                c['evidence_level'] = 'emulator_confirmed'
                c['n'] = 1
                c['preservation'] = 'layout'
            h = p['text_format']['message_header']
            h.update(hypothesis={'summary': 'x', 'level': 'hypothesis'}, role='r',
                     evidence_level='emulator_confirmed', preservation='exact')
            p['text_format']['glyph_bytes'] = ['01']
            p['text_format']['_comentario'] = 'x'
        cases = [
            ('hypothesis/role/evidência/n/preservation', all_metadata),
            ('só hypothesis', lambda p: _set('0C', 'hypothesis',
                                             {'summary': 'x', 'level': 'hypothesis'})(p)),
            ('só glyph_bytes', _tf('glyph_bytes', ['1C', '1D'])),
            ('só role', _set('35', 'role', 'prefixo')),
            ('só n', _set('35', 'n', 1)),
        ]
        for name, fn in cases:
            with self.subTest(mudanca=name):
                self.assertEqual(self.view(fn), self.v0)

    def test_estrutura_altera_a_visao_do_parser(self):
        def long00(p):
            _set('00', 'length', 3)(p)
            _set('00', 'param_values', ['00'])(p)

        def drop_param(p):
            c = cmd(p, '0C')
            c['param_values'] = [v for v in c['param_values'] if v != '3C']

        def drop_cmd(p):
            p['text_format']['commands'] = [c for c in p['text_format']['commands'] if c['op'] != '35']

        cases = [
            ('length', long00),
            ('param_values', drop_param),
            ('structure', _set('0E', 'structure', 'C')),
            ('comando removido', drop_cmd),
            ('header length', _hdr('length', 3)),
            ('header desabilitado', _hdr('enabled', False)),
        ]
        for name, fn in cases:
            with self.subTest(mudanca=name):
                self.assertNotEqual(self.view(fn), self.v0)

    def test_visao_e_serializavel_e_deterministica(self):
        a = json.dumps(self.v0, sort_keys=True)
        b = json.dumps(F.FormatSpec.from_profile(prof(), dec=dec()).parser_view(), sort_keys=True)
        self.assertEqual(a, b)
        self.assertEqual(self.v0['header'], {'length': 2})
        self.assertEqual(self.v0['commands']['0C']['structure'], 'C')

    def test_hypothesis_nunca_e_aceita_como_evidencia_da_estrutura(self):
        for ev_target in ('cmd', 'hdr'):
            p = prof()
            if ev_target == 'cmd':
                _set('00', 'evidence_level', 'hypothesis')(p)
            else:
                _hdr('evidence_level', 'hypothesis')(p)
            with self.subTest(alvo=ev_target):
                self.assertIn(ev_target + C.EVIDENCIA_INSUFICIENTE, run(p).error_codes())


# ------------------------------------------------------------------ tipos
class TypesTest(unittest.TestCase):
    def test_token(self):
        t = F.Token('text', b'Hi', offset=3, role='x')
        self.assertIs(t.kind, F.TokenKind.TEXT)
        self.assertEqual(t.hex, '4869')
        self.assertEqual(t, F.Token(F.TokenKind.TEXT, b'Hi'), 'offset/role não comparam')
        self.assertNotEqual(t, F.Token(F.TokenKind.RAW, b'Hi'))
        self.assertEqual(F.Token('raw', bytearray(b'\x01')).data, b'\x01')
        self.assertIsInstance(F.Token('raw', bytearray(b'\x01')).data, bytes)
        with self.assertRaises(ValueError):
            F.Token(F.TokenKind.TEXT, b'')
        with self.assertRaises(ValueError):
            F.Token('inexistente', b'A')
        with self.assertRaises(ValueError):
            F.Token(F.TokenKind.TEXT, 'str')
        with self.assertRaises(dataclasses.FrozenInstanceError):
            t.data = b'x'

    def test_tipos_de_token_iguais_aos_das_fixtures(self):
        self.assertEqual({k.value for k in F.TokenKind}, set(O.KIND_CODE.values()))

    def test_report_e_issue(self):
        r = F.Report()
        self.assertTrue(r.ok)
        r.warn('w1', 'aviso', 'a.b')
        self.assertTrue(r.ok)
        r.error('e1', 'erro', 'c.d', offset=7)
        self.assertFalse(r.ok)
        errs, warns = r.as_tuple()
        self.assertEqual(errs, ['[e1] c.d @7: erro'])
        self.assertEqual(warns, ['[w1] a.b: aviso'])
        self.assertEqual(r.error_codes(), ['e1'])
        o = F.Report()
        o.error('e2')
        r.extend(o)
        self.assertEqual(r.error_codes(), ['e1', 'e2'])
        self.assertEqual(str(F.Issue('x')), '[x]')

    def test_codigos_da_especificacao_existem(self):
        values = {v for k, v in vars(C).items() if k.isupper() and isinstance(v, str)}
        for code in O.SPEC_WARNINGS:                    # T7, T9, T10
            self.assertIn(code, values)
        for code in ('V-E1', 'V-E2', 'V-W1', 'V-W2'):   # SPEC §11
            self.assertIn(code, values)
        names = [v for k, v in vars(C).items() if k.isupper() and isinstance(v, str)]
        self.assertEqual(len(names), len(set(names)), 'códigos repetidos')

    def test_enums(self):
        self.assertEqual([e.value for e in F.EvidenceLevel], ['observed', 'hypothesis', 'emulator_confirmed'])
        self.assertEqual([e.value for e in F.Structure], ['C', 'P'])
        self.assertEqual([e.value for e in F.Preservation], ['exact', 'layout'])
        self.assertEqual((F.COMMAND_LEAD, F.SUPPORTED_VERSION, F.VALID_LENGTHS), (0xFF, 1, (2, 3)))


# ------------------------------------------------------------------ isolamento (G2)
class IsolationTest(unittest.TestCase):
    SRC = ROOT / 'gba_text_format.py'
    # a CLI (etapa 8) usa argparse/sys e carrega gba_table_text sob demanda via importlib
    STDLIB = {'argparse', 'importlib', 'json', 're', 'sys', 'collections.abc', 'dataclasses', 'enum',
              'pathlib', 'types', 'typing'}

    def test_so_biblioteca_padrao_e_nenhum_modulo_do_projeto(self):
        tree = ast.parse(self.SRC.read_text(encoding='utf-8'))
        mods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                mods.add(node.module)
        self.assertLessEqual(mods, self.STDLIB, mods - self.STDLIB)
        self.assertFalse([m for m in mods if m.startswith('gba_')])

    def test_importar_nao_carrega_outros_modulos_do_projeto(self):
        code = ("import sys; sys.dont_write_bytecode = True; sys.path.insert(0, %r); "
                "import gba_text_format; "
                "bad = [m for m in sys.modules if m.startswith('gba_') and m != 'gba_text_format']; "
                "sys.exit(1 if bad else 0)") % str(ROOT)
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_modulo_nao_escreve_arquivos(self):
        src = self.SRC.read_text(encoding='utf-8')
        self.assertIsNone(re.search(r'\.write\w*\(|\bopen\(|\.mkdir\(|\.unlink\(|\.rename\(', src))

    def test_nenhum_arquivo_existente_referencia_o_modulo(self):
        names = ['gba_block_repointer', 'gba_detector', 'gba_extractor', 'gba_inserter',
                 'gba_lang_filter', 'gba_relocator', 'gba_rom', 'gba_table_text',
                 'gba_translator', 'gba_utils']
        for n in names:
            with self.subTest(arquivo=n):
                p = find_file(n + '.py')
                self.assertIsNotNone(p)
                self.assertNotIn('gba_text_format', p.read_text(encoding='utf-8', errors='replace'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
