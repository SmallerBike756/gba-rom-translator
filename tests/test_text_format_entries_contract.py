#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Atualização 1 — contrato de leitura de entradas `gba-table-text/1` pela CLI.

Só testes e documentação (nenhum código foi alterado):

  1. FIXA o comportamento ATUAL da CLI (`inspect`/`validate`/`census` com `--entries`) nos casos de
     borda auditados. Os itens marcados "comportamento atual" são esquisitices REGISTRADAS em
     docs/SCHEMA_GBA_TABLE_TEXT.md §6; este teste só impede que mudem sem ninguém perceber.
  2. Confere o CONTRATO: a CLI, o `table_text_encoder` do relocator e (com ROM) o `_plan_entry`
     calculam os mesmos bytes de tradução (TD-06: a regra de precedência existe em três cópias).
  3. Confere que o documento do schema lista exatamente os campos que `build_entry` grava.

Os testes só LEEM arquivos do projeto; os JSONs de entrada são gravados em diretório temporário.
"""
import contextlib
import io
import json
import re
import sys
import tempfile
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

SCHEMA = 'gba-table-text/1'
ORIG_HEX = '1605FF0B014869'              # 16 05 | FF 0B 01 | 'H' 'i'
GOOD = '{16}{05}{FF}{0B}{01}Ho'
_C = {}


def tt():
    if 'tt' not in _C:
        import gba_table_text
        _C['tt'] = gba_table_text
    return _C['tt']


def codec():
    if 'codec' not in _C:
        _C['codec'] = tt().Codec.from_tbl(str(FIX / 'minha.tbl'))
    return _C['codec']


def profile_path():
    p = find_file('mario_luigi_ss.json')
    if p is None:
        raise unittest.SkipTest('perfil real ausente neste checkout')
    return p


def entry(eid='a', hexs=ORIG_HEX, **extra):
    d = {'schema': SCHEMA, 'id': eid, 'original_hex': hexs}
    d.update(extra)
    return d


def run(sub, data, *extra, raw=False):
    """Roda a CLI em processo. `data` é a lista de entradas (ou texto cru se raw=True).
    Devolve (código, JSON da saída ou None, stderr)."""
    with tempfile.TemporaryDirectory(prefix='gba_entries_') as d:
        path = Path(d) / 'entries.json'
        path.write_text(data if raw else json.dumps(data), encoding='utf-8')
        argv = [sub, '--profile', str(profile_path()), '--tbl', str(FIX / 'minha.tbl'),
                '--format', 'json', '--entries', str(path), *extra]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = F.main(argv)
            except SystemExit as e:                     # argparse
                code = e.code
        try:
            j = json.loads(out.getvalue())
        except ValueError:
            j = None
        return code, j, err.getvalue()


def vstatus(j):
    return [(r['id'], r['status']) for r in j['results']]


def codes(j, key='entry_errors'):
    return [e['code'] for e in j[key]]


# ============================================================ 1. arquivo de entradas
class EntriesFileTest(unittest.TestCase):
    def test_json_invalido_e_saida_2_nos_tres_comandos(self):
        for sub in ('inspect', 'validate', 'census'):
            with self.subTest(sub=sub):
                code, j, err = run(sub, '{{{', raw=True)
                self.assertEqual(code, 2)
                self.assertIn('JSON', err)

    def test_nao_lista_e_saida_2_nos_tres_comandos(self):
        for sub in ('inspect', 'validate', 'census'):
            with self.subTest(sub=sub):
                code, _, err = run(sub, {'a': 1})
                self.assertEqual(code, 2)
                self.assertIn('lista JSON', err)

    def test_arquivo_inexistente_e_saida_2(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = F.main(['census', '--profile', str(profile_path()), '--tbl', str(FIX / 'minha.tbl'),
                           '--entries', str(FIX / 'nao_existe.json')])
        self.assertEqual(code, 2)

    def test_limit_invalido_e_saida_2(self):
        for bad in ('0', '-1', 'abc'):
            with self.subTest(limit=bad):
                code, _, _ = run('census', [entry(translation=GOOD)], '--limit', bad)
                self.assertEqual(code, 2)

    def test_id_inexistente_e_saida_2(self):
        for sub in ('inspect', 'validate', 'census'):
            with self.subTest(sub=sub):
                code, _, err = run(sub, [entry(translation=GOOD)], '--id', 'zzz')
                self.assertEqual(code, 2)
                self.assertIn('id inexistente', err)

    def test_lista_vazia_e_saida_0(self):
        for sub in ('inspect', 'validate', 'census'):
            with self.subTest(sub=sub):
                code, j, _ = run(sub, [])
                self.assertEqual(code, 0)
        self.assertEqual(run('census', [])[1]['messages']['total'], 0)


# ============================================================ 2. erros da entrada (contrato)
class EntryErrorsTest(unittest.TestCase):
    """Um erro de entrada não interrompe as demais; saída final 1 (SPEC §14.1)."""

    def check(self, bad, expected_code, in_census=True):
        """`in_census=False`: o erro é da TRADUÇÃO, que o `census` não lê (comportamento item 8)."""
        good = entry('ok', translation=GOOD)
        for sub in ('inspect', 'validate', 'census'):
            with self.subTest(sub=sub):
                args = ('--source', 'translation') if sub == 'inspect' else ()
                code, j, _ = run(sub, [good, bad], *args)
                if sub == 'census' and not in_census:
                    self.assertEqual((code, j['entry_errors']), (0, []))
                    continue
                self.assertEqual(code, 1)
                self.assertEqual(codes(j), [expected_code])
        code, j, _ = run('validate', [good, bad])
        self.assertEqual(vstatus(j), [('ok', 'validated'), ('bad', 'entry_error')])

    def test_item_que_nao_e_objeto(self):
        code, j, _ = run('validate', [entry('ok', translation=GOOD), 5, 'x', None])
        self.assertEqual(code, 1)
        self.assertEqual(codes(j), ['entrada_nao_objeto'] * 3)
        self.assertEqual(vstatus(j)[0], ('ok', 'validated'))

    def test_schema_diferente(self):
        self.check(dict(entry('bad', translation=GOOD), schema='x/9'), 'entrada_schema_inesperado')

    def test_sem_schema(self):
        self.check({'id': 'bad', 'original_hex': ORIG_HEX}, 'entrada_schema_inesperado')

    def test_original_hex_impar(self):
        self.check(entry('bad', '160'), 'entrada_original_hex_invalido')

    def test_original_hex_ausente(self):
        self.check({'schema': SCHEMA, 'id': 'bad'}, 'entrada_original_hex_invalido')

    def test_traducao_com_hex_invalido(self):
        self.check(entry('bad', translation='{ZZ}'), 'entrada_traducao_invalida', in_census=False)

    def test_visao_ff_xx_nao_e_aceita_em_translation(self):
        self.check(entry('bad', translation='{16}{05}{FF_0B_01}Ho'), 'entrada_traducao_invalida', in_census=False)

    def test_translation_parts_que_nao_e_lista_de_objetos(self):
        self.check(entry('bad', translation_parts='abc'), 'entrada_traducao_invalida', in_census=False)
        self.check(entry('bad', translation_parts=[1, 2]), 'entrada_traducao_invalida', in_census=False)

    def test_translation_e_parts_divergentes(self):
        self.check(entry('bad', translation=GOOD, translation_parts=[{'type': 'raw', 'hex': '1605'}]),
                   'entrada_traducao_divergente', in_census=False)

    def test_erro_de_entrada_nao_gera_erro_vE(self):
        code, j, _ = run('validate', [entry('bad', '160')])
        self.assertEqual(j['results'][0]['errors'], [])
        self.assertEqual(j['results'][0]['warnings'], [])


# ============================================================ 3. precedência e "não traduzida"
class TranslationRulesTest(unittest.TestCase):
    def test_nao_traduzida_nao_gera_achado(self):
        code, j, _ = run('validate', [entry('a')])
        self.assertEqual((code, vstatus(j)), (0, [('a', 'untranslated')]))

    def test_inspect_source_translation_omite_nao_traduzidas(self):
        code, j, _ = run('inspect', [entry('a'), entry('b', translation=GOOD)], '--source', 'translation')
        self.assertEqual(code, 0)
        self.assertEqual([m['id'] for m in j['messages']], ['b'])
        self.assertEqual(j['untranslated'], ['a'])

    def test_inspect_padrao_usa_o_original_e_inclui_todas(self):
        code, j, _ = run('inspect', [entry('a'), entry('b', translation=GOOD)])
        self.assertEqual([m['id'] for m in j['messages']], ['a', 'b'])
        self.assertEqual(j['untranslated'], [])

    def test_translation_parts_tem_precedencia(self):
        parts = [{'type': 'raw', 'hex': '1605FF0B01'}, {'type': 'text', 'value': 'Ho'}]
        code, j, _ = run('validate', [entry('a', translation_parts=parts)])
        self.assertEqual((code, vstatus(j)), (0, [('a', 'validated')]))

    def test_translation_e_parts_equivalentes_nao_divergem(self):
        parts = [{'type': 'raw', 'hex': '1605FF0B01'}, {'type': 'text', 'value': 'Ho'}]
        code, j, _ = run('validate', [entry('a', translation=GOOD, translation_parts=parts)])
        self.assertEqual((code, j['entry_errors']), (0, []))

    def test_parts_vazio_cai_para_translation(self):
        code, j, _ = run('validate', [entry('a', translation=GOOD, translation_parts=[])])
        self.assertEqual((code, vstatus(j)), (0, [('a', 'validated')]))

    def test_erro_vE_numa_traducao_valida_para_o_codec(self):
        """Tradução sem o cabeçalho/comando do original: V-E1, saída 1 (não é erro de entrada)."""
        code, j, _ = run('validate', [entry('a', translation='{16}{05}Ho')])
        self.assertEqual(code, 1)
        self.assertEqual(j['entry_errors'], [])
        self.assertIn('V-E1', [e['code'] for e in j['results'][0]['errors']])


# ============================================================ 4. COMPORTAMENTO ATUAL (SCHEMA §6)
class CurrentBehaviorTest(unittest.TestCase):
    """Itens da tabela §6 de docs/SCHEMA_GBA_TABLE_TEXT.md. NÃO são contrato: se um deles mudar de
    propósito, atualize o documento e este teste juntos."""

    def test_item2_translation_que_nao_e_texto_e_ignorado_em_silencio(self):
        for bad in (5, 1.5, True, [], {}, None):
            with self.subTest(valor=bad):
                code, j, _ = run('validate', [entry('a', translation=bad)])
                self.assertEqual((code, vstatus(j), j['entry_errors']), (0, [('a', 'untranslated')], []))

    def test_item2_translation_parts_falso_e_ignorado(self):
        for bad in (0, '', [], {}, None):
            with self.subTest(valor=bad):
                code, j, _ = run('validate', [entry('a', translation_parts=bad)])
                self.assertEqual((code, vstatus(j)), (0, [('a', 'untranslated')]))

    def test_item1_translation_so_com_espacos_conta_como_traduzida(self):
        code, j, _ = run('validate', [entry('a', translation='   ')])
        self.assertEqual(vstatus(j), [('a', 'validated')])
        self.assertEqual(code, 1)
        self.assertIn('V-E1', [e['code'] for e in j['results'][0]['errors']])

    def test_item3_original_hex_vazio_e_aceito_em_inspect_e_census(self):
        e = entry('a', '', translation='{16}')
        self.assertEqual(run('inspect', [e])[0], 0)
        code, j, _ = run('census', [e])
        self.assertEqual((code, j['messages']['total'], j['entry_errors']), (0, 1, []))
        code, j, _ = run('validate', [e])
        self.assertEqual(code, 1)
        self.assertIn('V-E1', [x['code'] for x in j['results'][0]['errors']])

    def test_item4_id_duplicado_e_processado_sem_aviso(self):
        data = [entry('a', translation=GOOD), entry('a', translation='{16}{05}Xx')]
        code, j, _ = run('validate', data)
        self.assertEqual(vstatus(j), [('a', 'validated'), ('a', 'validated')])
        self.assertEqual(j['entry_errors'], [])
        self.assertEqual(run('census', data)[1]['messages']['total'], 2)

    def test_item4_com_id_a_primeira_ocorrencia_vence(self):
        data = [entry('a', translation=GOOD), entry('a', translation='{16}{05}Xx')]
        code, j, _ = run('validate', data, '--id', 'a')
        self.assertEqual(code, 0)                       # a segunda (com V-E1) é descartada
        self.assertEqual(vstatus(j), [('a', 'validated')])

    def test_item5_entrada_sem_id_recebe_rotulo_de_posicao(self):
        data = [{'schema': SCHEMA, 'original_hex': ORIG_HEX, 'translation': GOOD}]
        self.assertEqual(vstatus(run('validate', data)[1]), [('#0', 'validated')])

    def test_item6_cli_nao_exige_campos_de_insercao(self):
        """slot, offset_hex, ptr_locations, parts e ROM não são conferidos pela CLI."""
        code, j, _ = run('validate', [entry('a', translation=GOOD)])
        self.assertEqual(code, 0)

    def test_item8_census_ignora_a_traducao(self):
        ok = run('census', [entry('a', translation=GOOD)])[1]
        quebrada = run('census', [entry('a', translation='{ZZ}')])
        self.assertEqual(quebrada[0], 0)
        self.assertEqual(quebrada[1]['entry_errors'], [])
        self.assertEqual(quebrada[1]['commands'], ok['commands'])

    def test_item8_census_conta_nao_traduzidas_como_mensagens(self):
        code, j, _ = run('census', [entry('a'), entry('b', translation=GOOD)])
        self.assertEqual(j['messages']['total'], 2)

    def test_census_nao_conta_entradas_invalidas(self):
        code, j, _ = run('census', [entry('a'), entry('b', '160'), 5])
        self.assertEqual(code, 1)
        self.assertEqual(j['messages']['total'], 1)
        self.assertEqual(codes(j), ['entrada_original_hex_invalido', 'entrada_nao_objeto'])

    def test_terminador_no_corpo_e_contado_no_census_e_acusado_no_validate(self):
        hexs = '1605FF0B01FF0A0048'
        self.assertEqual(run('census', [entry('a', hexs)])[1]['terminator_in_body'], 1)
        code, j, _ = run('validate', [entry('a', hexs, translation=GOOD)])
        self.assertEqual(code, 1)


# ============================================================ 5. contrato CLI × relocator (sem ROM)
class TranslationBytesContractTest(unittest.TestCase):
    """CLI (`_entry_translation`) × `table_text_encoder` do relocator: mesmos bytes e mesmos erros."""

    def setUp(self):
        import gba_relocator
        self.reloc = gba_relocator.table_text_encoder(codec())
        self.parts_orig = codec().decode(bytes.fromhex(ORIG_HEX))

    def cli_bytes(self, e):
        try:
            return F._entry_translation(e, tt(), codec())
        except F._EntryError as ex:
            return ('erro', ex.code)

    def reloc_bytes(self, e):
        try:
            return self.reloc(e)
        except ValueError:
            return ('erro',)

    def case(self, **extra):
        return entry('a', parts=self.parts_orig, **extra)

    def test_mesmos_bytes_nos_casos_validos(self):
        raw = [{'type': 'raw', 'hex': '1605FF0B01'}, {'type': 'text', 'value': 'Ho'}]
        cases = {
            'so_texto': self.case(translation=GOOD),
            'so_parts': self.case(translation_parts=raw),
            'ambos_iguais': self.case(translation=GOOD, translation_parts=raw),
            'parts_vazio_texto': self.case(translation=GOOD, translation_parts=[]),
            'nenhuma': self.case(),
            'texto_vazio': self.case(translation=''),
        }
        for name, e in cases.items():
            with self.subTest(caso=name):
                self.assertEqual(self.cli_bytes(e), self.reloc_bytes(e))
        self.assertEqual(self.cli_bytes(cases['so_texto']), bytes.fromhex('1605FF0B01') + codec().encode_text('Ho'))
        self.assertIsNone(self.cli_bytes(cases['nenhuma']))

    def test_mesmo_erro_na_divergencia(self):
        e = self.case(translation=GOOD, translation_parts=[{'type': 'raw', 'hex': '1605'}])
        self.assertEqual(self.cli_bytes(e), ('erro', 'entrada_traducao_divergente'))
        self.assertEqual(self.reloc_bytes(e), ('erro',))

    def test_mesmo_erro_em_texto_invalido(self):
        for bad in ('{ZZ}', '{16}{05}{FF_0B_01}Ho'):
            with self.subTest(texto=bad):
                e = self.case(translation=bad)
                self.assertEqual(self.cli_bytes(e), ('erro', 'entrada_traducao_invalida'))
                self.assertEqual(self.reloc_bytes(e), ('erro',))

    def test_item7_cli_nao_aplica_check_tags_mas_o_relocator_sim(self):
        """Tradução sem o comando FF 0B 01: a CLI devolve os bytes; o relocator recusa (check_tags)."""
        e = self.case(translation='{16}{05}Ho')
        self.assertEqual(self.cli_bytes(e), bytes.fromhex('1605') + codec().encode_text('Ho'))
        self.assertEqual(self.reloc_bytes(e), ('erro',))


# ============================================================ 6. documento do schema × build_entry
class SchemaDocTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        p = find_file('SCHEMA_GBA_TABLE_TEXT.md')
        if p is None:
            raise unittest.SkipTest('documento do schema ausente neste checkout')
        cls.text = p.read_text(encoding='utf-8')

    def fields_of(self, section_title):
        sec = self.text.split(section_title, 1)[1].split('\n\n', 2)
        table = '\n'.join(sec[1:])
        names = []
        for row in table.split('\n\n')[0].splitlines():
            if row.startswith('| `'):
                names += re.findall(r'`([a-z_]+)`', row.split('|')[1])
        return names

    def test_campos_documentados_sao_exatamente_os_de_build_entry(self):
        prof = tt().load_profile(str(profile_path()))
        slot = prof.slots[0][0]
        e = tt().build_entry(prof, codec(), slot, 0x100, [0], [0x4EA614], bytes.fromhex(ORIG_HEX))
        documented = self.fields_of('Campos gravados por `build_entry` na extração:')
        self.assertEqual(sorted(documented), sorted(e))
        self.assertEqual(e['schema'], SCHEMA)
        self.assertEqual(e['translation'], '')

    def test_campos_opcionais_documentados(self):
        opt = self.fields_of('Campos **opcionais**, não gravados pela extração:')
        self.assertEqual(sorted(opt), ['status', 'status_detail', 'translation_parts'])

    def test_schema_literal_do_documento_igual_ao_do_codigo(self):
        self.assertEqual(tt().SCHEMA, SCHEMA)
        self.assertEqual(F.ENTRY_SCHEMA, SCHEMA)
        self.assertIn('`"gba-table-text/1"`', self.text)

    def test_documento_declara_os_comportamentos_atuais(self):
        sec = self.text.split('## 6. Comportamentos atuais', 1)[1].split('## 7.', 1)[0]
        self.assertEqual(len(re.findall(r'^\| \d+ \|', sec, re.M)), 10)
        self.assertIn('NÃO são contrato', self.text)

    def test_status_gravados_pelo_codigo_aparecem_no_documento(self):
        src = (ROOT / 'gba_relocator.py').read_text(encoding='utf-8', errors='replace')
        for st in ('untranslated', 'noop', 'not_applied'):
            self.assertIn(f"'{st}'", src)
            self.assertIn(st, self.text)


# ============================================================ 7. com ROM: CLI × _plan_entry
class PlanEntryContractRomTest(unittest.TestCase):
    def setUp(self):
        rom_path = find_rom()
        if rom_path is None:
            self.skipTest('ROM ausente (defina GBA_TEST_ROM)')
        self.rom = tt().read_rom(str(rom_path))
        census = json.loads((FIX / 'census_expected.json').read_text(encoding='utf-8'))
        if f'{zlib.crc32(self.rom) & 0xFFFFFFFF:08X}' != census['_meta']['rom_crc32']:
            self.skipTest('ROM diferente da usada nas fixtures')

    def test_cli_e_plan_entry_calculam_os_mesmos_bytes(self):
        prof = tt().load_profile(str(profile_path()))
        table = tt().Table(self.rom, prof)
        entries, problems = tt().extract_entries(self.rom, prof, codec(), table, slots=['all'])
        self.assertEqual(len(problems), 0)
        term = prof.terminator
        sample = [e for e in entries if e['slot'] == prof.slots[prof.target_slot_index][0]
                  and any(p['type'] == 'text' and p['value'] for p in e['parts'])][:60] \
            if hasattr(prof, 'target_slot_index') else entries[:60]
        self.assertGreater(len(sample), 20)
        checked = {'unchanged': 0, 'translated': 0}
        for e in sample:
            for variant in ('text', 'parts', 'both', 'mutated'):
                x = dict(e)
                x.pop('translation_parts', None)
                parts = [dict(p) for p in e['parts']]
                if variant == 'mutated':
                    i = next(k for k, p in enumerate(parts) if p['type'] == 'text' and p['value'])
                    ch = 'X' if parts[i]['value'][0] != 'X' else 'Y'
                    parts[i]['value'] = ch + parts[i]['value'][1:]
                    x['translation'] = tt().Codec.parts_to_text(parts)
                elif variant == 'text':
                    x['translation'] = e['original_text']
                elif variant == 'parts':
                    x['translation'] = ''
                    x['translation_parts'] = parts
                else:
                    x['translation'] = e['original_text']
                    x['translation_parts'] = parts
                with self.subTest(id=e['id'], variant=variant):
                    status, plan, errs, _ = tt()._plan_entry(self.rom, prof, codec(), dict(x))
                    cli = F._entry_translation(x, tt(), codec())
                    if status == 'translated':
                        self.assertEqual(cli + term, plan['new'])
                    else:
                        self.assertEqual(status, 'unchanged', errs)
                        self.assertEqual(cli, bytes.fromhex(e['original_hex']))
                    checked[status] += 1
        self.assertGreater(checked['unchanged'], 0)
        self.assertGreater(checked['translated'], 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
