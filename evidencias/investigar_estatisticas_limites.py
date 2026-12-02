#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
investigar_estatisticas_limites.py — validação estatística da tabela inteira.

SOMENTE LEITURA: não modifica a ROM, não importa nem altera gba_*.py, usa só a
biblioteca padrão. Não interpreta comandos FF xx: apenas procura a sequência de
bytes FF 0A 00 e mede distâncias. Os valores abaixo são específicos do caso de
estudo Mario & Luigi: Superstar Saga (Europe) e existem somente neste script.

Tabela: base 0x4EA614, stride 0x14, cinco ponteiros por registro:
    +00 English  +04 French  +08 German  +0C Italian  +10 Spanish

Uso:
    python investigar_estatisticas_limites.py "arquivo.gba"
    python investigar_estatisticas_limites.py "arquivo.gba" --saida estatisticas_limites.txt
    python investigar_estatisticas_limites.py "arquivo.gba" --total 2387 --topo 20

A extensão da tabela é MEDIDA (registros consecutivos com os 5 ponteiros válidos
a partir da base). O valor esperado (2387) só é conferido e avisado; use --total
para forçar outro número de registros.

DEFINIÇÕES (todas repetidas no relatório)
  destino            ponteiro GBA do slot convertido em offset ROM
  próximo destino    ponteiro da MESMA coluna no registro seguinte
  FF0A00 do registro primeiro FF 0A 00 que COMEÇA em ou depois do destino
                     (busca limitada a 1 MiB a partir do destino)
  tamanho_do_intervalo   = próximo_destino - destino
  tamanho_ate_terminador = fim_do_FF0A00 - destino        (inclui os 3 bytes)
  padding                = próximo_destino - fim_do_FF0A00
  contagem no intervalo  = nº de FF 0A 00 inteiramente dentro de [destino, próximo)
  "outro destino"        = ponteiro de qualquer OUTRO registro/slot, com valor
                           estritamente dentro do intervalo considerado
"""

import argparse
import bisect
import sys
import zlib
from collections import Counter, defaultdict

GBA_BASE = 0x08000000
TABLE_BASE = 0x4EA614
STRIDE = 0x14
LANGS = [('English', 0x00), ('French', 0x04), ('German', 0x08),
         ('Italian', 0x0C), ('Spanish', 0x10)]
NL = len(LANGS)
PAT = b'\xFF\x0A\x00'
EXPECTED_DEFAULT = 2387
SEARCH_CAP = 1 << 20          # máx. de bytes varridos por busca/contagem
PAD_CLASS_CAP = 1 << 16       # padding maior que isso não tem o conteúdo classificado
EXTENT_CAP = 1_000_000

# peso de cada anomalia (score do ranking "mais estranhos"); 0 = apenas informativa
WEIGHTS = {
    'DEST_INVALIDO': 1000,
    'SEM_FF0A00': 100,
    'FF_ATRAVESSA_PROX': 90,
    'FF_ATRAVESSA_DESTINO': 90,
    'DEST_DENTRO_DA_MENSAGEM': 80,
    'MULTI_FF0A00': 70,
    'INTERVALO_NAO_POSITIVO': 60,
    'PADDING_NEGATIVO': 60,
    'INTERVALO_GIGANTE': 40,
    'DEST_DUPLICADO': 30,
    'PADDING_COM_DADOS': 20,
    'OUTRO_DEST_NO_INTERVALO': 0,     # informativo
    'MENSAGEM_VAZIA': 0,              # informativo
    'SEM_PROXIMO': 0,                 # informativo (último registro)
}
FLAG_DESC = {
    'DEST_INVALIDO': 'ponteiro não aponta para dentro da ROM',
    'SEM_FF0A00': 'nenhum FF 0A 00 dentro de [destino, próximo destino)',
    'FF_ATRAVESSA_PROX': 'um FF 0A 00 começa antes e termina depois do próximo destino',
    'FF_ATRAVESSA_DESTINO': 'um FF 0A 00 começa antes e termina depois do destino',
    'DEST_DENTRO_DA_MENSAGEM': 'outro ponteiro aponta para dentro de [destino, fim do FF0A00)',
    'MULTI_FF0A00': 'mais de um FF 0A 00 dentro de [destino, próximo destino)',
    'INTERVALO_NAO_POSITIVO': 'próximo destino <= destino',
    'PADDING_NEGATIVO': 'fim do FF0A00 passa do próximo destino (padding < 0)',
    'INTERVALO_GIGANTE': 'intervalo maior que o limite de busca (1 MiB)',
    'DEST_DUPLICADO': 'outro registro/slot tem exatamente o mesmo destino',
    'PADDING_COM_DADOS': 'padding > 0 com bytes diferentes de 00 e de FF',
    'OUTRO_DEST_NO_INTERVALO': '(info) outro ponteiro cai em (destino, próximo destino)',
    'MENSAGEM_VAZIA': '(info) o destino já começa com FF 0A 00',
    'SEM_PROXIMO': '(info) último registro: sem próximo destino',
}
FLAG_ORDER = list(WEIGHTS)


# ------------------------------------------------------------------ helpers

def hx(v):
    return '-' if v is None else f'0x{v:06X}'


def rec_addr(i, slot_off):
    return TABLE_BASE + i * STRIDE + slot_off


def read_raw(rom, off):
    if off < 0 or off + 4 > len(rom):
        return None
    return int.from_bytes(rom[off:off + 4], 'little')


def to_dest(rom, raw):
    if raw is None or raw < GBA_BASE or raw >= GBA_BASE + len(rom):
        return None
    return raw - GBA_BASE


def pct(a, b):
    return f'{100.0 * a / b:5.1f}%' if b else '  n/a '


def percentile(sorted_vals, q):
    if not sorted_vals:
        return None
    return sorted_vals[int(round((len(sorted_vals) - 1) * q))]


def describe(vals):
    """(min, max, média, mediana, p90, p99) ou None."""
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    med = s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2
    return (s[0], s[-1], sum(s) / n, med, percentile(s, 0.90), percentile(s, 0.99))


def fmt_desc(d, label, indent='    '):
    if d is None:
        return [f'{indent}{label}: (sem dados)']
    mn, mx, mean, med, p90, p99 = d
    return [f'{indent}{label}: min {mn:g}   max {mx:g}   média {mean:.2f}   '
            f'mediana {med:g}   p90 {p90:g}   p99 {p99:g}']


BUCKETS = [('< 0', None, -1), ('0', 0, 0), ('1', 1, 1), ('2', 2, 2), ('3', 3, 3),
           ('4', 4, 4), ('5-8', 5, 8), ('9-16', 9, 16), ('17-64', 17, 64),
           ('65-256', 65, 256), ('> 256', 257, None)]


def bucket_counts(vals):
    res = []
    for name, lo, hi in BUCKETS:
        c = sum(1 for v in vals
                if (lo is None or v >= lo) and (hi is None or v <= hi))
        res.append((name, c))
    return res


def hexs(data):
    return ' '.join(f'{b:02X}' for b in data)


# ------------------------------------------------------------------ tabela

def measure_extent(rom):
    n = 0
    while n < EXTENT_CAP:
        for _, so in LANGS:
            if to_dest(rom, read_raw(rom, rec_addr(n, so))) is None:
                return n
        n += 1
    return n


def load_entries(rom, n):
    entries = []          # lista plana, índice = rec*NL + k
    for i in range(n):
        for k, (lang, so) in enumerate(LANGS):
            paddr = rec_addr(i, so)
            raw = read_raw(rom, paddr)
            entries.append({'rec': i, 'k': k, 'lang': lang, 'paddr': paddr,
                            'raw': raw, 'dest': to_dest(rom, raw), 'flags': []})
    return entries


class Index:
    """Todos os destinos válidos ordenados + mapa destino -> entradas."""

    def __init__(self, entries):
        pairs = sorted((e['dest'], e['rec'], e['k']) for e in entries
                       if e['dest'] is not None)
        self.pairs = pairs
        self.dests = [p[0] for p in pairs]
        self.by_dest = defaultdict(list)
        for d, r, k in pairs:
            self.by_dest[d].append((r, k))

    def strictly_inside(self, lo, hi):
        """Entradas com lo < destino < hi."""
        a = bisect.bisect_right(self.dests, lo)
        b = bisect.bisect_left(self.dests, hi)
        return self.pairs[a:b]


# ------------------------------------------------------------------ análise

def analyze(rom, e, nxt_dest, has_next, idx):
    d = e['dest']
    F = e['flags']
    e.update(next=nxt_dest, ff=None, ff_end=None, msg=None, interval=None,
             padding=None, cnt=None, pad_class=None, foreign_msg=[],
             foreign_int=[], dups=[], imed=False)
    if d is None:
        F.append('DEST_INVALIDO')
        return
    nd = nxt_dest
    if not has_next or nd is None:
        F.append('SEM_PROXIMO')

    ff = rom.find(PAT, d, min(len(rom), d + SEARCH_CAP))
    if ff >= 0:
        e['ff'], e['ff_end'] = ff, ff + 3
        e['msg'] = ff + 3 - d
        if ff == d:
            F.append('MENSAGEM_VAZIA')
    e['imed'] = d >= 3 and rom[d - 3:d] == PAT

    for s in (d - 2, d - 1):                                  # atravessa o destino
        if s >= 0 and rom[s:s + 3] == PAT:
            F.append('FF_ATRAVESSA_DESTINO')
            break

    if nd is not None:
        e['interval'] = nd - d
        if nd <= d:
            F.append('INTERVALO_NAO_POSITIVO')
            if ff < 0:
                F.append('SEM_FF0A00')
        else:
            hi = nd
            if nd - d > SEARCH_CAP:
                F.append('INTERVALO_GIGANTE')
                hi = d + SEARCH_CAP
            e['cnt'] = rom.count(PAT, d, hi)
            if e['cnt'] == 0:
                F.append('SEM_FF0A00')
            elif e['cnt'] > 1:
                F.append('MULTI_FF0A00')
            for s in (nd - 2, nd - 1):                         # atravessa o próximo destino
                if s >= d and rom[s:s + 3] == PAT:
                    F.append('FF_ATRAVESSA_PROX')
                    break
            e['foreign_int'] = [p for p in idx.strictly_inside(d, nd)]
            if e['foreign_int']:
                F.append('OUTRO_DEST_NO_INTERVALO')
        if e['ff_end'] is not None:
            e['padding'] = nd - e['ff_end']
            if e['padding'] < 0:
                F.append('PADDING_NEGATIVO')
            elif 0 < e['padding'] <= PAD_CLASS_CAP:
                chunk = rom[e['ff_end']:nd]
                if not chunk.strip(b'\x00'):
                    e['pad_class'] = 'zeros'
                elif not chunk.strip(b'\xFF'):
                    e['pad_class'] = 'FF'
                else:
                    e['pad_class'] = 'dados'
                    F.append('PADDING_COM_DADOS')
            elif e['padding'] == 0:
                e['pad_class'] = 'nenhum'
            else:
                e['pad_class'] = 'grande'
    elif ff < 0:
        F.append('SEM_FF0A00')

    if e['ff_end'] is not None:
        e['foreign_msg'] = [p for p in idx.strictly_inside(d, e['ff_end'])]
        if e['foreign_msg']:
            F.append('DEST_DENTRO_DA_MENSAGEM')

    me = (e['rec'], e['k'])
    e['dups'] = [x for x in idx.by_dest[d] if x != me]
    if e['dups']:
        F.append('DEST_DUPLICADO')


def score(e):
    return sum(WEIGHTS[f] for f in e['flags'])


def is_normal(e):
    return e['dest'] is not None and score(e) == 0


def is_strict_normal(e):
    return is_normal(e) and 'OUTRO_DEST_NO_INTERVALO' not in e['flags']


# ------------------------------------------------------------------ relatório

def column_overlaps(ents):
    """Sobreposição entre intervalos [destino, próximo) da mesma coluna."""
    iv = sorted((e['dest'], e['next'], e['rec']) for e in ents
                if e['dest'] is not None and e['next'] is not None and e['next'] > e['dest'])
    count, max_end, max_rec, ex = 0, -1, None, []
    for s, en, r in iv:
        if s < max_end:
            count += 1
            if len(ex) < 5:
                ex.append((r, max_rec))
        if en > max_end:
            max_end, max_rec = en, r
    return count, ex


def lang_block(rom, k, ents):
    L = []
    lang = LANGS[k][0]
    valid = [e for e in ents if e['dest'] is not None]
    anal = [e for e in valid if e['next'] is not None]
    L.append('=' * 90)
    L.append(f'IDIOMA: {lang}  (slot +{LANGS[k][1]:02X})')
    L.append('=' * 90)
    L.append(f'  total de registros (ponteiros lidos)      : {len(ents)}')
    L.append(f'  destinos inválidos                        : {len(ents) - len(valid)}')
    L.append(f'  com próximo destino (intervalo analisável): {len(anal)}')
    normal = [e for e in valid if is_normal(e)]
    strict = [e for e in valid if is_strict_normal(e)]
    L.append(f'  registros normais                         : {len(normal)} ({pct(len(normal), len(ents))})'
             '   [sem nenhuma anomalia de peso > 0]')
    L.append(f'  registros normais estritos                : {len(strict)} ({pct(len(strict), len(ents))})'
             '   [normais e sem outro destino em (destino, próximo)]')
    sem = [e for e in valid if 'SEM_FF0A00' in e['flags']]
    multi = [e for e in valid if 'MULTI_FF0A00' in e['flags']]
    L.append(f'  registros SEM FF0A00 no intervalo         : {len(sem)}')
    L.append(f'  registros com MAIS DE UM FF0A00           : {len(multi)}')
    if multi:
        L.append('      distribuição da contagem no intervalo: '
                 + ', '.join(f'{c}x:{n}' for c, n in sorted(Counter(e['cnt'] for e in multi).items())))

    # padding
    pad_all = [e['padding'] for e in anal if e['padding'] is not None]
    pad_one = [e['padding'] for e in anal if e['padding'] is not None and e['cnt'] == 1]
    L.append('')
    L.append('  PADDING (= próximo_destino - fim_do_FF0A00)')
    L += fmt_desc(describe(pad_all), f'todos com FF0A00 e próximo (n={len(pad_all)})')
    L += fmt_desc(describe(pad_one), f'só com exatamente 1 FF0A00 no intervalo (n={len(pad_one)})')
    neg = sum(1 for v in pad_all if v < 0)
    L.append(f'    padding negativo: {neg}')
    L.append('    faixas (todos): ' + '  '.join(f'{n}:{c}' for n, c in bucket_counts(pad_all) if c))
    cnt = Counter(pad_one)
    L.append(f'    distribuição exata (exatamente 1 FF0A00; {len(cnt)} valores distintos; até 15 mais comuns):')
    for v, c in cnt.most_common(15):
        L.append(f'      padding {v:>6}: {c:>6}  ({pct(c, len(pad_one))})')
    classes = Counter(e['pad_class'] for e in anal if e['pad_class'])
    L.append('    conteúdo do padding > 0: ' + ('  '.join(f'{n}:{c}' for n, c in sorted(classes.items())) or '-'))
    expl = sum(1 for e in anal if e['padding'] is not None and e['cnt'] == 1
               and e['padding'] == (-e['ff_end']) % 4)
    L.append(f'    padding == (-fim_do_FF0A00) mod 4  (explicável por alinhar o próximo a 4 bytes): '
             f'{expl}/{len(pad_one)}')
    al = Counter(e['dest'] % 4 for e in valid)
    L.append('    destino mod 4: ' + '  '.join(f'{r}:{al.get(r, 0)}' for r in range(4)))

    # tamanhos
    msgs = [e for e in valid if e['msg'] is not None]
    L.append('')
    L.append('  TAMANHOS')
    L += fmt_desc(describe([e['msg'] for e in msgs]),
                  f'tamanho_ate_terminador (n={len(msgs)})')
    if msgs:
        lo = min(msgs, key=lambda e: e['msg'])
        hi = max(msgs, key=lambda e: e['msg'])
        L.append(f'      menor: reg #{lo["rec"]} dest {hx(lo["dest"])} = {lo["msg"]} bytes   '
                 f'maior: reg #{hi["rec"]} dest {hx(hi["dest"])} = {hi["msg"]} bytes')
    ivs = [e['interval'] for e in anal if e['interval'] is not None]
    L += fmt_desc(describe(ivs), f'tamanho_do_intervalo (n={len(ivs)})')
    if anal:
        lo = min((e for e in anal if e['interval'] is not None), key=lambda e: e['interval'])
        hi = max((e for e in anal if e['interval'] is not None), key=lambda e: e['interval'])
        L.append(f'      menor: reg #{lo["rec"]} = {lo["interval"]} bytes   '
                 f'maior: reg #{hi["rec"]} = {hi["interval"]} bytes')
    L.append(f'    mensagens vazias (só FF 0A 00): {sum(1 for e in valid if "MENSAGEM_VAZIA" in e["flags"])}'
             f'     destino logo após um FF 0A 00: {sum(1 for e in valid if e["imed"])}/{len(valid)}')

    # duplicados / sobreposição / outros destinos
    L.append('')
    L.append('  DESTINOS E SOBREPOSIÇÕES')
    dup = [e for e in valid if e['dups']]
    L.append(f'    entradas deste idioma com destino duplicado : {len(dup)}')
    ov, ex = column_overlaps(ents)
    L.append(f'    intervalos [destino, próximo) sobrepostos na coluna : {ov}'
             + (f'  (ex.: ' + ', '.join(f'#{a} x #{b}' for a, b in ex) + ')' if ex else ''))
    fm = [e for e in valid if e['foreign_msg']]
    L.append(f'    com outro destino DENTRO da mensagem [destino, FF0A00]    : {len(fm)}')
    fi = Counter(len(e['foreign_int']) for e in anal)
    L.append('    nº de outros destinos em (destino, próximo): '
             + (', '.join(f'{n}:{c}' for n, c in sorted(fi.items())[:12]) or '-')
             + ('  ...' if len(fi) > 12 else ''))

    # anomalias por tipo
    L.append('')
    L.append('  ANOMALIAS POR TIPO (nº de entradas)')
    for f in FLAG_ORDER:
        c = sum(1 for e in ents if f in e['flags'])
        if c:
            L.append(f'    {f:<26} {c:>6}   {FLAG_DESC[f]}')
    if not any(e['flags'] for e in ents):
        L.append('    nenhuma')
    L.append('')
    return L


def strange_line(rank, e):
    return (f'  {rank:>2}. reg {e["rec"]:>4} {e["lang"]:<8} dest {hx(e["dest"])}  '
            f'próx {hx(e["next"])}  FF0A00 {hx(e["ff"])}  msg {str(e["msg"]):>5}  '
            f'pad {str(e["padding"]):>6}  cnt {str(e["cnt"]):>2}  '
            f'[{", ".join(e["flags"]) or "-"}]')


def build_report(rom, args, entries, n, expected, extent, idx):
    R = []
    R.append('=' * 90)
    R.append('VALIDAÇÃO ESTATÍSTICA DA TABELA x FF 0A 00')
    R.append('=' * 90)
    R.append(f'  arquivo : {args.rom}')
    R.append(f'  tamanho : {len(rom):,} bytes ({len(rom) / 1048576:.2f} MB)   '
             f'CRC32: {zlib.crc32(rom) & 0xFFFFFFFF:08X}')
    if len(rom) >= 0xC0:
        R.append(f'  título  : {rom[0xA0:0xAC].decode("ascii", "replace").rstrip(chr(0) + " ")!r}   '
                 f'código: {rom[0xAC:0xB0].decode("ascii", "replace")!r}   versão: {rom[0xBC]}   '
                 '(nenhuma validação de versão é feita)')
    R.append(f'  tabela  : base {hx(TABLE_BASE)}  stride 0x{STRIDE:X}  slots: '
             + ', '.join(f'+{so:02X} {nm}' for nm, so in LANGS))
    R.append(f'  FF 0A 00 na ROM inteira: {rom.count(PAT):,} ocorrências')
    R.append(f'  extensão medida: {extent} registro(s) consecutivo(s) com os 5 ponteiros válidos')
    R.append(f'  registros analisados: {n}   (esperado: {expected})')
    if n != expected:
        R.append(f'  [AVISO] o número analisado ({n}) difere do esperado ({expected}).')
        if extent < expected and n == extent:
            R.append(f'          a tabela medida termina no registro #{extent}; veja abaixo o '
                     f'primeiro registro inválido. Use --total {expected} para forçar a leitura.')
            for k, (nm, so) in enumerate(LANGS):
                raw = read_raw(rom, rec_addr(extent, so))
                R.append(f'            #{extent} {nm:<8} @ {hx(rec_addr(extent, so))}: '
                         + (f'0x{raw:08X}' if raw is not None else 'fora da ROM'))
    R.append(f'  busca de FF 0A 00 limitada a {SEARCH_CAP:,} bytes por entrada')
    R.append('')
    R.append('DEFINIÇÕES')
    for line in __doc__.split('DEFINIÇÕES')[1].strip('\n').split('\n')[1:]:
        R.append('  ' + line.strip())
    R.append('  normal           = sem nenhuma anomalia de peso > 0 (veja a tabela de anomalias)')
    R.append('  normal estrito   = normal e sem outro ponteiro em (destino, próximo destino)')
    R.append('  A última linha da tabela (último registro) não tem próximo destino: não entra nos')
    R.append('  cálculos de intervalo/padding, mas é avaliada quanto ao FF 0A 00 e ao destino.')
    R.append('')

    # resumo global
    R.append('=' * 90)
    R.append('RESUMO')
    R.append('=' * 90)
    hdr = f'  {"":<26}' + ''.join(f'{nm:>10}' for nm, _ in LANGS) + f'{"TOTAL":>10}'
    R.append(hdr)
    per = [[e for e in entries if e['k'] == k] for k in range(NL)]

    def row(label, fn):
        vals = [fn(per[k]) for k in range(NL)]
        return f'  {label:<26}' + ''.join(f'{v:>10}' for v in vals) + f'{sum(vals):>10}'

    R.append(row('registros', lambda es: len(es)))
    R.append(row('normais', lambda es: sum(1 for e in es if is_normal(e))))
    R.append(row('normais estritos', lambda es: sum(1 for e in es if is_strict_normal(e))))
    R.append(row('sem FF0A00', lambda es: sum(1 for e in es if 'SEM_FF0A00' in e['flags'])))
    R.append(row('mais de um FF0A00', lambda es: sum(1 for e in es if 'MULTI_FF0A00' in e['flags'])))
    R.append(row('padding negativo', lambda es: sum(1 for e in es if 'PADDING_NEGATIVO' in e['flags'])))
    R.append(row('destino duplicado', lambda es: sum(1 for e in es if 'DEST_DUPLICADO' in e['flags'])))
    R.append(row('destino dentro da msg', lambda es: sum(1 for e in es if 'DEST_DENTRO_DA_MENSAGEM' in e['flags'])))
    R.append(row('padding com dados', lambda es: sum(1 for e in es if 'PADDING_COM_DADOS' in e['flags'])))
    R.append(row('FF atravessa limite', lambda es: sum(1 for e in es if 'FF_ATRAVESSA_PROX' in e['flags']
                                                       or 'FF_ATRAVESSA_DESTINO' in e['flags'])))
    R.append(row('intervalo nao positivo', lambda es: sum(1 for e in es if 'INTERVALO_NAO_POSITIVO' in e['flags'])))
    R.append('')
    for k in range(NL):
        pads = [e['padding'] for e in per[k] if e['padding'] is not None]
        d = describe(pads)
        if d:
            R.append(f'  padding {LANGS[k][0]:<8}: min {d[0]:g}  max {d[1]:g}  média {d[2]:.2f}')
    R.append('')

    # layout
    R.append('=' * 90)
    R.append('LAYOUT DA TABELA')
    R.append('=' * 90)
    regions = []
    for k in range(NL):
        ds = [e['dest'] for e in per[k] if e['dest'] is not None]
        regions.append((min(ds), max(ds)) if ds else None)
        non_asc = sum(1 for a, b in zip(ds, ds[1:]) if b <= a)
        R.append(f'  {LANGS[k][0]:<8} destinos de {hx(min(ds)) if ds else "-"} a '
                 f'{hx(max(ds)) if ds else "-"}   passos não crescentes na coluna: {non_asc}')
    R.append('  contagem de FF 0A 00 em [destino, próximo destino), por idioma '
             '(se a maioria não for 1, os idiomas podem estar intercalados):')
    for k in range(NL):
        cc = Counter(e['cnt'] for e in per[k] if e['cnt'] is not None)
        R.append(f'    {LANGS[k][0]:<8} ' + ('  '.join(f'{c}x:{v}' for c, v in cc.most_common(5)) or '-'))
    over = []
    for a in range(NL):
        for b in range(a + 1, NL):
            if regions[a] and regions[b] and regions[a][0] <= regions[b][1] and regions[b][0] <= regions[a][1]:
                over.append(f'{LANGS[a][0]}/{LANGS[b][0]}')
    R.append('  faixas [mín, máx] de idiomas que se sobrepõem: ' + (', '.join(over) if over else 'nenhuma'))
    asc = 0
    full = 0
    for i in range(n):
        ds = [entries[i * NL + k]['dest'] for k in range(NL)]
        if None in ds:
            continue
        full += 1
        if all(x < y for x, y in zip(ds, ds[1:])):
            asc += 1
    R.append(f'  registros com destinos estritamente crescentes entre os slots (+00<+04<...): {asc}/{full}')
    R.append('')

    # duplicados
    R.append('=' * 90)
    R.append('DESTINOS DUPLICADOS (global)')
    R.append('=' * 90)
    groups = [(d, v) for d, v in idx.by_dest.items() if len(v) > 1]
    R.append(f'  destinos distintos: {len(idx.by_dest)}   usados por mais de 1 ponteiro: {len(groups)}   '
             f'ponteiros envolvidos: {sum(len(v) for _, v in groups)}')
    cat = Counter()
    for d, v in groups:
        recs = {r for r, _ in v}
        ks = {k for _, k in v}
        if len(recs) == 1:
            cat['mesmo registro, slots diferentes'] += 1
        elif len(ks) == 1:
            cat['mesma coluna, registros diferentes'] += 1
        else:
            cat['registros e slots diferentes'] += 1
    for c, v in cat.most_common():
        R.append(f'    {c}: {v}')
    for d, v in sorted(groups, key=lambda t: -len(t[1]))[:10]:
        R.append(f'    {hx(d)}  <- ' + ', '.join(f'#{r} {LANGS[k][0]}' for r, k in v[:8])
                 + (f' ... (+{len(v) - 8})' if len(v) > 8 else ''))
    R.append('')

    # por idioma
    for k in range(NL):
        R += lang_block(rom, k, per[k])

    # anomalias por tipo x idioma
    R.append('=' * 90)
    R.append('ANOMALIAS: TIPO x IDIOMA')
    R.append('=' * 90)
    R.append(f'  {"tipo":<26}' + ''.join(f'{nm:>10}' for nm, _ in LANGS) + f'{"TOTAL":>10}')
    for f in FLAG_ORDER:
        vals = [sum(1 for e in per[k] if f in e['flags']) for k in range(NL)]
        if any(vals):
            R.append(f'  {f:<26}' + ''.join(f'{v:>10}' for v in vals) + f'{sum(vals):>10}')
    R.append('')

    # rankings
    weird = [e for e in entries if score(e) > 0]
    weird.sort(key=lambda e: (-score(e), -(e['padding'] or 0), e['rec'], e['k']))
    R.append('=' * 90)
    R.append(f'OS {args.topo} CASOS MAIS ESTRANHOS (por gravidade das anomalias; desempate: maior padding)')
    R.append('=' * 90)
    R.append(f'  entradas com alguma anomalia de peso > 0: {len(weird)} de {len(entries)}')
    for r, e in enumerate(weird[:args.topo], 1):
        R.append(strange_line(r, e))
        if e['dest'] is not None:
            R.append(f'        início do destino : {hexs(rom[e["dest"]:e["dest"] + 24])}')
            if e['ff_end'] is not None:
                R.append(f'        após o FF0A00     : {hexs(rom[e["ff_end"]:e["ff_end"] + 24])}')
        if e['dups']:
            R.append('        mesmo destino de  : ' + ', '.join(f'#{r2} {LANGS[k2][0]}' for r2, k2 in e['dups'][:6]))
        if e['foreign_msg']:
            R.append('        destinos dentro da mensagem: '
                     + ', '.join(f'{hx(d2)} (#{r2} {LANGS[k2][0]})' for d2, r2, k2 in e['foreign_msg'][:6]))
    if not weird:
        R.append('  nenhum')
    R.append('')

    bypad = sorted((e for e in entries if e['padding'] is not None),
                   key=lambda e: (-e['padding'], e['rec'], e['k']))
    R.append('=' * 90)
    R.append(f'OS {args.topo} MAIORES PADDINGS')
    R.append('=' * 90)
    for r, e in enumerate(bypad[:args.topo], 1):
        R.append(strange_line(r, e))
    if not bypad:
        R.append('  nenhum')
    R.append('')

    # lista completa (limitada)
    R.append('=' * 90)
    R.append(f'LISTA DE ANOMALIAS POR TIPO (até {args.max_anomalias} por tipo)')
    R.append('=' * 90)
    any_listed = False
    for f in FLAG_ORDER:
        if WEIGHTS[f] == 0:
            continue
        lst = [e for e in entries if f in e['flags']]
        if not lst:
            continue
        any_listed = True
        R.append(f'  {f}: {len(lst)}  — {FLAG_DESC[f]}')
        for e in lst[:args.max_anomalias]:
            R.append(f'    reg {e["rec"]:>4} {e["lang"]:<8} @{hx(e["paddr"])} dest {hx(e["dest"])} '
                     f'próx {hx(e["next"])} FF0A00 {hx(e["ff"])} pad {e["padding"]} cnt {e["cnt"]}')
        if len(lst) > args.max_anomalias:
            R.append(f'    ... (+{len(lst) - args.max_anomalias} omitidas)')
    if not any_listed:
        R.append('  nenhuma anomalia de peso > 0')
    R.append('')
    total_n = len(entries)
    norm = sum(1 for e in entries if is_normal(e))
    R.append('=' * 90)
    R.append('OBSERVAÇÃO FINAL (sem interpretação)')
    R.append('=' * 90)
    R.append(f'  {norm}/{total_n} ponteiros ({pct(norm, total_n)}) sem nenhuma anomalia de peso > 0.')
    R.append('  Este relatório só mede bytes e ponteiros; não prova que FF 0A 00 seja o terminador')
    R.append('  de mensagem em todo o jogo, nem explica o conteúdo do padding.')
    return R


# ---------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(
        description='Validação estatística da tabela de ponteiros x FF 0A 00 (somente leitura).',
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument('rom', help='arquivo .gba (Mario & Luigi: Superstar Saga, Europe)')
    ap.add_argument('--saida', default='estatisticas_limites.txt',
                    help='arquivo do relatório (padrão estatisticas_limites.txt)')
    ap.add_argument('--total', type=int, default=None,
                    help='força o nº de registros analisados (padrão: medido na ROM)')
    ap.add_argument('--esperado', type=int, default=EXPECTED_DEFAULT,
                    help=f'nº esperado de registros, só para conferência (padrão {EXPECTED_DEFAULT})')
    ap.add_argument('--topo', type=int, default=20, help='tamanho dos rankings (padrão 20)')
    ap.add_argument('--max-anomalias', type=int, default=200,
                    help='máx. de linhas por tipo na lista completa (padrão 200)')
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

    try:
        with open(args.rom, 'rb') as f:
            rom = f.read()
    except OSError as e:
        print(f'Erro ao abrir a ROM: {e}')
        return 1
    if TABLE_BASE + STRIDE > len(rom):
        print(f'A ROM ({len(rom)} bytes) é menor que a base da tabela ({hex(TABLE_BASE)}).')
        return 1

    extent = measure_extent(rom)
    n = args.total if args.total is not None else extent
    if n <= 0:
        print('Nenhum registro completo encontrado a partir da base da tabela.')
        return 1

    entries = load_entries(rom, n)
    idx = Index(entries)
    for e in entries:
        nxt_i = (e['rec'] + 1) * NL + e['k']
        has_next = e['rec'] + 1 < n
        analyze(rom, e, entries[nxt_i]['dest'] if has_next else None, has_next, idx)

    report = build_report(rom, args, entries, n, args.esperado, extent, idx)
    try:
        with open(args.saida, 'w', encoding='utf-8') as f:
            f.write('\n'.join(report) + '\n')
    except OSError as e:
        print(f'Falha ao gravar {args.saida}: {e}')
        return 1

    # resumo no console = seção RESUMO do relatório
    a = report.index('RESUMO') - 1
    b = next(i for i in range(a + 3, len(report)) if report[i].startswith('=' * 90)
             and report[i + 1].startswith('LAYOUT'))
    print('\n'.join(report[:6]))
    print(f'  registros analisados: {n} (extensão medida {extent}, esperado {args.esperado})')
    print('\n'.join(report[a:b]))
    print(f'Relatório completo gravado em: {args.saida}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
