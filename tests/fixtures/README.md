# tests/fixtures/

Base de testes da etapa 2 para o futuro `gba_text_format.py`. **Nada aqui é
código de produção** e nada altera o projeto: o perfil real, a `.tbl` real, o
relocator, o inserter e o tradutor não foram tocados.

O contrato que estas fixtures fixam é `docs/TEXT_FORMAT_SPEC.md` (congelada).
Só vale o que é `observed`; hipóteses de função aparecem no perfil de teste
como metadado e **não** influenciam nenhuma expectativa.

## Arquivos

| Arquivo | Conteúdo |
|---|---|
| `minha.tbl` | snapshot byte a byte da `.tbl` real (os testes não dependem de a `.tbl` real mudar depois, p.ex. TD-07) |
| `profile_textformat_test.json` | **perfil de teste**: cópia do perfil real + seção `text_format` (SPEC §12): 26 comandos, `message_header`, `glyph_bytes` |
| `census_expected.json` | contagens medidas na ROM (golden): comandos, argumentos, cabeçalho, glifos, raw, finais de mensagem |
| `messages_real.json` | 36 mensagens **reais** (1.671 bytes no total), as mais curtas que cobrem os 26 comandos, as 36 combinações comando+argumento, os 18 bytes de glifo, `97`, `0A`, os finais e inícios típicos, os 5 idiomas |
| `messages_synthetic.json` | 46 casos de borda escritos à mão, um por regra T1–T13, D7, Q2–Q4 e a representação (7B, 7D, ASCII) |
| `validation_cases.json` | 25 pares original/tradução com os erros esperados (V-E1, V-E2) e o aviso de ordem (V-W1), mais 12 casos `w2_cases` de V-W2 (Q1: só a tradução) |
| `fixture_oracle.py` | **oráculo de teste** das regras T1–T13 (**não é** o `gba_text_format.py`); gera e confere fixtures |
| `build_fixtures.py` | regenera tudo a partir da ROM (somente leitura do projeto) |

## Como usar

    python -m unittest discover -s tests -v      # inclui test_fixtures_integrity.py

Testes que precisam da ROM são *ignorados* sem ela (`GBA_TEST_ROM=/caminho/rom.gba`).

Regenerar (raro; só se a especificação ou a `.tbl` mudar de propósito):

    python tests/fixtures/build_fixtures.py --rom ROM.gba

O gerador **falha** se qualquer expectativa escrita à mão divergir do oráculo.

## Formato compacto de tokens

`"H:1605 C:FF0B01 T:4869 C:FF1101"`, sempre em hex.
`H` header · `C` command · `U` unknown · `L` lone_ff · `X` truncated · `T` text · `R` raw.

- `view` é a representação da SPEC §6 (`{FF_35}`, `{FF_0C_05}`, `{FF}`, `{XX}`).
- `canonical` é a forma `{XX}` que o `Codec.parse_text` **existente** entende
  (os testes confirmam que volta aos mesmos bytes).
- `warnings` lista só os avisos de tokenização que a SPEC define: `arg_nao_observado` (T7),
  `truncated` (T9), `cabecalho_ausente` (T10). Um futuro teste da implementação deve
  filtrar os avisos produzidos por esses três antes de comparar.

## Como a implementação (etapas 4–7) deve usar isto

Teste diferencial: para cada caso, `tokenize(hex)` do `gba_text_format.py` tem de dar
exatamente `tokens`; `to_view` dá `view`; `view_to_canonical(view)` dá `canonical`;
`validate(original, traduzido)` dá os `errors`/`order_warning`. O `fixture_oracle.py`
**não** deve ser copiado para a implementação.

## Decisões de esclarecimento (Q1–Q4) — aprovadas e incorporadas

Eram pontos em aberto; agora estão na SPEC §5.1 e nas fixtures:

| Id | Decisão | Onde |
|---|---|---|
| Q1 | V-W2 avalia **somente a tradução** | `validation_cases.json` → `w2_cases` |
| Q2 | Estrutura **C** com argumento fora de `param_values`: avisa `arg_nao_observado` e **continua consumindo `L` bytes** | `s31`, `s32`, `s41` |
| Q3 | Mensagem **vazia** gera `cabecalho_ausente` | `s33`, `w12` |
| Q4 | Estrutura **P** com argumento fora de `param_values`: consome **só `FF X`**, avisa e o byte seguinte **volta ao fluxo normal** (`FF 10 41 78` → `C:FF10` + `T:"Ax"`) | `s12`, `s14`, `s39`, `s40` |

Nenhum caso deixa `warnings: null`.

## O que estas fixtures já mostram (observed)

- `FF 0C FF` (25×) é um comando com argumento `FF` no fim da mensagem (`s03`, `s04`, `s35`).
- Glifos (`1C 1D`, `01 03 04 02` …) são `raw` e **não** argumentos de `FF 2B`/`FF 20` (`s24`, `s25`).
- TD-03 (`v15`): trocar o opcode `FF 6E` por `FF 6D` é erro no domínio de bytes (V-E1), mas o
  `check_tags` **atual** não percebe. Os testes registram isso como caracterização; não corrigem.
