# GBA ROM Translator

Ferramenta em Python para **extrair, traduzir e reinserir o texto de ROMs de Game Boy Advance**, preservando os códigos de controle do jogo. O jogo de referência, e o único validado até agora, é **Mario & Luigi: Superstar Saga (Europe)**.

> **Status:** em desenvolvimento. As Etapas 0 a 10 e a Atualização 1 estão concluídas (extração guiada por tabela de ponteiros, interpretação estrutural dos comandos de texto, perfil do jogo e validação). O **Layout Engine** (quebra de linha, caixas de diálogo) ainda **não** existe e a camada de formato **ainda não está integrada** ao tradutor.

## ⚠️ ROMs não estão incluídas

Este repositório **não contém nem aceita ROMs comerciais**. Você precisa ter a sua própria cópia legal do jogo. O `.gitignore` bloqueia `*.gba` por esse motivo; mantenha assim.

ROM de referência usada nos testes:

| Item | Valor |
|---|---|
| Jogo | Mario & Luigi: Superstar Saga (Europe) (En,Fr,De,Es,It) |
| Tamanho | 16.777.216 bytes |
| CRC32 | `170CC574` |

## Requisitos

- Python 3 (testado em 3.12).
- O núcleo usa só a biblioteca padrão.
- Tradução automática (opcional): `deep-translator` para o motor `google`, ou a variável `ANTHROPIC_API_KEY` para o motor `claude` (veja `gba_translator.py`).

## Estrutura

| Caminho | Função |
|---|---|
| `gba_rom.py` | Ponto de entrada principal (modo interativo e subcomandos) |
| `gba_table_text.py` | Codec e extração/inserção guiadas por **tabela de ponteiros** |
| `gba_text_format.py` | Interpretação estrutural dos comandos `FF` do texto: tokenizador, visão `{FF_xx}`, validação original × tradução, `roles_of` e CLI somente leitura |
| `gba_relocator.py` | Relocação de texto: grava no espaço livre, atualiza ponteiros e verifica |
| `gba_extractor.py`, `gba_inserter.py`, `gba_block_repointer.py` | Caminho legado por ponteiros/RAW e repointing de blocos |
| `gba_translator.py` | Tradução automática preservando códigos de controle |
| `gba_detector.py`, `gba_lang_filter.py`, `gba_utils.py` | Detecção de regiões de diálogo, filtro de idioma e utilitários |
| `minha.tbl` | Tabela de caracteres do jogo |
| `profiles/mario_luigi_ss.json` | Perfil do jogo, incluindo a seção `text_format` (26 comandos) |
| `docs/TEXT_FORMAT_SPEC.md` | **Especificação normativa** do formato de texto (v1.6) |
| `docs/SCHEMA_GBA_TABLE_TEXT.md` | Schema `gba-table-text/1` das entradas (descritivo) |
| `docs/TECH_DEBT.md` | Dívidas técnicas conhecidas (TD-01 a TD-14) |
| `evidencias/` | Scripts de investigação e relatórios que sustentam a especificação |
| `tests/` | Suíte de testes e fixtures (veja `tests/README.md`) |
| `CONTINUIDADE.md` | Histórico, regras de trabalho e estado do projeto |

## Uso

### Subcomandos de `gba_rom.py`

```bash
python gba_rom.py                 # modo interativo
python gba_rom.py --help          # lista os subcomandos
```

Subcomandos disponíveis: `extract`, `translate`, `insert`, `block-insert`, `detect`, `expand`, `pipeline`, `lang-filter`, `extract-table` e `insert-table`. Use `python gba_rom.py <subcomando> --help` para ver as opções de cada um.

### CLI do formato de texto (somente leitura)

O `gba_text_format.py` tem uma CLI própria que **não altera** ROM nem arquivos:

```bash
# valida a seção text_format do perfil
python gba_text_format.py check-profile --profile profiles/mario_luigi_ss.json --tbl minha.tbl

# mostra os tokens de uma mensagem (hex do corpo)
python gba_text_format.py inspect --profile profiles/mario_luigi_ss.json --tbl minha.tbl \
    --hex "16 05 FF 0B 01 48 69"

# valida traduções contra os originais
python gba_text_format.py validate --profile profiles/mario_luigi_ss.json --tbl minha.tbl --entries entradas.json

# censo dos comandos nas mensagens extraídas
python gba_text_format.py census --profile profiles/mario_luigi_ss.json --tbl minha.tbl --entries entradas.json
```

Os formatos e códigos de saída estão em `docs/TEXT_FORMAT_SPEC.md` §14.1.

> `--entries` só lê e valida a **tradução** das entradas. Uma entrada sem achados na CLI **não** está, por isso, apta para inserção (a CLI não confere ROM, ponteiros nem `check_tags`). O formato do arquivo e os comportamentos atuais estão em `docs/SCHEMA_GBA_TABLE_TEXT.md`.

## Testes

```bash
# sem ROM (testes que dependem dela são ignorados)
python -m unittest discover -s tests

# com ROM
GBA_TEST_ROM=/caminho/para/sua.rom.gba python -m unittest discover -s tests
```

No PowerShell: `$env:GBA_TEST_ROM="C:\caminho\sua.gba"` antes do comando.

Resultado esperado na versão atual: **352 testes**, `OK` com `skipped=14` sem ROM e `skipped=0` ou `1` com ROM (o teste de permissões é ignorado quando se roda como root).

Os testes `test_protected_files` travam, por hash, os arquivos legados, a `.tbl` e o perfil. Se você alterar um deles de propósito, leia `tests/README.md` antes de regravar a linha de base.

> **Fins de linha:** o projeto mistura CRLF e LF (TD-08) e os testes conferem hashes. Mantenha o `.gitattributes` com `* -text` e `core.autocrlf false`, para o Git não reescrever os arquivos.

## Como o texto é tratado

```
ROM → gba_table_text → gba_text_format → (gba_layout) → gba_relocator → ROM
```

- Cada mensagem tem um cabeçalho de 2 bytes, o corpo e o terminador `FF 0A 00`.
- Os comandos `FF xx` são preservados como `{FF_xx}` e **não devem ser traduzidos**.
- A validação confere que a tradução mantém os comandos do original (erros V-E*) e avisa sobre diferenças suspeitas (avisos V-W*).
- Os papéis dos comandos (`layout`, `glyph`) são **só metadados** e nunca alteram bytes.
- `gba_layout` é futuro e ainda não foi criado.

A função de cada comando está documentada com seu **nível de evidência**: `observed` (medido na ROM), `hypothesis` (inferência sem teste no jogo) ou `emulator_confirmed` (testado no jogo; nenhum ainda). Hipóteses nunca viram regra do parser.

## Roadmap

- Layout Engine (`gba_layout.py`): quebra de linha, páginas e limites de caixa.
- Integração do `gba_text_format.py` com o tradutor, o relocator e o `gba_rom.py`.
- Teste em emulador de `FF 35` e dos demais comandos sem função confirmada.
- Decisões pendentes da CLI e da API de validação de entradas (`validate_entry`).
- Redução das dívidas técnicas em `docs/TECH_DEBT.md`.

## Contribuindo

Leia `CONTINUIDADE.md`, `docs/TEXT_FORMAT_SPEC.md` e `docs/SCHEMA_GBA_TABLE_TEXT.md` antes de propor mudanças. Princípios do projeto: mudanças aditivas, nenhuma alteração em arquivos protegidos sem aprovação, hipóteses nunca como regra, e testes separando o que depende da ROM do que não depende.

## Licença

Defina aqui a licença do projeto (por exemplo MIT). Enquanto não houver um arquivo `LICENSE`, o código fica com todos os direitos reservados ao autor.

## Aviso legal

Este é um projeto de fã, sem vínculo com Nintendo, AlphaDream ou outros detentores de direitos. Não distribua ROMs originais nem ROMs traduzidas completas; se publicar uma tradução, use patches (IPS/BPS) que contenham apenas as diferenças.
