# Schema `gba-table-text/1` (documento descritivo)

| | |
|---|---|
| Natureza | **Descritivo.** Registra o formato como o código atual o produz e lê. **Não** cria nem altera o formato (SPEC §6.1, §12 e §14.1: "o formato `gba-table-text/1` não muda"). |
| Fonte da verdade | O código: `gba_table_text.py` (`SCHEMA`, `build_entry`, `_plan_entry`, `insert_entries`), `gba_relocator.py` (`table_text_encoder`), `gba_translator.py` e a CLI de `gba_text_format.py`. Em divergência entre este texto e o código, vale o código e este documento deve ser corrigido. |
| Versão | Atualização 1 (a partir do estado da etapa 10; SPEC v1.6) |
| Fora do escopo | Reformulação do fluxo de tradução por IA; qualquer mudança nos módulos legados protegidos. |

Este arquivo tem duas partes: o que é **contrato** (§1 a §5) e o que é apenas **comportamento atual** que
diverge entre os módulos (§6). Só a primeira parte deve ser tratada como regra; a segunda existe para não ser
congelada por engano.

## 1. Visão geral

`extract-table` (`gba_table_text.extract_entries`) grava um **arquivo JSON que é uma lista de objetos**; cada
objeto é uma **mensagem** (uma por par slot × destino, na ordem da primeira aparição na tabela de ponteiros). O
tradutor preenche `translation`; `insert-table` e o `Relocator` leem a lista e relocam as mensagens.

```
ROM → extract-table → [entradas.json] → (tradução) → insert-table / Relocator → ROM
                            ↑
                  gba_text_format (CLI) só LÊ este arquivo
```

## 2. Campos

Campos gravados por `build_entry` na extração:

| Campo | Tipo | Significado | Quem escreve | Quem lê |
|---|---|---|---|---|
| `schema` | texto | literal `"gba-table-text/1"`; comparado **literalmente** | extração | `_plan_entry`, relocator, tradutor, CLI |
| `id` | texto | `"<slot>:<destino em 8 hex>"` (ex.: `English:00A1B2C0`); único por slot × destino na extração | extração | relatórios, CLI (`--id`) |
| `slot` | texto | nome do slot (idioma) no perfil | extração | `_plan_entry` |
| `records` | lista de inteiros | registros da tabela de ponteiros que apontam para este destino | extração | informativo |
| `offset_hex` | texto | `"0x%08X"`: endereço (no arquivo) da mensagem | extração | `_plan_entry`, relocator |
| `ptr_locations` | lista de textos | `"0x%08X"` de cada ponteiro a atualizar | extração | `_plan_entry`, relocator |
| `terminator_hex` | texto | terminador do perfil, em hex maiúsculo; **informativo** (SPEC §4.1) | extração | CLI (ignora) |
| `raw_size` | inteiro | `len(corpo) + len(terminador)` | extração | informativo |
| `original_hex` | texto | **corpo** da mensagem em hex maiúsculo, **sem** o terminador (SPEC §4.1) | extração | `_plan_entry`, relocator, CLI |
| `parts` | lista de partes | decodificação sem perda do corpo (§3) | extração | `_plan_entry`, `check_tags` |
| `original_text` | texto | `parts` em texto canônico `{XX}` (§4) | extração | tradutor |
| `tamanho` | inteiro | nº de caracteres das partes `text` (não conta bytes `raw`) | extração | informativo |
| `translation` | texto | tradução em texto canônico `{XX}` (§4); vazio na extração | extração (vazio), **tradutor** | `_plan_entry`, relocator, CLI |

Campos **opcionais**, não gravados pela extração:

| Campo | Tipo | Significado | Quem escreve | Quem lê |
|---|---|---|---|---|
| `translation_parts` | lista de partes | tradução já em partes (§3). **Nenhum código do projeto o produz**; só aparece se a pessoa ou uma ferramenta externa o grava | ninguém no projeto | `_plan_entry`, relocator, CLI |
| `status`, `status_detail` | texto | resultado da inserção, gravado de volta no JSON por `insert_entries` e pelo `Relocator` (ex.: `error`, `untranslated`, `noop`, `not_applied`) | `insert-table` / Relocator | informativo |

A CLI de `gba_text_format.py` **nunca grava** no arquivo.

## 3. Partes (`parts` e `translation_parts`)

Uma parte é um objeto com `type`:

- `{"type": "text", "value": "<caracteres>"}`: cada caractere precisa existir na `.tbl`;
- `{"type": "raw", "hex": "<bytes em hex>"}`: bytes sem texto, escritos literalmente (comandos `FF`, cabeçalho, etc.).

`Codec.encode_parts` junta as partes em bytes. Tipo desconhecido, `raw` sem `hex` válido ou caractere fora da
tabela é erro de codec. `Codec.decode(bytes)` gera partes e `Codec.encode_parts(decode(b)) == b` (sem perda).

## 4. Texto canônico (`translation`, `original_text`)

- Caracteres da `.tbl` aparecem como são; qualquer byte sem caractere vira `{XX}` (hex maiúsculo de 1 byte).
- Bytes `raw` consecutivos viram `{XX}{YY}…`.
- **A visão `{FF_xx}` da SPEC §6.1 não é aceita aqui.** A visão não é persistida; `{FF_0B_01}` em `translation`
  é recusado como tradução inválida. Ela só existe nas opções explícitas da CLI (`--view`, `--original-view`,
  `--translated-view`).
- `Codec.parse_text` converte o texto em partes; `Codec.encode_text` em bytes.

## 5. Regras de tradução (contrato)

1. **Tradução em bytes.** Se `translation_parts` é não vazio, ele **tem precedência**; senão usa-se `translation`
   (texto canônico).
2. **Divergência é erro.** Se os dois estão presentes e geram bytes diferentes, a entrada é recusada com
   `'translation' e 'translation_parts' divergem` (TD-06). Na CLI o código é `entrada_traducao_divergente`.
3. **Sem tradução.** Sem `translation_parts` (vazio/ausente) **e** com `translation` vazio, a entrada é
   "não traduzida": nada é gravado e a CLI não aponta achado.
4. **Corpo sem terminador.** A tradução em bytes é o corpo, sem o terminador. Terminador dentro do corpo é erro
   na inserção (`a tradução contém o terminador dentro da mensagem`) e V-E1 na validação (SPEC §11).
5. **Tags/comandos.** A inserção exige que os comandos `{XX}` da tradução sejam compatíveis com os do original
   (`check_tags`); a validação estrutural fina é a da SPEC §11 (V-E1, V-E2, V-W1, V-W2).

## 6. Comportamentos atuais que divergem entre módulos (NÃO são contrato)

Registrados como observados em código e em testes (`tests/test_text_format_entries_contract.py`). Podem ser
unificados no futuro, só com decisão e, no caso dos módulos protegidos, com o baseline regravado de propósito.

| # | Comportamento | Onde | Consequência |
|---|---|---|---|
| 1 | "Tradução vazia" tem **três definições**: `!= ''` (`_plan_entry`, CLI), `or ''` (`table_text_encoder`) e `.strip()` vazio (`gba_translator`, `legacy_encoder`) | `gba_table_text.py:778-781`, `gba_relocator.py:273,286`, `gba_translator.py:322,336` | `translation` só com espaços é "traduzida" na CLI e no `_plan_entry`, mas "vazia" para o tradutor |
| 2 | `translation` que **não é texto** (ex.: `5`) é tratado como não traduzido, **em silêncio**, na CLI e no `_plan_entry` (saída 0) | CLI `_entry_translation`; `_plan_entry` | tradução ignorada sem aviso. O mesmo vale para `translation_parts` "falso" (`0`, `[]`, `""`) |
| 3 | `original_hex` **vazio** é aceito pela CLI em `inspect` e `census` (saída 0); `validate` acusa V-E1 | CLI | mensagem sem cabeçalho entra no censo |
| 4 | **`id` duplicado** é processado sem aviso; com `--id`, a primeira ocorrência vence | CLI `_cli_pick` | rótulos ambíguos no relatório |
| 5 | Entrada **sem `id`** recebe o rótulo `#<posição>` | CLI | só afeta a exibição |
| 6 | A CLI **não confere** `slot`, `offset_hex`, `ptr_locations`, `parts` × `original_hex` nem a ROM; o `_plan_entry` confere | CLI × `_plan_entry` | "OK" na CLI **não** significa "inserível" |
| 7 | A CLI **não aplica** `check_tags`; o relocator e o `_plan_entry` aplicam | CLI × relocator | tradução sem erro na CLI pode ser recusada na inserção por comando incompatível |
| 8 | `census` lê **só os originais**; tradução quebrada não aparece nele | CLI | use `validate` para traduções |
| 9 | A regra "`translation_parts` tem precedência" existe em **três cópias** (`gba_table_text.py`, `gba_relocator.py` e a CLI) | ver TD-06 e TD-01 | risco de deriva; um teste de contrato compara as cópias |
| 10 | O tradutor só escreve `translation` (nunca limpa `translation_parts`) e usa `.strip()` sobre `translation`, que (pela leitura do código; **não executado**) falha se o valor não for texto | `gba_translator.py:322,336,359` | retraduzir um JSON que já tinha `translation_parts` leva à divergência da regra 2 (TD-06) |

## 7. Referências cruzadas

- SPEC `docs/TEXT_FORMAT_SPEC.md`: §4.1 (corpo × terminador), §6.1 (visão), §11 (validação), §14.1 (CLI).
- `docs/TECH_DEBT.md`: TD-01 (duas rotas de relocação), TD-06 (precedência), TD-14 (definições de "vazio").
- Testes: `tests/test_text_format_entries_contract.py` (comportamento atual e contrato CLI × relocator × `_plan_entry`).
