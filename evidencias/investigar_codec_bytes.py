#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
investigar_codec_bytes.py — censo SOMENTE LEITURA dos bytes das mensagens da tabela.

Não modifica a ROM nem nenhum arquivo gba_*.py (apenas IMPORTA gba_table_text
para usar o mesmo perfil, a mesma leitura da tabela e o mesmo Codec do
--verify; rode na pasta do projeto).

NÃO assume que todo "FF xx" é comando: mede o que vem depois de cada FF,
compara as ocorrências entre os 5 idiomas e simula o efeito de regras
alternativas, deixando a decisão para o leitor.

Uso:
    python investigar_codec_bytes.py ROM.gba --profile profiles/mario_luigi_ss.json
    python investigar_codec_bytes.py ROM.gba --profile profiles/mario_luigi_ss.json \\
        --tbl SUA.tbl --saida censo_codec.txt

Sem --tbl só roda o codec ASCII; com --tbl compara os dois ("sem" x "com" .tbl).

Convenções
  * "mensagem" = bytes do destino até o primeiro terminador, SEM o terminador.
  * Cada byte FF é uma ocorrência; X = byte seguinte, Y = o byte depois de X.
    Se o FF é o último byte da mensagem, X = fim.
  * "texto" = byte mapeado pelo codec de referência (com .tbl se dada, senão ASCII);
    "raw" = qualquer outro byte.
  * A coluna Latin-1 é só REFERÊNCIA (hipótese), nunca usada como verdade.
"""

import argparse
import os
import sys
import zlib
from collections import Counter, defaultdict

import gba_table_text as tt

FF = 0xFF
TOP_DEFAULT = 30
EXAMPLES_DEFAULT = 3
# limiares usados só para o rótulo OBSERVACIONAL do parâmetro de cada FF xx
FREE_SHARE = 0.90          # Y é fim/FF/texto em >= 90% -> "sem parâmetro aparente"
PARAM_SHARE = 0.90         # Y é controle/alto/outro em >= 90% -> "parâmetro aparente"

PT_LOWER = 'áàâãéêíóôõúçü'
PT_UPPER = 'ÁÀÂÃÉÊÍÓÔÕÚÇÜ'
PT_ASCII_PUNCT = '.,;:!?\'"()-/%&+*=#@_'
PT_TYPO = '«»…–—º°'          # tipografia opcional (nem todas existem em Latin-1)


# ============================================================ helpers de formato

def hx(b):
    return '--' if b is None else f'{b:02X}'


def latin1_ref(v):
    """Caractere Latin-1 só para REFERÊNCIA visual."""
    if 0x20 <= v <= 0x7E or 0xA1 <= v <= 0xFF:
        return chr(v)
    return 'nbsp' if v == 0xA0 else '·'


def pct(a, b):
    return f'{100.0 * a / b:5.1f}%' if b else '  n/a '


def render(data, codec, i0, i1, mark=None):
    """Texto legível de data[i0:i1]; bytes não-texto como {HH}; mark=(i, j) entre [[ ]]."""
    out = []
    for i in range(max(0, i0), min(len(data), i1)):
        if mark and i == mark[0]:
            out.append('[[')
        b = data[i]
        s = codec.dec.get(b)
        out.append(s if s is not None else '{%02X}' % b)
        if mark and i == mark[1]:
            out.append(']]')
    return ''.join(out)


def char_cls(y, codec):
    """Classe do byte Y (o que vem depois de FF X) sob o codec de referência."""
    if y is None:
        return 'fim'
    if y == FF:
        return 'FF'
    if y in codec.dec:
        return 'texto'
    if y < 0x20:
        return 'ctrl'
    if y >= 0x80:
        return 'alto'
    return 'outro'


# ============================================================ carga das mensagens

def load_messages(rom, profile):
    """{(registro, índice_do_slot): bytes} para todos os slots, via gba_table_text."""
    table = tt.Table(rom, profile)
    entries, problems = tt.extract_entries(rom, profile, tt.Codec.ascii(), table, slots=['all'])
    msgs = {}
    for e in entries:
        si = profile.slot_index(e['slot'])
        data = bytes.fromhex(e['original_hex'])
        for rec in e['records']:
            msgs[(rec, si)] = data
    return table, msgs, problems


# ============================================================ medições

def kinds(codec, data, escape=False):
    """Lista de bool 'é texto' por byte; com escape, FF e o byte seguinte são sempre raw."""
    dec = codec.dec
    k = [b in dec for b in data]
    if escape:
        for i, b in enumerate(data):
            if b == FF:
                k[i] = False
                if i + 1 < len(data):
                    k[i + 1] = False
    return k


def raw_runs(data, k):
    runs, cur = [], bytearray()
    for b, is_text in zip(data, k):
        if is_text:
            if cur:
                runs.append(bytes(cur).hex().upper())
                cur = bytearray()
        else:
            cur.append(b)
    if cur:
        runs.append(bytes(cur).hex().upper())
    return runs


def summarize_codec(msgs, codec, escape=False):
    """Métricas de um codec (opcionalmente com a regra 'FF + próximo byte opaco')."""
    runs = Counter()
    n_parts = text_chars = raw_bytes = no_raw = 0
    for data in msgs.values():
        k = kinds(codec, data, escape)
        r = raw_runs(data, k)
        runs.update(r)
        n_parts += len(r)
        text_chars += sum(k)
        raw_bytes += len(data) - sum(k)
        if not r:
            no_raw += 1
    return {'runs': runs, 'raw_parts': n_parts, 'text_chars': text_chars,
            'raw_bytes': raw_bytes, 'msgs_without_raw': no_raw}


def census(msgs, profile, ref, examples):
    """Contagens de bytes, de FF X / FF X Y e paridade entre idiomas (independente de codec)."""
    ns = len(profile.slots)
    c = {
        'byte_all': Counter(), 'byte_lang': [Counter() for _ in range(ns)],
        'ff_total': 0, 'ff_end': 0,
        'after': Counter(), 'after_lang': [Counter() for _ in range(ns)],
        'pair': Counter(),                       # (X, Y)
        'y_cls': defaultdict(Counter), 'y_val': defaultdict(Counter),
        'examples': defaultdict(list),
        'seq': defaultdict(lambda: [None] * ns),
        'total_bytes': 0,
    }
    for (rec, si), data in sorted(msgs.items()):
        c['byte_all'].update(data)
        c['byte_lang'][si].update(data)
        c['total_bytes'] += len(data)
        ops = []
        n = len(data)
        for i, b in enumerate(data):
            if b != FF:
                continue
            c['ff_total'] += 1
            x = data[i + 1] if i + 1 < n else None
            y = data[i + 2] if i + 2 < n else None
            ops.append(-1 if x is None else x)
            if x is None:
                c['ff_end'] += 1
                continue
            c['after'][x] += 1
            c['after_lang'][si][x] += 1
            c['pair'][(x, y)] += 1
            c['y_cls'][x][char_cls(y, ref)] += 1
            c['y_val'][x][y] += 1
            if len(c['examples'][x]) < examples:
                c['examples'][x].append((rec, si, i))
        c['seq'][rec][si] = ops
    return c


def parity(c, ns):
    """Compara, por registro, as ocorrências de FF X entre os idiomas."""
    per_x_n, per_x_eq = Counter(), Counter()
    ordered_eq = multiset_eq = total = 0
    pair_vs_first = [0] * ns
    for rec, seqs in c['seq'].items():
        if any(s is None for s in seqs):
            continue
        total += 1
        cs = [Counter(s) for s in seqs]
        for x in set().union(*[set(cc) for cc in cs]):
            per_x_n[x] += 1
            if all(cc[x] == cs[0][x] for cc in cs):
                per_x_eq[x] += 1
        ordered_eq += all(s == seqs[0] for s in seqs)
        multiset_eq += all(cc == cs[0] for cc in cs)
        for si in range(ns):
            pair_vs_first[si] += seqs[si] == seqs[0]
    return {'records': total, 'ordered_eq': ordered_eq, 'multiset_eq': multiset_eq,
            'per_x_n': per_x_n, 'per_x_eq': per_x_eq, 'vs_first': pair_vs_first}


def high_byte_usage(msgs, codec, ns):
    """Para cada byte >= 0x80: quantas vezes é texto/raw e o contexto dos raw."""
    dec = codec.dec
    res = defaultdict(lambda: {'text': 0, 'raw': 0, 'after_ff': 0, 'isolated': 0, 'other': 0})
    for data in msgs.values():
        n = len(data)
        for i, b in enumerate(data):
            if b < 0x80:
                continue
            r = res[b]
            if b in dec:
                r['text'] += 1
                continue
            r['raw'] += 1
            prev = data[i - 1] if i > 0 else None
            nxt = data[i + 1] if i + 1 < n else None
            if prev == FF:
                r['after_ff'] += 1
            elif prev is not None and nxt is not None and prev in dec and nxt in dec:
                r['isolated'] += 1
            else:
                r['other'] += 1
    return res


def param_hint(cls, yval, n):
    """Rótulo OBSERVACIONAL (não é prova) do que costuma vir depois de FF X."""
    free = cls['fim'] + cls['FF'] + cls['texto']
    nontext = cls['ctrl'] + cls['alto'] + cls['outro']
    if n and free >= FREE_SHARE * n:
        return 'Y é texto/FF/fim: sem parâmetro aparente'
    if n and nontext >= PARAM_SHARE * n:
        common = [y for y, k in yval.items() if y is not None and k >= 0.02 * n]
        if len(common) <= 6:
            return 'Y não é texto: parâmetro aparente (valores ' + ','.join(hx(y) for y in sorted(common)) + ')'
        return 'Y não é texto: parâmetro aparente (valores variados)'
    return 'misto'


# ============================================================ relatório

def build_report(rom, profile, table, msgs, problems, codec_a, codec_b, rom_name,
                 top=TOP_DEFAULT, examples=EXAMPLES_DEFAULT):
    ns = len(profile.slots)
    names = profile.slot_names
    ref = codec_b or codec_a
    ref_label = f'com .tbl ({codec_b.name})' if codec_b else 'ASCII (sem .tbl)'
    c = census(msgs, profile, ref, examples)
    par = parity(c, ns)
    L = []
    W = L.append

    def head(t):
        W('')
        W('=' * 100)
        W(t)
        W('=' * 100)

    # ------------------------------------------------------------------ 1
    head('1. CABEÇALHO')
    W(f'  ROM      : {rom_name}   {len(rom):,} bytes   CRC32 {zlib.crc32(bytes(rom)) & 0xFFFFFFFF:08X}')
    W(f'  perfil   : {profile.name}   terminador {profile.terminator.hex().upper()}   slots: {", ".join(names)}')
    W(f'  mensagens: {len(msgs)} (registro, idioma)   registros na tabela: {table.count}   '
      f'bytes de mensagem (sem terminador): {c["total_bytes"]:,}')
    if problems:
        W(f'  [AVISO] {len(problems)} problema(s) na extração (ponteiro inválido / sem terminador)')
    W(f'  codec de referência para "texto" x "raw": {ref_label}')
    if codec_b:
        for n in codec_b.notes:
            W(f'  [codec .tbl] {n}')
    else:
        W('  (sem --tbl: as comparações "com .tbl" foram puladas)')
    W('  Medido: nada nesta lista é interpretação; rótulos "aparente" são observações.')

    # ------------------------------------------------------------------ 2
    head('2. BYTES 0x80-0xFF NAS MENSAGENS (independente de codec) e como cada codec os decodifica')
    usage = high_byte_usage(msgs, ref, ns)
    mapped_high = sorted(b for b in (codec_b.dec if codec_b else {}) if b >= 0x80)
    shown = sorted((set(b for b in c['byte_all'] if b >= 0x80) | set(mapped_high)) - {FF})
    W(f'  codec: {ref_label}.   "Latin-1" é só referência (hipótese).   raw: após-FF / isolado entre texto / outro')
    W('  (o byte 0xFF não entra nesta tabela: é medido na seção 4)')
    W(f'  {"byte":>4} {"Lat1":>4} {".tbl":>5} {"total":>7}  ' + ' '.join(f'{n[:3]:>6}' for n in names)
      + f'  {"texto":>6} {"raw":>6}  {"após-FF":>7} {"isolado":>7} {"outro":>6}')
    for v in shown:
        tchar = codec_b.dec.get(v) if codec_b else None
        u = usage.get(v, {'text': 0, 'raw': 0, 'after_ff': 0, 'isolated': 0, 'other': 0})
        W(f'  {hx(v):>4} {latin1_ref(v):>4} {(tchar if tchar is not None else "-"):>5} {c["byte_all"][v]:>7}  '
          + ' '.join(f'{c["byte_lang"][si][v]:>6}' for si in range(ns))
          + f'  {u["text"]:>6} {u["raw"]:>6}  {u["after_ff"]:>7} {u["isolated"]:>7} {u["other"]:>6}')
    used_high = [v for v in c['byte_all'] if v >= 0x80 and v != FF]
    W(f'  bytes >= 0x80 distintos usados nas mensagens: {len(used_high)}   '
      f'ocorrências: {sum(c["byte_all"][v] for v in used_high):,}')
    if codec_b:
        unused = [v for v in mapped_high if c['byte_all'][v] == 0]
        unmapped = sorted(v for v in used_high if v not in codec_b.dec)
        W(f'  mapeados na .tbl e NUNCA usados nas mensagens: '
          + (' '.join(f'{hx(v)}={codec_b.dec[v]}' for v in unused) or '-'))
        W(f'  usados nas mensagens e NÃO mapeados (viram raw): '
          + (' '.join(f'{hx(v)}({c["byte_all"][v]})' for v in unmapped) or '-'))
        agree = diff = 0
        mism = []
        for v in used_high:
            if v >= 0xA0 and v in codec_b.dec:
                if codec_b.dec[v] == chr(v):
                    agree += 1
                else:
                    diff += 1
                    mism.append(f'{hx(v)}={codec_b.dec[v]!r}')
        W(f'  concordância .tbl x Latin-1 nos bytes >= 0xA0 usados: {agree} iguais, {diff} diferentes'
          + (' (' + ', '.join(mism[:12]) + ')' if mism else ''))

    # ------------------------------------------------------------------ 3
    head('3. COMPARAÇÃO "SEM .tbl" x "COM .tbl" (e com a regra FF opaco, só simulada aqui)')
    cases = [('ASCII (sem .tbl)', summarize_codec(msgs, codec_a)),
             ('ASCII + FF opaco (simulação)', summarize_codec(msgs, codec_a, True))]
    if codec_b:
        cases += [(f'.tbl', summarize_codec(msgs, codec_b)),
                  ('.tbl + FF opaco (simulação)', summarize_codec(msgs, codec_b, True))]
    W(f'  {"codec":<30} {"partes raw":>11} {"bytes raw":>10} {"chars texto":>12} {"msgs sem raw":>13}')
    for name, s in cases:
        W(f'  {name:<30} {s["raw_parts"]:>11,} {s["raw_bytes"]:>10,} {s["text_chars"]:>12,} '
          f'{s["msgs_without_raw"]:>13,}')
    for name, s in cases:
        W(f'  sequências raw mais frequentes — {name}:')
        W('     ' + ', '.join(f'{h}:{k}' for h, k in s['runs'].most_common(12)))
    if codec_b:
        s0, s1 = cases[0][1], cases[2][1]
        W(f'  a .tbl transforma {s0["raw_bytes"] - s1["raw_bytes"]:,} bytes raw em texto '
          f'({s0["raw_parts"] - s1["raw_parts"]:,} partes raw a menos)')

    # ------------------------------------------------------------------ 4
    head('4. O QUE VEM DEPOIS DE CADA FF (X = byte seguinte, Y = byte depois de X)')
    ff = c['ff_total']
    W(f'  bytes FF nas mensagens: {ff:,}   ({ff / max(1, len(msgs)):.2f} por mensagem)   '
      f'FF como ÚLTIMO byte da mensagem: {c["ff_end"]}')
    W(f'  (o terminador {profile.terminator.hex().upper()} fica fora das mensagens e não é contado)')
    W(f'  classes de X sob o codec {ref_label}: ' + _x_class_summary(c, ref))
    W(f'  {"X":>3} {"ASCII":>5} {"tbl":>4} {"n":>7} {"%FF":>6}  '
      + ' '.join(f'{n[:3]:>6}' for n in names)
      + f'  {"paridade":>9}  {"Y: fim/FF/texto/ctrl/alto/outro (%)":<40} observação')
    for x, n in c['after'].most_common(top):
        cls, yv = c['y_cls'][x], c['y_val'][x]
        parity_txt = (pct(par['per_x_eq'][x], par['per_x_n'][x]) if par['per_x_n'][x] else '  n/a ')
        dist = '/'.join(f'{100 * cls[k] // max(1, n):>3}' for k in ('fim', 'FF', 'texto', 'ctrl', 'alto', 'outro'))
        W(f'  {hx(x):>3} {latin1_ref(x) if 0x20 <= x <= 0x7E else "·":>5} '
          f'{(codec_b.dec.get(x) if codec_b and x in codec_b.dec else "-"):>4} {n:>7} {pct(n, ff):>6}  '
          + ' '.join(f'{c["after_lang"][si][x]:>6}' for si in range(ns))
          + f'  {parity_txt:>9}  {dist:<40} {param_hint(cls, yv, n)}')
    if len(c['after']) > top:
        W(f'  ... (+{len(c["after"]) - top} valores de X menos frequentes)')
    W(f'  X distintos: {len(c["after"])}')

    # ------------------------------------------------------------------ 5
    head('5. SEQUÊNCIAS FF RECORRENTES E PARIDADE ENTRE OS IDIOMAS')
    grouped = Counter()
    for (x, y), n in c['pair'].items():
        if y is None:
            ylab = '--'
        elif y == FF:
            ylab = 'FF'
        elif y in ref.dec:
            ylab = '<texto>'
        else:
            ylab = hx(y)
        grouped[(x, ylab)] += n
    W('  FF X Y mais frequentes (Y de texto agrupado como <texto>; Y=-- quando FF X termina a mensagem):')
    for (x, ylab), n in grouped.most_common(top):
        W(f'     FF {hx(x)} {ylab:<8} {n:>7}  ({pct(n, ff).strip()} dos FF)')
    W('')
    W('  Paridade entre idiomas (registros em que todos os 5 idiomas existem):')
    W(f'     registros comparados                                      : {par["records"]}')
    W(f'     mesma sequência ORDENADA de X nos 5 idiomas               : {par["ordered_eq"]} '
      f'({pct(par["ordered_eq"], par["records"]).strip()})')
    W(f'     mesmo MULTICONJUNTO de X nos 5 idiomas                    : {par["multiset_eq"]} '
      f'({pct(par["multiset_eq"], par["records"]).strip()})')
    W(f'     sequência ordenada igual à de {names[0]}, por idioma        : '
      + ', '.join(f'{names[si]}={pct(par["vs_first"][si], par["records"]).strip()}' for si in range(1, ns)))
    W('     (se FF X fosse texto específico de cada língua, a paridade seria baixa; se for estrutura,')
    W('      tende a ser alta. Linhas de paridade por X estão na tabela da seção 4.)')

    # ------------------------------------------------------------------ 6
    head('6. RISCO DE CONFUNDIR FF X COM TEXTO (X mapeado como caractere sob o codec de referência)')
    risky = [(x, n) for x, n in c['after'].most_common() if x in ref.dec]
    tot_risky = sum(n for _, n in risky)
    W(f'  FF seguidos de byte que o codec trata como TEXTO: {tot_risky:,} de {ff:,} '
      f'({pct(tot_risky, ff).strip()}); X distintos: {len(risky)}')
    W(f'  {"X":>3} {"char":>5} {"após FF":>8} {"como texto*":>12} {"paridade":>9}   exemplos (FF X entre [[ ]])')
    W('  * ocorrências do mesmo byte que NÃO vêm logo depois de um FF')
    for x, n in risky[:top]:
        as_text = c['byte_all'][x] - n
        W(f'  {hx(x):>3} {ref.dec[x]!r:>5} {n:>8} {as_text:>12} '
          f'{(pct(par["per_x_eq"][x], par["per_x_n"][x]) if par["per_x_n"][x] else "  n/a "):>9}')
        for rec, si, i in c['examples'][x]:
            data = msgs[(rec, si)]
            W(f'        #{rec} {names[si][:3]}: {render(data, ref, i - 10, i + 16, (i, i + 1))}')
    if len(risky) > top:
        W(f'  ... (+{len(risky) - top} X menos frequentes)')

    # ------------------------------------------------------------------ 7
    head('7. SIMULAÇÃO DA REGRA "FF + PRÓXIMO BYTE SEMPRE OPACO" (nada é alterado no projeto)')
    absorbed = Counter()
    changed = 0
    for data in msgs.values():
        k0, k1 = kinds(ref, data), kinds(ref, data, True)
        if k0 != k1:
            changed += 1
        for i, (a, b) in enumerate(zip(k0, k1)):
            if a and not b and data[i] != FF:
                absorbed[data[i]] += 1
    W(f'  mensagens cujo particionamento texto/raw mudaria: {changed:,} de {len(msgs):,} '
      f'({pct(changed, len(msgs)).strip()})')
    W(f'  caracteres de texto que passariam a raw (absorvidos como parte de FF X): {sum(absorbed.values()):,}')
    W('     ' + (', '.join(f'{hx(x)}={ref.dec[x]!r}:{n}' for x, n in absorbed.most_common(top)) or '-'))
    W('  Interpretação possível (a decidir por você): se esses caracteres são sempre opcode de comando,')
    W('  a regra os protege; se alguma parte for texto legítimo (ex.: letra que começa uma palavra), a')
    W('  regra a esconderia do tradutor. Use a paridade (seção 4/6) e os exemplos como evidência.')

    # ------------------------------------------------------------------ 8
    head('8. COBERTURA DO PORTUGUÊS')
    W(f'  codec de referência: {ref_label}')
    W('  Para cada caractere: byte na .tbl (se houver) e quantas vezes esse byte é usado nas mensagens;')
    W('  Latin-1 = byte de REFERÊNCIA (ord do caractere), útil para ver se o jogo usa o glifo.')
    W(f'  {"car":>4} {"Lat1":>5} {".tbl":>5} {"usos(.tbl)":>11} {"usos(Lat1)":>11}   situação')
    status_groups = defaultdict(list)
    for group, chars in (('minúsculas acentuadas', PT_LOWER), ('MAIÚSCULAS acentuadas', PT_UPPER)):
        W(f'  -- {group}')
        for ch in chars:
            lat = ord(ch) if ord(ch) < 256 else None
            tb = codec_b.enc.get(ch) if codec_b else None
            u_tb = c['byte_all'][tb] if tb is not None else 0
            u_lat = c['byte_all'][lat] if lat is not None else 0
            if codec_b:
                if tb is not None:
                    st = f'NA .tbl; usado no jogo ({u_tb}x)' if u_tb else 'NA .tbl; nunca usado nas mensagens'
                    key = 'ok' if u_tb else 'mapeado_sem_uso'
                elif u_lat:
                    st = f'FORA da .tbl; byte Latin-1 usado {u_lat}x (glifo não mapeado?)'
                    key = 'fora_com_uso'
                else:
                    st = 'FORA da .tbl; byte Latin-1 também não usado'
                    key = 'fora_sem_uso'
            else:
                st = f'byte Latin-1 usado {u_lat}x' if u_lat else 'byte Latin-1 NÃO usado nas mensagens'
                key = 'ok' if u_lat else 'fora_sem_uso'
            status_groups[key].append(ch)
            W(f'  {ch:>4} {hx(lat) if lat is not None else "--":>5} {hx(tb) if tb is not None else "-":>5} '
              f'{u_tb:>11} {u_lat:>11}   {st}')
    ascii_needed = ''.join(chr(b) for b in range(0x41, 0x5B)) + ''.join(chr(b) for b in range(0x61, 0x7B)) \
        + '0123456789 ' + PT_ASCII_PUNCT
    miss_ascii = [ch for ch in ascii_needed if ch not in ref.enc]
    W(f'  -- ASCII necessário (letras, dígitos, espaço, pontuação comum) AUSENTE do codec: '
      + (' '.join(repr(ch) for ch in miss_ascii) or 'nenhum'))
    typo = []
    for ch in PT_TYPO:
        tb = codec_b.enc.get(ch) if codec_b else None
        typo.append(f'{ch}:{"NA .tbl " + hx(tb) if tb is not None else "fora"}')
    W('  -- tipografia opcional: ' + ', '.join(typo))
    if codec_b:
        pt_all = set(PT_LOWER + PT_UPPER + ascii_needed + PT_TYPO)
        extra = sorted((v, ch) for v, ch in codec_b.dec.items() if ch not in pt_all and v >= 0x80)
        W('  -- caracteres >= 0x80 da .tbl que o português NÃO usa: '
          + (' '.join(f'{hx(v)}={ch}' for v, ch in extra) or 'nenhum'))

    # ------------------------------------------------------------------ 9
    head('9. RESUMO (somente fatos medidos)')
    W(f'  mensagens: {len(msgs)}   bytes FF: {ff:,}   FF finais: {c["ff_end"]}   X distintos: {len(c["after"])}')
    W(f'  FF seguidos de texto ({ref_label}): {tot_risky:,} ({pct(tot_risky, ff).strip()}) em '
      f'{len(risky)} valores distintos de X')
    W(f'  paridade ordenada de X entre os 5 idiomas: {pct(par["ordered_eq"], par["records"]).strip()} dos registros')
    W(f'  bytes >= 0x80 usados: {len(used_high)} distintos')
    if codec_b:
        W('  português — OK (na .tbl e usados): ' + (''.join(status_groups['ok']) or '-'))
        W('  português — na .tbl, nunca usados: ' + (''.join(status_groups['mapeado_sem_uso']) or '-'))
        W('  português — FORA da .tbl, byte Latin-1 usado: ' + (''.join(status_groups['fora_com_uso']) or '-'))
        W('  português — FORA da .tbl, byte Latin-1 não usado: ' + (''.join(status_groups['fora_sem_uso']) or '-'))
    else:
        W('  português — byte Latin-1 usado: ' + (''.join(status_groups['ok']) or '-'))
        W('  português — byte Latin-1 NÃO usado: ' + (''.join(status_groups['fora_sem_uso']) or '-'))
    return L


def _x_class_summary(c, ref):
    cnt = Counter()
    for x, n in c['after'].items():
        if x == FF:
            cnt['FF'] += n
        elif x in ref.dec:
            cnt['texto'] += n
        elif x < 0x20:
            cnt['controle <0x20'] += n
        elif x >= 0x80:
            cnt['alto >=0x80 (não texto)'] += n
        else:
            cnt['outro'] += n
    tot = sum(cnt.values())
    return ', '.join(f'{k}: {v:,} ({100 * v / max(1, tot):.1f}%)' for k, v in cnt.most_common())


# ============================================================ main

def main():
    ap = argparse.ArgumentParser(
        description='Censo somente leitura de bytes/codec/FF xx nas mensagens da tabela.',
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument('rom')
    ap.add_argument('--profile', required=True, help='perfil do jogo (profiles/*.json)')
    ap.add_argument('--tbl', default=None, help='.tbl para comparar "sem" x "com" .tbl')
    ap.add_argument('--saida', default='censo_codec.txt', help='relatório (padrão censo_codec.txt)')
    ap.add_argument('--top', type=int, default=TOP_DEFAULT, help='tamanho das listas (padrão 30)')
    ap.add_argument('--exemplos', type=int, default=EXAMPLES_DEFAULT,
                    help='exemplos de contexto por X (padrão 3)')
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
    try:
        profile = tt.load_profile(args.profile)
        rom = tt.read_rom(args.rom)
        codec_a = tt.Codec.ascii()
        codec_b = tt.Codec.from_tbl(args.tbl) if args.tbl else None
        table, msgs, problems = load_messages(rom, profile)
    except tt.TableTextError as e:
        print(f'Erro: {e}')
        return 1
    if not msgs:
        print('Nenhuma mensagem extraída: confira o perfil e a ROM.')
        return 1
    report = build_report(rom, profile, table, msgs, problems, codec_a, codec_b,
                          args.rom, max(1, args.top), max(0, args.exemplos))
    try:
        with open(args.saida, 'w', encoding='utf-8') as f:
            f.write('\n'.join(report) + '\n')
    except OSError as e:
        print(f'Falha ao gravar {args.saida}: {e}')
        return 1
    a = next(i for i, l in enumerate(report) if l.startswith('9. RESUMO')) - 1
    print('\n'.join(report[a:]))
    print(f'\nRelatório completo gravado em: {args.saida}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
