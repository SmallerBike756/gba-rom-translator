#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Etapa 5 — tokenizador conservador (gba_text_format.tokenize / tokenize_parts).

  * uma regra da SPEC por teste (T1–T13) e as decisões Q2–Q4;
  * exaustão: todos os pares de bytes e todos os `FF X Y`;
  * teste DIFERENCIAL contra o oráculo independente (fuzz com semente fixa,
    6 variantes de perfil) e contra as fixtures reais/sintéticas;
  * independência da partição do Codec (D1) e comparação com as 11.935
    mensagens reais (opcional: exige a ROM).

O tokenizador NÃO está integrado a nenhum outro módulo.
"""
import copy
import json
import random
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

C = F.Codes
FF = 0xFF
_CTX = {}


def ctx():
    if not _CTX:
        import gba_table_text as tt
        codec = tt.Codec.from_tbl(str(FIX / 'minha.tbl'))
        p = json.loads((FIX / 'profile_textformat_test.json').read_text(encoding='utf-8'))
        _CTX.update(tt=tt, codec=codec, dec=codec.dec, prof=p,
                    spec=F.FormatSpec.from_profile(p, dec=codec.dec))
    return _CTX


def load(name):
    return json.loads((FIX / name).read_text(encoding='utf-8'))


def spec_from(p):
    c = ctx()
    return F.FormatSpec.from_profile(p, dec=c['dec']), O.spec_from_profile(p)


def tk(dsl, spec=None):
    """Tokeniza uma mensagem escrita no DSL das fixtures com o tokenizador REAL."""
    c = ctx()
    return F.tokenize(O.dsl_bytes(dsl), spec or c['spec'], c['dec'])


def show(res):
    return ' '.join(f'{O.CODE_OF[t.kind.value]}:{t.hex}' for t in res.tokens)


def exp(dsl):
    return O.tokens_to_compact(O.dsl_tokens(dsl))


def pairs(res):
    return [(t.kind.value, t.data) for t in res.tokens]


def oracle_pairs(data, ospec, dec):
    toks, warns = O.tokenize(data, ospec, dec)
    return [(t.kind, t.data) for t in toks], warns


# ------------------------------------------------------------------ regras T1–T13
class RulesTest(unittest.TestCase):
    def test_T1_cobertura_total_e_offsets_contiguos(self):
        c = ctx()
        for dsl in ("16 05 FF 0B 01 'Hi' FF 00 'x' 1C 1D FF 0C FF", "FF", "", "'abc'", "FF FF FF 9A 01"):
            with self.subTest(dsl=dsl):
                data = O.dsl_bytes(dsl)
                r = F.tokenize(data, c['spec'], c['dec'])
                self.assertEqual(r.data, data)
                pos = 0
                for t in r.tokens:
                    self.assertEqual(t.offset, pos)
                    pos += len(t.data)
                self.assertEqual(pos, len(data))

    def test_T2_nunca_falha_exaustivo_pares_e_FF_X_Y(self):
        c = ctx()
        spec, dec = c['spec'], c['dec']
        n = 0
        for a in range(256):
            for b in range(256):
                for data in (bytes((a, b)), bytes((FF, a, b))):
                    r = F.tokenize(data, spec, dec)
                    self.assertEqual(r.data, data)
                    n += 1
        self.assertEqual(n, 2 * 65536)

    def test_T3_texto_e_raw_sao_corridas_maximais(self):
        self.assertEqual(show(tk("16 05 'Hello' 01 02 'x' 97")), exp("H:1605 T:'Hello' R:0102 T:'x' R:97"))
        # FF nunca entra em corrida de texto nem de raw
        self.assertEqual(show(tk("16 05 'ab' FF 00 'cd'")), exp("H:1605 T:'ab' C:FF00 T:'cd'"))
        self.assertEqual(show(tk("16 05 01 FF 00 02")), exp("H:1605 R:01 C:FF00 R:02"))

    def test_T4_ff_no_fim(self):
        self.assertEqual(show(tk("16 05 'Hi' FF")), exp("H:1605 T:'Hi' L:FF"))
        self.assertEqual(show(tk("FF")), exp("L:FF"))

    def test_T5_ff_seguido_de_ff(self):
        self.assertEqual(show(tk("16 05 FF FF")), exp("H:1605 L:FF L:FF"))
        self.assertEqual(show(tk("16 05 FF FF 0C 05")), exp("H:1605 L:FF C:FF0C05"), 'o 2º FF é reavaliado')
        self.assertEqual(show(tk("16 05 FF FF FF 35")), exp("H:1605 L:FF L:FF C:FF35"))

    def test_T6_opcode_desconhecido_consome_2_bytes_e_nenhum_argumento(self):
        self.assertEqual(show(tk("16 05 FF 9A 01 02")), exp("H:1605 U:FF9A R:0102"))
        self.assertEqual(show(tk("16 05 FF 9A FF 35")), exp("H:1605 U:FF9A C:FF35"))
        self.assertEqual(show(tk("16 05 FF 9A 'xy'")), exp("H:1605 U:FF9A T:'xy'"))
        self.assertEqual(tk("16 05 FF 9A").warning_codes(), [], 'unknown é o tipo do token, não aviso')

    def test_T7_argumento_observado_consome_L_sem_aviso(self):
        for dsl, want in (("16 05 FF 0B 01", "H:1605 C:FF0B01"),        # estrutura C
                          ("16 05 FF 0E 06", "H:1605 C:FF0E06"),        # estrutura P
                          ("16 05 FF 0C 3C", "H:1605 C:FF0C3C"),
                          ("16 05 FF 00 'x'", "H:1605 C:FF00 T:'x'")):  # comprimento 2
            with self.subTest(dsl=dsl):
                r = tk(dsl)
                self.assertEqual(show(r), exp(want))
                self.assertEqual(r.warnings, ())

    def test_Q2_estrutura_C_argumento_nao_observado_consome_L_e_avisa(self):
        r = tk("16 05 FF 0B 02 'x'")
        self.assertEqual(show(r), exp("H:1605 C:FF0B02 T:'x'"))
        self.assertEqual(r.warning_codes(), [C.ARG_NAO_OBSERVADO])
        self.assertEqual(r.warnings[0].offset, 2)
        # FF como argumento não observado de estrutura C também é consumido
        r = tk("16 05 FF 0B FF 'x'")
        self.assertEqual(show(r), exp("H:1605 C:FF0BFF T:'x'"))
        self.assertEqual(r.warning_codes(), [C.ARG_NAO_OBSERVADO])
        # o argumento desconhecido não altera o comprimento estrutural
        self.assertEqual(show(tk("16 05 FF 0C 07 'x'")), exp("H:1605 C:FF0C07 T:'x'"))

    def test_Q4_estrutura_P_argumento_nao_observado_so_FF_X_e_o_resto_volta_ao_fluxo(self):
        # exemplo literal da decisão: FF 10 41 78 -> C:FF10 + T:"Ax"
        r = tk("16 05 FF 10 41 78")
        self.assertEqual(show(r), exp("H:1605 C:FF10 T:'Ax'"))
        self.assertEqual(r.tokens[1].data, b'\xff\x10')
        self.assertEqual(r.tokens[2].data, b'Ax')
        self.assertEqual(r.warning_codes(), [C.ARG_NAO_OBSERVADO])
        self.assertEqual(r.warnings[0].offset, 2)
        # o byte seguinte é classificado normalmente, seja ele o que for:
        cases = [
            ("16 05 FF 0E 07 'x'", "H:1605 C:FF0E R:07 T:'x'"),            # raw
            ("16 05 FF 0E 41", "H:1605 C:FF0E T:41"),                      # texto
            ("16 05 FF 10 FF 0B 01", "H:1605 C:FF10 C:FF0B01"),            # FF reinicia comando
            ("16 05 FF 10 FF FF", "H:1605 C:FF10 L:FF L:FF"),              # FF FF
            ("16 05 FF 0E 07 FF 00", "H:1605 C:FF0E R:07 C:FF00"),
            ("16 05 FF 10 1C 1D", "H:1605 C:FF10 R:1C1D"),                 # glifo
        ]
        for dsl, want in cases:
            with self.subTest(dsl=dsl):
                r = tk(dsl)
                self.assertEqual(show(r), exp(want))
                self.assertEqual(r.warning_codes()[0], C.ARG_NAO_OBSERVADO)

    def test_T8_argumento_consumido_antes_de_reavaliar_FF(self):
        self.assertEqual(show(tk("16 05 FF 0C FF FF 0B 01")), exp("H:1605 C:FF0CFF C:FF0B01"))
        self.assertEqual(show(tk("16 05 'Hi' FF 0C FF")), exp("H:1605 T:'Hi' C:FF0CFF"))
        self.assertEqual(show(tk("16 05 FF 0C FF FF 0C FF")), exp("H:1605 C:FF0CFF C:FF0CFF"))

    def test_T9_truncamento_de_todo_comando_de_3_bytes(self):
        spec = ctx()['spec']
        ops3 = [op for op, c in spec.commands.items() if c.length == 3]
        self.assertEqual(len(ops3), 8)
        for op in ops3:
            with self.subTest(op=f'{op:02X}'):
                r = F.tokenize(bytes((0x16, 0x05, FF, op)), spec, ctx()['dec'])
                self.assertEqual(show(r), exp(f"H:1605 X:FF{op:02X}"))
                self.assertEqual(r.warning_codes(), [C.TRUNCATED])
                self.assertEqual(r.warnings[0].offset, 2)
        # comandos de 2 bytes nunca truncam
        self.assertEqual(show(tk("16 05 FF 35")), exp("H:1605 C:FF35"))

    def test_T10_Q3_cabecalho(self):
        self.assertEqual(tk("16 05 FF 0B 01").warnings, ())
        self.assertEqual(show(tk("16 05 'A'")), exp("H:1605 T:'A'"), 'posicional: não exige FF 0B 01')
        for dsl, want in (("FF 0B 01 'Hi'", "C:FF0B01 T:'Hi'"),
                          ("16 'H'", "R:16 T:'H'"),
                          ("'Hi'", "T:'Hi'"),
                          ("16", "R:16"),
                          ("", "")):
            with self.subTest(dsl=dsl):
                r = tk(dsl)
                self.assertEqual(show(r), exp(want))
                self.assertEqual(r.warning_codes(), [C.CABECALHO_AUSENTE])
                self.assertEqual(r.warnings[0].offset, 0)
        # Q3: mensagem vazia gera cabecalho_ausente
        self.assertEqual(tk("").tokens, ())
        self.assertEqual(tk("").warning_codes(), [C.CABECALHO_AUSENTE])

    def test_T10_cabecalho_desabilitado_ou_de_outro_tamanho(self):
        p = copy.deepcopy(ctx()['prof'])
        p['text_format']['message_header']['enabled'] = False
        spec, _ = spec_from(p)
        r = tk("16 05 FF 0B 01", spec)
        self.assertEqual(show(r), exp("R:1605 C:FF0B01"))
        self.assertEqual(r.warnings, ())
        self.assertEqual(tk("", spec).warnings, ())
        p = copy.deepcopy(ctx()['prof'])
        p['text_format']['message_header']['length'] = 3
        spec3, _ = spec_from(p)
        self.assertEqual(show(tk("01 02 03 FF 00", spec3)), exp("H:010203 C:FF00"))
        self.assertEqual(tk("01 02 'x' FF 00", spec3).warning_codes(), [C.CABECALHO_AUSENTE])
        # sem a seção `text_format` o cabeçalho não existe
        self.assertEqual(show(tk("16 05", F.FormatSpec.disabled())), exp("R:1605"))

    def test_T11_anotacoes_nao_alteram_o_parse(self):
        c = ctx()
        r = tk("16 05 FF 00 FF 35 1C 1D 97 1C 97 'x'")
        roles = [(O.CODE_OF[t.kind.value], t.hex, t.role) for t in r.tokens]
        self.assertEqual(roles, [('H', '1605', 'layout'), ('C', 'FF00', 'layout'), ('C', 'FF35', None),
                                 ('R', '1C1D971C97', None),      # corrida mista (glifo + 97): sem papel glyph
                                 ('T', '78', None)])
        self.assertEqual({t.hex: t.role for t in r.tokens if t.kind is F.TokenKind.COMMAND},
                         {'FF00': 'layout', 'FF35': None})
        self.assertEqual(tk("16 05 1C 1D").tokens[1].role, 'glyph')
        self.assertIsNone(tk("16 05 97").tokens[1].role)
        # mudar TODOS os metadados (e os glifos) não muda kind, bytes, offsets nem avisos
        msgs = [bytes.fromhex(x['hex']) for x in load('messages_real.json')['cases']]
        msgs += [bytes.fromhex(x['hex']) for x in load('messages_synthetic.json')['cases']]
        p = copy.deepcopy(c['prof'])
        for cm in p['text_format']['commands']:
            cm['hypothesis'] = {'summary': 'outra coisa', 'level': 'hypothesis'}
            cm['role'] = 'x'
            cm['evidence_level'] = 'emulator_confirmed'
            cm['n'] = 1
            cm['preservation'] = 'layout'
        p['text_format']['message_header'].update(role='y', evidence_level='emulator_confirmed')
        p['text_format']['glyph_bytes'] = ['01']
        spec2, _ = spec_from(p)
        for m in msgs:
            a, b = F.tokenize(m, c['spec'], c['dec']), F.tokenize(m, spec2, c['dec'])
            self.assertEqual([(t.kind, t.data, t.offset) for t in a.tokens],
                             [(t.kind, t.data, t.offset) for t in b.tokens])
            self.assertEqual(a.warnings, b.warnings)

    def test_T12_determinismo_e_tipos_de_entrada(self):
        c = ctx()
        data = O.dsl_bytes("16 05 FF 0B 01 'Hi' FF 10 41")
        a = F.tokenize(data, c['spec'], c['dec'])
        self.assertEqual(a, F.tokenize(data, c['spec'], c['dec']))
        for variant in (bytearray(data), memoryview(data)):
            self.assertEqual(F.tokenize(variant, c['spec'], c['dec']), a)
        ba = bytearray(data)
        F.tokenize(ba, c['spec'], c['dec'])
        self.assertEqual(bytes(ba), data, 'a entrada não é modificada')
        self.assertIsInstance(a.tokens, tuple)
        self.assertIsInstance(a.warnings, tuple)
        with self.assertRaises(TypeError):
            F.tokenize('texto', c['spec'], c['dec'])
        for d in (data, b'', b'\xff\x35', b'\xff'):          # a validação é antecipada, não acidental
            with self.assertRaises(TypeError, msg=d.hex()):
                F.tokenize(d, c['spec'], None)
        for bad in (None, 5, [1], {}):
            with self.assertRaises(TypeError):
                F.tokenize(bad, c['spec'], c['dec'])

    def test_T13_terminador_no_corpo_nao_tem_tratamento_especial(self):
        self.assertEqual(show(tk("16 05 'A' FF 0A 00 'B'")), exp("H:1605 T:'A' U:FF0A R:00 T:'B'"))
        self.assertEqual(show(tk("16 05 FF FF 0A 00")), exp("H:1605 L:FF U:FF0A R:00"))
        self.assertEqual(tk("16 05 FF 0A 00").warnings, ())

    def test_D7_bytes_desconhecidos_fazem_o_caminho_completo(self):
        """bytes -> tokenize -> bytes (a representação textual vem na etapa 6)."""
        for dsl in ("16 05 FF 35 FF 34 FF 2B 'x'", "16 05 B4 82 97", "16 05 FF FF", "16 05 'a' FF",
                    "16 05 FF 9A", "16 05 FF 0C 82 FF 0C B4"):
            with self.subTest(dsl=dsl):
                data = O.dsl_bytes(dsl)
                self.assertEqual(tk(dsl).data, data)

    def test_formato_desativado_nao_perde_byte(self):
        c = ctx()
        r = F.tokenize(O.dsl_bytes("16 05 FF 35 FF 0B 01 'Hi' FF"), F.FormatSpec.disabled(), c['dec'])
        self.assertEqual(show(r), exp("R:1605 U:FF35 U:FF0B R:01 T:'Hi' L:FF"))
        self.assertEqual(r.warnings, ())


# ------------------------------------------------------------------ fixtures
class FixturesDifferentialTest(unittest.TestCase):
    def test_sinteticas(self):
        c = ctx()
        for x in load('messages_synthetic.json')['cases']:
            with self.subTest(caso=x['id']):
                r = F.tokenize(bytes.fromhex(x['hex']), c['spec'], c['dec'])
                self.assertEqual(show(r), x['tokens'])
                got = sorted(w.code for w in r.warnings if w.code in O.SPEC_WARNINGS)
                self.assertEqual(got, sorted(x['warnings']))

    def test_reais(self):
        c = ctx()
        for x in load('messages_real.json')['cases']:
            with self.subTest(caso=x['id']):
                r = F.tokenize(bytes.fromhex(x['hex']), c['spec'], c['dec'])
                self.assertEqual(show(r), x['tokens'])
                self.assertEqual(r.warnings, ())

    def test_independente_da_particao_do_codec(self):
        """D1: o resultado não depende de como o Codec particiona (TD-03)."""
        c = ctx()
        codec, spec, dec = c['codec'], c['spec'], c['dec']
        cases = load('messages_real.json')['cases'] + load('messages_synthetic.json')['cases']
        for x in cases:
            with self.subTest(caso=x['id']):
                data = bytes.fromhex(x['hex'])
                base = F.tokenize(data, spec, dec)
                self.assertEqual(F.tokenize_parts(codec.decode(data), spec, codec), base)
                self.assertEqual(F.tokenize_parts(codec.parse_text(x['canonical']), spec, codec), base)
                one_by_one = [{'type': 'raw', 'hex': f'{b:02X}'} for b in data]   # partição extrema
                self.assertEqual(F.tokenize_parts(one_by_one, spec, codec), base)

    def test_o_codec_parte_o_opcode_mas_o_tokenizador_nao(self):
        """Por que a camada estrutural opera em bytes (SPEC §3.1 / TD-03)."""
        c = ctx()
        data = O.dsl_bytes("16 05 FF 6E 'Please'")
        parts = c['codec'].decode(data)
        self.assertEqual(parts[0], {'type': 'raw', 'hex': '1605FF'})
        self.assertTrue(parts[1]['value'].startswith('nPlease'), parts)       # opcode virou texto
        r = F.tokenize_parts(parts, c['spec'], c['codec'])
        self.assertEqual(show(r), exp("H:1605 C:FF6E T:'Please'"))            # ...e aqui não


# ------------------------------------------------------------------ fuzz diferencial
def variants():
    base = ctx()['prof']
    out = {'base': copy.deepcopy(base)}
    v = copy.deepcopy(base); v['text_format']['message_header']['enabled'] = False; out['sem-cabecalho'] = v
    v = copy.deepcopy(base); v['text_format']['message_header']['length'] = 1; out['cabecalho-1'] = v
    v = copy.deepcopy(base); v['text_format']['message_header']['length'] = 3; out['cabecalho-3'] = v
    v = copy.deepcopy(base)
    for cm in v['text_format']['commands']:
        cm['structure'] = 'P'
    out['todos-P'] = v
    v = copy.deepcopy(base)
    for cm in v['text_format']['commands']:
        cm['structure'] = 'C'
    out['todos-C'] = v
    return out


def gen_message(rng, spec, dec):
    mapped = sorted(b for b in dec if b != FF)
    unmapped = [b for b in range(256) if b not in dec and b != FF]
    known = sorted(spec.commands)
    unknown_ops = [b for b in range(256) if b not in spec.commands]
    out = bytearray()
    if rng.random() < 0.85:
        out += bytes(rng.randrange(0x20) for _ in range(rng.choice((1, 2, 2, 2, 3))))
    for _ in range(rng.randrange(0, 14)):
        r = rng.random()
        if r < 0.30:
            out += bytes(rng.choice(mapped) for _ in range(rng.randint(1, 8)))
        elif r < 0.42:
            out += bytes(rng.choice(unmapped) for _ in range(rng.randint(1, 4)))
        elif r < 0.50:
            out.append(FF)
        elif r < 0.80:
            c = spec.commands[rng.choice(known)]
            out += bytes((FF, c.op))
            if c.has_param:
                out.append(rng.choice(sorted(c.param_values)) if rng.random() < 0.6 else rng.randrange(256))
        elif r < 0.90:
            out += bytes((FF, rng.choice(unknown_ops)))
        elif r < 0.95:
            out += b'\xff\xff'
        else:
            out += b'\xff\x0a\x00'
    if rng.random() < 0.10 and out:
        del out[-rng.randint(1, 2):]
    return bytes(out)


class FuzzDifferentialTest(unittest.TestCase):
    N = 2500

    def test_tokenizador_igual_ao_oraculo_em_6_variantes_de_perfil(self):
        c = ctx()
        dec = c['dec']
        for name, p in variants().items():
            spec, ospec = spec_from(p)
            rng = random.Random(20261008)
            with self.subTest(variante=name):
                for _ in range(self.N):
                    data = gen_message(rng, spec, dec)
                    r = F.tokenize(data, spec, dec)
                    want, wwarn = oracle_pairs(data, ospec, dec)
                    self.assertEqual(pairs(r), want, data.hex())
                    self.assertEqual(r.warning_codes(), wwarn, data.hex())

    def test_propriedades_estruturais_do_fuzz(self):
        c = ctx()
        spec, dec = c['spec'], c['dec']
        rng = random.Random(7)
        seen_kinds = set()
        for _ in range(4000):
            data = gen_message(rng, spec, dec)
            r = F.tokenize(data, spec, dec)
            self.assertEqual(r.data, data)                                          # T1
            pos = 0
            prev = None
            for i, t in enumerate(r.tokens):
                seen_kinds.add(t.kind)
                self.assertEqual(t.offset, pos)
                pos += len(t.data)
                if t.kind is F.TokenKind.HEADER:
                    self.assertEqual((i, t.offset, len(t.data)), (0, 0, spec.header.length))
                    self.assertTrue(all(b < 0x20 for b in t.data))
                elif t.kind is F.TokenKind.COMMAND:
                    cm = spec.command(t.data[1])
                    self.assertEqual(t.data[0], FF)
                    self.assertIn(len(t.data), (2, cm.length))
                    if len(t.data) == 3:
                        self.assertTrue(cm.has_param)
                elif t.kind is F.TokenKind.UNKNOWN:
                    self.assertEqual(len(t.data), 2)
                    self.assertEqual(t.data[0], FF)
                    self.assertIsNone(spec.command(t.data[1]))
                elif t.kind is F.TokenKind.LONE_FF:
                    self.assertEqual(t.data, b'\xff')
                elif t.kind is F.TokenKind.TRUNCATED:
                    self.assertEqual(i, len(r.tokens) - 1)
                    self.assertEqual(len(t.data), 2)
                elif t.kind is F.TokenKind.TEXT:
                    self.assertTrue(all(b != FF and b in dec for b in t.data))
                    self.assertIsNot(prev, F.TokenKind.TEXT, 'duas corridas de texto seguidas')
                elif t.kind is F.TokenKind.RAW:
                    self.assertTrue(all(b != FF and b not in dec for b in t.data))
                    self.assertIsNot(prev, F.TokenKind.RAW, 'duas corridas raw seguidas')
                prev = t.kind
            self.assertEqual(pos, len(data))
        self.assertEqual(seen_kinds, set(F.TokenKind), 'o fuzz deve exercitar todos os tipos de token')


# ------------------------------------------------------------------ ROM (opcional)
class RomDifferentialTest(unittest.TestCase):
    def test_11935_mensagens_reais(self):
        rom_path = find_rom()
        real_prof = find_file('mario_luigi_ss.json')
        if rom_path is None or real_prof is None:
            self.skipTest('ROM ou perfil real ausente (defina GBA_TEST_ROM)')
        c = ctx()
        tt = c['tt']
        rom = tt.read_rom(str(rom_path))
        census = load('census_expected.json')
        if f'{zlib.crc32(rom) & 0xFFFFFFFF:08X}' != census['_meta']['rom_crc32']:
            self.skipTest('ROM diferente da usada nas fixtures')
        profile = tt.load_profile(str(real_prof))
        table = tt.Table(rom, profile)
        entries, problems = tt.extract_entries(rom, profile, c['codec'], table, slots=['all'])
        self.assertEqual(len(problems), 0)
        ospec = O.spec_from_profile(c['prof'])
        kinds, n_ff_param, n_msgs = {}, 0, 0
        for e in entries:
            data = bytes.fromhex(e['original_hex'])
            for _ in e['records']:
                n_msgs += 1
                r = F.tokenize(data, c['spec'], c['dec'])
                self.assertEqual(r.data, data)
                self.assertEqual(r.warnings, (), e['id'])
                want, _ = oracle_pairs(data, ospec, c['dec'])
                self.assertEqual(pairs(r), want, e['id'])
                for t in r.tokens:
                    kinds[t.kind.value] = kinds.get(t.kind.value, 0) + 1
                    if t.kind is F.TokenKind.COMMAND and len(t.data) == 3 and t.data[2] == FF:
                        n_ff_param += 1
        self.assertEqual(n_msgs, 11935)
        self.assertEqual(dict(sorted(kinds.items())), census['tokens_by_kind'])
        self.assertEqual(kinds['command'], 94162)
        self.assertEqual(n_ff_param, 25)
        for k in ('unknown', 'lone_ff', 'truncated'):
            self.assertNotIn(k, kinds)


# ------------------------------------------------------------------ escopo
class ScopeTest(unittest.TestCase):
    def test_resultado_imutavel(self):
        r = tk("16 05 FF 00")
        with self.assertRaises(Exception):
            r.tokens = ()
        with self.assertRaises(Exception):
            r.tokens[0].data = b'x'


if __name__ == '__main__':
    unittest.main(verbosity=2)
