#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
investigar_limites_mensagens.py — script de INVESTIGAÇÃO (somente leitura).

Independente dos módulos gba_*; usa apenas a biblioteca padrão.
NÃO interpreta comandos: só localiza a sequência de bytes FF 0A 00 e mede
distâncias. Os valores abaixo são específicos do caso de estudo
Mario & Luigi: Superstar Saga (Europe) e existem somente neste script.

Tabela: base 0x4EA614, stride 0x14, cinco ponteiros por registro:
    +00 English  +04 French  +08 German  +0C Italian  +10 Spanish

Para cada slot dos registros escolhidos (padrão: #0, #1, #2 e #50), mostra:
    ponteiro -> destino, FF 0A 00 anterior e seguinte, próximo ponteiro da
    mesma coluna (próximo destino), distâncias, dump hexadecimal e três
    sinalizadores:
      1) destino imediatamente depois de FF 0A 00?
      2) o próximo FF 0A 00 ocorre antes do próximo ponteiro (destino)?
      3) existem outros ponteiros dentro do intervalo?

Convenções (todas explícitas na saída):
  * "antes/depois do ponteiro" = antes/depois do DESTINO que o ponteiro aponta.
  * FF 0A 00 anterior  = última ocorrência que TERMINA em ou antes do destino.
  * FF 0A 00 seguinte  = primeira ocorrência que COMEÇA em ou depois do destino
                         (distância 0 = o destino já começa com FF 0A 00).
  * próximo destino    = ponteiro da MESMA coluna no registro seguinte.
  * intervalo principal = [destino, fim do FF 0A 00 seguinte).
    Também é verificado [destino, próximo destino).
  * "outros ponteiros" = (a) destinos de ponteiros da própria tabela que caem
    dentro do intervalo; (b) valores com cara de ponteiro GBA (alinhados a 4)
    gravados fisicamente dentro do intervalo.

Uso:
    python investigar_limites_mensagens.py "arquivo.gba"
    python investigar_limites_mensagens.py "arquivo.gba" --registros 0,1,2,50 \\
        --antes 16 --depois 16 --max-dump 512 --saida limites.txt
"""

import argparse
import bisect
import sys
import zlib

GBA_BASE = 0x08000000
TABLE_BASE = 0x4EA614
STRIDE = 0x14
LANGS = [('English', 0x00), ('French', 0x04), ('German', 0x08),
         ('Italian', 0x0C), ('Spanish', 0x10)]
DEFAULT_RECORDS = [0, 1, 2, 50]
PAT = b'\xFF\x0A\x00'
EXTENT_CAP = 200000       # limite de registros ao medir a extensão da tabela
EMBED_SCAN_CAP = 1 << 20  # não varre ponteiros embutidos em intervalos > 1 MB
LIST_CAP = 6              # itens mostrados nas listas de ponteiros


# --------------------------------------------------------------------- saída

class Out:
    def __init__(self):
        self.lines = []

    def __call__(self, text=''):
        print(text)
        self.lines.append(text)


out = Out()


# ------------------------------------------------------------------- helpers

def hx(v):
    return f'0x{v:06X}'


def sdist(v):
    return f'{v:+d} (0x{abs(v):X}{" negativo" if v < 0 else ""})'


def read_ptr(rom, off):
    """(valor_bruto, destino|None, status)."""
    if off < 0 or off + 4 > len(rom):
        return None, None, 'fora da ROM'
    raw = int.from_bytes(rom[off:off + 4], 'little')
    if raw < GBA_BASE or raw >= GBA_BASE + len(rom):
        return raw, None, 'não é ponteiro para dentro da ROM'
    return raw, raw - GBA_BASE, 'ok'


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


def rec_addr(idx, slot_off):
    return TABLE_BASE + idx * STRIDE + slot_off


# ---------------------------------------------------------- contexto da tabela

class TableCtx:
    """Extensão da tabela e índice destino -> [(registro, slot)]."""

    def __init__(self, rom):
        self.rom = rom
        n = 0
        while n < EXTENT_CAP:
            ok = True
            for _, so in LANGS:
                _, d, _ = read_ptr(rom, rec_addr(n, so))
                if d is None:
                    ok = False
                    break
            if not ok:
                break
            n += 1
        self.n = n
        self.by_dest = {}
        for i in range(n):
            for name, so in LANGS:
                _, d, _ = read_ptr(rom, rec_addr(i, so))
                self.by_dest.setdefault(d, []).append((i, name))
        self.sorted_dests = sorted(self.by_dest)

    def inside(self, lo, hi):
        """Destinos da tabela com lo < d < hi (estritamente dentro)."""
        a = bisect.bisect_right(self.sorted_dests, lo)
        b = bisect.bisect_left(self.sorted_dests, hi)
        res = []
        for d in self.sorted_dests[a:b]:
            for (i, name) in self.by_dest[d]:
                res.append((d, i, name))
        return res

    def same_dest(self, dest, me):
        return [(i, name) for (i, name) in self.by_dest.get(dest, []) if (i, name) != me]


def embedded_pointers(rom, lo, hi):
    """Valores alinhados a 4 com cara de ponteiro GBA fisicamente dentro de [lo, hi)."""
    if hi - lo > EMBED_SCAN_CAP:
        return None
    res = []
    start = (lo + 3) & ~3
    for off in range(start, hi - 3, 4):
        v = int.from_bytes(rom[off:off + 4], 'little')
        if GBA_BASE <= v < GBA_BASE + len(rom):
            res.append((off, v - GBA_BASE))
    return res


def fmt_list(items, fmt):
    shown = [fmt(x) for x in items[:LIST_CAP]]
    s = ', '.join(shown)
    if len(items) > LIST_CAP:
        s += f', ... (+{len(items) - LIST_CAP})'
    return s


# --------------------------------------------------------------------- dump

def hexdump(rom, lo, hi, marks, max_bytes, indent='    '):
    """Dump com linhas alinhadas a 16. marks: {offset: rótulo}."""
    lo = max(0, lo) & ~0xF
    hi = min(len(rom), (hi + 15) & ~0xF)
    if hi - lo <= max_bytes:
        ranges = [(lo, hi)]
    else:
        half = (max_bytes // 2) & ~0xF
        ranges = [(lo, lo + half), (hi - half, hi)]
    lines = []
    for ri, (a, b) in enumerate(ranges):
        if ri == 1:
            lines.append(f'{indent}... {ranges[1][0] - ranges[0][1]} bytes omitidos ...')
        for addr in range(a, b, 16):
            row = rom[addr:addr + 16]
            hexs = ' '.join(f'{x:02X}' for x in row).ljust(47)
            asc = ''.join(chr(x) if 0x20 <= x <= 0x7E else '.' for x in row)
            notes = [f'{lab}@{off - addr:X}' for off, lab in sorted(marks.items())
                     if addr <= off < addr + 16]
            tail = ('  <- ' + ', '.join(notes)) if notes else ''
            lines.append(f'{indent}{addr:08X}  {hexs}  |{asc}|{tail}')
    return lines


# ------------------------------------------------------------------ análise

def analyze(rom, ctx, idx, lang, so, args):
    r = {'idx': idx, 'lang': lang, 'slot_off': so, 'valid': False}
    paddr = rec_addr(idx, so)
    raw, dest, status = read_ptr(rom, paddr)
    r.update(paddr=paddr, raw=raw, dest=dest, status=status)

    out('')
    out(f'--- Registro #{idx} | {lang} | +{so:02X} ' + '-' * 40)
    out(f'  endereço do ponteiro : {hx(paddr)}   valor bruto: '
        + (f'0x{raw:08X}' if raw is not None else 'n/a'))
    if dest is None:
        out(f'  destino              : INVÁLIDO ({status})')
        return r
    r['valid'] = True
    out(f'  destino              : {hx(dest)}')

    # --- FF 0A 00 anterior / seguinte
    p = rom.rfind(PAT, 0, dest)                     # termina em ou antes do destino
    n = rom.find(PAT, dest)                         # começa em ou depois do destino
    straddle = [s for s in (dest - 2, dest - 1)
                if s >= 0 and rom[s:s + 3] == PAT]
    p_end = p + 3 if p >= 0 else None
    n_end = n + 3 if n >= 0 else None
    r.update(prev=p if p >= 0 else None, next=n if n >= 0 else None)

    if p >= 0:
        out(f'  FF 0A 00 anterior    : {hx(p)}  (termina em {hx(p_end)}; '
            f'{dest - p_end} byte(s) antes do destino)')
    else:
        out('  FF 0A 00 anterior    : nenhum antes do destino')
    if n >= 0:
        out(f'  FF 0A 00 seguinte    : {hx(n)}  (a {n - dest} byte(s) do destino; '
            f'termina em {hx(n_end)})')
    else:
        out('  FF 0A 00 seguinte    : nenhum depois do destino')
    if straddle:
        out(f'  [!] um FF 0A 00 em {hx(straddle[0])} ATRAVESSA o destino '
            f'(começa antes e termina depois dele)')

    # --- próximo ponteiro da mesma coluna
    naddr = rec_addr(idx + 1, so)
    nraw, ndest, nstatus = read_ptr(rom, naddr)
    r.update(ndest=ndest)
    if ndest is None:
        out(f'  próximo ponteiro     : #{idx + 1} {lang} @ {hx(naddr)}  -> INVÁLIDO ({nstatus}; '
            f'fim da tabela?)')
    else:
        out(f'  próximo ponteiro     : #{idx + 1} {lang} @ {hx(naddr)}  valor 0x{nraw:08X}')
        out(f'  próximo destino      : {hx(ndest)}')
        out(f'  próximo - destino    : {sdist(ndest - dest)}')
    if n >= 0:
        out(f'  destino -> FF 0A 00 seguinte (início) : {n - dest} bytes '
            f'(mensagem com terminador = {n_end - dest} bytes)')

    # --- lacuna entre fim do FF 0A 00 seguinte e o próximo destino
    if ndest is not None and n >= 0:
        out(f'  fim do FF 0A 00 seguinte -> próximo destino : {ndest - n_end:+d} bytes')
    if ndest is not None and ndest > dest:
        cnt = rom.count(PAT, dest, ndest)
        out(f'  ocorrências de FF 0A 00 em [destino, próximo destino) : {cnt}')
        r['cnt_between'] = cnt

    # ---------------- SINALIZADORES ----------------
    out('  SINALIZADORES')
    # 1) destino imediatamente depois de FF 0A 00
    imed = (p_end == dest) if p >= 0 else False
    starts_with = (n == dest)
    r.update(imed=imed, starts_with=starts_with)
    out(f'    [{"SIM" if imed else "NAO"}] destino fica imediatamente depois de FF 0A 00'
        + (f' (o anterior termina exatamente em {hx(dest)})' if imed else ''))
    if starts_with:
        out('    [SIM] o próprio destino COMEÇA com FF 0A 00')

    # 2) próximo FF 0A 00 antes do próximo ponteiro
    if ndest is None:
        flag2, why = None, 'sem próximo destino'
    elif ndest <= dest:
        flag2, why = None, f'próximo destino ({hx(ndest)}) não é maior que o destino'
    elif n < 0:
        flag2, why = False, 'não há FF 0A 00 seguinte'
    elif n_end <= ndest:
        flag2, why = True, f'FF 0A 00 termina em {hx(n_end)} <= {hx(ndest)}'
    elif n < ndest:
        flag2, why = 'parcial', f'próximo destino {hx(ndest)} cai DENTRO do FF 0A 00 ({hx(n)}..{hx(n_end)})'
    else:
        flag2, why = False, f'FF 0A 00 começa em {hx(n)} >= próximo destino {hx(ndest)}'
    r['flag2'] = flag2
    label2 = {True: 'SIM', False: 'NAO', None: 'N/A', 'parcial': 'PARCIAL'}[flag2]
    out(f'    [{label2}] o próximo FF 0A 00 ocorre antes do próximo ponteiro  ({why})')

    # 3) outros ponteiros dentro do intervalo
    me = (idx, lang)
    same = ctx.same_dest(dest, me)
    r['same_dest'] = len(same)
    if same:
        out(f'    [info] outros ponteiros da tabela com o MESMO destino: '
            + fmt_list(same, lambda x: f'#{x[0]} {x[1]}'))

    others = []
    if n >= 0:
        lo, hi = dest, n_end
        tin = [t for t in ctx.inside(lo, hi) if not (t[1] == idx and t[2] == lang)]
        emb = embedded_pointers(rom, lo, hi)
        r.update(tab_in=len(tin), emb_in=None if emb is None else len(emb))
        out(f'    [{"SIM" if tin else "NAO"}] destinos de OUTROS ponteiros da tabela dentro de '
            f'[{hx(lo)}, {hx(hi)})  ->  {len(tin)}'
            + (': ' + fmt_list(tin, lambda x: f'{hx(x[0])} (#{x[1]} {x[2]})') if tin else ''))
        if emb is None:
            out('    [n/a] intervalo grande demais para varrer ponteiros embutidos')
        else:
            out(f'    [{"SIM" if emb else "NAO"}] valores com cara de ponteiro GBA gravados dentro '
                f'do intervalo (alinhados a 4)  ->  {len(emb)}'
                + (': ' + fmt_list(emb, lambda x: f'em {hx(x[0])} -> {hx(x[1])}') if emb else ''))
    else:
        r.update(tab_in=None, emb_in=None)
        out('    [n/a] sem FF 0A 00 seguinte: intervalo principal indefinido')

    if ndest is not None and ndest > dest:
        tin2 = [t for t in ctx.inside(dest, ndest) if not (t[1] == idx and t[2] == lang)]
        r['tab_in2'] = len(tin2)
        out(f'    [{"SIM" if tin2 else "NAO"}] destinos de OUTROS ponteiros da tabela dentro de '
            f'[destino, próximo destino) = [{hx(dest)}, {hx(ndest)})  ->  {len(tin2)}'
            + (': ' + fmt_list(tin2, lambda x: f'{hx(x[0])} (#{x[1]} {x[2]})') if tin2 else ''))

    # ---------------- DUMP ----------------
    lo = dest - args.antes
    if n >= 0:
        hi = n_end + args.depois
    else:
        hi = dest + 64
    marks = {dest: 'destino'}
    if p >= 0:
        marks[p] = 'FF0A00-anterior'
    if n >= 0 and n not in marks:
        marks[n] = 'FF0A00-seguinte'
    elif n >= 0:
        marks[n] = marks[n] + '+FF0A00-seguinte'
    if ndest is not None:
        if lo <= ndest < hi:
            marks[ndest] = (marks[ndest] + '+' if ndest in marks else '') + 'prox-destino'
    out(f'  dump [{hx(max(0, lo))} .. {hx(min(len(rom), hi))}), linhas alinhadas a 16 '
        f'(@N = coluna do byte na linha):')
    for line in hexdump(rom, lo, hi, marks, args.max_dump):
        out(line)
    if ndest is not None and not (lo <= ndest < hi):
        out(f'    (próximo destino {hx(ndest)} fica fora da janela do dump)')
    return r


# ------------------------------------------------------------------- resumo

def summary(results):
    out('')
    out('=' * 100)
    out('RESUMO (uma linha por ponteiro)')
    out('=' * 100)
    out('  legenda: ANT = bytes entre o fim do FF 0A 00 anterior e o destino | SEG = bytes do destino até o')
    out('           início do FF 0A 00 seguinte | PROX = próximo destino - destino | LAC = bytes entre o fim do')
    out('           FF 0A 00 seguinte e o próximo destino | IMED = destino logo após FF 0A 00 |')
    out('           FFPP = FF 0A 00 seguinte antes do próximo ponteiro | TAB/EMB = outros ponteiros dentro')
    out('')
    out(f'  {"reg":>4} {"idioma":<8} {"destino":<10} {"ANT":>7} {"SEG":>7} {"PROX":>8} {"LAC":>7} '
        f'{"IMED":<5} {"FFPP":<8} {"TAB":>4} {"EMB":>4}')
    for r in results:
        if not r['valid']:
            out(f'  {r["idx"]:>4} {r["lang"]:<8} inválido')
            continue
        d = r['dest']
        ant = (d - (r['prev'] + 3)) if r['prev'] is not None else None
        seg = (r['next'] - d) if r['next'] is not None else None
        prox = (r['ndest'] - d) if r['ndest'] is not None else None
        lac = (r['ndest'] - (r['next'] + 3)) if (r['ndest'] is not None and r['next'] is not None) else None
        f = lambda v: '-' if v is None else str(v)
        ffpp = {True: 'SIM', False: 'NAO', None: 'N/A', 'parcial': 'PARCIAL'}[r['flag2']]
        out(f'  {r["idx"]:>4} {r["lang"]:<8} {hx(d):<10} {f(ant):>7} {f(seg):>7} {f(prox):>8} '
            f'{f(lac):>7} {"SIM" if r["imed"] else "NAO":<5} {ffpp:<8} '
            f'{f(r.get("tab_in")):>4} {f(r.get("emb_in")):>4}')

    ok = [r for r in results if r['valid']]
    out('')
    out('  Contagens (somente observações, sem interpretação):')
    out(f'    ponteiros válidos analisados                         : {len(ok)}')
    out(f'    destino imediatamente após FF 0A 00                  : '
        f'{sum(1 for r in ok if r["imed"])}/{len(ok)}')
    out(f'    destino que COMEÇA com FF 0A 00                      : '
        f'{sum(1 for r in ok if r["starts_with"])}/{len(ok)}')
    comp = [r for r in ok if r['flag2'] is not None]
    out(f'    FF 0A 00 seguinte antes do próximo ponteiro          : '
        f'{sum(1 for r in comp if r["flag2"] is True)}/{len(comp)} (comparáveis)')
    lac0 = [r for r in ok if r['ndest'] is not None and r['next'] is not None
            and r['ndest'] - (r['next'] + 3) == 0]
    out(f'    próximo destino == fim do FF 0A 00 seguinte (LAC=0)  : {len(lac0)}/{len(comp)}')
    out(f'    com outros destinos da tabela dentro de [dest, FF0A00]: '
        f'{sum(1 for r in ok if r.get("tab_in"))}')
    out(f'    com ponteiros embutidos dentro de [dest, FF0A00]     : '
        f'{sum(1 for r in ok if r.get("emb_in"))}')
    out(f'    com mais de um FF 0A 00 em [dest, próximo destino)   : '
        f'{sum(1 for r in ok if r.get("cnt_between", 0) > 1)}')
    out(f'    com ponteiro de outro slot/registro no MESMO destino : '
        f'{sum(1 for r in ok if r.get("same_dest"))}')
    out('')


# --------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(
        description='Relação entre ponteiros da tabela e FF 0A 00 (somente leitura).',
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument('rom', help='arquivo .gba (Mario & Luigi: Superstar Saga, Europe)')
    ap.add_argument('--registros', default=','.join(map(str, DEFAULT_RECORDS)),
                    help='registros a analisar, ex. 0,1,2,50 ou 0-3 (padrão 0,1,2,50)')
    ap.add_argument('--antes', type=int, default=16,
                    help='bytes de dump ANTES do destino (padrão 16)')
    ap.add_argument('--depois', type=int, default=16,
                    help='bytes de dump DEPOIS do FF 0A 00 seguinte (padrão 16)')
    ap.add_argument('--max-dump', type=int, default=512,
                    help='máximo de bytes por dump; maior que isso omite o meio (padrão 512)')
    ap.add_argument('--saida', default=None, help='grava a saída também neste arquivo')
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
    args.antes = max(0, args.antes)
    args.depois = max(0, args.depois)
    args.max_dump = max(32, args.max_dump)

    out('=' * 78)
    out('ROM')
    out('=' * 78)
    out(f'  arquivo : {args.rom}')
    out(f'  tamanho : {len(rom):,} bytes ({len(rom) / 1048576:.2f} MB)   '
        f'CRC32: {zlib.crc32(rom) & 0xFFFFFFFF:08X}')
    if len(rom) >= 0xC0:
        title = rom[0xA0:0xAC].decode('ascii', 'replace').rstrip('\x00 ')
        code = rom[0xAC:0xB0].decode('ascii', 'replace')
        out(f'  título  : {title!r}   código: {code!r}   versão: {rom[0xBC]}   '
            f'(nenhuma validação de versão é feita)')
    out(f'  tabela  : base {hx(TABLE_BASE)}  stride 0x{STRIDE:X}  slots: '
        + ', '.join(f'+{so:02X} {n}' for n, so in LANGS))
    out(f'  padrão procurado: FF 0A 00')
    out(f'  total de ocorrências de FF 0A 00 na ROM inteira: {rom.count(PAT):,}')

    ctx = TableCtx(rom)
    out(f'  extensão da tabela: {ctx.n} registro(s) consecutivo(s) com os 5 ponteiros válidos '
        f'a partir da base ({len(ctx.by_dest)} destinos distintos)')
    for i in records:
        if i >= ctx.n:
            out(f'  [aviso] registro #{i} está além da extensão medida ({ctx.n}); '
                f'será lido mesmo assim.')

    results = []
    for idx in records:
        out('')
        out('=' * 78)
        out(f'REGISTRO #{idx}  @ {hx(rec_addr(idx, 0))}')
        out('=' * 78)
        for lang, so in LANGS:
            results.append(analyze(rom, ctx, idx, lang, so, args))

    summary(results)

    if args.saida:
        try:
            with open(args.saida, 'w', encoding='utf-8') as f:
                f.write('\n'.join(out.lines) + '\n')
            print(f'(saída gravada em {args.saida})')
        except OSError as e:
            print(f'Falha ao gravar {args.saida}: {e}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
