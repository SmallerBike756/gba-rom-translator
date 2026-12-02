#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
investigar_tabelas.py — script de INVESTIGAÇÃO (independente dos módulos gba_*).

Somente leitura: nunca grava na ROM. Não interpreta comandos FF xx; só mostra
bytes. Os offsets padrão abaixo são ESPECÍFICOS do caso de estudo
Mario & Luigi: Superstar Saga e existem só neste script de investigação.

MODO 1 — comparar duas regiões de tabela (padrão):
    python investigar_tabelas.py "arquivo.gba"
    python investigar_tabelas.py "arquivo.gba" --a 0x4E8B44 --b 0x4EA614 --registros 10

MODO 2 — destinos de um registro (ativado por --registro):
    python investigar_tabelas.py "arquivo.gba" --registro 0 --base 0x4EA614
    python investigar_tabelas.py "arquivo.gba" --registro 0,3,5-7 --base 0x4EA614 --bytes 96

Opcional em qualquer modo:
    --saida relatorio.txt    também grava a saída em arquivo (para enviar)
"""

import argparse
import sys
import zlib

GBA_BASE = 0x08000000
GBA_END = 0x09FFFFFF          # fim do espaço de ROM (32 MB)
DEFAULT_A = 0x4E8B44          # default usado hoje pelo código (block_repointer)
DEFAULT_B = 0x4EA614          # encontrado na análise real
TEXT_WINDOW = 32              # bytes examinados em cada destino (heurística)
TEXT_RUN = 4                  # trecho mínimo de ASCII imprimível consecutivo
RUN_CAP = 20000               # limite de registros ao medir a extensão da tabela


# --------------------------------------------------------------------- saída

class Out:
    def __init__(self):
        self.lines = []

    def __call__(self, text=''):
        print(text)
        self.lines.append(text)


out = Out()


# ------------------------------------------------------------------- helpers

def parse_int(s):
    s = str(s).strip()
    try:
        return int(s, 0)
    except ValueError:
        return int(s, 16)


def parse_indices(s):
    """'0,3,5-7' -> [0, 3, 5, 6, 7]"""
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


def u32(rom, off):
    if off < 0 or off + 4 > len(rom):
        return None
    return int.from_bytes(rom[off:off + 4], 'little')


def classify(rom_len, val):
    """Retorna (status, offset_destino|None)."""
    if val is None:
        return 'fora_da_rom', None
    if val == 0:
        return 'zero', None
    if val < GBA_BASE or val > GBA_END:
        return 'nao_ptr', None
    dest = val - GBA_BASE
    if dest >= rom_len:
        return 'alem_da_rom', None
    return 'ok', dest


def read_record(rom, base, idx, stride, nfields):
    off = base + idx * stride
    if off < 0 or off + stride > len(rom):
        return None
    fields = []
    for k in range(nfields):
        val = u32(rom, off + k * 4)
        status, dest = classify(len(rom), val)
        fields.append({'raw': val, 'status': status, 'dest': dest})
    return {'idx': idx, 'off': off, 'fields': fields}


def read_records(rom, base, count, stride, nfields):
    recs = []
    for i in range(count):
        r = read_record(rom, base, i, stride, nfields)
        if r is None:
            break
        recs.append(r)
    return recs


def has_readable_run(rom, dest, n=TEXT_WINDOW, run=TEXT_RUN):
    """True se há >= `run` bytes ASCII imprimíveis seguidos nos primeiros `n`
    bytes do destino. Dica simples de "parece texto"; não interpreta nada."""
    cur = 0
    for b in rom[dest:dest + n]:
        cur = cur + 1 if 0x20 <= b <= 0x7E else 0
        if cur >= run:
            return True
    return False


def hexdump(data, start, width=16, indent='      '):
    lines = []
    for i in range(0, len(data), width):
        row = data[i:i + width]
        hx = ' '.join(f'{b:02X}' for b in row).ljust(width * 3 - 1)
        asc = ''.join(chr(b) if 0x20 <= b <= 0x7E else '.' for b in row)
        lines.append(f'{indent}{start + i:08X}  {hx}  |{asc}|')
    return lines


def short(f):
    if f['status'] == 'ok':
        return f"{f['raw']:08X}->0x{f['dest']:06X}"
    tag = {'zero': 'zero', 'nao_ptr': 'nao-ptr', 'alem_da_rom': 'alem-ROM',
           'fora_da_rom': 'fora'}[f['status']]
    raw = f"{f['raw']:08X}" if f['raw'] is not None else '--------'
    return f"{raw}:{tag}".ljust(17)


# --------------------------------------------------------------- cabeçalho

def print_header(rom, path):
    out('=' * 78)
    out('ROM')
    out('=' * 78)
    out(f'  arquivo : {path}')
    out(f'  tamanho : {len(rom):,} bytes ({len(rom) / 1048576:.2f} MB)')
    out(f'  CRC32   : {zlib.crc32(rom) & 0xFFFFFFFF:08X}')
    if len(rom) >= 0xC0:
        title = rom[0xA0:0xAC].decode('ascii', 'replace').rstrip('\x00 ')
        code = rom[0xAC:0xB0].decode('ascii', 'replace')
        maker = rom[0xB0:0xB2].decode('ascii', 'replace')
        out(f'  título  : {title!r}   código: {code!r}   maker: {maker!r}   '
            f'versão: {rom[0xBC]}')
        out(f'  byte fixo 0xB2 = 0x{rom[0xB2]:02X} '
            f'({"ok, cabeçalho GBA plausível" if rom[0xB2] == 0x96 else "INESPERADO (esperado 0x96)"})')
    else:
        out('  ROM menor que o cabeçalho GBA (0xC0 bytes).')
    out()


# --------------------------------------------------------------- estatísticas

def count_run(rom, base, direction, stride, nfields):
    """Registros consecutivos com TODOS os campos válidos, andando para
    frente (+1) ou para trás (-1) a partir de `base` (inclusive no +1,
    começando em base-stride no -1)."""
    n = 0
    i = 0 if direction > 0 else -1
    while n < RUN_CAP:
        r = read_record(rom, base, i, stride, nfields)
        if r is None or any(f['status'] != 'ok' for f in r['fields']):
            break
        n += 1
        i += direction
    return n


def table_stats(rom, base, recs, stride, nfields):
    n = len(recs)
    st = {'n': n}
    st['slot_valid'] = [sum(1 for r in recs if r['fields'][k]['status'] == 'ok')
                        for k in range(nfields)]
    complete = [r for r in recs if all(f['status'] == 'ok' for f in r['fields'])]
    st['complete'] = len(complete)

    distinct = [len({f['dest'] for f in r['fields']}) for r in complete]
    st['all_distinct'] = sum(1 for d in distinct if d == nfields)
    st['some_shared'] = len(complete) - st['all_distinct']

    st['slots_ascending'] = sum(
        1 for r in complete
        if all(r['fields'][k]['dest'] < r['fields'][k + 1]['dest']
               for k in range(nfields - 1)))

    # monotonia entre registros consecutivos, por slot
    mono = []
    for k in range(nfields):
        pairs = [(recs[i]['fields'][k], recs[i + 1]['fields'][k])
                 for i in range(n - 1)]
        ok_pairs = [(a, b) for a, b in pairs
                    if a['status'] == 'ok' and b['status'] == 'ok']
        mono.append((sum(1 for a, b in ok_pairs if b['dest'] > a['dest']),
                     len(ok_pairs)))
    st['mono'] = mono

    st['align4'] = [sum(1 for r in recs if r['fields'][k]['status'] == 'ok'
                        and r['fields'][k]['dest'] % 4 == 0)
                    for k in range(nfields)]

    txt = []
    for k in range(nfields):
        vals = [has_readable_run(rom, r['fields'][k]['dest'])
                for r in recs if r['fields'][k]['status'] == 'ok']
        txt.append(sum(vals) / len(vals) if vals else None)   # fração 0..1
    st['text'] = txt

    st['run_fwd'] = count_run(rom, base, +1, stride, nfields)
    st['run_back'] = count_run(rom, base, -1, stride, nfields)
    return st


def print_table(title, base, recs, st, stride, nfields):
    out('=' * 78)
    out(f'{title}: 0x{base:08X}   ({len(recs)} registros de 0x{stride:X} bytes lidos)')
    out('=' * 78)
    if not recs:
        out('  (nenhum registro legível: offset fora da ROM)')
        out()
        return
    out('  campos: valor_bruto->offset_ROM  |  zero / nao-ptr / alem-ROM = inválido')
    for r in recs:
        cols = '  '.join(short(f) for f in r['fields'])
        out(f"  #{r['idx']:<2} @0x{r['off']:06X}  {cols}")
    out()
    n = st['n']
    out('  Resumo')
    out(f"    campos válidos por slot : "
        + '  '.join(f'+{k * 4:02X}:{v}/{n}' for k, v in enumerate(st['slot_valid'])))
    out(f"    registros com {nfields}/{nfields} válidos : {st['complete']}/{n}")
    if st['complete']:
        out(f"      destinos todos distintos : {st['all_distinct']}   "
            f"com destino repetido: {st['some_shared']}")
        out(f"      slots em ordem crescente (+00<+04<...): {st['slots_ascending']}")
    out('    crescente entre registros (por slot): '
        + '  '.join(f'+{k * 4:02X}:{a}/{b}' for k, (a, b) in enumerate(st['mono'])))
    out('    destinos alinhados a 4 bytes        : '
        + '  '.join(f'+{k * 4:02X}:{v}' for k, v in enumerate(st['align4'])))
    out(f'    fração de destinos com >= {TEXT_RUN} bytes ASCII imprimíveis seguidos nos '
        f'primeiros {TEXT_WINDOW} bytes (dica de "parece texto"):')
    out('      ' + '  '.join(
        f'+{k * 4:02X}:' + (f'{v:.2f}' if v is not None else ' n/a')
        for k, v in enumerate(st['text'])))
    out(f"    extensão: {st['run_fwd']} registro(s) completo(s) consecutivo(s) a partir daqui, "
        f"{st['run_back']} antes daqui")
    out()


# ---------------------------------------------------------------- comparação

def looks_like_multilang(st, nfields):
    """Heurística grosseira (NÃO é prova): >=80% de registros completos,
    destinos distintos e bytes majoritariamente imprimíveis em todos os slots."""
    if st['n'] == 0:
        return False
    if st['complete'] < 0.8 * st['n']:
        return False
    if st['all_distinct'] < 0.8 * st['complete']:
        return False
    return all(t is not None and t >= 0.8 for t in st['text'])


def compare(a, b, stA, stB, stride, nfields):
    out('=' * 78)
    out('COMPARAÇÃO')
    out('=' * 78)
    delta = b - a
    out(f'  B - A = 0x{delta:X} ({delta:+d} bytes)   '
        f'(B - A) mod 0x{stride:X} = 0x{delta % stride:X}')
    if delta % stride == 0:
        out('    -> mesma "grade" de registros: B poderia ser continuação/recuo da mesma tabela.')
    else:
        out('    -> fases diferentes: A e B NÃO caem na mesma grade de registros; '
            'não podem ser a mesma tabela lida com o mesmo stride.')
    a_end = a + stA['run_fwd'] * stride
    b_end = b + stB['run_fwd'] * stride
    out(f'  região completa contígua de A : 0x{a:06X} - 0x{a_end:06X} '
        f'({stA["run_fwd"]} reg.)')
    out(f'  região completa contígua de B : 0x{b:06X} - 0x{b_end:06X} '
        f'({stB["run_fwd"]} reg.)')
    if a < b_end and b < a_end:
        out('    -> as regiões se sobrepõem.')
    else:
        out('    -> as regiões não se sobrepõem.')
    out()

    out('  Perfil lado a lado (A | B)')
    rows = [
        ('registros completos', f"{stA['complete']}/{stA['n']}", f"{stB['complete']}/{stB['n']}"),
        ('destinos todos distintos', str(stA['all_distinct']), str(stB['all_distinct'])),
        ('com destino repetido', str(stA['some_shared']), str(stB['some_shared'])),
        ('slots crescentes no reg.', str(stA['slots_ascending']), str(stB['slots_ascending'])),
        ('extensão (reg. completos)', str(stA['run_fwd']), str(stB['run_fwd'])),
        ('válidos por slot', '/'.join(map(str, stA['slot_valid'])),
         '/'.join(map(str, stB['slot_valid']))),
        ('parece texto, fração/slot',
         '/'.join('-' if t is None else f'{t:.2f}' for t in stA['text']),
         '/'.join('-' if t is None else f'{t:.2f}' for t in stB['text'])),
    ]
    for name, va, vb in rows:
        out(f'    {name:<28} {va:<26} | {vb}')
    out()

    la, lb = looks_like_multilang(stA, nfields), looks_like_multilang(stB, nfields)
    out('  Leitura (heurística, não é prova):')
    out(f'    A parece tabela de {nfields} campos-ponteiro para texto? {"SIM" if la else "NAO"}')
    out(f'    B parece tabela de {nfields} campos-ponteiro para texto? {"SIM" if lb else "NAO"}')
    if la and lb:
        out('    -> as duas têm a mesma "cara". Veja extensão e fase acima; '
            'rode o modo --registro em ambas e compare os textos.')
    elif la:
        out('    -> só A tem o perfil esperado.')
    elif lb:
        out('    -> só B tem o perfil esperado.')
    else:
        out('    -> nenhuma tem o perfil esperado com estes parâmetros '
            '(confira stride/campos ou os offsets).')
    out()
    out('  Nota: "parece texto" é só uma dica (trecho ASCII legível); o encoding do '
        'jogo pode ser outro e comandos FF xx não foram interpretados.')
    out()


# ------------------------------------------------------------ modo registro

def mode_registro(rom, base, indices, nbytes, stride, nfields):
    out('=' * 78)
    out(f'DESTINOS DOS REGISTROS — tabela em 0x{base:08X}, stride 0x{stride:X}')
    out('=' * 78)
    for idx in indices:
        rec = read_record(rom, base, idx, stride, nfields)
        out()
        if rec is None:
            out(f'#{idx}: registro fora da ROM (offset 0x{base + idx * stride:X}).')
            continue
        out(f"REGISTRO #{idx}  @0x{rec['off']:06X}")
        nxt = read_record(rom, base, idx + 1, stride, nfields)
        dests = sorted({f['dest'] for f in rec['fields'] if f['status'] == 'ok'})
        for k, f in enumerate(rec['fields']):
            raw = f"{f['raw']:08X}" if f['raw'] is not None else '--------'
            out(f"  +{k * 4:02X}  valor 0x{raw}  ->  "
                + (f"offset ROM 0x{f['dest']:06X}" if f['status'] == 'ok'
                   else f"INVÁLIDO ({f['status']})"))
            if f['status'] != 'ok':
                continue
            d = f['dest']
            sharing = [f'+{j * 4:02X}' for j, g in enumerate(rec['fields'])
                       if j != k and g['status'] == 'ok' and g['dest'] == d]
            if sharing:
                out(f"       mesmo destino de: {', '.join(sharing)}")
            pos = dests.index(d)
            if pos + 1 < len(dests):
                out(f"       distância até o próximo destino deste registro: "
                    f"0x{dests[pos + 1] - d:X} ({dests[pos + 1] - d} bytes)")
            else:
                out('       (é o último destino em ordem crescente neste registro)')
            if nxt and nxt['fields'][k]['status'] == 'ok':
                out(f"       mesmo slot no registro #{idx + 1}: 0x{nxt['fields'][k]['dest']:06X} "
                    f"(delta {nxt['fields'][k]['dest'] - d:+d})")
            data = bytes(rom[d:d + nbytes])
            out(f'       primeiros {len(data)} bytes (hex | ASCII; "." = byte não imprimível):')
            for line in hexdump(data, d, indent='         '):
                out(line)
    out()


# --------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(
        description='Investigação de tabelas de ponteiros em ROM GBA (somente leitura).',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    ap.add_argument('rom', help='arquivo .gba')
    ap.add_argument('--a', default=hex(DEFAULT_A), help=f'tabela A (padrão {hex(DEFAULT_A)})')
    ap.add_argument('--b', default=hex(DEFAULT_B), help=f'tabela B (padrão {hex(DEFAULT_B)})')
    ap.add_argument('--registros', type=int, default=10,
                    help='quantos registros ler por tabela (padrão 10)')
    ap.add_argument('--stride', default='0x14', help='bytes por registro (padrão 0x14)')
    ap.add_argument('--campos', type=int, default=5,
                    help='ponteiros por registro (padrão 5)')
    ap.add_argument('--registro', default=None,
                    help='ATIVA o modo 2: índice(s) do registro, ex. 0  ou  0,3,5-7')
    ap.add_argument('--base', default=hex(DEFAULT_B),
                    help=f'(modo 2) offset da tabela (padrão {hex(DEFAULT_B)})')
    ap.add_argument('--bytes', type=int, default=64,
                    help='(modo 2) bytes de dump por destino (padrão 64)')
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
        stride = parse_int(args.stride)
        nfields = args.campos
        a, b, base = parse_int(args.a), parse_int(args.b), parse_int(args.base)
        indices = parse_indices(args.registro) if args.registro is not None else None
    except ValueError as e:
        print(f'Argumento inválido: {e}')
        return 1
    if stride < nfields * 4 or stride <= 0:
        print(f'Stride 0x{stride:X} é menor que {nfields} ponteiros ({nfields * 4} bytes).')
        return 1

    print_header(rom, args.rom)

    if indices is not None:
        mode_registro(rom, base, indices, max(1, args.bytes), stride, nfields)
    else:
        recA = read_records(rom, a, args.registros, stride, nfields)
        recB = read_records(rom, b, args.registros, stride, nfields)
        stA = table_stats(rom, a, recA, stride, nfields)
        stB = table_stats(rom, b, recB, stride, nfields)
        print_table('TABELA A', a, recA, stA, stride, nfields)
        print_table('TABELA B', b, recB, stB, stride, nfields)
        compare(a, b, stA, stB, stride, nfields)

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
