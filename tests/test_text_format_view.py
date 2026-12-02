#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Etapa 6 — representação visual / canônica (to_view, view_to_bytes,
view_to_canonical) e a PROVA da bijeção.

Camadas da prova:
  1. SINTAXE: as 66.048 tags possíveis (`{FF}`, `{XX}`, `{FF_XX}`, `{FF_XX_PP}`)
     são disjuntas e inversíveis; toda chave fora de tag é erro.
  2. CHAVES: bytes 7B/7D (raw no Codec real) e até um codec hostil que os mapeie
     como texto nunca geram chave solta.
  3. BIJEÇÃO: injetividade EXAUSTIVA em ~260 mil mensagens (bytes → visão → bytes),
     ida e volta de tokens, ponto fixo da normalização, e 11.935 mensagens reais.
  4. CONCORDÂNCIA: com o oráculo independente e com o Codec EXISTENTE.

Nada aqui persiste a visão em JSON nem toca o translator/pipeline.
"""
import copy
import json
import random
import re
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
import fixture_oracle as O  # noqa: E402
from test_protected_files import find_file, find_rom  # noqa: E402  (só utilitários)
from test_text_format_tokenizer import gen_message, variants  # noqa: E402  (só funções)

C = F.Codes
FF = 0xFF
# regex INDEPENDENTE da do módulo, só para checar a saída normalizada (maiúsculas)
TAG_OUT = re.compile(r'\{(?:[0-9A-F]{2}|FF_[0-9A-F]{2}(?:_[0-9A-F]{2})?)\}')
_CTX = {}


def ctx():
    if not _CTX:
        import gba_table_text as tt
        codec = tt.Codec.from_tbl(str(FIX / 'minha.tbl'))
        p = json.loads((FIX / 'profile_textformat_test.json').read_text(encoding='utf-8'))
        dec2 = dict(codec.dec)
        dec2[0x7B], dec2[0x7D] = '{', '}'                 # codec HOSTIL: chaves como texto
        enc2 = dict(codec.enc)
        enc2['{'], enc2['}'] = 0x7B, 0x7D
        _CTX.update(tt=tt, codec=codec, dec=codec.dec, enc=codec.enc, prof=p,
                    spec=F.FormatSpec.from_profile(p, dec=codec.dec), dec2=dec2, enc2=enc2)
    return _CTX


def load(name):
    return json.loads((FIX / name).read_text(encoding='utf-8'))


def loose_braces(view):
    """Há '{' ou '}' fora de tags válidas?"""
    rest = TAG_OUT.sub('', view)
    return '{' in rest or '}' in rest


def vw(dsl):
    c = ctx()
    return F.bytes_to_view(O.dsl_bytes(dsl), c['spec'], c['dec'])


def rt_ok(data, spec, dec, enc):
    v = F.bytes_to_view(data, spec, dec)
    return v, F.view_to_bytes(v, enc) == data


# ------------------------------------------------------------------ 1. sintaxe
class TagSyntaxTest(unittest.TestCase):
    def test_as_66048_tags_possiveis_sao_disjuntas_e_inversiveis(self):
        forms = {}
        for x in range(256):
            forms['{%02X}' % x] = bytes((x,))                       # inclui '{FF}'
            forms['{FF_%02X}' % x] = bytes((FF, x))
            for p in range(256):
                forms['{FF_%02X_%02X}' % (x, p)] = bytes((FF, x, p))
        self.assertEqual(len(forms), 256 + 256 + 65536)
        self.assertEqual(len(set(forms.values())), len(forms), 'duas tags distintas com os mesmos bytes')
        for s, b in forms.items():
            self.assertEqual(F.view_to_bytes(s, {}), b, s)           # cada tag tem UMA leitura
            self.assertEqual(F.view_to_canonical(s), ''.join('{%02X}' % c for c in b), s)
        # 1 byte <-> {XX}; 2 bytes <-> {FF_XX}; 3 bytes <-> {FF_XX_PP}: comprimentos não se misturam
        for s, b in forms.items():
            if s.startswith('{FF_'):
                self.assertEqual(len(b), 2 if s.count('_') == 1 else 3)
            else:
                self.assertEqual(len(b), 1)

    def test_maiusculas_e_minusculas_na_leitura_maiuscula_na_saida(self):
        for v, want in (('{ff_0c_ff}', b'\xff\x0c\xff'), ('{Ff_0C_fF}', b'\xff\x0c\xff'),
                        ('{ff}', b'\xff'), ('{7b}', b'\x7b'), ('{Fe}', b'\xfe')):
            self.assertEqual(F.view_to_bytes(v, {}), want, v)
        self.assertEqual(F.view_to_canonical('{ff_0c_ab}{7b}'), '{FF}{0C}{AB}{7B}')

    def test_toda_sintaxe_invalida_e_erro_com_posicao(self):
        cases = [
            ('{', C.VIEW_TAG_INVALIDA, 0), ('}', C.VIEW_CHAVE_SOLTA, 0), ('{}', C.VIEW_TAG_INVALIDA, 0),
            ('{F}', C.VIEW_TAG_INVALIDA, 0), ('{FFF}', C.VIEW_TAG_INVALIDA, 0),
            ('{FF_}', C.VIEW_TAG_INVALIDA, 0), ('{FF_1}', C.VIEW_TAG_INVALIDA, 0),
            ('{FF_123}', C.VIEW_TAG_INVALIDA, 0), ('{FF_12_}', C.VIEW_TAG_INVALIDA, 0),
            ('{FF_12_3}', C.VIEW_TAG_INVALIDA, 0), ('{FF_12_34_56}', C.VIEW_TAG_INVALIDA, 0),
            ('{ FF }', C.VIEW_TAG_INVALIDA, 0), ('{GG}', C.VIEW_TAG_INVALIDA, 0),
            ('{{FF}}', C.VIEW_TAG_INVALIDA, 0), ('{FF', C.VIEW_TAG_INVALIDA, 0),
            ('FF}', C.VIEW_CHAVE_SOLTA, 2), ('ab{FF_ZZ}', C.VIEW_TAG_INVALIDA, 2),
            ('a}b', C.VIEW_CHAVE_SOLTA, 1), ('{FF}}', C.VIEW_CHAVE_SOLTA, 4),
            ('{FF}{', C.VIEW_TAG_INVALIDA, 4), ('{FF_0C_FF_00}', C.VIEW_TAG_INVALIDA, 0),
            ('{FF-35}', C.VIEW_TAG_INVALIDA, 0), ('{0x35}', C.VIEW_TAG_INVALIDA, 0),
        ]
        enc = ctx()['enc']
        for v, code, off in cases:
            for fn in (lambda s: F.view_to_bytes(s, enc), F.view_to_canonical):
                with self.subTest(view=v):
                    with self.assertRaises(F.ViewSyntaxError) as cm:
                        fn(v)
                    self.assertEqual((cm.exception.code, cm.exception.offset), (code, off))

    def test_aliases_nao_normalizados_sao_aceitos_mas_nao_sao_a_saida(self):
        c = ctx()
        spec, dec, enc = c['spec'], c['dec'], c['enc']
        # '{FF}{35}' e '{FF_35}' denotam os MESMOS bytes; só o segundo é a saída de to_view
        a, b = '{FF}{35}', '{FF_35}'
        self.assertEqual(F.view_to_bytes(a, enc), F.view_to_bytes(b, enc))
        self.assertEqual(F.normalize_view(a, spec, dec, enc), b)
        self.assertFalse(F.is_normalized_view(a, spec, dec, enc))
        self.assertTrue(F.is_normalized_view(b, spec, dec, enc))
        self.assertFalse(F.is_normalized_view('{ff_35}', spec, dec, enc), 'minúsculas não são normalizadas')
        # bytes FF FF 35: dois FF soltos + comando
        self.assertEqual(F.normalize_view('{FF_FF}{35}', spec, dec, enc), '{FF}{FF_35}')
        self.assertEqual(F.normalize_view('{FF}{0C}{FF}', spec, dec, enc), '{FF_0C_FF}')
        self.assertEqual(F.normalize_view('{FF}{0C}{05}{1C}{1D}', spec, dec, enc), '{FF_0C_05}{1C}{1D}')

    def test_caractere_sem_byte_e_tipos_invalidos(self):
        enc = ctx()['enc']
        with self.assertRaises(F.ViewSyntaxError) as cm:
            F.view_to_bytes('ab\u2603c', enc)
        self.assertEqual((cm.exception.code, cm.exception.offset), (C.VIEW_CHAR_SEM_BYTE, 2))
        for bad in (5, None, b'x', ['a']):
            with self.assertRaises(TypeError):
                F.view_to_bytes(bad, enc)
            with self.assertRaises(TypeError):
                F.view_to_canonical(bad)


# ------------------------------------------------------------------ 2. chaves
class BraceConflictTest(unittest.TestCase):
    def test_bytes_7B_e_7D_no_codec_real_sao_raw_e_viram_tags(self):
        c = ctx()
        self.assertNotIn(0x7B, c['dec'])
        self.assertNotIn(0x7D, c['dec'])
        cases = {
            "16 05 'a' 7B 'b' 7D 'c'": '{16}{05}a{7B}b{7D}c',
            "16 05 7B 7D": '{16}{05}{7B}{7D}',
            "16 05 7D 7B": '{16}{05}{7D}{7B}',
            "16 05 FF 7B 7D": '{16}{05}{FF_7B}{7D}',                  # FF 7B é opcode desconhecido
            "16 05 7B FF 00 7D": '{16}{05}{7B}{FF_00}{7D}',
            "16 05 FF 0C 7B": '{16}{05}{FF_0C_7B}',                    # 7B como argumento (não observado)
            "16 05 FF 7D": '{16}{05}{FF_7D}',
            "16 05 7B": '{16}{05}{7B}',
            "7B 7D": '{7B}{7D}',
            "'AB'": 'AB',
        }
        for dsl, want in cases.items():
            with self.subTest(dsl=dsl):
                v = vw(dsl)
                self.assertEqual(v, want)
                self.assertFalse(loose_braces(v))
                self.assertEqual(F.view_to_bytes(v, c['enc']), O.dsl_bytes(dsl))

    def test_nenhuma_chave_solta_em_nenhuma_saida_com_todos_os_bytes(self):
        c = ctx()
        for a in range(256):
            for b in (0x00, 0x41, 0x7B, 0x7D, 0xFF):
                for data in (bytes((a, b)), bytes((FF, a, b)), bytes((0x7B, a, 0x7D, b))):
                    v = F.bytes_to_view(data, c['spec'], c['dec'])
                    self.assertFalse(loose_braces(v), (data.hex(), v))
                    self.assertEqual(F.view_to_bytes(v, c['enc']), data)

    def test_codec_hostil_que_mapeia_chaves_como_texto_nunca_gera_chave_solta(self):
        c = ctx()
        spec, dec2, enc2 = c['spec'], c['dec2'], c['enc2']
        data = O.dsl_bytes("16 05 'a' 7B 'b' 7D 'c' FF 00 7B")
        toks = F.tokenize(data, spec, dec2).tokens
        self.assertEqual([t.kind.value for t in toks],
                         ['header', 'text', 'command', 'text'], 'com dec2 as chaves são TEXTO')
        v = F.to_view(toks, dec2)
        self.assertEqual(v, '{16}{05}a{7B}b{7D}c{FF_00}{7B}')          # ...mas a visão as escapa
        self.assertFalse(loose_braces(v))
        self.assertEqual(F.view_to_bytes(v, enc2), data)
        self.assertEqual(F.view_to_bytes(v, c['enc']), data, 'o escape não depende de enc mapear chaves')
        self.assertTrue(F.is_normalized_view(v, spec, dec2, enc2))
        rep = F.check_view_codec(dec2, enc2)
        self.assertTrue(rep.ok)
        self.assertEqual(rep.warning_codes(), [C.VIEW_CODEC_CHAR_CHAVE] * 2)

    def test_chave_literal_nunca_e_texto_nem_com_codec_hostil(self):
        c = ctx()
        for v in ('{', '}', 'a{b', 'a}b', '{x}'):
            with self.subTest(view=v):
                with self.assertRaises(F.ViewSyntaxError):
                    F.view_to_bytes(v, c['enc2'])        # enc2 mapeia '{' e '}' e MESMO ASSIM falha
                with self.assertRaises(F.ViewSyntaxError):
                    F.view_to_canonical(v)

    def test_codec_que_mistura_chave_e_outros_caracteres_e_recusado(self):
        c = ctx()
        dec3 = dict(c['dec'])
        dec3[0x7B] = '{{'
        tok = F.tokenize(b'\x7b', c['spec'], dec3).tokens
        self.assertEqual(tok[0].kind, F.TokenKind.TEXT)
        with self.assertRaises(F.ViewError) as cm:
            F.to_view(tok, dec3)
        self.assertEqual(cm.exception.code, C.VIEW_CODEC_CHAR_MULTI)

    def test_texto_que_parece_tag_mas_nao_tem_chaves_e_so_texto(self):
        c = ctx()
        for txt in ('FF_35', 'FF', '35', 'FF_0C_FF', '_', 'FF 35', '0B_01'):
            with self.subTest(txt=txt):
                self.assertTrue(all(ch in c['enc'] for ch in txt), f'{txt!r}: caractere fora da .tbl')
                data = F.view_to_bytes(txt, c['enc'])
                self.assertEqual(len(data), len(txt), 'cada caractere vira um byte de texto')
                r = F.tokenize(data, c['spec'], c['dec'])
                self.assertEqual([t.kind.value for t in r.tokens], ['text'])
                self.assertFalse(any(t.kind is F.TokenKind.COMMAND for t in r.tokens))
                self.assertEqual(F.bytes_to_view(data, c['spec'], c['dec']), txt)

    def test_texto_encostado_nas_tags(self):
        c = ctx()
        codec = c['codec']
        for v, want in (('A{FF_35}B', b'A\xff\x35B'), ('{FF}A', b'\xffA'), ('A{FF}', b'A\xff'),
                        ('{FF_0C_FF}{FF_0B_01}', b'\xff\x0c\xff\xff\x0b\x01'), ('{7B}A{7D}', b'\x7bA\x7d')):
            with self.subTest(view=v):
                self.assertEqual(F.view_to_bytes(v, c['enc']), want)
                self.assertEqual(codec.encode_parts(codec.parse_text(F.view_to_canonical(v))), want)


# ------------------------------------------------------------------ 3. bijeção
class BijectionTest(unittest.TestCase):
    def test_injetividade_exaustiva_bytes_para_visao(self):
        c = ctx()
        spec, dec, enc = c['spec'], c['dec'], c['enc']
        domain = [b''] + [bytes((a,)) for a in range(256)]
        domain += [bytes((a, b)) for a in range(256) for b in range(256)]
        for first in (FF, 0x7B, 0x41):                      # comando/desconhecido, chave, texto
            domain += [bytes((first, b, d)) for b in range(256) for d in range(256)]
        self.assertEqual(len(domain), len(set(domain)))
        seen = {}
        for data in domain:
            v = F.bytes_to_view(data, spec, dec)
            self.assertNotIn(v, seen, f'COLISÃO: {data.hex()} e {seen.get(v, b"").hex()} -> {v}')
            seen[v] = data
            self.assertEqual(F.view_to_bytes(v, enc), data)      # inversa à esquerda
            self.assertFalse(loose_braces(v))
        self.assertEqual(len(seen), len(domain))
        # sobrejetividade sobre as visões normalizadas: cada uma volta a si mesma
        for v, data in list(seen.items())[::97]:
            self.assertTrue(F.is_normalized_view(v, spec, dec, enc), v)

    def test_tokens_visao_tokens_em_6_variantes_de_perfil(self):
        c = ctx()
        dec, enc = c['dec'], c['enc']
        for name, p in variants().items():
            spec = F.FormatSpec.from_profile(p, dec=dec)
            rng = random.Random(61)
            with self.subTest(variante=name):
                for _ in range(800):
                    data = gen_message(rng, spec, dec)
                    r = F.tokenize(data, spec, dec)
                    v = F.to_view(r, dec)
                    r2 = F.view_to_tokens(v, spec, dec, enc)
                    self.assertEqual(r2, r, data.hex())                    # tokens e avisos
                    self.assertEqual(F.to_view(r2.tokens, dec), v)         # ponto fixo
                    self.assertEqual(F.to_view(list(r.tokens), dec), v)    # iterável de tokens

    def test_normalizacao_idempotente_e_aliases_voltam_a_forma_normal(self):
        c = ctx()
        spec, dec, enc = c['spec'], c['dec'], c['enc']
        rng = random.Random(62)
        alias = re.compile(r'\{FF_([0-9A-F]{2})(?:_([0-9A-F]{2}))?\}')

        def explode(m):                       # {FF_XX[_PP]} -> {FF}{XX}[{PP}]
            return '{FF}{%s}' % m.group(1) + ('{%s}' % m.group(2) if m.group(2) else '')

        for _ in range(1500):
            data = gen_message(rng, spec, dec)
            v = F.bytes_to_view(data, spec, dec)
            self.assertTrue(F.is_normalized_view(v, spec, dec, enc))
            self.assertEqual(F.normalize_view(v, spec, dec, enc), v)
            w = TAG_OUT.sub(lambda m: m.group(0).lower(), alias.sub(explode, v))   # só as TAGS em minúsculas
            self.assertEqual(F.view_to_bytes(w, enc), data)
            self.assertEqual(F.normalize_view(w, spec, dec, enc), v)
            self.assertEqual(F.normalize_view(F.normalize_view(w, spec, dec, enc), spec, dec, enc), v)

    def test_forma_canonica_concorda_com_o_codec_existente(self):
        c = ctx()
        codec, spec, dec = c['codec'], c['spec'], c['dec']
        rng = random.Random(63)
        for _ in range(3000):
            data = gen_message(rng, spec, dec)
            v = F.bytes_to_view(data, spec, dec)
            canon = F.view_to_canonical(v)
            self.assertEqual(codec.encode_parts(codec.parse_text(canon)), data)   # Codec.parse_text
            self.assertEqual(canon, F.view_to_canonical(F.normalize_view(v, spec, dec, c['enc'])))
            self.assertFalse(re.search(r'\{FF_', canon), 'a forma canônica não usa {FF_xx}')

    def test_11935_mensagens_reais(self):
        rom_path = find_rom()
        real_prof = find_file('mario_luigi_ss.json')
        if rom_path is None or real_prof is None:
            self.skipTest('ROM ou perfil real ausente (defina GBA_TEST_ROM)')
        c = ctx()
        tt, spec, dec, enc, codec = c['tt'], c['spec'], c['dec'], c['enc'], c['codec']
        rom = tt.read_rom(str(rom_path))
        if f'{zlib.crc32(rom) & 0xFFFFFFFF:08X}' != load('census_expected.json')['_meta']['rom_crc32']:
            self.skipTest('ROM diferente da usada nas fixtures')
        profile = tt.load_profile(str(real_prof))
        table = tt.Table(rom, profile)
        entries, problems = tt.extract_entries(rom, profile, codec, table, slots=['all'])
        self.assertEqual(len(problems), 0)
        ospec = O.spec_from_profile(c['prof'])
        by_view, n = {}, 0
        for e in entries:
            data = bytes.fromhex(e['original_hex'])
            for _ in e['records']:
                n += 1
                r = F.tokenize(data, spec, dec)
                v = F.to_view(r, dec)
                self.assertEqual(F.view_to_bytes(v, enc), data, e['id'])
                self.assertEqual(F.view_to_tokens(v, spec, dec, enc), r, e['id'])
                self.assertEqual(v, O.render_view(O.tokenize(data, ospec, dec)[0], dec), e['id'])
                self.assertEqual(codec.encode_parts(codec.parse_text(F.view_to_canonical(v))), data, e['id'])
                self.assertFalse(loose_braces(v))
                self.assertEqual(by_view.setdefault(v, data), data, 'duas mensagens com a mesma visão')
        self.assertEqual(n, 11935)
        self.assertEqual(len(by_view), len({bytes.fromhex(e['original_hex']) for e in entries}),
                         'mensagens distintas devem ter visões distintas')


# ------------------------------------------------------------------ 4. concordância
class OracleDifferentialTest(unittest.TestCase):
    def test_visao_e_forma_canonica_iguais_as_do_oraculo_independente(self):
        c = ctx()
        dec, enc = c['dec'], c['enc']
        for name, p in variants().items():
            spec = F.FormatSpec.from_profile(p, dec=dec)
            ospec = O.spec_from_profile(p)
            rng = random.Random(64)
            with self.subTest(variante=name):
                for _ in range(700):
                    data = gen_message(rng, spec, dec)
                    otoks, _ = O.tokenize(data, ospec, dec)
                    v = F.bytes_to_view(data, spec, dec)
                    self.assertEqual(v, O.render_view(otoks, dec), data.hex())
                    self.assertEqual(F.view_to_canonical(v), O.render_canonical(otoks, dec))
                    self.assertEqual(F.view_to_bytes(v, enc), O.view_to_bytes(v, enc))


class FixturesViewTest(unittest.TestCase):
    EXPECTED_VIEWS = {   # escritas à mão, independentes do arquivo de fixtures
        # comandos conhecidos
        's01-basico': '{16}{05}{FF_0B_01}Hi{FF_11_01}',
        's02-quebra-e-pausa': '{16}{05}{FF_0B_01}A{FF_00}B{FF_0C_1E}C',
        's34-opcode-imprimivel': '{16}{05}{FF_6E}Please',
        's38-sequencia-pagina': '{16}{05}{FF_11_00}{FF_01_00}{FF_0B_01}{FF_35}x',
        # FF 0C FF (argumento FF)
        's03-arg-FF-no-fim': '{16}{05}{FF_0B_01}Hi{FF_0C_FF}',
        's04-arg-FF-antes-de-comando': '{16}{05}{FF_0C_FF}{FF_0B_01}',
        's35-dois-FF0CFF': '{16}{05}{FF_0C_FF}{FF_0C_FF}',
        # FF solto
        's05-ff-solto-final': '{16}{05}Hi{FF}',
        's06-ff-ff-final': '{16}{05}Hi{FF}{FF}',
        's07-ff-ff-comando': '{16}{05}{FF}{FF_0C_05}',
        's08-ff-ff-35': '{16}{05}{FF}{FF_35}',
        # desconhecidos (D7)
        's09-opcode-desconhecido': '{16}{05}A{FF_9A}B',
        's10-desconhecido-sem-arg': '{16}{05}{FF_9A}{01}{02}',
        's30-D7-FF35-FF34-FF2B': '{16}{05}{FF_35}{FF_34}{FF_2B}x',
        's29-raw-B4-82-97': '{16}{05}{B4}{82}{97}',
        's11-terminador-no-corpo': '{16}{05}A{FF_0A}{00}B',
        # argumentos não observados (Q2/Q4)
        's14-P-arg-nao-observado-texto': '{16}{05}{FF_10}Ax',
        's12-P-arg-nao-observado': '{16}{05}{FF_0E}{07}x',
        's32-C-arg-nao-observado': '{16}{05}{FF_0B_02}x',
        # truncados / sem cabeçalho / vazia
        's16-truncado-0C': '{16}{05}Hi{FF_0C}',
        's19-sem-cabecalho': '{FF_0B_01}Hi',
        's33-vazia': '',
        # chaves 7B/7D
        's42-chaves-7B-7D-no-texto': '{16}{05}a{7B}b{7D}c',
        's43-chaves-seguidas': '{16}{05}{7B}{7D}',
        's44-FF-7B-7D': '{16}{05}{FF_7B}{7D}',
        's45-chaves-ao-redor-de-comando': '{16}{05}{7B}{FF_00}{7D}',
        # ASCII normal
        's46-ascii-normal': '{16}{05}Hello, World! 0123 abc?',
    }

    def test_visoes_escritas_a_mao(self):
        c = ctx()
        by_id = {x['id']: x for x in load('messages_synthetic.json')['cases']}
        for cid, want in self.EXPECTED_VIEWS.items():
            with self.subTest(caso=cid):
                data = bytes.fromhex(by_id[cid]['hex'])
                self.assertEqual(F.bytes_to_view(data, c['spec'], c['dec']), want)
                self.assertEqual(F.view_to_bytes(want, c['enc']), data)

    def test_todas_as_fixtures_sinteticas_e_reais(self):
        c = ctx()
        spec, dec, enc, codec = c['spec'], c['dec'], c['enc'], c['codec']
        for fname in ('messages_synthetic.json', 'messages_real.json'):
            for x in load(fname)['cases']:
                with self.subTest(arquivo=fname, caso=x['id']):
                    data = bytes.fromhex(x['hex'])
                    r = F.tokenize(data, spec, dec)
                    v = F.to_view(r, dec)
                    self.assertEqual(v, x['view'])
                    self.assertEqual(F.view_to_bytes(x['view'], enc), data)
                    self.assertEqual(F.view_to_canonical(x['view']), x['canonical'])
                    self.assertEqual(codec.encode_parts(codec.parse_text(x['canonical'])), data)
                    self.assertEqual(F.view_to_tokens(x['view'], spec, dec, enc), r)
                    self.assertTrue(F.is_normalized_view(x['view'], spec, dec, enc))
                    self.assertFalse(loose_braces(x['view']))

    def test_edicao_do_texto_na_visao_preserva_os_nao_texto(self):
        """O uso futuro (tradução): trocar SÓ o texto da visão não mexe nos comandos."""
        c = ctx()
        spec, dec, enc = c['spec'], c['dec'], c['enc']
        non_text = lambda toks: [(t.kind, t.data) for t in toks if t.kind is not F.TokenKind.TEXT]
        for x in load('messages_real.json')['cases']:
            with self.subTest(caso=x['id']):
                orig = F.tokenize(bytes.fromhex(x['hex']), spec, dec)
                for repl in ('Z', 'FF_35 FF 0C 7B 35'):
                    edited = re.sub(r'(?:^|(?<=\}))([^{}]+)', lambda m: repl, x['view'])
                    toks = F.view_to_tokens(edited, spec, dec, enc)
                    self.assertEqual(non_text(toks.tokens), non_text(orig.tokens))


class CodecCheckTest(unittest.TestCase):
    def test_codec_real_e_inversivel(self):
        c = ctx()
        rep = F.check_view_codec(c['dec'], c['enc'])
        self.assertTrue(rep.ok, rep.as_tuple())
        self.assertEqual(rep.warnings, [])
        self.assertEqual(len(c['dec']), 141)
        for b, ch in c['dec'].items():
            self.assertEqual(c['enc'][ch], b)

    def test_inconsistencias_sao_detectadas(self):
        c = ctx()
        enc = dict(c['enc'])
        enc['A'] = 0x42
        self.assertIn(C.VIEW_CODEC_INCONSISTENTE, F.check_view_codec(c['dec'], enc).error_codes())
        dec = dict(c['dec'])
        dec[0x01] = 'AB'
        self.assertIn(C.VIEW_CODEC_CHAR_MULTI, F.check_view_codec(dec, c['enc']).error_codes())
        dec = dict(c['dec'])
        dec[0x01] = 'A'                                    # dois bytes para o mesmo caractere
        self.assertIn(C.VIEW_CODEC_INCONSISTENTE, F.check_view_codec(dec, c['enc']).error_codes())


class ToViewInputTest(unittest.TestCase):
    def test_tokens_invalidos_sao_recusados(self):
        c = ctx()
        dec = c['dec']
        T = F.Token
        bad = [
            ([T('command', b'\x35')], C.VIEW_TOKEN_INVALIDO),            # command de 1 byte
            ([T('command', b'\x00\x35')], C.VIEW_TOKEN_INVALIDO),        # não começa com FF
            ([T('command', b'\xff\x0c\x05\x01')], C.VIEW_TOKEN_INVALIDO),
            ([T('unknown', b'\xff')], C.VIEW_TOKEN_INVALIDO),
            ([T('lone_ff', b'\xff\x35')], C.VIEW_TOKEN_INVALIDO),
            (['x'], C.VIEW_TOKEN_INVALIDO),
            ([T('text', b'\x97')], C.VIEW_BYTE_SEM_CHAR),                # byte sem caractere
        ]
        for toks, code in bad:
            with self.subTest(code=code, toks=str(toks)[:40]):
                with self.assertRaises(F.ViewError) as cm:
                    F.to_view(toks, dec)
                self.assertEqual(cm.exception.code, code)
        with self.assertRaises(F.ViewError):                              # dec precisa ser byte->caractere
            F.to_view([T('text', b'A')], {0x41})

    def test_aceita_resultado_ou_iterable_e_e_puro(self):
        c = ctx()
        r = F.tokenize(O.dsl_bytes("16 05 FF 0B 01 'Hi'"), c['spec'], c['dec'])
        v = F.to_view(r, c['dec'])
        self.assertEqual(v, '{16}{05}{FF_0B_01}Hi')
        self.assertEqual(F.to_view(iter(r.tokens), c['dec']), v)
        self.assertEqual(F.to_view(r, c['dec']), v)
        self.assertEqual(F.to_view([], c['dec']), '')


class ScopeTest(unittest.TestCase):
    def test_a_visao_nao_e_persistida_nem_integrada(self):
        src = (ROOT / 'gba_text_format.py').read_text(encoding='utf-8')
        self.assertNotIn('original_named', src)
        self.assertIsNone(re.search(r'\.write\w*\(|\bopen\(|json\.dump\(', src))   # json.dumps só serializa
        for name in ('gba_table_text', 'gba_relocator', 'gba_translator', 'gba_inserter', 'gba_rom',
                     'gba_extractor', 'gba_utils', 'gba_detector', 'gba_lang_filter', 'gba_block_repointer'):
            p = find_file(name + '.py')
            self.assertIsNotNone(p)
            text = p.read_text(encoding='utf-8', errors='replace')
            self.assertNotIn('gba_text_format', text, name)
            self.assertNotIn('{FF_', text, f'{name}: a visão não pode vazar para o código existente')
        real = find_file('mario_luigi_ss.json')
        if real is not None:
            self.assertNotIn('{FF_', real.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
