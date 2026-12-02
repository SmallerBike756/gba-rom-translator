#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Etapa 7 — validador original × tradução (validate_report / validate).

Definições normativas: docs/TEXT_FORMAT_SPEC.md §11 (v1.3).
  V-E1, V-E2  = ERROS      V-W1, V-W2 = AVISOS (V-W2 só na tradução)

Fontes das expectativas (nenhuma é "o próprio validador rodando"):
  * as fixtures existentes (`validation_cases.json`, `w2_cases`), travadas por hash;
  * tabelas escritas à mão, com offsets contados byte a byte nos comentários;
  * construção por peças: a contagem esperada sai da COMPOSIÇÃO da mensagem.

Testes que dependem da ROM real ficam em `RomValidatorTest` e são ignorados sem ela.
Nenhuma integração com tradutor, JSON, layout ou relocator.
"""
import copy
import hashlib
import itertools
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
import fixture_oracle as O  # noqa: E402  (aqui só como CONSTRUTOR de bytes: dsl_bytes / compact_to_tokens)
from test_protected_files import find_file, find_rom  # noqa: E402  (só utilitários)
from test_text_format_tokenizer import gen_message  # noqa: E402  (só gerador)

C = F.Codes
TERM = b'\xff\x0a\x00'
_CTX = {}

# hashes (sha256) das fixtures de referência no início da etapa 7: não podem mudar em silêncio
FIXTURE_HASHES = {
    'validation_cases.json': '7bcc0a7bab78cca0317bc5c56d58030271ffe303519cf7c06fb677d480164c0a',
    'messages_synthetic.json': '25ff9855ae6f3efb02e05ebe640b83b931c07dd2f4ca585d81a1e96662bcb88d',
    'messages_real.json': '9cabdc663b3b7c1e3dbfc577a787306fd34884f9b78786568b9d0276599a8778',
}


def ctx():
    if not _CTX:
        import gba_table_text as tt
        codec = tt.Codec.from_tbl(str(FIX / 'minha.tbl'))
        p = json.loads((FIX / 'profile_textformat_test.json').read_text(encoding='utf-8'))
        _CTX.update(tt=tt, codec=codec, dec=codec.dec, enc=codec.enc, prof=p,
                    spec=F.FormatSpec.from_profile(p, dec=codec.dec))
    return _CTX


def load(name):
    return json.loads((FIX / name).read_text(encoding='utf-8'))


def bd(dsl):
    return O.dsl_bytes(dsl)


def run(o, t, **kw):
    """validate_report com bytes escritos em DSL (só um construtor de bytes)."""
    c = ctx()
    return F.validate_report(bd(o), bd(t), c['spec'], c['dec'], **kw)


def codes(items):
    return [i.code for i in items]


def e1(r):
    return [(i.data.hex().upper(), i.original_count, i.translated_count)
            for i in r.errors if i.code == C.V_E1]


def e2(r):
    return [i.offset for i in r.errors if i.code == C.V_E2]


def w1(r):
    return [i.offset for i in r.warnings if i.code == C.V_W1]


def w2(r):
    return [(i.cause, i.offset) for i in r.warnings if i.code == C.V_W2]


# ================================================================== fixtures de referência
class ReferenceFixturesTest(unittest.TestCase):
    def test_fixtures_de_referencia_nao_foram_alteradas_em_silencio(self):
        for name, want in FIXTURE_HASHES.items():
            with self.subTest(arquivo=name):
                got = hashlib.sha256((FIX / name).read_bytes()).hexdigest()
                self.assertEqual(got, want, f'{name} mudou: se foi de propósito, decida e atualize aqui')

    def test_25_casos_de_validacao(self):
        c = ctx()
        cases = load('validation_cases.json')['cases']
        self.assertEqual(len(cases), 25)
        for x in cases:
            with self.subTest(caso=x['id']):
                r = F.validate_report(bytes.fromhex(x['original_hex']), bytes.fromhex(x['translated_hex']),
                                      c['spec'], c['dec'])
                got_errors = {i.code for i in r.errors}
                want = {{'V-E1': C.V_E1, 'V-E2': C.V_E2}[e] for e in x['errors']}
                self.assertEqual(got_errors, want)
                self.assertEqual(bool(w1(r)), x['order_warning'])
                self.assertLessEqual(len(w1(r)), 1)
                self.assertEqual(len(e2(r)), 1 if 'V-E2' in x['errors'] else 0)

    def test_12_casos_w2_so_a_traducao(self):
        c = ctx()
        cases = load('validation_cases.json')['w2_cases']
        self.assertEqual(len(cases), 12)
        for x in cases:
            with self.subTest(caso=x['id']):
                r = F.validate_report(bytes.fromhex(x['original_hex']), bytes.fromhex(x['translated_hex']),
                                      c['spec'], c['dec'])
                self.assertEqual(bool(w2(r)), x['w2'])

    def test_as_fixtures_cobrem_cada_codigo_nos_dois_sentidos(self):
        doc = load('validation_cases.json')
        self.assertEqual({e for x in doc['cases'] for e in x['errors']}, {'V-E1', 'V-E2'})
        self.assertEqual({x['order_warning'] for x in doc['cases']}, {True, False})
        self.assertEqual({x['w2'] for x in doc['w2_cases']}, {True, False})


# ================================================================== V-E1
class VE1Test(unittest.TestCase):
    """Contagem por sequência de bytes de tokens protegidos (inclusive truncated)."""

    def test_comando_perdido_e_extra(self):
        self.assertEqual(e1(run("16 05 FF 00 'a'", "16 05 'a'")), [('FF00', 1, 0)])
        self.assertEqual(e1(run("16 05 'a'", "16 05 FF 00 'a'")), [('FF00', 0, 1)])

    def test_argumento_alterado_gera_dois_itens_em_ordem_de_bytes(self):
        r = run("16 05 FF 0C 1E 'a'", "16 05 FF 0C 28 'a'")
        self.assertEqual(e1(r), [('FF0C1E', 1, 0), ('FF0C28', 0, 1)])

    def test_contagens_diferentes(self):
        self.assertEqual(e1(run("16 05 FF 00 'a' FF 00 'b'", "16 05 FF 00 'ab'")), [('FF00', 2, 1)])
        self.assertEqual(e1(run("16 05 FF 00 'a'", "16 05 FF 00 'a' FF 00 'b' FF 00")), [('FF00', 1, 3)])

    def test_A1_token_truncado_perdido_e_erro(self):
        r = run("16 05 'Hi' FF 0C", "16 05 'Oi'")
        self.assertEqual(e1(r), [('FF0C', 1, 0)])
        self.assertEqual(w2(r), [], 'o truncado só existia no original: não é V-W2')

    def test_A1_truncado_preservado_nao_e_erro_mas_e_w2(self):
        r = run("16 05 'Hi' FF 0C", "16 05 'Oi' FF 0C")
        self.assertEqual(e1(r), [])
        self.assertEqual(w2(r), [('truncated', 4)])        # 16 05 | 'O'(2) 'i'(3) | FF(4) 0C(5)

    def test_A1_truncado_so_na_traducao(self):
        r = run("16 05 'Hi'", "16 05 'Hi' FF 0C")
        self.assertEqual(e1(r), [('FF0C', 0, 1)])
        self.assertEqual(w2(r), [('truncated', 4)])

    def test_truncado_completado_vira_dois_itens(self):
        r = run("16 05 'Hi' FF 0C", "16 05 'Hi' FF 0C 1E")
        self.assertEqual(e1(r), [('FF0C', 1, 0), ('FF0C1E', 0, 1)])

    def test_desconhecido_ff_solto_raw_e_glifo(self):
        self.assertEqual(e1(run("16 05 'a' FF 9A 'b'", "16 05 'a' 'b'")), [('FF9A', 1, 0)])
        self.assertEqual(e1(run("16 05 'a' FF", "16 05 'a'")), [('FF', 1, 0)])
        self.assertEqual(e1(run("16 05 'a' 97 'b'", "16 05 'a' 'b'")), [('97', 1, 0)])
        self.assertEqual(e1(run("16 05 FF 2B 1C 1D FF 20", "16 05 FF 2B FF 20")), [('1C1D', 1, 0)])
        self.assertEqual(e1(run("16 05 'a' B4 82 97", "16 05 'a'")), [('B48297', 1, 0)])   # raw é UMA corrida

    def test_glifo_dividido_por_texto_e_erro(self):
        r = run("16 05 FF 2B 1C 1D FF 20 'x'", "16 05 FF 2B 1C 'x' 1D FF 20 'x'")
        self.assertEqual(e1(r), [('1C', 0, 1), ('1C1D', 1, 0), ('1D', 0, 1)])

    def test_cabecalho_alterado_removido_e_extra(self):
        self.assertEqual(e1(run("16 05 FF 0B 01 'a'", "18 05 FF 0B 01 'a'")),
                         [('1605', 1, 0), ('1805', 0, 1)])
        self.assertEqual(e1(run("16 05 FF 0B 01 'a'", "FF 0B 01 'a'")), [('1605', 1, 0)])
        self.assertEqual(e1(run("FF 0B 01 'a'", "16 05 FF 0B 01 'a'")), [('1605', 0, 1)])

    def test_A3_chave_e_so_os_bytes_ponto_cego_documentado(self):
        # o cabeçalho 16 05 reaparece como RAW no meio do corpo: mesmos bytes => sem V-E1
        r = run("16 05 FF 0B 01 'Hi'", "'x' 16 05 FF 0B 01 'Hi'")
        self.assertEqual(e1(r), [])
        self.assertEqual(w1(r), [], 'mesma sequência de bytes protegidos')
        # ...e a condição posicional é tratada à parte, pelo V-W2
        self.assertEqual(w2(r), [('cabecalho_ausente', 0)])

    def test_ordem_dos_itens_e_por_bytes_e_nao_pela_ordem_de_aparicao(self):
        r = run("16 05 FF 35 'a' FF 00 'b' FF 0B 01 'c' FF 20", "16 05 'abc'")
        self.assertEqual([x[0] for x in e1(r)], ['FF00', 'FF0B01', 'FF20', 'FF35'])
        # prefixo curto (FF 0C truncado no fim) vem antes do mais longo (FF 0C 1E)
        r = run("16 05 FF 0C 1E 'a' FF 0C", "16 05 'a'")
        self.assertEqual([x[0] for x in e1(r)], ['FF0C', 'FF0C1E'])
        # bytes comparados sem sinal: 0x0B < 0x20 < 0xFF
        r = run("16 05 'a' FF 20 'b' FF 0B 01 'c' 97", "16 05 'abc'")
        self.assertEqual([x[0] for x in e1(r)], ['97', 'FF0B01', 'FF20'])

    def test_so_o_texto_muda_nao_gera_erro(self):
        r = run("16 05 FF 0B 01 'Hello' FF 00 'World'", "16 05 FF 0B 01 'Ola' FF 00 'Mundo cruel'")
        self.assertEqual((e1(r), e2(r), w1(r), w2(r)), ([], [], [], []))
        self.assertEqual(r.errors, [])

    def test_quantidades_vem_do_original_e_da_traducao_nessa_ordem(self):
        i = run("16 05 FF 00 'a' FF 00", "16 05 FF 00 'a'").errors[0]
        self.assertEqual((i.original_count, i.translated_count), (2, 1))
        self.assertEqual(i.data, b'\xff\x00')
        self.assertIsNone(i.offset)


# ================================================================== V-E2
class VE2Test(unittest.TestCase):
    def test_offset_da_primeira_ocorrencia(self):
        # 16 05 | 'a'(2) 'b'(3) | FF(4) 0A(5) 00(6) | 'c'(7)
        r = run("16 05 'a'", "16 05 'ab' FF 0A 00 'c'")
        self.assertEqual(e2(r), [4])
        self.assertEqual(e1(r), [('00', 0, 1), ('FF0A', 0, 1)])
        self.assertEqual(r.errors[-1].code, C.V_E2, 'o V-E2 vem depois de todos os V-E1')
        self.assertEqual(r.errors[-1].data, TERM)

    def test_um_unico_item_mesmo_com_varias_ocorrencias(self):
        # 16 05 | FF 0A 00 (2,3,4) | 'a'(5) | FF 0A 00 (6,7,8)
        r = run("16 05 'a'", "16 05 FF 0A 00 'a' FF 0A 00")
        self.assertEqual(e2(r), [2])
        self.assertEqual(e1(r), [('00', 0, 2), ('FF0A', 0, 2)])

    def test_terminador_ausente_nao_gera_v_e2(self):
        self.assertEqual(e2(run("16 05 'a'", "16 05 'a' FF 0A 'x'")), [])
        self.assertEqual(e2(run("16 05 'a'", "16 05 FF 0A")), [])
        self.assertEqual(e2(run("16 05 'a'", "16 05 FF 00 0A 00")), [])

    def test_so_o_corpo_traduzido_conta(self):
        r = run("16 05 'a' FF 0A 00", "16 05 'a'")           # o terminador só existe no ORIGINAL
        self.assertEqual(e2(r), [])
        self.assertEqual(e1(r), [('00', 1, 0), ('FF0A', 1, 0)])

    def test_corpos_identicos_com_terminador_geram_v_e2_e_so_ele(self):
        r = run("16 05 'a' FF 0A 00", "16 05 'a' FF 0A 00")
        self.assertEqual((e1(r), e2(r), w1(r)), ([], [3], []))
        self.assertEqual([c for c, _ in w2(r)], ['unknown'], 'a tradução contém um token unknown')

    def test_v_e2_nao_suprime_o_v_w1(self):
        # orig:  16 05 | FF 0A 00 | FF 00 'a' FF 20      trad: 16 05 | FF 20 'a' FF 00 | FF 0A 00
        r = run("16 05 FF 0A 00 FF 00 'a' FF 20", "16 05 FF 20 'a' FF 00 FF 0A 00")
        self.assertEqual(e1(r), [], 'mesmos tokens protegidos')
        self.assertEqual(e2(r), [7])
        self.assertEqual(w1(r), [2])

    def test_terminador_pode_ser_sobreposto_por_argumento(self):
        r = run("16 05 FF 0B 01 'a'", "16 05 FF 0B 01 'a'", terminator=b'\xff\x0b\x01')
        self.assertEqual(e2(r), [2])
        self.assertEqual(e2(run("16 05 'a' 00", "16 05 'a' 00", terminator=b'\x00')), [3])
        self.assertEqual(e2(run("16 05 'a'", "16 05 'a' FF 0A 00", terminator=b'\xde\xad')), [])


# ================================================================== V-W1
class VW1Test(unittest.TestCase):
    def test_permutacao_pura_gera_so_o_v_w1(self):
        r = run("16 05 FF 00 'a' FF 20", "16 05 FF 20 'a' FF 00")
        self.assertEqual((e1(r), e2(r), w2(r)), ([], [], []))
        self.assertEqual(w1(r), [2], 'offset do 1º token da tradução que difere (FF 20 em 2)')

    def test_no_maximo_um_aviso_mesmo_com_varias_trocas(self):
        o = "16 05 FF 00 'a' FF 20 'b' FF 35 'c' FF 2B 'd'"
        t = "16 05 FF 2B 'a' FF 35 'b' FF 20 'c' FF 00 'd'"
        r = run(o, t)
        self.assertEqual(len(w1(r)), 1)
        self.assertEqual(codes(r.warnings), [C.V_W1])
        self.assertEqual(w1(r), [2])

    def test_offset_aponta_para_a_traducao_e_nao_para_o_original(self):
        # só o 2º protegido muda de lugar; o 1º (FF 00) fica igual
        o = "16 05 FF 00 'a' FF 20 'bbbb' FF 35"
        t = "16 05 FF 00 'a' FF 35 'bbbb' FF 20"
        self.assertEqual(w1(run(o, t)), [5])          # 16 05 | FF 00(2,3) 'a'(4) | FF 35 em 5

    def test_offset_considera_o_texto_traduzido_antes_do_token(self):
        # original:  16 05 | 'a'(2) | FF 00 em 3 ...      tradução: 16 05 | 'aaaa'(2..5) | FF 20 em 6 ...
        r = run("16 05 'a' FF 00 'b' FF 20", "16 05 'aaaa' FF 20 'b' FF 00")
        self.assertEqual((e1(r), w1(r)), ([], [6]), 'offset na TRADUÇÃO (6), não no original (3)')
        r = run("16 05 'aaaaaa' FF 00 'b' FF 20", "16 05 'a' FF 20 'b' FF 00")
        self.assertEqual(w1(r), [3])

    def test_posicao_livre_nao_e_ordem(self):
        r = run("16 05 'Hi' FF 00 'There'", "16 05 'Hi There' FF 00")
        self.assertEqual((e1(r), w1(r)), ([], []))
        r = run("16 05 FF 00 'abc' FF 20", "16 05 'abc' FF 00 FF 20")
        self.assertEqual((e1(r), w1(r)), ([], []))

    def test_raw_e_glifos_tambem_contam_na_ordem(self):
        r = run("16 05 'a' 1C 1D 'b' 97 'c'", "16 05 'a' 97 'b' 1C 1D 'c'")
        self.assertEqual((e1(r), w1(r)), ([], [3]))

    def test_A2_suprimido_quando_ha_v_e1(self):
        # perde FF 00 E reordena FF 0C 1E / FF 20: só o erro aparece
        r = run("16 05 FF 00 'a' FF 0C 1E 'b' FF 20", "16 05 FF 20 'a' FF 0C 1E 'b'")
        self.assertEqual(e1(r), [('FF00', 1, 0)])
        self.assertEqual(w1(r), [])
        # a mesma reordenação, SEM perda, gera o aviso
        r = run("16 05 FF 00 'a' FF 0C 1E 'b' FF 20", "16 05 FF 20 'a' FF 0C 1E 'b' FF 00")
        self.assertEqual((e1(r), len(w1(r))), ([], 1))

    def test_nunca_para_entradas_identicas_nem_para_so_texto(self):
        for o, t in (("16 05 FF 00 'a' FF 20", "16 05 FF 00 'a' FF 20"),
                     ("16 05 FF 00 'a' FF 20", "16 05 FF 00 'zzz' FF 20"), ("16 05", "16 05")):
            self.assertEqual(w1(run(o, t)), [])

    def test_mudar_o_cabecalho_e_erro_nao_aviso_de_ordem(self):
        r = run("16 05 FF 00", "18 05 FF 00")
        self.assertEqual((len(e1(r)), w1(r)), (2, []))


# ================================================================== V-W2
class VW2Test(unittest.TestCase):
    def test_uma_ocorrencia_por_causa_com_offsets(self):
        # 16 05(0,1) | FF 9A(2,3) | 'a'(4) | FF 0E(5,6) 07(7) | 'b'(8) | FF 9B(9,10) | 'c'(11)
        # | FF 0B 02(12,13,14) | 'd'(15)       (FF 0E 07: estrutura P; FF 0B 02: estrutura C)
        t = "16 05 FF 9A 'a' FF 0E 07 'b' FF 9B 'c' FF 0B 02 'd'"
        r = run("16 05 'x'", t)
        self.assertEqual(w2(r), [('unknown', 2), ('arg_nao_observado', 5),
                                 ('unknown', 9), ('arg_nao_observado', 12)])

    def test_ff_solto_no_fim_e_ff_ff(self):
        self.assertEqual(w2(run("16 05 'a'", "16 05 'a' FF")), [('lone_ff', 3)])
        self.assertEqual(w2(run("16 05 'a'", "16 05 FF FF")), [('lone_ff', 2), ('lone_ff', 3)])

    def test_truncado_conta_uma_vez(self):
        r = run("16 05 'a'", "16 05 'a' FF 0C")
        self.assertEqual(w2(r), [('truncated', 3)])
        self.assertEqual(len([i for i in r.warnings if i.code == C.V_W2]), 1)

    def test_cabecalho_ausente_e_global_uma_vez_no_offset_zero(self):
        # FF 0B 01(0,1,2) | 'a'(3) | FF 9A(4,5)
        self.assertEqual(w2(run("16 05 'a'", "FF 0B 01 'a' FF 9A")),
                         [('cabecalho_ausente', 0), ('unknown', 4)])
        self.assertEqual(w2(run("16 05 'a'", "'abc' FF 9A FF 9B")),
                         [('cabecalho_ausente', 0), ('unknown', 3), ('unknown', 5)])

    def test_desempate_no_offset_zero_segue_a_ordem_de_causas_da_spec(self):
        self.assertEqual(w2(run("16 05 'a'", "FF 9A 'a'")), [('unknown', 0), ('cabecalho_ausente', 0)])
        self.assertEqual(F.W2_CAUSES, ('unknown', 'lone_ff', 'truncated', 'arg_nao_observado',
                                       'cabecalho_ausente'))

    def test_Q3_traducao_vazia(self):
        r = run("16 05 FF 0B 01 'Hi'", "")
        self.assertEqual(w2(r), [('cabecalho_ausente', 0)])
        self.assertEqual(e1(r), [('1605', 1, 0), ('FF0B01', 1, 0)])

    def test_so_a_traducao_e_avaliada(self):
        # original cheio de condições; tradução limpa => nenhum V-W2
        r = run("FF 9A 'a' FF 0E 07 FF", "16 05 'a'")
        self.assertEqual(w2(r), [])
        # original sem cabeçalho (16 05 extra na tradução) + tokens perdidos
        self.assertEqual([x[0] for x in e1(r)], ['07', '1605', 'FF', 'FF0E', 'FF9A'])

    def test_tabela_11_2_e1_x_w2(self):
        # unknown mantido: sem V-E1, com V-W2
        r = run("16 05 'a' FF 9A", "16 05 'b' FF 9A")
        self.assertEqual((e1(r), [c for c, _ in w2(r)]), ([], ['unknown']))
        # unknown perdido: com V-E1, sem V-W2
        r = run("16 05 'a' FF 9A", "16 05 'b'")
        self.assertEqual((e1(r), w2(r)), ([('FF9A', 1, 0)], []))
        # unknown só na tradução: os dois
        r = run("16 05 'a'", "16 05 'a' FF 9A")
        self.assertEqual((e1(r), [c for c, _ in w2(r)]), ([('FF9A', 0, 1)], ['unknown']))
        # original sem cabeçalho / tradução com: V-E1, sem V-W2
        r = run("FF 0B 01 'a'", "16 05 FF 0B 01 'a'")
        self.assertEqual((e1(r), w2(r)), ([('1605', 0, 1)], []))
        # original com cabeçalho / tradução sem: V-E1 e V-W2
        r = run("16 05 FF 0B 01 'a'", "FF 0B 01 'a'")
        self.assertEqual((e1(r), w2(r)), ([('1605', 1, 0)], [('cabecalho_ausente', 0)]))

    def test_traducao_limpa_nao_tem_v_w2(self):
        self.assertEqual(w2(run("16 05 FF 0B 01 'a' FF 0C 1E", "16 05 FF 0B 01 'bb' FF 0C 1E")), [])

    def test_estrutura_c_e_p_ambas_geram_arg_nao_observado_no_offset_do_comando(self):
        self.assertEqual(w2(run("16 05", "16 05 FF 0B 02")), [('arg_nao_observado', 2)])        # C (Q2)
        self.assertEqual(w2(run("16 05", "16 05 FF 0E 07")), [('arg_nao_observado', 2)])        # P (Q4)
        # Q4: o byte seguinte volta ao fluxo normal: 'A' continua texto, não vira protegido
        r = run("16 05 FF 10 'Ax'", "16 05 FF 10 'Ax'")
        self.assertEqual((e1(r), [c for c, _ in w2(r)]), ([], ['arg_nao_observado']))


# ================================================================== interface (A5)
class InterfaceTest(unittest.TestCase):
    def test_validate_devolve_errors_warnings_como_listas_de_texto(self):
        c = ctx()
        o, t = bd("16 05 FF 00 'a'"), bd("16 05 'a' FF 0A 00")
        errors, warnings = F.validate(o, t, c['spec'], c['dec'])
        self.assertIsInstance(errors, list)
        self.assertIsInstance(warnings, list)
        self.assertTrue(all(isinstance(x, str) for x in errors + warnings))
        self.assertEqual(len(errors), 4)
        self.assertEqual([re.match(r'\[(V-[EW]\d)\]', x).group(1) for x in errors],
                         ['V-E1', 'V-E1', 'V-E1', 'V-E2'])
        self.assertEqual([re.match(r'\[(V-[EW]\d)\]', x).group(1) for x in warnings], ['V-W2'])
        self.assertEqual((errors, warnings), F.validate_report(o, t, c['spec'], c['dec']).as_tuple())

    def test_ordem_fixa_erros_e1_depois_e2_avisos_w1_depois_w2(self):
        c = ctx()
        # erros: E1 antes do E2
        r = run("16 05 'a'", "16 05 FF 0A 00")
        self.assertEqual(codes(r.errors), [C.V_E1, C.V_E1, C.V_E2])
        # avisos: V-W1 antes dos V-W2 (troca de ordem + unknown preservado na tradução)
        r = run("16 05 FF 9A 'a' FF 00", "16 05 FF 00 'a' FF 9A")
        self.assertEqual(codes(r.warnings), [C.V_W1, C.V_W2])
        self.assertEqual(w1(r), [2])
        self.assertEqual(w2(r), [('unknown', 5)])

    def test_validation_issue_e_tipos(self):
        r = run("16 05 FF 00", "16 05")
        i = r.errors[0]
        self.assertIsInstance(i, F.ValidationIssue)
        self.assertIsInstance(i, F.Issue)
        self.assertIsInstance(r, F.Report)
        self.assertFalse(r.ok)
        self.assertTrue(run("16 05", "16 05").ok)

    def test_visao_str_e_convertida_em_bytes_com_enc(self):
        c = ctx()
        o_view = '{16}{05}{FF_0B_01}Hi{FF_00}x'
        t_view = '{16}{05}{FF_0B_01}Oi{FF_20}x'
        r = F.validate_report(o_view, t_view, c['spec'], c['dec'], enc=c['enc'])
        self.assertEqual(e1(r), [('FF00', 1, 0), ('FF20', 0, 1)])
        r2 = F.validate_report(bd("16 05 FF 0B 01 'Hi' FF 00 'x'"), bd("16 05 FF 0B 01 'Oi' FF 20 'x'"),
                               c['spec'], c['dec'])
        self.assertEqual(r.as_tuple(), r2.as_tuple())
        # misturar str e bytes
        r3 = F.validate_report(o_view, bd("16 05 FF 0B 01 'Oi' FF 20 'x'"), c['spec'], c['dec'], enc=c['enc'])
        self.assertEqual(r3.as_tuple(), r2.as_tuple())

    def test_str_sem_enc_e_recusada_com_excecao_documentada(self):
        c = ctx()
        for args in (('{16}{05}', bd("16 05")), (bd("16 05"), '{16}{05}')):
            with self.subTest(args=args):
                with self.assertRaises(F.ValidationError) as cm:
                    F.validate_report(*args, c['spec'], c['dec'])
                self.assertEqual(cm.exception.code, C.VALIDACAO_ENC_AUSENTE)
                with self.assertRaises(F.ValidationError):
                    F.validate(*args, c['spec'], c['dec'])

    def test_visao_com_sintaxe_invalida_levanta_view_syntax_error(self):
        c = ctx()
        with self.assertRaises(F.ViewSyntaxError):
            F.validate_report('{16}{05}{FF_ZZ}', '{16}{05}', c['spec'], c['dec'], enc=c['enc'])

    def test_o_tipo_do_token_nunca_sai_da_grafia_da_tag(self):
        """`{FF_0C}{1E}`, `{FF}{0C}{1E}` e `{FF_0C_1E}` são os MESMOS bytes: mesma classificação."""
        c = ctx()
        base = '{16}{05}{FF_0C_1E}a'
        for spelled in ('{16}{05}{FF_0C_1E}a', '{16}{05}{FF_0C}{1E}a', '{16}{05}{FF}{0C}{1E}a',
                        '{16}{05}{ff_0c_1e}a'):
            with self.subTest(grafia=spelled):
                r = F.validate_report(base, spelled, c['spec'], c['dec'], enc=c['enc'])
                self.assertEqual((r.errors, r.warnings), ([], []))
        # e um desconhecido continua desconhecido qualquer que seja a grafia
        for spelled in ('{FF_9A}', '{FF}{9A}'):
            r = F.validate_report('{16}{05}a', '{16}{05}a' + spelled, c['spec'], c['dec'], enc=c['enc'])
            self.assertEqual(e1(r), [('FF9A', 0, 1)])
            self.assertEqual(w2(r), [('unknown', 3)])

    def test_bytearray_e_memoryview_sao_aceitos_e_tipos_invalidos_nao(self):
        c = ctx()
        o = bd("16 05 FF 00")
        for variant in (bytearray(o), memoryview(o)):
            self.assertEqual(F.validate_report(variant, o, c['spec'], c['dec']).errors, [])
        for bad in (5, None, ['a'], 1.5):
            with self.assertRaises(TypeError):
                F.validate_report(bad, o, c['spec'], c['dec'])
            with self.assertRaises(TypeError):
                F.validate_report(o, bad, c['spec'], c['dec'])
        with self.assertRaises(TypeError):
            F.validate_report(o, o, c['spec'], c['dec'], terminator='texto')

    def test_sem_terminador_a_validacao_e_recusada(self):
        c = ctx()
        o = bd("16 05 'a'")
        dis = F.FormatSpec.disabled()                         # sem text_format e sem terminator
        self.assertIsNone(dis.terminator)
        for fn in (F.validate_report, F.validate):
            with self.subTest(fn=fn.__name__):
                with self.assertRaises(F.ValidationError) as cm:
                    fn(o, o, dis, c['dec'])
                self.assertEqual(cm.exception.code, C.VALIDACAO_TERMINADOR_AUSENTE)
        with self.assertRaises(F.ValidationError):
            F.validate_report(o, o, dis, c['dec'], terminator=b'')
        # com terminador (argumento ou herdado do perfil) a validação roda
        self.assertEqual(F.validate_report(o, o, dis, c['dec'], terminator=TERM).errors, [])
        self.assertEqual(F.validate_report(o, o, F.FormatSpec.disabled(terminator=TERM), c['dec']).errors, [])
        # o argumento sobrepõe o terminador do perfil
        r = F.validate_report(o, bd("16 05 'a' FF 0A 00"), c['spec'], c['dec'], terminator=b'\xee')
        self.assertEqual(e2(r), [])

    def test_e_pura_determinista_e_nao_modifica_as_entradas(self):
        c = ctx()
        o = bytearray(bd("16 05 FF 00 'a' FF 20 FF 9A"))
        t = bytearray(bd("16 05 FF 20 'b' FF 00 FF 9A FF 0A 00"))
        o0, t0 = bytes(o), bytes(t)
        spec0 = copy.deepcopy(c['spec'].parser_view())
        a = F.validate_report(o, t, c['spec'], c['dec'])
        b = F.validate_report(o, t, c['spec'], c['dec'])
        self.assertEqual(a, b)
        self.assertEqual((bytes(o), bytes(t)), (o0, t0))
        self.assertEqual(c['spec'].parser_view(), spec0)

    def test_preservation_exact_ou_layout_nao_muda_o_resultado(self):
        c = ctx()
        pairs = [("16 05 FF 00 'a' FF 11 00 'b'", "16 05 FF 11 00 'a' FF 00 'b'"),
                 ("16 05 FF 00 'a' FF 11 00", "16 05 'a' FF 11 00"),
                 ("16 05 FF 20 'a'", "16 05 FF 20 FF 0A 00")]
        for pres in ('exact', 'layout'):
            p = copy.deepcopy(c['prof'])
            for cm in p['text_format']['commands']:
                cm['preservation'] = pres
            p['text_format']['message_header']['preservation'] = pres
            spec = F.FormatSpec.from_profile(p, dec=c['dec'])
            for o, t in pairs:
                with self.subTest(preservation=pres, o=o):
                    self.assertEqual(F.validate_report(bd(o), bd(t), spec, c['dec']).as_tuple(),
                                     F.validate_report(bd(o), bd(t), c['spec'], c['dec']).as_tuple())


# ================================================================== propriedades por construção
PROT = {                              # peças protegidas conhecidas (bytes); nenhuma gera V-W2 sozinha
    'nl': b'\xff\x00', 'pausa': b'\xff\x0c\x1e', 'reset': b'\xff\x20', 'f35': b'\xff\x35',
    'box': b'\xff\x0b\x01', 'pag': b'\xff\x11\x00', 'hl': b'\xff\x2b',
    'glifo': b'\x1c\x1d', 'r97': b'\x97', 'icones': b'\x01\x03\x04\x02',
}
SEPS = [b'a', b'bc', b'Hi', b'xyz', b'Ok', b'q', b'mn']
HEADER = b'\x16\x05'


def compose(order, seps=SEPS):
    """cabeçalho + (sep + peça)*: o texto separa TODAS as peças (corridas raw não se fundem)."""
    out = HEADER
    for i, name in enumerate(order):
        out += seps[i % len(seps)] + PROT[name]
    return out + b'.'


class PropertyTest(unittest.TestCase):
    def test_entradas_identicas_sem_v_e1_v_e2_v_w1(self):
        c = ctx()
        for x in load('messages_real.json')['cases'] + load('messages_synthetic.json')['cases']:
            data = bytes.fromhex(x['hex'])
            with self.subTest(caso=x['id']):
                r = F.validate_report(data, data, c['spec'], c['dec'])
                self.assertEqual(e1(r), [])
                self.assertEqual(len(e2(r)), 1 if TERM in data else 0)   # só se o corpo tem o terminador
                self.assertEqual(w1(r), [])

    def test_identicas_fuzz_so_o_v_w2_pode_aparecer_e_v_e2_so_se_o_corpo_tem_terminador(self):
        c = ctx()
        rng = random.Random(701)
        n_term = 0
        for _ in range(3000):
            data = gen_message(rng, c['spec'], c['dec'])
            r = F.validate_report(data, data, c['spec'], c['dec'])
            self.assertEqual([i for i in r.errors if i.code == C.V_E1], [], data.hex())
            self.assertEqual(w1(r), [], data.hex())
            self.assertEqual(len(e2(r)), 1 if TERM in data else 0, data.hex())
            n_term += TERM in data
        self.assertGreater(n_term, 50, 'o fuzz deve exercitar o terminador no corpo')

    def test_identicas_de_pecas_limpas_nao_geram_nada(self):
        c = ctx()
        for k in (0, 1, 3, 6):
            for combo in itertools.islice(itertools.permutations(PROT, k), 60):
                m = compose(combo)
                r = F.validate_report(m, m, c['spec'], c['dec'])
                self.assertEqual((r.errors, r.warnings), ([], []), combo)

    def test_permutacao_pura_exaustiva_so_v_w1(self):
        """Todas as 24 permutações de 4 peças distintas (e as de uma lista com repetição)."""
        c = ctx()
        for names in (['nl', 'pausa', 'reset', 'glifo'], ['pag', 'r97', 'f35', 'hl'],
                      ['nl', 'nl', 'reset'], ['glifo', 'r97', 'glifo', 'nl']):
            base = compose(names)
            for perm in set(itertools.permutations(names)):
                t = compose(perm)
                r = F.validate_report(base, t, c['spec'], c['dec'])
                with self.subTest(base=names, perm=perm):
                    self.assertEqual((r.errors, w2(r)), ([], []))
                    self.assertEqual(len(w1(r)), 0 if list(perm) == names else 1)
                    self.assertLessEqual(len([i for i in r.warnings if i.code == C.V_W1]), 1)

    def test_permutacao_mais_troca_de_texto_continua_so_v_w1(self):
        c = ctx()
        names = ['nl', 'pausa', 'reset', 'f35']
        o = compose(names)
        t = compose(list(reversed(names)), seps=[b'ZZZ', b'k', b'um texto bem maior', b'w'])
        r = F.validate_report(o, t, c['spec'], c['dec'])
        self.assertEqual((r.errors, w2(r)), ([], []))
        self.assertEqual(len(w1(r)), 1)

    def test_remover_uma_peca_gera_exatamente_um_v_e1_com_a_contagem_da_composicao(self):
        c = ctx()
        names = ['nl', 'pausa', 'nl', 'reset', 'glifo', 'nl']
        o = compose(names)
        for i, gone in enumerate(names):
            t = compose(names[:i] + names[i + 1:])
            n = names.count(gone)
            with self.subTest(removida=f'{i}:{gone}'):
                r = F.validate_report(o, t, c['spec'], c['dec'])
                self.assertEqual(e1(r), [(PROT[gone].hex().upper(), n, n - 1)])
                self.assertEqual((e2(r), w1(r), w2(r)), ([], [], []), 'A2: sem V-W1 com V-E1')

    def test_inserir_uma_peca_gera_exatamente_um_v_e1(self):
        c = ctx()
        names = ['nl', 'reset', 'glifo']
        o = compose(names)
        for extra in PROT:
            t = compose(names + [extra])
            n = names.count(extra)
            with self.subTest(extra=extra):
                r = F.validate_report(o, t, c['spec'], c['dec'])
                self.assertEqual(e1(r), [(PROT[extra].hex().upper(), n, n + 1)])
                self.assertEqual((e2(r), w1(r), w2(r)), ([], [], []))

    def test_trocar_so_o_texto_nao_gera_nada(self):
        c = ctx()
        names = ['box', 'f35', 'nl', 'pausa', 'glifo', 'pag']
        o = compose(names)
        for seps in ([b'x'], [b'um texto muito mais longo que o original'], [b'?', b'!', b'.']):
            r = F.validate_report(o, compose(names, seps=seps), c['spec'], c['dec'])
            self.assertEqual((r.errors, r.warnings), ([], []))

    def test_remover_o_cabecalho_gera_v_e1_e_v_w2(self):
        c = ctx()
        names = ['box', 'nl']
        o = compose(names)
        r = F.validate_report(o, o[2:], c['spec'], c['dec'])
        self.assertEqual(e1(r), [('1605', 1, 0)])
        self.assertEqual(w2(r), [('cabecalho_ausente', 0)])

    def test_mutacoes_deterministicas_nas_36_mensagens_reais(self):
        """Remove, um a um, cada token protegido (exceto o cabeçalho) das mensagens reais.
        A expectativa vem dos tokens guardados nas fixtures, não do validador."""
        c = ctx()
        total = 0
        for x in load('messages_real.json')['cases']:
            data = bytes.fromhex(x['hex'])
            toks = O.compact_to_tokens(x['tokens'])
            offs, pos = [], 0
            for t in toks:
                offs.append(pos)
                pos += len(t.data)
            counts = {}
            for t in toks:
                if t.kind != 'text':
                    counts[t.data] = counts.get(t.data, 0) + 1
            for i, t in enumerate(toks):
                if t.kind in ('text', 'header'):
                    continue
                prev_raw = i > 0 and toks[i - 1].kind == 'raw'
                next_raw = i + 1 < len(toks) and toks[i + 1].kind == 'raw'
                if prev_raw and next_raw:
                    continue                                   # a remoção fundiria duas corridas raw
                mutated = data[:offs[i]] + data[offs[i] + len(t.data):]
                with self.subTest(caso=x['id'], token=i):
                    r = F.validate_report(data, mutated, c['spec'], c['dec'])
                    n = counts[t.data]
                    self.assertEqual(e1(r), [(t.data.hex().upper(), n, n - 1)])
                    self.assertEqual((e2(r), w1(r), w2(r)), ([], [], []))
                total += 1
        self.assertGreater(total, 150)


# ================================================================== ROM real (opcional)
class RomValidatorTest(unittest.TestCase):
    """Depende da ROM real: ignorado se ela não estiver disponível."""

    def test_11935_mensagens_reais_identidade_e_texto_embaralhado(self):
        rom_path = find_rom()
        real_prof = find_file('mario_luigi_ss.json')
        if rom_path is None or real_prof is None:
            self.skipTest('ROM ou perfil real ausente (defina GBA_TEST_ROM)')
        c = ctx()
        tt = c['tt']
        rom = tt.read_rom(str(rom_path))
        if f'{zlib.crc32(rom) & 0xFFFFFFFF:08X}' != load('census_expected.json')['_meta']['rom_crc32']:
            self.skipTest('ROM diferente da usada nas fixtures')
        profile = tt.load_profile(str(real_prof))
        table = tt.Table(rom, profile)
        entries, problems = tt.extract_entries(rom, profile, c['codec'], table, slots=['all'])
        self.assertEqual(len(problems), 0)
        n = removed = 0
        for e in entries:
            data = bytes.fromhex(e['original_hex'])
            for _ in e['records']:
                n += 1
                r = F.validate_report(data, data, c['spec'], c['dec'])
                self.assertEqual((r.errors, r.warnings), ([], []), e['id'])
                # texto embaralhado: cada corrida de texto vira 'Z'*len
                toks = F.tokenize(data, c['spec'], c['dec']).tokens
                scrambled = b''.join(b'Z' * len(t.data) if t.kind is F.TokenKind.TEXT else t.data for t in toks)
                r = F.validate_report(data, scrambled, c['spec'], c['dec'])
                self.assertEqual((r.errors, r.warnings), ([], []), e['id'])
                # remove o último comando de 2+ bytes (se não fundir raws): um V-E1 exato
                idx = [i for i, t in enumerate(toks) if t.kind is F.TokenKind.COMMAND]
                if idx:
                    i = idx[-1]
                    if not (i > 0 and i + 1 < len(toks) and toks[i - 1].kind is F.TokenKind.RAW
                            and toks[i + 1].kind is F.TokenKind.RAW):
                        cnt = sum(1 for t in toks if t.kind is not F.TokenKind.TEXT and t.data == toks[i].data)
                        mut = data[:toks[i].offset] + data[toks[i].offset + len(toks[i].data):]
                        r = F.validate_report(data, mut, c['spec'], c['dec'])
                        self.assertEqual(e1(r), [(toks[i].data.hex().upper(), cnt, cnt - 1)], e['id'])
                        self.assertEqual((e2(r), w1(r), w2(r)), ([], [], []), e['id'])
                        removed += 1
        self.assertEqual(n, 11935)
        self.assertGreater(removed, 11000)


# ================================================================== documentação e escopo
class SpecAndScopeTest(unittest.TestCase):
    def test_spec_registra_as_definicoes_aprovadas(self):
        spec_path = ROOT / 'docs' / 'TEXT_FORMAT_SPEC.md'
        if not spec_path.is_file():
            self.skipTest('docs/TEXT_FORMAT_SPEC.md ausente neste checkout')
        text = spec_path.read_text(encoding='utf-8')
        a = text.index('## 11. Validação')
        sec = text[a:text.index('## 12.')]
        for needle in ('inclusive `truncated`', 'Só é avaliado quando não existe V-E1',
                       'não distingue tipos diferentes de token com os mesmos bytes',
                       '`validacao_terminador_ausente`', '`validacao_enc_ausente`',
                       'offsets de bytes iniciados em zero', 'Só a tradução é avaliada',
                       'validate_entry', 'ordem lexicográfica'):
            self.assertIn(needle, sec, needle)
        self.assertRegex(text, r'\| Versão da especificação \| 1\.(?:[3-9]|\d\d)')   # 1.3 ou posterior

    def test_nao_integra_nem_antecipa_o_que_ficou_para_depois(self):
        src = (ROOT / 'gba_text_format.py').read_text(encoding='utf-8')
        marker = '# CLI SOMENTE LEITURA (etapa 8)'
        self.assertEqual(src.count(marker), 1)
        library = src.split(marker)[0]                         # a API; a CLI lê entradas por contrato
        # a API não lê chaves de entradas JSON (procura os LITERAIS das chaves; o nome de um código
        # como 'entrada_original_hex_invalido' não conta)
        self.assertIsNone(re.search(r'''['"](original_hex|translation_parts|translation)['"]''', library))
        self.assertNotIn('original_named', src)
        self.assertIsNone(re.search(r'\.write\w*\(|\bopen\(|json\.dump\(', src))
        for name in ('gba_table_text', 'gba_relocator', 'gba_translator', 'gba_inserter', 'gba_rom',
                     'gba_extractor', 'gba_utils', 'gba_detector', 'gba_lang_filter', 'gba_block_repointer'):
            p = find_file(name + '.py')
            self.assertIsNotNone(p)
            text = p.read_text(encoding='utf-8', errors='replace')
            for token in ('gba_text_format', 'validate_report', 'ValidationIssue'):
                self.assertNotIn(token, text, f'{name} referencia {token}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
