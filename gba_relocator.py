#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_relocator.py — Relocação/reinserção de texto (módulo pequeno e independente)

Ideia:
    tradução → bytes → espaço livre → grava → atualiza ponteiros → verifica

Camadas (de baixo para cima):
    1. Ponteiros   offset_to_pointer / pointer_to_offset / read_pointer / write_pointer
    2. Relocator   aloca espaço livre (0xFF), grava a mensagem e atualiza as
                   referências recebidas. Cada chamada é tudo-ou-nada.
    3. Entradas    relocate_entries() aplica uma lista de entradas JSON, nos dois
                   formatos do projeto:
                     * legado   (gba_extractor):  'pointer_locations', 'encoded_bytes'
                     * tabela   (gba_table_text): 'ptr_locations', 'original_hex', 'parts'

O módulo NÃO decide quais ponteiros existem: usa exatamente as referências que a
entrada traz (as mesmas que o extrator encontrou). Nada é presumido sobre tabela,
stride ou slot. Referências que não apontem para o destino original abortam a
entrada antes de qualquer escrita. Com warn_unlisted_refs=True, ponteiros extras
para o mesmo destino são apenas avisados (nunca alterados).

Bytes especiais: a codificação é delegada ao que o projeto já tem
(Codec de gba_table_text, ou encode_string de gba_inserter). Aqui nada é
reinterpretado — só se anexa o terminador.

Uso:
    python gba_relocator.py <entradas.json> <rom.gba> [--table T.tbl] [--dry-run]
"""

import argparse
import json
import os
import sys
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional

from gba_utils import GBA_ROM_BASE

ROM_LIMIT = 0x02000000     # 32 MB: tudo que um ponteiro 0x08xxxxxx/0x09xxxxxx alcança
MIB = 1 << 20
ALIGN = 4
MIN_FREE_RUN = 64          # cauda 0xFF mínima para contar como espaço livre
TAIL_GUARD = 16            # folga após o último byte != 0xFF (pode ser um terminador 0xFF)


class RelocationError(Exception):
    """Falha ao relocar/gravar (nada foi alterado na ROM)."""


class NoSpaceError(RelocationError):
    """Sem espaço livre (ou limite de 32 MB / região ocupada)."""


# =============================================================================
# 1. PONTEIROS
# =============================================================================

def offset_to_pointer(offset: int) -> int:
    """Offset de ROM → ponteiro GBA (0x08000000 + offset)."""
    if not 0 <= offset < ROM_LIMIT:
        raise ValueError(f'offset fora da ROM GBA (0..0x{ROM_LIMIT - 1:X}): {offset:#x}')
    return GBA_ROM_BASE + offset


def pointer_to_offset(pointer: int, rom_size: Optional[int] = None) -> int:
    """Ponteiro GBA → offset de ROM. Com rom_size, exige offset < rom_size."""
    off = pointer - GBA_ROM_BASE
    if not 0 <= off < ROM_LIMIT:
        raise ValueError(f'não é um ponteiro de ROM GBA: {pointer:#010x}')
    if rom_size is not None and off >= rom_size:
        raise ValueError(f'ponteiro {pointer:#010x} aponta além do fim da ROM')
    return off


def read_pointer(rom, loc: int) -> int:
    """Lê o ponteiro (4 bytes LE) em `loc` e devolve o offset de destino."""
    if loc < 0 or loc + 4 > len(rom):
        raise ValueError(f'local de ponteiro fora da ROM: {loc:#x}')
    return pointer_to_offset(int.from_bytes(rom[loc:loc + 4], 'little'))


def write_pointer(rom: bytearray, loc: int, offset: int) -> None:
    rom[loc:loc + 4] = offset_to_pointer(offset).to_bytes(4, 'little')


def find_references(rom, offset: int, align: int = ALIGN) -> List[int]:
    """Todos os locais (alinhados) da ROM cujo valor é o ponteiro para `offset`."""
    needle = offset_to_pointer(offset).to_bytes(4, 'little')
    found, pos = [], rom.find(needle)
    while pos >= 0:
        if pos % align == 0:
            found.append(pos)
        pos = rom.find(needle, pos + 1)
    return found


def align_up(v: int, a: int = ALIGN) -> int:
    return (v + a - 1) // a * a


# =============================================================================
# 2. RELOCATOR
# =============================================================================

@dataclass
class Result:
    status: str                  # 'relocated' | 'in_place'
    old_offset: int
    new_offset: int
    size: int                    # bytes gravados, incluindo o terminador
    pointers_updated: int = 0
    warnings: List[str] = field(default_factory=list)


def default_alloc_start(rom) -> int:
    """Início da cauda 0xFF da ROM (com folga), ou o fim da ROM se não houver cauda."""
    end_data = len(rom.rstrip(b'\xff'))
    if len(rom) - end_data >= MIN_FREE_RUN:
        return align_up(end_data + TAIL_GUARD)
    return align_up(len(rom))


def verify_relocation(rom, refs: Iterable[int], new_offset: int,
                      body: bytes, terminator: bytes) -> List[str]:
    """Confere se cada referência aponta para `new_offset` e se lá está body+terminador."""
    problems = []
    for loc in refs:
        try:
            if read_pointer(rom, loc) != new_offset:
                problems.append(f'referência 0x{loc:06X} não aponta para 0x{new_offset:06X}')
        except ValueError as ex:
            problems.append(f'referência 0x{loc:06X}: {ex}')
    want = bytes(body) + bytes(terminator)
    if bytes(rom[new_offset:new_offset + len(want)]) != want:
        problems.append(f'bytes em 0x{new_offset:06X} diferem da mensagem gravada')
    return problems


class Relocator:
    """
    Grava mensagens em espaço livre e atualiza ponteiros. `rom` deve ser bytearray
    (é modificado e pode crescer). O espaço novo é alocado em sequência, alinhado a 4.
    """

    def __init__(self, rom: bytearray, terminator: bytes = b'\x00', *,
                 alloc_start: Optional[int] = None, expand: bool = True,
                 limit: int = ROM_LIMIT):
        if not isinstance(rom, bytearray):
            raise TypeError('rom deve ser bytearray')
        if not terminator:
            raise ValueError('terminador vazio')
        self.rom = rom
        self.terminator = bytes(terminator)
        self.expand = expand
        self.limit = min(limit, ROM_LIMIT)
        self._explicit = alloc_start
        self._cursor: Optional[int] = None
        self.alloc_start: Optional[int] = None    # definido na primeira alocação

    # ---- helpers
    def _message(self, body: bytes, terminator: Optional[bytes]) -> bytes:
        term = bytes(terminator or self.terminator)
        data = bytes(body) + term
        if data.find(term) != len(body):
            raise RelocationError('a mensagem contém o terminador antes do fim')
        return data

    def _allocate(self, size: int) -> int:
        if self._cursor is None:
            self._cursor = (align_up(self._explicit) if self._explicit is not None
                            else default_alloc_start(self.rom))
            self.alloc_start = self._cursor
        off = align_up(self._cursor)
        end = off + size
        if end > self.limit:
            raise NoSpaceError(f'precisa de até 0x{end:X}, limite 0x{self.limit:X}')
        if self.rom[off:min(end, len(self.rom))].strip(b'\xff'):
            raise NoSpaceError(f'região 0x{off:06X}.. não está livre (contém bytes != 0xFF)')
        if end > len(self.rom):
            if not self.expand:
                raise NoSpaceError('sem espaço livre na ROM e expansão desativada')
            new_len = min(self.limit, align_up(end, MIB))
            self.rom.extend(b'\xff' * (new_len - len(self.rom)))
        return off

    # ---- operações
    def relocate(self, body: bytes, old_offset: int, refs: Iterable[int], *,
                 terminator: Optional[bytes] = None,
                 warn_unlisted: bool = False) -> Result:
        """Grava body+terminador em espaço novo e aponta todas as `refs` para lá."""
        data = self._message(body, terminator)
        term = bytes(terminator or self.terminator)
        refs = list(dict.fromkeys(refs))
        if not refs:
            raise RelocationError('nenhuma referência para atualizar')
        rom = self.rom

        # 1) valida TUDO antes de escrever
        for loc in refs:
            try:
                cur = read_pointer(rom, loc)
            except ValueError as ex:
                raise RelocationError(f'referência 0x{loc:06X} inválida: {ex}')
            if cur != old_offset:
                raise RelocationError(
                    f'referência 0x{loc:06X} aponta para 0x{cur:06X}, '
                    f'não para 0x{old_offset:06X}')
        warnings = []
        if warn_unlisted:
            extra = [a for a in find_references(rom, old_offset) if a not in refs]
            if extra:
                warnings.append(
                    f'{len(extra)} ponteiro(s) não listado(s) para 0x{old_offset:06X} '
                    f'continuam no texto antigo: ' + ', '.join(f'0x{a:06X}' for a in extra[:5]))
        new_off = self._allocate(len(data))

        # 2) grava + atualiza ponteiros
        saved = [(loc, bytes(rom[loc:loc + 4])) for loc in refs]
        rom[new_off:new_off + len(data)] = data
        for loc in refs:
            write_pointer(rom, loc, new_off)

        # 3) verifica; se falhar, desfaz
        problems = verify_relocation(rom, refs, new_off, body, term)
        if problems:
            for loc, raw in saved:
                rom[loc:loc + 4] = raw
            rom[new_off:new_off + len(data)] = b'\xff' * len(data)
            raise RelocationError('verificação falhou: ' + '; '.join(problems))

        self._cursor = new_off + len(data)
        return Result('relocated', old_offset, new_off, len(data), len(refs), warnings)

    def write_in_place(self, body: bytes, offset: int, capacity: int, *,
                       terminator: Optional[bytes] = None) -> Result:
        """Grava no lugar, só se body+terminador couber em `capacity`. Nunca trunca."""
        data = self._message(body, terminator)
        if len(data) > capacity:
            raise NoSpaceError(f'{len(data)} bytes não cabem em {capacity} bytes')
        if offset < 0 or offset + len(data) > len(self.rom):
            raise RelocationError(f'destino 0x{offset:X} fora da ROM')
        self.rom[offset:offset + len(data)] = data
        if bytes(self.rom[offset:offset + len(data)]) != data:
            raise RelocationError('verificação falhou na gravação in-place')
        return Result('in_place', offset, offset, len(data), 0)


# =============================================================================
# 3. ENTRADAS JSON (formato legado e formato gba-table-text/1)
# =============================================================================

def entry_refs(entry: dict) -> List[int]:
    raw = entry.get('ptr_locations') or entry.get('pointer_locations') or []
    return [int(str(x), 16) for x in raw]


def entry_original(entry: dict) -> Optional[bytes]:
    """Bytes originais da mensagem (sem terminador), se a entrada os registra."""
    for key in ('original_hex', 'encoded_bytes'):
        if entry.get(key) is not None:
            return bytes.fromhex(entry[key])
    return None


def legacy_encoder(encode_table: Dict[str, int]) -> Callable[[dict], Optional[bytes]]:
    """Formato legado: mesma codificação de gba_inserter.encode_string ({XX} = byte direto)."""
    from gba_inserter import encode_string

    def enc(entry: dict) -> Optional[bytes]:
        text = (entry.get('translation') or '').strip()
        if not text:
            return None
        return encode_string(text, encode_table, 0)[:-1]    # remove o terminador de teste
    return enc


def table_text_encoder(codec) -> Callable[[dict], Optional[bytes]]:
    """Formato gba-table-text/1: Codec sem perda + conferência dos bytes raw (comandos)."""
    from gba_table_text import TableTextError, check_tags

    def enc(entry: dict) -> Optional[bytes]:
        parts_in = entry.get('translation_parts')
        text = entry.get('translation') or ''
        try:
            if parts_in:
                parts = [dict(p) for p in parts_in]
            elif text:
                parts = codec.parse_text(text)
            else:
                return None
            body = codec.encode_parts(parts)
            if parts_in and text and codec.encode_text(text) != body:
                raise ValueError("'translation' e 'translation_parts' divergem")
            errs, _ = check_tags(entry['parts'], parts)
        except TableTextError as ex:
            raise ValueError(str(ex))
        if errs:
            raise ValueError('; '.join(errs))
        return body
    return enc


@dataclass
class BatchResult:
    ok: bool
    rom: Optional[bytearray]
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    stats: Dict[str, int] = field(default_factory=dict)
    alloc_start: Optional[int] = None


def relocate_entries(rom, entries: List[dict],
                     encoder: Callable[[dict], Optional[bytes]],
                     terminator: bytes = b'\x00', *,
                     alloc_start: Optional[int] = None, expand: bool = True,
                     in_place_if_fits: bool = False, skip_errors: bool = False,
                     warn_unlisted_refs: bool = False,
                     limit: int = ROM_LIMIT) -> BatchResult:
    """
    Aplica as traduções de `entries` sobre uma CÓPIA da ROM.

    Por entrada:
      * sem tradução                      → 'untranslated' (nada gravado)
      * bytes iguais aos originais        → 'noop'         (nada gravado)
      * com referências                   → relocada para espaço novo (padrão)
      * sem referências (modo RAW)        → in-place, só se couber; senão ERRO (não trunca)
      * in_place_if_fits=True             → se couber, grava no lugar mesmo havendo
                                            referências. Cuidado: ponteiros para o MEIO
                                            do texto antigo passam a ver o texto novo.

    Tudo-ou-nada: com erros e sem skip_errors, devolve ok=False e rom=None.
    Terminador por entrada: 'terminator_hex' da entrada, senão `terminator`.
    """
    work = bytearray(rom)
    rl = Relocator(work, terminator, alloc_start=alloc_start, expand=expand, limit=limit)
    res = BatchResult(ok=False, rom=None)
    counts: Counter = Counter()
    applied: List[dict] = []

    for e in entries:
        eid = e.get('id') or e.get('offset_hex', '?')
        try:
            body = encoder(e)
            if body is None:
                e['status'] = 'untranslated'
                counts['untranslated'] += 1
                continue
            term = bytes.fromhex(e['terminator_hex']) if e.get('terminator_hex') else bytes(terminator)
            offset = int(str(e['offset_hex']), 16)
            refs, orig = entry_refs(e), entry_original(e)

            if orig is not None:
                if bytes(work[offset:offset + len(orig)]) != orig:
                    raise RelocationError(
                        f'bytes da ROM em 0x{offset:06X} não conferem com o original do JSON '
                        '(JSON de outra ROM/versão?)')
                if body == orig:
                    e['status'] = 'noop'
                    counts['noop'] += 1
                    continue

            capacity = e.get('raw_size')
            if capacity is None and orig is not None:
                capacity = len(orig) + len(term)
            fits = capacity is not None and len(body) + len(term) <= capacity

            if refs and not (in_place_if_fits and fits):
                r = rl.relocate(body, offset, refs, terminator=term,
                                warn_unlisted=warn_unlisted_refs)
            elif fits:
                r = rl.write_in_place(body, offset, capacity, terminator=term)
            elif refs:   # inalcançável, mantido por clareza
                raise RelocationError('não foi possível gravar')
            else:
                raise NoSpaceError(
                    'sem ponteiros para atualizar e a tradução '
                    f'({len(body) + len(term)} bytes) excede o espaço original '
                    f'({capacity if capacity is not None else "desconhecido"}); não será truncada')
        except (RelocationError, ValueError, KeyError, TypeError) as ex:
            e['status'] = 'error'
            e['status_detail'] = str(ex)
            res.errors.append(f'{eid}: {ex}')
            counts['error'] += 1
            continue

        e['status'] = r.status
        e.pop('status_detail', None)
        e['new_offset_hex'] = f'0x{r.new_offset:08X}'
        e['new_size'] = r.size
        e['pointers_updated'] = r.pointers_updated
        res.warnings += [f'{eid}: {w}' for w in r.warnings]
        counts[r.status] += 1
        counts['bytes_written'] += r.size
        applied.append(e)

    res.stats = dict(counts)
    res.stats['entries'] = len(entries)
    res.stats['rom_growth'] = len(work) - len(rom)
    res.alloc_start = rl.alloc_start

    if res.errors and not skip_errors:
        for e in applied:                       # nada foi aplicado de fato
            e['status'] = 'not_applied'
            for k in ('new_offset_hex', 'new_size', 'pointers_updated'):
                e.pop(k, None)
        res.stats['aborted'] = 1
        return res
    res.ok = True
    res.rom = work
    return res


# =============================================================================
# CLI
# =============================================================================

def _load_encoder(entries: List[dict], table: Optional[str], json_path: str, term: int):
    if entries and entries[0].get('schema') == 'gba-table-text/1':
        from gba_table_text import Codec
        codec = Codec.from_tbl(table) if table else Codec.ascii()
        return table_text_encoder(codec), 'gba-table-text/1'
    from gba_utils import load_table, load_encode_table_json
    enc: Dict[str, int] = {}
    if table:
        enc = load_encode_table_json(table) if table.endswith('.json') else load_table(table)[1]
    else:
        auto = json_path.replace('.json', '_encode_table.json')
        if os.path.exists(auto):
            enc = load_encode_table_json(auto)
    return legacy_encoder(enc), 'legado'


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='GBA Relocator — relocação de texto traduzido')
    ap.add_argument('json')
    ap.add_argument('rom')
    ap.add_argument('--table', '--tbl', dest='table', default=None,
                    help='.tbl ou _encode_table.json (auto-detecta o último no formato legado)')
    ap.add_argument('--terminator', default='00', help='hex; entradas gba-table-text/1 trazem o seu')
    ap.add_argument('--out-rom', default=None)
    ap.add_argument('--out-json', default=None)
    ap.add_argument('--alloc-start', default=None, help='offset do espaço novo (padrão: cauda 0xFF)')
    ap.add_argument('--no-expand', action='store_true', help='não aumentar a ROM')
    ap.add_argument('--in-place-if-fits', action='store_true')
    ap.add_argument('--skip-errors', action='store_true')
    ap.add_argument('--warn-unlisted-refs', action='store_true',
                    help='avisa ponteiros não listados para o texto antigo (lento em ROMs grandes)')
    ap.add_argument('--dry-run', action='store_true', help='valida sem gravar arquivos')
    a = ap.parse_args(argv)

    base = os.path.splitext(a.rom)[0]
    out_rom = a.out_rom or base + '_relocated.gba'
    out_json = a.out_json or os.path.splitext(a.json)[0] + '_relocated.json'
    if os.path.abspath(out_rom) == os.path.abspath(a.rom):
        print('  ❌ A ROM de saída não pode ser a ROM de entrada.')
        return 1
    try:
        term = int(a.terminator.strip(), 16)
        start = int(a.alloc_start, 0) if a.alloc_start else None
        with open(a.json, 'r', encoding='utf-8') as f:
            entries = json.load(f)
        with open(a.rom, 'rb') as f:
            rom = f.read()
        encoder, fmt = _load_encoder(entries, a.table, a.json, term)
    except Exception as ex:                                   # CLI: erro amigável
        print(f'  ❌ {ex}')
        return 1

    print(f'  formato: {fmt}   entradas: {len(entries)}   ROM: {len(rom):,} bytes')
    r = relocate_entries(rom, entries, encoder, bytes([term]), alloc_start=start,
                         expand=not a.no_expand, in_place_if_fits=a.in_place_if_fits,
                         skip_errors=a.skip_errors, warn_unlisted_refs=a.warn_unlisted_refs)
    print('  ' + '   '.join(f'{k}: {v}' for k, v in sorted(r.stats.items())))
    for w in r.warnings[:20]:
        print(f'  ⚠ {w}')
    for m in r.errors[:30]:
        print(f'  ❌ {m}')
    if not r.ok:
        err_json = os.path.splitext(a.json)[0] + '_relocate_errors.json'
        with open(err_json, 'w', encoding='utf-8') as f:
            json.dump(entries, f, ensure_ascii=False, indent=2)
        print(f'  ❌ Nada foi gravado na ROM. Status por entrada em: {err_json}')
        return 1
    if a.dry_run:
        print('  (dry-run) validação OK; nenhum arquivo gravado.')
        return 0
    with open(out_rom, 'wb') as f:
        f.write(bytes(r.rom))
    with open(out_json, 'w', encoding='utf-8') as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)
    print(f'  ✅ ROM: {out_rom} ({len(r.rom):,} bytes)   JSON: {out_json}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
