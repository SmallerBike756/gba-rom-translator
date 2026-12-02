#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Etapa 9 — a seção `text_format` gravada no perfil REAL (profiles/mario_luigi_ss.json).

Garante que a mudança foi ADITIVA e fiel à especificação:
  - a cópia `.before` é a original (834 bytes, SHA-256 conhecido) e nada além de
    `text_format` mudou no perfil real (nem os bytes do texto anterior);
  - `text_format` real == `text_format` do perfil de teste (modelo de referência);
  - estrutura dos 26 comandos conferida contra a SPEC §7 (valores escritos aqui,
    à mão) e contra o censo esperado das fixtures (`census_expected.json`), que
    NÃO depende do perfil;
  - papéis de layout: somente cabeçalho, `FF 00` e `FF 11` (metadado, R-EV1);
  - o perfil real carrega em `FormatSpec`, passa em `check-profile` (saída 0) e
    continua carregando no `load_profile` antigo, com os mesmos campos de antes.

Os testes só LEEM arquivos. O teste com ROM (census) fica separado e é ignorado sem ela.
"""
import contextlib
import copy
import hashlib
import io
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

BEFORE_SHA256 = 'e059504dc8f9de7562bad2eea102e05ad4f7f4b51aa263be54de15b88eeca424'
BEFORE_SIZE = 834

# SPEC §7 (escrito à mão, independente do perfil): op -> (comprimento, estrutura)
SPEC_COMMANDS = {
    '00': (2, 'C'), '01': (3, 'C'), '03': (2, 'C'), '04': (2, 'C'), '05': (2, 'C'),
    '0B': (3, 'C'), '0C': (3, 'C'), '0D': (3, 'C'), '0E': (3, 'P'), '0F': (3, 'C'),
    '10': (3, 'P'), '11': (3, 'C'), '20': (2, 'C'), '24': (2, 'P'), '25': (2, 'C'),
    '29': (2, 'C'), '2B': (2, 'C'), '2D': (2, 'C'), '30': (2, 'P'), '31': (2, 'C'),
    '32': (2, 'P'), '33': (2, 'C'), '34': (2, 'C'), '35': (2, 'C'), '41': (2, 'C'),
    '6E': (2, 'C'),
}
SPEC_GLYPHS = ['01', '02', '03', '04', '12', '13', '14', '15', '16', '17', '18', '19',
               '1A', '1B', '1C', '1D', '1E', '1F']
SPEC_LAYOUT_ROLES = {'00', '11'}          # + cabeçalho
SPEC_HYPOTHESIS_OPS = {'00', '01', '0C', '0D', '11', '20', '29', '2B', '2D', '35', '6E'}  # H1-H7, H10, H12
SPEC_FF_COMMANDS_TOTAL = 94162


def load_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def real_path():
    p = find_file('mario_luigi_ss.json')
    if p is None:
        raise unittest.SkipTest('perfil real ausente neste checkout')
    return p


def real():
    return load_json(real_path())


def tf():
    return real()['text_format']


def by_op():
    return {c['op']: c for c in tf()['commands']}


_DEC = {}


def dec():
    if not _DEC:
        import gba_table_text as tt
        _DEC['dec'] = tt.Codec.from_tbl(str(FIX / 'minha.tbl')).dec
    return _DEC['dec']


# ------------------------------------------------------------------ cópia de segurança
class BeforeBackupTest(unittest.TestCase):
    def test_before_e_a_copia_exata_do_perfil_original(self):
        b = (FIX / 'mario_luigi_ss.before.json').read_bytes()
        self.assertEqual(len(b), BEFORE_SIZE)
        self.assertEqual(hashlib.sha256(b).hexdigest(), BEFORE_SHA256)

    def test_before_nao_tem_text_format(self):
        self.assertNotIn('text_format', load_json(FIX / 'mario_luigi_ss.before.json'))

    def test_before_carrega_como_formato_desativado(self):
        spec = F.FormatSpec.from_profile_file(FIX / 'mario_luigi_ss.before.json', dec=dec())
        self.assertFalse(spec.enabled)
        self.assertEqual(spec.terminator, b'\xff\x0a\x00')


# ------------------------------------------------------------------ mudança aditiva
class AdditiveChangeTest(unittest.TestCase):
    def test_unica_chave_nova_e_text_format(self):
        r, b = real(), load_json(FIX / 'mario_luigi_ss.before.json')
        self.assertEqual(set(r) - set(b), {'text_format'})
        self.assertEqual(set(b) - set(r), set())

    def test_demais_campos_identicos_ao_before(self):
        r, b = real(), load_json(FIX / 'mario_luigi_ss.before.json')
        r.pop('text_format')
        self.assertEqual(r, b)

    def test_texto_original_preservado_byte_a_byte_como_prefixo(self):
        """Nada do conteúdo anterior foi reescrito: só se acrescentou antes do `}` final."""
        raw = real_path().read_bytes()
        old = (FIX / 'mario_luigi_ss.before.json').read_bytes()
        self.assertTrue(old.endswith(b'\n}\n'))
        self.assertTrue(raw.startswith(old[:-len(b'\n}\n')]))
        self.assertTrue(raw.endswith(b'\n}\n'))
        self.assertNotIn(b'\r', raw, 'o perfil original era LF; deve continuar LF')

    def test_text_format_real_igual_ao_do_perfil_de_teste(self):
        fixture = load_json(FIX / 'profile_textformat_test.json')
        self.assertEqual(tf(), fixture['text_format'])

    def test_ordem_das_chaves_da_secao_igual_a_da_fixture(self):
        fixture = load_json(FIX / 'profile_textformat_test.json')
        self.assertEqual(list(tf()), list(fixture['text_format']))
        self.assertEqual([c['op'] for c in tf()['commands']],
                         [c['op'] for c in fixture['text_format']['commands']])

    def test_load_profile_antigo_le_os_mesmos_campos_de_antes(self):
        import dataclasses
        import gba_table_text as tt
        a = dataclasses.asdict(tt.load_profile(str(real_path())))
        b = dataclasses.asdict(tt.load_profile(str(FIX / 'mario_luigi_ss.before.json')))
        a.pop('source', None)
        b.pop('source', None)
        self.assertEqual(a, b)
        self.assertEqual(a['name'], 'mario_luigi_ss_europe')


# ------------------------------------------------------------------ estrutura × SPEC
class StructureVsSpecTest(unittest.TestCase):
    def test_versao_e_chaves_da_secao(self):
        self.assertEqual(tf()['version'], 1)
        self.assertEqual(set(tf()), {'version', 'message_header', 'glyph_bytes', 'commands'})

    def test_26_comandos_com_ops_unicos_iguais_ao_catalogo_da_spec(self):
        ops = [c['op'] for c in tf()['commands']]
        self.assertEqual(len(ops), 26)
        self.assertEqual(len(set(ops)), 26)
        self.assertEqual(set(ops), set(SPEC_COMMANDS))
        self.assertNotIn('0A', ops, 'FF 0A 00 é o terminador e não pode ser comando')

    def test_comprimento_e_estrutura_de_cada_comando_conferem_com_a_spec(self):
        for op, (length, structure) in SPEC_COMMANDS.items():
            with self.subTest(op=op):
                c = by_op()[op]
                self.assertEqual(c['length'], length)
                self.assertEqual(c['structure'], structure)
                self.assertEqual(c['evidence_level'], 'observed')

    def test_param_values_so_nos_comandos_de_3_bytes(self):
        for op, c in by_op().items():
            with self.subTest(op=op):
                if c['length'] == 3:
                    self.assertTrue(c['param_values'], 'comando de 3 bytes sem argumentos observados')
                    self.assertEqual(len(c['param_values']), len(set(c['param_values'])))
                else:
                    self.assertIsNone(c['param_values'])

    def test_comandos_de_3_bytes_sao_exatamente_os_da_continuidade(self):
        three = {op for op, c in by_op().items() if c['length'] == 3}
        self.assertEqual(three, {'01', '0B', '0C', '0D', '0E', '0F', '10', '11'})

    def test_n_e_param_values_conferem_com_o_censo_das_fixtures(self):
        """`census_expected.json` foi medido pelo oráculo; não depende do perfil."""
        census = load_json(FIX / 'census_expected.json')['commands']
        cmds = by_op()
        self.assertEqual(set(census['by_op']), set(cmds))
        for op, c in cmds.items():
            with self.subTest(op=op):
                self.assertEqual(c['n'], census['by_op'][op]['n'])
                if c['length'] == 3:
                    self.assertEqual(set(c['param_values']), set(census['by_op'][op]['params']))
        self.assertEqual(sum(c['n'] for c in cmds.values()), census['total'])
        self.assertEqual(census['total'], SPEC_FF_COMMANDS_TOTAL)

    def test_ff_0c_tem_24_valores_todos_multiplos_de_5(self):
        pv = by_op()['0C']['param_values']
        self.assertEqual(len(pv), 24)
        self.assertIn('FF', pv)
        for v in pv:
            self.assertEqual(int(v, 16) % 5, 0, v)

    def test_cabecalho(self):
        h = tf()['message_header']
        self.assertTrue(h['enabled'])
        self.assertEqual(h['length'], 2)
        self.assertEqual(h['evidence_level'], 'observed')

    def test_glyph_bytes(self):
        self.assertEqual(tf()['glyph_bytes'], SPEC_GLYPHS)
        for g in tf()['glyph_bytes']:
            self.assertLess(int(g, 16), 0x20)


# ------------------------------------------------------------------ papéis de layout (metadado)
class LayoutRolesTest(unittest.TestCase):
    def test_papeis_registrados_apenas_onde_a_spec_preve(self):
        h = tf()['message_header']
        self.assertEqual(h['role'], 'layout')
        self.assertEqual(h['preservation'], 'layout')
        self.assertEqual({op for op, c in by_op().items() if 'role' in c}, SPEC_LAYOUT_ROLES)
        for op in SPEC_LAYOUT_ROLES:
            c = by_op()[op]
            self.assertEqual((c['role'], c['preservation']), ('layout', 'layout'), op)

    def test_demais_comandos_sao_exact_sem_papel(self):
        for op, c in by_op().items():
            if op not in SPEC_LAYOUT_ROLES:
                with self.subTest(op=op):
                    self.assertEqual(c['preservation'], 'exact')
                    self.assertNotIn('role', c)

    def test_hipoteses_so_como_metadado_e_so_nos_comandos_esperados(self):
        self.assertEqual({op for op, c in by_op().items() if 'hypothesis' in c}, SPEC_HYPOTHESIS_OPS)
        for op, c in by_op().items():
            if 'hypothesis' in c:
                with self.subTest(op=op):
                    self.assertEqual(c['hypothesis']['level'], 'hypothesis')
                    self.assertTrue(c['hypothesis']['summary'])
                    self.assertEqual(c['evidence_level'], 'observed',
                                     'evidência da ESTRUTURA continua observed (R-EV1)')

    def test_nenhum_nivel_emulator_confirmed(self):
        text = json.dumps(tf())
        self.assertNotIn('emulator_confirmed', text)


# ------------------------------------------------------------------ carga no módulo
class LoadRealProfileTest(unittest.TestCase):
    def test_validate_format_section_sem_achados(self):
        rep = F.validate_format_section(real(), dec=dec())
        self.assertTrue(rep.ok)
        self.assertEqual(rep.error_codes(), [])

    def test_formatspec_habilitado_com_26_comandos(self):
        spec = F.FormatSpec.from_profile_file(real_path(), dec=dec())
        self.assertTrue(spec.enabled)
        self.assertEqual(spec.version, 1)
        self.assertEqual(len(spec.commands), 26)
        self.assertEqual(spec.terminator, b'\xff\x0a\x00')
        self.assertEqual(spec.header.length, 2)

    def test_parser_view_igual_a_do_perfil_de_teste(self):
        a = F.FormatSpec.from_profile_file(real_path(), dec=dec()).parser_view()
        b = F.FormatSpec.from_profile_file(FIX / 'profile_textformat_test.json', dec=dec()).parser_view()
        self.assertEqual(a, b)
        self.assertEqual(len(a['commands']), 26)

    def test_r_ev1_metadados_nao_mudam_o_parser(self):
        """Remover role/hypothesis/n/evidence_level não altera `parser_view`."""
        full = F.FormatSpec.from_profile(real(), dec=dec()).parser_view()
        stripped = copy.deepcopy(real())
        for c in stripped['text_format']['commands']:
            for k in ('role', 'hypothesis', 'n'):
                c.pop(k, None)
        stripped['text_format']['message_header'].pop('role', None)
        stripped['text_format']['message_header'].pop('hypothesis', None)
        self.assertEqual(F.FormatSpec.from_profile(stripped, dec=dec()).parser_view(), full)

    def test_carga_nao_altera_o_arquivo(self):
        p = real_path()
        before = hashlib.sha256(p.read_bytes()).hexdigest()
        F.FormatSpec.from_profile_file(p, dec=dec())
        self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), before)


# ------------------------------------------------------------------ CLI (somente leitura)
class RealProfileCliTest(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = F.main([str(a) for a in argv])
        return code, out.getvalue(), err.getvalue()

    def test_check_profile_do_perfil_real_sai_com_0(self):
        code, out, _ = self.run_cli(['check-profile', '--profile', real_path(),
                                     '--tbl', FIX / 'minha.tbl', '--format', 'json'])
        self.assertEqual(code, 0)
        j = json.loads(out)
        self.assertTrue(j['ok'])
        self.assertTrue(j['enabled'])
        self.assertEqual((j['errors'], j['warnings']), ([], []))
        self.assertEqual(j['summary']['commands'], 26)
        self.assertEqual(j['summary']['glyph_bytes'], 18)
        self.assertEqual(j['summary']['header'], {'enabled': True, 'length': 2})
        self.assertEqual(j['summary']['terminator'], 'FF0A00')

    def test_check_profile_do_before_continua_desativado(self):
        code, out, _ = self.run_cli(['check-profile', '--profile', FIX / 'mario_luigi_ss.before.json',
                                     '--tbl', FIX / 'minha.tbl', '--format', 'json'])
        j = json.loads(out)
        self.assertFalse(j['enabled'])

    def test_inspect_com_perfil_real_tokeniza_mensagem_de_exemplo(self):
        code, out, _ = self.run_cli(['inspect', '--profile', real_path(), '--tbl', FIX / 'minha.tbl',
                                     '--hex', '16 05 FF 0B 01 48 69', '--format', 'json'])
        self.assertEqual(code, 0)
        self.assertIn('{FF_0B_01}', out)


# ------------------------------------------------------------------ ROM (opcional)
class RealProfileRomTest(unittest.TestCase):
    def setUp(self):
        rom_path = find_rom()
        if rom_path is None:
            self.skipTest('ROM ausente (defina GBA_TEST_ROM)')
        import gba_table_text as tt
        self.tt = tt
        self.rom = tt.read_rom(str(rom_path))
        self.census = load_json(FIX / 'census_expected.json')
        if f'{zlib.crc32(self.rom) & 0xFFFFFFFF:08X}' != self.census['_meta']['rom_crc32']:
            self.skipTest('ROM diferente da usada nas fixtures')

    def test_census_via_cli_com_o_perfil_real_igual_ao_esperado(self):
        import tempfile
        tt = self.tt
        profile = tt.load_profile(str(real_path()))
        table = tt.Table(self.rom, profile)
        codec = tt.Codec.from_tbl(str(FIX / 'minha.tbl'))
        entries, problems = tt.extract_entries(self.rom, profile, codec, table, slots=['all'])
        self.assertEqual(len(problems), 0)
        with tempfile.TemporaryDirectory(prefix='gba_real_') as d:
            path = Path(d) / 'entries.json'
            path.write_text(json.dumps(entries, ensure_ascii=False), encoding='utf-8')
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = F.main(['census', '--profile', str(real_path()), '--tbl', str(FIX / 'minha.tbl'),
                               '--entries', str(path), '--format', 'json'])
        self.assertEqual(code, 0)
        j = json.loads(out.getvalue())
        exp = self.census
        self.assertEqual(j['messages'], exp['messages'])
        self.assertEqual((j['body_bytes'], j['ff_bytes']), (exp['body_bytes'], exp['ff_bytes']))
        self.assertEqual(j['commands'], exp['commands'])
        self.assertEqual(j['tokens_by_kind'], exp['tokens_by_kind'])
        self.assertEqual(j['raw_byte_counts'], exp['raw_byte_counts'])
        self.assertEqual(j['last_token'], exp['last_token'])
        self.assertEqual((j['tokenization_warnings'], j['terminator_in_body'], j['entry_errors']), ({}, 0, []))


if __name__ == '__main__':
    unittest.main(verbosity=2)
