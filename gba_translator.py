#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_translator.py — Tradução automática com preservação de control codes

Motores suportados:
    google  — deep-translator (gratuito, sem API key)
    claude  — Anthropic API (melhor qualidade, requer ANTHROPIC_API_KEY)

Uso:
    python gba_translator.py <strings.json> [opções]

Opções:
    --dest LANG        Idioma de destino (padrão: pt)
    --src LANG         Idioma de origem (padrão: auto)
    --game NOME        Nome do jogo para contexto de tradução
    --engine ENGINE    google ou claude (padrão: google)
    --all              Retraduz strings que já têm tradução
    --delay N          Delay entre requisições em segundos (padrão: 0.8)
    --dry-run          Mostra o que seria traduzido sem fazer nada
    --out FILE         Arquivo de saída
    --autosave N       Salva checkpoint a cada N strings (padrão: 50)
    --no-autosave      Desativa o autosave
    --resume           Retoma de um checkpoint existente (.checkpoint.json)
"""

import argparse
import json
import os
import re
import signal
import sys
import time
from typing import Dict, List, Optional, Set, Tuple

from gba_utils import collect_allowed_accents, filter_accents


# =============================================================================
# SISTEMA DE AUTOSAVE / CHECKPOINT
# =============================================================================

def _checkpoint_path(json_path: str) -> str:
    """Retorna o caminho do arquivo de checkpoint para um JSON."""
    base = os.path.splitext(json_path)[0]
    return base + '.checkpoint.json'


def save_checkpoint(data: List[dict], checkpoint_path: str,
                    stats: dict, idx: int) -> None:
    """Salva progresso atual em arquivo de checkpoint de forma atômica."""
    payload = {
        'last_index': idx,
        'stats': stats,
        'data': data,
    }
    tmp = checkpoint_path + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, checkpoint_path)   # substituição atômica — sem corrupção
        print(f"\n  💾 Checkpoint salvo: {os.path.basename(checkpoint_path)} "
              f"(idx {idx}, traduzidas: {stats.get('done', 0)})")
    except Exception as e:
        print(f"\n  ⚠ Falha ao salvar checkpoint: {e}")


def load_checkpoint(checkpoint_path: str) -> Optional[dict]:
    """Carrega checkpoint existente. Retorna None se não existir ou estiver corrompido."""
    if not os.path.exists(checkpoint_path):
        return None
    try:
        with open(checkpoint_path, 'r', encoding='utf-8') as f:
            payload = json.load(f)
        if not {'last_index', 'stats', 'data'}.issubset(payload):
            return None
        return payload
    except Exception as e:
        print(f"  ⚠ Checkpoint corrompido ({e}) — ignorando.")
        return None


# =============================================================================
# DEPENDÊNCIAS OPCIONAIS
# =============================================================================

try:
    from deep_translator import GoogleTranslator
    GOOGLE_OK = True
except ImportError:
    GOOGLE_OK = False

try:
    import anthropic
    CLAUDE_OK = True
except ImportError:
    CLAUDE_OK = False


# =============================================================================
# PROTEÇÃO / RESTAURAÇÃO DE TAGS
# Impede que o tradutor altere control codes como {0A}, [END], \n, etc.
# =============================================================================

_TAG_PATTERNS = [
    # Uma sequência contígua de tags {XX} ({FF}{0B}{01}) é UM token só: o
    # tradutor vê um bloco opaco e não consegue separar os bytes de um comando.
    re.compile(r'(?:\{[0-9A-Fa-f]{2}\})+'),
    re.compile(r'\[[\w:]+\]'),             # [END], [COLOR:2]
    re.compile(r'\\[ntr]'),               # \n, \t, \r literais
    re.compile(r'<[\w\s]+>'),             # <HERO>, <n>, <MY TAG>
    re.compile(r'%[sdif%]'),              # %s, %d
    re.compile(r'0x[0-9A-Fa-f]+'),       # 0xFF
]
# (Espaços NÃO são mais tokenizados: antes cada espaço virava um placeholder e o
#  motor de tradução recebia o texto picotado em palavras soltas.)

_PH_FMT = '__TAG_{:03d}__'
_PH_RE  = re.compile(r'__TAG_(\d{3})__')

def _protect(text: str) -> Tuple[str, dict]:
    mapa = {}
    counter = [0]

    def sub(m):
        idx = counter[0]
        mapa[idx] = m.group(0)
        counter[0] += 1
        return _PH_FMT.format(idx)

    protected = text
    for pat in _TAG_PATTERNS:
        protected = pat.sub(sub, protected)
    return protected, mapa


# Formato novo (gba_table_text): entradas com este 'schema' têm comandos/bytes raw
# como tags {XX} e NÃO aceitam tradução com tags perdidas ou inventadas.
_TABLE_SCHEMA = 'gba-table-text/1'
_BYTE_TAG = re.compile(r'\{[0-9A-Fa-f]{2}\}')


def _tags_compatible(original: str, translated: str) -> bool:
    """Mesmas tags {XX} (como multiconjunto, em qualquer ordem) no original e na
    tradução. Pega tag perdida ou inventada; a conferência estrutural completa
    (comandos quebrados/reagrupados) é feita na inserção."""
    def tags(t):
        return sorted(m.upper() for m in _BYTE_TAG.findall(t))
    return tags(original) == tags(translated)


def _restore(text: str, mapa: dict) -> Tuple[str, List[str]]:
    warnings = []
    found = {int(m.group(1)) for m in _PH_RE.finditer(text)}
    expected = set(mapa.keys())

    for idx in expected - found:
        warnings.append(f"tag perdida: '{mapa[idx]}'")
    for idx in found - expected:
        warnings.append(f"placeholder extra: idx {idx}")

    def restore(m):
        return mapa.get(int(m.group(1)), f'{{?{m.group(1)}?}}')

    return _PH_RE.sub(restore, text), warnings


# =============================================================================
# CONTEXTOS DE JOGO (system prompt para Claude)
# =============================================================================

_GAME_CONTEXTS = {
    'mario & luigi': 'RPG com humor nonsense, falas exageradas e personagens carismáticos.',
    'pokemon'      : 'RPG com falas curtas e entusiastas. Nomes de Pokémon nunca são traduzidos.',
    'zelda'        : 'Aventura/RPG com tom épico. Falas formais para NPCs e antagonistas.',
    'fire emblem'  : 'RPG tático com tom sério e emoções intensas.',
    'default'      : 'Jogo de RPG/ação. Mantenha o tom original.',
}

_SYSTEM_PROMPT = """\
Você é um tradutor especializado em jogos GBA (Game Boy Advance).
Traduza textos de diálogo para {destino}.

Regras:
1. Traduza apenas o texto visível. Os placeholders têm o formato __TAG_000__ (três dígitos): nunca os altere, remova, duplique ou divida; mantenha-os no ponto equivalente do texto traduzido.
2. Contexto do jogo: {contexto}
3. Nomes próprios de personagens, lugares e itens NÃO devem ser traduzidos.
4. Responda APENAS com o texto traduzido, sem explicações ou formatação extra.
5. Se o texto for um comando técnico ou sigla sem sentido linguístico, retorne-o exatamente."""

_LANG_NAMES = {
    'pt': 'Português do Brasil', 'es': 'Espanhol', 'fr': 'Francês',
    'de': 'Alemão', 'it': 'Italiano', 'ja': 'Japonês',
}


def _build_system_prompt(dest_lang: str, game_name: str) -> str:
    game_lower = (game_name or '').lower()
    context = next(
        (ctx for key, ctx in _GAME_CONTEXTS.items() if key in game_lower),
        _GAME_CONTEXTS['default']
    )
    dest_name = _LANG_NAMES.get(dest_lang, dest_lang.upper())
    return _SYSTEM_PROMPT.format(destino=dest_name, contexto=context)


# =============================================================================
# MOTORES DE TRADUÇÃO
# =============================================================================

def _translate_google(text: str, src: str, dest: str,
                       retries: int = 3) -> Optional[str]:
    if not GOOGLE_OK:
        return None
    for attempt in range(1, retries + 1):
        try:
            result = GoogleTranslator(source=src, target=dest).translate(text)
            time.sleep(0.2)
            return result
        except Exception as e:
            print(f"  [google] tentativa {attempt}: {e}")
            time.sleep(2)
    return None


def _translate_claude(text: str, system: str, src: str, dest: str,
                       client, retries: int = 2) -> Optional[str]:
    if not CLAUDE_OK or client is None:
        return None
    prompt = f"Traduza de {src} para {dest}:\n\n{text}"
    for attempt in range(1, retries + 1):
        try:
            msg = client.messages.create(
                model='claude-sonnet-4-20250514',
                max_tokens=1024,
                system=system,
                messages=[{'role': 'user', 'content': prompt}]
            )
            return msg.content[0].text.strip()
        except Exception as e:
            print(f"  [claude] tentativa {attempt}: {e}")
            time.sleep(3)
    return None


def translate_one(text: str, src: str, dest: str, engine: str,
                   system_prompt: str, claude_client) -> Tuple[Optional[str], List[str]]:
    """Traduz uma string com proteção/restauração de tags."""
    protected, tag_map = _protect(text)

    # Se só há placeholders, não há nada a traduzir
    if not _PH_RE.sub('', protected).strip():
        return text, []

    if engine == 'claude':
        raw = _translate_claude(protected, system_prompt, src, dest, claude_client)
    else:
        raw = _translate_google(protected, src, dest)

    if not raw:
        return None, ['falha na tradução']

    restored, warnings = _restore(raw, tag_map)
    return restored, warnings


# =============================================================================
# PIPELINE
# =============================================================================

def translate_json(
    data: List[dict],
    src: str,
    dest: str,
    engine: str,
    only_missing: bool,
    delay: float,
    dry_run: bool,
    game_name: str,
    claude_client,
    autosave_every: int = 50,
    checkpoint_path: Optional[str] = None,
    resume_from: int = 0,
) -> dict:

    system_prompt = _build_system_prompt(dest, game_name)
    allowed_accents = collect_allowed_accents(data)

    stats = {'total': len(data), 'done': 0, 'skipped': 0,
             'failed': 0, 'tag_warnings': 0}

    print(f"\n{'='*58}")
    print(f"  Motor   : {engine.upper()}")
    print(f"  Direção : {src} → {dest}")
    print(f"  Jogo    : {game_name or '(não especificado)'}")
    if dry_run:
        print(f"  *** DRY-RUN ***")
    if autosave_every and checkpoint_path and not dry_run:
        print(f"  Autosave: a cada {autosave_every} strings")
        print(f"  Checkpoint: {os.path.basename(checkpoint_path)}")
    if resume_from > 0:
        print(f"  ▶ Retomando do índice {resume_from}")
    print(f"{'='*58}\n")

    # Handler para Ctrl+C — salva antes de sair
    interrupted = [False]

    def _handle_interrupt(sig, frame):
        interrupted[0] = True
        print('\n\n  ⚠ Interrompido pelo usuário. Salvando checkpoint...')

    if not dry_run and checkpoint_path:
        signal.signal(signal.SIGINT, _handle_interrupt)
        try:
            signal.signal(signal.SIGTERM, _handle_interrupt)
        except (OSError, ValueError):
            pass   # SIGTERM pode não estar disponível em todos os ambientes

    for idx, entry in enumerate(data, 1):
        if idx <= resume_from:
            # Conta as já traduzidas ao retomar
            if entry.get('translation', '').strip():
                stats['done'] += 1
            else:
                stats['skipped'] += 1
            continue

        if interrupted[0]:
            break

        original = entry.get('original_text', '').strip()
        if not original:
            stats['skipped'] += 1
            continue

        if only_missing and entry.get('translation', '').strip():
            stats['skipped'] += 1
            continue

        print(f"[{idx}/{stats['total']}] {original[:52]!r}", end=' → ', flush=True)

        if dry_run:
            print('(dry-run)')
            continue

        translation, warnings = translate_one(
            original, src, dest, engine, system_prompt, claude_client)

        if (translation and entry.get('schema') == _TABLE_SCHEMA
                and (warnings or not _tags_compatible(original, translation))):
            # Formato novo: tradução com tags perdidas/inventadas é REJEITADA
            # (o original é mantido) em vez de gravada com aviso. A contagem de
            # 'failed' é feita pelo ramo else abaixo (translation vira None).
            stats['tag_warnings'] += 1
            print(f"❌ rejeitada (tags): {(warnings or ['tags diferentes do original'])[0]}")
            translation = None
        if translation:
            translation = filter_accents(translation, allowed_accents)
            entry['translation'] = translation
            stats['done'] += 1
            warn_str = f" ⚠ {warnings[0]}" if warnings else ''
            if warnings:
                stats['tag_warnings'] += 1
            print(f"{translation[:50]!r} ✓{warn_str}")
        else:
            stats['failed'] += 1
            print('❌ Falhou')

        # Autosave periódico
        if (autosave_every and checkpoint_path
                and stats['done'] > 0
                and stats['done'] % autosave_every == 0):
            save_checkpoint(data, checkpoint_path, stats, idx)

        time.sleep(delay)

    # Autosave final se houve interrupção
    if interrupted[0] and checkpoint_path:
        save_checkpoint(data, checkpoint_path, stats, idx)
        print("  Retome com --resume para continuar de onde parou.\n")

    return stats


# =============================================================================
# MAIN
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description='GBA Translator — tradução automática com proteção de tags')
    parser.add_argument('json')
    parser.add_argument('--src',     default='auto')
    parser.add_argument('--dest',    default='pt')
    parser.add_argument('--game',    default='')
    parser.add_argument('--engine',  default='google', choices=['google', 'claude'])
    parser.add_argument('--all',     action='store_true')
    parser.add_argument('--delay',   type=float, default=0.8)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--out',     default=None)
    parser.add_argument('--autosave', type=int, default=50, metavar='N',
                        help='Salva checkpoint a cada N traduções (padrão: 50)')
    parser.add_argument('--no-autosave', action='store_true',
                        help='Desativa o autosave automático')
    parser.add_argument('--resume', action='store_true',
                        help='Retoma de um checkpoint existente (.checkpoint.json)')
    args = parser.parse_args()

    print(f"\n{'='*58}")
    print(f"  GBA TRANSLATOR")
    print(f"{'='*58}")

    if args.engine == 'google' and not GOOGLE_OK:
        print("❌ deep-translator não instalado: pip install deep-translator")
        sys.exit(1)

    claude_client = None
    if args.engine == 'claude':
        if not CLAUDE_OK:
            print("❌ anthropic não instalado: pip install anthropic")
            sys.exit(1)
        api_key = os.environ.get('ANTHROPIC_API_KEY')
        if not api_key:
            print("❌ Variável ANTHROPIC_API_KEY não definida.")
            sys.exit(1)
        claude_client = anthropic.Anthropic(api_key=api_key)
        print("  ✓ Cliente Claude inicializado.")

    if not os.path.exists(args.json):
        print(f"❌ Arquivo não encontrado: {args.json}")
        sys.exit(1)

    ckpt_path = _checkpoint_path(args.json)
    resume_from = 0

    # --resume: tenta carregar progresso anterior
    if args.resume:
        ckpt = load_checkpoint(ckpt_path)
        if ckpt:
            data = ckpt['data']
            resume_from = ckpt['last_index']
            print(f"  ▶ Checkpoint encontrado: {resume_from} strings já processadas.")
        else:
            print("  ⚠ Nenhum checkpoint encontrado — iniciando do zero.")
            with open(args.json, 'r', encoding='utf-8') as f:
                data = json.load(f)
    else:
        with open(args.json, 'r', encoding='utf-8') as f:
            data = json.load(f)

    print(f"  ✓ {len(data)} strings carregadas.")

    autosave_every = 0 if args.no_autosave or args.dry_run else args.autosave

    stats = translate_json(
        data=data,
        src=args.src,
        dest=args.dest,
        engine=args.engine,
        only_missing=not args.all,
        delay=args.delay,
        dry_run=args.dry_run,
        game_name=args.game,
        claude_client=claude_client,
        autosave_every=autosave_every,
        checkpoint_path=ckpt_path if autosave_every else None,
        resume_from=resume_from,
    )

    print(f"\n{'='*58}")
    print(f"  RESUMO")
    print(f"  Total     : {stats['total']}")
    print(f"  Traduzidas: {stats['done']}")
    print(f"  Ignoradas : {stats['skipped']}")
    print(f"  Falhas    : {stats['failed']}")
    if stats['tag_warnings']:
        print(f"  ⚠ Tags corrompidas em {stats['tag_warnings']} strings")
    print(f"{'='*58}")

    if not args.dry_run and stats['done'] > 0:
        out = args.out or args.json.replace('.json', '_translated.json')
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"\n  ✓ Salvo: {out}")
        # Remove checkpoint após conclusão bem-sucedida
        if os.path.exists(ckpt_path):
            os.remove(ckpt_path)
            print(f"  🗑 Checkpoint removido: {os.path.basename(ckpt_path)}")
        print()
    elif args.dry_run:
        print("\n  (Dry-run: nada salvo)\n")
    else:
        print("\n  Nenhuma tradução realizada.\n")


if __name__ == '__main__':
    main()