# Continuidade do projeto — Tradutor automático de ROMs de GBA

> Pacote gerado ao final da **Atualização 1** (consolidação do trabalho até a Etapa 10: documentação e testes; **nenhum código foi alterado**). Leia este arquivo inteiro antes de qualquer ação.
> Idioma de trabalho: **português**. Tudo abaixo foi **executado e verificado** no chat anterior,
> salvo onde estiver escrito "não verificado" ou "pendente".

## 1. Como retomar (protocolo de início — SOMENTE LEITURA)

1. **Não modifique nada** na pasta descompactada. Trabalhe sempre numa **cópia temporária** (rodar testes cria `tests/__pycache__`).
2. Verifique a integridade: dentro da pasta `gba_text_projeto/`, rode `sha256sum -c MANIFEST.sha256`. Deve dar tudo `OK`.
3. Rode a suíte numa cópia: `cp -r gba_text_projeto /tmp/p && cd /tmp/p && python3 -m unittest discover -s tests`.
   Esperado **sem ROM**: 352 testes, `OK (skipped=14)` — ver §6. Com a ROM o esperado é `OK (skipped=0 ou 1)`.
4. Leia, nesta ordem: este arquivo → `docs/TEXT_FORMAT_SPEC.md` (v1.6, a fonte normativa) → `docs/SCHEMA_GBA_TABLE_TEXT.md` (schema das entradas, descritivo) → `docs/TECH_DEBT.md` → `tests/README.md`.
5. **Apresente ao usuário** um resumo curto do que entendeu e **espere a aprovação** antes de iniciar qualquer tarefa de §9.
6. **A ROM comercial NÃO está no pacote.** Peça ao usuário (jogo: Mario & Luigi: Superstar Saga, Europe, 16.777.216 bytes,
   CRC32 `170CC574`) e aponte `GBA_TEST_ROM=/caminho/rom.gba` (ou coloque em `roms/` na raiz). Sem ela, 13 testes ficam "ignorados" (e 1 de permissões, se rodar como root).

## 2. Regras de colaboração do usuário (valem sempre)

- **Parar e apresentar resultados antes de cada etapa**; só seguir após aprovação explícita.
- **Ambiguidade ou conflito entre SPEC e fixtures → relatar ANTES de decidir.** Não inventar semântica para preencher lacunas.
- **Hipótese nunca vira regra de parser.** Níveis de evidência: `observed` (medido na ROM) · `hypothesis` (inferência, sem teste no jogo) ·
  `emulator_confirmed` (testado rodando o jogo; **nenhum comando FF tem isso ainda**).
- **Não alterar**: os 10 `.py` legados, `minha.tbl`, o perfil real `profiles/mario_luigi_ss.json` (alterado **só** na Etapa 9, aprovada, com cópia `tests/fixtures/mario_luigi_ss.before.json`; hoje protegido de novo, com o baseline regravado),
  `gba_relocator.py` (funciona em ROM real), `gba_table_text.py` (codec). Não integrar `gba_text_format.py` ao tradutor, ao layout, ao relocator
  nem ao `gba_rom.py` sem aprovação. Não implementar o Layout Engine ainda.
- Ao relatar testes: **separar o que rodou sem ROM do que depende da ROM**; nunca dizer que testou algo que só foi planejado;
  informar também falhas e erros próprios (houve vários, todos corrigidos antes do resultado final).
- **Nunca incluir ROMs comerciais** em pacotes/entregas.

## 3. Arquitetura

```
ROM
 ↓
gba_table_text.py   codec lossless: bytes ⇄ partes {text|raw} ⇄ texto "{XX}"        (existente, INTOCADO)
 ↓
gba_text_format.py  interpretação estrutural dos comandos FF; SOMENTE LEITURA         (NOVO, etapas 4–8)
 ↓
gba_layout.py       quebra de linha/páginas/caixas                                    (FUTURO, não existe)
 ↓
gba_relocator.py    alocar, mover, atualizar ponteiros, validar escrita (genérico)    (existente, INTOCADO, testado em ROM real)
 ↓
ROM modificada
```

| Arquivo | Papel | Status |
|---|---|---|
| `gba_table_text.py` | `Codec`, `Profile`, `Table`, `extract_entries`, `verify_table`, `check_tags`, `insert_entries` | protegido |
| `gba_relocator.py` | relocação genérica (`Relocator`, `relocate_entries`) | protegido; **não conhece regras de jogo** |
| `gba_rom.py`, `gba_translator.py`, `gba_extractor.py`, `gba_inserter.py`, `gba_detector.py`, `gba_lang_filter.py`, `gba_utils.py` | pipeline antigo / CLI central / tradução (Google, Claude) | protegidos |
| `gba_block_repointer.py` | repointing **legado**; **não normativo** (TD-13): suas regras não podem ser reutilizadas | protegido |
| `gba_text_format.py` (1.647 linhas) | API + CLI do formato de texto (inclui `roles_of`, etapa 10) | **novo** (única fonte de código novo) |
| `profiles/mario_luigi_ss.json` | perfil do jogo (tabela `0x4EA614`, stride `0x14`, 5 slots, terminador `FF0A00`, `target_slot` English) + seção `text_format` (26 comandos) | protegido (`text_format` gravado na Etapa 9) |
| `minha.tbl` | tabela de caracteres (comentários sobre `FF` são **hipóteses**, TD-07) | protegido |
| `docs/TEXT_FORMAT_SPEC.md` | **especificação normativa v1.6** | novo |
| `docs/SCHEMA_GBA_TABLE_TEXT.md` | schema `gba-table-text/1`, **descritivo** (contrato × comportamentos atuais) | novo (Atualização 1) |
| `docs/TECH_DEBT.md` | dívidas TD-01 … TD-14 (só documentadas) | novo |
| `tests/` | 10 arquivos de teste, baseline, fixtures (inclui `mario_luigi_ss.before.json`), oráculo | novo |
| `evidencias/` | relatórios e scripts das investigações na ROM (`rel_comandos_ff.*` é o mais importante) | referência |

**`gba_text_format.py` — API principal** (módulo só com biblioteca padrão; não importa o projeto):
- Tipos: `EvidenceLevel`, `Structure`, `Preservation`, `TokenKind`, `Token`, `Issue`, `Report`, `CommandSpec`, `MessageHeaderSpec`, `FormatSpec`, `Codes`.
- Perfil: `FormatSpec.from_profile(...)`, `from_profile_file(...)`, `validate_format_section(...)`.
- Tokenizador: `tokenize(data, spec, dec)`, `tokenize_parts(parts, spec, codec)`; papéis: `roles_of(token) -> tuple[str, ...]` (consulta pura de metadado, SPEC §14.2).
- Visão: `to_view`, `bytes_to_view`, `view_to_bytes`, `view_to_tokens`, `view_to_canonical`, `normalize_view`, `is_normalized_view`, `check_view_codec`.
- Validador: `validate_report(...)` (estruturado) e `validate(...)` → `(errors, warnings)`; `ValidationIssue`, `ValidationError`.
- CLI (seção final do módulo): `python gba_text_format.py {check-profile|inspect|validate|census} --profile P --tbl T ...` (SPEC §14.1).
  Carrega `gba_table_text` **sob demanda** (`_cli_load_codec`) só para montar o `Codec` da `.tbl`; nunca escreve arquivos.
  Os códigos de erro de entrada do JSON ficam em `EntryCodes` (fora de `Codes`).

## 4. Etapas concluídas (não repetir)

| Etapa | O que foi feito | Onde |
|---|---|---|
| Auditorias 1–2 | estado do projeto; especificação real dos comandos FF | SPEC |
| **0** | baseline SHA-256 dos 10 `.py` + perfil + `.tbl` + golden da extração; trava G1–G4 | `tests/test_protected_files.py`, `baseline_hashes.json` |
| **1** | documentação: SPEC e dívidas técnicas | `docs/` |
| **2** | fixtures (36 mensagens reais, 46 sintéticas, 25+12 casos de validação), oráculo independente, snapshot da `.tbl` | `tests/fixtures/` |
| **3** | investigação dos comandos FF na ROM (executada cedo, a pedido) | `evidencias/investigar_comandos_ff.py`, `rel_comandos_ff.*` |
| **4** | tipos + carga/validação do perfil estendido (`text_format`) | módulo |
| **5** | tokenizador conservador (T1–T13; Q2–Q4) | módulo |
| **6** | representação visual `{FF_xx}` ↔ bytes ↔ forma canônica `{XX}`; bijeção (B1–B8) | módulo, SPEC §6.1 |
| **7** | validador original × tradução (V-E1, V-E2, V-W1, V-W2; A1–A5) | módulo, SPEC §11 |
| **8** | CLI somente leitura + contrato corpo × terminador | módulo, SPEC §4.1 e §14.1 |
| **9** | seção `text_format` gravada no perfil real (aditiva; cópia `.before`; baseline regravado só no hash do perfil) | `profiles/`, `tests/test_text_format_real_profile.py` |
| **10** | `roles_of(token)`; títulos da SPEC corrigidos (v1.5); TD-10 e TD-11 atualizados | módulo, SPEC §14.2, `tests/test_text_format_roles.py` |
| **Atualização 1** | consolidação: schema `gba-table-text/1` documentado; leitura de entradas da CLI esclarecida e **fixada por testes**; TD-06 ampliado e TD-14 novo; SPEC v1.6; documentos de continuidade atualizados. **Só documentação e testes; nenhum `.py` e nenhum arquivo protegido alterado; baseline não regravado** | `docs/`, `tests/test_text_format_entries_contract.py` |

## 5. Decisões técnicas importantes (todas aprovadas pelo usuário)

**5.1 Formato (fatos `observed`; 11.935 mensagens = 2.387 × 5 idiomas).** Toda mensagem = **2 bytes de cabeçalho (<0x20) + `FF 0B 01` + corpo**;
terminador `FF 0A 00` **fora do corpo**. 26 opcodes `FF X`; comprimento total 2 ou 3 definido pelo **perfil**; comandos de 3 bytes têm argumento de 1 byte
(`01`, `0B`, `0C`, `0D`, `0E`, `0F`, `10`, `11`). `FF 0C` tem 24 valores de argumento (todos múltiplos de 5, inclusive `FF`: `FF 0C FF` ocorre 25× no fim da mensagem).
Bytes `<0x20` dentro do texto são **glifos** (raw), não argumentos. 94.162 comandos + 25 `FF` de argumento = 94.187 bytes `FF`. Estrutura `C` se n ≥ 30, `P` se amostra pequena.

**5.2 Tokenização (T1–T13).** Opera em **bytes** (não em `raw` do Codec: ~30% dos `FF X` têm `X` imprimível, que o Codec separa em texto — TD-03).
Cobertura total; nunca falha; `FF X` desconhecido = `unknown` de 2 bytes sem ler argumento; `FF` no fim ou seguido de `FF` = `lone_ff`;
argumento consumido **antes** de reavaliar `FF`; truncado só avisa; cabeçalho posicional (ausente → aviso `cabecalho_ausente`, inclusive mensagem vazia — Q3).
**Q2:** estrutura C com argumento não observado → avisa `arg_nao_observado` e **continua consumindo L bytes**.
**Q4:** estrutura P com argumento não observado → consome **só `FF XX`**, avisa, e o byte seguinte **volta ao fluxo normal** (`FF 10 41 78` → `C:FF10` + `T:"Ax"`).

**5.3 Representação (SPEC §6/§6.1).** Visão: `{FF}`, `{XX}`, `{FF_XX}`, `{FF_XX_PP}` (nomes = bytes literais; **sem nomes semânticos**). Forma canônica: um `{XX}` por byte
(o que o `Codec.parse_text` existente entende). `{`/`}` nunca são texto (bytes 7B/7D são raw → `{7B}`/`{7D}`; codec hostil é escapado). A bijeção vale entre bytes e **visão normalizada**;
aliases (`{FF}{35}`, minúsculas) são aceitos na leitura. **A visão não é persistida em JSON** (não existe `original_named`).

**5.4 Validação (SPEC §11).** No domínio de bytes; token protegido = todo não-texto (inclui `truncated`); chave = **bytes** (não distingue tipos com mesmos bytes; ponto cego documentado).
**V-E1/V-E2 = erros; V-W1/V-W2 = avisos.** V-W1 só sem V-E1 (offset do 1º token protegido divergente **na tradução**); V-W2 **só na tradução**
(uma por ocorrência; `cabecalho_ausente` uma vez, offset 0). Ordem fixa: V-E1 (bytes crescentes), V-E2 | V-W1, V-W2 (offset, depois ordem de causas). Offsets: bytes, base 0, na tradução.
`validate` devolve `(errors, warnings)` (listas de texto `[V-E1] …`); `validate_report` devolve o `Report`. `str` = visão (exige `enc`). Sem terminador → `ValidationError`.

**5.5 Contrato corpo × terminador (SPEC §4.1).** Corpo **sem** o terminador final (no JSON: `original_hex`; `terminator_hex` à parte, informativo). Terminador dentro do corpo traduzido = **V-E2**,
inclusive corpo + terminador final entregue por engano. Equivale à checagem do `_plan_entry` existente para terminadores sem "borda" (como `FF 0A 00`).

**5.6 Perfil estendido (SPEC §12).** Seção opcional `text_format` (versão 1): `commands[]` (`op`, `length`, `param_values`, `structure`, `evidence_level`, `n`, `hypothesis`, `role`, `preservation`),
`message_header`, `glyph_bytes`. **Gravada no perfil real na etapa 9** (idêntica à da fixture). **Só `op/length/param_values/structure` e o comprimento do cabeçalho influenciam o parser** (`FormatSpec.parser_view()`).
`evidence_level: hypothesis` na estrutura é **erro** na carga (R-EV1). O modelo de referência é `tests/fixtures/profile_textformat_test.json` (perfil real + `text_format`).

**5.7 CLI (SPEC §14.1) — decisões CONFIRMADAS na Atualização 1** (o usuário aprovou o plano que as continha; a decisão (1) vale **com os esclarecimentos abaixo**).
(1) A leitura de entradas `--entries` espelha o `_plan_entry` **apenas na leitura da tradução**: `translation_parts` tem precedência; `translation` é texto `{XX}`; divergência = erro da entrada; ambos vazios = "não traduzida".
**Não** confere `slot`, `offset_hex`, `ptr_locations`, `parts` × `original_hex`, ROM nem `check_tags` ("OK" na CLI não significa "inserível"). `validate_entry` da API continua **adiado**.
(2) Códigos de erro de entrada ficam em `EntryCodes`, fora de `Codes`. (3) `inspect`/`validate`/`census` exigem `text_format` no perfil (senão saída 2). (4) `census` conta entradas válidas do JSON como mensagens (inclui as não traduzidas) e **lê só os originais**.
Códigos de saída **mantidos**: 0 sem achados · 1 achados (erros; avisos só com `--strict`; inclui erro de entrada) · 2 uso/entrada inválidos.
**Comportamentos atuais registrados, NÃO endurecidos** (`docs/SCHEMA_GBA_TABLE_TEXT.md` §6; fixados em `tests/test_text_format_entries_contract.py`): `translation` que não é texto é ignorado em silêncio; `original_hex` vazio é aceito em `inspect`/`census`;
`id` duplicado é processado sem aviso (com `--id`, a primeira vence). Endurecer qualquer um deles **muda o contrato** (saída 0 → 1) e fica para decisão própria.
O schema `gba-table-text/1` está em `docs/SCHEMA_GBA_TABLE_TEXT.md` (descritivo; formato inalterado).

## 6. Testes (números reais da última execução)

**352 testes** em 10 arquivos: integridade das fixtures 24 · trava dos protegidos 5 · CLI 67 · perfil 37 · perfil real (etapa 9) 31 · roles (etapa 10) 23 · contrato das entradas (Atualização 1) 45 · tokenizador 26 · validador 68 · visão 26.

| Cenário | Resultado |
|---|---|
| Com a ROM real | `OK`, 1 ignorado (`ReadOnlyTest.test_3_permissoes…`, porque o sandbox roda como **root**) |
| Sem a ROM | `OK`, **14 ignorados** (1 de permissões + 13 que dependem da ROM) |

Os 13 que dependem da ROM: golden da extração (`GoldenTest.test_g4…`), censo e proveniência das fixtures (2), tokenizador/visão/validador sobre as 11.935 mensagens (3), 4 da CLI (`RomCliTest`),
e 1 por etapa recente: `census` com o perfil real (etapa 9), contagem de `layout` no corpus (etapa 10) e CLI × `_plan_entry` (Atualização 1).

**Defeitos injetados** (mutação, em cópia): etapa 4: 21 · etapa 5: 18 · etapa 6: 21 · etapa 7: 34 · etapa 8: 34 · etapa 9: 13 · etapa 10: 7 · Atualização 1: 11. Todos detectados, exceto 2 **mutantes equivalentes** (inobserváveis por construção)
e algumas **lacunas dos próprios testes** que a mutação revelou e foram fechadas (ex.: offset do V-W1 medido no original; `rfind` no `terminator_offset`; `dec=None` aceito).

**Somente leitura da CLI** (provado de 4 formas): snapshots (hash/tamanho/mtime/listagem), bloqueio ativo de escrita durante a bateria (com teste de controle), subprocesso sem criar arquivos (nem `__pycache__`), análise estática (AST).

**Linha de base (`tests/baseline_hashes.json`):** regravada **uma vez** desde a etapa 0, na etapa 9 (só o hash do perfil mudou). Na etapa 10 e na Atualização 1 **não foi regravada**; G1–G4 passam sem alteração.

**Verificado neste pacote:** a suíte foi reexecutada **sobre o conteúdo do ZIP já empacotado** (descompactado em pasta nova), com e sem ROM, e `sha256sum -c MANIFEST.sha256` deu tudo `OK`.

## 7. Dívidas técnicas (`docs/TECH_DEBT.md`; nenhuma corrigida de propósito)

TD-01 duas rotas de relocação (`tt.insert_entries` × `Relocator`) · TD-02 defaults errados do M&L no `block-insert` (`0x4E8B44`) · TD-03 tradutor expõe o opcode de `FF X` como texto ·
TD-04 `check_tags` depende da partição do Codec · TD-05 tradutor acoplado ao provedor de IA · TD-06 `translation_parts` × `translation` (ninguém no projeto produz `translation_parts`; regra em 3 cópias) · TD-07 comentários da `.tbl` contradizem os dados ·
TD-08 CRLF × LF misto (8 arquivos CRLF, 2 LF) · TD-09 perfil sem `.tbl` · TD-10 CLI fora do `gba_rom.py` (a CLI existe no módulo; integração central pendente) · TD-11 poucos testes unitários do código legado ·
TD-12 pendências do Layout Engine · TD-13 `gba_block_repointer.py` é legado e não normativo · TD-14 definições divergentes de "tradução vazia" e do tipo de `translation`.

## 8. Hipóteses abertas (NÃO são regra de parser)

H1 `FF 00` = quebra de linha · H2 `FF 11 pp` = fim de página (`01` = fim da mensagem) · H3 `FF 0C pp` = pausa com contador · H4 `FF 0D pp` = cor/botão (`00`↔B, `01`↔A) · H5 `FF 20` = encerra destaque ·
H6 `FF 2B/2D/29` = início de destaque · H7 `FF 6E` = opção de menu · H9 **cabeçalho = geometria da caixa** (correlação +0,93 com a maior linha; +0,79 com nº de linhas) ·
H10 **`FF 35`** = prefixo dependente de idioma (100% das mensagens dos 4 idiomas não-English começam com `FF 0B 01 FF 35`; English: 120 de 2.387) ·
H11 glifos `1C 1D`/`1E 1F` = botões A/B · H13 byte `97` (só no Spanish). **Teste mais importante pendente (em emulador):** inserir `FF 35` + texto acentuado no slot English.

## 9. Próximas tarefas (nesta ordem; cada uma exige aprovação)

**Concluídas (não repetir):** Etapa 9 (`text_format` no perfil real, com `.before`), Etapa 10 (`roles_of`, SPEC v1.5) e **Atualização 1** (schema documentado, contrato da CLI fixado por testes, SPEC v1.6, TD-06/TD-14, documentos de continuidade). Detalhes na tabela de §4.

### Pendentes — todos dependem de decisão do usuário
- **Endurecer a leitura de entradas da CLI** (opcional; **muda o contrato**: saída 0 → 1): `translation`/`translation_parts` de tipo errado como erro da entrada, `original_hex` vazio como erro, e como tratar `id` duplicado (a CLI **não tem** canal de avisos por entrada; um aviso exigiria campo novo no JSON). Hoje o comportamento está só **documentado e fixado por testes** (SCHEMA §6, `CurrentBehaviorTest`).
- **`validate_entry` na API:** continua **adiada** (SPEC §11.5); a regra de precedência existe em 3 cópias (TD-06/TD-01) e há teste de contrato; unificar mexe em módulos protegidos.
- **TD-14** (definição única de "tradução vazia"/tipo de `translation`): exige mexer em módulos protegidos e regravar o baseline de propósito.
- **Layout Engine** (`gba_layout.py`): exige testes em emulador do cabeçalho (H9), `FF 00`, `FF 11` e das larguras de glifo.
- **Integração com o tradutor** (usar a visão `{FF_xx}` e o validador; proteção dos tokens — TD-03) e **Translation Provider System** (interface comum; Google, Claude, Gemini, Qwen, GLM, DeepSeek; sem `if/elif` gigante — TD-05). **Fora do escopo até decisão própria.**
- Integrar a CLI ao `gba_rom.py` (TD-10); convergir `tt.insert_entries` × `Relocator` (TD-01); corrigir comentários da `.tbl` (TD-07); normalizar fim de linha (TD-08) — sempre regravando o baseline de propósito.
- Teste em emulador de `FF 35` (H10), o mais importante dos testes pendentes.

## 10. Comandos úteis

```
python3 -m unittest discover -s tests -v                          # suíte completa (numa cópia temporária!)
GBA_TEST_ROM=/caminho/rom.gba python3 -m unittest discover -s tests
python3 tests/test_protected_files.py --update-baseline             # SÓ de propósito (rode com GBA_TEST_ROM para não perder o golden)
python3 tests/fixtures/build_fixtures.py --rom ROM.gba --root .     # regenera fixtures (exige ROM)
PYTHONPATH=. python3 evidencias/investigar_comandos_ff.py ROM.gba --profile profiles/mario_luigi_ss.json --tbl minha.tbl
python3 gba_text_format.py check-profile --profile profiles/mario_luigi_ss.json --tbl minha.tbl
python3 gba_text_format.py inspect --profile P --tbl T --hex "16 05 FF 0B 01 48 69"
python3 gba_text_format.py validate --profile P --tbl T --original-hex "…" --translated-hex "…" --format json
python3 gba_text_format.py census --profile P --tbl T --entries entradas.json
```
(Os arquivos `evidencias/investigar_*.py` importam `gba_table_text`; rode-os da raiz com `PYTHONPATH=.`.)

## 11. Lições de processo (para não repetir erros)

- Rode testes e mutantes **sempre em cópia temporária**; mantenha uma cópia "limpa" do projeto (arquivos exatamente como enviados) para regressão.
- Saídas de ferramenta são truncadas/escapadas: use `| cut -c1-N`, redirecione para arquivo e **evite asserts que despejam textos grandes** (ex.: a SPEC inteira).
- **Confira o final de arquivos grandes gerados** (houve um arquivo de teste corrompido no final antes de rodar). Releia o que existe em disco antes de afirmar algo sobre ele (ex.: `EntryCodes` não está em `Codes`).
- Offsets e contagens esperadas devem ser **calculados à mão e conferidos** (vários erros de teste foram meus, não do código). Expectativas devem vir de fixtures/tabelas/construção, não do próprio código testado.
- Ao injetar defeitos, o injetor deve **falhar se o trecho não existir** (evita "OK" falso); classifique sobreviventes como equivalentes ou lacunas reais.
- Testes de permissão (`chmod`) não funcionam como root; a prova de somente leitura usa também bloqueio ativo de escrita e análise estática.
- **Ambiente:** `/home/claude` e `/tmp` **não são persistentes** (um reinício os apagou durante o empacotamento). Só `/mnt/user-data` persiste: grave nele tudo que precisa sobreviver e evite pipelines longos (`find | sort -z | xargs`) — prefira um script Python único com `timeout`.
- **Datas em documentos:** use a data real do ambiente; na etapa 10 o histórico da SPEC foi escrito com uma data errada (corrigida na Atualização 1). Não presuma datas.
