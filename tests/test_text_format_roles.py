#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Etapa 10 — `roles_of(token)` (SPEC §14.2): consulta pura de papéis (metadado).

Cobre: contrato do retorno (`()` / `(role,)`), `TypeError`, não mutação, independência de
`kind`/`data`, papéis do perfil REAL (layout só no cabeçalho, `FF 00` e `FF 11`; `glyph` nos
bytes de glifo), R-EV1 (papel não muda tokenização, visão nem validação) e a coerência da SPEC
(v1.5, títulos corrigidos, §14.2). Com ROM, confere as contagens de `layout` no corpus inteiro.
"""
import copy
import json
import sys
import unittest
import zlib
from pathlib import Path

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
FIX = TESTS / 'fixtures'
for _p in (FIX, TESTS, ROOT):
    sys.path.insert(0, str(_p))

import gba_text_format as F  # noqa: E402
from test_protected_files import find_file, find_rom  # noqa: E402  (só utilitários)

LAYOUT_OPS = {'00', '11'}
K = F.TokenKind
_CACHE = {}


def dec():
    if 'dec' not in _CACHE:
        import gba_table_text as tt
        _CACHE['dec'] = tt.Codec.from_tbl(str(FIX / 'minha.tbl')).dec
    return _CACHE['dec']


def profile():
    p = find_file('mario_luigi_ss.json')
    if p is None:
        raise unittest.SkipTest('perfil real ausente neste checkout')
    return json.loads(p.read_text(encoding='utf-8'))


def spec(prof=None):
    return F.FormatSpec.from_profile(prof if prof is not None else profile(), dec=dec())


def toks(hexstr, sp=None):
    return F.tokenize(bytes.fromhex(hexstr.replace(' ', '')), sp or spec(), dec()).tokens


# ------------------------------------------------------------------ contrato
class RolesOfContractTest(unittest.TestCase):
    def test_exportado_e_chamavel(self):
        self.assertIn('roles_of', F.__all__)
        self.assertTrue(callable(F.roles_of))

    def test_sem_papel_devolve_tupla_vazia(self):
        r = F.roles_of(F.Token(K.RAW, b'a'))
        self.assertIs(type(r), tuple)
        self.assertEqual(r, ())

    def test_com_papel_devolve_tupla_com_o_papel(self):
        r = F.roles_of(F.Token(K.COMMAND, b'\xff\x00', 0, 'layout'))
        self.assertIs(type(r), tuple)
        self.assertEqual(r, ('layout',))

    def test_papel_vazio_conta_como_sem_papel(self):
        self.assertEqual(F.roles_of(F.Token(K.RAW, b'a', 0, '')), ())

    def test_nao_depende_de_kind_nem_de_data(self):
        for kind in (K.HEADER, K.COMMAND, K.RAW, K.TRUNCATED):
            with self.subTest(kind=kind):
                self.assertEqual(F.roles_of(F.Token(kind, b'\x01\x02', 0, 'x')), ('x',))
                self.assertEqual(F.roles_of(F.Token(kind, b'\x01\x02', 0, None)), ())

    def test_entrada_que_nao_e_token_levanta_typeerror(self):
        class Falso:
            role = 'layout'
        for bad in (None, 'layout', b'\xff\x00', 7, {'role': 'layout'}, ['layout'], Falso()):
            with self.subTest(tipo=type(bad).__name__):
                with self.assertRaises(TypeError):
                    F.roles_of(bad)

    def test_nao_muta_o_token_e_e_deterministica(self):
        t = F.Token(K.COMMAND, b'\xff\x11\x01', 3, 'layout')
        snap = (t.kind, t.data, t.offset, t.role)
        a, b = F.roles_of(t), F.roles_of(t)
        self.assertEqual(a, b)
        self.assertEqual((t.kind, t.data, t.offset, t.role), snap)
        with self.assertRaises(Exception):          # Token é frozen
            t.role = 'outro'
        with self.assertRaises(TypeError):          # retorno imutável
            a[0] = 'outro'

    def test_so_um_argumento(self):
        with self.assertRaises(TypeError):
            F.roles_of()
        with self.assertRaises(TypeError):
            F.roles_of(F.Token(K.RAW, b'a'), 'extra')


# ------------------------------------------------------------------ perfil real
class RolesOfRealProfileTest(unittest.TestCase):
    def test_cabecalho_tem_papel_layout(self):
        t = toks('16 05 FF 0B 01 41')
        self.assertEqual(t[0].kind, K.HEADER)
        self.assertEqual(F.roles_of(t[0]), ('layout',))

    def test_ff_00_e_ff_11_layout_e_demais_comandos_sem_papel(self):
        """Um comando por mensagem, para os 26 ops do perfil real."""
        sp = spec()
        self.assertEqual(len(sp.commands), 26)
        for c in sp.commands.values():
            op = f'{c.op:02X}'
            body = f'FF {op}' + (f' {min(c.param_values):02X}' if c.length == 3 else '')
            with self.subTest(op=op):
                cmd = [t for t in toks('16 05 ' + body, sp) if t.kind is K.COMMAND]
                self.assertEqual(len(cmd), 1, body)
                self.assertEqual(cmd[0].hex[2:4], op)
                self.assertEqual(F.roles_of(cmd[0]), ('layout',) if op in LAYOUT_OPS else ())

    def test_glifos_tem_papel_glyph_e_texto_comum_nao(self):
        t = toks('16 05 1C 1D')
        self.assertEqual(F.roles_of(t[1]), ('glyph',))
        self.assertEqual(F.roles_of(toks('16 05 41 42')[1]), ())
        self.assertEqual(F.roles_of(toks('16 05 97')[1]), ())      # byte `97` (H13): sem papel

    def test_mensagem_completa_sequencia_de_papeis(self):
        roles = [F.roles_of(t) for t in toks('16 05 FF 0B 01 41 FF 00 1C FF 11 01')]
        self.assertEqual(roles, [('layout',), (), (), ('layout',), ('glyph',), ('layout',)])

    def test_nenhum_papel_alem_de_layout_e_glyph(self):
        seen = set()
        for h in ('16 05 FF 0B 01 41 FF 00 1C FF 11 01', '16 05 FF 35 FF 6E 41', '16 05 FF 0C 05 FF 20 FF 2B'):
            for t in toks(h):
                seen.update(F.roles_of(t))
        self.assertLessEqual(seen, {'layout', 'glyph'})


# ------------------------------------------------------------------ R-EV1 / T11
class RolesAreMetadataTest(unittest.TestCase):
    HEX = '16 05 FF 0B 01 41 FF 00 1C FF 11 01 42'

    def stripped_spec(self):
        p = copy.deepcopy(profile())
        for c in p['text_format']['commands']:
            c.pop('role', None)
        p['text_format']['message_header'].pop('role', None)
        return spec(p)

    def test_remover_papeis_nao_muda_tokenizacao_nem_visao(self):
        a, b = toks(self.HEX), toks(self.HEX, self.stripped_spec())
        self.assertEqual([(t.kind, t.data, t.offset) for t in a], [(t.kind, t.data, t.offset) for t in b])
        self.assertEqual(F.to_view(a, dec()), F.to_view(b, dec()))
        self.assertEqual(b''.join(t.data for t in a), bytes.fromhex(self.HEX.replace(' ', '')))

    def test_remover_papeis_so_muda_o_que_roles_of_devolve(self):
        a, b = toks(self.HEX), toks(self.HEX, self.stripped_spec())
        self.assertEqual([F.roles_of(t) for t in b], [(), (), (), (), ('glyph',), (), ()])
        self.assertNotEqual([F.roles_of(t) for t in a], [F.roles_of(t) for t in b])

    def test_validacao_identica_com_e_sem_papeis(self):
        orig = bytes.fromhex('16 05 FF 0B 01 41 FF 00 FF 11 01'.replace(' ', ''))
        trad = bytes.fromhex('16 05 FF 0B 01 42 FF 00 FF 11 01'.replace(' ', ''))
        ra = F.validate_report(orig, trad, spec(), dec())
        rb = F.validate_report(orig, trad, self.stripped_spec(), dec())
        self.assertEqual(ra.as_tuple(), rb.as_tuple())
        self.assertEqual(ra.error_codes(), rb.error_codes())

    def test_roles_of_nao_altera_o_resultado_do_tokenizador(self):
        r = F.tokenize(bytes.fromhex(self.HEX.replace(' ', '')), spec(), dec())
        before = [(t.kind, t.data, t.offset, t.role) for t in r.tokens]
        for t in r.tokens:
            F.roles_of(t)
        self.assertEqual([(t.kind, t.data, t.offset, t.role) for t in r.tokens], before)


# ------------------------------------------------------------------ SPEC coerente (v1.5)
class SpecConsistencyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        p = find_file('TEXT_FORMAT_SPEC.md')
        if p is None:
            raise unittest.SkipTest('SPEC ausente neste checkout')
        cls.text = p.read_text(encoding='utf-8')

    def test_versao_da_spec_inclui_a_1_5_no_historico(self):
        """A §14.2 nasceu na v1.5 (etapa 10); desde a Atualização 1 a versão corrente é a 1.6."""
        row = next(l for l in self.text.splitlines() if l.startswith('| Versão da especificação'))
        self.assertIn('| 1.6 ', row)
        self.assertNotIn('| 1.4', row)
        self.assertIn('Versão 1.5 (etapa 10)', self.text)
        self.assertIn('Versão 1.6 (Atualização 1)', self.text)

    def test_titulos_corrigidos(self):
        self.assertNotIn('ainda **não** gravado', self.text)
        self.assertNotIn('não implementadas', self.text)
        self.assertIn('## 12. Perfil estendido (gravado na etapa 9)', self.text)
        self.assertIn('## 14. Interfaces (implementadas e previstas', self.text)

    def test_secao_14_2_descreve_roles_of(self):
        self.assertIn('### 14.2 `roles_of` (etapa 10)', self.text)
        self.assertIn('roles_of(token: Token) -> tuple[str, ...]', self.text)

    def test_roles_of_saiu_de_previstas_e_validate_entry_continua_prevista(self):
        prev = self.text.split('**Previstas**', 1)[1].split('---', 1)[0]
        self.assertIn('validate_entry', prev)
        self.assertNotIn('roles_of', prev.split('### 14.1')[0])

    def test_nao_ha_gba_layout_no_projeto(self):
        self.assertFalse((ROOT / 'gba_layout.py').exists())


# ------------------------------------------------------------------ ROM (opcional)
class RolesOfRomTest(unittest.TestCase):
    def setUp(self):
        rom_path = find_rom()
        if rom_path is None:
            self.skipTest('ROM ausente (defina GBA_TEST_ROM)')
        import gba_table_text as tt
        self.tt = tt
        self.rom = tt.read_rom(str(rom_path))
        self.census = json.loads((FIX / 'census_expected.json').read_text(encoding='utf-8'))
        if f'{zlib.crc32(self.rom) & 0xFFFFFFFF:08X}' != self.census['_meta']['rom_crc32']:
            self.skipTest('ROM diferente da usada nas fixtures')

    def test_contagem_de_layout_no_corpus_inteiro(self):
        tt = self.tt
        real = find_file('mario_luigi_ss.json')
        prof = tt.load_profile(str(real))
        codec = tt.Codec.from_tbl(str(FIX / 'minha.tbl'))
        entries, problems = tt.extract_entries(self.rom, prof, codec, tt.Table(self.rom, prof), slots=['all'])
        self.assertEqual(len(problems), 0)
        sp = spec()
        headers = cmd00 = cmd11 = 0
        for e in entries:
            for t in F.tokenize(F._entry_original(e), sp, dec()).tokens:
                if 'layout' not in F.roles_of(t):
                    continue
                if t.kind is K.HEADER:
                    headers += 1
                elif t.kind is K.COMMAND and t.data[1] == 0x00:
                    cmd00 += 1
                elif t.kind is K.COMMAND and t.data[1] == 0x11:
                    cmd11 += 1
                else:
                    self.fail(f'papel layout inesperado em {t.kind} {t.hex}')
        by_op = self.census['commands']['by_op']
        self.assertEqual(headers, self.census['messages']['total'])
        self.assertEqual(cmd00, by_op['00']['n'])
        self.assertEqual(cmd11, by_op['11']['n'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
