# Dívidas técnicas conhecidas

| Campo | Valor |
|---|---|
| Status | Documento vivo; criado na etapa 1 da atualização **Layer Engine + Perfil Estendido** |
| Regra desta atualização | **Nenhum item abaixo é corrigido agora.** Todos são só documentados |
| Fonte | Leitura dos arquivos do projeto (linhas citadas como `arquivo:linha` na versão enviada, hashes em `tests/baseline_hashes.json`) e das investigações em `rel_*.txt` |

Como ler: **Evidência** diz onde o fato foi verificado; **Impacto** é o risco real;
**Ação futura** é só uma sugestão para uma atualização própria, sempre com aprovação.

| Id | Resumo | Prioridade |
|---|---|---|
| TD-01 | Duas rotas de relocação para `gba-table-text/1` (`tt.insert_entries` × `Relocator`) | Alta |
| TD-02 | Defaults específicos do M&L, errados, em `block-insert` / `gba_block_repointer.py` | Alta |
| TD-03 | Tradutor expõe o opcode de `FF X` como texto traduzível | Alta |
| TD-04 | `check_tags` depende da partição do `Codec` | Média |
| TD-05 | Tradutor acoplado ao provedor de IA (→ *Translation Provider System*) | Média |
| TD-06 | `translation_parts` tem precedência sobre `translation` | Baixa |
| TD-07 | Comentários da `.tbl` contradizem os dados | Média |
| TD-08 | Fim de linha misto (CRLF × LF) | Baixa |
| TD-09 | Perfil do M&L não referencia a `.tbl` | Baixa |
| TD-10 | CLI do `text_format` fora do `gba_rom.py` | Baixa |
| TD-11 | Poucos testes unitários do código legado (o `text_format` está coberto) | Média |
| TD-12 | Pendências que bloqueiam o Layout Engine | — |
| TD-13 | `gba_block_repointer.py` é legado e **não normativo** para a nova arquitetura | Alta |
| TD-14 | Definições divergentes de "tradução vazia" e do tipo de `translation` entre os módulos | Baixa |

---

## TD-01 — Duas rotas de relocação para `gba-table-text/1`

**Descrição.** O formato novo tem dois caminhos de gravação independentes:

- `tt.insert_entries` (`gba_table_text.py:847`), usado pelo subcomando `insert-table` (`gba_rom.py:401`);
- `Relocator` / `relocate_entries` (`gba_relocator.py:316`), com CLI próprio. Foi validado em ROM real (um diálogo traduzido, relocado, ponteiro atualizado, jogo leu o texto).

**Evidência (diferenças verificadas).**

| Aspecto | `gba_table_text.py` | `gba_relocator.py` |
|---|---|---|
| início da alocação | `choose_alloc_start` (`:716`): início da cauda `0xFF` (sem folga) se ≥ 64 bytes, senão fim da ROM | `default_alloc_start` (`:118`): igual, mais `TAIL_GUARD = 16` |
| `read_pointer` ponteiro inválido | devolve `None` (`:446`) | levanta `ValueError` (`:78`) |
| `align_up` | `:712` | `:100` (cópia) |
| base de ponteiro | `GBA_BASE` (`:45`) | `GBA_ROM_BASE` importado de `gba_utils.py:20` |
| `MIN_FREE_RUN` | `:50` | `:45` (cópia) |

Ambos chamam `check_tags` (`gba_table_text.py:833`; `gba_relocator.py:282,297`).

**Impacto.** A mesma tradução pode cair em offsets diferentes conforme a rota. Qualquer correção tem de ser feita em dois lugares.

**Por que não agora.** O relocator está funcionando em ROM real e deve permanecer intacto.

**Ação futura.** Escolher a rota oficial; fazer `insert-table` delegar ao `Relocator` (o encoder é injetável); unificar constantes e `read_pointer`; testes de equivalência entre rotas.

---

## TD-02 — Defaults do Mario & Luigi, incorretos, em código legado

**Descrição.** O caminho legado de "blocos" tem valores de jogo embutidos que **não valem** para este jogo:

- `--table-start` padrão `0x4E8B44` (`gba_rom.py:281`; `gba_block_repointer.py:19`);
- terminador padrão `00` (`gba_block_repointer.py:22`; `gba_rom.py:77,246`);
- `encode_string` acrescenta **1 byte** de terminador e converte caracteres sem mapeamento em `?` (`gba_block_repointer.py:43-66`), o que não representa o terminador de 3 bytes `FF 0A 00` e perde informação.

**Evidência.** `rel_comparar.txt`: em `0x4E8B44` há **texto**, não tabela (0 de 10 ponteiros válidos). A tabela real está em `0x4EA614` (stride `0x14`, 5 slots) e o terminador é `FF 0A 00` (`mario_luigi_ss.json`).

**Impacto.** O caminho `block-insert` com esses defaults não é válido para este jogo. O perfil + `Relocator` é o caminho correto. Também contraria a regra do projeto de não ter lógica específica de jogo no código (o perfil diz isso explicitamente).

**Ação futura.** Remover ou neutralizar os defaults específicos do jogo e/ou avisar no `--help`. Nenhuma alteração agora.

Ver também **TD-13** (status normativo do `gba_block_repointer.py`).

---

## TD-03 — O tradutor expõe o opcode de `FF X` como texto

**Descrição.** O `Codec` particiona por mapeamento de byte; quando `X` é imprimível, o opcode vira texto (`{FF}nPlease do`, `{FF}5Voulez`). O tradutor protege só sequências contíguas `{XX}` (`_TAG_PATTERNS`, `gba_translator.py:105-114`), então o opcode fica misturado ao texto traduzível.

**Evidência.** 28.534 dos 94.162 comandos (30,3%) têm `X` imprimível (`rel_comandos_ff.txt`, §2). `_tags_compatible` (`gba_translator.py:143`) e `check_tags` só comparam `{XX}`/raw, então um opcode alterado **não é detectado**. Os nomes novos `{FF_xx}` também não estão em `_TAG_PATTERNS`.

**Impacto.** Risco de a IA alterar, juntar ou remover o caractere do opcode sem que nenhuma checagem perceba.

**Mitigação planejada nesta atualização.** Validador no domínio de bytes (etapa 7) para detectar a corrupção **depois** da tradução. O tradutor em si não muda.

**Ação futura.** O tradutor passar a trabalhar sobre a visão `{FF_xx}` (adicionando o padrão de proteção correspondente), numa atualização separada e aprovada.

---

## TD-04 — `check_tags` depende da partição do `Codec`

**Descrição.** `check_tags` compara `Codec.raw_runs` (`gba_table_text.py:395`). Como a partição muda conforme o mapeamento da `.tbl` (TD-03), o resultado também muda para os mesmos bytes. Reagrupamentos são aceitos com aviso. A decomposição (`decompose`) é recursiva com retrocesso; **não foi medido** o custo em runs longos e não há evidência de problema.

**Impacto.** Falsos negativos em opcodes imprimíveis; comportamento não portável entre `.tbl` diferentes.

**Ação futura.** Usar a validação por bytes do `text_format` como verificação complementar, depois como principal.

---

## TD-05 — Tradutor acoplado ao provedor de IA

**Descrição / evidência.**

- `translate_one` decide por `if engine == 'claude' … else google` (`gba_translator.py:246-255`);
- modelo fixo `'claude-sonnet-4-20250514'` (`gba_translator.py:234`);
- flags `GOOGLE_OK` / `CLAUDE_OK` (`:89-97`);
- criação do cliente duplicada em `gba_translator.py` (`main`, `:411-420`) e em `gba_rom.py:218`;
- `choices=['google','claude']` em três lugares (`gba_translator.py:396`; `gba_rom.py:722,776`).

`_protect` / `_restore` e o prompt são independentes do provedor e podem ser reaproveitados.

**Impacto.** Adicionar Gemini, Qwen, GLM ou DeepSeek exigiria novos `elif` em vários pontos.

**Ação futura (já planejada).** *Translation Provider System*: interface comum `Provider.translate(...)` com registro por nome (`google`, `claude`, depois os outros). **Não implementar nesta atualização.**

---

## TD-06 — `translation_parts` tem precedência sobre `translation`

**Descrição.** Se uma entrada tem `translation_parts` **e** `translation` e os dois divergem, a inserção recusa com erro `'translation' e 'translation_parts' divergem` (`gba_table_text.py:778-825`; `gba_relocator.py:285-296`).

**Impacto.** Comportamento seguro (recusa em vez de gravar errado), mas pode surpreender ao retraduzir um JSON que já tinha `translation_parts` de uma rodada anterior.

**Ação futura.** Documentar no fluxo de tradução ou limpar `translation_parts` ao retraduzir.

**Situação (Atualização 1).** Dois fatos novos, só registrados: (1) nenhum código do projeto **produz** `translation_parts` (a extração grava só `translation`, vazio, e o tradutor só escreve `translation` e nunca limpa as partes); ele só é **lido**, pelo `_plan_entry`, pelo relocator e pela CLI; (2) a regra de precedência existe agora em **três cópias** (`gba_table_text.py:778-825`, `gba_relocator.py:285-296` e a CLI de `gba_text_format.py`), o que amplia o risco de deriva descrito em TD-01. Um teste de contrato (`tests/test_text_format_entries_contract.py`) compara as três e falha se divergirem. Unificar exigiria mexer em módulos protegidos e regravar o baseline, então segue **só documentado**. Descrição do schema: `docs/SCHEMA_GBA_TABLE_TEXT.md`.

---

## TD-07 — Comentários da `.tbl` contradizem os dados

**Descrição.** `minha.tbl` traz comentários sobre `FF` que são hipóteses do projeto. Divergências medidas (detalhe em `TEXT_FORMAT_SPEC.md` §9.2): `FF 0C` como "separador de bloco"; `FF 0D 02` como azul (nunca ocorre); `82`/`97`/`B4` como "marcadores entre mensagens". Além disso, `AD=` mapeia o byte `AD` para U+00AD (hífen suave, invisível no editor), em `minha.tbl:151`.

**Impacto.** Leitores futuros podem tomar hipótese por fato. **Não afeta** o parser: as linhas `FF…` não viram texto (chave > `0xFF` é tratada como raw pelo `Codec`; chaves com `??` são descartadas).

**Ação futura.** Corrigir os comentários em etapa própria, com aprovação (esta atualização não altera a `.tbl`).

---

## TD-08 — Fim de linha misto

**Descrição.** 8 arquivos em CRLF (`gba_block_repointer`, `gba_detector`, `gba_extractor`, `gba_inserter`, `gba_lang_filter`, `gba_rom`, `gba_translator`, `gba_utils`) e 2 em LF (`gba_relocator`, `gba_table_text`).

**Impacto.** Diffs ruidosos e hashes sensíveis (o teste G1 informa quando só o fim de linha mudou).

**Ação futura.** Normalizar numa etapa dedicada, regravando o baseline de propósito.

---

## TD-09 — Perfil do M&L não referencia a `.tbl`

**Descrição.** `mario_luigi_ss.json` tem `"encoding": {"tbl": null}`. A `.tbl` é passada separadamente por `--tbl` (`gba_table_text.py:186` lê `encoding` do perfil).

**Impacto.** Reprodutibilidade depende de lembrar a flag; extrair com e sem `.tbl` produz partições diferentes (TD-03).

**Ação futura.** Decidir se o perfil deve apontar para a `.tbl` (exige alterar o perfil: não agora).

---

## TD-10 — CLI do `text_format` fora do `gba_rom.py`

**Descrição.** Por decisão desta atualização, a CLI do `gba_text_format.py` é independente e somente leitura. Uma integração centralizada no `gba_rom.py` fica como tarefa futura.

**Situação (etapa 10).** A CLI **existe e está implementada** em `gba_text_format.py` (etapa 8; SPEC §14.1: `check-profile`, `inspect`, `validate`, `census`) e é testada, inclusive contra o perfil real (etapa 9). O que continua pendente é só a integração central no `gba_rom.py`; nada nele foi alterado.

**Ação futura.** Subcomando em `gba_rom.py` (e rota de inserção com o `Relocator`) numa atualização própria.

---

## TD-11 — Poucos testes unitários do código legado

**Descrição.** Não foram fornecidos testes existentes; o que havia eram os scripts `investigar_*`. A etapa 0 criou a trava (G1–G4) e o golden da extração/verificação, mas não há cobertura unitária de `Codec`, `Relocator`, tradutor ou `insert_entries`.

**Situação (etapa 10).** O código **novo** (`gba_text_format.py`, o perfil estendido e `roles_of`) tem suíte própria em `tests/` (ver `tests/README.md`). O código legado segue só com a trava G1–G4 e o golden; a cobertura unitária dele continua pendente, por isso o título foi ajustado de "Sem testes…" para "Poucos testes…".

**Ação futura.** Ampliar a cobertura por módulo, sem alterar o código existente.

---

## TD-12 — Pendências que bloqueiam o Layout Engine

Não são defeitos, e sim conhecimento que falta. **Nada disto é implementado nesta atualização** (apenas os papéis `layout` ficam registrados como metadado).

- **Significado do cabeçalho de 2 bytes** (hipótese H9). Observado: correlação +0,930 (1º byte × maior linha) e +0,791 (2º byte × linhas da 1ª página). A maior linha mede ≈ 1,4× o 1º byte nos exemplos de valor alto, de modo que o 1º byte **não** é contagem de caracteres. A fonte é proporcional e a tabela de larguras de glifo é desconhecida.
- **Funções de `FF 00` e `FF 11 pp`** (H1, H2): ainda `hypothesis`, sem teste em emulador.
- **`FF 35`** (H10): dependente de idioma (100% nos 4 idiomas não-English; 5% no English), função desconhecida e relevante para o slot alvo English.
- **Teste em emulador** necessário para promover qualquer item a `emulator_confirmed`.

---

## TD-13 — `gba_block_repointer.py` é legado e não normativo

**Descrição.** `gba_block_repointer.py` é uma implementação **legada** de repointing por blocos de diálogo (cabeçalho do arquivo: lê a tabela de ponteiros, agrupa strings por bloco, serializa o bloco, grava no lugar ou em espaço livre e atualiza o ponteiro). É chamado por `gba_rom.py:289` (`block-insert`). Ele permanece no projeto como **parte do histórico/legado**, documentado e **inalterado**.

**Decisão (vale para esta atualização e as seguintes).** As regras do `gba_block_repointer.py` **não devem ser reutilizadas automaticamente** por `gba_text_format.py`, por `gba_layout.py` nem pelo novo fluxo de inserção. Isso inclui, sem se limitar a:

- o terminador de **1 byte** (`encode_string` acrescenta um único byte; `--terminator` padrão `00`);
- a substituição de caracteres sem mapeamento por `?` (`0x3F`) e o tratamento próprio do código `0x0A`;
- os defaults do Mario & Luigi (`--table-start 0x4E8B44`, `--table-stride 20`, `--slot-index 0`), já mostrados como inválidos para este jogo (TD-02);
- a lógica de agrupar por blocos/intervalos (`group_strings_by_block`, `get_gaps`, `serialize_block`) e a escolha de espaço livre (`find_free_space`).

**Fontes normativas** para o Layer Engine, em ordem:

1. a **especificação congelada** (`docs/TEXT_FORMAT_SPEC.md`);
2. as **evidências obtidas da ROM** (`investigar_comandos_ff.py` → `rel_comandos_ff.*`, e os demais `rel_*.txt`/`censo_codec.txt`);
3. o **perfil** do jogo (`mario_luigi_ss.json`) para dados específicos do jogo;
4. o **`gba_relocator.py`**, que continua responsável pela relocação genérica (alocar, mover, atualizar ponteiros, validar a escrita).

**Como o arquivo aparece nas investigações (para evitar confusão).**

- Ele foi **lido** na auditoria para mapear o estado do projeto e para identificar os defaults incorretos (TD-02).
- `investigar_tabelas.py:28` usa o default do repointer (`0x4E8B44`) apenas como **hipótese A a ser comparada** com a tabela real (`rel_comparar.txt`).
- `investigar_comandos_ff.py` (a investigação que fundamenta a especificação) **não** importa nem usa o `gba_block_repointer.py`: lê só via `gba_table_text`. Nenhum número ou regra da especificação foi derivado dele.

**Impacto.** Sem esta separação explícita, uma reutilização "por conveniência" (por exemplo, do `encode_string` ou dos defaults) reintroduziria regras incompatíveis com o formato real (terminador de 3 bytes, perda por `?`).

**Ação futura.** Decidir, numa atualização própria, se o `block-insert` e o `gba_block_repointer.py` são aposentados, isolados num diretório `legacy/` ou mantidos com um aviso explícito no `--help`. Nenhuma alteração agora.

---

## TD-14 — Definições divergentes de "tradução vazia" e do tipo de `translation`

**Descrição.** Os módulos não concordam sobre o que é uma `translation` vazia nem sobre o que fazer quando ela não é texto:

- `_plan_entry` (`gba_table_text.py:778-781`) e a CLI: só `str` não vazia (`!= ''`) conta como tradução; qualquer outro valor (`5`, `[]`, `None`) é tratado como "não traduzida", **sem erro**; `translation` só com espaços **conta** como traduzida.
- `table_text_encoder` (`gba_relocator.py:286`): `translation or ''`; um valor verdadeiro que não é texto (por exemplo `5`) não é tratado como "não traduzida" e, pela leitura do código, falha ao ser convertido (não executado).
- `legacy_encoder` (`gba_relocator.py:273`) e o tradutor (`gba_translator.py:322,336`): usam `.strip()`, então um texto só com espaços é "vazio"; e `translation` que não é texto falha em `.strip()` (pela leitura do código; não executado).

**Evidência.** Leitura dos arquivos acima e sondas da CLI da Atualização 1, fixadas em `tests/test_text_format_entries_contract.py` (`CurrentBehaviorTest`).

**Impacto.** Baixo hoje: o extrator sempre grava `translation` como texto (vazio), e o tradutor grava texto. O risco aparece em JSONs editados à mão ou por outras ferramentas, em que uma tradução de tipo errado pode ser ignorada em silêncio pela CLI e pelo `_plan_entry`.

**Ação futura.** Numa atualização própria e com aprovação: decidir uma definição única (por exemplo, tipo errado = erro da entrada) e aplicá-la, o que mexe em módulos protegidos e exige regravar o baseline de propósito. Nenhuma alteração agora. Registrado em `docs/SCHEMA_GBA_TABLE_TEXT.md` §6.
