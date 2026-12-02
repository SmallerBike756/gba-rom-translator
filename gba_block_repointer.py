#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_block_repointer.py — Inserção com repointing de blocos de diálogo

Estratégia:
  1. Lê a tabela de ponteiros EN da ROM (table_start, stride, slot_index)
  2. Agrupa as strings do JSON por bloco (intervalo entre ponteiros consecutivos)
  3. Para cada bloco:
     - Serializa as strings traduzidas concatenadas
     - Se couber no original: escreve in-place
     - Se não couber: escreve no espaço livre e atualiza o ponteiro na tabela
  4. Strings fora da tabela: inserção in-place normal (fallback)

Uso standalone:
    python gba_block_repointer.py <translated.json> <rom_expanded.gba> [opções]

Opções:
    --table-start   HEX   Offset da tabela de ponteiros (padrão: 0x4E8B44)
    --table-stride  N     Bytes por entrada da tabela (padrão: 20)
    --slot-index    N     Índice do slot EN dentro da entrada (padrão: 0)
    --terminator    HEX   Byte terminador (padrão: 00)
    --out-rom       FILE  ROM de saída
    --out-json      FILE  JSON de saída com metadados
"""

import argparse
import json
import os
import re
import struct
import sys
from typing import Dict, List, Optional, Tuple

GBA_BASE = 0x08000000
RE_TAG   = re.compile(r'\{([0-9A-Fa-f]{2})\}')


# =============================================================================
# ENCODING
# =============================================================================

def encode_string(text: str, encode_table: Dict[str, int],
                  terminator: int) -> bytes:
    """Converte texto traduzido para bytes, preservando tags {XX}."""
    result = bytearray()
    i = 0
    while i < len(text):
        m = RE_TAG.match(text, i)
        if m:
            result.append(int(m.group(1), 16))
            i = m.end()
            continue
        ch = text[i]
        if encode_table and ch in encode_table:
            result.append(encode_table[ch])
        else:
            code = ord(ch)
            if 0x20 <= code <= 0x7E:
                result.append(code)
            elif code == 0x0A:
                result.append(0x0A)
            else:
                result.append(0x3F)  # '?'
        i += 1
    result.append(terminator)
    return bytes(result)


# =============================================================================
# LEITURA DA TABELA DE PONTEIROS
# =============================================================================

def read_ptr(rom: bytes, offset: int) -> int:
    val = struct.unpack_from('<I', rom, offset)[0]
    if GBA_BASE <= val <= GBA_BASE + len(rom):
        return val - GBA_BASE
    return 0


def read_table(rom: bytes, table_start: int, stride: int,
               slot_index: int) -> List[dict]:
    """
    Lê a tabela de ponteiros e retorna lista de entradas com dest_en e ptr_loc.
    Para quando o ponteiro sai do range válido da ROM.
    """
    entries = []
    offset  = table_start
    ROM_MAX = len(rom)

    while offset + stride <= ROM_MAX:
        ptr_loc = offset + slot_index * 4
        dest    = read_ptr(rom, ptr_loc)

        if not dest or dest >= ROM_MAX:
            break

        entries.append({
            'table_offset': offset,
            'ptr_loc'     : ptr_loc,
            'dest_en'     : dest,
        })
        offset += stride

    return entries


# =============================================================================
# AGRUPAMENTO DE STRINGS POR BLOCO
# =============================================================================

def group_strings_by_block(json_data: List[dict],
                            table_entries: List[dict]) -> List[dict]:
    """
    Para cada entrada da tabela, encontra as strings do JSON
    cujo offset está no intervalo [dest_n, dest_n+1).

    Retorna lista de blocos com as strings agrupadas.
    """
    # Ordena a tabela por dest_en
    sorted_table = sorted(table_entries, key=lambda e: e['dest_en'])
    n = len(sorted_table)

    blocks = []
    for i, entry in enumerate(sorted_table):
        lo = entry['dest_en']
        hi = sorted_table[i+1]['dest_en'] if i+1 < n else 0xFFFFFFFF

        members = [
            s for s in json_data
            if lo <= int(s['offset_hex'], 16) < hi
        ]
        # Ordena por offset dentro do bloco
        members.sort(key=lambda s: int(s['offset_hex'], 16))

        blocks.append({
            'table_offset': entry['table_offset'],
            'ptr_loc'     : entry['ptr_loc'],
            'dest_en'     : entry['dest_en'],
            'dest_en_hex' : f"0x{entry['dest_en']:08X}",
            'strings'     : members,
        })

    return blocks


# =============================================================================
# LEITURA DO BLOCO ORIGINAL DA ROM
# =============================================================================

def read_original_block(rom: bytes, start: int, end: int) -> bytes:
    """Lê os bytes originais de um bloco da ROM."""
    return rom[start:end]


def get_gaps(rom: bytes, strings: List[dict]) -> List[bytes]:
    """
    Para cada string, captura os bytes entre o fim da string
    (offset + raw_size) e o início da próxima string.
    Esses são bytes de controle intercalados que devem ser preservados.
    """
    gaps = []
    for i, s in enumerate(strings):
        s_end = int(s['offset_hex'], 16) + s.get('raw_size', 0)
        if i + 1 < len(strings):
            next_start = int(strings[i+1]['offset_hex'], 16)
            gap = rom[s_end:next_start]
        else:
            gap = b''
        gaps.append(gap)
    return gaps


# =============================================================================
# SERIALIZAÇÃO DO BLOCO TRADUZIDO
# =============================================================================

def serialize_block(strings: List[dict], gaps: List[bytes],
                    encode_table: Dict[str, int],
                    terminator: int) -> bytes:
    """
    Monta o bloco traduzido: string_bytes + gap_bytes para cada string.
    Usa a tradução se disponível, senão usa o texto original.
    """
    result = bytearray()
    for i, s in enumerate(strings):
        text = s.get('translation', '').strip() or s.get('original_text', '')
        encoded = encode_string(text, encode_table, terminator)
        # Remove o terminador da última string do bloco para adicionar o gap
        # depois — o terminador já está dentro de encode_string
        result.extend(encoded)
        # Adiciona gap (bytes de controle entre strings)
        if i < len(gaps):
            result.extend(gaps[i])
    return bytes(result)


# =============================================================================
# ESPAÇO LIVRE NA ROM
# =============================================================================

def find_free_space(rom: bytearray) -> int:
    """Encontra o início do bloco 0xFF no final da ROM."""
    pos = len(rom) - 1
    while pos > 0 and rom[pos] == 0xFF:
        pos -= 1
    return pos + 1


# =============================================================================
# INSERÇÃO PRINCIPAL
# =============================================================================

class BlockRepointer:

    def __init__(self, rom_path: str, json_path: str,
                 table_start: int, stride: int, slot_index: int,
                 terminator: int, encode_table: Dict[str, int]):
        self.rom_path     = rom_path
        self.json_path    = json_path
        self.table_start  = table_start
        self.stride       = stride
        self.slot_index   = slot_index
        self.terminator   = terminator
        self.encode_table = encode_table
        self.rom          : Optional[bytearray] = None
        self.json_data    : Optional[List[dict]] = None
        self.stats = {
            'total_blocks'    : 0,
            'blocks_repointed': 0,
            'blocks_inplace'  : 0,
            'blocks_empty'    : 0,
            'strings_inplace_fallback': 0,
            'strings_inplace_bad': 0,
            'bytes_written'   : 0,
            'ptrs_updated'    : 0,
        }

    def load(self) -> bool:
        if not os.path.exists(self.rom_path):
            print(f"  ❌ ROM não encontrada: {self.rom_path}")
            return False
        with open(self.rom_path, 'rb') as f:
            self.rom = bytearray(f.read())
        print(f"  ✓ ROM: {len(self.rom):,} bytes ({len(self.rom)/1024/1024:.1f} MB)")

        if not os.path.exists(self.json_path):
            print(f"  ❌ JSON não encontrado: {self.json_path}")
            return False
        with open(self.json_path, 'r', encoding='utf-8') as f:
            self.json_data = json.load(f)
        translated = sum(1 for e in self.json_data if e.get('translation','').strip())
        print(f"  ✓ JSON: {len(self.json_data):,} strings ({translated:,} traduzidas)")
        return True

    def insert(self) -> bool:
        rom = self.rom

        # 1. Lê tabela de ponteiros
        print(f"  Lendo tabela em 0x{self.table_start:08X} (stride={self.stride}, slot={self.slot_index})...")
        table_entries = read_table(rom, self.table_start, self.stride, self.slot_index)
        print(f"  {len(table_entries):,} entradas na tabela.")

        # 2. Agrupa strings por bloco
        print("  Agrupando strings por bloco...")
        blocks = group_strings_by_block(self.json_data, table_entries)

        # Identifica strings fora de qualquer bloco da tabela
        covered_offsets = {
            int(s['offset_hex'], 16)
            for b in blocks for s in b['strings']
        }
        uncovered = [
            s for s in self.json_data
            if int(s['offset_hex'], 16) not in covered_offsets
        ]
        print(f"  Strings em blocos da tabela : {len(covered_offsets):,}")
        print(f"  Strings fora da tabela      : {len(uncovered):,}")

        self.stats['total_blocks'] = len(blocks)

        # 3. Encontra espaço livre
        free_ptr = find_free_space(rom)
        print(f"  Espaço livre a partir de    : 0x{free_ptr:08X} ({(len(rom)-free_ptr)/1024:.1f} KB)")

        cur = free_ptr

        # 4. Processa cada bloco
        print(f"\n  Inserindo blocos...")
        done = 0

        for block in blocks:
            strings = block['strings']

            if not strings:
                self.stats['blocks_empty'] += 1
                continue

            # Strings com tradução
            has_translation = any(s.get('translation','').strip() for s in strings)
            if not has_translation:
                self.stats['blocks_empty'] += 1
                continue

            # Captura gaps entre strings (bytes de controle originais)
            gaps = get_gaps(rom, strings)

            # Serializa bloco traduzido
            new_block = serialize_block(strings, gaps, self.encode_table, self.terminator)

            # Tamanho original do bloco
            first_off = int(strings[0]['offset_hex'], 16)
            last_off  = int(strings[-1]['offset_hex'], 16)
            last_raw  = strings[-1].get('raw_size', 0)
            orig_size = (last_off + last_raw) - first_off + sum(len(g) for g in gaps)

            ptr_loc = block['ptr_loc']

            if len(new_block) <= orig_size:
                # Cabe in-place — escreve no offset original do bloco
                write_offset = first_off
                # Preenche resto com zeros para não deixar lixo
                padded = new_block + bytes(orig_size - len(new_block))
                rom[write_offset:write_offset + len(padded)] = padded
                self.stats['blocks_inplace'] += 1
                method = 'inplace'
            else:
                # Não cabe — escreve no espaço livre e atualiza ponteiro
                needed = cur + len(new_block)
                if needed > len(rom):
                    rom.extend(b'\xFF' * (needed - len(rom) + 1024))

                rom[cur:cur + len(new_block)] = new_block

                # Atualiza ponteiro na tabela
                new_gba_ptr = GBA_BASE + cur
                rom[ptr_loc:ptr_loc+4] = struct.pack('<I', new_gba_ptr)

                self.stats['blocks_repointed'] += 1
                self.stats['ptrs_updated']     += 1
                self.stats['bytes_written']    += len(new_block)
                method = 'repoint'
                cur += len(new_block)

            # Anota no JSON
            for s in strings:
                s['insert_method'] = method

            done += 1
            if done % 200 == 0:
                print(f"    {done}/{len(blocks)} blocos...", end='\r')

        print(f"    {done} blocos processados.          ")

        # 5. Fallback: strings fora da tabela (in-place)
        print(f"  Inserindo {len(uncovered):,} strings fora da tabela (in-place)...")
        for s in uncovered:
            trad = s.get('translation', '').strip()
            if not trad:
                continue
            off      = int(s['offset_hex'], 16)
            raw_size = s.get('raw_size', 0)
            encoded  = encode_string(trad, self.encode_table, self.terminator)

            if len(encoded) > raw_size and raw_size > 0:
                # Trunca para não corromper strings vizinhas
                encoded = encoded[:raw_size-1] + bytes([self.terminator])
                s['aviso'] = 'truncada (fora da tabela, sem espaço)'
                self.stats['strings_inplace_bad'] += 1
            else:
                self.stats['strings_inplace_fallback'] += 1

            if off + len(encoded) <= len(rom):
                rom[off:off+len(encoded)] = encoded

        return True

    def save(self, out_rom: Optional[str] = None,
             out_json: Optional[str] = None) -> bool:
        if out_rom is None:
            base = os.path.splitext(self.rom_path)[0]
            out_rom = f"{base}_translated.gba"
        with open(out_rom, 'wb') as f:
            f.write(self.rom)
        print(f"  ✓ ROM salva : {out_rom} ({len(self.rom)/1024/1024:.1f} MB)")

        if out_json is None:
            out_json = self.json_path.replace('.json', '_inserted.json')
        with open(out_json, 'w', encoding='utf-8') as f:
            json.dump(self.json_data, f, ensure_ascii=False, indent=2)
        print(f"  ✓ JSON salvo: {out_json}")
        return True

    def print_stats(self):
        s = self.stats
        print(f"\n{'='*58}")
        print(f"  ESTATÍSTICAS")
        print(f"{'='*58}")
        print(f"  Blocos processados    : {s['total_blocks']:,}")
        print(f"  Blocos com repointing : {s['blocks_repointed']:,}")
        print(f"  Blocos in-place       : {s['blocks_inplace']:,}")
        print(f"  Blocos vazios/pulados : {s['blocks_empty']:,}")
        print(f"  Strings fora da tab.  : {s['strings_inplace_fallback'] + s['strings_inplace_bad']:,}")
        if s['strings_inplace_bad']:
            print(f"  ⚠ Strings truncadas   : {s['strings_inplace_bad']:,}")
        print(f"  Ponteiros atualizados : {s['ptrs_updated']:,}")
        print(f"  Bytes escritos (livre): {s['bytes_written']:,} ({s['bytes_written']/1024:.1f} KB)")

    def run(self, out_rom=None, out_json=None) -> bool:
        print(f"\n{'='*58}")
        print(f"  GBA BLOCK REPOINTER")
        enc = f"{len(self.encode_table)} mapeamentos" if self.encode_table else "ASCII padrão"
        print(f"  Tabela     : 0x{self.table_start:08X}  stride={self.stride}  slot={self.slot_index}")
        print(f"  Terminador : 0x{self.terminator:02X}")
        print(f"  Encoding   : {enc}")
        print(f"{'='*58}\n")

        if not self.load():
            return False
        if not self.insert():
            return False
        if not self.save(out_rom, out_json):
            return False
        self.print_stats()
        return True


# =============================================================================
# MAIN
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description='GBA Block Repointer — inserção com repointing de blocos')
    parser.add_argument('json',  help='JSON traduzido')
    parser.add_argument('rom',   help='ROM expandida')
    parser.add_argument('--table-start',  default='0x4E8B44')
    parser.add_argument('--table-stride', type=int, default=20)
    parser.add_argument('--slot-index',   type=int, default=0)
    parser.add_argument('--terminator',   default='00')
    parser.add_argument('--table',        default=None,
                        help='Tabela de encoding .tbl ou _encode_table.json')
    parser.add_argument('--out-rom',      default=None)
    parser.add_argument('--out-json',     default=None)
    args = parser.parse_args()

    try:
        table_start = int(args.table_start.replace('0x',''), 16)
    except ValueError:
        print("❌ --table-start inválido"); sys.exit(1)
    try:
        terminator = int(args.terminator.strip(), 16)
    except ValueError:
        terminator = 0x00

    # Carrega encode table
    encode_table: Dict[str, int] = {}
    if args.table:
        if args.table.endswith('.json'):
            from gba_utils import load_encode_table_json
            encode_table = load_encode_table_json(args.table)
        else:
            from gba_utils import load_table
            _, encode_table = load_table(args.table)
    else:
        auto = args.json.replace('.json', '_encode_table.json')
        if os.path.exists(auto):
            from gba_utils import load_encode_table_json
            encode_table = load_encode_table_json(auto)
            print(f"  Auto-detectada encode table: {os.path.basename(auto)}")

    repointer = BlockRepointer(
        rom_path    = args.rom,
        json_path   = args.json,
        table_start = table_start,
        stride      = args.table_stride,
        slot_index  = args.slot_index,
        terminator  = terminator,
        encode_table= encode_table,
    )
    ok = repointer.run(args.out_rom, args.out_json)
    print(f"\n  {'✓ CONCLUÍDO' if ok else '❌ FINALIZADO COM ERROS'}\n")
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()