#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_detector.py — Detector automático de regiões de diálogo em ROMs GBA

Como funciona:
    1. ANÁLISE DE JANELAS
       Divide a ROM em janelas sobrepostas de 4KB e calcula por janela:
         - ascii_ratio  : proporção de bytes imprimíveis (0x20-0x7E)
         - high_ratio   : proporção de bytes >= 0xC0 (sprites, sons)
         - arm_ratio    : proporção de bytes típicos de código ARM/Thumb
         - term_freq    : frequência dos candidatos a terminador
         - term_cv      : coeficiente de variação dos gaps entre terminadores
                          (baixo = espaçamento regular = comportamento de string)

    2. SCORE POR JANELA
       score = ascii_ratio * 2.5
             - high_ratio  * 2.0
             - arm_ratio   * 1.5
             + regularidade_do_terminador * 3.0

    3. CLUSTERIZAÇÃO
       Janelas contíguas com score acima do limiar são fundidas num cluster.
       Clusters muito pequenos (< 8KB) são descartados.

    4. IDENTIFICAÇÃO DO TERMINADOR
       Para cada cluster, conta com qual byte cada sequência ASCII termina.
       O byte mais frequente nessa posição é o terminador candidato.
       Também calcula o coeficiente de variação dos gaps — terminador real
       tem CV baixo (strings têm comprimento parecido).

    5. RELATÓRIO
       Exibe os top clusters com score, range, terminador provável e o
       comando `extract` pronto para usar.

Uso:
    python gba_detector.py <rom.gba> [opções]

    Ou via gba_rom.py:
    python gba_rom.py detect <rom.gba> [--top N] [--min-kb N] [--out FILE]

Opções:
    --top N        Exibe os N melhores clusters (padrão: 5)
    --min-kb N     Tamanho mínimo de cluster em KB (padrão: 8)
    --window N     Tamanho da janela de análise em bytes (padrão: 4096)
    --out FILE     Salva relatório em arquivo de texto
    --json FILE    Salva resultado em JSON para uso programático
"""

import argparse
import json
import math
import os
import statistics
import struct
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from gba_utils import GBA_ROM_BASE, detect_lz77_blocks


# =============================================================================
# CONSTANTES
# =============================================================================

WINDOW_SIZE    = 4096          # tamanho da janela de análise (4 KB)
WINDOW_STEP    = WINDOW_SIZE // 2  # sobreposição de 50%
SCORE_THRESHOLD = 0.65         # score mínimo para considerar janela como texto
MIN_CLUSTER_KB  = 8            # cluster menor que isso é ignorado
TOP_N           = 5            # quantos clusters exibir por padrão

# Terminadores candidatos a checar (em ordem de prioridade)
TERM_CANDIDATES = [0x00, 0xFF, 0xFE, 0xFD, 0x50, 0x01]

# Padrões de bytes que indicam código ARM/Thumb
# Instruções Thumb comuns: 0xE8-0xEF, 0xF0-0xFF (BL/BX), 0xB5/0xBD (PUSH/POP)
_ARM_MARKERS = frozenset(
    list(range(0xE0, 0xF0)) + [0xB5, 0xBD, 0x47, 0x46]
)


# =============================================================================
# ANÁLISE DE JANELA
# =============================================================================

@dataclass
class WindowStats:
    offset: int
    ascii_ratio: float
    high_ratio: float
    arm_ratio: float
    term_stats: Dict[int, Tuple[float, float]]  # term → (freq, cv)
    score: float
    mode: str = 'texto'   # 'texto' ou 'script'


def _interleave_factor(data: bytes) -> float:
    """
    Proporção de transições ASCII↔ctrl (0x01-0x1F) na janela.
    Captura scripts com control codes curtos e bem intercalados.
    """
    n = len(data)
    if n < 2:
        return 0.0
    return sum(
        1 for i in range(n - 1)
        if ((0x20 <= data[i] <= 0x7E and 0x01 <= data[i+1] <= 0x1F) or
            (0x01 <= data[i] <= 0x1F and 0x20 <= data[i+1] <= 0x7E))
    ) / (n - 1)


def _ctrl_run_avg(data: bytes) -> float:
    """
    Comprimento médio dos blocos contínuos de bytes 0x01-0x1F.
    Scripts reais: runs curtos (1–3). Código ARM: runs longos (4+).
    """
    runs: List[int] = []
    run = 0
    for b in data:
        if 0x01 <= b <= 0x1F:
            run += 1
        elif run > 0:
            runs.append(run)
            run = 0
    if run > 0:
        runs.append(run)
    return statistics.mean(runs) if runs else 0.0


def analyze_window(data: bytes, offset: int) -> WindowStats:
    """
    Score unificado em 3 modos, detectados automaticamente:

    MODO SCRIPT-INTERCALADO
        Critério: ilf > 0.03  AND  ctrl_run_avg < 4.0  AND  ascii > 0.40
        Típico de: scripts com control codes curtos e bem intercalados.
        Detecta: Mario & Luigi (headers curtos), Pokémon, Fire Emblem.

    MODO SCRIPT-RAW
        Critério: script_ratio > 0.85  AND  ascii entre 0.35–0.85
                  AND  high_ratio < 0.10  AND  arm_ratio < 0.08
        script_ratio = proporção de bytes <= 0x7F (ASCII + NUL + ctrl).
        Captura regiões de script onde 0x00 domina como padding/header,
        tornando ilf baixo mas o conteúdo ainda é script puro.
        Detecta: Mario & Luigi Superstar Saga (região 0x3DA950).

    MODO TEXTO PURO
        Todos os outros casos com ascii_ratio razoável.
        Típico de: nomes de itens, áreas, menus, créditos.
        Usa bônus de terminador regular para reforçar o score.

    Penalidade comum: bytes >= 0xC0 (sprites/gráficos) e opcodes ARM.
    """
    n = len(data)
    if n == 0:
        return WindowStats(offset, 0, 0, 0, {}, 0)

    ascii_ratio  = sum(1 for b in data if 0x20 <= b <= 0x7E) / n
    ctrl_ratio   = sum(1 for b in data if 0x01 <= b <= 0x1F) / n
    nul_ratio    = sum(1 for b in data if b == 0x00) / n
    high_ratio   = sum(1 for b in data if b >= 0xC0) / n
    arm_ratio    = sum(1 for b in data if b in _ARM_MARKERS) / n
    # script_ratio: tudo que não é byte "alto" — o sinal mais robusto
    script_ratio = sum(1 for b in data if b <= 0x7F) / n

    ilf = _interleave_factor(data)
    cra = _ctrl_run_avg(data)

    term_stats: Dict[int, Tuple[float, float]] = {
        t: (0.0, 999.0) for t in TERM_CANDIDATES}

    # ── Detecção de modo ─────────────────────────────────────────────────
    is_script_interleaved = (ilf > 0.03 and cra < 4.0 and ascii_ratio > 0.40)
    is_script_raw         = (script_ratio > 0.85
                             and 0.35 <= ascii_ratio <= 0.85
                             and high_ratio < 0.10
                             and arm_ratio  < 0.08)

    if is_script_interleaved:
        # Control codes curtos intercalados com texto
        script_fitness   = ascii_ratio * 0.6 + ctrl_ratio * 0.4
        interleave_bonus = min(ilf / 0.05, 1.0)
        raw = (script_fitness * interleave_bonus * 2.0
               - high_ratio * 2.0 - arm_ratio * 2.0)
        score_norm = max(0.0, min(1.0, raw / 1.2))
        mode = 'script'

    elif is_script_raw:
        # Script com headers/padding de zeros — usa script_ratio diretamente
        # ascii_ratio moderado (texto misturado com zeros e ctrl)
        # penaliza bytes altos e ARM que indicariam dados binários
        raw = (script_ratio * 2.5
               - high_ratio * 3.0
               - arm_ratio  * 3.0)
        score_norm = max(0.0, min(1.0, raw / 2.5))
        mode = 'script'

    else:
        # Texto puro — analisa terminadores
        for term in TERM_CANDIDATES:
            positions = [i for i, b in enumerate(data) if b == term]
            freq = len(positions) / n
            if len(positions) >= 4:
                gaps = [positions[i+1]-positions[i]
                        for i in range(len(positions)-1)]
                mean_g = statistics.mean(gaps)
                cv = statistics.stdev(gaps)/mean_g if mean_g > 0 else 999.0
            else:
                cv = 999.0
            term_stats[term] = (freq, cv)

        best_term = max(
            (max(0.0, (1-cv/2.0)) * freq * 10
             for freq, cv in term_stats.values()
             if 0.012 <= freq <= 0.25),
            default=0.0)

        raw = (ascii_ratio * 3.0 - high_ratio * 2.0
               - arm_ratio * 1.5 + best_term * 0.4)
        score_norm = max(0.0, min(1.0, raw / 3.5))
        mode = 'texto'

    return WindowStats(
        offset      = offset,
        ascii_ratio = ascii_ratio,
        high_ratio  = high_ratio,
        arm_ratio   = arm_ratio,
        term_stats  = term_stats,
        score       = score_norm,
        mode        = mode,
    )


# =============================================================================
# CLUSTERIZAÇÃO
# =============================================================================

@dataclass
class Cluster:
    start: int
    end: int
    windows: List[WindowStats] = field(default_factory=list)
    term_candidate: int = 0x00
    term_cv: float = 999.0
    term_freq: float = 0.0
    score: float = 0.0
    ascii_ratio: float = 0.0
    mode: str = 'texto'   # 'texto' ou 'script' (modo dominante nas janelas)

    @property
    def size(self) -> int:
        return self.end - self.start

    @property
    def size_kb(self) -> float:
        return self.size / 1024


def clusterize(windows: List[WindowStats], threshold: float,
               min_bytes: int) -> List['Cluster']:
    """
    Agrupa janelas contíguas com score >= threshold em clusters.
    """
    clusters: List[Cluster] = []
    current: Optional[Cluster] = None

    for w in windows:
        if w.score >= threshold:
            if current is None:
                current = Cluster(start=w.offset, end=w.offset + WINDOW_SIZE)
            else:
                current.end = w.offset + WINDOW_SIZE
            current.windows.append(w)
        else:
            if current is not None:
                clusters.append(current)
                current = None

    if current is not None:
        clusters.append(current)

    # Filtra por tamanho mínimo
    clusters = [c for c in clusters if c.size >= min_bytes]
    return clusters


# =============================================================================
# IDENTIFICAÇÃO DO TERMINADOR
# =============================================================================

def identify_terminator(rom_data: bytes, cluster: Cluster) -> None:
    """
    Para o cluster, determina o terminador mais provável analisando
    qual byte aparece imediatamente após sequências de ASCII imprimível.

    Estratégia:
      1. Caminha pelo bloco byte a byte
      2. Quando encontra uma sequência ASCII >= 4 chars, registra o byte
         que a encerra como "candidato a terminador"
      3. O candidato mais frequente é o terminador
      4. Também mede a regularidade dos gaps entre ocorrências
    """
    data = rom_data[cluster.start:cluster.end]
    n = len(data)

    after_text: Dict[int, int] = {}  # byte → contagem
    i = 0

    while i < n:
        # Início de sequência ASCII?
        if 0x20 <= data[i] <= 0x7E:
            seq_start = i
            while i < n and 0x20 <= data[i] <= 0x7E:
                i += 1
            seq_len = i - seq_start

            if seq_len >= 4 and i < n:
                terminating_byte = data[i]
                after_text[terminating_byte] = after_text.get(terminating_byte, 0) + 1
        else:
            i += 1

    if not after_text:
        return

    # Melhor candidato: mais frequente entre os candidatos conhecidos
    best_term = 0x00
    best_count = 0
    for term in TERM_CANDIDATES:
        count = after_text.get(term, 0)
        if count > best_count:
            best_count = count
            best_term = term

    # Calcula CV dos gaps do terminador escolhido
    positions = [i for i, b in enumerate(data) if b == best_term]
    if len(positions) >= 4:
        gaps = [positions[i+1]-positions[i] for i in range(len(positions)-1)]
        mean_g = statistics.mean(gaps)
        cv = statistics.stdev(gaps)/mean_g if mean_g > 0 else 999.0
        freq = len(positions) / len(data)
    else:
        cv = 999.0
        freq = 0.0

    cluster.term_candidate = best_term
    cluster.term_cv        = cv
    cluster.term_freq      = freq


# =============================================================================
# ANÁLISE COMPLETA DA ROM
# =============================================================================

def analyze_rom(rom_data: bytes,
                window_size: int = WINDOW_SIZE,
                score_threshold: float = SCORE_THRESHOLD,
                min_cluster_kb: float = MIN_CLUSTER_KB) -> List[Cluster]:
    """
    Pipeline completo: analisa janelas → clusteriza → identifica terminadores.
    Retorna lista de clusters ordenada por score decrescente.
    """
    rom_size = len(rom_data)
    min_bytes = int(min_cluster_kb * 1024)

    # Detecta LZ77 para ignorar blocos comprimidos
    print("  Detectando blocos LZ77...")
    lz77 = detect_lz77_blocks(rom_data)
    print(f"  {len(lz77):,} bytes em LZ77 ignorados.")

    # Analisa janelas
    print(f"  Analisando ROM em janelas de {window_size//1024}KB "
          f"(sobreposição 50%)...")
    windows: List[WindowStats] = []
    total_windows = (rom_size - window_size) // WINDOW_STEP + 1

    for idx, offset in enumerate(range(0, rom_size - window_size, WINDOW_STEP)):
        # Pula janelas majoritariamente em LZ77
        lz77_in_window = sum(1 for i in range(offset, offset+window_size)
                             if i in lz77)
        if lz77_in_window > window_size * 0.5:
            windows.append(WindowStats(offset, 0, 0, 0, {}, 0))
            continue

        w = analyze_window(rom_data[offset:offset+window_size], offset)
        windows.append(w)

        if idx % 500 == 0:
            pct = idx / total_windows * 100
            print(f"    {pct:.0f}%  ({idx}/{total_windows} janelas)...",
                  end='\r')

    print(f"    100%  ({total_windows} janelas analisadas)          ")

    # Clusteriza
    print(f"  Clusterizando regiões com score >= {score_threshold:.0%}...")
    clusters = clusterize(windows, score_threshold, min_bytes)
    print(f"  {len(clusters)} clusters encontrados (>= {min_cluster_kb:.0f}KB).")

    if not clusters:
        return []

    # Identifica terminadores e score final de cada cluster
    print("  Identificando terminadores...")
    for c in clusters:
        identify_terminator(rom_data, c)
        # Score final = média dos scores das janelas do cluster
        if c.windows:
            c.score      = statistics.mean(w.score for w in c.windows)
            c.ascii_ratio = statistics.mean(w.ascii_ratio for w in c.windows)
            script_wins  = sum(1 for w in c.windows if w.mode == 'script')
            c.mode       = 'script' if script_wins > len(c.windows)//2 else 'texto'

    # Ordena por score
    clusters.sort(key=lambda c: c.score, reverse=True)
    return clusters


# =============================================================================
# CONFIANÇA DO TERMINADOR
# =============================================================================

def terminator_confidence(cv: float, freq: float) -> str:
    """
    Classifica a confiança na identificação do terminador.
    cv  = coeficiente de variação dos gaps (baixo = regular = bom)
    freq = frequência do byte na região
    """
    if cv < 0.6 and 0.01 <= freq <= 0.20:
        return "ALTA   ✓✓"
    elif cv < 1.2 and freq > 0.005:
        return "MÉDIA  ✓"
    else:
        return "BAIXA  ?"


# =============================================================================
# RELATÓRIO
# =============================================================================

def format_report(clusters: List[Cluster], rom_name: str,
                  top_n: int = TOP_N) -> str:
    lines = []
    sep = "═" * 64

    lines.append(sep)
    lines.append(f"  GBA DETECTOR — Análise de Regiões de Diálogo")
    lines.append(f"  ROM : {rom_name}")
    lines.append(sep)

    if not clusters:
        lines.append("\n  Nenhuma região de diálogo detectada.")
        lines.append("  Possíveis causas:")
        lines.append("    - ROM comprimida ou criptografada")
        lines.append("    - Texto armazenado em formato proprietário")
        lines.append("    - Threshold muito alto (tente --threshold 0.6)")
        lines.append(sep)
        return '\n'.join(lines)

    shown = clusters[:top_n]
    lines.append(f"\n  Top {len(shown)} regiões de diálogo detectadas:\n")

    for rank, c in enumerate(shown, 1):
        mode_label = ('📜 SCRIPT (diálogos com control codes)'
                      if c.mode == 'script' else
                      '📋 TEXTO PURO (itens/menus/nomes)')
        conf = terminator_confidence(c.term_cv, c.term_freq)
        term_hex = f"0x{c.term_candidate:02X}"

        lines.append(f"  {'─'*60}")
        lines.append(f"  #{rank}  Score: {c.score:.0%}   ASCII: {c.ascii_ratio:.0%}"
                     f"   Tamanho: {c.size_kb:.0f} KB")
        lines.append(f"      Modo   : {mode_label}")
        lines.append(f"      Range  : 0x{c.start:08X} → 0x{c.end:08X}")
        lines.append(f"      Terminador provável : {term_hex}"
                     f"   Confiança: {conf}")
        lines.append(f"      (CV={c.term_cv:.2f}, freq={c.term_freq:.3f})")
        lines.append("")
        lines.append(f"  ► Comando extract:")
        lines.append(f"      python gba_rom.py extract ROM.gba \\")
        lines.append(f"          --raw-start 0x{c.start:08X}"
                     f" --raw-stop 0x{c.end:08X} \\")
        lines.append(f"          --terminator {c.term_candidate:02x}"
                     f" --min-len 6")
        lines.append("")

    lines.append(f"  {'─'*60}")
    lines.append(f"  NOTAS:")
    lines.append(f"  • Ajuste --min-len conforme o jogo (6-10 para diálogos)")
    lines.append(f"  • Se a confiança for BAIXA, teste os terminadores manualmente")
    lines.append(f"  • Regiões com score < 70% provavelmente não são texto puro")
    lines.append(sep)

    return '\n'.join(lines)


# =============================================================================
# MAIN
# =============================================================================

def detect(rom_path: str,
           top_n: int = TOP_N,
           min_kb: float = MIN_CLUSTER_KB,
           window_size: int = WINDOW_SIZE,
           out_txt: Optional[str] = None,
           out_json: Optional[str] = None) -> List[Cluster]:
    """
    Entry point programático — chamado pelo gba_rom.py.
    Retorna lista de clusters.
    """
    if not os.path.exists(rom_path):
        print(f"  Erro: ROM não encontrada → {rom_path}")
        return []

    print(f"\n{'═'*64}")
    print(f"  GBA DETECTOR")
    print(f"  ROM    : {os.path.basename(rom_path)}")
    print(f"  Top    : {top_n} clusters")
    print(f"  Min KB : {min_kb} KB")
    print(f"{'═'*64}\n")

    print("  Carregando ROM...")
    with open(rom_path, 'rb') as f:
        rom_data = f.read()
    print(f"  {len(rom_data):,} bytes ({len(rom_data)/(1024*1024):.2f} MB)\n")

    clusters = analyze_rom(rom_data,
                           window_size=window_size,
                           min_cluster_kb=min_kb)

    report = format_report(clusters, os.path.basename(rom_path), top_n)
    print(report)

    if out_txt:
        with open(out_txt, 'w', encoding='utf-8') as f:
            f.write(report)
        print(f"\n  ✓ Relatório salvo: {out_txt}")

    if out_json:
        data = [{
            'rank'          : i+1,
            'start_hex'     : f'0x{c.start:08X}',
            'end_hex'       : f'0x{c.end:08X}',
            'size_kb'       : round(c.size_kb, 1),
            'score'         : round(c.score, 3),
            'ascii_ratio'   : round(c.ascii_ratio, 3),
            'terminator_hex': f'0x{c.term_candidate:02X}',
            'term_cv'       : round(c.term_cv, 3),
            'term_freq'     : round(c.term_freq, 4),
            'confidence'    : terminator_confidence(c.term_cv, c.term_freq),
            'extract_cmd'   : (
                f"python gba_rom.py extract ROM.gba "
                f"--raw-start 0x{c.start:08X} --raw-stop 0x{c.end:08X} "
                f"--terminator {c.term_candidate:02x} --min-len 6"
            ),
        } for i, c in enumerate(clusters[:top_n])]
        with open(out_json, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"  ✓ JSON salvo: {out_json}")

    return clusters


def main():
    parser = argparse.ArgumentParser(
        description='GBA Detector — detecta regiões de diálogo automaticamente',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    parser.add_argument('rom',                      help='Arquivo ROM (.gba)')
    parser.add_argument('--top',     type=int,   default=TOP_N,
                        help=f'Exibe os N melhores clusters (padrão: {TOP_N})')
    parser.add_argument('--min-kb',  type=float, default=MIN_CLUSTER_KB,
                        help=f'Tamanho mínimo do cluster em KB (padrão: {MIN_CLUSTER_KB})')
    parser.add_argument('--window',  type=int,   default=WINDOW_SIZE,
                        help=f'Tamanho da janela de análise (padrão: {WINDOW_SIZE})')
    parser.add_argument('--out',     default=None, help='Salva relatório .txt')
    parser.add_argument('--json',    default=None, help='Salva resultado .json')
    args = parser.parse_args()

    detect(
        rom_path    = args.rom,
        top_n       = args.top,
        min_kb      = args.min_kb,
        window_size = args.window,
        out_txt     = args.out,
        out_json    = args.json,
    )


if __name__ == '__main__':
    main()