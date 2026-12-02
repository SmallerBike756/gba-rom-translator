#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Etapa 8 — CLI somente leitura (`python gba_text_format.py ...`), contrato em
docs/TEXT_FORMAT_SPEC.md §14.1 e §4.1 (corpo × terminador).

Fontes das expectativas (nenhuma é "a própria CLI rodando"):
  * fixtures (`messages_*`, `validation_cases.json`, `census_expected.json`);
  * contagens independentes feitas sobre os tokens guardados nas fixtures;
  * valores escritos à mão, com offsets contados byte a byte.

Provas de "somente leitura" (três independentes):
  1. snapshots (hash, tamanho, mtime, listagem) de TODOS os arquivos de entrada;
  2. bloqueio ATIVO de qualquer escrita enquanto a CLI roda (se tentar, o teste falha);
  3. subprocesso em uma cópia do projeto: nada novo no disco (nem bytecode).

Testes que dependem da ROM real ficam em `RomCliTest` e são ignorados sem ela.
"""
import ast
import contextlib
import copy
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
FIX = TESTS / 'fixtures'
for _p in (FIX, TESTS, ROOT):
    sys.path.insert(0, str(_p))

import gba_text_format as F  # noqa: E402
import fixture_oracle as O  # noqa: E402  (aqui só como construtor de bytes/tokens)
from test_protected_files import find_file, find_rom  # noqa: E402  (só utilitários)
from test_text_format_tokenizer import gen_message  # noqa: E402  (só gerador)

C = F.Codes
# códigos de erro de ENTRADA: literais da SPEC §14.1 (independentes do módulo)
E_NAO_OBJETO = 'entrada_nao_objeto'
E_SCHEMA = 'entrada_schema_inesperado'
E_ORIGINAL_HEX = 'entrada_original_hex_invalido'
E_DIVERGENTE = 'entrada_traducao_divergente'
E_TRADUCAO_INVALIDA = 'entrada_traducao_invalida'
TERM = b'\xff\x0a\x00'
SRC_PATH = ROOT / 'gba_text_format.py'
_STATE = {}


def load(name):
    return json.loads((FIX / name).read_text(encoding='utf-8'))


def cli(argv):
    """Roda F.main em processo, capturando stdout/stderr. Devolve (código, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = F.main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


def cli_json(argv):
    code, out, err = cli(list(argv) + ['--format', 'json'])
    return code, (json.loads(out) if out.strip() else None), err


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ------------------------------------------------------------------ espaço de trabalho
def make_entry(eid, hexbody, slot='English', rec=0, translation='', parts=None, **extra):
    """Entrada no mesmo formato de gba_table_text.build_entry (campos usados pela CLI)."""
    e = {'schema': 'gba-table-text/1', 'id': eid, 'slot': slot, 'records': [rec],
         'offset_hex': '0x%08X' % (0x100 + rec), 'ptr_locations': [], 'terminator_hex': 'FF0A00',
         'raw_size': len(hexbody) // 2 + 3, 'original_hex': hexbody, 'translation': translation}
    if parts is not None:
        e['translation_parts'] = parts
    e.update(extra)
    return e


def synth(cid):
    return next(x for x in load('messages_synthetic.json')['cases'] if x['id'] == cid)


def text_runs(canon, repl):
    """Troca cada corrida de texto de uma forma canônica `{XX}` (as tags ficam)."""
    return re.sub(r'(?:^|(?<=\}))([^{}]+)', lambda m: repl, canon)


def workspace():
    """Diretório temporário com perfil, .tbl e vários JSON de entradas (criado uma vez)."""
    if 'ws' in _STATE:
        return _STATE['ws']
    import gba_table_text as tt
    codec = tt.Codec.from_tbl(str(FIX / 'minha.tbl'))
    ws = Path(tempfile.mkdtemp(prefix='gba_cli_'))
    shutil.copy(FIX / 'profile_textformat_test.json', ws / 'profile.json')
    shutil.copy(FIX / 'minha.tbl', ws / 'minha.tbl')

    s02 = synth('s02-quebra-e-pausa')
    base = s02['canonical']                                           # {16}{05}{FF}{0B}{01}A{FF}{00}B...
    ok_text = text_runs(base, 'Zz')
    ok_bytes = codec.encode_parts(codec.parse_text(ok_text))
    entries = [
        make_entry('e-ok', s02['hex'], translation=ok_text, rec=0),                         # só texto muda
        make_entry('e-swap', s02['hex'], rec=1,
                   translation='{16}{05}{FF}{0B}{01}A{FF}{0C}{1E}B{FF}{00}C'),            # troca de ordem
        make_entry('e-lost', s02['hex'], rec=2,
                   translation='{16}{05}{FF}{0B}{01}AB{FF}{0C}{1E}C'),                    # perde FF 00
        make_entry('e-term', s02['hex'], rec=3,
                   translation=base + '{FF}{0A}{00}'),                                      # terminador no corpo
        make_entry('e-untranslated', s02['hex'], rec=4),                                     # tradução vazia
        make_entry('e-parts', s02['hex'], rec=5, parts=codec.decode(ok_bytes)),              # só translation_parts
        make_entry('e-parts-text-ok', s02['hex'], rec=6, translation=ok_text,
                   parts=codec.decode(ok_bytes)),                                            # os dois e iguais
    ]
    (ws / 'entries.json').write_text(json.dumps(entries, ensure_ascii=False, indent=1), encoding='utf-8')

    bad = [
        make_entry('b-ok', s02['hex'], translation=ok_text, rec=0),
        make_entry('b-diverge', s02['hex'], rec=1, translation=ok_text,
                   parts=codec.decode(bytes.fromhex(s02['hex']))),                           # divergem
        make_entry('b-texto-invalido', s02['hex'], rec=2, translation='{16}{05}\u2603'),     # sem mapeamento
        make_entry('b-visao-nao-vale', s02['hex'], rec=3, translation='{16}{05}{FF_35}'),    # visão não é persistida
        make_entry('b-schema', s02['hex'], rec=4, schema='outro/9'),
        make_entry('b-hex-invalido', 'ZZ', rec=5, translation=ok_text),
        {k: v for k, v in make_entry('b-sem-hex', s02['hex'], rec=6, translation=ok_text).items()
         if k != 'original_hex'},
        'texto solto',
        make_entry('b-ok2', s02['hex'], translation=ok_text, rec=8),
    ]
    (ws / 'entries_bad.json').write_text(json.dumps(bad, ensure_ascii=False, indent=1), encoding='utf-8')

    real = load('messages_real.json')['cases']
    (ws / 'entries_real.json').write_text(json.dumps([make_entry(x['id'], x['hex'], slot=x['slot'], rec=x['record']) for x in real], ensure_ascii=False, indent=1), encoding='utf-8')

    synt = load('messages_synthetic.json')['cases']
    (ws / 'entries_synth.json').write_text(
        json.dumps([make_entry(x['id'], x['hex'], rec=k) for k, x in enumerate(synt)],
                   ensure_ascii=False, indent=1), encoding='utf-8')

    (ws / 'not_a_list.json').write_text('{"entries": []}', encoding='utf-8')
    (ws / 'broken.json').write_text('{ isto não é json', encoding='utf-8')
    prof = json.loads((FIX / 'profile_textformat_test.json').read_text(encoding='utf-8'))
    p = copy.deepcopy(prof)
    del p['text_format']
    (ws / 'profile_disabled.json').write_text(json.dumps(p), encoding='utf-8')
    p = copy.deepcopy(prof)
    p['text_format']['commands'][0]['length'] = 7                      # op 00
    (ws / 'profile_invalid.json').write_text(json.dumps(p), encoding='utf-8')
    p = copy.deepcopy(prof)
    del p['terminator']
    (ws / 'profile_no_terminator.json').write_text(json.dumps(p), encoding='utf-8')
    (ws / 'profile_list.json').write_text('[]', encoding='utf-8')
    _STATE['ws'] = ws
    return ws


def tearDownModule():
    ws = _STATE.pop('ws', None)
    if ws is not None:
        shutil.rmtree(ws, ignore_errors=True)


def W(name):
    return str(workspace() / name)


def P(profile='profile.json'):
    """Argumentos comuns --profile/--tbl."""
    return ['--profile', W(profile), '--tbl', W('minha.tbl')]


# ================================================================== contrato (SPEC §14.1)
class ContractDocsTest(unittest.TestCase):
    SUBS = ('check-profile', 'inspect', 'validate', 'census')

    def spec_section(self):
        path = ROOT / 'docs' / 'TEXT_FORMAT_SPEC.md'
        if not path.is_file():
            self.skipTest('docs/TEXT_FORMAT_SPEC.md ausente neste checkout')
        t = path.read_text(encoding='utf-8')
        return t[t.index('### 14.1'):t.index('## 15.')], t

    def test_todo_subcomando_e_toda_opcao_estao_documentados(self):
        sec, _ = self.spec_section()
        code, out, _ = cli(['--help'])
        self.assertEqual(code, 0)
        for sub in self.SUBS:
            self.assertIn(sub, out)
            self.assertIn(f'`{sub}`', sec, f'subcomando {sub} sem contrato na SPEC')
        flags = set()
        for sub in self.SUBS:
            code, out, _ = cli([sub, '--help'])
            self.assertEqual(code, 0, sub)
            flags |= set(re.findall(r'(?<![\w-])--[a-z][a-z-]*', out)) - {'--help'}
        documented = set(re.findall(r'(?<![\w-])--[a-z][a-z-]*', sec))
        self.assertEqual(sorted(flags - documented), [], 'opções da CLI sem contrato na SPEC')

    def test_spec_define_codigos_de_saida_leitura_e_garantias(self):
        sec, _ = self.spec_section()
        sec = sec.replace('**', '')
        for needle in ('Nunca escreve', 'não existe `--output`', 'sob demanda', '`0` = sem achados',
                       '`1` = achados', '`2` = uso ou entrada inválidos', 'espelha o `_plan_entry`',
                       '`translation_parts` tem precedência', 'não traduzida', 'entrada_traducao_divergente',
                       'não é aceita dentro de `translation`', 'exigem a seção `text_format`',
                       'validate_entry', 'id = "pair"'):
            self.assertIn(needle, sec, needle)

    def test_spec_registra_o_contrato_corpo_x_terminador(self):
        _, t = self.spec_section()
        sec = t[t.index('### 4.1'):t.index('## 5. Regras de tokenização')]
        for needle in ('sem o terminador final', '`terminator_hex`', '**à parte**'.replace('**', ''),
                       'dado separado', 'dentro** do corpo traduzido', 'V-E2',
                       '(corpo + terminador).find(terminador) != len(corpo)', 'borda'):
            self.assertIn(needle.replace('**', ''), sec.replace('**', ''), needle)
        self.assertRegex(t, r'\| Versão da especificação \| 1\.(?:[4-9]|\d\d)')

    def test_schema_da_cli_e_o_mesmo_do_codigo_existente(self):
        import gba_table_text as tt
        self.assertEqual(F.ENTRY_SCHEMA, tt.SCHEMA)

    def test_codigos_de_saida(self):
        self.assertEqual((F.EXIT_OK, F.EXIT_FINDINGS, F.EXIT_USAGE), (0, 1, 2))

    def test_codigos_de_erro_de_entrada_batem_com_a_spec_e_ficam_fora_de_codes(self):
        lit = {'NAO_OBJETO': E_NAO_OBJETO, 'SCHEMA': E_SCHEMA, 'ORIGINAL_HEX': E_ORIGINAL_HEX,
               'TRADUCAO_DIVERGENTE': E_DIVERGENTE, 'TRADUCAO_INVALIDA': E_TRADUCAO_INVALIDA}
        for name, value in lit.items():
            self.assertEqual(getattr(F.EntryCodes, name), value)
            self.assertFalse(hasattr(F.Codes, 'ENTRADA_' + name), 'a API não carrega semântica do JSON')
        sec, _ = self.spec_section()
        for value in lit.values():
            self.assertIn(value, sec)


# ================================================================== check-profile
class CheckProfileTest(unittest.TestCase):
    def test_perfil_valido_com_tbl(self):
        code, j, _ = cli_json(['check-profile'] + P())
        self.assertEqual(code, 0)
        self.assertEqual((j['command'], j['ok'], j['enabled'], j['errors'], j['warnings']),
                         ('check-profile', True, True, [], []))
        self.assertEqual(j['summary'], {'commands': 26, 'glyph_bytes': 18,
                                        'header': {'enabled': True, 'length': 2}, 'terminator': 'FF0A00'})

    def test_sem_tbl_avisa_e_strict_falha(self):
        args = ['check-profile', '--profile', W('profile.json')]
        code, j, _ = cli_json(args)
        self.assertEqual(code, 0)
        self.assertEqual([w['code'] for w in j['warnings']], [C.CODEC_NAO_FORNECIDO])
        code, j, _ = cli_json(args + ['--strict'])
        self.assertEqual(code, 1)

    def test_perfil_invalido_e_achado_saida_1(self):
        code, j, _ = cli_json(['check-profile'] + P('profile_invalid.json'))
        self.assertEqual(code, 1)
        self.assertFalse(j['ok'])
        e = [x for x in j['errors'] if x['code'] == C.CMD_LENGTH]
        self.assertEqual(len(e), 1)
        self.assertEqual(e[0]['path'], 'text_format.commands[0]')
        self.assertIsNone(j['summary'])

    def test_perfil_sem_text_format_e_formato_desativado_saida_0(self):
        code, j, _ = cli_json(['check-profile'] + P('profile_disabled.json'))
        self.assertEqual((code, j['ok'], j['enabled']), (0, True, False))
        code, out, _ = cli(['check-profile'] + P('profile_disabled.json'))
        self.assertIn('desativado', out)

    def test_json_que_nao_e_objeto_e_achado_e_arquivo_ilegivel_e_saida_2(self):
        code, j, _ = cli_json(['check-profile', '--profile', W('profile_list.json')])
        self.assertEqual(code, 1)
        self.assertEqual([x['code'] for x in j['errors']], [C.PERFIL_INVALIDO])
        for bad in (W('broken.json'), W('nao_existe.json')):
            code, out, err = cli(['check-profile', '--profile', bad])
            self.assertEqual((code, out), (2, ''), bad)
            self.assertTrue(err.startswith('erro:'), err)

    def test_terminator_pode_vir_por_argumento(self):
        args = ['check-profile', '--profile', W('profile_no_terminator.json')]
        code, j, _ = cli_json(args)
        self.assertEqual(code, 1)
        self.assertIn(C.TERMINADOR_AUSENTE, [e['code'] for e in j['errors']])
        code, j, _ = cli_json(args + ['--terminator', 'FF 0A 00'])
        self.assertEqual((code, j['ok'], j['summary']['terminator']), (0, True, 'FF0A00'))
        code, _, err = cli(args + ['--terminator', 'ZZ'])
        self.assertEqual(code, 2)

    def test_saida_texto_legivel(self):
        code, out, _ = cli(['check-profile'] + P('profile_invalid.json'))
        self.assertEqual(code, 1)
        self.assertIn('COM ERROS', out)
        self.assertIn('[cmd_length_invalido] text_format.commands[0]', out)
        code, out, _ = cli(['check-profile'] + P())
        self.assertIn('check-profile: OK', out)
        self.assertIn('comandos=26', out)


# ================================================================== inspect
def kinds_hex(msg):
    return [(t['kind'], t['hex']) for t in msg['tokens']]


def fixture_kinds_hex(case):
    return [(t.kind, t.data.hex().upper()) for t in O.compact_to_tokens(case['tokens'])]


class InspectTest(unittest.TestCase):
    def test_hex_igual_as_fixtures_sinteticas_e_reais(self):
        for fname in ('messages_synthetic.json', 'messages_real.json'):
            for x in load(fname)['cases']:
                with self.subTest(arquivo=fname, caso=x['id']):
                    code, j, _ = cli_json(['inspect'] + P() + ['--hex', x['hex']])
                    self.assertEqual(code, 0)
                    m = j['messages'][0]
                    self.assertEqual(kinds_hex(m), fixture_kinds_hex(x))
                    self.assertEqual((m['view'], m['canonical']), (x['view'], x['canonical']))
                    self.assertEqual((m['id'], m['source'], m['length']), ('hex', 'hex', len(x['hex']) // 2))
                    self.assertEqual(j['entry_errors'], [])

    def test_view_e_hex_dao_o_mesmo_resultado(self):
        for cid in ('s01-basico', 's03-arg-FF-no-fim', 's09-opcode-desconhecido', 's42-chaves-7B-7D-no-texto',
                    's05-ff-solto-final', 's29-raw-B4-82-97'):
            x = synth(cid)
            with self.subTest(caso=cid):
                _, a, _ = cli_json(['inspect'] + P() + ['--hex', x['hex']])
                _, b, _ = cli_json(['inspect'] + P() + ['--view', x['view']])
                ma, mb = a['messages'][0], b['messages'][0]
                self.assertEqual((ma['tokens'], ma['view'], ma['canonical'], ma['length']),
                                 (mb['tokens'], mb['view'], mb['canonical'], mb['length']))
                self.assertEqual(mb['source'], 'view')

    def test_campos_dos_tokens_offsets_e_papeis(self):
        code, j, _ = cli_json(['inspect'] + P() + ['--hex', '16 05 FF 00 1C 1D 97 61'])
        toks = j['messages'][0]['tokens']
        self.assertEqual([(t['kind'], t['offset'], t['length'], t['hex'], t['role']) for t in toks],
                         [('header', 0, 2, '1605', 'layout'), ('command', 2, 2, 'FF00', 'layout'),
                          ('raw', 4, 3, '1C1D97', None), ('text', 7, 1, '61', None)])
        self.assertEqual([t['index'] for t in toks], [0, 1, 2, 3])
        code, j, _ = cli_json(['inspect'] + P() + ['--hex', '16 05 1C 1D'])
        self.assertEqual(j['messages'][0]['tokens'][1]['role'], 'glyph')

    def test_avisos_de_tokenizacao_com_offsets(self):
        cases = {'s12-P-arg-nao-observado': [('arg_nao_observado', 2)],
                 's16-truncado-0C': [('truncated', 4)], 's33-vazia': [('cabecalho_ausente', 0)],
                 's19-sem-cabecalho': [('cabecalho_ausente', 0)], 's01-basico': []}
        for cid, want in cases.items():
            with self.subTest(caso=cid):
                _, j, _ = cli_json(['inspect'] + P() + ['--hex', synth(cid)['hex']])
                self.assertEqual([(w['code'], w['offset']) for w in j['messages'][0]['warnings']], want)

    def test_terminator_offset_informa_o_terminador_no_corpo(self):
        _, j, _ = cli_json(['inspect'] + P() + ['--hex', synth('s11-terminador-no-corpo')['hex']])
        self.assertEqual(j['messages'][0]['terminator_offset'], 3)          # 16 05 'A'(2) FF(3)
        _, j, _ = cli_json(['inspect'] + P() + ['--hex', synth('s01-basico')['hex']])
        self.assertIsNone(j['messages'][0]['terminator_offset'])
        _, j, _ = cli_json(['inspect'] + P() + ['--hex', '16 05 61 7A 62', '--terminator', '7A'])
        self.assertEqual(j['messages'][0]['terminator_offset'], 3)          # o --terminator sobrepõe o do perfil
        # um terminador que conflita com um comando do perfil é recusado (perfil inválido => saída 2)
        code, _, err = cli(['inspect'] + P() + ['--hex', '16 05 61', '--terminator', '0A'])
        self.assertEqual(code, 2)
        self.assertIn('cmd_contem_terminador', err)
        code, out, _ = cli(['inspect'] + P() + ['--hex', synth('s11-terminador-no-corpo')['hex']])
        self.assertIn('o terminador aparece no corpo em @3', out)
        # duas ocorrências: vale a PRIMEIRA (16 05 'a'(2) | FF 0A 00 em 3 | 'b'(6) | FF 0A 00 em 7)
        _, j, _ = cli_json(['inspect'] + P() + ['--hex', '16 05 61 FF 0A 00 62 FF 0A 00'])
        self.assertEqual(j['messages'][0]['terminator_offset'], 3)

    def test_entries_selecao_ordem_e_limite(self):
        code, j, _ = cli_json(['inspect'] + P() + ['--entries', W('entries.json')])
        self.assertEqual(code, 0)
        self.assertEqual([m['id'] for m in j['messages']],
                         ['e-ok', 'e-swap', 'e-lost', 'e-term', 'e-untranslated', 'e-parts', 'e-parts-text-ok'])
        self.assertTrue(all(m['source'] == 'original' for m in j['messages']))
        code, j, _ = cli_json(['inspect'] + P() + ['--entries', W('entries.json'), '--id', 'e-lost', '--id', 'e-ok'])
        self.assertEqual([m['id'] for m in j['messages']], ['e-lost', 'e-ok'])     # ordem dos --id
        code, j, _ = cli_json(['inspect'] + P() + ['--entries', W('entries.json'), '--limit', '2'])
        self.assertEqual([m['id'] for m in j['messages']], ['e-ok', 'e-swap'])

    def test_source_translation_omite_as_nao_traduzidas(self):
        code, j, _ = cli_json(['inspect'] + P() + ['--entries', W('entries.json'), '--source', 'translation'])
        self.assertEqual(code, 0)
        self.assertEqual(j['untranslated'], ['e-untranslated'])
        ids = [m['id'] for m in j['messages']]
        self.assertEqual(ids, ['e-ok', 'e-swap', 'e-lost', 'e-term', 'e-parts', 'e-parts-text-ok'])
        lost = next(m for m in j['messages'] if m['id'] == 'e-lost')
        self.assertEqual(lost['source'], 'translation')
        self.assertNotIn('FF00', [t['hex'] for t in lost['tokens']])
        term = next(m for m in j['messages'] if m['id'] == 'e-term')
        self.assertEqual(term['terminator_offset'], 13)

    def test_entradas_com_erro_nao_derrubam_as_demais(self):
        code, j, _ = cli_json(['inspect'] + P() + ['--entries', W('entries_bad.json')])
        self.assertEqual(code, 1)
        got = {e['id']: e['code'] for e in j['entry_errors']}
        self.assertEqual(got, {'b-schema': E_SCHEMA, 'b-hex-invalido': E_ORIGINAL_HEX,
                               'b-sem-hex': E_ORIGINAL_HEX, '#7': E_NAO_OBJETO})
        ok = [m['id'] for m in j['messages']]
        self.assertTrue({'b-ok', 'b-ok2', 'b-diverge'} <= set(ok))

    def test_erros_de_uso_e_de_entrada_saida_2(self):
        base = ['inspect'] + P()
        cases = {
            'hex inválido': base + ['--hex', 'ZZ'],
            'sem fonte': base,
            'hex e view juntos': base + ['--hex', '00', '--view', 'a'],
            '--source sem --entries': base + ['--hex', '00', '--source', 'original'],
            '--id sem --entries': base + ['--hex', '00', '--id', 'x'],
            'id inexistente': base + ['--entries', W('entries.json'), '--id', 'nao-existe'],
            'entradas não é lista': base + ['--entries', W('not_a_list.json')],
            'entradas ilegível': base + ['--entries', W('nao_existe.json')],
            'JSON quebrado': base + ['--entries', W('broken.json')],
            'visão inválida': base + ['--view', '{FF_ZZ}'],
            'visão com caractere sem byte': base + ['--view', 'a\u2603'],
            'sem --tbl': ['inspect', '--profile', W('profile.json'), '--hex', '00'],
            '.tbl inexistente': ['inspect', '--profile', W('profile.json'), '--tbl', W('x.tbl'), '--hex', '00'],
            'perfil sem text_format': ['inspect'] + P('profile_disabled.json') + ['--hex', '00'],
            'perfil inválido': ['inspect'] + P('profile_invalid.json') + ['--hex', '00'],
            '--limit 0': base + ['--entries', W('entries.json'), '--limit', '0'],
            '--limit texto': base + ['--entries', W('entries.json'), '--limit', 'x'],
            'terminador vazio': base + ['--hex', '00', '--terminator', ''],
            'format inválido': base + ['--hex', '00', '--format', 'xml'],
            'opção desconhecida': base + ['--hex', '00', '--nada'],
        }
        for name, argv in cases.items():
            with self.subTest(caso=name):
                code, out, err = cli(argv)
                self.assertEqual(code, 2, f'{name}: {err[:200]}')
                self.assertEqual(out, '', 'erro de uso não imprime resultado')
                self.assertTrue(err.strip(), 'diagnóstico em stderr')


# ================================================================== validate
def codes_of(items):
    return [i['code'] for i in items]


class ValidatePairTest(unittest.TestCase):
    def test_25_casos_de_validacao_via_cli(self):
        cases = load('validation_cases.json')['cases']
        for x in cases:
            with self.subTest(caso=x['id']):
                code, j, _ = cli_json(['validate'] + P() + ['--original-hex', x['original_hex'],
                                                            '--translated-hex', x['translated_hex']])
                r = j['results'][0]
                self.assertEqual((r['id'], r['status']), ('pair', 'validated'))
                self.assertEqual(set(codes_of(r['errors'])), set(x['errors']))
                self.assertEqual('V-W1' in codes_of(r['warnings']), x['order_warning'])
                self.assertEqual(code, 1 if x['errors'] else 0, 'só erros geram saída 1; avisos não')
                self.assertEqual(j['summary']['with_errors'], 1 if x['errors'] else 0)

    def test_12_casos_w2_via_cli(self):
        for x in load('validation_cases.json')['w2_cases']:
            with self.subTest(caso=x['id']):
                _, j, _ = cli_json(['validate'] + P() + ['--original-hex', x['original_hex'],
                                                         '--translated-hex', x['translated_hex']])
                self.assertEqual('V-W2' in codes_of(j['results'][0]['warnings']), x['w2'])

    def test_campos_dos_itens_quantidades_offsets_e_causas(self):
        def run(o, t):
            return cli_json(['validate'] + P() + ['--original-hex', o, '--translated-hex', t])
        # V-E1: bytes e quantidades (original, tradução)
        _, j, _ = run('16 05 FF 00 61 FF 00 62', '16 05 FF 00 61 62')
        e = j['results'][0]['errors'][0]
        self.assertEqual((e['code'], e['data'], e['original_count'], e['translated_count'], e['offset'], e['cause']),
                         ('V-E1', 'FF00', 2, 1, None, None))
        # V-E2: offset da 1ª ocorrência (16 05 'a'(2) 'b'(3) FF(4) ...)
        _, j, _ = run('16 05 61', '16 05 61 62 FF 0A 00 63 FF 0A 00')
        e2 = [i for i in j['results'][0]['errors'] if i['code'] == 'V-E2']
        self.assertEqual([(i['offset'], i['data']) for i in e2], [(4, 'FF0A00')])
        # V-W1: offset do 1º token divergente na tradução
        _, j, _ = run('16 05 FF 00 61 FF 20', '16 05 FF 20 61 FF 00')
        self.assertEqual([(i['code'], i['offset']) for i in j['results'][0]['warnings']], [('V-W1', 2)])
        # V-W2: uma por ocorrência, com causa e offset
        t = '16 05 FF 9A 61 FF 0E 07 62 FF 9B 63 FF 0B 02 64'.replace(' ', '')
        _, j, _ = run('16 05 78', t)
        self.assertEqual([(i['cause'], i['offset']) for i in j['results'][0]['warnings'] if i['code'] == 'V-W2'],
                         [('unknown', 2), ('arg_nao_observado', 5), ('unknown', 9), ('arg_nao_observado', 12)])

    def test_visao_como_entrada_e_nunca_pela_grafia_das_tags(self):
        base = ['validate'] + P()
        for spelled in ('{16}{05}{FF_0C_1E}a', '{16}{05}{FF_0C}{1E}a', '{16}{05}{FF}{0C}{1E}a', '{16}{05}{ff_0c_1e}a'):
            with self.subTest(grafia=spelled):
                code, j, _ = cli_json(base + ['--original-view', '{16}{05}{FF_0C_1E}a', '--translated-view', spelled])
                self.assertEqual((code, j['results'][0]['errors'], j['results'][0]['warnings']), (0, [], []))
        # hex num lado, visão no outro
        code, j, _ = cli_json(base + ['--original-hex', '16 05 FF 00 61', '--translated-view', '{16}{05}a'])
        self.assertEqual((code, codes_of(j['results'][0]['errors'])), (1, ['V-E1']))
        # um desconhecido continua desconhecido, qualquer grafia
        for spelled in ('{FF_9A}', '{FF}{9A}'):
            _, j, _ = cli_json(base + ['--original-view', '{16}{05}a', '--translated-view', '{16}{05}a' + spelled])
            self.assertEqual([(i['cause'], i['offset']) for i in j['results'][0]['warnings']], [('unknown', 3)])

    def test_codigos_de_saida_erros_avisos_e_strict(self):
        base = ['validate'] + P()
        clean = base + ['--original-hex', '16 05 61', '--translated-hex', '16 05 62']
        self.assertEqual(cli(clean)[0], 0)
        warn = base + ['--original-hex', '16 05 61 FF 9A', '--translated-hex', '16 05 62 FF 9A']   # só V-W2
        self.assertEqual(cli(warn)[0], 0)
        self.assertEqual(cli(warn + ['--strict'])[0], 1)
        err = base + ['--original-hex', '16 05 FF 00', '--translated-hex', '16 05']             # V-E1
        self.assertEqual(cli(err)[0], 1)
        self.assertEqual(cli(clean + ['--strict'])[0], 0)

    def test_terminador_no_corpo_e_v_e2_inclusive_corpo_mais_terminador_final(self):
        """SPEC §4.1: o corpo NÃO inclui o terminador; um terminador dentro dele é V-E2."""
        base = ['validate'] + P()
        body = '16 05 48 69'                                    # 16 05 'H' 'i'  (4 bytes)
        code, j, _ = cli_json(base + ['--original-hex', body, '--translated-hex', body + ' FF 0A 00'])
        r = j['results'][0]
        self.assertEqual(code, 1)
        self.assertEqual([(i['code'], i['offset']) for i in r['errors'] if i['code'] == 'V-E2'], [('V-E2', 4)])
        self.assertEqual(j['terminator'], 'FF0A00')
        # corpo correto (sem terminador): nada
        code, j, _ = cli_json(base + ['--original-hex', body, '--translated-hex', body])
        self.assertEqual((code, j['results'][0]['errors']), (0, []))
        # --terminator sobrepõe o do perfil
        code, j, _ = cli_json(base + ['--original-hex', body, '--translated-hex', body + ' 7A', '--terminator', '7A'])
        self.assertEqual([(i['code'], i['offset']) for i in j['results'][0]['errors'] if i['code'] == 'V-E2'],
                         [('V-E2', 4)])
        self.assertEqual(j['terminator'], '7A')

    def test_erros_de_uso_saida_2(self):
        base = ['validate'] + P()
        oh, th = ['--original-hex', '16 05'], ['--translated-hex', '16 05']
        cases = {
            'sem nada': base,
            'falta o traduzido': base + oh,
            'falta o original': base + th,
            'original hex e view': base + oh + ['--original-view', '{16}{05}'] + th,
            'traduzido hex e view': base + oh + th + ['--translated-view', '{16}{05}'],
            'par junto com --entries': base + oh + th + ['--entries', W('entries.json')],
            '--id no modo par': base + oh + th + ['--id', 'x'],
            '--limit no modo par': base + oh + th + ['--limit', '1'],
            'hex inválido': base + ['--original-hex', 'ZZ'] + th,
            'visão inválida': base + ['--original-view', '{', '--translated-hex', '16 05'],
            'id inexistente': base + ['--entries', W('entries.json'), '--id', 'nao-existe'],
            'perfil sem text_format': ['validate'] + P('profile_disabled.json') + oh + th,
            'perfil sem terminator (e sem --terminator)': ['validate'] + P('profile_no_terminator.json') + oh + th,
            'terminator não-hex': base + oh + th + ['--terminator', 'ZZ'],
            'entradas ilegível': base + ['--entries', W('nao_existe.json')],
        }
        for name, argv in cases.items():
            with self.subTest(caso=name):
                code, out, err = cli(argv)
                self.assertEqual(code, 2, f'{name}: {err[:200]}')
                self.assertEqual(out, '')
                self.assertTrue(err.strip())

    def test_terminator_do_argumento_supre_o_que_falta_no_perfil(self):
        args = ['validate'] + P('profile_no_terminator.json') + ['--original-hex', '16 05', '--translated-hex', '16 05']
        self.assertEqual(cli(args)[0], 2, 'sem terminador em lugar nenhum: recusado')
        code, j, _ = cli_json(args + ['--terminator', 'FF 0A 00'])
        self.assertEqual((code, j['terminator']), (0, 'FF0A00'))


class ValidateEntriesTest(unittest.TestCase):
    def run_entries(self, *extra, entries='entries.json'):
        return cli_json(['validate'] + P() + ['--entries', W(entries)] + list(extra))

    def result(self, j, eid):
        return next(r for r in j['results'] if r['id'] == eid)

    def test_cenarios_com_resultado_esperado(self):
        code, j, _ = self.run_entries()
        self.assertEqual(code, 1, 'há erros (e-lost, e-term)')
        st = {r['id']: r['status'] for r in j['results']}
        self.assertEqual(st, {'e-ok': 'validated', 'e-swap': 'validated', 'e-lost': 'validated',
                              'e-term': 'validated', 'e-untranslated': 'untranslated',
                              'e-parts': 'validated', 'e-parts-text-ok': 'validated'})
        # só o texto mudou: nada
        r = self.result(j, 'e-ok')
        self.assertEqual((r['errors'], r['warnings']), ([], []))
        # troca de ordem: só V-W1 (aviso), no offset do 1º protegido divergente (FF 0C 1E em 6)
        r = self.result(j, 'e-swap')
        self.assertEqual((r['errors'], [(w['code'], w['offset']) for w in r['warnings']]), ([], [('V-W1', 6)]))
        # comando perdido: V-E1
        r = self.result(j, 'e-lost')
        self.assertEqual([(e['code'], e['data'], e['original_count'], e['translated_count']) for e in r['errors']],
                         [('V-E1', 'FF00', 1, 0)])
        self.assertEqual(r['warnings'], [])
        # terminador dentro do corpo traduzido: V-E2 no offset 13 (+ extras que ele cria)
        r = self.result(j, 'e-term')
        self.assertEqual([(e['code'], e['data'], e['original_count'], e['translated_count'], e['offset'])
                          for e in r['errors']],
                         [('V-E1', '00', 0, 1, None), ('V-E1', 'FF0A', 0, 1, None), ('V-E2', 'FF0A00', None, None, 13)])
        self.assertEqual([(w['cause'], w['offset']) for w in r['warnings']], [('unknown', 13)])
        # translation_parts (sozinho ou igual a translation) = mesma tradução que a de texto: sem achados
        for eid in ('e-parts', 'e-parts-text-ok'):
            self.assertEqual((self.result(j, eid)['errors'], self.result(j, eid)['warnings']), ([], []))
        self.assertEqual(j['summary'], {'total': 7, 'validated': 6, 'untranslated': 1, 'with_errors': 2,
                                        'with_warnings': 2, 'entry_errors': 0})

    def test_tradução_vazia_e_ignorada_sem_achados(self):
        code, j, _ = self.run_entries('--id', 'e-untranslated')
        self.assertEqual(code, 0)
        self.assertEqual(j['results'], [{'id': 'e-untranslated', 'status': 'untranslated', 'errors': [], 'warnings': []}])

    def test_entradas_com_problema_viram_erro_da_entrada_e_as_demais_seguem(self):
        code, j, _ = self.run_entries(entries='entries_bad.json')
        self.assertEqual(code, 1)
        got = {e['id']: e['code'] for e in j['entry_errors']}
        self.assertEqual(got, {
            'b-diverge': E_DIVERGENTE,       # translation e translation_parts divergem
            'b-texto-invalido': E_TRADUCAO_INVALIDA,  # caractere sem mapeamento
            'b-visao-nao-vale': E_TRADUCAO_INVALIDA,  # {FF_35} não é aceito em `translation`
            'b-schema': E_SCHEMA, 'b-hex-invalido': E_ORIGINAL_HEX,
            'b-sem-hex': E_ORIGINAL_HEX, '#7': E_NAO_OBJETO})
        st = {r['id']: r['status'] for r in j['results']}
        self.assertEqual(st['b-ok'], 'validated')
        self.assertEqual(st['b-ok2'], 'validated')
        self.assertEqual(st['b-diverge'], 'entry_error')
        self.assertEqual(j['summary'], {'total': 9, 'validated': 2, 'untranslated': 0, 'with_errors': 0,
                                        'with_warnings': 0, 'entry_errors': 7})

    def test_id_limit_e_ordem(self):
        _, j, _ = self.run_entries('--id', 'e-lost', '--id', 'e-ok')
        self.assertEqual([r['id'] for r in j['results']], ['e-lost', 'e-ok'])
        _, j, _ = self.run_entries('--limit', '3')
        self.assertEqual([r['id'] for r in j['results']], ['e-ok', 'e-swap', 'e-lost'])
        _, j, _ = self.run_entries('--id', 'e-ok', '--id', 'e-ok')
        self.assertEqual([r['id'] for r in j['results']], ['e-ok'], 'id repetido é processado uma vez')

    def test_terminator_hex_da_entrada_e_informativo(self):
        """§4.1: a validação usa o terminador do perfil (ou --terminator), não o `terminator_hex` da entrada."""
        ws = workspace()
        s02 = synth('s02-quebra-e-pausa')
        e = make_entry('t-info', s02['hex'], translation=s02['canonical'] + '{FF}{0A}{00}', terminator_hex='00')
        path = ws / 'entries_terminator_hex.json'
        path.write_text(json.dumps([e]), encoding='utf-8')
        code, j, _ = cli_json(['validate'] + P() + ['--entries', str(path)])
        self.assertEqual(code, 1)
        self.assertIn('V-E2', codes_of(j['results'][0]['errors']))

    def test_traducao_igual_ao_corpo_mais_terminador_final_e_v_e2(self):
        ws = workspace()
        s01 = synth('s01-basico')               # 16 05 (2) + FF 0B 01 (3) + 'H' 'i' (2) + FF 11 01 (3) = 10 bytes
        e = make_entry('t-final', s01['hex'], translation=s01['canonical'] + '{FF}{0A}{00}')
        path = ws / 'entries_final_terminator.json'
        path.write_text(json.dumps([e]), encoding='utf-8')
        code, j, _ = cli_json(['validate'] + P() + ['--entries', str(path)])
        self.assertEqual(code, 1)
        self.assertEqual([(i['code'], i['offset']) for i in j['results'][0]['errors'] if i['code'] == 'V-E2'],
                         [('V-E2', 10)])

    def test_saida_de_texto(self):
        code, out, _ = cli(['validate'] + P() + ['--entries', W('entries.json')])
        self.assertEqual(code, 1)
        self.assertIn('== e-lost [validated]', out)
        self.assertIn('ERRO  [V-E1]', out)
        self.assertIn('AVISO [V-W1] @6', out)
        self.assertIn('RESUMO: total=7 validadas=6 sem_traducao=1 com_erros=2 com_avisos=2 erros_de_entrada=0', out)
        code, out, _ = cli(['validate'] + P() + ['--entries', W('entries_bad.json')])
        self.assertIn('ERRO DE ENTRADA b-diverge [entrada_traducao_divergente]', out)


# ================================================================== census
def expected_census(cases):
    """Contagens feitas direto sobre os tokens GUARDADOS nas fixtures (independente da CLI)."""
    by_op, kinds, raw, last = {}, {}, {}, {}
    body = ff = ffp = n = 0
    per_slot = {}
    after_header = {}
    hdr = [set(), set()]
    present = 0
    for x in cases:
        n += 1
        per_slot[x['slot']] = per_slot.get(x['slot'], 0) + 1
        data = bytes.fromhex(x['hex'])
        body += len(data)
        ff += data.count(0xFF)
        toks = O.compact_to_tokens(x['tokens'])
        for t in toks:
            kinds[t.kind] = kinds.get(t.kind, 0) + 1
            if t.kind == 'command':
                e = by_op.setdefault('%02X' % t.data[1], {'n': 0, 'params': {}})
                e['n'] += 1
                if len(t.data) == 3:
                    k = '%02X' % t.data[2]
                    e['params'][k] = e['params'].get(k, 0) + 1
                    ffp += t.data[2] == 0xFF
            elif t.kind == 'raw':
                for b in t.data:
                    raw['%02X' % b] = raw.get('%02X' % b, 0) + 1
        if toks and toks[0].kind == 'header':
            present += 1
            hdr[0].add(toks[0].data[0])
            hdr[1].add(toks[0].data[1])
            after_header[toks[1].data.hex().upper()] = after_header.get(toks[1].data.hex().upper(), 0) + 1
        lt = toks[-1]
        k = lt.data.hex().upper() if lt.kind == 'command' else lt.kind
        last[k] = last.get(k, 0) + 1
    return {'n': n, 'per_slot': per_slot, 'body': body, 'ff': ff, 'ffp': ffp, 'by_op': by_op, 'kinds': kinds,
            'raw': raw, 'last': last, 'present': present, 'after_header': after_header,
            'byte_values': [['%02X' % v for v in sorted(h)] for h in hdr]}


class CensusTest(unittest.TestCase):
    def test_36_mensagens_reais_contra_contagem_independente(self):
        cases = load('messages_real.json')['cases']
        exp = expected_census(cases)
        code, j, _ = cli_json(['census'] + P() + ['--entries', W('entries_real.json')])
        self.assertEqual(code, 0)
        self.assertEqual(j['command'], 'census')
        self.assertEqual(j['messages'], {'total': exp['n'], 'per_slot': exp['per_slot']})
        self.assertEqual((j['body_bytes'], j['ff_bytes']), (exp['body'], exp['ff']))
        self.assertEqual(j['commands'], {'total': exp['kinds']['command'], 'ff_param_ff': exp['ffp'], 'by_op': exp['by_op']})
        self.assertEqual(j['tokens_by_kind'], exp['kinds'])
        self.assertEqual(j['raw_byte_counts'], exp['raw'])
        self.assertEqual(j['last_token'], exp['last'])
        self.assertEqual(j['header'], {'present': exp['present'], 'after_header': exp['after_header'],
                                       'byte_values': exp['byte_values']})
        self.assertEqual((j['tokenization_warnings'], j['terminator_in_body'], j['entry_errors']), ({}, 0, []))

    def test_avisos_terminador_no_corpo_e_entradas_invalidas(self):
        code, j, _ = cli_json(['census'] + P() + ['--entries', W('entries_synth.json')])
        self.assertEqual(code, 0)
        synt = load('messages_synthetic.json')['cases']
        self.assertEqual(j['messages']['total'], len(synt))
        # contagem de mensagens cujo corpo contém FF 0A 00: s11 e s36 (FF FF 0A 00)
        self.assertEqual(j['terminator_in_body'], sum(1 for x in synt if TERM in bytes.fromhex(x['hex'])))
        self.assertEqual(j['terminator_in_body'], 2)
        want = {}
        for x in synt:                                                      # avisos esperados nas fixtures
            for w in x['warnings'] or []:
                want[w] = want.get(w, 0) + 1
        self.assertEqual(j['tokenization_warnings'], want)
        code, j, _ = cli_json(['census'] + P() + ['--entries', W('entries_bad.json')])
        self.assertEqual(code, 1)
        # só os ORIGINAIS entram no census: 5 entradas têm original válido (b-ok, b-diverge, b-texto-invalido,
        # b-visao-nao-vale, b-ok2); os erros de TRADUÇÃO não contam aqui; 4 entradas têm erro no original
        self.assertEqual(j['messages']['total'], 5)
        self.assertEqual({e['id']: e['code'] for e in j['entry_errors']},
                         {'b-schema': E_SCHEMA, 'b-hex-invalido': E_ORIGINAL_HEX,
                          'b-sem-hex': E_ORIGINAL_HEX, '#7': E_NAO_OBJETO})

    def test_id_e_limit(self):
        _, j, _ = cli_json(['census'] + P() + ['--entries', W('entries_real.json'), '--limit', '5'])
        self.assertEqual(j['messages']['total'], 5)
        first = load('messages_real.json')['cases'][0]['id']
        _, j, _ = cli_json(['census'] + P() + ['--entries', W('entries_real.json'), '--id', first])
        self.assertEqual(j['messages']['total'], 1)

    def test_erros_de_uso_saida_2(self):
        base = ['census'] + P()
        cases = {'sem --entries': base, 'entradas ilegível': base + ['--entries', W('nao_existe.json')],
                 'não é lista': base + ['--entries', W('not_a_list.json')],
                 'perfil sem text_format': ['census'] + P('profile_disabled.json') + ['--entries', W('entries.json')],
                 'id inexistente': base + ['--entries', W('entries.json'), '--id', 'x']}
        for name, argv in cases.items():
            with self.subTest(caso=name):
                code, out, err = cli(argv)
                self.assertEqual((code, out), (2, ''), name)
                self.assertTrue(err.strip())

    def test_saida_de_texto(self):
        code, out, _ = cli(['census'] + P() + ['--entries', W('entries_real.json')])
        self.assertEqual(code, 0)
        self.assertIn('census: 36 mensagens', out)
        self.assertIn('FF 0B:', out)
        self.assertIn('mensagens com o terminador no corpo: 0', out)


# ================================================================== contrato corpo × terminador (SPEC §4.1)
class TerminatorContractTest(unittest.TestCase):
    """Biblioteca e CLI: o corpo não inclui o terminador final; terminador no corpo traduzido = V-E2."""

    @classmethod
    def setUpClass(cls):
        import gba_table_text as tt
        codec = tt.Codec.from_tbl(str(FIX / 'minha.tbl'))
        prof = json.loads((FIX / 'profile_textformat_test.json').read_text(encoding='utf-8'))
        cls.dec = codec.dec
        cls.spec = F.FormatSpec.from_profile(prof, dec=codec.dec)

    def v_e2(self, orig, trans, **kw):
        r = F.validate_report(orig, trans, self.spec, self.dec, **kw)
        return [i.offset for i in r.errors if i.code == C.V_E2]

    def test_corpo_mais_terminador_final_e_v_e2_no_tamanho_do_corpo(self):
        for body in (b'\x16\x05Hi', b'\x16\x05\xff\x0b\x01Hi\xff\x11\x01', b'', b'\x16\x05'):
            with self.subTest(body=body.hex()):
                self.assertEqual(self.v_e2(body, body), [])
                self.assertEqual(self.v_e2(body, body + TERM), [len(body)])
                self.assertEqual(self.v_e2(body + TERM, body + TERM), [len(body)],
                                 'o terminador no fim do corpo não é "o terminador final esperado"')

    def test_validador_nao_remove_nem_acrescenta_terminador(self):
        body = b'\x16\x05Hi'
        r = F.validate_report(body, body, self.spec, self.dec)
        self.assertEqual((r.errors, r.warnings), ([], []), 'o corpo sem terminador é a forma correta')
        # e um corpo que TERMINA em FF 0A (sem o 00) não é terminador
        self.assertEqual(self.v_e2(body, body + b'\xff\x0a'), [])

    def test_equivalencia_com_a_checagem_do_plan_entry_para_o_terminador_do_perfil(self):
        """V-E2 ⟺ (corpo + terminador).find(terminador) != len(corpo), regra do _plan_entry existente
        (válido para terminadores sem 'borda', como FF 0A 00). Exaustivo num alfabeto + fuzz."""
        import itertools
        import random
        existing = lambda body: (body + TERM).find(TERM) != len(body)
        alphabet = (0xFF, 0x0A, 0x00, 0x61)
        n = 0
        for length in range(0, 8):
            for combo in itertools.product(alphabet, repeat=length):
                body = bytes(combo)
                self.assertEqual(bool(self.v_e2(b'', body)), existing(body), body.hex())
                n += 1
        self.assertEqual(n, sum(4 ** k for k in range(8)))
        rng = random.Random(808)
        for _ in range(3000):
            body = gen_message(rng, self.spec, self.dec)
            self.assertEqual(bool(self.v_e2(b'', body)), existing(body), body.hex())

    def test_diferenca_documentada_para_terminador_com_borda(self):
        """SPEC §4.1: com terminador COM borda a checagem existente também vê a junção; o V-E2 não."""
        term = b'\x00\x00'
        body = b'a\x00'
        self.assertTrue((body + term).find(term) != len(body))          # _plan_entry existente: flagraria
        self.assertEqual(self.v_e2(b'a', body, terminator=term), [])    # V-E2: não está DENTRO do corpo
        self.assertEqual(self.v_e2(b'a', b'a\x00\x00', terminator=term), [1])

    def test_original_com_terminador_no_corpo_nao_gera_v_e2(self):
        orig = b'\x16\x05a\xff\x0a\x00'
        self.assertEqual(self.v_e2(orig, b'\x16\x05a'), [])


# ================================================================== somente leitura
def all_invocations():
    """Uma bateria que exercita todos os subcomandos, opções, formatos e caminhos de erro."""
    real = load('messages_real.json')['cases'][0]
    inv = []
    for fmt in ('text', 'json'):
        f = ['--format', fmt]
        inv += [
            ['check-profile'] + P() + f,
            ['check-profile', '--profile', W('profile.json')] + f,
            ['check-profile', '--profile', W('profile.json'), '--strict'] + f,
            ['check-profile'] + P('profile_invalid.json') + f,
            ['check-profile'] + P('profile_disabled.json') + f,
            ['inspect'] + P() + ['--hex', real['hex']] + f,
            ['inspect'] + P() + ['--view', real['view']] + f,
            ['inspect'] + P() + ['--entries', W('entries.json')] + f,
            ['inspect'] + P() + ['--entries', W('entries.json'), '--source', 'translation', '--id', 'e-lost'] + f,
            ['inspect'] + P() + ['--entries', W('entries_bad.json'), '--limit', '4'] + f,
            ['validate'] + P() + ['--original-hex', '16 05 FF 00', '--translated-hex', '16 05'] + f,
            ['validate'] + P() + ['--original-view', '{16}{05}a', '--translated-view', '{16}{05}b', '--strict'] + f,
            ['validate'] + P() + ['--entries', W('entries.json')] + f,
            ['validate'] + P() + ['--entries', W('entries_bad.json'), '--strict'] + f,
            ['census'] + P() + ['--entries', W('entries_real.json')] + f,
            ['census'] + P() + ['--entries', W('entries_synth.json'), '--limit', '10'] + f,
            ['census'] + P() + ['--entries', W('entries_bad.json')] + f,
            # caminhos de erro (saída 2)
            ['inspect'] + P() + ['--hex', 'ZZ'] + f,
            ['validate'] + P() + ['--entries', W('nao_existe.json')] + f,
            ['census'] + P('profile_disabled.json') + ['--entries', W('entries.json')] + f,
        ]
    inv += [['--help'], ['inspect', '--help'], ['validate', '--help'], ['census', '--help'], ['check-profile', '--help']]
    return inv


def snapshot():
    ws = workspace()
    snap = {}
    for base in (ws, FIX):
        for dp, dn, fn in os.walk(base):
            dn[:] = sorted(d for d in dn if d != '__pycache__')
            for f in sorted(fn):
                pth = os.path.join(dp, f)
                st = os.stat(pth)
                snap[pth] = (sha(pth), st.st_size, st.st_mtime_ns)
            snap[dp + '/'] = sorted(os.listdir(dp))
    for pth in sorted(ROOT.glob('*.py')):
        st = os.stat(pth)
        snap[str(pth)] = (sha(pth), st.st_size, st.st_mtime_ns)
    snap[str(ROOT) + '/'] = sorted(os.listdir(ROOT))
    return snap


FORBIDDEN_ATTRS = {'write', 'writelines', 'write_text', 'write_bytes', 'mkdir', 'makedirs', 'unlink', 'remove',
                   'rmdir', 'removedirs', 'rename', 'renames', 'touch', 'symlink_to', 'hardlink_to', 'link',
                   'chmod', 'chown', 'utime', 'truncate', 'copy', 'copy2', 'copyfile', 'copytree', 'move',
                   'rmtree', 'open'}


@contextlib.contextmanager
def block_writes(attempts):
    """Enquanto ativo, QUALQUER tentativa de escrita/alteração no disco levanta AssertionError."""
    import builtins
    import pathlib
    import shutil as _shutil
    real_open = builtins.open
    real_path_open = pathlib.Path.open

    def writing(mode):
        return isinstance(mode, str) and any(c in mode for c in 'wax+')

    def g_open(file, mode='r', *a, **k):
        if writing(mode):
            attempts.append(('open', str(file), mode))
            raise AssertionError(f'tentativa de escrita: open({file!r}, {mode!r})')
        return real_open(file, mode, *a, **k)

    def g_path_open(self, mode='r', *a, **k):
        if writing(mode):
            attempts.append(('Path.open', str(self), mode))
            raise AssertionError(f'tentativa de escrita: Path.open({self}, {mode!r})')
        return real_path_open(self, mode, *a, **k)

    def deny(name):
        def g(*a, **k):
            attempts.append((name, str(a[:1]), ''))
            raise AssertionError(f'tentativa de alterar o disco: {name}{a[:1]}')
        return g

    def g_os_open(path, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC):
            attempts.append(('os.open', str(path), flags))
            raise AssertionError(f'tentativa de escrita: os.open({path!r})')
        return mock_real_os_open(path, flags, *a, **k)

    mock_real_os_open = os.open
    stack = contextlib.ExitStack()
    with stack:
        stack.enter_context(mock.patch('builtins.open', g_open))
        stack.enter_context(mock.patch('io.open', g_open))
        stack.enter_context(mock.patch('pathlib.Path.open', g_path_open))
        stack.enter_context(mock.patch('os.open', g_os_open))
        for n in ('write_text', 'write_bytes', 'mkdir', 'touch', 'unlink', 'rename', 'replace', 'rmdir'):
            stack.enter_context(mock.patch(f'pathlib.Path.{n}', deny(f'Path.{n}')))
        for n in ('remove', 'unlink', 'rename', 'replace', 'mkdir', 'makedirs', 'rmdir', 'chmod', 'utime'):
            stack.enter_context(mock.patch(f'os.{n}', deny(f'os.{n}')))
        for n in ('copy', 'copy2', 'copyfile', 'move', 'rmtree'):
            stack.enter_context(mock.patch(f'shutil.{n}', deny(f'shutil.{n}')))
        yield


class ReadOnlyTest(unittest.TestCase):
    def test_1_snapshot_nenhum_arquivo_de_entrada_muda_e_nada_novo_aparece(self):
        before = snapshot()
        codes = [cli(argv)[0] for argv in all_invocations()]
        self.assertEqual(snapshot(), before, 'a CLI alterou, criou ou removeu algo')
        self.assertTrue({0, 1, 2} <= set(codes), f'a bateria deve exercitar as 3 saídas: {sorted(set(codes))}')

    def test_2_bloqueio_ativo_de_escrita_a_cli_nem_tenta_escrever(self):
        attempts = []
        with block_writes(attempts):
            codes = [cli(argv)[0] for argv in all_invocations()]
        self.assertEqual(attempts, [], 'a CLI tentou escrever/alterar o disco')
        self.assertTrue({0, 1, 2} <= set(codes))

    def test_2b_o_bloqueio_realmente_funciona(self):
        """Controle: com o bloqueio ligado, uma escrita de verdade É interceptada."""
        attempts = []
        target = workspace() / 'nunca_criado.txt'
        with block_writes(attempts):
            with self.assertRaises(AssertionError):
                target.write_text('x', encoding='utf-8')
            with self.assertRaises(AssertionError):
                Path(target).open('w')
        self.assertFalse(target.exists())
        self.assertGreaterEqual(len(attempts), 2)

    def test_3_permissoes_somente_leitura(self):
        if os.geteuid() == 0:
            self.skipTest('executando como root: permissões de arquivo não impedem escrita (cobertura: testes 1, 2 e 4)')
        ws = workspace()
        files = [p for p in ws.iterdir() if p.is_file()]
        try:
            for p in files:
                os.chmod(p, 0o444)
            os.chmod(ws, 0o555)
            codes = [cli(argv)[0] for argv in all_invocations()]
        finally:
            os.chmod(ws, 0o755)
            for p in files:
                os.chmod(p, 0o644)
        self.assertTrue({0, 1, 2} <= set(codes))

    def test_4_o_codigo_nao_contem_nenhuma_chamada_de_escrita(self):
        tree = ast.parse(SRC_PATH.read_text(encoding='utf-8'))
        bad = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if isinstance(f, ast.Name) and f.id in ('open', 'exec', 'eval', '__import__'):
                bad.append((f.id, node.lineno))
            elif isinstance(f, ast.Attribute):
                if f.attr in FORBIDDEN_ATTRS:
                    bad.append((f.attr, node.lineno))
                elif f.attr == 'dump' and isinstance(f.value, ast.Name) and f.value.id == 'json':
                    bad.append(('json.dump', node.lineno))
                elif f.attr == 'replace' and isinstance(f.value, ast.Name) and f.value.id in ('os', 'shutil'):
                    bad.append((f'{f.value.id}.replace', node.lineno))
        self.assertEqual(bad, [])

    def test_5_gba_table_text_so_e_referenciado_dentro_de__cli_load_codec(self):
        tree = ast.parse(SRC_PATH.read_text(encoding='utf-8'))
        funcs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == '_cli_load_codec']
        self.assertEqual(len(funcs), 1)
        inside = {id(n) for n in ast.walk(funcs[0])}
        refs = [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and n.value == 'gba_table_text']
        self.assertGreaterEqual(len(refs), 1)
        self.assertTrue(all(id(n) in inside for n in refs), 'gba_table_text referenciado fora do carregador sob demanda')
        imports = [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]
        for n in imports:
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module]
            self.assertFalse([x for x in names if x and x.startswith('gba_')], 'import estático de módulo do projeto')

    def test_6_cada_chamada_define_dont_write_bytecode(self):
        sys.dont_write_bytecode = False
        try:
            cli(['--help'])
            self.assertTrue(sys.dont_write_bytecode, 'main() deve desligar a gravação de bytecode')
        finally:
            sys.dont_write_bytecode = True


# ================================================================== subprocesso (ponta a ponta)
PROJECT_FILES = ['gba_block_repointer', 'gba_detector', 'gba_extractor', 'gba_inserter', 'gba_lang_filter',
                 'gba_relocator', 'gba_rom', 'gba_table_text', 'gba_translator', 'gba_utils']


def clean_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith('PYTHON')}
    env['PYTHONIOENCODING'] = 'utf-8'
    return env


class SubprocessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix='gba_proj_'))
        cls.proj = cls.tmp / 'proj'
        cls.proj.mkdir()
        for n in PROJECT_FILES:
            shutil.copy(find_file(n + '.py'), cls.proj / (n + '.py'))
        shutil.copy(SRC_PATH, cls.proj / 'gba_text_format.py')
        cls.elsewhere = cls.tmp / 'outro_lugar'
        cls.elsewhere.mkdir()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_script(self, args, script=None):
        cmd = [sys.executable, str(script or self.proj / 'gba_text_format.py')] + [str(a) for a in args]
        return subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', env=clean_env(),
                              cwd=str(self.elsewhere), timeout=120)

    def test_ponta_a_ponta_sem_criar_nada_no_disco(self):
        before = {p.name for p in self.proj.iterdir()}
        snap = snapshot()
        steps = [
            (['check-profile'] + P() + ['--format', 'json'], 0),
            (['inspect'] + P() + ['--hex', '16 05 FF 0B 01 48 69', '--format', 'json'], 0),
            (['validate'] + P() + ['--original-hex', '16 05 FF 00', '--translated-hex', '16 05', '--format', 'json'], 1),
            (['validate'] + P() + ['--entries', W('entries.json'), '--format', 'json'], 1),
            (['census'] + P() + ['--entries', W('entries_real.json'), '--format', 'json'], 0),
            (['inspect'] + P() + ['--hex', 'ZZ'], 2),
        ]
        for args, want in steps:
            with self.subTest(args=args[:1]):
                r = self.run_script(args)
                self.assertEqual(r.returncode, want, r.stderr[:300])
                if want == 2:
                    self.assertTrue(r.stderr.startswith('erro:'), r.stderr)
                    self.assertEqual(r.stdout, '')
                else:
                    json.loads(r.stdout)                                  # saída JSON válida
        self.assertEqual({p.name for p in self.proj.iterdir()}, before, 'a CLI criou arquivos (ex.: __pycache__)')
        self.assertEqual(sorted(os.listdir(self.elsewhere)), [], 'a CLI criou arquivos no diretório de trabalho')
        self.assertEqual(snapshot(), snap, 'arquivos de entrada alterados')

    def test_saida_igual_a_do_processo_em_memoria(self):
        args = ['validate'] + P() + ['--entries', W('entries.json'), '--format', 'json']
        r = self.run_script(args)
        code, out, _ = cli(args)
        self.assertEqual((r.returncode, r.stdout), (code, out))

    def test_ajuda_e_erros_de_argumento(self):
        r = self.run_script(['--help'])
        self.assertEqual(r.returncode, 0)
        for sub in ('check-profile', 'inspect', 'validate', 'census'):
            self.assertIn(sub, r.stdout)
        for bad in ([], ['inexistente'], ['inspect'], ['inspect', '--profile', 'x']):
            with self.subTest(args=bad):
                r = self.run_script(bad)
                self.assertEqual(r.returncode, 2)
                self.assertTrue(r.stderr.strip())

    def test_gba_table_text_e_carregado_so_sob_demanda(self):
        """Sozinho numa pasta (sem os outros módulos): check-profile sem --tbl funciona; o que precisa
        do codec falha de forma limpa (saída 2). Prova que a importação é sob demanda."""
        alone = self.tmp / 'sozinho'
        alone.mkdir()
        shutil.copy(SRC_PATH, alone / 'gba_text_format.py')
        script = alone / 'gba_text_format.py'
        r = self.run_script(['check-profile', '--profile', W('profile.json'), '--format', 'json'], script=script)
        self.assertEqual(r.returncode, 0, r.stderr[:300])
        self.assertTrue(json.loads(r.stdout)['ok'])
        r = self.run_script(['inspect'] + P() + ['--hex', '00'], script=script)
        self.assertEqual(r.returncode, 2)
        self.assertIn('gba_table_text.py não encontrado', r.stderr)
        self.assertEqual(sorted(os.listdir(alone)), ['gba_text_format.py'])

    def test_importar_o_modulo_nao_carrega_nada_do_projeto(self):
        code = ("import sys; sys.dont_write_bytecode = True; sys.path.insert(0, %r); import gba_text_format; "
                "bad = [m for m in sys.modules if m.startswith('gba_') and m != 'gba_text_format']; "
                "sys.exit(1 if bad else 0)") % str(self.proj)
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=clean_env())
        self.assertEqual(r.returncode, 0, r.stderr)


# ================================================================== determinismo e formato
class OutputTest(unittest.TestCase):
    def test_saida_deterministica(self):
        for argv in all_invocations():
            a, b = cli(argv), cli(argv)
            self.assertEqual(a, b, argv[:3])

    def test_json_tem_chaves_ordenadas_e_formato_fixo(self):
        for argv in all_invocations():
            if '--format' not in argv or argv[argv.index('--format') + 1] != 'json':
                continue
            code, out, _ = cli(argv)
            if code == 2:
                continue
            canonical = json.dumps(json.loads(out), ensure_ascii=False, sort_keys=True, indent=2) + '\n'
            self.assertEqual(out, canonical, argv[:3])

    def test_stdout_so_tem_o_resultado_e_stderr_so_o_diagnostico(self):
        code, out, err = cli(['validate'] + P() + ['--entries', W('entries.json')])
        self.assertEqual((code, err), (1, ''))                       # achados não vão para stderr
        code, out, err = cli(['inspect'] + P() + ['--hex', 'ZZ'])
        self.assertEqual((code, out), (2, ''))
        self.assertTrue(err.startswith('erro:'))

    def test_json_nao_tem_timestamps_nem_caminhos_absolutos(self):
        _, out, _ = cli(['census'] + P() + ['--entries', W('entries_real.json'), '--format', 'json'])
        self.assertNotIn(str(workspace()), out)
        self.assertNotRegex(out, r'20\d\d-\d\d-\d\d')


# ================================================================== ROM real (opcional)
class RomCliTest(unittest.TestCase):
    """Depende da ROM real: ignorado se ela não estiver disponível."""

    def setUp(self):
        rom_path = find_rom()
        real_prof = find_file('mario_luigi_ss.json')
        if rom_path is None or real_prof is None:
            self.skipTest('ROM ou perfil real ausente (defina GBA_TEST_ROM)')
        import gba_table_text as tt
        rom = tt.read_rom(str(rom_path))
        census = load('census_expected.json')
        if f'{zlib.crc32(rom) & 0xFFFFFFFF:08X}' != census['_meta']['rom_crc32']:
            self.skipTest('ROM diferente da usada nas fixtures')
        profile = tt.load_profile(str(real_prof))
        table = tt.Table(rom, profile)
        codec = tt.Codec.from_tbl(str(FIX / 'minha.tbl'))
        entries, problems = tt.extract_entries(rom, profile, codec, table, slots=['all'])
        self.assertEqual(len(problems), 0)
        self.entries, self.census, self.codec = entries, census, codec
        self.tmp = Path(tempfile.mkdtemp(prefix='gba_rom_'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_contrato_do_json_extraido_corpo_sem_terminador(self):
        """SPEC §4.1 verificado nos dados REAIS: `original_hex` é o corpo, o terminador vem à parte."""
        for e in self.entries:
            body = bytes.fromhex(e['original_hex'])
            self.assertEqual(e['terminator_hex'], 'FF0A00', e['id'])
            self.assertEqual(e['raw_size'], len(body) + 3, e['id'])
            self.assertNotIn(TERM, body, e['id'])
            self.assertFalse(body.endswith(TERM), e['id'])

    def test_census_via_cli_igual_ao_censo_esperado_das_fixtures(self):
        path = self.tmp / 'rom_entries.json'
        path.write_text(json.dumps(self.entries, ensure_ascii=False), encoding='utf-8')
        code, j, _ = cli_json(['census'] + P() + ['--entries', str(path)])
        exp = self.census
        self.assertEqual(code, 0)
        self.assertEqual(j['messages'], exp['messages'])
        self.assertEqual((j['body_bytes'], j['ff_bytes']), (exp['body_bytes'], exp['ff_bytes']))
        self.assertEqual(j['commands'], exp['commands'])
        self.assertEqual(j['tokens_by_kind'], exp['tokens_by_kind'])
        self.assertEqual(j['raw_byte_counts'], exp['raw_byte_counts'])
        self.assertEqual(j['last_token'], exp['last_token'])
        self.assertEqual(j['header']['present'], exp['header']['present'])
        self.assertEqual(j['header']['byte_values'], [exp['header']['b0'], exp['header']['b1']])
        self.assertEqual(j['header']['after_header'], {'FF0B01': exp['header']['followed_by_FF0B01']})
        self.assertEqual((j['tokenization_warnings'], j['terminator_in_body'], j['entry_errors']), ({}, 0, []))

    def test_validate_via_cli_nas_11935_entradas_texto_embaralhado_sem_achados(self):
        dec = self.codec.dec
        spec = F.FormatSpec.from_profile_file(FIX / 'profile_textformat_test.json', dec=dec)
        rows = []
        for e in self.entries:
            data = bytes.fromhex(e['original_hex'])
            canon = F.view_to_canonical(F.bytes_to_view(data, spec, dec))
            rows.append(make_entry(e['id'], e['original_hex'], slot=e['slot'], rec=e['records'][0],
                                   translation=text_runs(canon, 'Zz')))
        path = self.tmp / 'rom_translated.json'
        path.write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8')
        before = sha(path)
        code, j, _ = cli_json(['validate'] + P() + ['--entries', str(path)])
        self.assertEqual(code, 0)
        self.assertEqual(j['summary'], {'total': 11935, 'validated': 11935, 'untranslated': 0, 'with_errors': 0,
                                        'with_warnings': 0, 'entry_errors': 0})
        self.assertEqual(sha(path), before)
        # a mesma tradução, mas com o terminador final colado ao corpo: 11.935 V-E2 (um por entrada)
        rows2 = [dict(r, translation=r['translation'] + '{FF}{0A}{00}') for r in rows]
        path2 = self.tmp / 'rom_translated_term.json'
        path2.write_text(json.dumps(rows2, ensure_ascii=False), encoding='utf-8')
        code, j, _ = cli_json(['validate'] + P() + ['--entries', str(path2), '--limit', '500'])
        self.assertEqual(code, 1)
        self.assertEqual(j['summary']['with_errors'], 500)
        for r in j['results']:
            e2 = [i for i in r['errors'] if i['code'] == 'V-E2']
            self.assertEqual(len(e2), 1)

    def test_inspect_via_cli_em_entradas_reais(self):
        path = self.tmp / 'rom_entries_small.json'
        path.write_text(json.dumps(self.entries[:50], ensure_ascii=False), encoding='utf-8')
        code, j, _ = cli_json(['inspect'] + P() + ['--entries', str(path)])
        self.assertEqual(code, 0)
        self.assertEqual(len(j['messages']), 50)
        for m, e in zip(j['messages'], self.entries[:50]):
            self.assertEqual(m['warnings'], [])
            self.assertIsNone(m['terminator_offset'])
            self.assertEqual(m['tokens'][0]['kind'], 'header')
            self.assertEqual(sum(t['length'] for t in m['tokens']), len(bytes.fromhex(e['original_hex'])))


if __name__ == '__main__':
    unittest.main(verbosity=2)
