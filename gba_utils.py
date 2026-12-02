#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_utils.py — Utilitários compartilhados do GBA ROM Translator
Elimina código duplicado entre os módulos.
"""

import os
import re
import struct
import math
from collections import Counter
from typing import Dict, Set, Tuple, Optional


# =============================================================================
# CONSTANTES GBA
# =============================================================================

GBA_ROM_BASE = 0x08000000
GBA_ROM_END  = 0x09FFFFFF


# =============================================================================
# TABELA .TBL
# =============================================================================

def load_table(path: Optional[str]) -> Tuple[Dict[int, str], Dict[str, int]]:
    """
    Carrega arquivo .tbl e retorna (decode_table, encode_table).
    decode: byte_int → char_str
    encode: char_str → byte_int
    Preserva espaços — não faz strip() no valor após '='.
    """
    decode: Dict[int, str] = {}
    encode: Dict[str, int] = {}

    if not path or not os.path.exists(path):
        return decode, encode

    try:
        with open(path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.replace('\r', '').replace('\n', '')
                if not line.strip() or line.startswith(('#', '//')):
                    continue
                if '=' not in line:
                    continue
                hex_str, char = line.split('=', 1)
                try:
                    b = int(hex_str.strip(), 16)
                    decode[b] = char
                    encode[char] = b
                except ValueError:
                    continue
    except Exception as e:
        print(f"  [utils] Erro ao carregar tabela '{path}': {e}")

    return decode, encode


def load_encode_table_json(path: str) -> Dict[str, int]:
    """Carrega encode table gerada pelo extrator (_encode_table.json)."""
    import json
    encode: Dict[str, int] = {}
    if not path or not os.path.exists(path):
        return encode
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        # O JSON pode ter valores int ou string hex
        for k, v in data.items():
            if isinstance(v, int):
                encode[k] = v
            else:
                try:
                    encode[k] = int(str(v), 16)
                except ValueError:
                    pass
    except Exception as e:
        print(f"  [utils] Erro ao carregar encode table JSON '{path}': {e}")
    return encode


# =============================================================================
# LZ77 — DETECÇÃO DE BLOCOS COMPRIMIDOS
# =============================================================================

def detect_lz77_blocks(rom_data: bytes) -> Set[int]:
    """
    Mapeia offsets que pertencem a blocos LZ77 comprimidos.
    Cabeçalho GBA LZ77: 0x10 + 3 bytes de tamanho (LE 24-bit).
    Esses offsets serão ignorados na varredura de ponteiros e texto.
    """
    blocked: Set[int] = set()
    rom_size = len(rom_data)
    i = 0

    while i < rom_size - 4:
        if rom_data[i] == 0x10:
            size = (rom_data[i+1] |
                    (rom_data[i+2] << 8) |
                    (rom_data[i+3] << 16))
            if 16 <= size <= 524288:
                compressed_estimate = max(size // 2, 32)
                end = min(rom_size, i + 4 + compressed_estimate)
                blocked.update(range(i, end))
                i = end
                continue
        i += 1

    return blocked


# =============================================================================
# ÍNDICE DE PONTEIROS GBA
# =============================================================================

def build_pointer_index(rom_data: bytes) -> Dict[int, list]:
    """
    Scan único na ROM — devolve índice: dest_offset → [ptr_offset, ...]

    Filtros para eliminar ponteiros fantasmas:
      A) Alinhamento: só aceita ponteiros em offsets múltiplos de 4.
      B) Contexto: exige pelo menos um vizinho imediato (±4 bytes) que
         também seja um ponteiro GBA válido (tabelas são contíguas).
    """
    rom_size = len(rom_data)

    # Passo 1 — candidatos alinhados
    candidatos: Dict[int, list] = {}
    for i in range(0, rom_size - 3, 4):
        value = struct.unpack_from('<I', rom_data, i)[0]
        if GBA_ROM_BASE <= value <= GBA_ROM_END:
            dest = value - GBA_ROM_BASE
            if dest < rom_size:
                candidatos.setdefault(dest, []).append(i)

    # Passo 2 — filtra por contexto de tabela
    index: Dict[int, list] = {}
    for dest, offsets in candidatos.items():
        validos = []
        for i in offsets:
            for delta in (-4, 4):
                viz = i + delta
                if 0 <= viz <= rom_size - 4:
                    v = struct.unpack_from('<I', rom_data, viz)[0]
                    if GBA_ROM_BASE <= v <= GBA_ROM_END:
                        validos.append(i)
                        break
        if validos:
            index[dest] = validos

    return index


# =============================================================================
# ENTROPIA DE SHANNON
# =============================================================================

def shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    counts = Counter(text)
    total = len(text)
    return -sum((c/total) * math.log2(c/total) for c in counts.values())


# =============================================================================
# EXPANSÃO DE ROM
# =============================================================================

def expand_rom(rom_path: str, output_path: Optional[str] = None,
               target_mb: Optional[int] = None) -> bool:
    """Expande a ROM até o próximo MB (ou target_mb) preenchendo com 0xFF."""
    GBA_MAX_MB = 32
    ONE_MB = 1024 * 1024

    if not os.path.exists(rom_path):
        print(f"  Erro: ROM não encontrada → {rom_path}")
        return False

    with open(rom_path, 'rb') as f:
        rom_data = bytearray(f.read())

    original_size = len(rom_data)

    if target_mb is not None:
        target_mb = min(target_mb, GBA_MAX_MB)
        target_size = target_mb * ONE_MB
        if target_size <= original_size:
            print("  ROM já é maior ou igual ao tamanho alvo.")
            return False
        final_mb = target_mb
    else:
        current_mb = original_size / ONE_MB
        next_mb = math.ceil(current_mb) if current_mb != int(current_mb) else int(current_mb) + 1
        target_size = next_mb * ONE_MB
        if original_size == target_size:
            print(f"  ROM já está em {next_mb} MB exatos.")
            return True
        final_mb = next_mb

    bytes_to_add = target_size - original_size
    print(f"\n  Expandindo ROM:")
    print(f"    {original_size / ONE_MB:.2f} MB  →  {final_mb} MB")
    print(f"    Adicionando {bytes_to_add / 1024:.1f} KB ({bytes_to_add} bytes de 0xFF)")

    rom_data.extend([0xFF] * bytes_to_add)

    if output_path is None:
        base = os.path.splitext(rom_path)[0]
        output_path = f"{base}_expanded.gba"

    with open(output_path, 'wb') as f:
        f.write(rom_data)

    print(f"  ✓ ROM expandida salva: {output_path}")
    return True


# =============================================================================
# ACCENT FILTER — preserva só os acentos que existem nos originais
# =============================================================================

_ACCENT_MAP = str.maketrans(
    "áàâãäéèêëíìîïóòôõöúùûüçÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ",
    "aaaaaeeeeiiiiooooouuuucAAAAAEEEEIIIIOOOOOUUUUC"
)
_ACCENTED_CHARS = set("áàâãäéèêëíìîïóòôõöúùûüçÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ")


def filter_accents(translation: str, allowed: Set[str]) -> str:
    """Remove acentos não presentes nos textos originais."""
    result = []
    for ch in translation:
        if ch in _ACCENTED_CHARS and ch not in allowed:
            result.append(ch.translate(_ACCENT_MAP))
        else:
            result.append(ch)
    return ''.join(result)


def collect_allowed_accents(strings_data: list) -> Set[str]:
    """Coleta todos os acentos que aparecem nos textos originais."""
    allowed: Set[str] = set()
    for entry in strings_data:
        for ch in entry.get('original_text', ''):
            if ch in _ACCENTED_CHARS:
                allowed.add(ch)
    return allowed

# =============================================================================
# UTILITÁRIOS DE EXIBIÇÃO
# =============================================================================

def format_size(n_bytes: int) -> str:
    """Formata um número de bytes em string legível (B / KB / MB)."""
    if n_bytes >= 1024 * 1024:
        return f"{n_bytes / (1024 * 1024):.2f} MB"
    if n_bytes >= 1024:
        return f"{n_bytes / 1024:.1f} KB"
    return f"{n_bytes} B"


# =============================================================================
# CAMINHOS DE CHECKPOINT — compartilhado entre translator e rom
# =============================================================================

def checkpoint_path_for(json_path: str) -> str:
    """Retorna o caminho padrão do checkpoint para um JSON de strings."""
    base = os.path.splitext(json_path)[0]
    return base + '.checkpoint.json'