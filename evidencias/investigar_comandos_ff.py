#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
investigar_comandos_ff.py — investigação SOMENTE LEITURA dos comandos FF.

Não modifica a ROM nem nenhum arquivo gba_*.py. Apenas IMPORTA gba_table_text
(mesma leitura de tabela e mesmo Codec do censo). Rode na pasta do projeto.

Objetivo: reunir evidência para CONGELAR comprimentos e argumentos dos
comandos FF antes de implementar gba_text_format.py. NÃO atribui semântica:
os rótulos são observações; a tabela candidata de comprimentos abaixo é só
HIPÓTESE (vem dos comentários da .tbl e do censo) e é testada, não assumida.

Uso:
    python investigar_comandos_ff.py ROM.gba --profile profiles/mario_luigi_ss.json \
        --tbl minha.tbl --saida rel_comandos_ff.txt --json rel_comandos_ff.json
"""
import argparse
import json
import math
import sys
import zlib
from collections import Counter, defaultdict

import gba_table_text as tt

FF = 0xFF
SPRITES = {0x1C, 0x1D, 0x1E, 0x1F}

# HIPÓTESE de comprimento total (inclui o FF). Fonte: comentários da .tbl + censo.
CAND = {
    0x00: 2, 0x01: 3, 0x03: 2, 0x04: 2, 0x05: 2,
    0x0B: 3, 0x0C: 3, 0x0D: 3, 0x0E: 3, 0x0F: 3, 0x10: 3, 0x11: 3,
    0x20: 2, 0x24: 2, 0x25: 2, 0x29: 2, 0x2B: 2, 0x2D: 2,
    0x30: 2, 0x31: 2, 0x32: 2, 0x33: 2, 0x34: 2, 0x35: 2,
    0x41: 2, 0x6E: 2,
}

OUT = []


def out(s=''):
    OUT.append(s)


def hx(b):
    return ' '.join(f'{x:02X}' for x in b)


def ch(v):
    return chr(v) if 0x20 <= v < 0x7F else '·'


def pct(a, b):
    return f'{100.0 * a / b:5.1f}%' if b else '   -  '


def title(s):
    out()
    out('=' * 96)
    out(s)
    out('=' * 96)


# ------------------------------------------------------------------ carga
def load_messages(rom, profile):
    table = tt.Table(rom, profile)
    entries, problems = tt.extract_entries(rom, profile, tt.Codec.ascii(), table, slots=['all'])
    msgs = {}
    for e in entries:
        si = profile.slot_index(e['slot'])
        data = bytes.fromhex(e['original_hex'])
        for rec in e['records']:
            msgs[(rec, si)] = data
    return table, msgs, problems


# ------------------------------------------------------------------ parser conservador
def parse(data, cand, dec):
    """Tokeniza segundo as regras CONGELADAS (hipótese de comprimento = cand).
    Retorna lista de (kind, ini, fim, op).  kind: cmd/unk/lone/trunc/text/raw."""
    toks = []
    i, n = 0, len(data)
    while i < n:
        b = data[i]
        if b == FF:
            if i + 1 >= n or data[i + 1] == FF:
                toks.append(('lone', i, i + 1, None))
                i += 1
                continue
            x = data[i + 1]
            L = cand.get(x)
            if L is None:
                toks.append(('unk', i, i + 2, x))
                i += 2
            elif i + L > n:
                toks.append(('trunc', i, n, x))
                i = n
            else:
                toks.append(('cmd', i, i + L, x))
                i += L
        elif b in dec:
            j = i
            while j < n and data[j] != FF and data[j] in dec:
                j += 1
            toks.append(('text', i, j, None))
            i = j
        else:
            j = i
            while j < n and data[j] != FF and data[j] not in dec:
                j += 1
            toks.append(('raw', i, j, None))
            i = j
    return toks


def header_len(data, dec):
    """Bytes <0x20 iniciais (máx. 2) — medição, sem assumir que é cabeçalho."""
    k = 0
    while k < 2 and k < len(data) and data[k] < 0x20:
        k += 1
    return k


def strays(msgs, cand, dec):
    """Bytes 'raw' fora de comando, fora do cabeçalho de até 2 bytes iniciais e
    fora de sprites 1C..1F. Retorna Counter(valor) e lista de contextos."""
    c = Counter()
    ctx = Counter()
    for key, d in msgs.items():
        h = header_len(d, dec)
        for kind, a, b, op in parse(d, cand, dec):
            if kind != 'raw':
                continue
            for p in range(a, b):
                if p < h or d[p] in SPRITES:
                    continue
                c[d[p]] += 1
                ctx[(hx(d[max(0, p - 3):p]), f'{d[p]:02X}', hx(d[p + 1:p + 4]))] += 1
    return c, ctx


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return float('nan')
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx == 0 or sy == 0:
        return float('nan')
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def tvd(c1, c2):
    t1, t2 = sum(c1.values()), sum(c2.values())
    if not t1 or not t2:
        return float('nan')
    keys = set(c1) | set(c2)
    return 0.5 * sum(abs(c1.get(k, 0) / t1 - c2.get(k, 0) / t2) for k in keys)


# ------------------------------------------------------------------ análises
def a_overview(msgs, slots):
    title('1. VISÃO GERAL')
    nb = sum(len(d) for d in msgs.values())
    nff = sum(d.count(FF) for d in msgs.values())
    out(f'  mensagens: {len(msgs)}   bytes (sem terminador): {nb:,}   bytes FF: {nff:,}')
    out(f'  slots: {", ".join(slots)}')


def a_naive_x(msgs, slots, dec):
    """Y completo por X (varredura ingênua: todo FF conta, como no censo)."""
    title('2. O QUE VEM DEPOIS DE CADA FF X (Y = byte após X) — histograma COMPLETO de Y')
    ylang = defaultdict(lambda: defaultdict(Counter))  # x -> lang -> Counter(y)
    yall = defaultdict(Counter)
    nlang = defaultdict(Counter)
    for (rec, si), d in msgs.items():
        for i, b in enumerate(d):
            if b != FF:
                continue
            if i + 1 >= len(d):
                nlang['END'][si] += 1
                yall['END'][None] += 1
                continue
            x = d[i + 1]
            y = d[i + 2] if i + 2 < len(d) else None
            yall[x][y] += 1
            nlang[x][si] += 1
            ylang[x][si][y] += 1
    ref00 = yall[0x00]
    ref20 = yall[0x20]
    result = {}
    out('  X   n      %FF   por idioma                          Y: fim/FF/ctrl/ascii/alto   distintos  TVD×00  TVD×20')
    tot = sum(sum(c.values()) for c in yall.values())
    for x in sorted(k for k in yall if k != 'END'):
        c = yall[x]
        n = sum(c.values())
        e = c.get(None, 0)
        f = c.get(FF, 0)
        ct = sum(v for k, v in c.items() if k is not None and k != FF and k < 0x20)
        asc = sum(v for k, v in c.items() if k is not None and 0x20 <= k < 0x80)
        hi = sum(v for k, v in c.items() if k is not None and 0x80 <= k < 0xFF)
        langs = '/'.join(str(nlang[x][si]) for si in range(len(slots)))
        dist = len([k for k in c if k not in (None, FF)])
        out(f' {x:02X} {n:6d} {pct(n, tot)}  {langs:<34} {pct(e,n)}/{pct(f,n)}/{pct(ct,n)}/{pct(asc,n)}/{pct(hi,n)}  {dist:5d}   {tvd(c, ref00):.2f}    {tvd(c, ref20):.2f}')
        top = c.most_common(12)
        out('       top Y: ' + '  '.join(
            ('FIM' if k is None else f'{k:02X}{"("+ch(k)+")" if 0x20<=k<0x7F else ""}') + f'×{v}' for k, v in top))
        result[f'{x:02X}'] = {
            'n': n, 'por_idioma': [nlang[x][si] for si in range(len(slots))],
            'Y': {('FIM' if k is None else f'{k:02X}'): v for k, v in sorted(c.items(), key=lambda kv: -kv[1])},
        }
    if nlang['END']:
        out(f'  FF como último byte da mensagem: {sum(nlang["END"].values())}  por idioma: ' +
            '/'.join(str(nlang['END'][si]) for si in range(len(slots))))
    out('  (TVD = distância de variação total do histograma de Y contra o de FF 00 / FF 20 —')
    out('   referências assumidas SEM argumento. TVD baixa = Y se comporta como "o que vem depois";')
    out('   TVD alta = Y tem distribuição própria (argumento provável). É indicador, não prova.)')
    return result


def a_candidate_parse(msgs, dec):
    title('3. TESTE DE PARSE EXAUSTIVO com a tabela candidata (regras conservadoras congeladas)')
    kinds = Counter()
    unk = Counter()
    lone = []
    trunc = []
    nmsg_clean = 0
    for key, d in msgs.items():
        toks = parse(d, CAND, dec)
        bad = False
        for kind, a, b, op in toks:
            kinds[kind] += 1
            if kind == 'unk':
                unk[op] += 1
                bad = True
            elif kind == 'lone':
                lone.append((key, a))
                bad = True
            elif kind == 'trunc':
                trunc.append((key, a, op))
                bad = True
        if not bad:
            nmsg_clean += 1
    out(f'  tokens por tipo: ' + ', '.join(f'{k}={v:,}' for k, v in sorted(kinds.items())))
    out(f'  mensagens sem unk/lone/trunc: {nmsg_clean:,} de {len(msgs):,}')
    out(f'  FF X com X fora da tabela (unk): {sum(unk.values())}  ' +
        (', '.join(f'{k:02X}×{v}' for k, v in unk.most_common()) or '-'))
    out(f'  FF solto (FF FF ou FF final) (lone): {len(lone)}')
    out(f'  comando truncado no fim da mensagem (trunc): {len(trunc)}')
    return lone, trunc


def a_strays(msgs, dec):
    title('4. BYTES "SOLTOS" (raw fora de comando, fora de cabeçalho ≤2 bytes e de sprites 1C..1F)')
    out('  Mede se a tabela candidata deixa bytes de argumento vazando para o texto.')
    base, ctx = strays(msgs, CAND, dec)
    out(f'  tabela candidata: total de bytes soltos = {sum(base.values()):,}  '
        f'valores distintos = {len(base)}')
    for v, n in base.most_common(20):
        out(f'     {v:02X} ({ch(v)}) ×{n}')
    if ctx:
        out('  contextos mais frequentes (3 bytes antes | byte | 3 bytes depois):')
        for (pre, b, post), n in ctx.most_common(12):
            out(f'     [{pre:>8}] {b} [{post:<8}]  ×{n}')
    out()
    out('  Experimento: inverter o comprimento de UM opcode por vez (2↔3) e comparar o total de bytes soltos.')
    out('  Δ < 0 = a alternativa deixa MENOS bytes soltos (evidência a favor de inverter).')
    out('   op   L_cand  L_alt   soltos(alt)    Δ')
    total0 = sum(base.values())
    flips = {}
    for op in sorted(CAND):
        alt = dict(CAND)
        alt[op] = 5 - CAND[op]
        c, _ = strays(msgs, alt, dec)
        t = sum(c.values())
        flips[f'{op:02X}'] = t - total0
        out(f'   {op:02X}     {CAND[op]}       {alt[op]}      {t:9,d}   {t - total0:+,d}')
    return flips


def a_header(msgs, slots, dec):
    title('5. INÍCIO DA MENSAGEM (bytes < 0x20 antes do 1º FF/texto) — cabeçalho?')
    runs = Counter()
    pairs = Counter()
    bylang = defaultdict(Counter)
    after = Counter()
    for (rec, si), d in msgs.items():
        k = 0
        while k < len(d) and d[k] < 0x20:
            k += 1
        runs[k] += 1
        bylang[si][k] += 1
        if k >= 2:
            pairs[(d[0], d[1])] += 1
            after[hx(d[k:k + 3])] += 1
    out('  tamanho da corrida inicial de bytes <0x20:  ' +
        ', '.join(f'{k}B×{v}' for k, v in sorted(runs.items())))
    for si, s in enumerate(slots):
        out(f'     {s:<8}: ' + ', '.join(f'{k}B×{v}' for k, v in sorted(bylang[si].items())))
    b0 = Counter(p[0] for p in pairs.elements())
    b1 = Counter(p[1] for p in pairs.elements())
    out(f'  1º byte (valores distintos {len(b0)}): ' + ', '.join(f'{k:02X}×{v}' for k, v in sorted(b0.items())))
    out(f'  2º byte (valores distintos {len(b1)}): ' + ', '.join(f'{k:02X}×{v}' for k, v in sorted(b1.items())))
    out('  3 bytes que vêm logo depois da corrida: ' +
        ', '.join(f'[{k}]×{v}' for k, v in after.most_common(8)))
    # correlação com largura/linhas
    xs0, ml, xs1, nl = [], [], [], []
    by_b0 = defaultdict(list)
    by_b1 = defaultdict(list)
    for (rec, si), d in msgs.items():
        k = 0
        while k < len(d) and d[k] < 0x20:
            k += 1
        if k != 2:
            continue
        maxline, cur, lines_p1, first_page_done, curlines = 0, 0, 1, False, 1
        for kind, a, b, op in parse(d, CAND, dec):
            if kind == 'text':
                cur += b - a
            elif kind == 'cmd' and op == 0x00:
                maxline = max(maxline, cur)
                cur = 0
                if not first_page_done:
                    curlines += 1
            elif kind == 'cmd' and op == 0x11:
                maxline = max(maxline, cur)
                cur = 0
                first_page_done = True
        maxline = max(maxline, cur)
        xs0.append(d[0]); ml.append(maxline)
        xs1.append(d[1]); nl.append(curlines)
        by_b0[d[0]].append(maxline)
        by_b1[d[1]].append(curlines)
    out(f'  mensagens com corrida de exatamente 2 bytes: {len(xs0):,}')
    out(f'  correlação de Pearson: 1º byte × maior linha (nº de chars de texto): {pearson(xs0, ml):+.3f}')
    out(f'  correlação de Pearson: 2º byte × nº de linhas da 1ª página (FF 00 + 1): {pearson(xs1, nl):+.3f}')
    out('  1º byte → média / máx. da maior linha:')
    for k in sorted(by_b0):
        v = by_b0[k]
        out(f'     {k:02X} ({k:2d}): n={len(v):5d}  média={sum(v)/len(v):5.1f}  máx={max(v):3d}')
    out('  2º byte → média de linhas na 1ª página:')
    for k in sorted(by_b1):
        v = by_b1[k]
        out(f'     {k:02X} ({k:2d}): n={len(v):5d}  média={sum(v)/len(v):4.2f}  máx={max(v)}')
    return {'runs': dict(runs), 'b0': {f'{k:02X}': v for k, v in b0.items()},
            'b1': {f'{k:02X}': v for k, v in b1.items()},
            'corr_b0_maxline': pearson(xs0, ml), 'corr_b1_lines': pearson(xs1, nl)}


def ctx_of(d, p, w=8):
    a = max(0, p - w)
    return f'{hx(d[a:p])} [{d[p]:02X}] {hx(d[p + 1:p + 1 + w])}'


def a_lone(msgs, slots, lone, trunc):
    title('6. FF SOLTO (FF FF / FF FINAL) E COMANDOS TRUNCADOS — contexto em hex')
    out(f'  lone: {len(lone)}   trunc: {len(trunc)}')
    by = Counter()
    for (rec, si), a in lone:
        by[si] += 1
    out('  lone por idioma: ' + ', '.join(f'{slots[si]}={n}' for si, n in sorted(by.items())))
    for (rec, si), a in lone[:30]:
        d = msgs[(rec, si)]
        kind = 'FIM' if a + 1 >= len(d) else 'FF FF'
        out(f'   #{rec:<5} {slots[si]:<8} off={a:<4} len={len(d):<4} {kind:<5} {ctx_of(d, a)}')
    if len(lone) > 30:
        out(f'   ... {len(lone) - 30} omitidos')
    for (rec, si), a, op in trunc[:15]:
        d = msgs[(rec, si)]
        out(f'   TRUNC #{rec:<5} {slots[si]:<8} off={a} op={op:02X} {ctx_of(d, a)}')


def a_misc_bytes(msgs, slots, dec):
    title('7. BYTES < 0x20 E NÃO MAPEADOS FORA DE COMANDO; SPRITES; CHAVES')
    c = Counter()
    sprite_pairs = Counter()
    for (rec, si), d in msgs.items():
        h = header_len(d, dec)
        toks = parse(d, CAND, dec)
        for kind, a, b, op in toks:
            if kind != 'raw':
                continue
            seg = d[a:b]
            for p in range(a, b):
                if p < h:
                    continue
                c[d[p]] += 1
            for p in range(a, b - 1):
                if d[p] in (0x1C, 0x1E) and d[p + 1] == d[p] + 1:
                    sprite_pairs[(d[p], d[p + 1])] += 1
    out('  valores de bytes soltos (inclui sprites): ' + ', '.join(f'{v:02X}×{n}' for v, n in sorted(c.items())))
    out('  pares de sprite adjacentes: ' + (', '.join(f'{a:02X} {b:02X}×{n}' for (a, b), n in sprite_pairs.items()) or '-'))
    nb = Counter()
    for d in msgs.values():
        for i, b in enumerate(d):
            if b in (0x7B, 0x7D, 0x7F):
                nb[b] += 1
    out('  bytes 7B/7D/7F nas mensagens: ' + (', '.join(f'{b:02X}×{n}' for b, n in sorted(nb.items())) or 'nenhum'))
    # bytes >=0x80 não mapeados fora de FF 0C
    hi = Counter()
    hictx = defaultdict(Counter)
    for (rec, si), d in msgs.items():
        for kind, a, b, op in parse(d, CAND, dec):
            if kind == 'cmd':
                continue
            for p in range(a, b):
                if d[p] >= 0x80 and d[p] not in dec and d[p] != FF:
                    hi[d[p]] += 1
                    hictx[d[p]][(hx(d[max(0, p - 2):p]), hx(d[p + 1:p + 3]))] += 1
    out('  bytes >= 0x80 não mapeados na .tbl FORA de comandos conhecidos:')
    if not hi:
        out('     nenhum')
    for v, n in sorted(hi.items()):
        out(f'     {v:02X} ×{n}   contextos: ' + '; '.join(f'[{a}]·[{b}]×{k}' for (a, b), k in hictx[v].most_common(4)))


def a_parity(msgs, slots, nrec):
    title('8. PARIDADE ENTRE IDIOMAS: por registro, mesmo nº de ocorrências de cada FF X?')
    per = {}
    for si in range(len(slots)):
        for rec in range(nrec):
            d = msgs.get((rec, si))
            if d is None:
                continue
            cnt = Counter()
            for i, b in enumerate(d):
                if b == FF and i + 1 < len(d):
                    cnt[d[i + 1]] += 1
            per[(rec, si)] = cnt
    ops = sorted({x for c in per.values() for x in c})
    out('  op    iguais nos 5 idiomas   iguais nos 4 não-English   mensagens com ≥1 por idioma (' +
        '/'.join(s[:3] for s in slots) + ')')
    res = {}
    for x in ops:
        eq5 = eq4 = tot = 0
        has = [0] * len(slots)
        for rec in range(nrec):
            if not all((rec, si) in per for si in range(len(slots))):
                continue
            tot += 1
            v = [per[(rec, si)].get(x, 0) for si in range(len(slots))]
            eq5 += len(set(v)) == 1
            eq4 += len(set(v[1:])) == 1
            for si in range(len(slots)):
                has[si] += v[si] > 0
        res[f'{x:02X}'] = {'eq5': eq5 / tot, 'eq4': eq4 / tot}
        out(f'  {x:02X}    {pct(eq5, tot)}                {pct(eq4, tot)}                  ' + '/'.join(str(h) for h in has))
    return res


def a_ff35(msgs, slots, dec):
    title('9. FF 35 (e 34/31/32/33): onde aparece em cada idioma')
    out('  Padrão de início: [cabeçalho ≤2B] + sequência dos primeiros comandos, por idioma.')
    starts = defaultdict(Counter)
    for (rec, si), d in msgs.items():
        k = 0
        while k < len(d) and d[k] < 0x20 and k < 2:
            k += 1
        toks = parse(d, CAND, dec)
        seq = []
        for kind, a, b, op in toks:
            if a < k:
                continue
            if kind == 'cmd':
                seq.append(hx(d[a:b]).replace(' ', ''))
            elif kind == 'text':
                seq.append('T')
                break
            elif kind == 'raw':
                seq.append('R')
                break
            else:
                seq.append(kind)
                break
            if len(seq) >= 4:
                break
        starts[si][' '.join(seq)] += 1
    for si, s in enumerate(slots):
        tot = sum(starts[si].values())
        out(f'  {s}:')
        for k, v in starts[si].most_common(6):
            out(f'      {pct(v, tot)}  {v:5d}  {k}')
    # contextos do FF35 em English
    ctxc = Counter()
    for (rec, si), d in msgs.items():
        if si != 0:
            continue
        for i in range(len(d) - 1):
            if d[i] == FF and d[i + 1] == 0x35:
                ctxc[(hx(d[max(0, i - 4):i]), hx(d[i + 2:i + 5]))] += 1
    out('  English: contextos de FF 35 (4 bytes antes | FF 35 | 3 bytes depois), mais frequentes:')
    for (pre, post), n in ctxc.most_common(10):
        out(f'      [{pre:>11}] FF 35 [{post:<8}] ×{n}')
    # mensagens English sem FF35 em registros onde os outros têm
    only_other = 0
    both = 0
    nrec = max(r for r, _ in msgs) + 1
    for rec in range(nrec):
        if not all((rec, si) in msgs for si in range(len(slots))):
            continue
        en = b'\xff\x35' in msgs[(rec, 0)]
        ot = all(b'\xff\x35' in msgs[(rec, si)] for si in range(1, len(slots)))
        if ot and not en:
            only_other += 1
        if ot and en:
            both += 1
    out(f'  registros em que os 4 não-English têm FF 35 e o English NÃO: {only_other}; todos têm: {both}')


def a_ends(msgs, slots, dec):
    title('10. COMO AS MENSAGENS TERMINAM (últimos bytes antes do terminador FF 0A 00)')
    tails = Counter()
    last_cmd = Counter()
    for (rec, si), d in msgs.items():
        tails[hx(d[-3:])] += 1
        toks = parse(d, CAND, dec)
        if toks:
            kind, a, b, op = toks[-1]
            last_cmd[(kind, hx(d[a:b]) if kind != 'text' else 'texto')] += 1
    out(f'  mensagens que terminam exatamente em FF 0C FF: {tails.get("FF 0C FF", 0)}')
    out('  últimos 3 bytes mais frequentes: ' + ', '.join(f'[{k}]×{v}' for k, v in tails.most_common(10)))
    out('  último token: ' + ', '.join(f'{k[0]}:{k[1]}×{v}' for k, v in last_cmd.most_common(10)))


def a_runs(msgs, dec):
    title('11. SEQUÊNCIAS DE COMANDOS CONSECUTIVOS (entre trechos de texto) — estrutura')
    runs = Counter()
    for d in msgs.values():
        cur = []
        for kind, a, b, op in parse(d, CAND, dec):
            if kind == 'cmd':
                cur.append(hx(d[a:b]).replace(' ', ''))
            else:
                if cur:
                    runs[' '.join(cur)] += 1
                cur = []
        if cur:
            runs[' '.join(cur)] += 1
    out('  25 sequências mais frequentes:')
    for k, v in runs.most_common(25):
        out(f'     ×{v:<6} {k}')
    return runs


def a_ff0a(msgs):
    title('12. FF 0A DENTRO DAS MENSAGENS (o terminador é FF 0A 00)')
    n = 0
    for d in msgs.values():
        n += d.count(b'\xff\x0a')
    out(f'  ocorrências de FF 0A dentro de corpos de mensagem: {n}')


def a_stray_ctx(msgs, dec):
    title('14. BYTES SOLTOS (corridas raw fora de comando): token ANTERIOR e SEGUINTE')
    out('  Cada corrida raw (exceto o cabeçalho inicial) com o que vem antes/depois. Sem interpretar.')
    runs = Counter()
    prev = defaultdict(Counter)
    nxt = defaultdict(Counter)

    def desc(d, t):
        if t is None:
            return 'FIM/INI'
        kind, a, b, op = t
        if kind == 'cmd':
            return 'cmd:' + hx(d[a:b]).replace(' ', '')
        return kind

    for d in msgs.values():
        toks = parse(d, CAND, dec)
        for i, t in enumerate(toks):
            kind, a, b, op = t
            if kind != 'raw' or a == 0:
                continue
            key = hx(d[a:b])
            runs[key] += 1
            prev[key][desc(d, toks[i - 1] if i else None)] += 1
            nxt[key][desc(d, toks[i + 1] if i + 1 < len(toks) else None)] += 1
    out('  corrida (hex)        n    anterior (top 3)                         seguinte (top 3)')
    for key, n in runs.most_common(30):
        pv = ', '.join(f'{k}×{v}' for k, v in prev[key].most_common(3))
        nx = ', '.join(f'{k}×{v}' for k, v in nxt[key].most_common(3))
        out(f'  {key:<14} {n:5d}    {pv:<40} {nx}')


def a_ff0c(msgs, slots, dec):
    title('13. FF 0C — argumento: valores e contexto (hipótese: contador de pausa)')
    pv = Counter()
    after_punct = Counter()
    for (rec, si), d in msgs.items():
        for i in range(len(d) - 2):
            if d[i] == FF and d[i + 1] == 0x0C:
                pv[d[i + 2]] += 1
                prev = d[i - 1] if i else None
                after_punct[(chr(prev) if prev is not None and 0x20 <= prev < 0x7F else (f'{prev:02X}' if prev is not None else 'INI'))] += 1
    out('  valor do byte após FF 0C (todos):')
    out('     ' + '  '.join(f'{v:02X}{"("+ch(v)+")" if 0x20<=v<0x7F else ""}×{n}' for v, n in sorted(pv.items())))
    mult5 = sum(n for v, n in pv.items() if v % 5 == 0)
    mult10 = sum(n for v, n in pv.items() if v % 10 == 0)
    tot = sum(pv.values())
    out(f'  múltiplos de 5: {pct(mult5, tot)}   múltiplos de 10: {pct(mult10, tot)}   total {tot}')
    out('  byte imediatamente ANTES de FF 0C (top 12): ' +
        ', '.join(f'{k}×{n}' for k, n in after_punct.most_common(12)))
    return {f'{v:02X}': n for v, n in sorted(pv.items())}


def main():
    ap = argparse.ArgumentParser(description='Investigação dos comandos FF (somente leitura)')
    ap.add_argument('rom')
    ap.add_argument('--profile', required=True)
    ap.add_argument('--tbl', required=True)
    ap.add_argument('--saida', default='rel_comandos_ff.txt')
    ap.add_argument('--json', default='rel_comandos_ff.json')
    args = ap.parse_args()

    profile = tt.load_profile(args.profile)
    rom = tt.read_rom(args.rom)
    codec = tt.Codec.from_tbl(args.tbl)
    dec = codec.dec
    table, msgs, problems = load_messages(rom, profile)
    slots = profile.slot_names
    nrec = max(r for r, _ in msgs) + 1

    out('INVESTIGAÇÃO DOS COMANDOS FF (somente leitura)')
    out(f'  ROM: {args.rom}   {len(rom):,} bytes   CRC32 {zlib.crc32(rom) & 0xFFFFFFFF:08X}')
    out(f'  perfil: {profile.name}   terminador {profile.terminator.hex().upper()}   .tbl: {args.tbl}')
    out(f'  problemas na extração: {len(problems)}')
    out('  Tabela candidata de comprimentos (HIPÓTESE testada aqui): ' +
        ', '.join(f'{k:02X}:{v}' for k, v in sorted(CAND.items())))

    a_overview(msgs, slots)
    res = {}
    res['y'] = a_naive_x(msgs, slots, dec)
    lone, trunc = a_candidate_parse(msgs, dec)
    res['flips'] = a_strays(msgs, dec)
    res['header'] = a_header(msgs, slots, dec)
    a_lone(msgs, slots, lone, trunc)
    a_misc_bytes(msgs, slots, dec)
    res['parity'] = a_parity(msgs, slots, nrec)
    a_ff35(msgs, slots, dec)
    a_ends(msgs, slots, dec)
    runs = a_runs(msgs, dec)
    a_ff0a(msgs)
    res['ff0c'] = a_ff0c(msgs, slots, dec)
    a_stray_ctx(msgs, dec)

    with open(args.saida, 'w', encoding='utf-8') as f:
        f.write('\n'.join(OUT) + '\n')
    with open(args.json, 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=1, default=str)
    print(f'relatório: {args.saida}   json: {args.json}   ({len(OUT)} linhas)')


if __name__ == '__main__':
    main()
