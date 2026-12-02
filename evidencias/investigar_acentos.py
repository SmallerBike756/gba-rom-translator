#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
investigar_acentos.py — descobre o mapeamento dos bytes acentuados por "cribs".

SOMENTE LEITURA: não modifica a ROM nem nenhum gba_*.py (só IMPORTA
gba_table_text para ler o perfil/tabela; rode na pasta do projeto).

NÃO assume Latin-1. Método: extrai as palavras de cada mensagem (letras ASCII e
bytes >= 0x80 desconhecidos) e compara com uma lista de palavras acentuadas
frequentes de cada idioma (francês, espanhol, alemão, italiano). Uma palavra como
c a f <byte> casa com "café" e dá um VOTO "byte -> é". Os votos de milhares de
palavras dizem qual caractere cada byte representa, com margem de confiança.

Também mostra, para cada byte, as palavras e janelas de contexto mais frequentes
(evidência crua, para leitura humana) e verifica pontuação de abertura (¡ ¿) por
pareamento com ! e ?.

Uso:
    python investigar_acentos.py ROM.gba --profile profiles/mario_luigi_ss.json
    python investigar_acentos.py ROM.gba --profile profiles/mario_luigi_ss.json \\
        --tbl SUA.tbl --propor-tbl acentos_propostos.tbl --saida acentos.txt

--propor-tbl grava SOMENTE linhas "XX=c" com evidência forte, como PROPOSTA para
você revisar e mesclar à mão. Nada é gravado em outro lugar.

Convenções
  * "FF" e o byte seguinte são tratados como separador (não entram em palavras).
  * Voto "meio": byte no meio/fim da palavra -> caractere minúsculo.
    Voto "inicial": byte na 1ª posição (pode ser minúscula ou MAIÚSCULA).
    Voto "MAIÚSC.": palavra toda em maiúsculas -> caractere maiúsculo.
  * Palavras com pontuação alta colada (¡Hola, «oui») também são tentadas sem
    o byte inicial/final.
"""

import argparse
import os
import sys
import zlib
from collections import Counter, defaultdict

import gba_table_text as tt

FF = 0xFF
MIN_VOTES = 5.0            # votos mínimos para propor um mapeamento
MARGIN = 3.0               # melhor candidato / segundo melhor
TOP_DEFAULT = 8

CRIBS = {
    'french': """été être à où déjà très après même français bientôt ça là voilà père mère frère pièce
        première dernière derrière lumière rivière matière chère fière élève écoute écouter école épée église
        énergie équipe étrange étoile forêt fenêtre tête fête prêt bête pêche arrêt connaître paraître île
        garçon leçon reçu façon déçu coûte goût sûr dû mûr côté hôtel pôle rôle drôle contrôle plutôt tôt
        aussitôt château gâteau âge âme pâte bâton théâtre échapper créer idée pensée journée soirée entrée
        montée arrivée donné trouvé fermé aimé allé préparer protéger écrire décider détester désolé désolée
        mystère système problème poème thème scène fidèle modèle règle qualité liberté vérité sécurité
        vitesse résultat réponse répondre réussir réveiller séparer sérieux spécial espèce célèbre célébrer
        déjà où là ça oublié oubliée occupé occupée fatigué fatiguée""",
    'spanish': """está están qué quién cómo dónde cuándo cuánto más sí también aquí allí ahí así adiós día días
        tú él aún todavía energía magia policía compañía mañana año años niño niña señor señora señorita
        pequeño montaña sueño enseñar extraño corazón canción misión acción atención situación información
        decisión región opción razón lección habitación después además país ratón camión detrás jamás quizás
        rápido fácil difícil mágico héroe último música público número teléfono máquina pánico cámara sólo
        vendrá irá podrá será verá hará dará estará tendrá sabías tenías querías podías estás cuéntame
        ayúdame espérame perdón ánimo única único jóvenes él papá mamá sofá café menú rubí aquí
        miércoles sábado dólar árbol ángel nación lección población""",
    'german': """für über müssen können schön größer groß straße zurück während nächste später früher
        gewöhnlich möchte möchten würde würden hätte wäre wären könnte könnten müsste fällt wählen öffnen
        hören höre zählen tür frühling übung natürlich glücklich schlüssel geschäft mädchen männer länder
        bär ändern käse käfig kämpfer nützlich wünsche wünschen grüße grüßen heiß weiß heißen beißen fuß
        spaß dafür hübsch kühl prüfung prüfen rücken brücke glück stück rätsel märchen löwe böse töne
        schwören größe große größten schließen schließlich außer draußen gefährlich gefährlich verrückt
        zerstören bewegen mächtig kräftig älter jünger tödlich öfter für""",
    'italian': """è più perché città così già può là né però perciò cioè benché affinché finché poiché sarà
        andrà farà dirà verrà potrà avrà sarò andrò farò dovrò potrò ciò università libertà verità realtà
        possibilità felicità qualità metà età novità volontà difficoltà attività identità bontà quantità
        lì sì mercoledì lunedì martedì giovedì venerdì giù virtù gioventù tribù caffè tè ahimè lascerò
        passerò resterò vedrò dirò sentirò saprò avrò poté partì finì capì morì salì uscì costò comprò
        parlò portò trovò lasciò chiamò pensò perché anch'è così più""",
}
ALIASES = {'fr': 'french', 'francais': 'french', 'français': 'french', 'de': 'german', 'deutsch': 'german',
           'es': 'spanish', 'espanol': 'spanish', 'español': 'spanish', 'it': 'italian', 'italiano': 'italian'}

PT_LOWER = 'áàâãéêíóôõúçü'
PT_UPPER = 'ÁÀÂÃÉÊÍÓÔÕÚÇÜ'


def crib_key(slot_name):
    k = slot_name.lower()
    return k if k in CRIBS else ALIASES.get(k)


def build_index(words):
    idx = defaultdict(set)
    for w in words:
        w = w.lower().strip("'")
        if any(ord(ch) > 127 for ch in w):
            idx[''.join('?' if ord(ch) > 127 else ch for ch in w)].add(w)
    return {p: sorted(ws) for p, ws in idx.items()}


# ============================================================ extração de palavras

def words_of(data):
    """Palavras (listas de bytes: letras ASCII e bytes >= 0x80). FF + próximo byte = separador."""
    out, cur = [], []
    i, n = 0, len(data)
    while i < n:
        b = data[i]
        if b == FF:
            if cur:
                out.append(tuple(cur))
                cur = []
            i += 2
            continue
        if 0x41 <= b <= 0x5A or 0x61 <= b <= 0x7A or b >= 0x80:
            cur.append(b)
        elif cur:
            out.append(tuple(cur))
            cur = []
        i += 1
    if cur:
        out.append(tuple(cur))
    return out


def show_word(w):
    return ''.join(chr(b) if b < 0x80 else '{%02X}' % b for b in w)


def is_upper_word(w):
    letters = [chr(b) for b in w if b < 0x80]
    return len(letters) >= 2 and all(ch.isupper() for ch in letters)


def window(data, i, before=3, after=3):
    def r(seq):
        return ''.join(chr(b) if 0x20 <= b < 0x7F else '{%02X}' % b for b in seq)
    return r(data[max(0, i - before):i]) + '«%02X»' % data[i] + r(data[i + 1:i + 1 + after])


# ============================================================ análise

def analyze(msgs, profile):
    ns = len(profile.slots)
    names = profile.slot_names
    word_counts = [Counter() for _ in range(ns)]
    occ = defaultdict(lambda: Counter())           # byte -> classe -> n   (first / mid / caps)
    occ_lang = defaultdict(lambda: [0] * ns)
    evidence = defaultdict(lambda: [Counter() for _ in range(ns)])
    windows = defaultdict(Counter)
    open_pair = defaultdict(Counter)               # byte -> '!' / '?' / 'nenhum' (pontuação de abertura)
    total_high = Counter()

    for (rec, si), data in msgs.items():
        for w in words_of(data):
            if any(b >= 0x80 for b in w):
                word_counts[si][w] += 1
        n = len(data)
        for i, b in enumerate(data):
            if b >= 0x80 and b != FF:
                total_high[b] += 1
                windows[b][window(data, i)] += 1
                prev = data[i - 1] if i > 0 else None
                nxt = data[i + 1] if i + 1 < n else None
                is_letter = lambda x: x is not None and (0x41 <= x <= 0x5A or 0x61 <= x <= 0x7A)
                if not is_letter(prev) and is_letter(nxt) and (prev is None or prev < 0x80):
                    tail = data[i + 1:i + 161]
                    cut = [k for k in (tail.find(b'!'), tail.find(b'?')) if k >= 0]
                    if not cut:
                        open_pair[b]['nenhum'] += 1
                    else:
                        k = min(cut)
                        open_pair[b]['!' if tail[k] == 0x21 else '?'] += 1

    mid, first, upper = (defaultdict(Counter) for _ in range(3))
    matched_words = [0] * ns
    total_words = [0] * ns
    for si in range(ns):
        key = crib_key(names[si])
        index = build_index(CRIBS[key].split()) if key else {}
        for w, cnt in word_counts[si].items():
            total_words[si] += cnt
            up = is_upper_word(w)
            for j, b in enumerate(w):
                if b >= 0x80:
                    occ[b]['caps' if up else ('first' if j == 0 else 'mid')] += cnt
                    occ_lang[b][si] += cnt
                    evidence[b][si][show_word(w)] += cnt
            if not index:
                continue
            variants = [(0, len(w))]
            if w[0] >= 0x80 and len(w) > 1:
                variants.append((1, len(w)))
            if w[-1] >= 0x80 and len(w) > 1:
                variants.append((0, len(w) - 1))
            if w[0] >= 0x80 and w[-1] >= 0x80 and len(w) > 2:
                variants.append((1, len(w) - 1))
            for a, z in variants:
                sub = w[a:z]
                if not any(b >= 0x80 for b in sub):
                    continue
                pat = ''.join(chr(b).lower() if b < 0x80 else '?' for b in sub)
                cribs = index.get(pat)
                if not cribs:
                    continue
                matched_words[si] += cnt
                wt = cnt / len(cribs)
                for crib in cribs:
                    for idx, b in enumerate(sub):
                        if b < 0x80:
                            continue
                        ch = crib[idx]
                        pos = a + idx
                        if up:
                            if ch != 'ß':
                                upper[b][ch.upper()] += wt
                        elif pos == 0:
                            first[b][ch] += wt
                        else:
                            mid[b][ch] += wt
                break
    return {'names': names, 'ns': ns, 'occ': occ, 'occ_lang': occ_lang, 'evidence': evidence,
            'windows': windows, 'open_pair': open_pair, 'total_high': total_high,
            'mid': mid, 'first': first, 'upper': upper,
            'matched': matched_words, 'words': total_words}


def best(counter):
    """(char, votos, segundo) do melhor candidato, ou None."""
    if not counter:
        return None
    mc = counter.most_common(2)
    return mc[0][0], mc[0][1], (mc[1][1] if len(mc) > 1 else 0.0)


AMBIGUOUS = 'AMBÍGUA'


def is_strong(p):
    return bool(p) and not p[1].startswith(AMBIGUOUS)


def propose(a, v):
    """
    Proposta para o byte v: (char, motivo, votos, segundo) ou None.
      * minúscula        : votos de meio/fim de palavra
      * MAIÚSCULA        : só se o byte aparece em palavras em CAIXA ALTA que casam com cribs
      * AMBÍGUA          : só aparece como letra inicial (poderia ser minúscula ou maiúscula)
    """
    m = best(a['mid'][v])
    if m and m[1] >= MIN_VOTES and m[1] >= MARGIN * m[2]:
        return m[0], 'minúscula (meio/fim de palavra)', m[1], m[2]
    if sum(a['mid'][v].values()) >= 1.0 or a['occ'][v]['mid'] > 0:
        return None                                  # há uso no meio de palavras, mas sem consenso
    u = best(a['upper'][v])
    if u and u[1] >= MIN_VOTES and u[1] >= MARGIN * u[2]:
        return u[0], 'MAIÚSCULA (aparece em palavras em caixa alta)', u[1], u[2]
    f = best(a['first'][v])
    if f and f[1] >= MIN_VOTES and f[1] >= MARGIN * f[2]:
        return f[0], f'{AMBIGUOUS}: só aparece como letra inicial (minúscula ou maiúscula)', f[1], f[2]
    return None


# ============================================================ relatório

def build_report(rom, profile, msgs, a, rom_name, codec_b, top):
    names, ns = a['names'], a['ns']
    L = []
    W = L.append

    def head(t):
        W('')
        W('=' * 100)
        W(t)
        W('=' * 100)

    head('1. CABEÇALHO')
    W(f'  ROM : {rom_name}   {len(rom):,} bytes   CRC32 {zlib.crc32(bytes(rom)) & 0xFFFFFFFF:08X}')
    W(f'  perfil: {profile.name}   mensagens: {len(msgs)}   .tbl: '
      + (f'{codec_b.name} ({len(codec_b.dec)} bytes mapeados)' if codec_b else 'não fornecida'))
    W(f'  {"idioma":<9} {"cribs":<8} {"palavras c/ byte alto":>22} {"casadas c/ crib":>16}')
    for si in range(ns):
        key = crib_key(names[si])
        W(f'  {names[si]:<9} {("sim" if key else "não"):<8} {a["words"][si]:>22,} {a["matched"][si]:>16,.0f}')
    W('  Idiomas sem lista de cribs (ex.: English) não geram votos, mas entram na evidência crua.')
    W('  Método: votos por palavra conhecida; NENHUMA tabela de caracteres é pressuposta.')

    used = sorted(a['total_high'])
    head('2. CANDIDATOS POR BYTE (bytes >= 0x80, exceto FF)')
    W('  votos: meio/fim de palavra | inicial | MAIÚSC.; "Lat1" é só referência (hipótese); proposta exige')
    W(f'  >= {MIN_VOTES:g} votos e margem >= {MARGIN:g}x sobre o 2º candidato.')
    W(f'  {"byte":>4} {"Lat1":>4} {"usos":>6} {"posição(i/m/C)":>15} {"melhor (meio)":<16} {"inicial":<14} '
      f'{"MAIÚSC.":<12} {".tbl":>5}  proposta')
    props = {}
    for v in used:
        o = a['occ'][v]
        bm, bf, bu = best(a['mid'][v]), best(a['first'][v]), best(a['upper'][v])
        fmt = lambda b: f'{b[0]} {b[1]:.0f}/{b[2]:.0f}' if b else '-'
        p = propose(a, v)
        props[v] = p
        tchar = codec_b.dec.get(v) if codec_b else None
        lat1 = chr(v) if 0xA1 <= v <= 0xFF else '·'
        W(f'  {("%02X" % v):>4} {lat1:>4} {a["total_high"][v]:>6} '
          f'{o["first"]:>5}/{o["mid"]:>4}/{o["caps"]:>3}   {fmt(bm):<16} {fmt(bf):<14} {fmt(bu):<12} '
          f'{(tchar if tchar else "-"):>5}  '
          + (f'{p[0]}  [{p[1]}]' if p else '?'))
    W('  (formato dos candidatos: caractere votos/votos_do_2º)')

    # concordância
    confident = {v: p for v, p in props.items() if is_strong(p)}
    ambiguous = {v: p for v, p in props.items() if p and not is_strong(p)}
    lat = sum(1 for v, p in confident.items() if ord(p[0]) == v)
    W(f'  bytes com proposta forte: {len(confident)} de {len(used)}   concordam com Latin-1: {lat}   '
      f'discordam: {len(confident) - lat}')
    if ambiguous:
        W('  bytes AMBÍGUOS (só aparecem como letra inicial; minúscula ou maiúscula?): '
          + ', '.join(f'{v:02X}~{p[0]!r}' for v, p in sorted(ambiguous.items())))
    for v, p in sorted(confident.items()):
        if ord(p[0]) != v:
            ref = f'Latin-1 diria {chr(v)!r}' if v >= 0xA0 else 'Latin-1 não tem caractere imprimível aí'
            W(f'     {v:02X} -> {p[0]!r} ({ref})')
    if codec_b:
        dis = [(v, codec_b.dec[v], p[0]) for v, p in sorted(confident.items())
               if v in codec_b.dec and codec_b.dec[v].lower() != p[0].lower()]
        W('  .tbl fornecida DISCORDA da evidência em: '
          + (', '.join(f'{v:02X}: .tbl={t!r}, evidência={c!r}' for v, t, c in dis) or 'nenhum byte'))
        gaps = [v for v in used if v not in codec_b.dec]
        W('  usados e NÃO mapeados na .tbl: ' + (' '.join(f'{v:02X}' for v in gaps) or 'nenhum'))

    head('3. EVIDÊNCIA CRUA POR BYTE (palavras e janelas mais frequentes)')
    for v in used:
        W('')
        p = props[v]
        W(f'  -- byte {v:02X}   usado {a["total_high"][v]}x   por idioma: '
          + ', '.join(f'{names[si][:3]} {a["occ_lang"][v][si]}' for si in range(ns) if a['occ_lang'][v][si]))
        for si in range(ns):
            ev = a['evidence'][v][si]
            if ev:
                W(f'     {names[si][:3]} palavras: ' + ', '.join(f'{w}×{n}' for w, n in ev.most_common(top)))
        W('     janelas: ' + ', '.join(f'{w}×{n}' for w, n in a['windows'][v].most_common(top)))
        op = a['open_pair'][v]
        if sum(op.values()) >= 3:
            tot = sum(op.values())
            W(f'     como abertura (antes de palavra): seguido de "!" em {100 * op["!"] / tot:.0f}%, '
              f'de "?" em {100 * op["?"] / tot:.0f}%, de nenhum em {100 * op["nenhum"] / tot:.0f}%  (n={tot})')
        if p:
            W(f'     => proposta: {p[0]!r}  [{p[1]}]  votos {p[2]:.0f} (2º: {p[3]:.0f})'
              + ('' if is_strong(p) else '   (NÃO entra na proposta de .tbl)'))
        else:
            W('     => sem proposta automática (sem votos suficientes): leia as palavras/janelas acima')

    head('4. COBERTURA DO PORTUGUÊS')
    W('  Para cada caractere: byte inferido pela evidência (se houver) e byte da .tbl (se fornecida).')
    inv = defaultdict(list)
    for v, p in confident.items():
        inv[p[0]].append(v)
    W(f'  {"car":>4} {"inferido":>9} {".tbl":>6}   situação')
    summary = {'com_byte': [], 'sem_evidencia': []}
    for group, chars in (('minúsculas', PT_LOWER), ('MAIÚSCULAS', PT_UPPER)):
        W(f'  -- {group}')
        for ch in chars:
            vs = inv.get(ch, [])
            tb = codec_b.enc.get(ch) if codec_b else None
            if vs:
                st = 'byte inferido pela evidência dos idiomas do jogo'
                summary['com_byte'].append(ch)
            elif tb is not None:
                st = 'só na .tbl (sem evidência nas mensagens)'
                summary['com_byte'].append(ch)
            else:
                st = 'SEM evidência: nenhum idioma do jogo (FR/ES/DE/IT) usa este caractere'
                summary['sem_evidencia'].append(ch)
            W(f'  {ch:>4} {(" ".join("%02X" % v for v in vs) or "-"):>9} '
              f'{("%02X" % tb) if tb is not None else "-":>6}   {st}')
    W('  Observação: "sem evidência" NÃO prova que o glifo não exista; só os gráficos da fonte dizem isso.')

    head('5. RESUMO')
    W(f'  bytes >= 0x80 usados: {len(used)}   com proposta forte: {len(confident)}   ambíguos: {len(ambiguous)}')
    W('  português — byte conhecido: ' + (''.join(summary['com_byte']) or '-'))
    W('  português — SEM evidência nos idiomas do jogo: ' + (''.join(summary['sem_evidencia']) or '-'))
    return L, props


def write_proposed_tbl(path, props, a):
    lines = ['# Proposta gerada por investigar_acentos.py — REVISE antes de usar.',
             '# Somente bytes >= 0x80 com evidência forte (votos e margem). Mescle ao seu .tbl à mão.']
    for v in sorted(props):
        p = props[v]
        if is_strong(p):
            lines.append(f'# {v:02X}: votos {p[2]:.0f} (2º {p[3]:.0f}); {p[1]}')
            lines.append(f'{v:02X}={p[0]}')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')


def load_messages(rom, profile):
    table = tt.Table(rom, profile)
    entries, problems = tt.extract_entries(rom, profile, tt.Codec.ascii(), table, slots=['all'])
    msgs = {}
    for e in entries:
        si = profile.slot_index(e['slot'])
        data = bytes.fromhex(e['original_hex'])
        for rec in e['records']:
            msgs[(rec, si)] = data
    return msgs


def main():
    ap = argparse.ArgumentParser(
        description='Descobre o mapeamento dos bytes acentuados por palavras conhecidas (somente leitura).',
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument('rom')
    ap.add_argument('--profile', required=True)
    ap.add_argument('--tbl', default=None, help='.tbl atual, para comparar com a evidência')
    ap.add_argument('--propor-tbl', default=None, help='grava linhas XX=c com evidência forte (proposta)')
    ap.add_argument('--saida', default='acentos.txt', help='relatório (padrão acentos.txt)')
    ap.add_argument('--top', type=int, default=TOP_DEFAULT, help='itens por lista de evidência (padrão 8)')
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
    try:
        profile = tt.load_profile(args.profile)
        rom = tt.read_rom(args.rom)
        codec_b = tt.Codec.from_tbl(args.tbl) if args.tbl else None
        msgs = load_messages(rom, profile)
    except tt.TableTextError as e:
        print(f'Erro: {e}')
        return 1
    if not msgs:
        print('Nenhuma mensagem extraída: confira o perfil e a ROM.')
        return 1
    a = analyze(msgs, profile)
    report, props = build_report(rom, profile, msgs, a, args.rom, codec_b, max(1, args.top))
    try:
        with open(args.saida, 'w', encoding='utf-8') as f:
            f.write('\n'.join(report) + '\n')
        if args.propor_tbl:
            write_proposed_tbl(args.propor_tbl, props, a)
    except OSError as e:
        print(f'Falha ao gravar: {e}')
        return 1
    i = next(k for k, l in enumerate(report) if l.startswith('2. CANDIDATOS')) - 1
    j = next(k for k, l in enumerate(report) if l.startswith('3. EVIDÊNCIA')) - 1
    print('\n'.join(report[i:j]))
    print('\n'.join(report[next(k for k, l in enumerate(report) if l.startswith('5. RESUMO')) - 1:]))
    print(f'\nRelatório completo: {args.saida}' + (f'   proposta de .tbl: {args.propor_tbl}' if args.propor_tbl else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
