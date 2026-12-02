#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Etapa 0 — trava de arquivos protegidos e golden de regressão.

Nada aqui altera o produto. Os testes só LEEM arquivos do projeto.

  G1  SHA-256 de cada .py existente tem de bater com tests/baseline_hashes.json.
  G2  nenhum arquivo existente importa gba_text_format.
  G3  perfil (.json) e .tbl: hash conferido (o perfil muda de propósito só na
      etapa 9; ver README).
  G4  (opcional, exige a ROM) extract_entries + verify_table com o codec da .tbl
      produzem exatamente o mesmo resultado do baseline.

Uso (na raiz do projeto):
    python -m unittest discover -s tests -v
    python tests/test_protected_files.py --update-baseline   # regrava o baseline (use com cuidado)

Variável opcional: GBA_TEST_ROM=/caminho/da/rom.gba
"""
import glob
import hashlib
import json
import os
import sys
import unittest
import zlib
from pathlib import Path

sys.dont_write_bytecode = True  # não deixar __pycache__ na raiz do projeto

ROOT = Path(__file__).resolve().parent.parent
BASELINE = Path(__file__).with_name('baseline_hashes.json')

# Arquivos .py existentes que NÃO podem mudar nesta atualização.
PROTECTED_PY = [
    'gba_block_repointer.py',
    'gba_detector.py',
    'gba_extractor.py',
    'gba_inserter.py',
    'gba_lang_filter.py',
    'gba_relocator.py',
    'gba_rom.py',
    'gba_table_text.py',
    'gba_translator.py',
    'gba_utils.py',
]
DATA_FILES = ['mario_luigi_ss.json', 'minha.tbl']

_SKIP_DIRS = {'tests', '__pycache__', '.git'}


# ------------------------------------------------------------------ utilidades
def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_lf(b: bytes) -> str:
    """Hash com fim de linha normalizado (diagnóstico: só CRLF/LF mudou?)."""
    return sha256_bytes(b.replace(b'\r\n', b'\n'))


def line_endings(b: bytes) -> str:
    return 'CRLF' if b'\r\n' in b else 'LF'


def find_file(name):
    """Procura `name` na raiz ou em subpastas (exceto tests/__pycache__/.git)."""
    p = ROOT / name
    if p.is_file():
        return p
    hits = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        if name in filenames:
            hits.append(Path(dirpath) / name)
    return sorted(hits)[0] if hits else None


def find_rom():
    env = os.environ.get('GBA_TEST_ROM')
    if env and Path(env).is_file():
        return Path(env)
    for pattern in ('*.gba', 'roms/*.gba'):
        found = sorted(glob.glob(str(ROOT / pattern)))
        if found:
            return Path(found[0])
    return None


def describe(path: Path) -> dict:
    b = path.read_bytes()
    return {'sha256': sha256_bytes(b), 'sha256_lf': sha256_lf(b),
            'bytes': len(b), 'line_endings': line_endings(b)}


def compute_golden(rom_path: Path, profile_path: Path, tbl_path: Path) -> dict:
    """Resultado determinístico e SOMENTE LEITURA da extração + verificação."""
    sys.path.insert(0, str(ROOT))
    import gba_table_text as tt  # import local; não altera nada

    profile = tt.load_profile(str(profile_path))
    rom = tt.read_rom(str(rom_path))
    codec = tt.Codec.from_tbl(str(tbl_path))
    table = tt.Table(rom, profile)
    entries, problems = tt.extract_entries(rom, profile, codec, table, slots=['all'])

    def canon(x):
        return json.dumps(x, sort_keys=True, ensure_ascii=False, default=str)

    res = tt.verify_table(rom, profile, codec, slots=['all'])
    return {
        'codec': 'tbl',
        'n_entries': len(entries),
        'entries_sha256': sha256_bytes(canon(entries).encode('utf-8')),
        'n_problems': len(problems),
        'problems_sha256': sha256_bytes(canon(problems).encode('utf-8')),
        'verify_ok': bool(res.ok),
        'verify_stats_sha256': sha256_bytes(canon(res.stats).encode('utf-8')),
    }


def build_baseline() -> dict:
    data = {
        'schema': 1,
        'note': ('Baseline da etapa 0. Hash SHA-256 dos bytes de cada arquivo. '
                 'Só regrave com --update-baseline de forma deliberada.'),
        'protected': {},
        'data_files': {},
        'rom': None,
        'golden': None,
    }
    for name in PROTECTED_PY:
        p = find_file(name)
        if p is None:
            raise SystemExit(f'arquivo protegido não encontrado: {name}')
        data['protected'][name] = describe(p)
    for name in DATA_FILES:
        p = find_file(name)
        if p is not None:
            data['data_files'][name] = describe(p)
    rom = find_rom()
    prof = find_file('mario_luigi_ss.json')
    tbl = find_file('minha.tbl')
    if rom and prof and tbl:
        rb = rom.read_bytes()
        data['rom'] = {'size': len(rb), 'crc32': f'{zlib.crc32(rb) & 0xFFFFFFFF:08X}'}
        data['golden'] = compute_golden(rom, prof, tbl)
    return data


# ------------------------------------------------------------------ testes
def _load_baseline():
    if not BASELINE.is_file():
        raise unittest.SkipTest('tests/baseline_hashes.json ausente')
    return json.loads(BASELINE.read_text(encoding='utf-8'))


class ProtectedFilesTest(unittest.TestCase):
    """G1 e G2."""

    @classmethod
    def setUpClass(cls):
        cls.base = _load_baseline()

    def test_baseline_cobre_todos_os_protegidos(self):
        self.assertEqual(sorted(self.base['protected']), sorted(PROTECTED_PY),
                         'a lista de arquivos protegidos do baseline mudou')

    def test_g1_hashes_dos_arquivos_py_inalterados(self):
        for name, info in self.base['protected'].items():
            with self.subTest(arquivo=name):
                p = find_file(name)
                self.assertIsNotNone(p, f'{name} não encontrado')
                b = p.read_bytes()
                if sha256_bytes(b) == info['sha256']:
                    continue
                if sha256_lf(b) == info['sha256_lf']:
                    self.fail(f'{name}: só o fim de linha mudou '
                              f'({info["line_endings"]} -> {line_endings(b)}); '
                              'restaure o original')
                self.fail(f'{name}: conteúdo ALTERADO (esperado sha256 '
                          f'{info["sha256"][:12]}…, obtido {sha256_bytes(b)[:12]}…)')

    def test_g2_nenhum_arquivo_existente_importa_text_format(self):
        for name in PROTECTED_PY:
            with self.subTest(arquivo=name):
                p = find_file(name)
                self.assertIsNotNone(p)
                src = p.read_text(encoding='utf-8', errors='replace')
                if 'gba_text_format' in src:
                    self.fail(f'{name} não pode referenciar gba_text_format')


class DataFilesTest(unittest.TestCase):
    """G3 (perfil e .tbl)."""

    @classmethod
    def setUpClass(cls):
        cls.base = _load_baseline()

    def test_g3_perfil_e_tbl_inalterados(self):
        if not self.base.get('data_files'):
            self.skipTest('baseline sem data_files')
        for name, info in self.base['data_files'].items():
            with self.subTest(arquivo=name):
                p = find_file(name)
                if p is None:
                    self.skipTest(f'{name} não encontrado neste checkout')
                b = p.read_bytes()
                self.assertEqual(
                    sha256_bytes(b), info['sha256'],
                    f'{name} mudou. Na etapa 9 o perfil muda de propósito: '
                    'crie a cópia .before, aplique a mudança e então regrave o '
                    'baseline (--update-baseline).')


class GoldenTest(unittest.TestCase):
    """G4 — exige a ROM; ignorado sem ela."""

    def test_g4_extract_e_verify_inalterados(self):
        base = _load_baseline()
        if not base.get('golden') or not base.get('rom'):
            self.skipTest('baseline sem golden')
        rom = find_rom()
        if rom is None:
            self.skipTest('ROM não encontrada (defina GBA_TEST_ROM)')
        rb = rom.read_bytes()
        crc = f'{zlib.crc32(rb) & 0xFFFFFFFF:08X}'
        if len(rb) != base['rom']['size'] or crc != base['rom']['crc32']:
            self.skipTest(f'ROM diferente da do baseline (CRC32 {crc})')
        prof = find_file('mario_luigi_ss.json')
        tbl = find_file('minha.tbl')
        if prof is None or tbl is None:
            self.skipTest('perfil ou .tbl ausente')
        now = compute_golden(rom, prof, tbl)
        for k, v in base['golden'].items():
            with self.subTest(campo=k):
                self.assertEqual(now[k], v, f'golden divergiu em {k}')


# ------------------------------------------------------------------ main
if __name__ == '__main__':
    if '--update-baseline' in sys.argv:
        sys.argv.remove('--update-baseline')
        new = build_baseline()
        BASELINE.write_text(json.dumps(new, indent=1, ensure_ascii=False) + '\n',
                            encoding='utf-8')
        print(f'baseline gravado em {BASELINE}')
        print(f'  protegidos: {len(new["protected"])}  data_files: {len(new["data_files"])}'
              f'  rom: {"sim" if new["rom"] else "não"}  golden: {"sim" if new["golden"] else "não"}')
    else:
        unittest.main(verbosity=2)
