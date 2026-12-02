#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_inserter.py — Inserção de traduções com repointing

Estratégias de inserção:
    REPOINTING (padrão, quando há pointer_locations):
        A tradução é escrita no espaço livre ao final da ROM.
        Todos os ponteiros que apontavam para o original são atualizados
        para o novo endereço. Esta é a abordagem correta e segura.

    IN-PLACE (fallback, quando não há ponteiros):
        Escreve diretamente no offset original.
        Se a tradução for maior que o original, ela é truncada (aviso emitido).

Uso:
    python gba_inserter.py <strings_translated.json> <rom.gba> [opções]

Opções:
    --table FILE       Tabela .tbl ou _encode_table.json para encoding customizado
    --terminator HEX   Byte terminador (padrão: 00)
    --out-rom FILE     Nome da ROM traduzida
    --out-json FILE    Nome do JSON atualizado com metadados de inserção
"""

import argparse
import json
import os
import re
import struct
import sys
from typing import Dict, List, Optional

from gba_utils import GBA_ROM_BASE, load_table, load_encode_table_json


# =============================================================================
# ENCODING DE STRING PARA BYTES
# =============================================================================

_RE_TAG = re.compile(r'\{([0-9A-Fa-f]{2})\}')


def encode_string(text: str, encode_table: Dict[str, int],
                  terminator: int) -> bytes:
    """
    Converte texto traduzido de volta para bytes da ROM.

    Prioridade:
      1. Tags {XX} → byte direto
      2. encode_table (encoding customizado do jogo)
      3. ASCII padrão (fallback)
      4. '?' (0x3F) se não mapeável
    """
    result = bytearray()
    i = 0
    while i < len(text):
        m = _RE_TAG.match(text, i)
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
# INSERTER
# =============================================================================

class GBAInserter:

    def __init__(self, rom_path: str, json_path: str,
                 encode_table: Dict[str, int], terminator: int):
        self.rom_path     = rom_path
        self.json_path    = json_path
        self.encode_table = encode_table
        self.terminator   = terminator
        self.rom_data: Optional[bytearray] = None
        self.data: Optional[List[dict]] = None
        self.stats = {
            'total': 0, 'com_traducao': 0,
            'repointed': 0, 'inplace': 0,
            'truncated': 0, 'ptrs_updated': 0,
            'bytes_written': 0, 'errors': [],
        }

    def load(self) -> bool:
        if not os.path.exists(self.rom_path):
            print(f"  ❌ ROM não encontrada: {self.rom_path}")
            return False
        with open(self.rom_path, 'rb') as f:
            self.rom_data = bytearray(f.read())
        size = len(self.rom_data)
        print(f"  ✓ ROM: {size:,} bytes ({size/(1024*1024):.2f} MB)")

        if not os.path.exists(self.json_path):
            print(f"  ❌ JSON não encontrado: {self.json_path}")
            return False
        with open(self.json_path, 'r', encoding='utf-8') as f:
            self.data = json.load(f)
        translated = sum(1 for e in self.data if e.get('translation', '').strip())
        self.stats['total'] = len(self.data)
        self.stats['com_traducao'] = translated
        print(f"  ✓ JSON: {len(self.data)} strings ({translated} traduzidas)")
        return True

    def _free_space_start(self) -> int:
        """Encontra início do bloco de 0xFF no final da ROM."""
        data = self.rom_data
        pos = len(data) - 1
        while pos > 0 and data[pos] == 0xFF:
            pos -= 1
        start = pos + 1
        available = len(data) - start
        print(f"  ✓ Espaço livre: 0x{start:08X} ({available/1024:.1f} KB)")
        return start

    def _ensure_space(self, offset: int, size: int):
        needed = offset + size - len(self.rom_data)
        if needed > 0:
            self.rom_data.extend([0xFF] * needed)

    def _write_pointer(self, ptr_offset: int, new_dest: int) -> bool:
        ptr_bytes = struct.pack('<I', new_dest + GBA_ROM_BASE)
        if ptr_offset + 4 > len(self.rom_data):
            return False
        self.rom_data[ptr_offset:ptr_offset+4] = ptr_bytes
        return True

    def insert(self) -> bool:
        print(f"\n{'='*60}")
        print(f"  INSERINDO TRADUÇÕES")
        print(f"{'='*60}")

        free_ptr = self._free_space_start()
        cur = free_ptr
        done = 0

        for entry in self.data:
            translation = entry.get('translation', '').strip()
            if not translation:
                continue

            orig_offset = int(entry.get('offset_hex', '0x0').replace('0x', ''), 16)
            ptr_locs    = entry.get('pointer_locations', [])
            orig_text   = entry.get('original_text', '')

            encoded = encode_string(translation, self.encode_table, self.terminator)

            try:
                if ptr_locs:
                    # ── REPOINTING ──────────────────────────────────────────
                    self._ensure_space(cur, len(encoded))
                    self.rom_data[cur:cur+len(encoded)] = encoded

                    ptrs_ok = 0
                    for loc_str in ptr_locs:
                        loc = int(str(loc_str).replace('0x', ''), 16)
                        if self._write_pointer(loc, cur):
                            ptrs_ok += 1

                    entry['new_offset_hex']    = f'0x{cur:08X}'
                    entry['new_pointer']       = f'0x{cur + GBA_ROM_BASE:08X}'
                    entry['bytes_written']     = len(encoded)
                    entry['pointers_updated']  = ptrs_ok

                    self.stats['ptrs_updated']  += ptrs_ok
                    self.stats['bytes_written'] += len(encoded)
                    self.stats['repointed']     += 1
                    cur += len(encoded)

                else:
                    # ── IN-PLACE ─────────────────────────────────────────────
                    # Usa raw_size se disponível (modo RAW — tamanho exato na ROM)
                    # Fallback: estimativa pelo texto original
                    raw_size = entry.get('raw_size')
                    if raw_size:
                        orig_bytes = raw_size
                    else:
                        orig_bytes = len(orig_text.encode('ascii', errors='replace')) + 1

                    if len(encoded) > orig_bytes:
                        encoded = encoded[:orig_bytes-1] + bytes([self.terminator])
                        self.stats['truncated'] += 1
                        entry['aviso'] = 'tradução truncada (maior que original)'

                    self._ensure_space(orig_offset, len(encoded))
                    self.rom_data[orig_offset:orig_offset+len(encoded)] = encoded
                    entry['new_offset_hex']   = entry['offset_hex']
                    entry['bytes_written']    = len(encoded)
                    entry['pointers_updated'] = 0

                    self.stats['bytes_written'] += len(encoded)
                    self.stats['inplace']       += 1

                done += 1
                if done % 100 == 0:
                    print(f"  Progresso: {done} inseridas...", end='\r')

            except Exception as e:
                msg = f"Erro em {entry.get('offset_hex', '?')}: {e}"
                self.stats['errors'].append(msg)

        print(f"  ✓ {done} traduções inseridas        ")
        return True

    def save(self, out_rom: Optional[str] = None,
             out_json: Optional[str] = None) -> bool:
        if out_rom is None:
            base = os.path.splitext(self.rom_path)[0]
            out_rom = f"{base}_translated.gba"
        with open(out_rom, 'wb') as f:
            f.write(self.rom_data)
        size = len(self.rom_data)
        print(f"  ✓ ROM salva: {out_rom} ({size/(1024*1024):.2f} MB)")

        if out_json is None:
            out_json = self.json_path.replace('.json', '_inserted.json')
        with open(out_json, 'w', encoding='utf-8') as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        print(f"  ✓ JSON atualizado: {out_json}")
        return True

    def print_stats(self):
        s = self.stats
        print(f"\n{'='*60}")
        print(f"  ESTATÍSTICAS")
        print(f"{'='*60}")
        print(f"  Total no JSON           : {s['total']}")
        print(f"  Com tradução            : {s['com_traducao']}")
        print(f"  Repointing              : {s['repointed']}")
        print(f"  In-place                : {s['inplace']}")
        if s['truncated']:
            print(f"  ⚠ Truncadas             : {s['truncated']}")
        print(f"  Ponteiros atualizados   : {s['ptrs_updated']}")
        print(f"  Bytes escritos          : {s['bytes_written']:,} "
              f"({s['bytes_written']/1024:.1f} KB)")
        if s['errors']:
            print(f"\n  ⚠ Erros ({len(s['errors'])}):")
            for e in s['errors'][:5]:
                print(f"    {e}")
        else:
            print(f"\n  ✓ Nenhum erro.")

    def run(self, out_rom=None, out_json=None) -> bool:
        print(f"\n{'='*60}")
        print(f"  GBA INSERTER")
        enc_info = (f"{len(self.encode_table)} mapeamentos"
                    if self.encode_table else "ASCII padrão")
        print(f"  Encoding   : {enc_info}")
        print(f"  Terminador : 0x{self.terminator:02X}")
        print(f"{'='*60}\n")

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
        description='GBA Inserter — inserção de traduções com repointing')
    parser.add_argument('json',  help='JSON com traduções')
    parser.add_argument('rom',   help='ROM GBA (preferencialmente expandida)')
    parser.add_argument('--table',       default=None)
    parser.add_argument('--terminator',  default='00')
    parser.add_argument('--out-rom',     default=None)
    parser.add_argument('--out-json',    default=None)
    args = parser.parse_args()

    try:
        terminator = int(args.terminator.strip(), 16)
    except ValueError:
        print("  Terminador inválido — usando 0x00.")
        terminator = 0x00

    # Carrega tabela de encode
    encode_table: Dict[str, int] = {}
    if args.table:
        if args.table.endswith('.json'):
            encode_table = load_encode_table_json(args.table)
        else:
            _, encode_table = load_table(args.table)
        print(f"  Tabela carregada: {len(encode_table)} mapeamentos")
    else:
        # Auto-detecta _encode_table.json ao lado do JSON
        auto = args.json.replace('.json', '_encode_table.json')
        if os.path.exists(auto):
            encode_table = load_encode_table_json(auto)
            print(f"  Auto-detectada: {os.path.basename(auto)} "
                  f"({len(encode_table)} mapeamentos)")

    inserter = GBAInserter(args.rom, args.json, encode_table, terminator)
    ok = inserter.run(args.out_rom, args.out_json)

    print(f"\n  {'✓ CONCLUÍDO' if ok else '❌ FINALIZADO COM ERROS'}\n")
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()