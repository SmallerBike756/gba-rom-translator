#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_table_text.py — extração e inserção de texto guiadas por TABELA DE PONTEIROS.

Caminho novo ("table-driven"), independente de gba_extractor / gba_inserter /
gba_block_repointer (que continuam funcionando como antes).

Nada aqui é específico de um jogo: base, stride, slots, terminador e
encoding vêm de um PERFIL JSON (ver profiles/). Sem perfil este caminho não
roda — os caminhos antigos continuam disponíveis para uso genérico.

Princípios
----------
* Cada ENTRADA DA TABELA (slot + destino) é a unidade de extração e de
  repoint. Ponteiros de um mesmo slot que apontam para o mesmo destino
  compartilham uma entrada; ponteiros de OUTROS slots nunca são alterados.
* Uma mensagem vai do destino até o primeiro terminador (bytes crus, sem
  depender de tabela de caracteres).
* Codec SEM PERDA: todo byte que não seja um caractere inequívoco da tabela
  vira parte "raw" e é preservado byte a byte, sem interpretação.
* A estrutura é guardada em três representações separadas e redundantes:
      original_hex   bytes crus da mensagem (sem terminador)
      parts          [{"type":"text","value":..}, {"type":"raw","hex":..}]
      original_text  visão para tradutores: texto com {XX} por byte raw
  A inserção valida as três entre si e contra a ROM; nunca confia só em
  original_text.
* Inserção CONSERVADORA (versão 1): toda tradução diferente do original é
  gravada em ESPAÇO NOVO (alinhado a 4 bytes) e só o ponteiro do slot alvo é
  atualizado. O texto antigo nunca é apagado nem reaproveitado.
"""

import bisect
import json
import os
import re
import zlib
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from gba_utils import load_table

SCHEMA = 'gba-table-text/1'
GBA_BASE = 0x08000000
GBA_ROM_MAX = 0x02000000          # 32 MB: limite do espaço de endereçamento de ROM
MIB = 1 << 20
ALIGN = 4
DEFAULT_MAX_MESSAGE = 1 << 20     # varredura máxima atrás do terminador
MIN_FREE_RUN = 64                 # cauda 0xFF mínima para ser considerada espaço livre
EXTENT_CAP = 1_000_000

_TAG_RE = re.compile(r'\{([0-9A-Fa-f]{2})\}')


class TableTextError(Exception):
    """Erro base do módulo."""


class ProfileError(TableTextError):
    pass


class CodecError(TableTextError):
    def __init__(self, msg, chars=None):
        super().__init__(msg)
        self.chars = chars or []      # [(posição, caractere)]


class InsertError(TableTextError):
    pass


# =============================================================================
# PERFIL
# =============================================================================

def _to_int(v, field_name):
    if isinstance(v, bool):
        raise ProfileError(f'{field_name}: valor inválido {v!r}')
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        s = v.strip()
        try:
            return int(s, 0)
        except ValueError:
            try:
                return int(s, 16)
            except ValueError:
                pass
    raise ProfileError(f'{field_name}: não é um inteiro/hex válido: {v!r}')


@dataclass
class Profile:
    name: str
    base: int
    stride: int
    slots: List[Tuple[str, int]]
    terminator: bytes
    target_slot: str
    count: Optional[int] = None
    expected_records: Optional[int] = None
    tbl: Optional[str] = None
    max_message_bytes: int = DEFAULT_MAX_MESSAGE
    description: str = ''
    source: Optional[str] = None

    @property
    def slot_names(self) -> List[str]:
        return [n for n, _ in self.slots]

    def slot_index(self, name: str) -> int:
        for i, (n, _) in enumerate(self.slots):
            if n.lower() == str(name).lower():
                return i
        raise ProfileError(f"slot desconhecido: {name!r} (válidos: {', '.join(self.slot_names)})")

    def resolve_slots(self, names: Optional[Sequence[str]]) -> List[int]:
        """None -> [slot alvo]; ['all'] -> todos; senão os nomes dados."""
        if not names:
            return [self.slot_index(self.target_slot)]
        if len(names) == 1 and str(names[0]).lower() == 'all':
            return list(range(len(self.slots)))
        res = []
        for n in names:
            i = self.slot_index(n)
            if i not in res:
                res.append(i)
        return res

    def ptr_addr(self, record: int, slot_idx: int) -> int:
        return self.base + record * self.stride + self.slots[slot_idx][1]


def load_profile(path: str) -> Profile:
    """Carrega e valida um perfil JSON."""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            raw = json.load(f)
    except OSError as e:
        raise ProfileError(f'não foi possível abrir o perfil: {e}')
    except json.JSONDecodeError as e:
        raise ProfileError(f'perfil não é JSON válido: {e}')
    if not isinstance(raw, dict):
        raise ProfileError('perfil deve ser um objeto JSON')

    table = raw.get('table')
    if not isinstance(table, dict):
        raise ProfileError("perfil sem o objeto 'table'")
    base = _to_int(table.get('base'), 'table.base')
    stride = _to_int(table.get('stride'), 'table.stride')
    if base < 0:
        raise ProfileError('table.base negativo')
    if stride < 4:
        raise ProfileError('table.stride deve ser >= 4')

    slots_raw = table.get('slots')
    if not isinstance(slots_raw, list) or not slots_raw:
        raise ProfileError("table.slots deve ser uma lista não vazia")
    slots, seen = [], set()
    for s in slots_raw:
        if not isinstance(s, dict) or 'name' not in s or 'offset' not in s:
            raise ProfileError("cada slot precisa de 'name' e 'offset'")
        name = str(s['name'])
        off = _to_int(s['offset'], f'slot {name}.offset')
        if name.lower() in seen:
            raise ProfileError(f'slot duplicado: {name}')
        if off < 0 or off + 4 > stride:
            raise ProfileError(f'slot {name}: offset {off} não cabe no stride {stride}')
        seen.add(name.lower())
        slots.append((name, off))

    term_hex = str(raw.get('terminator', '')).replace(' ', '')
    try:
        terminator = bytes.fromhex(term_hex)
    except ValueError:
        raise ProfileError(f'terminator não é hex válido: {term_hex!r}')
    if not terminator:
        raise ProfileError("perfil sem 'terminator'")

    target = raw.get('target_slot', slots[0][0])
    count = table.get('count')
    expected = table.get('expected_records')
    enc = raw.get('encoding') or {}
    tbl = enc.get('tbl')
    if tbl and not os.path.isabs(tbl):
        tbl = os.path.join(os.path.dirname(os.path.abspath(path)), tbl)

    prof = Profile(
        name=str(raw.get('name', os.path.basename(path))),
        base=base, stride=stride, slots=slots, terminator=terminator,
        target_slot=str(target),
        count=None if count is None else _to_int(count, 'table.count'),
        expected_records=None if expected is None else _to_int(expected, 'table.expected_records'),
        tbl=tbl,
        max_message_bytes=_to_int(raw.get('max_message_bytes', DEFAULT_MAX_MESSAGE), 'max_message_bytes'),
        description=str(raw.get('description', '')),
        source=path,
    )
    prof.slot_index(prof.target_slot)          # valida target_slot
    return prof


# =============================================================================
# CODEC SEM PERDA
# =============================================================================

class Codec:
    """
    bytes <-> partes, sem perda.

    Um byte é "texto" somente se a tabela o mapeia para exatamente UM caractere
    que não seja '{' ou '}' e se ele é o byte canônico desse caractere. Todo o
    resto (comandos, bytes desconhecidos, bytes duplicados na tabela, entradas
    DTE/multicaractere) é "raw" e atravessa o sistema intacto.

    Garantias (testadas):
        encode_parts(decode(b)) == b
        parse_text(parts_to_text(decode(b))) == decode(b)
    """

    def __init__(self, dec: Dict[int, str], notes: Optional[List[str]] = None,
                 name: str = 'ascii'):
        self.dec = dict(dec)
        self.enc = {s: b for b, s in self.dec.items()}
        self.notes = notes or []
        self.name = name

    # ---- construção
    @classmethod
    def ascii(cls) -> 'Codec':
        dec = {b: chr(b) for b in range(0x20, 0x7F) if chr(b) not in '{}'}
        return cls(dec, ['sem .tbl: somente ASCII 0x20-0x7E; todo o resto é raw'], 'ascii')

    @classmethod
    def from_tbl(cls, path: str) -> 'Codec':
        if not os.path.isfile(path):
            raise CodecError(f'arquivo .tbl não encontrado: {path}')
        decode_map, encode_map = load_table(path)
        if not decode_map:
            raise CodecError(f'.tbl vazia ou ilegível: {path}')
        return cls.from_maps(decode_map, encode_map, name=os.path.basename(path))

    @classmethod
    def from_maps(cls, decode_map: Dict[int, str], encode_map: Dict[str, int],
                  name: str = 'tbl') -> 'Codec':
        dec: Dict[int, str] = {}
        multibyte, dte, brace, dup = [], [], [], {}
        for b, s in sorted(decode_map.items()):
            if not (0 <= b <= 0xFF):
                multibyte.append(b)
                continue
            if len(s) != 1:
                dte.append((b, s))
                continue
            if s in '{}':
                brace.append(b)
                continue
            if encode_map.get(s, b) != b:
                dup.setdefault(s, []).append(b)       # byte não canônico -> raw
                continue
            dec[b] = s
        notes = []
        if multibyte:
            notes.append(f'{len(multibyte)} chave(s) multibyte da .tbl ignorada(s) (tratadas como raw)')
        if dte:
            ex = ', '.join(f'0x{b:02X}={s!r}' for b, s in dte[:5])
            notes.append(f'{len(dte)} entrada(s) vazia(s)/multicaractere (DTE) tratadas como raw: {ex}')
        if brace:
            notes.append('byte(s) mapeado(s) para { ou } tratados como raw: '
                         + ', '.join(f'0x{b:02X}' for b in brace))
        for s, bs in sorted(dup.items()):
            canon = encode_map[s]
            notes.append(f'caractere {s!r} com mais de um byte: usa 0x{canon:02X}; '
                         + ', '.join(f'0x{b:02X}' for b in bs) + ' ficam raw')
        return cls(dec, notes, name)

    # ---- bytes -> partes
    def decode(self, data: bytes) -> List[dict]:
        parts: List[dict] = []
        text: List[str] = []
        raw = bytearray()

        def flush_text():
            if text:
                parts.append({'type': 'text', 'value': ''.join(text)})
                text.clear()

        def flush_raw():
            if raw:
                parts.append({'type': 'raw', 'hex': bytes(raw).hex().upper()})
                raw.clear()

        for b in data:
            s = self.dec.get(b)
            if s is None:
                flush_text()
                raw.append(b)
            else:
                flush_raw()
                text.append(s)
        flush_text()
        flush_raw()
        return parts

    # ---- partes -> bytes
    def encode_parts(self, parts: Sequence[dict]) -> bytes:
        out = bytearray()
        bad = []
        for pi, p in enumerate(parts):
            t = p.get('type')
            if t == 'raw':
                try:
                    out += bytes.fromhex(p['hex'])
                except (KeyError, ValueError, TypeError):
                    raise CodecError(f"parte raw inválida: {p!r}")
            elif t == 'text':
                for i, ch in enumerate(p.get('value', '')):
                    b = self.enc.get(ch)
                    if b is None:
                        bad.append((i, ch))
                    else:
                        out.append(b)
            else:
                raise CodecError(f"tipo de parte desconhecido: {t!r}")
        if bad:
            raise CodecError(self._bad_msg(bad), bad)
        return bytes(out)

    # ---- texto com {XX} <-> partes
    def parse_text(self, text: str) -> List[dict]:
        items: List[Tuple[str, object]] = []
        bad = []
        pos = 0
        for m in _TAG_RE.finditer(text):
            if m.start() > pos:
                items.append(('text', (pos, text[pos:m.start()])))
            items.append(('raw', int(m.group(1), 16)))
            pos = m.end()
        if pos < len(text):
            items.append(('text', (pos, text[pos:])))

        parts: List[dict] = []
        for kind, val in items:
            if kind == 'raw':
                if parts and parts[-1]['type'] == 'raw':
                    parts[-1]['hex'] += f'{val:02X}'
                else:
                    parts.append({'type': 'raw', 'hex': f'{val:02X}'})
            else:
                start, s = val
                for i, ch in enumerate(s):
                    if ch not in self.enc:
                        bad.append((start + i, ch))
                if parts and parts[-1]['type'] == 'text':
                    parts[-1]['value'] += s
                else:
                    parts.append({'type': 'text', 'value': s})
        if bad:
            raise CodecError(self._bad_msg(bad), bad)
        return parts

    def encode_text(self, text: str) -> bytes:
        return self.encode_parts(self.parse_text(text))

    @staticmethod
    def parts_to_text(parts: Sequence[dict]) -> str:
        out = []
        for p in parts:
            if p['type'] == 'text':
                out.append(p['value'])
            else:
                h = p['hex']
                out.append(''.join('{%s}' % h[i:i + 2] for i in range(0, len(h), 2)))
        return ''.join(out)

    @staticmethod
    def raw_runs(parts: Sequence[dict]) -> List[str]:
        return [p['hex'].upper() for p in parts if p['type'] == 'raw']

    @staticmethod
    def _bad_msg(bad) -> str:
        uniq = []
        for _, ch in bad:
            if ch not in uniq:
                uniq.append(ch)
        show = ', '.join(f'{ch!r} (U+{ord(ch):04X})' for ch in uniq[:8])
        more = f' e mais {len(uniq) - 8}' if len(uniq) > 8 else ''
        return (f'{len(bad)} caractere(s) sem mapeamento na tabela: {show}{more}; '
                f'primeiro na posição {bad[0][0]}')


def check_tags(orig_parts: Sequence[dict], new_parts: Sequence[dict]) -> Tuple[List[str], List[str]]:
    """
    Compara as sequências raw (comandos/bytes desconhecidos) da mensagem original
    e da tradução. Nada é interpretado; só se confere que os mesmos bytes raw
    existem na tradução.
        erros    -> raw faltando, sobrando ou quebrado
        avisos   -> mesmos raw em outra ordem ou reagrupados (traduções reordenam)
    """
    orig = Codec.raw_runs(orig_parts)
    new = Codec.raw_runs(new_parts)
    if orig == new:
        return [], []
    avail = Counter(orig)

    def decompose(s, pos=0):
        if pos == len(s):
            return []
        for run in sorted(avail, key=len, reverse=True):
            if avail[run] > 0 and s.startswith(run, pos):
                avail[run] -= 1
                rest = decompose(s, pos + len(run))
                if rest is not None:
                    return [run] + rest
                avail[run] += 1
        return None

    ok = True
    for run in new:
        if decompose(run) is None:
            ok = False
            break
    leftover = sum(avail.values()) if ok else None
    if ok and leftover == 0:
        return [], ['comandos raw reordenados/reagrupados na tradução']
    cnt_o, cnt_n = Counter(orig), Counter(new)
    missing = [h for h in (cnt_o - cnt_n)]
    extra = [h for h in (cnt_n - cnt_o)]
    msgs = []
    if missing:
        msgs.append('raw faltando na tradução: ' + ', '.join(missing[:6]))
    if extra:
        msgs.append('raw inesperado na tradução: ' + ', '.join(extra[:6]))
    if not msgs:
        msgs.append('sequências raw incompatíveis com o original')
    return msgs, []


# =============================================================================
# TABELA
# =============================================================================

def read_pointer(rom, off: int) -> Optional[int]:
    """Ponteiro GBA em `off` -> offset ROM de destino, ou None se inválido."""
    if off < 0 or off + 4 > len(rom):
        return None
    raw = int.from_bytes(rom[off:off + 4], 'little')
    if raw < GBA_BASE or raw >= GBA_BASE + len(rom):
        return None
    return raw - GBA_BASE


def measure_extent(rom, profile: Profile) -> int:
    """Nº de registros consecutivos, a partir da base, com TODOS os slots válidos."""
    n = 0
    while n < EXTENT_CAP:
        for si in range(len(profile.slots)):
            if read_pointer(rom, profile.ptr_addr(n, si)) is None:
                return n
        n += 1
    return n


class Table:
    """Registros da tabela lidos da ROM e índice de todos os destinos."""

    def __init__(self, rom, profile: Profile, count: Optional[int] = None):
        self.rom = rom
        self.profile = profile
        self.extent = measure_extent(rom, profile)
        if count is not None:
            self.count = count
        elif profile.count is not None:
            self.count = profile.count
        else:
            self.count = self.extent
        self.records: List[List[Tuple[int, Optional[int]]]] = []
        for i in range(self.count):
            row = []
            for si in range(len(profile.slots)):
                addr = profile.ptr_addr(i, si)
                row.append((addr, read_pointer(rom, addr)))
            self.records.append(row)
        pairs = sorted((d, i, si) for i, row in enumerate(self.records)
                       for si, (_, d) in enumerate(row) if d is not None)
        self.pairs = pairs
        self._dests = [p[0] for p in pairs]

    def inside(self, lo: int, hi: int):
        """Ponteiros (de qualquer slot) com lo < destino < hi."""
        a = bisect.bisect_right(self._dests, lo)
        b = bisect.bisect_left(self._dests, hi)
        return self.pairs[a:b]


def find_message_end(rom, dest: int, term: bytes, max_bytes: int) -> Optional[int]:
    """Offset onde começa o primeiro terminador a partir de `dest`, ou None."""
    limit = min(len(rom), dest + max_bytes + len(term))
    pos = rom.find(term, dest, limit)
    return None if pos < 0 else pos


# =============================================================================
# EXTRAÇÃO
# =============================================================================

def _hx(v: int) -> str:
    return f'0x{v:08X}'


def build_entry(profile: Profile, codec: Codec, slot_name: str, dest: int,
                records: List[int], ptr_addrs: List[int], msg: bytes) -> dict:
    parts = codec.decode(msg)
    return {
        'schema': SCHEMA,
        'id': f'{slot_name}:{dest:08X}',
        'slot': slot_name,
        'records': list(records),
        'offset_hex': _hx(dest),
        'ptr_locations': [_hx(a) for a in ptr_addrs],
        'terminator_hex': profile.terminator.hex().upper(),
        'raw_size': len(msg) + len(profile.terminator),
        'original_hex': msg.hex().upper(),
        'parts': parts,
        'original_text': Codec.parts_to_text(parts),
        'tamanho': sum(len(p['value']) for p in parts if p['type'] == 'text'),
        'translation': '',
    }


def extract_entries(rom, profile: Profile, codec: Codec,
                    table: Optional[Table] = None,
                    slots: Optional[Sequence[str]] = None) -> Tuple[List[dict], List[dict]]:
    """
    Retorna (entradas, problemas). Uma entrada por (slot, destino); a ordem é a
    da primeira aparição na tabela (registro crescente).
    """
    table = table or Table(rom, profile)
    entries: List[dict] = []
    problems: List[dict] = []
    for si in profile.resolve_slots(slots):
        slot_name = profile.slots[si][0]
        groups: Dict[int, dict] = {}
        for rec, row in enumerate(table.records):
            addr, dest = row[si]
            if dest is None:
                problems.append({'kind': 'ponteiro_invalido', 'slot': slot_name,
                                 'record': rec, 'addr': addr})
                continue
            g = groups.setdefault(dest, {'records': [], 'ptrs': []})
            g['records'].append(rec)
            g['ptrs'].append(addr)
        for dest, g in groups.items():
            end = find_message_end(rom, dest, profile.terminator, profile.max_message_bytes)
            if end is None:
                problems.append({'kind': 'sem_terminador', 'slot': slot_name,
                                 'record': g['records'][0], 'dest': dest})
                continue
            msg = bytes(rom[dest:end])
            entries.append(build_entry(profile, codec, slot_name, dest,
                                       g['records'], g['ptrs'], msg))
    return entries, problems


# =============================================================================
# VERIFICAÇÃO (somente leitura)
# =============================================================================

@dataclass
class VerifyResult:
    ok: bool
    lines: List[str]
    stats: dict = field(default_factory=dict)


def verify_table(rom, profile: Profile, codec: Codec,
                 slots: Optional[Sequence[str]] = None,
                 rom_name: str = '') -> VerifyResult:
    table = Table(rom, profile)
    entries, problems = extract_entries(rom, profile, codec, table, slots)
    term = profile.terminator
    L: List[str] = []
    st: dict = {}
    ok = True

    L.append('=' * 78)
    L.append('VERIFICAÇÃO DA TABELA (somente leitura)')
    L.append('=' * 78)
    L.append(f'  perfil   : {profile.name}')
    if rom_name:
        L.append(f'  ROM      : {rom_name}')
    L.append(f'  tamanho  : {len(rom):,} bytes   CRC32 {zlib.crc32(bytes(rom)) & 0xFFFFFFFF:08X}')
    L.append(f'  tabela   : base 0x{profile.base:06X}  stride 0x{profile.stride:X}  slots: '
             + ', '.join(f'+{o:02X} {n}' for n, o in profile.slots))
    L.append(f'  terminador: {term.hex().upper()}   codec: {codec.name}')
    for n in codec.notes:
        L.append(f'  [codec] {n}')
    slot_names = [profile.slots[i][0] for i in profile.resolve_slots(slots)]
    L.append(f'  slots verificados: {", ".join(slot_names)}')

    L.append('')
    L.append('  Extensão da tabela')
    L.append(f'    registros consecutivos com todos os slots válidos: {table.extent}')
    L.append(f'    registros lidos: {table.count}')
    if profile.expected_records is not None:
        if table.count == profile.expected_records:
            L.append(f'    esperado pelo perfil ({profile.expected_records}): confere')
        else:
            ok = False
            L.append(f'    [FALHA] esperado pelo perfil {profile.expected_records}, lidos {table.count}')
    st['records'] = table.count
    st['extent'] = table.extent

    L.append('')
    L.append('  Mensagens')
    L.append(f'    entradas (slot, destino) extraídas: {len(entries)}')
    inv = [p for p in problems if p['kind'] == 'ponteiro_invalido']
    noterm = [p for p in problems if p['kind'] == 'sem_terminador']
    L.append(f'    ponteiros inválidos: {len(inv)}   mensagens sem terminador: {len(noterm)}')
    if inv or noterm:
        ok = False
    for p in (inv + noterm)[:10]:
        L.append(f'      {p}')
    st['entries'] = len(entries)

    # ---- C1 / C2
    c1, c2 = [], []
    for e in entries:
        dest = int(e['offset_hex'], 16)
        end = dest + e['raw_size']
        for d, rec, si in table.inside(dest, end):
            c1.append((e['id'], d, rec, profile.slots[si][0]))
        for k in range(1, len(term)):
            s = dest - k
            if s >= 0 and rom[s:s + len(term)] == term:
                c2.append((e['id'], s))
                break
    L.append('')
    L.append('  Regra "o primeiro terminador é o limite da mensagem"')
    L.append(f'    C1 outros ponteiros apontando para DENTRO de [destino, fim do terminador): {len(c1)}')
    for t in c1[:10]:
        L.append(f'       {t[0]}  ponteiro de #{t[2]} {t[3]} -> 0x{t[1]:06X}')
    L.append(f'    C2 terminador que começa antes do destino e o atravessa            : {len(c2)}')
    for t in c2[:10]:
        L.append(f'       {t[0]}  terminador em 0x{t[1]:06X}')
    if c1 or c2:
        ok = False
    st['c1'], st['c2'] = len(c1), len(c2)

    # ---- round-trip
    rt_fail = []
    raw_bytes: Counter = Counter()
    raw_runs: Counter = Counter()
    with_raw = 0
    for e in entries:
        msg = bytes.fromhex(e['original_hex'])
        try:
            parts = codec.decode(msg)
            good = codec.encode_parts(parts) == msg
            good = good and codec.parse_text(Codec.parts_to_text(parts)) == parts
            good = good and codec.encode_text(e['original_text']) == msg
            good = good and e['parts'] == parts
        except TableTextError:
            good = False
        if not good:
            rt_fail.append(e['id'])
        runs = Codec.raw_runs(parts)
        if runs:
            with_raw += 1
        for h in runs:
            raw_runs[h] += 1
            for i in range(0, len(h), 2):
                raw_bytes[h[i:i + 2]] += 1
    L.append('')
    L.append('  Round-trip bytes -> partes -> texto -> bytes')
    L.append(f'    mensagens testadas: {len(entries)}   com falha: {len(rt_fail)}')
    if rt_fail:
        ok = False
        L.append('    ' + ', '.join(rt_fail[:10]))
    st['roundtrip_fail'] = len(rt_fail)

    L.append('')
    L.append('  Conteúdo raw (preservado byte a byte, sem interpretação)')
    L.append(f'    mensagens com alguma parte raw: {with_raw}/{len(entries)}')
    L.append('    bytes raw mais frequentes: '
             + (', '.join(f'{h}:{c}' for h, c in raw_bytes.most_common(20)) or '-'))
    L.append('    sequências raw mais frequentes: '
             + (', '.join(f'{h}:{c}' for h, c in raw_runs.most_common(10)) or '-'))
    L.append('    (bytes de acentos ausentes da .tbl aparecerão aqui como raw)')

    # ---- tamanhos / alinhamento
    if entries:
        sizes = [e['raw_size'] for e in entries]
        al = Counter(int(e['offset_hex'], 16) % ALIGN for e in entries)
        L.append('')
        L.append('  Tamanhos e alinhamento')
        L.append(f'    mensagem com terminador: min {min(sizes)}  max {max(sizes)}  '
                 f'média {sum(sizes) / len(sizes):.1f} bytes')
        L.append('    destino mod 4: ' + '  '.join(f'{r}:{al.get(r, 0)}' for r in range(ALIGN)))
    L.append('')
    L.append('  RESULTADO: ' + ('OK' if ok else 'PROBLEMAS ENCONTRADOS'))
    return VerifyResult(ok, L, st)


# =============================================================================
# ALOCAÇÃO + INSERÇÃO POR RELOCAÇÃO
# =============================================================================

def align_up(v: int, a: int = ALIGN) -> int:
    return (v + a - 1) // a * a


def choose_alloc_start(rom, explicit: Optional[int] = None) -> int:
    """
    Início do espaço novo. Padrão: primeiro byte da cauda 0xFF final da ROM
    (se tiver >= MIN_FREE_RUN bytes), senão o fim da ROM. Sempre alinhado a 4.
    """
    if explicit is not None:
        return align_up(explicit)
    end_data = len(bytes(rom).rstrip(b'\xff'))
    if len(rom) - end_data >= MIN_FREE_RUN:
        return align_up(end_data)
    return align_up(len(rom))


def diff_ranges(a, b, block: int = 4096) -> List[Tuple[int, int]]:
    """Faixas [início, fim) onde a e b diferem na parte comum (len(a) <= len(b))."""
    n = min(len(a), len(b))
    out: List[Tuple[int, int]] = []
    for i in range(0, n, block):
        j = min(i + block, n)
        if a[i:j] == b[i:j]:
            continue
        k = i
        while k < j:
            if a[k] != b[k]:
                s = k
                while k < j and a[k] != b[k]:
                    k += 1
                if out and out[-1][1] == s:
                    out[-1] = (out[-1][0], k)
                else:
                    out.append((s, k))
            else:
                k += 1
    return out


@dataclass
class InsertResult:
    ok: bool
    rom: Optional[bytearray]
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    alloc_start: Optional[int] = None


def _entry_slot_index(profile: Profile, e: dict) -> int:
    return profile.slot_index(e.get('slot', ''))


def _plan_entry(rom, profile: Profile, codec: Codec, e: dict):
    """
    Valida uma entrada e calcula o que seria gravado.
    Retorna (status, plan|None, errors, warnings); status em
    'untranslated' | 'unchanged' | 'translated' | 'error'.
    """
    errs: List[str] = []
    warns: List[str] = []
    term = profile.terminator
    if e.get('schema') != SCHEMA:
        return 'error', None, [f"schema inesperado: {e.get('schema')!r} (esperado {SCHEMA!r})"], warns

    parts_in = e.get('translation_parts')
    text_in = e.get('translation', '')
    has_text = isinstance(text_in, str) and text_in != ''
    if not parts_in and not has_text:
        return 'untranslated', None, errs, warns

    # ---- identidade da entrada
    try:
        si = _entry_slot_index(profile, e)
        dest = int(str(e['offset_hex']), 16)
        orig = bytes.fromhex(e['original_hex'])
        orig_parts = e['parts']
        locs = [int(str(x), 16) for x in e.get('ptr_locations', [])]
    except (KeyError, ValueError, TypeError, ProfileError) as ex:
        return 'error', None, [f'entrada malformada: {ex}'], warns
    if not locs:
        errs.append('entrada sem ptr_locations: não há ponteiro para atualizar')

    # ---- consistência interna do JSON
    try:
        if codec.encode_parts(orig_parts) != orig:
            errs.append('parts não correspondem a original_hex (JSON adulterado ou codec/tabela diferente)')
    except TableTextError as ex:
        errs.append(f'parts inválidas: {ex}')

    # ---- consistência com a ROM
    end = find_message_end(rom, dest, term, profile.max_message_bytes)
    if end is None or bytes(rom[dest:end]) != orig:
        errs.append(f'bytes da ROM em 0x{dest:06X} não conferem com original_hex '
                    '(JSON de outra ROM/versão?)')
    for a in locs:
        want = (a - profile.base)
        if want < 0 or want % profile.stride != profile.slots[si][1]:
            errs.append(f'ptr_location 0x{a:06X} não é um slot {profile.slots[si][0]} da tabela')
            continue
        cur = read_pointer(rom, a)
        if cur != dest:
            errs.append(f'ponteiro em 0x{a:06X} não aponta para 0x{dest:06X} na ROM')

    # ---- tradução -> bytes
    new_parts = None
    try:
        if parts_in:
            new_parts = [dict(p) for p in parts_in]
            new_bytes = codec.encode_parts(new_parts)
            if has_text:
                if codec.encode_text(text_in) != new_bytes:
                    errs.append("'translation' e 'translation_parts' divergem")
        else:
            new_parts = codec.parse_text(text_in)
            new_bytes = codec.encode_parts(new_parts)
    except CodecError as ex:
        errs.append(str(ex))
        new_bytes = None
    if new_parts is not None and new_bytes is not None:
        te, tw = check_tags(orig_parts, new_parts)
        errs += te
        warns += tw
        whole = new_bytes + term
        if whole.find(term) != len(new_bytes):
            errs.append('a tradução contém o terminador dentro da mensagem')
    if errs:
        return 'error', None, errs, warns
    if new_bytes == orig:
        return 'unchanged', None, errs, warns
    return 'translated', {'si': si, 'dest': dest, 'locs': locs,
                          'new': new_bytes + term, 'msg_len': len(new_bytes)}, errs, warns


def insert_entries(rom, profile: Profile, codec: Codec, entries: List[dict], *,
                   alloc_start: Optional[int] = None,
                   skip_errors: bool = False,
                   limit: int = GBA_ROM_MAX) -> InsertResult:
    """
    Insere traduções por RELOCAÇÃO CONSERVADORA.

    * Entrada sem tradução, ou com tradução que gera exatamente os bytes
      originais: nada é gravado.
    * Entrada com tradução diferente: nova mensagem gravada em espaço novo,
      alinhado a 4 bytes, e SOMENTE os ponteiros do slot da entrada que apontavam
      para o destino antigo são atualizados. O texto antigo permanece.
    * Tudo é validado ANTES de qualquer escrita (all-or-nothing, salvo
      skip_errors=True) e conferido DEPOIS (releitura + auditoria de diff).
    """
    res = InsertResult(ok=False, rom=None)
    table = Table(rom, profile)
    plans = []
    seen_keys = set()
    counts = Counter()
    for e in entries:
        status, plan, errs, warns = _plan_entry(rom, profile, codec, e)
        eid = e.get('id', '?')
        for w in warns:
            res.warnings.append(f'{eid}: {w}')
        if status == 'error':
            for m in errs:
                res.errors.append(f'{eid}: {m}')
            e['status'] = 'error'
            e['status_detail'] = '; '.join(errs)
            counts['error'] += 1
            continue
        if plan:
            key = (plan['si'], plan['dest'])
            if key in seen_keys:
                msg = 'entrada duplicada no JSON (mesmo slot e destino de outra entrada traduzida)'
                res.errors.append(f'{eid}: {msg}')
                e['status'] = 'error'
                e['status_detail'] = msg
                counts['error'] += 1
                continue
            seen_keys.add(key)
        e['status'] = status
        e.pop('status_detail', None)
        counts[status] += 1
        if plan:
            plan['entry'] = e
            plans.append(plan)
    res.stats = dict(counts)
    res.stats['entries'] = len(entries)

    if res.errors and not skip_errors:
        res.stats['aborted'] = True
        return res
    if not plans:
        res.ok = True
        res.rom = bytearray(rom)
        res.stats.update(relocated=0, appended_bytes=0, new_size=len(rom))
        return res

    # ---- alocação (sem escrever)
    start = choose_alloc_start(rom, alloc_start)
    cur = start
    for p in plans:
        p['off'] = align_up(cur)
        cur = p['off'] + len(p['new'])
        if GBA_BASE + p['off'] > GBA_BASE + limit - 1 or cur > limit:
            res.errors.append(
                f"espaço novo ultrapassa o limite de {limit // MIB} MB "
                f"(precisa de até 0x{cur:X}); nada foi gravado")
            res.stats['aborted'] = True
            return res
    final_end = cur
    # a parte do espaço novo que já existe na ROM tem de ser livre (0xFF)
    existing = bytes(rom[start:min(len(rom), final_end)])
    if existing.strip(b'\xff'):
        res.errors.append(f'região de alocação 0x{start:06X}.. não está livre (contém bytes != 0xFF); '
                          'use --alloc-start com um offset livre')
        res.stats['aborted'] = True
        return res

    # ---- escrita (em memória)
    new = bytearray(rom)
    if final_end > len(new):
        new_len = min(limit, align_up(final_end, MIB))
        new.extend(b'\xff' * (new_len - len(new)))
    allowed: List[Tuple[int, int]] = []
    for p in plans:
        new[p['off']:p['off'] + len(p['new'])] = p['new']
        allowed.append((p['off'], p['off'] + len(p['new'])))
        value = (GBA_BASE + p['off']).to_bytes(4, 'little')
        for a in p['locs']:
            new[a:a + 4] = value
            allowed.append((a, a + 4))
    if len(new) > len(rom):
        allowed.append((len(rom), len(new)))

    # ---- conferência pós-escrita (qualquer falha aqui é FATAL: nada é devolvido)
    fatal: List[str] = []
    t2 = Table(new, profile, count=table.count)
    for p in plans:
        e = p['entry']
        for a in p['locs']:
            if read_pointer(new, a) != p['off']:
                fatal.append(f"{e['id']}: ponteiro em 0x{a:06X} não ficou em 0x{p['off']:06X}")
        if p['off'] % ALIGN:
            fatal.append(f"{e['id']}: destino novo 0x{p['off']:06X} desalinhado")
        end = find_message_end(new, p['off'], profile.terminator, profile.max_message_bytes)
        if end is None or bytes(new[p['off']:end]) != p['new'][:-len(profile.terminator)]:
            fatal.append(f"{e['id']}: releitura em 0x{p['off']:06X} diferente da tradução gravada")
    # ponteiros de outros slots/registros não podem ter mudado
    touched = {a for p in plans for a in p['locs']}
    for i, (r0, r1) in enumerate(zip(table.records, t2.records)):
        for si, ((a0, d0), (a1, d1)) in enumerate(zip(r0, r1)):
            if a0 not in touched and d0 != d1:
                fatal.append(f'ponteiro não previsto mudou: registro {i} slot {profile.slots[si][0]}')
    # auditoria de diff: só as faixas permitidas podem ter mudado
    allowed.sort()
    merged: List[List[int]] = []
    for s0, e0 in allowed:
        if merged and s0 <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e0)
        else:
            merged.append([s0, e0])
    starts = [m[0] for m in merged]
    for s0, e0 in diff_ranges(rom, new):
        i = bisect.bisect_right(starts, s0) - 1
        if i < 0 or not (merged[i][0] <= s0 and e0 <= merged[i][1]):
            fatal.append(f'auditoria: bytes alterados fora das áreas previstas: 0x{s0:06X}..0x{e0:06X}')
            break
    if fatal:
        res.errors += fatal
        res.stats['aborted'] = True
        return res

    for p in plans:
        p['entry']['new_offset_hex'] = _hx(p['off'])
        p['entry']['new_size'] = len(p['new'])
        p['entry']['pointers_updated'] = len(p['locs'])
    res.stats.update(relocated=len(plans), appended_bytes=final_end - start,
                     new_size=len(new))
    res.alloc_start = start
    res.rom = new
    res.ok = True
    return res


# =============================================================================
# I/O de alto nível (usado pelos subcomandos do gba_rom.py)
# =============================================================================

def build_codec(profile: Profile, tbl: Optional[str] = None) -> Codec:
    path = tbl or profile.tbl
    return Codec.from_tbl(path) if path else Codec.ascii()


def read_rom(path: str) -> bytes:
    try:
        with open(path, 'rb') as f:
            return f.read()
    except OSError as e:
        raise TableTextError(f'não foi possível ler a ROM: {e}')


def save_entries(entries: List[dict], path: str):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)


def load_entries(path: str) -> List[dict]:
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise TableTextError(f'JSON ilegível: {e}')
    if not isinstance(data, list):
        raise TableTextError('JSON de entradas deve ser uma lista')
    return data


def is_table_json(path: str) -> bool:
    """True se o JSON é do formato novo (usado para proteger os comandos antigos)."""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return False
    return (isinstance(data, list) and bool(data) and isinstance(data[0], dict)
            and data[0].get('schema') == SCHEMA)
