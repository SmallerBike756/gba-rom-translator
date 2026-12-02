#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_lang_filter.py — Filtro de idioma para JSONs extraídos do GBA Extractor

Uso (filtragem de arquivo existente):
    python gba_lang_filter.py <strings.json> --lang en
    python gba_lang_filter.py <strings.json> --lang en --out en_only.json

Uso (integrado ao extractor via --lang):
    python gba_extractor.py rom.gba --lang en
    python gba_extractor.py rom.gba --lang en,es   (múltiplos idiomas)

Detectores suportados (em ordem de preferência):
    1. langdetect  — rápido, boa cobertura
    2. lingua      — mais preciso, mais lento
    3. fallback    — heurística simples baseada em charset (sem dependência extra)

Instale um dos detectores:
    pip install langdetect
    pip install lingua-language-detector
"""

import argparse
import json
import os
import re
import sys
from typing import List, Optional, Set


# =============================================================================
# DETECÇÃO DE IDIOMA — carrega o melhor detector disponível
# =============================================================================

_DETECTOR = None      # instância do detector lingua, se disponível
_DETECT_ENGINE = None # 'langdetect' | 'lingua' | 'heuristic'


def _init_detector(preferred: Optional[str] = None) -> str:
    """
    Inicializa o detector de idioma.
    Retorna o nome do engine carregado.
    """
    global _DETECTOR, _DETECT_ENGINE

    if preferred in (None, 'langdetect'):
        try:
            import langdetect  # noqa: F401
            _DETECT_ENGINE = 'langdetect'
            return _DETECT_ENGINE
        except ImportError:
            pass

    if preferred in (None, 'lingua'):
        try:
            from lingua import LanguageDetectorBuilder
            _DETECTOR = LanguageDetectorBuilder.from_all_languages().build()
            _DETECT_ENGINE = 'lingua'
            return _DETECT_ENGINE
        except ImportError:
            pass

    _DETECT_ENGINE = 'heuristic'
    return _DETECT_ENGINE


# Mapeamento lingua Language → código ISO 639-1
_LINGUA_ISO: dict = {}

def _lingua_to_iso(lang_obj) -> str:
    """Converte objeto Language do lingua para código ISO 639-1 em minúsculas."""
    global _LINGUA_ISO
    if not _LINGUA_ISO:
        try:
            from lingua import Language
            _LINGUA_ISO = {
                Language.ENGLISH: 'en', Language.PORTUGUESE: 'pt',
                Language.SPANISH: 'es', Language.FRENCH: 'fr',
                Language.GERMAN: 'de', Language.ITALIAN: 'it',
                Language.JAPANESE: 'ja', Language.CHINESE: 'zh',
                Language.KOREAN: 'ko', Language.DUTCH: 'nl',
                Language.POLISH: 'pl', Language.RUSSIAN: 'ru',
                Language.SWEDISH: 'sv', Language.NORWEGIAN: 'no',
                Language.DANISH: 'da', Language.FINNISH: 'fi',
                Language.CZECH: 'cs', Language.HUNGARIAN: 'hu',
                Language.ROMANIAN: 'ro', Language.TURKISH: 'tr',
            }
        except ImportError:
            pass
    return _LINGUA_ISO.get(lang_obj, str(lang_obj).lower().split('.')[-1])


# Heurística simples por range de caracteres Unicode
_HEURISTIC_RANGES = [
    ('ja', re.compile(r'[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]')),
    ('zh', re.compile(r'[\u4E00-\u9FFF]')),
    ('ko', re.compile(r'[\uAC00-\uD7AF]')),
    ('ru', re.compile(r'[\u0400-\u04FF]')),
    ('de', re.compile(r'\b(der|die|das|und|ist|nicht|ich|sie|wir|mit)\b', re.I)),
    ('fr', re.compile(r'\b(le|la|les|de|du|un|une|est|je|vous|nous)\b', re.I)),
    ('es', re.compile(r'\b(el|la|los|de|que|en|se|no|yo|con)\b', re.I)),
    ('pt', re.compile(r'\b(o|a|os|as|de|da|do|em|não|que|eu|você)\b', re.I)),
    ('it', re.compile(r'\b(il|la|le|di|che|in|non|si|lo|per)\b', re.I)),
]

def _heuristic_detect(text: str) -> Optional[str]:
    """Detecção por heurística: ranges unicode + palavras comuns."""
    for lang, pat in _HEURISTIC_RANGES:
        if pat.search(text):
            return lang
    # Fallback: assume inglês se somente ASCII
    if all(ord(c) < 128 for c in text if c.isalpha()):
        return 'en'
    return None


def detect_language(text: str) -> Optional[str]:
    """
    Detecta o idioma de um texto.
    Retorna código ISO 639-1 em minúsculas (ex: 'en', 'pt', 'fr') ou None.
    """
    clean = re.sub(r'\{[0-9A-Fa-f]{2}\}|\[[^\]]+\]|__TAG_\d+__', '', text).strip()
    if len(clean) < 6:
        return None

    if _DETECT_ENGINE == 'langdetect':
        try:
            from langdetect import detect, LangDetectException
            return detect(clean)
        except Exception:
            return _heuristic_detect(clean)

    if _DETECT_ENGINE == 'lingua' and _DETECTOR is not None:
        result = _DETECTOR.detect_language_of(clean)
        if result is None:
            return None
        return _lingua_to_iso(result)

    return _heuristic_detect(clean)


# =============================================================================
# FILTRO PRINCIPAL
# =============================================================================

def filter_by_language(
    data: List[dict],
    target_langs: Set[str],
    field: str = 'original_text',
    show_progress: bool = True,
) -> List[dict]:
    """
    Filtra uma lista de strings por idioma.

    Parâmetros:
        data          — lista de dicts do JSON do extractor
        target_langs  — conjunto de códigos ISO 639-1 desejados (ex: {'en', 'fr'})
        field         — campo a analisar ('original_text' ou 'translation')
        show_progress — imprime progresso no terminal

    Retorna nova lista contendo apenas as entradas nos idiomas desejados.
    """
    target_norm = {lg.lower().strip() for lg in target_langs}
    total = len(data)
    kept = []
    counts: dict = {}

    for i, entry in enumerate(data, 1):
        if show_progress and i % 500 == 0:
            pct = i / total * 100
            print(f"\r  Analisando... {i}/{total} ({pct:.0f}%)", end='', flush=True)

        text = entry.get(field, '').strip()
        if not text:
            continue

        lang = detect_language(text)
        if lang is None:
            continue

        counts[lang] = counts.get(lang, 0) + 1

        # Aceita prefixo: 'pt' aceita 'pt-br', 'pt-pt', etc.
        matched = any(
            lang == tgt or lang.startswith(tgt + '-') or tgt.startswith(lang + '-')
            for tgt in target_norm
        )
        if matched:
            kept.append(entry)

    if show_progress:
        print(f"\r  Analisados: {total}  " + " " * 20)

    return kept, counts


# =============================================================================
# MODO STANDALONE — filtra JSON existente
# =============================================================================

def _main():
    parser = argparse.ArgumentParser(
        description='GBA Lang Filter — filtra strings de um JSON por idioma',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Exemplos:
  python gba_lang_filter.py strings.json --lang en
  python gba_lang_filter.py strings.json --lang en,fr --out en_fr.json
  python gba_lang_filter.py strings.json --lang pt --detector lingua
  python gba_lang_filter.py strings.json --list-langs   (mostra idiomas detectados)
        """)

    parser.add_argument('json',          help='Arquivo JSON do gba_extractor')
    parser.add_argument('--lang',        default=None,
                        help='Idioma(s) desejado(s), separados por vírgula. Ex: en  ou  en,fr')
    parser.add_argument('--list-langs',  action='store_true',
                        help='Detecta e lista todos os idiomas presentes, sem filtrar')
    parser.add_argument('--field',       default='original_text',
                        choices=['original_text', 'translation'],
                        help='Campo a analisar (padrão: original_text)')
    parser.add_argument('--detector',    default=None,
                        choices=['langdetect', 'lingua', 'heuristic'],
                        help='Força o uso de um detector específico')
    parser.add_argument('--out',         default=None,
                        help='Arquivo JSON de saída (padrão: <nome>_<lang>.json)')
    args = parser.parse_args()

    if not args.lang and not args.list_langs:
        parser.error("Use --lang CODIGO  ou  --list-langs")

    engine = _init_detector(args.detector)
    print(f"\n{'='*58}")
    print(f"  GBA LANG FILTER")
    print(f"  Detector  : {engine}")
    print(f"{'='*58}")

    if not os.path.exists(args.json):
        print(f"❌ Arquivo não encontrado: {args.json}")
        sys.exit(1)

    with open(args.json, 'r', encoding='utf-8') as f:
        data = json.load(f)
    print(f"  ✓ {len(data):,} strings carregadas de {os.path.basename(args.json)}")

    if args.list_langs:
        print("\n  Detectando idiomas (pode levar alguns instantes)...\n")
        _, counts = filter_by_language(data, {'__none__'}, field=args.field)
        if not counts:
            print("  Nenhum idioma detectado.")
        else:
            total_det = sum(counts.values())
            print(f"  {'Idioma':<12} {'Strings':>8}  {'%':>6}")
            print(f"  {'-'*30}")
            for lang, cnt in sorted(counts.items(), key=lambda x: -x[1]):
                pct = cnt / total_det * 100
                print(f"  {lang:<12} {cnt:>8,}  {pct:>5.1f}%")
        print()
        return

    target_langs = {lg.strip() for lg in args.lang.split(',')}
    print(f"  Idioma(s) : {', '.join(sorted(target_langs))}")
    print(f"  Campo     : {args.field}\n")

    kept, counts = filter_by_language(data, target_langs, field=args.field)

    print(f"\n  Distribuição detectada:")
    total_det = sum(counts.values())
    for lang, cnt in sorted(counts.items(), key=lambda x: -x[1])[:12]:
        pct = cnt / total_det * 100 if total_det else 0
        marker = " ◀" if any(
            lang == tgt or lang.startswith(tgt + '-')
            for tgt in target_langs
        ) else ""
        print(f"    {lang:<12} {cnt:>7,}  ({pct:.1f}%){marker}")

    print(f"\n  {'─'*40}")
    print(f"  Strings mantidas : {len(kept):,} / {len(data):,} "
          f"({len(kept)/len(data)*100:.1f}%)")

    if not kept:
        print("\n  ⚠ Nenhuma string encontrada para os idiomas solicitados.")
        print("  Dica: use --list-langs para ver os idiomas disponíveis no arquivo.")
        sys.exit(0)

    lang_tag = '_'.join(sorted(target_langs))
    out_path = args.out or args.json.replace('.json', f'_{lang_tag}.json')
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(kept, f, ensure_ascii=False, indent=2)

    size_mb = os.path.getsize(out_path) / (1024 * 1024)
    print(f"  ✓ Salvo: {out_path} ({size_mb:.2f} MB)\n")


def main():
    _main()


if __name__ == '__main__':
    _main()