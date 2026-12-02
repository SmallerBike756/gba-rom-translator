#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gba_text_format.py — interpretação estrutural dos comandos de texto.

Camada ACIMA do codec (gba_table_text.py) e ABAIXO do layout (gba_layout.py):

    ROM → gba_table_text → gba_text_format → (gba_layout) → gba_relocator → ROM

STATUS: etapas 4–8 — tipos do núcleo, carga/validação do perfil estendido,
tokenizador conservador (`tokenize`, `tokenize_parts`), representação visual
(`to_view`, `view_to_bytes`, `view_to_canonical`), validador original×tradução
(`validate_report`, `validate`) e CLI SOMENTE LEITURA (`python gba_text_format.py
--help`; SPEC §14.1: check-profile, inspect, validate, census).
`validate_entry` da API segue adiado. A representação visual NÃO é gravada em JSON
algum. Nenhum outro módulo do projeto usa este arquivo.

A API (tudo antes da seção "CLI") é só biblioteca padrão e não importa módulos do
projeto. A CLI nunca escreve arquivos e só carrega `gba_table_text` SOB DEMANDA,
para montar o codec da .tbl (`Codec.from_tbl`).

Contrato (docs/TEXT_FORMAT_SPEC.md):

* Esta camada NUNCA modifica bytes da ROM nem escreve em arquivo algum.
* Usa só a biblioteca padrão e NÃO importa gba_table_text nem gba_relocator.
  O codec, quando preciso, entra por duck-typing: `dec` é qualquer container
  que responda `byte in dec` (p.ex. `Codec.dec`).
* Só o que é `observed` alimenta o parser (R-EV1): `op`, `length`,
  `param_values`, `structure` e o comprimento do cabeçalho. `hypothesis`,
  `role`, `evidence_level`, `n` e `preservation` são METADADOS; não entram em
  `FormatSpec.parser_view()`.
* Um comando cuja estrutura (comprimento/argumento) só tem evidência
  `hypothesis` é recusado na carga: hipótese nunca vira regra de parser.
"""
import argparse
import importlib
import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, FrozenSet, Iterator, List, Optional, Tuple

__all__ = [
    'COMMAND_LEAD', 'SUPPORTED_VERSION', 'VALID_LENGTHS',
    'EvidenceLevel', 'Structure', 'Preservation', 'TokenKind', 'Codes',
    'TextFormatError', 'FormatProfileError',
    'Issue', 'Report', 'Token', 'roles_of', 'Hypothesis', 'CommandSpec',
    'MessageHeaderSpec', 'FormatSpec', 'validate_format_section',
    'TokenizeResult', 'tokenize', 'tokenize_parts',
    'ViewError', 'ViewSyntaxError', 'to_view', 'bytes_to_view', 'view_to_bytes',
    'view_to_tokens', 'view_to_canonical', 'normalize_view', 'is_normalized_view',
    'check_view_codec',
    'ValidationError', 'ValidationIssue', 'W2_CAUSES', 'validate_report', 'validate',
    'CliError', 'EntryCodes', 'EXIT_OK', 'EXIT_FINDINGS', 'EXIT_USAGE', 'ENTRY_SCHEMA', 'main',
]

COMMAND_LEAD = 0xFF          # byte líder dos comandos (SPEC §5)
SUPPORTED_VERSION = 1
VALID_LENGTHS = (2, 3)       # comprimento total, incluindo o FF (SPEC §7)


# =============================================================================
# ENUMS
# =============================================================================

class EvidenceLevel(str, Enum):
    """Nível de evidência (SPEC §2)."""
    OBSERVED = 'observed'
    HYPOTHESIS = 'hypothesis'
    EMULATOR_CONFIRMED = 'emulator_confirmed'


class Structure(str, Enum):
    """C = n ≥ 30 sem contradição nos 5 idiomas; P = amostra pequena (SPEC §7)."""
    C = 'C'
    P = 'P'


class Preservation(str, Enum):
    """`exact` = bytes e contagem idênticos; `layout` = igual hoje, reservado
    para o futuro Layout Engine (SPEC §11). Só o validador usa isto."""
    EXACT = 'exact'
    LAYOUT = 'layout'


class TokenKind(str, Enum):
    """Tipos de token (SPEC §5/§6). Valores iguais aos das fixtures."""
    TEXT = 'text'
    COMMAND = 'command'
    UNKNOWN = 'unknown'
    LONE_FF = 'lone_ff'
    TRUNCATED = 'truncated'
    HEADER = 'header'
    RAW = 'raw'


class Codes:
    """Códigos estáveis de problemas (carga do perfil, tokenização, validação)."""
    # --- carga do perfil: erros
    PERFIL_INVALIDO = 'perfil_invalido'
    PERFIL_JSON_INVALIDO = 'perfil_json_invalido'
    TF_TIPO = 'text_format_tipo_invalido'
    TF_VERSAO = 'text_format_versao_nao_suportada'
    TF_COMMANDS = 'text_format_commands_invalido'
    TERMINADOR_AUSENTE = 'terminador_ausente'
    TERMINADOR_INVALIDO = 'terminador_invalido'
    LIDER_FF_NO_CODEC = 'lider_ff_no_codec'
    CMD_TIPO = 'cmd_tipo_invalido'
    CMD_CHAVE_AUSENTE = 'cmd_chave_ausente'
    CMD_OP = 'cmd_op_invalido'
    CMD_OP_DUPLICADO = 'cmd_op_duplicado'
    CMD_OP_CONFLITA_TERMINADOR = 'cmd_op_conflita_terminador'
    CMD_CONTEM_TERMINADOR = 'cmd_contem_terminador'
    CMD_LENGTH = 'cmd_length_invalido'
    CMD_PARAM_AUSENTE = 'cmd_param_values_ausente'
    CMD_PARAM_NAO_PERMITIDO = 'cmd_param_values_nao_permitido'
    CMD_PARAM_INVALIDO = 'cmd_param_values_invalido'
    CMD_PARAM_DUPLICADO = 'cmd_param_duplicado'
    CMD_STRUCTURE = 'cmd_structure_invalida'
    CMD_N = 'cmd_n_invalido'
    # metadados (prefixo `cmd_` ou `hdr_`, mesmos sufixos)
    EVIDENCIA_INVALIDA = '_evidencia_invalida'
    EVIDENCIA_INSUFICIENTE = '_evidencia_insuficiente'
    PRESERVATION_INVALIDA = '_preservation_invalida'
    HYPOTHESIS_INVALIDA = '_hypothesis_invalida'
    ROLE_INVALIDO = '_role_invalido'
    HDR_TIPO = 'hdr_tipo_invalido'
    HDR_ENABLED = 'hdr_enabled_invalido'
    HDR_LENGTH = 'hdr_length_invalido'
    GLYPH_TIPO = 'glyph_tipo_invalido'
    GLYPH_INVALIDO = 'glyph_invalido'
    GLYPH_DUPLICADO = 'glyph_duplicado'
    GLYPH_MAPEADO = 'glyph_mapeado_no_codec'
    # --- carga do perfil: avisos
    CHAVE_DESCONHECIDA = 'chave_desconhecida'
    CODEC_NAO_FORNECIDO = 'codec_nao_fornecido'
    # --- tokenização (SPEC T7/T9/T10; decisões Q2/Q3) — usados a partir da etapa 5
    ARG_NAO_OBSERVADO = 'arg_nao_observado'
    TRUNCATED = 'truncated'
    CABECALHO_AUSENTE = 'cabecalho_ausente'
    # --- representação visual (SPEC §6)
    VIEW_TAG_INVALIDA = 'view_tag_invalida'
    VIEW_CHAVE_SOLTA = 'view_chave_solta'
    VIEW_CHAR_SEM_BYTE = 'view_char_sem_byte'
    VIEW_BYTE_SEM_CHAR = 'view_byte_sem_char'
    VIEW_TOKEN_INVALIDO = 'view_token_invalido'
    VIEW_CODEC_INCONSISTENTE = 'view_codec_inconsistente'
    VIEW_CODEC_CHAR_MULTI = 'view_codec_char_multi'
    VIEW_CODEC_CHAR_CHAVE = 'view_codec_char_chave'
    # --- validação: recusas documentadas (SPEC §11.5)
    VALIDACAO_TERMINADOR_AUSENTE = 'validacao_terminador_ausente'
    VALIDACAO_ENC_AUSENTE = 'validacao_enc_ausente'
    # --- validação (SPEC §11)
    V_E1 = 'V-E1'
    V_E2 = 'V-E2'
    V_W1 = 'V-W1'
    V_W2 = 'V-W2'


# =============================================================================
# ERROS, RELATÓRIO, TOKEN
# =============================================================================

class TextFormatError(Exception):
    """Base dos erros desta camada."""


class FormatProfileError(TextFormatError):
    """Perfil estendido inválido. `.report` traz TODOS os problemas encontrados."""

    def __init__(self, report: 'Report'):
        self.report = report
        super().__init__('; '.join(str(i) for i in report.errors) or 'perfil inválido')


@dataclass(frozen=True)
class Issue:
    """Um problema (erro ou aviso). `path` localiza o campo no perfil;
    `offset` localiza o byte na mensagem (usado a partir da etapa 5)."""
    code: str
    message: str = ''
    path: str = ''
    offset: Optional[int] = None

    def __str__(self) -> str:
        where = f' {self.path}' if self.path else ''
        at = f' @{self.offset}' if self.offset is not None else ''
        msg = f': {self.message}' if self.message else ''
        return f'[{self.code}]{where}{at}{msg}'


@dataclass
class Report:
    """Erros e avisos, no espírito do `(errors, warnings)` do check_tags."""
    errors: List[Issue] = field(default_factory=list)
    warnings: List[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, code: str, message: str = '', path: str = '', offset: Optional[int] = None) -> None:
        self.errors.append(Issue(code, message, path, offset))

    def warn(self, code: str, message: str = '', path: str = '', offset: Optional[int] = None) -> None:
        self.warnings.append(Issue(code, message, path, offset))

    def extend(self, other: 'Report') -> None:
        self.errors.extend(other.errors)
        self.warnings.extend(other.warnings)

    def error_codes(self) -> List[str]:
        return [i.code for i in self.errors]

    def warning_codes(self) -> List[str]:
        return [i.code for i in self.warnings]

    def as_tuple(self) -> Tuple[List[str], List[str]]:
        """(erros, avisos) como listas de texto, igual ao formato do check_tags."""
        return [str(i) for i in self.errors], [str(i) for i in self.warnings]


@dataclass(frozen=True)
class Token:
    """Um trecho contíguo de bytes de uma mensagem.

    Igualdade considera só `kind` e `data` (é isso que as fixtures comparam);
    `offset` e `role` são anotações e não participam da comparação nem do parse.
    """
    kind: TokenKind
    data: bytes
    offset: Optional[int] = field(default=None, compare=False)
    role: Optional[str] = field(default=None, compare=False)

    def __post_init__(self):
        object.__setattr__(self, 'kind', TokenKind(self.kind))
        if not isinstance(self.data, (bytes, bytearray)) or len(self.data) == 0:
            raise ValueError('Token.data deve ser bytes não vazio')
        object.__setattr__(self, 'data', bytes(self.data))

    @property
    def hex(self) -> str:
        return self.data.hex().upper()


def roles_of(token: Token) -> Tuple[str, ...]:
    """Papéis anotados em `token` (SPEC §14.2). Consulta pura, só metadado.

    Devolve `()` quando o token não tem papel e `(role,)` quando tem (hoje: `layout`
    no cabeçalho, em `FF 00` e em `FF 11`; `glyph` em bytes de `glyph_bytes`).
    Não interpreta o papel, não olha `kind`/`data`, não calcula layout e não muta
    o token (R-EV1, T11). Qualquer objeto que não seja `Token` levanta `TypeError`.
    """
    if not isinstance(token, Token):
        raise TypeError(f'roles_of espera Token, recebeu {type(token).__name__}')
    return (token.role,) if token.role else ()


# =============================================================================
# ESPECIFICAÇÃO DO FORMATO (dados validados do perfil)
# =============================================================================

@dataclass(frozen=True)
class Hypothesis:
    """Palpite sobre a função. Metadado: nunca influencia parser nem bytes."""
    summary: str
    level: EvidenceLevel


@dataclass(frozen=True)
class CommandSpec:
    """Um comando `FF op [pp]`. `length` é o comprimento TOTAL (2 ou 3)."""
    op: int
    length: int
    structure: Structure
    evidence_level: EvidenceLevel
    param_values: Optional[FrozenSet[int]] = None
    preservation: Preservation = Preservation.EXACT
    n: Optional[int] = None
    hypothesis: Optional[Hypothesis] = None
    role: Optional[str] = None

    @property
    def has_param(self) -> bool:
        return self.length == 3

    def accepts_param(self, pp: int) -> bool:
        """`pp` está entre os valores OBSERVADOS do argumento?"""
        return self.has_param and pp in (self.param_values or ())

    def sequence(self, param: Optional[int] = None) -> bytes:
        """Bytes do comando. Comando de 3 bytes exige `param`; de 2, não aceita."""
        if self.has_param:
            if param is None:
                raise ValueError(f'comando {self.op:02X} exige argumento')
            return bytes((COMMAND_LEAD, self.op, param))
        if param is not None:
            raise ValueError(f'comando {self.op:02X} não tem argumento')
        return bytes((COMMAND_LEAD, self.op))

    def sequences(self) -> Iterator[bytes]:
        """Todas as sequências concretas permitidas pelo perfil."""
        if self.has_param:
            for pp in sorted(self.param_values or ()):
                yield self.sequence(pp)
        else:
            yield self.sequence()

    def parser_key(self) -> tuple:
        """Somente o que influencia o parser (R-EV1)."""
        pv = tuple(sorted(self.param_values)) if self.param_values is not None else None
        return (self.op, self.length, pv, self.structure.value)


@dataclass(frozen=True)
class MessageHeaderSpec:
    """Cabeçalho posicional no início da mensagem (T10). Só `enabled`/`length`
    influenciam o parser; o resto é metadado."""
    enabled: bool
    length: int = 2
    evidence_level: Optional[EvidenceLevel] = None
    preservation: Preservation = Preservation.EXACT
    hypothesis: Optional[Hypothesis] = None
    role: Optional[str] = None


@dataclass(frozen=True)
class FormatSpec:
    """Perfil estendido validado. Imutável. `enabled=False` = perfil sem `text_format`."""
    enabled: bool
    version: Optional[int]
    terminator: Optional[bytes]
    header: Optional[MessageHeaderSpec]
    glyph_bytes: FrozenSet[int]
    commands: Mapping
    warnings: Tuple[Issue, ...] = ()

    # ---- construção
    @classmethod
    def disabled(cls, terminator: Optional[bytes] = None) -> 'FormatSpec':
        return cls(False, None, terminator, None, frozenset(), MappingProxyType({}), ())

    @classmethod
    def from_profile(cls, profile: Mapping, *, dec: Any = None,
                     terminator: Optional[bytes] = None) -> 'FormatSpec':
        """Valida e constrói. Levanta FormatProfileError (com TODOS os problemas)
        se houver erro. Perfil sem `text_format` devolve `FormatSpec.disabled()`.

        `dec`: container de bytes mapeados como texto pelo codec (opcional, mas
        recomendado: habilita as checagens que dependem do codec).
        `terminator`: sobrepõe o `terminator` do perfil."""
        report, spec = _parse_section(profile, dec, terminator)
        if not report.ok or spec is None:
            raise FormatProfileError(report)
        return spec

    @classmethod
    def from_profile_file(cls, path, *, dec: Any = None,
                          terminator: Optional[bytes] = None) -> 'FormatSpec':
        try:
            raw = json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError, ValueError) as e:
            rep = Report()
            rep.error(Codes.PERFIL_JSON_INVALIDO, f'{path}: {e}')
            raise FormatProfileError(rep)
        return cls.from_profile(raw, dec=dec, terminator=terminator)

    # ---- consultas (somente dados; nada de parse)
    def command(self, op: int) -> Optional[CommandSpec]:
        return self.commands.get(op)

    def is_glyph(self, b: int) -> bool:
        return b in self.glyph_bytes

    def parser_view(self) -> dict:
        """Projeção do que influencia o parser (R-EV1). Duas especificações com a
        mesma `parser_view` tokenizam qualquer mensagem do mesmo jeito."""
        h = self.header
        return {
            'header': {'length': h.length} if (h is not None and h.enabled) else None,
            'commands': {
                '%02X' % op: {
                    'length': c.length,
                    'param_values': (sorted('%02X' % v for v in c.param_values)
                                     if c.param_values is not None else None),
                    'structure': c.structure.value,
                }
                for op, c in sorted(self.commands.items())
            },
        }


# =============================================================================
# CARGA E VALIDAÇÃO DO PERFIL
# =============================================================================

_HEX2 = re.compile(r'^[0-9A-Fa-f]{2}$')
_TF_KEYS = {'version', 'message_header', 'glyph_bytes', 'commands'}
_CMD_REQUIRED = ('op', 'length', 'structure', 'evidence_level')
_CMD_OPTIONAL = ('param_values', 'n', 'hypothesis', 'role', 'preservation')
_HDR_KEYS = {'enabled', 'length', 'evidence_level', 'hypothesis', 'role', 'preservation'}


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _hex_byte(v: Any) -> Optional[int]:
    return int(v, 16) if isinstance(v, str) and _HEX2.match(v) else None


def _warn_unknown_keys(obj: Mapping, allowed: set, path: str, rep: Report) -> None:
    for k in obj:
        if k not in allowed and not (isinstance(k, str) and k.startswith('_')):
            rep.warn(Codes.CHAVE_DESCONHECIDA, f'chave {k!r} ignorada', path)


def _enum(enum_cls, value):
    try:
        return enum_cls(value)
    except ValueError:
        return None


def _parse_meta(obj: Mapping, path: str, prefix: str, rep: Report, *,
                evidence_required: bool):
    """Campos comuns a comando e cabeçalho. Devolve (evidence, preservation, hypothesis, role).
    Regra R-EV1: a evidência da ESTRUTURA não pode ser `hypothesis`."""
    ev = None
    if 'evidence_level' in obj or evidence_required:
        ev = _enum(EvidenceLevel, obj.get('evidence_level'))
        if ev is None:
            rep.error(prefix + Codes.EVIDENCIA_INVALIDA,
                      f'evidence_level deve ser um de {[e.value for e in EvidenceLevel]}', path)
        elif ev is EvidenceLevel.HYPOTHESIS:
            rep.error(prefix + Codes.EVIDENCIA_INSUFICIENTE,
                      'a estrutura que alimenta o parser exige evidência observed '
                      'ou emulator_confirmed; hypothesis nunca vira regra de parser', path)
            ev = None
    pres = Preservation.EXACT
    if 'preservation' in obj:
        pres = _enum(Preservation, obj['preservation'])
        if pres is None:
            rep.error(prefix + Codes.PRESERVATION_INVALIDA,
                      f'preservation deve ser um de {[p.value for p in Preservation]}', path)
            pres = Preservation.EXACT
    hyp = None
    if 'hypothesis' in obj:
        h = obj['hypothesis']
        lvl = _enum(EvidenceLevel, h.get('level')) if isinstance(h, Mapping) else None
        if (not isinstance(h, Mapping) or not isinstance(h.get('summary'), str)
                or not h['summary'].strip()
                or lvl not in (EvidenceLevel.HYPOTHESIS, EvidenceLevel.EMULATOR_CONFIRMED)):
            rep.error(prefix + Codes.HYPOTHESIS_INVALIDA,
                      "hypothesis = {summary: texto, level: 'hypothesis'|'emulator_confirmed'}", path)
        else:
            _warn_unknown_keys(h, {'summary', 'level'}, path + '.hypothesis', rep)
            hyp = Hypothesis(h['summary'], lvl)
    role = None
    if 'role' in obj:
        if isinstance(obj['role'], str) and obj['role'].strip():
            role = obj['role']
        else:
            rep.error(prefix + Codes.ROLE_INVALIDO, 'role deve ser texto não vazio', path)
    return ev, pres, hyp, role


def _resolve_terminator(profile: Mapping, override: Optional[bytes], rep: Report,
                        required: bool) -> Optional[bytes]:
    if override is not None:
        if not isinstance(override, (bytes, bytearray)) or not override:
            rep.error(Codes.TERMINADOR_INVALIDO, 'terminator deve ser bytes não vazio')
            return None
        return bytes(override)
    raw = profile.get('terminator')
    if raw is None:
        if required:
            rep.error(Codes.TERMINADOR_AUSENTE, "o perfil não tem 'terminator'")
        return None
    try:
        t = bytes.fromhex(str(raw).replace(' ', ''))
    except ValueError:
        t = b''
    if not t:
        rep.error(Codes.TERMINADOR_INVALIDO, f'terminator não é hex válido: {raw!r}')
        return None
    return t


def _parse_command(c: Any, path: str, terminator: Optional[bytes], seen: dict,
                   rep: Report) -> Optional[CommandSpec]:
    if not isinstance(c, Mapping):
        rep.error(Codes.CMD_TIPO, 'o comando deve ser um objeto', path)
        return None
    n_errors_before = len(rep.errors)
    _warn_unknown_keys(c, set(_CMD_REQUIRED) | set(_CMD_OPTIONAL), path, rep)
    for k in _CMD_REQUIRED:
        if k not in c:
            rep.error(Codes.CMD_CHAVE_AUSENTE, f'falta a chave {k!r}', path)

    # op
    op = None
    if 'op' in c:
        op = _hex_byte(c['op'])
        if op is None or op == COMMAND_LEAD:
            rep.error(Codes.CMD_OP, f'op deve ser 2 dígitos hex diferente de FF: {c["op"]!r}', path)
            op = None
        elif op in seen:
            rep.error(Codes.CMD_OP_DUPLICADO, f'op {op:02X} já definido em {seen[op]}', path)
        else:
            seen[op] = path

    # length / param_values
    length = c.get('length') if 'length' in c else None
    if 'length' in c and (not _is_int(length) or length not in VALID_LENGTHS):
        rep.error(Codes.CMD_LENGTH, f'length deve ser 2 ou 3: {length!r}', path)
        length = None
    params = None
    if length == 2 and c.get('param_values') is not None:
        rep.error(Codes.CMD_PARAM_NAO_PERMITIDO, 'comando de 2 bytes não tem param_values', path)
    elif length == 3:
        pv = c.get('param_values')
        if pv is None:
            rep.error(Codes.CMD_PARAM_AUSENTE, 'comando de 3 bytes exige param_values', path)
        elif not isinstance(pv, list) or not pv or any(_hex_byte(v) is None for v in pv):
            rep.error(Codes.CMD_PARAM_INVALIDO,
                      'param_values deve ser lista não vazia de bytes hex (2 dígitos)', path)
        else:
            vals = [_hex_byte(v) for v in pv]
            if len(set(vals)) != len(vals):
                rep.error(Codes.CMD_PARAM_DUPLICADO, 'param_values tem valores repetidos', path)
            else:
                params = frozenset(vals)

    # structure
    st = None
    if 'structure' in c:
        st = _enum(Structure, c['structure'])
        if st is None:
            rep.error(Codes.CMD_STRUCTURE, f"structure deve ser 'C' ou 'P': {c['structure']!r}", path)

    # n (só registro auditável)
    n = None
    if 'n' in c:
        if _is_int(c['n']) and c['n'] >= 0:
            n = c['n']
        else:
            rep.error(Codes.CMD_N, f'n deve ser inteiro >= 0: {c["n"]!r}', path)

    # (a ausência de evidence_level já foi reportada como cmd_chave_ausente)
    ev, pres, hyp, role = _parse_meta(c, path, 'cmd', rep, evidence_required=False)

    # conflito com o terminador
    if op is not None and length is not None and terminator:
        spec_seqs = [bytes((COMMAND_LEAD, op))] if length == 2 else (
            [bytes((COMMAND_LEAD, op, p)) for p in sorted(params)] if params else [])
        if len(terminator) >= 2 and terminator[0] == COMMAND_LEAD and terminator[1] == op:
            rep.error(Codes.CMD_OP_CONFLITA_TERMINADOR,
                      f'FF {op:02X} é o início do terminador {terminator.hex().upper()}', path)
        elif any(terminator in s for s in spec_seqs):
            rep.error(Codes.CMD_CONTEM_TERMINADOR,
                      f'uma sequência de FF {op:02X} contém o terminador {terminator.hex().upper()}', path)

    if len(rep.errors) != n_errors_before or None in (op, length, st, ev):
        return None
    return CommandSpec(op=op, length=length, structure=st, evidence_level=ev,
                       param_values=params, preservation=pres, n=n, hypothesis=hyp, role=role)


def _parse_header(mh: Any, rep: Report) -> Optional[MessageHeaderSpec]:
    path = 'text_format.message_header'
    if not isinstance(mh, Mapping):
        rep.error(Codes.HDR_TIPO, 'message_header deve ser um objeto', path)
        return None
    n_before = len(rep.errors)
    _warn_unknown_keys(mh, _HDR_KEYS, path, rep)
    enabled = mh.get('enabled')
    if not isinstance(enabled, bool):
        rep.error(Codes.HDR_ENABLED, "'enabled' deve ser true ou false", path)
        return None
    length = mh.get('length', 2)
    if enabled and (not _is_int(length) or length < 1):
        rep.error(Codes.HDR_LENGTH, f'length deve ser inteiro >= 1: {mh.get("length")!r}', path)
    ev, pres, hyp, role = _parse_meta(mh, path, 'hdr', rep, evidence_required=enabled)
    if len(rep.errors) != n_before:
        return None
    return MessageHeaderSpec(enabled=enabled, length=length if _is_int(length) else 2,
                             evidence_level=ev, preservation=pres, hypothesis=hyp, role=role)


def _parse_glyphs(gb: Any, dec: Any, rep: Report) -> FrozenSet[int]:
    path = 'text_format.glyph_bytes'
    if not isinstance(gb, list):
        rep.error(Codes.GLYPH_TIPO, 'glyph_bytes deve ser uma lista', path)
        return frozenset()
    out = set()
    for i, v in enumerate(gb):
        b = _hex_byte(v)
        if b is None or b == COMMAND_LEAD:
            rep.error(Codes.GLYPH_INVALIDO, f'byte hex (2 dígitos) diferente de FF esperado: {v!r}', f'{path}[{i}]')
        elif b in out:
            rep.error(Codes.GLYPH_DUPLICADO, f'{v!r} repetido', f'{path}[{i}]')
        elif dec is not None and b in dec:
            rep.error(Codes.GLYPH_MAPEADO,
                      f'{v!r} é texto no codec; glifo é byte raw (não mapeado)', f'{path}[{i}]')
        else:
            out.add(b)
    return frozenset(out)


def _parse_section(profile: Any, dec: Any,
                   terminator: Optional[bytes]) -> Tuple[Report, Optional[FormatSpec]]:
    rep = Report()
    if not isinstance(profile, Mapping):
        rep.error(Codes.PERFIL_INVALIDO, 'o perfil deve ser um objeto JSON')
        return rep, None

    if 'text_format' not in profile:                       # perfil antigo: nada a fazer
        term = _resolve_terminator(profile, terminator, Report(), required=False)
        return rep, FormatSpec.disabled(term)

    tf = profile['text_format']
    if not isinstance(tf, Mapping):
        rep.error(Codes.TF_TIPO, 'text_format deve ser um objeto', 'text_format')
        return rep, None
    _warn_unknown_keys(tf, _TF_KEYS, 'text_format', rep)

    if not _is_int(tf.get('version')) or tf.get('version') != SUPPORTED_VERSION:
        rep.error(Codes.TF_VERSAO, f'version deve ser {SUPPORTED_VERSION}: {tf.get("version")!r}',
                  'text_format')
    term = _resolve_terminator(profile, terminator, rep, required=True)

    if dec is None:
        rep.warn(Codes.CODEC_NAO_FORNECIDO,
                 'checagens que dependem do codec (líder FF, glifos) não foram feitas')
    elif COMMAND_LEAD in dec:
        rep.error(Codes.LIDER_FF_NO_CODEC,
                  'o byte FF está mapeado como texto no codec; o líder de comando precisa ser raw')

    commands: dict = {}
    raw_cmds = tf.get('commands')
    if not isinstance(raw_cmds, list):
        rep.error(Codes.TF_COMMANDS, 'commands deve ser uma lista', 'text_format.commands')
    else:
        seen: dict = {}
        for i, c in enumerate(raw_cmds):
            spec = _parse_command(c, f'text_format.commands[{i}]', term, seen, rep)
            if spec is not None:
                commands[spec.op] = spec

    header = _parse_header(tf['message_header'], rep) if 'message_header' in tf else None
    glyphs = _parse_glyphs(tf['glyph_bytes'], dec, rep) if 'glyph_bytes' in tf else frozenset()

    if not rep.ok:
        return rep, None
    return rep, FormatSpec(True, SUPPORTED_VERSION, term, header, glyphs,
                           MappingProxyType(dict(sorted(commands.items()))), tuple(rep.warnings))


def validate_format_section(profile: Mapping, *, dec: Any = None,
                            terminator: Optional[bytes] = None) -> Report:
    """Valida a seção `text_format` SEM construir nada e devolve todos os
    problemas (erros e avisos). Perfil sem a seção é válido (formato desativado)."""
    report, _ = _parse_section(profile, dec, terminator)
    return report


# =============================================================================
# TOKENIZADOR (etapa 5) — SPEC §5 (T1–T13) e decisões Q2–Q4
# =============================================================================

@dataclass(frozen=True)
class TokenizeResult:
    """Tokens (cobrem 100% dos bytes, T1) e avisos de tokenização.

    Avisos definidos pela SPEC: `arg_nao_observado` (T7/Q2/Q4), `truncated` (T9)
    e `cabecalho_ausente` (T10/Q3). Tokens `unknown` e `lone_ff` são expressos
    pelo próprio tipo do token (não geram aviso aqui; V-W2 é do validador)."""
    tokens: Tuple[Token, ...]
    warnings: Tuple[Issue, ...] = ()

    @property
    def data(self) -> bytes:
        """Concatenação dos bytes de todos os tokens (igual à entrada, T1)."""
        return b''.join(t.data for t in self.tokens)

    def warning_codes(self) -> List[str]:
        return [w.code for w in self.warnings]


def tokenize(data, spec: FormatSpec, dec: Any) -> TokenizeResult:
    """Tokeniza os bytes de UMA mensagem (corpo, sem o terminador).

    * `spec`: `FormatSpec` (desativado = nenhuma tabela de comandos: todo `FF X`
      vira `unknown`; continua sem perder byte algum).
    * `dec`: container de bytes que o codec mapeia como texto (`byte in dec`).

    Conservador e sem perda: NUNCA consome byte que o perfil não justifique, NUNCA
    falha por conteúdo (T2) e a concatenação dos tokens é igual à entrada (T1).
    Só lê `op`/`length`/`param_values`/`structure` e o cabeçalho; `role`,
    `hypothesis` etc. apenas anotam tokens (T11), sem mudar kind, bytes ou avisos.
    """
    if isinstance(data, str) or not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError('data deve ser bytes, bytearray ou memoryview')
    if dec is None:
        raise TypeError('dec é obrigatório (container de bytes mapeados como texto)')
    data = bytes(data)
    n = len(data)
    cmds = spec.commands
    glyph = spec.glyph_bytes
    tokens: List[Token] = []
    warns: List[Issue] = []
    i = 0

    # T10/Q3 — cabeçalho posicional; ausência (inclusive mensagem vazia) só avisa
    hdr = spec.header
    if hdr is not None and hdr.enabled:
        hl = hdr.length
        if n >= hl and all(b < 0x20 for b in data[:hl]):
            tokens.append(Token(TokenKind.HEADER, data[:hl], 0, hdr.role))
            i = hl
        else:
            warns.append(Issue(Codes.CABECALHO_AUSENTE,
                               'a mensagem não começa com o cabeçalho posicional', offset=0))

    while i < n:
        b = data[i]
        if b == COMMAND_LEAD:
            # T4, T5 — FF no fim ou seguido de FF: FF solto (o 2º FF é reavaliado)
            if i + 1 >= n or data[i + 1] == COMMAND_LEAD:
                tokens.append(Token(TokenKind.LONE_FF, data[i:i + 1], i))
                i += 1
                continue
            c = cmds.get(data[i + 1])
            if c is None:                                         # T6
                tokens.append(Token(TokenKind.UNKNOWN, data[i:i + 2], i))
                i += 2
                continue
            if c.length == 2:
                tokens.append(Token(TokenKind.COMMAND, data[i:i + 2], i, c.role))
                i += 2
                continue
            if i + c.length > n:                                  # T9
                tokens.append(Token(TokenKind.TRUNCATED, data[i:n], i, c.role))
                warns.append(Issue(Codes.TRUNCATED,
                                   f'comando FF {c.op:02X} truncado no fim da mensagem', offset=i))
                i = n
                continue
            pp = data[i + 2]
            if c.accepts_param(pp):                               # T7/T8: argumento observado
                tokens.append(Token(TokenKind.COMMAND, data[i:i + c.length], i, c.role))
                i += c.length
            elif c.structure is Structure.P:                      # T7/Q4: só FF X; o resto volta ao fluxo
                tokens.append(Token(TokenKind.COMMAND, data[i:i + 2], i, c.role))
                warns.append(Issue(Codes.ARG_NAO_OBSERVADO,
                                   f'argumento {pp:02X} fora de param_values de FF {c.op:02X}; '
                                   'consumido só FF XX', offset=i))
                i += 2
            else:                                                 # T7/Q2: estrutura C consome L e avisa
                tokens.append(Token(TokenKind.COMMAND, data[i:i + c.length], i, c.role))
                warns.append(Issue(Codes.ARG_NAO_OBSERVADO,
                                   f'argumento {pp:02X} fora de param_values de FF {c.op:02X}',
                                   offset=i))
                i += c.length
        elif b in dec:                                            # T3: texto
            j = i + 1
            while j < n and data[j] != COMMAND_LEAD and data[j] in dec:
                j += 1
            tokens.append(Token(TokenKind.TEXT, data[i:j], i))
            i = j
        else:                                                     # T3: raw
            j = i + 1
            while j < n and data[j] != COMMAND_LEAD and data[j] not in dec:
                j += 1
            run = data[i:j]
            role = 'glyph' if (glyph and all(x in glyph for x in run)) else None   # T11 (anotação)
            tokens.append(Token(TokenKind.RAW, run, i, role))
            i = j
    return TokenizeResult(tuple(tokens), tuple(warns))


def tokenize_parts(parts, spec: FormatSpec, codec: Any) -> TokenizeResult:
    """Tokeniza as `parts` do Codec (`[{'type':'text'|'raw',...}]`).

    Reconstrói os bytes com `codec.encode_parts` (SPEC §3.1) e tokeniza; o
    resultado NÃO depende de como o codec particionou. `codec` é duck-typed:
    precisa de `encode_parts(parts)` e `dec`."""
    return tokenize(codec.encode_parts(parts), spec, codec.dec)


# =============================================================================
# REPRESENTAÇÃO VISUAL (etapa 6) — SPEC §6
# =============================================================================
#
# Gramática da visão (texto):
#
#     visão = ( texto | tag )*
#     texto = caracteres QUALQUER, exceto '{' e '}'
#     tag   = '{FF}'           byte FF solto            (1 byte)
#           | '{XX}'           byte XX literal           (1 byte; raw, header, escape de chave)
#           | '{FF_XX}'        comando/unknown FF XX     (2 bytes)
#           | '{FF_XX_PP}'     comando FF XX PP          (3 bytes)
#
# XX/PP = 2 dígitos hex (a leitura aceita maiúsculas e minúsculas; a saída é
# sempre maiúscula). As quatro formas de tag são mutuamente exclusivas e todo
# '{' ou '}' fora de uma tag válida é erro: por isso nenhum byte (inclusive
# 7B '{' e 7D '}') pode ser confundido com a sintaxe da visão.
#
# Dois vocabulários, para não confundir:
#   * VISÃO         : {FF_35}, {FF_0C_FF}, {FF}, {1C}{1D}   (esta seção; auditável)
#   * FORMA CANÔNICA: {FF}{35}, {FF}{0C}{FF}, {FF}, {1C}{1D} (um `{XX}` por byte;
#                     é o que o Codec.parse_text EXISTENTE já entende)
#
# Bijeção: `to_view` é injetiva sobre mensagens (bytes) e `view_to_bytes` é a sua
# inversa à esquerda. Strings de visão NÃO normalizadas (p.ex. '{FF}{35}', que
# denota os mesmos bytes de '{FF_35}') são aceitas na leitura, mas só a saída de
# `to_view` é a visão NORMALIZADA (`normalize_view` / `is_normalized_view`).

class ViewError(TextFormatError):
    """Falha ao gerar a representação visual."""

    def __init__(self, code: str, message: str = '', offset: Optional[int] = None):
        self.code = code
        self.offset = offset
        at = f' @{offset}' if offset is not None else ''
        super().__init__(f'[{code}]{at} {message}'.strip())


class ViewSyntaxError(ViewError):
    """Texto de visão com sintaxe inválida (`offset` = posição no texto)."""


_VIEW_TAG = re.compile(r'\{(?:FF_([0-9A-F]{2})(?:_([0-9A-F]{2}))?|([0-9A-F]{2}))\}', re.IGNORECASE)
_BRACE = re.compile(r'[{}]')


def _scan_view(view: str):
    """Gera ('texto', str, pos) e ('tag', bytes, pos) na ordem do texto."""
    if not isinstance(view, str):
        raise TypeError('a visão deve ser str')
    i, n = 0, len(view)
    while i < n:
        m = _BRACE.search(view, i)
        if m is None:
            yield ('texto', view[i:], i)
            return
        j = m.start()
        if j > i:
            yield ('texto', view[i:j], i)
        if view[j] == '}':
            raise ViewSyntaxError(Codes.VIEW_CHAVE_SOLTA, "'}' sem '{' correspondente", j)
        t = _VIEW_TAG.match(view, j)
        if t is None:
            raise ViewSyntaxError(Codes.VIEW_TAG_INVALIDA, f'tag inválida: {view[j:j + 14]!r}', j)
        if t.group(3) is not None:
            data = bytes((int(t.group(3), 16),))
        else:
            data = bytes((COMMAND_LEAD, int(t.group(1), 16)))
            if t.group(2) is not None:
                data += bytes((int(t.group(2), 16),))
        yield ('tag', data, j)
        i = t.end()


def to_view(tokens, dec: Any) -> str:
    """Tokens → visão normalizada. `tokens` é um iterável de `Token` ou um
    `TokenizeResult`; `dec` é o mapeamento byte→caractere do codec.

    A saída NUNCA contém '{' ou '}' fora de tag: se `dec` mapear um byte para
    um caractere de chave (o Codec real não faz isso: 7B/7D são raw), o byte é
    escrito como `{XX}`, preservando os bytes."""
    toks = getattr(tokens, 'tokens', tokens)
    out: List[str] = []
    for t in toks:
        if not isinstance(t, Token):
            raise ViewError(Codes.VIEW_TOKEN_INVALIDO, f'esperado Token, recebido {type(t).__name__}')
        k, d = t.kind, t.data
        if k is TokenKind.TEXT:
            for b in d:
                try:
                    ch = dec[b]
                except (KeyError, IndexError, TypeError):
                    raise ViewError(Codes.VIEW_BYTE_SEM_CHAR,
                                    f'byte {b:02X} sem caractere em dec (precisa ser byte→caractere)',
                                    t.offset)
                if '{' in ch or '}' in ch:
                    if len(ch) != 1:
                        raise ViewError(Codes.VIEW_CODEC_CHAR_MULTI,
                                        f'byte {b:02X}: {ch!r} mistura chave e outros caracteres', t.offset)
                    out.append('{%02X}' % b)          # escape: nunca chave solta
                else:
                    out.append(ch)
        elif k in (TokenKind.COMMAND, TokenKind.UNKNOWN, TokenKind.TRUNCATED):
            if d[0] != COMMAND_LEAD or len(d) not in (2, 3):
                raise ViewError(Codes.VIEW_TOKEN_INVALIDO,
                                f'token {k.value} deve ser FF XX [PP]: {d.hex().upper()}', t.offset)
            out.append('{FF_%02X' % d[1] + ('_%02X' % d[2] if len(d) == 3 else '') + '}')
        elif k is TokenKind.LONE_FF:
            if d != bytes((COMMAND_LEAD,)):
                raise ViewError(Codes.VIEW_TOKEN_INVALIDO, f'lone_ff deve ser FF: {d.hex().upper()}', t.offset)
            out.append('{FF}')
        else:                                          # RAW, HEADER: um {XX} por byte
            out.extend('{%02X}' % b for b in d)
    return ''.join(out)


def bytes_to_view(data, spec: FormatSpec, dec: Any) -> str:
    """Atalho: `to_view(tokenize(data, spec, dec), dec)`."""
    return to_view(tokenize(data, spec, dec), dec)


def view_to_bytes(view: str, enc: Any) -> bytes:
    """Visão → bytes (inversa de `to_view`). `enc` = mapeamento caractere→byte.
    Aceita qualquer combinação válida de tags; levanta ViewSyntaxError com a
    posição do problema."""
    out = bytearray()
    for kind, val, pos in _scan_view(view):
        if kind == 'tag':
            out += val
        else:
            for k, ch in enumerate(val):
                try:
                    out.append(enc[ch])
                except KeyError:
                    raise ViewSyntaxError(Codes.VIEW_CHAR_SEM_BYTE,
                                          f'caractere {ch!r} não existe na tabela', pos + k)
    return bytes(out)


def view_to_tokens(view: str, spec: FormatSpec, dec: Any, enc: Any) -> TokenizeResult:
    """Visão → tokens: `tokenize(view_to_bytes(view, enc), spec, dec)`. Os tokens
    vêm sempre da tokenização dos bytes; a visão não carrega a classificação."""
    return tokenize(view_to_bytes(view, enc), spec, dec)


def view_to_canonical(view: str) -> str:
    """Visão → forma canônica `{XX}` por byte (aceita pelo `Codec.parse_text`
    existente). Só converte tags; o texto passa inalterado. Não precisa do codec."""
    out: List[str] = []
    for kind, val, _ in _scan_view(view):
        out.append(''.join('{%02X}' % b for b in val) if kind == 'tag' else val)
    return ''.join(out)


def normalize_view(view: str, spec: FormatSpec, dec: Any, enc: Any) -> str:
    """Reescreve uma visão válida na forma normalizada (a que `to_view` produz)."""
    return bytes_to_view(view_to_bytes(view, enc), spec, dec)


def is_normalized_view(view: str, spec: FormatSpec, dec: Any, enc: Any) -> bool:
    """`view` é exatamente a saída de `to_view` para os bytes que ela denota?"""
    return normalize_view(view, spec, dec, enc) == view


def check_view_codec(dec: Any, enc: Any) -> Report:
    """Pré-condição da bijeção do TEXTO: `dec` (byte→caractere) e `enc`
    (caractere→byte) devem ser inversos e cada byte mapeado deve ser UM caractere.
    Caractere de chave mapeado como texto vira aviso (a visão o escapa)."""
    rep = Report()
    for b in sorted(dec):
        ch = dec[b]
        if not isinstance(ch, str) or len(ch) != 1:
            rep.error(Codes.VIEW_CODEC_CHAR_MULTI, f'byte {b:02X}: {ch!r} não é um único caractere')
            continue
        if enc.get(ch) != b:
            rep.error(Codes.VIEW_CODEC_INCONSISTENTE,
                      f'dec[{b:02X}] = {ch!r}, mas enc[{ch!r}] = {enc.get(ch)!r}')
        if ch in '{}':
            rep.warn(Codes.VIEW_CODEC_CHAR_CHAVE,
                     f'byte {b:02X} é {ch!r} como texto; a visão o escreve como {{{b:02X}}}')
    return rep


# =============================================================================
# VALIDADOR ORIGINAL × TRADUÇÃO (etapa 7) — SPEC §11
# =============================================================================
#
# Tudo no domínio dos BYTES: os tokens vêm sempre de `tokenize` sobre os bytes.
# Uma `str` recebida é a representação visual e é convertida com `view_to_bytes`
# ANTES de qualquer comparação; o tipo de um token nunca é deduzido da grafia
# das tags. Não há integração com tradutor, JSON, layout ou relocator.

#: Causas de V-W2, na ordem de desempate (SPEC §11.4).
W2_CAUSES = ('unknown', 'lone_ff', 'truncated', 'arg_nao_observado', 'cabecalho_ausente')


class ValidationError(TextFormatError):
    """Validação recusada por falta de pré-condição (SPEC §11.5):
    `validacao_terminador_ausente` ou `validacao_enc_ausente`."""

    def __init__(self, code: str, message: str = ''):
        self.code = code
        super().__init__(f'[{code}] {message}'.strip())


@dataclass(frozen=True)
class ValidationIssue(Issue):
    """Item de validação, com os dados estruturados que os testes e a CLI usam.

    * V-E1: `data` = sequência de bytes, `original_count`, `translated_count`.
    * V-E2: `offset` = 1ª ocorrência no corpo traduzido; `data` = terminador.
    * V-W1: `offset` = 1º token protegido da tradução que difere do original.
    * V-W2: `cause` ∈ W2_CAUSES e `offset` na tradução (0 para cabecalho_ausente).
    Offsets são de bytes, iniciados em zero, medidos na TRADUÇÃO."""
    data: Optional[bytes] = None
    original_count: Optional[int] = None
    translated_count: Optional[int] = None
    cause: Optional[str] = None


def _validation_bytes(value: Any, enc: Any, role: str) -> bytes:
    if isinstance(value, str):                                   # visão: exige enc
        if enc is None:
            raise ValidationError(Codes.VALIDACAO_ENC_AUSENTE,
                                  f'{role}: texto recebido como visão exige `enc` (caractere→byte)')
        return view_to_bytes(value, enc)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    raise TypeError(f'{role} deve ser bytes ou str (visão), recebido {type(value).__name__}')


def _count(items) -> dict:
    out: dict = {}
    for x in items:
        out[x] = out.get(x, 0) + 1
    return out


def _spaced(b: bytes) -> str:
    return ' '.join(f'{x:02X}' for x in b)


def validate_report(original: Any, translated: Any, spec: FormatSpec, dec: Any, *,
                    enc: Any = None, terminator: Optional[bytes] = None) -> Report:
    """Valida a tradução contra o original e devolve o `Report` estruturado.

    Erros: V-E1 (contagem de alguma sequência de bytes de token protegido difere;
    inclui `truncated`) e V-E2 (terminador dentro do corpo traduzido).
    Avisos: V-W1 (ordem mudou; só sem V-E1) e V-W2 (condições da própria tradução).
    Ordem dos itens: V-E1 (por bytes crescentes), V-E2 | V-W1, V-W2 (por offset e causa).

    `original`/`translated`: bytes-like ou `str` (visão; exige `enc`).
    `terminator`: sobrepõe `spec.terminator`; sem terminador aplicável levanta
    `ValidationError` (V-E2 nunca é ignorado em silêncio)."""
    o = _validation_bytes(original, enc, 'original')
    t = _validation_bytes(translated, enc, 'tradução')
    if terminator is not None:
        if not isinstance(terminator, (bytes, bytearray)):
            raise TypeError('terminator deve ser bytes')
        term = bytes(terminator)
    else:
        term = spec.terminator
    if not term:
        raise ValidationError(Codes.VALIDACAO_TERMINADOR_AUSENTE,
                              'não há terminador aplicável (nem no perfil nem em `terminator`)')

    tok_o = tokenize(o, spec, dec)
    tok_t = tokenize(t, spec, dec)
    prot_o = [x for x in tok_o.tokens if x.kind is not TokenKind.TEXT]
    prot_t = [x for x in tok_t.tokens if x.kind is not TokenKind.TEXT]
    seq_o = [x.data for x in prot_o]
    seq_t = [x.data for x in prot_t]
    rep = Report()

    # ---- V-E1: um item por sequência de bytes cuja contagem difira
    co, ct = _count(seq_o), _count(seq_t)
    has_e1 = False
    for data in sorted(set(co) | set(ct)):
        a, b = co.get(data, 0), ct.get(data, 0)
        if a != b:
            has_e1 = True
            rep.errors.append(ValidationIssue(
                Codes.V_E1, f'sequência {_spaced(data)}: {a} no original, {b} na tradução',
                data=data, original_count=a, translated_count=b))

    # ---- V-E2: terminador dentro do corpo traduzido (1ª ocorrência)
    pos = t.find(term)
    if pos >= 0:
        rep.errors.append(ValidationIssue(
            Codes.V_E2, f'o terminador {_spaced(term)} aparece no corpo traduzido', offset=pos,
            data=term))

    # ---- V-W1: só sem V-E1; no máximo um aviso
    if not has_e1 and seq_o != seq_t:
        first = next(i for i, (x, y) in enumerate(zip(seq_o, seq_t)) if x != y)
        rep.warnings.append(ValidationIssue(
            Codes.V_W1, 'a ordem relativa dos tokens protegidos mudou', offset=prot_t[first].offset))

    # ---- V-W2: condições da TRADUÇÃO (o original nunca é consultado aqui)
    found = []                                         # (offset, posição na ordem de causas, causa, texto)
    for tok in tok_t.tokens:
        if tok.kind in (TokenKind.UNKNOWN, TokenKind.LONE_FF, TokenKind.TRUNCATED):
            cause = tok.kind.value                     # 'unknown' | 'lone_ff' | 'truncated'
            found.append((tok.offset, W2_CAUSES.index(cause), cause,
                          f'token {cause} {_spaced(tok.data)} na tradução'))
    header_missing = False
    for w in tok_t.warnings:
        if w.code == Codes.ARG_NAO_OBSERVADO:
            found.append((w.offset, W2_CAUSES.index('arg_nao_observado'), 'arg_nao_observado',
                          'argumento fora de param_values na tradução'))
        elif w.code == Codes.CABECALHO_AUSENTE:
            header_missing = True                      # global: uma vez por mensagem
        # Codes.TRUNCATED é o mesmo evento do token `truncated`: já contado acima
    if header_missing:
        found.append((0, W2_CAUSES.index('cabecalho_ausente'), 'cabecalho_ausente',
                      'a tradução não começa com o cabeçalho posicional'))
    found.sort(key=lambda f: (f[0], f[1]))
    for off, _rank, cause, text in found:
        rep.warnings.append(ValidationIssue(Codes.V_W2, text, offset=off, cause=cause))
    return rep


def validate(original: Any, translated: Any, spec: FormatSpec, dec: Any, *,
             enc: Any = None, terminator: Optional[bytes] = None) -> Tuple[List[str], List[str]]:
    """Conveniência de `validate_report`: devolve `(errors, warnings)`, duas listas
    de texto no formato `[V-E1] …` (como o `check_tags`). Mesmos argumentos e exceções."""
    return validate_report(original, translated, spec, dec, enc=enc, terminator=terminator).as_tuple()


# =============================================================================
# CLI SOMENTE LEITURA (etapa 8) — SPEC §14.1
# =============================================================================
#
# Nunca escreve arquivo algum (sem --output; resultado em stdout, diagnóstico em
# stderr), não grava bytecode e só LÊ: perfil, .tbl e o JSON de entradas. Reutiliza
# as funções da API acima; não duplica parser nem validador. O único acesso a outro
# módulo do projeto é `_cli_load_codec`, que carrega `gba_table_text` sob demanda.

EXIT_OK, EXIT_FINDINGS, EXIT_USAGE = 0, 1, 2
ENTRY_SCHEMA = 'gba-table-text/1'          # o mesmo `SCHEMA` de gba_table_text (conferido nos testes)


class EntryCodes:
    """Códigos de erro de ENTRADA do JSON, só da CLI (SPEC §14.1). Ficam fora de `Codes`
    para a API não carregar nenhuma semântica do formato `gba-table-text/1`."""
    NAO_OBJETO = 'entrada_nao_objeto'
    SCHEMA = 'entrada_schema_inesperado'
    ORIGINAL_HEX = 'entrada_original_hex_invalido'
    TRADUCAO_DIVERGENTE = 'entrada_traducao_divergente'
    TRADUCAO_INVALIDA = 'entrada_traducao_invalida'


class CliError(TextFormatError):
    """Uso ou entrada inválidos: a CLI termina com saída 2 (SPEC §14.1)."""


class _EntryError(Exception):
    """Problema numa entrada do JSON (não derruba as outras entradas)."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f'[{code}] {message}')


def _cli_read_json(path: str, what: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        raise CliError(f'{what} ilegível ou com JSON inválido: {path}: {e}')


def _cli_hex(value: str, what: str, allow_empty: bool = True) -> bytes:
    try:
        b = bytes.fromhex(value)
    except ValueError:
        raise CliError(f'{what}: hex inválido: {value!r}')
    if not b and not allow_empty:
        raise CliError(f'{what}: não pode ser vazio')
    return b


def _cli_load_codec(tbl_path: str):
    """Carrega `gba_table_text` SOB DEMANDA (nunca na importação) e monta o codec."""
    sys.dont_write_bytecode = True
    try:
        tt = importlib.import_module('gba_table_text')
    except ImportError as e:
        raise CliError(f'gba_table_text.py não encontrado (rode na pasta do projeto): {e}')
    try:
        codec = tt.Codec.from_tbl(str(tbl_path))
    except (OSError, ValueError, tt.TableTextError) as e:
        raise CliError(f'.tbl inválida ou ilegível: {tbl_path}: {e}')
    return tt, codec


def _cli_terminator(args) -> Optional[bytes]:
    t = getattr(args, 'terminator', None)
    return None if t is None else _cli_hex(t, '--terminator', allow_empty=False)


def _cli_context(args):
    """(tt, codec, spec, terminator) para inspect/validate/census. Exige `text_format`."""
    tt, codec = _cli_load_codec(args.tbl)
    override = _cli_terminator(args)
    try:
        spec = FormatSpec.from_profile_file(args.profile, dec=codec.dec, terminator=override)
    except FormatProfileError as e:
        raise CliError('perfil inválido:\n' + '\n'.join(f'  {i}' for i in e.report.errors))
    if not spec.enabled:
        raise CliError('o perfil não tem a seção text_format (formato desativado); use check-profile')
    return tt, codec, spec, (override if override is not None else spec.terminator)


def _cli_pick(entries: List[Any], ids: Optional[List[str]], limit: Optional[int]):
    """Lista de (rótulo, entrada) na ordem do arquivo (ou na ordem de --id)."""
    if ids:
        by_id: dict = {}
        for e in entries:
            if isinstance(e, dict) and isinstance(e.get('id'), str):
                by_id.setdefault(e['id'], e)
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise CliError('id inexistente no arquivo de entradas: ' + ', '.join(missing))
        picked = [(i, by_id[i]) for i in dict.fromkeys(ids)]
    else:
        picked = [((e.get('id') if isinstance(e, dict) and isinstance(e.get('id'), str) else f'#{k}'), e)
                  for k, e in enumerate(entries)]
    return picked[:limit] if limit is not None else picked


def _cli_entries(args) -> list:
    data = _cli_read_json(args.entries, 'arquivo de entradas')
    if not isinstance(data, list):
        raise CliError('o arquivo de entradas deve ser uma lista JSON (formato gba-table-text/1)')
    return _cli_pick(data, getattr(args, 'id', None), getattr(args, 'limit', None))


def _entry_original(e: Any) -> bytes:
    if not isinstance(e, dict):
        raise _EntryError(EntryCodes.NAO_OBJETO, 'a entrada deve ser um objeto JSON')
    if e.get('schema') != ENTRY_SCHEMA:
        raise _EntryError(EntryCodes.SCHEMA, f'schema {e.get("schema")!r}, esperado {ENTRY_SCHEMA!r}')
    try:
        return bytes.fromhex(e['original_hex'])
    except (KeyError, TypeError, ValueError):
        raise _EntryError(EntryCodes.ORIGINAL_HEX, 'original_hex ausente ou inválido')


def _entry_translation(e: dict, tt: Any, codec: Any) -> Optional[bytes]:
    """Bytes da tradução, espelhando o `_plan_entry` existente: `translation_parts` tem
    precedência; senão `translation` (texto `{XX}`); os dois divergentes = erro; os dois
    vazios = não traduzida (devolve None)."""
    parts_in = e.get('translation_parts')
    text_in = e.get('translation', '')
    has_text = isinstance(text_in, str) and text_in != ''
    if not parts_in and not has_text:
        return None
    try:
        if parts_in:
            new = codec.encode_parts([dict(p) for p in parts_in])
            if has_text and codec.encode_text(text_in) != new:
                raise _EntryError(EntryCodes.TRADUCAO_DIVERGENTE,
                                  "'translation' e 'translation_parts' divergem")
        else:
            new = codec.encode_parts(codec.parse_text(text_in))
    except _EntryError:
        raise
    except (tt.TableTextError, KeyError, ValueError, TypeError, AttributeError) as ex:
        raise _EntryError(EntryCodes.TRADUCAO_INVALIDA, f'tradução inválida: {ex}')
    return new


def _issue_dict(i: Issue) -> dict:
    return {'code': i.code, 'message': i.message, 'offset': i.offset,
            'data': (i.data.hex().upper() if getattr(i, 'data', None) is not None else None),
            'original_count': getattr(i, 'original_count', None),
            'translated_count': getattr(i, 'translated_count', None),
            'cause': getattr(i, 'cause', None)}


def _emit(args, payload: dict, render) -> None:
    if args.format == 'json':
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        print(render(payload))


# ---------------------------------------------------------------- check-profile
def _render_check_profile(p: dict) -> str:
    out = [f"check-profile: {'OK' if p['ok'] else 'COM ERROS'}"]
    if not p['enabled']:
        out.append('  formato desativado (o perfil não tem a seção text_format)')
    for label, items in (('ERRO ', p['errors']), ('AVISO', p['warnings'])):
        for i in items:
            where = f" {i['path']}" if i['path'] else ''
            msg = f": {i['message']}" if i['message'] else ''
            out.append(f"  {label} [{i['code']}]{where}{msg}")
    sm = p['summary']
    if sm:
        out.append(f"  RESUMO: comandos={sm['commands']} glifos={sm['glyph_bytes']} "
                   f"cabecalho={sm['header']} terminador={sm['terminator']}")
    return '\n'.join(out)


def _cmd_check_profile(args) -> int:
    prof = _cli_read_json(args.profile, 'perfil')
    dec = _cli_load_codec(args.tbl)[1].dec if args.tbl else None
    override = _cli_terminator(args)
    rep = validate_format_section(prof, dec=dec, terminator=override)
    enabled = isinstance(prof, Mapping) and 'text_format' in prof
    summary = None
    if rep.ok and enabled:
        spec = FormatSpec.from_profile(prof, dec=dec, terminator=override)
        h = spec.header
        summary = {'commands': len(spec.commands), 'glyph_bytes': len(spec.glyph_bytes),
                   'header': ({'enabled': h.enabled, 'length': h.length} if h is not None else None),
                   'terminator': spec.terminator.hex().upper() if spec.terminator else None}
    pack = lambda items: [{'code': i.code, 'message': i.message, 'path': i.path} for i in items]
    payload = {'command': 'check-profile', 'ok': rep.ok, 'enabled': enabled,
               'errors': pack(rep.errors), 'warnings': pack(rep.warnings), 'summary': summary}
    _emit(args, payload, _render_check_profile)
    return EXIT_FINDINGS if (not rep.ok or (args.strict and rep.warnings)) else EXIT_OK


# ---------------------------------------------------------------- inspect
def _inspect_message(label: str, source: str, data: bytes, spec: FormatSpec, dec: Any,
                     term: Optional[bytes]) -> dict:
    res = tokenize(data, spec, dec)
    view = to_view(res, dec)
    pos = data.find(term) if term else -1
    return {
        'id': label, 'source': source, 'length': len(data),
        'terminator_offset': pos if pos >= 0 else None,
        'tokens': [{'index': k, 'kind': t.kind.value, 'offset': t.offset, 'length': len(t.data),
                    'hex': t.hex, 'role': t.role} for k, t in enumerate(res.tokens)],
        'warnings': [{'code': w.code, 'offset': w.offset, 'message': w.message} for w in res.warnings],
        'view': view, 'canonical': view_to_canonical(view),
    }


def _render_inspect(p: dict) -> str:
    out = []
    for m in p['messages']:
        out.append(f"== {m['id']} ({m['source']}, {m['length']} bytes)")
        if m['terminator_offset'] is not None:
            out.append(f"  ATENÇÃO: o terminador aparece no corpo em @{m['terminator_offset']}")
        for t in m['tokens']:
            role = f" [{t['role']}]" if t['role'] else ''
            out.append(f"  {t['index']:>3} {t['kind']:<9} @{t['offset']:<5} len={t['length']:<3} {t['hex']}{role}")
        for w in m['warnings']:
            out.append(f"  AVISO [{w['code']}] @{w['offset']}: {w['message']}")
        out.append(f"  view:      {m['view']}")
        out.append(f"  canonical: {m['canonical']}")
    for i in p['untranslated']:
        out.append(f'== {i}: não traduzida (ignorada)')
    for e in p['entry_errors']:
        out.append(f"ERRO DE ENTRADA {e['id']} [{e['code']}] {e['message']}")
    return '\n'.join(out)


def _cmd_inspect(args) -> int:
    tt, codec, spec, term = _cli_context(args)
    dec = codec.dec
    messages: list = []
    errors: list = []
    untranslated: list = []
    if args.hex is not None:
        messages.append(_inspect_message('hex', 'hex', _cli_hex(args.hex, '--hex'), spec, dec, term))
    elif args.view is not None:
        messages.append(_inspect_message('view', 'view', view_to_bytes(args.view, codec.enc), spec, dec, term))
    else:
        source = args.source or 'original'
        for label, e in _cli_entries(args):
            try:
                orig = _entry_original(e)
                data = orig if source == 'original' else _entry_translation(e, tt, codec)
            except _EntryError as ex:
                errors.append({'id': label, 'code': ex.code, 'message': ex.message})
                continue
            if data is None:
                untranslated.append(label)
                continue
            messages.append(_inspect_message(label, source, data, spec, dec, term))
    payload = {'command': 'inspect', 'messages': messages, 'untranslated': untranslated,
               'entry_errors': errors}
    _emit(args, payload, _render_inspect)
    return EXIT_FINDINGS if errors else EXIT_OK


# ---------------------------------------------------------------- validate
def _render_validate(p: dict) -> str:
    out = []
    for r in p['results']:
        out.append(f"== {r['id']} [{r['status']}]")
        for i in r['errors']:
            at = f" @{i['offset']}" if i['offset'] is not None else ''
            out.append(f"  ERRO  [{i['code']}]{at}: {i['message']}")
        for i in r['warnings']:
            at = f" @{i['offset']}" if i['offset'] is not None else ''
            out.append(f"  AVISO [{i['code']}]{at}: {i['message']}")
    for e in p['entry_errors']:
        out.append(f"ERRO DE ENTRADA {e['id']} [{e['code']}] {e['message']}")
    s = p['summary']
    out.append(f"RESUMO: total={s['total']} validadas={s['validated']} sem_traducao={s['untranslated']} "
               f"com_erros={s['with_errors']} com_avisos={s['with_warnings']} erros_de_entrada={s['entry_errors']}")
    return '\n'.join(out)


def _cmd_validate(args) -> int:
    tt, codec, spec, term = _cli_context(args)
    dec, enc = codec.dec, codec.enc
    results: list = []
    entry_errors: list = []

    def compare(label, o, t):
        rep = validate_report(o, t, spec, dec, enc=enc, terminator=term)
        results.append({'id': label, 'status': 'validated',
                        'errors': [_issue_dict(i) for i in rep.errors],
                        'warnings': [_issue_dict(i) for i in rep.warnings]})

    if args.entries is not None:
        for label, e in _cli_entries(args):
            try:
                orig = _entry_original(e)
                trans = _entry_translation(e, tt, codec)
            except _EntryError as ex:
                entry_errors.append({'id': label, 'code': ex.code, 'message': ex.message})
                results.append({'id': label, 'status': 'entry_error', 'errors': [], 'warnings': []})
                continue
            if trans is None:
                results.append({'id': label, 'status': 'untranslated', 'errors': [], 'warnings': []})
            else:
                compare(label, orig, trans)
    else:
        o = args.original_view if args.original_view is not None else _cli_hex(args.original_hex, '--original-hex')
        t = args.translated_view if args.translated_view is not None else _cli_hex(args.translated_hex, '--translated-hex')
        compare('pair', o, t)

    validated = [r for r in results if r['status'] == 'validated']
    with_errors = sum(1 for r in validated if r['errors'])
    with_warnings = sum(1 for r in validated if r['warnings'])
    payload = {'command': 'validate', 'terminator': term.hex().upper() if term else None,
               'results': results, 'entry_errors': entry_errors,
               'summary': {'total': len(results), 'validated': len(validated),
                           'untranslated': sum(1 for r in results if r['status'] == 'untranslated'),
                           'with_errors': with_errors, 'with_warnings': with_warnings,
                           'entry_errors': len(entry_errors)}}
    _emit(args, payload, _render_validate)
    findings = with_errors or entry_errors or (args.strict and with_warnings)
    return EXIT_FINDINGS if findings else EXIT_OK


# ---------------------------------------------------------------- census
def _bump(d: dict, k: Any, n: int = 1) -> None:
    d[k] = d.get(k, 0) + n


def _render_census(p: dict) -> str:
    out = [f"census: {p['messages']['total']} mensagens, {p['body_bytes']} bytes de corpo, "
           f"{p['ff_bytes']} bytes FF, {p['commands']['total']} comandos "
           f"(FF 0C FF: {p['commands']['ff_param_ff']})",
           '  por slot: ' + ', '.join(f'{k}={v}' for k, v in sorted(p['messages']['per_slot'].items())),
           '  tokens: ' + ', '.join(f'{k}={v}' for k, v in sorted(p['tokens_by_kind'].items())),
           f"  cabeçalho: presente em {p['header']['present']}, depois dele: "
           + ', '.join(f'{k}={v}' for k, v in sorted(p['header']['after_header'].items()))]
    for op, e in sorted(p['commands']['by_op'].items()):
        pv = (' args: ' + ', '.join(f'{k}×{v}' for k, v in sorted(e['params'].items()))) if e['params'] else ''
        out.append(f"  FF {op}: {e['n']}{pv}")
    out.append(f"  avisos de tokenização: {p['tokenization_warnings'] or 'nenhum'}")
    out.append(f"  mensagens com o terminador no corpo: {p['terminator_in_body']}")
    for e in p['entry_errors']:
        out.append(f"ERRO DE ENTRADA {e['id']} [{e['code']}] {e['message']}")
    return '\n'.join(out)


def _cmd_census(args) -> int:
    tt, codec, spec, term = _cli_context(args)
    dec = codec.dec
    per_slot: dict = {}
    by_op: dict = {}
    kinds: dict = {}
    raw_bytes: dict = {}
    warns: dict = {}
    last: dict = {}
    after_header: dict = {}
    hdr_values: List[set] = []
    errors: list = []
    total = body_bytes = ff_bytes = ff_param_ff = with_header = term_in_body = 0
    for label, e in _cli_entries(args):
        try:
            data = _entry_original(e)
        except _EntryError as ex:
            errors.append({'id': label, 'code': ex.code, 'message': ex.message})
            continue
        res = tokenize(data, spec, dec)
        total += 1
        _bump(per_slot, e.get('slot') if isinstance(e.get('slot'), str) else '?')
        body_bytes += len(data)
        ff_bytes += data.count(COMMAND_LEAD)
        if term and term in data:
            term_in_body += 1
        for w in res.warnings:
            _bump(warns, w.code)
        toks = res.tokens
        for t in toks:
            _bump(kinds, t.kind.value)
            if t.kind is TokenKind.COMMAND:
                o = by_op.setdefault('%02X' % t.data[1], {'n': 0, 'params': {}})
                o['n'] += 1
                if len(t.data) == 3:
                    _bump(o['params'], '%02X' % t.data[2])
                    if t.data[2] == COMMAND_LEAD:
                        ff_param_ff += 1
            elif t.kind is TokenKind.RAW:
                for b in t.data:
                    _bump(raw_bytes, '%02X' % b)
        if toks and toks[0].kind is TokenKind.HEADER:
            with_header += 1
            while len(hdr_values) < len(toks[0].data):
                hdr_values.append(set())
            for k, b in enumerate(toks[0].data):
                hdr_values[k].add(b)
            if len(toks) > 1:
                _bump(after_header, toks[1].hex)
        if toks:
            lt = toks[-1]
            _bump(last, lt.hex if lt.kind is TokenKind.COMMAND else lt.kind.value)
    payload = {
        'command': 'census',
        'messages': {'total': total, 'per_slot': per_slot},
        'body_bytes': body_bytes, 'ff_bytes': ff_bytes,
        'commands': {'total': kinds.get('command', 0), 'ff_param_ff': ff_param_ff, 'by_op': by_op},
        'tokens_by_kind': kinds,
        'header': {'present': with_header, 'after_header': after_header,
                   'byte_values': [['%02X' % v for v in sorted(vs)] for vs in hdr_values]},
        'raw_byte_counts': raw_bytes, 'tokenization_warnings': warns, 'last_token': last,
        'terminator_in_body': term_in_body, 'entry_errors': errors,
    }
    _emit(args, payload, _render_census)
    return EXIT_FINDINGS if errors else EXIT_OK


# ---------------------------------------------------------------- argumentos e main
def _positive_int(text: str) -> int:
    try:
        v = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f'inteiro esperado: {text!r}')
    if v < 1:
        raise argparse.ArgumentTypeError('deve ser >= 1')
    return v


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog='gba_text_format.py',
        description='CLI SOMENTE LEITURA do formato de texto (SPEC §14.1). Nunca escreve '
                    'arquivos; o resultado vai para stdout.')
    sub = p.add_subparsers(dest='command', metavar='subcomando')
    sub.required = True

    def common(sp, tbl_required=True, strict=False, terminator=True):
        sp.add_argument('--profile', required=True, metavar='ARQ', help='perfil JSON (text_format + terminator)')
        sp.add_argument('--tbl', required=tbl_required, metavar='ARQ', help='.tbl do jogo')
        sp.add_argument('--format', choices=('text', 'json'), default='text', help='formato da saída (padrão: text)')
        if terminator:
            sp.add_argument('--terminator', metavar='HEX', help='sobrepõe o terminador do perfil (SPEC §4.1)')
        if strict:
            sp.add_argument('--strict', action='store_true', help='avisos também geram saída 1')

    def entries(sp):
        sp.add_argument('--id', action='append', metavar='ID', help='seleciona uma entrada (repetível)')
        sp.add_argument('--limit', type=_positive_int, metavar='N', help='processa só as N primeiras')

    sp = sub.add_parser('check-profile', help='valida a seção text_format do perfil')
    common(sp, tbl_required=False, strict=True)
    sp.set_defaults(func=_cmd_check_profile)

    sp = sub.add_parser('inspect', help='mostra tokens, visão e forma canônica')
    common(sp)
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument('--hex', metavar='HEX', help='corpo da mensagem em hex (sem o terminador)')
    g.add_argument('--view', metavar='TEXTO', help='corpo na representação visual')
    g.add_argument('--entries', metavar='ARQ', help='JSON de entradas gba-table-text/1')
    sp.add_argument('--source', choices=('original', 'translation'), help='com --entries (padrão: original)')
    entries(sp)
    sp.set_defaults(func=_cmd_inspect)

    sp = sub.add_parser('validate', help='valida a tradução contra o original (V-E1, V-E2, V-W1, V-W2)')
    common(sp, strict=True)
    sp.add_argument('--original-hex', metavar='HEX')
    sp.add_argument('--original-view', metavar='TEXTO')
    sp.add_argument('--translated-hex', metavar='HEX')
    sp.add_argument('--translated-view', metavar='TEXTO')
    sp.add_argument('--entries', metavar='ARQ', help='JSON de entradas gba-table-text/1')
    entries(sp)
    sp.set_defaults(func=_cmd_validate)

    sp = sub.add_parser('census', help='estatísticas dos originais de um JSON de entradas')
    common(sp)
    sp.add_argument('--entries', required=True, metavar='ARQ', help='JSON de entradas gba-table-text/1')
    entries(sp)
    sp.set_defaults(func=_cmd_census)
    return p


def _check_args(parser: argparse.ArgumentParser, args) -> None:
    """Regras que o argparse não expressa (modo par × --entries; --source só com --entries)."""
    if args.command == 'inspect' and args.source and args.entries is None:
        parser.error('--source só vale com --entries')
    if args.command == 'inspect' and args.entries is None and (args.id or args.limit):
        parser.error('--id e --limit só valem com --entries')
    if args.command == 'validate':
        pair = [args.original_hex, args.original_view, args.translated_hex, args.translated_view]
        if args.entries is not None:
            if any(v is not None for v in pair):
                parser.error('--entries não pode ser combinado com as opções do modo par')
            return
        if args.id or args.limit:
            parser.error('--id e --limit só valem com --entries')
        if (args.original_hex is None) == (args.original_view is None):
            parser.error('informe exatamente um entre --original-hex e --original-view (ou use --entries)')
        if (args.translated_hex is None) == (args.translated_view is None):
            parser.error('informe exatamente um entre --translated-hex e --translated-view (ou use --entries)')


def main(argv: Optional[List[str]] = None) -> int:
    """Ponto de entrada da CLI. Devolve o código de saída (0, 1 ou 2); nunca escreve arquivos."""
    sys.dont_write_bytecode = True
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, 'reconfigure', None)
        if reconfigure is not None:
            try:
                reconfigure(encoding='utf-8')
            except (ValueError, OSError):
                pass
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
        _check_args(parser, args)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else EXIT_USAGE
    try:
        return args.func(args)
    except TextFormatError as e:                  # CliError, FormatProfileError, ViewError, ValidationError
        print(f'erro: {e}', file=sys.stderr)
        return EXIT_USAGE


if __name__ == '__main__':
    sys.exit(main())

