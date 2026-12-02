# -*- coding: utf-8 -*-
"""
Oráculo de fixtures — tests/fixtures/fixture_oracle.py

*** NÃO é a implementação de gba_text_format.py. ***

Serve só para (1) gerar as fixtures e (2) provar que elas são consistentes com
a especificação congelada (docs/TEXT_FORMAT_SPEC.md, regras T1–T13, §6 e §11).
É propositalmente simples e independente: a implementação real (etapas 4–7)
deve ser escrita a partir da especificação, sem copiar este arquivo, e então
ser comparada com as fixtures (teste diferencial).

Somente biblioteca padrão. Não importa nenhum módulo do projeto.
"""
import re
from collections import Counter, namedtuple

FF = 0xFF
TERMINATOR = b'\xff\x0a\x00'

Tok = namedtuple('Tok', 'kind data')

KIND_CODE = {'H': 'header', 'C': 'command', 'U': 'unknown', 'L': 'lone_ff',
             'X': 'truncated', 'T': 'text', 'R': 'raw'}
CODE_OF = {v: k for k, v in KIND_CODE.items()}

# Avisos de TOKENIZAÇÃO que a especificação define explicitamente (T7, T9, T10).
# Outros (unknown / lone_ff) são expressos pelo próprio tipo do token.
SPEC_WARNINGS = ('arg_nao_observado', 'truncated', 'cabecalho_ausente')


# ------------------------------------------------------------------ perfil
class Spec:
    def __init__(self, ops, header_enabled, header_len, glyph):
        self.ops = ops                      # {op:int -> {'length','param_values','structure'}}
        self.header_enabled = header_enabled
        self.header_len = header_len
        self.glyph = glyph                  # set[int]


def spec_from_profile(profile: dict) -> Spec:
    tf = profile['text_format']
    ops = {}
    for c in tf['commands']:
        pv = c.get('param_values')
        ops[int(c['op'], 16)] = {
            'length': c['length'],
            'param_values': None if pv is None else {int(v, 16) for v in pv},
            'structure': c['structure'],
        }
    mh = tf.get('message_header', {})
    return Spec(ops, bool(mh.get('enabled')), int(mh.get('length', 2)),
                {int(g, 16) for g in tf.get('glyph_bytes', [])})


# ------------------------------------------------------------------ DSL de fixtures
_DSL_BYTES = re.compile(r"'([^']*)'|([0-9A-Fa-f]{2})")
_DSL_TOKS = re.compile(r"([HCULXTR]):(?:'([^']*)'|([0-9A-Fa-f]*))")


def dsl_bytes(s: str) -> bytes:
    """"16 05 FF 0B 01 'Hi'" -> bytes. Texto entre aspas é ASCII."""
    out = bytearray()
    for m in _DSL_BYTES.finditer(s):
        if m.group(1) is not None:
            out += m.group(1).encode('latin-1')
        else:
            out.append(int(m.group(2), 16))
    return bytes(out)


def dsl_tokens(s: str):
    """"H:1605 C:FF0B01 T:'Hi'" -> [Tok]."""
    toks = []
    for m in _DSL_TOKS.finditer(s):
        kind = KIND_CODE[m.group(1)]
        data = m.group(2).encode('latin-1') if m.group(2) is not None else bytes.fromhex(m.group(3))
        toks.append(Tok(kind, data))
    return toks


def tokens_to_compact(toks) -> str:
    """[Tok] -> "H:1605 C:FF0B01 T:4869" (sempre em hex, formato de armazenamento)."""
    return ' '.join(f'{CODE_OF[t.kind]}:{t.data.hex().upper()}' for t in toks)


def compact_to_tokens(s: str):
    return [Tok(KIND_CODE[p[0]], bytes.fromhex(p[2:])) for p in s.split()]


# ------------------------------------------------------------------ tokenizador (T1–T13)
def tokenize(data: bytes, spec: Spec, dec):
    """Retorna ([Tok], [códigos de aviso]). `dec` = {byte -> caractere} do codec."""
    toks, warns = [], []
    n = len(data)
    i = 0
    # T10 — cabeçalho posicional
    if spec.header_enabled:
        hl = spec.header_len
        if n >= hl and all(b < 0x20 for b in data[:hl]):
            toks.append(Tok('header', data[:hl]))
            i = hl
        else:
            warns.append('cabecalho_ausente')
    while i < n:
        b = data[i]
        if b == FF:
            if i + 1 >= n or data[i + 1] == FF:          # T4, T5
                toks.append(Tok('lone_ff', data[i:i + 1]))
                i += 1
                continue
            x = data[i + 1]
            c = spec.ops.get(x)
            if c is None:                                # T6
                toks.append(Tok('unknown', data[i:i + 2]))
                i += 2
                continue
            L = c['length']
            if L == 2:
                toks.append(Tok('command', data[i:i + 2]))
                i += 2
            elif i + L > n:                              # T9
                toks.append(Tok('truncated', data[i:n]))
                warns.append('truncated')
                i = n
            else:
                pp = data[i + 2]
                observed = c['param_values'] is None or pp in c['param_values']
                if not observed and c['structure'] == 'P':
                    # T7/Q4 (estrutura P): consome só FF X; o byte seguinte volta
                    # ao fluxo normal (classificado como qualquer outro byte)
                    toks.append(Tok('command', data[i:i + 2]))
                    warns.append('arg_nao_observado')
                    i += 2
                else:                                    # T7 (estrutura C) e T8
                    toks.append(Tok('command', data[i:i + L]))
                    if not observed:                     # Q2: avisa, mas consome L
                        warns.append('arg_nao_observado')
                    i += L
        elif b in dec:                                   # T3 texto
            j = i
            while j < n and data[j] != FF and data[j] in dec:
                j += 1
            toks.append(Tok('text', data[i:j]))
            i = j
        else:                                            # T3 raw
            j = i
            while j < n and data[j] != FF and data[j] not in dec:
                j += 1
            toks.append(Tok('raw', data[i:j]))
            i = j
    assert b''.join(t.data for t in toks) == data        # T1
    return toks, warns


# ------------------------------------------------------------------ representações (§6)
def render_view(toks, dec) -> str:
    out = []
    for t in toks:
        if t.kind == 'text':
            out.append(''.join(dec[b] for b in t.data))
        elif t.kind in ('command', 'unknown', 'truncated'):
            s = '{FF_%02X' % t.data[1]
            if len(t.data) == 3:
                s += '_%02X' % t.data[2]
            out.append(s + '}')
        elif t.kind == 'lone_ff':
            out.append('{FF}')
        else:                                            # raw, header
            out.append(''.join('{%02X}' % b for b in t.data))
    return ''.join(out)


def render_canonical(toks, dec) -> str:
    """Forma canônica `{XX}` aceita pelo Codec.parse_text existente."""
    out = []
    for t in toks:
        if t.kind == 'text':
            out.append(''.join(dec[b] for b in t.data))
        else:
            out.append(''.join('{%02X}' % b for b in t.data))
    return ''.join(out)


_VIEW_RE = re.compile(r'\{FF_([0-9A-Fa-f]{2})(?:_([0-9A-Fa-f]{2}))?\}|\{FF\}|\{([0-9A-Fa-f]{2})\}')


def view_to_bytes(view: str, enc) -> bytes:
    """Inverso de render_view. `enc` = {caractere -> byte}."""
    out = bytearray()
    pos = 0
    for m in _VIEW_RE.finditer(view):
        for ch in view[pos:m.start()]:
            out.append(enc[ch])
        s = m.group(0).upper()
        if m.group(1) is not None:
            out.append(FF)
            out.append(int(m.group(1), 16))
            if m.group(2) is not None:
                out.append(int(m.group(2), 16))
        elif s == '{FF}':
            out.append(FF)
        else:
            out.append(int(m.group(3), 16))
        pos = m.end()
    for ch in view[pos:]:
        out.append(enc[ch])
    return bytes(out)


# ------------------------------------------------------------------ validação (§11)
def validate(orig: bytes, trans: bytes, spec: Spec, dec, terminator: bytes = TERMINATOR):
    """Retorna (set de códigos de erro, order_warning:bool)."""
    ot, _ = tokenize(orig, spec, dec)
    tt_, _ = tokenize(trans, spec, dec)
    o = [t.data for t in ot if t.kind != 'text']
    t = [t.data for t in tt_ if t.kind != 'text']
    errors = set()
    if Counter(o) != Counter(t):
        errors.add('V-E1')
    if terminator in trans:
        errors.add('V-E2')
    order = (Counter(o) == Counter(t)) and (o != t)
    return errors, order


def w2_present(trans: bytes, spec: Spec, dec) -> bool:
    """V-W2 (Q1): avalia SOMENTE a tradução."""
    toks, warns = tokenize(trans, spec, dec)
    if any(t.kind in ('unknown', 'lone_ff', 'truncated') for t in toks):
        return True
    return any(w in ('arg_nao_observado', 'cabecalho_ausente', 'truncated') for w in warns)


# ------------------------------------------------------------------ censo
def compute_census(msgs, slot_names, spec: Spec, dec):
    """msgs: {(registro, indice_slot): bytes}. Retorna dict JSON-serializável."""
    by_op = {}
    kinds = Counter()
    raw_bytes = Counter()
    warns = Counter()
    last = Counter()
    b0, b1 = set(), set()
    n = {'total': 0, 'header': 0, 'header_then_FF0B01': 0}
    per_slot = Counter()
    ff_bytes = body_bytes = ff0a_in_body = ff_param_ff = 0
    ff35_start = Counter()
    for (rec, si), d in msgs.items():
        slot = slot_names[si]
        toks, w = tokenize(d, spec, dec)
        n['total'] += 1
        per_slot[slot] += 1
        body_bytes += len(d)
        ff_bytes += d.count(FF)
        ff0a_in_body += d.count(b'\xff\x0a')
        for x in w:
            warns[x] += 1
        for t in toks:
            kinds[t.kind] += 1
            if t.kind == 'command':
                op = '%02X' % t.data[1]
                e = by_op.setdefault(op, {'n': 0, 'params': Counter()})
                e['n'] += 1
                if len(t.data) == 3:
                    e['params']['%02X' % t.data[2]] += 1
                    if t.data[2] == FF:
                        ff_param_ff += 1
            elif t.kind == 'raw':
                for b in t.data:
                    raw_bytes['%02X' % b] += 1
        if toks and toks[0].kind == 'header':
            n['header'] += 1
            b0.add(toks[0].data[0])
            b1.add(toks[0].data[1])
            if len(toks) > 1 and toks[1].data == b'\xff\x0b\x01':
                n['header_then_FF0B01'] += 1
                if len(toks) > 2 and toks[2].data == b'\xff\x35':
                    ff35_start[slot] += 1
        if toks:
            t = toks[-1]
            last[t.data.hex().upper() if t.kind == 'command' else t.kind] += 1
    glyph_hex = {'%02X' % g for g in spec.glyph}
    return {
        'messages': {'total': n['total'], 'per_slot': dict(per_slot)},
        'body_bytes': body_bytes,
        'ff_bytes': ff_bytes,
        'commands': {
            'total': kinds['command'],
            'ff_param_ff': ff_param_ff,
            'by_op': {op: {'n': e['n'], 'params': dict(sorted(e['params'].items()))}
                      for op, e in sorted(by_op.items())},
        },
        'tokens_by_kind': dict(sorted(kinds.items())),
        'header': {'present': n['header'], 'followed_by_FF0B01': n['header_then_FF0B01'],
                   'b0': ['%02X' % v for v in sorted(b0)], 'b1': ['%02X' % v for v in sorted(b1)]},
        'raw_byte_counts': dict(sorted(raw_bytes.items())),
        'raw_glyph_byte_counts': {k: v for k, v in sorted(raw_bytes.items()) if k in glyph_hex},
        'raw_other_byte_counts': {k: v for k, v in sorted(raw_bytes.items()) if k not in glyph_hex},
        'ff0a_in_body': ff0a_in_body,
        'unknown': kinds['unknown'], 'lone_ff': kinds['lone_ff'], 'truncated': kinds['truncated'],
        'tokenization_warnings': dict(sorted(warns.items())),
        'last_token': dict(last.most_common()),
        'ff35_immediately_after_FF0B01': dict(sorted(ff35_start.items())),
    }
