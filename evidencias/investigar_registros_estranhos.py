#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
investigar_registros_estranhos.py — investigação SOMENTE LEITURA de registros
com intervalo anormalmente grande até o próximo ponteiro da mesma coluna.

Não modifica a ROM, não importa nem altera gba_*.py, usa só a biblioteca
padrão. Não interpreta comandos FF xx: só procura a sequência FF 0A 00 e
mostra bytes. Os valores abaixo são específicos do caso de estudo
Mario & Luigi: Superstar Saga (Europe).

Tabela: base 0x4EA614, stride 0x14: +00 English, +04 French, +08 German,
+0C Italian, +10 Spanish.   Registros padrão: 148, 1346, 2208, 2242.

Uso:
    python investigar_registros_estranhos.py "arquivo.gba"
    python investigar_registros_estranhos.py "arquivo.gba" --registros 148,1346 --saida x.txt
    python investigar_registros_estranhos.py "arquivo.gba" --apos 192 --max-seg 60

Para cada (registro, idioma) o script mostra:
  * destino, próximo destino da mesma coluna e tamanho do intervalo
    (e quantas vezes ele é maior que a mediana da coluna);
  * todos os FF 0A 00 dentro do intervalo, que o dividem em SEGMENTOS
    consecutivos  [destino, fim do 1º FF0A00), [fim do 1º, fim do 2º), ...
    e a CAUDA (bytes entre o último FF0A00 e o próximo destino);
  * quais ponteiros da tabela (qualquer registro/idioma) apontam para dentro
    do intervalo e se algum aponta exatamente para o INÍCIO de cada segmento;
  * dump logo após o primeiro FF 0A 00 e o final do intervalo;
  * três checagens objetivas (C1, C2, C3) sobre usar o 1º FF 0A 00 como limite.

Convenção de "segmento": o texto entre dois FF 0A 00 consecutivos é tratado
como candidato a mensagem (HIPÓTESE: cada mensagem começa logo após o
terminador anterior). O script verifica isso contando os ponteiros que
realmente apontam para o início de cada segmento.
"""

import argparse
import bisect
import sys
import zlib
from collections import defaultdict

GBA_BASE = 0x08000000
TABLE_BASE = 0x4EA614
STRIDE = 0x14
LANGS = [('English', 0x00), ('French', 0x04), ('German', 0x08),
         ('Italian', 0x0C), ('Spanish', 0x10)]
NL = len(LANGS)
PAT = b'\xFF\x0A\x00'
DEFAULT_RECORDS = [148, 1346, 2208, 2242]
SCAN_CAP = 1 << 20           # máx. de bytes varridos por intervalo
MAX_FF = 20000               # máx. de FF 0A 00 listados por intervalo
EMBED_CAP = 1 << 18          # máx. de bytes varridos atrás de ponteiros embutidos
EXTENT_CAP = 1_000_000
TAIL_SMALL = 3               # cauda <= 3 bytes de zeros/FF = padding de alinhamento


# ------------------------------------------------------------------ saída

class Out:
    def __init__(self):
        self.lines = []

    def __call__(self, text=''):
        print(text)
        self.lines.append(text)


out = Out()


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


def parse_indices(s):
    res = []
    for part in s.split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            a, b = part.split('-', 1)
            res.extend(range(int(a), int(b) + 1))
        else:
            res.append(int(part))
    return res


def compress(nums):
    """[1,2,3,7,9,10] -> '1-3, 7, 9-10'"""
    nums = sorted(set(nums))
    if not nums:
        return '-'
    parts, start, prev = [], nums[0], nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        parts.append(f'{start}' if start == prev else f'{start}-{prev}')
        start = prev = n
    parts.append(f'{start}' if start == prev else f'{start}-{prev}')
    return ', '.join(parts)


def ascii_preview(data, n=40):
    return ''.join(chr(b) if 0x20 <= b <= 0x7E else '.' for b in data[:n])


def hexs(data):
    return ' '.join(f'{b:02X}' for b in data)


def classify_bytes(data):
    """zeros / ff / texto-like / binario-misto (apenas dica)."""
    if not data:
        return 'vazio', 0.0
    if not data.strip(b'\x00'):
        return 'zeros', 0.0
    if not data.strip(b'\xFF'):
        return 'ff', 0.0
    sample = data[:256]
    ratio = sum(1 for b in sample if 0x20 <= b <= 0x7E) / len(sample)
    return ('texto-like' if ratio >= 0.6 else 'binario/misto'), ratio


def median(vals):
    s = sorted(vals)
    n = len(s)
    return None if not n else (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)


def percentile(vals, q):
    s = sorted(vals)
    return None if not s else s[int(round((len(s) - 1) * q))]


def hexdump(rom, lo, hi, marks, indent='      '):
    lo = max(0, lo) & ~0xF
    hi = min(len(rom), (hi + 15) & ~0xF)
    lines = []
    for addr in range(lo, hi, 16):
        row = rom[addr:addr + 16]
        hx_ = ' '.join(f'{x:02X}' for x in row).ljust(47)
        asc = ''.join(chr(x) if 0x20 <= x <= 0x7E else '.' for x in row)
        notes = [f'{lab}@{off - addr:X}' for off, lab in sorted(marks.items())
                 if addr <= off < addr + 16]
        tail = ('  <- ' + ', '.join(notes)) if notes else ''
        lines.append(f'{indent}{addr:08X}  {hx_}  |{asc}|{tail}')
    return lines


# ------------------------------------------------------------------ tabela

class Ctx:
    def __init__(self, rom):
        self.rom = rom
        n = 0
        while n < EXTENT_CAP:
            if any(to_dest(rom, read_raw(rom, rec_addr(n, so))) is None for _, so in LANGS):
                break
            n += 1
        self.n = n
        pairs = []
        for i in range(n):
            for k, (_, so) in enumerate(LANGS):
                pairs.append((to_dest(rom, read_raw(rom, rec_addr(i, so))), i, k))
        pairs.sort()
        self.pairs = pairs
        self.dests = [p[0] for p in pairs]
        self.by_dest = defaultdict(list)
        for d, i, k in pairs:
            self.by_dest[d].append((i, k))
        # estatística de intervalo por coluna
        self.col_iv = []
        for k in range(NL):
            vals = []
            for i in range(n - 1):
                d, nd = self.dest(i, k), self.dest(i + 1, k)
                if d is not None and nd is not None and nd > d:
                    vals.append(nd - d)
            self.col_iv.append(vals)

    def dest(self, rec, k):
        return to_dest(self.rom, read_raw(self.rom, rec_addr(rec, LANGS[k][1])))

    def entries_in(self, lo, hi):
        """Entradas com lo <= destino < hi (ordenadas)."""
        a = bisect.bisect_left(self.dests, lo)
        b = bisect.bisect_left(self.dests, hi)
        return self.pairs[a:b]


# ------------------------------------------------------------------ análise

def find_all(rom, lo, hi):
    pos, p = [], lo
    while len(pos) < MAX_FF:
        p = rom.find(PAT, p, hi)
        if p < 0:
            break
        pos.append(p)
        p += 3
    return pos


def embedded_ptrs(rom, lo, hi):
    if hi - lo > EMBED_CAP:
        return None
    res = []
    for off in range((lo + 3) & ~3, hi - 3, 4):
        v = int.from_bytes(rom[off:off + 4], 'little')
        if GBA_BASE <= v < GBA_BASE + len(rom):
            res.append((off, v - GBA_BASE))
    return res


def analyze(ctx, rec, k):
    rom = ctx.rom
    a = {'rec': rec, 'k': k, 'lang': LANGS[k][0], 'ok': False}
    d = ctx.dest(rec, k)
    nd = ctx.dest(rec + 1, k)
    a.update(dest=d, next=nd)
    if d is None:
        return a
    a['ok'] = True
    a['interval'] = None if nd is None else nd - d
    med = median(ctx.col_iv[k])
    a['ratio_med'] = (a['interval'] / med) if (a['interval'] and a['interval'] > 0 and med) else None
    hi = nd if (nd is not None and nd > d) else None
    a['hi'] = hi
    me = (rec, k)

    first = rom.find(PAT, d, min(len(rom), d + SCAN_CAP))
    if hi is not None:
        a['truncated'] = hi - d > SCAN_CAP
        pos = find_all(rom, d, min(hi, d + SCAN_CAP))
    else:
        a['truncated'] = False
        pos = [first] if first >= 0 else []
    a['ff'] = pos
    a['ff1'] = first if first >= 0 else None
    a['msg'] = first + 3 - d if first >= 0 else None
    a['pad'] = nd - (first + 3) if (nd is not None and first >= 0) else None
    a['straddle_dest'] = any(s >= 0 and rom[s:s + 3] == PAT for s in (d - 2, d - 1))

    # segmentos
    segs, s = [], d
    for p in pos:
        segs.append({'start': s, 'end': p + 3})
        s = p + 3
    tail = None
    if hi is not None and s < min(hi, d + SCAN_CAP):
        tail = {'start': s, 'end': min(hi, d + SCAN_CAP)}

    inside = [t for t in (ctx.entries_in(d, hi) if hi is not None else []) if (t[1], t[2]) != me]
    a['inside'] = inside
    in_dests = [t[0] for t in inside]

    def refs_for(start, end, allow_pad=True):
        """Ponteiros que apontam para o INÍCIO do segmento, tolerando até
        TAIL_SMALL bytes de padding (00 ou FF) entre o fim do terminador e o
        ponteiro (alinhamento a 4). Retorna (refs, pad_bytes)."""
        maxj = min(TAIL_SMALL if allow_pad else 0, max(0, end - start - 1))
        for j in range(0, maxj + 1):
            if j > 0 and rom[start + j - 1] not in (0x00, 0xFF):
                break
            refs = [x for x in ctx.by_dest.get(start + j, []) if x != me]
            if refs:
                return refs, j
        return [], 0

    def mids(lo_, hi_):
        i1 = bisect.bisect_right(in_dests, lo_)
        i2 = bisect.bisect_left(in_dests, hi_)
        return inside[i1:i2]

    for i, sg in enumerate(segs):
        sg['size'] = sg['end'] - sg['start']
        sg['refs'], sg['pad'] = refs_for(sg['start'], sg['end'], allow_pad=(i > 0))
        sg['mid'] = mids(sg['start'] + sg['pad'], sg['end'])
        sg['preview'] = ascii_preview(rom[sg['start'] + sg['pad']:sg['end']])
    if tail:
        tail['size'] = tail['end'] - tail['start']
        tail['refs'], tail['pad'] = refs_for(tail['start'], tail['end'])
        tail['mid'] = mids(tail['start'] + tail['pad'], tail['end'])
        chunk = rom[tail['start']:min(tail['end'], tail['start'] + 65536)]
        tail['cls'], tail['ratio'] = classify_bytes(chunk)
    a['segs'], a['tail'] = segs, tail
    a['emb'] = embedded_ptrs(rom, d, hi) if hi is not None else None

    # --- checagens
    a['C1'] = not any(d < t[0] < (first + 3) for t in ctx.entries_in(d, first + 3)
                      if (t[1], t[2]) != me) if first >= 0 else None
    a['C2'] = (first >= 0) and not a['straddle_dest']
    if hi is None:
        a['C3'] = None
    else:
        later_ok = all(sg['refs'] for sg in segs[1:])
        tail_ok = (tail is None) or bool(tail['refs']) or \
                  (tail['size'] <= TAIL_SMALL and tail['cls'] in ('zeros', 'ff'))
        a['C3'] = later_ok and tail_ok and not a['truncated']

    # --- rótulos descritivos (observações, não conclusões)
    lab = []
    if nd is None:
        lab.append('SEM_PROXIMO')
    elif hi is None:
        lab.append('PROXIMO_NAO_POSITIVO')
    else:
        unref = [i for i, sg in enumerate(segs) if i > 0 and not sg['refs']]
        if len(segs) > 1 and not unref:
            lab.append(f'+{len(segs) - 1} MENSAGEM(NS) APONTADA(S) POR OUTROS PONTEIROS')
        if unref:
            lab.append(f'{len(unref)} SEGMENTO(S) SEM NENHUM PONTEIRO NO INICIO')
        midn = sum(len(sg['mid']) for sg in segs) + (len(tail['mid']) if tail else 0)
        if midn:
            lab.append(f'{midn} PONTEIRO(S) APONTAM PARA O MEIO DE UM SEGMENTO')
        if tail and tail['size'] > TAIL_SMALL:
            lab.append(f'CAUDA {tail["cls"].upper()} DE {tail["size"]} BYTES')
        if a['truncated']:
            lab.append('INTERVALO MAIOR QUE O LIMITE DE VARREDURA')
        if not lab:
            lab.append('INTERVALO NORMAL (1 mensagem + padding <= 3)')
    a['labels'] = lab
    return a


# ------------------------------------------------------------------ relatório

def print_timeline(a, max_events):
    d, hi = a['dest'], a['hi']
    ev = [(d, 0, 'DESTINO próprio')]
    for p in a['ff']:
        ev.append((p, 1, f'FF 0A 00 (termina em {hx(p + 3)})'))
    grouped = defaultdict(list)
    for dd, r, kk in a['inside']:
        grouped[dd].append(f'#{r} {LANGS[kk][0]}')
    for dd, lst in grouped.items():
        ev.append((dd, 2, 'ponteiro da tabela de ' + ', '.join(lst[:6])
                   + (f' (+{len(lst) - 6})' if len(lst) > 6 else '')))
    ev.append((hi, 3, f'PRÓXIMO DESTINO (#{a["rec"] + 1} {a["lang"]})'))
    ev.sort()
    out(f'    linha do tempo ({len(ev)} eventos; offset | distância do destino | evento):')
    show = ev if len(ev) <= max_events else ev[:max_events // 2] + [None] + ev[-max_events // 2:]
    for e in show:
        if e is None:
            out(f'      ... {len(ev) - max_events} eventos omitidos ...')
            continue
        out(f'      {hx(e[0])} | +{e[0] - d:<7d} | {e[2]}')


def print_entry(ctx, a, args):
    rom = ctx.rom
    out('')
    out(f'  ---- #{a["rec"]} {a["lang"]} ' + '-' * 56)
    if not a['ok']:
        out('    destino INVÁLIDO')
        return
    out(f'    destino {hx(a["dest"])}   próximo destino (#{a["rec"] + 1}) {hx(a["next"])}   '
        f'intervalo {a["interval"]} bytes'
        + (f'  = {a["ratio_med"]:.1f}x a mediana da coluna' if a['ratio_med'] else ''))
    out(f'    1º FF 0A 00 em {hx(a["ff1"])}  (mensagem até o terminador = {a["msg"]} bytes)   '
        f'padding até o próximo destino = {a["pad"]}')
    if a['hi'] is None:
        out('    intervalo não positivo: nada a segmentar.')
        return
    segs, tail = a['segs'], a['tail']
    out(f'    FF 0A 00 dentro do intervalo: {len(a["ff"])}   segmentos: {len(segs)}   '
        f'ponteiros de outros registros/slots dentro do intervalo: {len(a["inside"])}')

    # ponteiros dentro do intervalo
    if a['inside']:
        same = sorted({r for _, r, kk in a['inside'] if kk == a['k']})
        other = defaultdict(set)
        for _, r, kk in a['inside']:
            if kk != a['k']:
                other[LANGS[kk][0]].add(r)
        out(f'    registros com ponteiro dentro (mesmo idioma): {compress(same)}')
        for nm in [l for l, _ in LANGS if l in other]:
            out(f'    registros com ponteiro dentro ({nm}): {compress(other[nm])}')

    print_timeline(a, args.max_eventos)

    out(f'    segmentos (refs = ponteiros da tabela no início do segmento, tolerando até {TAIL_SMALL} bytes de padding 00/FF):')
    for i, sg in enumerate(segs[:args.max_seg]):
        refs = ', '.join(f'#{r} {LANGS[kk][0]}' for r, kk in sg['refs'][:4])
        if refs and sg['pad']:
            refs += f' (após {sg["pad"]} byte(s) de padding)'
        mid = f'  ponteiros no meio: {len(sg["mid"])}' if sg['mid'] else ''
        out(f'      [{i}] {hx(sg["start"])}..{hx(sg["end"])}  {sg["size"]:>5} B  '
            f'refs: {refs or "NENHUM"}{mid}   |{sg["preview"]}|')
    if len(segs) > args.max_seg:
        out(f'      ... (+{len(segs) - args.max_seg} segmentos)')
    refd = sum(1 for sg in segs[1:] if sg['refs'])
    out(f'    segmentos SEGUINTES (após o 1º FF 0A 00) com ponteiro no início: {refd}/{len(segs) - 1}')

    if tail:
        out(f'    CAUDA após o último FF 0A 00: {hx(tail["start"])}..{hx(tail["end"])}  '
            f'{tail["size"]} bytes  classe: {tail["cls"]}'
            + (f' (ASCII {tail["ratio"]:.2f})' if tail['cls'] in ('texto-like', 'binario/misto') else '')
            + (f'  ponteiro no início: {", ".join(f"#{r} {LANGS[kk][0]}" for r, kk in tail["refs"][:3])}'
               if tail['refs'] else '  ponteiro no início: NENHUM'))
        out(f'      início da cauda: {hexs(rom[tail["start"]:tail["start"] + 24])}')
        out(f'      fim da cauda   : {hexs(rom[max(tail["start"], tail["end"] - 24):tail["end"]])}')
    else:
        out('    CAUDA: nenhuma (o último FF 0A 00 termina no próximo destino)')

    if a['emb'] is not None:
        out(f'    valores com cara de ponteiro GBA (alinhados a 4) gravados no intervalo: {len(a["emb"])}'
            + (' ex.: ' + ', '.join(f'{hx(o)}->{hx(v)}' for o, v in a['emb'][:4]) if a['emb'] else ''))

    # dump após o 1º FF0A00
    ff_end = a['ff1'] + 3
    marks = {}
    for p in a['ff']:
        marks[p] = 'FF0A00'
    for dd, r, kk in a['inside']:
        if ff_end <= dd < ff_end + args.apos:
            marks[dd] = (marks[dd] + '+' if dd in marks else '') + f'ptr#{r}{LANGS[kk][0][:2]}'
    out(f'    dump LOGO APÓS o 1º FF 0A 00 ({args.apos} bytes a partir de {hx(ff_end)}):')
    for line in hexdump(rom, ff_end, min(a['hi'], ff_end + args.apos), marks):
        out(line)
    if a['hi'] - ff_end > args.apos + 64:
        out(f'    final do intervalo (48 bytes antes do próximo destino {hx(a["hi"])}):')
        for line in hexdump(rom, a['hi'] - 48, a['hi'], {}):
            out(line)

    # checagens
    c = lambda v: {True: 'PASSA', False: 'FALHA', None: 'n/a'}[v]
    out(f'    C1 nenhum outro ponteiro aponta para dentro da 1ª mensagem [destino, fim do 1º FF0A00): {c(a["C1"])}')
    out(f'    C2 o 1º FF 0A 00 começa em/depois do destino (não atravessa o destino)            : {c(a["C2"])}')
    out(f'    C3 todo o resto do intervalo é explicável (só mensagens apontadas + padding <= {TAIL_SMALL}) : {c(a["C3"])}')
    out('    observação: ' + '; '.join(a['labels']))


def main():
    ap = argparse.ArgumentParser(
        description='Investigação read-only de registros com intervalo anormalmente grande.',
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument('rom')
    ap.add_argument('--registros', default=','.join(map(str, DEFAULT_RECORDS)),
                    help='registros a investigar (padrão 148,1346,2208,2242)')
    ap.add_argument('--apos', type=int, default=96,
                    help='bytes de dump logo após o 1º FF 0A 00 (padrão 96)')
    ap.add_argument('--max-seg', type=int, default=30, help='máx. de segmentos listados (padrão 30)')
    ap.add_argument('--max-eventos', type=int, default=60,
                    help='máx. de eventos da linha do tempo (padrão 60)')
    ap.add_argument('--saida', default='registros_estranhos.txt',
                    help='arquivo do relatório (padrão registros_estranhos.txt)')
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
    try:
        records = parse_indices(args.registros)
    except ValueError as e:
        print(f'--registros inválido: {e}')
        return 1
    if not records:
        print('Nenhum registro informado.')
        return 1
    if TABLE_BASE + STRIDE > len(rom):
        print(f'A ROM é menor que a base da tabela ({hex(TABLE_BASE)}).')
        return 1
    args.apos = max(16, args.apos)

    ctx = Ctx(rom)
    out('=' * 90)
    out('INVESTIGAÇÃO DE REGISTROS COM INTERVALO GRANDE (somente leitura)')
    out('=' * 90)
    out(f'  arquivo: {args.rom}   {len(rom):,} bytes   CRC32 {zlib.crc32(rom) & 0xFFFFFFFF:08X}')
    out(f'  tabela : base {hx(TABLE_BASE)} stride 0x{STRIDE:X}; extensão medida: {ctx.n} registros')
    out('  intervalo típico por coluna (mediana / p99 / máximo):')
    for k in range(NL):
        v = ctx.col_iv[k]
        out(f'    {LANGS[k][0]:<8} {median(v) if v else "-"} / {percentile(v, .99) if v else "-"} / '
            f'{max(v) if v else "-"}')
    top = sorted(((iv, i, k) for k in range(NL) for i in range(ctx.n - 1)
                  for iv in [(ctx.dest(i + 1, k) or 0) - (ctx.dest(i, k) or 0)] if iv > 0), reverse=True)[:12]
    out('  12 maiores intervalos da tabela inteira (para ver se os registros pedidos são os únicos): ')
    for iv, i, k in top:
        mark = '  <== investigado' if i in records else ''
        out(f'    #{i:<5} {LANGS[k][0]:<8} {iv:>8} bytes{mark}')

    results = []
    for rec in records:
        out('')
        out('=' * 90)
        out(f'REGISTRO #{rec}  @ {hx(rec_addr(rec, 0))}'
            + ('' if rec < ctx.n else f'   [aviso: além da extensão medida ({ctx.n})]'))
        out('=' * 90)
        row = [analyze(ctx, rec, k) for k in range(NL)]
        results.extend(row)
        out('  visão geral dos 5 idiomas:')
        out(f'    {"idioma":<8} {"destino":<10} {"próximo":<10} {"intervalo":>9} {"xmediana":>8} '
            f'{"#FF0A00":>7} {"msg1":>5} {"pad":>7} {"outros":>6} {"seg+ c/ptr":>10}  cauda')
        for a in row:
            if not a['ok'] or a['hi'] is None:
                out(f'    {a["lang"]:<8} {hx(a["dest"]):<10} {hx(a["next"]):<10} '
                    f'{str(a.get("interval")):>9}   (sem intervalo positivo)')
                continue
            t = a['tail']
            refd = sum(1 for sg in a['segs'][1:] if sg['refs'])
            xmed = '%.1fx' % a['ratio_med'] if a['ratio_med'] else '-'
            cauda = ('%s %dB' % (t['cls'], t['size'])) if t else '-'
            out(f'    {a["lang"]:<8} {hx(a["dest"]):<10} {hx(a["next"]):<10} {a["interval"]:>9} '
                f'{xmed:>8} {len(a["ff"]):>7} '
                f'{a["msg"]:>5} {a["pad"]:>7} {len(a["inside"]):>6} {("%d/%d" % (refd, len(a["segs"]) - 1)):>10}  '
                + cauda)
        # comparação entre idiomas
        sets = {a['lang']: {r for _, r, _k in a['inside']} for a in row if a['ok'] and a['hi']}
        if sets:
            vals = list(sets.values())
            same = all(v == vals[0] for v in vals)
            out('  comparação entre idiomas: ' +
                ('o MESMO conjunto de registros aparece dentro dos intervalos dos idiomas com intervalo positivo: '
                 + compress(vals[0]) if same else
                 'os conjuntos de registros dentro do intervalo DIFEREM entre idiomas'))
            ffc = [len(a['ff']) for a in row if a['ok'] and a['hi']]
            out(f'  nº de FF 0A 00 no intervalo por idioma: {ffc}'
                + ('  (igual nos idiomas)' if len(set(ffc)) == 1 else '  (difere entre idiomas)'))
        for a in row:
            print_entry(ctx, a, args)

    # resumo final
    out('')
    out('=' * 90)
    out('RESUMO FINAL')
    out('=' * 90)
    out(f'  {"reg":>5} {"idioma":<8} {"intervalo":>9} {"#FF":>4} {"outros":>6} {"C1":<6}{"C2":<6}{"C3":<6} observação')
    c = lambda v: {True: 'ok', False: 'FALHA', None: 'n/a'}[v]
    for a in results:
        if not a['ok']:
            out(f'  {a["rec"]:>5} {a["lang"]:<8} destino inválido')
            continue
        out(f'  {a["rec"]:>5} {a["lang"]:<8} {str(a["interval"]):>9} {len(a["ff"]):>4} '
            f'{len(a.get("inside", [])):>6} {c(a["C1"]):<6}{c(a["C2"]):<6}{c(a["C3"]):<6} '
            + '; '.join(a['labels']))
    valid = [a for a in results if a['ok']]
    out('')
    out(f'  C1 e C2 passam em {sum(1 for a in valid if a["C1"] and a["C2"])}/{len(valid)} entradas '
        '(o 1º FF 0A 00 é um limite consistente para a mensagem APONTADA).')
    c3 = [a for a in valid if a['C3'] is not None]
    out(f'  C3 passa em {sum(1 for a in c3 if a["C3"])}/{len(c3)} entradas '
        '(o resto do intervalo é só padding ou mensagens apontadas por outros ponteiros).')
    out('  Sem C3, os bytes entre o 1º FF 0A 00 e o próximo destino NÃO podem ser tratados como')
    out('  padding livre: contêm dados não explicados pela tabela (órfãos, continuação ou binário).')
    out('  Este relatório mede bytes e ponteiros; não interpreta o significado dos comandos FF xx.')

    try:
        with open(args.saida, 'w', encoding='utf-8') as f:
            f.write('\n'.join(out.lines) + '\n')
        print(f'\n(relatório gravado em {args.saida})')
    except OSError as e:
        print(f'Falha ao gravar {args.saida}: {e}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
