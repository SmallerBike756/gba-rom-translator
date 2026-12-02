#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_extractor.py — Extrator de texto GBA: modo ponteiros e modo RAW

MODO PONTEIROS (padrão):
    Usa os ponteiros do jogo como âncora. Confiável para jogos onde strings
    são referenciadas diretamente (nomes, menus, itens).

    Limitação: jogos que embutem texto dentro de scripts de diálogo (ex: Mario
    & Luigi Superstar Saga) não têm ponteiros apontando para o início de cada
    frase — os ponteiros apontam para blocos de script inteiros. O modo RAW
    é mais adequado nesses casos.

MODO RAW (--raw-start / --raw-stop):
    Varre uma região contígua da ROM byte a byte, extraindo sequências de texto
    separadas pelo byte terminador. Bytes de controle (0x01-0x1F) que aparecem
    dentro do texto são preservados como tags {XX} no JSON, para que o inserter
    possa recolocá-los na posição correta.

    Use quando:
    - O jogo embute texto em scripts com control codes
    - Você conhece o range de offset onde os diálogos estão
    - Os diálogos não têm ponteiros próprios (cada um aponta para um bloco maior)

    Exemplo (Mario & Luigi Superstar Saga):
        python gba_extractor.py rom.gba \\
            --raw-start 0x3DA950 --raw-stop 0x530000 \\
            --terminator 00 --min-len 8

    ATENÇÃO: O modo RAW sem ponteiros exige respeitar rigorosamente o tamanho
    de cada string na hora de inserir — não há repointing disponível.

Uso:
    python gba_extractor.py <rom.gba> [opções]

Opções:
    --table FILE           Tabela .tbl de mapeamento de bytes
    --terminator HEX       Byte(s) terminador, ex: ff  ou  00,ff  (padrão: 00)
    --min-len N            Tamanho mínimo do texto limpo (padrão: 4)
    --out FILE             JSON de saída
    --stats                Exibe estatísticas detalhadas
    --raw-start HEX        Início do bloco RAW (ativa modo RAW)
    --raw-stop  HEX        Fim do bloco RAW
    --control-as-tag       (RAW) preserva bytes 0x01-0x1F como {XX} em vez de parar
"""

import argparse
import json
import os
import re
import sys
from typing import Dict, List, Optional, Set, Tuple

from gba_utils import (
    load_table,
    build_pointer_index,
    detect_lz77_blocks,
    collect_allowed_accents,
)


# =============================================================================
# EXTRAÇÃO DE TEXTO A PARTIR DE UM OFFSET
# =============================================================================

RE_TAG = re.compile(r'\{([0-9A-Fa-f]{2})\}')

# Bytes que nunca devem aparecer em texto (código ARM/Thumb, etc.)
_HARD_STOP_BYTES = frozenset(range(0x01, 0x09)) | frozenset(range(0x0E, 0x20)) - {0x0A, 0x0D}

MAX_STRING_LEN = 1024  # limite de segurança para evitar strings gigantes


def extract_at(rom_data: bytes, offset: int,
               terminators: Set[int],
               decode_table: Dict[int, str],
               max_len: int = MAX_STRING_LEN) -> Optional[dict]:
    """
    Extrai texto a partir de 'offset'.

    Retorna dict com campos do JSON ou None se inválido.

    Com decode_table:
        Só avança se o byte estiver mapeado na tabela.
        Bytes não mapeados param imediatamente (não geram lixo).

    Sem decode_table (ASCII):
        Aceita 0x20-0x7E e \\n (0x0A).
        Para em qualquer outro byte.
    """
    rom_size = len(rom_data)
    if offset >= rom_size:
        return None

    chars = []
    raw_bytes = bytearray()
    i = offset

    while i < rom_size and (i - offset) < max_len:
        b = rom_data[i]

        # Terminador — encerra a string
        # Exceção: se o terminador está mapeado na tabela (ex: 0x00 = espaço
        # no FireRed), trata como caractere normal.
        is_mapped = decode_table and b in decode_table
        if b in terminators and not is_mapped:
            raw_bytes.append(b)
            break

        if decode_table:
            if b in decode_table:
                chars.append(decode_table[b])
                raw_bytes.append(b)
            else:
                # Byte não mapeado — para sem consumir
                break
        else:
            # Modo ASCII
            if 0x20 <= b <= 0x7E or b == 0x0A:
                chars.append(chr(b))
                raw_bytes.append(b)
            else:
                break

        i += 1

    text = ''.join(chars)
    if not text:
        return None

    return {
        'text': text,
        'raw_bytes': bytes(raw_bytes),
        'length': len(text),
    }


# =============================================================================
# FILTROS MÍNIMOS (objetivo: remover lixo óbvio, não ser "inteligente")
# =============================================================================

# Padrões de identificadores internos de engine — nunca são diálogos
_RE_ENGINE_ID = re.compile(
    r'(gsys_|g_sys|se_|bgm_|SND_|GRP_|OBJ_|\.bin|\.map|'
    r'%[sdifx]|0x[0-9A-Fa-f]{4,}|_{3,})',
    re.IGNORECASE
)

# Repetição excessiva de mesmo caractere — preenche memória
_RE_REPEAT = re.compile(r'(.)\1{5,}')

# Sequências de fonte bitmap (A-Z sem espaço, tipicamente tabela de glifos)
_RE_BITMAP_FONT = re.compile(r'[A-Z]{10,}')


def is_valid_text(text: str, min_len: int) -> Tuple[bool, str]:
    """
    Filtros objetivos e conservadores.
    Retorna (válido, motivo_de_rejeição).
    """
    if len(text) < min_len:
        return False, 'muito_curta'

    if _RE_REPEAT.search(text):
        return False, 'repeticao_excessiva'

    if _RE_ENGINE_ID.search(text):
        return False, 'identificador_engine'

    if _RE_BITMAP_FONT.search(text):
        return False, 'fonte_bitmap'

    # String longa sem nenhum espaço ou newline = quase sempre dado
    if len(text) > 20 and ' ' not in text and '\n' not in text:
        return False, 'sem_espaco'

    return True, 'ok'


# =============================================================================
# EXTRAÇÃO PRINCIPAL GUIADA POR PONTEIROS
# =============================================================================

def extract_from_rom(
    rom_data: bytes,
    decode_table: Dict[int, str],
    terminators: Set[int],
    min_len: int,
) -> Tuple[List[dict], dict]:
    """
    Extrai texto usando ponteiros como guia.

    Retorna (resultados, stats).
    """
    rom_size = len(rom_data)
    stats = {
        'ponteiros_indexados': 0,
        'tentativas': 0,
        'extraidas': 0,
        'rejeitadas': {},
    }

    # 1. Detecta blocos LZ77 para evitar ponteiros dentro de dados comprimidos
    print("  Detectando blocos LZ77...")
    lz77_blocked = detect_lz77_blocks(rom_data)
    print(f"  {len(lz77_blocked):,} bytes em blocos LZ77 ignorados.")

    # 2. Constrói índice de ponteiros
    print("  Construindo índice de ponteiros (scan único)...")
    ptr_index = build_pointer_index(rom_data)
    stats['ponteiros_indexados'] = len(ptr_index)
    print(f"  {len(ptr_index):,} destinos únicos indexados.")

    # 3. Para cada destino, tenta extrair texto
    resultados = []
    vistos: Set[int] = set()  # evita duplicatas por offset

    for dest_offset, ptr_locations in ptr_index.items():
        # Ignora destinos dentro de LZ77 ou fora da ROM
        if dest_offset in lz77_blocked or dest_offset >= rom_size:
            continue

        if dest_offset in vistos:
            continue
        vistos.add(dest_offset)

        stats['tentativas'] += 1

        extracted = extract_at(rom_data, dest_offset, terminators, decode_table)
        if extracted is None:
            stats['rejeitadas']['sem_texto'] = stats['rejeitadas'].get('sem_texto', 0) + 1
            continue

        text = extracted['text']
        valid, reason = is_valid_text(text, min_len)
        if not valid:
            stats['rejeitadas'][reason] = stats['rejeitadas'].get(reason, 0) + 1
            continue

        stats['extraidas'] += 1
        resultados.append({
            'offset_hex'       : f'0x{dest_offset:08X}',
            'tamanho'          : extracted['length'],
            'original_text'    : text,
            'pointer_locations': [f'0x{p:08X}' for p in ptr_locations],
            'pointer_count'    : len(ptr_locations),
            'encoded_bytes'    : extracted['raw_bytes'][:-1].hex()
                                 if extracted['raw_bytes'] else '',
            'translation'      : '',
        })

    # Ordena por offset para facilitar revisão
    resultados.sort(key=lambda e: int(e['offset_hex'], 16))

    return resultados, stats


# =============================================================================
# MODO RAW — varredura de região contígua
# =============================================================================

def extract_raw(
    rom_data: bytes,
    start: int,
    stop: int,
    terminators: Set[int],
    decode_table: Dict[int, str],
    min_len: int,
    control_as_tag: bool = True,
) -> Tuple[List[dict], dict]:
    """
    Varre a região [start, stop) e extrai todas as sequências de texto
    separadas pelo byte terminador.

    Diferença do modo ponteiros:
      - Não usa índice de ponteiros — não há repointing disponível.
      - Bytes de controle (0x01-0x1F) dentro do texto são preservados como
        tags {XX} se control_as_tag=True, ou encerram a string se False.
      - O campo 'pointer_locations' sempre fica vazio.
      - O campo 'raw_size' registra o tamanho original em bytes (incluindo
        terminador), essencial para o inserter fazer in-place correto.

    Retorna (resultados, stats).
    """
    rom_size = len(rom_data)
    stop = min(stop, rom_size)
    stats = {'tentativas': 0, 'extraidas': 0, 'rejeitadas': {}}

    resultados = []
    i = start

    while i < stop:
        b = rom_data[i]

        # Byte terminador — pula
        is_mapped = decode_table and b in decode_table
        if b in terminators and not is_mapped:
            i += 1
            continue

        # Verifica se pode iniciar uma string aqui
        can_start = False
        if decode_table:
            can_start = b in decode_table
        else:
            can_start = (0x20 <= b <= 0x7E)

        if not can_start:
            # Byte de controle no início — pula
            i += 1
            continue

        # Extrai string a partir de i
        stats['tentativas'] += 1
        seg_start = i
        chars = []
        raw_bytes = bytearray()
        tag_map = {}

        while i < stop:
            b = rom_data[i]

            is_mapped = decode_table and b in decode_table
            if b in terminators and not is_mapped:
                raw_bytes.append(b)
                i += 1
                break

            if decode_table:
                if b in decode_table:
                    chars.append(decode_table[b])
                    raw_bytes.append(b)
                    i += 1
                elif 0x01 <= b <= 0x1F and control_as_tag:
                    tag = f'{{{b:02X}}}'
                    tag_map[tag] = b
                    chars.append(tag)
                    raw_bytes.append(b)
                    i += 1
                else:
                    # Byte fora da tabela e fora do range de controle — encerra
                    break
            else:
                if 0x20 <= b <= 0x7E:
                    chars.append(chr(b))
                    raw_bytes.append(b)
                    i += 1
                elif 0x01 <= b <= 0x1F and control_as_tag:
                    tag = f'{{{b:02X}}}'
                    tag_map[tag] = b
                    chars.append(tag)
                    raw_bytes.append(b)
                    i += 1
                else:
                    break

        # Texto limpo (sem tags) para medir comprimento e aplicar filtros
        text_with_tags = ''.join(chars)
        text_clean = re.sub(r'\{[0-9A-Fa-f]{2}\}', '', text_with_tags)

        if len(text_clean) < min_len:
            stats['rejeitadas']['muito_curta'] = (
                stats['rejeitadas'].get('muito_curta', 0) + 1)
            continue

        valid, reason = is_valid_text(text_clean, min_len)
        if not valid:
            stats['rejeitadas'][reason] = stats['rejeitadas'].get(reason, 0) + 1
            continue

        stats['extraidas'] += 1
        resultados.append({
            'offset_hex'       : f'0x{seg_start:08X}',
            'tamanho'          : len(text_clean),
            'original_text'    : text_clean,
            'texto_com_tags'   : text_with_tags,
            'raw_size'         : len(raw_bytes),   # bytes originais incl. terminador
            'encoded_bytes'    : raw_bytes[:-1].hex() if raw_bytes else '',
            'pointer_locations': [],               # RAW: sem repointing
            'pointer_count'    : 0,
            'translation'      : '',
        })

    return resultados, stats


# =============================================================================
# MAIN
# =============================================================================

def _main():
    parser = argparse.ArgumentParser(
        description='GBA Extractor — modo ponteiros e modo RAW',
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('rom',                    help='Arquivo ROM (.gba)')
    parser.add_argument('--table',  default=None, help='Tabela .tbl de mapeamento')
    parser.add_argument('--terminator', default='00',
                        help='Byte(s) terminador em hex, ex: ff  ou  00,ff')
    parser.add_argument('--min-len', type=int, default=4,
                        help='Tamanho mínimo do texto (padrão: 4)')
    parser.add_argument('--out',    default=None, help='Arquivo JSON de saída')
    parser.add_argument('--stats',  action='store_true',
                        help='Exibe estatísticas detalhadas')
    parser.add_argument('--raw-start', default=None,
                        help='Início do bloco RAW em hex (ativa modo RAW)')
    parser.add_argument('--raw-stop',  default=None,
                        help='Fim do bloco RAW em hex')
    parser.add_argument('--no-control-tags', action='store_true',
                        help='(RAW) encerra string em bytes de controle em vez de gerar {XX}')
    # Filtro de idioma
    parser.add_argument('--lang', default=None,
                        help='Filtra o JSON final pelo(s) idioma(s) desejado(s). '
                             'Ex: --lang en   ou   --lang en,fr  '
                             '(requer langdetect ou lingua instalado)')
    parser.add_argument('--list-langs', action='store_true',
                        help='Após extrair, exibe a distribuição de idiomas sem filtrar')
    parser.add_argument('--lang-detector', default=None,
                        choices=['langdetect', 'lingua', 'heuristic'],
                        help='Força um detector de idioma específico')
    args = parser.parse_args()

    if not os.path.exists(args.rom):
        print(f"Erro: ROM não encontrada → {args.rom}")
        sys.exit(1)

    # Modo RAW ativado?
    raw_mode = args.raw_start is not None
    raw_start = raw_stop = 0
    if raw_mode:
        try:
            raw_start = int(args.raw_start.replace('0x','').replace('0X',''), 16)
        except ValueError:
            print(f"  Erro: --raw-start inválido: {args.raw_start}")
            sys.exit(1)
        if args.raw_stop:
            try:
                raw_stop = int(args.raw_stop.replace('0x','').replace('0X',''), 16)
            except ValueError:
                print(f"  Erro: --raw-stop inválido: {args.raw_stop}")
                sys.exit(1)
        else:
            raw_stop = 0xFFFFFFFF  # até o fim da ROM

    # Terminadores
    terminators: Set[int] = set()
    for t in args.terminator.split(','):
        try:
            terminators.add(int(t.strip(), 16))
        except ValueError:
            pass
    if not terminators:
        terminators = {0x00}

    out_path = args.out or args.rom.replace('.gba', '_strings.json')

    # Carrega tabela
    decode_table, encode_table = load_table(args.table)
    if args.table and decode_table:
        print(f"  Tabela: {os.path.basename(args.table)} "
              f"({len(decode_table)} mapeamentos)")
        enc_path = out_path.replace('.json', '_encode_table.json')
        with open(enc_path, 'w', encoding='utf-8') as f:
            json.dump({k: v for k, v in encode_table.items()},
                      f, ensure_ascii=False, indent=2)
        print(f"  Encode table salva: {os.path.basename(enc_path)}")
    elif args.table:
        print(f"  Aviso: tabela '{args.table}' não carregada — usando ASCII.")
    else:
        print("  Sem tabela .tbl — modo ASCII (0x20-0x7E)")

    modo_str = (f"RAW  0x{raw_start:08X} → 0x{raw_stop:08X}"
                if raw_mode else "PONTEIROS")

    print(f"\n{'='*60}")
    print(f"  GBA EXTRACTOR")
    print(f"  ROM        : {os.path.basename(args.rom)}")
    print(f"  Saída      : {os.path.basename(out_path)}")
    print(f"  Modo       : {modo_str}")
    print(f"  Terminador : {[hex(t) for t in sorted(terminators)]}")
    print(f"  Min len    : {args.min_len}")
    if raw_mode:
        print(f"  Control tags: {'NÃO (encerra string)' if args.no_control_tags else 'SIM ({XX})'}")
    print(f"{'='*60}\n")

    # Carrega ROM
    print("  Carregando ROM...")
    with open(args.rom, 'rb') as f:
        rom_data = f.read()
    print(f"  {len(rom_data):,} bytes ({len(rom_data)/(1024*1024):.2f} MB)\n")

    # Executa extração
    if raw_mode:
        resultados, stats = extract_raw(
            rom_data=rom_data,
            start=raw_start,
            stop=raw_stop,
            terminators=terminators,
            decode_table=decode_table,
            min_len=args.min_len,
            control_as_tag=not args.no_control_tags,
        )
        print(f"\n{'─'*50}")
        print(f"  RESULTADO (modo RAW)")
        print(f"{'─'*50}")
        print(f"  Região varrida        : {raw_stop - raw_start:,} bytes")
        print(f"  Tentativas            : {stats['tentativas']:,}")
        print(f"  Strings extraídas     : {stats['extraidas']:,}")
        print(f"  ⚠ Sem ponteiros — inserção será in-place (tamanho fixo)")
    else:
        resultados, stats = extract_from_rom(
            rom_data, decode_table, terminators, args.min_len)
        print(f"\n{'─'*50}")
        print(f"  RESULTADO (modo ponteiros)")
        print(f"{'─'*50}")
        print(f"  Destinos de ponteiro  : {stats['ponteiros_indexados']:,}")
        print(f"  Tentativas de extração: {stats['tentativas']:,}")
        print(f"  Strings extraídas     : {stats['extraidas']:,}")

    total_rej = sum(stats['rejeitadas'].values())
    print(f"  Rejeitadas            : {total_rej:,}")

    if args.stats and stats['rejeitadas']:
        print(f"\n  Motivos de rejeição:")
        for motivo, count in sorted(stats['rejeitadas'].items(), key=lambda x: -x[1]):
            print(f"    {motivo:<25}: {count:,}")

    # ── Filtro de idioma (opcional) ──────────────────────────────────────────
    use_lang = args.lang or args.list_langs
    if use_lang:
        try:
            from gba_lang_filter import filter_by_language, _init_detector
            engine = _init_detector(args.lang_detector)
            print(f"\n  Detector de idioma : {engine}")

            if args.list_langs:
                print("  Analisando idiomas (modo --list-langs)...")
                _, counts = filter_by_language(resultados, {'__none__'})
                total_det = sum(counts.values())
                print(f"\n  {'Idioma':<12} {'Strings':>8}  {'%':>6}")
                print(f"  {'-'*32}")
                for lang, cnt in sorted(counts.items(), key=lambda x: -x[1]):
                    pct = cnt / total_det * 100 if total_det else 0
                    print(f"  {lang:<12} {cnt:>8,}  {pct:>5.1f}%")
                print()

            if args.lang:
                target_langs = {lg.strip() for lg in args.lang.split(',')}
                print(f"  Filtrando por idioma(s): {', '.join(sorted(target_langs))}")
                resultados, lang_counts = filter_by_language(resultados, target_langs)
                lang_tag = '_'.join(sorted(target_langs))
                out_path = out_path.replace('.json', f'_{lang_tag}.json')
                print(f"  Strings mantidas: {len(resultados):,}")

        except ImportError:
            print("\n  ⚠ gba_lang_filter.py não encontrado — filtro de idioma ignorado.")
        except Exception as e:
            print(f"\n  ⚠ Erro no filtro de idioma: {e} — ignorando filtro.")

    # Salva
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(resultados, f, ensure_ascii=False, indent=2)
    size_mb = os.path.getsize(out_path) / (1024 * 1024)
    print(f"\n  ✓ JSON salvo: {out_path} ({size_mb:.2f} MB)")

    # Amostra
    print(f"\n{'─'*50}")
    print(f"  AMOSTRA (primeiras 8 strings)")
    print(f"{'─'*50}")
    for e in resultados[:8]:
        ptrs = e['pointer_count']
        ptr_info = f"[{ptrs} ptr{'s' if ptrs != 1 else ''}]" if ptrs else "[RAW]"
        tags_info = " [tags]" if e.get('texto_com_tags','') != e['original_text'] else ""
        print(f"  [{e['offset_hex']}] ({e['tamanho']:3d}c) {ptr_info}{tags_info}  "
              f"\"{e['original_text'][:52]}\"")

    print(f"\n{'='*60}\n")


def main():
    _main()


if __name__ == '__main__':
    _main()