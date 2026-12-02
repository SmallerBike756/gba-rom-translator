#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_fixtures.py — (re)gera as fixtures da etapa 2. Exige a ROM.

Somente LEITURA do projeto: lê a ROM, o perfil real, a .tbl real e o módulo
gba_table_text (para extrair as mensagens e conferir o codec). Escreve apenas
dentro de tests/fixtures/.

    python tests/fixtures/build_fixtures.py --rom ROM.gba [--root RAIZ_DO_PROJETO]

Gera:
  minha.tbl                      snapshot byte a byte da .tbl real
  profile_textformat_test.json   perfil de TESTE (cópia do real + text_format)
  census_expected.json           contagens medidas na ROM (golden)
  messages_real.json             mensagens reais mínimas que cobrem todos os comandos
  messages_synthetic.json        casos de borda escritos à mão (cada regra T1–T13)
  validation_cases.json          pares original/tradução com erros esperados (§11)
"""
import argparse
import json
import shutil
import sys
import zlib
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fixture_oracle as O  # noqa: E402

# Comprimentos totais (inclui o FF) — ESPECIFICAÇÃO CONGELADA (observed).
LENGTHS = {
    0x00: 2, 0x01: 3, 0x03: 2, 0x04: 2, 0x05: 2,
    0x0B: 3, 0x0C: 3, 0x0D: 3, 0x0E: 3, 0x0F: 3, 0x10: 3, 0x11: 3,
    0x20: 2, 0x24: 2, 0x25: 2, 0x29: 2, 0x2B: 2, 0x2D: 2,
    0x30: 2, 0x31: 2, 0x32: 2, 0x33: 2, 0x34: 2, 0x35: 2,
    0x41: 2, 0x6E: 2,
}
GLYPH_BYTES = ['01', '02', '03', '04', '12', '13', '14', '15', '16', '17', '18', '19',
               '1A', '1B', '1C', '1D', '1E', '1F']
# Hipóteses (SPEC §9) — apenas METADADO; não influenciam nada.
HYPOTHESIS = {
    0x00: 'quebra de linha',
    0x01: 'prefixo de nova página/fala',
    0x0C: 'pausa com contador',
    0x0D: 'seleção de cor/botão',
    0x11: 'fim de página/espera; pp=01 antes do terminador',
    0x20: 'encerra destaque/formatação',
    0x29: 'início de destaque',
    0x2B: 'início de destaque',
    0x2D: 'início de destaque',
    0x35: 'prefixo dependente de idioma',
    0x6E: 'marcador de opção de menu',
}
LAYOUT_OPS = {0x00, 0x11}
MIN_N_FOR_C = 30  # critério de estrutura C (SPEC §7)


def dump(path: Path, obj):
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'  gravado {path.name}  ({path.stat().st_size:,} bytes)')


# ------------------------------------------------------------------ carga
def load_project(root: Path, rom_path: Path):
    sys.path.insert(0, str(root))
    import gba_table_text as tt
    prof_path = next(p for p in root.rglob('mario_luigi_ss.json') if 'tests' not in p.parts)
    tbl_real = next(p for p in root.rglob('minha.tbl') if 'tests' not in p.parts)
    shutil.copyfile(tbl_real, HERE / 'minha.tbl')           # snapshot byte a byte
    profile = tt.load_profile(str(prof_path))
    rom = tt.read_rom(str(rom_path))
    codec = tt.Codec.from_tbl(str(HERE / 'minha.tbl'))
    table = tt.Table(rom, profile)
    entries, problems = tt.extract_entries(rom, profile, codec, table, slots=['all'])
    assert not problems, f'problemas na extração: {len(problems)}'
    msgs, meta = {}, {}
    for e in entries:
        si = profile.slot_index(e['slot'])
        d = bytes.fromhex(e['original_hex'])
        for rec in e['records']:
            msgs[(rec, si)] = d
            meta[(rec, si)] = (e['id'], e['offset_hex'])
    return tt, profile, prof_path, rom, codec, msgs, meta


# ------------------------------------------------------------------ perfil de teste
def bootstrap_counts(msgs):
    """Conta ocorrências por opcode usando só os comprimentos congelados."""
    n = Counter()
    params = {}
    for d in msgs.values():
        i = 2                          # cabeçalho de 2 bytes (observed 100%)
        while i < len(d):
            if d[i] == 0xFF and i + 1 < len(d) and d[i + 1] in LENGTHS:
                L = LENGTHS[d[i + 1]]
                n[d[i + 1]] += 1
                if L == 3:
                    params.setdefault(d[i + 1], Counter())[d[i + 2]] += 1
                i += L
            else:
                i += 1
    return n, params


def build_text_format(n, params):
    cmds = []
    for op in sorted(LENGTHS):
        L = LENGTHS[op]
        c = {'op': '%02X' % op, 'length': L,
             'param_values': (sorted('%02X' % v for v in params[op]) if L == 3 else None),
             'structure': 'C' if n[op] >= MIN_N_FOR_C else 'P',
             'evidence_level': 'observed', 'n': n[op]}
        if op in HYPOTHESIS:
            c['hypothesis'] = {'summary': HYPOTHESIS[op], 'level': 'hypothesis'}
        if op in LAYOUT_OPS:
            c['role'] = 'layout'
        c['preservation'] = 'layout' if op in LAYOUT_OPS else 'exact'
        cmds.append(c)
    return {
        'version': 1,
        'message_header': {'enabled': True, 'length': 2, 'evidence_level': 'observed',
                           'hypothesis': {'summary': 'geometria da caixa', 'level': 'hypothesis'},
                           'role': 'layout', 'preservation': 'layout'},
        'glyph_bytes': GLYPH_BYTES,
        'commands': cmds,
    }


# ------------------------------------------------------------------ mensagens reais
def features_of(toks, slot, spec):
    f = {'lang:' + slot}
    for t in toks:
        if t.kind == 'command':
            f.add('op:%02X' % t.data[1])
            if len(t.data) == 3:
                f.add('op:%02X:%02X' % (t.data[1], t.data[2]))
        elif t.kind == 'raw':
            for b in t.data:
                if b in spec.glyph:
                    f.add('glyphbyte:%02X' % b)
                elif b in (0x97, 0x0A):
                    f.add('raw:%02X' % b)
    if toks and toks[0].kind == 'header':
        f.add('hdr:b1=%02X' % toks[0].data[1])
        if toks[0].data[0] in (0x00, 0x1D):
            f.add('hdr:b0=%02X' % toks[0].data[0])
    if toks and toks[-1].kind == 'command' and toks[-1].data.hex().upper() in ('FF1101', 'FF0CFF', 'FF05', 'FF35'):
        f.add('end:' + toks[-1].data.hex().upper())
    if len(toks) > 2 and toks[1].data == b'\xff\x0b\x01':
        f.add(slot + '|start:' + ('FF35' if toks[2].data == b'\xff\x35' else 'other'))
    seq = [t.data.hex().upper() for t in toks]
    for pat_name, pat in (('menu', ['FF03', 'FF04', 'FF6E']),
                          ('pagina', ['FF1100', 'FF0100', 'FF0B01', 'FF35'])):
        for i in range(len(seq) - len(pat) + 1):
            if seq[i:i + len(pat)] == pat:
                f.add('seq:' + pat_name)
                break
    return f


def select_real_cases(msgs, meta, slots, spec, dec):
    feats = {}
    toks_of = {}
    for key, d in msgs.items():
        toks, warns = O.tokenize(d, spec, dec)
        assert not warns, (key, warns)
        toks_of[key] = toks
        feats[key] = features_of(toks, slots[key[1]], spec)
    universe = set().union(*feats.values())
    uncovered = set(universe)
    chosen = []
    # guloso: mais cobertura por byte; empate -> mensagem mais curta
    while uncovered:
        best, best_score = None, 0.0
        for key, f in feats.items():
            gain = len(f & uncovered)
            if not gain:
                continue
            score = gain / (len(msgs[key]) + 40)
            if score > best_score or (score == best_score and best is not None
                                      and len(msgs[key]) < len(msgs[best])):
                best, best_score = key, score
        chosen.append(best)
        uncovered -= feats[best]
    chosen.sort(key=lambda k: (k[1], k[0]))
    cases = []
    for key in chosen:
        d = msgs[key]
        toks = toks_of[key]
        cid, off = meta[key]
        cases.append({
            'id': cid, 'slot': slots[key[1]], 'record': key[0], 'offset_hex': off,
            'hex': d.hex().upper(),
            'tokens': O.tokens_to_compact(toks),
            'warnings': [],
            'view': O.render_view(toks, dec),
            'canonical': O.render_canonical(toks, dec),
            'features': sorted(feats[key]),
        })
    return cases, sorted(universe)


# ------------------------------------------------------------------ casos sintéticos
# (id, dsl, tokens esperados (dsl), avisos esperados | None, notas)
SYNTHETIC = [
    ('s01-basico', "16 05 FF 0B 01 'Hi' FF 11 01",
     "H:1605 C:FF0B01 T:'Hi' C:FF1101", [], 'estrutura típica'),
    ('s02-quebra-e-pausa', "16 05 FF 0B 01 'A' FF 00 'B' FF 0C 1E 'C'",
     "H:1605 C:FF0B01 T:'A' C:FF00 T:'B' C:FF0C1E T:'C'", [], 'FF 00 sem arg; FF 0C com arg'),
    ('s03-arg-FF-no-fim', "16 05 FF 0B 01 'Hi' FF 0C FF",
     "H:1605 C:FF0B01 T:'Hi' C:FF0CFF", [], 'T7/T8: argumento FF consumido (25 casos reais)'),
    ('s04-arg-FF-antes-de-comando', "16 05 FF 0C FF FF 0B 01",
     "H:1605 C:FF0CFF C:FF0B01", [], 'T8: argumento consumido antes de reavaliar FF'),
    ('s05-ff-solto-final', "16 05 'Hi' FF",
     "H:1605 T:'Hi' L:FF", [], 'T4'),
    ('s06-ff-ff-final', "16 05 'Hi' FF FF",
     "H:1605 T:'Hi' L:FF L:FF", [], 'T5 (+T4 no segundo)'),
    ('s07-ff-ff-comando', "16 05 FF FF 0C 05",
     "H:1605 L:FF C:FF0C05", [], 'T5: o segundo FF é reavaliado e vira comando'),
    ('s08-ff-ff-35', "16 05 FF FF 35",
     "H:1605 L:FF C:FF35", [], 'T5'),
    ('s09-opcode-desconhecido', "16 05 'A' FF 9A 'B'",
     "H:1605 T:'A' U:FF9A T:'B'", [], 'T6; D7'),
    ('s10-desconhecido-sem-arg', "16 05 FF 9A 01 02",
     "H:1605 U:FF9A R:0102", [], 'T6: nenhum argumento é consumido'),
    ('s11-terminador-no-corpo', "16 05 'A' FF 0A 00 'B'",
     "H:1605 T:'A' U:FF0A R:00 T:'B'", [], 'T13: não é especial na tokenização (erro só na validação)'),
    ('s12-P-arg-nao-observado', "16 05 FF 0E 07 'x'",
     "H:1605 C:FF0E R:07 T:'x'", ['arg_nao_observado'], 'T7/Q4 estrutura P: consome só FF X; o 07 volta ao fluxo normal (raw)'),
    ('s13-P-arg-observado', "16 05 FF 0E 06 'x'",
     "H:1605 C:FF0E06 T:'x'", [], 'T7 estrutura P com valor observado'),
    ('s14-P-arg-nao-observado-texto', "16 05 FF 10 41 'x'",
     "H:1605 C:FF10 T:'Ax'", ['arg_nao_observado'], 'Q4: FF 10 41 78 -> C:FF10 + T:"Ax" (o 41 NÃO vira command)'),
    ('s15-P-comprimento-2', "16 05 FF 24 'x'",
     "H:1605 C:FF24 T:'x'", [], 'FF 24 tem comprimento 2'),
    ('s16-truncado-0C', "16 05 'Hi' FF 0C",
     "H:1605 T:'Hi' X:FF0C", ['truncated'], 'T9'),
    ('s17-truncado-01', "16 05 FF 01",
     "H:1605 X:FF01", ['truncated'], 'T9'),
    ('s18-truncado-11', "16 05 FF 11",
     "H:1605 X:FF11", ['truncated'], 'T9'),
    ('s19-sem-cabecalho', "FF 0B 01 'Hi'",
     "C:FF0B01 T:'Hi'", ['cabecalho_ausente'], 'T10'),
    ('s20-cabecalho-1-byte', "16 'H'",
     "R:16 T:'H'", ['cabecalho_ausente'], 'T10: exige 2 bytes <0x20'),
    ('s21-so-texto', "'Hi'",
     "T:'Hi'", ['cabecalho_ausente'], 'T10'),
    ('s22-cabecalho-sem-FF0B01', "16 05 'A'",
     "H:1605 T:'A'", [], 'T10 é posicional: não exige FF 0B 01 depois'),
    ('s23-cabecalho-b0-zero', "00 02 FF 0B 01 FF 11 01",
     "H:0002 C:FF0B01 C:FF1101", [], 'mensagem sem texto (b0=00)'),
    ('s24-glifo-botao', "16 05 FF 0B 01 FF 2B 1C 1D FF 20",
     "H:1605 C:FF0B01 C:FF2B R:1C1D C:FF20", [], 'glifo é raw; FF 2B/20 sem arg'),
    ('s25-glifos-simples', "16 05 FF 2B 01 03 04 02 FF 20",
     "H:1605 C:FF2B R:01030402 C:FF20", [], 'bytes 01..04 não são argumento de FF 2B'),
    ('s26-glifo-no-texto', "16 05 'A' 18 19 'B'",
     "H:1605 T:'A' R:1819 T:'B'", [], 'glifo entre textos'),
    ('s27-raw-97-e-0A', "16 05 'a' 97 'b' 0A FF 11 00",
     "H:1605 T:'a' R:97 T:'b' R:0A C:FF1100", [], 'bytes raw soltos'),
    ('s28-arg-82-B4', "16 05 'A' FF 0C 82 FF 0C B4",
     "H:1605 T:'A' C:FF0C82 C:FF0CB4", [], '82 e B4 como argumento de FF 0C'),
    ('s29-raw-B4-82-97', "16 05 B4 82 97",
     "H:1605 R:B48297", [], 'D7: bytes não mapeados preservados'),
    ('s30-D7-FF35-FF34-FF2B', "16 05 FF 35 FF 34 FF 2B 'x'",
     "H:1605 C:FF35 C:FF34 C:FF2B T:'x'", [], 'D7: comandos de função desconhecida'),
    ('s31-C-arg-FF', "16 05 FF 0B FF",
     "H:1605 C:FF0BFF", ['arg_nao_observado'], 'Q2: estrutura C consome L bytes mesmo com arg FF não observado, e avisa'),
    ('s32-C-arg-nao-observado', "16 05 FF 0B 02 'x'",
     "H:1605 C:FF0B02 T:'x'", ['arg_nao_observado'], 'Q2: estrutura C consome L bytes e avisa'),
    ('s33-vazia', "",
     "", ['cabecalho_ausente'], 'Q3: mensagem vazia gera cabecalho_ausente'),
    ('s34-opcode-imprimivel', "16 05 FF 6E 'Please'",
     "H:1605 C:FF6E T:'Please'", [], 'TD-03: o opcode 6E é um byte imprimível (n) mas é comando'),
    ('s35-dois-FF0CFF', "16 05 FF 0C FF FF 0C FF",
     "H:1605 C:FF0CFF C:FF0CFF", [], 'T8 repetido'),
    ('s36-ff-ff-0a-00', "16 05 FF FF 0A 00",
     "H:1605 L:FF U:FF0A R:00", [], 'T5 + T13'),
    ('s37-quebras-seguidas', "16 05 FF 00 FF 00 'x'",
     "H:1605 C:FF00 C:FF00 T:'x'", [], 'comandos consecutivos'),
    ('s39-P-arg-nao-observado-seguido-de-comando', "16 05 FF 0E 07 FF 00",
     "H:1605 C:FF0E R:07 C:FF00", ['arg_nao_observado'], 'Q4: o byte seguinte volta ao fluxo normal e FF 00 segue sendo comando'),
    ('s40-P-arg-nao-observado-FF', "16 05 FF 10 FF 0B 01",
     "H:1605 C:FF10 C:FF0B01", ['arg_nao_observado'], 'Q4: o FF seguinte NÃO é argumento; reinicia como comando'),
    ('s41-C-arg-nao-observado-nao-muda-comprimento', "16 05 FF 0C 07 'x'",
     "H:1605 C:FF0C07 T:'x'", ['arg_nao_observado'], 'Q2: FF 0C 07 continua com 3 bytes'),
    ('s42-chaves-7B-7D-no-texto', "16 05 'a' 7B 'b' 7D 'c'",
     "H:1605 T:'a' R:7B T:'b' R:7D T:'c'", [], 'bytes 7B/7D são raw (o Codec não os mapeia como texto): viram {7B}/{7D} na visão'),
    ('s43-chaves-seguidas', "16 05 7B 7D",
     "H:1605 R:7B7D", [], 'corrida raw 7B7D'),
    ('s44-FF-7B-7D', "16 05 FF 7B 7D",
     "H:1605 U:FF7B R:7D", [], 'FF 7B é opcode desconhecido ({FF_7B}); o 7D é raw'),
    ('s45-chaves-ao-redor-de-comando', "16 05 7B FF 00 7D",
     "H:1605 R:7B C:FF00 R:7D", [], '7B/7D coladas a um comando'),
    ('s46-ascii-normal', "16 05 'Hello, World! 0123 abc?'",
     "H:1605 T:'Hello, World! 0123 abc?'", [], 'ASCII comum: texto puro, sem nenhuma tag'),
    ('s38-sequencia-pagina', "16 05 FF 11 00 FF 01 00 FF 0B 01 FF 35 'x'",
     "H:1605 C:FF1100 C:FF0100 C:FF0B01 C:FF35 T:'x'", [], 'sequência real mais frequente'),
]

HDR = '16 05 FF 0B 01 '
# (id, original dsl, traduzido dsl, erros esperados, order_warning, check_tags, notas)
VALIDATION = [
    ('v01-identico', HDR + "FF 35 'Hi' FF 00 'There' FF 0C 1E FF 11 01",
     HDR + "FF 35 'Hi' FF 00 'There' FF 0C 1E FF 11 01", [], False, None, ''),
    ('v02-texto-diferente', HDR + "FF 35 'Hi' FF 00 'There' FF 0C 1E FF 11 01",
     HDR + "FF 35 'Oi' FF 00 'La' FF 0C 1E FF 11 01", [], False, None, 'só o texto muda'),
    ('v03-comando-removido', HDR + "FF 35 'Hi' FF 00 'There' FF 0C 1E FF 11 01",
     HDR + "FF 35 'Hi There' FF 0C 1E FF 11 01", ['V-E1'], False, 'detects', ''),
    ('v04-comando-adicionado', HDR + "FF 35 'Hi' FF 00 'There' FF 0C 1E FF 11 01",
     HDR + "FF 35 'Hi' FF 00 'Th' FF 00 'ere' FF 0C 1E FF 11 01", ['V-E1'], False, 'detects', ''),
    ('v05-argumento-alterado', HDR + "FF 35 'Hi' FF 00 'There' FF 0C 1E FF 11 01",
     HDR + "FF 35 'Hi' FF 00 'There' FF 0C 28 FF 11 01", ['V-E1'], False, None, 'FF 0C 1E -> FF 0C 28'),
    ('v06-ordem-trocada', HDR + "FF 35 'Hi' FF 00 'There' FF 0C 1E FF 11 01",
     HDR + "FF 35 'Hi' FF 0C 1E 'There' FF 00 FF 11 01", [], True, None, 'V-W1'),
    ('v07-desconhecido-preservado', "16 05 FF 0B 01 'Hi' FF 9A 'x' FF 11 01",
     "16 05 FF 0B 01 'Oi' FF 9A 'y' FF 11 01", [], False, None, 'D7'),
    ('v08-desconhecido-perdido', "16 05 FF 0B 01 'Hi' FF 9A 'x' FF 11 01",
     "16 05 FF 0B 01 'Oi' 'y' FF 11 01", ['V-E1'], False, None, 'D7'),
    ('v09-raw-97-perdido', "16 05 FF 0B 01 'a' 97 'b' FF 11 01",
     "16 05 FF 0B 01 'a' 'b' FF 11 01", ['V-E1'], False, None, 'D7'),
    ('v10-glifo-perdido', "16 05 FF 2B 1C 1D FF 20 'x'",
     "16 05 FF 2B FF 20 'x'", ['V-E1'], False, None, ''),
    ('v11-glifo-dividido-por-texto', "16 05 FF 2B 1C 1D FF 20 'x'",
     "16 05 FF 2B 1C 'x' 1D FF 20 'x'", ['V-E1'], False, None,
     'raw 1C1D vira raw 1C + raw 1D: consequência de V-E1 (multiconjunto de tokens)'),
    ('v12-cabecalho-alterado', "16 05 FF 0B 01 'Hi' FF 11 01",
     "18 05 FF 0B 01 'Hi' FF 11 01", ['V-E1'], False, None, 'V-E1 aprovado: cabeçalho preservado'),
    ('v13-cabecalho-removido', "16 05 FF 0B 01 'Hi' FF 11 01",
     "FF 0B 01 'Hi' FF 11 01", ['V-E1'], False, None, ''),
    ('v14-terminador-no-corpo', "16 05 FF 0B 01 'Hi' FF 11 01",
     "16 05 FF 0B 01 'Hi' FF 0A 00 FF 11 01", ['V-E1', 'V-E2'], False, None, 'V-E2'),
    ('v15-opcode-corrompido', "16 05 FF 6E 'Please do'",
     "16 05 FF 6D 'Please do'", ['V-E1'], False, 'blind',
     'TD-03: o check_tags atual NÃO percebe (FF raw igual; o opcode virou texto)'),
    ('v16-opcode-fundido-no-texto', "16 05 FF 6E 'Please do'",
     "16 05 'nPlease do'", ['V-E1'], False, 'detects', 'o FF sumiu: o check_tags atual percebe'),
    ('v17-FF0CFF-preservado', "16 05 'Hi' FF 0C FF",
     "16 05 'Oi' FF 0C FF", [], False, None, ''),
    ('v18-FF0CFF-alterado', "16 05 'Hi' FF 0C FF",
     "16 05 'Oi' FF 0C 1E", ['V-E1'], False, None, ''),
    ('v19-ff-solto-preservado', "16 05 'Hi' FF",
     "16 05 'Oi' FF", [], False, None, 'D7'),
    ('v20-ff-solto-perdido', "16 05 'Hi' FF",
     "16 05 'Oi'", ['V-E1'], False, None, 'D7'),
    ('v21-duplicado-perdido', "16 05 FF 00 'a' FF 00 'b'",
     "16 05 FF 00 'ab'", ['V-E1'], False, 'detects', ''),
    ('v22-glifo-adicionado', "16 05 FF 2B FF 20 'x'",
     "16 05 FF 2B 1C 1D FF 20 'x'", ['V-E1'], False, None, ''),
    ('v23-corpo-vazio', "16 05 FF 0B 01 'Hi' FF 11 01",
     "16 05", ['V-E1'], False, None, ''),
    ('v24-ordem-com-texto-novo', "16 05 FF 0B 01 'Hi' FF 20 'x' FF 2B",
     "16 05 FF 0B 01 'Hello' FF 2B 'x' FF 20", [], True, None, 'V-W1'),
    ('v25-posicao-livre', "16 05 'Hi' FF 00 'There'",
     "16 05 'Hi There' FF 00", [], False, None, 'mesma ordem de tokens não-texto: posição livre'),
]


# (id, original dsl, traduzido dsl, V-W2 esperado na TRADUÇÃO (Q1), notas)
W2_CASES = [
    ('w01-tudo-limpo', "16 05 FF 0B 01 'Hi'", "16 05 FF 0B 01 'Oi'", False, ''),
    ('w02-desconhecido-preservado', "16 05 FF 0B 01 'Hi' FF 9A", "16 05 FF 0B 01 'Oi' FF 9A", True,
     'a tradução contém unknown'),
    ('w03-desconhecido-perdido', "16 05 FF 0B 01 'Hi' FF 9A", "16 05 FF 0B 01 'Oi'", False,
     'só a tradução conta: o que se perde é V-E1, não V-W2'),
    ('w04-desconhecido-introduzido', "16 05 FF 0B 01 'Hi'", "16 05 FF 0B 01 'Oi' FF 9A", True, ''),
    ('w05-ff-solto-preservado', "16 05 'Hi' FF", "16 05 'Oi' FF", True, 'lone_ff na tradução'),
    ('w06-ff-solto-perdido', "16 05 'Hi' FF", "16 05 'Oi'", False, ''),
    ('w07-cabecalho-perdido', "16 05 FF 0B 01 'Hi'", "FF 0B 01 'Hi'", True, 'cabecalho_ausente na tradução'),
    ('w08-cabecalho-so-no-original', "FF 0B 01 'Hi'", "16 05 FF 0B 01 'Hi'", False,
     'o original sem cabeçalho não gera V-W2'),
    ('w09-arg-nao-observado-na-traducao', "16 05 FF 0E 06 'x'", "16 05 FF 0E 07 'x'", True, ''),
    ('w10-arg-nao-observado-so-no-original', "16 05 FF 0E 07 'x'", "16 05 FF 0E 06 'x'", False, ''),
    ('w11-truncado-na-traducao', "16 05 'Hi' FF 0C 1E", "16 05 'Hi' FF 0C", True, ''),
    ('w12-corpo-vazio-na-traducao', "16 05 FF 0B 01 'Hi'", "", True, 'Q3: vazio gera cabecalho_ausente'),
]


def build_w2(spec, dec):
    cases = []
    for cid, o_dsl, t_dsl, w2, note in W2_CASES:
        o, t = O.dsl_bytes(o_dsl), O.dsl_bytes(t_dsl)
        got = O.w2_present(t, spec, dec)
        assert got == w2, f'{cid}: V-W2 {got} != {w2}'
        cases.append({'id': cid, 'original_dsl': o_dsl, 'translated_dsl': t_dsl,
                      'original_hex': o.hex().upper(), 'translated_hex': t.hex().upper(),
                      'w2': w2, 'notes': note})
    return cases


def build_synthetic(spec, dec, enc):
    cases = []
    for cid, dsl, exp_dsl, exp_warn, note in SYNTHETIC:
        data = O.dsl_bytes(dsl)
        toks, warns = O.tokenize(data, spec, dec)
        exp = O.dsl_tokens(exp_dsl)
        assert toks == exp, f'{cid}: oráculo {O.tokens_to_compact(toks)} != esperado {O.tokens_to_compact(exp)}'
        got = sorted(w for w in warns if w in O.SPEC_WARNINGS)
        if exp_warn is not None:
            assert got == sorted(exp_warn), f'{cid}: avisos {got} != {exp_warn}'
        view = O.render_view(toks, dec)
        assert O.view_to_bytes(view, enc) == data, cid
        cases.append({'id': cid, 'dsl': dsl, 'hex': data.hex().upper(),
                      'tokens': O.tokens_to_compact(toks), 'warnings': exp_warn,
                      'view': view, 'canonical': O.render_canonical(toks, dec), 'notes': note})
    return cases


def build_validation(spec, dec, tt, codec):
    cases = []
    for cid, o_dsl, t_dsl, errs, order, ct, note in VALIDATION:
        o, t = O.dsl_bytes(o_dsl), O.dsl_bytes(t_dsl)
        e, w = O.validate(o, t, spec, dec)
        assert sorted(e) == sorted(errs), f'{cid}: erros {sorted(e)} != {errs}'
        assert w == order, f'{cid}: order_warning {w} != {order}'
        ct_errs, _ = tt.check_tags(codec.decode(o), codec.decode(t))
        observed_ct = 'detects' if ct_errs else 'blind'
        if ct is not None:
            assert observed_ct == ct, f'{cid}: check_tags {observed_ct} != {ct}'
        cases.append({'id': cid, 'original_dsl': o_dsl, 'translated_dsl': t_dsl,
                      'original_hex': o.hex().upper(), 'translated_hex': t.hex().upper(),
                      'errors': errs, 'order_warning': order, 'check_tags': ct, 'notes': note})
    return cases


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--rom', required=True)
    ap.add_argument('--root', default=str(HERE.parent.parent))
    args = ap.parse_args()
    root, rom_path = Path(args.root), Path(args.rom)

    tt, profile, prof_path, rom, codec, msgs, meta = load_project(root, rom_path)
    crc = f'{zlib.crc32(rom) & 0xFFFFFFFF:08X}'
    slots = profile.slot_names
    dec, enc = codec.dec, codec.enc
    print(f'ROM CRC32 {crc}  mensagens {len(msgs):,}  slots {slots}')

    # 1) perfil de teste
    n, params = bootstrap_counts(msgs)
    tf = build_text_format(n, params)
    prof = json.loads(prof_path.read_text(encoding='utf-8'))
    prof['name'] = prof.get('name', 'mario_luigi_ss') + '_textformat_test'
    prof['_fixture_note'] = ('Perfil de TESTE: cópia do perfil real + seção text_format (SPEC §12). '
                             'Não é o perfil de produção; o perfil real não foi alterado.')
    prof['text_format'] = tf
    dump(HERE / 'profile_textformat_test.json', prof)
    spec = O.spec_from_profile(prof)

    # 2) censo (golden) + passe completo do oráculo
    census = O.compute_census(msgs, slots, spec, dec)
    assert census['tokens_by_kind'].get('unknown', 0) == 0
    assert census['tokenization_warnings'] == {}, census['tokenization_warnings']
    meta_c = {'rom_crc32': crc, 'rom_size': len(rom), 'profile': prof['name'],
              'note': 'Contagens medidas na ROM pelo oráculo (tests/fixtures/fixture_oracle.py).'}
    dump(HERE / 'census_expected.json', {'_meta': meta_c, **census})

    # 3) mensagens reais mínimas
    cases, universe = select_real_cases(msgs, meta, slots, spec, dec)
    dump(HERE / 'messages_real.json', {
        '_meta': {'rom_crc32': crc, 'profile': prof['name'], 'tbl': 'minha.tbl (snapshot)',
                  'selection': 'cobertura gulosa: mensagens mais curtas que cobrem todos os '
                               'comandos, argumentos, glifos e padrões observados',
                  'n_features': len(universe),
                  'note': 'Mensagens completas (sem terminador) extraídas da ROM, em quantidade '
                          'mínima, apenas para teste.'},
        'cases': cases})

    # 4) casos sintéticos e de validação
    dump(HERE / 'messages_synthetic.json', {
        '_meta': {'warnings_note': ("`warnings` lista os avisos de tokenização definidos pela "
                                    "especificação: arg_nao_observado (T7, Q2/Q4), truncated (T9), "
                                    "cabecalho_ausente (T10, Q3). Nenhum caso deixa avisos em aberto."),
                  'kinds': 'H=header C=command U=unknown L=lone_ff X=truncated T=text R=raw'},
        'cases': build_synthetic(spec, dec, enc)})
    dump(HERE / 'validation_cases.json', {
        '_meta': {'errors_note': 'V-E1/V-E2 (SPEC §11). `w2_cases`: V-W2 avaliado SOMENTE na tradução (decisão Q1).',
                  'check_tags_note': ("`check_tags` = comportamento do check_tags ATUAL (código existente, "
                                      "caracterização do TD-03); null = não verificado.")},
        'cases': build_validation(spec, dec, tt, codec),
        'w2_cases': build_w2(spec, dec)})

    total = sum(len(bytes.fromhex(c['hex'])) for c in cases)
    print(f'mensagens reais selecionadas: {len(cases)}  ({total:,} bytes no total)')


if __name__ == '__main__':
    main()
