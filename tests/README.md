# tests/

Testes da atualização **Layer Engine + Perfil Estendido**. Somente `unittest`
da biblioteca padrão; nenhuma dependência nova.

## Como rodar (na raiz do projeto)

    python -m unittest discover -s tests -v

Opcional, para o golden com a ROM real:

    GBA_TEST_ROM=/caminho/da/rom.gba python -m unittest discover -s tests -v

Sem a ROM o teste G4 é *ignorado* (skip), e os demais rodam normalmente.

## Etapa 0 — o que `test_protected_files.py` trava

| Id | Garante | Falha quando |
|----|---------|--------------|
| G1 | SHA-256 dos 10 `.py` existentes igual ao baseline | qualquer byte mudar (informa se foi só CRLF/LF) |
| G2 | nenhum `.py` existente referencia `gba_text_format` | alguém ligar o módulo novo ao código antigo |
| G3 | perfil `mario_luigi_ss.json` e `minha.tbl` inalterados | o arquivo mudar (ver etapa 9 abaixo) |
| G4 | `extract_entries` + `verify_table` (codec da `.tbl`, todos os slots) dão o mesmo resultado | a extração ou a verificação divergir (exige ROM CRC32 170CC574) |

Baseline gravado: 10 arquivos protegidos, 11.935 entradas, 0 problemas,
`verify_ok = true`.

## Regravar o baseline (deliberado)

    python tests/test_protected_files.py --update-baseline

Use **somente** quando a mudança do arquivo for intencional. Na etapa 9 o
perfil muda de propósito: primeiro crie a cópia `mario_luigi_ss.before.json`,
depois aplique a seção `text_format` e só então regrave o baseline. Os `.py`
existentes nunca devem exigir regravação nesta atualização.

## Convenção de evidência (vale para as próximas etapas)

Todo comando ou campo do formato de texto carrega um nível de evidência, e
**somente o parse por comprimento definido no perfil afeta o parser**:

- `observed` — medido nos dados (contagens, conjuntos de argumentos, posições);
- `hypothesis` — função inferida a partir de observação, sem teste no jogo;
- `emulator_confirmed` — verificado rodando o jogo (nenhum comando FF até agora).

`hypothesis`, `role` e `confidence` são metadados: nunca alteram o tokenizador,
a representação nem os bytes gerados.

## Etapa 9 — perfil real com `text_format`

O perfil real (`profiles/mario_luigi_ss.json`) passou a ter a seção `text_format`
(26 comandos, `message_header`, `glyph_bytes`), idêntica à do perfil de teste.
A mudança é **aditiva**: a cópia do perfil original está em
`tests/fixtures/mario_luigi_ss.before.json` (834 bytes, SHA-256 `e059504d…a424`).
`tests/test_text_format_real_profile.py` verifica o `.before`, a aditividade, a
igualdade com a fixture, a estrutura contra a SPEC §7 e o censo das fixtures, os
papéis de layout (só metadado), a carga em `FormatSpec`, `check-profile` (saída 0)
e, com ROM, o `census` com o perfil real. O baseline foi regravado **de propósito**
só para o hash do perfil (`data_files.mario_luigi_ss.json`); os 10 `.py`, a `.tbl`,
a ROM e o golden ficaram idênticos.

## Etapa 10 — `roles_of` (somente metadado)

`tests/test_text_format_roles.py` cobre `roles_of(token)` (SPEC §14.2): `()` sem papel,
`(role,)` com papel, `layout` no cabeçalho/`FF 00`/`FF 11` do perfil real, `glyph` nos
bytes de glifo, `TypeError` para entrada que não é `Token`, não mutação, e a regra de que
papel é metadado (R-EV1: não muda tokenização, visão nem validação). Sem ROM ele roda por
inteiro. O baseline **não** foi regravado: `gba_text_format.py` não é arquivo protegido.

## Atualização 1 — contrato de leitura de entradas (só testes e documentação)

`tests/test_text_format_entries_contract.py` (45 testes) cobre a leitura de `--entries` pela CLI e o
schema `gba-table-text/1` (`docs/SCHEMA_GBA_TABLE_TEXT.md`):

- arquivo de entradas, `--id` e `--limit` inválidos (saída 2) e erros de entrada que não interrompem as demais (saída 1);
- precedência de `translation_parts`, "não traduzida" e `inspect --source translation`;
- **comportamento atual, não normativo** (`CurrentBehaviorTest`, SCHEMA §6): tradução que não é texto ignorada em
  silêncio, `original_hex` vazio aceito, `id` duplicado sem aviso, `census` que lê só os originais. Se um deles
  mudar de propósito, atualize o documento e o teste juntos;
- contrato: a CLI e o `table_text_encoder` do relocator calculam os mesmos bytes (e os mesmos erros); com ROM, a CLI e o
  `_plan_entry` também (TD-06: a regra existe em três cópias);
- o documento do schema lista exatamente os campos que `build_entry` grava.

Nenhum `.py` foi alterado e o baseline **não** foi regravado. O teste da etapa 10 sobre a versão da SPEC passou
a aceitar a v1.6 (`SpecConsistencyTest`).

Resultado esperado na versão atual: **352 testes**, `OK` com `skipped=14` sem ROM (1 de permissões + 13 que
dependem dela) e `skipped=0` ou `1` com ROM.
