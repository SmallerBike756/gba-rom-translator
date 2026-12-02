#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_rom.py — GBA ROM Translator  |  Entry point principal

Uso rápido (modo interativo):
    python gba_rom.py

Uso direto por linha de comando:
    python gba_rom.py extract  <rom.gba> [--table T.tbl] [--terminator ff]
    python gba_rom.py translate <strings.json> [--engine claude] [--dest pt]
    python gba_rom.py insert   <strings_translated.json> <rom.gba>
    python gba_rom.py expand   <rom.gba> [--mb 16]
    python gba_rom.py extract-table <rom.gba> --profile P.json [--tbl T.tbl] [--verify]
    python gba_rom.py insert-table  <table.json> <rom.gba> --profile P.json [--tbl T.tbl]
    python gba_rom.py pipeline <rom.gba> [--table T.tbl] [--dest pt]
                                         [--engine google|claude]

O comando 'pipeline' executa extract → translate → insert em sequência.
"""

import argparse
import json
import os
import sys
from typing import Optional


# =============================================================================
# HELPERS DE UI
# =============================================================================

def _header(title: str):
    print(f"\n{'═'*60}")
    print(f"  {title}")
    print(f"{'═'*60}\n")


def _ask(prompt: str, default: str = '') -> str:
    val = input(f"  {prompt} [{default}]: ").strip() if default else input(f"  {prompt}: ").strip()
    return val or default


def _ask_yn(prompt: str, default: bool = False) -> bool:
    hint = 'S/n' if default else 's/N'
    val = input(f"  {prompt} ({hint}): ").strip().lower()
    if not val:
        return default
    return val in ('s', 'sim', 'y', 'yes')


def _check_file(path: str, label: str) -> bool:
    if not os.path.exists(path):
        print(f"\n  ❌ {label} não encontrado: {path}")
        return False
    return True


def _refuse_table_json(json_path: str) -> bool:
    """True (e avisa) se o JSON é do formato novo, que só 'insert-table' aceita."""
    try:
        from gba_table_text import is_table_json
    except ImportError:
        return False
    if is_table_json(json_path):
        print("\n  ❌ Este JSON é do formato 'gba-table-text/1' (extract-table)."
              "\n     Use:  python gba_rom.py insert-table <json> <rom> --profile <perfil.json>")
        return True
    return False


# =============================================================================
# WRAPPERS DE MÓDULO
# =============================================================================

def cmd_extract(rom: str, table: Optional[str] = None,
                terminator: str = '00', min_len: int = 4,
                out: Optional[str] = None, stats: bool = False,
                raw_start: Optional[str] = None,
                raw_stop: Optional[str] = None,
                lang: Optional[str] = None,
                list_langs: bool = False) -> Optional[str]:
    """Executa extração. Retorna path do JSON gerado ou None em caso de erro."""
    from gba_extractor import extract_from_rom, extract_raw
    from gba_utils import load_table, format_size

    if not _check_file(rom, 'ROM'):
        return None

    decode_table, encode_table = load_table(table)

    terminators = set()
    for t in terminator.split(','):
        try:
            terminators.add(int(t.strip(), 16))
        except ValueError:
            pass
    if not terminators:
        terminators = {0x00}

    out_path = out or rom.replace('.gba', '_strings.json')

    print(f"\n  Carregando ROM...")
    with open(rom, 'rb') as f:
        rom_data = f.read()
    print(f"  {format_size(len(rom_data))} ({len(rom_data):,} bytes)\n")

    if table and decode_table:
        import json as _json
        enc_path = out_path.replace('.json', '_encode_table.json')
        with open(enc_path, 'w', encoding='utf-8') as f:
            _json.dump({k: v for k, v in encode_table.items()},
                       f, ensure_ascii=False, indent=2)
        print(f"  Encode table salva: {os.path.basename(enc_path)}")

    # Modo RAW ou ponteiros?
    if raw_start is not None:
        rs = int(raw_start.replace('0x',''), 16)
        re_stop = int(raw_stop.replace('0x',''), 16) if raw_stop else 0xFFFFFFFF
        print(f"  Modo RAW: 0x{rs:08X} → 0x{re_stop:08X}")
        resultados, stats_data = extract_raw(
            rom_data, rs, re_stop, terminators, decode_table, min_len)
        mode_label = 'RAW'
    else:
        resultados, stats_data = extract_from_rom(
            rom_data, decode_table, terminators, min_len)
        mode_label = 'ponteiros'

    # Filtro de idioma (opcional)
    if lang or list_langs:
        try:
            from gba_lang_filter import filter_by_language, _init_detector
            engine_name = _init_detector()
            print(f"\n  Detector de idioma : {engine_name}")

            if list_langs:
                _, counts = filter_by_language(resultados, {'__none__'})
                total_det = sum(counts.values())
                print(f"\n  {'Idioma':<12} {'Strings':>8}  {'%':>6}")
                print(f"  {'-'*32}")
                for lg, cnt in sorted(counts.items(), key=lambda x: -x[1]):
                    pct = cnt / total_det * 100 if total_det else 0
                    print(f"  {lg:<12} {cnt:>8,}  {pct:>5.1f}%")

            if lang:
                target_langs = {lg.strip() for lg in lang.split(',')}
                print(f"  Filtrando por: {', '.join(sorted(target_langs))}")
                resultados, _ = filter_by_language(resultados, target_langs)
                lang_tag = '_'.join(sorted(target_langs))
                out_path = out_path.replace('.json', f'_{lang_tag}.json')
                print(f"  Strings mantidas: {len(resultados):,}")

        except ImportError:
            print("\n  ⚠ gba_lang_filter.py não encontrado — filtro ignorado.")
        except Exception as e:
            print(f"\n  ⚠ Erro no filtro de idioma: {e}")

    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(resultados, f, ensure_ascii=False, indent=2)

    file_size = format_size(os.path.getsize(out_path))
    print(f"\n  ─────────────────────────────────")
    print(f"  Modo              : {mode_label}")
    print(f"  Strings extraídas : {stats_data['extraidas']:,}")
    print(f"  Rejeitadas        : {sum(stats_data['rejeitadas'].values()):,}")
    if stats:
        for motivo, count in sorted(stats_data['rejeitadas'].items(), key=lambda x: -x[1]):
            print(f"    {motivo:<25}: {count:,}")
    print(f"  ✓ Salvo: {out_path} ({file_size})")

    return out_path


def cmd_translate(json_path: str, dest: str = 'pt', src: str = 'auto',
                  engine: str = 'google', game: str = '',
                  translate_all: bool = False, delay: float = 0.8,
                  dry_run: bool = False, out: Optional[str] = None,
                  autosave_every: int = 50, resume: bool = False) -> Optional[str]:
    """Executa tradução. Retorna path do JSON traduzido ou None."""
    from gba_translator import translate_json, _checkpoint_path, load_checkpoint
    from gba_utils import checkpoint_path_for
    try:
        import anthropic as _ant
        CLAUDE_OK = True
    except ImportError:
        CLAUDE_OK = False

    if not _check_file(json_path, 'JSON'):
        return None

    ckpt_path = checkpoint_path_for(json_path)
    resume_from = 0
    data = None

    if resume:
        ckpt = load_checkpoint(ckpt_path)
        if ckpt:
            data = ckpt['data']
            resume_from = ckpt['last_index']
            print(f"  ▶ Checkpoint encontrado: {resume_from} strings já processadas.")
        else:
            print("  ⚠ Nenhum checkpoint encontrado — iniciando do zero.")

    if data is None:
        with open(json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)

    claude_client = None
    if engine == 'claude':
        if not CLAUDE_OK:
            print("  ❌ anthropic não instalado: pip install anthropic")
            return None
        api_key = os.environ.get('ANTHROPIC_API_KEY')
        if not api_key:
            print("  ❌ ANTHROPIC_API_KEY não definida.")
            return None
        import anthropic
        claude_client = anthropic.Anthropic(api_key=api_key)

    stats = translate_json(
        data=data, src=src, dest=dest, engine=engine,
        only_missing=not translate_all, delay=delay,
        dry_run=dry_run, game_name=game, claude_client=claude_client,
        autosave_every=autosave_every,
        checkpoint_path=ckpt_path if autosave_every and not dry_run else None,
        resume_from=resume_from,
    )

    if dry_run or stats['done'] == 0:
        return None

    out_path = out or json_path.replace('.json', '_translated.json')
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"\n  ✓ Salvo: {out_path}")

    # Remove checkpoint após conclusão bem-sucedida
    if os.path.exists(ckpt_path):
        os.remove(ckpt_path)
        print(f"  🗑 Checkpoint removido.")

    return out_path


def cmd_insert(json_path: str, rom_path: str,
               table: Optional[str] = None, terminator: str = '00',
               out_rom: Optional[str] = None,
               out_json: Optional[str] = None) -> bool:
    """Executa inserção."""
    from gba_inserter import GBAInserter
    from gba_utils import load_table, load_encode_table_json

    if not _check_file(json_path, 'JSON') or not _check_file(rom_path, 'ROM'):
        return False
    if _refuse_table_json(json_path):
        return False

    try:
        term = int(terminator.strip(), 16)
    except ValueError:
        term = 0x00

    encode_table = {}
    if table:
        if table.endswith('.json'):
            encode_table = load_encode_table_json(table)
        else:
            _, encode_table = load_table(table)
    else:
        auto = json_path.replace('.json', '_encode_table.json')
        if os.path.exists(auto):
            encode_table = load_encode_table_json(auto)
            print(f"  Auto-detectada encode table: {os.path.basename(auto)}")

    inserter = GBAInserter(rom_path, json_path, encode_table, term)
    return inserter.run(out_rom, out_json)



def cmd_block_insert(json_path: str, rom_path: str,
                     table_start: str = '0x4E8B44',
                     table_stride: int = 20,
                     slot_index: int = 0,
                     terminator: str = '00',
                     table: Optional[str] = None,
                     out_rom: Optional[str] = None,
                     out_json: Optional[str] = None) -> bool:
    """Inserção com repointing de blocos via tabela de ponteiros."""
    from gba_block_repointer import BlockRepointer
    from gba_utils import load_table, load_encode_table_json

    if not _check_file(json_path, 'JSON') or not _check_file(rom_path, 'ROM'):
        return False
    if _refuse_table_json(json_path):
        return False

    try:
        ts = int(table_start.replace('0x',''), 16)
    except ValueError:
        ts = 0x4E8B44
    try:
        term = int(terminator.strip(), 16)
    except ValueError:
        term = 0x00

    encode_table = {}
    if table:
        if table.endswith('.json'):
            encode_table = load_encode_table_json(table)
        else:
            _, encode_table = load_table(table)
    else:
        auto = json_path.replace('.json', '_encode_table.json')
        if os.path.exists(auto):
            encode_table = load_encode_table_json(auto)
            print(f"  Auto-detectada encode table: {os.path.basename(auto)}")

    repointer = BlockRepointer(
        rom_path    = rom_path,
        json_path   = json_path,
        table_start = ts,
        stride      = table_stride,
        slot_index  = slot_index,
        terminator  = term,
        encode_table= encode_table,
    )
    return repointer.run(out_rom, out_json)

def _split_slots(slot: Optional[str]):
    if not slot:
        return None
    return [x.strip() for x in slot.split(',') if x.strip()]


def cmd_extract_table(rom_path: str, profile_path: str, tbl: Optional[str] = None,
                      slot: Optional[str] = None, out: Optional[str] = None,
                      verify: bool = False, report: Optional[str] = None) -> bool:
    """Extração guiada por tabela de ponteiros (perfil JSON). Somente leitura da ROM."""
    import gba_table_text as tt

    if not _check_file(rom_path, 'ROM') or not _check_file(profile_path, 'Perfil'):
        return False
    try:
        profile = tt.load_profile(profile_path)
        codec = tt.build_codec(profile, tbl)
        rom = tt.read_rom(rom_path)
        slots = _split_slots(slot)
        profile.resolve_slots(slots)                       # valida os nomes cedo
    except tt.TableTextError as e:
        print(f"\n  ❌ {e}")
        return False

    ok = True
    if verify:
        _header("VERIFICAÇÃO DA TABELA (somente leitura)")
        result = tt.verify_table(rom, profile, codec, slots, rom_name=rom_path)
        print('\n'.join(result.lines))
        ok = result.ok
        if report:
            with open(report, 'w', encoding='utf-8') as f:
                f.write('\n'.join(result.lines) + '\n')
            print(f"\n  Relatório salvo em: {report}")

    if out or not verify:
        out = out or (os.path.splitext(rom_path)[0] + '_table.json')
        entries, problems = tt.extract_entries(rom, profile, codec, slots=slots)
        tt.save_entries(entries, out)
        print(f"\n  ✅ {len(entries)} entradas salvas em: {out}")
        if problems:
            print(f"  ⚠ {len(problems)} problema(s) na extração (use --verify para detalhes)")
            ok = False
    return ok


def cmd_insert_table(json_path: str, rom_path: str, profile_path: str,
                     tbl: Optional[str] = None, out_rom: Optional[str] = None,
                     out_json: Optional[str] = None, skip_errors: bool = False,
                     alloc_start: Optional[str] = None, dry_run: bool = False) -> bool:
    """Inserção por relocação conservadora (nunca reutiliza o espaço antigo)."""
    import gba_table_text as tt

    if (not _check_file(json_path, 'JSON') or not _check_file(rom_path, 'ROM')
            or not _check_file(profile_path, 'Perfil')):
        return False
    base = os.path.splitext(rom_path)[0]
    out_rom = out_rom or (base + '_table_translated.gba')
    if os.path.abspath(out_rom) == os.path.abspath(rom_path):
        print("\n  ❌ A ROM de saída não pode ser a mesma ROM de entrada.")
        return False
    try:
        profile = tt.load_profile(profile_path)
        codec = tt.build_codec(profile, tbl)
        rom = tt.read_rom(rom_path)
        entries = tt.load_entries(json_path)
        start = int(alloc_start, 0) if alloc_start else None
    except (tt.TableTextError, ValueError) as e:
        print(f"\n  ❌ {e}")
        return False

    _header("INSERÇÃO POR TABELA (relocação conservadora)")
    res = tt.insert_entries(rom, profile, codec, entries,
                            alloc_start=start, skip_errors=skip_errors)
    st = res.stats
    print(f"  entradas: {st.get('entries', 0)}   traduzidas (gravadas): {st.get('relocated', 0)}   "
          f"iguais ao original: {st.get('unchanged', 0)}   sem tradução: {st.get('untranslated', 0)}   "
          f"com erro: {st.get('error', 0)}")
    for w in res.warnings[:20]:
        print(f"  ⚠ {w}")
    for m in res.errors[:30]:
        print(f"  ❌ {m}")
    if len(res.errors) > 30:
        print(f"  ... (+{len(res.errors) - 30} erros)")

    if not res.ok:
        err_json = os.path.splitext(json_path)[0] + '_table_errors.json'
        tt.save_entries(entries, err_json)
        print(f"\n  ❌ Nada foi gravado na ROM. Status por entrada em: {err_json}")
        return False
    if dry_run:
        print(f"\n  (dry-run) validação OK; nenhum arquivo gravado. "
              f"Espaço novo: {st.get('appended_bytes', 0)} bytes")
        return True

    out_json = out_json or (os.path.splitext(json_path)[0] + '_table_inserted.json')
    with open(out_rom, 'wb') as f:
        f.write(bytes(res.rom))
    tt.save_entries(entries, out_json)
    print(f"\n  ✅ ROM salva em: {out_rom}  ({st.get('new_size', len(res.rom)):,} bytes)")
    if st.get('relocated'):
        print(f"     espaço novo a partir de 0x{res.alloc_start:06X}  ({st['appended_bytes']} bytes, "
              f"alinhado a 4)")
    else:
        print("     nenhuma entrada precisou ser gravada: ROM idêntica à original.")
    print(f"  ✅ JSON de status salvo em: {out_json}")
    return True


def cmd_detect(rom: str, top: int = 5, min_kb: float = 8,
               out_txt: Optional[str] = None,
               out_json: Optional[str] = None):
    """Detecta regiões de diálogo automaticamente."""
    from gba_detector import detect
    if not _check_file(rom, 'ROM'):
        return
    detect(rom_path=rom, top_n=top, min_kb=min_kb,
           out_txt=out_txt, out_json=out_json)


def cmd_expand(rom_path: str, target_mb: Optional[int] = None,
               out: Optional[str] = None) -> bool:
    from gba_utils import expand_rom
    return expand_rom(rom_path, out, target_mb)


# =============================================================================
# MENU INTERATIVO
# =============================================================================

def menu_extract():
    _header("EXTRAIR TEXTO DA ROM")
    rom   = _ask("Arquivo ROM (.gba)")
    if not rom:
        return
    table = _ask("Tabela .tbl (Enter para ASCII)")
    term  = _ask("Byte terminador em hex", "00")
    mlen  = _ask("Tamanho mínimo de string", "4")

    raw = _ask_yn("Usar modo RAW (para jogos com scripts de diálogo)?", False)
    raw_start = raw_stop = None
    if raw:
        print("\n  Modo RAW: informe o range de offset do bloco de diálogos.")
        print("  (Para Mario & Luigi SS, use 0x3DA950 e 0x530000)")
        raw_start = _ask("Offset de início (hex)")
        raw_stop  = _ask("Offset de fim (hex)")

    out = _ask("Arquivo de saída JSON (Enter para automático)")

    # Filtro de idioma
    use_lang = _ask_yn("Filtrar por idioma após extração?", False)
    lang = list_langs = None
    if use_lang:
        print("\n  Dica: use 'en', 'pt', 'fr', 'de', 'es', 'ja', etc.")
        print("  Para ver idiomas disponíveis primeiro, deixe em branco e use --list-langs.")
        lang_input = _ask("Código(s) de idioma (ex: en  ou  en,fr — Enter para todos)")
        lang = lang_input.strip() or None
        if not lang:
            list_langs = _ask_yn("Apenas listar idiomas presentes (sem filtrar)?", True)

    cmd_extract(
        rom=rom,
        table=table or None,
        terminator=term,
        min_len=int(mlen) if mlen.isdigit() else 4,
        out=out or None,
        stats=True,
        raw_start=raw_start or None,
        raw_stop=raw_stop or None,
        lang=lang,
        list_langs=bool(list_langs),
    )


def menu_translate():
    _header("TRADUZIR STRINGS")
    json_path = _ask("Arquivo JSON de strings")
    if not json_path:
        return

    dest      = _ask("Idioma de destino", "pt")
    engine    = _ask("Motor (google / claude)", "google")
    game      = _ask("Nome do jogo (opcional)")
    delay     = _ask("Delay entre requisições (s)", "0.8")
    all_      = _ask_yn("Retraduzir strings que já têm tradução?", False)
    autosave  = _ask("Autosave a cada N traduções (0 = desativar)", "50")
    resume    = _ask_yn("Retomar de checkpoint anterior (se existir)?", False)

    cmd_translate(
        json_path=json_path,
        dest=dest,
        engine=engine,
        game=game or '',
        translate_all=all_,
        delay=float(delay) if delay else 0.8,
        autosave_every=int(autosave) if autosave.isdigit() else 50,
        resume=resume,
    )


def menu_insert():
    _header("INSERIR TRADUÇÕES NA ROM")
    json_path = _ask("JSON com traduções")
    rom_path  = _ask("ROM GBA (preferencialmente expandida)")
    if not json_path or not rom_path:
        return

    term  = _ask("Byte terminador", "00")
    table = _ask("Tabela de encoding (Enter para auto-detectar)")

    expand = _ask_yn("Expandir a ROM antes de inserir?", True)
    if expand:
        from gba_utils import expand_rom
        expanded = rom_path.replace('.gba', '_expanded.gba')
        if expand_rom(rom_path, expanded):
            rom_path = expanded
        else:
            print("  Usando ROM original.")

    cmd_insert(
        json_path=json_path,
        rom_path=rom_path,
        table=table or None,
        terminator=term,
    )


def menu_pipeline():
    _header("PIPELINE COMPLETO  (extract → translate → insert)")
    print("  Este modo executa todas as etapas em sequência.\n")

    rom    = _ask("Arquivo ROM (.gba)")
    if not rom:
        return
    table  = _ask("Tabela .tbl (Enter para ASCII)")
    term   = _ask("Byte terminador", "00")
    dest   = _ask("Idioma de destino", "pt")
    engine = _ask("Motor de tradução (google / claude)", "google")
    game   = _ask("Nome do jogo (opcional)")

    _header("ETAPA 1/3 — EXTRAÇÃO")
    json_path = cmd_extract(rom=rom, table=table or None,
                            terminator=term, out=None, stats=False)
    if not json_path:
        print("  ❌ Extração falhou. Abortando pipeline.")
        return

    _header("ETAPA 2/3 — TRADUÇÃO")
    translated_path = cmd_translate(
        json_path=json_path, dest=dest, engine=engine, game=game or '')
    if not translated_path:
        print("  ❌ Tradução falhou. Abortando pipeline.")
        return

    _header("ETAPA 3/3 — INSERÇÃO")
    # Expande a ROM antes de inserir
    from gba_utils import expand_rom
    expanded = rom.replace('.gba', '_expanded.gba')
    print("  Expandindo ROM para acomodar texto novo...")
    if not expand_rom(rom, expanded):
        expanded = rom

    ok = cmd_insert(json_path=translated_path, rom_path=expanded,
                    table=table or None, terminator=term)

    if ok:
        _header("✓ PIPELINE CONCLUÍDO")
        print("  A ROM traduzida está pronta para uso no emulador.\n")
    else:
        print("  ❌ Inserção falhou.\n")


def menu_detect():
    _header("DETECTAR REGIÕES DE DIÁLOGO")
    print("  Analisa a ROM automaticamente e sugere os ranges de offset")
    print("  e o terminador mais provável para usar no comando extract.\n")
    rom    = _ask("Arquivo ROM (.gba)")
    if not rom:
        return
    top    = _ask("Quantas regiões exibir", "5")
    min_kb = _ask("Tamanho mínimo de cluster em KB", "8")
    out    = _ask("Salvar relatório em arquivo .txt (Enter para não salvar)")
    cmd_detect(rom,
               top=int(top) if top.isdigit() else 5,
               min_kb=float(min_kb) if min_kb else 8,
               out_txt=out or None)



def menu_block_insert():
    _header("INSERIR COM REPOINTING DE BLOCOS")
    print("  Use este modo quando o jogo tem uma tabela de ponteiros")
    print("  para blocos de diálogo (ex: Mario & Luigi SS)\n")
    json_path = _ask("JSON com traduções")
    rom_path  = _ask("ROM GBA (expandida)")
    if not json_path or not rom_path:
        return
    table_start  = _ask("Offset da tabela de ponteiros (hex)", "0x4E8B44")
    table_stride = _ask("Stride da tabela (bytes)", "20")
    slot_index   = _ask("Índice do slot do idioma alvo", "0")
    term         = _ask("Byte terminador", "00")
    table        = _ask("Tabela de encoding (Enter para auto-detectar)")

    expand = _ask_yn("Expandir a ROM antes de inserir?", True)
    if expand:
        from gba_utils import expand_rom
        expanded = rom_path.replace('.gba', '_expanded.gba')
        if expand_rom(rom_path, expanded):
            rom_path = expanded

    cmd_block_insert(
        json_path    = json_path,
        rom_path     = rom_path,
        table_start  = table_start,
        table_stride = int(table_stride) if table_stride.isdigit() else 20,
        slot_index   = int(slot_index) if slot_index.isdigit() else 0,
        terminator   = term,
        table        = table or None,
    )


def menu_expand():
    _header("EXPANDIR ROM")
    rom = _ask("Arquivo ROM (.gba)")
    if not rom:
        return
    mb  = _ask("Tamanho alvo em MB (Enter para próximo MB)")
    out = _ask("Arquivo de saída (Enter para automático)")
    cmd_expand(rom, int(mb) if mb.isdigit() else None, out or None)


def interactive_menu():
    while True:
        _header("GBA ROM TRANSLATOR")
        print("  1. Extrair texto da ROM")
        print("  2. Traduzir strings")
        print("  3. Inserir traduções na ROM")
        print("  4. Pipeline completo (extract → translate → insert)")
        print("  5. Detectar regiões de diálogo automaticamente")
        print("  7. Inserir com repointing de blocos (tabela)")
        print("  6. Expandir ROM")
        print("  0. Sair\n")

        choice = input("  Opção: ").strip()
        if   choice == '1': menu_extract()
        elif choice == '2': menu_translate()
        elif choice == '3': menu_insert()
        elif choice == '4': menu_pipeline()
        elif choice == '5': menu_detect()
        elif choice == '6': menu_expand()
        elif choice == '7': menu_block_insert()
        elif choice == '0':
            print("\n  Até logo!\n")
            break
        else:
            print("\n  Opção inválida.\n")


# =============================================================================
# CLI DIRETO
# =============================================================================

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog='gba_rom.py',
        description='GBA ROM Translator — extração, tradução e inserção',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__
    )
    sub = p.add_subparsers(dest='command')

    # extract
    ex = sub.add_parser('extract', help='Extrai strings da ROM')
    ex.add_argument('rom')
    ex.add_argument('--table',       default=None)
    ex.add_argument('--terminator',  default='00')
    ex.add_argument('--min-len',     type=int, default=4)
    ex.add_argument('--out',         default=None)
    ex.add_argument('--stats',       action='store_true')
    ex.add_argument('--raw-start',   default=None,
                    help='Ativa modo RAW, início do bloco em hex')
    ex.add_argument('--raw-stop',    default=None,
                    help='Fim do bloco RAW em hex')
    ex.add_argument('--lang',        default=None,
                    help='Filtra o JSON por idioma(s). Ex: en  ou  en,fr')
    ex.add_argument('--list-langs',  action='store_true',
                    help='Lista idiomas detectados no JSON sem filtrar')

    # translate
    tr = sub.add_parser('translate', help='Traduz strings do JSON')
    tr.add_argument('json')
    tr.add_argument('--dest',       default='pt')
    tr.add_argument('--src',        default='auto')
    tr.add_argument('--engine',     default='google', choices=['google', 'claude'])
    tr.add_argument('--game',       default='')
    tr.add_argument('--all',        action='store_true')
    tr.add_argument('--delay',      type=float, default=0.8)
    tr.add_argument('--dry-run',    action='store_true')
    tr.add_argument('--out',        default=None)
    tr.add_argument('--autosave',   type=int, default=50, metavar='N',
                    help='Salva checkpoint a cada N traduções (padrão: 50)')
    tr.add_argument('--no-autosave', action='store_true',
                    help='Desativa o autosave automático')
    tr.add_argument('--resume',     action='store_true',
                    help='Retoma de checkpoint existente')

    # block-insert
    bi = sub.add_parser('block-insert', help='Inserção com repointing de blocos')
    bi.add_argument('json')
    bi.add_argument('rom')
    bi.add_argument('--table-start',  default='0x4E8B44')
    bi.add_argument('--table-stride', type=int, default=20)
    bi.add_argument('--slot-index',   type=int, default=0)
    bi.add_argument('--terminator',   default='00')
    bi.add_argument('--table',        default=None)
    bi.add_argument('--out-rom',      default=None)
    bi.add_argument('--out-json',     default=None)

    # insert
    ins = sub.add_parser('insert', help='Insere traduções na ROM')
    ins.add_argument('json')
    ins.add_argument('rom')
    ins.add_argument('--table',      default=None)
    ins.add_argument('--terminator', default='00')
    ins.add_argument('--out-rom',    default=None)
    ins.add_argument('--out-json',   default=None)

    # detect
    det = sub.add_parser('detect', help='Detecta regiões de diálogo automaticamente')
    det.add_argument('rom')
    det.add_argument('--top',    type=int,   default=5)
    det.add_argument('--min-kb', type=float, default=8)
    det.add_argument('--out',    default=None, help='Relatório .txt')
    det.add_argument('--json',   default=None, help='Resultado .json')

    # expand
    exp = sub.add_parser('expand', help='Expande a ROM')
    exp.add_argument('rom')
    exp.add_argument('--mb',  type=int, default=None)
    exp.add_argument('--out', default=None)

    # pipeline
    pip = sub.add_parser('pipeline', help='Extract → translate → insert')
    pip.add_argument('rom')
    pip.add_argument('--table',       default=None)
    pip.add_argument('--terminator',  default='00')
    pip.add_argument('--dest',        default='pt')
    pip.add_argument('--engine',      default='google', choices=['google', 'claude'])
    pip.add_argument('--game',        default='')
    pip.add_argument('--lang',        default=None,
                     help='Filtra extração por idioma(s). Ex: en')
    pip.add_argument('--autosave',    type=int, default=50, metavar='N',
                     help='Autosave na tradução a cada N strings')

    # lang-filter (standalone)
    lf = sub.add_parser('lang-filter',
                        help='Filtra um JSON existente por idioma(s)')
    lf.add_argument('json')
    lf.add_argument('--lang',        required=True,
                    help='Idioma(s) desejado(s). Ex: en  ou  en,fr')
    lf.add_argument('--list-langs',  action='store_true',
                    help='Lista idiomas presentes sem filtrar')
    lf.add_argument('--out',         default=None)
    lf.add_argument('--detector',    default=None,
                    choices=['langdetect', 'lingua', 'heuristic'])

    # extract-table / insert-table (caminho guiado por tabela de ponteiros)
    et = sub.add_parser('extract-table',
                        help='Extrai mensagens por tabela de ponteiros (perfil JSON)')
    et.add_argument('rom')
    et.add_argument('--profile', required=True, help='perfil do jogo (profiles/*.json)')
    et.add_argument('--tbl',     default=None, help='.tbl de caracteres (opcional)')
    et.add_argument('--slot',    default=None,
                    help='slot(s): nome, lista separada por vírgula ou "all" (padrão: slot alvo do perfil)')
    et.add_argument('--out',     default=None, help='JSON de saída')
    et.add_argument('--verify',  action='store_true',
                    help='verifica a tabela inteira (somente leitura); sem --out não grava JSON')
    et.add_argument('--report',  default=None, help='salva o relatório do --verify neste arquivo')

    it = sub.add_parser('insert-table',
                        help='Insere traduções por relocação conservadora (formato extract-table)')
    it.add_argument('json')
    it.add_argument('rom')
    it.add_argument('--profile', required=True, help='perfil do jogo (profiles/*.json)')
    it.add_argument('--tbl',     default=None)
    it.add_argument('--out-rom', default=None)
    it.add_argument('--out-json', default=None)
    it.add_argument('--skip-errors', action='store_true',
                    help='ignora entradas com erro e aplica as válidas (padrão: aborta tudo)')
    it.add_argument('--alloc-start', default=None,
                    help='offset do espaço novo (padrão: início da cauda 0xFF da ROM)')
    it.add_argument('--dry-run', action='store_true', help='valida sem gravar arquivos')

    return p


def main():
    if len(sys.argv) < 2:
        interactive_menu()
        return

    parser = build_parser()
    args = parser.parse_args()

    if args.command == 'extract':
        cmd_extract(args.rom, args.table, args.terminator,
                    args.min_len, args.out, args.stats,
                    raw_start=args.raw_start, raw_stop=args.raw_stop,
                    lang=args.lang, list_langs=args.list_langs)

    elif args.command == 'translate':
        autosave = 0 if args.no_autosave else args.autosave
        cmd_translate(args.json, args.dest, args.src, args.engine,
                      args.game, args.all, args.delay, args.dry_run, args.out,
                      autosave_every=autosave, resume=args.resume)

    elif args.command == 'insert':
        ok = cmd_insert(args.json, args.rom, args.table,
                        args.terminator, args.out_rom, args.out_json)
        sys.exit(0 if ok else 1)

    elif args.command == 'block-insert':
        ok = cmd_block_insert(
            json_path    = args.json,
            rom_path     = args.rom,
            table_start  = args.table_start,
            table_stride = args.table_stride,
            slot_index   = args.slot_index,
            terminator   = args.terminator,
            table        = args.table,
            out_rom      = args.out_rom,
            out_json     = args.out_json,
        )
        sys.exit(0 if ok else 1)

    elif args.command == 'extract-table':
        ok = cmd_extract_table(args.rom, args.profile, args.tbl, args.slot,
                               args.out, args.verify, args.report)
        sys.exit(0 if ok else 1)

    elif args.command == 'insert-table':
        ok = cmd_insert_table(args.json, args.rom, args.profile, args.tbl,
                              args.out_rom, args.out_json, args.skip_errors,
                              args.alloc_start, args.dry_run)
        sys.exit(0 if ok else 1)

    elif args.command == 'detect':
        cmd_detect(args.rom, args.top, args.min_kb, args.out, args.json)

    elif args.command == 'expand':
        ok = cmd_expand(args.rom, args.mb, args.out)
        sys.exit(0 if ok else 1)

    elif args.command == 'lang-filter':
        try:
            from gba_lang_filter import _main as lf_main
            # Remonta sys.argv para o subcomando
            sys.argv = ['gba_lang_filter.py', args.json,
                        *([ '--lang', args.lang] if args.lang and not args.list_langs else []),
                        *(['--list-langs'] if args.list_langs else []),
                        *(['--out', args.out] if args.out else []),
                        *(['--detector', args.detector] if args.detector else []),
                        *(['--lang', args.lang or ''] if args.list_langs and args.lang else []),
                       ]
            # Garante --lang se list_langs sem lang
            if args.list_langs and not args.lang:
                sys.argv = ['gba_lang_filter.py', args.json, '--list-langs']
            lf_main()
        except ImportError:
            print("❌ gba_lang_filter.py não encontrado.")
            sys.exit(1)

    elif args.command == 'pipeline':
        _header("PIPELINE COMPLETO")

        _header("1/3 — EXTRAÇÃO")
        json_path = cmd_extract(args.rom, args.table, args.terminator,
                                lang=args.lang)
        if not json_path:
            sys.exit(1)

        _header("2/3 — TRADUÇÃO")
        translated = cmd_translate(json_path, args.dest, 'auto',
                                   args.engine, args.game,
                                   autosave_every=args.autosave)
        if not translated:
            sys.exit(1)

        _header("3/3 — EXPANSÃO + INSERÇÃO")
        expanded = args.rom.replace('.gba', '_expanded.gba')
        from gba_utils import expand_rom
        expand_rom(args.rom, expanded)

        ok = cmd_insert(translated, expanded,
                        table=args.table, terminator=args.terminator)
        sys.exit(0 if ok else 1)

    else:
        parser.print_help()


if __name__ == '__main__':
    main()