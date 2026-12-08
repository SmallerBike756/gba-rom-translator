# Especificação do formato de texto — Mario & Luigi: Superstar Saga (Europe)

| Campo | Valor |
|---|---|
| Status | **CONGELADA** (investigação da etapa 3 aprovada) |
| Versão da especificação | 1.6 (Q1–Q4 em §5.1; visão em §6.1; validação em §11; contrato corpo×terminador em §4.1; CLI em §14.1, com o alcance da leitura de entradas esclarecido; `roles_of` em §14.2; schema `gba-table-text/1` descrito em `docs/SCHEMA_GBA_TABLE_TEXT.md`) |
| Escopo | `gba_text_format.py` (implementado nas etapas 4 a 10) e a seção `text_format` do perfil |
| Fora do escopo | Layout Engine, persistência de representação nomeada no JSON, integração com tradutor, relocação |
| ROM de referência | Europe (En,Fr,De,Es,It), 16.777.216 bytes, CRC32 `170CC574` |
| Perfil de referência | `mario_luigi_ss_europe` (tabela em `0x4EA614`, stride `0x14`, 2387 registros × 5 slots, terminador `FF0A00`) |
| Mensagens analisadas | 11.935 (2387 por idioma), 1.054.510 bytes de corpo, 94.187 bytes `FF` |

> Este documento descreve **o que foi medido** (`observed`), **o que é palpite
> sobre função** (`hypothesis`) e **o que foi confirmado rodando o jogo**
> (`emulator_confirmed`). Só a primeira categoria pode virar regra de parser.

---

## 0. Resumo (leia isto primeiro)

1. Toda mensagem é: **2 bytes de cabeçalho** + `FF 0B 01` + corpo + terminador `FF 0A 00` (terminador fora do corpo).
2. Comandos são `FF X` (2 bytes) ou `FF X pp` (3 bytes, `pp` = 1 byte de argumento). **O comprimento vem do perfil**, nunca de interpretação semântica.
3. O argumento é consumido **antes** de reavaliar `FF` (existe `FF 0C FF`, com argumento `FF`).
4. Tudo que o parser não conhece é preservado byte a byte: `FF XX` desconhecido vira `{FF_XX}`, `FF` solto vira `{FF}`, outros bytes ficam `{XX}`.
5. **Nenhuma hipótese sobre o significado de um comando altera tokens, nomes ou bytes.** Hoje não há nenhum comando FF com `emulator_confirmed`.

---

## 1. Fontes e reprodutibilidade

| Fonte | Conteúdo |
|---|---|
| `investigar_comandos_ff.py` → `rel_comandos_ff.txt` / `.json` | histogramas completos de argumento, parse exaustivo, cabeçalho, glifos, paridade entre idiomas |
| `censo_codec.txt`, `acentos.txt`, `rel_registros.txt`, `rel_comparar.txt`, `estatisticas_limites.txt`, `registros_estranhos.txt` | investigações anteriores do projeto |
| `minha.tbl` | tabela de caracteres. **Seus comentários sobre `FF` são hipóteses do projeto** (ver §9.2) |
| `mario_luigi_ss.json` | perfil (tabela de ponteiros, terminador, slots) |

Reproduzir os números deste documento:

    python investigar_comandos_ff.py ROM.gba --profile profiles/mario_luigi_ss.json \
        --tbl minha.tbl --saida rel_comandos_ff.txt --json rel_comandos_ff.json

O script só lê arquivos. Os números abaixo foram obtidos nessa execução.

---

## 2. Níveis de evidência

| Nível | Significado | Pode ser regra de parser? |
|---|---|---|
| `observed` | Medido nos dados da ROM (contagens, conjuntos de valores, posições, correlações). Reproduzível com o script acima. | **Sim**, e somente este |
| `hypothesis` | Função ou significado inferido a partir de observações, **sem teste no jogo**. Inclui todos os nomes semânticos (quebra de linha, pausa, cor, página, geometria da caixa…). | **Não.** Nunca |
| `emulator_confirmed` | Verificado alterando a ROM e observando o jogo (emulador ou hardware), com descrição reproduzível do teste. | Só para metadados e documentação. O parser continua guiado por `observed` |

Regras:

- **R-EV1.** Nenhum campo de função (`hypothesis`, `role`, `confidence`, `evidence_level`) altera tokenização, representação, validação de bytes ou bytes gerados.
- **R-EV2.** Promover um item de `hypothesis` para `emulator_confirmed` exige registrar: o teste feito, a ROM (CRC32), o emulador/hardware, os bytes antes/depois e o resultado observado. Isso muda a documentação, **não** o comportamento do parser.
- **R-EV3.** O comprimento de um comando (`length`) e o conjunto de valores de argumento são fatos `observed`; a razão pela qual o jogo usa esse comprimento não é necessária e não é afirmada.

---

## 3. Separação de responsabilidades

```
ROM
 ↓
gba_table_text.py    bytes  ⇄ partes {text|raw} ⇄ texto "{XX}"    (codec lossless)
 ↓
gba_text_format.py   bytes → tokens (comando/unknown/raw/…)        (interpretação estrutural; somente leitura)
 ↓
gba_layout.py        (FUTURO) disposição: linhas, páginas, caixas
 ↓
gba_relocator.py     alocar, mover, atualizar ponteiros, validar escrita
 ↓
ROM modificada
```

| Módulo | Responsabilidade | **Não** faz |
|---|---|---|
| `gba_table_text.py` (existente, **intocado**) | Interpretar bytes como `text` (bytes mapeados pela `.tbl`) ou `raw` (todo o resto); `Codec` lossless; preservar bytes desconhecidos; round-trip `bytes → partes → texto → bytes`; extrair e verificar a tabela | Reconhecer comandos, dar nomes, saber comprimentos, validar semântica |
| `gba_text_format.py` (**implementado**, etapas 4 a 10) | Reconstruir os bytes da mensagem, tokenizar segundo o perfil, representar comandos de forma auditável, validar preservação entre original e tradução | Modificar bytes da ROM, escrever na ROM, importar `gba_table_text`/`gba_relocator` em tempo de import, atribuir significado a comandos, decidir layout |
| `gba_layout.py` (**futuro**, não criado nesta atualização) | Quebra de linhas, páginas, limites de caixa | Nada disso existe ainda; só papéis (`role`) ficam registrados como metadado |
| `gba_relocator.py` (existente, **intocado**) | Alocar espaço, mover dados, atualizar ponteiros, validar a escrita | Conhecer regras de um jogo |

**Contrato entre as camadas.** O que atravessa a fronteira são **bytes** e as
`parts` já existentes (`[{'type':'text','value':…}, {'type':'raw','hex':…}]`).
O `text_format` recebe um codec por duck-typing (precisa de `dec`, `encode_parts`, `parse_text`) e **não** o importa.

### 3.1 Por que o `text_format` tokeniza bytes e não só `raw`

O `Codec` é correto e lossless, mas particiona por *mapeamento de byte*. Com a `.tbl` real, o byte seguinte a um `FF` costuma ser um caractere imprimível mapeado:

| Bytes | Partes produzidas pelo `Codec` | Problema |
|---|---|---|
| `FF 6E 50 6C…` | `raw FF` + `text "nPlease…"` | o opcode `n` aparece como texto |
| `FF 35 56 6F…` | `raw FF` + `text "5Voulez…"` | idem |
| `FF 0B 01 E9` (exemplo sintético; `E9` não mapeado no codec ASCII) | `raw FF0B01E9` | comando e byte desconhecido fundidos |

Em ~30% dos `FF X` o `X` é imprimível. Por isso a camada estrutural opera sobre
**bytes reconstruídos** (`encode_parts`), sem alterar o `Codec`. Os bytes são
idênticos; só muda a partição.

---

## 4. Modelo da mensagem (`observed`)

```
[ b0 ][ b1 ] FF 0B 01 [ corpo … ] | FF 0A 00
 cabeçalho    (início)             terminador (fora do corpo)
```

- **Cabeçalho:** 11.935 de 11.935 mensagens começam com exatamente 2 bytes `<0x20`, seguidos de `FF 0B 01`. Valores de `b0`: 29 distintos entre `00` e `1D` (sem `1C`, `1E`, `1F`); valores de `b1`: `02 03 05 06 08 09`.
- **Terminador:** `FF 0A 00`. `FF 0A` ocorre **0** vezes dentro de corpos de mensagem.
- **Corpo:** texto (bytes mapeados), comandos `FF …`, glifos (bytes `<0x20` soltos) e raros bytes não mapeados.
- **Fim de mensagem:** o último token antes do terminador é, em 10.443 mensagens, `FF 11 01`; nas demais, entre outros finais, `FF 0C pp` (inclusive `FF 0C FF`), `FF 35` (206), `FF 05` (79) ou texto (146).
- Bytes `7B`, `7D`, `7F` não ocorrem em nenhuma mensagem.

---

### 4.1 Contrato de entrada: corpo × terminador

- Todo **corpo** (o `original` e o `traduzido` de qualquer função e o `original_hex` do JSON
  `gba-table-text/1`) é a sequência de bytes da mensagem **sem o terminador final**
  (`FF 0A 00` no Mario & Luigi). No JSON isso é visível: `raw_size` = tamanho do corpo + tamanho
  do terminador, e o terminador aparece **à parte** em `terminator_hex`.
- O terminador é um **dado separado**: vem do perfil (`terminator`), do argumento
  `terminator` das funções ou de `--terminator` na CLI. O campo `terminator_hex` das entradas é
  **informativo** e não é usado pela validação (como no `_plan_entry` existente).
- Ninguém remove, acrescenta ou "reconhece" um terminador final: o tokenizador e o validador
  **nunca** assumem que o fim do corpo é o terminador.
- Toda ocorrência do terminador **dentro** do corpo traduzido é **V-E2**, nunca "o terminador final
  esperado". Isso vale inclusive quando o chamador entrega, por engano, o corpo **já seguido** do
  terminador final: o V-E2 aponta o offset do terminador (que é o tamanho do corpo verdadeiro).
- No **original**, uma ocorrência do terminador no corpo é um dado do original (V-E2 não se aplica
  a ele); `inspect` e `census` (§14.1) a informam.
- **Equivalência com o código existente.** Para um terminador sem *borda* (nenhum prefixo igual a
  sufixo), como `FF 0A 00`, o V-E2 é equivalente à checagem do `_plan_entry`
  (`(corpo + terminador).find(terminador) != len(corpo)`). Para terminadores *com* borda a checagem
  existente também percebe a sobreposição na junção corpo+terminador e o V-E2 (que olha só o
  corpo) não; isso não ocorre com o terminador do M&L.

---

## 5. Regras de tokenização (normativas)

Entrada: bytes do corpo da mensagem, **sem** o terminador. Origem: `entry['original_hex']`
ou `Codec.encode_parts(parts)`.

| Id | Regra |
|---|---|
| **T1** | **Cobertura total.** A concatenação dos bytes de todos os tokens é igual à entrada. Sempre, para qualquer entrada. |
| **T2** | **Nunca falha.** Qualquer sequência de bytes tokeniza. Situações estranhas geram *avisos*, nunca exceção. |
| **T3** | **Byte ≠ `FF`:** mapeado no codec → `text` (corrida máxima de bytes mapeados ≠ `FF`); não mapeado → `raw` (corrida máxima de bytes não-`FF` e não mapeados). |
| **T4** | **`FF` é o último byte** → `lone_ff` (1 byte). |
| **T5** | **`FF` seguido de `FF`** → `lone_ff` (1 byte); o segundo `FF` é reavaliado normalmente. |
| **T6** | **`FF X` com `X` fora da tabela do perfil** → `unknown` de **2 bytes** (`FF X`). Nenhum argumento é lido. |
| **T7** | **`FF X` com `X` na tabela**, comprimento `L` do perfil. **Estrutura `C`:** consome `L` bytes, **qualquer que seja o valor do argumento, inclusive `FF`**; se o argumento não está em `param_values`, emite o aviso `arg_nao_observado` (o argumento desconhecido **não altera** o comprimento estrutural). **Estrutura `P`:** se o argumento está em `param_values`, consome `L` bytes; caso contrário consome **somente `FF X`** (token `command` de 2 bytes), emite `arg_nao_observado` e o byte seguinte **volta ao fluxo normal de tokenização** (T3…T8), sendo classificado como qualquer outro byte (texto, raw ou início de comando). |
| **T8** | **Argumento antes de reavaliar `FF`.** O argumento de um comando conhecido é consumido sem ser tratado como início de comando (caso real: `FF 0C FF`, ver §7). |
| **T9** | **Truncamento.** Se restarem menos de `L` bytes, consome o que existe (token marcado `truncated`) e emite aviso. Nunca lê além do fim da mensagem. |
| **T10** | **Cabeçalho.** Se o perfil habilita `message_header` e os primeiros `length` bytes (2 no M&L) são todos `<0x20`, formam o token `message_header`. Caso contrário (inclusive **mensagem vazia**), tokenizam normalmente e há o aviso `cabecalho_ausente`. |
| **T11** | **Anotações não são parse.** `role`, `hypothesis`, `glyph_bytes` e `evidence_level` apenas anotam tokens já produzidos. Um byte de `glyph_bytes` continua sendo `raw`. |
| **T12** | **Determinismo.** Mesma entrada + mesmo perfil → mesma lista de tokens. |
| **T13** | `FF 0A 00` **não** é tratado de forma especial pelo tokenizador. Sua presença dentro do corpo é erro de **validação** (§11), não de tokenização. |

Princípio geral: o parser **nunca consome um byte que não consiga justificar** com
o perfil (`observed`). Quando duvida, consome menos e avisa.

---

### 5.1 Decisões de esclarecimento (Q1–Q4), aprovadas

| Id | Decisão | Exemplo (`16 05` = cabeçalho) |
|---|---|---|
| **Q1** | V-W2 avalia **somente a tradução** | original com `FF 9A` perdido na tradução → só V-E1; tradução que mantém `FF 9A` → V-E1 não, V-W2 sim |
| **Q2** | Comando de estrutura **C** com argumento fora de `param_values`: emite `arg_nao_observado` e **continua consumindo `L` bytes** | `16 05 FF 0B 02` → `H:1605 C:FF0B02` + aviso |
| **Q3** | Mensagem **vazia** gera `cabecalho_ausente` | `` (0 bytes) → `[]` + aviso |
| **Q4** | Comando de estrutura **P** com argumento fora de `param_values`: consome **só `FF X`**, emite `arg_nao_observado` e devolve o byte seguinte ao fluxo normal (não vira `command` automaticamente) | `16 05 FF 10 41 78` → `H:1605 C:FF10 T:"Ax"` + aviso |

Efeito de Q4: caracteres legítimos de tradução não ficam bloqueados só porque o
argumento ainda não foi observado na ROM; já o byte seguinte a `FF 0E` ou `FF 10`
que *seja* argumento real (`07`, `06`…) cai como `raw`, que o validador exige preservar (V-E1).

---

## 6. Representação textual (D3 revisado)

A representação é **a sequência literal de bytes**, para ser auditável de relance.

| Token | Representação | Exemplo | Bytes |
|---|---|---|---|
| comando `FF X` (conhecido ou não) | `{FF_XX}` | `{FF_35}` | `FF 35` |
| comando `FF X pp` | `{FF_XX_PP}` | `{FF_0C_05}` | `FF 0C 05` |
| `FF` solto | `{FF}` | `{FF}` | `FF` |
| byte(s) raw não-`FF` (inclui cabeçalho e glifos) | `{XX}` por byte | `{16}{05}`, `{1C}{1D}` | `16 05`, `1C 1D` |
| texto | texto decodificado | `Hello` | bytes da `.tbl` |

Propriedades:

- **Bijetiva sobre a visão normalizada** (detalhe e prova em §6.1). Maiúsculas na saída; a leitura aceita maiúsculas/minúsculas.
- **Não revela se o comando é "conhecido".** `{FF_35}` e `{FF_9A}` têm a mesma forma. Quem sabe o que é conhecido é o perfil.
- **Forma canônica continua `{XX}`.** `{FF_35}` converte para `{FF}{35}` e `{FF_0B_01}` para `{FF}{0B}{01}`, que o `Codec.parse_text` existente já entende. Não há colisão com `{XX}` (o `_` a distingue).
- **Chaves nunca são texto na visão.** O codec trata `{` e `}` (bytes `7B`/`7D`) como raw, e eles viram `{7B}`/`{7D}`; têm 0 ocorrências nas mensagens reais. Mesmo com um codec que os mapeie como texto, a visão os escreve como `{7B}`/`{7D}` (§6.1).
- **É uma visão, não um formato persistido.** Esta atualização **não** cria `original_named` nem altera o JSON `gba-table-text/1`.
- **Sem nomes semânticos.** Nada de `{NL}`, `{PAGE}`, `{PAUSE}` etc. Eles ficam só como metadado de hipótese no perfil.

---

### 6.1 Gramática, bijeção e normalização (etapa 6)

```
visão = ( texto | tag )*
texto = caracteres QUAISQUER, exceto '{' e '}'
tag   = '{FF}'        1 byte   FF solto
      | '{XX}'        1 byte   byte literal (raw, cabeçalho, glifo, 7B, 7D, escape de chave)
      | '{FF_XX}'     2 bytes  comando / unknown
      | '{FF_XX_PP}'  3 bytes  comando com argumento
```

`XX`/`PP` = 2 dígitos hex (leitura: maiúsculas ou minúsculas; saída: maiúsculas).
**Dois vocabulários** (não confundir): a *visão* usa `{FF_35}`; a *forma canônica*
usa um `{XX}` por byte (`{FF}{35}`) e é a que o `Codec.parse_text` existente entende.

**Garantias** (todas testadas; `tests/test_text_format_view.py`):

| Id | Garantia | Como é provada |
|---|---|---|
| B1 | As quatro formas de tag são **disjuntas e inversíveis**: cada uma das 66.048 tags possíveis tem **uma única** leitura | enumeração completa das 256 + 256 + 65.536 + `{FF}` (já contida nas 256) |
| B2 | **Toda chave fora de tag é erro** (`view_chave_solta`, `view_tag_invalida`, com a posição). Logo nenhum texto pode ser confundido com tag | 23 sintaxes inválidas + codec hostil |
| B3 | `{`/`}` literais **nunca** aparecem na saída fora de tag: bytes `7B`/`7D` viram `{7B}`/`{7D}`; se um codec os mapear como texto, são escapados do mesmo jeito; caractere de chave dentro de string multicaractere é recusado (`view_codec_char_multi`) | casos explícitos + exaustão + codec hostil |
| B4 | **`to_view` é injetiva** sobre mensagens e `view_to_bytes` é sua **inversa à esquerda**: `view_to_bytes(to_view(tokenize(b))) == b` e `b₁ ≠ b₂ ⇒ visão(b₁) ≠ visão(b₂)` | exaustão em 262.401 mensagens (todas de 0–2 bytes; todas `FF X Y`, `7B X Y`, `41 X Y`) + fuzz + 11.935 mensagens reais |
| B5 | Ida e volta de **tokens**: `view_to_tokens(to_view(r)) == r` (tokens e avisos) | fuzz em 6 variantes de perfil + fixtures + ROM |
| B6 | **Normalização idempotente**: a saída de `to_view` é ponto fixo; strings "sujas" (`{FF}{35}`, minúsculas) voltam à mesma visão normalizada | fuzz com reescrita aleatória das tags |
| B7 | A **forma canônica** produzida por `view_to_canonical` volta aos mesmos bytes pelo `Codec.parse_text` existente | fuzz + fixtures + ROM |
| B8 | Pré-condição do texto: `dec` e `enc` são inversos e cada byte mapeado é **um** caractere (`check_view_codec`) | codec real: 141 entradas |

**Aliases.** A leitura aceita strings que denotam os mesmos bytes de outra:
`{FF}{35}` ≡ `{FF_35}`; `{FF}{0C}{FF}` ≡ `{FF_0C_FF}`; `{ff_35}` ≡ `{FF_35}`.
Só a saída de `to_view` é a **visão normalizada** (`normalize_view`,
`is_normalized_view`). A bijeção é entre **bytes e visões normalizadas**; os
aliases são entradas aceitas, não saídas.

**Tokens × visão.** A visão não carrega a classificação do token (um `{FF_0E}` pode
ser comando de 2 bytes, `unknown` ou truncado). Os tokens sempre vêm de
`tokenize(view_to_bytes(visão))`; nunca se "adivinha" tipo a partir do texto.

**Não faz parte da etapa 6:** gravar a visão em JSON (não existe `original_named`),
ligar ao tradutor ou ao pipeline, e qualquer validação de tradução (etapa 7).

---

## 7. Catálogo de comandos FF (`observed`)

**Estrutura** (`C`/`P`): `C` = `n ≥ 30`, sem contradição, presente nos 5 idiomas; `P` = amostra pequena (`n < 30`). A coluna **Arg** é o conjunto de valores observados do argumento (contagens entre parênteses). Nada nesta tabela afirma o que o comando *faz*.

| Bytes | Comp. | Arg | n | Estrutura | Representação |
|---|---|---|---|---|---|
| `FF 0A 00` | 3 | `00` é parte do terminador | — | C | fora do corpo |
| `FF 00` | 2 | não | 17.220 | C | `{FF_00}` |
| `FF 01 pp` | 3 | `00` (5.388) | 5.388 | C | `{FF_01_00}` |
| `FF 03` | 2 | não | 2.821 | C | `{FF_03}` |
| `FF 04` | 2 | não | 1.412 | C | `{FF_04}` |
| `FF 05` | 2 | não | 119 | C | `{FF_05}` |
| `FF 0B pp` | 3 | `01` (20.396) | 20.396 | C | `{FF_0B_01}` |
| `FF 0C pp` | 3 | 24 valores, ver abaixo | 1.556 | C | `{FF_0C_xx}` |
| `FF 0D pp` | 3 | `00` (101), `01` (148) | 249 | C | `{FF_0D_xx}` |
| `FF 0E pp` | 3 | `06` (15) | 15 | **P** | `{FF_0E_06}` |
| `FF 0F pp` | 3 | `03` (68), `06` (40), `01` (37), `02` (25) | 170 | C | `{FF_0F_xx}` |
| `FF 10 pp` | 3 | `05` (5) | 5 | **P** | `{FF_10_05}` |
| `FF 11 pp` | 3 | `01` (10.478), `00` (5.799) | 16.277 | C | `{FF_11_xx}` |
| `FF 20` | 2 | não | 3.714 | C | `{FF_20}` |
| `FF 24` | 2 | não | 2 (só English) | **P** | `{FF_24}` |
| `FF 25` | 2 | não | 904 | C | `{FF_25}` |
| `FF 29` | 2 | não | 249 | C | `{FF_29}` |
| `FF 2B` | 2 | não | 3.002 | C | `{FF_2B}` |
| `FF 2D` | 2 | não | 346 | C | `{FF_2D}` |
| `FF 30` | 2 | não | 9 | **P** | `{FF_30}` |
| `FF 31` | 2 | não | 447 | C | `{FF_31}` |
| `FF 32` | 2 | não | 20 | **P** | `{FF_32}` |
| `FF 33` | 2 | não | 440 | C | `{FF_33}` |
| `FF 34` | 2 | não | 523 (German 165; demais 88–91) | C | `{FF_34}` |
| `FF 35` | 2 | não | 16.562 (English 512; demais 3.934–4.113) | C | `{FF_35}` |
| `FF 41` | 2 | não | 904 | C | `{FF_41}` |
| `FF 6E` | 2 | não | 1.412 | C | `{FF_6E}` |

Soma dos `n` (comandos): **94.162**. Somados aos 25 bytes `FF` que são argumento
de `FF 0C FF`, dão os 94.187 bytes `FF` das mensagens.

**Valores observados do argumento de `FF 0C`** (1.556 ocorrências): `05`×160, `0A`×166,
`0F`×5, `14`×146, `19`×35, `1E`×421, `23`×71, `28`×123, `2D`×45, `32`×51, `37`×2, `3C`×116,
`41`×11, `46`×29, `4B`×10, `50`×17, `55`×13, `5A`×38, `64`×9, `6E`×19, `78`×8, `82`×26,
`B4`×10, `FF`×25. Todos são múltiplos de 5 (propriedade `observed`). `FF 0C FF` ocorre 25
vezes, sempre como os 3 últimos bytes da mensagem (5 por idioma).

**Evidências estruturais (`observed`) usadas para fixar os comprimentos:**

- Comandos de 3 bytes: o byte seguinte pertence a um conjunto pequeno e nunca é texto, `FF` ou fim de mensagem (exceto `FF 0C FF`, que é o próprio conjunto de `FF 0C`).
- Comandos de 2 bytes: o byte seguinte se comporta como "o que vem depois" (letras, pontuação, `FF`, bytes de glifo), com distribuição própria de cada contexto.
- **Parse exaustivo com esta tabela:** 11.935 de 11.935 mensagens sem nenhum `unknown`, `lone_ff` ou `truncated`.
- Inverter o comprimento de qualquer opcode de 3 bytes aumenta os bytes "soltos" (por exemplo `FF 0B`: +20.396; `FF 11`: +16.277). As reduções de `2B`/`2D`/`6E` ao passar para 3 bytes são explicadas por absorver glifos e texto seguintes, não por haver argumento.

---

## 8. Estruturas fora do formato `FF` (`observed`)

### 8.1 Cabeçalho de mensagem

2 bytes `<0x20` no offset 0, universal (11.935/11.935), sempre seguidos de `FF 0B 01`. É raw; o perfil só o marca como `message_header`.

### 8.2 Glifos: bytes `<0x20` soltos dentro do corpo

Não são argumentos de `FF`. Aparecem em corridas no meio do texto. Valores observados (por byte):
`01`×128, `02`×118, `03`×88, `04`×69, `12`×10, `13`×10, `14`×8, `15`×8, `16`×8, `17`×8,
`18`×95, `19`×95, `1A`×40, `1B`×40, `1C`×154, `1D`×154, `1E`×188, `1F`×188.

- Os valores `12..1F` aparecem em **pares adjacentes** (`12 13`, `14 15`, `16 17`, `18 19`, `1A 1B`, `1C 1D`, `1E 1F`), com contagens iguais dentro de cada par; `01..04` aparecem isolados ou em sequências curtas (`01 03 04 02`).
- Contexto típico: logo após `FF 2B`, `FF 2D`, `FF 0D xx`, `FF 25` ou texto, e logo antes de `FF 20` ou texto.
- Total de bytes soltos fora de comando, cabeçalho e `1C..1F` com esta tabela: 778 (valores `01..04`, `0A`, `12..1B`, `97`).

### 8.3 Outros bytes raw

| Byte | Observação |
|---|---|
| `97` | 28 ocorrências, **só no Spanish**; precedido de texto (14×) ou `FF 35` (13×), seguido de texto, `FF 11 00` ou `FF 00` |
| `0A` | 25 ocorrências (5 por idioma), sempre precedido de texto; seguido de `FF 11 00` (10×), texto (9×) ou `FF 11 01` (6×) |
| `82`, `B4` | aparecem **somente** como argumento de `FF 0C` (26× e 10×) |

---

## 9. Hipóteses semânticas (`hypothesis`) — **não normativas**

> Nenhum item desta seção influencia tokenização, representação, validação ou
> bytes. Estão aqui para orientar investigação e para o futuro Layout Engine.

### 9.1 Hipóteses e a base observada

| Id | Hipótese | Base `observed` | O que confirmaria |
|---|---|---|---|
| H1 | `FF 00` = quebra de linha | 17.220×, aparece entre palavras; contagem por registro varia entre idiomas (56,6% iguais nos 5) | trocar/remover e ver o jogo |
| H2 | `FF 11 pp` = fim de página/espera; `01` = fim da mensagem | `FF 11 01` é o último token em 10.443 mensagens; `FF 11 00` no meio | idem |
| H3 | `FF 0C pp` = pausa com contador | argumento sempre múltiplo de 5; precedido por `!` (744×), `.` (356×), `-` (63×), `?` (51×) | variar `pp` e medir a pausa |
| H4 | `FF 0D pp` = seleção de cor/botão (`00` ↔ B/Luigi, `01` ↔ A/Mario) | token anterior de `1E 1F`: `FF 0D 00` (29×); de `1C 1D`: `FF 0D 01` (37×) | variar `pp` |
| H5 | `FF 20` = encerra destaque/formatação | glifos terminam seguidos de `FF 20` na maioria (ex.: `1E 1F` 119 de 188) | idem |
| H6 | `FF 2B` / `FF 2D` / `FF 29` = início de destaque | seguidos de texto ou glifos; fechados por `FF 20` | idem |
| H7 | `FF 6E` = marcador de opção de menu | 1:1 com `FF 04` (1.412 cada); texto de opção logo depois nos dumps | idem |
| H8 | `FF 03 FF 04 FF 6E` = abertura de menu | sequência frequente (679×) | idem |
| H9 | Cabeçalho = geometria da caixa (`b0` largura, `b1` altura/estilo) | Pearson `b0` × maior linha: **+0,930**; `b1` × linhas da 1ª página: **+0,791** | alterar `b0`/`b1` e ver a caixa |
| H10 | `FF 35` = prefixo dependente de idioma (p.ex. fonte/charset) | 100% das mensagens dos 4 idiomas não-English começam `cabeçalho FF 0B 01 FF 35`; English: 120 de 2.387 | inserir/remover `FF 35` com texto acentuado no slot English |
| H11 | `1C 1D` = botão A; `1E 1F` = botão B; demais pares/`01..04` = ícones | pares adjacentes com contagens iguais; vêm depois de `FF 0D xx`/`FF 2B` | trocar glifos |
| H12 | `FF 01 00` = prefixo de nova página/fala | segue `FF 11 00` na sequência mais frequente (`FF1100 FF0100 FF0B01 FF35`, 2.605×) | idem |
| H13 | `97` = caractere/pontuação específico do Spanish | 28×, só no Spanish | idem |

### 9.2 Onde a `.tbl` (comentários) diverge dos dados

| Comentário da `.tbl` | Dado `observed` |
|---|---|
| `FF 0C` = "separador de bloco" | o limite de mensagem é `FF 0A 00`; `FF 0C pp` ocorre no meio de mensagens, após pontuação |
| `FF 0D 02` = azul | `02` nunca ocorre; só `00` e `01` |
| `82`, `97`, `B4` = "marcadores entre mensagens" | `82` e `B4` só como argumento de `FF 0C`; `97` só no Spanish |

---

## 10. Confirmado em jogo (`emulator_confirmed`)

- **Nenhum comando FF** tem confirmação em emulador/hardware até agora.
- **Relatado pelo mantenedor (não reproduzido por este documento):** um diálogo foi traduzido, relocado para nova área, o ponteiro foi atualizado, o jogo leu o texto novo e a ROM abriu normalmente. Isso sustenta, na prática, que o motor reconhece o terminador `FF 0A 00` num texto relocado. É um resultado do relocator, fora do escopo dos comandos.

---

## 11. Validação e preservação (D4/D7)

Compara original e tradução **no domínio de bytes** (independente de como o `Codec` particiona).
Os corpos **não** incluem o terminador final (contrato em §4.1).
Os tokens vêm **sempre** de `tokenize` sobre os bytes; a representação visual (§6) só é aceita
como *entrada* e é convertida em bytes antes de qualquer comparação. **Nunca** se deduz o tipo
de um token pela grafia das tags.

**Token protegido** = todo token não-texto: `header`, `command`, `unknown`, `lone_ff`,
`truncated` e `raw`. O texto é livre.

**Erros** (a composição dos tokens protegidos mudou: bytes perdidos, inventados ou alterados):

| Id | Condição |
|---|---|
| V-E1 | para alguma **sequência de bytes** de token protegido (**inclusive `truncated`**), a contagem no original difere da contagem na tradução (comparação de multiconjuntos por bytes). Token ausente, extra ou com bytes diferentes aparece como contagens diferentes |
| V-E2 | a sequência do terminador do perfil aparece dentro do corpo traduzido |

**Avisos:**

| Id | Condição |
|---|---|
| V-W1 | os tokens protegidos são os mesmos (**não há V-E1**) e a ordem relativa mudou. **Só é avaliado quando não existe V-E1** |
| V-W2 | **na tradução** há token `unknown`, `lone_ff` ou `truncated`, ou aviso `arg_nao_observado` ou `cabecalho_ausente`. **Só a tradução é avaliada**; ocorrências no original servem de referência e não geram V-W2 (o que se perde do original é erro V-E1) |

### 11.1 Comparação por bytes (decisões A1 e A3)

- A chave de comparação do V-E1 são **os bytes** do token (leitura literal da SPEC). A comparação
  **não distingue tipos diferentes de token com os mesmos bytes**.
- Ponto cego conhecido e aceito: o cabeçalho `16 05` que reaparece como `raw` no meio do corpo
  mantém os mesmos bytes e **não** gera V-E1. Essa situação é percebida pelo V-W2
  (`cabecalho_ausente`), porque condições posicionais são tratadas separadamente.
- `truncated` participa do V-E1 (A1): se os bytes de um token truncado existiam no original e
  somem na tradução, isso é erro.

### 11.2 V-E1 e V-W2 são coisas diferentes

V-E1 **compara** original e tradução. V-W2 descreve a **condição da própria tradução**, sem olhar o original.

| Situação | V-E1 | V-W2 |
|---|---|---|
| `unknown` no original e **mantido** na tradução | não | sim |
| `unknown` no original e **perdido** na tradução | sim | não |
| `unknown` que só existe na tradução | sim | sim |
| original sem cabeçalho, tradução com cabeçalho | sim (cabeçalho extra) | não |
| original com cabeçalho, tradução sem | sim (cabeçalho ausente) | sim (`cabecalho_ausente`) |

### 11.3 Precedência do V-W1 (decisão A2)

V-W1 só é avaliado quando **não existe V-E1**: com a composição dos tokens protegidos diferente, a
ordem relativa não tem significado. V-E2 **não** suprime o V-W1 (só o V-E1 suprime).

### 11.4 Granularidade, posições e ordenação (decisão A4)

Posições são **offsets de bytes iniciados em zero**, medidos nos bytes da **tradução**.

| Código | Itens emitidos | Conteúdo |
|---|---|---|
| V-E1 | **um por sequência de bytes** cuja contagem difira | a sequência e as contagens no original e na tradução |
| V-E2 | **um** | offset da **primeira** ocorrência do terminador no corpo traduzido |
| V-W1 | **no máximo um** por validação | offset do primeiro token protegido da tradução cujos bytes diferem do token protegido na mesma posição do original |
| V-W2 | **um por ocorrência** de `unknown`, `lone_ff`, `truncated` e `arg_nao_observado` | offset do primeiro byte do token/comando. `cabecalho_ausente` é global: **uma vez por mensagem**, offset 0 |

- O token `truncated` e o aviso de truncamento da tokenização são o **mesmo evento**: contam uma vez.
- **Ordenação determinística:** erros = todos os V-E1 (por sequência de bytes, ordem lexicográfica
  crescente), depois o V-E2. Avisos = o V-W1 (se houver), depois os V-W2 por offset crescente e, em
  empate, pela ordem de causa `unknown`, `lone_ff`, `truncated`, `arg_nao_observado`, `cabecalho_ausente`.

### 11.5 Interface (decisão A5)

- `validate_report(original, traduzido, spec, dec, *, enc=None, terminator=None)` devolve o
  `Report` estruturado (itens com código, offset, bytes, contagens e causa).
- `validate(...)` (mesmos argumentos) é a conveniência que devolve **`(errors, warnings)`**: duas
  listas de texto no formato `[V-E1] …`, `[V-E2] …`, `[V-W1] …`, `[V-W2] …`, como o `check_tags`.
- `original` e `traduzido` são `bytes` (ou `bytearray`/`memoryview`) **ou `str`**. Uma `str` é
  **exclusivamente** a representação visual: exige `enc` (`ValidationError`, código
  `validacao_enc_ausente`, se faltar) e é convertida com `view_to_bytes` antes de tudo.
  Sintaxe de visão inválida levanta `ViewSyntaxError`.
- O terminador vem de `terminator` ou, na falta dele, de `spec.terminator`. **Sem terminador
  aplicável a validação é recusada** com `ValidationError` (código `validacao_terminador_ausente`);
  o V-E2 nunca é ignorado em silêncio.
- `validate_entry` (entrada do JSON `gba-table-text/1`) **não faz parte desta etapa**: depende de
  decisões ainda em aberto (tradução vazia, precedência de `translation_parts`, TD-06).

### 11.6 Propriedades esperadas

- **Entradas idênticas** (corpo sem o terminador): V-E1, V-E2 e V-W1 ausentes. V-W2 ainda pode
  aparecer se a **própria tradução** contiver alguma das condições previstas. Se o corpo contiver o
  terminador, V-E2 aparece por definição.
- **Permutação pura** de tokens protegidos válidos, com o cabeçalho posicional preservado e sem
  causas de V-W2: a única diferença é o V-W1 (e só se a sequência realmente mudou).
- **Alterar só o texto** não produz V-E1, V-E2 nem V-W1.

**D7 (preservação total de bytes desconhecidos).** Qualquer sequência desconhecida
precisa fazer o caminho completo `bytes → tokenize → representação → reconstrução → mesmos bytes`,
sem perda. Exemplos obrigatórios nos testes: `FF 35`, `FF 34`, `FF 2B`, `82`, `B4`, `97`, `FF FF`, `FF` final.

**Preservação por comando.** `exact` = bytes e contagem idênticos, posição livre (aviso se a ordem relativa mude). `layout` = igual a `exact` hoje; marcado para o futuro Layout Engine poder variar contagem/posição. **Nesta atualização todos os comandos, o cabeçalho e os glifos são preservados com `exact`/`layout` sem variação**, e o validador produz resultados idênticos nos dois casos. `preservation` influencia só o validador, nunca o parser.

---

## 12. Perfil estendido (gravado na etapa 9)

Seção opcional `text_format` em `profiles/mario_luigi_ss.json`, gravada na etapa 9. O `load_profile` atual ignora chaves desconhecidas, portanto o perfil continua válido.

```json
"text_format": {
  "version": 1,
  "message_header": {"enabled": true, "length": 2,
                     "evidence_level": "observed",
                     "hypothesis": {"summary": "geometria da caixa", "level": "hypothesis"},
                     "role": "layout"},
  "glyph_bytes": ["01","02","03","04","12","13","14","15","16","17","18","19","1A","1B","1C","1D","1E","1F"],
  "commands": [
    {"op": "00", "length": 2, "param_values": null, "structure": "C",
     "evidence_level": "observed", "n": 17220,
     "hypothesis": {"summary": "quebra de linha", "level": "hypothesis"},
     "role": "layout", "preservation": "layout"},
    {"op": "0B", "length": 3, "param_values": ["01"], "structure": "C",
     "evidence_level": "observed", "n": 20396, "preservation": "exact"},
    {"op": "0C", "length": 3, "structure": "C", "evidence_level": "observed", "n": 1556,
     "param_values": ["05","0A","0F","14","19","1E","23","28","2D","32","37","3C",
                      "41","46","4B","50","55","5A","64","6E","78","82","B4","FF"],
     "hypothesis": {"summary": "pausa com contador", "level": "hypothesis"},
     "preservation": "exact"},
    {"op": "35", "length": 2, "param_values": null, "structure": "C",
     "evidence_level": "observed", "n": 16562,
     "hypothesis": {"summary": "prefixo dependente de idioma", "level": "hypothesis"},
     "preservation": "exact"}
  ]
}
```

| Campo | Influencia o parser? | Influencia o validador? |
|---|---|---|
| `op`, `length` | **sim** | sim |
| `param_values`, `structure` | **sim** (só T7) | sim |
| `message_header.enabled/length` | **sim** (T10) | sim |
| `glyph_bytes` | não (só anotação, T11) | sim (preserva) |
| `preservation` | não | **sim** |
| `hypothesis`, `role`, `evidence_level`, `n` | **não** | não |

`n` é só um registro auditável da contagem medida; não é lido pelo parser.

**Validações do carregamento** (planejadas): byte líder `FF` fora do `codec.dec`; `op` únicos; `length` ∈ {2, 3}; `param_values` apenas quando `length = 3`; nenhum comando cuja sequência permita o terminador; `structure` ∈ {C, P}; `evidence_level` ∈ {observed, hypothesis, emulator_confirmed}.

---

## 13. Compatibilidade e invariantes

- O formato `gba-table-text/1` **não muda** (a string de schema é comparada literalmente por `_plan_entry`, pelo relocator e pelo tradutor). Campos existentes (`original_hex`, `parts`, `translation`, `translation_parts`) são só lidos.
- **Não alterados:** `gba_relocator.py`, `gba_table_text.py`, `insert_entries`, o `Codec`, `gba_block_repointer.py`, o tradutor, `gba_rom.py` e os demais `.py` existentes. Garantido por testes: hash de cada arquivo (G1) e ausência de import de `gba_text_format` (G2).
- Perfil e `.tbl`: sem alteração até a etapa 9, quando o perfil muda de forma aditiva (com cópia `.before` como baseline).
- `gba_text_format.py` usa apenas a biblioteca padrão, não escreve na ROM nem no JSON, e não importa `gba_table_text`/`gba_relocator` em tempo de import.
- Round-trip obrigatório: `bytes → tokens → bytes` idêntico; `bytes → representação → bytes` idêntico.

---

## 14. Interfaces (implementadas e previstas; nomes sujeitos a revisão)

**Implementadas** (etapas 4–6): `FormatSpec.from_profile(...)` /
`from_profile_file(...)`, `validate_format_section(...)`,
`tokenize(data, spec, dec)` e `tokenize_parts(parts, spec, codec)`
(esta reconstrói os bytes com `codec.encode_parts`, conforme §3.1);
`to_view(tokens, dec)`, `bytes_to_view(data, spec, dec)`, `view_to_bytes(view, enc)`,
`view_to_tokens(view, spec, dec, enc)`, `view_to_canonical(view)`,
`normalize_view(...)`, `is_normalized_view(...)` e `check_view_codec(dec, enc)`.

`validate_report(original, traduzido, spec, dec, *, enc=None, terminator=None)` e
`validate(...)` (etapa 7; §11.5), a **CLI somente leitura** `python gba_text_format.py` (etapa 8; §14.1)
e `roles_of(token)` (etapa 10; §14.2).

**Previstas** (nome sujeito a revisão): `validate_entry(entry, codec, spec)` (depende
de decisões em aberto, §11.5).

Cada função é pura (sem I/O de ROM) e não muta entradas.

---

### 14.1 CLI somente leitura (etapa 8)

    python gba_text_format.py <subcomando> [opções]

**Garantias (testadas):**
- **Nunca escreve** arquivo algum: não existe `--output`; o resultado vai para `stdout` e os
  diagnósticos para `stderr` (redirecionar é com o shell). Não altera ROMs, JSONs, perfis nem
  traduções, e não grava bytecode (`sys.dont_write_bytecode`).
- Reutiliza só funções deste módulo (`FormatSpec.from_profile_file`, `validate_format_section`,
  `tokenize`, `to_view`, `view_to_bytes`, `view_to_canonical`, `validate_report`); não duplica o
  parser nem o validador.
- O **único** acesso a outro módulo do projeto é carregar `gba_table_text` **sob demanda** para
  construir o codec da `.tbl` (`Codec.from_tbl`); nunca em tempo de importação.
- Não integra tradutor, layout nem relocator.

**Opções comuns**

| Opção | Contrato |
|---|---|
| `--profile ARQ` | obrigatória. Perfil JSON (com `text_format` e `terminator`) |
| `--tbl ARQ` | `.tbl` do jogo. Obrigatória em `inspect`, `validate` e `census`; opcional em `check-profile` |
| `--terminator HEX` | sobrepõe o terminador do perfil (hex, espaços permitidos). Ver §4.1 |
| `--format text\|json` | padrão `text`. `json` é determinístico (chaves ordenadas, listas em ordem fixa) |
| `--strict` | só em `check-profile` e `validate`: avisos também geram saída `1` |

**Códigos de saída:** `0` = sem achados · `1` = achados (erros V-E, erro de perfil, erro de entrada;
avisos só com `--strict`) · `2` = uso ou entrada inválidos (arquivo ilegível, JSON inválido, perfil
inválido, hex ou visão inválidos, `id` inexistente, falta de terminador ou de `.tbl`).

**Leitura das entradas (`--entries ARQ`)** — espelha o `_plan_entry` existente **apenas na leitura da
tradução** (precedência e "não traduzida"). A CLI **não** confere `slot`, `offset_hex`, `ptr_locations`,
`parts` × `original_hex`, ROM nem `check_tags`: uma entrada sem achados na CLI **não** está, por isso,
apta para inserção. O formato do arquivo e os comportamentos atuais que divergem entre os módulos estão em
`docs/SCHEMA_GBA_TABLE_TEXT.md` (§2 e §6):
- o arquivo é uma **lista JSON** de objetos com `schema = "gba-table-text/1"`; outra coisa na lista é
  **erro da entrada** (as demais entradas continuam sendo processadas; saída final `1`);
- **original** = `bytes.fromhex(original_hex)` (corpo **sem** terminador, §4.1);
- **tradução**: `translation_parts` tem precedência; senão `translation` (texto canônico `{XX}`, lido por
  `Codec.parse_text`); os dois presentes e divergentes = erro da entrada
  (`entrada_traducao_divergente`); os dois vazios = **não traduzida** (ignorada, sem achados);
- a visão `{FF_xx}` **não** é aceita dentro de `translation` (a visão não é persistida); ela só entra
  pelas opções explícitas `--view`, `--original-view` e `--translated-view`;
- o `terminator_hex` das entradas é informativo (§4.1);
- **comportamento atual, não normativo** (SCHEMA §6; fixado em `tests/test_text_format_entries_contract.py`):
  `translation` que não é texto, e `translation_parts` "falso" (`0`, `[]`, `""`), são tratados como não
  traduzidos, sem erro; `original_hex` vazio é aceito em `inspect` e `census`; `id` duplicado é processado sem
  aviso (com `--id`, a primeira ocorrência vence); `census` lê só os originais, então uma tradução inválida
  não aparece nele (use `validate`).
- `--id ID` (repetível) seleciona entradas (`id` inexistente = saída `2`); `--limit N` processa as N primeiras.

**Perfil exigido.** `inspect`, `validate` e `census` exigem a seção `text_format` no perfil: sem ela
(formato desativado) não há tabela de comandos e a tokenização não teria sentido, então a CLI recusa
com saída `2` e manda usar `check-profile`. Em `check-profile`, um JSON legível que **não é um objeto**
ou que tem `text_format` inválido é um **achado** (saída `1`); só arquivo ilegível ou JSON inválido é `2`.

**Subcomandos**

| Subcomando | Entrada | Saída |
|---|---|---|
| `check-profile` | `--profile` [`--tbl`] | `errors`/`warnings` de `validate_format_section` (código, caminho) e resumo (comandos, cabeçalho, glifos, terminador). Perfil sem `text_format` = "formato desativado" (saída `0`). Erros → `1`; `--strict`: avisos → `1` |
| `inspect` | **uma** de: `--hex HEX` (corpo em bytes), `--view TEXTO` (visão), `--entries ARQ` [`--source original\|translation`] (com `translation`, entradas não traduzidas são omitidas e listadas em `untranslated`) | por mensagem: tokens (`index`, `kind`, `offset`, `length`, `hex`, `role`), avisos de tokenização, visão normalizada, forma canônica e `terminator_offset` (1ª ocorrência do terminador **no corpo**, ou `null`). Erro de entrada → `1` |
| `validate` | **modo par**: (`--original-hex` ou `--original-view`) e (`--translated-hex` ou `--translated-view`), resultado com `id = "pair"`; **ou** `--entries ARQ` | por comparação: `errors` (V-E1, V-E2) e `warnings` (V-W1, V-W2) exatamente como `validate_report`, cada item com `code`, `message`, `offset`, `data`, `original_count`, `translated_count`, `cause`; e `summary`. Erros ou erro de entrada → `1`; avisos → `0` (`--strict`: `1`) |
| `census` | `--entries ARQ` | estatísticas dos **originais** por tokenização: mensagens (total e por `slot`), `body_bytes`, `ff_bytes`, comandos por opcode e argumentos, tipos de token, cabeçalho, bytes raw, avisos de tokenização, `terminator_in_body`, `last_token`. Erro de entrada → `1` |

**Saída JSON** (resumo dos campos de topo; chaves ordenadas):
`check-profile` → `command, ok, enabled, errors, warnings, summary` ·
`inspect` → `command, messages[{id, source, length, terminator_offset, tokens, warnings, view, canonical}], untranslated, entry_errors` ·
`validate` → `command, terminator, results[{id, status, errors, warnings}], entry_errors, summary` com
`status` ∈ `validated`, `untranslated`, `entry_error` ·
`census` → `command, messages{total, per_slot}, body_bytes, ff_bytes, commands{total, ff_param_ff, by_op},
tokens_by_kind, header{present, after_header, byte_values}, raw_byte_counts, tokenization_warnings, last_token,
terminator_in_body (nº de mensagens cujo corpo contém o terminador), entry_errors`.
Erros de entrada: `{id, code, message}` com `code` ∈ `entrada_nao_objeto`, `entrada_schema_inesperado`,
`entrada_original_hex_invalido`, `entrada_traducao_divergente`, `entrada_traducao_invalida`.

**Relação com `validate_entry`:** a função `validate_entry` da API continua **adiada** (§11.5). A CLI
aplica a leitura de entradas acima **na camada de linha de comando**, sem criar essa função.

### 14.2 `roles_of` (etapa 10)

    roles_of(token: Token) -> tuple[str, ...]

Consulta **pura** dos papéis anotados em um `Token` (campo `role`, SPEC §12 e T11):

- `()` quando o token não tem papel; `(role,)` quando tem. Hoje os papéis existentes são `layout`
  (cabeçalho, `FF 00` e `FF 11`, conforme o perfil) e `glyph` (bytes de `glyph_bytes`).
- Só **lê** `token.role`: não olha `kind` nem `data`, não consulta o perfil, não interpreta o papel,
  não calcula layout e não muta o token. Papel é metadado (R-EV1): não altera tokenização,
  representação, validação nem bytes.
- A forma de tupla deixa espaço para mais de um papel por token no futuro, sem quebrar quem chama.
- Entrada que não seja `Token` levanta `TypeError`.
- Não cria `gba_layout.py` nem atribui papéis novos; o Layout Engine continua fora desta especificação.

---

## 15. Lacunas de investigação (abertas)

1. Função de `FF 35` (e `34`, `31`–`33`): teste em emulador com texto acentuado no slot English.
2. Significado do cabeçalho de 2 bytes (H9) e como interage com o tamanho do texto.
3. Função dos comandos sem hipótese (`03`, `04`, `05`, `25`, `29`, `31`, `33`, `34`, `41`) e de `97`, `0A`.
4. Amostras pequenas (`0E` 15, `10` 5, `24` 2, `30` 9, `32` 20): confirmar comprimento/argumento com mais evidência.
5. Disassembly do despachante de comandos do jogo (opcional): fixaria comprimentos e funções de uma vez.

---

## 16. Histórico

| Data | Mudança |
|---|---|
| 2026-10-07 | Versão 1 (etapa 1): especificação congelada a partir da investigação da etapa 3. Somente documentação. |
| 2026-10-08 | Versão 1.1: decisões Q1–Q4 incorporadas (T7, T10, V-W2 e quadro §5.1); §14 atualizado com o tokenizador (etapa 5). Nenhum fato `observed` mudou. |
| 2026-10-08 | Versão 1.2: representação visual e bijeção (§6.1, garantias B1–B8); §14 atualizado (etapa 6). Nenhum fato `observed` mudou. |
| 2026-10-08 | Versão 1.3: validação formalizada (§11): `truncated` no V-E1 (A1), V-W1 suprimido com V-E1 (A2), comparação por bytes e ponto cego (A3), granularidade/offsets/ordenação (A4), interface e exceções (A5), propriedades. Nenhum fato `observed` mudou. |
| 2026-10-08 | Versão 1.4: contrato corpo×terminador (§4.1) e CLI somente leitura (§14.1: `check-profile`, `inspect`, `validate`, `census`, formatos, códigos de saída, leitura das entradas). Nenhum fato `observed` mudou. |
| 2026-12-08 | Versão 1.5 (etapa 10): `roles_of(token)` implementada (§14.2, somente consulta de metadado); títulos corrigidos (§12 "gravado na etapa 9"; §14 "implementadas e previstas"). Nenhum fato `observed` mudou; nenhum papel novo. |
| 2026-12-08 | Versão 1.6 (Atualização 1): documentação e testes, **sem mudança de código nem de comportamento**. §14.1 esclarece que a leitura de entradas espelha só a tradução do `_plan_entry` e registra comportamentos atuais não normativos; novo `docs/SCHEMA_GBA_TABLE_TEXT.md`; correções de redação ("a criar" → implementado). Nenhum fato `observed` mudou; nenhum papel novo. |
